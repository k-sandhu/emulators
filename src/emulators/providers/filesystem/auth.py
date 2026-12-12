"""Authentication and POSIX identity resolution for the filesystem provider."""

from __future__ import annotations

from fastapi import Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.providers._vfs import ROOT_IDENTITY, PosixIdentity, resolve_identity

from .http_utils import WWW_AUTHENTICATE, format_error_body

DEFAULT_EMPLOYEE_PASSWORD = "halcyon"


def _unauthorized(message: str = "Authentication required.") -> EmulatorError:
    return EmulatorError(
        401,
        format_error_body(401, "Unauthorized", message),
        headers={"WWW-Authenticate": WWW_AUTHENTICATE},
    )


def authenticate(request: Request, ctx: ProviderContext) -> PosixIdentity:
    """Authenticate a Bearer token or HTTP Basic credentials into a :class:`PosixIdentity`."""
    token = bearer_token(request)
    if token is not None:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            raise _unauthorized("Invalid or expired bearer token.")
        ident = resolve_identity(ctx.world, grant.user_id, app_only=grant.app_only)
        if ident is None:
            raise _unauthorized(f"Unknown user '{grant.user_id}'.")
        return ident

    creds = basic_credentials(request)
    if creds is not None:
        username, password = creds
        admin_password = ctx.setting("ADMIN_PASSWORD", "admin") or "admin"
        if username in ("admin", "root"):
            if password == admin_password:
                return ROOT_IDENTITY
            raise _unauthorized("Invalid admin credentials.")

        lower_user = username.lower()
        for person in ctx.world.active_employees:
            if lower_user in (person.username.lower(), person.email.lower(), person.id.lower()):
                if password == DEFAULT_EMPLOYEE_PASSWORD:
                    ident = resolve_identity(ctx.world, person.id)
                    if ident is not None:
                        return ident
                raise _unauthorized("Invalid username or password.")
        raise _unauthorized("Invalid username or password.")

    raise _unauthorized("Missing or unsupported Authorization header.")
