"""Shared 24 by 80 display model for the native LIS terminals."""

from __future__ import annotations

from dataclasses import dataclass

ROWS, COLS = 24, 80
ROW, COL, WIDTH = 22, 12, 60


@dataclass(frozen=True)
class Panel:
    """The only editable field starts at ROW, COL (one-based)."""

    lines: tuple[str, ...]
    hidden: bool = False


@dataclass(frozen=True)
class Aid:
    """An attention key and the modified command field from a terminal."""

    key: str
    text: str = ""
