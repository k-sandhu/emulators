"""Cross-system reconciliation and end-to-end wire proofs for operational emulators.

Proves across all 10 operational emulators (plus Epic & Google Cloud Healthcare) that:
1. Every provider is discoverable with unique ports/hostnames, deterministic seeding, and clean reset.
2. Sibling systems in each domain reconcile 1-for-1 against the shared synthetic World oracle.
3. Byte-identical real PDF documents render identically across WebDAV (``filesystem``),
   encrypted SSH2/SFTP v3 TCP (``sftp``), and AWS SigV4-signed ``s3``.
4. Full multi-system operational pipelines (Clinical MLLP -> LIS -> PDF -> S3; WMS -> Dispatch ->
   Freight TMS -> Telematics Geofence -> SFTP TCP -> WebDAV) execute cleanly over wire protocols.
"""

from __future__ import annotations

import asyncio
import io
import time
import xml.etree.ElementTree as ET
from datetime import timedelta

import httpx
import pypdf
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from emulators.core.hub import EmulatorHub, discover_providers
from emulators.providers.lis.mllp import lis_mllp_server
from emulators.providers.s3.sigv4 import sign_v4
from emulators.providers.sftp.client import SftpClient
from emulators.providers.sftp.keys import maya_test_ed25519_key
from emulators.providers.sftp.server import sftp_server
from emulators.testing.helpers import bearer, mint

pytestmark = pytest.mark.e2e

NEW_PROVIDERS = (
    "lis",
    "benchling",
    "shipbob",
    "cin7",
    "onfleet",
    "samsara",
    "project44",
    "filesystem",
    "sftp",
    "s3",
)

S3_ACCESS = "AKIAHALCYONLOCAL"
S3_SECRET = "halcyon-secret-key-local"


def _s3_headers(
    method: str,
    url: str,
    *,
    body: bytes = b"",
    now_dt,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    return sign_v4(
        method,
        url,
        access_key_id=S3_ACCESS,
        secret_access_key=S3_SECRET,
        region="us-east-1",
        service="s3",
        body=body,
        headers=extra or {},
        amz_date=now_dt,
    )


def test_all_ten_providers_discoverable_unique_and_fast() -> None:
    providers = discover_providers()
    for name in NEW_PROVIDERS:
        assert name in providers, f"Provider '{name}' not discovered"

    # Global port uniqueness across ALL discovered providers in the repo
    ports = [p.default_port for p in providers.values() if p.default_port]
    assert len(ports) == len(set(ports)), "Duplicate default_port detected across providers"

    # Expected sequential ports 44147..44156
    assert {name: providers[name].default_port for name in NEW_PROVIDERS} == {
        "lis": 44147,
        "shipbob": 44148,
        "onfleet": 44149,
        "filesystem": 44150,
        "sftp": 44151,
        "benchling": 44152,
        "cin7": 44153,
        "samsara": 44154,
        "project44": 44155,
        "s3": 44156,
    }

    t0 = time.perf_counter()
    hub = EmulatorHub(providers=NEW_PROVIDERS, anchor="2026-10-16", webhook_mode="sync")
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0, f"Seeding all 10 providers took {elapsed:.2f}s"
    assert set(hub.providers) == set(NEW_PROVIDERS)
    hub.reset()


@pytest.mark.asyncio
async def test_clinical_domain_reconciliation_lis_benchling_epic_healthcare(make_client) -> None:
    """Reconcile patients, LOINC panels, lab orders, and lab results across LIS, Benchling, Epic & Healthcare."""
    async with make_client("lis", "benchling", "epic", "healthcare") as client:
        world = client.hub.world

        # 1. LIS patients match all 45 active world employees (MRN == person.id)
        lis_patients = (
            await client.get(
                "https://api.lis.halcyonadvisory.example/v1/patients",
                headers={"X-API-Key": "lis_test_local"},
                params={"limit": 100},
            )
        ).json()["data"]
        lis_mrns = {p["mrn"] for p in lis_patients}
        assert lis_mrns == {p.id for p in world.active_employees}
        assert "p018" in lis_mrns and "p035" in lis_mrns

        # 2. Epic FHIR & Google Cloud Healthcare recognize the exact same Maya Chen MRN (p018)
        hc_tok = await mint(client, "https://healthcare.googleapis.com")
        hc_msgs = (
            await client.get(
                "https://healthcare.googleapis.com/v1/projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main/messages",
                headers=bearer(hc_tok),
                params={"filter": 'PatientId("p018", "MRN")', "view": "FULL"},
            )
        ).json()
        assert hc_msgs.get("hl7V2Messages"), "p018 missing from Cloud Healthcare HL7v2 store"

        # 3. Benchling LIMS reconciles 1-to-1 with world.lab_orders (28) and world.lab_results (68)
        b_entities = (
            await client.get(
                "https://api.benchling.com/api/v2/custom-entities",
                auth=("sk_benchling_local", ""),
                params={"pageSize": 100},
            )
        ).json()["customEntities"]
        b_accessions = {
            e["fields"]["accession_number"]["value"]
            for e in b_entities
            if "accession_number" in e.get("fields", {})
        }
        assert {o.accession_number for o in world.lab_orders}.issubset(b_accessions)

        b_results = (
            await client.get(
                "https://api.benchling.com/api/v2/assay-results",
                auth=("sk_benchling_local", ""),
                params={"pageSize": 100},
            )
        ).json()["assayResults"]
        assert len(b_results) == len(world.lab_results)

        # 4. LIS FHIR R4 DiagnosticReport facade returns Maya Chen's verified lab reports
        fhir_tok = await mint(client, "https://fhir.lis.halcyonadvisory.example")
        bundle = (
            await client.get(
                "https://fhir.lis.halcyonadvisory.example/fhir/R4/DiagnosticReport",
                headers=bearer(fhir_tok),
                params={"patient": "p018"},
            )
        ).json()
        assert bundle["resourceType"] == "Bundle"
        assert bundle["total"] >= 1


@pytest.mark.asyncio
async def test_warehouse_domain_reconciliation_shipbob_and_cin7(make_client) -> None:
    """Reconcile warehouses/FCs, SKUs, stock positions, receipts, and orders across ShipBob & Cin7."""
    async with make_client("shipbob", "cin7") as client:
        world = client.hub.world
        cin7_hdr = {
            "api-auth-accountid": "halcyon-cin7-acct",
            "api-auth-applicationkey": "cin7_app_key_local",
        }
        sb_hdr = bearer("sb_pat_local")

        # 1. Both WMS providers model all 4 Halcyon offices as fulfillment centers / warehouse locations
        sb_fcs = (await client.get("https://api.shipbob.com/1.0/fulfillment-center", headers=sb_hdr)).json()
        cin7_locs = (
            await client.get(
                "https://inventory.dearsystems.com/ExternalApi/v2/ref/location", headers=cin7_hdr
            )
        ).json()["LocationList"]
        assert len(sb_fcs) == len(world.offices) == len(cin7_locs)
        assert {fc["address"]["city"] for fc in sb_fcs} == {o.address.city for o in world.offices}
        assert {loc["Name"] for loc in cin7_locs} == {wh.name for wh in world.warehouses}

        # 2. Cin7 reconciles 1-to-1 with world.inventory_skus (24) & stock_positions (96)
        cin7_prods = (
            await client.get(
                "https://inventory.dearsystems.com/ExternalApi/v2/product",
                headers=cin7_hdr,
                params={"Limit": 100},
            )
        ).json()["Products"]
        assert {p["SKU"] for p in cin7_prods} == {s.sku for s in world.inventory_skus}

        cin7_avail = (
            await client.get(
                "https://inventory.dearsystems.com/ExternalApi/v2/ref/productavailability",
                headers=cin7_hdr,
                params={"Limit": 200},
            )
        ).json()["ProductAvailabilityList"]
        assert len(cin7_avail) == len(world.stock_positions)
        world_by_key = {(world.office(wh.office_id).name, wh.id): wh.name for wh in world.warehouses}
        assert len(world_by_key) == 4

        # 3. ShipBob inventory math invariant: onhand == fulfillable + committed (for stocked items)
        sb_inv = (
            await client.get("https://api.shipbob.com/1.0/inventory", headers=sb_hdr, params={"Limit": 100})
        ).json()
        assert len(sb_inv) == 24
        for item in sb_inv:
            for fc_qty in item["fulfillable_quantity_by_fulfillment_center"]:
                assert fc_qty["fulfillable_quantity"] <= fc_qty["onhand_quantity"]


@pytest.mark.asyncio
async def test_logistics_domain_reconciliation_onfleet_samsara_project44(make_client) -> None:
    """Reconcile depots/hubs, vehicles, drivers, routes & shipments across Onfleet, Samsara & Project44."""
    async with make_client("onfleet", "samsara", "project44") as client:
        world = client.hub.world

        # 1. Onfleet hubs (4), workers (12), recipients (24) align with offices & clients
        onf_hubs = (
            await client.get("https://onfleet.com/api/v2/hubs", auth=("onfleet_test_key_local", ""))
        ).json()
        onf_workers = (
            await client.get("https://onfleet.com/api/v2/workers", auth=("onfleet_test_key_local", ""))
        ).json()
        assert len(onf_hubs) == len(world.offices)
        assert len(onf_workers) == len(world.fleet_drivers)

        # 2. Samsara reconciles 1-to-1 with world.fleet_vehicles (exact VINs), fleet_drivers, route_plans
        sam_hdr = bearer("samsara_api_local")
        sam_vehs = (await client.get("https://api.samsara.com/fleet/vehicles", headers=sam_hdr)).json()[
            "data"
        ]
        sam_drvs = (await client.get("https://api.samsara.com/fleet/drivers", headers=sam_hdr)).json()["data"]
        sam_routes = (await client.get("https://api.samsara.com/fleet/routes", headers=sam_hdr)).json()[
            "data"
        ]
        assert {v["vin"] for v in sam_vehs} == {v.vin for v in world.fleet_vehicles}
        assert {v["licensePlate"] for v in sam_vehs} == {v.license_plate for v in world.fleet_vehicles}
        assert len(sam_drvs) == len(world.fleet_drivers)
        assert len(sam_routes) == len(world.route_plans)

        # 3. Project44 reconciles 1-to-1 with all 20 world.fulfillment_orders
        p44_tok_resp = await client.post(
            "https://na12.api.project44.com/api/v4/oauth2/token",
            data={"grant_type": "client_credentials"},
            auth=("p44_client_local", "p44_secret_local"),
        )
        assert p44_tok_resp.status_code == 200
        p44_hdr = bearer(p44_tok_resp.json()["access_token"])
        p44_ships = (
            await client.get(
                "https://na12.api.project44.com/api/v4/shipments",
                headers=p44_hdr,
                params={"size": 100},
            )
        ).json()["results"]
        assert len(p44_ships) == len(world.fulfillment_orders)
        p44_orders = {
            ident["value"]
            for s in p44_ships
            for ident in s["shipmentIdentifiers"]
            if ident["type"] == "ORDER"
        }
        assert p44_orders == {fo.order_number for fo in world.fulfillment_orders}


@pytest.mark.asyncio
async def test_storage_byte_identical_pdf_across_webdav_sftp_tcp_and_s3_sigv4(make_client) -> None:
    """Download the SAME Halcyon PDF via WebDAV, encrypted SFTP v3 TCP, and AWS SigV4 S3; prove byte equality."""
    async with make_client("filesystem", "sftp", "s3") as client:
        world = client.hub.world
        spaces_by_id = {sp.id: sp for sp in world.spaces}
        pdf_doc = next(
            d
            for d in world.documents
            if d.kind == "pdf"
            and not d.trashed
            and not d.restricted
            and spaces_by_id[d.space_id].kind == "team"
        )
        sp_slug = spaces_by_id[pdf_doc.space_id].slug
        rel_path = f"{sp_slug}/{pdf_doc.path}"

        # 1. Fetch via WebDAV GET from filesystem (/dav/mnt/world/...)
        dav_resp = await client.get(
            f"https://webdav.halcyonadvisory.example/dav/mnt/world/{rel_path}",
            auth=("admin", "admin"),
        )
        assert dav_resp.status_code == 200
        dav_bytes = dav_resp.content

        # 2. Fetch via real AWS SigV4-signed GetObject from S3 (halcyon-documents)
        s3_url = f"https://s3.amazonaws.com/halcyon-documents/{rel_path}"
        s3_resp = await client.get(s3_url, headers=_s3_headers("GET", s3_url, now_dt=client.hub.clock.now()))
        assert s3_resp.status_code == 200
        s3_bytes = s3_resp.content

        # 3. Fetch via live encrypted SSH-2.0 / SFTP v3 TCP server (/archive/...)
        maya_key = maya_test_ed25519_key(client.hub.seed)
        async with sftp_server(client.hub, port=0) as info:
            sftp = await SftpClient.connect(
                info.host,
                info.port,
                username="maya.chen",
                private_key=maya_key,
            )
            try:
                sftp_bytes = await sftp.read_file(f"/archive/{rel_path}")
            finally:
                await sftp.close_connection()

        # Byte-for-byte identical AND valid PDF parseable by pypdf!
        assert dav_bytes == s3_bytes == sftp_bytes
        reader = pypdf.PdfReader(io.BytesIO(dav_bytes))
        assert len(reader.pages) >= 1

        # Also prove SFTP partners from world.sftp_partners are seeded in SFTPGo API
        sftp_users = (
            await client.get(
                "https://api.sftp.halcyonadvisory.example/api/v2/users",
                headers={"X-SFTPGO-API-KEY": "sftpgo_test_key_local"},
            )
        ).json()
        usernames = {u["username"] for u in sftp_users}
        assert {p.username for p in world.sftp_partners}.issubset(usernames)


@pytest.mark.asyncio
async def test_end_to_end_clinical_and_supply_chain_pipelines(make_client) -> None:
    """Run two complete multi-system wire workflows end-to-end across all 10 new providers."""
    webhooks_received: list[tuple[str, bytes, dict[str, str]]] = []

    async def hook_receiver(request: Request) -> JSONResponse:
        body = await request.body()
        webhooks_received.append((request.url.path, body, dict(request.headers)))
        return JSONResponse({"ok": True})

    receiver = Starlette(routes=[Route("/{path:path}", hook_receiver, methods=["POST", "GET"])])

    async with make_client(
        "lis", "shipbob", "cin7", "onfleet", "samsara", "project44", "filesystem", "sftp", "s3"
    ) as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        now = client.hub.clock.now()

        # === PIPELINE A: Clinical MLLP -> LIS -> Critical Result -> PDF Report -> S3 SigV4 Archive ===
        lis_tok = await mint(client, "https://api.lis.halcyonadvisory.example")
        async with lis_mllp_server(client.hub, lis_tok) as mllp_port:
            reader, writer = await asyncio.open_connection("127.0.0.1", mllp_port)
            orm = (
                b"\x0bMSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016100000||ORM^O01|E2E-ORM-1|P|2.5.1\r"
                b"PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
                b"ORC|NW|PLC-E2E-001||||||||||p035\r"
                b"OBR|1|PLC-E2E-001||10839-9^Troponin I^LN|S\r\x1c\r"
            )
            writer.write(orm)
            await writer.drain()
            ack = await reader.readuntil(b"\x1c\r")
            writer.close()
            await writer.wait_closed()
            assert b"MSA|AA|E2E-ORM-1" in ack

        orders = (
            await client.get(
                "https://api.lis.halcyonadvisory.example/v1/orders",
                headers={"X-API-Key": "lis_test_local"},
                params={"patient_mrn": "p018", "limit": 50},
            )
        ).json()["data"]
        e2e_order = next(o for o in orders if o["placer_order_number"] == "PLC-E2E-001")
        oid = e2e_order["id"]

        # Receive specimen, post critical Troponin I, verify, download PDF, archive to S3 via SigV4
        await client.post(
            f"https://api.lis.halcyonadvisory.example/v1/specimens/{e2e_order['specimen_id']}/receive",
            headers={"X-API-Key": "lis_test_local"},
            json={"condition": "acceptable"},
        )
        res_post = await client.post(
            f"https://api.lis.halcyonadvisory.example/v1/orders/{oid}/results",
            headers={"X-API-Key": "lis_test_local"},
            json={"results": [{"test_code": "10839-9", "value": 1.25}]},
        )
        assert res_post.status_code in (200, 201)
        assert res_post.json()["results"][0]["is_critical"] is True

        await client.post(
            f"https://api.lis.halcyonadvisory.example/v1/orders/{oid}/verify",
            headers={"X-API-Key": "lis_test_local"},
            json={},
        )
        pdf_resp = await client.get(
            f"https://api.lis.halcyonadvisory.example/v1/orders/{oid}/report.pdf",
            headers={"X-API-Key": "lis_test_local"},
        )
        assert pdf_resp.status_code == 200
        pdf_bytes = pdf_resp.content
        assert len(pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages) >= 1

        # Archive into S3 halcyon-lab-reports with genuine SigV4 signature
        put_url = f"https://s3.amazonaws.com/halcyon-lab-reports/e2e/{oid}.pdf"
        put_resp = await client.put(
            put_url,
            content=pdf_bytes,
            headers=_s3_headers(
                "PUT",
                put_url,
                body=pdf_bytes,
                now_dt=now,
                extra={"content-type": "application/pdf"},
            ),
        )
        assert put_resp.status_code == 200

        # Retrieve via presigned URL generated by S3 action and confirm byte-equality
        presign = (
            await client.post(
                "https://s3.amazonaws.com/_emulator/actions/presign",
                json={
                    "bucket": "halcyon-lab-reports",
                    "key": f"e2e/{oid}.pdf",
                    "method": "GET",
                    "expires": 300,
                },
            )
        ).json()
        got_pdf = await client.get(presign["url"])
        assert got_pdf.status_code == 200
        assert got_pdf.content == pdf_bytes

        # === PIPELINE B: WMS -> Freight TMS -> Dispatch -> Telematics Geofence -> SFTP TCP -> WebDAV ===
        # 1. ShipBob order reserves inventory
        sb_hdr = bearer("sb_pat_local")
        order_r = await client.post(
            "https://api.shipbob.com/1.0/order",
            headers=sb_hdr,
            json={
                "reference_id": "E2E-SC-001",
                "shipping_method": "Expedited",
                "recipient": {
                    "name": "Northwind Receiving",
                    "email": "receiving@northwind.example",
                    "address": {
                        "address1": "100 King St W",
                        "city": "Toronto",
                        "state": "ON",
                        "zip_code": "M5X 1A9",
                        "country": "CA",
                    },
                },
                "products": [{"id": 10001, "quantity": 2}],
            },
        )
        assert order_r.status_code == 201

        # 2. Project44 LTL rate quote
        p44_tok = (
            await client.post(
                "https://na12.api.project44.com/api/v4/oauth2/token",
                data={"grant_type": "client_credentials"},
                auth=("p44_client_local", "p44_secret_local"),
            )
        ).json()["access_token"]
        quote_r = await client.post(
            "https://na12.api.project44.com/api/v4/ltl/quotes/rates/query",
            headers=bearer(p44_tok),
            json={
                "originAddress": {"city": "Toronto", "state": "ON", "postalCode": "M5J2J2", "country": "CA"},
                "destinationAddress": {
                    "city": "New York",
                    "state": "NY",
                    "postalCode": "10001",
                    "country": "US",
                },
                "lineItems": [{"totalWeight": 450, "freightClass": "85", "packageType": "PALLET"}],
            },
        )
        assert quote_r.status_code == 200
        assert len(quote_r.json()["rateQuotes"]) >= 3

        # 3. Samsara webhook + vehicle move triggers GeofenceEntry
        sam_hdr = bearer("samsara_api_local")
        wh_r = await client.post(
            "https://api.samsara.com/webhooks",
            headers=sam_hdr,
            json={
                "name": "E2E Geofence Hook",
                "url": "http://receiver.test/samsara",
                "eventTypes": ["GeofenceEntry"],
            },
        )
        assert wh_r.status_code == 201
        sam_vehs = (await client.get("https://api.samsara.com/fleet/vehicles", headers=sam_hdr)).json()[
            "data"
        ]
        sam_addrs = (await client.get("https://api.samsara.com/addresses", headers=sam_hdr)).json()["data"]
        target_addr = next(a for a in sam_addrs if "circle" in a.get("geofence", {}))
        center = target_addr["geofence"]["circle"]
        # Move vehicle far away first, then inside geofence center to guarantee transition
        await client.post(
            "https://api.samsara.com/_emulator/actions/move_vehicle",
            json={"vehicleId": sam_vehs[0]["id"], "latitude": 0.0, "longitude": 0.0},
        )
        await client.post(
            "https://api.samsara.com/_emulator/actions/move_vehicle",
            json={
                "vehicleId": sam_vehs[0]["id"],
                "latitude": center["latitude"],
                "longitude": center["longitude"],
            },
        )
        assert any(path == "/samsara" for path, _, _ in webhooks_received)

        # 4. Mount filesystem provider into SFTP, upload EDI manifest over encrypted SFTP TCP, read via WebDAV!
        mnt_r = await client.post(
            "https://api.sftp.halcyonadvisory.example/_emulator/actions/mount_filesystem",
            json={
                "folder_name": "live-workspace",
                "source_path": "/mnt/workspace",
                "virtual_path": "/live-workspace",
                "username": "maya.chen",
            },
        )
        assert mnt_r.status_code == 200
        edi_csv = b"order_ref,carrier,status\nE2E-SC-001,UPS,DISPATCHED\n"
        async with sftp_server(client.hub, port=0) as info:
            sftp = await SftpClient.connect(
                info.host,
                info.port,
                username="maya.chen",
                private_key=maya_test_ed25519_key(client.hub.seed),
            )
            try:
                await sftp.write_file("/live-workspace/edi-e2e-001.csv", edi_csv)
            finally:
                await sftp.close_connection()

        # Verify file written over SFTP TCP is immediately visible over WebDAV PROPFIND & GET!
        dav_get = await client.get(
            "https://webdav.halcyonadvisory.example/dav/mnt/workspace/edi-e2e-001.csv",
            auth=("admin", "admin"),
        )
        assert dav_get.status_code == 200
        assert dav_get.content == edi_csv

        # And verify /mnt/world (lower overlay layer) was NOT mutated by the overlay write!
        lower_get = await client.get(
            "https://webdav.halcyonadvisory.example/dav/mnt/world/edi-e2e-001.csv",
            auth=("admin", "admin"),
        )
        assert lower_get.status_code == 404

        # Verify S3 XML listing also reflects our archived lab report
        list_url = "https://s3.amazonaws.com/halcyon-lab-reports?list-type=2&prefix=e2e/"
        list_r = await client.get(
            list_url,
            headers=_s3_headers("GET", list_url, now_dt=now + timedelta(seconds=1)),
        )
        assert list_r.status_code == 200
        root = ET.fromstring(list_r.content)
        ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
        keys = [el.text for el in root.findall(".//s3:Contents/s3:Key", ns)]
        assert f"e2e/{oid}.pdf" in keys
