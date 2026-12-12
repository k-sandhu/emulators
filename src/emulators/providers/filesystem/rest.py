"""REST API routes (``/v1/...``) for the virtual POSIX filesystem provider."""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.providers._vfs import PosixIdentity, VfsError, normpath

from .auth import authenticate
from .http_utils import (
    check_write_preconditions,
    format_error_body,
    format_http_date,
    make_vfs,
    parse_mode,
    raise_vfs_error,
    serve_file_response,
)
from .webhooks import VALID_WEBHOOK_EVENTS, WEBHOOKS_COLLECTION, emit_fs_event


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        val = int(base64.urlsafe_b64decode(padded).decode())
        if val < 0:
            raise ValueError("negative cursor")
        return val
    except (ValueError, UnicodeDecodeError) as exc:
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Invalid cursor '{cursor}'.")) from exc


def build_rest_router(ctx: ProviderContext) -> APIRouter:
    """Create the ``/v1`` REST router backed by :class:`VfsEngine`."""
    router = APIRouter(prefix="/v1", tags=["filesystem"])

    # -- Mount & Volume Management -------------------------------------------------

    @router.get("/mounts")
    async def list_mounts(
        request: Request,
        format: str | None = Query(default=None),
    ) -> Response:
        authenticate(request, ctx)
        vfs = make_vfs(ctx)
        if format == "mtab":
            return PlainTextResponse(vfs.mtab_text(), media_type="text/plain; charset=utf-8")
        mounts = [{**m, "statvfs": vfs.statvfs(m["target"])} for m in vfs.list_mounts()]
        return JSONResponse({"mounts": mounts})

    @router.post("/mounts", status_code=201)
    async def create_mount(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        target = payload.get("target")
        if not target or not isinstance(target, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing required field 'target'."))
        try:
            mnt = vfs.mount(
                target,
                source=payload.get("source"),
                fstype=str(payload.get("fstype", "memfs")),
                readonly=bool(payload.get("readonly", False)),
                noexec=bool(payload.get("noexec", False)),
                nosuid=bool(payload.get("nosuid", False)),
                quota_bytes=payload.get("quota_bytes"),
                quota_inodes=payload.get("quota_inodes"),
                upper_volume=payload.get("upper_volume"),
                lower_volumes=payload.get("lower_volumes"),
                subroot=str(payload.get("subroot", "/")),
                options=payload.get("options"),
                identity=ident,
                create_target=bool(payload.get("create_target", False)),
            )
            stats = vfs.statvfs(mnt["target"])
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.mounted", {"mount": mnt, "target": mnt["target"]}, actor=ident.username)
        return JSONResponse({**mnt, "statvfs": stats}, status_code=201)

    @router.get("/mounts/{mount_id}")
    async def get_mount(request: Request, mount_id: str) -> dict[str, Any]:
        authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            mnt = vfs.get_mount(mount_id)
            stats = vfs.statvfs(mnt["target"])
        except VfsError as err:
            raise_vfs_error(err)
        return {**mnt, "statvfs": stats}

    @router.patch("/mounts/{mount_id}")
    async def remount(
        request: Request,
        mount_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            updated = vfs.remount(
                mount_id,
                readonly=payload.get("readonly"),
                noexec=payload.get("noexec"),
                nosuid=payload.get("nosuid"),
                quota_bytes=payload.get("quota_bytes"),
                quota_inodes=payload.get("quota_inodes"),
                identity=ident,
            )
            stats = vfs.statvfs(updated["target"])
        except VfsError as err:
            raise_vfs_error(err)
        return {**updated, "statvfs": stats}

    @router.delete("/mounts/{mount_id}")
    async def unmount(
        request: Request,
        mount_id: str,
        force: bool = Query(default=False),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            removed = vfs.unmount(mount_id, force=force, identity=ident)
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(
            ctx, "fs.unmounted", {"mount": removed, "target": removed["target"]}, actor=ident.username
        )
        return {"unmounted": removed}

    @router.get("/volumes")
    async def list_volumes(request: Request) -> dict[str, Any]:
        authenticate(request, ctx)
        vfs = make_vfs(ctx)
        return {"volumes": vfs.list_volumes()}

    @router.post("/volumes", status_code=201)
    async def create_volume(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        if not ident.is_root:
            raise_vfs_error(VfsError("EPERM", "Only root/admin may create volumes."))
        name = payload.get("name")
        if not name or not isinstance(name, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing required field 'name'."))
        vfs = make_vfs(ctx)
        root_mode = parse_mode(payload.get("root_mode"))
        try:
            vol = vfs.create_volume(
                name,
                fstype=str(payload.get("fstype", "memfs")),
                quota_bytes=payload.get("quota_bytes"),
                quota_inodes=payload.get("quota_inodes"),
                root_mode=root_mode if root_mode is not None else 0o755,
                options=payload.get("options"),
            )
        except VfsError as err:
            raise_vfs_error(err)
        return JSONResponse(vol, status_code=201)

    @router.get("/volumes/{volume_id}")
    async def get_volume(request: Request, volume_id: str) -> dict[str, Any]:
        authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            return vfs.get_volume(volume_id)
        except VfsError as err:
            raise_vfs_error(err)

    @router.delete("/volumes/{volume_id}")
    async def delete_volume(request: Request, volume_id: str) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        if not ident.is_root:
            raise_vfs_error(VfsError("EPERM", "Only root/admin may delete volumes."))
        vfs = make_vfs(ctx)
        try:
            vfs.delete_volume(volume_id)
        except VfsError as err:
            raise_vfs_error(err)
        return {"deleted": True, "id": volume_id}

    @router.get("/df")
    async def disk_free(
        request: Request,
        path: str | None = Query(default=None),
    ) -> dict[str, Any]:
        authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            if path is not None:
                return vfs.statvfs(path)
            return {"filesystems": [vfs.statvfs(m["target"]) for m in vfs.list_mounts()]}
        except VfsError as err:
            raise_vfs_error(err)

    # -- POSIX Metadata & Navigation -----------------------------------------------

    @router.get("/stat")
    async def stat_path(request: Request, path: str = Query(...)) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            return vfs.stat(path, ident, follow_symlinks=True)
        except VfsError as err:
            raise_vfs_error(err)

    @router.get("/lstat")
    async def lstat_path(request: Request, path: str = Query(...)) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            return vfs.lstat(path, ident)
        except VfsError as err:
            raise_vfs_error(err)

    @router.get("/realpath")
    async def realpath_endpoint(request: Request, path: str = Query(...)) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            resolved = vfs.realpath(path, ident)
            return {"path": normpath(path), "realpath": resolved}
        except VfsError as err:
            raise_vfs_error(err)

    @router.get("/ls")
    async def list_dir(
        request: Request,
        path: str = Query(default="/"),
        limit: int = Query(default=100, ge=1, le=1000),
        cursor: str | None = Query(default=None),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        offset = _decode_cursor(cursor)
        try:
            entries = vfs.readdir(path, ident)
        except VfsError as err:
            raise_vfs_error(err)
        page = entries[offset : offset + limit]
        has_more = (offset + limit) < len(entries)
        next_cursor = _encode_cursor(offset + limit) if has_more else None
        return {
            "path": normpath(path),
            "entries": page,
            "total": len(entries),
            "has_more": has_more,
            "next_cursor": next_cursor,
        }

    @router.get("/tree")
    async def tree_endpoint(
        request: Request,
        path: str = Query(default="/"),
        depth: int = Query(default=3, ge=0, le=20),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)

        def _walk(node_stat: dict[str, Any], remaining: int, *, strict: bool) -> dict[str, Any]:
            result = dict(node_stat)
            if node_stat["kind"] != "dir" or remaining <= 0:
                return result
            try:
                children_stats = vfs.readdir(node_stat["path"], ident)
            except VfsError:
                if strict:
                    raise
                result["children"] = []
                result["accessible"] = False
                return result
            result["children"] = [_walk(child, remaining - 1, strict=False) for child in children_stats]
            return result

        try:
            root_stat = vfs.stat(path, ident, follow_symlinks=True)
            return _walk(root_stat, depth, strict=True)
        except VfsError as err:
            raise_vfs_error(err)

    # -- File Content Operations ---------------------------------------------------

    @router.get("/files/{path:path}")
    async def download_file(request: Request, path: str) -> Response:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            return serve_file_response(request, vfs, normpath("/" + path), ident, head_only=False)
        except VfsError as err:
            raise_vfs_error(err)

    @router.head("/files/{path:path}")
    async def head_file(request: Request, path: str) -> Response:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            return serve_file_response(request, vfs, normpath("/" + path), ident, head_only=True)
        except VfsError as err:
            raise_vfs_error(err)

    @router.put("/files/{path:path}")
    async def upload_file(
        request: Request,
        path: str,
        offset: int | None = Query(default=None),
        truncate: bool | None = Query(default=None),
        create: bool = Query(default=True),
        exclusive: bool = Query(default=False),
        mode: str | None = Query(default=None),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        vfs_path = normpath("/" + path)
        parsed_mode = parse_mode(mode)
        effective_truncate = (offset is None) if truncate is None else truncate

        existing_etag: str | None = None
        existed = False
        try:
            cur_stat = vfs.stat(vfs_path, ident, follow_symlinks=True)
            existed = True
            existing_etag = str(cur_stat["etag"])
        except VfsError as err:
            if err.code != "ENOENT":
                # Let write_bytes surface permission/ENOTDIR/etc. unless preconditions fail first.
                existed = False

        check_write_preconditions(request, existing_etag)
        data = await request.body()

        try:
            st = vfs.write_bytes(
                vfs_path,
                data,
                ident,
                offset=offset,
                truncate=effective_truncate,
                create=create,
                exclusive=exclusive,
                mode=parsed_mode,
            )
        except VfsError as err:
            if err.code in ("ENOSPC", "EDQUOT"):
                await emit_fs_event(
                    ctx,
                    "fs.quota_exceeded",
                    {
                        "path": vfs_path,
                        "code": err.code,
                        "message": err.message,
                        "attempted_bytes": len(data),
                    },
                    actor=ident.username,
                )
            raise_vfs_error(err)

        event_type = "fs.modified" if existed else "fs.created"
        await emit_fs_event(ctx, event_type, {"path": st["path"], "stat": st}, actor=ident.username)
        return JSONResponse(
            st,
            status_code=200 if existed else 201,
            headers={
                "ETag": str(st["etag"]),
                "Last-Modified": format_http_date(int(st["mtime"])),
            },
        )

    # -- Tree Mutation Operations --------------------------------------------------

    @router.post("/mkdir", status_code=201)
    async def mkdir_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        path = payload.get("path")
        if not path or not isinstance(path, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing required field 'path'."))
        vfs = make_vfs(ctx)
        mode = parse_mode(payload.get("mode"))
        try:
            st = vfs.mkdir(path, ident, mode=mode, parents=bool(payload.get("parents", False)))
        except VfsError as err:
            if err.code in ("ENOSPC", "EDQUOT"):
                await emit_fs_event(
                    ctx,
                    "fs.quota_exceeded",
                    {"path": normpath(path), "code": err.code, "message": err.message},
                    actor=ident.username,
                )
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.created", {"path": st["path"], "stat": st}, actor=ident.username)
        return JSONResponse(st, status_code=201)

    @router.post("/symlink", status_code=201)
    async def symlink_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        target = payload.get("target")
        link_path = payload.get("link_path")
        if not target or not isinstance(target, str) or not link_path or not isinstance(link_path, str):
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", "Both 'target' and 'link_path' are required.")
            )
        vfs = make_vfs(ctx)
        try:
            st = vfs.symlink(target, link_path, ident)
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.created", {"path": st["path"], "stat": st}, actor=ident.username)
        return JSONResponse(st, status_code=201)

    @router.get("/readlink")
    async def readlink_endpoint(request: Request, path: str = Query(...)) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            target = vfs.readlink(path, ident)
            return {"path": normpath(path), "target": target}
        except VfsError as err:
            raise_vfs_error(err)

    @router.post("/link", status_code=201)
    async def hardlink_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        src = payload.get("src")
        dst = payload.get("dst")
        if not src or not isinstance(src, str) or not dst or not isinstance(dst, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Both 'src' and 'dst' are required."))
        vfs = make_vfs(ctx)
        try:
            st = vfs.link(src, dst, ident)
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.created", {"path": st["path"], "stat": st}, actor=ident.username)
        return JSONResponse(st, status_code=201)

    @router.post("/rename")
    async def rename_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        src = payload.get("src")
        dst = payload.get("dst")
        if not src or not isinstance(src, str) or not dst or not isinstance(dst, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Both 'src' and 'dst' are required."))
        vfs = make_vfs(ctx)
        try:
            st = vfs.rename(
                src,
                dst,
                ident,
                replace=bool(payload.get("replace", True)),
                allow_cross_mount=bool(payload.get("allow_cross_mount", False)),
            )
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(
            ctx,
            "fs.renamed",
            {"src": normpath(src), "dst": st["path"], "path": st["path"], "stat": st},
            actor=ident.username,
        )
        return st

    @router.post("/copy", status_code=201)
    async def copy_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident = authenticate(request, ctx)
        src = payload.get("src")
        dst = payload.get("dst")
        if not src or not isinstance(src, str) or not dst or not isinstance(dst, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Both 'src' and 'dst' are required."))
        vfs = make_vfs(ctx)
        try:
            st = vfs.copy(
                src,
                dst,
                ident,
                recursive=bool(payload.get("recursive", False)),
                overwrite=bool(payload.get("overwrite", True)),
            )
        except VfsError as err:
            if err.code in ("ENOSPC", "EDQUOT"):
                await emit_fs_event(
                    ctx,
                    "fs.quota_exceeded",
                    {"path": normpath(dst), "code": err.code, "message": err.message},
                    actor=ident.username,
                )
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.created", {"path": st["path"], "stat": st}, actor=ident.username)
        return JSONResponse(st, status_code=201)

    @router.delete("/rm")
    async def rm_endpoint(
        request: Request,
        path: str = Query(...),
        recursive: bool = Query(default=False),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        norm = normpath(path)
        try:
            if recursive:
                vfs.rm_tree(norm, ident)
            else:
                st = vfs.lstat(norm, ident)
                if st["kind"] == "dir":
                    vfs.rmdir(norm, ident)
                else:
                    vfs.unlink(norm, ident)
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.deleted", {"path": norm, "recursive": recursive}, actor=ident.username)
        return {"deleted": norm, "recursive": recursive}

    @router.post("/chmod")
    async def chmod_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        path = payload.get("path")
        if not path or not isinstance(path, str) or "mode" not in payload:
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Both 'path' and 'mode' are required."))
        mode = parse_mode(payload["mode"])
        assert mode is not None
        vfs = make_vfs(ctx)
        try:
            return vfs.chmod(path, mode, ident)
        except VfsError as err:
            raise_vfs_error(err)

    @router.post("/chown")
    async def chown_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        path = payload.get("path")
        if not path or not isinstance(path, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing required field 'path'."))
        uid = payload.get("uid")
        gid = payload.get("gid")
        if uid is not None and not isinstance(uid, int):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "'uid' must be an integer."))
        if gid is not None and not isinstance(gid, int):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "'gid' must be an integer."))
        vfs = make_vfs(ctx)
        try:
            return vfs.chown(path, uid, gid, ident)
        except VfsError as err:
            raise_vfs_error(err)

    @router.post("/truncate")
    async def truncate_endpoint(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        path = payload.get("path")
        size = payload.get("size")
        if not path or not isinstance(path, str) or not isinstance(size, int) or isinstance(size, bool):
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", "Both 'path' and integer 'size' are required.")
            )
        vfs = make_vfs(ctx)
        try:
            st = vfs.truncate(path, size, ident)
        except VfsError as err:
            if err.code in ("ENOSPC", "EDQUOT"):
                await emit_fs_event(
                    ctx,
                    "fs.quota_exceeded",
                    {"path": normpath(path), "code": err.code, "message": err.message},
                    actor=ident.username,
                )
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.modified", {"path": st["path"], "stat": st}, actor=ident.username)
        return st

    # -- Extended Attributes -------------------------------------------------------

    @router.get("/xattrs")
    async def get_xattrs(request: Request, path: str = Query(...)) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            attrs = vfs.listxattr(path, ident)
            return {"path": normpath(path), "xattrs": attrs}
        except VfsError as err:
            raise_vfs_error(err)

    @router.put("/xattrs")
    async def put_xattr(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        path = payload.get("path")
        name = payload.get("name")
        value = payload.get("value")
        if not path or not isinstance(path, str) or not name or not isinstance(name, str) or value is None:
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", "'path', 'name', and 'value' are required.")
            )
        vfs = make_vfs(ctx)
        try:
            attrs = vfs.setxattr(path, name, str(value), ident)
            return {"path": normpath(path), "xattrs": attrs}
        except VfsError as err:
            raise_vfs_error(err)

    @router.delete("/xattrs")
    async def delete_xattr(
        request: Request,
        path: str = Query(...),
        name: str = Query(...),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            vfs.removexattr(path, name, ident)
            return {"path": normpath(path), "removed": name}
        except VfsError as err:
            raise_vfs_error(err)

    # -- Search & Watch Events -----------------------------------------------------

    @router.get("/search")
    async def search_endpoint(
        request: Request,
        path: str = Query(default="/"),
        pattern: str = Query(default="*"),
        kind: str | None = Query(default=None),
        mount_id: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> dict[str, Any]:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        try:
            results = vfs.search(
                path,
                ident,
                pattern=pattern,
                kind=kind,
                mount_id=mount_id,
                max_results=limit,
            )
        except VfsError as err:
            raise_vfs_error(err)
        return {
            "path": normpath(path),
            "pattern": pattern,
            "count": len(results),
            "results": results,
        }

    @router.get("/events")
    async def events_endpoint(
        request: Request,
        since: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        authenticate(request, ctx)
        vfs = make_vfs(ctx)
        evs = vfs.events(since=since, limit=limit)
        next_since = int(evs[-1]["seq"]) if evs else since
        return {"events": evs, "next_since": next_since}

    # -- Webhook Subscriptions -----------------------------------------------------

    @router.get("/webhooks")
    async def list_webhooks(request: Request) -> dict[str, Any]:
        authenticate(request, ctx)
        return {"webhooks": ctx.store.collection(WEBHOOKS_COLLECTION).values()}

    @router.post("/webhooks", status_code=201)
    async def create_webhook(
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        ident: PosixIdentity = authenticate(request, ctx)
        url = payload.get("url")
        if not url or not isinstance(url, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing required field 'url'."))
        raw_events = payload.get("events")
        if raw_events is None:
            events = sorted(VALID_WEBHOOK_EVENTS)
        elif isinstance(raw_events, list) and raw_events:
            invalid = [e for e in raw_events if e != "*" and e not in VALID_WEBHOOK_EVENTS]
            if invalid:
                raise EmulatorError(
                    400,
                    format_error_body(
                        400,
                        "EINVAL",
                        f"Unsupported webhook event(s): {', '.join(map(str, invalid))}.",
                    ),
                )
            events = [str(e) for e in raw_events]
        else:
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", "'events' must be a non-empty list of event names.")
            )
        secret = str(payload.get("secret") or ctx.ids.token("whsec_", 32))
        path_prefix = payload.get("path_prefix")
        if path_prefix is not None:
            path_prefix = normpath(str(path_prefix))
        sub = {
            "id": ctx.ids.prefixed("wh", 16),
            "url": url,
            "events": events,
            "secret": secret,
            "path_prefix": path_prefix,
            "created_by": ident.username,
            "created_at": isoformat_z(ctx.clock.now()),
        }
        ctx.store.collection(WEBHOOKS_COLLECTION).put(sub)
        return JSONResponse(sub, status_code=201)

    @router.delete("/webhooks/{webhook_id}")
    async def delete_webhook(request: Request, webhook_id: str) -> dict[str, Any]:
        authenticate(request, ctx)
        removed = ctx.store.collection(WEBHOOKS_COLLECTION).delete(webhook_id)
        if removed is None:
            raise EmulatorError(404, format_error_body(404, "ENOENT", f"Webhook '{webhook_id}' not found."))
        return {"deleted": True, "id": webhook_id}

    return router
