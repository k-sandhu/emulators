"""Authentication, OAuth 2.0 / OIDC endpoints, scopes, and channel-level authorization."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from emulators.core.auth import (
    Grant,
    OAuthError,
    basic_credentials,
    bearer_token,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.provider import ProviderContext, external_base, url_for_host
from emulators.core.store import Record
from emulators.world.model import Person

from .common import (
    ALL_SCOPES,
    DEFAULT_CHANNEL_ID,
    MERCHANT_CHANNEL_IDS,
    OIDC_SCOPES,
    fail,
)


@dataclass(frozen=True)
class AuthContext:
    """Resolved caller identity, scopes, and channel permissions for one request."""

    is_admin: bool
    user_id: str | None
    actor: str
    scopes: tuple[str, ...]
    explicit_scopes: bool
    default_channel_id: int
    header_channel_id: int | None

    def require_scope(self, *wanted: str) -> None:
        if self.explicit_scopes and not any(scope in self.scopes for scope in wanted):
            raise fail(
                403,
                f"Insufficient scope: requires one of {', '.join(wanted)}.",
                code="InsufficientScope",
            )

    def require_inventory_write(self) -> None:
        """Inventory adjustments/transfers/cycle-counts require admin/app/PAT or explicit inventory_write."""
        if self.explicit_scopes:
            if "inventory_write" not in self.scopes:
                raise fail(
                    403,
                    "Insufficient scope: requires inventory_write.",
                    code="InsufficientScope",
                )
            return
        if not self.is_admin:
            raise fail(
                403,
                "Delegated non-admin users require explicit inventory_write scope for inventory mutations.",
                code="Forbidden",
            )

    def check_channel_access(
        self,
        channel_id: int | None,
        *,
        allow_merchant_read: bool = False,
    ) -> None:
        if self.is_admin:
            return
        if channel_id == self.default_channel_id:
            return
        if allow_merchant_read and channel_id in MERCHANT_CHANNEL_IDS:
            return
        raise fail(
            403,
            f"Access denied to channel {channel_id}.",
            code="ChannelAccessDenied",
        )


def _user_channel_id(person: Person) -> int:
    """Deterministic channel id for a delegated non-admin employee (e.g. p018 -> 2018)."""
    digits = "".join(ch for ch in person.id if ch.isdigit())
    num = int(digits) if digits else 1
    return 2000 + num


def ensure_user_channel(ctx: ProviderContext, person: Person) -> Record:
    """Ensure a dedicated write-enabled channel exists for a delegated non-admin employee."""
    cid = _user_channel_id(person)
    coll = ctx.store.collection("channels")
    existing = coll.get(str(cid))
    if existing is not None:
        return existing
    record = {
        "id": cid,
        "name": f"{person.display_name} Workspace",
        "application_name": "Halcyon Direct",
        "scopes": list(ALL_SCOPES),
        "write_enabled": True,
        "_owner_user": person.id,
        "_is_merchant_channel": False,
    }
    return coll.put(record)


def _find_employee(ctx: ProviderContext, identifier: str) -> Person | None:
    low = identifier.lower()
    for person in ctx.world.active_employees:
        if person.id.lower() == low or person.email.lower() == low:
            return person
    return None


def _parse_header_channel_id(request: Request) -> int | None:
    raw = request.headers.get("shipbob_channel_id")
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise fail(400, f"Invalid shipbob_channel_id header: {raw!r}.") from exc


def authenticate(request: Request, ctx: ProviderContext) -> AuthContext:
    """Validate PAT or OAuth/control-plane Bearer token and build ``AuthContext``."""
    token = bearer_token(request)
    if not token:
        raise fail(401, "Missing or invalid Authorization Bearer token.", code="Unauthorized")

    header_channel_id = _parse_header_channel_id(request)
    expected_pat = ctx.setting("API_KEY", "sb_pat_local")
    if expected_pat and token == expected_pat:
        return AuthContext(
            is_admin=True,
            user_id=None,
            actor="pat",
            scopes=ALL_SCOPES,
            explicit_scopes=False,
            default_channel_id=DEFAULT_CHANNEL_ID,
            header_channel_id=header_channel_id,
        )

    grant = ctx.tokens.resolve(token, "access")
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise fail(401, "Access token has expired.", code="TokenExpired")
        raise fail(401, "Invalid or revoked access token.", code="Unauthorized")

    explicit = bool(grant.extra.get("explicit_scopes", bool(grant.scopes)))
    scopes = tuple(grant.scopes)

    if grant.app_only or not grant.user_id:
        return AuthContext(
            is_admin=True,
            user_id=None,
            actor=f"app:{grant.client_id}",
            scopes=scopes,
            explicit_scopes=explicit,
            default_channel_id=int(grant.extra.get("channel_id") or DEFAULT_CHANNEL_ID),
            header_channel_id=header_channel_id,
        )

    person = _find_employee(ctx, grant.user_id)
    if person is None:
        raise fail(403, "Token user is not an active employee.", code="Forbidden")

    if person.is_admin:
        return AuthContext(
            is_admin=True,
            user_id=person.id,
            actor=person.email,
            scopes=scopes,
            explicit_scopes=explicit,
            default_channel_id=int(grant.extra.get("channel_id") or DEFAULT_CHANNEL_ID),
            header_channel_id=header_channel_id,
        )

    user_chan = ensure_user_channel(ctx, person)
    return AuthContext(
        is_admin=False,
        user_id=person.id,
        actor=person.email,
        scopes=scopes,
        explicit_scopes=explicit,
        default_channel_id=int(user_chan["id"]),
        header_channel_id=header_channel_id,
    )


def resolve_channel(ctx: ProviderContext, auth: AuthContext, *, write: bool = False) -> Record:
    """Resolve and validate the target channel from ``shipbob_channel_id`` header or default."""
    cid = auth.header_channel_id if auth.header_channel_id is not None else auth.default_channel_id
    channel = ctx.store.collection("channels").get(str(cid))
    if channel is None:
        raise fail(404, f"Channel {cid} was not found.", code="ChannelNotFound")
    auth.check_channel_access(cid)
    if write and not channel.get("write_enabled", False):
        raise fail(
            403,
            f"Channel {cid} ({channel['name']}) is not write-enabled.",
            code="ChannelNotWriteEnabled",
        )
    return channel


def filter_channel_id(ctx: ProviderContext, auth: AuthContext) -> int | None:
    """Return channel ID to filter list endpoints by, or None for merchant-wide admin listing."""
    if auth.header_channel_id is not None:
        channel = resolve_channel(ctx, auth, write=False)
        return int(channel["id"])
    if not auth.is_admin:
        return auth.default_channel_id
    return None


async def _form_params(request: Request) -> dict[str, str]:
    ctype = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if ctype != "application/x-www-form-urlencoded":
        raise OAuthError("invalid_request", "Token requests must use application/x-www-form-urlencoded.")
    try:
        form = await request.form()
    except (ValueError, UnicodeDecodeError) as exc:
        raise OAuthError("invalid_request", "Invalid form body.") from exc
    return {k: str(v) for k, v in form.items()}


def _issue_oauth_tokens(
    ctx: ProviderContext,
    *,
    client_id: str,
    user_id: str | None,
    scopes: list[str],
    app_only: bool,
    explicit_scopes: bool,
    ttl: int = 3600,
    nonce: str | None = None,
    issue_refresh: bool = True,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = ctx.clock.timestamp()
    metadata = dict(extra or {})
    metadata["explicit_scopes"] = explicit_scopes
    claims: dict[str, Any] = {
        "iss": "https://auth.shipbob.com",
        "aud": "https://api.shipbob.com",
        "nbf": now,
        "iat": now,
        "exp": now + ttl,
        "jti": ctx.ids.guid(),
        "client_id": client_id,
        "sub": user_id or client_id,
        "scope": scopes,
    }
    token = ctx.signing_key.sign(claims)
    ctx.tokens.issue_access(
        client_id=client_id,
        user_id=user_id,
        scopes=scopes,
        ttl=timedelta(seconds=ttl if ttl > 0 else -1),
        app_only=app_only,
        token=token,
        extra=metadata,
    )
    result: dict[str, Any] = {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": ttl,
        "scope": " ".join(scopes),
    }
    if issue_refresh and not app_only:
        refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=user_id,
            scopes=scopes,
            ttl=timedelta(days=30),
            extra=metadata,
        )
        result["refresh_token"] = refresh.token
    if not app_only and user_id and "openid" in scopes:
        person = _find_employee(ctx, user_id)
        if person is not None:
            id_claims: dict[str, Any] = {
                "iss": "https://auth.shipbob.com",
                "aud": client_id,
                "iat": now,
                "exp": now + ttl,
                "sub": person.id,
                "name": person.display_name,
                "given_name": person.first_name,
                "family_name": person.last_name,
                "email": person.email,
                "email_verified": True,
            }
            if nonce:
                id_claims["nonce"] = nonce
            result["id_token"] = ctx.signing_key.sign(id_claims)
    return result


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint an access token via ``POST /_emulator/tokens`` for PAT/app/user testing."""
    user = payload.get("user")
    has_explicit_scopes = "scopes" in payload and payload["scopes"] is not None and len(payload["scopes"]) > 0
    raw_scopes = payload.get("scopes") or []
    if not isinstance(raw_scopes, list) or any(not isinstance(s, str) for s in raw_scopes):
        raise fail(400, "scopes must be a list of strings.")
    client_id = str(payload.get("client_id") or "emulator-client")
    try:
        ttl = int(payload.get("expires_in", 3600))
    except (TypeError, ValueError) as exc:
        raise fail(400, "expires_in must be an integer.") from exc

    resolved_user: str | None = None
    if user is not None:
        if not isinstance(user, str):
            raise fail(400, "user must be an employee id or email string.")
        person = _find_employee(ctx, user)
        if person is None:
            raise fail(403, f"Unknown or inactive employee: {user!r}.")
        resolved_user = person.id

    app_only = bool(payload.get("app_only", resolved_user is None))
    if app_only:
        resolved_user = None

    extra: dict[str, Any] = {}
    if "channel_id" in payload and payload["channel_id"] is not None:
        extra["channel_id"] = int(payload["channel_id"])

    return _issue_oauth_tokens(
        ctx,
        client_id=client_id,
        user_id=resolved_user,
        scopes=list(raw_scopes),
        app_only=app_only,
        explicit_scopes=has_explicit_scopes,
        ttl=ttl,
        issue_refresh=False,
        extra=extra,
    )


def build_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount ShipBob OAuth 2.0 / OIDC endpoints (``auth.shipbob.com``)."""

    @app.get("/connect/authorize")
    async def authorize(request: Request) -> Response:
        q = request.query_params
        client_id = q.get("client_id")
        redirect_uri = q.get("redirect_uri")
        response_type = q.get("response_type")
        if not client_id or not redirect_uri or response_type != "code":
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "error_description": "Missing client_id, redirect_uri or response_type=code.",
                },
                status_code=400,
            )
        try:
            client = ctx.tokens.authenticate_client(client_id, None, require_secret=False)
        except OAuthError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description}, status_code=exc.status
            )

        if client["redirect_uris"] and redirect_uri not in client["redirect_uris"]:
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid redirect_uri."},
                status_code=400,
            )

        challenge = q.get("code_challenge")
        challenge_method = q.get("code_challenge_method")
        if challenge_method and challenge_method not in ("S256", "plain"):
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Unsupported code_challenge_method."},
                status_code=400,
            )
        if challenge_method and not challenge:
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "error_description": "code_challenge is required with code_challenge_method.",
                },
                status_code=400,
            )

        raw_scope = q.get("scope", "").strip()
        scopes = raw_scope.split() if raw_scope else list(ALL_SCOPES)
        explicit_scopes = bool(raw_scope)
        hint = q.get("login_hint")
        if not hint:
            base_url = external_base(request) + "/connect/authorize"
            query_str = str(request.query_params)
            action_base = f"{base_url}?{query_str}" if query_str else base_url
            return HTMLResponse(
                render_account_picker(
                    provider_title="ShipBob",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=[
                        {"display_name": p.display_name, "email": p.email, "login_hint": p.email}
                        for p in ctx.world.active_employees
                    ],
                    action_base=action_base,
                )
            )

        person = _find_employee(ctx, hint)
        if person is None:
            return RedirectResponse(
                redirect_with_params(redirect_uri, {"error": "access_denied", "state": q.get("state")}),
                status_code=302,
            )

        code_grant: Grant = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=person.id,
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=(challenge_method or "plain") if challenge else None,
            nonce=q.get("nonce"),
            extra={
                "explicit_scopes": explicit_scopes,
                "pkce": challenge is not None,
                "channel_id": int(q["channel_id"]) if q.get("channel_id", "").isdigit() else None,
            },
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code_grant.token, "state": q.get("state")}),
            status_code=302,
        )

    @app.post("/connect/token")
    async def token(request: Request) -> Response:
        try:
            form = await _form_params(request)
            basic = basic_credentials(request)
            client_id, client_secret = basic if basic else (form.get("client_id"), form.get("client_secret"))
            grant_type = form.get("grant_type")

            code_grant = ctx.tokens.resolve(form.get("code"), "code")
            refresh_grant = ctx.tokens.resolve(form.get("refresh_token"), "refresh")
            public_pkce = (
                grant_type == "authorization_code"
                and code_grant is not None
                and code_grant.code_challenge is not None
            ) or (
                grant_type == "refresh_token"
                and refresh_grant is not None
                and bool(refresh_grant.extra.get("pkce"))
            )
            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=not public_pkce)

            if grant_type == "authorization_code":
                redeemed = ctx.tokens.redeem_code(
                    form.get("code"),
                    client_id=client_id,
                    redirect_uri=form.get("redirect_uri"),
                    code_verifier=form.get("code_verifier"),
                )
                result = _issue_oauth_tokens(
                    ctx,
                    client_id=redeemed.client_id,
                    user_id=redeemed.user_id,
                    scopes=redeemed.scopes,
                    app_only=False,
                    explicit_scopes=bool(redeemed.extra.get("explicit_scopes", bool(redeemed.scopes))),
                    nonce=redeemed.nonce,
                    issue_refresh=True,
                    extra={
                        "pkce": bool(redeemed.extra.get("pkce")),
                        "channel_id": redeemed.extra.get("channel_id"),
                    },
                )
            elif grant_type == "refresh_token":
                if refresh_grant is None or refresh_grant.client_id != client_id:
                    raise OAuthError("invalid_grant", "The refresh token is invalid, revoked or expired.")
                ctx.tokens.revoke(refresh_grant.token)
                result = _issue_oauth_tokens(
                    ctx,
                    client_id=refresh_grant.client_id,
                    user_id=refresh_grant.user_id,
                    scopes=refresh_grant.scopes,
                    app_only=False,
                    explicit_scopes=bool(
                        refresh_grant.extra.get("explicit_scopes", bool(refresh_grant.scopes))
                    ),
                    issue_refresh=True,
                    extra={
                        "pkce": bool(refresh_grant.extra.get("pkce")),
                        "channel_id": refresh_grant.extra.get("channel_id"),
                    },
                )
            elif grant_type == "client_credentials":
                raw_scope = form.get("scope", "").strip()
                scopes = raw_scope.split() if raw_scope else list(ALL_SCOPES)
                result = _issue_oauth_tokens(
                    ctx,
                    client_id=str(client_id),
                    user_id=None,
                    scopes=scopes,
                    app_only=True,
                    explicit_scopes=bool(raw_scope),
                    issue_refresh=False,
                )
            else:
                raise OAuthError("unsupported_grant_type", f"Unsupported grant_type: {grant_type!r}.")
        except OAuthError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description},
                status_code=exc.status,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    @app.post("/connect/revocation")
    async def revoke(request: Request) -> Response:
        try:
            form = await _form_params(request)
            basic = basic_credentials(request)
            client_id, client_secret = basic if basic else (form.get("client_id"), form.get("client_secret"))
            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=False)
        except OAuthError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description}, status_code=exc.status
            )
        tok = form.get("token")
        if tok:
            ctx.tokens.revoke(tok)
        return Response(status_code=200)

    @app.get("/.well-known/openid-configuration")
    async def openid_configuration(request: Request) -> dict[str, Any]:
        return {
            "issuer": "https://auth.shipbob.com",
            "authorization_endpoint": url_for_host(request, ctx, "auth.shipbob.com", "/connect/authorize"),
            "token_endpoint": url_for_host(request, ctx, "auth.shipbob.com", "/connect/token"),
            "revocation_endpoint": url_for_host(request, ctx, "auth.shipbob.com", "/connect/revocation"),
            "jwks_uri": url_for_host(request, ctx, "auth.shipbob.com", "/.well-known/jwks.json"),
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": list(OIDC_SCOPES),
            "code_challenge_methods_supported": ["S256", "plain"],
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post", "none"],
        }

    @app.get("/.well-known/jwks.json")
    @app.get("/.well-known/openid-configuration/jwks")
    async def jwks() -> dict[str, Any]:
        return ctx.signing_key.jwks()
