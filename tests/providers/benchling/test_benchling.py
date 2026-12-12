"""Comprehensive HTTP contract tests for the Benchling LIMS REST API v2 emulator."""

from __future__ import annotations

import hmac
import json
import time
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

BASE = "https://api.benchling.com"
TENANT_BASE = "https://halcyonadvisory.benchling.com"
API_AUTH = ("sk_benchling_local", "")


# ---------------------------------------------------------------------------
# 1. Auth, OAuth 2.0, Wildcard Hosts & RBAC
# ---------------------------------------------------------------------------


async def test_auth_and_oauth_token_flows(make_client: Any) -> None:
    async with make_client("benchling") as c:
        # Missing auth -> 401 with Benchling error envelope
        r = await c.get(f"{BASE}/api/v2/projects")
        assert r.status_code == 401
        err = r.json()["error"]
        assert err["type"] == "authentication_error"
        assert "message" in err and "userMessage" in err

        # Wrong API key or non-empty password -> 401
        assert (await c.get(f"{BASE}/api/v2/projects", auth=("wrong_key", ""))).status_code == 401
        assert (
            await c.get(f"{BASE}/api/v2/projects", auth=("sk_benchling_local", "nonempty"))
        ).status_code == 401

        # Valid HTTP Basic API key works on api.benchling.com and tenant wildcard host
        r = await c.get(f"{BASE}/api/v2/projects", auth=API_AUTH)
        assert r.status_code == 200
        assert len(r.json()["projects"]) >= 5

        r_tenant = await c.get(f"{TENANT_BASE}/api/v2/projects", auth=API_AUTH)
        assert r_tenant.status_code == 200
        assert len(r_tenant.json()["projects"]) == len(r.json()["projects"])

        r_wild = await c.get("https://lab-sandbox.benchling.com/api/v2/projects", auth=API_AUTH)
        assert r_wild.status_code == 200

        # OAuth 2.0 client_credentials (form-encoded)
        bad_grant = await c.post(
            f"{BASE}/api/v2/token",
            data={"grant_type": "password", "client_id": "cli", "client_secret": "sec"},
        )
        assert bad_grant.status_code == 400
        assert bad_grant.json()["error"] == "unsupported_grant_type"

        tok_resp = await c.post(
            f"{BASE}/api/v2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "benchling-sdk",
                "client_secret": "secret",
            },
        )
        assert tok_resp.status_code == 200
        tok_data = tok_resp.json()
        assert tok_data["token_type"] == "Bearer"
        assert tok_data["access_token"].startswith("bch_")
        r_oauth = await c.get(f"{BASE}/api/v2/projects", headers=bearer(tok_data["access_token"]))
        assert r_oauth.status_code == 200

        # Expired control-plane token -> 401
        expired = await mint(c, BASE, expires_in=0)
        assert (await c.get(f"{BASE}/api/v2/projects", headers=bearer(expired))).status_code == 401


async def test_api_key_env_override() -> None:
    hub = EmulatorHub(
        providers=["benchling"],
        anchor="2026-10-16",
        settings={"benchling": {"API_KEY": "sk_custom_override"}},
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as c:
        assert (await c.get(f"{BASE}/api/v2/projects", auth=API_AUTH)).status_code == 401
        assert (await c.get(f"{BASE}/api/v2/projects", auth=("sk_custom_override", ""))).status_code == 200


async def test_rbac_admin_vs_delegated_employee(make_client: Any) -> None:
    async with make_client("benchling") as c:
        admin_tok = await mint(c, BASE, user="p035")  # Arjun Mehta (admin)
        maya_tok = await mint(c, BASE, user="p018")  # Maya Chen (New York office, non-admin)

        # Admin sees all 5 seeded projects (4 office shared + 1 restricted Admin QC)
        admin_projects = (await c.get(f"{BASE}/api/v2/projects", headers=bearer(admin_tok))).json()[
            "projects"
        ]
        restricted_proj = next(p for p in admin_projects if p["name"] == "Admin QC & Regulatory")
        ny_proj = next(p for p in admin_projects if "New York" in p["name"])
        toronto_proj = next(p for p in admin_projects if "Toronto" in p["name"])

        # Maya only sees the 4 shared office projects; restricted project is hidden
        maya_projects = (await c.get(f"{BASE}/api/v2/projects", headers=bearer(maya_tok))).json()["projects"]
        maya_proj_ids = {p["id"] for p in maya_projects}
        assert restricted_proj["id"] not in maya_proj_ids
        assert ny_proj["id"] in maya_proj_ids
        assert toronto_proj["id"] in maya_proj_ids

        # Maya gets 403 reading restricted project, its folder, and its entity
        assert (
            await c.get(f"{BASE}/api/v2/projects/{restricted_proj['id']}", headers=bearer(maya_tok))
        ).status_code == 403

        admin_folders = (
            await c.get(
                f"{BASE}/api/v2/folders",
                headers=bearer(admin_tok),
                params={"projectId": restricted_proj["id"]},
            )
        ).json()["folders"]
        restricted_folder = admin_folders[0]
        assert (
            await c.get(f"{BASE}/api/v2/folders/{restricted_folder['id']}", headers=bearer(maya_tok))
        ).status_code == 403

        admin_entities = (
            await c.get(
                f"{BASE}/api/v2/custom-entities",
                headers=bearer(admin_tok),
                params={"projectId": restricted_proj["id"]},
            )
        ).json()["customEntities"]
        assert len(admin_entities) == 1
        assert (
            await c.get(f"{BASE}/api/v2/custom-entities/{admin_entities[0]['id']}", headers=bearer(maya_tok))
        ).status_code == 403

        # Maya CAN read shared Toronto folders/entities, but gets 403 writing into Toronto
        toronto_folders = (
            await c.get(
                f"{BASE}/api/v2/folders", headers=bearer(maya_tok), params={"projectId": toronto_proj["id"]}
            )
        ).json()["folders"]
        assert len(toronto_folders) >= 3
        schemas = (await c.get(f"{BASE}/api/v2/entity-schemas", headers=bearer(maya_tok))).json()[
            "entitySchemas"
        ]
        r_denied = await c.post(
            f"{BASE}/api/v2/custom-entities",
            headers=bearer(maya_tok),
            json={
                "name": "Unauthorized Toronto Sample",
                "folderId": toronto_folders[0]["id"],
                "schemaId": schemas[0]["id"],
            },
        )
        assert r_denied.status_code == 403
        assert r_denied.json()["error"]["type"] == "forbidden"

        # Maya CAN write inside New York (where she is a member) and create a folder there
        ny_folders = (
            await c.get(
                f"{BASE}/api/v2/folders", headers=bearer(maya_tok), params={"projectId": ny_proj["id"]}
            )
        ).json()["folders"]
        r_folder = await c.post(
            f"{BASE}/api/v2/folders",
            headers=bearer(maya_tok),
            json={"name": "Maya Validation Study", "projectId": ny_proj["id"]},
        )
        assert r_folder.status_code == 201
        r_ok = await c.post(
            f"{BASE}/api/v2/custom-entities",
            headers=bearer(maya_tok),
            json={
                "name": "NY Study Specimen 001",
                "folderId": ny_folders[0]["id"],
                "schemaId": schemas[0]["id"],
            },
        )
        assert r_ok.status_code == 201

        # Delegated employee cannot manage webhooks (403), admin can
        assert (await c.get(f"{BASE}/api/v2/webhooks", headers=bearer(maya_tok))).status_code == 403
        assert (await c.get(f"{BASE}/api/v2/webhooks", headers=bearer(admin_tok))).status_code == 200


# ---------------------------------------------------------------------------
# 2. Deterministic World Seed Reconciliation & Speed
# ---------------------------------------------------------------------------


async def test_world_seed_reconciliation_and_speed(make_client: Any) -> None:
    t0 = time.perf_counter()
    hub = EmulatorHub(providers=["benchling"], anchor="2026-10-16")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.3, f"Benchling seed took {elapsed:.3f}s (must be < 0.3s)"

    world = hub.world
    async with make_client("benchling", auth=API_AUTH) as c:
        # Schemas derived from world.lab_panels
        es = (await c.get(f"{BASE}/api/v2/entity-schemas")).json()["entitySchemas"]
        ars = (await c.get(f"{BASE}/api/v2/assay-result-schemas")).json()["assayResultSchemas"]
        cs = (await c.get(f"{BASE}/api/v2/container-schemas")).json()["containerSchemas"]

        assert {s["panelCode"] for s in ars} == {p.code for p in world.lab_panels}
        assert {p.category for p in world.lab_panels}.issubset({s["category"] for s in es})
        assert {p.container for p in world.lab_panels}.issubset({s["name"] for s in cs})

        # Custom entities reconcile with world.lab_orders (accession_number & patient_mrn)
        entities = (await c.get(f"{BASE}/api/v2/custom-entities", params={"pageSize": 100})).json()[
            "customEntities"
        ]
        by_order = {e["fields"]["order_id"]["value"]: e for e in entities if "order_id" in e["fields"]}
        assert len(by_order) == len(world.lab_orders)
        for order in world.lab_orders:
            ent = by_order[order.id]
            assert ent["fields"]["accession_number"]["value"] == order.accession_number
            assert ent["fields"]["patient_mrn"]["value"] == order.patient_id
            assert ent["entityRegistryId"] == order.accession_number

        # Boxes & containers reconcile with storage_rack / storage_box / storage_slot
        boxes = (await c.get(f"{BASE}/api/v2/boxes", params={"pageSize": 100})).json()["boxes"]
        boxes_by_bc = {b["barcode"]: b for b in boxes}
        containers = (await c.get(f"{BASE}/api/v2/containers", params={"pageSize": 100})).json()["containers"]
        cons_by_order = {con["fields"]["order_id"]["value"]: con for con in containers}
        assert len(cons_by_order) == len(world.lab_orders)

        for order in world.lab_orders:
            con = cons_by_order[order.id]
            box = boxes_by_bc[f"{order.storage_rack}-{order.storage_box}"]
            assert con["parentStorageId"] == box["id"]
            assert box["positions"][con["position"]] == con["id"]
            assert con["fields"]["storage_slot"]["value"] == order.storage_slot
            assert con["volume"] == {"value": order.volume_ml, "units": "mL"}

        # Assay results reconcile 1-to-1 with world.lab_results across pages
        all_results: list[dict[str, Any]] = []
        token = ""
        while True:
            params: dict[str, Any] = {"pageSize": 50}
            if token:
                params["nextToken"] = token
            page = (await c.get(f"{BASE}/api/v2/assay-results", params=params)).json()
            all_results.extend(page["assayResults"])
            token = page["nextToken"]
            if not token:
                break

        assert len(all_results) == len(world.lab_results)
        res_by_id = {r["fields"]["lab_result_id"]["value"]: r for r in all_results}
        for lr in world.lab_results:
            rec = res_by_id[lr.id]
            assert rec["fields"]["analyte_code"]["value"] == lr.analyte_code
            assert rec["fields"]["value"]["value"] == lr.value
            assert rec["fields"]["unit"]["value"] == lr.unit
            assert rec["fields"]["flag"]["value"] == lr.flag
            assert rec["fields"]["instrument_id"]["value"] == lr.instrument_id


# ---------------------------------------------------------------------------
# 3. Custom Entities CRUD + Archive / Unarchive
# ---------------------------------------------------------------------------


async def test_custom_entities_crud_archive_unarchive(make_client: Any) -> None:
    async with make_client("benchling", auth=API_AUTH) as c:
        folder = (await c.get(f"{BASE}/api/v2/folders")).json()["folders"][0]
        schema = (await c.get(f"{BASE}/api/v2/entity-schemas")).json()["entitySchemas"][0]

        created = (
            await c.post(
                f"{BASE}/api/v2/custom-entities",
                json={
                    "name": "Biobank Plasma Sample #42",
                    "folderId": folder["id"],
                    "schemaId": schema["id"],
                    "entityRegistryId": "BIO-0042",
                    "fields": {
                        "accession_number": {"value": "ACC-TEST-0042"},
                        "patient_mrn": "p018",
                    },
                },
            )
        ).json()
        eid = created["id"]
        assert eid.startswith("bfi_")
        assert created["fields"]["accession_number"]["value"] == "ACC-TEST-0042"
        assert created["fields"]["patient_mrn"]["value"] == "p018"
        assert created["archiveRecord"] is None

        # PATCH entity
        patched = (
            await c.patch(
                f"{BASE}/api/v2/custom-entities/{eid}",
                json={
                    "name": "Biobank Plasma Sample #42 (Verified)",
                    "fields": {"condition": {"value": "acceptable"}},
                },
            )
        ).json()
        assert patched["name"] == "Biobank Plasma Sample #42 (Verified)"
        assert patched["fields"]["condition"]["value"] == "acceptable"
        assert patched["fields"]["accession_number"]["value"] == "ACC-TEST-0042"

        # Archive
        arch = (
            await c.post(
                f"{BASE}/api/v2/custom-entities:archive",
                json={"customEntityIds": [eid], "reason": "Made in error"},
            )
        ).json()
        assert arch == {"customEntityIds": [eid]}
        fetched = (await c.get(f"{BASE}/api/v2/custom-entities/{eid}")).json()
        assert fetched["archiveRecord"] == {"reason": "Made in error"}

        # Filter archiveReason=NOT_ARCHIVED vs ARCHIVED
        not_arch_ids = {
            e["id"]
            for e in (
                await c.get(
                    f"{BASE}/api/v2/custom-entities",
                    params={"archiveReason": "NOT_ARCHIVED", "pageSize": 100},
                )
            ).json()["customEntities"]
        }
        assert eid not in not_arch_ids
        arch_ids = {
            e["id"]
            for e in (
                await c.get(
                    f"{BASE}/api/v2/custom-entities", params={"archiveReason": "ARCHIVED", "pageSize": 100}
                )
            ).json()["customEntities"]
        }
        assert eid in arch_ids

        # Unarchive
        unarch = (
            await c.post(
                f"{BASE}/api/v2/custom-entities:unarchive",
                json={"customEntityIds": [eid]},
            )
        ).json()
        assert unarch == {"customEntityIds": [eid]}
        assert (await c.get(f"{BASE}/api/v2/custom-entities/{eid}")).json()["archiveRecord"] is None


# ---------------------------------------------------------------------------
# 4. DNA Sequences: IUPAC Validation, Length, GC Annotation, Annotations
# ---------------------------------------------------------------------------


async def test_dna_sequences_validation_and_gc(make_client: Any) -> None:
    async with make_client("benchling", auth=API_AUTH) as c:
        # Seeded sequences exist with GC content annotation
        seeded = (await c.get(f"{BASE}/api/v2/dna-sequences")).json()["dnaSequences"]
        assert len(seeded) == 3
        assert all(any(a["type"] == "gc_content" for a in s["annotations"]) for s in seeded)

        folder = (await c.get(f"{BASE}/api/v2/folders")).json()["folders"][0]

        # Invalid bases rejected with 400 (U, X, digits, empty)
        for bad_bases in ("", "AUGC", "ATGXCG", "ATGC123", "AT GC"):
            bad = await c.post(
                f"{BASE}/api/v2/dna-sequences",
                json={"name": "Bad Seq", "bases": bad_bases, "folderId": folder["id"]},
            )
            assert bad.status_code == 400
            assert bad.json()["error"]["type"] == "invalid_request_error"

        # Valid IUPAC degenerate bases (lowercase normalized to uppercase)
        seq = (
            await c.post(
                f"{BASE}/api/v2/dna-sequences",
                json={
                    "name": "SARS-CoV-2-N1-Probe",
                    "bases": "atgcnrykmswbdhvGGCC",
                    "isCircular": True,
                    "entityRegistryId": "DNA-PROBE-99",
                    "folderId": folder["id"],
                    "annotations": [
                        {"name": "Binding Site", "type": "primer_bind", "start": 1, "end": 10, "strand": 1}
                    ],
                },
            )
        ).json()
        assert seq["bases"] == "ATGCNRYKMSWBDHVGGCC"
        assert seq["length"] == 19
        assert seq["isCircular"] is True
        assert seq["entityRegistryId"] == "DNA-PROBE-99"
        # G + C in ATGCNRYKMSWBDHVGGCC: G(3), C(4), G(16), G(17), C(18), C(19) = 6/19 = 31.58%
        assert seq["gcContent"] == pytest.approx(31.58, abs=0.01)
        gc_anns = [a for a in seq["annotations"] if a["type"] == "gc_content"]
        assert len(gc_anns) == 1
        assert "31.6%" in gc_anns[0]["name"]
        assert any(a["name"] == "Binding Site" for a in seq["annotations"])

        # Out-of-bounds annotation rejected with 400
        bad_ann = await c.patch(
            f"{BASE}/api/v2/dna-sequences/{seq['id']}",
            json={"annotations": [{"name": "TooLong", "start": 1, "end": 500}]},
        )
        assert bad_ann.status_code == 400

        # PATCH bases recomputes length & GC content
        patched = (
            await c.patch(
                f"{BASE}/api/v2/dna-sequences/{seq['id']}",
                json={"bases": "GGGGCCCCAAAA", "annotations": []},
            )
        ).json()
        assert patched["length"] == 12
        assert patched["gcContent"] == pytest.approx(66.67, abs=0.01)
        assert any("66.7%" in a["name"] for a in patched["annotations"] if a["type"] == "gc_content")


# ---------------------------------------------------------------------------
# 5. Boxes, Grid Collision Detection, Container Transfers, Checkout/Checkin & Bulk Async Task
# ---------------------------------------------------------------------------


async def test_boxes_containers_transfers_and_bulk_async(make_client: Any) -> None:
    async with make_client("benchling", auth=API_AUTH) as c:
        # Create an 8x12 box
        box = (
            await c.post(
                f"{BASE}/api/v2/boxes",
                json={
                    "name": "Cryo Box Alpha",
                    "barcode": "CRYO-ALPHA-01",
                    "rows": 8,
                    "columns": 12,
                    "fields": {"freezer": "F-80-1"},
                },
            )
        ).json()
        assert box["rows"] == 8 and box["columns"] == 12
        assert box["emptyPositions"] == 96 and box["filledPositions"] == 0
        assert box["fields"]["freezer"]["value"] == "F-80-1"

        # Patch box
        patched_box = (
            await c.patch(f"{BASE}/api/v2/boxes/{box['id']}", json={"name": "Cryo Box Alpha -80C"})
        ).json()
        assert patched_box["name"] == "Cryo Box Alpha -80C"

        # Out-of-bounds placement rejected with 400
        oob = await c.post(
            f"{BASE}/api/v2/containers",
            json={"name": "OOB Tube", "parentStorageId": box["id"], "position": "I1"},
        )
        assert oob.status_code == 400
        oob_col = await c.post(
            f"{BASE}/api/v2/containers",
            json={"name": "OOB Col Tube", "parentStorageId": box["id"], "position": "A13"},
        )
        assert oob_col.status_code == 400

        # Place source container at A01 (normalized to A1) with entity content & 4.0 mL
        entity = (await c.get(f"{BASE}/api/v2/custom-entities")).json()["customEntities"][0]
        src = (
            await c.post(
                f"{BASE}/api/v2/containers",
                json={
                    "name": "Source Tube",
                    "barcode": "SRC-001",
                    "parentStorageId": box["id"],
                    "position": "A01",
                    "volume": {"value": 4.0, "units": "mL"},
                    "contents": [
                        {"entityId": entity["id"], "concentration": {"value": 10.0, "units": "mg/mL"}}
                    ],
                },
            )
        ).json()
        assert src["position"] == "A1"

        # Grid collision on A1 -> 409 Conflict
        collision = await c.post(
            f"{BASE}/api/v2/containers",
            json={"name": "Collision Tube", "parentStorageId": box["id"], "position": "A1"},
        )
        assert collision.status_code == 409
        assert collision.json()["error"]["type"] == "conflict"

        # Place destination container at A2 with 500 uL
        dst = (
            await c.post(
                f"{BASE}/api/v2/containers",
                json={
                    "name": "Dest Tube",
                    "barcode": "DST-001",
                    "parentStorageId": box["id"],
                    "position": "A2",
                    "volume": {"value": 500.0, "units": "uL"},
                },
            )
        ).json()

        # Verify box positions map reflects both occupied slots
        box_now = (await c.get(f"{BASE}/api/v2/boxes/{box['id']}")).json()
        assert box_now["positions"] == {"A1": src["id"], "A2": dst["id"]}
        assert box_now["filledPositions"] == 2
        assert box_now["emptyPositions"] == 94

        # Transfer 1500 uL (1.5 mL) from src (4.0 mL) to dst (500 uL)
        xfer = (
            await c.post(
                f"{BASE}/api/v2/containers:transfer",
                json={
                    "sourceContainerId": src["id"],
                    "destinationContainerId": dst["id"],
                    "transferVolume": {"value": 1500.0, "units": "uL"},
                    "finalConcentration": {"value": 7.5, "units": "mg/mL"},
                },
            )
        ).json()
        assert xfer["sourceContainer"]["volume"] == {"value": 2.5, "units": "mL"}
        assert xfer["destinationContainer"]["volume"] == {"value": 2000.0, "units": "uL"}
        assert xfer["destinationContainer"]["contents"] == [
            {"entityId": entity["id"], "concentration": {"value": 7.5, "units": "mg/mL"}}
        ]

        # Insufficient volume transfer -> 400
        too_much = await c.post(
            f"{BASE}/api/v2/containers:transfer",
            json={
                "sourceContainerId": src["id"],
                "destinationContainerId": dst["id"],
                "transferVolume": {"value": 3.0, "units": "mL"},
            },
        )
        assert too_much.status_code == 400
        assert "Insufficient volume" in too_much.json()["error"]["message"]

        # Checkout src container -> frees A1 and sets checkoutRecord
        co = (
            await c.post(
                f"{BASE}/api/v2/containers:checkout",
                json={"containerIds": [src["id"]], "assigneeId": "p018", "comment": "For ELISA run"},
            )
        ).json()
        assert co["containers"][0]["checkoutRecord"]["status"] == "CHECKED_OUT"
        assert co["containers"][0]["parentStorageId"] is None
        assert "A1" not in (await c.get(f"{BASE}/api/v2/boxes/{box['id']}")).json()["positions"]

        # Double checkout -> 400
        assert (
            await c.post(f"{BASE}/api/v2/containers:checkout", json={"containerIds": [src["id"]]})
        ).status_code == 400

        # Checkin src container to new position B3 (and verify collision with A2 -> 409)
        ci_conflict = await c.post(
            f"{BASE}/api/v2/containers:checkin",
            json={"containers": [{"containerId": src["id"], "parentStorageId": box["id"], "position": "A2"}]},
        )
        assert ci_conflict.status_code == 409

        ci = (
            await c.post(
                f"{BASE}/api/v2/containers:checkin",
                json={
                    "containers": [{"containerId": src["id"], "parentStorageId": box["id"], "position": "B3"}]
                },
            )
        ).json()
        assert ci["containers"][0]["checkoutRecord"] is None
        assert ci["containers"][0]["position"] == "B3"
        assert (await c.get(f"{BASE}/api/v2/boxes/{box['id']}")).json()["positions"]["B3"] == src["id"]

        # Bulk create async task (202 -> poll GET /api/v2/tasks/{taskId} -> SUCCEEDED)
        bulk_resp = await c.post(
            f"{BASE}/api/v2/containers:bulk-create",
            json={
                "containers": [
                    {
                        "name": "Bulk Aliquot 1",
                        "parentStorageId": box["id"],
                        "position": "C1",
                        "volume": {"value": 1.0, "units": "mL"},
                    },
                    {
                        "name": "Bulk Aliquot 2",
                        "parentStorageId": box["id"],
                        "position": "C2",
                        "volume": {"value": 1.0, "units": "mL"},
                    },
                ]
            },
        )
        assert bulk_resp.status_code == 202
        task_id = bulk_resp.json()["taskId"]
        task = (await c.get(f"{BASE}/api/v2/tasks/{task_id}")).json()
        assert task["id"] == task_id
        assert task["status"] == "SUCCEEDED"
        assert len(task["response"]["containers"]) == 2
        assert task["errors"] == []

        # Intra-batch slot collision -> 409
        bad_bulk = await c.post(
            f"{BASE}/api/v2/containers:bulk-create",
            json={
                "containers": [
                    {"name": "Dup 1", "parentStorageId": box["id"], "position": "D1"},
                    {"name": "Dup 2", "parentStorageId": box["id"], "position": "D1"},
                ]
            },
        )
        assert bad_bulk.status_code == 409


# ---------------------------------------------------------------------------
# 6. Assay Results, Notebook Entries, Workflow Tasks
# ---------------------------------------------------------------------------


async def test_assay_results_entries_and_workflow_tasks(make_client: Any) -> None:
    async with make_client("benchling", auth=API_AUTH) as c:
        # Assay results create (batch), fetch, archive
        a_schema = (await c.get(f"{BASE}/api/v2/assay-result-schemas")).json()["assayResultSchemas"][0]
        entity = (await c.get(f"{BASE}/api/v2/custom-entities")).json()["customEntities"][0]

        batch_ar = (
            await c.post(
                f"{BASE}/api/v2/assay-results",
                json={
                    "assayResults": [
                        {
                            "schemaId": a_schema["id"],
                            "entityId": entity["id"],
                            "fields": {
                                "analyte_code": {"value": "6690-2"},
                                "analyte_name": {"value": "WBC"},
                                "value": {"value": 7.4},
                                "unit": {"value": "10^3/uL"},
                                "flag": {"value": "N"},
                            },
                        }
                    ]
                },
            )
        ).json()
        arid = batch_ar["assayResults"][0]["id"]
        fetched_ar = (await c.get(f"{BASE}/api/v2/assay-results/{arid}")).json()
        assert fetched_ar["fields"]["value"]["value"] == 7.4

        arch_ar = (
            await c.post(
                f"{BASE}/api/v2/assay-results:archive",
                json={"assayResultIds": [arid], "reason": "Instrument recalibration"},
            )
        ).json()
        assert arch_ar == {"assayResultIds": [arid]}
        assert (await c.get(f"{BASE}/api/v2/assay-results/{arid}")).json()["archiveRecord"] == {
            "reason": "Instrument recalibration"
        }

        # Notebook entries: list seeded, create, patch
        seeded_entries = (await c.get(f"{BASE}/api/v2/entries")).json()["entries"]
        assert len(seeded_entries) >= 10
        folder = (await c.get(f"{BASE}/api/v2/folders")).json()["folders"][0]
        entry = (
            await c.post(
                f"{BASE}/api/v2/entries",
                json={
                    "name": "Hematology Run Protocol",
                    "folderId": folder["id"],
                    "notes": "Calibrated Sysmex XN-1000 prior to batch.",
                    "fields": {"instrument_id": "inst-hem-01"},
                },
            )
        ).json()
        assert entry["id"].startswith("etr_")
        assert entry["days"][0]["notes"][0]["text"] == "Calibrated Sysmex XN-1000 prior to batch."
        entry_patched = (
            await c.patch(
                f"{BASE}/api/v2/entries/{entry['id']}",
                json={"reviewRecord": {"status": "ACCEPTED"}, "notes": "Batch verified."},
            )
        ).json()
        assert entry_patched["reviewRecord"]["status"] == "ACCEPTED"
        assert entry_patched["days"][0]["notes"][0]["text"] == "Batch verified."

        # Workflow tasks: create, transition states, reject invalid state
        wf = (
            await c.post(
                f"{BASE}/api/v2/workflow-tasks",
                json={"name": "Sample Accessioning QC", "status": "TODO", "assigneeId": "p018"},
            )
        ).json()
        assert wf["status"] == "TODO"
        assert wf["assignee"]["id"] == "p018"

        wf_prog = (
            await c.patch(f"{BASE}/api/v2/workflow-tasks/{wf['id']}", json={"status": "IN_PROGRESS"})
        ).json()
        assert wf_prog["status"] == "IN_PROGRESS"

        wf_done = (
            await c.patch(f"{BASE}/api/v2/workflow-tasks/{wf['id']}", json={"status": "COMPLETED"})
        ).json()
        assert wf_done["status"] == "COMPLETED"
        assert wf_done["completedAt"] is not None

        bad_state = await c.patch(
            f"{BASE}/api/v2/workflow-tasks/{wf['id']}", json={"status": "UNKNOWN_STATE"}
        )
        assert bad_state.status_code == 400


# ---------------------------------------------------------------------------
# 7. Events API, HMAC-SHA256 Webhooks & Control-Plane Actions
# ---------------------------------------------------------------------------


async def test_events_webhooks_hmac_and_actions(make_client: Any) -> None:
    received: list[tuple[dict[str, Any], str]] = []

    def receiver(request: httpx.Request) -> httpx.Response:
        sig = request.headers.get("X-Benchling-Signature", "")
        expected = hmac.new(b"benchling_wh_secret", request.content, "sha256").hexdigest()
        assert sig == expected
        received.append((json.loads(request.content), request.headers["X-Benchling-Event-Type"]))
        return httpx.Response(200)

    async with make_client("benchling", auth=API_AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(receiver)

        # Register webhook
        hook = (
            await c.post(
                f"{BASE}/api/v2/webhooks",
                json={
                    "url": "https://lims-consumer.example/benchling-hook",
                    "secret": "benchling_wh_secret",
                    "eventTypes": [
                        "v2.workflowTask.completed",
                        "v2.assayResult.created",
                        "v2.container.expired",
                    ],
                },
            )
        ).json()
        assert hook["id"].startswith("whk_")
        # Secret is NOT exposed in GET /api/v2/webhooks
        listed_hooks = (await c.get(f"{BASE}/api/v2/webhooks")).json()["webhooks"]
        assert len(listed_hooks) == 1
        assert "secret" not in listed_hooks[0]

        # Action 1: complete_workflow_task
        todo_tasks = (await c.get(f"{BASE}/api/v2/workflow-tasks", params={"status": "TODO"})).json()[
            "workflowTasks"
        ]
        target_task = todo_tasks[0]
        act_wf = await c.post(
            f"{BASE}/_emulator/actions/complete_workflow_task",
            json={"workflowTaskId": target_task["id"], "outputs": ["QC-PASS"]},
        )
        assert act_wf.status_code == 200
        assert act_wf.json()["status"] == "COMPLETED"
        assert act_wf.json()["outputs"] == ["QC-PASS"]

        # Action 2: record_assay_result
        act_ar = await c.post(
            f"{BASE}/_emulator/actions/record_assay_result",
            json={
                "orderId": "lo-0001",
                "panelCode": "58410-2",
                "analyteCode": "6690-2",
                "analyteName": "WBC",
                "value": 8.2,
                "unit": "10^3/uL",
                "flag": "N",
                "instrumentId": "inst-hem-01",
            },
        )
        assert act_ar.status_code == 200
        ar_data = act_ar.json()
        assert ar_data["fields"]["order_id"]["value"] == "lo-0001"
        assert ar_data["fields"]["value"]["value"] == 8.2

        # Action 3: expire_container
        containers = (await c.get(f"{BASE}/api/v2/containers")).json()["containers"]
        exp_con = containers[0]
        act_exp = await c.post(
            f"{BASE}/_emulator/actions/expire_container",
            json={"containerId": exp_con["id"], "reason": "Past stability window"},
        )
        assert act_exp.status_code == 200
        assert act_exp.json()["expired"] is True
        assert act_exp.json()["archiveRecord"] == {"reason": "Past stability window"}

        # Expired container cannot transfer volume
        bad_xfer = await c.post(
            f"{BASE}/api/v2/containers:transfer",
            json={
                "sourceContainerId": exp_con["id"],
                "destinationContainerId": containers[1]["id"],
                "transferVolume": {"value": 0.5, "units": "mL"},
            },
        )
        assert bad_xfer.status_code == 400

        # Verify all 3 signed webhooks were delivered
        assert [et for _, et in received] == [
            "v2.workflowTask.completed",
            "v2.assayResult.created",
            "v2.container.expired",
        ]

        # Events API feed & startingAfter cursor
        ev_page = (await c.get(f"{BASE}/api/v2/events", params={"pageSize": 5})).json()
        assert len(ev_page["events"]) == 5
        assert ev_page["nextToken"] != ""
        after = (
            await c.get(f"{BASE}/api/v2/events", params={"startingAfter": ev_page["events"][-1]["id"]})
        ).json()["events"]
        assert any(e["eventType"] == "v2.container.expired" for e in after)

        # Delete webhook
        assert (await c.delete(f"{BASE}/api/v2/webhooks/{hook['id']}")).status_code == 204
        assert (await c.get(f"{BASE}/api/v2/webhooks")).json()["webhooks"] == []


# ---------------------------------------------------------------------------
# 8. Pagination Bounds, Fault Injection & Reset
# ---------------------------------------------------------------------------


async def test_pagination_faults_and_reset(make_client: Any) -> None:
    async with make_client("benchling", auth=API_AUTH) as c:
        # Invalid pageSize & invalid nextToken -> 400
        assert (await c.get(f"{BASE}/api/v2/assay-results", params={"pageSize": 0})).status_code == 400
        assert (await c.get(f"{BASE}/api/v2/assay-results", params={"pageSize": 101})).status_code == 400
        assert (
            await c.get(f"{BASE}/api/v2/assay-results", params={"nextToken": "not-valid-base64!"})
        ).status_code == 400

        # Multi-page traversal with pageSize=10
        seen: list[str] = []
        tok = ""
        pages = 0
        while True:
            params: dict[str, Any] = {"pageSize": 10}
            if tok:
                params["nextToken"] = tok
            data = (await c.get(f"{BASE}/api/v2/custom-entities", params=params)).json()
            seen.extend(e["id"] for e in data["customEntities"])
            pages += 1
            tok = data["nextToken"]
            if not tok:
                break
        assert pages >= 3
        assert len(seen) == len(set(seen))

        # Fault injection returns Benchling error envelope
        fault = await c.post(
            f"{BASE}/_emulator/faults",
            json={"method": "GET", "path": "/api/v2/boxes", "status": 429, "times": 1},
        )
        assert fault.status_code == 200
        r429 = await c.get(f"{BASE}/api/v2/boxes")
        assert r429.status_code == 429
        assert r429.headers.get("Retry-After") == "2"
        assert r429.json()["error"]["type"] == "rate_limit_error"
        assert "userMessage" in r429.json()["error"]
        # Subsequent call succeeds
        assert (await c.get(f"{BASE}/api/v2/boxes")).status_code == 200

        # Mutate state and verify /_emulator/reset restores clean seeded snapshot
        before_count = len((await c.get(f"{BASE}/api/v2/boxes", params={"pageSize": 100})).json()["boxes"])
        new_box = (await c.post(f"{BASE}/api/v2/boxes", json={"name": "Temporary Reset Box"})).json()
        assert (
            len((await c.get(f"{BASE}/api/v2/boxes", params={"pageSize": 100})).json()["boxes"])
            == before_count + 1
        )
        assert (await c.post(f"{BASE}/_emulator/reset")).status_code == 200
        assert (
            len((await c.get(f"{BASE}/api/v2/boxes", params={"pageSize": 100})).json()["boxes"])
            == before_count
        )
        assert (await c.get(f"{BASE}/api/v2/boxes/{new_box['id']}")).status_code == 404


async def test_delegated_project_creation_container_move_and_info(make_client: Any) -> None:
    async with make_client("benchling") as c:
        info = (await c.get(f"{BASE}/_emulator/info")).json()
        assert info["name"] == "benchling"
        assert info["default_port"] == 44152
        assert "api.benchling.com" in info["hosts"]
        assert set(info["actions"]) == {"complete_workflow_task", "expire_container", "record_assay_result"}

        maya_tok = await mint(c, BASE, user="p018")
        # Maya creates her own restricted project + folder and writes inside it
        proj = (
            await c.post(
                f"{BASE}/api/v2/projects",
                headers=bearer(maya_tok),
                json={"name": "Maya Biomarker Pilot", "visibility": "restricted"},
            )
        ).json()
        folder = (
            await c.post(
                f"{BASE}/api/v2/folders",
                headers=bearer(maya_tok),
                json={"name": "Pilot Raw Samples", "projectId": proj["id"]},
            )
        ).json()
        renamed = (
            await c.patch(
                f"{BASE}/api/v2/folders/{folder['id']}",
                headers=bearer(maya_tok),
                json={"name": "Pilot Validated Samples"},
            )
        ).json()
        assert renamed["name"] == "Pilot Validated Samples"

        # Another non-admin employee cannot read Maya's restricted project
        other_tok = await mint(c, BASE, user="p005")
        assert (
            await c.get(f"{BASE}/api/v2/projects/{proj['id']}", headers=bearer(other_tok))
        ).status_code == 403

        # Container PATCH relocation + auto-restore on checkin
        box1 = (await c.post(f"{BASE}/api/v2/boxes", auth=API_AUTH, json={"name": "Move Box 1"})).json()
        box2 = (await c.post(f"{BASE}/api/v2/boxes", auth=API_AUTH, json={"name": "Move Box 2"})).json()
        con = (
            await c.post(
                f"{BASE}/api/v2/containers",
                auth=API_AUTH,
                json={"name": "Relocatable Tube", "parentStorageId": box1["id"], "position": "A1"},
            )
        ).json()
        moved = (
            await c.patch(
                f"{BASE}/api/v2/containers/{con['id']}",
                auth=API_AUTH,
                json={"parentStorageId": box2["id"], "position": "C4"},
            )
        ).json()
        assert moved["parentStorageId"] == box2["id"]
        assert moved["position"] == "C4"
        assert (await c.get(f"{BASE}/api/v2/boxes/{box1['id']}", auth=API_AUTH)).json()["positions"] == {}
        assert (await c.get(f"{BASE}/api/v2/boxes/{box2['id']}", auth=API_AUTH)).json()["positions"] == {
            "C4": con["id"]
        }

        # Checkout & checkin without explicit target restores C4 in box2
        assert (
            await c.post(
                f"{BASE}/api/v2/containers:checkout", auth=API_AUTH, json={"containerIds": [con["id"]]}
            )
        ).status_code == 200
        restored = (
            await c.post(
                f"{BASE}/api/v2/containers:checkin", auth=API_AUTH, json={"containerIds": [con["id"]]}
            )
        ).json()["containers"][0]
        assert restored["parentStorageId"] == box2["id"]
        assert restored["position"] == "C4"
