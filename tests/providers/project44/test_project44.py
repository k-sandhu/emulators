"""Comprehensive HTTP contract tests for the Project44 Multimodal TMS & Visibility API v4 emulator."""

from __future__ import annotations

import base64
import json
import time
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.ids import stable_guid
from emulators.core.webhooks import hmac_sha256_hex
from emulators.providers.project44.seed import seed_project44
from emulators.testing.helpers import bearer, mint

BASE = "https://na12.api.project44.com"
EU_BASE = "https://eu12.api.project44.com"
API_BASE = "https://api.project44.com"


def _basic(client_id: str = "p44_client_local", client_secret: str = "p44_secret_local") -> dict[str, str]:
    encoded = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    return {"Authorization": f"Basic {encoded}"}


def _assert_p44_error(resp: httpx.Response, expected_status: int) -> dict[str, Any]:
    assert resp.status_code == expected_status, resp.text
    body = resp.json()
    assert body["httpStatusCode"] == expected_status
    assert isinstance(body["httpMessage"], str) and body["httpMessage"]
    assert isinstance(body["errorMessage"], str) and body["errorMessage"]
    assert isinstance(body["errors"], list) and len(body["errors"]) >= 1
    assert isinstance(body["supportReferenceId"], str) and len(body["supportReferenceId"]) == 36
    return body


@pytest.mark.asyncio
async def test_hosts_info_and_seed_performance(make_client: Any) -> None:
    async with make_client("project44") as client:
        ctx = client.hub.contexts["project44"]
        ctx.store.clear()
        t0 = time.perf_counter()
        seed_project44(ctx)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.3

        info = await client.get(f"{BASE}/_emulator/info")
        assert info.status_code == 200
        meta = info.json()
        assert meta["name"] == "project44"
        assert meta["default_port"] == 44155
        assert set(meta["hosts"]) == {"na12.api.project44.com", "eu12.api.project44.com", "api.project44.com"}
        assert {"post_milestone", "trigger_delay", "deliver_shipment"}.issubset(set(meta["actions"]))

        for host in (BASE, EU_BASE, API_BASE):
            resp = await client.get(f"{host}/api/v4/shipments", headers=_basic())
            assert resp.status_code == 200
            assert resp.json()["totalCount"] == 20


@pytest.mark.asyncio
async def test_auth_oauth2_basic_bearer_and_expiry(make_client: Any) -> None:
    async with make_client("project44") as client:
        # Missing auth -> 401 Project44 envelope
        r = await client.get(f"{BASE}/api/v4/shipments")
        _assert_p44_error(r, 401)

        # Invalid Basic auth -> 401
        r = await client.get(f"{BASE}/api/v4/shipments", headers=_basic("p44_client_local", "wrong"))
        _assert_p44_error(r, 401)

        # OAuth2 token endpoint requires form-encoded
        r = await client.post(
            f"{BASE}/api/v4/oauth2/token",
            json={
                "grant_type": "client_credentials",
                "client_id": "p44_client_local",
                "client_secret": "p44_secret_local",
            },
        )
        assert r.status_code == 400
        assert r.json()["error"] == "invalid_request"

        # OAuth2 unsupported grant type
        r = await client.post(
            f"{BASE}/api/v4/oauth2/token",
            data={
                "grant_type": "password",
                "client_id": "p44_client_local",
                "client_secret": "p44_secret_local",
            },
        )
        assert r.status_code == 400
        assert r.json()["error"] == "unsupported_grant_type"

        # OAuth2 wrong secret for default client
        r = await client.post(
            f"{BASE}/api/v4/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "p44_client_local",
                "client_secret": "bad",
            },
        )
        assert r.status_code == 401
        assert r.json()["error"] == "invalid_client"

        # OAuth2 valid client_credentials via form fields
        r = await client.post(
            f"{BASE}/api/v4/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "p44_client_local",
                "client_secret": "p44_secret_local",
            },
        )
        assert r.status_code == 200
        tok = r.json()
        assert tok["token_type"] == "Bearer"
        assert tok["expires_in"] == 3600
        assert tok["access_token"].startswith("p44_tok_")

        r = await client.get(f"{BASE}/api/v4/shipments", headers=bearer(tok["access_token"]))
        assert r.status_code == 200
        assert r.json()["totalCount"] == 20

        # OAuth2 valid client_credentials via Basic header
        r = await client.post(
            f"{BASE}/api/v4/oauth2/token",
            headers=_basic(),
            data={"grant_type": "client_credentials"},
        )
        assert r.status_code == 200
        tok2 = r.json()["access_token"]
        assert (await client.get(f"{BASE}/api/v4/shipments", headers=bearer(tok2))).status_code == 200

        # Expired control-plane token -> 401
        short_tok = await mint(client, BASE, user="p035", expires_in=60)
        assert (await client.get(f"{BASE}/api/v4/shipments", headers=bearer(short_tok))).status_code == 200
        client.hub.clock.advance(timedelta(seconds=120))
        expired = await client.get(f"{BASE}/api/v4/shipments", headers=bearer(short_tok))
        _assert_p44_error(expired, 401)


@pytest.mark.asyncio
async def test_rbac_admin_vs_delegated_employee(make_client: Any) -> None:
    async with make_client("project44") as client:
        admin_tok = await mint(client, BASE, user="p035")
        maya_tok = await mint(client, BASE, user="p018")
        app_tok = await mint(client, BASE, app_only=True)

        # Admin and app-only see all 20 seeded shipments
        admin_list = (await client.get(f"{BASE}/api/v4/shipments", headers=bearer(admin_tok))).json()
        app_list = (await client.get(f"{BASE}/api/v4/shipments", headers=bearer(app_tok))).json()
        assert admin_list["totalCount"] == 20
        assert app_list["totalCount"] == 20

        # Maya (p018, New York office + owned clients) sees a strict subset
        maya_list = (await client.get(f"{BASE}/api/v4/shipments", headers=bearer(maya_tok))).json()
        assert 0 < maya_list["totalCount"] < 20
        visible_ids = {s["id"] for s in maya_list["results"]}

        # fo-0002 is wh-02 (New York) & c002 (owned by p018) -> visible to Maya
        fo2_id = stable_guid("project44", "shipment", "fo-0002")
        assert fo2_id in visible_ids
        r = await client.get(f"{BASE}/api/v4/shipments/{fo2_id}", headers=bearer(maya_tok))
        assert r.status_code == 200

        # fo-0001 is wh-01 (Toronto) & c001 (not owned by p018) -> 403 for Maya
        fo1_id = stable_guid("project44", "shipment", "fo-0001")
        assert fo1_id not in visible_ids
        r = await client.get(f"{BASE}/api/v4/shipments/{fo1_id}", headers=bearer(maya_tok))
        _assert_p44_error(r, 403)

        # Maya cannot delete even a visible shipment -> 403
        r = await client.delete(f"{BASE}/api/v4/shipments/{fo2_id}", headers=bearer(maya_tok))
        _assert_p44_error(r, 403)

        # Maya cannot administer webhooks (GET/POST/DELETE -> 403)
        _assert_p44_error(await client.get(f"{BASE}/api/v4/webhooks", headers=bearer(maya_tok)), 403)
        _assert_p44_error(
            await client.post(
                f"{BASE}/api/v4/webhooks",
                headers=bearer(maya_tok),
                json={"url": "https://hooks.example/p44"},
            ),
            403,
        )

        # Admin can create webhook and Maya gets 403 deleting it
        hook = (
            await client.post(
                f"{BASE}/api/v4/webhooks",
                headers=bearer(admin_tok),
                json={"url": "https://hooks.example/p44", "eventTypes": ["SHIPMENT_STATUS_UPDATE"]},
            )
        ).json()
        _assert_p44_error(
            await client.delete(f"{BASE}/api/v4/webhooks/{hook['id']}", headers=bearer(maya_tok)),
            403,
        )

        # Quotes scoping: Maya sees quotes for her office/clients and gets 403 on wh-01/c001 quote
        q_wh1 = stable_guid("project44", "quote", "wh-01", "c001")
        q_wh2 = stable_guid("project44", "quote", "wh-02", "c002")
        assert (
            await client.get(f"{BASE}/api/v4/ltl/quotes/rates/{q_wh2}", headers=bearer(maya_tok))
        ).status_code == 200
        _assert_p44_error(
            await client.get(f"{BASE}/api/v4/ltl/quotes/rates/{q_wh1}", headers=bearer(maya_tok)),
            403,
        )

        # Dock appointment scoping: Maya can book in wh-02 (NY), gets 403 in wh-01 (Toronto)
        _assert_p44_error(
            await client.post(
                f"{BASE}/api/v4/appointments",
                headers=bearer(maya_tok),
                json={
                    "warehouseId": "wh-01",
                    "dockDoor": "DOCK-07",
                    "startDateTime": "2026-10-17T10:00:00Z",
                    "endDateTime": "2026-10-17T12:00:00Z",
                },
            ),
            403,
        )
        ok_appt = await client.post(
            f"{BASE}/api/v4/appointments",
            headers=bearer(maya_tok),
            json={
                "warehouseId": "wh-02",
                "dockDoor": "DOCK-07",
                "startDateTime": "2026-10-17T10:00:00Z",
                "endDateTime": "2026-10-17T12:00:00Z",
            },
        )
        assert ok_appt.status_code == 201


@pytest.mark.asyncio
async def test_seeded_world_reconciliation(make_client: Any) -> None:
    async with make_client("project44") as client:
        world = client.hub.world
        resp = await client.get(f"{BASE}/api/v4/shipments?size=50", headers=_basic())
        assert resp.status_code == 200
        data = resp.json()
        assert data["totalCount"] == len(world.fulfillment_orders)
        shipments = {s["id"]: s for s in data["results"]}
        warehouses = {w.id: w for w in world.warehouses}
        clients = {c.id: c for c in world.clients}

        modes_seen: set[str] = set()
        for fo in world.fulfillment_orders:
            sid = stable_guid("project44", "shipment", fo.id)
            assert sid in shipments
            s = shipments[sid]
            modes_seen.add(s["mode"])

            id_map = {i["type"]: i["value"] for i in s["shipmentIdentifiers"]}
            assert id_map["ORDER"] == fo.order_number
            assert id_map["BILL_OF_LADING"] == f"BOL-{fo.id.upper()}"
            assert id_map["PRO"] == fo.tracking_number
            assert id_map["CUSTOMER_REFERENCE"] == fo.reference_id

            wh = warehouses[fo.warehouse_id]
            cl = clients[fo.client_id]
            origin, dest = s["shipmentStops"][0], s["shipmentStops"][1]
            assert origin["stopNumber"] == 1
            assert origin["location"]["warehouseId"] == wh.id
            assert origin["location"]["address"]["city"] == wh.address.city
            assert origin["location"]["geoCoordinates"]["latitude"] == wh.latitude
            assert dest["stopNumber"] == 2
            assert dest["location"]["clientId"] == cl.id
            assert dest["location"]["address"]["city"] == fo.destination.city
            assert s["predictedEta"] is not None
            assert s["latestStatusUpdate"] is not None

        assert modes_seen == {"TL", "LTL", "PARCEL", "OCEAN", "AIR"}


@pytest.mark.asyncio
async def test_shipment_crud_identifier_search_and_pagination(make_client: Any) -> None:
    async with make_client("project44") as client:
        headers = _basic()

        # Pagination: 20 items, size=7 -> 3 pages (7, 7, 6)
        p0 = (await client.get(f"{BASE}/api/v4/shipments?page=0&size=7", headers=headers)).json()
        p1 = (await client.get(f"{BASE}/api/v4/shipments?page=1&size=7", headers=headers)).json()
        p2 = (await client.get(f"{BASE}/api/v4/shipments?page=2&size=7", headers=headers)).json()
        assert len(p0["results"]) == 7 and p0["hasMore"] is True and p0["totalCount"] == 20
        assert len(p1["results"]) == 7 and p1["hasMore"] is True
        assert len(p2["results"]) == 6 and p2["hasMore"] is False
        all_ids = [s["id"] for s in p0["results"] + p1["results"] + p2["results"]]
        assert len(set(all_ids)) == 20

        # Invalid pagination -> 400
        _assert_p44_error(await client.get(f"{BASE}/api/v4/shipments?page=-1", headers=headers), 400)
        _assert_p44_error(await client.get(f"{BASE}/api/v4/shipments?size=101", headers=headers), 400)

        # Identifier search: BILL_OF_LADING and ORDER
        bol_res = (
            await client.get(
                f"{BASE}/api/v4/shipments",
                params={"identifierType": "BILL_OF_LADING", "identifierValue": "BOL-FO-0004"},
                headers=headers,
            )
        ).json()
        assert bol_res["totalCount"] == 1
        assert bol_res["results"][0]["id"] == stable_guid("project44", "shipment", "fo-0004")

        order_res = (
            await client.get(
                f"{BASE}/api/v4/shipments",
                params={"identifierType": "ORDER", "identifierValue": "HAG-2026-1001"},
                headers=headers,
            )
        ).json()
        assert order_res["totalCount"] == 1
        assert order_res["results"][0]["id"] == stable_guid("project44", "shipment", "fo-0001")

        # Create multimodal shipment
        create_payload = {
            "mode": "TL",
            "carrierIdentifier": {"type": "SCAC", "value": "JBHT"},
            "shipmentIdentifiers": [
                {"type": "BILL_OF_LADING", "value": "BOL-CUSTOM-9001"},
                {"type": "ORDER", "value": "ORD-CUSTOM-9001"},
            ],
            "shipmentStops": [
                {
                    "stopNumber": 1,
                    "stopType": "ORIGIN",
                    "appointmentWindow": {
                        "startDateTime": "2026-10-16T08:00:00Z",
                        "endDateTime": "2026-10-16T10:00:00Z",
                    },
                    "location": {
                        "name": "Chicago Hub",
                        "warehouseId": "wh-03",
                        "address": {
                            "addressLines": ["233 South Wacker Drive"],
                            "city": "Chicago",
                            "state": "IL",
                            "postalCode": "60606",
                            "country": "US",
                        },
                        "geoCoordinates": {"latitude": 41.8781, "longitude": -87.6298},
                    },
                },
                {
                    "stopNumber": 2,
                    "stopType": "DESTINATION",
                    "appointmentWindow": {
                        "startDateTime": "2026-10-17T14:00:00Z",
                        "endDateTime": "2026-10-17T18:00:00Z",
                    },
                    "location": {
                        "name": "New York Receiving",
                        "address": {
                            "addressLines": ["350 Fifth Avenue"],
                            "city": "New York",
                            "state": "NY",
                            "postalCode": "10118",
                            "country": "US",
                        },
                        "geoCoordinates": {"latitude": 40.7128, "longitude": -74.0060},
                    },
                },
            ],
            "equipmentIdentifiers": [{"type": "TRAILER_ID", "value": "TRL-9001"}],
            "attributes": [{"name": "priority", "value": "HIGH"}],
        }
        created = await client.post(f"{BASE}/api/v4/shipments", headers=headers, json=create_payload)
        assert created.status_code == 201
        ship = created.json()
        sid = ship["id"]
        assert ship["mode"] == "TL"
        assert ship["status"] == "CREATED"
        assert ship["predictedEta"]["distanceRemainingKm"] > 1000

        # Update shipment via PUT
        updated = await client.put(
            f"{BASE}/api/v4/shipments/{sid}",
            headers=headers,
            json={"status": "DISPATCHED", "carrierIdentifier": {"type": "DOT_NUMBER", "value": "208456"}},
        )
        assert updated.status_code == 200
        assert updated.json()["status"] == "DISPATCHED"
        assert updated.json()["carrierIdentifier"] == {"type": "DOT_NUMBER", "value": "208456"}

        # Delete shipment via DELETE
        deleted = await client.delete(f"{BASE}/api/v4/shipments/{sid}", headers=headers)
        assert deleted.status_code == 204
        _assert_p44_error(await client.get(f"{BASE}/api/v4/shipments/{sid}", headers=headers), 404)


@pytest.mark.asyncio
async def test_tracking_events_and_eta_delay_risk(make_client: Any) -> None:
    async with make_client("project44") as client:
        headers = _basic()
        # Create a clean shipment from Chicago -> New York with known scheduled delivery window
        created = await client.post(
            f"{BASE}/api/v4/shipments",
            headers=headers,
            json={
                "mode": "TL",
                "carrierIdentifier": {"type": "SCAC", "value": "ODFL"},
                "shipmentIdentifiers": [{"type": "BILL_OF_LADING", "value": "BOL-ETA-01"}],
                "shipmentStops": [
                    {
                        "stopNumber": 1,
                        "stopType": "ORIGIN",
                        "appointmentWindow": {
                            "startDateTime": "2026-10-16T08:00:00Z",
                            "endDateTime": "2026-10-16T09:00:00Z",
                        },
                        "location": {
                            "name": "Chicago FC",
                            "geoCoordinates": {"latitude": 41.8781, "longitude": -87.6298},
                        },
                    },
                    {
                        "stopNumber": 2,
                        "stopType": "DESTINATION",
                        "appointmentWindow": {
                            "startDateTime": "2026-10-17T08:00:00Z",
                            "endDateTime": "2026-10-17T10:00:00Z",
                        },
                        "location": {
                            "name": "New York Client",
                            "geoCoordinates": {"latitude": 40.7128, "longitude": -74.0060},
                        },
                    },
                ],
            },
        )
        sid = created.json()["id"]

        # 1. On-time position near Philadelphia (~130km from NYC, ~1.6h travel) on 2026-10-17T06:00Z -> ON_TIME
        ev1 = await client.post(
            f"{BASE}/api/v4/shipments/{sid}/events",
            headers=headers,
            json={
                "eventType": "POSITION",
                "timestamp": "2026-10-17T06:00:00Z",
                "geoCoordinates": {"latitude": 39.9526, "longitude": -75.1652},
                "description": "Passing Philadelphia on I-95N.",
            },
        )
        assert ev1.status_code == 201
        d1 = ev1.json()
        assert d1["shipmentStatus"] == "IN_TRANSIT"
        assert d1["predictedEta"]["delayRisk"] == "ON_TIME"
        assert 100.0 < d1["predictedEta"]["distanceRemainingKm"] < 200.0

        # 2. Minor traffic delay pushing ETA 60 min past window -> AT_RISK
        ev2 = await client.post(
            f"{BASE}/api/v4/shipments/{sid}/events",
            headers=headers,
            json={
                "eventType": "DELAYED_TRAFFIC",
                "timestamp": "2026-10-17T07:00:00Z",
                "geoCoordinates": {"latitude": 40.2206, "longitude": -74.7597},
                "delayMinutes": 200,
                "description": "Turnpike accident near Trenton.",
            },
        )
        assert ev2.status_code == 201
        d2 = ev2.json()
        assert d2["shipmentStatus"] == "EXCEPTION"
        assert d2["predictedEta"]["delayRisk"] in ("AT_RISK", "LATE")
        assert d2["predictedEta"]["delayMinutes"] >= 30

        # 3. Severe customs/delay push -> LATE
        ev3 = await client.post(
            f"{BASE}/api/v4/shipments/{sid}/events",
            headers=headers,
            json={
                "eventType": "CUSTOMS_HOLD",
                "timestamp": "2026-10-17T08:00:00Z",
                "delayMinutes": 360,
                "description": "Extended inspection hold.",
            },
        )
        assert ev3.status_code == 201
        assert ev3.json()["predictedEta"]["delayRisk"] == "LATE"
        assert ev3.json()["predictedEta"]["delayMinutes"] > 120

        # Check /tracking, /eta, /events endpoints
        eta_resp = (await client.get(f"{BASE}/api/v4/shipments/{sid}/eta", headers=headers)).json()
        assert eta_resp["shipmentId"] == sid
        assert eta_resp["delayRisk"] == "LATE"
        assert eta_resp["currentLocation"] is not None

        trk_resp = (await client.get(f"{BASE}/api/v4/shipments/{sid}/tracking", headers=headers)).json()
        assert trk_resp["status"] == "EXCEPTION"
        assert len(trk_resp["events"]) == 3

        evs_resp = (
            await client.get(f"{BASE}/api/v4/shipments/{sid}/events?page=0&size=2", headers=headers)
        ).json()
        assert evs_resp["totalCount"] == 3
        assert len(evs_resp["results"]) == 2
        assert evs_resp["hasMore"] is True

        # 4. Deliver shipment -> distanceRemainingKm = 0.0, status = DELIVERED
        ev4 = await client.post(
            f"{BASE}/api/v4/shipments/{sid}/events",
            headers=headers,
            json={
                "eventType": "DELIVERED",
                "timestamp": "2026-10-17T09:45:00Z",
                "description": "Signed at loading bay 3.",
            },
        )
        assert ev4.status_code == 201
        assert ev4.json()["shipmentStatus"] == "DELIVERED"
        assert ev4.json()["predictedEta"]["distanceRemainingKm"] == 0.0
        assert ev4.json()["predictedEta"]["delayRisk"] == "ON_TIME"


@pytest.mark.asyncio
async def test_ltl_multi_carrier_rate_quoting(make_client: Any) -> None:
    async with make_client("project44") as client:
        headers = _basic()
        base_req = {
            "originAddress": {
                "addressLines": ["233 South Wacker Drive"],
                "city": "Chicago",
                "state": "IL",
                "postalCode": "60606",
                "country": "US",
            },
            "destinationAddress": {
                "addressLines": ["350 Fifth Avenue"],
                "city": "New York",
                "state": "NY",
                "postalCode": "10118",
                "country": "US",
            },
            "lineItems": [
                {
                    "totalWeight": 1500,
                    "weightUnit": "LB",
                    "freightClass": "70",
                    "packagingType": "PALLET",
                    "packageUnits": 2,
                }
            ],
            "accessorialServices": [],
        }

        r_low = await client.post(f"{BASE}/api/v4/ltl/quotes/rates/query", headers=headers, json=base_req)
        assert r_low.status_code == 200
        q_low = r_low.json()
        carriers = {q["carrierIdentifier"]["value"]: q for q in q_low["rateQuotes"]}
        assert set(carriers) == {"FEDX", "ODFL", "XPO", "SAIA"}

        for quote in carriers.values():
            detail = quote["rateQuoteDetail"]
            assert quote["transitDays"] >= 1
            assert quote["guaranteedDeliveryDate"]
            assert (
                round(quote["baseRate"] + quote["fuelSurcharge"] + quote["accessorialCharges"], 2)
                == quote["totalCharge"]
            )
            assert detail["total"] == quote["totalCharge"]
            assert quote["accessorialCharges"] == 0.0

        # Retrieve quote by ID
        fetched = await client.get(f"{BASE}/api/v4/ltl/quotes/rates/{q_low['quoteId']}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.json()["quoteId"] == q_low["quoteId"]

        # Higher freight class (250) + accessorials (LIFTGATE_DELIVERY, INSIDE_DELIVERY, TEMP_CONTROLLED)
        high_req = {
            **base_req,
            "lineItems": [
                {
                    "totalWeight": 1500,
                    "weightUnit": "LB",
                    "freightClass": "250",
                    "packagingType": "PALLET",
                    "packageUnits": 2,
                }
            ],
            "accessorialServices": ["LIFTGATE_DELIVERY", "INSIDE_DELIVERY", "TEMP_CONTROLLED"],
        }
        r_high = await client.post(f"{BASE}/api/v4/ltl/quotes/rates/query", headers=headers, json=high_req)
        assert r_high.status_code == 200
        q_high = r_high.json()
        high_carriers = {q["carrierIdentifier"]["value"]: q for q in q_high["rateQuotes"]}

        for scac in ("FEDX", "ODFL", "XPO", "SAIA"):
            assert high_carriers[scac]["baseRate"] > carriers[scac]["baseRate"]
            assert high_carriers[scac]["accessorialCharges"] > 400.0
            assert len(high_carriers[scac]["rateQuoteDetail"]["accessorialCharges"]) == 3
            assert high_carriers[scac]["totalCharge"] > carriers[scac]["totalCharge"]

        # Invalid freight class & accessorial -> 400
        bad_class = {**base_req, "lineItems": [{**base_req["lineItems"][0], "freightClass": "999"}]}
        _assert_p44_error(
            await client.post(f"{BASE}/api/v4/ltl/quotes/rates/query", headers=headers, json=bad_class),
            400,
        )
        bad_acc = {**base_req, "accessorialServices": ["ROCKET_LAUNCH"]}
        _assert_p44_error(
            await client.post(f"{BASE}/api/v4/ltl/quotes/rates/query", headers=headers, json=bad_acc),
            400,
        )


@pytest.mark.asyncio
async def test_dock_appointments_conflict_and_transitions(make_client: Any) -> None:
    async with make_client("project44") as client:
        headers = _basic()
        fo1_id = stable_guid("project44", "shipment", "fo-0001")

        # Book DOCK-05 at wh-01 from 10:00 to 12:00
        a1 = await client.post(
            f"{BASE}/api/v4/appointments",
            headers=headers,
            json={
                "warehouseId": "wh-01",
                "dockDoor": "DOCK-05",
                "shipmentId": fo1_id,
                "startDateTime": "2026-10-18T10:00:00Z",
                "endDateTime": "2026-10-18T12:00:00Z",
                "driverName": "Alex Rivera",
            },
        )
        assert a1.status_code == 201
        appt1 = a1.json()
        assert appt1["status"] == "SCHEDULED"

        # Overlapping slot on same warehouse + same dock door -> 409 Conflict!
        conflict = await client.post(
            f"{BASE}/api/v4/appointments",
            headers=headers,
            json={
                "warehouseId": "wh-01",
                "dockDoor": "DOCK-05",
                "startDateTime": "2026-10-18T11:00:00Z",
                "endDateTime": "2026-10-18T13:00:00Z",
            },
        )
        err = _assert_p44_error(conflict, 409)
        assert err["errors"][0]["diagnostic"] == "DOCK_SLOT_CONFLICT"

        # Same time window on a different dock door -> 201 OK
        a2 = await client.post(
            f"{BASE}/api/v4/appointments",
            headers=headers,
            json={
                "warehouseId": "wh-01",
                "dockDoor": "DOCK-06",
                "startDateTime": "2026-10-18T11:00:00Z",
                "endDateTime": "2026-10-18T13:00:00Z",
            },
        )
        assert a2.status_code == 201
        appt2 = a2.json()

        # Back-to-back non-overlapping window on DOCK-05 (12:00-14:00) -> 201 OK
        a3 = await client.post(
            f"{BASE}/api/v4/appointments",
            headers=headers,
            json={
                "warehouseId": "wh-01",
                "dockDoor": "DOCK-05",
                "startDateTime": "2026-10-18T12:00:00Z",
                "endDateTime": "2026-10-18T14:00:00Z",
            },
        )
        assert a3.status_code == 201

        # Trying to move appt2 onto DOCK-05 overlapping appt1 -> 409 Conflict!
        _assert_p44_error(
            await client.patch(
                f"{BASE}/api/v4/appointments/{appt2['id']}",
                headers=headers,
                json={"dockDoor": "DOCK-05"},
            ),
            409,
        )

        # Invalid direct transition SCHEDULED -> CHECKED_OUT -> 409
        _assert_p44_error(
            await client.patch(
                f"{BASE}/api/v4/appointments/{appt1['id']}",
                headers=headers,
                json={"status": "CHECKED_OUT"},
            ),
            409,
        )

        # Valid transitions: SCHEDULED -> CHECKED_IN -> CHECKED_OUT
        cin = await client.patch(
            f"{BASE}/api/v4/appointments/{appt1['id']}",
            headers=headers,
            json={"status": "CHECKED_IN"},
        )
        assert cin.status_code == 200
        assert cin.json()["status"] == "CHECKED_IN"
        assert cin.json()["checkedInDateTime"] is not None

        cout = await client.patch(
            f"{BASE}/api/v4/appointments/{appt1['id']}",
            headers=headers,
            json={"status": "CHECKED_OUT"},
        )
        assert cout.status_code == 200
        assert cout.json()["status"] == "CHECKED_OUT"
        assert cout.json()["checkedOutDateTime"] is not None

        # Once checked out, the 10:00-12:00 slot on DOCK-05 is free again!
        rebooked = await client.post(
            f"{BASE}/api/v4/appointments",
            headers=headers,
            json={
                "warehouseId": "wh-01",
                "dockDoor": "DOCK-05",
                "startDateTime": "2026-10-18T10:30:00Z",
                "endDateTime": "2026-10-18T11:30:00Z",
            },
        )
        assert rebooked.status_code == 201

        # Delete appointment -> 204
        assert (
            await client.delete(f"{BASE}/api/v4/appointments/{rebooked.json()['id']}", headers=headers)
        ).status_code == 204


@pytest.mark.asyncio
async def test_webhooks_hmac_and_actions(make_client: Any) -> None:
    received: list[tuple[dict[str, str], bytes]] = []
    receiver = FastAPI()

    @receiver.post("/p44/hook")
    async def handle_hook(request: Request) -> dict[str, bool]:
        body = await request.body()
        received.append((dict(request.headers), body))
        return {"ok": True}

    async with make_client("project44") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        headers = _basic()
        secret = "p44_super_secret_hmac_key"

        wh = await client.post(
            f"{BASE}/api/v4/webhooks",
            headers=headers,
            json={
                "url": "https://consumer.example/p44/hook",
                "secret": secret,
                "eventTypes": [
                    "SHIPMENT_STATUS_UPDATE",
                    "SHIPMENT_ETA_UPDATE",
                    "SHIPMENT_EXCEPTION",
                    "SHIPMENT_DELIVERED",
                    "APPOINTMENT_UPDATED",
                ],
            },
        )
        assert wh.status_code == 201
        hook_id = wh.json()["id"]

        sid = stable_guid("project44", "shipment", "fo-0001")

        # Action 1: post_milestone
        r1 = await client.post(
            f"{BASE}/_emulator/actions/post_milestone",
            json={
                "shipmentId": sid,
                "eventType": "IN_TRANSIT",
                "geoCoordinates": {"latitude": 43.1, "longitude": -79.2},
                "description": "Passing QEW corridor.",
            },
        )
        assert r1.status_code == 200
        assert r1.json()["shipment"]["status"] == "IN_TRANSIT"

        # Action 2: trigger_delay
        r2 = await client.post(
            f"{BASE}/_emulator/actions/trigger_delay",
            json={"shipmentId": sid, "eventType": "DELAYED_TRAFFIC", "delayMinutes": 240},
        )
        assert r2.status_code == 200
        assert r2.json()["shipment"]["status"] == "EXCEPTION"
        assert r2.json()["predictedEta"]["delayRisk"] in ("AT_RISK", "LATE")

        # Action 3: deliver_shipment
        r3 = await client.post(
            f"{BASE}/_emulator/actions/deliver_shipment",
            json={"shipmentId": sid, "signedBy": "J. Receiver"},
        )
        assert r3.status_code == 200
        assert r3.json()["shipment"]["status"] == "DELIVERED"
        assert r3.json()["predictedEta"]["distanceRemainingKm"] == 0.0

        # Appointment creation emits APPOINTMENT_UPDATED
        await client.post(
            f"{BASE}/api/v4/appointments",
            headers=headers,
            json={
                "warehouseId": "wh-01",
                "dockDoor": "DOCK-08",
                "startDateTime": "2026-10-19T08:00:00Z",
                "endDateTime": "2026-10-19T10:00:00Z",
            },
        )

        # Verify every single delivery has a valid X-P44-Signature HMAC-SHA256 hex digest
        seen_types: set[str] = set()
        for req_headers, raw_body in received:
            sig = req_headers.get("x-p44-signature")
            ev_type = req_headers.get("x-p44-event-type")
            assert sig == hmac_sha256_hex(secret, raw_body)
            assert ev_type is not None
            payload = json.loads(raw_body.decode())
            assert payload["eventType"] == ev_type
            seen_types.add(ev_type)

        assert {
            "SHIPMENT_STATUS_UPDATE",
            "SHIPMENT_ETA_UPDATE",
            "SHIPMENT_EXCEPTION",
            "SHIPMENT_DELIVERED",
            "APPOINTMENT_UPDATED",
        }.issubset(seen_types)

        # Delete webhook stops deliveries
        count_before = len(received)
        assert (await client.delete(f"{BASE}/api/v4/webhooks/{hook_id}", headers=headers)).status_code == 204
        await client.post(
            f"{BASE}/_emulator/actions/post_milestone",
            json={
                "shipmentId": sid,
                "eventType": "POSITION",
                "geoCoordinates": {"latitude": 43.6, "longitude": -79.4},
            },
        )
        assert len(received) == count_before


@pytest.mark.asyncio
async def test_fault_injection_and_reset(make_client: Any) -> None:
    async with make_client("project44") as client:
        headers = _basic()

        # Inject a 429 fault -> Project44 envelope + Retry-After header
        f_resp = await client.post(
            f"{BASE}/_emulator/faults",
            json={"path": "/api/v4/shipments*", "status": 429, "times": 1},
        )
        assert f_resp.status_code == 200
        throttled = await client.get(f"{BASE}/api/v4/shipments", headers=headers)
        _assert_p44_error(throttled, 429)
        assert "retry-after" in {k.lower() for k in throttled.headers}

        # Next request succeeds normally
        ok = await client.get(f"{BASE}/api/v4/shipments", headers=headers)
        assert ok.status_code == 200
        assert ok.json()["totalCount"] == 20

        # Mutate state (delete a seeded shipment + add a webhook), then reset
        fo1_id = stable_guid("project44", "shipment", "fo-0001")
        assert (await client.delete(f"{BASE}/api/v4/shipments/{fo1_id}", headers=headers)).status_code == 204
        assert (await client.get(f"{BASE}/api/v4/shipments", headers=headers)).json()["totalCount"] == 19

        reset = await client.post(f"{BASE}/_emulator/reset")
        assert reset.status_code == 200
        assert (await client.get(f"{BASE}/api/v4/shipments", headers=headers)).json()["totalCount"] == 20
        assert (await client.get(f"{BASE}/api/v4/shipments/{fo1_id}", headers=headers)).status_code == 200
