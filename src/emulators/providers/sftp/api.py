"""SFTPGo v2-compatible Admin and WebClient REST API routes."""

from __future__ import annotations

import posixpath
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.store import Record
from emulators.providers._vfs import ROOT_IDENTITY, VfsEngine, VfsError, normpath

from .fs import (
    EVENTS_COLL,
    FOLDERS_COLL,
    USERS_COLL,
    WEBHOOKS_COLL,
    UserVfs,
    emit_sftp_event,
    get_sftp_user,
    now_ms,
    serialize_folder,
    serialize_user,
    verify_user_login_eligible,
    verify_user_password,
)
from .keys import parse_openssh_public_key
from .server import active_sessions, current_host_keys_info, disconnect_session, has_active_listener

if TYPE_CHECKING:
    from emulators.core.provider import ProviderContext

DEFAULT_ADMIN_USER = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"
DEFAULT_API_KEY = "sftpgo_test_key_local"


def _err(status: int, code: str, message: str) -> EmulatorError:
    return EmulatorError(status, {"error": code, "message": message})


def _from_vfs_error(exc: VfsError) -> EmulatorError:
    return _err(exc.http_status, exc.code, exc.message)


def _person_for_identifier(ctx: ProviderContext, ident: str | None) -> Any | None:
    if not ident:
        return None
    low = ident.lower()
    for person in ctx.world.employees:
        if person.id == ident or person.username.lower() == low or person.email.lower() == low:
            return person
    return None


def _require_admin(ctx: ProviderContext, request: Request) -> str:
    """Authenticate an SFTPGo admin via API key, admin token, or app-only/admin control token."""
    expected_key = ctx.setting("API_KEY", DEFAULT_API_KEY) or DEFAULT_API_KEY
    api_key = request.headers.get("x-sftpgo-api-key")
    if api_key is not None:
        if api_key == expected_key:
            return "api-key"
        raise _err(401, "Unauthorized", "Invalid X-SFTPGO-API-KEY.")

    token = bearer_token(request)
    if not token:
        raise _err(401, "Unauthorized", "Missing authentication credentials.")

    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise _err(401, "Unauthorized", "Invalid or expired access token.")

    role = (grant.extra or {}).get("role")
    if role == "sftp_admin" or grant.app_only:
        return grant.user_id or "admin"
    if role == "sftp_user":
        raise _err(403, "Forbidden", "Admin privileges required; user token cannot access admin endpoints.")

    person = _person_for_identifier(ctx, grant.user_id)
    if person is not None and person.is_admin:
        return person.username
    raise _err(403, "Forbidden", "Admin privileges required.")


def _require_webclient_user(ctx: ProviderContext, request: Request) -> Record:
    """Authenticate an SFTP user for ``/api/v2/user/...`` WebClient endpoints."""
    token = bearer_token(request)
    if not token:
        raise _err(401, "Unauthorized", "Missing Bearer token.")

    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise _err(401, "Unauthorized", "Invalid or expired access token.")

    role = (grant.extra or {}).get("role")
    username: str | None = None
    if role == "sftp_user":
        username = grant.user_id
    elif grant.user_id:
        # Control-plane delegated token: accept world person id, email, or direct SFTP username.
        if get_sftp_user(ctx, grant.user_id) is not None:
            username = grant.user_id
        else:
            person = _person_for_identifier(ctx, grant.user_id)
            if person is not None:
                username = person.username

    if not username:
        raise _err(403, "Forbidden", "Token is not bound to an SFTP user.")

    user = get_sftp_user(ctx, username)
    ok, reason = verify_user_login_eligible(ctx, user)
    if not ok or user is None:
        raise _err(403, "Forbidden", reason)
    return user


def _validate_public_keys(keys: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in keys:
        line = str(raw).strip()
        if not line:
            continue
        try:
            parse_openssh_public_key(line)
        except ValueError as exc:
            raise _err(400, "BadRequest", f"Invalid OpenSSH public key: {exc}") from exc
        cleaned.append(line)
    return cleaned


def _ensure_local_dir(ctx: ProviderContext, path: str, uid: int = 0, gid: int = 0) -> None:
    vfs = VfsEngine(ctx)
    norm = normpath(path)
    try:
        st = vfs.stat(norm, ROOT_IDENTITY)
        if st["kind"] != "dir":
            raise _err(400, "BadRequest", f"Path '{norm}' exists and is not a directory.")
    except VfsError as exc:
        if exc.code != "ENOENT":
            raise _from_vfs_error(exc) from exc
        vfs.mkdir(norm, ROOT_IDENTITY, mode=0o750, parents=True)
        vfs.chown(norm, uid, gid, ROOT_IDENTITY)


def register_routes(app: FastAPI, ctx: ProviderContext) -> None:
    router = APIRouter(prefix="/api/v2", tags=["sftpgo-v2"])

    # -- Auth token endpoints --------------------------------------------------

    @router.get("/token")
    async def admin_token(request: Request) -> dict[str, Any]:
        creds = basic_credentials(request)
        expected_pw = ctx.setting("ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD) or DEFAULT_ADMIN_PASSWORD
        if creds is None or creds[0] != DEFAULT_ADMIN_USER or creds[1] != expected_pw:
            raise _err(401, "Unauthorized", "Invalid admin username or password.")
        ttl = timedelta(minutes=20)
        grant = ctx.tokens.issue_access(
            client_id="sftpgo-admin",
            user_id="admin",
            scopes=["admin"],
            ttl=ttl,
            app_only=True,
            prefix="sftpgo_adm_",
            extra={"role": "sftp_admin"},
        )
        return {
            "access_token": grant.token,
            "expires_at": isoformat_z(grant.expires_at) if grant.expires_at else None,
        }

    @router.get("/user/token")
    async def user_token(request: Request) -> dict[str, Any]:
        creds = basic_credentials(request)
        if creds is None:
            raise _err(401, "Unauthorized", "HTTP Basic credentials required.")
        username, password = creds
        user, reason = verify_user_password(ctx, username, password)
        if user is None:
            await emit_sftp_event(ctx, "login_failed", username, protocol="HTTP", status=2, error=reason)
            raise _err(401, "Unauthorized", reason)
        ttl = timedelta(minutes=20)
        grant = ctx.tokens.issue_access(
            client_id="sftpgo-webclient",
            user_id=username,
            scopes=["user"],
            ttl=ttl,
            app_only=False,
            prefix="sftpgo_usr_",
            extra={"role": "sftp_user"},
        )
        await emit_sftp_event(ctx, "login", username, protocol="HTTP")
        return {
            "access_token": grant.token,
            "expires_at": isoformat_z(grant.expires_at) if grant.expires_at else None,
        }

    # -- Admin status, hostkeys, connections -----------------------------------

    @router.get("/status")
    async def status(request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        sessions = active_sessions(ctx)
        return {
            "status": "ok",
            "version": "2.6.0-emulator",
            "services": {
                "sftp": {
                    "is_active": has_active_listener(ctx),
                    "active_connections": len(sessions),
                }
            },
            "active_connections": len(sessions),
            "users_count": len(ctx.store[USERS_COLL]),
            "folders_count": len(ctx.store[FOLDERS_COLL]),
        }

    @router.get("/hostkeys")
    async def hostkeys(request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        hk = current_host_keys_info(ctx)
        return {
            "generation": hk["generation"],
            "keys": [hk["ed25519"], hk["rsa"]],
        }

    @router.get("/connections")
    async def list_connections(request: Request) -> list[dict[str, Any]]:
        _require_admin(ctx, request)
        return active_sessions(ctx)

    @router.delete("/connections/{conn_id}")
    async def close_connection(conn_id: str, request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        closed = await disconnect_session(ctx, conn_id)
        if not closed:
            raise _err(404, "NotFound", f"Connection '{conn_id}' not found.")
        return {"message": "Connection closed", "id": conn_id}

    # -- Admin Users CRUD ------------------------------------------------------

    @router.get("/users")
    async def list_users(
        request: Request,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        username: str | None = None,
    ) -> list[dict[str, Any]]:
        _require_admin(ctx, request)
        rows = [
            serialize_user(u)
            for u in ctx.store[USERS_COLL]
            if username is None or username.lower() in str(u["username"]).lower()
        ]
        return rows[offset : offset + limit]

    @router.post("/users", status_code=201)
    async def create_user(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        _require_admin(ctx, request)
        username = str(payload.get("username") or "").strip()
        if not username or "/" in username:
            raise _err(400, "BadRequest", "A valid 'username' is required.")
        if ctx.store[USERS_COLL].get(username) is not None:
            raise _err(409, "Conflict", f"User '{username}' already exists.")

        pub_keys = _validate_public_keys(list(payload.get("public_keys") or []))
        home_dir = normpath(str(payload.get("home_dir") or f"/home/{username}"))
        uid = int(payload.get("uid", 2000))
        gid = int(payload.get("gid", 100))
        _ensure_local_dir(ctx, home_dir, uid=uid, gid=gid)

        ts_ms = now_ms(ctx)
        with ctx.store.lock:
            uid_seq = int(ctx.store.meta.get("sftp_next_user_id", 1))
            ctx.store.meta["sftp_next_user_id"] = uid_seq + 1
            record: Record = {
                "id": uid_seq,
                "username": username,
                "_password": str(payload.get("password") or ""),
                "status": int(payload.get("status", 1)),
                "expiration_date": int(payload.get("expiration_date", 0)),
                "home_dir": home_dir,
                "uid": uid,
                "gid": gid,
                "person_id": payload.get("person_id"),
                "email": str(payload.get("email") or ""),
                "description": str(payload.get("description") or ""),
                "public_keys": pub_keys,
                "permissions": dict(payload.get("permissions") or {"/": ["*"]}),
                "virtual_folders": list(payload.get("virtual_folders") or []),
                "quota_size": int(payload.get("quota_size", 0)),
                "quota_files": int(payload.get("quota_files", 0)),
                "used_quota_size": 0,
                "used_quota_files": 0,
                "filters": dict(
                    payload.get("filters") or {"allowed_ip": [], "denied_ip": [], "denied_login_methods": []}
                ),
                "created_at": ts_ms,
                "updated_at": ts_ms,
            }
            ctx.store[USERS_COLL].put(record, key="username")
        return JSONResponse(serialize_user(record), status_code=201)

    @router.get("/users/{username}")
    async def get_user(username: str, request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        user = get_sftp_user(ctx, username)
        if user is None:
            raise _err(404, "NotFound", f"User '{username}' not found.")
        return serialize_user(user)

    @router.put("/users/{username}")
    async def update_user(
        username: str, request: Request, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        _require_admin(ctx, request)
        user = get_sftp_user(ctx, username)
        if user is None:
            raise _err(404, "NotFound", f"User '{username}' not found.")
        if "public_keys" in payload:
            user["public_keys"] = _validate_public_keys(list(payload["public_keys"] or []))
        if "password" in payload and payload["password"] is not None:
            user["_password"] = str(payload["password"])
        for field in (
            "status",
            "expiration_date",
            "uid",
            "gid",
            "quota_size",
            "quota_files",
        ):
            if field in payload and payload[field] is not None:
                user[field] = int(payload[field])
        for field in ("description", "email"):
            if field in payload and payload[field] is not None:
                user[field] = str(payload[field])
        if "permissions" in payload and payload["permissions"] is not None:
            user["permissions"] = dict(payload["permissions"])
        if "virtual_folders" in payload and payload["virtual_folders"] is not None:
            user["virtual_folders"] = list(payload["virtual_folders"])
        if "filters" in payload and payload["filters"] is not None:
            user["filters"] = dict(payload["filters"])
        if payload.get("home_dir"):
            new_home = normpath(str(payload["home_dir"]))
            _ensure_local_dir(ctx, new_home, uid=int(user["uid"]), gid=int(user["gid"]))
            user["home_dir"] = new_home
        user["updated_at"] = now_ms(ctx)
        return serialize_user(user)

    @router.delete("/users/{username}")
    async def delete_user(username: str, request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        removed = ctx.store[USERS_COLL].delete(username)
        if removed is None:
            raise _err(404, "NotFound", f"User '{username}' not found.")
        return {"message": "User deleted", "username": username}

    # -- Admin Virtual Folders CRUD --------------------------------------------

    @router.get("/folders")
    async def list_folders(request: Request) -> list[dict[str, Any]]:
        _require_admin(ctx, request)
        return [serialize_folder(ctx, f) for f in ctx.store[FOLDERS_COLL]]

    @router.post("/folders", status_code=201)
    async def create_folder(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        _require_admin(ctx, request)
        name = str(payload.get("name") or "").strip()
        mapped_path = str(payload.get("mapped_path") or "").strip()
        if not name or not mapped_path:
            raise _err(400, "BadRequest", "'name' and 'mapped_path' are required.")
        if ctx.store[FOLDERS_COLL].get(name) is not None:
            raise _err(409, "Conflict", f"Folder '{name}' already exists.")
        mapped_norm = normpath(mapped_path)
        source_provider = payload.get("source_provider")
        readonly = bool(payload.get("readonly", False))
        if source_provider and source_provider != ctx.name:
            if source_provider not in ctx.hub.contexts:
                raise _err(
                    400, "BadRequest", f"Source provider '{source_provider}' is not loaded on this hub."
                )
        elif not readonly:
            _ensure_local_dir(ctx, mapped_norm)

        with ctx.store.lock:
            fid = int(ctx.store.meta.get("sftp_next_folder_id", 1))
            ctx.store.meta["sftp_next_folder_id"] = fid + 1
            folder: Record = {
                "id": fid,
                "name": name,
                "mapped_path": mapped_norm,
                "description": str(payload.get("description") or ""),
                "readonly": readonly,
                "source_provider": source_provider,
                "used_quota_size": 0,
                "used_quota_files": 0,
            }
            ctx.store[FOLDERS_COLL].put(folder, key="name")
        return JSONResponse(serialize_folder(ctx, folder), status_code=201)

    @router.get("/folders/{name}")
    async def get_folder(name: str, request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        folder = ctx.store[FOLDERS_COLL].get(name)
        if folder is None:
            raise _err(404, "NotFound", f"Folder '{name}' not found.")
        return serialize_folder(ctx, folder)

    @router.put("/folders/{name}")
    async def update_folder(
        name: str, request: Request, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        _require_admin(ctx, request)
        folder = ctx.store[FOLDERS_COLL].get(name)
        if folder is None:
            raise _err(404, "NotFound", f"Folder '{name}' not found.")
        if payload.get("mapped_path"):
            folder["mapped_path"] = normpath(str(payload["mapped_path"]))
        if "description" in payload and payload["description"] is not None:
            folder["description"] = str(payload["description"])
        if "readonly" in payload and payload["readonly"] is not None:
            folder["readonly"] = bool(payload["readonly"])
        if "source_provider" in payload:
            sp = payload["source_provider"]
            if sp and sp != ctx.name and sp not in ctx.hub.contexts:
                raise _err(400, "BadRequest", f"Source provider '{sp}' is not loaded on this hub.")
            folder["source_provider"] = sp
        return serialize_folder(ctx, folder)

    @router.delete("/folders/{name}")
    async def delete_folder(name: str, request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        removed = ctx.store[FOLDERS_COLL].delete(name)
        if removed is None:
            raise _err(404, "NotFound", f"Folder '{name}' not found.")
        # Detach deleted folder from any users referencing it.
        for user in ctx.store[USERS_COLL]:
            vfs = user.get("virtual_folders") or []
            user["virtual_folders"] = [vf for vf in vfs if vf.get("name") != name]
        return {"message": "Folder deleted", "name": name}

    # -- Admin Audit Events & Webhooks -----------------------------------------

    @router.get("/events")
    async def list_events(
        request: Request,
        username: str | None = None,
        action: str | None = None,
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        _require_admin(ctx, request)
        rows = [
            dict(ev)
            for ev in ctx.store[EVENTS_COLL]
            if (username is None or ev.get("username") == username)
            and (action is None or ev.get("action") == action)
        ]
        return rows[-limit:]

    @router.get("/webhooks")
    async def list_webhooks(request: Request) -> list[dict[str, Any]]:
        _require_admin(ctx, request)
        return [dict(sub) for sub in ctx.store[WEBHOOKS_COLL]]

    @router.post("/webhooks", status_code=201)
    async def create_webhook(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        _require_admin(ctx, request)
        url = str(payload.get("url") or "").strip()
        if not url:
            raise _err(400, "BadRequest", "Webhook 'url' is required.")
        with ctx.store.lock:
            wid = int(ctx.store.meta.get("sftp_next_webhook_id", 1))
            ctx.store.meta["sftp_next_webhook_id"] = wid + 1
            sub: Record = {
                "id": f"wh-{wid}",
                "url": url,
                "secret": str(payload.get("secret") or ""),
                "events": list(payload.get("events") or ["*"]),
                "active": bool(payload.get("active", True)),
                "created_at": isoformat_z(ctx.clock.now()),
            }
            ctx.store[WEBHOOKS_COLL].put(sub)
        return JSONResponse(dict(sub), status_code=201)

    @router.delete("/webhooks/{webhook_id}")
    async def delete_webhook(webhook_id: str, request: Request) -> dict[str, Any]:
        _require_admin(ctx, request)
        removed = ctx.store[WEBHOOKS_COLL].delete(webhook_id)
        if removed is None:
            raise _err(404, "NotFound", f"Webhook '{webhook_id}' not found.")
        return {"message": "Webhook deleted", "id": webhook_id}

    # -- User WebClient File Endpoints -----------------------------------------

    @router.get("/user/files")
    async def user_list_files(request: Request, path: str = Query(default="/")) -> list[dict[str, Any]]:
        user = _require_webclient_user(ctx, request)
        uvfs = UserVfs(ctx, user)
        try:
            entries = uvfs.readdir(path)
        except VfsError as exc:
            raise _from_vfs_error(exc) from exc
        return [
            {
                "name": e["name"],
                "path": e["path"],
                "size": int(e["size"]),
                "mode": int(e["mode"]),
                "mode_str": e["mode_str"],
                "last_modified": int(e["mtime"]),
                "is_dir": e["kind"] == "dir",
                "type": e["kind"],
                "readonly": bool(e.get("readonly", False)),
            }
            for e in entries
        ]

    @router.post("/user/files/upload", status_code=201)
    async def user_upload_file(request: Request, path: str | None = Query(default=None)) -> JSONResponse:
        user = _require_webclient_user(ctx, request)
        uvfs = UserVfs(ctx, user)
        ctype = (request.headers.get("content-type") or "").lower()
        target_path = path
        if ctype.startswith("multipart/form-data"):
            form = await request.form()
            upload = None
            for val in form.values():
                if hasattr(val, "read"):
                    upload = val
                    break
            if upload is None:
                raise _err(400, "BadRequest", "No file found in multipart upload.")
            data = await upload.read()
            fname = getattr(upload, "filename", None) or "upload.bin"
            if not target_path:
                target_path = f"/{fname}"
            elif target_path.endswith("/"):
                target_path = f"{target_path}{fname}"
        else:
            if not target_path:
                raise _err(400, "BadRequest", "Query parameter 'path' is required.")
            data = await request.body()

        norm_target = normpath(target_path)
        try:
            st = uvfs.write_bytes(norm_target, data, truncate=True, create=True)
        except VfsError as exc:
            raise _from_vfs_error(exc) from exc

        await emit_sftp_event(
            ctx, "upload", user["username"], path=norm_target, protocol="HTTP", size=len(data)
        )
        return JSONResponse(
            {"message": "File uploaded", "path": norm_target, "size": int(st["size"])},
            status_code=201,
        )

    @router.get("/user/files/download")
    async def user_download_file(request: Request, path: str = Query(...)) -> Response:
        user = _require_webclient_user(ctx, request)
        uvfs = UserVfs(ctx, user)
        norm_target = normpath(path)
        try:
            st = uvfs.stat(norm_target)
            data = uvfs.read_bytes(norm_target)
        except VfsError as exc:
            raise _from_vfs_error(exc) from exc

        await emit_sftp_event(
            ctx, "download", user["username"], path=norm_target, protocol="HTTP", size=len(data)
        )
        fname = posixpath.basename(norm_target)
        return Response(
            content=data,
            media_type=str(st.get("mime_type") or "application/octet-stream"),
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @router.delete("/user/files")
    async def user_delete_file(request: Request, path: str = Query(...)) -> dict[str, Any]:
        user = _require_webclient_user(ctx, request)
        uvfs = UserVfs(ctx, user)
        norm_target = normpath(path)
        try:
            st = uvfs.lstat(norm_target)
            if st["kind"] == "dir":
                uvfs.rmdir(norm_target)
                action = "rmdir"
            else:
                uvfs.remove(norm_target)
                action = "delete"
        except VfsError as exc:
            raise _from_vfs_error(exc) from exc

        await emit_sftp_event(ctx, action, user["username"], path=norm_target, protocol="HTTP")
        return {"message": "File deleted", "path": norm_target}

    @router.post("/user/dirs", status_code=201)
    async def user_mkdir(request: Request, path: str = Query(...)) -> JSONResponse:
        user = _require_webclient_user(ctx, request)
        uvfs = UserVfs(ctx, user)
        norm_target = normpath(path)
        try:
            uvfs.mkdir(norm_target)
        except VfsError as exc:
            raise _from_vfs_error(exc) from exc

        await emit_sftp_event(ctx, "mkdir", user["username"], path=norm_target, protocol="HTTP")
        return JSONResponse({"message": "Directory created", "path": norm_target}, status_code=201)

    @router.put("/user/files/rename")
    async def user_rename(
        request: Request,
        path: str = Query(...),
        target: str = Query(...),
    ) -> dict[str, Any]:
        user = _require_webclient_user(ctx, request)
        uvfs = UserVfs(ctx, user)
        src = normpath(path)
        dst = normpath(target)
        try:
            uvfs.rename(src, dst, replace=True)
        except VfsError as exc:
            raise _from_vfs_error(exc) from exc

        await emit_sftp_event(ctx, "rename", user["username"], path=src, target_path=dst, protocol="HTTP")
        return {"message": "File renamed", "path": src, "target": dst}

    app.include_router(router)
