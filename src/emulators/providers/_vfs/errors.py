"""POSIX error definitions with HTTP and SFTP v3 status mappings."""

from __future__ import annotations

import errno as _errno

# SFTP v3 (draft-ietf-secsh-filexfer-02) status codes.
SFTP_OK = 0
SFTP_EOF = 1
SFTP_NO_SUCH_FILE = 2
SFTP_PERMISSION_DENIED = 3
SFTP_FAILURE = 4
SFTP_BAD_MESSAGE = 5
SFTP_OP_UNSUPPORTED = 8

_ERRNO_MAP: dict[str, tuple[int, int, int]] = {
    # code -> (posix errno, http status, sftp status)
    "ENOENT": (_errno.ENOENT, 404, SFTP_NO_SUCH_FILE),
    "EACCES": (_errno.EACCES, 403, SFTP_PERMISSION_DENIED),
    "EPERM": (_errno.EPERM, 403, SFTP_PERMISSION_DENIED),
    "EROFS": (_errno.EROFS, 403, SFTP_PERMISSION_DENIED),
    "EEXIST": (_errno.EEXIST, 409, SFTP_FAILURE),
    "ENOTDIR": (_errno.ENOTDIR, 409, SFTP_FAILURE),
    "EISDIR": (_errno.EISDIR, 409, SFTP_FAILURE),
    "ENOTEMPTY": (_errno.ENOTEMPTY, 409, SFTP_FAILURE),
    "ENOSPC": (_errno.ENOSPC, 507, SFTP_FAILURE),
    "EDQUOT": (getattr(_errno, "EDQUOT", 122), 507, SFTP_FAILURE),
    "ELOOP": (_errno.ELOOP, 400, SFTP_FAILURE),
    "EXDEV": (_errno.EXDEV, 409, SFTP_FAILURE),
    "EBUSY": (_errno.EBUSY, 409, SFTP_FAILURE),
    "EINVAL": (_errno.EINVAL, 400, SFTP_BAD_MESSAGE),
    "ENODATA": (getattr(_errno, "ENODATA", 61), 404, SFTP_NO_SUCH_FILE),
    "ENOTSUP": (getattr(_errno, "ENOTSUP", 95), 501, SFTP_OP_UNSUPPORTED),
}

SFTP_STATUS: dict[str, int] = {code: info[2] for code, info in _ERRNO_MAP.items()}


class VfsError(Exception):
    """POSIX-typed filesystem error raised by :class:`VfsEngine`."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        path: str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        posix_no, default_http, sftp_code = _ERRNO_MAP.get(code, (_errno.EIO, 500, SFTP_FAILURE))
        self.code = code
        self.errno = posix_no
        self.message = message
        self.path = path
        self.http_status = http_status if http_status is not None else default_http
        self.sftp_status = sftp_code

    def to_dict(self) -> dict[str, object]:
        body: dict[str, object] = {
            "code": self.code,
            "errno": self.errno,
            "message": self.message,
        }
        if self.path is not None:
            body["path"] = self.path
        return body
