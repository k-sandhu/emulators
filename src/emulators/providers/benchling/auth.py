"""Authentication, OAuth 2.0 token endpoint, and project/folder RBAC for Benchling LIMS."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from emulators.core.auth import OAuthError, basic_credentials, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.world.model import Person

DEFAULT_API_KEY = "sk_benchling_local"

ERROR_TYPE_MAP: dict[str, str] = {
    "BadRequest": "invalid_request_error",
    "InvalidAuthenticationToken": "authentication_error",
    "Forbidden": "forbidden",
    "NotFound": "not_found",
    "Conflict": "conflict",
    "Gone": "gone",
    "TooManyRequests": "rate_limit_error",
    "InternalServerError": "internal_server_error",
    "BadGateway": "bad_gateway",
    "ServiceUnavailable": "service_unavailable",
    "GatewayTimeout": "gateway_timeout",
    "MethodNotAllowed": "method_not_allowed",
}


def format_error_body(status: int, code: str, message: str, user_message: str | None = None) -> Record:
    """Build the Benchling REST API v2 error envelope."""
    err_type = ERROR_TYPE_MAP.get(code, code.lower() if code else f"http_{status}")
    return {
        "error": {
            "type": err_type,
            "message": message,
            "userMessage": user_message or message,
        }
    }


def benchling_error(
    status: int,
    error_type: str,
    message: str,
    *,
    user_message: str | None = None,
) -> EmulatorError:
    """Raise an :class:`EmulatorError` formatted with Benchling's error envelope."""
    headers = {"WWW-Authenticate": 'Basic realm="Benchling", Bearer'} if status == 401 else {}
    return EmulatorError(
        status,
        format_error_body(status, error_type, message, user_message=user_message),
        headers=headers,
    )


def user_summary(person: Person) -> Record:
    """Render a world person in Benchling's compact user summary wire shape."""
    return {
        "id": person.id,
        "handle": person.username,
        "name": person.display_name,
    }


def find_employee(ctx: ProviderContext, user_ref: str | None) -> Person | None:
    if not user_ref:
        return None
    needle = user_ref.strip().lower()
    for person in ctx.world.active_employees:
        if needle in (person.id.lower(), person.email.lower(), person.username.lower()):
            return person
    return None


@dataclass(frozen=True)
class Principal:
    """Resolved caller identity and tenant-level access flags."""

    kind: str  # "api_key" | "app" | "user"
    actor_id: str
    person_id: str | None
    full_access: bool
    scopes: tuple[str, ...]
    handle: str
    display_name: str

    def as_creator(self) -> Record:
        return {
            "id": self.person_id or self.actor_id,
            "handle": self.handle,
            "name": self.display_name,
        }


def authenticate(request: Request, ctx: ProviderContext) -> Principal:
    """Authenticate via HTTP Basic API key or OAuth 2.0 / control-plane Bearer token."""
    basic = basic_credentials(request)
    if basic is not None:
        username, password = basic
        expected_key = ctx.setting("API_KEY", DEFAULT_API_KEY)
        if expected_key and username == expected_key and password == "":
            return Principal(
                kind="api_key",
                actor_id="api_key:system",
                person_id=None,
                full_access=True,
                scopes=("benchling:admin",),
                handle="api_key",
                display_name="Benchling API Key",
            )
        raise benchling_error(401, "authentication_error", "Invalid API key credentials.")

    token = bearer_token(request)
    if not token:
        raise benchling_error(
            401,
            "authentication_error",
            "Missing authentication credentials. Provide HTTP Basic API key or Bearer token.",
        )

    grant = ctx.tokens.resolve(token)
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise benchling_error(401, "authentication_error", "Access token has expired.")
        raise benchling_error(401, "authentication_error", "Invalid or revoked access token.")

    if grant.app_only:
        return Principal(
            kind="app",
            actor_id=f"app:{grant.client_id}",
            person_id=None,
            full_access=True,
            scopes=tuple(grant.scopes),
            handle=grant.client_id,
            display_name=f"App ({grant.client_id})",
        )

    person = find_employee(ctx, grant.user_id)
    if person is None:
        raise benchling_error(
            403,
            "forbidden",
            "Authenticated user is not an active tenant member.",
        )

    return Principal(
        kind="user",
        actor_id=person.id,
        person_id=person.id,
        full_access=bool(person.is_admin),
        scopes=tuple(grant.scopes),
        handle=person.username,
        display_name=person.display_name,
    )


def require_admin(principal: Principal, action: str) -> None:
    if not principal.full_access:
        raise benchling_error(
            403,
            "forbidden",
            f"Admin or app-only privileges are required to {action}.",
        )


def project_id_for_folder(ctx: ProviderContext, folder_id: str | None) -> str | None:
    if not folder_id:
        return None
    folder = ctx.store["folders"].get(folder_id)
    if folder is None:
        return None
    pid = folder.get("projectId")
    return str(pid) if pid else None


def can_read_project(ctx: ProviderContext, principal: Principal, project_id: str | None) -> bool:
    if principal.full_access or not project_id:
        return True
    acl = ctx.store["_acls"].get(project_id)
    if acl is None:
        return True
    if acl.get("visibility") == "shared":
        return True
    return principal.person_id == acl.get("owner_id") or principal.person_id in acl.get("member_ids", [])


def can_write_project(
    ctx: ProviderContext,
    principal: Principal,
    project_id: str | None,
    *,
    folder_id: str | None = None,
) -> bool:
    if principal.full_access:
        return True
    if folder_id:
        folder_acl = ctx.store["_acls"].get(folder_id)
        if folder_acl is not None and (
            principal.person_id == folder_acl.get("owner_id")
            or principal.person_id in folder_acl.get("member_ids", [])
        ):
            return True
    if not project_id:
        return True
    acl = ctx.store["_acls"].get(project_id)
    if acl is None:
        return True
    return principal.person_id == acl.get("owner_id") or principal.person_id in acl.get("member_ids", [])


def require_read_project(ctx: ProviderContext, principal: Principal, project_id: str | None) -> None:
    if not can_read_project(ctx, principal, project_id):
        raise benchling_error(
            403,
            "forbidden",
            "You do not have permission to view resources in this project.",
        )


def require_write_project(
    ctx: ProviderContext,
    principal: Principal,
    project_id: str | None,
    *,
    folder_id: str | None = None,
) -> None:
    if not can_write_project(ctx, principal, project_id, folder_id=folder_id):
        raise benchling_error(
            403,
            "forbidden",
            "You do not have write permission in this project or folder.",
        )


def can_read_resource(ctx: ProviderContext, principal: Principal, record: Record) -> bool:
    if principal.full_access:
        return True
    project_id = record.get("projectId") or project_id_for_folder(ctx, record.get("folderId"))
    if project_id:
        return can_read_project(ctx, principal, str(project_id))
    return True


def require_read_resource(ctx: ProviderContext, principal: Principal, record: Record) -> None:
    if not can_read_resource(ctx, principal, record):
        raise benchling_error(
            403,
            "forbidden",
            "You do not have permission to access this resource.",
        )


def require_write_resource(ctx: ProviderContext, principal: Principal, record: Record) -> None:
    if principal.full_access:
        return
    folder_id = record.get("folderId")
    project_id = record.get("projectId") or project_id_for_folder(ctx, folder_id)
    if project_id:
        require_write_project(
            ctx, principal, str(project_id), folder_id=str(folder_id) if folder_id else None
        )
        return
    creator = record.get("creator")
    if isinstance(creator, dict) and creator.get("id") == principal.person_id:
        return
    raise benchling_error(
        403,
        "forbidden",
        "You do not have write permission for this resource.",
    )


def mount_oauth(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Benchling's OAuth 2.0 client_credentials token endpoint at ``POST /api/v2/token``."""

    @app.exception_handler(OAuthError)
    async def _oauth_error(_: Request, exc: OAuthError) -> JSONResponse:
        return JSONResponse(
            {"error": exc.error, "error_description": exc.description},
            status_code=exc.status,
        )

    @app.post("/api/v2/token")
    async def oauth_token(request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type", "").lower()
        form: dict[str, Any]
        if "application/json" in content_type:
            raw = await request.json()
            form = {str(k): str(v) for k, v in raw.items() if v is not None} if isinstance(raw, dict) else {}
        else:
            parsed = await request.form()
            form = {k: str(v) for k, v in parsed.items()}

        client_id, client_secret = basic_credentials(request) or (
            form.get("client_id"),
            form.get("client_secret"),
        )
        grant_type = form.get("grant_type")
        if grant_type != "client_credentials":
            raise OAuthError(
                "unsupported_grant_type",
                f"Unsupported grant_type '{grant_type}'. Use 'client_credentials'.",
            )

        ctx.tokens.authenticate_client(client_id, client_secret, require_secret=True)
        assert client_id is not None
        scopes = [s for s in form.get("scope", "benchling:read benchling:write").split() if s]
        grant = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=None,
            scopes=scopes,
            app_only=True,
            prefix="bch_",
        )
        return JSONResponse(
            {
                "access_token": grant.token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": " ".join(scopes),
            },
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
