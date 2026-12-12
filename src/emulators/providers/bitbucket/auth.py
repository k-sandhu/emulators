"""OAuth 2.0 endpoints on bitbucket.org, token minting, user and workspace routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from emulators.core.auth import (
    OAuthError,
    basic_credentials,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.provider import ProviderContext
from emulators.providers.bitbucket import common as c

DEFAULT_SCOPES = ["account", "repository", "pullrequest", "issue", "webhook"]


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Bitbucket OAuth 2.0 Bearer access token via ``POST /_emulator/tokens``."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    user_id: str | None = None
    if raw_user is not None:
        user = c.find_user(ctx, str(raw_user))
        if user is None:
            raise c.bb_error(400, f"Unknown user '{raw_user}'.")
        user_id = user["username"]
        app_only = False
    elif app_only:
        admin = c.find_user(ctx, c.DEFAULT_ADMIN_PERSON_ID)
        user_id = admin["username"] if admin else None

    expires_in = int(payload.get("expires_in", 7200))
    raw_scopes = payload.get("scopes") or DEFAULT_SCOPES
    if isinstance(raw_scopes, str):
        scopes = [s for s in raw_scopes.replace(",", " ").split() if s]
    else:
        scopes = [str(s) for s in raw_scopes if s]

    grant = ctx.tokens.issue_access(
        client_id=str(payload.get("client_id", "bitbucket-emulator-client")),
        user_id=user_id,
        scopes=scopes,
        ttl=timedelta(seconds=expires_in),
        app_only=app_only,
        prefix="bb_oauth_",
    )
    return {
        "access_token": grant.token,
        "token_type": "bearer",
        "scopes": " ".join(grant.scopes),
        "expires_in": expires_in,
    }


def _oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status)


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- OAuth 2.0 on bitbucket.org --------------------------------------------

    @app.get("/site/oauth2/authorize")
    async def oauth_authorize(request: Request) -> Response:
        query = request.query_params
        client_id = query.get("client_id")
        if not client_id:
            raise c.bb_error(400, "client_id is required.")

        response_type = query.get("response_type", "code")
        if response_type != "code":
            raise c.bb_error(400, f"Unsupported response_type '{response_type}'.")

        redirect_uri = query.get("redirect_uri")
        client = ctx.tokens.client(client_id)
        if client is None and ctx.tokens.lenient_clients:
            client = ctx.tokens.register_client(
                client_id,
                redirect_uris=[redirect_uri] if redirect_uri else [],
            )
        if client is None:
            raise c.bb_error(400, "Unknown OAuth client_id.")

        if not redirect_uri and client.get("redirect_uris"):
            redirect_uri = client["redirect_uris"][0]
        if not redirect_uri:
            raise c.bb_error(400, "redirect_uri is required.")
        parsed = urlsplit(redirect_uri)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise c.bb_error(400, "Invalid redirect_uri.")

        raw_scope = query.get("scope", " ".join(DEFAULT_SCOPES))
        scopes = [s for s in raw_scope.replace(",", " ").split() if s]
        challenge = query.get("code_challenge")
        method = query.get("code_challenge_method", "S256" if challenge else None)

        hint = query.get("login_hint") or query.get("username")
        if not hint:
            accounts = [
                {
                    "display_name": f"{u['display_name']} (@{u['username']})",
                    "email": u["email"],
                    "login_hint": u["username"],
                }
                for u in ctx.store["users"]
            ]
            return HTMLResponse(
                render_account_picker(
                    provider_title="Bitbucket Cloud",
                    app_name=client["name"],
                    scopes=scopes,
                    accounts=accounts,
                    action_base=str(request.url),
                )
            )

        user = c.find_user(ctx, hint)
        if user is None:
            raise c.bb_error(400, f"Unknown user hint '{hint}'.")

        code = ctx.tokens.issue_code(
            client_id=client_id,
            user_id=user["username"],
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            code_challenge_method=method,
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": query.get("state")}),
            status_code=302,
        )

    @app.post("/site/oauth2/access_token")
    async def oauth_access_token(request: Request) -> Response:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        params: dict[str, Any] = {}
        if content_type == "application/json":
            try:
                body = await request.json()
                if isinstance(body, dict):
                    params = body
            except ValueError:
                return _oauth_error("invalid_request", "Invalid JSON payload.")
        else:
            form = await request.form()
            params = {k: str(v) for k, v in form.items()}
        for k, v in request.query_params.items():
            params.setdefault(k, v)

        basic = basic_credentials(request)
        client_id = basic[0] if basic else params.get("client_id")
        client_secret = basic[1] if basic else params.get("client_secret")

        try:
            ctx.tokens.authenticate_client(client_id, client_secret, require_secret=False)
        except OAuthError as exc:
            return _oauth_error(exc.error, exc.description, status=exc.status)

        grant_type = str(params.get("grant_type") or "authorization_code")
        expires_in = 7200

        if grant_type == "authorization_code":
            try:
                code_grant = ctx.tokens.redeem_code(
                    params.get("code"),
                    client_id=client_id,
                    redirect_uri=params.get("redirect_uri"),
                    code_verifier=params.get("code_verifier"),
                )
            except OAuthError as exc:
                return _oauth_error(exc.error, exc.description, status=exc.status)

            access = ctx.tokens.issue_access(
                client_id=code_grant.client_id,
                user_id=code_grant.user_id,
                scopes=code_grant.scopes,
                ttl=timedelta(seconds=expires_in),
                prefix="bb_oauth_",
            )
            refresh = ctx.tokens.issue_refresh(
                client_id=code_grant.client_id,
                user_id=code_grant.user_id,
                scopes=code_grant.scopes,
                prefix="bb_refresh_",
            )
            return JSONResponse(
                {
                    "access_token": access.token,
                    "scopes": " ".join(access.scopes),
                    "expires_in": expires_in,
                    "refresh_token": refresh.token,
                    "token_type": "bearer",
                    "state": "authorization_code",
                }
            )

        if grant_type == "refresh_token":
            refresh_grant = ctx.tokens.resolve(params.get("refresh_token"), "refresh")
            if refresh_grant is None:
                return _oauth_error("invalid_grant", "Invalid or expired refresh token.")
            access = ctx.tokens.issue_access(
                client_id=refresh_grant.client_id,
                user_id=refresh_grant.user_id,
                scopes=refresh_grant.scopes,
                ttl=timedelta(seconds=expires_in),
                prefix="bb_oauth_",
            )
            new_refresh = ctx.tokens.issue_refresh(
                client_id=refresh_grant.client_id,
                user_id=refresh_grant.user_id,
                scopes=refresh_grant.scopes,
                prefix="bb_refresh_",
            )
            return JSONResponse(
                {
                    "access_token": access.token,
                    "scopes": " ".join(access.scopes),
                    "expires_in": expires_in,
                    "refresh_token": new_refresh.token,
                    "token_type": "bearer",
                    "state": "refresh_token",
                }
            )

        if grant_type == "client_credentials":
            raw_scope = str(params.get("scope") or " ".join(DEFAULT_SCOPES))
            scopes = [s for s in raw_scope.replace(",", " ").split() if s]
            admin = c.find_user(ctx, c.DEFAULT_ADMIN_PERSON_ID)
            access = ctx.tokens.issue_access(
                client_id=str(client_id),
                user_id=admin["username"] if admin else None,
                scopes=scopes,
                ttl=timedelta(seconds=expires_in),
                app_only=True,
                prefix="bb_oauth_",
            )
            return JSONResponse(
                {
                    "access_token": access.token,
                    "scopes": " ".join(access.scopes),
                    "expires_in": expires_in,
                    "token_type": "bearer",
                    "state": "client_credentials",
                }
            )

        return _oauth_error("unsupported_grant_type", f"Unsupported grant_type '{grant_type}'.")

    # -- Authenticated User & Workspaces (/2.0/...) ----------------------------

    @app.get("/2.0/user")
    async def get_authenticated_user(request: Request) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        return c.serialize_user(request, ctx, user)

    @app.get("/2.0/users/{selected_user}")
    async def get_user_by_id(request: Request, selected_user: str) -> dict[str, Any]:
        c.authenticate(request, ctx, required=False)
        user = c.find_user(ctx, selected_user)
        if user is None:
            raise c.bb_error(404, f"User '{selected_user}' not found.")
        return c.serialize_user(request, ctx, user)

    @app.get("/2.0/workspaces")
    async def list_workspaces(request: Request) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        role = (request.query_params.get("role") or "").strip().lower()
        items: list[dict[str, Any]] = []
        for ws in ctx.store["workspaces"]:
            if role == "owner" and not user.get("_is_admin"):
                continue
            items.append(c.serialize_workspace(request, ctx, ws))
        return c.paginate(request, items, default_pagelen=10)

    @app.get("/2.0/workspaces/{workspace}")
    async def get_workspace(request: Request, workspace: str) -> dict[str, Any]:
        c.authenticate(request, ctx, required=False)
        ws = c.get_workspace(ctx, workspace)
        return c.serialize_workspace(request, ctx, ws)

    @app.get("/2.0/workspaces/{workspace}/members")
    async def list_workspace_members(request: Request, workspace: str) -> dict[str, Any]:
        c.authenticate(request, ctx, required=True)
        ws = c.get_workspace(ctx, workspace)
        ws_summary = c.serialize_workspace_summary(request, ctx, ws)
        members = sorted(ctx.store["users"], key=lambda u: u["username"])
        items: list[dict[str, Any]] = []
        for u in members:
            encoded_uid = quote(u["uuid"], safe="")
            items.append(
                {
                    "type": "workspace_membership",
                    "user": c.serialize_user_summary(request, ctx, u),
                    "workspace": ws_summary,
                    "permission": "owner" if u.get("_is_admin") else "collaborator",
                    "groups": c.user_groups(ctx, ws["slug"], u["username"]),
                    "links": {
                        "self": {
                            "href": c.api_url(
                                request, ctx, f"/2.0/workspaces/{ws['slug']}/members/{encoded_uid}"
                            )
                        }
                    },
                }
            )
        q = request.query_params.get("q")
        items = c.filter_q(
            items,
            q,
            {
                "user.username": "user.username",
                "user.nickname": "user.nickname",
                "permission": "permission",
            },
        )
        return c.paginate(request, items, default_pagelen=10)

    @app.get("/2.0/workspaces/{workspace}/permissions/repositories")
    async def list_workspace_repo_permissions(request: Request, workspace: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=True)
        assert viewer is not None
        ws = c.get_workspace(ctx, workspace)

        visible_repos = [
            r
            for r in ctx.store["repos"]
            if r["workspace_slug"].lower() == ws["slug"].lower()
            and c.can_access_repo(ctx, r, viewer, required_level="read")
        ]
        visible_repos.sort(key=lambda r: r["slug"])
        all_users = sorted(ctx.store["users"], key=lambda u: u["username"])

        items: list[dict[str, Any]] = []
        for repo in visible_repos:
            repo_summary = c.serialize_repo_summary(request, ctx, repo)
            for u in all_users:
                perm = c.effective_repo_permission(ctx, repo, u)
                if perm == "none":
                    continue
                encoded_uid = quote(u["uuid"], safe="")
                items.append(
                    {
                        "type": "repository_permission",
                        "permission": perm,
                        "user": c.serialize_user_summary(request, ctx, u),
                        "repository": repo_summary,
                        "links": {
                            "self": {
                                "href": c.api_url(
                                    request,
                                    ctx,
                                    f"/2.0/workspaces/{ws['slug']}/permissions/repositories/{repo['slug']}/{encoded_uid}",
                                )
                            }
                        },
                    }
                )

        q = request.query_params.get("q")
        items = c.filter_q(
            items,
            q,
            {
                "repository.slug": "repository.slug",
                "repository.name": "repository.name",
                "user.username": "user.username",
                "permission": "permission",
            },
        )
        return c.paginate(request, items, default_pagelen=10)
