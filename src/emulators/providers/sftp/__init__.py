"""SSH2 / SFTP v3 TCP server and SFTPGo-compatible REST API emulator provider."""

from __future__ import annotations

import base64
import posixpath
from typing import Any

from fastapi import FastAPI

from emulators.core.errors import EmulatorError
from emulators.core.provider import Provider, ProviderContext
from emulators.providers._vfs import ROOT_IDENTITY, VfsError, normpath

from .api import DEFAULT_ADMIN_PASSWORD, DEFAULT_ADMIN_USER, DEFAULT_API_KEY, register_routes
from .client import SftpClient, SftpDirEntry, SftpProtocolError, SftpStatVfs
from .fs import (
    DEFAULT_EMPLOYEE_PASSWORD,
    DEFAULT_PARTNER_PASSWORD,
    DEFAULT_PARTNER_USERNAME,
    FOLDERS_COLL,
    USERS_COLL,
    UserVfs,
    emit_sftp_event,
    engine_for_provider,
    get_sftp_user,
    seed_sftp_state,
    serialize_folder,
)
from .keys import maya_test_ed25519_key, public_key_to_openssh
from .server import SftpServerInfo, current_host_keys_info, disconnect_all_sessions, sftp_server
from .ssh import SshAuthError, SshProtocolError

__all__ = [
    "PROVIDER",
    "SftpClient",
    "SftpDirEntry",
    "SftpProtocolError",
    "SftpProvider",
    "SftpServerInfo",
    "SftpStatVfs",
    "SshAuthError",
    "SshProtocolError",
    "maya_test_ed25519_key",
    "sftp_server",
]


class SftpProvider(Provider):
    name = "sftp"
    title = "SFTP Server & SFTPGo API"
    hosts = ("sftp.halcyonadvisory.example", "api.sftp.halcyonadvisory.example")
    default_port = 44151
    description = (
        "Pure-Python RFC 4251–4254 SSH2 + SFTP v3 loopback TCP server paired with an "
        "SFTPGo v2-compatible Admin and WebClient REST API backed by the shared POSIX VFS."
    )
    credentials = {
        "admin_basic": f"{DEFAULT_ADMIN_USER}:{DEFAULT_ADMIN_PASSWORD}",
        "api_key_header": f"X-SFTPGO-API-KEY: {DEFAULT_API_KEY}",
        "employee_password": DEFAULT_EMPLOYEE_PASSWORD,
        "example_users": [
            "maya.chen (password: halcyon; seeded deterministic Ed25519 key via maya_test_ed25519_key(seed))",
            "arjun.mehta (password: halcyon; admin)",
            f"{DEFAULT_PARTNER_USERNAME} (password: {DEFAULT_PARTNER_PASSWORD}; read-only c001 Northwind Logistics)",
        ],
    }

    def __init__(self) -> None:
        super().__init__()
        self._register_actions()

    def error_body(self, status: int, code: str, message: str) -> dict[str, Any]:
        return {"error": code, "message": message}

    def seed(self, ctx: ProviderContext) -> None:
        seed_sftp_state(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_routes(app, ctx)

    def info(self, ctx: ProviderContext) -> dict[str, Any]:
        base = super().info(ctx)
        maya_pub = public_key_to_openssh(
            maya_test_ed25519_key(ctx.hub.seed).public_key(),
            comment="maya.chen@halcyonadvisory.example",
        )
        base["credentials"] = {
            **self.credentials,
            "maya_chen_ed25519_public_key": maya_pub,
        }
        return base

    def _register_actions(self) -> None:
        @self.action("drop_inbound_file")
        async def drop_inbound_file(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
            """Drop an inbound file into a user's chroot or virtual folder (simulating a vendor batch drop)."""
            raw_path = str(payload.get("path") or "").strip()
            if not raw_path:
                raise EmulatorError(400, {"error": "BadRequest", "message": "'path' is required."})
            if "content_base64" in payload and payload["content_base64"] is not None:
                data = base64.b64decode(str(payload["content_base64"]))
            else:
                data = str(payload.get("content") or "").encode("utf-8")

            folder_name = payload.get("folder")
            username = payload.get("username")
            rel_path = normpath(raw_path)

            if folder_name:
                folder = ctx.store[FOLDERS_COLL].get(str(folder_name))
                if folder is None:
                    raise EmulatorError(
                        404, {"error": "NotFound", "message": f"Virtual folder '{folder_name}' not found."}
                    )
                engine = engine_for_provider(ctx, folder.get("source_provider"))
                mapped = normpath(str(folder["mapped_path"]))
                parent_rel = posixpath.dirname(rel_path)
                try:
                    if parent_rel != "/":
                        engine.mkdir(parent_rel, ROOT_IDENTITY, parents=True, chroot=mapped)
                    st = engine.write_bytes(
                        rel_path, data, ROOT_IDENTITY, truncate=True, create=True, chroot=mapped
                    )
                except VfsError as exc:
                    raise EmulatorError(exc.http_status, {"error": exc.code, "message": exc.message}) from exc
                actor = str(username or "system")
                ev_path = f"/{folder_name}{rel_path}"
                await emit_sftp_event(ctx, "upload", actor, path=ev_path, protocol="SYSTEM", size=len(data))
                return {
                    "folder": folder_name,
                    "path": rel_path,
                    "size": int(st["size"]),
                    "username": actor,
                }

            target_user_name = str(username or "maya.chen")
            user = get_sftp_user(ctx, target_user_name)
            if user is None:
                raise EmulatorError(
                    404, {"error": "NotFound", "message": f"User '{target_user_name}' not found."}
                )
            uvfs = UserVfs(ctx, user)
            parent_dir = posixpath.dirname(rel_path)
            try:
                if parent_dir != "/":
                    uvfs.mkdir(parent_dir, parents=True)
                st = uvfs.write_bytes(rel_path, data, truncate=True, create=True)
            except VfsError as exc:
                raise EmulatorError(exc.http_status, {"error": exc.code, "message": exc.message}) from exc
            await emit_sftp_event(
                ctx, "upload", target_user_name, path=rel_path, protocol="SYSTEM", size=len(data)
            )
            return {
                "username": target_user_name,
                "path": rel_path,
                "size": int(st["size"]),
            }

        @self.action("mount_filesystem")
        async def mount_filesystem(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
            """Mount a path from the hub's ``filesystem`` provider into an SFTP virtual folder."""
            if "filesystem" not in ctx.hub.contexts:
                raise EmulatorError(
                    400,
                    {
                        "error": "BadRequest",
                        "message": "The 'filesystem' provider is not loaded on this hub.",
                    },
                )
            source_path = normpath(
                str(payload.get("source_path") or payload.get("mapped_path") or "/mnt/world")
            )
            folder_name = str(payload.get("folder_name") or payload.get("name") or "filesystem").strip()
            virtual_path = normpath(str(payload.get("virtual_path") or f"/{folder_name}"))
            readonly = bool(payload.get("readonly", False))
            description = str(payload.get("description") or f"Cross-hub filesystem bridge ({source_path})")

            with ctx.store.lock:
                existing = ctx.store[FOLDERS_COLL].get(folder_name)
                if existing is None:
                    fid = int(ctx.store.meta.get("sftp_next_folder_id", 1))
                    ctx.store.meta["sftp_next_folder_id"] = fid + 1
                    folder = {
                        "id": fid,
                        "name": folder_name,
                        "mapped_path": source_path,
                        "description": description,
                        "readonly": readonly,
                        "source_provider": "filesystem",
                        "used_quota_size": 0,
                        "used_quota_files": 0,
                    }
                    ctx.store[FOLDERS_COLL].put(folder, key="name")
                else:
                    existing["mapped_path"] = source_path
                    existing["description"] = description
                    existing["readonly"] = readonly
                    existing["source_provider"] = "filesystem"
                    folder = existing

                raw_users = payload.get("users")
                if raw_users is None:
                    target_users = [
                        u for u in ctx.store[USERS_COLL] if u["username"] != DEFAULT_PARTNER_USERNAME
                    ]
                else:
                    target_users = []
                    for uname in raw_users:
                        u = get_sftp_user(ctx, str(uname))
                        if u is None:
                            raise EmulatorError(
                                404, {"error": "NotFound", "message": f"User '{uname}' not found."}
                            )
                        target_users.append(u)

                binding = {
                    "name": folder_name,
                    "virtual_path": virtual_path,
                    "quota_size": -1,
                    "quota_files": -1,
                }
                attached: list[str] = []
                for user in target_users:
                    vfs_list = [
                        vf
                        for vf in user.get("virtual_folders", [])
                        if vf.get("name") != folder_name
                        and normpath(str(vf.get("virtual_path", ""))) != virtual_path
                    ]
                    vfs_list.append(dict(binding))
                    user["virtual_folders"] = vfs_list
                    attached.append(str(user["username"]))

            return {
                "folder": serialize_folder(ctx, folder),
                "virtual_path": virtual_path,
                "attached_users": attached,
            }

        @self.action("rotate_host_key")
        async def rotate_host_key(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
            """Rotate the server's SSH Ed25519 and RSA host keys to a new deterministic generation."""
            with ctx.store.lock:
                gen = int(ctx.store.meta.get("sftp_host_key_gen", 0)) + 1
                ctx.store.meta["sftp_host_key_gen"] = gen
            return current_host_keys_info(ctx)

        @self.action("disconnect_sessions")
        async def disconnect_sessions(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
            """Forcibly disconnect all active SSH/SFTP TCP sessions (optionally filtered by username)."""
            username = payload.get("username")
            count = await disconnect_all_sessions(
                ctx, username=str(username) if username is not None else None
            )
            return {"disconnected": count}


PROVIDER = SftpProvider()
