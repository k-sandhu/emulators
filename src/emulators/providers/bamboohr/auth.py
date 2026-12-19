"""BambooHR OAuth 2.0 endpoints (``/authorize.php`` and ``/token.php``) and token minting."""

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
from emulators.core.provider import ProviderContext
from emulators.providers.bamboohr import common as c

DEFAULT_SCOPES: tuple[str, ...] = (
    "openid",
    "email",
    "employee:read",
    "employee:write",
    "time_off:read",
    "time_off:write",
    "reports:read",
    "webhooks:manage",
)
ACCESS_TTL_SECONDS = 3600


def _parse_scopes(raw: Any) -> list[str]:
    if not raw:
        return list(DEFAULT_SCOPES)
    if isinstance(raw, list):
        scopes = [str(s).strip() for s in raw if str(s).strip()]
    else:
        scopes = [part for part in str(raw).replace(",", " ").split() if part]
    return scopes or list(DEFAULT_SCOPES)


def _oauth_error_response(exc: OAuthError) -> JSONResponse:
    return JSONResponse(
        {
            "error": exc.error,
            "error_description": exc.description,
        },
        status_code=exc.status,
        headers={"X-BambooHR-Error-Message": exc.description or exc.error},
    )


async def _extract_params(request: Request) -> dict[str, str]:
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


def _token_response(
    ctx: ProviderContext,
    *,
    client_id: str,
    user_id: str | None,
    scopes: list[str],
    app_only: bool = False,
    include_refresh: bool = True,
) -> dict[str, Any]:
    emp = (
        c.default_admin_employee(ctx) if (app_only and user_id is None) else c.resolve_employee(ctx, user_id)
    )
    if not app_only and (emp is None or emp.get("status") != "Active"):
        raise OAuthError("invalid_grant", "Employee account is inactive or no longer exists.", 400)
    bound_user = None if (app_only and user_id is None) else (emp["id"] if emp is not None else None)
    access = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=bound_user,
        scopes=scopes,
        ttl=timedelta(seconds=ACCESS_TTL_SECONDS),
        app_only=app_only,
        prefix="bhr_at_",
    )
    payload: dict[str, Any] = {
        "access_token": access.token,
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL_SECONDS,
        "scope": " ".join(scopes),
        "companyDomain": ctx.world.org.slug,
    }
    if emp is not None:
        payload["employeeId"] = emp["id"]
    if include_refresh and not app_only:
        refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=bound_user,
            scopes=scopes,
            ttl=timedelta(days=90),
            prefix="bhr_rt_",
        )
        payload["refresh_token"] = refresh.token
    return payload


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Control-plane ``POST /_emulator/tokens`` handler for BambooHR Bearer tokens."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    expires_in = int(payload.get("expires_in", ACCESS_TTL_SECONDS))
    scopes = _parse_scopes(payload.get("scopes"))
    client_id = str(payload.get("client_id") or "bamboohr-emulator-client")

    if raw_user is not None:
        emp = c.resolve_employee(ctx, str(raw_user))
        if emp is None:
            raise c.bamboohr_error(400, f"Unknown BambooHR employee '{raw_user}'.")
        grant = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=emp["id"],
            scopes=scopes,
            ttl=timedelta(seconds=expires_in),
            app_only=bool(payload.get("app_only", False)),
            prefix="bhr_at_",
        )
        return {
            "access_token": grant.token,
            "token_type": "Bearer",
            "expires_in": expires_in,
            "employeeId": emp["id"],
            "world_user_id": emp.get("_world_id"),
            "role": c.actor_role(ctx, emp, force_admin=bool(payload.get("app_only", False))),
        }

    if not app_only:
        raise c.bamboohr_error(400, "Parameter 'user' is required when 'app_only' is false.")

    emp = c.default_admin_employee(ctx)
    grant = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=None,
        scopes=scopes,
        ttl=timedelta(seconds=expires_in),
        app_only=app_only,
        prefix="bhr_at_",
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "employeeId": emp["id"] if emp is not None else None,
        "world_user_id": emp.get("_world_id") if emp is not None else None,
        "role": "admin",
    }


def register_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register BambooHR OAuth 2.0 ``GET /authorize.php`` and ``POST /token.php`` routes."""

    @app.get("/authorize.php")
    async def oauth_authorize(request: Request) -> Any:
        q = request.query_params
        client_id = q.get("client_id")
        redirect_uri = q.get("redirect_uri")
        response_type = q.get("response_type") or ("code" if q.get("request") == "authorize" else None)
        if not client_id or not redirect_uri or response_type != "code":
            raise c.bamboohr_error(
                400,
                "client_id, redirect_uri, and response_type=code (or request=authorize) are required.",
                request=request,
            )

        parsed_uri = urlsplit(redirect_uri)
        if parsed_uri.scheme not in ("http", "https") or not parsed_uri.hostname:
            raise c.bamboohr_error(400, "Invalid redirect_uri.", request=request)

        client = ctx.tokens.client(client_id)
        if client is None and ctx.tokens.lenient_clients:
            client = ctx.tokens.register_client(client_id)
        if client is None or (client["redirect_uris"] and redirect_uri not in client["redirect_uris"]):
            raise c.bamboohr_error(400, "Unregistered client_id or redirect_uri.", request=request)

        scopes = _parse_scopes(q.get("scope"))
        challenge = q.get("code_challenge")
        method = q.get("code_challenge_method", "plain")
        if challenge and method not in ("plain", "S256"):
            raise c.bamboohr_error(400, "Unsupported code_challenge_method.", request=request)

        hint = q.get("login_hint")
        if not hint:
            accounts = [
                {
                    "display_name": f"{emp['displayName']} ({emp['jobTitle']})",
                    "email": emp["workEmail"],
                    "login_hint": emp["workEmail"],
                }
                for emp in ctx.store["employees"]
                if emp.get("status") == "Active"
            ]
            return HTMLResponse(
                render_account_picker(
                    provider_title="BambooHR",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=accounts,
                    action_base=str(request.url),
                )
            )

        emp = c.resolve_employee(ctx, hint)
        if emp is None or emp.get("status") != "Active":
            raise c.bamboohr_error(400, f"Unknown or inactive login_hint '{hint}'.", request=request)

        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=emp["id"],
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=method if challenge else None,
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": q.get("state")}),
            status_code=302,
        )

    @app.post("/token.php")
    async def oauth_token(request: Request) -> Any:
        try:
            params = await _extract_params(request)
            basic = basic_credentials(request)
            client_id = basic[0] if basic else params.get("client_id")
            client_secret = basic[1] if basic else params.get("client_secret")
            client = ctx.tokens.authenticate_client(client_id, client_secret)

            grant_type = params.get("grant_type") or (
                "authorization_code" if params.get("code") else "refresh_token"
            )
            if grant_type == "authorization_code":
                code_val = params.get("code")
                redirect_uri = params.get("redirect_uri")
                existing = ctx.tokens.resolve(code_val, "code")
                if existing is None or (existing.redirect_uri and existing.redirect_uri != redirect_uri):
                    raise OAuthError("invalid_grant", "Authorization code or redirect_uri is invalid.")
                redeemed = ctx.tokens.redeem_code(
                    code_val,
                    client_id=client["id"],
                    redirect_uri=redirect_uri,
                    code_verifier=params.get("code_verifier"),
                )
                return _token_response(
                    ctx,
                    client_id=client["id"],
                    user_id=redeemed.user_id,
                    scopes=redeemed.scopes,
                    app_only=False,
                    include_refresh=True,
                )

            if grant_type == "refresh_token":
                refresh_tok = params.get("refresh_token")
                source = ctx.tokens.resolve(refresh_tok, "refresh")
                if source is None or source.client_id != client["id"]:
                    raise OAuthError("invalid_grant", "Invalid or expired refresh_token.")
                return _token_response(
                    ctx,
                    client_id=client["id"],
                    user_id=source.user_id,
                    scopes=source.scopes,
                    app_only=False,
                    include_refresh=True,
                )

            if grant_type == "client_credentials":
                scopes = _parse_scopes(params.get("scope"))
                return _token_response(
                    ctx,
                    client_id=client["id"],
                    user_id=None,
                    scopes=scopes,
                    app_only=True,
                    include_refresh=False,
                )

            raise OAuthError("unsupported_grant_type", f"Unsupported grant_type '{grant_type}'.")
        except OAuthError as exc:
            return _oauth_error_response(exc)
