"""Selected stacks must not publish, advertise, or start unselected services."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gen_compose", ROOT / "scripts/gen_compose.py")
assert SPEC and SPEC.loader
generator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generator)


def test_selected_gateway_only() -> None:
    config = generator.compose(["slack", "stripe"])
    service = config["services"]["emulators"]
    assert set(config["services"]) == {"emulators"}
    assert service["environment"]["EMULATORS_PROVIDERS"] == "slack,stripe"
    assert service["command"] == ["serve", "--no-provider-ports"]
    assert len(service["ports"]) == 2
    assert all(port.startswith("127.0.0.1:") for port in service["ports"])
    aliases = service["networks"]["vendors"]["aliases"]
    assert "api.stripe.com" in aliases and "slack.com" in aliases
    assert "graph.microsoft.com" not in aliases and "api.notion.com" not in aliases


def test_no_published_ports_and_no_tls() -> None:
    config = generator.compose(["stripe"], publish="none", https=False)
    service = config["services"]["emulators"]
    assert "ports" not in service and "expose" not in service
    assert "volumes" not in config and "volumes" not in service
    assert service["environment"]["EMULATORS_HTTPS_PORT"] == "0"
    assert service["environment"]["EMULATORS_PROVIDER_PORTS"] == "0"


def test_opt_in_provider_ports_only_selected() -> None:
    service = generator.compose(["stripe"], publish="providers")["services"]["emulators"]
    assert service["command"] == ["serve", "--provider-ports"]
    assert service["ports"][-1] == "127.0.0.1:44110:44110"
    assert len(service["ports"]) == 3


def test_mcp_is_optional_isolated_and_selects_its_own_api() -> None:
    config = generator.compose(mcp=["notion"], publish="none")
    assert set(config["services"]) == {"emulators", "mcp-notion"}
    assert config["services"]["emulators"]["environment"]["EMULATORS_PROVIDERS"] == "notion"
    assert config["networks"]["vendors"]["internal"] is True
    mcp = config["services"]["mcp-notion"]
    assert mcp["profiles"] == ["mcp"] and "ports" not in mcp
    assert mcp["volumes"] == ["certs:/certs:ro"]


@pytest.mark.parametrize(
    "options",
    [{"selected": []}, {"selected": ["typo"]}, {"mcp": ["stripe"]}, {"mcp": ["notion"], "https": False}],
)
def test_bad_selection_fails_closed(options: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        generator.compose(**options)


@pytest.mark.parametrize("value", ["", "stripe,", ",stripe", "stripe,,slack", " "])
def test_empty_provider_names_are_rejected(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        generator.names(value)


def test_generation_from_another_directory(tmp_path: Path) -> None:
    output = tmp_path / "selected.json"
    clients = tmp_path / "mcp.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/gen_compose.py"),
            "--mcp",
            "xero",
            "--publish",
            "none",
            "--output",
            str(output),
            "--mcp-client-config",
            str(clients),
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    config = json.loads(output.read_text())
    assert Path(config["services"]["emulators"]["build"]["context"]) == ROOT
    command = json.loads(clients.read_text())["mcpServers"]["xero"]
    assert command["command"] == "docker"
    assert str(output) in command["args"] and command["args"][-1] == "mcp-xero"


async def test_disabled_services_are_not_routable(make_hub) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_hub("stripe").gateway)) as client:
        health = (await client.get("http://localhost/_emulator/health")).json()
        assert health["providers"] == ["stripe"]
        assert (await client.get("https://graph.microsoft.com/v1.0/me")).status_code == 404
        assert (await client.get("http://localhost/microsoft/v1.0/me")).status_code == 404


def test_package_locks_pin_upstream_and_dependencies() -> None:
    pins = json.loads((ROOT / "docker/mcp/servers.json").read_text())
    for name, pin in pins.items():
        lock = json.loads((ROOT / f"docker/mcp/{name}/package-lock.json").read_text())
        assert lock["packages"][""]["dependencies"][pin["package"]] == pin["version"]
        package = lock["packages"][f"node_modules/{pin['package']}"]
        assert package["version"] == pin["version"]
        assert package["integrity"].startswith("sha512-")
        assert all(p.get("integrity") for key, p in lock["packages"].items() if key)


def test_default_compose_and_release_check() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts/gen_compose.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr

    rel = subprocess.run(
        [sys.executable, str(ROOT / "scripts/release.py"), "check", f"v{generator._project_version()}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert rel.returncode == 0, rel.stderr
    assert f"version={generator._project_version()}" in rel.stdout
