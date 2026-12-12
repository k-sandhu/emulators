"""Tests for Onfleet auth, RBAC, org, admins, hubs, teams, workers, destinations, and recipients."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

BASE = "https://onfleet.com"
API_BASE = "https://api.onfleet.com"
AUTH = ("onfleet_test_key_local", "")


def _assert_onfleet_error(resp: httpx.Response, expected_status: int) -> dict[str, Any]:
    assert resp.status_code == expected_status
    body = resp.json()
    assert "code" in body
    assert isinstance(body["message"], dict)
    assert isinstance(body["message"]["error"], int)
    assert isinstance(body["message"]["message"], str)
    assert isinstance(body["message"]["cause"], str)
    assert isinstance(body["message"]["request"], str)
    return body


async def test_auth_test_and_error_envelopes(make_client: Any) -> None:
    async with make_client("onfleet") as c:
        # Missing auth -> 401 Onfleet envelope
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/auth/test"), 401)
        # Wrong key or non-empty password -> 401
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/auth/test", auth=("wrong_key", "")), 401)
        _assert_onfleet_error(
            await c.get(f"{BASE}/api/v2/auth/test", auth=("onfleet_test_key_local", "nonempty")),
            401,
        )
        # Expired bearer token -> 401
        expired = await mint(c, BASE, expires_in=0)
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/auth/test", headers=bearer(expired)), 401)

        # Valid Basic auth works on both onfleet.com and api.onfleet.com
        for host in (BASE, API_BASE):
            r = await c.get(f"{host}/api/v2/auth/test", auth=AUTH)
            assert r.status_code == 200
            assert r.json() == {
                "message": "Hello organization 'Halcyon Advisory Group' with key 'onfleet_test_key_local'."
            }

        # Valid app-only and super-admin bearer tokens
        app_tok = await mint(c, BASE, app_only=True)
        r_app = await c.get(f"{BASE}/api/v2/auth/test", headers=bearer(app_tok))
        assert r_app.status_code == 200
        assert f"with key '{app_tok}'." in r_app.json()["message"]

        super_tok = await mint(c, BASE, user="p035")
        r_super = await c.get(f"{BASE}/api/v2/admins", headers=bearer(super_tok))
        assert r_super.status_code == 200
        assert len(r_super.json()) >= 8


async def test_api_key_env_override() -> None:
    hub = EmulatorHub(
        providers=["onfleet"],
        anchor="2026-10-16",
        webhook_mode="sync",
        settings={"onfleet": {"API_KEY": "custom_onfleet_secret_99"}},
    )
    async with httpx.AsyncClient(transport=hub.async_transport(), timeout=30) as c:
        r_bad = await c.get(f"{BASE}/api/v2/auth/test", auth=AUTH)
        assert r_bad.status_code == 401
        r_ok = await c.get(f"{BASE}/api/v2/auth/test", auth=("custom_onfleet_secret_99", ""))
        assert r_ok.status_code == 200
        assert "custom_onfleet_secret_99" in r_ok.json()["message"]


async def test_seed_determinism_speed_and_formats() -> None:
    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["onfleet"], anchor="2026-10-16", webhook_mode="sync")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5, f"Seed took {elapsed:.3f}s (expected < 0.5s)"

    hub2 = EmulatorHub(providers=["onfleet"], anchor="2026-10-16", webhook_mode="sync")
    s1 = hub1.contexts["onfleet"].store
    s2 = hub2.contexts["onfleet"].store
    assert s1["organizations"].ids() == s2["organizations"].ids()
    assert s1["teams"].ids() == s2["teams"].ids()
    assert s1["workers"].ids() == s2["workers"].ids()
    assert s1["tasks"].ids() == s2["tasks"].ids()

    # Wire ID & timestamp formats
    id_re = re.compile(r"^[A-Za-z0-9_-]{24}$")
    short_re = re.compile(r"^[0-9a-f]{8}$")
    assert len(s1["workers"]) == 12
    assert len(s1["tasks"]) == 24
    for task in s1["tasks"]:
        assert id_re.match(task["id"])
        assert short_re.match(task["shortId"])
        assert isinstance(task["timeCreated"], int) and task["timeCreated"] > 1_000_000_000_000
        assert isinstance(task["timeLastModified"], int) and task["timeLastModified"] > 1_000_000_000_000
        loc = task["destination"]["location"]
        assert isinstance(loc, list) and len(loc) == 2
        assert -180.0 <= loc[0] <= 180.0 and -90.0 <= loc[1] <= 90.0
        if task["eta"] is not None:
            assert isinstance(task["eta"], int) and task["eta"] > 1_000_000_000_000


async def test_team_rbac_for_standard_dispatchers(make_client: Any) -> None:
    async with make_client("onfleet") as c:
        teams = (await c.get(f"{BASE}/api/v2/teams", auth=AUTH)).json()
        to_team = next(t for t in teams if "Toronto" in t["name"])
        ny_team = next(t for t in teams if "New York" in t["name"])

        # p004 (Daniel Kowalski) is a standard dispatcher assigned to Toronto Metro Fleet
        to_tok = await mint(c, BASE, user="p004")
        to_headers = bearer(to_tok)

        # Lists only Toronto team
        visible_teams = (await c.get(f"{BASE}/api/v2/teams", headers=to_headers)).json()
        assert [t["id"] for t in visible_teams] == [to_team["id"]]

        # Can inspect own team & workers & tasks
        assert (await c.get(f"{BASE}/api/v2/teams/{to_team['id']}", headers=to_headers)).status_code == 200
        assert (
            await c.get(f"{BASE}/api/v2/teams/{to_team['id']}/tasks", headers=to_headers)
        ).status_code == 200
        to_worker_id = to_team["workers"][0]
        assert (await c.get(f"{BASE}/api/v2/workers/{to_worker_id}", headers=to_headers)).status_code == 200

        # Cannot access New York team, workers, containers, or dispatch
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/teams/{ny_team['id']}", headers=to_headers), 403)
        _assert_onfleet_error(
            await c.post(f"{BASE}/api/v2/teams/{ny_team['id']}/dispatch", headers=to_headers, json={}),
            403,
        )
        ny_worker_id = ny_team["workers"][0]
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/workers/{ny_worker_id}", headers=to_headers), 403)
        _assert_onfleet_error(
            await c.get(f"{BASE}/api/v2/containers/teams/{ny_team['id']}", headers=to_headers), 403
        )

        # Cannot perform org-level admin CRUD
        _assert_onfleet_error(
            await c.post(
                f"{BASE}/api/v2/admins",
                headers=to_headers,
                json={"name": "Nope", "email": "nope@halcyonadvisory.example"},
            ),
            403,
        )
        _assert_onfleet_error(
            await c.post(
                f"{BASE}/api/v2/hubs",
                headers=to_headers,
                json={"name": "Blocked Hub", "address": {"city": "Toronto"}},
            ),
            403,
        )
        _assert_onfleet_error(
            await c.post(f"{BASE}/api/v2/teams", headers=to_headers, json={"name": "Blocked Team"}),
            403,
        )
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/webhooks/secret", headers=to_headers), 403)


async def test_org_admins_hubs_teams_crud(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        org = (await c.get(f"{BASE}/api/v2/organization")).json()
        assert org["name"] == "Halcyon Advisory Group"
        assert (await c.get(f"{BASE}/api/v2/organizations/{org['id']}")).json()["id"] == org["id"]
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/organizations/nonexistent"), 404)

        # Admins CRUD
        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        tid = teams[0]["id"]
        created_admin = (
            await c.post(
                f"{BASE}/api/v2/admins",
                json={
                    "name": "Regional Lead",
                    "email": "regional.lead@halcyonadvisory.example",
                    "type": "standard",
                    "teams": [tid],
                },
            )
        ).json()
        assert created_admin["type"] == "standard"
        assert tid in created_admin["teams"]
        # Duplicate email -> 409
        _assert_onfleet_error(
            await c.post(
                f"{BASE}/api/v2/admins",
                json={"name": "Dup", "email": "regional.lead@halcyonadvisory.example"},
            ),
            409,
        )
        updated_admin = (
            await c.put(f"{BASE}/api/v2/admins/{created_admin['id']}", json={"name": "Lead Updated"})
        ).json()
        assert updated_admin["name"] == "Lead Updated"
        assert (await c.delete(f"{BASE}/api/v2/admins/{created_admin['id']}")).status_code == 200

        # Hubs CRUD
        hubs = (await c.get(f"{BASE}/api/v2/hubs")).json()
        assert len(hubs) == 4
        new_hub = (
            await c.post(
                f"{BASE}/api/v2/hubs",
                json={
                    "name": "Boston Micro-Hub",
                    "address": {
                        "number": "100",
                        "street": "Atlantic Avenue",
                        "city": "Boston",
                        "state": "MA",
                        "postalCode": "02110",
                        "country": "United States",
                    },
                    "location": [-71.0518, 42.3584],
                },
            )
        ).json()
        assert new_hub["location"] == [-71.0518, 42.3584]
        upd_hub = (
            await c.put(f"{BASE}/api/v2/hubs/{new_hub['id']}", json={"name": "Boston Waterfront Hub"})
        ).json()
        assert upd_hub["name"] == "Boston Waterfront Hub"

        # Teams CRUD
        new_team = (
            await c.post(
                f"{BASE}/api/v2/teams",
                json={"name": "Boston Express", "hub": new_hub["id"], "enableSelfAssignment": True},
            )
        ).json()
        assert new_team["hub"] == new_hub["id"]
        assert new_team["enableSelfAssignment"] is True
        upd_team = (
            await c.put(f"{BASE}/api/v2/teams/{new_team['id']}", json={"name": "Boston Direct"})
        ).json()
        assert upd_team["name"] == "Boston Direct"
        assert (await c.delete(f"{BASE}/api/v2/teams/{new_team['id']}")).status_code == 200


async def test_workers_location_schedule_metadata_and_crud(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        to_team = next(t for t in teams if "Toronto" in t["name"])

        # Seeded workers & location radius search around Toronto HQ
        near_toronto = (
            await c.get(
                f"{BASE}/api/v2/workers/location",
                params={"longitude": -79.3802, "latitude": 43.6476, "radius": 5000},
            )
        ).json()["workers"]
        assert len(near_toronto) == 3
        assert all(to_team["id"] in w["teams"] for w in near_toronto)

        # Very small radius far away returns empty
        far_away = (
            await c.get(
                f"{BASE}/api/v2/workers/location",
                params={"longitude": 0.0, "latitude": 0.0, "radius": 500},
            )
        ).json()["workers"]
        assert far_away == []

        # Create worker
        w = (
            await c.post(
                f"{BASE}/api/v2/workers",
                json={
                    "name": "Test Courier",
                    "phone": "+14165550191",
                    "teams": [to_team["id"]],
                    "capacity": 15,
                    "onDuty": True,
                    "location": [-79.381, 43.648],
                    "vehicle": {
                        "type": "TRUCK",
                        "description": "Sprinter Van",
                        "licensePlate": "ON-999",
                        "color": "White",
                    },
                },
            )
        ).json()
        assert w["vehicle"]["type"] == "TRUCK"
        assert w["capacity"] == 15

        # Update worker & metadata & schedule
        upd_w = (await c.put(f"{BASE}/api/v2/workers/{w['id']}", json={"capacity": 20})).json()
        assert upd_w["capacity"] == 20

        meta_w = (
            await c.put(
                f"{BASE}/api/v2/workers/{w['id']}/metadata",
                json=[{"name": "hazmat", "type": "boolean", "value": True}],
            )
        ).json()
        assert meta_w["metadata"][0]["name"] == "hazmat"

        sched = (
            await c.post(
                f"{BASE}/api/v2/workers/{w['id']}/schedule",
                json={
                    "entries": [
                        {
                            "date": "2026-10-17",
                            "timezone": "America/Toronto",
                            "shifts": [[1792238400000, 1792267200000]],
                        }
                    ]
                },
            )
        ).json()
        assert len(sched["entries"]) == 1
        got_sched = (await c.get(f"{BASE}/api/v2/workers/{w['id']}/schedule")).json()
        assert got_sched == sched

        # Worker tasks endpoint
        w_tasks = (await c.get(f"{BASE}/api/v2/workers/{w['id']}/tasks")).json()
        assert w_tasks == {"tasks": []}

        # Active worker cannot be deleted (412)
        active_worker = next(
            wk for wk in (await c.get(f"{BASE}/api/v2/workers")).json() if wk["activeTask"] is not None
        )
        _assert_onfleet_error(await c.delete(f"{BASE}/api/v2/workers/{active_worker['id']}"), 412)

        # Idle created worker can be deleted
        assert (await c.delete(f"{BASE}/api/v2/workers/{w['id']}")).status_code == 200
        _assert_onfleet_error(await c.get(f"{BASE}/api/v2/workers/{w['id']}"), 404)


async def test_destinations_and_recipients(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        dests = (await c.get(f"{BASE}/api/v2/destinations")).json()
        assert len(dests) >= 24

        created_dest = (
            await c.post(
                f"{BASE}/api/v2/destinations",
                json={
                    "address": {"unparsed": "200 Bay Street, Toronto, ON M5J 2J2, Canada"},
                    "notes": "Loading dock B",
                },
            )
        ).json()
        assert created_dest["address"]["city"] == "Toronto"
        assert len(created_dest["location"]) == 2
        fetched_dest = (await c.get(f"{BASE}/api/v2/destinations/{created_dest['id']}")).json()
        assert fetched_dest["id"] == created_dest["id"]

        # Recipients CRUD + lookup by name & phone
        recs = (await c.get(f"{BASE}/api/v2/recipients")).json()
        assert len(recs) == 24
        first_rec = recs[0]
        by_name = (await c.get(f"{BASE}/api/v2/recipients/name/{first_rec['name']}")).json()
        assert by_name["id"] == first_rec["id"]
        by_phone = (await c.get(f"{BASE}/api/v2/recipients/phone/{first_rec['phone']}")).json()
        assert by_phone["id"] == first_rec["id"]

        new_rec = (
            await c.post(
                f"{BASE}/api/v2/recipients",
                json={"name": "Jordan Blake", "phone": "+14165550177", "notes": "Call on arrival"},
            )
        ).json()
        upd_rec = (
            await c.put(
                f"{BASE}/api/v2/recipients/{new_rec['id']}",
                json={"notes": "Ring buzzer 402", "skipSMSNotifications": True},
            )
        ).json()
        assert upd_rec["skipSMSNotifications"] is True
        assert upd_rec["notes"] == "Ring buzzer 402"
