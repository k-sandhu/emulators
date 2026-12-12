"""Intercom OAuth 2.0 (app.intercom.com / api.intercom.io) and GET /me routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from emulators.core.auth import OAuthError, redirect_with_params, render_account_picker
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record

from .common import authenticate, error, public_record, resolve_admin_by_ref


async def _parse_token_payload(request: Request) -> dict[str, Any]:
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except ValueError:
            return {}
    if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
        form = await request.form()
        return {k: str(v) for k, v in form.items()}
    # Fallback: try JSON, then form/query params.
    raw = await request.body()
    if raw:
        try:
            body = await request.json()
            if isinstance(body, dict):
                return body
        except ValueError:
            pass
    return dict(request.query_params)


def register_auth(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/oauth")
    async def oauth_authorize(
        request: Request,
        client_id: str = "intercom-local-client",
        state: str | None = None,
        redirect_uri: str | None = None,
        login_hint: str | None = None,
        code_challenge: str | None = None,
        code_challenge_method: str | None = None,
    ) -> Any:
        target_redirect = redirect_uri or "https://localhost/intercom/callback"
        if login_hint:
            admin = resolve_admin_by_ref(ctx, login_hint)
            if admin is None:
                raise error(400, "parameter_invalid", f"Unknown Intercom admin '{login_hint}'.")
            grant = ctx.tokens.issue_code(
                client_id=client_id,
                user_id=str(admin.get("_world_id") or admin["id"]),
                scopes=["read", "write"],
                redirect_uri=target_redirect,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
            )
            url = redirect_with_params(target_redirect, {"code": grant.token, "state": state})
            return RedirectResponse(url, status_code=302)

        base_params = {
            k: v
            for k, v in {
                "client_id": client_id,
                "state": state,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
            }.items()
            if v is not None
        }
        action_base = f"{external_base(request)}/oauth"
        if base_params:
            action_base = f"{action_base}?{urlencode(base_params)}"

        accounts = [
            {
                "display_name": f"{a['name']} ({'Admin' if a.get('is_admin') else 'Team Agent'})",
                "email": a["email"],
                "login_hint": a["email"],
            }
            for a in ctx.store.collection("admins").values()[:12]
        ]
        html = render_account_picker(
            provider_title="Intercom",
            app_name=client_id,
            scopes=["Read and write workspace conversations, contacts, articles, and tickets"],
            accounts=accounts,
            action_base=action_base,
        )
        return HTMLResponse(html)

    @app.post("/auth/eagle/token")
    async def oauth_token(request: Request) -> Record:
        payload = await _parse_token_payload(request)
        client_id = payload.get("client_id")
        client_secret = payload.get("client_secret")
        code = payload.get("code")
        redirect_uri = payload.get("redirect_uri")
        code_verifier = payload.get("code_verifier")

        try:
            ctx.tokens.authenticate_client(client_id, client_secret)
            code_grant = ctx.tokens.redeem_code(
                code,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
            )
        except OAuthError as exc:
            raise error(exc.status, exc.error, exc.description) from exc

        access = ctx.tokens.issue_access(
            client_id=code_grant.client_id,
            user_id=code_grant.user_id,
            scopes=code_grant.scopes,
            ttl=timedelta(days=365),
            prefix="dG9rO",
        )
        return {
            "type": "token",
            "token": access.token,
            "access_token": access.token,
            "token_type": "Bearer",
        }

    @app.get("/me")
    async def get_me(request: Request) -> Record:
        actor = authenticate(request, ctx)
        out = public_record(actor)
        out["app"] = dict(ctx.store.meta.get("workspace") or {})
        return out
