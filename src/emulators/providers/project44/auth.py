"""OAuth 2.0 client_credentials token endpoint for Project44 API v4."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.auth import OAuthError, basic_credentials
from emulators.core.provider import ProviderContext

from .common import default_client_credentials


async def _parse_form(request: Request) -> dict[str, str]:
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype != "application/x-www-form-urlencoded":
        raise OAuthError(
            "invalid_request",
            "Token requests must use content-type application/x-www-form-urlencoded.",
            status=400,
        )
    try:
        form = await request.form()
    except (ValueError, UnicodeDecodeError) as exc:
        raise OAuthError("invalid_request", "Malformed form body.", status=400) from exc
    return {k: str(v) for k, v in form.items()}


def register_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount ``POST /api/v4/oauth2/token`` supporting ``client_credentials``."""

    @app.post("/api/v4/oauth2/token")
    async def oauth2_token(request: Request) -> Response:
        try:
            form = await _parse_form(request)
            grant_type = form.get("grant_type")
            if grant_type != "client_credentials":
                raise OAuthError(
                    "unsupported_grant_type",
                    f"Unsupported grant_type '{grant_type}'. Expected 'client_credentials'.",
                    status=400,
                )

            basic = basic_credentials(request)
            if basic is not None:
                client_id, client_secret = basic
            else:
                client_id = form.get("client_id")
                client_secret = form.get("client_secret")

            if not client_id or not client_secret:
                raise OAuthError(
                    "invalid_client",
                    "Missing client_id or client_secret.",
                    status=401,
                )

            default_id, default_secret = default_client_credentials(ctx)
            if client_id == default_id and client_secret != default_secret:
                raise OAuthError(
                    "invalid_client",
                    "Invalid client credentials.",
                    status=401,
                )

            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=True)
            raw_scope = form.get("scope", "").strip()
            scopes = raw_scope.split() if raw_scope else ["shipments:read", "shipments:write", "quotes:read"]
            ttl_seconds = 3600
            grant = ctx.tokens.issue_access(
                client_id=client_id,
                user_id=None,
                scopes=scopes,
                ttl=timedelta(seconds=ttl_seconds),
                app_only=True,
                prefix="p44_tok_",
            )
            body: dict[str, Any] = {
                "access_token": grant.token,
                "token_type": "Bearer",
                "expires_in": ttl_seconds,
                "scope": " ".join(scopes),
            }
        except OAuthError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description},
                status_code=exc.status,
                headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
            )
        return JSONResponse(body, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
