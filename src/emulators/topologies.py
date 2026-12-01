"""Discover and validate declarative topology plugins without starting connectors."""

from __future__ import annotations

import pkgutil
from dataclasses import dataclass
from importlib import metadata
from typing import Any

GROUP = "emulators.topologies"


class TopologyError(ValueError):
    """An installed topology cannot be selected safely."""


@dataclass(frozen=True)
class ProviderBinding:
    role: str
    provider: str


@dataclass(frozen=True)
class ConnectorEdge:
    source: str
    destination: str
    trigger: str
    contract: str


@dataclass(frozen=True)
class Topology:
    id: str
    title: str
    providers: tuple[ProviderBinding, ...]
    edges: tuple[ConnectorEdge, ...]


def installed() -> dict[str, metadata.EntryPoint]:
    """Read entry-point metadata only; plugin modules are loaded on explicit selection."""
    entries = sorted(metadata.entry_points(group=GROUP), key=lambda e: (e.name, e.value))
    found: dict[str, metadata.EntryPoint] = {}
    for entry in entries:
        if entry.name in found:
            raise TopologyError(f"duplicate topology plugin name {entry.name!r}")
        found[entry.name] = entry
    return found


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def validate(topology: Any, name: str) -> Topology:
    """Reject ambiguous, incomplete, or unresolvable provider graphs before startup."""
    from emulators import providers as package

    if not isinstance(topology, Topology):
        raise TopologyError(f"topology {name!r} must return a Topology descriptor")
    if not _text(topology.id) or topology.id != name or not _text(topology.title):
        raise TopologyError(f"topology {name!r} must have a matching id and nonempty title")
    if not isinstance(topology.providers, (tuple, list)) or not topology.providers:
        raise TopologyError(f"topology {name!r} must have at least one provider binding")
    known = {item.name for item in pkgutil.iter_modules(package.__path__) if item.ispkg}
    roles: set[str] = set()
    for binding in topology.providers:
        if not isinstance(binding, ProviderBinding) or not _text(binding.role) or not _text(binding.provider):
            raise TopologyError(f"topology {name!r} has a malformed provider binding")
        if binding.role in roles:
            raise TopologyError(f"topology {name!r} has duplicate role {binding.role!r}")
        if binding.provider not in known:
            raise TopologyError(f"topology {name!r} has unknown provider {binding.provider!r}")
        roles.add(binding.role)
    if not isinstance(topology.edges, (tuple, list)):
        raise TopologyError(f"topology {name!r} edges must be a sequence")
    for edge in topology.edges:
        if not isinstance(edge, ConnectorEdge) or not all(
            _text(x) for x in (edge.source, edge.destination, edge.trigger, edge.contract)
        ):
            raise TopologyError(f"topology {name!r} has a malformed connector edge")
        if edge.source not in roles or edge.destination not in roles:
            raise TopologyError(
                f"topology {name!r} edge has missing endpoint {edge.source!r} -> {edge.destination!r}"
            )
    return topology


def load(name: str) -> Topology:
    entries = installed()
    if name not in entries:
        raise TopologyError(f"unknown topology {name!r}; installed: {', '.join(entries) or '(none)'}")
    try:
        factory = entries[name].load()
        result = factory() if callable(factory) else factory
    except Exception as exc:
        raise TopologyError(f"cannot load topology {name!r}: {type(exc).__name__}: {exc}") from exc
    return validate(result, name)
