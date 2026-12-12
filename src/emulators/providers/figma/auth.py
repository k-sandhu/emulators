"""Figma OAuth 2.0 endpoints (``www.figma.com/oauth`` and ``api.figma.com/v1/oauth/*``)."""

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
from emulators.providers.figma import common as c

DEFAULT_SCOPES = [
    "current_user:read",
    "file_content:read",
    "file_metadata:read",
    "file_comments:read",
    "file_comments:write",
    "file_versions:read",
    "projects:read",
    "webhooks:read",
    "webhooks:write",
]
ACCESS_TTL_SECONDS = 7_776_000  # 90 days, matching Figma OAuth tokens


def _parse_scopes(raw: Any) -> list[str]:
    if not raw:
        return list(DEFAULT_SCOPES)
    if isinstance(raw, list):
        scopes = [str(s).strip() for s in raw if str(s).strip()]
    else:
        text = str(raw).replace(",", " ")
        scopes = [part for part in text.split() if part]
    return scopes or list(DEFAULT_SCOPES)


def _oauth_error_response(exc: OAuthError) -> JSONResponse:
    return JSONResponse(
        {
            "error": exc.error,
            "error_description": exc.description,
            "status": exc.status,
            "err": exc.description or exc.error,
        },
        status_code=exc.status,
    )


async def _extract_oauth_params(request: Request) -> dict[str, str]:
    """Read OAuth parameters from form body, JSON body, and query string."""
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


def _token_payload(
    ctx: ProviderContext,
    *,
    client_id: str,
    user_world_id: str,
    scopes: list[str],
    include_refresh: bool = True,
) -> dict[str, Any]:
    user = c.resolve_user(ctx, user_world_id)
    if user is None:
        raise OAuthError("invalid_grant", "User account no longer exists.", 400)
    access = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=user["world_id"],
        scopes=scopes,
        ttl=timedelta(seconds=ACCESS_TTL_SECONDS),
        prefix="figu_",
    )
    payload: dict[str, Any] = {
        "user_id_string": user["id"],
        "user_id": int(user["id"]),
        "access_token": access.token,
        "token_type": "bearer",
        "expires_in": ACCESS_TTL_SECONDS,
    }
    if include_refresh:
        refresh = ctx.tokens.issue_refresh(
            client_id=client_id,
            user_id=user["world_id"],
            scopes=scopes,
            ttl=timedelta(days=365),
            prefix="figr_",
        )
        payload["refresh_token"] = refresh.token
    return payload


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Control-plane ``POST /_emulator/tokens`` handler for Figma Bearer tokens."""
    app_only = bool(payload.get("app_only", payload.get("user") is None))
    raw_user = payload.get("user")
    target = c.DEFAULT_PAT_USER if raw_user is None else str(raw_user)
    user = c.resolve_user(ctx, target)
    if user is None:
        raise c.figma_error(400, f"Unknown Figma user '{raw_user}'")

    expires_in = int(payload.get("expires_in", ACCESS_TTL_SECONDS))
    scopes = _parse_scopes(payload.get("scopes"))
    client_id = str(payload.get("client_id") or "figma-emulator-client")
    grant = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=user["world_id"],
        scopes=scopes,
        ttl=timedelta(seconds=expires_in),
        app_only=app_only and raw_user is None,
        prefix="figu_",
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "user_id": user["id"],
        "world_user_id": user["world_id"],
    }


def register_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Figma OAuth 2.0 authorize, token exchange, and token refresh routes."""

    @app.get("/oauth")
    async def oauth_authorize(request: Request) -> Any:
        q = request.query_params
        client_id = q.get("client_id")
        redirect_uri = q.get("redirect_uri")
        response_type = q.get("response_type")
        if not client_id or not redirect_uri or response_type != "code":
            raise c.figma_error(400, "client_id, redirect_uri, and response_type=code are required")

        target = urlsplit(redirect_uri)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise c.figma_error(400, "Invalid redirect_uri")

        client = ctx.tokens.client(client_id)
        if client is None and ctx.tokens.lenient_clients:
            client = ctx.tokens.register_client(client_id)
        if client is None or (client["redirect_uris"] and redirect_uri not in client["redirect_uris"]):
            raise c.figma_error(400, "Unregistered client_id or redirect_uri")

        scopes = _parse_scopes(q.get("scope"))
        challenge = q.get("code_challenge")
        method = q.get("code_challenge_method", "plain")
        if challenge and method not in ("plain", "S256"):
            raise c.figma_error(400, "Unsupported code_challenge_method")

        hint = q.get("login_hint")
        if not hint:
            return HTMLResponse(
                render_account_picker(
                    provider_title="Figma",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=[
                        {
                            "display_name": u["handle"],
                            "email": u["email"],
                            "login_hint": u["email"],
                        }
                        for u in ctx.store["users"]
                    ],
                    action_base=str(request.url),
                )
            )

        user = c.resolve_user(ctx, hint)
        if user is None:
            raise c.figma_error(400, f"Unknown login_hint '{hint}'")

        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=user["world_id"],
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=method if challenge else None,
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": q.get("state")}),
            status_code=302,
        )

    async def _handle_token(request: Request) -> Any:
        try:
            params = await _extract_oauth_params(request)
            basic = basic_credentials(request)
            client_id = basic[0] if basic else params.get("client_id")
            client_secret = basic[1] if basic else params.get("client_secret")
            client = ctx.tokens.authenticate_client(client_id, client_secret)

            grant_type = params.get("grant_type") or (
                "authorization_code" if params.get("code") else "refresh_token"
            )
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
                return _token_payload(
                    ctx,
                    client_id=client["id"],
                    user_world_id=redeemed.user_id or c.DEFAULT_PAT_USER,
                    scopes=redeemed.scopes,
                    include_refresh=True,
                )

            if grant_type == "refresh_token":
                refresh_tok = params.get("refresh_token")
                source = ctx.tokens.resolve(refresh_tok, "refresh")
                if source is None or source.client_id != client["id"]:
                    raise OAuthError("invalid_grant", "Invalid or expired refresh_token.")
                return _token_payload(
                    ctx,
                    client_id=client["id"],
                    user_world_id=source.user_id or c.DEFAULT_PAT_USER,
                    scopes=source.scopes,
                    include_refresh=False,
                )

            raise OAuthError("unsupported_grant_type", f"Unsupported grant_type '{grant_type}'.")
        except OAuthError as exc:
            return _oauth_error_response(exc)

    async def _handle_refresh(request: Request) -> Any:
        try:
            params = await _extract_oauth_params(request)
            basic = basic_credentials(request)
            client_id = basic[0] if basic else params.get("client_id")
            client_secret = basic[1] if basic else params.get("client_secret")
            client = ctx.tokens.authenticate_client(client_id, client_secret)

            refresh_tok = params.get("refresh_token")
            if not refresh_tok:
                raise OAuthError("invalid_request", "refresh_token is required.")
            source = ctx.tokens.resolve(refresh_tok, "refresh")
            if source is None or source.client_id != client["id"]:
                raise OAuthError("invalid_grant", "Invalid or expired refresh_token.")
            return _token_payload(
                ctx,
                client_id=client["id"],
                user_world_id=source.user_id or c.DEFAULT_PAT_USER,
                scopes=source.scopes,
                include_refresh=False,
            )
        except OAuthError as exc:
            return _oauth_error_response(exc)

    app.add_api_route("/v1/oauth/token", _handle_token, methods=["POST"])
    app.add_api_route("/api/oauth/token", _handle_token, methods=["POST"])
    app.add_api_route("/v1/oauth/refresh", _handle_refresh, methods=["POST"])
    app.add_api_route("/api/oauth/refresh", _handle_refresh, methods=["POST"])
