"""GitLab OAuth 2.0 endpoints (/oauth/*), token minting, and /api/v4/user(s) routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from emulators.core.auth import OAuthError, basic_credentials, redirect_with_params, render_account_picker
from emulators.core.provider import ProviderContext
from emulators.providers.gitlab import common as c


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a GitLab access token via ``POST /_emulator/tokens``."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    user_id: str | None = None
    if raw_user is not None:
        user = c.find_user(ctx, str(raw_user))
        if user is None:
            raise c.gl_error(400, f"Unknown user '{raw_user}'")
        user_id = str(user["id"])
        app_only = False
    elif app_only:
        admin = c.find_user(ctx, c.DEFAULT_ADMIN_PERSON_ID)
        user_id = str(admin["id"]) if admin else None

    expires_in = int(payload.get("expires_in", 7200))
    scopes = payload.get("scopes") or ["api", "read_user", "read_repository"]
    if isinstance(scopes, str):
        scopes = [s for s in scopes.replace(",", " ").split() if s]

    grant = ctx.tokens.issue_access(
        client_id=str(payload.get("client_id", "gitlab-emulator-client")),
        user_id=user_id,
        scopes=list(scopes),
        ttl=timedelta(seconds=expires_in),
        app_only=app_only,
        prefix="gloas_",
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "scope": " ".join(grant.scopes),
        "created_at": ctx.clock.timestamp(),
    }


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/oauth/authorize")
    async def oauth_authorize(request: Request) -> Response:
        query = request.query_params
        client_id = query.get("client_id")
        if not client_id:
            raise c.oauth_error(400, "invalid_request", "Missing required parameter: client_id.")

        response_type = query.get("response_type", "code")
        if response_type != "code":
            raise c.oauth_error(400, "unsupported_response_type", "Only response_type=code is supported.")

        redirect_uri = query.get("redirect_uri")
        client = ctx.tokens.client(client_id)
        if client is None and ctx.tokens.lenient_clients:
            client = ctx.tokens.register_client(
                client_id,
                redirect_uris=[redirect_uri] if redirect_uri else [],
            )
        if client is None:
            raise c.oauth_error(400, "invalid_client", "Unknown OAuth client_id.")

        if not redirect_uri and client.get("redirect_uris"):
            redirect_uri = client["redirect_uris"][0]
        if not redirect_uri:
            raise c.oauth_error(400, "invalid_request", "Missing required parameter: redirect_uri.")
        parsed = urlsplit(redirect_uri)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise c.oauth_error(400, "invalid_request", "Invalid redirect_uri.")

        raw_scope = query.get("scope", "api read_user")
        scopes = [s for s in raw_scope.replace(",", " ").split() if s]
        challenge = query.get("code_challenge")
        method = query.get("code_challenge_method", "S256" if challenge else None)

        hint = query.get("login_hint") or query.get("username")
        if not hint:
            accounts = [
                {
                    "display_name": f"{u['name']} (@{u['username']})",
                    "email": u["email"],
                    "login_hint": u["username"],
                }
                for u in ctx.store["users"]
            ]
            return HTMLResponse(
                render_account_picker(
                    provider_title="GitLab",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=accounts,
                    action_base=str(request.url),
                )
            )

        user = c.find_user(ctx, hint)
        if user is None:
            raise c.oauth_error(400, "invalid_request", f"Unknown login_hint '{hint}'.")

        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=str(user["id"]),
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=method,
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": query.get("state")}),
            status_code=302,
        )

    @app.post("/oauth/token")
    async def oauth_token(request: Request) -> JSONResponse:
        params = await c.read_payload(request)
        creds = basic_credentials(request)
        client_id = params.get("client_id") or (creds[0] if creds else None)
        client_secret = params.get("client_secret") or (creds[1] if creds else None)

        try:
            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=False)
        except OAuthError as exc:
            raise c.oauth_error(exc.status, exc.error, exc.description) from exc

        grant_type = params.get("grant_type") or "authorization_code"
        if grant_type == "authorization_code":
            try:
                code_grant = ctx.tokens.redeem_code(
                    params.get("code"),
                    client_id=client_id,
                    redirect_uri=params.get("redirect_uri"),
                    code_verifier=params.get("code_verifier"),
                )
            except OAuthError as exc:
                raise c.oauth_error(400, exc.error, exc.description) from exc

            ttl = timedelta(hours=2)
            access = ctx.tokens.issue_access(
                client_id=code_grant.client_id,
                user_id=code_grant.user_id,
                scopes=code_grant.scopes,
                ttl=ttl,
                prefix="gloas_",
            )
            refresh = ctx.tokens.issue_refresh(
                client_id=code_grant.client_id,
                user_id=code_grant.user_id,
                scopes=code_grant.scopes,
                prefix="glrt_",
            )
            return JSONResponse(
                {
                    "access_token": access.token,
                    "token_type": "Bearer",
                    "expires_in": int(ttl.total_seconds()),
                    "refresh_token": refresh.token,
                    "scope": " ".join(access.scopes),
                    "created_at": ctx.clock.timestamp(),
                }
            )

        if grant_type == "refresh_token":
            refresh_grant = ctx.tokens.resolve(params.get("refresh_token"), "refresh")
            if refresh_grant is None:
                raise c.oauth_error(400, "invalid_grant", "The provided refresh token is invalid or expired.")
            ttl = timedelta(hours=2)
            access = ctx.tokens.issue_access(
                client_id=refresh_grant.client_id,
                user_id=refresh_grant.user_id,
                scopes=refresh_grant.scopes,
                ttl=ttl,
                prefix="gloas_",
            )
            new_refresh = ctx.tokens.issue_refresh(
                client_id=refresh_grant.client_id,
                user_id=refresh_grant.user_id,
                scopes=refresh_grant.scopes,
                prefix="glrt_",
            )
            ctx.tokens.revoke(refresh_grant.token)
            return JSONResponse(
                {
                    "access_token": access.token,
                    "token_type": "Bearer",
                    "expires_in": int(ttl.total_seconds()),
                    "refresh_token": new_refresh.token,
                    "scope": " ".join(access.scopes),
                    "created_at": ctx.clock.timestamp(),
                }
            )

        if grant_type == "client_credentials":
            admin = c.find_user(ctx, c.DEFAULT_ADMIN_PERSON_ID)
            ttl = timedelta(hours=2)
            scopes = [s for s in str(params.get("scope", "api")).split() if s]
            access = ctx.tokens.issue_access(
                client_id=str(client_id),
                user_id=str(admin["id"]) if admin else None,
                scopes=scopes,
                ttl=ttl,
                app_only=True,
                prefix="gloas_",
            )
            return JSONResponse(
                {
                    "access_token": access.token,
                    "token_type": "Bearer",
                    "expires_in": int(ttl.total_seconds()),
                    "scope": " ".join(access.scopes),
                    "created_at": ctx.clock.timestamp(),
                }
            )

        raise c.oauth_error(400, "unsupported_grant_type", f"Unsupported grant_type '{grant_type}'.")

    @app.post("/oauth/revoke")
    async def oauth_revoke(request: Request) -> JSONResponse:
        params = await c.read_payload(request)
        token = params.get("token")
        if token:
            ctx.tokens.revoke(str(token))
        return JSONResponse({}, status_code=200)

    @app.get("/api/v4/user")
    async def get_current_user(request: Request) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        return c.serialize_user_full(request, ctx, user)

    @app.get("/api/v4/users")
    async def list_users(request: Request, response: Response) -> list[dict[str, Any]]:
        c.authenticate(request, ctx, required=False)
        q = request.query_params
        username = (q.get("username") or "").strip().lower()
        search = (q.get("search") or "").strip().lower()
        active_filter = q.get("active")

        users = list(ctx.store["users"])
        if username:
            users = [u for u in users if u["username"].lower() == username]
        if search:
            users = [
                u
                for u in users
                if search in u["username"].lower()
                or search in u["name"].lower()
                or search in u["email"].lower()
            ]
        if active_filter is not None:
            want_active = c.parse_bool(active_filter)
            users = [u for u in users if (u.get("state") == "active") == want_active]

        users.sort(key=lambda u: int(u["id"]))
        page_items = c.paginate(request, response, users)
        return [c.serialize_user_brief(request, ctx, u) for u in page_items]

    @app.get("/api/v4/users/{user_id}")
    async def get_user(request: Request, user_id: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        user = c.find_user(ctx, user_id)
        if user is None:
            raise c.gl_error(404, "404 User Not Found")
        if viewer is not None and str(viewer["id"]) == str(user["id"]):
            return c.serialize_user_full(request, ctx, user)
        return c.serialize_user_brief(request, ctx, user)
