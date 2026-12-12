"""OAuth 2.0 token/authorize endpoints and tag lookup for Samsara."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from emulators.core.auth import (
    OAuthError,
    basic_credentials,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record
from emulators.providers.samsara.common import (
    authenticate,
    paginate_list,
    parse_limit,
    strip_internal,
    visible_for_principal,
)


async def _parse_token_params(request: Request) -> dict[str, Any]:
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    form = await request.form()
    return {k: str(v) for k, v in form.items()}


def register_auth_routes(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/oauth2/authorize")
    async def oauth_authorize(request: Request) -> Response:
        qp = request.query_params
        client_id = qp.get("client_id", "")
        redirect_uri = qp.get("redirect_uri", "")
        response_type = qp.get("response_type", "code")
        state = qp.get("state")
        scope_str = qp.get("scope", "fleet:read fleet:write")
        scopes = [s for s in scope_str.split() if s]
        login_hint = qp.get("login_hint")

        if not client_id or not redirect_uri or response_type != "code":
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "error_description": "client_id, redirect_uri, and response_type=code are required.",
                },
                status_code=400,
            )

        if not login_hint:
            accounts = [
                {
                    "display_name": p.display_name,
                    "email": p.email,
                    "login_hint": p.id,
                }
                for p in ctx.world.active_employees[:12]
            ]
            html = render_account_picker(
                provider_title="Samsara Fleet & Dispatch",
                app_name=client_id,
                scopes=scopes,
                accounts=accounts,
                action_base=f"{external_base(request)}/oauth2/authorize?{request.url.query}",
            )
            return HTMLResponse(html)

        person = next(
            (p for p in ctx.world.active_employees if login_hint in (p.id, p.email)),
            None,
        )
        if person is None:
            return JSONResponse(
                {"error": "access_denied", "error_description": f"Unknown user '{login_hint}'."},
                status_code=400,
            )

        code_grant = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=person.id,
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=qp.get("code_challenge"),
            code_challenge_method=qp.get("code_challenge_method"),
        )
        target = redirect_with_params(redirect_uri, {"code": code_grant.token, "state": state})
        return RedirectResponse(target, status_code=302)

    @app.post("/oauth2/token")
    async def oauth_token(request: Request) -> Response:
        params = await _parse_token_params(request)
        basic = basic_credentials(request)
        client_id = basic[0] if basic else params.get("client_id")
        client_secret = basic[1] if basic else params.get("client_secret")
        grant_type = str(params.get("grant_type") or "")

        try:
            ctx.tokens.authenticate_client(
                str(client_id) if client_id else None,
                str(client_secret) if client_secret else None,
                require_secret=grant_type == "client_credentials",
            )
            cid = str(client_id)

            if grant_type == "client_credentials":
                scopes = [s for s in str(params.get("scope") or "fleet:read fleet:write").split() if s]
                access = ctx.tokens.issue_access(
                    client_id=cid,
                    user_id=None,
                    scopes=scopes,
                    ttl=timedelta(hours=1),
                    app_only=True,
                    prefix="samsara_oauth_",
                )
                return JSONResponse(
                    {
                        "access_token": access.token,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "scope": " ".join(scopes),
                    }
                )

            if grant_type == "authorization_code":
                code_grant = ctx.tokens.redeem_code(
                    params.get("code"),
                    client_id=cid,
                    redirect_uri=params.get("redirect_uri"),
                    code_verifier=params.get("code_verifier"),
                )
                access = ctx.tokens.issue_access(
                    client_id=cid,
                    user_id=code_grant.user_id,
                    scopes=code_grant.scopes,
                    ttl=timedelta(hours=1),
                    app_only=False,
                    prefix="samsara_oauth_",
                )
                refresh = ctx.tokens.issue_refresh(
                    client_id=cid,
                    user_id=code_grant.user_id,
                    scopes=code_grant.scopes,
                    app_only=False,
                    prefix="samsara_rt_",
                )
                return JSONResponse(
                    {
                        "access_token": access.token,
                        "refresh_token": refresh.token,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "scope": " ".join(code_grant.scopes),
                    }
                )

            if grant_type == "refresh_token":
                rt_grant = ctx.tokens.resolve(params.get("refresh_token"), kind="refresh")
                if rt_grant is None:
                    raise OAuthError("invalid_grant", "Refresh token is invalid or expired.")
                access = ctx.tokens.issue_access(
                    client_id=rt_grant.client_id,
                    user_id=rt_grant.user_id,
                    scopes=rt_grant.scopes,
                    ttl=timedelta(hours=1),
                    app_only=rt_grant.app_only,
                    prefix="samsara_oauth_",
                )
                return JSONResponse(
                    {
                        "access_token": access.token,
                        "refresh_token": rt_grant.token,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "scope": " ".join(rt_grant.scopes),
                    }
                )

            raise OAuthError(
                "unsupported_grant_type",
                f"Unsupported grant_type '{grant_type}'. Supported: client_credentials, authorization_code, refresh_token.",
            )
        except OAuthError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description},
                status_code=exc.status,
            )

    @app.post("/oauth2/revoke")
    async def oauth_revoke(request: Request) -> Response:
        params = await _parse_token_params(request)
        token = params.get("token")
        if token:
            ctx.tokens.revoke(str(token))
        return Response(status_code=200)

    @app.get("/tags")
    async def list_tags(request: Request) -> Record:
        principal = authenticate(request, ctx)
        limit = parse_limit(request.query_params.get("limit"))
        after = request.query_params.get("after")
        rows = [strip_internal(t) for t in ctx.store["tags"].values() if visible_for_principal(principal, t)]
        return paginate_list(rows, limit=limit, after=after)
