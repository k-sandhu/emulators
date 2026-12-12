"""Delegated Clio Manage OAuth tokens are tied to the issuing data region."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse

from emulators.core.auth import OAuthError, bearer_token, redirect_with_params
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.world.model import Person

from .http import error


def region(request: Request) -> str:
    host = (request.headers.get("x-forwarded-host") or request.url.hostname or "").split(":")[0]
    return host if host.endswith(".app.clio.com") else "app.clio.com"


def identity(ctx: ProviderContext, hint: str | None) -> Person:
    for person in ctx.world.active_employees:
        if str(hint).lower() in (person.id, person.email, str(int(person.id[1:]))):
            return person
    raise error(401, "Invalid user.")


def current(ctx: ProviderContext, request: Request) -> Person:
    grant = ctx.tokens.resolve(bearer_token(request))
    if not grant or grant.app_only or grant.extra.get("region", region(request)) != region(request):
        raise error(401, "The access token is invalid.")
    return identity(ctx, grant.user_id)


def install(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/oauth/authorize")
    async def authorize(request: Request) -> RedirectResponse:
        q = request.query_params
        if q.get("response_type") != "code" or not q.get("client_id") or not q.get("redirect_uri"):
            raise EmulatorError(400, {"error": "invalid_request"})
        actor = identity(ctx, q.get("login_hint", "p001"))
        grant = ctx.tokens.issue_code(
            client_id=q["client_id"],
            user_id=actor.id,
            scopes=[],
            redirect_uri=q["redirect_uri"],
            extra={"region": region(request)},
        )
        return RedirectResponse(
            redirect_with_params(q["redirect_uri"], {"code": grant.token, "state": q.get("state")}), 302
        )

    @app.post("/oauth/token")
    async def token(request: Request) -> Record:
        form = {k: str(v) for k, v in (await request.form()).items()}
        try:
            if not form.get("client_secret"):
                raise OAuthError("invalid_client", status=401)
            client = ctx.tokens.authenticate_client(form.get("client_id"), form["client_secret"])
            cid = client["id"]
            flow = form.get("grant_type")
            if flow == "authorization_code":
                if not form.get("redirect_uri"):
                    raise OAuthError("invalid_request")
                code = ctx.tokens.resolve(form.get("code"), "code")
                if not code or code.extra.get("region") != region(request):
                    raise OAuthError("invalid_grant")
                grant = ctx.tokens.redeem_code(
                    form["code"], client_id=cid, redirect_uri=form["redirect_uri"], code_verifier=None
                )
            elif flow == "refresh_token":
                grant = ctx.tokens.resolve(form.get("refresh_token"), "refresh")
                if not grant or grant.client_id != cid or grant.extra.get("region") != region(request):
                    raise OAuthError("invalid_grant")
            else:
                raise OAuthError("unsupported_grant_type")
        except OAuthError as exc:
            raise EmulatorError(
                exc.status, {"error": exc.error, "error_description": exc.description}
            ) from exc
        args = dict(client_id=cid, user_id=grant.user_id, extra=grant.extra)
        token = ctx.tokens.issue_access(**args, ttl=timedelta(days=30))
        result: Record = {"token_type": "bearer", "expires_in": 2592000, "access_token": token.token}
        if flow == "authorization_code":
            result["refresh_token"] = ctx.tokens.issue_refresh(**args, ttl=None).token
        return result

    @app.post("/oauth/deauthorize")
    async def revoke(request: Request) -> Response:
        current(ctx, request)
        token = str((await request.form()).get("token", ""))
        if token != bearer_token(request):
            raise error(400, "Invalid token.")
        ctx.tokens.revoke(token)
        return Response(status_code=200)
