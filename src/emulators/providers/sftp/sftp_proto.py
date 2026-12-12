"""SFTP v3 (draft-ietf-secsh-filexfer-02) binary packet codec and server subsystem."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from emulators.core.store import Record
from emulators.providers._vfs import VfsError, normpath

from .fs import UserVfs, emit_sftp_event
from .keys import SshBuffer, ssh_pack_string, ssh_pack_uint32, ssh_pack_uint64

if TYPE_CHECKING:
    from emulators.core.provider import ProviderContext

# SFTP v3 packet types
SSH_FXP_INIT = 1
SSH_FXP_VERSION = 2
SSH_FXP_OPEN = 3
SSH_FXP_CLOSE = 4
SSH_FXP_READ = 5
SSH_FXP_WRITE = 6
SSH_FXP_LSTAT = 7
SSH_FXP_FSTAT = 8
SSH_FXP_SETSTAT = 9
SSH_FXP_FSETSTAT = 10
SSH_FXP_OPENDIR = 11
SSH_FXP_READDIR = 12
SSH_FXP_REMOVE = 13
SSH_FXP_MKDIR = 14
SSH_FXP_RMDIR = 15
SSH_FXP_REALPATH = 16
SSH_FXP_STAT = 17
SSH_FXP_RENAME = 18
SSH_FXP_READLINK = 19
SSH_FXP_SYMLINK = 20
SSH_FXP_STATUS = 101
SSH_FXP_HANDLE = 102
SSH_FXP_DATA = 103
SSH_FXP_NAME = 104
SSH_FXP_ATTRS = 105
SSH_FXP_EXTENDED = 200
SSH_FXP_EXTENDED_REPLY = 201

# SFTP v3 status codes
SSH_FX_OK = 0
SSH_FX_EOF = 1
SSH_FX_NO_SUCH_FILE = 2
SSH_FX_PERMISSION_DENIED = 3
SSH_FX_FAILURE = 4
SSH_FX_BAD_MESSAGE = 5
SSH_FX_NO_CONNECTION = 6
SSH_FX_CONNECTION_LOST = 7
SSH_FX_OP_UNSUPPORTED = 8

# Open pflags
SSH_FXF_READ = 0x00000001
SSH_FXF_WRITE = 0x00000002
SSH_FXF_APPEND = 0x00000004
SSH_FXF_CREAT = 0x00000008
SSH_FXF_TRUNC = 0x00000010
SSH_FXF_EXCL = 0x00000020

# File attribute flags
SSH_FILEXFER_ATTR_SIZE = 0x00000001
SSH_FILEXFER_ATTR_UIDGID = 0x00000002
SSH_FILEXFER_ATTR_PERMISSIONS = 0x00000004
SSH_FILEXFER_ATTR_ACMODTIME = 0x00000008
SSH_FILEXFER_ATTR_EXTENDED = 0x80000000

# statvfs@openssh.com flags
SSH_FXE_STATVFS_ST_RDONLY = 0x1
SSH_FXE_STATVFS_ST_NOSUID = 0x2

SFTP_EXTENSIONS: tuple[tuple[str, str], ...] = (
    ("posix-rename@openssh.com", "1"),
    ("statvfs@openssh.com", "2"),
)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(slots=True)
class SftpAttrs:
    """SFTP v3 ATTRS structure."""

    size: int | None = None
    uid: int | None = None
    gid: int | None = None
    permissions: int | None = None
    atime: int | None = None
    mtime: int | None = None
    extended: dict[str, bytes] = field(default_factory=dict)

    def encode(self) -> bytes:
        flags = 0
        parts: list[bytes] = []
        if self.size is not None:
            flags |= SSH_FILEXFER_ATTR_SIZE
            parts.append(ssh_pack_uint64(self.size))
        if self.uid is not None or self.gid is not None:
            flags |= SSH_FILEXFER_ATTR_UIDGID
            parts.append(ssh_pack_uint32(self.uid or 0))
            parts.append(ssh_pack_uint32(self.gid or 0))
        if self.permissions is not None:
            flags |= SSH_FILEXFER_ATTR_PERMISSIONS
            parts.append(ssh_pack_uint32(self.permissions))
        if self.atime is not None or self.mtime is not None:
            flags |= SSH_FILEXFER_ATTR_ACMODTIME
            parts.append(ssh_pack_uint32(self.atime or 0))
            parts.append(ssh_pack_uint32(self.mtime or 0))
        if self.extended:
            flags |= SSH_FILEXFER_ATTR_EXTENDED
            parts.append(ssh_pack_uint32(len(self.extended)))
            for k, v in self.extended.items():
                parts.append(ssh_pack_string(k))
                parts.append(ssh_pack_string(v))
        return ssh_pack_uint32(flags) + b"".join(parts)

    @classmethod
    def decode(cls, buf: SshBuffer) -> SftpAttrs:
        flags = buf.read_uint32()
        attrs = cls()
        if flags & SSH_FILEXFER_ATTR_SIZE:
            attrs.size = buf.read_uint64()
        if flags & SSH_FILEXFER_ATTR_UIDGID:
            attrs.uid = buf.read_uint32()
            attrs.gid = buf.read_uint32()
        if flags & SSH_FILEXFER_ATTR_PERMISSIONS:
            attrs.permissions = buf.read_uint32()
        if flags & SSH_FILEXFER_ATTR_ACMODTIME:
            attrs.atime = buf.read_uint32()
            attrs.mtime = buf.read_uint32()
        if flags & SSH_FILEXFER_ATTR_EXTENDED:
            count = buf.read_uint32()
            for _ in range(count):
                k = buf.read_utf8()
                v = buf.read_string()
                attrs.extended[k] = v
        return attrs

    @classmethod
    def from_stat(cls, info: Record) -> SftpAttrs:
        return cls(
            size=int(info["size"]),
            uid=int(info["uid"]),
            gid=int(info["gid"]),
            permissions=int(info["st_mode"]),
            atime=int(info["atime"]),
            mtime=int(info["mtime"]),
        )


def format_longname(info: Record) -> str:
    """Format an authentic POSIX ``ls -l`` longname for ``SSH_FXP_NAME``."""
    mode_str = str(info.get("mode_str", "-rw-r--r--"))
    nlink = int(info.get("nlink", 1))
    owner = str(info.get("owner", info.get("uid", 0)))
    group = str(info.get("group", info.get("gid", 0)))
    size = int(info.get("size", 0))
    mtime = int(info.get("mtime", 0))
    dt = datetime.fromtimestamp(mtime, tz=UTC)
    mon = _MONTHS[dt.month - 1]
    date_str = f"{mon} {dt.day:2d} {dt.hour:02d}:{dt.minute:02d}"
    name = str(info.get("name", ""))
    return f"{mode_str} {nlink:>4d} {owner:<8s} {group:<8s} {size:>8d} {date_str} {name}"


def frame_sftp_packet(pkt_type: int, payload: bytes) -> bytes:
    body = bytes([pkt_type]) + payload
    return struct.pack("!I", len(body)) + body


def pack_status(req_id: int, code: int, message: str = "", lang: str = "en") -> bytes:
    payload = (
        ssh_pack_uint32(req_id) + ssh_pack_uint32(code) + ssh_pack_string(message) + ssh_pack_string(lang)
    )
    return frame_sftp_packet(SSH_FXP_STATUS, payload)


@dataclass(slots=True)
class _FileHandle:
    handle_id: bytes
    path: str
    pflags: int
    read_bytes: int = 0
    written_bytes: int = 0
    modified: bool = False


@dataclass(slots=True)
class _DirHandle:
    handle_id: bytes
    path: str
    entries: list[Record]
    offset: int = 0


class SftpSubsystem:
    """Stateful SFTP v3 server subsystem attached to one authenticated SSH channel."""

    def __init__(self, ctx: ProviderContext, user: Record, *, remote_ip: str = "127.0.0.1") -> None:
        self.ctx = ctx
        self.user = user
        self.username = str(user["username"])
        self.remote_ip = remote_ip
        self.vfs = UserVfs(ctx, user)
        self._rx_buf = bytearray()
        self._handles: dict[bytes, _FileHandle | _DirHandle] = {}
        self._next_handle = 1
        self.initialized = False

    def _alloc_handle(self) -> bytes:
        hid = f"h{self._next_handle}".encode("ascii")
        self._next_handle += 1
        return hid

    async def feed(self, chunk: bytes) -> list[bytes]:
        """Accept raw bytes from an SSH channel and return framed SFTP response packets."""
        self._rx_buf.extend(chunk)
        responses: list[bytes] = []
        while len(self._rx_buf) >= 4:
            pkt_len = struct.unpack("!I", self._rx_buf[:4])[0]
            if pkt_len < 1 or pkt_len > 4 * 1024 * 1024:
                self._rx_buf.clear()
                responses.append(pack_status(0, SSH_FX_BAD_MESSAGE, "Invalid SFTP packet length."))
                break
            if len(self._rx_buf) < 4 + pkt_len:
                break
            body = bytes(self._rx_buf[4 : 4 + pkt_len])
            del self._rx_buf[: 4 + pkt_len]
            reply = await self.handle_packet(body)
            if reply is not None:
                responses.append(reply)
        return responses

    async def handle_packet(self, body: bytes) -> bytes | None:
        buf = SshBuffer(body)
        pkt_type = buf.read_byte()

        if pkt_type == SSH_FXP_INIT:
            _client_version = buf.read_uint32()
            self.initialized = True
            parts = [ssh_pack_uint32(3)]
            for ext_name, ext_val in SFTP_EXTENSIONS:
                parts.append(ssh_pack_string(ext_name))
                parts.append(ssh_pack_string(ext_val))
            return frame_sftp_packet(SSH_FXP_VERSION, b"".join(parts))

        if buf.remaining() < 4:
            return pack_status(0, SSH_FX_BAD_MESSAGE, "Missing request id.")
        req_id = buf.read_uint32()

        try:
            return await self._dispatch(pkt_type, req_id, buf)
        except VfsError as exc:
            return pack_status(req_id, exc.sftp_status, exc.message)
        except ValueError as exc:
            return pack_status(req_id, SSH_FX_BAD_MESSAGE, str(exc))
        except Exception as exc:
            return pack_status(req_id, SSH_FX_FAILURE, str(exc))

    async def _dispatch(self, pkt_type: int, req_id: int, buf: SshBuffer) -> bytes:
        if pkt_type == SSH_FXP_REALPATH:
            raw_path = buf.read_utf8()
            canon = self.vfs.realpath(raw_path)
            try:
                st = self.vfs.stat(canon)
                attrs = SftpAttrs.from_stat(st)
                longname = format_longname(st)
            except VfsError:
                attrs = SftpAttrs()
                longname = canon
            payload = (
                ssh_pack_uint32(req_id)
                + ssh_pack_uint32(1)
                + ssh_pack_string(canon)
                + ssh_pack_string(longname)
                + attrs.encode()
            )
            return frame_sftp_packet(SSH_FXP_NAME, payload)

        if pkt_type == SSH_FXP_STAT:
            path = buf.read_utf8()
            st = self.vfs.stat(path, follow_symlinks=True)
            return frame_sftp_packet(
                SSH_FXP_ATTRS, ssh_pack_uint32(req_id) + SftpAttrs.from_stat(st).encode()
            )

        if pkt_type == SSH_FXP_LSTAT:
            path = buf.read_utf8()
            st = self.vfs.lstat(path)
            return frame_sftp_packet(
                SSH_FXP_ATTRS, ssh_pack_uint32(req_id) + SftpAttrs.from_stat(st).encode()
            )

        if pkt_type == SSH_FXP_FSTAT:
            handle_id = buf.read_string()
            handle = self._handles.get(handle_id)
            if handle is None:
                return pack_status(req_id, SSH_FX_FAILURE, "Invalid file handle.")
            st = self.vfs.stat(handle.path, follow_symlinks=True)
            return frame_sftp_packet(
                SSH_FXP_ATTRS, ssh_pack_uint32(req_id) + SftpAttrs.from_stat(st).encode()
            )

        if pkt_type == SSH_FXP_SETSTAT:
            path = buf.read_utf8()
            attrs = SftpAttrs.decode(buf)
            self.vfs.setstat(
                path,
                size=attrs.size,
                uid=attrs.uid,
                gid=attrs.gid,
                permissions=attrs.permissions,
                atime=attrs.atime,
                mtime=attrs.mtime,
            )
            await emit_sftp_event(self.ctx, "setstat", self.username, path=path, ip=self.remote_ip)
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_FSETSTAT:
            handle_id = buf.read_string()
            attrs = SftpAttrs.decode(buf)
            handle = self._handles.get(handle_id)
            if handle is None:
                return pack_status(req_id, SSH_FX_FAILURE, "Invalid file handle.")
            self.vfs.setstat(
                handle.path,
                size=attrs.size,
                uid=attrs.uid,
                gid=attrs.gid,
                permissions=attrs.permissions,
                atime=attrs.atime,
                mtime=attrs.mtime,
            )
            await emit_sftp_event(self.ctx, "setstat", self.username, path=handle.path, ip=self.remote_ip)
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_OPENDIR:
            path = normpath(buf.read_utf8())
            entries = self.vfs.readdir(path)
            hid = self._alloc_handle()
            self._handles[hid] = _DirHandle(handle_id=hid, path=path, entries=entries)
            return frame_sftp_packet(SSH_FXP_HANDLE, ssh_pack_uint32(req_id) + ssh_pack_string(hid))

        if pkt_type == SSH_FXP_READDIR:
            handle_id = buf.read_string()
            handle = self._handles.get(handle_id)
            if not isinstance(handle, _DirHandle):
                return pack_status(req_id, SSH_FX_FAILURE, "Invalid directory handle.")
            if handle.offset >= len(handle.entries):
                return pack_status(req_id, SSH_FX_EOF, "End of directory.")
            batch = handle.entries[handle.offset : handle.offset + 64]
            handle.offset += len(batch)
            parts = [ssh_pack_uint32(req_id), ssh_pack_uint32(len(batch))]
            for entry in batch:
                parts.append(ssh_pack_string(str(entry["name"])))
                parts.append(ssh_pack_string(format_longname(entry)))
                parts.append(SftpAttrs.from_stat(entry).encode())
            return frame_sftp_packet(SSH_FXP_NAME, b"".join(parts))

        if pkt_type == SSH_FXP_OPEN:
            path = normpath(buf.read_utf8())
            pflags = buf.read_uint32()
            attrs = SftpAttrs.decode(buf)
            want_read = bool(pflags & SSH_FXF_READ)
            want_write = bool(pflags & SSH_FXF_WRITE)
            want_creat = bool(pflags & SSH_FXF_CREAT)
            want_trunc = bool(pflags & SSH_FXF_TRUNC)
            want_excl = bool(pflags & SSH_FXF_EXCL)

            existing: Record | None = None
            try:
                existing = self.vfs.stat(path, follow_symlinks=True)
            except VfsError as exc:
                if exc.code != "ENOENT":
                    raise

            modified = False
            if existing is not None:
                if existing["kind"] == "dir":
                    raise VfsError("EISDIR", f"Is a directory: '{path}'.", path=path)
                if want_creat and want_excl:
                    raise VfsError("EEXIST", f"File already exists: '{path}'.", path=path)
                if want_read:
                    self.vfs.check_permission(path, "download", allow_readonly=True)
                if want_write:
                    self.vfs.check_permission(path, "overwrite")
                    if want_trunc:
                        self.vfs.truncate(path, 0)
                        modified = True
            else:
                if not (want_write and want_creat):
                    raise VfsError("ENOENT", f"No such file: '{path}'.", path=path)
                mode = (attrs.permissions & 0o7777) if attrs.permissions is not None else None
                self.vfs.write_bytes(path, b"", truncate=True, create=True, exclusive=want_excl, mode=mode)
                modified = True

            hid = self._alloc_handle()
            self._handles[hid] = _FileHandle(handle_id=hid, path=path, pflags=pflags, modified=modified)
            return frame_sftp_packet(SSH_FXP_HANDLE, ssh_pack_uint32(req_id) + ssh_pack_string(hid))

        if pkt_type == SSH_FXP_READ:
            handle_id = buf.read_string()
            offset = buf.read_uint64()
            length = buf.read_uint32()
            handle = self._handles.get(handle_id)
            if not isinstance(handle, _FileHandle):
                return pack_status(req_id, SSH_FX_FAILURE, "Invalid file handle.")
            if not (handle.pflags & SSH_FXF_READ):
                return pack_status(req_id, SSH_FX_PERMISSION_DENIED, "Handle not opened for reading.")
            data = self.vfs.read_bytes(handle.path, offset=offset, length=min(length, 256 * 1024))
            if not data:
                return pack_status(req_id, SSH_FX_EOF, "End of file.")
            handle.read_bytes += len(data)
            return frame_sftp_packet(SSH_FXP_DATA, ssh_pack_uint32(req_id) + ssh_pack_string(data))

        if pkt_type == SSH_FXP_WRITE:
            handle_id = buf.read_string()
            offset = buf.read_uint64()
            data = buf.read_string()
            handle = self._handles.get(handle_id)
            if not isinstance(handle, _FileHandle):
                return pack_status(req_id, SSH_FX_FAILURE, "Invalid file handle.")
            if not (handle.pflags & SSH_FXF_WRITE):
                return pack_status(req_id, SSH_FX_PERMISSION_DENIED, "Handle not opened for writing.")
            if handle.pflags & SSH_FXF_APPEND:
                self.vfs.write_bytes(handle.path, data, offset=None, truncate=False, create=False)
            else:
                self.vfs.write_bytes(handle.path, data, offset=offset, truncate=False, create=False)
            handle.written_bytes += len(data)
            handle.modified = True
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_CLOSE:
            handle_id = buf.read_string()
            handle = self._handles.pop(handle_id, None)
            if handle is None:
                return pack_status(req_id, SSH_FX_FAILURE, "Invalid handle.")
            if isinstance(handle, _FileHandle):
                if handle.modified:
                    size = handle.written_bytes
                    try:
                        size = int(self.vfs.stat(handle.path)["size"])
                    except VfsError:
                        pass
                    await emit_sftp_event(
                        self.ctx, "upload", self.username, path=handle.path, size=size, ip=self.remote_ip
                    )
                elif handle.read_bytes > 0:
                    await emit_sftp_event(
                        self.ctx,
                        "download",
                        self.username,
                        path=handle.path,
                        size=handle.read_bytes,
                        ip=self.remote_ip,
                    )
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_REMOVE:
            path = normpath(buf.read_utf8())
            self.vfs.remove(path)
            await emit_sftp_event(self.ctx, "delete", self.username, path=path, ip=self.remote_ip)
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_MKDIR:
            path = normpath(buf.read_utf8())
            attrs = SftpAttrs.decode(buf)
            mode = (attrs.permissions & 0o7777) if attrs.permissions is not None else None
            self.vfs.mkdir(path, mode=mode)
            await emit_sftp_event(self.ctx, "mkdir", self.username, path=path, ip=self.remote_ip)
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_RMDIR:
            path = normpath(buf.read_utf8())
            self.vfs.rmdir(path)
            await emit_sftp_event(self.ctx, "rmdir", self.username, path=path, ip=self.remote_ip)
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_RENAME:
            old_path = normpath(buf.read_utf8())
            new_path = normpath(buf.read_utf8())
            # Standard SFTP v3 rename fails if destination exists (replace=False).
            self.vfs.rename(old_path, new_path, replace=False)
            await emit_sftp_event(
                self.ctx, "rename", self.username, path=old_path, target_path=new_path, ip=self.remote_ip
            )
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_READLINK:
            path = normpath(buf.read_utf8())
            target = self.vfs.readlink(path)
            attrs = SftpAttrs()
            payload = (
                ssh_pack_uint32(req_id)
                + ssh_pack_uint32(1)
                + ssh_pack_string(target)
                + ssh_pack_string(target)
                + attrs.encode()
            )
            return frame_sftp_packet(SSH_FXP_NAME, payload)

        if pkt_type == SSH_FXP_SYMLINK:
            # Matches OpenSSH sftp-server, sftp CLI, Paramiko, and AsyncSSH argument order:
            # string(targetpath) || string(linkpath).
            target_path = buf.read_utf8()
            link_path = normpath(buf.read_utf8())
            self.vfs.symlink(target_path, link_path)
            await emit_sftp_event(
                self.ctx,
                "symlink",
                self.username,
                path=link_path,
                target_path=target_path,
                ip=self.remote_ip,
            )
            return pack_status(req_id, SSH_FX_OK, "OK")

        if pkt_type == SSH_FXP_EXTENDED:
            ext_name = buf.read_utf8()
            if ext_name == "posix-rename@openssh.com":
                old_path = normpath(buf.read_utf8())
                new_path = normpath(buf.read_utf8())
                self.vfs.rename(old_path, new_path, replace=True)
                await emit_sftp_event(
                    self.ctx, "rename", self.username, path=old_path, target_path=new_path, ip=self.remote_ip
                )
                return pack_status(req_id, SSH_FX_OK, "OK")
            if ext_name == "statvfs@openssh.com":
                path = buf.read_utf8()
                sv = self.vfs.statvfs(path)
                flags = SSH_FXE_STATVFS_ST_RDONLY if sv.get("readonly") else 0
                payload = b"".join(
                    [
                        ssh_pack_uint32(req_id),
                        ssh_pack_uint64(int(sv["bsize"])),
                        ssh_pack_uint64(int(sv["frsize"])),
                        ssh_pack_uint64(int(sv["blocks"])),
                        ssh_pack_uint64(int(sv["bfree"])),
                        ssh_pack_uint64(int(sv["bavail"])),
                        ssh_pack_uint64(int(sv["files"])),
                        ssh_pack_uint64(int(sv["ffree"])),
                        ssh_pack_uint64(int(sv["favail"])),
                        ssh_pack_uint64(1),  # f_fsid
                        ssh_pack_uint64(flags),  # f_flag
                        ssh_pack_uint64(255),  # f_namemax
                    ]
                )
                return frame_sftp_packet(SSH_FXP_EXTENDED_REPLY, payload)
            return pack_status(req_id, SSH_FX_OP_UNSUPPORTED, f"Unsupported extension '{ext_name}'.")

        return pack_status(req_id, SSH_FX_OP_UNSUPPORTED, f"Unsupported SFTP packet type {pkt_type}.")
