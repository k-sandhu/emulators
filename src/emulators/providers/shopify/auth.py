"""Shopify Admin API authentication, OAuth 2.0 flow, control-plane tokens, and RBAC/scope enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from emulators.core.auth import (
    Grant,
    OAuthError,
    bearer_token,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.provider import ProviderContext, external_base
from emulators.core.webhooks import hmac_sha256_hex
from emulators.world.model import Person

from .common import (
    ALL_SCOPES,
    DEFAULT_ACCESS_TOKEN,
    DEFAULT_CLIENT_SECRET,
    READ_SCOPES,
    SHOP_DOMAIN,
    fail,
)

# In Shopify, granting a write_<resource> scope implicitly grants read_<resource>.
_IMPLIED_SCOPES: dict[str, tuple[str, ...]] = {
    "write_products": ("read_products",),
    "write_inventory": ("read_inventory", "read_locations"),
    "read_inventory": ("read_locations",),
    "write_customers": ("read_customers",),
    "write_orders": ("read_orders", "read_fulfillments", "write_fulfillments"),
    "read_orders": ("read_fulfillments",),
    "write_draft_orders": ("read_draft_orders",),
    "write_fulfillments": ("read_fulfillments",),
    "write_webhooks": ("read_webhooks",),
}


def _expand_scopes(scopes: list[str] | tuple[str, ...]) -> frozenset[str]:
    expanded: set[str] = set()
    for scope in scopes:
        s = scope.strip()
        if not s:
            continue
        expanded.add(s)
        for implied in _IMPLIED_SCOPES.get(s, ()):
            expanded.add(implied)
    return frozenset(expanded)


def _parse_scope_param(raw: Any) -> list[str]:
    """Parse Shopify comma-separated or space-separated scopes into a clean list."""
    if raw is None:
        return []
    if isinstance(raw, list):
        out: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise fail(400, "scopes must be strings.")
            for part in item.replace(",", " ").split():
                if part:
                    out.append(part)
        return list(dict.fromkeys(out))
    if isinstance(raw, str):
        parts = [p for p in raw.replace(",", " ").split() if p]
        return list(dict.fromkeys(parts))
    raise fail(400, "scopes must be a list of strings or a comma-separated string.")


@dataclass(frozen=True)
class AuthContext:
    """Resolved caller identity, admin privilege, and effective scopes for one request."""

    is_admin: bool
    user_id: str | None
    actor: str
    scopes: frozenset[str]
    explicit_scopes: bool

    def require_scope(self, *wanted: str) -> None:
        """Enforce Shopify scope and RBAC checks.

        - Admin/app tokens without explicit scopes have full access.
        - Delegated non-admin employees without explicit scopes are read-only.
        - Any token with explicit scopes is restricted to those scopes (plus Shopify's
          standard write -> read implications).
        """
        if not self.explicit_scopes and self.is_admin:
            return
        effective = self.scopes
        if any(scope in effective for scope in wanted):
            return
        needed = wanted[0] if wanted else "required"
        raise fail(
            403,
            f"[API] This action requires merchant approval for {needed} scope.",
        )


def _find_employee(ctx: ProviderContext, identifier: str) -> Person | None:
    low = identifier.lower()
    for person in ctx.world.active_employees:
        if person.id.lower() == low or person.email.lower() == low:
            return person
    return None


def _extract_token(request: Request) -> str | None:
    shopify_hdr = request.headers.get("x-shopify-access-token")
    if shopify_hdr and shopify_hdr.strip():
        return shopify_hdr.strip()
    return bearer_token(request)


def authenticate(request: Request, ctx: ProviderContext) -> AuthContext:
    """Validate ``X-Shopify-Access-Token`` or ``Authorization: Bearer`` and return :class:`AuthContext`."""
    token = _extract_token(request)
    if not token:
        raise fail(
            401,
            "[API] Invalid API key or access token (unrecognized login or wrong password)",
        )

    expected_static = ctx.setting("ACCESS_TOKEN", DEFAULT_ACCESS_TOKEN)
    if expected_static and token == expected_static:
        return AuthContext(
            is_admin=True,
            user_id=None,
            actor="admin:static_token",
            scopes=_expand_scopes(ALL_SCOPES),
            explicit_scopes=False,
        )

    grant = ctx.tokens.resolve(token, "access")
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise fail(401, "[API] Invalid API key or access token (token expired)")
        raise fail(
            401,
            "[API] Invalid API key or access token (unrecognized login or wrong password)",
        )

    explicit = bool(grant.extra.get("explicit_scopes", bool(grant.scopes)))

    if grant.app_only or not grant.user_id:
        scopes = _expand_scopes(grant.scopes) if explicit else _expand_scopes(ALL_SCOPES)
        return AuthContext(
            is_admin=True,
            user_id=None,
            actor=f"app:{grant.client_id}",
            scopes=scopes,
            explicit_scopes=explicit,
        )

    person = _find_employee(ctx, grant.user_id)
    if person is None:
        raise fail(403, "[API] Token user is not an active employee.")

    if person.is_admin:
        scopes = _expand_scopes(grant.scopes) if explicit else _expand_scopes(ALL_SCOPES)
        return AuthContext(
            is_admin=True,
            user_id=person.id,
            actor=person.email,
            scopes=scopes,
            explicit_scopes=explicit,
        )

    # Delegated non-admin employee: read-only by default unless write scope explicitly granted.
    scopes = _expand_scopes(grant.scopes) if explicit else _expand_scopes(READ_SCOPES)
    return AuthContext(
        is_admin=False,
        user_id=person.id,
        actor=person.email,
        scopes=scopes,
        explicit_scopes=True,
    )


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Shopify access token via ``POST /_emulator/tokens``."""
    user = payload.get("user")
    raw_scopes = _parse_scope_param(payload.get("scopes"))
    has_explicit_scopes = len(raw_scopes) > 0
    client_id = str(payload.get("client_id") or "emulator-client")
    try:
        ttl = int(payload.get("expires_in", 3600))
    except (TypeError, ValueError) as exc:
        raise fail(400, "expires_in must be an integer.") from exc

    resolved_user: str | None = None
    is_admin_user = False
    if user is not None:
        if not isinstance(user, str):
            raise fail(400, "user must be an employee id or email string.")
        person = _find_employee(ctx, user)
        if person is None:
            raise fail(403, f"Unknown or inactive employee: {user!r}.")
        resolved_user = person.id
        is_admin_user = person.is_admin

    app_only = bool(payload.get("app_only", resolved_user is None))
    if app_only:
        resolved_user = None

    prefix = "shpat_" if (app_only or is_admin_user) else "shpua_"
    grant = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=resolved_user,
        scopes=raw_scopes,
        ttl=timedelta(seconds=ttl if ttl > 0 else -1),
        app_only=app_only,
        prefix=prefix,
        length=32,
        extra={"explicit_scopes": has_explicit_scopes},
    )
    effective_scope_str = ",".join(
        raw_scopes if has_explicit_scopes else (ALL_SCOPES if (app_only or is_admin_user) else READ_SCOPES)
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": ttl,
        "scope": effective_scope_str,
    }


async def _parse_token_body(request: Request) -> dict[str, str]:
    """Shopify ``/admin/oauth/access_token`` accepts both JSON and form-encoded bodies."""
    ctype = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if ctype == "application/json":
        try:
            data = await request.json()
        except ValueError as exc:
            raise OAuthError("invalid_request", "Invalid JSON body.") from exc
        if not isinstance(data, dict):
            raise OAuthError("invalid_request", "JSON body must be an object.")
        return {str(k): str(v) for k, v in data.items() if v is not None}
    try:
        form = await request.form()
    except (ValueError, UnicodeDecodeError) as exc:
        raise OAuthError("invalid_request", "Invalid form body.") from exc
    return {str(k): str(v) for k, v in form.items()}


def _user_numeric_id(person: Person) -> int:
    digits = "".join(ch for ch in person.id if ch.isdigit())
    return 900000 + (int(digits) if digits else 1)


def build_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount Shopify OAuth 2.0 endpoints (``/admin/oauth/authorize`` and ``/admin/oauth/access_token``)."""

    @app.get("/admin/oauth/authorize")
    async def authorize(request: Request) -> Response:
        q = request.query_params
        client_id = q.get("client_id")
        redirect_uri = q.get("redirect_uri")
        if not client_id or not redirect_uri:
            return JSONResponse(
                {"errors": "Missing required client_id or redirect_uri parameter."},
                status_code=400,
            )
        try:
            client = ctx.tokens.authenticate_client(client_id, None, require_secret=False)
        except OAuthError as exc:
            return JSONResponse({"errors": exc.description}, status_code=exc.status)

        if client["redirect_uris"] and redirect_uri not in client["redirect_uris"]:
            return JSONResponse({"errors": "Invalid redirect_uri."}, status_code=400)

        raw_scope = q.get("scope", "").strip()
        scopes = _parse_scope_param(raw_scope) if raw_scope else list(ALL_SCOPES)
        explicit_scopes = bool(raw_scope)
        grant_options = q.getlist("grant_options[]")
        per_user = "per-user" in grant_options

        hint = q.get("login_hint")
        if not hint:
            base_url = external_base(request) + "/admin/oauth/authorize"
            query_str = str(request.query_params)
            action_base = f"{base_url}?{query_str}" if query_str else base_url
            return HTMLResponse(
                render_account_picker(
                    provider_title="Shopify Admin",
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
            extra={
                "explicit_scopes": explicit_scopes,
                "per_user": per_user,
            },
        )
        shop_rec = ctx.store.collection("shop").get("shop")
        shop_domain = str(shop_rec["myshopify_domain"]) if shop_rec else SHOP_DOMAIN
        params: dict[str, str] = {
            "code": code_grant.token,
            "shop": shop_domain,
            "timestamp": str(ctx.clock.timestamp()),
        }
        if q.get("state"):
            params["state"] = q["state"]
        signing_secret = str(client.get("client_secret") or DEFAULT_CLIENT_SECRET)
        sorted_msg = urlencode(sorted(params.items()))
        params["hmac"] = hmac_sha256_hex(signing_secret, sorted_msg)
        return RedirectResponse(redirect_with_params(redirect_uri, params), status_code=302)

    @app.post("/admin/oauth/access_token")
    async def access_token(request: Request) -> Response:
        try:
            body = await _parse_token_body(request)
            client_id = body.get("client_id")
            client_secret = body.get("client_secret")
            code = body.get("code")
            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=True)
            redeemed = ctx.tokens.redeem_code(
                code,
                client_id=client_id,
                redirect_uri=None,
                code_verifier=None,
            )
        except OAuthError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description},
                status_code=exc.status,
                headers={"Cache-Control": "no-store"},
            )

        per_user = bool(redeemed.extra.get("per_user", False))
        explicit_scopes = bool(redeemed.extra.get("explicit_scopes", bool(redeemed.scopes)))
        person = _find_employee(ctx, redeemed.user_id) if redeemed.user_id else None

        # Offline OAuth access tokens (default Shopify mode) act as app-level tokens when
        # granted by an admin or without per-user flag; per-user tokens stay bound to the user.
        is_app_token = (not per_user) and (person is None or person.is_admin)
        ttl = timedelta(hours=24) if per_user else None
        prefix = "shpua_" if per_user else "shpat_"
        grant = ctx.tokens.issue_access(
            client_id=redeemed.client_id,
            user_id=None if is_app_token else redeemed.user_id,
            scopes=redeemed.scopes,
            ttl=ttl,
            app_only=is_app_token,
            prefix=prefix,
            length=32,
            extra={"explicit_scopes": explicit_scopes},
        )
        scope_str = ",".join(redeemed.scopes)
        payload: dict[str, Any] = {
            "access_token": grant.token,
            "scope": scope_str,
        }
        if per_user and person is not None:
            payload["expires_in"] = 86400
            payload["associated_user_scope"] = scope_str
            payload["associated_user"] = {
                "id": _user_numeric_id(person),
                "first_name": person.first_name,
                "last_name": person.last_name,
                "email": person.email,
                "account_owner": person.is_admin,
                "locale": person.locale,
                "collaborator": False,
                "email_verified": True,
            }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})
