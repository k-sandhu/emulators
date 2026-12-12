"""Shared HTTP helpers, error formatting, Range parsing, and precondition checks."""

from __future__ import annotations

import email.utils
from datetime import UTC, datetime
from typing import Any, NoReturn

from fastapi import Request
from fastapi.responses import Response

from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.providers._vfs import PosixIdentity, VfsEngine, VfsError

WWW_AUTHENTICATE = 'Basic realm="Halcyon FS", Bearer'


def make_vfs(ctx: ProviderContext) -> VfsEngine:
    return VfsEngine(ctx)


def format_error_body(
    status: int,
    code: str,
    message: str,
    *,
    posix_errno: int | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    """Build the filesystem provider's JSON error envelope."""
    err: dict[str, Any] = {"code": code, "message": message}
    if posix_errno is not None:
        err["errno"] = posix_errno
    if path is not None:
        err["path"] = path
    return {"error": err}


def vfs_error_to_emulator(err: VfsError, *, status_override: int | None = None) -> EmulatorError:
    """Convert a :class:`VfsError` into an :class:`EmulatorError` preserving POSIX errno and path."""
    status = status_override if status_override is not None else err.http_status
    return EmulatorError(
        status,
        format_error_body(status, err.code, err.message, posix_errno=err.errno, path=err.path),
    )


def raise_vfs_error(err: VfsError, *, status_override: int | None = None) -> NoReturn:
    raise vfs_error_to_emulator(err, status_override=status_override)


def format_http_date(ts: int) -> str:
    """Format a Unix timestamp as an RFC 1123 HTTP-date string."""
    return email.utils.formatdate(ts, usegmt=True)


def format_iso_date(ts: int) -> str:
    """Format a Unix timestamp as an ISO 8601 UTC string for WebDAV creationdate."""
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_mode(value: int | str | None) -> int | None:
    """Parse an integer or octal string mode such as ``'0755'``, ``'0o644'``, or ``493``."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise EmulatorError(400, format_error_body(400, "EINVAL", "Invalid mode value."))
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = int(raw, 8)
        except ValueError as exc:
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", f"Invalid octal mode '{value}'.")
            ) from exc
    else:
        raise EmulatorError(400, format_error_body(400, "EINVAL", "Invalid mode value."))
    if parsed < 0 or parsed > 0o7777:
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Mode out of range: {parsed}."))
    return parsed


def _strip_weak(etag: str) -> str:
    val = etag.strip()
    if val.startswith("W/"):
        val = val[2:].strip()
    return val


def etag_matches(header_value: str | None, current_etag: str) -> bool:
    """Return True if an ``If-Match`` or ``If-None-Match`` header matches ``current_etag``."""
    if not header_value:
        return False
    cur = _strip_weak(current_etag)
    for token in header_value.split(","):
        cand = token.strip()
        if cand == "*":
            return True
        if _strip_weak(cand) == cur:
            return True
    return False


def check_write_preconditions(request: Request, existing_etag: str | None) -> None:
    """Enforce ``If-Match`` and ``If-None-Match`` headers on mutating requests (412 on mismatch)."""
    if_match = request.headers.get("if-match")
    if if_match is not None and (existing_etag is None or not etag_matches(if_match, existing_etag)):
        raise EmulatorError(
            412,
            format_error_body(412, "PreconditionFailed", "If-Match precondition failed."),
        )
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and existing_etag is not None and etag_matches(if_none_match, existing_etag):
        raise EmulatorError(
            412,
            format_error_body(412, "PreconditionFailed", "If-None-Match precondition failed."),
        )


def parse_byte_range(range_header: str, total_size: int) -> tuple[int, int]:
    """Parse a single ``Range: bytes=...`` spec into inclusive ``(start, end)`` or raise 416."""
    spec = range_header.strip()
    if not spec.lower().startswith("bytes="):
        raise EmulatorError(
            416,
            format_error_body(416, "RangeNotSatisfiable", f"Unsupported range unit: '{range_header}'."),
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    ranges_part = spec[6:].split(",", 1)[0].strip()
    if "-" not in ranges_part or total_size <= 0:
        raise EmulatorError(
            416,
            format_error_body(416, "RangeNotSatisfiable", "Requested range not satisfiable."),
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    start_s, end_s = ranges_part.split("-", 1)
    start_s = start_s.strip()
    end_s = end_s.strip()
    try:
        if not start_s:
            # Suffix range: bytes=-N
            suffix = int(end_s)
            if suffix <= 0:
                raise ValueError("non-positive suffix")
            start = max(0, total_size - suffix)
            end = total_size - 1
        elif not end_s:
            # Open-ended range: bytes=N-
            start = int(start_s)
            end = total_size - 1
        else:
            start = int(start_s)
            end = int(end_s)
    except ValueError as exc:
        raise EmulatorError(
            416,
            format_error_body(416, "RangeNotSatisfiable", f"Malformed range '{range_header}'."),
            headers={"Content-Range": f"bytes */{total_size}"},
        ) from exc

    if start < 0 or start >= total_size or end < start:
        raise EmulatorError(
            416,
            format_error_body(416, "RangeNotSatisfiable", "Requested byte range out of bounds."),
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    end = min(end, total_size - 1)
    return start, end


def serve_file_response(
    request: Request,
    vfs: VfsEngine,
    path: str,
    identity: PosixIdentity,
    *,
    head_only: bool = False,
) -> Response:
    """Serve raw file bytes with ETag, Last-Modified, preconditions, and HTTP Range support."""
    st = vfs.stat(path, identity, follow_symlinks=True)
    if st["kind"] == "dir":
        raise VfsError("EISDIR", f"Is a directory: '{st['path']}'.", path=st["path"])
    if st["kind"] != "file":
        raise VfsError("EINVAL", f"Not a regular file: '{st['path']}'.", path=st["path"])

    # Verify read access before returning metadata/304/bytes.
    raw = vfs.read_bytes(st["path"], identity)
    total = len(raw)
    etag = str(st["etag"])
    last_mod = format_http_date(int(st["mtime"]))
    mime = str(st["mime_type"])

    base_headers = {
        "ETag": etag,
        "Last-Modified": last_mod,
        "Accept-Ranges": "bytes",
        "X-VFS-Path": str(st["path"]),
        "X-VFS-Mount-Id": str(st["mount_id"]),
    }

    if_match = request.headers.get("if-match")
    if if_match is not None and not etag_matches(if_match, etag):
        raise EmulatorError(
            412,
            format_error_body(412, "PreconditionFailed", "If-Match precondition failed."),
            headers={"ETag": etag},
        )

    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=base_headers)

    range_hdr = request.headers.get("range")
    if range_hdr:
        start, end = parse_byte_range(range_hdr, total)
        chunk = raw[start : end + 1]
        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Content-Length": str(len(chunk)),
        }
        return Response(
            content=b"" if head_only else chunk,
            status_code=206,
            media_type=mime,
            headers=headers,
        )

    headers = {**base_headers, "Content-Length": str(total)}
    return Response(
        content=b"" if head_only else raw,
        status_code=200,
        media_type=mime,
        headers=headers,
    )
