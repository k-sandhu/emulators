"""Declarative topologies stay separate from provider startup and plugin discovery."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest

from emulators import cli, topologies
from emulators.topologies import ConnectorEdge, ProviderBinding, Topology, TopologyError

ROOT = Path(__file__).resolve().parents[2]
VALID = Topology(
    "sample",
    "Sample",
    (ProviderBinding("billing", "stripe"), ProviderBinding("chat", "slack")),
    (ConnectorEdge("billing", "chat", "invoice", "notification"),),
)


def test_discovery_never_loads_and_duplicate_names_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [
        EntryPoint("z", "bad.nonexistent:factory", topologies.GROUP),
        EntryPoint("a", "bad.nonexistent:factory", topologies.GROUP),
    ]
    monkeypatch.setattr(topologies.metadata, "entry_points", lambda **kwargs: entries)
    assert list(topologies.installed()) == ["a", "z"]
    with pytest.raises(TopologyError, match=r"cannot load topology 'a'.*ModuleNotFoundError"):
        topologies.load("a")
    entries.append(EntryPoint("a", "another.module:factory", topologies.GROUP))
    with pytest.raises(TopologyError, match="duplicate topology plugin name 'a'"):
        topologies.installed()


@pytest.mark.parametrize(
    ("descriptor", "error"),
    [
        ({}, "must return a Topology"),
        (replace(VALID, id="wrong"), "matching id"),
        (replace(VALID, providers=()), "at least one"),
        (
            replace(VALID, providers=(ProviderBinding("x", "stripe"), ProviderBinding("x", "slack"))),
            "duplicate role",
        ),
        (replace(VALID, providers=(ProviderBinding("x", "invented"),)), "unknown provider"),
        (
            replace(VALID, edges=(ConnectorEdge("billing", "absent", "event", "contract"),)),
            "missing endpoint",
        ),
        (replace(VALID, edges=(ConnectorEdge("billing", "chat", "", "contract"),)), "malformed connector"),
        (replace(VALID, providers=("stripe",)), "malformed provider"),
    ],
)
def test_invalid_descriptors(descriptor: Any, error: str) -> None:
    with pytest.raises(TopologyError, match=error):
        topologies.validate(descriptor, "sample")


def test_cli_defaults_conflict_and_environment(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["serve", "--providers", "slack", "--topology", "sample"])
    monkeypatch.setenv("EMULATORS_PROVIDERS", "stripe")
    import emulators.core.hub

    captured: list[Any] = []
    monkeypatch.setattr(emulators.core.hub, "EmulatorHub", lambda **kwargs: captured.append(kwargs) or kwargs)
    real_load = topologies.load
    monkeypatch.setattr(topologies, "load", lambda _: VALID)
    cli._hub(parser.parse_args(["serve"]))
    assert captured[-1]["providers"] is None  # Hub consumes the existing environment fallback.
    cli._hub(parser.parse_args(["serve", "--topology", "sample"]))
    assert captured[-1]["providers"] == ["stripe", "slack"]
    cli._hub(parser.parse_args(["serve", "--providers", "zoom"]))
    assert captured[-1]["providers"] == ["zoom"]
    monkeypatch.setattr(topologies, "installed", lambda: {})
    monkeypatch.setattr(topologies, "load", real_load)
    assert cli.main(["topologies"]) == 0
    assert capsys.readouterr().out == ""
    assert cli.main(["topologies", "missing", "--json"]) == 2
    assert "unknown topology 'missing'" in capsys.readouterr().err


def test_default_hub_uses_environment_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_PROVIDERS", "stripe")
    hub = cli._hub(cli.build_parser().parse_args(["serve"]))
    assert list(hub.providers) == ["stripe"]


def test_multiple_roles_start_one_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    topology = Topology(
        "sample",
        "Sample",
        (ProviderBinding("meeting", "microsoft"), ProviderBinding("files", "microsoft")),
        (ConnectorEdge("meeting", "files", "transcript ready", "archive"),),
    )
    monkeypatch.setattr(topologies, "load", lambda _: topologies.validate(topology, "sample"))
    hub = cli._hub(cli.build_parser().parse_args(["serve", "--topology", "sample"]))
    assert list(hub.providers) == ["microsoft"]


def test_reference_wheel_install_and_selection(tmp_path: Path) -> None:
    wheel_dir, target = tmp_path / "dist", tmp_path / "site"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env.pop("EMULATORS_PROVIDERS", None)
    before = subprocess.run(
        [sys.executable, "-S", "-m", "emulators", "topologies"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "regional-freight" not in before.stdout.splitlines()
    subprocess.run(
        [
            "uv",
            "build",
            "--wheel",
            "--offline",
            str(ROOT / "topology-plugins/reference"),
            "--out-dir",
            str(wheel_dir),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(wheel_dir.glob("*.whl"))
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--python",
            sys.executable,
            "--target",
            str(target),
            str(wheel),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    env["PYTHONPATH"] = os.pathsep.join([str(target), str(ROOT / "src")])

    def command(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "emulators", *args],
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    assert command("topologies").stdout.splitlines() == [
        "b2b-saas",
        "microsoft-advisory",
        "professional-services",
        "regional-freight",
    ]
    probe = (
        "import sys; from emulators.cli import main; main(['topologies']); "
        "assert 'emulators_reference_topologies' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, env=env, check=True, capture_output=True)
    sets = {
        "professional-services": ["zoom", "google", "slack"],
        "regional-freight": ["airtable", "google", "twilio", "quickbooks"],
        "b2b-saas": ["stripe", "hubspot", "xero", "slack"],
        "microsoft-advisory": ["microsoft", "microsoft", "microsoft"],
    }
    for name, providers in sets.items():
        descriptor = json.loads(command("topologies", name, "--json").stdout)
        assert [b["provider"] for b in descriptor["providers"]] == providers
    # _hub is the exact construction path used by serve and validates the selected graph.
    script = (
        "import json,sys; from emulators.cli import build_parser,_hub; "
        "a=build_parser().parse_args(['serve','--topology',sys.argv[1]]); "
        "print(json.dumps(list(_hub(a).providers)))"
    )
    for name in ("professional-services", "b2b-saas", "microsoft-advisory"):
        result = subprocess.run(
            [sys.executable, "-c", script, name],
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        assert json.loads(result.stdout) == list(dict.fromkeys(sets[name]))
