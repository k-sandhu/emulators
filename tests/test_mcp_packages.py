"""Drive the unmodified vendor MCP packages over stdio into the local HTTPS gateway."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emulators.core.hub import discover_providers
from emulators.core.tls import concrete_hosts
from emulators.testing.server import free_port

ROOT = Path(__file__).resolve().parents[1]
PINS = json.loads((ROOT / "docker/mcp/servers.json").read_text())
TWILIO_SID = re.compile(r"\bAC[0-9a-fA-F]{32}\b")
TWILIO_SID_PLACEHOLDER = "__TWILIO_ACCOUNT_SID__"


def canonical_hash(value: dict[str, Any]) -> str:
    """Hash JSON independently of whitespace and checkout line endings."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def normalize_contract(provider: str, contract: dict[str, Any]) -> dict[str, Any]:
    """Remove the run-specific synthetic account SID from Twilio's descriptions."""
    if provider != "twilio":
        return contract
    serialized = json.dumps(contract)
    assert len(set(TWILIO_SID.findall(serialized))) == 1
    return json.loads(TWILIO_SID.sub(TWILIO_SID_PLACEHOLDER, serialized))


def record_contract(provider: str, contract: dict[str, Any]) -> None:
    folder = ROOT / "docker/mcp" / provider
    pin = PINS[provider]
    lock = json.loads((folder / "package-lock.json").read_text())
    package = lock["packages"][f"node_modules/{pin['package']}"]
    metadata = {
        "verified_on": datetime.now(UTC).date().isoformat(),
        "source": pin["source"],
        "package": pin["package"],
        "package_version": pin["version"],
        "tarball": package["resolved"],
        "integrity": package["integrity"],
        "hash_format": "SHA-256 of UTF-8 JSON, sorted keys, compact separators, ensure_ascii=false",
        "package_lock_sha256": canonical_hash(lock),
        "contract_sha256": canonical_hash(contract),
        "protocol_version_requested": "2025-03-26",
        "server_info": contract["initialize"]["serverInfo"],
        "tool_count": len(contract["tools"]["tools"]),
        "launch_arguments": pin["arguments"],
        "seed": "emulators",
        "anchor": "2026-10-16",
        "transport": "stdio",
        "node_version_tested": subprocess.check_output(
            [shutil.which("node"), "--version"], text=True
        ).strip(),
    }
    (folder / "contract.json").write_text(
        json.dumps(contract, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (folder / "upstream.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


class StdioClient:
    """Keep stdout protocol-only and bound every request to avoid hanging the suite."""

    def __init__(self, command: list[str], env: dict[str, str], stderr: Any) -> None:
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self.sequence = 0

        def read() -> None:
            assert self.process.stdout
            for line in self.process.stdout:
                try:
                    self.responses.put(json.loads(line))
                except ValueError:
                    self.responses.put({"invalid_stdout": True})
            self.responses.put({"process_closed": True})

        threading.Thread(target=read, daemon=True).start()

    def send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def call(
        self, method: str, params: dict[str, Any] | None = None, *, allow_error: bool = False
    ) -> dict[str, Any]:
        self.sequence += 1
        self.send({"id": self.sequence, "method": method, "params": params or {}})
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            response = self.responses.get(timeout=max(0.1, deadline - time.monotonic()))
            assert "invalid_stdout" not in response, "MCP server wrote non-JSON text to stdout"
            assert "process_closed" not in response, "MCP process exited; see mcp.log"
            if response.get("id") == self.sequence:
                if allow_error and "error" in response:
                    return {"error": response["error"]}
                assert "error" not in response, response
                return response["result"]
        raise TimeoutError(f"No MCP response to {method}")

    def close(self) -> None:
        if self.process.stdin:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=8)
        if self.process.stdout:
            self.process.stdout.close()


@pytest.fixture
def mcp_gateway(provider: str, tmp_path: Path) -> Iterator[dict[str, str]]:
    entrypoint = ROOT / "docker/mcp" / provider / PINS[provider]["entrypoint"]
    if not shutil.which("node") or not entrypoint.is_file():
        pytest.skip(f"Run npm ci --ignore-scripts in docker/mcp/{provider} for official MCP contracts")
    http_port, tls_port = free_port(), free_port()
    certs = tmp_path / "certs"
    env = {
        **os.environ,
        "EMULATORS_ANCHOR": "2026-10-16",
        "EMULATORS_SEED": "emulators",
        "EMULATORS_TWILIO_AUTO_ADVANCE": "0",
    }
    with (tmp_path / "gateway.log").open("w") as log:
        gateway = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "emulators.cli",
                "serve",
                "--providers",
                ",".join(PINS),
                "--host",
                "127.0.0.1",
                "--port",
                str(http_port),
                "--https-port",
                str(tls_port),
                "--no-provider-ports",
                "--certs-dir",
                str(certs),
            ],
            env=env,
            stdout=log,
            stderr=log,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/_emulator/health", timeout=1):
                        if (certs / "server.pem").exists():
                            break
                except (urllib.error.URLError, OSError):
                    pass
                if gateway.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("Local MCP gateway failed to start")
                time.sleep(0.05)
            hosts = concrete_hosts([h for p in discover_providers(list(PINS)).values() for h in p.hosts])
            yield {
                **env,
                "EMULATORS_URL": f"http://127.0.0.1:{http_port}",
                "MCP_TEST_HTTP_PORT": str(http_port),
                "MCP_TEST_TLS_PORT": str(tls_port),
                "MCP_TEST_HOSTS": json.dumps(hosts),
                "NODE_EXTRA_CA_CERTS": str(certs / "ca.pem"),
                "NODE_OPTIONS": f'--require "{(ROOT / "tests/mcp_network.cjs").as_posix()}"',
                "HTTP_PROXY": "",
                "HTTPS_PROXY": "",
                "ALL_PROXY": "",
                "NO_PROXY": "*",
            }
        finally:
            gateway.terminate()
            gateway.wait(timeout=10)


@pytest.mark.sdk
@pytest.mark.parametrize("provider", list(PINS))
def test_official_mcp_package(provider: str, mcp_gateway: dict[str, str], tmp_path: Path) -> None:
    node = shutil.which("node")
    assert node
    package_root = ROOT / "docker/mcp" / provider
    env = {**mcp_gateway, "MCP_PROVIDER": provider, "MCP_PACKAGE_ROOT": str(package_root)}
    with (tmp_path / "mcp.log").open("w") as log:
        client = StdioClient([node, str(ROOT / "docker/mcp/launch.mjs")], env, log)
        try:
            initialized = client.call(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "emulators-contract", "version": "1.0.0"},
                },
            )
            client.send({"method": "notifications/initialized"})
            tools = client.call("tools/list")
            assert tools["tools"]
            assert not tools.get("nextCursor"), "Capture every page before updating the contract"
            contract = normalize_contract(provider, {"initialize": initialized, "tools": tools})
            contract_path = ROOT / "docker/mcp" / provider / "contract.json"
            if os.environ.get("EMULATORS_UPDATE_MCP_CONTRACTS") == "1":
                record_contract(provider, contract)
            assert contract == json.loads(contract_path.read_text(encoding="utf-8"))
            cases = {
                "notion": ("API-get-self", {}),
                "xero": ("list-contacts", {}),
                "twilio": ("TwilioApiV2010--ListMessage", {}),
            }
            name, arguments = cases[provider]
            result = client.call("tools/call", {"name": name, "arguments": arguments})
            assert not result.get("isError"), result
            assert result["content"], result
            text = "\n".join(item.get("text", "") for item in result["content"])
            assert any(expected in text.lower() for expected in ["halcyon", "messages", "contact"]), text[
                :300
            ]
            if provider == "notion":
                search = client.call(
                    "tools/call",
                    {
                        "name": "API-post-search",
                        "arguments": {"filter": {"value": "page", "property": "object"}, "page_size": 1},
                    },
                )
                page_id = json.loads(search["content"][0]["text"])["results"][0]["id"]
                update = client.call(
                    "tools/call",
                    {
                        "name": "API-patch-page",
                        "arguments": {"page_id": page_id, "icon": {"type": "emoji", "emoji": "📎"}},
                    },
                )
                assert not update.get("isError"), update
                fetched = client.call(
                    "tools/call", {"name": "API-retrieve-a-page", "arguments": {"page_id": page_id}}
                )
                assert json.loads(fetched["content"][0]["text"])["icon"]["emoji"] == "📎"
            elif provider == "xero":
                update = client.call(
                    "tools/call",
                    {
                        "name": "create-contact",
                        "arguments": {
                            "name": "Halcyon Advisory Group MCP",
                            "email": "mcp@halcyonadvisory.example",
                        },
                    },
                )
                assert not update.get("isError"), update
                fetched = client.call("tools/call", {"name": "list-contacts", "arguments": {}})
                assert "Halcyon Advisory Group MCP" in json.dumps(fetched)
            else:
                update = client.call(
                    "tools/call",
                    {
                        "name": "TwilioApiV2010--CreateMessage",
                        "arguments": {
                            "From": "+14165550188",
                            "To": "+14165550189",
                            "Body": "MCP contract round trip",
                        },
                    },
                )
                assert not update.get("isError"), update
                fetched = client.call("tools/call", {"name": "TwilioApiV2010--ListMessage", "arguments": {}})
                assert "MCP contract round trip" in json.dumps(fetched)
        finally:
            client.close()


def test_recorded_contracts_are_tied_to_packages() -> None:
    for provider, pin in PINS.items():
        folder = ROOT / "docker/mcp" / provider
        path = folder / "contract.json"
        assert path.is_file()
        raw_contract = path.read_text(encoding="utf-8")
        if provider == "twilio":
            assert TWILIO_SID_PLACEHOLDER in raw_contract
            assert not TWILIO_SID.search(raw_contract)
        contract = json.loads(raw_contract)
        assert contract["initialize"]["serverInfo"]["version"]
        metadata = json.loads((folder / "upstream.json").read_text())
        lock = json.loads((folder / "package-lock.json").read_text())
        assert canonical_hash(contract) == metadata["contract_sha256"]
        assert canonical_hash(lock) == metadata["package_lock_sha256"]
        assert metadata["server_info"] == contract["initialize"]["serverInfo"]
        assert metadata["tool_count"] == len(contract["tools"]["tools"])
        assert metadata["integrity"] == lock["packages"][f"node_modules/{pin['package']}"]["integrity"]
        assert len({tool["name"] for tool in contract["tools"]["tools"]}) == len(contract["tools"]["tools"])
        assert (
            pin["version"]
            == json.loads((folder / "package-lock.json").read_text())["packages"][
                f"node_modules/{pin['package']}"
            ]["version"]
        )
