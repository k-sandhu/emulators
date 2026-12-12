"""Tests for PagerDuty auth, RBAC, seeding, users, teams, escalation policies, schedules, oncalls, and services."""

from __future__ import annotations

import time
from datetime import timedelta

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

API_BASE = "https://api.pagerduty.com"
EVENTS_BASE = "https://events.pagerduty.com"
TOKEN_HEADERS = {"Authorization": "Token token=pd_test_token_local"}


@pytest.mark.asyncio
async def test_auth_schemes_rbac_and_error_envelopes(make_client) -> None:
    async with make_client("pagerduty") as client:
        # Missing auth -> 401 with PagerDuty error envelope
        r = await client.get(f"{API_BASE}/users")
        assert r.status_code == 401
        body = r.json()
        assert isinstance(body["error"]["code"], int)
        assert body["error"]["code"] == 2006
        assert isinstance(body["error"]["errors"], list)

        # Invalid Token scheme -> 401
        r = await client.get(f"{API_BASE}/users", headers={"Authorization": "Token token=wrong_key"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == 2006

        # Valid PagerDuty Token token=... scheme
        r = await client.get(f"{API_BASE}/users", headers=TOKEN_HEADERS, params={"total": "true"})
        assert r.status_code == 200
        assert r.json()["total"] == 45

        # Valid Bearer token via /_emulator/tokens for delegated user p035 (admin)
        admin_tok = await mint(client, API_BASE, user="p035")
        me_admin = await client.get(f"{API_BASE}/users/me", headers=bearer(admin_tok))
        assert me_admin.status_code == 200
        assert me_admin.json()["user"]["email"] == "arjun.mehta@halcyonadvisory.example"
        assert me_admin.json()["user"]["role"] == "admin"

        # Delegated regular user p039 (Liam Fitzgerald) -> /users/me returns Liam
        user_tok = await mint(client, API_BASE, user="p039")
        me_user = await client.get(f"{API_BASE}/users/me", headers=bearer(user_tok))
        assert me_user.status_code == 200
        assert me_user.json()["user"]["email"] == "liam.fitzgerald@halcyonadvisory.example"
        assert me_user.json()["user"]["role"] == "user"

        # Non-admin delegated user gets 403 on admin-only creation (teams/webhooks)
        r_forb = await client.post(
            f"{API_BASE}/teams",
            headers=bearer(user_tok),
            json={"team": {"name": "Unauthorized Team"}},
        )
        assert r_forb.status_code == 403
        assert r_forb.json()["error"]["code"] == 2010

        # Read-only scoped token gets 403 on incident writes
        ro_tok = await mint(client, API_BASE, user="p035", scopes=["read_only"])
        r_ro_get = await client.get(f"{API_BASE}/services", headers=bearer(ro_tok))
        assert r_ro_get.status_code == 200
        svc_id = r_ro_get.json()["services"][0]["id"]
        r_ro_post = await client.post(
            f"{API_BASE}/incidents",
            headers=bearer(ro_tok),
            json={"incident": {"title": "Blocked", "service": {"id": svc_id, "type": "service_reference"}}},
        )
        assert r_ro_post.status_code == 403
        assert r_ro_post.json()["error"]["code"] == 2010

        # 404 uses PagerDuty error envelope
        r_404 = await client.get(f"{API_BASE}/users/PNOEXIST", headers=TOKEN_HEADERS)
        assert r_404.status_code == 404
        assert r_404.json()["error"]["code"] == 2100


@pytest.mark.asyncio
async def test_api_key_env_override_and_fast_deterministic_seeding(monkeypatch) -> None:
    monkeypatch.setenv("EMULATORS_PAGERDUTY_API_KEY", "pd_custom_env_key_99")
    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["pagerduty"], anchor="2026-10-16", webhook_mode="sync")
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0  # Well under seed budget

    hub2 = EmulatorHub(providers=["pagerduty"], anchor="2026-10-16", webhook_mode="sync")
    assert hub1.contexts["pagerduty"].store["users"].ids() == hub2.contexts["pagerduty"].store["users"].ids()
    assert (
        hub1.contexts["pagerduty"].store["services"].ids()
        == hub2.contexts["pagerduty"].store["services"].ids()
    )
    assert (
        hub1.contexts["pagerduty"].store["incidents"].ids()
        == hub2.contexts["pagerduty"].store["incidents"].ids()
    )

    async with httpx.AsyncClient(transport=hub1.async_transport()) as client:
        r_old = await client.get(f"{API_BASE}/services", headers=TOKEN_HEADERS)
        assert r_old.status_code == 401
        r_new = await client.get(
            f"{API_BASE}/services",
            headers={"Authorization": "Token token=pd_custom_env_key_99"},
        )
        assert r_new.status_code == 200
        assert len(r_new.json()["services"]) == 5


@pytest.mark.asyncio
async def test_users_teams_pagination_and_self_urls(make_client) -> None:
    async with make_client("pagerduty") as client:
        # Pagination with limit, offset, total=true vs omitted
        p1 = await client.get(
            f"{API_BASE}/users",
            headers=TOKEN_HEADERS,
            params={"limit": 10, "offset": 0, "total": "true"},
        )
        assert p1.status_code == 200
        d1 = p1.json()
        assert len(d1["users"]) == 10
        assert d1["limit"] == 10
        assert d1["offset"] == 0
        assert d1["more"] is True
        assert d1["total"] == 45

        p_last = await client.get(
            f"{API_BASE}/users",
            headers=TOKEN_HEADERS,
            params={"limit": 10, "offset": 40},
        )
        d_last = p_last.json()
        assert len(d_last["users"]) == 5
        assert d_last["more"] is False
        assert d_last["total"] is None  # total omitted -> null per PagerDuty spec

        # Query filtering & single user fetch
        q_res = await client.get(f"{API_BASE}/users", headers=TOKEN_HEADERS, params={"query": "maya.chen"})
        assert len(q_res.json()["users"]) == 1
        maya = q_res.json()["users"][0]
        assert maya["self"] == f"{API_BASE}/users/{maya['id']}"
        u_res = await client.get(f"{API_BASE}/users/{maya['id']}", headers=TOKEN_HEADERS)
        assert u_res.status_code == 200
        assert u_res.json()["user"]["email"] == "maya.chen@halcyonadvisory.example"

        # Prefix-mode self URL adapts to prefix base
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.hub.gateway)) as gw_client:
            pref_res = await gw_client.get(
                f"http://localhost:44080/pagerduty/users/{maya['id']}", headers=TOKEN_HEADERS
            )
            assert pref_res.status_code == 200
            assert pref_res.json()["user"]["self"].startswith("http://localhost:44080/pagerduty/users/")

        # Teams seeded from departments + create team + team_ids[] user filter
        t_list = await client.get(f"{API_BASE}/teams", headers=TOKEN_HEADERS, params={"total": "true"})
        assert t_list.status_code == 200
        assert t_list.json()["total"] == 8
        it_team = next(t for t in t_list.json()["teams"] if t["name"] == "Technology")

        it_users = await client.get(
            f"{API_BASE}/users",
            headers=TOKEN_HEADERS,
            params={"team_ids[]": it_team["id"]},
        )
        assert len(it_users.json()["users"]) == 5

        t_create = await client.post(
            f"{API_BASE}/teams",
            headers=TOKEN_HEADERS,
            json={"team": {"name": "Site Reliability", "description": "SRE Tiger Team"}},
        )
        assert t_create.status_code == 201
        created_team = t_create.json()["team"]
        assert created_team["name"] == "Site Reliability"

        t_get = await client.get(f"{API_BASE}/teams/{created_team['id']}", headers=TOKEN_HEADERS)
        assert t_get.status_code == 200
        assert t_get.json()["team"]["id"] == created_team["id"]


@pytest.mark.asyncio
async def test_escalation_policies_schedules_oncalls_and_clock_rotation(make_client) -> None:
    async with make_client("pagerduty") as client:
        # 4 seeded escalation policies with L1/L2 rules
        ep_res = await client.get(
            f"{API_BASE}/escalation_policies", headers=TOKEN_HEADERS, params={"total": "true"}
        )
        assert ep_res.status_code == 200
        policies = ep_res.json()["escalation_policies"]
        assert len(policies) == 4
        assert all(len(p["escalation_rules"]) == 2 for p in policies)

        platform_ep = next(p for p in policies if p["name"] == "Platform & Core Infrastructure")
        ep_one = await client.get(
            f"{API_BASE}/escalation_policies/{platform_ep['id']}", headers=TOKEN_HEADERS
        )
        assert ep_one.status_code == 200
        assert ep_one.json()["escalation_policy"]["id"] == platform_ep["id"]

        # 4 seeded schedules
        sc_res = await client.get(f"{API_BASE}/schedules", headers=TOKEN_HEADERS, params={"total": "true"})
        assert sc_res.status_code == 200
        schedules = sc_res.json()["schedules"]
        assert len(schedules) == 4
        sre_sched = next(s for s in schedules if s["name"] == "Platform & Core SRE Primary")

        # GET /schedules/{id} renders 2-week entries deterministically
        sc_detail = await client.get(
            f"{API_BASE}/schedules/{sre_sched['id']}",
            headers=TOKEN_HEADERS,
            params={"since": "2026-10-16T00:00:00Z", "until": "2026-10-30T00:00:00Z"},
        )
        assert sc_detail.status_code == 200
        rendered = sc_detail.json()["schedule"]["final_schedule"]["rendered_schedule_entries"]
        assert len(rendered) >= 2
        assert rendered[0]["user"]["id"] != rendered[1]["user"]["id"]

        # GET /oncalls filterable by schedule_ids[], escalation_policy_ids[], user_ids[], since/until
        oc_now = await client.get(
            f"{API_BASE}/oncalls",
            headers=TOKEN_HEADERS,
            params={"schedule_ids[]": sre_sched["id"], "escalation_policy_ids[]": platform_ep["id"]},
        )
        assert oc_now.status_code == 200
        oncalls_t0 = oc_now.json()["oncalls"]
        assert len(oncalls_t0) == 1
        user_week0 = oncalls_t0[0]["user"]["id"]
        assert oncalls_t0[0]["escalation_level"] == 1

        # Filtering by user_ids[] matches only that user
        oc_user = await client.get(
            f"{API_BASE}/oncalls",
            headers=TOKEN_HEADERS,
            params={"schedule_ids[]": sre_sched["id"], "user_ids[]": user_week0},
        )
        assert all(o["user"]["id"] == user_week0 for o in oc_user.json()["oncalls"])
        assert len(oc_user.json()["oncalls"]) >= 1

        # Advance hub.clock by 7 days -> weekly rotation advances to next engineer!
        client.hub.clock.advance(timedelta(days=7))
        oc_next = await client.get(
            f"{API_BASE}/oncalls",
            headers=TOKEN_HEADERS,
            params={"schedule_ids[]": sre_sched["id"], "escalation_policy_ids[]": platform_ep["id"]},
        )
        assert oc_next.status_code == 200
        user_week1 = oc_next.json()["oncalls"][0]["user"]["id"]
        assert user_week1 != user_week0

        # POST /escalation_policies
        new_ep = await client.post(
            f"{API_BASE}/escalation_policies",
            headers=TOKEN_HEADERS,
            json={
                "escalation_policy": {
                    "name": "Custom Tier-1 Escalation",
                    "num_loops": 1,
                    "escalation_rules": [
                        {
                            "escalation_delay_in_minutes": 10,
                            "targets": [{"id": sre_sched["id"], "type": "schedule_reference"}],
                        },
                        {
                            "escalation_delay_in_minutes": 20,
                            "targets": [{"id": user_week0, "type": "user_reference"}],
                        },
                    ],
                }
            },
        )
        assert new_ep.status_code == 201
        assert len(new_ep.json()["escalation_policy"]["escalation_rules"]) == 2


@pytest.mark.asyncio
async def test_services_crud_and_seeded_routing_keys(make_client) -> None:
    async with make_client("pagerduty") as client:
        r = await client.get(f"{API_BASE}/services", headers=TOKEN_HEADERS, params={"total": "true"})
        assert r.status_code == 200
        services = r.json()["services"]
        assert len(services) == 5

        by_name = {s["name"]: s for s in services}
        expected_keys = {
            "Halcyon Core API": "rk_halcyon_platform",
            "Clinical LIS Gateway": "rk_clinical_lis",
            "WMS Inventory Engine": "rk_wms_fulfillment",
            "Logistics Dispatch Router": "rk_dispatch_ops",
            "SFTP & Storage Cluster": "rk_sftp_storage",
        }
        for svc_name, rk in expected_keys.items():
            assert svc_name in by_name
            integs = by_name[svc_name]["integrations"]
            assert any(i["integration_key"] == rk for i in integs)

        # Create a new service
        ep_id = by_name["Halcyon Core API"]["escalation_policy"]["id"]
        cr = await client.post(
            f"{API_BASE}/services",
            headers=TOKEN_HEADERS,
            json={
                "service": {
                    "name": "Payments Settlement Worker",
                    "description": "ACH & card payout processor",
                    "escalation_policy": {"id": ep_id, "type": "escalation_policy_reference"},
                }
            },
        )
        assert cr.status_code == 201
        svc = cr.json()["service"]
        assert svc["name"] == "Payments Settlement Worker"
        assert svc["integrations"][0]["integration_key"].startswith("rk_")

        # Update service via PUT /services/{id}
        upd = await client.put(
            f"{API_BASE}/services/{svc['id']}",
            headers=TOKEN_HEADERS,
            json={
                "service": {
                    "description": "Updated payout processor",
                    "status": "maintenance",
                    "auto_resolve_timeout": 7200,
                }
            },
        )
        assert upd.status_code == 200
        assert upd.json()["service"]["status"] == "maintenance"
        assert upd.json()["service"]["auto_resolve_timeout"] == 7200

        # Fault injection uses route-aware error envelopes
        await client.post(
            f"{API_BASE}/_emulator/faults",
            json={"path": "/v2/enqueue", "status": 429, "times": 1},
        )
        f_ev = await client.post(f"{EVENTS_BASE}/v2/enqueue", json={"routing_key": "rk_halcyon_platform"})
        assert f_ev.status_code == 429
        assert "status" in f_ev.json() and "errors" in f_ev.json()
