"""POSIX virtual filesystem engine with mounts, bind/overlay, symlinks, quotas, and permissions.

All mutable state lives inside a :class:`emulators.core.store.Store` (collections
``vfs_volumes``, ``vfs_inodes``, ``vfs_mounts``, ``vfs_events`` plus ``store.meta``), so
``hub.reset()`` and ``/_emulator/snapshots`` restore filesystem state instantaneously.
"""

from __future__ import annotations

import fnmatch
import hashlib
import posixpath
import stat as _stat
from datetime import datetime
from typing import TYPE_CHECKING, Any

from emulators.core.clock import isoformat_z
from emulators.core.store import Record, Store
from emulators.world.documents import EXTENSION_TO_MIME
from emulators.world.documents import render as render_document

from .errors import VfsError
from .identity import ROOT_IDENTITY, PosixIdentity, world_directory

if TYPE_CHECKING:
    from emulators.core.provider import ProviderContext

R_OK = 4
W_OK = 2
X_OK = 1

MAX_SYMLINKS = 40
WHITEOUT_PREFIX = ".wh."
OPAQUE_MARKER = ".wh..wh..opq"
DEFAULT_BLOCK_SIZE = 4096
DEFAULT_QUOTA_BYTES = 1024 * 1024 * 1024  # 1 GiB reporting default when unbounded
DEFAULT_QUOTA_INODES = 100_000


def normpath(path: str) -> str:
    """Normalize a POSIX path to an absolute canonical form without trailing slash."""
    if "\x00" in path:
        raise VfsError("EINVAL", "Path contains null byte.", path=path)
    if not path:
        return "/"
    if not path.startswith("/"):
        path = "/" + path
    cleaned = posixpath.normpath(path)
    # posixpath.normpath("//a") can return "//a" per POSIX; collapse leading slashes.
    while cleaned.startswith("//"):
        cleaned = cleaned[1:]
    return cleaned or "/"


def format_mode(kind: str, mode: int) -> str:
    """Render an ``ls -l`` mode string such as ``drwxr-xr-x`` or ``-rw-r--r--``."""
    prefix = {"dir": "d", "file": "-", "symlink": "l", "fifo": "p"}.get(kind, "-")
    perms = mode & 0o7777
    chars = []
    for shift in (6, 3, 0):
        bits = (perms >> shift) & 7
        chars.append("r" if bits & 4 else "-")
        chars.append("w" if bits & 2 else "-")
        x = "x" if bits & 1 else "-"
        if (shift == 6 and (perms & 0o4000)) or (shift == 3 and (perms & 0o2000)):
            x = "s" if bits & 1 else "S"
        elif shift == 0 and (perms & 0o1000):
            x = "t" if bits & 1 else "T"
        chars.append(x)
    return prefix + "".join(chars)


def posix_st_mode(kind: str, mode: int) -> int:
    """Combine POSIX file-type bits (``S_IFDIR``, ``S_IFREG``, ``S_IFLNK``) with ``mode``."""
    ft = {
        "dir": _stat.S_IFDIR,
        "file": _stat.S_IFREG,
        "symlink": _stat.S_IFLNK,
        "fifo": _stat.S_IFIFO,
    }.get(kind, _stat.S_IFREG)
    return ft | (mode & 0o7777)


def guess_mime(path: str, kind: str) -> str:
    if kind == "dir":
        return "inode/directory"
    if kind == "symlink":
        return "inode/symlink"
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return EXTENSION_TO_MIME.get(ext, "application/octet-stream")


def _inode_key(volume: str, ino: int) -> str:
    return f"{volume}:{ino}"


class VfsEngine:
    """Stateful POSIX filesystem engine operating over a provider's :class:`Store`."""

    def __init__(self, ctx: ProviderContext, *, store: Store | None = None) -> None:
        self.ctx = ctx
        self.store = store if store is not None else ctx.store
        self._by_key, self._uid_names, self._gid_info = world_directory(ctx.world)
        self._docs_by_id = {doc.id: doc for doc in ctx.world.documents}

    # -- low-level store helpers ---------------------------------------------------

    def _now(self) -> datetime:
        return self.ctx.clock.now()

    def _now_iso(self) -> str:
        return isoformat_z(self._now())

    def _now_ts(self) -> int:
        return int(self._now().timestamp())

    def _next_ino(self) -> int:
        nxt = int(self.store.meta.get("vfs_next_ino", 2))
        self.store.meta["vfs_next_ino"] = nxt + 1
        return nxt

    def _next_event_seq(self) -> int:
        nxt = int(self.store.meta.get("vfs_next_event", 1))
        self.store.meta["vfs_next_event"] = nxt + 1
        return nxt

    def _vol(self, vol_id: str) -> Record:
        vol = self.store["vfs_volumes"].get(vol_id)
        if vol is None:
            raise VfsError("ENOENT", f"Volume '{vol_id}' not found.")
        return vol

    def _inode(self, volume: str, ino: int) -> Record:
        node = self.store["vfs_inodes"].get(_inode_key(volume, ino))
        if node is None:
            raise VfsError("ENOENT", f"Inode {volume}:{ino} not found.")
        return node

    def _owner_name(self, uid: int) -> str:
        return self._uid_names.get(uid, str(uid))

    def _group_name(self, gid: int) -> str:
        info = self._gid_info.get(gid)
        return info[0] if info else str(gid)

    def _record_event(
        self,
        kind: str,
        path: str,
        identity: PosixIdentity,
        *,
        mount_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Record:
        seq = self._next_event_seq()
        ev: Record = {
            "id": str(seq),
            "seq": seq,
            "type": kind,
            "path": path,
            "actor": identity.username,
            "uid": identity.uid,
            "mount_id": mount_id,
            "timestamp": self._now_iso(),
        }
        if extra:
            ev.update(extra)
        coll = self.store["vfs_events"]
        coll.put(ev)
        # Keep ring buffer bounded to last 500 events.
        if len(coll) > 500:
            oldest = coll.ids()[: len(coll) - 500]
            for oid in oldest:
                coll.delete(oid)
        return ev

    def events(self, *, since: int = 0, limit: int = 200) -> list[Record]:
        with self.store.lock:
            rows = [e for e in self.store["vfs_events"] if int(e["seq"]) > since]
            return rows[: max(1, min(limit, 500))]

    # -- permissions ---------------------------------------------------------------

    def _check_access(
        self,
        node: Record,
        identity: PosixIdentity,
        mask: int,
        *,
        path: str | None = None,
    ) -> None:
        if identity.is_root or identity.uid == 0:
            if (mask & X_OK) and node["kind"] == "file" and not (node["mode"] & 0o111):
                raise VfsError("EACCES", "Permission denied (not executable).", path=path)
            return
        mode = int(node["mode"]) & 0o777
        if identity.uid == int(node["uid"]):
            bits = (mode >> 6) & 7
        elif int(node["gid"]) in identity.groups:
            bits = (mode >> 3) & 7
        else:
            bits = mode & 7
        if (bits & mask) != mask:
            raise VfsError("EACCES", f"Permission denied for '{identity.username}'.", path=path)

    def _check_sticky(
        self,
        parent: Record,
        target: Record,
        identity: PosixIdentity,
        *,
        path: str | None = None,
    ) -> None:
        if identity.is_root or identity.uid == 0:
            return
        if (int(parent["mode"]) & 0o1000) and identity.uid not in (int(parent["uid"]), int(target["uid"])):
            raise VfsError(
                "EPERM",
                "Operation not permitted (sticky bit set on parent directory).",
                path=path,
            )

    # -- volumes & quotas ----------------------------------------------------------

    def create_volume(
        self,
        name: str,
        *,
        fstype: str = "memfs",
        quota_bytes: int | None = None,
        quota_inodes: int | None = None,
        root_mode: int = 0o755,
        uid: int = 0,
        gid: int = 0,
        options: dict[str, Any] | None = None,
        timestamp: datetime | None = None,
    ) -> Record:
        with self.store.lock:
            if self.store["vfs_volumes"].get(name) is not None:
                raise VfsError("EEXIST", f"Volume '{name}' already exists.")
            ts = int((timestamp or self._now()).timestamp())
            vol: Record = {
                "id": name,
                "name": name,
                "fstype": fstype,
                "quota_bytes": quota_bytes,
                "quota_inodes": quota_inodes,
                "used_bytes": 0,
                "used_inodes": 1,
                "options": dict(options or {}),
                "created_at": isoformat_z(timestamp or self._now()),
            }
            self.store["vfs_volumes"].put(vol)
            root_node = self._make_inode_record(
                volume=name,
                ino=1,
                kind="dir",
                mode=root_mode,
                uid=uid,
                gid=gid,
                ts=ts,
            )
            self.store["vfs_inodes"].put(root_node)
            return dict(vol)

    def delete_volume(self, volume_id: str) -> None:
        with self.store.lock:
            self._vol(volume_id)
            for m in self.store["vfs_mounts"]:
                refs = {m.get("source"), m.get("upper_volume"), *m.get("lower_volumes", [])}
                if volume_id in refs:
                    raise VfsError("EBUSY", f"Volume '{volume_id}' is currently mounted at '{m['target']}'.")
            prefix = f"{volume_id}:"
            for key in [k for k in self.store["vfs_inodes"].ids() if k.startswith(prefix)]:
                self.store["vfs_inodes"].delete(key)
            self.store["vfs_volumes"].delete(volume_id)

    def list_volumes(self) -> list[Record]:
        with self.store.lock:
            return [dict(v) for v in self.store["vfs_volumes"]]

    def get_volume(self, volume_id: str) -> Record:
        with self.store.lock:
            return dict(self._vol(volume_id))

    def _charge_inode(
        self, volume: str, delta_inodes: int, delta_bytes: int, *, path: str | None = None
    ) -> None:
        vol = self._vol(volume)
        new_inodes = int(vol["used_inodes"]) + delta_inodes
        new_bytes = int(vol["used_bytes"]) + delta_bytes
        if delta_inodes > 0 and vol["quota_inodes"] is not None and new_inodes > int(vol["quota_inodes"]):
            raise VfsError("ENOSPC", f"Inode quota exceeded on volume '{volume}'.", path=path)
        if delta_bytes > 0 and vol["quota_bytes"] is not None and new_bytes > int(vol["quota_bytes"]):
            raise VfsError("ENOSPC", f"Disk quota exceeded on volume '{volume}'.", path=path)
        vol["used_inodes"] = max(0, new_inodes)
        vol["used_bytes"] = max(0, new_bytes)

    def _make_inode_record(
        self,
        *,
        volume: str,
        ino: int,
        kind: str,
        mode: int,
        uid: int,
        gid: int,
        ts: int,
        size: int = 0,
        blob_key: str | None = None,
        lazy_doc_id: str | None = None,
        target: str | None = None,
    ) -> Record:
        return {
            "id": _inode_key(volume, ino),
            "volume": volume,
            "ino": ino,
            "kind": kind,
            "mode": mode & 0o7777,
            "uid": uid,
            "gid": gid,
            "size": size,
            "blob_key": blob_key,
            "lazy_doc_id": lazy_doc_id,
            "target": target,
            "nlink": 2 if kind == "dir" else 1,
            "atime": ts,
            "mtime": ts,
            "ctime": ts,
            "xattrs": {},
            "entries": {} if kind == "dir" else None,
        }

    # -- mounts --------------------------------------------------------------------

    def mount(
        self,
        target: str,
        *,
        source: str | None = None,
        fstype: str = "memfs",
        readonly: bool = False,
        noexec: bool = False,
        nosuid: bool = False,
        quota_bytes: int | None = None,
        quota_inodes: int | None = None,
        upper_volume: str | None = None,
        lower_volumes: list[str] | None = None,
        subroot: str = "/",
        options: dict[str, Any] | None = None,
        identity: PosixIdentity = ROOT_IDENTITY,
        create_target: bool = False,
        mount_id: str | None = None,
    ) -> Record:
        if not identity.is_root:
            raise VfsError("EPERM", "Only root/admin may mount filesystems.", path=target)
        target = normpath(target)
        if fstype not in ("memfs", "tmpfs", "worldfs", "bind", "overlay"):
            raise VfsError("EINVAL", f"Unsupported filesystem type '{fstype}'.", path=target)
        with self.store.lock:
            for existing in self.store["vfs_mounts"]:
                if existing["target"] == target:
                    raise VfsError("EBUSY", f"Mountpoint '{target}' is already mounted.", path=target)

            # Verify mountpoint exists when mounting under an already-mounted root.
            if target != "/" and self.store["vfs_mounts"].first(target="/") is not None:
                if create_target:
                    self._ensure_dir_unlocked(target, ROOT_IDENTITY, mode=0o755)
                else:
                    res = self._resolve_unlocked(target, ROOT_IDENTITY, follow_symlinks=True)
                    if res["node"]["kind"] != "dir":
                        raise VfsError("ENOTDIR", f"Mountpoint '{target}' is not a directory.", path=target)

            mid = mount_id or f"mnt-{self.ctx.ids.sequence('vfs_mount')}"
            bind_volume: str | None = None
            bind_subroot = normpath(subroot)
            resolved_lowers: list[str] = []
            resolved_upper: str | None = None

            if fstype == "bind":
                if not source:
                    raise VfsError("EINVAL", "Bind mount requires 'source' path or volume.", path=target)
                if source.startswith("/"):
                    src_res = self._resolve_unlocked(source, ROOT_IDENTITY, follow_symlinks=True)
                    if src_res["node"]["kind"] != "dir":
                        raise VfsError("ENOTDIR", f"Bind source '{source}' is not a directory.", path=source)
                    src_mnt = src_res["mount"]
                    if src_mnt["fstype"] == "overlay":
                        # Bind onto an overlay's upper or flatten: reference its resolved volume & subpath.
                        bind_volume = src_res["volume"]
                        bind_subroot = src_res["rel_path"]
                    else:
                        bind_volume = src_mnt["source_volume"]
                        bind_subroot = normpath(
                            posixpath.join(src_mnt["subroot"], src_res["rel_path"].lstrip("/"))
                        )
                else:
                    bind_volume = source
                    self._vol(bind_volume)
                source_label = source
            elif fstype == "overlay":
                if not lower_volumes:
                    raise VfsError("EINVAL", "Overlay mount requires non-empty 'lower_volumes'.", path=target)
                for lv in lower_volumes:
                    self._vol(lv)
                resolved_lowers = list(lower_volumes)
                resolved_upper = upper_volume or f"{mid}-upper"
                if self.store["vfs_volumes"].get(resolved_upper) is None:
                    self.create_volume(
                        resolved_upper,
                        fstype="memfs",
                        quota_bytes=quota_bytes,
                        quota_inodes=quota_inodes,
                    )
                else:
                    self._vol(resolved_upper)
                bind_volume = resolved_upper
                source_label = f"overlay({resolved_upper}:{'+'.join(resolved_lowers)})"
            else:
                vol_name = source or f"vol-{mid}"
                if self.store["vfs_volumes"].get(vol_name) is None:
                    root_mode = 0o1777 if fstype == "tmpfs" and target == "/tmp" else 0o755
                    self.create_volume(
                        vol_name,
                        fstype=fstype,
                        quota_bytes=quota_bytes,
                        quota_inodes=quota_inodes,
                        root_mode=root_mode,
                    )
                else:
                    vol = self._vol(vol_name)
                    if quota_bytes is not None:
                        vol["quota_bytes"] = quota_bytes
                    if quota_inodes is not None:
                        vol["quota_inodes"] = quota_inodes
                bind_volume = vol_name
                source_label = vol_name

            record: Record = {
                "id": mid,
                "target": target,
                "source": source_label,
                "source_volume": bind_volume,
                "subroot": bind_subroot,
                "fstype": fstype,
                "readonly": bool(readonly),
                "noexec": bool(noexec),
                "nosuid": bool(nosuid),
                "upper_volume": resolved_upper,
                "lower_volumes": resolved_lowers,
                "options": dict(options or {}),
                "mounted_at": self._now_iso(),
                "mounted_by": identity.username,
            }
            self.store["vfs_mounts"].put(record)
            self._record_event(
                "mount", target, identity, mount_id=mid, extra={"fstype": fstype, "readonly": readonly}
            )
            return dict(record)

    def remount(
        self,
        mount_ref: str,
        *,
        readonly: bool | None = None,
        noexec: bool | None = None,
        nosuid: bool | None = None,
        quota_bytes: int | None = None,
        quota_inodes: int | None = None,
        identity: PosixIdentity = ROOT_IDENTITY,
    ) -> Record:
        if not identity.is_root:
            raise VfsError("EPERM", "Only root/admin may remount filesystems.")
        with self.store.lock:
            mnt = self._find_mount(mount_ref)
            if readonly is not None:
                mnt["readonly"] = bool(readonly)
            if noexec is not None:
                mnt["noexec"] = bool(noexec)
            if nosuid is not None:
                mnt["nosuid"] = bool(nosuid)
            vol_id = mnt.get("upper_volume") or mnt.get("source_volume")
            if vol_id and (quota_bytes is not None or quota_inodes is not None):
                vol = self._vol(vol_id)
                if quota_bytes is not None:
                    vol["quota_bytes"] = quota_bytes if quota_bytes >= 0 else None
                if quota_inodes is not None:
                    vol["quota_inodes"] = quota_inodes if quota_inodes >= 0 else None
            self._record_event(
                "remount", mnt["target"], identity, mount_id=mnt["id"], extra={"readonly": mnt["readonly"]}
            )
            return dict(mnt)

    def unmount(
        self,
        mount_ref: str,
        *,
        force: bool = False,
        identity: PosixIdentity = ROOT_IDENTITY,
    ) -> Record:
        if not identity.is_root:
            raise VfsError("EPERM", "Only root/admin may unmount filesystems.")
        with self.store.lock:
            mnt = self._find_mount(mount_ref)
            target = mnt["target"]
            if target == "/":
                raise VfsError("EBUSY", "Cannot unmount root filesystem '/'.", path="/")
            prefix = target + "/"
            children = [m for m in self.store["vfs_mounts"] if m["target"].startswith(prefix)]
            if children and not force:
                raise VfsError(
                    "EBUSY",
                    f"Mountpoint '{target}' has active child mounts: {[c['target'] for c in children]}.",
                    path=target,
                )
            for child in sorted(children, key=lambda c: len(c["target"]), reverse=True):
                self.store["vfs_mounts"].delete(child["id"])
                self._record_event("unmount", child["target"], identity, mount_id=child["id"])
            removed = dict(mnt)
            self.store["vfs_mounts"].delete(mnt["id"])
            self._record_event("unmount", target, identity, mount_id=mnt["id"])
            return removed

    def _find_mount(self, mount_ref: str) -> Record:
        mnt = self.store["vfs_mounts"].get(mount_ref)
        if mnt is not None:
            return mnt
        target = normpath(mount_ref)
        for candidate in self.store["vfs_mounts"]:
            if candidate["target"] == target:
                return candidate
        raise VfsError("ENOENT", f"Mount '{mount_ref}' not found.", path=mount_ref)

    def list_mounts(self) -> list[Record]:
        with self.store.lock:
            mounts = sorted(self.store["vfs_mounts"].values(), key=lambda m: (len(m["target"]), m["target"]))
            return [dict(m) for m in mounts]

    def get_mount(self, mount_ref: str) -> Record:
        with self.store.lock:
            return dict(self._find_mount(mount_ref))

    def resolve_mount(self, path: str) -> tuple[Record, str]:
        """Return ``(mount_record, relative_path_inside_mount)`` for the longest matching mount."""
        abs_path = normpath(path)
        with self.store.lock:
            best: Record | None = None
            best_len = -1
            for mnt in self.store["vfs_mounts"]:
                target = mnt["target"]
                matched = True if target == "/" else abs_path == target or abs_path.startswith(target + "/")
                if matched and len(target) > best_len:
                    best = mnt
                    best_len = len(target)
            if best is None:
                raise VfsError("ENOENT", "No root filesystem is mounted.", path=abs_path)
            rel = abs_path if best["target"] == "/" else abs_path[len(best["target"]) :] or "/"
            return best, rel

    def statvfs(self, path: str = "/") -> Record:
        with self.store.lock:
            mnt, _ = self.resolve_mount(path)
            vol_id = mnt.get("upper_volume") or mnt["source_volume"]
            vol = self._vol(vol_id)
            used_bytes = int(vol["used_bytes"])
            used_inodes = int(vol["used_inodes"])
            if mnt["fstype"] == "overlay":
                for lv in mnt["lower_volumes"]:
                    lvol = self._vol(lv)
                    used_bytes += int(lvol["used_bytes"])
                    used_inodes += int(lvol["used_inodes"])
            quota_bytes = vol["quota_bytes"]
            quota_inodes = vol["quota_inodes"]
            total_bytes = (
                int(quota_bytes) if quota_bytes is not None else max(DEFAULT_QUOTA_BYTES, used_bytes)
            )
            total_inodes = (
                int(quota_inodes) if quota_inodes is not None else max(DEFAULT_QUOTA_INODES, used_inodes)
            )
            avail_bytes = max(0, total_bytes - used_bytes)
            avail_inodes = max(0, total_inodes - used_inodes)
            return {
                "mount_id": mnt["id"],
                "target": mnt["target"],
                "source": mnt["source"],
                "fstype": mnt["fstype"],
                "readonly": mnt["readonly"],
                "bsize": DEFAULT_BLOCK_SIZE,
                "frsize": DEFAULT_BLOCK_SIZE,
                "blocks": total_bytes // DEFAULT_BLOCK_SIZE,
                "bfree": avail_bytes // DEFAULT_BLOCK_SIZE,
                "bavail": avail_bytes // DEFAULT_BLOCK_SIZE,
                "files": total_inodes,
                "ffree": avail_inodes,
                "favail": avail_inodes,
                "used_bytes": used_bytes,
                "quota_bytes": quota_bytes,
                "used_inodes": used_inodes,
                "quota_inodes": quota_inodes,
            }

    def mtab_text(self) -> str:
        lines: list[str] = []
        for mnt in self.list_mounts():
            opts = ["ro" if mnt["readonly"] else "rw"]
            if mnt.get("noexec"):
                opts.append("noexec")
            if mnt.get("nosuid"):
                opts.append("nosuid")
            if mnt["fstype"] == "overlay":
                opts.append(f"upperdir={mnt['upper_volume']}")
                opts.append(f"lowerdir={':'.join(mnt['lower_volumes'])}")
            lines.append(f"{mnt['source']} {mnt['target']} {mnt['fstype']} {','.join(opts)} 0 0")
        return "\n".join(lines) + ("\n" if lines else "")

    # -- volume-level path lookup & overlay helpers --------------------------------

    def _lookup_in_volume(self, volume: str, rel_path: str) -> Record | None:
        node = self._inode(volume, 1)
        parts = [p for p in normpath(rel_path).split("/") if p]
        for part in parts:
            if node["kind"] != "dir":
                return None
            child_ino = (node["entries"] or {}).get(part)
            if child_ino is None:
                return None
            node = self._inode(volume, child_ino)
        return node

    def _overlay_lookup(self, mnt: Record, rel_path: str) -> tuple[str, Record, bool] | None:
        """Resolve ``rel_path`` inside an overlay mount.

        Returns ``(volume, node, from_upper)`` or ``None`` if absent/whited out.
        """
        upper = mnt["upper_volume"]
        rel = normpath(rel_path)
        if rel == "/":
            return upper, self._inode(upper, 1), True

        parts = [p for p in rel.split("/") if p]
        # Walk upper to check whiteouts & opaque directories along the path.
        upper_node: Record | None = self._inode(upper, 1)
        opaque = False
        for idx, part in enumerate(parts):
            if upper_node is None or upper_node["kind"] != "dir":
                break
            entries = upper_node["entries"] or {}
            if f"{WHITEOUT_PREFIX}{part}" in entries:
                return None
            if OPAQUE_MARKER in entries:
                opaque = True
            child_ino = entries.get(part)
            if child_ino is None:
                upper_node = None
                break
            upper_node = self._inode(upper, child_ino)
            if idx < len(parts) - 1 and upper_node["kind"] != "dir":
                return None

        if upper_node is not None:
            return upper, upper_node, True
        if opaque:
            return None

        for lower in mnt["lower_volumes"]:
            lnode = self._lookup_in_volume(lower, rel)
            if lnode is not None:
                return lower, lnode, False
        return None

    def _overlay_ensure_upper_dir(self, mnt: Record, rel_dir: str, identity: PosixIdentity) -> Record:
        """Ensure ``rel_dir`` exists in ``mnt['upper_volume']``, copying metadata from lower if present."""
        upper = mnt["upper_volume"]
        rel = normpath(rel_dir)
        node = self._inode(upper, 1)
        if rel == "/":
            return node
        parts = [p for p in rel.split("/") if p]
        cur_path = ""
        for part in parts:
            cur_path = f"{cur_path}/{part}"
            entries = node["entries"]
            assert entries is not None
            # Remove whiteout if recreating a directory in upper.
            wh_name = f"{WHITEOUT_PREFIX}{part}"
            if wh_name in entries:
                wh_ino = entries.pop(wh_name)
                self._destroy_inode(upper, wh_ino)
            child_ino = entries.get(part)
            if child_ino is not None:
                child = self._inode(upper, child_ino)
                if child["kind"] != "dir":
                    raise VfsError("ENOTDIR", f"Not a directory: '{cur_path}'.", path=cur_path)
                node = child
                continue
            # Look up metadata in lower layers if available.
            lower_meta: Record | None = None
            for lv in mnt["lower_volumes"]:
                cand = self._lookup_in_volume(lv, cur_path)
                if cand is not None:
                    lower_meta = cand
                    break
            mode = int(lower_meta["mode"]) if lower_meta else (0o755 & ~identity.umask)
            uid = int(lower_meta["uid"]) if lower_meta else identity.uid
            gid = int(lower_meta["gid"]) if lower_meta else identity.gid
            self._charge_inode(upper, 1, 0, path=cur_path)
            ino = self._next_ino()
            child = self._make_inode_record(
                volume=upper,
                ino=ino,
                kind="dir",
                mode=mode,
                uid=uid,
                gid=gid,
                ts=self._now_ts(),
            )
            self.store["vfs_inodes"].put(child)
            entries[part] = ino
            node["nlink"] = int(node["nlink"]) + 1
            node = child
        return node

    def _overlay_copy_up(self, mnt: Record, rel_path: str, identity: PosixIdentity) -> Record:
        """Copy-up a lower-layer inode into the overlay's upper volume."""
        upper = mnt["upper_volume"]
        found = self._overlay_lookup(mnt, rel_path)
        if found is None:
            raise VfsError("ENOENT", f"No such file or directory: '{rel_path}'.", path=rel_path)
        _vol, node, from_upper = found
        if from_upper:
            return node
        parent_rel = posixpath.dirname(rel_path)
        name = posixpath.basename(rel_path)
        parent = self._overlay_ensure_upper_dir(mnt, parent_rel, identity)
        if node["kind"] == "dir":
            return self._overlay_ensure_upper_dir(mnt, rel_path, identity)
        # Materialize lazy doc bytes if needed before copying up.
        blob_key = node["blob_key"]
        size = int(node["size"])
        if node["kind"] == "file" and blob_key is None and node.get("lazy_doc_id"):
            raw = self._materialize_bytes(node)
            blob_key = self.store.blobs.put(raw)
            size = len(raw)
        self._charge_inode(upper, 1, size, path=rel_path)
        ino = self._next_ino()
        copied = self._make_inode_record(
            volume=upper,
            ino=ino,
            kind=node["kind"],
            mode=int(node["mode"]),
            uid=int(node["uid"]),
            gid=int(node["gid"]),
            ts=int(node["mtime"]),
            size=size,
            blob_key=blob_key,
            target=node.get("target"),
        )
        copied["xattrs"] = dict(node.get("xattrs", {}))
        self.store["vfs_inodes"].put(copied)
        parent["entries"][name] = ino
        return copied

    def _destroy_inode(self, volume: str, ino: int) -> None:
        node = self.store["vfs_inodes"].get(_inode_key(volume, ino))
        if node is None:
            return
        nlink = int(node["nlink"]) - 1
        if node["kind"] == "dir" or nlink <= 0:
            self._charge_inode(volume, -1, -int(node["size"]))
            self.store["vfs_inodes"].delete(_inode_key(volume, ino))
        else:
            node["nlink"] = nlink

    # -- chroot & path resolution (symlinks + cross-mount traversal) ---------------

    def _apply_chroot(self, path: str, chroot: str | None) -> tuple[str, str]:
        """Clamp ``path`` inside ``chroot`` (if any) and return ``(real_abs, virtual_abs)``."""
        virt = normpath(path)
        if not chroot or normpath(chroot) == "/":
            return virt, virt
        root = normpath(chroot)
        real = root if virt == "/" else normpath(root + virt)
        return real, virt

    def _virtualize(self, real_path: str, chroot: str | None) -> str:
        if not chroot or normpath(chroot) == "/":
            return normpath(real_path)
        root = normpath(chroot)
        rp = normpath(real_path)
        if rp == root:
            return "/"
        if rp.startswith(root + "/"):
            return rp[len(root) :]
        return "/"

    def _mount_lookup(self, mnt: Record, rel_path: str) -> tuple[str, Record] | None:
        if mnt["fstype"] == "overlay":
            found = self._overlay_lookup(mnt, rel_path)
            if found is None:
                return None
            return found[0], found[1]
        vol = mnt["source_volume"]
        vol_rel = (
            normpath(posixpath.join(mnt["subroot"], rel_path.lstrip("/")))
            if mnt["subroot"] != "/"
            else rel_path
        )
        node = self._lookup_in_volume(vol, vol_rel)
        return (vol, node) if node is not None else None

    def _resolve_unlocked(
        self,
        path: str,
        identity: PosixIdentity,
        *,
        follow_symlinks: bool = True,
        chroot: str | None = None,
        _depth: int = 0,
    ) -> dict[str, Any]:
        if _depth > MAX_SYMLINKS:
            raise VfsError("ELOOP", f"Too many levels of symbolic links: '{path}'.", path=path)
        real_target, _ = self._apply_chroot(path, chroot)
        parts = [p for p in real_target.split("/") if p]
        cur_abs = "/"
        mnt, rel = self.resolve_mount("/")
        looked = self._mount_lookup(mnt, rel)
        if looked is None:
            raise VfsError("ENOENT", "Root directory missing.", path="/")
        vol, node = looked

        for idx, part in enumerate(parts):
            if node["kind"] != "dir":
                raise VfsError("ENOTDIR", f"Not a directory: '{cur_abs}'.", path=cur_abs)
            self._check_access(node, identity, X_OK, path=cur_abs)
            nxt_abs = f"/{part}" if cur_abs == "/" else f"{cur_abs}/{part}"
            mnt, rel = self.resolve_mount(nxt_abs)
            looked = self._mount_lookup(mnt, rel)
            if looked is None:
                raise VfsError(
                    "ENOENT",
                    f"No such file or directory: '{self._virtualize(nxt_abs, chroot)}'.",
                    path=self._virtualize(nxt_abs, chroot),
                )
            vol, node = looked
            is_last = idx == len(parts) - 1
            if node["kind"] == "symlink" and (not is_last or follow_symlinks):
                link_target = str(node["target"] or "")
                remaining = "/".join(parts[idx + 1 :])
                if link_target.startswith("/"):
                    combined = posixpath.join(link_target, remaining) if remaining else link_target
                    return self._resolve_unlocked(
                        combined,
                        identity,
                        follow_symlinks=follow_symlinks,
                        chroot=chroot,
                        _depth=_depth + 1,
                    )
                parent_virt = self._virtualize(cur_abs, chroot)
                joined = (
                    posixpath.join(parent_virt, link_target, remaining)
                    if remaining
                    else posixpath.join(parent_virt, link_target)
                )
                return self._resolve_unlocked(
                    joined,
                    identity,
                    follow_symlinks=follow_symlinks,
                    chroot=chroot,
                    _depth=_depth + 1,
                )
            cur_abs = nxt_abs

        return {
            "abs_path": cur_abs,
            "virt_path": self._virtualize(cur_abs, chroot),
            "mount": mnt,
            "rel_path": rel,
            "volume": vol,
            "node": node,
        }

    def _resolve_parent_unlocked(
        self,
        path: str,
        identity: PosixIdentity,
        *,
        chroot: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        """Resolve the parent directory of ``path`` and return ``(parent_res, basename, target_abs)``."""
        _real_path, virt_path = self._apply_chroot(path, chroot)
        if virt_path == "/":
            raise VfsError("EINVAL", "Cannot operate on root '/' as a child entry.", path="/")
        parent_virt = posixpath.dirname(virt_path)
        name = posixpath.basename(virt_path)
        if not name or name in (".", "..") or name.startswith(WHITEOUT_PREFIX):
            raise VfsError("EINVAL", f"Invalid entry name '{name}'.", path=virt_path)
        parent_res = self._resolve_unlocked(parent_virt, identity, follow_symlinks=True, chroot=chroot)
        if parent_res["node"]["kind"] != "dir":
            raise VfsError("ENOTDIR", f"Parent '{parent_virt}' is not a directory.", path=virt_path)
        target_abs = f"/{name}" if parent_res["abs_path"] == "/" else f"{parent_res['abs_path']}/{name}"
        return parent_res, name, target_abs

    def _require_writable(self, mnt: Record, path: str) -> None:
        if mnt["readonly"]:
            raise VfsError("EROFS", f"Read-only file system at mount '{mnt['target']}'.", path=path)

    def _parent_writable_dir(
        self, mnt: Record, parent_rel: str, identity: PosixIdentity
    ) -> tuple[str, Record]:
        """Return ``(volume, dir_node)`` ready for mutation under ``mnt``."""
        if mnt["fstype"] == "overlay":
            return mnt["upper_volume"], self._overlay_ensure_upper_dir(mnt, parent_rel, identity)
        vol = mnt["source_volume"]
        vol_rel = (
            normpath(posixpath.join(mnt["subroot"], parent_rel.lstrip("/")))
            if mnt["subroot"] != "/"
            else parent_rel
        )
        node = self._lookup_in_volume(vol, vol_rel)
        if node is None:
            raise VfsError("ENOENT", f"Directory '{parent_rel}' not found.", path=parent_rel)
        return vol, node

    # -- lazy document rendering & metadata formatting -----------------------------

    def _materialize_bytes(self, node: Record) -> bytes:
        if node["blob_key"] is not None:
            return self.store.blobs.get(node["blob_key"])
        doc_id = node.get("lazy_doc_id")
        if doc_id and doc_id in self._docs_by_id:
            doc = self._docs_by_id[doc_id]
            try:
                author = self.ctx.world.person(doc.owner_id).display_name
            except KeyError:
                author = self.ctx.world.org.name
            rendered = render_document(
                doc.kind,
                title=doc.title,
                paragraphs=doc.paragraphs,
                author=author,
                table=doc.table,
                created=doc.created,
            )
            raw = rendered[0] if isinstance(rendered, tuple) else rendered
            key = self.store.blobs.put(raw)
            old_size = int(node["size"])
            node["blob_key"] = key
            node["size"] = len(raw)
            vol = self.store["vfs_volumes"].get(node["volume"])
            if vol is not None:
                vol["used_bytes"] = max(0, int(vol["used_bytes"]) + len(raw) - old_size)
            return raw
        return b""

    def _format_stat(self, node: Record, *, virt_path: str, mount: Record) -> Record:
        size = int(node["size"])
        if node["kind"] == "file" and node["blob_key"] is None and node.get("lazy_doc_id"):
            # Materialize size accurately for stat/PROPFIND/SFTP readers.
            raw = self._materialize_bytes(node)
            size = len(raw)
        etag_seed = f"{node['volume']}:{node['ino']}:{node['mtime']}:{size}:{node.get('blob_key') or ''}"
        etag = f'"{hashlib.sha256(etag_seed.encode()).hexdigest()[:16]}"'
        name = "/" if virt_path == "/" else posixpath.basename(virt_path)
        info: Record = {
            "name": name,
            "path": virt_path,
            "kind": node["kind"],
            "ino": int(node["ino"]),
            "volume": node["volume"],
            "mount_id": mount["id"],
            "mount_target": mount["target"],
            "readonly": bool(mount["readonly"]),
            "mode": int(node["mode"]),
            "st_mode": posix_st_mode(node["kind"], int(node["mode"])),
            "mode_str": format_mode(node["kind"], int(node["mode"])),
            "nlink": int(node["nlink"]),
            "uid": int(node["uid"]),
            "gid": int(node["gid"]),
            "owner": self._owner_name(int(node["uid"])),
            "group": self._group_name(int(node["gid"])),
            "size": size,
            "atime": int(node["atime"]),
            "mtime": int(node["mtime"]),
            "ctime": int(node["ctime"]),
            "etag": etag,
            "mime_type": guess_mime(virt_path, node["kind"]),
            "xattrs": dict(node.get("xattrs", {})),
        }
        if node["kind"] == "symlink":
            info["target"] = node.get("target")
        return info

    # -- public POSIX operations ---------------------------------------------------

    def stat(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        follow_symlinks: bool = True,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=follow_symlinks, chroot=chroot)
            return self._format_stat(res["node"], virt_path=res["virt_path"], mount=res["mount"])

    def lstat(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        return self.stat(path, identity, follow_symlinks=False, chroot=chroot)

    def realpath(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> str:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            return res["virt_path"]

    def readdir(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> list[Record]:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            node = res["node"]
            if node["kind"] != "dir":
                raise VfsError("ENOTDIR", f"Not a directory: '{res['virt_path']}'.", path=res["virt_path"])
            self._check_access(node, identity, R_OK | X_OK, path=res["virt_path"])
            names = self._dir_entry_names_unlocked(res["mount"], res["rel_path"], res["node"])
            results: list[Record] = []
            for name in sorted(names):
                child_virt = f"/{name}" if res["virt_path"] == "/" else f"{res['virt_path']}/{name}"
                child_abs = f"/{name}" if res["abs_path"] == "/" else f"{res['abs_path']}/{name}"
                child_mnt, child_rel = self.resolve_mount(child_abs)
                looked = self._mount_lookup(child_mnt, child_rel)
                if looked is None:
                    continue
                _, child_node = looked
                results.append(self._format_stat(child_node, virt_path=child_virt, mount=child_mnt))
            return results

    def _dir_entry_names_unlocked(self, mnt: Record, rel_path: str, node: Record) -> set[str]:
        if mnt["fstype"] != "overlay":
            return set((node["entries"] or {}).keys())
        upper = mnt["upper_volume"]
        upper_dir = self._lookup_in_volume(upper, rel_path)
        names: set[str] = set()
        whited_out: set[str] = set()
        opaque = False
        if upper_dir is not None and upper_dir["kind"] == "dir":
            for name in upper_dir["entries"] or {}:
                if name == OPAQUE_MARKER:
                    opaque = True
                elif name.startswith(WHITEOUT_PREFIX):
                    whited_out.add(name[len(WHITEOUT_PREFIX) :])
                else:
                    names.add(name)
        if not opaque:
            for lv in mnt["lower_volumes"]:
                ldir = self._lookup_in_volume(lv, rel_path)
                if ldir is not None and ldir["kind"] == "dir":
                    for name in ldir["entries"] or {}:
                        if name not in whited_out and not name.startswith(WHITEOUT_PREFIX):
                            names.add(name)
        return names

    def read_bytes(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        offset: int = 0,
        length: int | None = None,
        chroot: str | None = None,
    ) -> bytes:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            node = res["node"]
            if node["kind"] == "dir":
                raise VfsError("EISDIR", f"Is a directory: '{res['virt_path']}'.", path=res["virt_path"])
            if node["kind"] != "file":
                raise VfsError("EINVAL", f"Not a regular file: '{res['virt_path']}'.", path=res["virt_path"])
            self._check_access(node, identity, R_OK, path=res["virt_path"])
            raw = self._materialize_bytes(node)
            if offset < 0:
                raise VfsError("EINVAL", "Negative read offset.", path=res["virt_path"])
            if offset >= len(raw):
                return b""
            return raw[offset:] if length is None else raw[offset : offset + max(0, length)]

    def write_bytes(
        self,
        path: str,
        data: bytes,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        offset: int | None = None,
        truncate: bool = True,
        create: bool = True,
        exclusive: bool = False,
        mode: int | None = None,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            parent_res, name, target_abs = self._resolve_parent_unlocked(path, identity, chroot=chroot)
            target_mnt, target_rel = self.resolve_mount(target_abs)
            virt_path = self._virtualize(target_abs, chroot)
            self._require_writable(target_mnt, virt_path)

            existing = self._mount_lookup(target_mnt, target_rel)
            if existing is not None:
                _, ex_node = existing
                if ex_node["kind"] == "symlink":
                    # Follow symlink target for writes.
                    if exclusive:
                        raise VfsError("EEXIST", f"File exists: '{virt_path}'.", path=virt_path)
                    resolved = self._resolve_unlocked(
                        virt_path, identity, follow_symlinks=True, chroot=chroot
                    )
                    return self.write_bytes(
                        resolved["virt_path"],
                        data,
                        identity,
                        offset=offset,
                        truncate=truncate,
                        create=create,
                        exclusive=False,
                        mode=mode,
                        chroot=chroot,
                    )
                if exclusive:
                    raise VfsError("EEXIST", f"File already exists: '{virt_path}'.", path=virt_path)
                if ex_node["kind"] == "dir":
                    raise VfsError("EISDIR", f"Is a directory: '{virt_path}'.", path=virt_path)
                self._check_access(ex_node, identity, W_OK, path=virt_path)
                if target_mnt["fstype"] == "overlay":
                    ex_node = self._overlay_copy_up(target_mnt, target_rel, identity)
                old_raw = self._materialize_bytes(ex_node)
                if offset is not None:
                    if offset < 0:
                        raise VfsError("EINVAL", "Negative write offset.", path=virt_path)
                    buf = bytearray(b"" if truncate else old_raw)
                    if offset > len(buf):
                        buf.extend(b"\x00" * (offset - len(buf)))
                    buf[offset : offset + len(data)] = data
                    new_raw = bytes(buf)
                elif truncate:
                    new_raw = bytes(data)
                else:
                    new_raw = old_raw + bytes(data)
                delta = len(new_raw) - int(ex_node["size"])
                self._charge_inode(ex_node["volume"], 0, delta, path=virt_path)
                ex_node["blob_key"] = self.store.blobs.put(new_raw)
                ex_node["lazy_doc_id"] = None
                ex_node["size"] = len(new_raw)
                ts = self._now_ts()
                ex_node["mtime"] = ts
                ex_node["ctime"] = ts
                self._record_event(
                    "modify", virt_path, identity, mount_id=target_mnt["id"], extra={"size": len(new_raw)}
                )
                return self._format_stat(ex_node, virt_path=virt_path, mount=target_mnt)

            if not create:
                raise VfsError("ENOENT", f"No such file: '{virt_path}'.", path=virt_path)
            self._check_access(parent_res["node"], identity, W_OK | X_OK, path=parent_res["virt_path"])
            parent_mnt = parent_res["mount"]
            self._require_writable(parent_mnt, virt_path)
            vol, parent_dir = self._parent_writable_dir(parent_mnt, parent_res["rel_path"], identity)
            new_raw = (b"\x00" * offset + bytes(data)) if (offset and offset > 0) else bytes(data)
            self._charge_inode(vol, 1, len(new_raw), path=virt_path)
            # Clear whiteout if overlay had deleted this file earlier.
            if parent_mnt["fstype"] == "overlay":
                wh = f"{WHITEOUT_PREFIX}{name}"
                if wh in parent_dir["entries"]:
                    self._destroy_inode(vol, parent_dir["entries"].pop(wh))
            ino = self._next_ino()
            ts = self._now_ts()
            file_mode = (0o666 & ~identity.umask) if mode is None else (mode & 0o7777)
            node = self._make_inode_record(
                volume=vol,
                ino=ino,
                kind="file",
                mode=file_mode,
                uid=identity.uid,
                gid=identity.gid,
                ts=ts,
                size=len(new_raw),
                blob_key=self.store.blobs.put(new_raw),
            )
            self.store["vfs_inodes"].put(node)
            parent_dir["entries"][name] = ino
            parent_dir["mtime"] = ts
            parent_dir["ctime"] = ts
            self._record_event(
                "create", virt_path, identity, mount_id=parent_mnt["id"], extra={"size": len(new_raw)}
            )
            return self._format_stat(node, virt_path=virt_path, mount=parent_mnt)

    def truncate(
        self,
        path: str,
        size: int,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        if size < 0:
            raise VfsError("EINVAL", "Truncate size must be non-negative.", path=path)
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._require_writable(res["mount"], res["virt_path"])
            node = res["node"]
            if node["kind"] != "file":
                raise VfsError(
                    "EISDIR" if node["kind"] == "dir" else "EINVAL",
                    "Cannot truncate non-file.",
                    path=res["virt_path"],
                )
            self._check_access(node, identity, W_OK, path=res["virt_path"])
            if res["mount"]["fstype"] == "overlay":
                node = self._overlay_copy_up(res["mount"], res["rel_path"], identity)
            raw = self._materialize_bytes(node)
            new_raw = raw[:size] if size <= len(raw) else raw + (b"\x00" * (size - len(raw)))
            self._charge_inode(node["volume"], 0, len(new_raw) - int(node["size"]), path=res["virt_path"])
            node["blob_key"] = self.store.blobs.put(new_raw)
            node["lazy_doc_id"] = None
            node["size"] = len(new_raw)
            ts = self._now_ts()
            node["mtime"] = ts
            node["ctime"] = ts
            self._record_event(
                "modify", res["virt_path"], identity, mount_id=res["mount"]["id"], extra={"size": size}
            )
            return self._format_stat(node, virt_path=res["virt_path"], mount=res["mount"])

    def _ensure_dir_unlocked(
        self,
        abs_path: str,
        identity: PosixIdentity,
        *,
        mode: int | None = None,
        chroot: str | None = None,
    ) -> Record:
        virt = self._virtualize(abs_path, chroot)
        parts = [p for p in virt.split("/") if p]
        cur = ""
        last_stat: Record | None = None
        for part in parts:
            cur = f"{cur}/{part}"
            try:
                res = self._resolve_unlocked(cur, identity, follow_symlinks=True, chroot=chroot)
                if res["node"]["kind"] != "dir":
                    raise VfsError("ENOTDIR", f"Not a directory: '{cur}'.", path=cur)
                last_stat = self._format_stat(res["node"], virt_path=res["virt_path"], mount=res["mount"])
            except VfsError as exc:
                if exc.code != "ENOENT":
                    raise
                last_stat = self._mkdir_single_unlocked(cur, identity, mode=mode, chroot=chroot)
        if last_stat is None:
            res = self._resolve_unlocked("/", identity, follow_symlinks=True, chroot=chroot)
            return self._format_stat(res["node"], virt_path="/", mount=res["mount"])
        return last_stat

    def _mkdir_single_unlocked(
        self,
        path: str,
        identity: PosixIdentity,
        *,
        mode: int | None = None,
        chroot: str | None = None,
    ) -> Record:
        parent_res, name, target_abs = self._resolve_parent_unlocked(path, identity, chroot=chroot)
        virt_path = self._virtualize(target_abs, chroot)
        parent_mnt = parent_res["mount"]
        self._require_writable(parent_mnt, virt_path)
        self._check_access(parent_res["node"], identity, W_OK | X_OK, path=parent_res["virt_path"])
        target_mnt, target_rel = self.resolve_mount(target_abs)
        if self._mount_lookup(target_mnt, target_rel) is not None:
            raise VfsError("EEXIST", f"Already exists: '{virt_path}'.", path=virt_path)
        vol, parent_dir = self._parent_writable_dir(parent_mnt, parent_res["rel_path"], identity)
        had_wh = False
        if parent_mnt["fstype"] == "overlay":
            wh = f"{WHITEOUT_PREFIX}{name}"
            if wh in parent_dir["entries"]:
                self._destroy_inode(vol, parent_dir["entries"].pop(wh))
                had_wh = True
        self._charge_inode(vol, 1, 0, path=virt_path)
        ino = self._next_ino()
        ts = self._now_ts()
        dir_mode = (0o777 & ~identity.umask) if mode is None else (mode & 0o7777)
        node = self._make_inode_record(
            volume=vol,
            ino=ino,
            kind="dir",
            mode=dir_mode,
            uid=identity.uid,
            gid=identity.gid,
            ts=ts,
        )
        if had_wh:
            # Recreated dir over a whited-out lower dir must be opaque so lower children don't reappear.
            opq_ino = self._next_ino()
            opq = self._make_inode_record(
                volume=vol, ino=opq_ino, kind="file", mode=0o000, uid=0, gid=0, ts=ts
            )
            self.store["vfs_inodes"].put(opq)
            node["entries"][OPAQUE_MARKER] = opq_ino
        self.store["vfs_inodes"].put(node)
        parent_dir["entries"][name] = ino
        parent_dir["nlink"] = int(parent_dir["nlink"]) + 1
        parent_dir["mtime"] = ts
        parent_dir["ctime"] = ts
        self._record_event("mkdir", virt_path, identity, mount_id=parent_mnt["id"])
        return self._format_stat(node, virt_path=virt_path, mount=parent_mnt)

    def mkdir(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        mode: int | None = None,
        parents: bool = False,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            if parents:
                real, _ = self._apply_chroot(path, chroot)
                return self._ensure_dir_unlocked(real, identity, mode=mode, chroot=chroot)
            return self._mkdir_single_unlocked(path, identity, mode=mode, chroot=chroot)

    def _is_mountpoint(self, abs_path: str) -> bool:
        return any(m["target"] == abs_path for m in self.store["vfs_mounts"])

    def rmdir(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> None:
        with self.store.lock:
            parent_res, name, target_abs = self._resolve_parent_unlocked(path, identity, chroot=chroot)
            virt_path = self._virtualize(target_abs, chroot)
            if self._is_mountpoint(target_abs):
                raise VfsError("EBUSY", f"Directory '{virt_path}' is an active mountpoint.", path=virt_path)
            target_mnt, target_rel = self.resolve_mount(target_abs)
            self._require_writable(target_mnt, virt_path)
            self._check_access(parent_res["node"], identity, W_OK | X_OK, path=parent_res["virt_path"])
            looked = self._mount_lookup(target_mnt, target_rel)
            if looked is None:
                raise VfsError("ENOENT", f"No such directory: '{virt_path}'.", path=virt_path)
            _, node = looked
            if node["kind"] != "dir":
                raise VfsError("ENOTDIR", f"Not a directory: '{virt_path}'.", path=virt_path)
            self._check_sticky(parent_res["node"], node, identity, path=virt_path)
            if self._dir_entry_names_unlocked(target_mnt, target_rel, node):
                raise VfsError("ENOTEMPTY", f"Directory not empty: '{virt_path}'.", path=virt_path)
            self._remove_entry_unlocked(
                parent_res, target_mnt, target_rel, name, is_dir=True, identity=identity
            )
            self._record_event("rmdir", virt_path, identity, mount_id=target_mnt["id"])

    def unlink(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> None:
        with self.store.lock:
            parent_res, name, target_abs = self._resolve_parent_unlocked(path, identity, chroot=chroot)
            virt_path = self._virtualize(target_abs, chroot)
            target_mnt, target_rel = self.resolve_mount(target_abs)
            self._require_writable(target_mnt, virt_path)
            self._check_access(parent_res["node"], identity, W_OK | X_OK, path=parent_res["virt_path"])
            looked = self._mount_lookup(target_mnt, target_rel)
            if looked is None:
                raise VfsError("ENOENT", f"No such file: '{virt_path}'.", path=virt_path)
            _, node = looked
            if node["kind"] == "dir":
                raise VfsError("EISDIR", f"Is a directory: '{virt_path}'.", path=virt_path)
            self._check_sticky(parent_res["node"], node, identity, path=virt_path)
            self._remove_entry_unlocked(
                parent_res, target_mnt, target_rel, name, is_dir=False, identity=identity
            )
            self._record_event("delete", virt_path, identity, mount_id=target_mnt["id"])

    def _remove_entry_unlocked(
        self,
        parent_res: dict[str, Any],
        target_mnt: Record,
        target_rel: str,
        name: str,
        *,
        is_dir: bool,
        identity: PosixIdentity,
    ) -> None:
        ts = self._now_ts()
        if target_mnt["fstype"] == "overlay":
            upper = target_mnt["upper_volume"]
            parent_dir = self._overlay_ensure_upper_dir(target_mnt, parent_res["rel_path"], identity)
            if name in parent_dir["entries"]:
                child_ino = parent_dir["entries"].pop(name)
                if is_dir:
                    child_node = self._inode(upper, child_ino)
                    for sub_ino in list((child_node["entries"] or {}).values()):
                        self._destroy_inode(upper, sub_ino)
                    parent_dir["nlink"] = max(2, int(parent_dir["nlink"]) - 1)
                self._destroy_inode(upper, child_ino)
            # If any lower layer has this entry, plant a whiteout in upper.
            exists_lower = any(
                self._lookup_in_volume(lv, target_rel) is not None for lv in target_mnt["lower_volumes"]
            )
            if exists_lower:
                wh_ino = self._next_ino()
                wh = self._make_inode_record(
                    volume=upper, ino=wh_ino, kind="file", mode=0o000, uid=0, gid=0, ts=ts
                )
                self.store["vfs_inodes"].put(wh)
                parent_dir["entries"][f"{WHITEOUT_PREFIX}{name}"] = wh_ino
            parent_dir["mtime"] = ts
            parent_dir["ctime"] = ts
            return

        vol, parent_dir = self._parent_writable_dir(target_mnt, parent_res["rel_path"], identity)
        child_ino = parent_dir["entries"].pop(name, None)
        if child_ino is not None:
            if is_dir:
                parent_dir["nlink"] = max(2, int(parent_dir["nlink"]) - 1)
            self._destroy_inode(vol, child_ino)
        parent_dir["mtime"] = ts
        parent_dir["ctime"] = ts

    def rm_tree(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> None:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=False, chroot=chroot)
            if res["virt_path"] == "/":
                raise VfsError("EBUSY", "Cannot recursively remove '/'.", path="/")
            if self._is_mountpoint(res["abs_path"]):
                raise VfsError(
                    "EBUSY", f"Cannot remove active mountpoint '{res['virt_path']}'.", path=res["virt_path"]
                )
            if res["node"]["kind"] == "dir":
                for child in self.readdir(res["virt_path"], identity, chroot=chroot):
                    self.rm_tree(child["path"], identity, chroot=chroot)
                self.rmdir(res["virt_path"], identity, chroot=chroot)
            else:
                self.unlink(res["virt_path"], identity, chroot=chroot)

    def symlink(
        self,
        target: str,
        link_path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        if not target or "\x00" in target:
            raise VfsError("EINVAL", "Invalid symlink target.", path=link_path)
        with self.store.lock:
            parent_res, name, target_abs = self._resolve_parent_unlocked(link_path, identity, chroot=chroot)
            virt_path = self._virtualize(target_abs, chroot)
            parent_mnt = parent_res["mount"]
            self._require_writable(parent_mnt, virt_path)
            self._check_access(parent_res["node"], identity, W_OK | X_OK, path=parent_res["virt_path"])
            if self._mount_lookup(*self.resolve_mount(target_abs)) is not None:
                raise VfsError("EEXIST", f"Already exists: '{virt_path}'.", path=virt_path)
            vol, parent_dir = self._parent_writable_dir(parent_mnt, parent_res["rel_path"], identity)
            if parent_mnt["fstype"] == "overlay":
                wh = f"{WHITEOUT_PREFIX}{name}"
                if wh in parent_dir["entries"]:
                    self._destroy_inode(vol, parent_dir["entries"].pop(wh))
            self._charge_inode(vol, 1, len(target.encode()), path=virt_path)
            ino = self._next_ino()
            ts = self._now_ts()
            node = self._make_inode_record(
                volume=vol,
                ino=ino,
                kind="symlink",
                mode=0o777,
                uid=identity.uid,
                gid=identity.gid,
                ts=ts,
                size=len(target.encode()),
                target=target,
            )
            self.store["vfs_inodes"].put(node)
            parent_dir["entries"][name] = ino
            parent_dir["mtime"] = ts
            parent_dir["ctime"] = ts
            self._record_event(
                "symlink", virt_path, identity, mount_id=parent_mnt["id"], extra={"target": target}
            )
            return self._format_stat(node, virt_path=virt_path, mount=parent_mnt)

    def readlink(
        self,
        path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> str:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=False, chroot=chroot)
            if res["node"]["kind"] != "symlink":
                raise VfsError("EINVAL", f"Not a symbolic link: '{res['virt_path']}'.", path=res["virt_path"])
            return str(res["node"]["target"] or "")

    def link(
        self,
        src_path: str,
        dst_path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        """Create a POSIX hard link pointing to the same inode within the same mount/volume."""
        with self.store.lock:
            src_res = self._resolve_unlocked(src_path, identity, follow_symlinks=False, chroot=chroot)
            if src_res["node"]["kind"] == "dir":
                raise VfsError(
                    "EPERM", "Hard links to directories are not permitted.", path=src_res["virt_path"]
                )
            parent_res, name, dst_abs = self._resolve_parent_unlocked(dst_path, identity, chroot=chroot)
            dst_virt = self._virtualize(dst_abs, chroot)
            dst_mnt = parent_res["mount"]
            self._require_writable(dst_mnt, dst_virt)
            self._check_access(parent_res["node"], identity, W_OK | X_OK, path=parent_res["virt_path"])
            if dst_mnt["id"] != src_res["mount"]["id"]:
                raise VfsError("EXDEV", "Invalid cross-device hard link.", path=dst_virt)
            if self._mount_lookup(*self.resolve_mount(dst_abs)) is not None:
                raise VfsError("EEXIST", f"Destination already exists: '{dst_virt}'.", path=dst_virt)
            src_node = src_res["node"]
            if dst_mnt["fstype"] == "overlay":
                src_node = self._overlay_copy_up(dst_mnt, src_res["rel_path"], identity)
            vol, parent_dir = self._parent_writable_dir(dst_mnt, parent_res["rel_path"], identity)
            if dst_mnt["fstype"] == "overlay":
                wh = f"{WHITEOUT_PREFIX}{name}"
                if wh in parent_dir["entries"]:
                    self._destroy_inode(vol, parent_dir["entries"].pop(wh))
            parent_dir["entries"][name] = int(src_node["ino"])
            src_node["nlink"] = int(src_node["nlink"]) + 1
            ts = self._now_ts()
            src_node["ctime"] = ts
            parent_dir["mtime"] = ts
            parent_dir["ctime"] = ts
            self._record_event(
                "link", dst_virt, identity, mount_id=dst_mnt["id"], extra={"source": src_res["virt_path"]}
            )
            return self._format_stat(src_node, virt_path=dst_virt, mount=dst_mnt)

    def rename(
        self,
        src_path: str,
        dst_path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        replace: bool = True,
        allow_cross_mount: bool = False,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            src_parent, src_name, src_abs = self._resolve_parent_unlocked(src_path, identity, chroot=chroot)
            src_virt = self._virtualize(src_abs, chroot)
            if self._is_mountpoint(src_abs):
                raise VfsError("EBUSY", f"Cannot rename active mountpoint '{src_virt}'.", path=src_virt)
            src_mnt, src_rel = self.resolve_mount(src_abs)
            looked = self._mount_lookup(src_mnt, src_rel)
            if looked is None:
                raise VfsError("ENOENT", f"No such file or directory: '{src_virt}'.", path=src_virt)
            _, src_node = looked

            dst_parent, dst_name, dst_abs = self._resolve_parent_unlocked(dst_path, identity, chroot=chroot)
            dst_virt = self._virtualize(dst_abs, chroot)
            dst_mnt, dst_rel = self.resolve_mount(dst_abs)
            self._require_writable(src_mnt, src_virt)
            self._require_writable(dst_mnt, dst_virt)
            self._check_access(src_parent["node"], identity, W_OK | X_OK, path=src_parent["virt_path"])
            self._check_access(dst_parent["node"], identity, W_OK | X_OK, path=dst_parent["virt_path"])
            self._check_sticky(src_parent["node"], src_node, identity, path=src_virt)

            if src_abs == dst_abs:
                return self._format_stat(src_node, virt_path=dst_virt, mount=dst_mnt)
            if dst_abs.startswith(src_abs + "/"):
                raise VfsError("EINVAL", "Cannot move a directory into itself.", path=dst_virt)

            dst_existing = self._mount_lookup(dst_mnt, dst_rel)
            if dst_existing is not None:
                if not replace:
                    raise VfsError("EEXIST", f"Destination already exists: '{dst_virt}'.", path=dst_virt)
                _, dst_node = dst_existing
                self._check_sticky(dst_parent["node"], dst_node, identity, path=dst_virt)
                if src_node["kind"] == "dir" and dst_node["kind"] != "dir":
                    raise VfsError("ENOTDIR", "Cannot replace file with directory.", path=dst_virt)
                if src_node["kind"] != "dir" and dst_node["kind"] == "dir":
                    raise VfsError("EISDIR", "Cannot replace directory with non-directory.", path=dst_virt)
                if dst_node["kind"] == "dir" and self._dir_entry_names_unlocked(dst_mnt, dst_rel, dst_node):
                    raise VfsError("ENOTEMPTY", "Destination directory is not empty.", path=dst_virt)

            same_mount = src_mnt["id"] == dst_mnt["id"] and src_mnt["fstype"] != "overlay"
            if not same_mount:
                if src_mnt["id"] != dst_mnt["id"] and not allow_cross_mount:
                    raise VfsError("EXDEV", "Invalid cross-device rename.", path=dst_virt)
                # Copy + remove (handles overlay & cross-mount move).
                result = self.copy(
                    src_virt, dst_virt, identity, recursive=True, overwrite=replace, chroot=chroot
                )
                self.rm_tree(src_virt, identity, chroot=chroot)
                self._record_event(
                    "rename", dst_virt, identity, mount_id=dst_mnt["id"], extra={"from": src_virt}
                )
                return result

            vol, src_pdir = self._parent_writable_dir(src_mnt, src_parent["rel_path"], identity)
            _, dst_pdir = self._parent_writable_dir(dst_mnt, dst_parent["rel_path"], identity)
            ts = self._now_ts()
            if dst_existing is not None:
                old_ino = dst_pdir["entries"].pop(dst_name)
                if src_node["kind"] == "dir":
                    dst_pdir["nlink"] = max(2, int(dst_pdir["nlink"]) - 1)
                self._destroy_inode(vol, old_ino)
            moved_ino = src_pdir["entries"].pop(src_name)
            dst_pdir["entries"][dst_name] = moved_ino
            if src_node["kind"] == "dir" and src_pdir["id"] != dst_pdir["id"]:
                src_pdir["nlink"] = max(2, int(src_pdir["nlink"]) - 1)
                dst_pdir["nlink"] = int(dst_pdir["nlink"]) + 1
            src_node["ctime"] = ts
            src_pdir["mtime"] = ts
            dst_pdir["mtime"] = ts
            self._record_event("rename", dst_virt, identity, mount_id=dst_mnt["id"], extra={"from": src_virt})
            return self._format_stat(src_node, virt_path=dst_virt, mount=dst_mnt)

    def copy(
        self,
        src_path: str,
        dst_path: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        recursive: bool = False,
        overwrite: bool = True,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            src_res = self._resolve_unlocked(src_path, identity, follow_symlinks=False, chroot=chroot)
            src_node = src_res["node"]
            dst_real, dst_virt = self._apply_chroot(dst_path, chroot)
            if dst_real == src_res["abs_path"] or dst_real.startswith(src_res["abs_path"] + "/"):
                raise VfsError("EINVAL", "Cannot copy a path onto or inside itself.", path=dst_virt)

            # Check existing destination.
            dst_exists = False
            try:
                dst_res = self._resolve_unlocked(dst_virt, identity, follow_symlinks=False, chroot=chroot)
                dst_exists = True
                if not overwrite:
                    raise VfsError("EEXIST", f"Destination exists: '{dst_virt}'.", path=dst_virt)
                if dst_res["node"]["kind"] == "dir" and src_node["kind"] != "dir":
                    self.rm_tree(dst_virt, identity, chroot=chroot)
                    dst_exists = False
            except VfsError as exc:
                if exc.code != "ENOENT":
                    raise

            if src_node["kind"] == "symlink":
                if dst_exists:
                    self.unlink(dst_virt, identity, chroot=chroot)
                return self.symlink(str(src_node["target"]), dst_virt, identity, chroot=chroot)

            if src_node["kind"] == "file":
                raw = self.read_bytes(src_res["virt_path"], identity, chroot=chroot)
                res = self.write_bytes(
                    dst_virt,
                    raw,
                    identity,
                    truncate=True,
                    create=True,
                    mode=int(src_node["mode"]),
                    chroot=chroot,
                )
                if src_node.get("xattrs"):
                    for k, v in src_node["xattrs"].items():
                        self.setxattr(dst_virt, k, v, identity, chroot=chroot)
                return res

            if src_node["kind"] == "dir":
                if not recursive:
                    raise VfsError(
                        "EISDIR",
                        f"Source '{src_res['virt_path']}' is a directory; pass recursive=True.",
                        path=src_res["virt_path"],
                    )
                if not dst_exists:
                    created = self.mkdir(dst_virt, identity, mode=int(src_node["mode"]), chroot=chroot)
                else:
                    created = self.stat(dst_virt, identity, chroot=chroot)
                for child in self.readdir(src_res["virt_path"], identity, chroot=chroot):
                    child_dst = f"/{child['name']}" if dst_virt == "/" else f"{dst_virt}/{child['name']}"
                    self.copy(
                        child["path"], child_dst, identity, recursive=True, overwrite=overwrite, chroot=chroot
                    )
                return created
            raise VfsError("EINVAL", "Unsupported node kind.", path=src_res["virt_path"])

    def chmod(
        self,
        path: str,
        mode: int,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._require_writable(res["mount"], res["virt_path"])
            node = res["node"]
            if not identity.is_root and identity.uid != int(node["uid"]):
                raise VfsError("EPERM", "Only owner or root may chmod.", path=res["virt_path"])
            if res["mount"]["fstype"] == "overlay":
                node = self._overlay_copy_up(res["mount"], res["rel_path"], identity)
            node["mode"] = int(mode) & 0o7777
            node["ctime"] = self._now_ts()
            self._record_event(
                "chmod",
                res["virt_path"],
                identity,
                mount_id=res["mount"]["id"],
                extra={"mode": oct(node["mode"])},
            )
            return self._format_stat(node, virt_path=res["virt_path"], mount=res["mount"])

    def chown(
        self,
        path: str,
        uid: int | None,
        gid: int | None,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._require_writable(res["mount"], res["virt_path"])
            node = res["node"]
            if not identity.is_root:
                if uid is not None and uid != int(node["uid"]):
                    raise VfsError("EPERM", "Only root may change file owner.", path=res["virt_path"])
                if gid is not None and (identity.uid != int(node["uid"]) or gid not in identity.groups):
                    raise VfsError("EPERM", "Not permitted to change group.", path=res["virt_path"])
            if res["mount"]["fstype"] == "overlay":
                node = self._overlay_copy_up(res["mount"], res["rel_path"], identity)
            if uid is not None:
                node["uid"] = int(uid)
            if gid is not None:
                node["gid"] = int(gid)
            node["ctime"] = self._now_ts()
            self._record_event(
                "chown",
                res["virt_path"],
                identity,
                mount_id=res["mount"]["id"],
                extra={"uid": node["uid"], "gid": node["gid"]},
            )
            return self._format_stat(node, virt_path=res["virt_path"], mount=res["mount"])

    def utimes(
        self,
        path: str,
        atime: int | None,
        mtime: int | None,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> Record:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._require_writable(res["mount"], res["virt_path"])
            node = res["node"]
            if not identity.is_root and identity.uid != int(node["uid"]):
                self._check_access(node, identity, W_OK, path=res["virt_path"])
            if res["mount"]["fstype"] == "overlay":
                node = self._overlay_copy_up(res["mount"], res["rel_path"], identity)
            if atime is not None:
                node["atime"] = int(atime)
            if mtime is not None:
                node["mtime"] = int(mtime)
            node["ctime"] = self._now_ts()
            return self._format_stat(node, virt_path=res["virt_path"], mount=res["mount"])

    # -- xattrs --------------------------------------------------------------------

    def listxattr(
        self, path: str, identity: PosixIdentity = ROOT_IDENTITY, *, chroot: str | None = None
    ) -> dict[str, str]:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._check_access(res["node"], identity, R_OK, path=res["virt_path"])
            return dict(res["node"].get("xattrs", {}))

    def getxattr(
        self, path: str, name: str, identity: PosixIdentity = ROOT_IDENTITY, *, chroot: str | None = None
    ) -> str:
        attrs = self.listxattr(path, identity, chroot=chroot)
        if name not in attrs:
            raise VfsError("ENODATA", f"Extended attribute '{name}' not set.", path=path)
        return attrs[name]

    def setxattr(
        self,
        path: str,
        name: str,
        value: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> dict[str, str]:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._require_writable(res["mount"], res["virt_path"])
            node = res["node"]
            if not identity.is_root and identity.uid != int(node["uid"]):
                self._check_access(node, identity, W_OK, path=res["virt_path"])
            if res["mount"]["fstype"] == "overlay":
                node = self._overlay_copy_up(res["mount"], res["rel_path"], identity)
            node.setdefault("xattrs", {})[name] = value
            node["ctime"] = self._now_ts()
            return dict(node["xattrs"])

    def removexattr(
        self,
        path: str,
        name: str,
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        chroot: str | None = None,
    ) -> None:
        with self.store.lock:
            res = self._resolve_unlocked(path, identity, follow_symlinks=True, chroot=chroot)
            self._require_writable(res["mount"], res["virt_path"])
            node = res["node"]
            if not identity.is_root and identity.uid != int(node["uid"]):
                self._check_access(node, identity, W_OK, path=res["virt_path"])
            if res["mount"]["fstype"] == "overlay":
                node = self._overlay_copy_up(res["mount"], res["rel_path"], identity)
            if name not in node.get("xattrs", {}):
                raise VfsError("ENODATA", f"Extended attribute '{name}' not set.", path=res["virt_path"])
            del node["xattrs"][name]
            node["ctime"] = self._now_ts()

    # -- tree & search -------------------------------------------------------------

    def search(
        self,
        root_path: str = "/",
        identity: PosixIdentity = ROOT_IDENTITY,
        *,
        pattern: str = "*",
        kind: str | None = None,
        mount_id: str | None = None,
        max_results: int = 200,
        chroot: str | None = None,
    ) -> list[Record]:
        results: list[Record] = []

        def walk(cur: str) -> None:
            if len(results) >= max_results:
                return
            try:
                entries = self.readdir(cur, identity, chroot=chroot)
            except VfsError:
                return
            for entry in entries:
                if len(results) >= max_results:
                    return
                matches_name = fnmatch.fnmatch(entry["name"].lower(), pattern.lower())
                matches_kind = kind is None or entry["kind"] == kind
                matches_mount = mount_id is None or entry["mount_id"] == mount_id
                if matches_name and matches_kind and matches_mount:
                    results.append(entry)
                if entry["kind"] == "dir":
                    walk(entry["path"])

        with self.store.lock:
            walk(normpath(root_path))
        return results

    # -- deterministic seeding from shared world -----------------------------------

    def seed_default_world(self) -> None:
        """Seed a standard POSIX root, home directories, world mount, ro archive, overlay, and tmpfs."""
        world = self.ctx.world
        anchor = world.anchor
        anchor_ts = int(anchor.timestamp())

        with self.store.lock:
            self.create_volume("root", fstype="memfs", timestamp=anchor)
            self.mount("/", source="root", fstype="memfs", mount_id="mnt-root")

            for d in ("/home", "/etc", "/var", "/var/log", "/mnt", "/srv", "/srv/shared", "/tmp"):
                self._ensure_dir_unlocked(d, ROOT_IDENTITY, mode=0o755)

            # /tmp as quota-limited sticky tmpfs (10 MiB, 500 inodes).
            self.mount(
                "/tmp",
                source="tmpfs",
                fstype="tmpfs",
                quota_bytes=10 * 1024 * 1024,
                quota_inodes=500,
                noexec=True,
                nosuid=True,
                mount_id="mnt-tmp",
            )

            # /mnt/world backed by worldfs volume populated lazily from world.spaces & world.documents.
            self.create_volume("world", fstype="worldfs", timestamp=anchor)
            self.mount(
                "/mnt/world", source="world", fstype="worldfs", create_target=True, mount_id="mnt-world"
            )

            world_vol = self._vol("world")
            spaces_by_id = {sp.id: sp for sp in world.spaces}
            for sp in world.spaces:
                if sp.kind != "team":
                    continue
                self._seed_dir_in_volume("world", f"/{sp.slug}", 0o755, 0, 100, anchor_ts)

            for doc in world.documents:
                sp = spaces_by_id.get(doc.space_id)
                if sp is None or sp.kind != "team" or doc.trashed:
                    continue
                owner_ident = self._by_key.get(doc.owner_id, ROOT_IDENTITY)
                rel_folder = f"/{sp.slug}/{doc.folder}" if doc.folder else f"/{sp.slug}"
                parent = self._seed_dir_in_volume(
                    "world", rel_folder, 0o755, owner_ident.uid, owner_ident.gid, int(doc.created.timestamp())
                )
                if doc.name in parent["entries"]:
                    continue
                ino = self._next_ino()
                mode = 0o600 if doc.restricted else 0o644
                node = self._make_inode_record(
                    volume="world",
                    ino=ino,
                    kind="file",
                    mode=mode,
                    uid=owner_ident.uid,
                    gid=owner_ident.gid,
                    ts=int(doc.modified.timestamp()),
                    size=0,
                    lazy_doc_id=doc.id,
                )
                node["xattrs"]["user.world.doc_id"] = doc.id
                node["xattrs"]["user.world.space"] = sp.slug
                self.store["vfs_inodes"].put(node)
                parent["entries"][doc.name] = ino
                world_vol["used_inodes"] = int(world_vol["used_inodes"]) + 1

            # /mnt/archive: read-only bind mount of /mnt/world.
            self.mount(
                "/mnt/archive",
                source="/mnt/world",
                fstype="bind",
                readonly=True,
                create_target=True,
                mount_id="mnt-archive",
            )

            # /mnt/workspace: copy-on-write overlay mount over volume "world".
            self.mount(
                "/mnt/workspace",
                fstype="overlay",
                upper_volume="workspace-upper",
                lower_volumes=["world"],
                create_target=True,
                mount_id="mnt-workspace",
            )

            # Per-employee /home/<username> directories with welcome note & personal docs symlink/files.
            for person in world.active_employees:
                ident = self._by_key[person.id]
                home = f"/home/{person.username}"
                self.mkdir(home, ROOT_IDENTITY, mode=0o750)
                self.chown(home, ident.uid, ident.gid, ROOT_IDENTITY)
                readme = f"Home directory for {person.display_name} ({person.job_title})\nOffice: {person.office_id}\n"
                self.write_bytes(f"{home}/README.txt", readme.encode(), ident, mode=0o640)

            # Convenience symlink /srv/shared/docs -> /mnt/world
            self.symlink("/mnt/world", "/srv/shared/docs", ROOT_IDENTITY)

            # Populate /etc/passwd, /etc/group, /etc/fstab, /etc/hostname.
            passwd_lines = ["root:x:0:0:root:/root:/bin/sh"]
            for person in world.employees:
                ident = self._by_key[person.id]
                shell = "/bin/sh" if person.active else "/usr/sbin/nologin"
                passwd_lines.append(
                    f"{ident.username}:x:{ident.uid}:{ident.gid}:{person.display_name}:/home/{ident.username}:{shell}"
                )
            group_lines = [
                f"{name}:x:{gid}:{','.join(members)}"
                for gid, (name, members) in sorted(self._gid_info.items())
            ]
            self.write_bytes(
                "/etc/passwd", ("\n".join(passwd_lines) + "\n").encode(), ROOT_IDENTITY, mode=0o644
            )
            self.write_bytes(
                "/etc/group", ("\n".join(group_lines) + "\n").encode(), ROOT_IDENTITY, mode=0o644
            )
            self.write_bytes("/etc/hostname", f"{world.org.slug}-fs\n".encode(), ROOT_IDENTITY, mode=0o644)
            self.write_bytes("/etc/fstab", self.mtab_text().encode(), ROOT_IDENTITY, mode=0o644)

            # Clear seed-time audit events so runtime event streams start clean.
            self.store["vfs_events"].clear()
            self.store.meta["vfs_next_event"] = 1

    def _seed_dir_in_volume(
        self,
        volume: str,
        rel_path: str,
        mode: int,
        uid: int,
        gid: int,
        ts: int,
    ) -> Record:
        vol = self._vol(volume)
        node = self._inode(volume, 1)
        for part in [p for p in normpath(rel_path).split("/") if p]:
            entries = node["entries"]
            assert entries is not None
            child_ino = entries.get(part)
            if child_ino is not None:
                node = self._inode(volume, child_ino)
                continue
            ino = self._next_ino()
            child = self._make_inode_record(
                volume=volume, ino=ino, kind="dir", mode=mode, uid=uid, gid=gid, ts=ts
            )
            self.store["vfs_inodes"].put(child)
            entries[part] = ino
            node["nlink"] = int(node["nlink"]) + 1
            vol["used_inodes"] = int(vol["used_inodes"]) + 1
            node = child
        return node
