"""Real pinned stdio processes and TLS requests, with complete tool-coverage accounting."""

from __future__ import annotations

import json
import shutil
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_mcp_packages import PINS, ROOT, StdioClient
from tests.test_mcp_packages import mcp_gateway as mcp_gateway


class MCP:
    def __init__(self, provider: str, client: StdioClient, gateway: dict[str, str]) -> None:
        self.provider = provider
        self.client = client
        self.gateway = gateway
        self.covered: set[str] = set()
        self.tools = {t["name"]: t for t in client.call("tools/list")["tools"]}

    def call(self, name: str, /, **arguments: Any) -> Any:
        prefix = {"notion": "API-", "twilio": "TwilioApiV2010--", "xero": ""}[self.provider]
        full = prefix + name
        result = self.client.call("tools/call", {"name": full, "arguments": arguments})
        text = "\n".join(c.get("text", "") for c in result.get("content", []))
        # Xero 0.0.17 reports API errors in text without setting MCP isError.
        assert not result.get("isError"), (name, result)
        assert not text.startswith(("Error ", "Error:", "Failed ")), (name, text)
        self.covered.add(full)
        try:
            value = json.loads(text)
        except ValueError:
            return text
        assert not isinstance(value, dict) or value.get("object") != "error", (name, value)
        assert not isinstance(value, dict) or not (
            value.get("status", 0) in range(400, 600) if isinstance(value.get("status"), int) else False
        ), (name, value)
        return value

    def api(
        self, path: str, *, method: str = "GET", data: Any = None, headers: dict[str, str] | None = None
    ) -> Any:
        request = urllib.request.Request(
            self.gateway["EMULATORS_URL"] + "/" + self.provider + path,
            method=method,
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def complete(self) -> None:
        assert self.covered == set(self.tools), {"untested": sorted(set(self.tools) - self.covered)}


@pytest.fixture
def official_mcp(
    request: pytest.FixtureRequest, mcp_gateway: dict[str, str], tmp_path: Path
) -> Iterator[MCP]:
    provider = request.param
    node = shutil.which("node")
    root = ROOT / "docker/mcp" / provider
    if not node or not (root / PINS[provider]["entrypoint"]).exists():
        pytest.skip(f"Run npm ci --ignore-scripts in docker/mcp/{provider}")
    with (tmp_path / "mcp.log").open("w", encoding="utf8") as log:
        client = StdioClient(
            [node, str(ROOT / "docker/mcp/launch.mjs")],
            {**mcp_gateway, "MCP_PROVIDER": provider, "MCP_PACKAGE_ROOT": str(root)},
            log,
        )
        try:
            client.call(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "emulators-all-tools", "version": "1.0.0"},
                },
            )
            client.send({"method": "notifications/initialized"})
            yield MCP(provider, client, mcp_gateway)
        finally:
            client.close()
