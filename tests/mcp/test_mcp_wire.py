"""Check the same protocol at the client boundary across transports."""

from __future__ import annotations

import io
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import discover_mcp_specs
from emulators.mcp.stdio import serve_stdio
from emulators.testing.helpers import bearer, mint
from emulators.testing.server import EmulatorServer
from emulators.testing.transport import AsyncEmulatorTransport


@pytest.mark.asyncio
async def test_mcp_expired_identity_never_falls_back_to_default_user() -> None:
    hub = EmulatorHub(providers=["github"])
    hub.clock.freeze(hub.world.anchor)
    host = "https://api.github.com"
    url = "https://mcp.github.emulators.local/mcp"
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_me"}}
    async with httpx.AsyncClient(transport=AsyncEmulatorTransport(hub, strict=True)) as client:
        headers = bearer(await mint(client, host, user="p018", expires_in=60))
        rest = await client.get(host + "/user", headers=headers)
        reply = await client.post(url, headers=headers, json=rpc)
        assert json.loads(reply.json()["result"]["content"][0]["text"])["id"] == rest.json()["id"]
        for overrides in [{"X-Emulator-User": "p001"}, {"Origin": "https://other.example"}]:
            assert (await client.post(url, headers=headers | overrides, json=rpc)).status_code == 403
        hub.clock.advance(timedelta(seconds=61))
        assert (await client.get(host + "/user", headers=headers)).status_code == 401
        for invalid in [headers, {"Authorization": "Basic invalid"}, {"Authorization": "Bearer unknown"}]:
            response = await client.post(url, headers=invalid, json=rpc)
            assert response.status_code == 401
            assert "invalid_token" in response.headers["www-authenticate"]
            assert "result" not in response.json()


@pytest.mark.asyncio
async def test_legacy_sse_session_delivers_multiple_messages() -> None:
    with EmulatorServer(EmulatorHub(providers=["github"])) as server:
        base = server.url_for("github") + "/_emulator/mcp"
        async with (
            httpx.AsyncClient(timeout=5, trust_env=False) as client,
            client.stream("GET", base, headers={"Accept": "text/event-stream"}) as stream,
        ):
            lines = stream.aiter_lines()
            assert await anext(lines) == "event: endpoint"
            url = (await anext(lines)).removeprefix("data: ")
            assert url.startswith(base + "?session_id=")
            assert await anext(lines) == ""
            for i in (1, 2):
                ping = {"jsonrpc": "2.0", "id": i, "method": "ping"}
                assert (
                    await client.post(url, headers={"X-Emulator-User": "p018"}, json=ping)
                ).status_code == 404
                assert (await client.post(url, json=ping)).status_code == 202
                assert await anext(lines) == "event: message"
                assert json.loads((await anext(lines)).removeprefix("data: ")) == {
                    **{"jsonrpc": "2.0", "id": i},
                    "result": {},
                }
                assert await anext(lines) == ""
            assert (await client.delete(url)).status_code == 204
            assert await anext(lines, None) is None


@pytest.mark.asyncio
async def test_stdio_batches_and_notifications() -> None:
    ping = {"jsonrpc": "2.0", "method": "ping"}
    inputs = [[], [ping], [{**ping, "id": 1}, ping, False, {**ping, "id": 2}]]
    output = io.StringIO()
    await serve_stdio(
        "github", stdin=io.StringIO("".join(json.dumps(x) + "\n" for x in inputs)), stdout=output
    )
    error, batch = map(json.loads, output.getvalue().splitlines())
    assert error["error"]["code"] == -32600
    assert [r["id"] for r in batch] == [1, None, 2]
    assert batch[1]["error"]["code"] == -32600


@pytest.mark.parametrize("vendor", ["notion", "twilio", "xero"])
def test_native_mirror_inputs_match_package(vendor: str) -> None:
    snapshot = Path("docker/mcp") / vendor / "contract.json"
    expected = {t["name"]: t for t in json.loads(snapshot.read_text(encoding="utf8"))["tools"]["tools"]}
    native = {t.name: t.to_wire() for t in discover_mcp_specs()[vendor].tools}
    assert native == expected


@pytest.mark.parametrize(
    ("vendor", "tool", "key"),
    [
        ("github", "list_repositories", "per_page"),
        ("stripe", "list_customers", "limit"),
        ("slack", "slack_list_channels", "limit"),
        ("asana", "asana_list_workspaces", "limit"),
        ("linear", "list_issues", "first"),
    ],
)
async def test_integer_parameter(make_client: Any, vendor: str, tool: str, key: str) -> None:
    declaration = next(t for t in discover_mcp_specs()[vendor].tools if t.name == tool)
    assert declaration.input_schema["properties"][key]["type"] == "integer"
    async with make_client(vendor) as local:
        response = await local.post(
            f"https://mcp.{vendor}.emulators.local/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool, "arguments": {key: "1"}},
            },
        )
    reply = response.json()
    assert "error" in reply or reply.get("result", {}).get("isError") is True


def test_mcp_catalog_identifies_what_was_verified() -> None:
    specs = discover_mcp_specs()
    assert {
        k for k, s in specs.items() if s.metadata()["verificationScope"] == "pinned-tool-definitions"
    } == {"twilio", "xero", "notion"}
    for spec in specs.values():
        if spec.official_status == "official-matched":
            assert spec.verification_scope == "selected-operations"
        if not spec.matches_official:
            assert spec.verification_scope == "custom"
