"""Shared virtual POSIX filesystem engine used by ``filesystem`` and ``sftp`` providers."""

from __future__ import annotations

from .engine import VfsEngine, format_mode, normpath
from .errors import SFTP_STATUS, VfsError
from .identity import ROOT_IDENTITY, PosixIdentity, identity_for_person, resolve_identity, world_directory

__all__ = [
    "ROOT_IDENTITY",
    "SFTP_STATUS",
    "PosixIdentity",
    "VfsEngine",
    "VfsError",
    "format_mode",
    "identity_for_person",
    "normpath",
    "resolve_identity",
    "world_directory",
]
