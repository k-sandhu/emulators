"""Exercise the native adapters with the package workflows against a private, live hub."""

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.server import EmulatorServer
from tests.mcp_tools import MCP
from tests.providers.notion.test_mcp import test_all_notion_tools as notion_workflow
from tests.providers.twilio.test_mcp import test_all_twilio_tools as twilio_workflow
from tests.providers.xero.test_mcp import test_all_xero_tools as xero_workflow
from tests.test_mcp_packages import StdioClient


class HttpClient:
    def __init__(self, client: httpx.Client, provider: str) -> None:
        self.client = client
        self.provider = provider
        self.sid = None
        self.schemas: dict[str, Any] = {}
        if provider == "twilio":
            self.sid = client.get("/_emulator/info").json()["credentials"]["account_sid"]

    def call(self, method: str, params: dict[str, Any] | None = None, *, allow_error: bool = False) -> Any:
        if params and method == "tools/call":
            args = params["arguments"]
            required = self.schemas[params["name"]].get("required", [])
            # The npm launcher supplies AccountSid. Native callers supply the published input.
            if self.sid and "AccountSid" in required:
                args.setdefault("AccountSid", self.sid)
            if params["name"] == "API-patch-page" and "icon" in args:
                args["icon"].pop("type", None)
        reply = self.client.post(
            "/_emulator/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        ).json()
        if allow_error and "error" in reply:
            return {"error": reply["error"]}
        assert "result" in reply, (params, reply)
        if method == "tools/list":
            self.schemas = {t["name"]: t["inputSchema"] for t in reply["result"]["tools"]}
        return reply["result"]


@pytest.mark.parametrize(
    ("provider", "workflow"),
    [("notion", notion_workflow), ("twilio", twilio_workflow), ("xero", xero_workflow)],
)
def test_pinned_workflows(provider: str, workflow: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_TWILIO_AUTO_ADVANCE", "0")
    hub = EmulatorHub(providers=[provider], anchor="2026-10-16", webhook_mode="sync")
    with (
        EmulatorServer(hub) as server,
        httpx.Client(base_url=server.url_for(provider), trust_env=False) as client,
    ):
        rpc = HttpClient(client, provider)
        fixture = MCP(provider, cast(StdioClient, rpc), {"EMULATORS_URL": server.url})
        workflow(fixture)
