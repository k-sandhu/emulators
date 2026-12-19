"""Gusto OAuth 2.0 endpoints (``/oauth/authorize``, ``/oauth/token``) and ``/v1/token_info``."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from emulators.core.auth import (
    OAuthError,
    basic_credentials,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext
from emulators.providers.gusto import common as c

ACCESS_TTL_SECONDS = 7200  # 2 hours, matching real Gusto OAuth access tokens


def _parse_scopes(raw: Any) -> list[str]:
    if raw is None:
        return list(c.DEFAULT_SCOPES)
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    text = str(raw).replace(",", " ")
    return [part for part in text.split() if part]


def _oauth_error_response(exc: OAuthError) -> JSONResponse:
    return JSONResponse(
        {"error": exc.error, "error_description": exc.description},
        status_code=exc.status,
    )


async def _extract_oauth_params(request: Request) -> dict[str, str]:
    """Read OAuth parameters from query string, form body, or JSON body."""
    params: dict[str, str] = {k: v for k, v in request.query_params.items()}
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype == "application/x-www-form-urlencoded":
        form = await request.form()
        for k, v in form.items():
            if isinstance(v, str):
                params[k] = v
    elif ctype == "application/json":
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if isinstance(body, dict):
            for k, v in body.items():
                if v is not None:
                    params[str(k)] = str(v)
    return params


def _issue_token_pair(
    ctx: ProviderContext,
    *,
    client_id: str,
    user_world_id: str | None,
    scopes: list[str],
    app_only: bool = False,
    include_refresh: bool = True,
) -> dict[str, Any]:
    if not app_only:
        if not user_world_id:
            raise OAuthError("invalid_grant", "Associated employee account no longer exists.", 400)
        emp = c.resolve_employee(ctx, user_world_id)
        if emp is None:
            raise OAuthError("invalid_grant", "Associated employee account no longer exists.", 400)
        if emp.get("terminated"):
            raise OAuthError("invalid_grant", "Associated employee account is terminated.", 400)
        resolved_user = emp.get("_world_id") or emp["uuid"]
    else:
        resolved_user = None

    access = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=resolved_user,
        scopes=scopes,
        ttl=timedelta(seconds=ACCESS_TTL_SECONDS),
        app_only=app_only,
        prefix="gusto_at_",
    )
    payload: dict[str, Any] = {
        "access_token": access.token,
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL_SECONDS,
        "scope": " ".join(scopes),
        "created_at": ctx.clock.timestamp(),
    }
    if include_refresh:
        refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=resolved_user,
            scopes=scopes,
            ttl=timedelta(days=180),
            app_only=app_only,
            prefix="gusto_rt_",
        )
        payload["refresh_token"] = refresh.token
    return payload


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Control-plane ``POST /_emulator/tokens`` handler for Gusto Bearer tokens."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    raw_expires = payload.get("expires_in", ACCESS_TTL_SECONDS)
    if isinstance(raw_expires, bool):
        raise c.gusto_error(400, "expires_in must be an integer.")
    try:
        expires_in = int(raw_expires)
    except (TypeError, ValueError) as exc:
        raise c.gusto_error(400, "expires_in must be an integer.") from exc
    raw_scopes = payload.get("scopes")
    if raw_scopes is not None and not isinstance(raw_scopes, (str, list)):
        raise c.gusto_error(400, "scopes must be a string or list of strings.")
    scopes = _parse_scopes(raw_scopes)
    client_id = str(payload.get("client_id") or c.DEFAULT_CLIENT_ID)

    if app_only and raw_user is None:
        grant = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=None,
            scopes=scopes,
            ttl=timedelta(seconds=expires_in),
            app_only=True,
            prefix="gusto_at_",
        )
        return {
            "access_token": grant.token,
            "token_type": "Bearer",
            "expires_in": expires_in,
            "scope": " ".join(scopes),
            "created_at": ctx.clock.timestamp(),
            "app_only": True,
        }

    if raw_user is None or not str(raw_user).strip():
        raise c.gusto_error(400, "A valid Gusto employee 'user' is required unless app_only is true.")
    emp = c.resolve_employee(ctx, str(raw_user))
    if emp is None:
        raise c.gusto_error(400, f"Unknown Gusto employee '{raw_user}'.")
    if emp.get("terminated"):
        raise c.gusto_error(400, f"Gusto employee '{raw_user}' is terminated.")

    grant = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=emp.get("_world_id") or emp["uuid"],
        scopes=scopes,
        ttl=timedelta(seconds=expires_in),
        app_only=False,
        prefix="gusto_at_",
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "scope": " ".join(scopes),
        "created_at": ctx.clock.timestamp(),
        "employee_uuid": emp["uuid"],
        "world_user_id": emp.get("_world_id"),
    }


def register_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Gusto OAuth 2.0 authorize/token routes and ``GET /v1/token_info``."""

    @app.get("/oauth/authorize")
    async def oauth_authorize(request: Request) -> Any:
        q = request.query_params
        client_id = q.get("client_id")
        redirect_uri = q.get("redirect_uri")
        response_type = q.get("response_type")
        if not client_id or not redirect_uri or response_type != "code":
            raise c.gusto_error(400, "client_id, redirect_uri, and response_type=code are required.")

        target = urlsplit(redirect_uri)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise c.gusto_error(400, "Invalid redirect_uri.")

        client = ctx.tokens.client(client_id)
        if client is None and ctx.tokens.lenient_clients:
            client = ctx.tokens.register_client(client_id)
        if client is None or (client["redirect_uris"] and redirect_uri not in client["redirect_uris"]):
            raise c.gusto_error(400, "Unregistered client_id or redirect_uri.")

        scopes = _parse_scopes(q.get("scope"))
        challenge = q.get("code_challenge")
        method = q.get("code_challenge_method", "plain")
        if challenge and method not in ("plain", "S256"):
            raise c.gusto_error(400, "Unsupported code_challenge_method.")

        hint = q.get("login_hint")
        if not hint:
            accounts = [
                {
                    "display_name": f"{emp['first_name']} {emp['last_name']}",
                    "email": emp["email"],
                    "login_hint": emp["email"],
                }
                for emp in ctx.store["employees"]
                if not emp.get("terminated")
            ]
            return HTMLResponse(
                render_account_picker(
                    provider_title="Gusto",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=accounts,
                    action_base=str(request.url),
                )
            )

        emp = c.resolve_employee(ctx, hint)
        if emp is None:
            raise c.gusto_error(400, f"Unknown login_hint '{hint}'.")
        if emp.get("terminated"):
            return _oauth_error_response(
                OAuthError("access_denied", f"Employee '{hint}' is terminated.", 403)
            )

        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=emp.get("_world_id") or emp["uuid"],
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=method if challenge else None,
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": q.get("state")}),
            status_code=302,
        )

    @app.post("/oauth/token")
    async def oauth_token(request: Request) -> Any:
        try:
            params = await _extract_oauth_params(request)
            basic = basic_credentials(request)
            client_id = basic[0] if basic else params.get("client_id")
            client_secret = basic[1] if basic else params.get("client_secret")
            client = ctx.tokens.authenticate_client(client_id, client_secret)

            grant_type = params.get("grant_type") or ""
            if grant_type == "authorization_code":
                code_value = params.get("code")
                redirect_uri = params.get("redirect_uri")
                existing = ctx.tokens.resolve(code_value, "code")
                if existing is None or (existing.redirect_uri and existing.redirect_uri != redirect_uri):
                    raise OAuthError("invalid_grant", "Authorization code or redirect_uri is invalid.")
                redeemed = ctx.tokens.redeem_code(
                    code_value,
                    client_id=client["id"],
                    redirect_uri=redirect_uri,
                    code_verifier=params.get("code_verifier"),
                )
                return _issue_token_pair(
                    ctx,
                    client_id=client["id"],
                    user_world_id=redeemed.user_id,
                    scopes=redeemed.scopes,
                    app_only=False,
                    include_refresh=True,
                )

            if grant_type == "refresh_token":
                refresh_tok = params.get("refresh_token")
                if not refresh_tok:
                    raise OAuthError("invalid_request", "refresh_token is required.")
                source = ctx.tokens.resolve(refresh_tok, "refresh")
                if source is None or source.client_id != client["id"]:
                    raise OAuthError("invalid_grant", "Invalid or expired refresh_token.")
                # Real Gusto rotates refresh tokens on every refresh.
                ctx.tokens.revoke(refresh_tok)
                return _issue_token_pair(
                    ctx,
                    client_id=client["id"],
                    user_world_id=source.user_id,
                    scopes=source.scopes,
                    app_only=source.app_only,
                    include_refresh=True,
                )

            if grant_type in ("system_access", "client_credentials"):
                scopes = _parse_scopes(params.get("scope"))
                return _issue_token_pair(
                    ctx,
                    client_id=client["id"],
                    user_world_id=None,
                    scopes=scopes,
                    app_only=True,
                    include_refresh=False,
                )

            raise OAuthError("unsupported_grant_type", f"Unsupported grant_type '{grant_type}'.")
        except OAuthError as exc:
            return _oauth_error_response(exc)

    @app.get("/v1/token_info")
    async def token_info(request: Request) -> dict[str, Any]:
        actor = c.authenticate(request, ctx)
        resource: dict[str, Any] | None = (
            {"type": "Company", "uuid": actor.company_uuid} if actor.company_uuid else None
        )
        if actor.app_only and actor.employee is None:
            owner_type = "System"
            owner_uuid = stable_guid(ctx.world.seed, "gusto-system", actor.client_id)
        elif actor.is_admin:
            owner_type = "CompanyAdmin"
            owner_uuid = (
                actor.employee["uuid"]
                if actor.employee is not None
                else stable_guid(ctx.world.seed, "gusto-admin", actor.client_id)
            )
        else:
            owner_type = "Employee"
            owner_uuid = actor.employee["uuid"] if actor.employee is not None else ""

        return {
            "scope": " ".join(actor.scopes),
            "resource": resource,
            "resource_owner": {
                "type": owner_type,
                "uuid": owner_uuid,
            },
        }
