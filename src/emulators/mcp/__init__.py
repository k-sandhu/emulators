"""Native Python Model Context Protocol (MCP 2025-03-26) framework for all emulator providers.

Every provider can expose a full MCP server over both Streamable HTTP (``/_emulator/mcp``) and
stdio (``emulators mcp <provider>``). Tools drive the provider's real emulated vendor HTTP API
through the hub so authentication, RBAC, request journalling, faults, webhooks, and reset apply.
"""

from __future__ import annotations

from .protocol import (
    PROTOCOL_VERSION,
    McpCallContext,
    McpError,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServer,
    McpServerSpec,
    McpTool,
    OfficialStatus,
)
from .registry import build_mcp_server, discover_mcp_specs, get_mcp_spec, list_mcp_catalog

__all__ = [
    "PROTOCOL_VERSION",
    "McpCallContext",
    "McpError",
    "McpPrompt",
    "McpPromptArgument",
    "McpResource",
    "McpServer",
    "McpServerSpec",
    "McpTool",
    "OfficialStatus",
    "build_mcp_server",
    "discover_mcp_specs",
    "get_mcp_spec",
    "list_mcp_catalog",
]
