"""Tests for the procedural Emulators Workbench UI and runtime introspection API."""

from __future__ import annotations

import json

import httpx
import pytest

from emulators.core.hub import EmulatorHub, discover_providers
from emulators.core.introspect import sniff_blob


@pytest.fixture(scope="module")
def ui_hub() -> EmulatorHub:
    return EmulatorHub(
        providers=[
            "github",
            "stripe",
            "slack",
            "salesforce",
            "filesystem",
            "epic",
            "linear",
            "lis",
            "bamboohr",
            "greenhouse",
            "gusto",
        ],
        seed_mode="minimal",
        anchor="2026-10-16",
    )


@pytest.fixture
async def client(ui_hub: EmulatorHub) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=ui_hub.gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:44080") as cli:
        yield cli


async def test_ui_shell_and_static_assets(client: httpx.AsyncClient) -> None:
    r = await client.get("/_emulator/ui")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Emulators Workbench" in r.text

    css = await client.get("/_emulator/ui/assets/styles.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]

    js = await client.get("/_emulator/ui/assets/app.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]

    # Only exact names of packaged assets are valid on all host platforms.
    for name in ("..%2Fhub.py", "..%5Chub.py", "dir%5Capp.js", "does-not-exist.js"):
        missing = await client.get(f"/_emulator/ui/assets/{name}")
        assert missing.status_code == 404


async def test_overview_world_and_cross_provider_search(
    client: httpx.AsyncClient, ui_hub: EmulatorHub
) -> None:
    ov = (await client.get("/_emulator/ui/api/overview")).json()
    assert ov["totals"]["providers"] == 11
    discovered = set(discover_providers())
    assert ov["totals"]["discovered_providers"] == len(discovered)
    assert set(ov["totals"]["unloaded_providers"]) == discovered - set(ui_hub.providers)
    assert "ecosystem" in ov
    assert "halcyon" in ov["ecosystem"]["installed_data_plugins"]
    assert ov["totals"]["records"] > 0
    assert ov["totals"]["mcp_servers"] == 11
    assert ov["totals"]["mcp_tools"] > 80
    prov_names = {p["name"] for p in ov["providers"]}
    assert prov_names == {
        "github",
        "stripe",
        "slack",
        "salesforce",
        "filesystem",
        "epic",
        "linear",
        "lis",
        "bamboohr",
        "greenhouse",
        "gusto",
    }

    world = (await client.get("/_emulator/ui/api/world")).json()
    assert world["org"]["name"] == "Halcyon Advisory Group"
    assert world["sections"]["people"] > 10

    people_sec = (
        await client.get("/_emulator/ui/api/world", params={"section": "people", "q": "maya"})
    ).json()
    assert people_sec["filtered"] >= 1
    assert any("maya" in item["email"].lower() for item in people_sec["items"])

    picker = (await client.get("/_emulator/ui/api/world/people")).json()
    assert len(picker["people"]) > 10

    trace = (await client.get("/_emulator/ui/api/search", params={"q": "halcyon"})).json()
    assert trace["total_hits"] > 0
    assert len(trace["world_hits"]) > 0
    assert len(trace["provider_hits"]) >= 2


async def test_blueprints_across_diverse_provider_architectures(client: httpx.AsyncClient) -> None:
    # 1. Explicit FastAPI routes + board/timeline/directory + MCP + docs
    gh = (await client.get("/_emulator/ui/api/providers/github/blueprint")).json()
    assert gh["implementation"]["route_count"] >= 50
    assert gh["mcp"]["available"] is True
    assert gh["mcp"]["matchesOfficial"] is True
    assert len(gh["mcp"]["tools"]) >= 10
    assert len(gh["data_model"]["relations"]) > 0
    # Identity aliases (e.g. gh_id == id) must never appear as bogus self-referential FKs
    assert not any(r["self_ref"] and r["field"] == "gh_id" for r in gh["data_model"]["relations"])
    assert gh["implementation"]["docs"]["available"] is True
    assert len(gh["implementation"]["modules"]) >= 3
    issues_spec = next(c for c in gh["data_model"]["collections"] if c["name"] == "issues")
    assert issues_spec["default_view"] == "board"
    assert "board" in issues_spec["supported_views"]
    assert "table" in issues_spec["supported_views"]

    # 2. _IncludedRouter provider (filesystem) must expand all REST + WebDAV routes
    fs = (await client.get("/_emulator/ui/api/providers/filesystem/blueprint")).json()
    assert fs["implementation"]["route_count"] >= 30

    # 3. Dynamic catch-all dispatcher (stripe) surfaces documented endpoints + FK relations
    st = (await client.get("/_emulator/ui/api/providers/stripe/blueprint")).json()
    assert st["implementation"]["route_count"] >= 5
    assert len(st["implementation"]["docs"]["documented_endpoints"]) >= 20
    assert len(st["data_model"]["relations"]) >= 5

    # 4. Slack overrides info()["actions"] as dict; blueprint normalizes to structured list
    sl = (await client.get("/_emulator/ui/api/providers/slack/blueprint")).json()
    assert isinstance(sl["implementation"]["actions"], list)
    assert len(sl["implementation"]["actions"]) >= 10

    # 5. Salesforce uses capitalized Id primary key and self-referential hierarchy
    sf = (await client.get("/_emulator/ui/api/providers/salesforce/blueprint")).json()
    acct = next(c for c in sf["data_model"]["collections"] if c["name"] == "Account")
    assert acct["id_field"] == "Id"
    assert len(sf["data_model"]["relations"]) >= 10

    # 6. Epic FHIR references + Binary blob detection
    ep = (await client.get("/_emulator/ui/api/providers/epic/blueprint")).json()
    binary_spec = next(c for c in ep["data_model"]["collections"] if c["name"] == "Binary")
    assert binary_spec["blob_fields"]

    # 7. Linear GraphQL
    ln = (await client.get("/_emulator/ui/api/providers/linear/blueprint")).json()
    assert any(r["path"] == "/graphql" for r in ln["implementation"]["routes"])

    # 8. HR & ATS providers (BambooHR, Greenhouse, Gusto) procedurally synthesize schemas, FKs, and MCP tools
    for hr_prov in ("bamboohr", "greenhouse", "gusto"):
        hr_bp = (await client.get(f"/_emulator/ui/api/providers/{hr_prov}/blueprint")).json()
        assert hr_bp["provider"]["category"] == "HR, Recruiting & Payroll"
        assert hr_bp["implementation"]["route_count"] >= 15
        assert hr_bp["mcp"]["available"] is True
        assert len(hr_bp["mcp"]["tools"]) >= 12
        assert len(hr_bp["data_model"]["relations"]) >= 3

    # Unknown provider returns 404
    assert (await client.get("/_emulator/ui/api/providers/nope/blueprint")).status_code == 404


async def test_collection_query_record_detail_links_blobs_and_crud(client: httpx.AsyncClient) -> None:
    # Query Stripe charges with sort and pagination
    charges = (
        await client.get("/_emulator/ui/api/providers/stripe/collections/charges", params={"limit": 3})
    ).json()
    assert charges["total"] >= 1
    assert len(charges["items"]) <= 3

    # Query Stripe customers and inspect one customer's inbound backlinks
    custs = (await client.get("/_emulator/ui/api/providers/stripe/collections/customers")).json()
    first_cust_key = custs["items"][0]["key"]
    detail = (
        await client.get(
            "/_emulator/ui/api/providers/stripe/collections/customers/record",
            params={"key": first_cust_key},
        )
    ).json()
    assert detail["key"] == first_cust_key
    assert isinstance(detail["links_in"], list)

    # Facet filtering on GitHub issues
    gh_issues = (
        await client.get(
            "/_emulator/ui/api/providers/github/collections/issues",
            params={"filters": json.dumps({"state": "open"})},
        )
    ).json()
    assert all(item["record"]["state"] == "open" for item in gh_issues["items"])

    # Blob preview from Epic Binary collection
    bins = (await client.get("/_emulator/ui/api/providers/epic/collections/Binary")).json()
    assert bins["items"]
    bin_key = bins["items"][0]["key"]
    bin_detail = (
        await client.get(
            "/_emulator/ui/api/providers/epic/collections/Binary/record",
            params={"key": bin_key},
        )
    ).json()
    assert bin_detail["blobs"]
    sha = bin_detail["blobs"][0]["sha256"]
    blob_resp = await client.get(f"/_emulator/ui/api/providers/epic/blobs/{sha}")
    assert blob_resp.status_code == 200
    assert len(blob_resp.content) > 0
    dl_resp = await client.get(f"/_emulator/ui/api/providers/epic/blobs/{sha}", params={"download": "1"})
    assert "attachment" in dl_resp.headers.get("content-disposition", "")

    # CRUD on Salesforce (non-standard 'Id' key!)
    created = (
        await client.put(
            "/_emulator/ui/api/providers/salesforce/collections/Account/record",
            json={"key": "001UI_TEST_001", "record": {"Id": "001UI_TEST_001", "Name": "UI Test Corp"}},
        )
    ).json()
    assert created["key"] == "001UI_TEST_001"

    fetched = await client.get(
        "/_emulator/ui/api/providers/salesforce/collections/Account/record",
        params={"key": "001UI_TEST_001"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["record"]["Name"] == "UI Test Corp"

    deleted = (
        await client.delete(
            "/_emulator/ui/api/providers/salesforce/collections/Account/record",
            params={"key": "001UI_TEST_001"},
        )
    ).json()
    assert deleted["deleted"] is True


async def test_source_viewer_security_and_playground_traffic(client: httpx.AsyncClient) -> None:
    gh = (await client.get("/_emulator/ui/api/providers/github/blueprint")).json()
    first_route = next(r for r in gh["implementation"]["routes"] if r["source_file"])
    src = await client.get(
        "/_emulator/ui/api/source",
        params={"file": first_route["source_file"], "line": first_route["source_line"]},
    )
    assert src.status_code == 200
    src_data = src.json()
    assert src_data["focus_line"] == first_route["source_line"]
    assert len(src_data["lines"]) >= 10

    # Block reading outside src/emulators/
    denied = await client.get("/_emulator/ui/api/source", params={"file": "../pyproject.toml"})
    assert denied.status_code == 403

    # Execute a live authenticated GitHub request through the Playground (host mode)
    pg = await client.post(
        "/_emulator/ui/api/providers/github/playground",
        json={
            "method": "GET",
            "path": "/user",
            "mode": "host",
            "host": "api.github.com",
            "auth_mode": "mint_user",
            "auth_user": "p001",
        },
    )
    assert pg.status_code == 200
    pg_data = pg.json()
    assert pg_data["status"] == 200
    assert pg_data["body_kind"] == "json"
    assert pg_data["body"]["login"] == "eleanor-whitfield"
    assert pg_data["request"]["minted_token_used"] is True

    # Also test prefix routing mode
    pg_prefix = await client.post(
        "/_emulator/ui/api/providers/github/playground",
        json={
            "method": "GET",
            "path": "/orgs/halcyonadvisory",
            "mode": "prefix",
            "auth_mode": "mint_user",
            "auth_user": "p001",
        },
    )
    assert pg_prefix.status_code == 200
    assert pg_prefix.json()["status"] == 200

    # Verify the playground call was captured in aggregated global traffic
    traffic = (await client.get("/_emulator/ui/api/traffic", params={"provider": "github"})).json()
    assert traffic["count"] >= 1
    assert any(r["path"] == "/user" and r["status"] == 200 for r in traffic["requests"])

    # Apply a built-in data pack through the UI API
    pack = await client.post("/_emulator/ui/api/data-packs/clinical-stat-surge/apply")
    assert pack.status_code == 200
    assert "lis" in pack.json()["providers"]


def test_blob_sniffing_magic_bytes() -> None:
    assert sniff_blob(b"%PDF-1.7\n")[1] == "pdf"
    assert sniff_blob(b"\x89PNG\r\n\x1a\n")[1] == "image"
    assert sniff_blob(b'{"hello": "world"}')[0].startswith("application/json")
    assert sniff_blob(b"WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHi")[0].startswith("text/vtt")
