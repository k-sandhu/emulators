"""Control-plane actions (``/_emulator/actions/<name>``) for the filesystem provider."""

from __future__ import annotations

import base64
import posixpath
from typing import Any

from emulators.core.errors import EmulatorError
from emulators.core.provider import Provider, ProviderContext
from emulators.providers._vfs import ROOT_IDENTITY, VfsError, normpath, resolve_identity

from .http_utils import format_error_body, make_vfs, parse_mode, raise_vfs_error
from .webhooks import emit_fs_event


def register_actions(provider: Provider) -> None:
    """Attach control-plane simulation actions to ``provider``."""

    @provider.action("mount")
    async def action_mount(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
        """Mount a new filesystem volume (memfs, tmpfs, worldfs, bind, overlay)."""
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
                identity=ROOT_IDENTITY,
                create_target=bool(payload.get("create_target", True)),
            )
            stats = vfs.statvfs(mnt["target"])
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(ctx, "fs.mounted", {"mount": mnt, "target": mnt["target"]}, actor="root")
        return {**mnt, "statvfs": stats}

    @provider.action("unmount")
    async def action_unmount(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
        """Unmount an active mount by ``mount_id`` or ``target``."""
        vfs = make_vfs(ctx)
        ref = payload.get("mount_id") or payload.get("target")
        if not ref or not isinstance(ref, str):
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", "Provide 'mount_id' or 'target' to unmount.")
            )
        try:
            removed = vfs.unmount(ref, force=bool(payload.get("force", False)), identity=ROOT_IDENTITY)
        except VfsError as err:
            raise_vfs_error(err)
        await emit_fs_event(
            ctx, "fs.unmounted", {"mount": removed, "target": removed["target"]}, actor="root"
        )
        return {"unmounted": removed}

    @provider.action("remount")
    async def action_remount(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
        """Remount an active mount with updated flags or quota limits."""
        vfs = make_vfs(ctx)
        ref = payload.get("mount_id") or payload.get("target")
        if not ref or not isinstance(ref, str):
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", "Provide 'mount_id' or 'target' to remount.")
            )
        try:
            updated = vfs.remount(
                ref,
                readonly=payload.get("readonly"),
                noexec=payload.get("noexec"),
                nosuid=payload.get("nosuid"),
                quota_bytes=payload.get("quota_bytes"),
                quota_inodes=payload.get("quota_inodes"),
                identity=ROOT_IDENTITY,
            )
            stats = vfs.statvfs(updated["target"])
        except VfsError as err:
            raise_vfs_error(err)
        return {**updated, "statvfs": stats}

    @provider.action("drop_file")
    async def action_drop_file(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
        """Drop a file directly into the VFS, creating parent directories if requested."""
        vfs = make_vfs(ctx)
        path = payload.get("path")
        if not path or not isinstance(path, str):
            raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing required field 'path'."))
        user_ref = payload.get("user")
        ident = resolve_identity(ctx.world, user_ref) if user_ref else ROOT_IDENTITY
        if ident is None:
            raise EmulatorError(404, format_error_body(404, "ENOENT", f"Unknown user '{user_ref}'."))

        if "content_base64" in payload and payload["content_base64"] is not None:
            try:
                raw = base64.b64decode(str(payload["content_base64"]))
            except ValueError as exc:
                raise EmulatorError(
                    400, format_error_body(400, "EINVAL", "Invalid base64 in 'content_base64'.")
                ) from exc
        else:
            content = payload.get("content", "")
            raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)

        mode = parse_mode(payload.get("mode"))
        mkdir_parents = bool(payload.get("mkdir_parents", True))
        norm = normpath(path)
        existed = False
        try:
            vfs.lstat(norm, ROOT_IDENTITY)
            existed = True
        except VfsError:
            existed = False

        try:
            if mkdir_parents:
                parent = posixpath.dirname(norm)
                if parent and parent != "/":
                    vfs.mkdir(parent, ROOT_IDENTITY, parents=True)
            st = vfs.write_bytes(norm, raw, ROOT_IDENTITY, truncate=True, create=True, mode=mode)
            if ident.uid != 0 or ident.gid != 0:
                st = vfs.chown(norm, ident.uid, ident.gid, ROOT_IDENTITY)
        except VfsError as err:
            if err.code in ("ENOSPC", "EDQUOT"):
                await emit_fs_event(
                    ctx,
                    "fs.quota_exceeded",
                    {"path": norm, "code": err.code, "message": err.message},
                    actor=ident.username,
                )
            raise_vfs_error(err)

        event_type = "fs.modified" if existed else "fs.created"
        await emit_fs_event(ctx, event_type, {"path": st["path"], "stat": st}, actor=ident.username)
        return st

    @provider.action("fill_quota")
    async def action_fill_quota(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
        """Fill a quota-limited mount up to ``leave_free_bytes`` (default 0) with a filler file."""
        vfs = make_vfs(ctx)
        mount_ref = str(payload.get("mount") or payload.get("path") or "/tmp")
        leave_free = max(0, int(payload.get("leave_free_bytes", 0)))
        filename = str(payload.get("filename") or ".quota_filler")
        try:
            mnt = vfs.get_mount(mount_ref)
            stats = vfs.statvfs(mnt["target"])
        except VfsError as err:
            raise_vfs_error(err)

        quota_bytes = stats.get("quota_bytes")
        if quota_bytes is None:
            raise EmulatorError(
                400,
                format_error_body(
                    400,
                    "EINVAL",
                    f"Mount '{mnt['target']}' has no byte quota configured.",
                    path=mnt["target"],
                ),
            )
        target_dir = mnt["target"]
        filler_path = f"/{filename}" if target_dir == "/" else f"{target_dir}/{filename}"

        # Account for existing filler if re-invoked.
        existing_size = 0
        try:
            existing_stat = vfs.lstat(filler_path, ROOT_IDENTITY)
            existing_size = int(existing_stat["size"])
        except VfsError:
            existing_size = 0

        used_without_filler = int(stats["used_bytes"]) - existing_size
        fill_bytes = max(0, int(quota_bytes) - used_without_filler - leave_free)
        try:
            st = vfs.write_bytes(
                filler_path,
                b"\x00" * fill_bytes,
                ROOT_IDENTITY,
                truncate=True,
                create=True,
                mode=0o600,
            )
            new_stats = vfs.statvfs(target_dir)
        except VfsError as err:
            raise_vfs_error(err)

        return {
            "path": st["path"],
            "filled_bytes": fill_bytes,
            "leave_free_bytes": leave_free,
            "statvfs": new_stats,
        }
