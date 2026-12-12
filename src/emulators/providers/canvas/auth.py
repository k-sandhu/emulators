"""Canvas developer keys issue delegated, course-bound access."""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse

from emulators.core.auth import OAuthError, bearer_token, redirect_with_params
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record


def error(status: int, message: str) -> EmulatorError:
    return EmulatorError(status, {"errors": [{"message": message}]})


def user(ctx: ProviderContext, hint: str | None) -> Record:
    for p in ctx.world.active_employees:
        uid = int(p.id[1:])
        if str(hint).lower() in (p.id, p.email, str(uid)):
            return ctx.store["users"].get(str(uid))
    raise error(401, "Invalid access token.")


def current(ctx: ProviderContext, request: Request) -> Record:
    token = bearer_token(request) or request.query_params.get("access_token")
    grant = ctx.tokens.resolve(token)
    if not grant or grant.app_only:
        raise error(401, "Invalid access token.")
    route = re.sub(r"\{(\w+)\}", r":\1", request.scope["route"].path)
    route = route.replace("/users/self/profile", "/users/:user_id/profile").replace(
        "/users/self", "/users/:id"
    )
    if grant.scopes and not grant.has_scope(f"url:{request.method}|{route}"):
        raise error(401, "Insufficient scopes on access token.")
    return user(ctx, grant.user_id)


def install(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/login/oauth2/auth")
    async def authorize(request: Request) -> RedirectResponse:
        q = request.query_params
        if q.get("response_type") != "code" or not q.get("client_id") or not q.get("redirect_uri"):
            raise EmulatorError(400, {"error": "invalid_request"})
        account = user(ctx, q.get("login_hint", "p001"))
        code = ctx.tokens.issue_code(
            client_id=q["client_id"],
            user_id=str(account["id"]),
            scopes=q.get("scope", "").split(),
            redirect_uri=q["redirect_uri"],
            code_challenge=q.get("code_challenge"),
            code_challenge_method=q.get("code_challenge_method"),
        )
        return RedirectResponse(
            redirect_with_params(q["redirect_uri"], {"code": code.token, "state": q.get("state")}), 302
        )

    @app.post("/login/oauth2/token")
    async def token(request: Request) -> dict[str, Any]:
        form = {k: str(v) for k, v in (await request.form()).items()}
        try:
            if not form.get("client_secret"):
                raise OAuthError("invalid_client", status=401)
            client = ctx.tokens.authenticate_client(form.get("client_id"), form.get("client_secret"))
            cid = client["id"]
            flow = form.get("grant_type")
            if flow in ("authorization_code", "code"):
                grant = ctx.tokens.redeem_code(
                    form.get("code"),
                    client_id=cid,
                    redirect_uri=form.get("redirect_uri"),
                    code_verifier=form.get("code_verifier"),
                )
            elif flow == "refresh_token":
                grant = ctx.tokens.resolve(form.get("refresh_token"), "refresh")
                if not grant or grant.client_id != cid:
                    raise OAuthError("invalid_grant")
            else:
                raise OAuthError("unsupported_grant_type")
        except OAuthError as exc:
            raise EmulatorError(
                exc.status, {"error": exc.error, "error_description": exc.description}
            ) from exc
        account = user(ctx, grant.user_id)
        params = dict(client_id=cid, user_id=grant.user_id, scopes=grant.scopes)
        refresh = grant if flow == "refresh_token" else ctx.tokens.issue_refresh(**params, ttl=None)
        # Canvas replaces the current access token on refresh, retaining the original refresh token.
        sessions = ctx.store["_sessions"]
        previous = sessions.get(refresh.token)
        if previous:
            ctx.tokens.revoke(previous["access"])
        access = ctx.tokens.issue_access(**params, prefix="1/", extra={"refresh": refresh.token})
        sessions.put_as(refresh.token, {"access": access.token})
        result: Record = {
            "access_token": access.token,
            "user": {"id": account["id"], "name": account["name"]},
            "token_type": "Bearer",
            "expires_in": 3600,
        }
        if flow != "refresh_token":
            result.update(refresh_token=refresh.token, canvas_region="unknown")
        return result

    @app.delete("/login/oauth2/token")
    async def revoke(request: Request) -> Record:
        grant = ctx.tokens.resolve(bearer_token(request) or request.query_params.get("access_token"))
        if not grant or grant.app_only:
            raise error(401, "Invalid access token.")
        ctx.tokens.revoke(grant.token)
        if refresh := grant.extra.get("refresh"):
            ctx.tokens.revoke(refresh)
            ctx.store["_sessions"].delete(refresh)
        return {}
