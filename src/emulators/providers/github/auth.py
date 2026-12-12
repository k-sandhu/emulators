"""OAuth 2.0 endpoints on github.com, token minting, and GitHub user profile routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from emulators.core.auth import OAuthError, redirect_with_params, render_account_picker
from emulators.core.provider import ProviderContext
from emulators.providers.github import common as c


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a GitHub OAuth access token (`gho_...`) via ``POST /_emulator/tokens``."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    user_id: str | None = None
    if raw_user is not None:
        user = c.find_user(ctx, str(raw_user))
        if user is None:
            raise c.gh_error(422, f"Unknown user '{raw_user}'")
        user_id = user["login"]
        app_only = False
    elif app_only:
        admin = c.find_user(ctx, c.DEFAULT_ADMIN_PERSON_ID)
        user_id = admin["login"] if admin else None

    expires_in = int(payload.get("expires_in", 28800))
    scopes = payload.get("scopes") or ["repo", "read:org", "user"]
    if isinstance(scopes, str):
        scopes = [s for s in scopes.replace(",", " ").split() if s]

    grant = ctx.tokens.issue_access(
        client_id=str(payload.get("client_id", "github-emulator-client")),
        user_id=user_id,
        scopes=list(scopes),
        ttl=timedelta(seconds=expires_in),
        app_only=app_only,
        prefix="gho_",
    )
    return {
        "access_token": grant.token,
        "token_type": "bearer",
        "scope": ",".join(grant.scopes),
        "expires_in": expires_in,
    }


def _oauth_error_response(accept_json: bool, error: str, description: str) -> Response:
    payload = {
        "error": error,
        "error_description": description,
        "error_uri": "https://docs.github.com/apps/managing-oauth-apps/troubleshooting-oauth-app-access-token-request-errors/",
    }
    if accept_json:
        return JSONResponse(payload, status_code=200)
    return Response(urlencode(payload), status_code=200, media_type="application/x-www-form-urlencoded")


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/login/oauth/authorize")
    async def oauth_authorize(request: Request) -> Response:
        query = request.query_params
        client_id = query.get("client_id")
        if not client_id:
            raise c.gh_error(400, "client_id is required")

        redirect_uri = query.get("redirect_uri")
        client = ctx.tokens.client(client_id)
        if client is None and ctx.tokens.lenient_clients:
            client = ctx.tokens.register_client(
                client_id,
                redirect_uris=[redirect_uri] if redirect_uri else [],
            )
        if client is None:
            raise c.gh_error(400, "Unknown OAuth client_id")

        if not redirect_uri and client.get("redirect_uris"):
            redirect_uri = client["redirect_uris"][0]
        if not redirect_uri:
            raise c.gh_error(400, "redirect_uri is required")
        parsed = urlsplit(redirect_uri)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise c.gh_error(400, "Invalid redirect_uri")

        raw_scope = query.get("scope", "repo read:org user")
        scopes = [s for s in raw_scope.replace(",", " ").split() if s]
        challenge = query.get("code_challenge")
        method = query.get("code_challenge_method", "S256" if challenge else None)

        hint = query.get("login_hint") or query.get("login")
        if not hint:
            accounts = [
                {
                    "display_name": f"{u['name']} (@{u['login']})",
                    "email": u["email"],
                    "login_hint": u["login"],
                }
                for u in ctx.store["users"]
            ]
            return HTMLResponse(
                render_account_picker(
                    provider_title="GitHub",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=accounts,
                    action_base=str(request.url),
                )
            )

        user = c.find_user(ctx, hint)
        if user is None:
            raise c.gh_error(400, f"Unknown user hint '{hint}'")

        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=user["login"],
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=method,
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": query.get("state")}),
            status_code=302,
        )

    @app.post("/login/oauth/access_token")
    async def oauth_access_token(request: Request) -> Response:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        accept = request.headers.get("accept", "").lower()
        wants_json = "application/json" in accept or (
            content_type == "application/json" and "application/x-www-form-urlencoded" not in accept
        )

        params: dict[str, Any] = {}
        if content_type == "application/json":
            try:
                body = await request.json()
                if isinstance(body, dict):
                    params = body
            except ValueError:
                return _oauth_error_response(wants_json, "invalid_request", "Invalid JSON payload.")
        else:
            form = await request.form()
            params = {k: str(v) for k, v in form.items()}
        for k, v in request.query_params.items():
            params.setdefault(k, v)

        client_id = params.get("client_id")
        client_secret = params.get("client_secret")
        try:
            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=False)
        except OAuthError as exc:
            return _oauth_error_response(wants_json, "incorrect_client_credentials", exc.description)

        grant_type = params.get("grant_type")
        if grant_type == "refresh_token" or (not params.get("code") and params.get("refresh_token")):
            refresh = ctx.tokens.resolve(params.get("refresh_token"), "refresh")
            if refresh is None:
                return _oauth_error_response(wants_json, "bad_refresh_token", "The refresh token is invalid.")
            access = ctx.tokens.issue_access(
                client_id=refresh.client_id,
                user_id=refresh.user_id,
                scopes=refresh.scopes,
                ttl=timedelta(hours=8),
                prefix="gho_",
            )
            payload = {
                "access_token": access.token,
                "token_type": "bearer",
                "scope": ",".join(access.scopes),
            }
        else:
            code_val = params.get("code")
            try:
                code_grant = ctx.tokens.redeem_code(
                    code_val,
                    client_id=client_id,
                    redirect_uri=params.get("redirect_uri"),
                    code_verifier=params.get("code_verifier"),
                )
            except OAuthError as exc:
                return _oauth_error_response(wants_json, "bad_verification_code", exc.description)

            access = ctx.tokens.issue_access(
                client_id=code_grant.client_id,
                user_id=code_grant.user_id,
                scopes=code_grant.scopes,
                ttl=timedelta(hours=8),
                prefix="gho_",
            )
            payload = {
                "access_token": access.token,
                "token_type": "bearer",
                "scope": ",".join(access.scopes),
            }

        if wants_json:
            return JSONResponse(payload, status_code=200)
        return Response(urlencode(payload), status_code=200, media_type="application/x-www-form-urlencoded")

    @app.get("/user")
    async def get_authenticated_user(request: Request) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        return c.serialize_user(request, ctx, user, authenticated_self=True)

    @app.get("/users/{username}")
    async def get_user(request: Request, username: str) -> dict[str, Any]:
        c.authenticate(request, ctx, required=False)
        user = c.find_user(ctx, username)
        if user is None:
            raise c.gh_error(404, "Not Found")
        return c.serialize_user(request, ctx, user, authenticated_self=False)

    @app.get("/users/{username}/repos")
    async def list_user_repos(request: Request, response: Response, username: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        user = c.find_user(ctx, username)
        if user is None:
            raise c.gh_error(404, "Not Found")
        repos = [
            r
            for r in ctx.store["repos"]
            if r["owner_login"].lower() == user["login"].lower() and c.can_access_repo(r, viewer)
        ]
        repos.sort(key=lambda r: r["updated_at"], reverse=True)
        page_items = c.paginate(request, response, repos)
        return [c.serialize_repo(request, ctx, r, viewer) for r in page_items]
