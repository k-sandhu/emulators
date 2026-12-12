"""Tests for Samsara GPS feeds, vehicle stats, geofences, dispatch routes, HOS, webhooks, faults, and reset."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.testing.helpers import bearer

BASE = "https://api.samsara.com"
API_HEADERS = bearer("samsara_api_local")


def _make_webhook_receiver() -> tuple[httpx.ASGITransport, list[dict[str, object]]]:
    received: list[dict[str, object]] = []
    app = FastAPI()

    @app.post("/samsara-hook")
    async def receive(request: Request) -> dict[str, bool]:
        raw = await request.body()
        received.append(
            {
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "raw": raw,
                "json": json.loads(raw.decode("utf-8")),
            }
        )
        return {"ok": True}

    return httpx.ASGITransport(app=app), received


def _verify_samsara_sig(secret_b64: str, timestamp: str, raw_body: bytes, signature_header: str) -> bool:
    secret_bytes = base64.b64decode(secret_b64)
    expected = (
        "v1=" + hmac.new(secret_bytes, f"v1:{timestamp}:".encode() + raw_body, hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(expected, signature_header)


@pytest.mark.asyncio
async def test_locations_incremental_feed_and_vehicle_stats(make_client) -> None:
    async with make_client("samsara") as client:
        # Snapshot locations
        snap = await client.get(f"{BASE}/fleet/vehicles/locations", headers=API_HEADERS)
        assert snap.status_code == 200
        locs = snap.json()["data"]
        assert len(locs) == 12
        first_vid = locs[0]["id"]
        assert "latitude" in locs[0]["location"]
        assert "reverseGeo" in locs[0]["location"]

        # Incremental locations feed: initial call returns all 12 seeded points
        feed1 = await client.get(f"{BASE}/fleet/vehicles/locations/feed", headers=API_HEADERS)
        assert feed1.status_code == 200
        f1 = feed1.json()
        assert len(f1["data"]) == 12
        cursor1 = f1["pagination"]["endCursor"]
        assert cursor1
        assert f1["pagination"]["hasNextPage"] is False

        # Polling immediately with after=cursor1 returns 0 updates
        feed2 = await client.get(
            f"{BASE}/fleet/vehicles/locations/feed",
            headers=API_HEADERS,
            params={"after": cursor1},
        )
        assert feed2.status_code == 200
        assert feed2.json()["data"] == []
        assert feed2.json()["pagination"]["endCursor"] == cursor1

        # Stats endpoint validation + filtered fields
        bad_stats = await client.get(f"{BASE}/fleet/vehicles/stats", headers=API_HEADERS)
        assert bad_stats.status_code == 400
        bad_type = await client.get(f"{BASE}/fleet/vehicles/stats?types=bogus", headers=API_HEADERS)
        assert bad_type.status_code == 400

        stats_before = await client.get(
            f"{BASE}/fleet/vehicles/stats",
            headers=API_HEADERS,
            params={
                "types": "gps,obdOdometerMeters,fuelPercents,engineStates",
                "vehicleIds": first_vid,
            },
        )
        assert stats_before.status_code == 200
        sb = stats_before.json()["data"][0]
        assert sb["id"] == first_vid
        assert set(sb.keys()) >= {"gps", "obdOdometerMeters", "fuelPercents", "engineStates"}
        odo_before = sb["obdOdometerMeters"]["value"]

        # Single type filter returns only requested stat
        fuel_only = await client.get(
            f"{BASE}/fleet/vehicles/stats",
            headers=API_HEADERS,
            params={"types": "fuelPercents", "vehicleIds": first_vid},
        )
        assert fuel_only.status_code == 200
        fo_row = fuel_only.json()["data"][0]
        assert "fuelPercents" in fo_row
        assert "gps" not in fo_row
        assert "obdOdometerMeters" not in fo_row

        # Move vehicle via action -> updates stats & appends to locations feed
        move = await client.post(
            f"{BASE}/_emulator/actions/move_vehicle",
            json={
                "vehicleId": first_vid,
                "latitude": 43.7000,
                "longitude": -79.4000,
                "speed": 48.0,
                "heading": 180.0,
                "fuelPercent": 71,
                "engineState": "On",
                "reverseGeo": "Yonge St & Eglinton Ave, Toronto, ON",
            },
        )
        assert move.status_code == 200
        move_body = move.json()
        assert move_body["location"]["latitude"] == 43.7000
        assert move_body["stats"]["obdOdometerMeters"]["value"] > odo_before
        assert move_body["stats"]["fuelPercents"]["value"] == 71

        # Incremental feed now returns ONLY first_vid's new point
        feed3 = await client.get(
            f"{BASE}/fleet/vehicles/locations/feed",
            headers=API_HEADERS,
            params={"after": cursor1},
        )
        assert feed3.status_code == 200
        f3 = feed3.json()
        assert len(f3["data"]) == 1
        assert f3["data"][0]["id"] == first_vid
        assert len(f3["data"][0]["locations"]) == 1
        assert f3["data"][0]["locations"][0]["latitude"] == 43.7000
        assert f3["pagination"]["endCursor"] != cursor1

        # Polling again with new cursor returns empty
        feed4 = await client.get(
            f"{BASE}/fleet/vehicles/locations/feed",
            headers=API_HEADERS,
            params={"after": f3["pagination"]["endCursor"]},
        )
        assert feed4.json()["data"] == []


@pytest.mark.asyncio
async def test_geofences_circle_and_polygon_webhooks_and_hmac_signature(make_client) -> None:
    async with make_client("samsara") as client:
        transport, received = _make_webhook_receiver()
        client.hub.webhook_transport = transport

        # Register webhook with custom header
        wh_r = await client.post(
            f"{BASE}/webhooks",
            headers=API_HEADERS,
            json={
                "name": "Telemetry Alerts",
                "url": "https://receiver.example/samsara-hook",
                "eventTypes": [
                    "GeofenceEntry",
                    "GeofenceExit",
                    "VehicleFault",
                    "RouteStopETA",
                    "RouteStopArrival",
                    "RouteStopDeparture",
                    "DriverDutyStatusChanged",
                ],
                "customHeaders": [{"key": "X-Tenant-Env", "value": "halcyon-test"}],
            },
        )
        assert wh_r.status_code == 201
        hook = wh_r.json()
        secret_b64 = hook["secretKey"]
        assert len(base64.b64decode(secret_b64)) == 32

        # Create circular geofence address
        circ_r = await client.post(
            f"{BASE}/addresses",
            headers=API_HEADERS,
            json={
                "name": "Pearson Air Cargo Zone",
                "formattedAddress": "6301 Silver Dart Dr, Mississauga, ON",
                "geofence": {"circle": {"latitude": 43.6777, "longitude": -79.6248, "radiusMeters": 300}},
            },
        )
        assert circ_r.status_code == 201
        circ_addr = circ_r.json()["data"]

        # Create polygon geofence address
        poly_r = await client.post(
            f"{BASE}/addresses",
            headers=API_HEADERS,
            json={
                "name": "Harbourfront Yard Polygon",
                "formattedAddress": "100 Queens Quay E, Toronto, ON",
                "geofence": {
                    "polygon": {
                        "vertices": [
                            {"latitude": 43.6350, "longitude": -79.3750},
                            {"latitude": 43.6350, "longitude": -79.3600},
                            {"latitude": 43.6450, "longitude": -79.3600},
                            {"latitude": 43.6450, "longitude": -79.3750},
                        ]
                    }
                },
            },
        )
        assert poly_r.status_code == 201
        poly_addr = poly_r.json()["data"]

        # PATCH & GET address
        patch_addr = await client.patch(
            f"{BASE}/addresses/{circ_addr['id']}",
            headers=API_HEADERS,
            json={"notes": "Gate 4 clearance required"},
        )
        assert patch_addr.status_code == 200
        assert patch_addr.json()["data"]["notes"] == "Gate 4 clearance required"

        # Move veh-001 inside circular geofence -> GeofenceEntry (+ VehicleFault test)
        m1 = await client.post(
            f"{BASE}/_emulator/actions/move_vehicle",
            json={
                "vehicleId": "worldVehicleId:veh-001",
                "latitude": 43.6778,
                "longitude": -79.6249,
                "faultCode": "P0420",
            },
        )
        assert m1.status_code == 200
        assert any(a["id"] == circ_addr["id"] for a in m1.json()["geofenceEntries"])

        # Move veh-001 out of circle and into polygon -> GeofenceExit(circle) + GeofenceEntry(polygon)
        m2 = await client.post(
            f"{BASE}/_emulator/actions/move_vehicle",
            json={
                "vehicleId": "worldVehicleId:veh-001",
                "latitude": 43.6400,
                "longitude": -79.3675,
            },
        )
        assert m2.status_code == 200
        assert any(a["id"] == circ_addr["id"] for a in m2.json()["geofenceExits"])
        assert any(a["id"] == poly_addr["id"] for a in m2.json()["geofenceEntries"])

        # Move out of polygon -> GeofenceExit(polygon)
        m3 = await client.post(
            f"{BASE}/_emulator/actions/move_vehicle",
            json={
                "vehicleId": "worldVehicleId:veh-001",
                "latitude": 43.8000,
                "longitude": -79.1000,
            },
        )
        assert m3.status_code == 200
        assert any(a["id"] == poly_addr["id"] for a in m3.json()["geofenceExits"])

        # Verify every delivered webhook had valid v1= HMAC-SHA256 signature & custom header
        event_types = [item["json"]["eventType"] for item in received]
        assert "GeofenceEntry" in event_types
        assert "GeofenceExit" in event_types
        assert "VehicleFault" in event_types
        for item in received:
            hdrs = item["headers"]
            assert hdrs["x-tenant-env"] == "halcyon-test"
            ts = hdrs["x-samsara-timestamp"]
            sig = hdrs["x-samsara-signature"]
            assert sig.startswith("v1=")
            assert _verify_samsara_sig(secret_b64, ts, item["raw"], sig)

        # Clean up addresses & webhook CRUD
        assert (
            await client.delete(f"{BASE}/addresses/{poly_addr['id']}", headers=API_HEADERS)
        ).status_code == 204
        assert (
            await client.get(f"{BASE}/addresses/{poly_addr['id']}", headers=API_HEADERS)
        ).status_code == 404

        patch_wh = await client.patch(
            f"{BASE}/webhooks/{hook['id']}",
            headers=API_HEADERS,
            json={"name": "Telemetry Alerts v2", "eventTypes": ["GeofenceEntry"]},
        )
        assert patch_wh.status_code == 200
        assert patch_wh.json()["name"] == "Telemetry Alerts v2"
        assert (await client.get(f"{BASE}/webhooks", headers=API_HEADERS)).json()["data"][0]["id"] == hook[
            "id"
        ]
        assert (await client.delete(f"{BASE}/webhooks/{hook['id']}", headers=API_HEADERS)).status_code == 204


@pytest.mark.asyncio
async def test_dispatch_route_lifecycle_and_audit_logs_feed(make_client) -> None:
    async with make_client("samsara") as client:
        transport, received = _make_webhook_receiver()
        client.hub.webhook_transport = transport

        await client.post(
            f"{BASE}/webhooks",
            headers=API_HEADERS,
            json={
                "name": "Dispatch Events",
                "url": "https://receiver.example/samsara-hook",
                "eventTypes": ["RouteStopArrival", "RouteStopDeparture", "RouteStopETA"],
            },
        )

        # Baseline audit-logs cursor
        audit0 = (await client.get(f"{BASE}/fleet/routes/audit-logs/feed", headers=API_HEADERS)).json()
        assert len(audit0["data"]) == 4  # 4 seeded routes
        cursor = audit0["pagination"]["endCursor"]

        # Create a 2-stop dispatch route
        vehs = (await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS)).json()["data"]
        drvs = (await client.get(f"{BASE}/fleet/drivers", headers=API_HEADERS)).json()["data"]
        addrs = (await client.get(f"{BASE}/addresses", headers=API_HEADERS)).json()["data"]

        create_r = await client.post(
            f"{BASE}/fleet/routes",
            headers=API_HEADERS,
            json={
                "name": "Cold-Chain Express Run",
                "vehicleId": vehs[0]["id"],
                "driverId": drvs[0]["id"],
                "stops": [
                    {
                        "name": "Pickup Depot",
                        "addressId": addrs[0]["id"],
                        "state": "enRoute",
                        "scheduledArrivalTime": "2026-10-16T09:00:00Z",
                        "scheduledDepartureTime": "2026-10-16T09:20:00Z",
                    },
                    {
                        "name": "Client Dropoff",
                        "singleUseLocation": {
                            "address": "88 Queens Quay West, Toronto, ON",
                            "latitude": 43.6408,
                            "longitude": -79.3765,
                        },
                        "state": "scheduled",
                        "scheduledArrivalTime": "2026-10-16T10:00:00Z",
                        "scheduledDepartureTime": "2026-10-16T10:15:00Z",
                    },
                ],
                "notes": "Priority cold-chain",
            },
        )
        assert create_r.status_code == 201
        route = create_r.json()["data"]
        rid = route["id"]
        stop1_id = route["stops"][0]["id"]
        stop2_id = route["stops"][1]["id"]
        assert route["stops"][0]["eta"] is not None

        # Move vehicle while enRoute -> updates stop 1 ETA and emits RouteStopETA webhook
        move_eta = await client.post(
            f"{BASE}/_emulator/actions/move_vehicle",
            json={
                "vehicleId": vehs[0]["id"],
                "latitude": 43.6500,
                "longitude": -79.3800,
                "speed": 30.0,
            },
        )
        assert move_eta.status_code == 200
        assert any(u["routeId"] == rid and u["stopId"] == stop1_id for u in move_eta.json()["updatedEtas"])

        # Arrive at stop 1
        arr1 = await client.post(
            f"{BASE}/_emulator/actions/arrive_stop",
            json={"routeId": rid, "stopId": stop1_id},
        )
        assert arr1.status_code == 200
        assert arr1.json()["stop"]["state"] == "arrived"
        assert arr1.json()["stop"]["actualArrivalTime"] is not None
        assert arr1.json()["route"]["actualRouteStartTime"] is not None

        # Depart stop 1 -> advances stop 2 to enRoute
        dep1 = await client.post(
            f"{BASE}/_emulator/actions/depart_stop",
            json={"routeId": rid, "stopId": stop1_id},
        )
        assert dep1.status_code == 200
        assert dep1.json()["stop"]["state"] == "departed"
        assert dep1.json()["route"]["stops"][1]["state"] == "enRoute"

        # Arrive & depart stop 2 -> completes route (actualRouteEndTime populated)
        await client.post(f"{BASE}/_emulator/actions/arrive_stop", json={"routeId": rid, "stopId": stop2_id})
        dep2 = await client.post(
            f"{BASE}/_emulator/actions/depart_stop",
            json={"routeId": rid, "stopId": stop2_id, "state": "completed"},
        )
        assert dep2.status_code == 200
        assert dep2.json()["stop"]["state"] == "completed"
        assert dep2.json()["route"]["actualRouteEndTime"] is not None

        # Delete route
        assert (await client.delete(f"{BASE}/fleet/routes/{rid}", headers=API_HEADERS)).status_code == 204
        assert (await client.get(f"{BASE}/fleet/routes/{rid}", headers=API_HEADERS)).status_code == 404

        # Incremental audit logs feed captured full sequence
        audit1 = (
            await client.get(
                f"{BASE}/fleet/routes/audit-logs/feed",
                headers=API_HEADERS,
                params={"after": cursor},
            )
        ).json()
        ops = [entry["operation"] for entry in audit1["data"]]
        assert ops == [
            "routeCreated",
            "stopArrived",
            "stopDeparted",
            "stopArrived",
            "stopDeparted",
            "routeDeleted",
        ]

        # Route webhooks fired
        wh_types = [item["json"]["eventType"] for item in received]
        assert "RouteStopETA" in wh_types
        assert wh_types.count("RouteStopArrival") == 2
        assert wh_types.count("RouteStopDeparture") == 2


@pytest.mark.asyncio
async def test_hos_clocks_logs_and_duty_status_change(make_client) -> None:
    async with make_client("samsara") as client:
        transport, received = _make_webhook_receiver()
        client.hub.webhook_transport = transport

        await client.post(
            f"{BASE}/webhooks",
            headers=API_HEADERS,
            json={
                "name": "HOS Monitor",
                "url": "https://receiver.example/samsara-hook",
                "eventTypes": ["DriverDutyStatusChanged"],
            },
        )

        clocks_r = await client.get(f"{BASE}/fleet/hos/clocks", headers=API_HEADERS)
        assert clocks_r.status_code == 200
        clocks = clocks_r.json()["data"]
        assert len(clocks) == len(client.hub.world.fleet_drivers)

        # Verify world driver HOS conversion matches minutes * 60_000
        world_d0 = client.hub.world.fleet_drivers[0]
        drv0 = (
            await client.get(f"{BASE}/fleet/drivers/worldDriverId:{world_d0.id}", headers=API_HEADERS)
        ).json()["data"]
        clock0 = next(c for c in clocks if c["driver"]["id"] == drv0["id"])
        assert (
            clock0["clocks"]["drive"]["driveRemainingDurationMs"]
            == world_d0.hos_driving_remaining_min * 60_000
        )
        assert (
            clock0["clocks"]["shift"]["shiftRemainingDurationMs"] == world_d0.hos_shift_remaining_min * 60_000
        )
        assert (
            clock0["clocks"]["cycle"]["cycleRemainingDurationMs"]
            >= clock0["clocks"]["shift"]["shiftRemainingDurationMs"]
        )
        assert clock0["currentDutyStatus"]["hosStatusType"] in ("driving", "onDuty", "sleeperBed", "offDuty")

        # Change duty status -> sleeperBed
        chg = await client.post(
            f"{BASE}/_emulator/actions/change_duty_status",
            json={
                "driverId": drv0["id"],
                "hosStatusType": "sleeperBed",
                "remark": "Mandatory 10-hour rest break",
            },
        )
        assert chg.status_code == 200
        assert chg.json()["currentDutyStatus"]["hosStatusType"] == "sleeperBed"

        # HOS logs reflect closed previous segment and new open sleeperBed segment
        logs_r = await client.get(
            f"{BASE}/fleet/hos/logs",
            headers=API_HEADERS,
            params={"driverIds": drv0["id"]},
        )
        assert logs_r.status_code == 200
        segments = logs_r.json()["data"][0]["hosLogs"]
        assert len(segments) == 3
        assert segments[-2]["logEndTime"] is not None
        assert segments[-1]["hosStatusType"] == "sleeperBed"
        assert segments[-1]["logEndTime"] is None
        assert segments[-1]["remark"] == "Mandatory 10-hour rest break"

        # DriverDutyStatusChanged webhook emitted
        assert len(received) == 1
        assert received[0]["json"]["eventType"] == "DriverDutyStatusChanged"
        assert received[0]["json"]["data"]["currentDutyStatus"] == "sleeperBed"


@pytest.mark.asyncio
async def test_fault_injection_and_reset(make_client) -> None:
    async with make_client("samsara") as client:
        # Inject a 429 rate-limit fault on /fleet/vehicles
        add_fault = await client.post(
            f"{BASE}/_emulator/faults",
            json={"method": "GET", "path": "/fleet/vehicles", "status": 429, "times": 1},
        )
        assert add_fault.status_code == 200

        r429 = await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS)
        assert r429.status_code == 429
        assert "Retry-After" in r429.headers
        assert "message" in r429.json() and "requestId" in r429.json()

        # Next request succeeds
        r200 = await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS)
        assert r200.status_code == 200

        # Mutate state and reset
        await client.post(
            f"{BASE}/fleet/drivers",
            headers=API_HEADERS,
            json={"name": "Temp Driver", "username": "temp.driver"},
        )
        assert len((await client.get(f"{BASE}/fleet/drivers", headers=API_HEADERS)).json()["data"]) == 13

        reset = await client.post(f"{BASE}/_emulator/reset")
        assert reset.status_code == 200
        assert len((await client.get(f"{BASE}/fleet/drivers", headers=API_HEADERS)).json()["data"]) == 12
