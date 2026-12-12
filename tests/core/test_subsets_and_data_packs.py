"""Tests for subset profiles, standalone subset packaging, seed modes, data packs, and import/export."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.core.profiles import PROFILES, expand_provider_selection
from emulators.core.subset import build_subset_package


def test_profile_expansion_and_validation() -> None:
    expanded = expand_provider_selection(["@warehouse", "sftp", "shipbob"])
    assert expanded == ["shipbob", "cin7", "shopify", "sftp"]

    via_profiles = expand_provider_selection(profiles=["healthcare", "storage"])
    assert via_profiles is not None
    assert {"lis", "benchling", "epic", "filesystem", "sftp", "s3"}.issubset(set(via_profiles))
    assert "operations" in PROFILES

    with pytest.raises(ValueError, match="unknown profile"):
        expand_provider_selection(["@nonexistent"])


def test_standalone_subset_package_builder(tmp_path: Path) -> None:
    out_dir = tmp_path / "emulators-storage-subset"
    info = build_subset_package(
        providers=["sftp", "s3"],
        output_dir=out_dir,
        package_name="emulators-storage",
    )
    assert info["providers"] == ["sftp", "s3"]
    assert info["included_private_helpers"] == ["_vfs"]
    assert (out_dir / "pyproject.toml").is_file()
    assert 'name = "emulators-storage"' in (out_dir / "pyproject.toml").read_text(encoding="utf-8")

    prov_dir = out_dir / "src" / "emulators" / "providers"
    present = sorted(p.name for p in prov_dir.iterdir() if p.is_dir())
    assert present == ["_vfs", "s3", "sftp"]
    assert (out_dir / "src" / "emulators" / "core" / "hub.py").is_file()
    assert (out_dir / "src" / "emulators" / "mcp" / "protocol.py").is_file()


@pytest.mark.asyncio
async def test_seed_modes_full_minimal_and_empty() -> None:
    hub_full = EmulatorHub(providers=["easypost"], anchor="2026-10-16", seed_mode="full")
    hub_min = EmulatorHub(providers=["easypost"], anchor="2026-10-16", seed_mode="minimal")
    hub_empty = EmulatorHub(providers=["easypost"], anchor="2026-10-16", seed_mode="empty")

    full_n = len(hub_full.context("easypost").store["trackers"])
    min_n = len(hub_min.context("easypost").store["trackers"])
    empty_n = len(hub_empty.context("easypost").store["trackers"])

    assert full_n == 24
    assert 1 <= min_n <= 5
    assert empty_n == 0


@pytest.mark.asyncio
async def test_builtin_data_pack_and_user_file_import_export(tmp_path: Path) -> None:
    # 1. Start with built-in optional data pack overlaid onto LIS
    hub = EmulatorHub(
        providers=["lis"],
        anchor="2026-10-16",
        data_packs=["clinical-stat-surge"],
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        r = await client.get(
            "https://api.lis.halcyonadvisory.example/v1/orders/ord-pack-stat-001",
            headers={"X-API-Key": "lis_test_local"},
        )
        assert r.status_code == 200
        assert r.json()["accession_number"] == "ACC-PACK-900001"

        # Export current state as a reusable JSON data pack
        exported = (await client.get("https://api.lis.halcyonadvisory.example/_emulator/seed/export")).json()
        assert exported["provider"] == "lis"
        assert "orders" in exported["collections"]

        # Import a custom record via HTTP control plane
        custom = {
            "collections": {
                "accounts": [
                    {
                        "id": "c-custom-999",
                        "account_number": "ACCT-9999",
                        "name": "Custom Clinic Partner",
                        "legal_name": "Custom Clinic LLC",
                        "status": "active",
                        "address": "1 Main St",
                        "phone": "+14165550199",
                        "primary_contact_id": "p001",
                        "owner_id": "p001",
                    }
                ]
            }
        }
        imp = await client.post(
            "https://api.lis.halcyonadvisory.example/_emulator/seed/import",
            json=custom,
        )
        assert imp.status_code == 200
        assert imp.json()["imported"]["accounts"] == 1
        assert hub.context("lis").store["accounts"].get("c-custom-999") is not None

        # Reset restores the data-pack-enhanced snapshot (pack stays, runtime import clears)
        await client.post("https://api.lis.halcyonadvisory.example/_emulator/reset")
        assert hub.context("lis").store["accounts"].get("c-custom-999") is None
        assert hub.context("lis").store["orders"].get("ord-pack-stat-001") is not None

    # 2. Load a user JSON data file onto an EMPTY hub!
    user_pack_file = tmp_path / "custom-pack.json"
    user_pack_file.write_text(
        json.dumps(
            {
                "providers": {
                    "easypost": {
                        "collections": {
                            "trackers": [
                                {
                                    "id": "trk_custom_001",
                                    "object": "Tracker",
                                    "mode": "test",
                                    "tracking_code": "EZCUSTOM0001",
                                    "carrier": "UPS",
                                    "status": "in_transit",
                                    "status_detail": "in_transit",
                                    "created_at": "2026-10-16T00:00:00Z",
                                    "updated_at": "2026-10-16T00:00:00Z",
                                    "tracking_details": [],
                                    "delivery_evidence": [],
                                    "fees": [],
                                    "carrier_detail": None,
                                    "shipment_id": None,
                                    "signed_by": None,
                                    "weight": None,
                                    "est_delivery_date": None,
                                    "public_url": None,
                                }
                            ],
                            "_owners": [
                                {
                                    "id": "trk_custom_001",
                                    "kind": "tracker",
                                    "account": "test",
                                    "is_return": False,
                                }
                            ],
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    hub_custom = EmulatorHub(
        providers=["easypost"],
        anchor="2026-10-16",
        seed_mode="empty",
        data_files=[user_pack_file],
    )
    async with httpx.AsyncClient(transport=hub_custom.async_transport()) as client:
        rows = (await client.get("https://api.easypost.com/v2/trackers", auth=("EZTK_local", ""))).json()[
            "trackers"
        ]
        assert [t["tracking_code"] for t in rows] == ["EZCUSTOM0001"]
