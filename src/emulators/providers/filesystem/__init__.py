"""Virtual POSIX Filesystem with Mounts (REST + WebDAV RFC 4918) emulator provider."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.provider import Provider, ProviderContext
from emulators.providers._vfs import VfsError

from .actions import register_actions
from .auth import DEFAULT_EMPLOYEE_PASSWORD
from .http_utils import WWW_AUTHENTICATE, format_error_body, make_vfs
from .rest import build_rest_router
from .webdav import build_webdav_router


class Filesystem(Provider):
    """Virtual POSIX filesystem with mounts, bind/overlay, quotas, REST API, and WebDAV RFC 4918."""

    name = "filesystem"
    title = "Virtual POSIX Filesystem & WebDAV"
    hosts = ("fs.halcyonadvisory.example", "webdav.halcyonadvisory.example")
    default_port = 44150
    description = (
        "POSIX-compliant virtual filesystem with memfs/tmpfs/worldfs/bind/overlay mounts, "
        "quotas, symlinks, hardlinks, xattrs, REST API (/v1), and WebDAV RFC 4918 (/dav)."
    )
    credentials = {
        "basic_admin": {
            "username": "admin",
            "password": "admin (override via EMULATORS_FILESYSTEM_ADMIN_PASSWORD)",
        },
        "basic_employee": {
            "username": "<employee username>, e.g. maya.chen",
            "password": DEFAULT_EMPLOYEE_PASSWORD,
        },
        "bearer": 'POST /_emulator/tokens {"user": "p018"} or {"app_only": true}',
    }

    def __init__(self) -> None:
        super().__init__()
        register_actions(self)

    def seed(self, ctx: ProviderContext) -> None:
        make_vfs(ctx).seed_default_world()

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.exception_handler(VfsError)
        async def _vfs_error(_: Request, exc: VfsError) -> Response:
            body = self.error_body(
                exc.http_status,
                exc.code,
                exc.message,
                posix_errno=exc.errno,
                path=exc.path,
            )
            return JSONResponse(body, status_code=exc.http_status)

        app.include_router(build_rest_router(ctx))
        app.include_router(build_webdav_router(ctx))

    def error_body(
        self,
        status: int,
        code: str,
        message: str,
        *,
        posix_errno: int | None = None,
        path: str | None = None,
    ) -> dict[str, Any]:
        return format_error_body(status, code, message, posix_errno=posix_errno, path=path)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        if status == 401:
            return {"WWW-Authenticate": WWW_AUTHENTICATE}
        return {}


PROVIDER = Filesystem()
