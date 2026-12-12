"""ServiceNow authentication (OAuth 2.0, HTTP Basic, Bearer) and fail-closed ACL enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from emulators.core.auth import (
    OAuthError,
    basic_credentials,
    bearer_token,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.provider import ProviderContext, external_base

from .schema import sn_error

ACCESS_TOKEN_TTL = timedelta(seconds=1800)  # ServiceNow default: 30 minutes
REFRESH_TOKEN_TTL = timedelta(days=100)
DEFAULT_SCOPE = "useraccount"


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Resolved caller identity, roles, groups, and privilege level."""

    user: dict[str, Any] | None
    app_only: bool
    user_sys_id: str
    user_name: str
    roles: frozenset[str]
    group_ids: frozenset[str]
    department_id: str

    @property
    def is_privileged(self) -> bool:
        """Admin, ITIL, and app-only integration principals see all records."""
        return self.app_only or "admin" in self.roles or "itil" in self.roles


def find_user(ctx: ProviderContext, identifier: str | None) -> dict[str, Any] | None:
    """Resolve a ``sys_user`` by sys_id, world person id (``p018``), user_name, or email."""
    if not identifier:
        return None
    needle = identifier.strip()
    if not needle:
        return None
    direct = ctx.store["sys_user"].get(needle)
    if direct is not None:
        return direct
    lowered = needle.lower()
    for user in ctx.store["sys_user"]:
        if (
            str(user.get("_person_id", "")).lower() == lowered
            or str(user.get("user_name", "")).lower() == lowered
            or str(user.get("email", "")).lower() == lowered
        ):
            return user
    return None


def verify_credentials(ctx: ProviderContext, username: str, password: str) -> dict[str, Any] | None:
    """Verify HTTP Basic or OAuth password-grant credentials against ``sys_user``."""
    user = find_user(ctx, username)
    if user is None or user.get("active") != "true":
        return None
    if user.get("user_name") == "admin":
        expected = ctx.setting("ADMIN_PASSWORD", "admin") or "admin"
    else:
        expected = ctx.setting("USER_PASSWORD", "halcyon") or "halcyon"
    return user if password == expected else None


def _build_auth_context(
    ctx: ProviderContext,
    *,
    user: dict[str, Any] | None,
    app_only: bool = False,
) -> AuthContext:
    if app_only or user is None:
        admin_user = find_user(ctx, "admin")
        return AuthContext(
            user=admin_user,
            app_only=True,
            user_sys_id=admin_user["sys_id"] if admin_user else "",
            user_name="admin",
            roles=frozenset({"admin", "itil", "knowledge_admin"}),
            group_ids=frozenset(),
            department_id=admin_user.get("department", "") if admin_user else "",
        )

    uid = str(user["sys_id"])
    raw_roles = str(user.get("roles", ""))
    roles = frozenset(r.strip().lower() for r in raw_roles.split(",") if r.strip())
    group_ids = frozenset(
        str(m["group"])
        for m in ctx.store["sys_user_grmember"]
        if str(m.get("user")) == uid and m.get("group")
    )
    return AuthContext(
        user=user,
        app_only=False,
        user_sys_id=uid,
        user_name=str(user.get("user_name", "")),
        roles=roles,
        group_ids=group_ids,
        department_id=str(user.get("department", "")),
    )


def authenticate(request: Request, ctx: ProviderContext) -> AuthContext:
    """Authenticate via Bearer token (OAuth or ``/_emulator/tokens``) or HTTP Basic."""
    www_auth = {"WWW-Authenticate": 'Basic realm="ServiceNow"'}

    token = bearer_token(request)
    if token is not None:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            raise sn_error(
                401,
                "User Not Authenticated",
                "Required to provide Auth information",
                headers=www_auth,
            )
        if grant.app_only:
            return _build_auth_context(ctx, user=None, app_only=True)
        user = find_user(ctx, grant.user_id)
        if user is None or user.get("active") != "true":
            raise sn_error(
                401,
                "User Not Authenticated",
                "Authenticated user is inactive or does not exist.",
                headers=www_auth,
            )
        return _build_auth_context(ctx, user=user, app_only=False)

    basic = basic_credentials(request)
    if basic is not None:
        username, password = basic
        user = verify_credentials(ctx, username, password)
        if user is None:
            raise sn_error(
                401,
                "User Not Authenticated",
                "Invalid username or password.",
                headers=www_auth,
            )
        return _build_auth_context(ctx, user=user, app_only=False)

    raise sn_error(
        401,
        "User Not Authenticated",
        "Required to provide Auth information",
        headers=www_auth,
    )


# ---------------------------------------------------------------------------
# Fail-closed ACL & KB User Criteria enforcement
# ---------------------------------------------------------------------------


def user_matches_criteria(ctx: ProviderContext, auth: AuthContext, criteria_csv: str) -> bool:
    """Evaluate ServiceNow ``user_criteria`` (comma-separated sys_ids). Fails closed."""
    if auth.is_privileged:
        return True
    ids = [c.strip() for c in str(criteria_csv or "").split(",") if c.strip()]
    if not ids:
        return False

    for uc_id in ids:
        uc = ctx.store["user_criteria"].get(uc_id)
        if uc is None or uc.get("active") != "true":
            continue
        groups = {g.strip() for g in str(uc.get("groups", "")).split(",") if g.strip()}
        departments = {d.strip() for d in str(uc.get("departments", "")).split(",") if d.strip()}
        roles = {r.strip().lower() for r in str(uc.get("roles", "")).split(",") if r.strip()}

        # An active criteria with no restrictions matches all active employees.
        if not groups and not departments and not roles:
            return True

        checks: list[bool] = []
        if groups:
            checks.append(bool(auth.group_ids & groups))
        if departments:
            checks.append(bool(auth.department_id and auth.department_id in departments))
        if roles:
            checks.append(bool(auth.roles & roles))

        match_all = str(uc.get("match_all", "false")).lower() == "true"
        if (all(checks) if match_all else any(checks)) and checks:
            return True

    return False


def can_read_record(ctx: ProviderContext, auth: AuthContext, table: str, record: dict[str, Any]) -> bool:
    """Return True if ``auth`` is permitted to read ``record`` from ``table``."""
    if auth.is_privileged:
        return True

    if table == "incident":
        return auth.user_sys_id in (
            record.get("caller_id"),
            record.get("opened_by"),
            record.get("assigned_to"),
        )

    if table == "change_request":
        return (
            auth.user_sys_id
            in (
                record.get("requested_by"),
                record.get("opened_by"),
                record.get("assigned_to"),
            )
            or str(record.get("assignment_group", "")) in auth.group_ids
        )

    if table == "kb_knowledge_base":
        return record.get("active") == "true" and user_matches_criteria(
            ctx, auth, str(record.get("can_read_user_criteria", ""))
        )

    if table == "kb_knowledge":
        if record.get("active") != "true" or record.get("workflow_state") != "published":
            return False
        kb_id = str(record.get("kb_knowledge_base", ""))
        kb = ctx.store["kb_knowledge_base"].get(kb_id) if kb_id else None
        if kb_id and kb is None:
            return False
        if kb is not None and not can_read_record(ctx, auth, "kb_knowledge_base", kb):
            return False
        art_criteria = str(record.get("can_read_user_criteria", ""))
        if not art_criteria and kb is not None:
            art_criteria = str(kb.get("can_read_user_criteria", ""))
        return user_matches_criteria(ctx, auth, art_criteria)

    if table == "sys_journal_field":
        if record.get("element") != "comments":
            return False
        parent_table = str(record.get("name", ""))
        parent_id = str(record.get("element_id", ""))
        if parent_table not in ("incident", "change_request") or not parent_id:
            return False
        parent = ctx.store[parent_table].get(parent_id)
        return parent is not None and can_read_record(ctx, auth, parent_table, parent)

    if table == "sys_user":
        return record.get("active") == "true" or record.get("sys_id") == auth.user_sys_id

    # Directory tables readable; user_criteria and unknown tables fail closed.
    return table in ("sys_user_group", "sys_user_grmember", "cmn_department")


def can_create_record(auth: AuthContext, table: str) -> bool:
    if auth.is_privileged:
        return True
    return table in ("incident", "sys_journal_field")


def can_update_record(ctx: ProviderContext, auth: AuthContext, table: str, record: dict[str, Any]) -> bool:
    if auth.is_privileged:
        return True
    if table == "incident":
        return can_read_record(ctx, auth, table, record)
    return False


def can_delete_record(auth: AuthContext, table: str) -> bool:
    return auth.is_privileged


# ---------------------------------------------------------------------------
# OAuth 2.0 endpoints (/oauth_auth.do, /oauth_token.do)
# ---------------------------------------------------------------------------


def _oauth_error_response(exc: OAuthError) -> JSONResponse:
    return JSONResponse(
        {"error": exc.error, "error_description": exc.description},
        status_code=exc.status,
    )


async def handle_oauth_authorize(request: Request, ctx: ProviderContext) -> Response:
    """Handle ``GET /oauth_auth.do`` with PKCE and ``login_hint`` auto-approval."""
    params = request.query_params
    response_type = params.get("response_type", "")
    client_id = params.get("client_id", "")
    redirect_uri = params.get("redirect_uri", "")
    state = params.get("state")
    scope_raw = params.get("scope") or DEFAULT_SCOPE
    scopes = [s for s in scope_raw.split() if s] or [DEFAULT_SCOPE]
    code_challenge = params.get("code_challenge")
    code_challenge_method = params.get("code_challenge_method")
    login_hint = params.get("login_hint")

    if response_type != "code":
        return JSONResponse(
            {"error": "unsupported_response_type", "error_description": "response_type must be 'code'."},
            status_code=400,
        )
    if not redirect_uri:
        return JSONResponse(
            {"error": "invalid_request", "error_description": "redirect_uri is required."},
            status_code=400,
        )
    try:
        client = ctx.tokens.authenticate_client(client_id, None, require_secret=False)
    except OAuthError as exc:
        return _oauth_error_response(exc)

    if login_hint:
        user = find_user(ctx, login_hint)
        if user is None or user.get("active") != "true":
            return JSONResponse(
                {"error": "access_denied", "error_description": f"Unknown or inactive user '{login_hint}'."},
                status_code=400,
            )
        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=user["sys_id"],
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
        )
        location = redirect_with_params(redirect_uri, {"code": code.token, "state": state})
        return RedirectResponse(url=location, status_code=302)

    accounts = [
        {
            "display_name": f"{u['name']} ({u['roles']})",
            "email": u["email"],
            "login_hint": u["user_name"],
        }
        for u in ctx.store["sys_user"]
        if u.get("active") == "true"
    ]
    action_base = f"{external_base(request)}/oauth_auth.do"
    base_params = {k: v for k, v in params.items() if k != "login_hint"}
    if base_params:
        action_base = redirect_with_params(action_base, base_params)
    html_page = render_account_picker(
        provider_title=ctx.provider.title,
        app_name=client.get("name", client_id),
        scopes=scopes,
        accounts=accounts,
        action_base=action_base,
    )
    return HTMLResponse(html_page, status_code=200)


async def handle_oauth_token(request: Request, ctx: ProviderContext) -> JSONResponse:
    """Handle ``POST /oauth_token.do`` (authorization_code, password, client_credentials, refresh_token)."""
    ctype = request.headers.get("content-type", "").lower()
    data: dict[str, Any]
    if "application/json" in ctype:
        try:
            raw = await request.json()
            data = raw if isinstance(raw, dict) else {}
        except ValueError:
            data = {}
    else:
        form = await request.form()
        data = {k: str(v) for k, v in form.items()}

    basic = basic_credentials(request)
    client_id = data.get("client_id") or (basic[0] if basic else None)
    client_secret = data.get("client_secret") or (basic[1] if basic else None)
    grant_type = str(data.get("grant_type") or "").strip()

    try:
        ctx.tokens.authenticate_client(client_id, client_secret)
    except OAuthError as exc:
        return _oauth_error_response(exc)

    assert client_id is not None

    if grant_type == "authorization_code":
        try:
            code_grant = ctx.tokens.redeem_code(
                data.get("code"),
                client_id=client_id,
                redirect_uri=data.get("redirect_uri"),
                code_verifier=data.get("code_verifier"),
            )
        except OAuthError as exc:
            return _oauth_error_response(exc)
        scopes = code_grant.scopes or [DEFAULT_SCOPE]
        access = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=code_grant.user_id,
            scopes=scopes,
            ttl=ACCESS_TOKEN_TTL,
            app_only=False,
        )
        refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=code_grant.user_id,
            scopes=scopes,
            ttl=REFRESH_TOKEN_TTL,
            app_only=False,
        )
        return JSONResponse(
            {
                "access_token": access.token,
                "refresh_token": refresh.token,
                "scope": " ".join(scopes),
                "token_type": "Bearer",
                "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
            }
        )

    if grant_type == "password":
        username = str(data.get("username") or "")
        password = str(data.get("password") or "")
        user = verify_credentials(ctx, username, password)
        if user is None:
            return _oauth_error_response(OAuthError("access_denied", "Invalid username or password.", 401))
        scope_str = str(data.get("scope") or DEFAULT_SCOPE)
        scopes = [s for s in scope_str.split() if s] or [DEFAULT_SCOPE]
        access = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=user["sys_id"],
            scopes=scopes,
            ttl=ACCESS_TOKEN_TTL,
            app_only=False,
        )
        refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=user["sys_id"],
            scopes=scopes,
            ttl=REFRESH_TOKEN_TTL,
            app_only=False,
        )
        return JSONResponse(
            {
                "access_token": access.token,
                "refresh_token": refresh.token,
                "scope": " ".join(scopes),
                "token_type": "Bearer",
                "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
            }
        )

    if grant_type == "client_credentials":
        scope_str = str(data.get("scope") or DEFAULT_SCOPE)
        scopes = [s for s in scope_str.split() if s] or [DEFAULT_SCOPE]
        access = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=None,
            scopes=scopes,
            ttl=ACCESS_TOKEN_TTL,
            app_only=True,
        )
        return JSONResponse(
            {
                "access_token": access.token,
                "scope": " ".join(scopes),
                "token_type": "Bearer",
                "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
            }
        )

    if grant_type == "refresh_token":
        refresh_tok = str(data.get("refresh_token") or "")
        grant = ctx.tokens.resolve(refresh_tok, "refresh")
        if grant is None or grant.client_id != client_id:
            return _oauth_error_response(
                OAuthError("invalid_grant", "Refresh token is invalid or expired.", 400)
            )
        ctx.tokens.revoke(refresh_tok)
        scopes = grant.scopes or [DEFAULT_SCOPE]
        access = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=grant.user_id,
            scopes=scopes,
            ttl=ACCESS_TOKEN_TTL,
            app_only=grant.app_only,
        )
        new_refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=grant.user_id,
            scopes=scopes,
            ttl=REFRESH_TOKEN_TTL,
            app_only=grant.app_only,
        )
        return JSONResponse(
            {
                "access_token": access.token,
                "refresh_token": new_refresh.token,
                "scope": " ".join(scopes),
                "token_type": "Bearer",
                "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
            }
        )

    return _oauth_error_response(
        OAuthError(
            "unsupported_grant_type",
            f"Unsupported grant_type '{grant_type}'.",
            400,
        )
    )
