"""Square seller tokens, error envelopes and query-bound opaque cursors."""

from __future__ import annotations

import base64
import json
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse

from emulators.core.auth import OAuthError, bearer_token, redirect_with_params
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import b64url, b64url_decode, stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

SCOPES = "MERCHANT_PROFILE_READ PAYMENTS_READ SETTLEMENTS_READ BANK_ACCOUNTS_READ"


def square_id(prefix: str, *parts: object, length: int = 26) -> str:
    raw = bytes.fromhex(stable_hash(prefix, *parts, length=40))
    return base64.b32encode(raw).decode()[:length]


def envelope(status: int, code: str, detail: str) -> Record:
    category = {401: "AUTHENTICATION_ERROR", 403: "AUTHENTICATION_ERROR", 429: "RATE_LIMIT_ERROR"}.get(
        status, "API_ERROR" if status >= 500 else "INVALID_REQUEST_ERROR"
    )
    return {"errors": [{"category": category, "code": code, "detail": detail}]}


def error(detail: str, code: str = "INVALID_VALUE", status: int = 400) -> EmulatorError:
    return EmulatorError(status, envelope(status, code, detail))


async def body(request: Request) -> Record:
    try:
        data = await request.json() if await request.body() else {}
    except ValueError as exc:
        raise error("Invalid JSON.", "BAD_REQUEST") from exc
    if not isinstance(data, dict):
        raise error("Expected an object.")
    return data


def strings(data: Record, key: str) -> list[str]:
    items = data.get(key, [])
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise error(f"Invalid {key}.")
    return items


def page(data: Record, key: str, rows: list[Record], maximum: int) -> Record:
    limit = data.get("limit", maximum)
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise error("Invalid limit.")
    params = {k: v for k, v in data.items() if k != "cursor"}
    digest = stable_hash(key, json.dumps(params, sort_keys=True))
    start = 0
    if token := data.get("cursor"):
        try:
            encoded, signature = b64url_decode(str(token)).decode().split(":")
            start = int(encoded)
            if start < 0 or digest != signature:
                raise ValueError
        except ValueError as exc:
            raise error("Invalid cursor.", "BAD_REQUEST") from exc
    result: Record = {key: rows[start : start + limit]}
    if start + limit < len(rows):
        result["cursor"] = b64url(f"{start + limit}:{digest}".encode())
    return result


def require(ctx: ProviderContext, request: Request, scope: str) -> None:
    grant = ctx.tokens.resolve(bearer_token(request))
    if not grant:
        raise error("This request could not be authorized.", "UNAUTHORIZED", 401)
    if not grant.app_only and not any(grant.user_id in (e.id, e.email) for e in ctx.world.active_employees):
        raise error("Invalid seller.", "UNAUTHORIZED", 401)
    if (grant.scopes or grant.extra.get("oauth")) and not grant.has_scope(scope):
        raise error(f"Insufficient permissions: {scope}.", "INSUFFICIENT_SCOPES", 403)


def install_auth(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/oauth2/authorize")
    async def authorize(request: Request) -> RedirectResponse:
        q = request.query_params
        if not q.get("client_id"):
            raise error("Missing client_id.", "MISSING_REQUIRED_PARAMETER")
        registered = ctx.tokens.client(q["client_id"]) or {}
        callback = q.get("redirect_uri") or next(
            iter(registered.get("redirect_uris", [])), "https://client.example/callback"
        )
        hint = q.get("login_hint", "p001")
        seller = next((p for p in ctx.world.active_employees if hint in (p.id, p.email)), None)
        if not seller:
            raise error("Unknown seller.", "UNAUTHORIZED", 401)
        code = ctx.tokens.issue_code(
            client_id=q["client_id"],
            user_id=seller.id,
            scopes=q.get("scope", SCOPES).split(),
            redirect_uri=q.get("redirect_uri"),
            code_challenge=q.get("code_challenge"),
            code_challenge_method="S256",
        )
        return RedirectResponse(
            redirect_with_params(callback, {"code": code.token, "state": q.get("state")}), 302
        )

    @app.post("/oauth2/token")
    async def token(request: Request) -> Record:
        data = await body(request)
        for key in ("client_id", "client_secret", "code", "code_verifier", "refresh_token", "redirect_uri"):
            if key in data and not isinstance(data[key], str):
                raise error(f"Invalid {key}.")
        try:
            client = ctx.tokens.authenticate_client(
                data.get("client_id"), data.get("client_secret"), require_secret=not data.get("code_verifier")
            )
            cid = client["id"]
            flow = data.get("grant_type")
            if flow == "authorization_code":
                grant = ctx.tokens.redeem_code(
                    data.get("code"),
                    client_id=cid,
                    redirect_uri=data.get("redirect_uri"),
                    code_verifier=data.get("code_verifier"),
                )
            elif flow == "refresh_token":
                grant = ctx.tokens.resolve(data.get("refresh_token"), "refresh")
                if not grant or grant.client_id != cid:
                    raise OAuthError("invalid_grant")
            else:
                raise OAuthError("unsupported_grant_type")
        except OAuthError as exc:
            raise error(exc.description or exc.error, "INVALID_REQUEST") from exc
        requested = strings(data, "scopes") if flow == "refresh_token" else []
        scopes = [s for s in grant.scopes if not requested or s in requested]
        args = dict(client_id=cid, user_id=grant.user_id, scopes=scopes, extra={"oauth": True})
        ttl = timedelta(days=1 if data.get("short_lived") else 30)
        access = ctx.tokens.issue_access(**args, prefix="EAAA", ttl=ttl)
        refresh = grant if flow == "refresh_token" else ctx.tokens.issue_refresh(**args, ttl=None)
        return {
            "access_token": access.token,
            "token_type": "bearer",
            "expires_at": isoformat_z(access.expires_at),
            "merchant_id": ctx.store.meta["merchant_id"],
            "refresh_token": refresh.token,
        }
