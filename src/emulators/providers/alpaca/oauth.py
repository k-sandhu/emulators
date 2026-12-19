"""Local paper-account authorization for an Alpaca third-party client."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from emulators.core.auth import OAuthError, redirect_with_params
from emulators.core.provider import ProviderContext

from .book import Record, error


def build_oauth(app: FastAPI, ctx: ProviderContext) -> None:
    def ensure_host(request: Request, expected: str) -> None:
        host = request.headers.get("x-forwarded-host", request.headers.get("host", "")).split(":")[0].lower()
        if host in ctx.provider.hosts and host != expected:
            raise error(404, "endpoint not found")

    @app.exception_handler(OAuthError)
    async def auth_error(request: Request, exc: OAuthError) -> JSONResponse:
        return JSONResponse(
            {"error": exc.error, "error_description": exc.description}, status_code=exc.status
        )

    @app.get("/oauth/authorize")
    async def authorize(request: Request) -> RedirectResponse:
        ensure_host(request, "app.alpaca.markets")
        q = request.query_params
        if q.get("response_type") != "code" or q.get("env", "paper") != "paper":
            raise OAuthError("invalid_request", "Only paper authorization codes are supported.")
        client = ctx.tokens.authenticate_client(q.get("client_id"), None, require_secret=False)
        target = q.get("redirect_uri", "")
        try:
            url = urlsplit(target)
            valid = url.scheme in ("http", "https") and url.hostname and not url.fragment
        except ValueError:
            valid = False
        if not valid or (client["redirect_uris"] and target not in client["redirect_uris"]):
            raise OAuthError("invalid_request", "Invalid redirect_uri.")
        owner = q.get("login_hint", ctx.world.active_employees[0].id)
        if "@" in owner and (p := ctx.world.person_by_email(owner)):
            owner = p.id
        if not ctx.store.collection("accounts").first(owner=owner):
            raise OAuthError("access_denied", "Unknown paper account.")
        code = ctx.tokens.issue_code(
            client_id=client["id"], user_id=owner, scopes=q.get("scope", "").split(), redirect_uri=target
        )
        return RedirectResponse(
            redirect_with_params(target, {"code": code.token, "state": q.get("state")}), 302
        )

    @app.post("/oauth/token")
    async def token(request: Request) -> Record:
        ensure_host(request, "api.alpaca.markets")
        form = {key: str(value) for key, value in (await request.form()).items()}
        if (
            form.get("grant_type") != "authorization_code"
            or not form.get("client_secret")
            or not form.get("redirect_uri")
        ):
            raise OAuthError(
                "invalid_request", "Expected authorization_code, client_secret and redirect_uri."
            )
        client = ctx.tokens.authenticate_client(form.get("client_id"), form["client_secret"])
        code = ctx.tokens.redeem_code(
            form.get("code"), client_id=client["id"], redirect_uri=form["redirect_uri"], code_verifier=None
        )
        grant = ctx.tokens.issue_access(
            user_id=code.user_id,
            client_id=code.client_id,
            scopes=code.scopes,
            ttl=None,
            extra={"oauth": True},
        )
        return {"access_token": grant.token, "token_type": "bearer", "scope": " ".join(grant.scopes)}
