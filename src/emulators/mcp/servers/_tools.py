"""Common constructors for the extra client-facing names served by native adapters."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from emulators.mcp.protocol import McpServerSpec, McpTool, ToolHandler


def alias(spec: McpServerSpec, original: str, name: str) -> McpTool:
    tool = next(t for t in spec.tools if t.name == original)
    return replace(tool, name=name)


def tool(
    name: str, description: str, handler: ToolHandler, properties: dict[str, Any], *required: str
) -> McpTool:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = list(required)
    return McpTool(name, description, schema, handler)
