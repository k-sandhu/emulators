"""Global MCP catalog invariants (all 55 providers covered + explicit official parity) and real stdio/SSE tests."""

from __future__ import annotations

import json
import subprocess
import sys

import httpx
import pytest

from emulators.core.hub import EmulatorHub, discover_providers
from emulators.mcp.registry import discover_mcp_specs, list_mcp_catalog


def test_every_provider_has_mcp_server_with_explicit_official_parity() -> None:
    providers = discover_providers()
    specs = discover_mcp_specs()
    missing = sorted(set(providers) - set(specs))
    assert not missing, f"Providers missing MCP servers: {missing}"
    assert len(specs) >= 55

    for name, spec in specs.items():
        assert spec.provider == name
        assert spec.server_name
        assert spec.server_version
        assert spec.official_status in ("official-matched", "official-local-mirror", "custom-full")
        if spec.matches_official:
            assert spec.official_status in ("official-matched", "official-local-mirror")
            assert spec.official_reference, f"Official-matched MCP '{name}' must cite official_reference"
        else:
            assert spec.official_status == "custom-full"
            assert spec.official_reference is None
        assert spec.official_notes
        assert len(spec.tools) >= 5, f"MCP '{name}' has too few tools ({len(spec.tools)})"
        # Tool names must be unique per server and have valid JSON Schema object inputs.
        tool_names = [t.name for t in spec.tools]
        assert len(tool_names) == len(set(tool_names)), f"Duplicate tool names in '{name}'"
        for tool in spec.tools:
            wire = tool.to_wire()
            assert wire["inputSchema"]["type"] == "object"


@pytest.mark.asyncio
async def test_gateway_mcp_catalog_and_jsonrpc_errors() -> None:
    hub = EmulatorHub(providers=["filesystem", "lis"], anchor="2026-10-16")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway), base_url="http://localhost:44080"
    ) as client:
        cat = (await client.get("/_emulator/mcp")).json()
        assert cat["count"] == len(list_mcp_catalog())
        assert cat["official_matched"] >= 15
        assert cat["custom_full"] >= 20

        # Unknown method -> JSON-RPC -32601
        r = await client.post(
            "/lis/_emulator/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "nonexistent/method"},
        )
        assert r.status_code == 200
        assert r.json()["error"]["code"] == -32601

        # Missing required tool argument -> JSON-RPC -32602
        r2 = await client.post(
            "/filesystem/_emulator/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {}},
            },
        )
        assert r2.status_code == 200
        assert r2.json()["error"]["code"] == -32602

        # Notification returns 202 with empty body
        r3 = await client.post(
            "/filesystem/_emulator/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert r3.status_code == 202

        # Batch JSON-RPC request
        r4 = await client.post(
            "/filesystem/_emulator/mcp",
            json=[
                {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                {"jsonrpc": "2.0", "id": 11, "method": "tools/list"},
            ],
        )
        assert r4.status_code == 200
        batch = r4.json()
        assert len(batch) == 2
        assert batch[0]["result"] == {}
        assert any(t["name"] == "read_file" for t in batch[1]["result"]["tools"])


@pytest.mark.parametrize(
    ("provider", "tool_name", "tool_args", "expect_official"),
    [
        ("filesystem", "list_allowed_directories", {}, True),
        ("lis", "list_panels", {}, False),
        ("github", "list_repositories", {}, True),
    ],
)
def test_real_stdio_mcp_cli_subprocess(
    provider: str, tool_name: str, tool_args: dict[str, object], expect_official: bool
) -> None:
    """Drive ``python -m emulators.cli mcp <provider>`` over real stdin/stdout JSON-RPC 2.0 pipes."""
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-stdio", "version": "1.0.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": tool_args},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": f"emulators://{provider}/mcp-compatibility"},
        },
    ]
    stdin_payload = "\n".join(json.dumps(req) for req in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "emulators.cli", "mcp", provider, "--anchor", "2026-10-16"],
        input=stdin_payload,
        text=True,
        capture_output=True,
        timeout=30,
        check=True,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 4, (
        f"Expected 4 JSON-RPC replies on stdout, got: {proc.stdout!r}\nstderr: {proc.stderr!r}"
    )
    replies = [json.loads(line) for line in lines]

    init_res = replies[0]["result"]
    assert init_res["protocolVersion"] == "2025-03-26"
    assert init_res["serverInfo"]["provider"] == provider
    assert init_res["serverInfo"]["matchesOfficial"] is expect_official

    tools_res = replies[1]["result"]
    assert any(t["name"] == tool_name for t in tools_res["tools"])

    call_res = replies[2]["result"]
    assert call_res["isError"] is False
    assert call_res["content"][0]["text"]

    compat = json.loads(replies[3]["result"]["contents"][0]["text"])
    assert compat["provider"] == provider
    assert compat["matchesOfficial"] is expect_official


@pytest.mark.asyncio
async def test_remote_https_mcp_streamable_http_sse_and_auth() -> None:
    """Verify Issue #21 remote HTTPS MCP routing, SSE framing, sessions, and Bearer token identity."""
    hub = EmulatorHub(providers=["github", "filesystem"], anchor="2026-10-16")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway), base_url="http://localhost:44080"
    ) as client:
        # 1. Mint a real delegated token through /_emulator/tokens for a world employee
        tok_resp = await client.post(
            "/github/_emulator/tokens",
            json={"user": "arjun.mehta@halcyonadvisory.example"},
        )
        assert tok_resp.status_code == 200
        bearer = tok_resp.json()["access_token"]

        # 2. Initialize over mcp.<provider>.emulators.local with SSE-only Accept header -> SSE framing
        init_resp = await client.post(
            "/mcp",
            headers={
                "Host": "mcp.github.emulators.local",
                "Accept": "text/event-stream",
                "Authorization": f"Bearer {bearer}",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "remote-sse-client", "version": "1.0.0"},
                },
            },
        )
        assert init_resp.status_code == 200
        assert init_resp.headers["content-type"].startswith("text/event-stream")
        session_id = init_resp.headers.get("mcp-session-id")
        assert session_id
        assert init_resp.headers.get("mcp-protocol-version") == "2025-03-26"
        data_lines = [ln for ln in init_resp.text.splitlines() if ln.startswith("data: ")]
        assert len(data_lines) == 1
        init_payload = json.loads(data_lines[0].removeprefix("data: "))
        assert init_payload["result"]["serverInfo"]["provider"] == "github"
        assert init_payload["result"]["serverInfo"]["matchesOfficial"] is True

        # 3. Call an authenticated tool via mcp.github.emulators.local/ with Streamable HTTP JSON Accept
        me_resp = await client.post(
            "/",
            headers={
                "Host": "mcp.github.emulators.local",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {bearer}",
                "Mcp-Session-Id": session_id,
            },
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_me", "arguments": {}},
            },
        )
        assert me_resp.status_code == 200
        me_result = me_resp.json()["result"]
        assert me_result["isError"] is False
        me_data = json.loads(me_result["content"][0]["text"])
        assert me_data["email"] == "arjun.mehta@halcyonadvisory.example"

        # 4. Legacy SSE endpoint handshake (GET /sse with Accept: text/event-stream)
        sse_resp = await client.get(
            "/sse",
            headers={
                "Host": "mcp.filesystem.emulators.local",
                "Accept": "text/event-stream",
            },
        )
        assert sse_resp.status_code == 200
        assert sse_resp.headers["content-type"].startswith("text/event-stream")
        assert "event: endpoint" in sse_resp.text
        assert "session_id=" in sse_resp.text

        # 5. Plain GET metadata discovery on mcp.<provider>.emulators.local
        meta_resp = await client.get(
            "/mcp",
            headers={"Host": "mcp.filesystem.emulators.local", "Accept": "application/json"},
        )
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert meta["provider"] == "filesystem"
        assert "sse" in meta["transports"]
        assert "streamable_http" in meta["transports"]

        # 6. DELETE closes the Streamable HTTP session cleanly (204)
        del_resp = await client.delete(
            "/mcp",
            headers={"Host": "mcp.github.emulators.local", "Mcp-Session-Id": session_id},
        )
        assert del_resp.status_code == 204
