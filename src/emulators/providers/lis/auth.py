"""OAuth 2.0, API-key authentication, and clinical RBAC for the LIS provider."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from emulators.core.auth import (
    OAuthError,
    basic_credentials,
    bearer_token,
    redirect_with_params,
    render_account_picker,
)
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, external_base, url_for_host
from emulators.core.store import Record
from emulators.world.model import Person

FHIR_JSON = "application/fhir+json"
DEFAULT_API_KEY = "lis_test_local"
PRIVILEGED_SCOPES = frozenset({"lab:admin", "lab:tech", "lab:pathologist"})
ORDER_WRITE_SCOPES = frozenset({"lab:admin", "lab:tech", "lab:pathologist", "lab:order", "orders:write"})

FHIR_ISSUES = {
    400: "invalid",
    401: "login",
    403: "forbidden",
    404: "not-found",
    405: "not-supported",
    409: "conflict",
    422: "processing",
    429: "throttled",
}


def fhir_outcome(status: int, message: str) -> Record:
    return {
        "resourceType": "OperationOutcome",
        "issue": [
            {
                "severity": "error",
                "code": FHIR_ISSUES.get(status, "exception"),
                "diagnostics": message,
            }
        ],
    }


def lis_error(
    status: int,
    code: str,
    message: str,
    *,
    fhir: bool = False,
) -> EmulatorError:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    if fhir:
        return EmulatorError(status, fhir_outcome(status, message), headers=headers, media_type=FHIR_JSON)
    return EmulatorError(status, {"error": {"code": code, "message": message}}, headers=headers)


@dataclass(frozen=True)
class Principal:
    """Resolved caller identity and lab access privileges."""

    kind: str  # "api_key" | "app" | "user"
    actor_id: str
    person_id: str | None
    full_access: bool
    scopes: tuple[str, ...]

    def can_read_patient(self, mrn: str) -> bool:
        return self.full_access or self.person_id == mrn

    def can_access_order(self, order: Record) -> bool:
        if self.full_access:
            return True
        return self.person_id in (order.get("patient_mrn"), order.get("ordering_provider_id"))

    def can_create_order_for(self, patient_mrn: str) -> bool:
        if self.full_access:
            return True
        if self.person_id == patient_mrn:
            return True
        return bool(set(self.scopes) & ORDER_WRITE_SCOPES)


def _find_employee(ctx: ProviderContext, user_ref: str | None) -> Person | None:
    if not user_ref:
        return None
    needle = user_ref.strip().lower()
    for person in ctx.world.active_employees:
        if needle in (person.id.lower(), person.email.lower()):
            return person
    return None


def authenticate(request: Request, ctx: ProviderContext, *, fhir: bool = False) -> Principal:
    """Resolve API key or Bearer token into a :class:`Principal`, or raise vendor 401/403."""
    api_key = request.headers.get("x-api-key")
    expected_key = ctx.setting("API_KEY", DEFAULT_API_KEY)
    if api_key is not None:
        if expected_key and api_key == expected_key:
            return Principal(
                kind="api_key",
                actor_id="api_key:system",
                person_id=None,
                full_access=True,
                scopes=("lab:admin",),
            )
        raise lis_error(401, "INVALID_API_KEY", "Invalid or inactive API key.", fhir=fhir)

    token = bearer_token(request)
    if not token:
        raise lis_error(401, "UNAUTHORIZED", "Missing Bearer token or X-API-Key header.", fhir=fhir)

    grant = ctx.tokens.resolve(token)
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise lis_error(401, "TOKEN_EXPIRED", "Access token has expired.", fhir=fhir)
        raise lis_error(401, "INVALID_TOKEN", "Invalid or revoked access token.", fhir=fhir)

    if grant.app_only:
        return Principal(
            kind="app",
            actor_id=f"app:{grant.client_id}",
            person_id=None,
            full_access=True,
            scopes=tuple(grant.scopes),
        )

    person = _find_employee(ctx, grant.user_id)
    if person is None:
        raise lis_error(
            403, "FORBIDDEN", "Authenticated principal is not an active directory user.", fhir=fhir
        )

    has_priv_scope = bool(set(grant.scopes) & PRIVILEGED_SCOPES)
    return Principal(
        kind="user",
        actor_id=person.id,
        person_id=person.id,
        full_access=bool(person.is_admin or has_priv_scope),
        scopes=tuple(grant.scopes),
    )


def require_lab_access(principal: Principal, action: str, *, fhir: bool = False) -> None:
    if not principal.full_access:
        raise lis_error(
            403,
            "FORBIDDEN",
            f"Lab staff privileges required to {action}.",
            fhir=fhir,
        )


def mount_oauth(app: FastAPI, ctx: ProviderContext) -> None:
    """Register OAuth 2.0 authorize, token, and JWKS endpoints."""

    @app.exception_handler(OAuthError)
    async def _oauth_error(_: Request, exc: OAuthError) -> JSONResponse:
        return JSONResponse(
            {"error": exc.error, "error_description": exc.description},
            status_code=exc.status,
        )

    @app.get("/oauth2/jwks")
    async def jwks() -> Record:
        return ctx.signing_key.jwks()

    @app.get("/oauth2/authorize")
    async def authorize(request: Request) -> Response:
        q = request.query_params
        client = ctx.tokens.authenticate_client(q.get("client_id"), None, require_secret=False)
        redirect_uri = q.get("redirect_uri", "")
        try:
            dest = urlsplit(redirect_uri)
            valid = bool(dest.scheme in ("https", "http") and dest.hostname and not dest.fragment)
        except ValueError:
            valid = False
        if not valid or (client["redirect_uris"] and redirect_uri not in client["redirect_uris"]):
            raise OAuthError("invalid_request", "Invalid or missing redirect_uri.")
        if q.get("response_type") != "code":
            raise OAuthError("unsupported_response_type", "Only response_type=code is supported.")
        method = q.get("code_challenge_method")
        if q.get("code_challenge") and method not in (None, "S256", "plain"):
            raise OAuthError("invalid_request", "Unsupported code_challenge_method.")

        scopes = q.get("scope", "lab:read").split()
        hint = q.get("login_hint")
        if not hint:
            accounts = [
                {"display_name": p.display_name, "email": p.email, "login_hint": p.email}
                for p in ctx.world.active_employees
            ]
            html = render_account_picker(
                provider_title=ctx.provider.title,
                app_name=client["name"],
                scopes=scopes,
                accounts=accounts,
                action_base=str(request.url),
            )
            return HTMLResponse(html)

        person = _find_employee(ctx, hint)
        if person is None:
            raise OAuthError("access_denied", f"Unknown login_hint '{hint}'.")

        code = ctx.tokens.issue_code(
            client_id=client["id"],
            user_id=person.id,
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=q.get("code_challenge"),
            code_challenge_method=method or ("plain" if q.get("code_challenge") else None),
            nonce=q.get("nonce"),
        )
        return RedirectResponse(
            redirect_with_params(redirect_uri, {"code": code.token, "state": q.get("state")}),
            status_code=302,
        )

    @app.post("/oauth2/token")
    async def token(request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            raw = await request.json()
            form = {str(k): str(v) for k, v in raw.items() if v is not None}
        else:
            form = {k: str(v) for k, v in (await request.form()).items()}

        client_id, client_secret = basic_credentials(request) or (
            form.get("client_id"),
            form.get("client_secret"),
        )
        grant_type = form.get("grant_type")
        require_secret = grant_type == "client_credentials"
        ctx.tokens.authenticate_client(client_id, client_secret, require_secret=require_secret)

        assert client_id is not None
        prior = None
        if grant_type == "authorization_code":
            prior = ctx.tokens.redeem_code(
                form.get("code"),
                client_id=client_id,
                redirect_uri=form.get("redirect_uri"),
                code_verifier=form.get("code_verifier"),
            )
            scopes = prior.scopes
            user_id = prior.user_id
            app_only = False
        elif grant_type == "refresh_token":
            prior = ctx.tokens.resolve(form.get("refresh_token"), "refresh")
            if prior is None or prior.client_id != client_id:
                raise OAuthError("invalid_grant", "Invalid or expired refresh_token.")
            requested_scopes = form.get("scope", "").split()
            scopes = requested_scopes or prior.scopes
            user_id = prior.user_id
            app_only = prior.app_only
        elif grant_type == "client_credentials":
            scopes = form.get("scope", "lab:admin").split()
            user_id = None
            app_only = True
        else:
            raise OAuthError("unsupported_grant_type", f"Unsupported grant_type '{grant_type}'.")

        access = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=user_id,
            scopes=scopes,
            app_only=app_only,
        )
        body: Record = {
            "access_token": access.token,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": " ".join(scopes),
        }
        if grant_type in ("authorization_code", "refresh_token") and user_id:
            refresh = ctx.tokens.issue_refresh(
                client_id=client_id,
                user_id=user_id,
                scopes=scopes,
                app_only=False,
            )
            body["refresh_token"] = refresh.token
        if "openid" in scopes and user_id:
            now_ts = ctx.clock.timestamp()
            issuer = url_for_host(request, ctx, ctx.provider.hosts[0], "/oauth2")
            claims: Record = {
                "iss": issuer,
                "aud": client_id,
                "sub": user_id,
                "iat": now_ts,
                "exp": now_ts + 3600,
            }
            if prior and prior.nonce:
                claims["nonce"] = prior.nonce
            body["id_token"] = ctx.signing_key.sign(claims)
        return JSONResponse(body, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def base_url_for_links(request: Request) -> str:
    return external_base(request)
