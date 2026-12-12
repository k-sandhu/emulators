"""SMART standalone authorization and patient-compartment access checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from emulators.core.auth import Grant, OAuthError, basic_credentials, bearer_token, redirect_with_params
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, url_for_host

from .records import FHIR_JSON, Record, patient_id

ISSUES = {
    400: "invalid",
    401: "login",
    403: "forbidden",
    404: "not-found",
    405: "not-supported",
    406: "not-supported",
    415: "not-supported",
    422: "processing",
    429: "throttled",
}


def outcome(status: int, message: str) -> Record:
    return {
        "resourceType": "OperationOutcome",
        "issue": [{"severity": "error", "code": ISSUES.get(status, "exception"), "diagnostics": message}],
    }


def failure(status: int, message: str) -> EmulatorError:
    return EmulatorError(
        status,
        outcome(status, message),
        media_type=FHIR_JSON,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else {},
    )


def patient_for(ctx: ProviderContext, user: str | None) -> str | None:
    return next(
        (patient_id(p) for p in ctx.world.active_employees if user in (p.id, p.email, patient_id(p))), None
    )


def permitted(grant: Grant, resource: str, action: str) -> bool:
    if not grant.scopes:
        return True  # Local control-plane tokens with default permissions.
    for scope in grant.scopes:
        match = re.fullmatch(r"(patient|user|system)/(\*|[A-Za-z]+)\.(read|write|\*|[cruds]+)", scope)
        if not match:
            continue
        context, target, permission = match.groups()
        if (context == "system") != grant.app_only or target not in ("*", resource):
            continue
        actions = {"read": "rs", "write": "cud", "*": "cruds"}.get(permission, permission)
        if action in actions:
            return True
    return False


def access(
    request: Request, ctx: ProviderContext, resource: str, action: str, *, system_only: bool = False
) -> str | None:
    """Return a Patient reference restriction. Only system grants can span charts."""
    grant = ctx.tokens.resolve(bearer_token(request))
    if not grant:
        raise failure(401, "Missing or expired access token.")
    if not permitted(grant, resource, action) or (system_only and not grant.app_only):
        raise failure(403, "Insufficient SMART permissions.")
    if grant.app_only:
        return None
    pid = patient_for(ctx, grant.user_id)
    if not pid:
        raise failure(403, "No patient context.")
    return "Patient/" + pid


@dataclass(frozen=True)
class Smart:
    host: str
    authorize: str
    token: str
    keys: str

    def configuration(self, request: Request, ctx: ProviderContext) -> Record:
        return {
            "authorization_endpoint": url_for_host(request, ctx, self.host, self.authorize),
            "token_endpoint": url_for_host(request, ctx, self.host, self.token),
            "jwks_uri": url_for_host(request, ctx, self.host, self.keys),
            "issuer": url_for_host(request, ctx, self.host, self.token.rsplit("/", 1)[0]),
            "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
            "response_types_supported": ["code"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
            "code_challenge_methods_supported": ["S256"],
            "capabilities": [
                "launch-standalone",
                "client-public",
                "context-standalone-patient",
                "permission-patient",
                "permission-v1",
                "permission-v2",
                "sso-openid-connect",
            ],
        }

    def mount(self, app: FastAPI, ctx: ProviderContext, root: str) -> None:
        @app.exception_handler(OAuthError)
        async def oauth_error(request: Request, error: OAuthError) -> JSONResponse:
            return JSONResponse(
                {"error": error.error, "error_description": error.description}, status_code=error.status
            )

        @app.get(root + "/.well-known/smart-configuration")
        async def configuration(request: Request) -> Record:
            return self.configuration(request, ctx)

        @app.get(self.keys)
        async def jwks() -> Record:
            return ctx.signing_key.jwks()

        @app.get(self.authorize)
        async def authorize(request: Request) -> RedirectResponse:
            q = request.query_params
            client = ctx.tokens.authenticate_client(q.get("client_id"), None, require_secret=False)
            redirect = q.get("redirect_uri", "")
            try:
                dest = urlsplit(redirect)
                valid = dest.scheme in ("https", "http") and dest.hostname and not dest.fragment
            except ValueError:
                valid = False
            if not valid or (client["redirect_uris"] and redirect not in client["redirect_uris"]):
                raise OAuthError("invalid_request", "Invalid redirect_uri.")
            if q.get("response_type") != "code":
                raise OAuthError("unsupported_response_type", "Expected code.")
            if "aud" in q and q["aud"].rstrip("/") not in {
                url_for_host(request, ctx, host, root) for host in ctx.provider.hosts
            }:
                raise OAuthError("invalid_request", "Invalid FHIR audience.")
            if q.get("code_challenge") and q.get("code_challenge_method") != "S256":
                raise OAuthError("invalid_request", "Expected S256.")
            pid = patient_for(ctx, q.get("login_hint", ctx.world.active_employees[0].id))
            if not pid:
                raise OAuthError("access_denied", "Unknown login_hint.")
            scopes = q.get("scope", "patient/*.rs").split()
            if not scopes or any(s.startswith("system/") for s in scopes):
                raise OAuthError("invalid_scope", "Expected patient or user scopes.")
            code = ctx.tokens.issue_code(
                client_id=client["id"],
                user_id=pid,
                scopes=scopes,
                redirect_uri=redirect,
                code_challenge=q.get("code_challenge"),
                code_challenge_method=q.get("code_challenge_method"),
                nonce=q.get("nonce"),
            )
            return RedirectResponse(
                redirect_with_params(redirect, {"code": code.token, "state": q.get("state")}), 302
            )

        @app.post(self.token)
        async def token(request: Request) -> JSONResponse:
            form = {k: str(v) for k, v in (await request.form()).items()}
            client_id, secret = basic_credentials(request) or (
                form.get("client_id"),
                form.get("client_secret"),
            )
            kind = form.get("grant_type")
            # Sandbox backend clients commonly send only a signed assertion. In lenient mode,
            # use its subject for identification only, never for scopes or user selection.
            if (
                kind == "client_credentials"
                and not client_id
                and ctx.tokens.lenient_clients
                and form.get("client_assertion")
            ):
                try:
                    claims = jwt.decode(form["client_assertion"], options={"verify_signature": False})
                    client_id = claims.get("sub")
                    if not isinstance(client_id, str):
                        raise OAuthError("invalid_client", "Missing assertion subject.", 401)
                except jwt.InvalidTokenError as exc:
                    raise OAuthError("invalid_client", "Malformed client assertion.", 401) from exc
            ctx.tokens.authenticate_client(client_id, secret)
            prior = None
            if kind == "authorization_code":
                if not form.get("redirect_uri"):
                    raise OAuthError("invalid_request", "Missing redirect_uri.")
                prior = ctx.tokens.redeem_code(
                    form.get("code"),
                    client_id=client_id,
                    redirect_uri=form["redirect_uri"],
                    code_verifier=form.get("code_verifier"),
                )
            elif kind == "refresh_token":
                prior = ctx.tokens.resolve(form.get("refresh_token"), "refresh")
                if not prior or prior.client_id != client_id:
                    raise OAuthError("invalid_grant", "Invalid refresh token.")
            elif kind != "client_credentials":
                raise OAuthError("unsupported_grant_type", "Unsupported grant type.")
            scopes = prior.scopes if prior else form.get("scope", "system/*.rs").split()
            if not prior and (not scopes or any(not s.startswith("system/") for s in scopes)):
                raise OAuthError("invalid_scope", "Expected system scopes.")
            pid = prior.user_id if prior else None
            grant = ctx.tokens.issue_access(
                client_id=client_id, user_id=pid, scopes=scopes, app_only=not prior
            )
            result: Record = {
                "access_token": grant.token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": " ".join(scopes),
            }
            if pid and prior:
                result["patient"] = pid
                if kind == "authorization_code" and grant.has_scope("offline_access", "online_access"):
                    refresh = ctx.tokens.issue_refresh(client_id=client_id, user_id=pid, scopes=scopes)
                    result["refresh_token"] = refresh.token
                if "openid" in scopes:
                    now = ctx.clock.timestamp()
                    claims = {
                        "iss": self.configuration(request, ctx)["issuer"],
                        "aud": client_id,
                        "sub": pid,
                        "iat": now,
                        "exp": now + 3600,
                    }
                    if prior.nonce:
                        claims["nonce"] = prior.nonce
                    if "fhirUser" in scopes:
                        claims["fhirUser"] = url_for_host(
                            request, ctx, ctx.provider.hosts[0], root + "/Patient/" + pid
                        )
                    result["id_token"] = ctx.signing_key.sign(claims)
            return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
