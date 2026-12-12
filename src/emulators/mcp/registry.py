"""Auto-discovery registry for all provider MCP server specifications."""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING, Any

from .protocol import McpServer, McpServerSpec

if TYPE_CHECKING:
    from emulators.core.hub import EmulatorHub
    from emulators.core.provider import ProviderContext


def discover_mcp_specs() -> dict[str, McpServerSpec]:
    """Import every module in ``emulators.mcp.servers`` and collect ``SPECS`` dicts."""
    import emulators.mcp.servers as root

    specs: dict[str, McpServerSpec] = {}
    for info in sorted(pkgutil.iter_modules(root.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{root.__name__}.{info.name}")
        raw = getattr(module, "SPECS", None)
        if isinstance(raw, dict):
            for provider_name, spec in raw.items():
                if isinstance(spec, McpServerSpec):
                    specs[provider_name] = spec
        elif callable(getattr(module, "build_specs", None)):
            built = module.build_specs()
            for provider_name, spec in built.items():
                if isinstance(spec, McpServerSpec):
                    specs[provider_name] = spec
    return dict(sorted(specs.items()))


def get_mcp_spec(provider: str) -> McpServerSpec | None:
    return discover_mcp_specs().get(provider)


def list_mcp_catalog() -> list[dict[str, Any]]:
    return [spec.metadata() for spec in discover_mcp_specs().values()]


def build_mcp_server(
    provider: str,
    hub: EmulatorHub,
    ctx: ProviderContext,
    *,
    user: str | None = None,
    remote_base_url: str | None = None,
) -> McpServer:
    spec = get_mcp_spec(provider)
    if spec is None:
        raise KeyError(f"No MCP server registered for provider '{provider}'.")
    return McpServer(spec, hub, ctx, user=user, remote_base_url=remote_base_url)
