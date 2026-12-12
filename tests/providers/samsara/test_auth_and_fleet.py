"""Tests for Samsara authentication, OAuth 2.0, RBAC, world reconciliation, vehicles, drivers, and pagination."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

BASE = "https://api.samsara.com"
EU_BASE = "https://api.eu.samsara.com"
API_HEADERS = bearer("samsara_api_local")


@pytest.mark.asyncio
async def test_auth_modes_and_error_envelope(make_client) -> None:
    async with make_client("samsara") as client:
        # Missing auth -> 401 with Samsara error envelope
        r = await client.get(f"{BASE}/fleet/vehicles")
        assert r.status_code == 401
        err = r.json()
        assert "message" in err and "requestId" in err

        # Invalid token -> 401
        r = await client.get(f"{BASE}/fleet/vehicles", headers=bearer("bad_token"))
        assert r.status_code == 401
        assert "requestId" in r.json()

        # Default API key works on both US and EU hosts
        r_us = await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS)
        assert r_us.status_code == 200
        r_eu = await client.get(f"{EU_BASE}/fleet/vehicles", headers=API_HEADERS)
        assert r_eu.status_code == 200
        assert len(r_us.json()["data"]) == len(r_eu.json()["data"]) == 12

        # OAuth 2.0 client_credentials grant (form-encoded)
        tok_r = await client.post(
            f"{BASE}/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "fleet-sync",
                "client_secret": "test-secret",
                "scope": "fleet:read fleet:write",
            },
        )
        assert tok_r.status_code == 200
        oauth_tok = tok_r.json()["access_token"]
        r_oauth = await client.get(f"{BASE}/fleet/vehicles", headers=bearer(oauth_tok))
        assert r_oauth.status_code == 200
        assert len(r_oauth.json()["data"]) == 12

        # OAuth 2.0 authorization_code + refresh_token flow for delegated user p018
        auth_r = await client.get(
            f"{BASE}/oauth2/authorize",
            params={
                "client_id": "dispatch-web",
                "redirect_uri": "https://app.example/cb",
                "response_type": "code",
                "state": "xyz",
                "login_hint": "p018",
            },
            follow_redirects=False,
        )
        assert auth_r.status_code == 302
        qs = parse_qs(urlsplit(auth_r.headers["location"]).query)
        code = qs["code"][0]
        assert qs["state"] == ["xyz"]

        ex_r = await client.post(
            f"{BASE}/oauth2/token",
            json={
                "grant_type": "authorization_code",
                "client_id": "dispatch-web",
                "code": code,
                "redirect_uri": "https://app.example/cb",
            },
        )
        assert ex_r.status_code == 200
        ex_body = ex_r.json()
        assert ex_body["token_type"] == "Bearer"
        assert ex_body["refresh_token"]

        # Refresh token produces a new valid access token
        ref_r = await client.post(
            f"{BASE}/oauth2/token",
            data={
                "grant_type": "refresh_token",
                "client_id": "dispatch-web",
                "refresh_token": ex_body["refresh_token"],
            },
        )
        assert ref_r.status_code == 200
        ref_tok = ref_r.json()["access_token"]
        me_veh = await client.get(f"{BASE}/fleet/vehicles", headers=bearer(ref_tok))
        assert me_veh.status_code == 200
        # p018 is in New York (dep-02) -> scoped subset of vehicles
        assert 0 < len(me_veh.json()["data"]) < 12

        # Unsupported grant type -> 400 OAuth error
        bad_grant = await client.post(
            f"{BASE}/oauth2/token",
            data={"grant_type": "password", "client_id": "dispatch-web"},
        )
        assert bad_grant.status_code == 400
        assert bad_grant.json()["error"] == "unsupported_grant_type"


@pytest.mark.asyncio
async def test_rbac_admin_vs_delegated_depot_user(make_client) -> None:
    async with make_client("samsara") as client:
        admin_tok = await mint(client, BASE, user="p035")
        ny_tok = await mint(client, BASE, user="p018")
        app_tok = await mint(client, BASE, app_only=True)

        # Admin (p035) and app-only see full fleet
        for tok in (admin_tok, app_tok):
            r = await client.get(f"{BASE}/fleet/vehicles", headers=bearer(tok))
            assert r.status_code == 200
            assert len(r.json()["data"]) == 12
            r_routes = await client.get(f"{BASE}/fleet/routes", headers=bearer(tok))
            assert r_routes.status_code == 200
            assert len(r_routes.json()["data"]) == 4

        # Delegated non-admin p018 (New York -> dep-02) sees only dep-02 resources
        ny_vehs = (await client.get(f"{BASE}/fleet/vehicles", headers=bearer(ny_tok))).json()["data"]
        assert len(ny_vehs) == 3
        assert all(v["externalIds"]["depotId"] == "dep-02" for v in ny_vehs)

        ny_drivers = (await client.get(f"{BASE}/fleet/drivers", headers=bearer(ny_tok))).json()["data"]
        assert len(ny_drivers) == 3
        assert all(d["externalIds"]["depotId"] == "dep-02" for d in ny_drivers)

        ny_routes = (await client.get(f"{BASE}/fleet/routes", headers=bearer(ny_tok))).json()["data"]
        assert len(ny_routes) == 1
        assert ny_routes[0]["externalIds"]["depotId"] == "dep-02"

        # p018 gets 403 reading another depot's vehicle, driver, or route
        all_vehs = (await client.get(f"{BASE}/fleet/vehicles", headers=bearer(admin_tok))).json()["data"]
        tor_veh = next(v for v in all_vehs if v["externalIds"]["depotId"] == "dep-01")
        assert (
            await client.get(f"{BASE}/fleet/vehicles/{tor_veh['id']}", headers=bearer(ny_tok))
        ).status_code == 403

        all_routes = (await client.get(f"{BASE}/fleet/routes", headers=bearer(admin_tok))).json()["data"]
        tor_route = next(rt for rt in all_routes if rt["externalIds"]["depotId"] == "dep-01")
        assert (
            await client.get(f"{BASE}/fleet/routes/{tor_route['id']}", headers=bearer(ny_tok))
        ).status_code == 403
        assert (
            await client.patch(
                f"{BASE}/fleet/routes/{tor_route['id']}",
                headers=bearer(ny_tok),
                json={"notes": "hijack"},
            )
        ).status_code == 403
        assert (
            await client.delete(f"{BASE}/fleet/routes/{tor_route['id']}", headers=bearer(ny_tok))
        ).status_code == 403

        # p018 gets 403 modifying vehicles, drivers, or webhooks
        ny_veh = ny_vehs[0]
        assert (
            await client.patch(
                f"{BASE}/fleet/vehicles/{ny_veh['id']}",
                headers=bearer(ny_tok),
                json={"notes": "not allowed"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{BASE}/fleet/drivers",
                headers=bearer(ny_tok),
                json={"name": "Blocked Driver", "username": "blocked.drv"},
            )
        ).status_code == 403
        assert (
            await client.patch(
                f"{BASE}/fleet/drivers/{ny_drivers[0]['id']}",
                headers=bearer(ny_tok),
                json={"notes": "not allowed"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{BASE}/webhooks",
                headers=bearer(ny_tok),
                json={"name": "Blocked", "url": "https://hooks.example/samsara"},
            )
        ).status_code == 403

        # p018 CAN create and update a route in their own depot (dep-02)
        own_route = await client.post(
            f"{BASE}/fleet/routes",
            headers=bearer(ny_tok),
            json={
                "name": "NY Afternoon Shuttle",
                "vehicleId": ny_veh["id"],
                "driverId": ny_drivers[0]["id"],
                "stops": [
                    {
                        "name": "Midtown Client",
                        "singleUseLocation": {
                            "address": "350 Fifth Ave, New York, NY",
                            "latitude": 40.7484,
                            "longitude": -73.9857,
                        },
                    }
                ],
            },
        )
        assert own_route.status_code == 201
        created_id = own_route.json()["data"]["id"]
        patch_own = await client.patch(
            f"{BASE}/fleet/routes/{created_id}",
            headers=bearer(ny_tok),
            json={"notes": "Updated by NY dispatcher"},
        )
        assert patch_own.status_code == 200
        assert patch_own.json()["data"]["notes"] == "Updated by NY dispatcher"


@pytest.mark.asyncio
async def test_world_reconciliation_vehicles_drivers_routes(make_client) -> None:
    async with make_client("samsara") as client:
        world = client.hub.world

        # Vehicles reconcile 1-to-1 with world.fleet_vehicles
        v_resp = await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS)
        assert v_resp.status_code == 200
        vehs = v_resp.json()["data"]
        assert len(vehs) == len(world.fleet_vehicles)
        by_world_vid = {v["externalIds"]["worldVehicleId"]: v for v in vehs}
        for wv in world.fleet_vehicles:
            sv = by_world_vid[wv.id]
            assert sv["name"] == wv.name
            assert sv["vin"] == wv.vin
            assert sv["licensePlate"] == wv.license_plate
            assert sv["make"] == wv.make
            assert sv["model"] == wv.model
            assert sv["year"] == str(wv.year)
            assert sv["tags"] and sv["staticAssignedDriver"] is not None

        # Lookup by externalIdKey:value works
        ext_v = await client.get(f"{BASE}/fleet/vehicles/worldVehicleId:veh-001", headers=API_HEADERS)
        assert ext_v.status_code == 200
        assert ext_v.json()["data"]["id"] == by_world_vid["veh-001"]["id"]

        # Drivers reconcile 1-to-1 with world.fleet_drivers + world.person(d.person_id)
        d_resp = await client.get(f"{BASE}/fleet/drivers", headers=API_HEADERS)
        assert d_resp.status_code == 200
        drivers = d_resp.json()["data"]
        assert len(drivers) == len(world.fleet_drivers)
        by_world_did = {d["externalIds"]["worldDriverId"]: d for d in drivers}
        for wd in world.fleet_drivers:
            person = world.person(wd.person_id)
            sd = by_world_did[wd.id]
            assert sd["name"] == person.display_name
            assert sd["username"] == person.username
            assert sd["licenseNumber"] == wd.license_number
            assert sd["driverActivationStatus"] == "active"
            assert sd["eldSettings"]["rulesets"]
            assert sd["staticAssignedVehicle"]["id"] == by_world_vid[wd.vehicle_id]["id"]

        # Routes reconcile with world.route_plans & dispatch_stops
        r_resp = await client.get(f"{BASE}/fleet/routes", headers=API_HEADERS)
        assert r_resp.status_code == 200
        routes = r_resp.json()["data"]
        assert len(routes) == len(world.route_plans)
        by_world_rp = {r["externalIds"]["worldRoutePlanId"]: r for r in routes}
        for rp in world.route_plans:
            sr = by_world_rp[rp.id]
            assert sr["name"] == rp.name
            assert len(sr["stops"]) == len(rp.stop_ids)
            assert [s["externalIds"]["worldStopId"] for s in sr["stops"]] == list(rp.stop_ids)


@pytest.mark.asyncio
async def test_vehicles_drivers_crud_and_pagination(make_client) -> None:
    async with make_client("samsara") as client:
        # Cursor pagination across all 12 vehicles with limit=5
        collected: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            params: dict[str, str | int] = {"limit": 5}
            if cursor:
                params["after"] = cursor
            r = await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS, params=params)
            assert r.status_code == 200
            body = r.json()
            pages += 1
            collected.extend(v["id"] for v in body["data"])
            if not body["pagination"]["hasNextPage"]:
                assert body["pagination"]["endCursor"] == ""
                break
            cursor = body["pagination"]["endCursor"]
            assert cursor
        assert pages == 3
        assert len(collected) == 12
        assert len(set(collected)) == 12

        # Invalid limit / cursor -> 400
        assert (await client.get(f"{BASE}/fleet/vehicles?limit=0", headers=API_HEADERS)).status_code == 400
        assert (await client.get(f"{BASE}/fleet/vehicles?limit=999", headers=API_HEADERS)).status_code == 400
        assert (
            await client.get(f"{BASE}/fleet/vehicles?after=!!!bad!!!", headers=API_HEADERS)
        ).status_code == 400

        # PATCH vehicle
        vid = collected[0]
        upd = await client.patch(
            f"{BASE}/fleet/vehicles/{vid}",
            headers=API_HEADERS,
            json={"name": "TOR-VAN-01-PRIME", "notes": "Inspected", "odometerMeters": 99_500_000},
        )
        assert upd.status_code == 200
        assert upd.json()["data"]["name"] == "TOR-VAN-01-PRIME"
        assert upd.json()["data"]["notes"] == "Inspected"

        # POST + GET + PATCH driver
        created = await client.post(
            f"{BASE}/fleet/drivers",
            headers=API_HEADERS,
            json={
                "name": "Alex Rivera",
                "username": "alex.rivera.driver",
                "phone": "+14165550199",
                "licenseNumber": "CDL-ON-99999",
                "staticAssignedVehicleId": vid,
            },
        )
        assert created.status_code == 201
        drv = created.json()["data"]
        assert drv["name"] == "Alex Rivera"
        assert drv["staticAssignedVehicle"]["id"] == vid

        # Duplicate username -> 409
        dup = await client.post(
            f"{BASE}/fleet/drivers",
            headers=API_HEADERS,
            json={"name": "Alex Dup", "username": "alex.rivera.driver"},
        )
        assert dup.status_code == 409

        # PATCH driver to deactivated and filter
        deact = await client.patch(
            f"{BASE}/fleet/drivers/{drv['id']}",
            headers=API_HEADERS,
            json={"driverActivationStatus": "deactivated", "notes": "Seasonal leave"},
        )
        assert deact.status_code == 200
        assert deact.json()["data"]["driverActivationStatus"] == "deactivated"

        deact_list = await client.get(
            f"{BASE}/fleet/drivers",
            headers=API_HEADERS,
            params={"driverActivationStatus": "deactivated"},
        )
        assert deact_list.status_code == 200
        assert [d["id"] for d in deact_list.json()["data"]] == [drv["id"]]

        # Tag filtering (?tagIds=...) scopes vehicles to a single depot
        tags = (await client.get(f"{BASE}/tags", headers=API_HEADERS)).json()["data"]
        assert len(tags) == 4
        tagged_vehs = (
            await client.get(f"{BASE}/fleet/vehicles", headers=API_HEADERS, params={"tagIds": tags[0]["id"]})
        ).json()["data"]
        assert len(tagged_vehs) == 3
        assert all(any(t["id"] == tags[0]["id"] for t in v["tags"]) for v in tagged_vehs)


def test_deterministic_seed_is_fast() -> None:
    hub = EmulatorHub(providers=["samsara"], anchor="2026-10-16")
    ctx = hub.contexts["samsara"]
    initial_vehicle_ids = ctx.store["vehicles"].ids()
    initial_driver_ids = ctx.store["drivers"].ids()
    initial_route_ids = ctx.store["routes"].ids()

    ctx.store.clear()
    s0 = time.perf_counter()
    ctx.provider.seed(ctx)
    seed_elapsed = time.perf_counter() - s0

    assert seed_elapsed < 0.3
    assert ctx.store["vehicles"].ids() == initial_vehicle_ids
    assert ctx.store["drivers"].ids() == initial_driver_ids
    assert ctx.store["routes"].ids() == initial_route_ids
    assert len(initial_vehicle_ids) == 12
    assert len(initial_driver_ids) == 12
    assert len(initial_route_ids) == 4
