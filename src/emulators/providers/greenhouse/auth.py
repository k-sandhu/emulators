"""Greenhouse Harvest API v1 authentication (HTTP Basic API key + Bearer) and ``On-Behalf-Of``."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.greenhouse import common as c

ACCESS_TTL_SECONDS = 3600
_WWW_AUTH = {"WWW-Authenticate": 'Basic realm="Greenhouse Harvest API"'}


def authenticate(request: Request, ctx: ProviderContext) -> c.AuthContext:
    """Authenticate a Harvest API request via HTTP Basic ``<api_key>:`` or OAuth Bearer token.

    Returns HTTP 401 with Greenhouse Harvest error envelope when missing, invalid, or expired.
    """
    basic = basic_credentials(request)
    if basic is not None:
        api_key, password = basic
        expected = ctx.setting("API_KEY", c.DEFAULT_API_KEY)
        if api_key and expected and api_key == expected and password == "":
            admin = c.default_admin_user(ctx)
            if admin is None:
                raise c.gh_error(401, "Invalid Basic Auth credentials.", headers=_WWW_AUTH)
            return c.AuthContext(user=admin, is_site_admin=True, via_api_key=True)
        # Also allow minted tokens used as HTTP Basic username for flexibility
        grant = ctx.tokens.resolve(api_key) if api_key else None
        if grant is not None and password == "":
            return _context_from_grant(ctx, grant)
        raise c.gh_error(401, "Invalid Basic Auth credentials.", headers=_WWW_AUTH)

    token = bearer_token(request)
    if token is not None:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            raise c.gh_error(401, "Invalid or expired Bearer token.", headers=_WWW_AUTH)
        return _context_from_grant(ctx, grant)

    raise c.gh_error(401, "Missing authorization credentials.", headers=_WWW_AUTH)


def _context_from_grant(ctx: ProviderContext, grant: Any) -> c.AuthContext:
    if grant.app_only and not grant.user_id:
        admin = c.default_admin_user(ctx)
        if admin is None:
            raise c.gh_error(401, "Invalid token.", headers=_WWW_AUTH)
        return c.AuthContext(user=admin, is_site_admin=True, via_api_key=False)
    user = c.resolve_user(ctx, grant.user_id)
    if user is None:
        raise c.gh_error(401, "User associated with token does not exist.", headers=_WWW_AUTH)
    is_admin = bool(user.get("site_admin")) or bool(grant.app_only)
    return c.AuthContext(user=user, is_site_admin=is_admin, via_api_key=False)


def resolve_on_behalf_of(request: Request, ctx: ProviderContext, auth: c.AuthContext) -> Record:
    """Resolve Greenhouse's ``On-Behalf-Of: <greenhouse_user_id>`` audit header on write operations.

    Site Admins and Harvest API-key callers may act on behalf of any active user (HTTP 400 if
    missing or disabled). Delegated non-admin users may only specify their own user ID (HTTP 403
    otherwise). When omitted, defaults to the authenticated principal's user record.
    """
    raw = request.headers.get("on-behalf-of")
    if raw is None or raw.strip() == "":
        return auth.user
    uid = c.parse_int_id(raw, field="On-Behalf-Of")
    if not (auth.is_site_admin or auth.via_api_key) and uid != int(auth.user["id"]):
        raise c.gh_error(
            403,
            "Forbidden: delegated users may only set On-Behalf-Of to their own user ID.",
            field="On-Behalf-Of",
        )
    target = ctx.store["users"].get(str(uid))
    if target is None:
        raise c.gh_error(
            400,
            f"Invalid On-Behalf-Of header: user {uid} does not exist.",
            field="On-Behalf-Of",
        )
    if target.get("disabled"):
        raise c.gh_error(
            400,
            f"Invalid On-Behalf-Of header: user {uid} is disabled.",
            field="On-Behalf-Of",
        )
    return target


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Control-plane ``POST /_emulator/tokens`` handler for Greenhouse Harvest Bearer tokens."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    if raw_user is not None:
        user = c.resolve_user(ctx, raw_user)
        if user is None:
            raise c.gh_error(400, f"Unknown Greenhouse user '{raw_user}'.", field="user")
        user_id: str | None = str(user.get("_world_id") or user["id"])
    else:
        user = c.default_admin_user(ctx)
        user_id = None if app_only else (str(user.get("_world_id") or user["id"]) if user else None)

    expires_in = int(payload.get("expires_in", ACCESS_TTL_SECONDS))
    scopes = list(payload.get("scopes") or ["harvest:all"])
    client_id = str(payload.get("client_id") or "greenhouse-emulator-client")
    grant = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=user_id,
        scopes=scopes,
        ttl=timedelta(seconds=expires_in),
        app_only=app_only and raw_user is None,
        prefix="gh_tok_",
    )
    out: dict[str, Any] = {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "app_only": grant.app_only,
    }
    if user is not None:
        out["user_id"] = user["id"]
        out["world_user_id"] = user.get("_world_id")
    return out
