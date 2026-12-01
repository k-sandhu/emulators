"""Discover optional world factories without importing unselected distributions."""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime
from importlib import metadata
from typing import Protocol

from emulators.core.clock import utc
from emulators.world.generator import build_world
from emulators.world.model import World

GROUP = "emulators.data_plugins"
BUILTIN = "halcyon"


class WorldFactory(Protocol):
    def __call__(self, seed: str, anchor: datetime) -> World: ...


class DataPluginError(ValueError):
    """A selected data pack is unavailable or does not implement the contract."""


def selected_plugin(explicit: str | None = None) -> str:
    return explicit if explicit is not None else os.environ.get("EMULATORS_DATA_PLUGIN", BUILTIN)


def _entries() -> list[metadata.EntryPoint]:
    entries = sorted(metadata.entry_points(group=GROUP), key=lambda e: (e.name, e.value))
    counts = Counter(entry.name for entry in entries)
    duplicates = sorted(name for name, count in counts.items() if count > 1 or name == BUILTIN)
    if duplicates:
        raise DataPluginError(f"duplicate or reserved data plugin name(s): {', '.join(duplicates)}")
    return entries


def list_data_plugins() -> list[str]:
    """List installed names without loading any plugin code."""
    return sorted([BUILTIN, *(entry.name for entry in _entries())])


def load_world(name: str, seed: str, anchor: datetime) -> World:
    """Load one selected factory, and reject invalid values with actionable errors."""
    if name == BUILTIN:
        return build_world(seed, utc(anchor))
    entries = _entries()
    entry = next((candidate for candidate in entries if candidate.name == name), None)
    if entry is None:
        available = ", ".join(sorted([BUILTIN, *(candidate.name for candidate in entries)]))
        raise DataPluginError(f"unknown data plugin {name!r}; available: {available}")
    try:
        factory = entry.load()
        if not callable(factory):
            raise TypeError("entry point is not callable")
        world = factory(seed, utc(anchor))
    except Exception as exc:
        raise DataPluginError(f"data plugin {name!r} failed: {exc}") from exc
    if not isinstance(world, World):
        raise DataPluginError(f"data plugin {name!r} returned {type(world).__name__}, expected World")
    return world
