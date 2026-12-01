"""Optional packs are lazy, deterministic and project through existing providers."""

from __future__ import annotations

import hashlib
import importlib
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from emulators import cli
from emulators.cli import main
from emulators.core import data_plugins
from emulators.core.data_plugins import DataPluginError, list_data_plugins, load_world
from emulators.core.hub import EmulatorHub
from emulators.world.generator import build_world

ROOT = Path(__file__).resolve().parents[2]
ANCHOR = datetime(2026, 10, 16, 9, tzinfo=UTC)


class Entry:
    def __init__(self, name: str, value: str, factory: Any) -> None:
        self.name, self.value, self.factory = name, value, factory
        self.loads = 0

    def load(self) -> Any:
        self.loads += 1
        return self.factory


@pytest.fixture
def packs(monkeypatch: pytest.MonkeyPatch) -> list[Entry]:
    monkeypatch.syspath_prepend(str(ROOT / "data-plugins/logistics/src"))
    monkeypatch.syspath_prepend(str(ROOT / "data-plugins/b2b-saas/src"))
    logistics = importlib.import_module("emulators_data_logistics")
    saas = importlib.import_module("emulators_data_b2b_saas")
    entries = [
        Entry("logistics", "logistics:build", logistics.build),
        Entry("b2b-saas", "saas:build", saas.build),
    ]
    monkeypatch.setattr(data_plugins.metadata, "entry_points", lambda **_: entries)
    return entries


def digest(world: Any) -> str:
    data = asdict(world)
    data.pop("_index")
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def test_discovery_is_sorted_and_lazy(packs: list[Entry]) -> None:
    assert list_data_plugins() == ["b2b-saas", "halcyon", "logistics"]
    assert [entry.loads for entry in packs] == [0, 0]
    load_world("logistics", "seed", ANCHOR)
    assert [entry.loads for entry in packs] == [1, 0]


def test_unknown_duplicate_reserved_and_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [Entry("broken", "bad", lambda seed, anchor: {}), Entry("notcallable", "bad", 1)]
    monkeypatch.setattr(data_plugins.metadata, "entry_points", lambda **_: entries)
    with pytest.raises(DataPluginError, match=r"unknown.*available.*halcyon"):
        load_world("missing", "seed", ANCHOR)
    with pytest.raises(DataPluginError, match="returned dict, expected World"):
        load_world("broken", "seed", ANCHOR)
    with pytest.raises(DataPluginError, match="not callable"):
        load_world("notcallable", "seed", ANCHOR)
    entries.append(Entry("broken", "other", None))
    with pytest.raises(DataPluginError, match=r"duplicate.*broken"):
        list_data_plugins()
    entries[:] = [Entry("halcyon", "override", None)]
    with pytest.raises(DataPluginError, match=r"reserved.*halcyon"):
        list_data_plugins()


def test_default_unchanged_and_plugins_isolated(packs: list[Entry], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMULATORS_DATA_PLUGIN", raising=False)
    builtin = build_world("golden", ANCHOR)
    assert load_world("halcyon", "golden", ANCHOR) is builtin
    assert EmulatorHub(providers=["google"], seed="golden", anchor="2026-10-16").world is builtin
    before = digest(builtin)
    worlds = [load_world(name, "golden", ANCHOR) for name in ("logistics", "b2b-saas")]
    assert [world.org.name for world in worlds] == ["Northstar Freight Network", "Orbit Workflow Cloud"]
    assert len({before, *(digest(world) for world in worlds)}) == 3
    assert digest(worlds[0]) == digest(load_world("logistics", "golden", ANCHOR))
    assert digest(builtin) == before
    assert len({builtin.org.microsoft_tenant_id, *(world.org.microsoft_tenant_id for world in worlds)}) == 3
    for world in worlds:
        assert all(client.domain.endswith(".example") for client in world.clients)
        assert all(world.client(invoice.client_id) for invoice in world.invoices)
        assert all(world.engagement(doc.engagement_id) for doc in world.documents if doc.engagement_id)
        assert any(
            world.org.name != builtin.org.name and world.client(d.client_id).name in d.paragraphs[0]
            for d in world.documents
            if d.client_id
        )
        assert any(world.client(m.client_id).name in m.title for m in world.meetings if m.client_id)


def test_utc_anchor_and_explicit_env_precedence(
    packs: list[Entry], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    received: list[datetime] = []
    packs[0].factory = lambda seed, anchor: (received.append(anchor), build_world(seed, anchor))[1]
    offset = datetime(2026, 10, 15, 20, tzinfo=timezone(timedelta(hours=-5)))
    load_world("logistics", "seed", offset)
    assert received[0].tzinfo == UTC and received[0].hour == 1
    monkeypatch.setenv("EMULATORS_DATA_PLUGIN", "logistics")
    assert EmulatorHub(providers=["google"], anchor="2026-10-16").data_plugin == "logistics"
    assert (
        EmulatorHub(providers=["google"], data_plugin="halcyon", anchor="2026-10-16").world.org.name
        == "Halcyon Advisory Group"
    )
    assert main(["world", "--anchor", "2026-10-16", "--data-plugin", "b2b-saas"]) == 0
    assert "Orbit Workflow Cloud" in capsys.readouterr().out
    assert main(["data-plugins"]) == 0
    assert capsys.readouterr().out.splitlines() == ["b2b-saas", "halcyon", "logistics"]
    assert main(["world", "--data-plugin", "missing"]) == 2
    assert "unknown data plugin" in capsys.readouterr().err


def test_serve_and_info_forward_data_plugin(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    from types import SimpleNamespace

    import emulators.core.hub as hub_module

    calls: list[dict[str, Any]] = []

    def fake_hub(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(contexts={})

    monkeypatch.setattr(hub_module, "EmulatorHub", fake_hub)
    args = cli.build_parser().parse_args(["serve", "--data-plugin", "logistics"])
    cli._hub(args)
    assert calls[-1]["data_plugin"] == "logistics"
    assert main(["info", "google", "--data-plugin", "b2b-saas"]) == 0
    assert calls[-1]["data_plugin"] == "b2b-saas"
    assert json.loads(capsys.readouterr().out) == {}


def test_request_ids_are_stable_and_pack_isolated(packs: list[Entry]) -> None:
    def minted(plugin: str) -> str:
        hub = EmulatorHub(providers=["google"], data_plugin=plugin, seed="ids", anchor="2026-10-16")
        return hub.context("google").ids.hex()

    assert minted("logistics") == minted("logistics")
    assert len({minted("halcyon"), minted("logistics"), minted("b2b-saas")}) == 3


@pytest.mark.parametrize("name", ["logistics", "b2b-saas"])
async def test_provider_reads_and_reset(packs: list[Entry], name: str) -> None:
    hub = EmulatorHub(providers=["google", "quickbooks"], data_plugin=name, anchor="2026-10-16")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        google = "https://admin.googleapis.com"
        token = (await client.post(google + "/_emulator/tokens", json={"user": "p035"})).json()[
            "access_token"
        ]
        auth = {"Authorization": f"Bearer {token}"}
        response = await client.get(
            google + "/admin/directory/v1/users", params={"customer": "my_customer"}, headers=auth
        )
        assert response.status_code == 200, response.text
        assert response.json()["users"][0]["primaryEmail"].endswith("@" + hub.world.org.domain)
        created = await client.post(
            google + "/admin/directory/v1/users",
            headers=auth,
            json={
                "primaryEmail": "reset.check@" + hub.world.org.domain,
                "password": "fictional-only",
                "name": {"givenName": "Reset", "familyName": "Check"},
            },
        )
        assert created.status_code == 200, created.text
        user_id = created.json()["id"]
        await client.post(google + "/_emulator/reset")
        token = (await client.post(google + "/_emulator/tokens", json={"user": "p035"})).json()[
            "access_token"
        ]
        assert (
            await client.get(
                google + "/admin/directory/v1/users/" + user_id, headers={"Authorization": f"Bearer {token}"}
            )
        ).status_code == 404
        qhost = "https://sandbox-quickbooks.api.intuit.com"
        token = (await client.post(qhost + "/_emulator/tokens", json={"app_only": True})).json()[
            "access_token"
        ]
        auth = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        realm = hub.world.org.quickbooks_realm_id
        url = f"{qhost}/v3/company/{realm}/companyinfo/{realm}"
        response = await client.get(url, headers=auth)
        assert response.status_code == 200, response.text
        assert response.json()["CompanyInfo"]["CompanyName"] == hub.world.org.name
        query = await client.get(
            f"{qhost}/v3/company/{realm}/query",
            headers=auth,
            params={"query": "SELECT * FROM Customer MAXRESULTS 100"},
        )
        assert query.status_code == 200, query.text
        assert any(
            customer["DisplayName"] == hub.world.clients[0].name
            for customer in query.json()["QueryResponse"]["Customer"]
        )
        original = response.json()["CompanyInfo"]
        await client.post(qhost + "/_emulator/reset")
        token = (await client.post(qhost + "/_emulator/tokens", json={"app_only": True})).json()[
            "access_token"
        ]
        auth["Authorization"] = f"Bearer {token}"
        assert (await client.get(url, headers=auth)).json()["CompanyInfo"] == original
