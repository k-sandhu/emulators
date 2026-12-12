"""Bitbucket Cloud REST API 2.0 emulator provider."""

from __future__ import annotations

from emulators.providers.bitbucket.provider import Bitbucket

PROVIDER = Bitbucket()

__all__ = ["PROVIDER", "Bitbucket"]
