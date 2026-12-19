"""End-to-end HTTP and MCP contract tests for the Gusto Payroll & HR API v1 emulator."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

API = "https://api.gusto.com"
DEMO_API = "https://api.gusto-demo.com"
ADMIN_HEADERS = bearer("gusto_halcyon_local")


def _pkce_pair(verifier: str) -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def _seed_lookup(hub: EmulatorHub) -> dict[str, Any]:
    store = hub.contexts["gusto"].store
    company = store["companies"].values()[0]
    by_world = {e["_world_id"]: e for e in store["employees"] if e.get("_world_id")}
    jobs_by_emp = {}
    for job in store["jobs"]:
        jobs_by_emp.setdefault(job["employee_uuid"], []).append(job)
    payrolls = sorted(store["payrolls"].values(), key=lambda p: p["pay_period"]["start_date"])
    return {
        "company": company,
        "by_world": by_world,
        "jobs_by_emp": jobs_by_emp,
        "payrolls": payrolls,
    }


async def _mcp_call(
    client: httpx.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = await client.post(
        f"{API}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Hostnames, Prefix Mode, API Version Header Echoing & Error Envelopes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hosts_prefix_mode_and_version_header_echo(make_client: Any) -> None:
    async with make_client("gusto") as client:
        company_uuid = _seed_lookup(client.hub)["company"]["uuid"]

        # Production host with omitted X-Gusto-API-Version -> echoes default 2025-06-15
        r_prod = await client.get(f"{API}/v1/companies/{company_uuid}", headers=ADMIN_HEADERS)
        assert r_prod.status_code == 200
        assert r_prod.headers["x-gusto-api-version"] == "2025-06-15"
        assert r_prod.json()["name"] == "Halcyon Advisory Group"
        assert r_prod.json()["ein"] == "00-0000042"

        # Demo host with custom X-Gusto-API-Version -> echoes caller's version
        r_demo = await client.get(
            f"{DEMO_API}/v1/companies/{company_uuid}",
            headers={**ADMIN_HEADERS, "X-Gusto-API-Version": "2024-04-01"},
        )
        assert r_demo.status_code == 200
        assert r_demo.headers["x-gusto-api-version"] == "2024-04-01"
        assert r_demo.json()["uuid"] == company_uuid

        # Error responses also echo X-Gusto-API-Version and use Gusto error envelope
        r_404 = await client.get(
            f"{API}/v1/companies/does-not-exist",
            headers={**ADMIN_HEADERS, "X-Gusto-API-Version": "2024-04-01"},
        )
        assert r_404.status_code == 404
        assert r_404.headers["x-gusto-api-version"] == "2024-04-01"
        err_body = r_404.json()
        assert isinstance(err_body.get("errors"), list)
        assert err_body["errors"][0]["error_key"] == "not_found"
        assert err_body["errors"][0]["category"] == "resource_not_found"
        assert "message" in err_body["errors"][0]

        # Prefix routing through gateway (/gusto/...)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway),
            base_url="http://localhost:44080",
        ) as gw:
            r_prefix = await gw.get(f"/gusto/v1/companies/{company_uuid}", headers=ADMIN_HEADERS)
            assert r_prefix.status_code == 200
            assert r_prefix.headers["x-gusto-api-version"] == "2025-06-15"
            assert r_prefix.json()["uuid"] == company_uuid


# ---------------------------------------------------------------------------
# 2. Auth, /v1/token_info, Env Override, and OAuth 2.0 + PKCE + Refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_bearer_token_info_and_env_override(
    make_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]
        cfo_uuid = ids["by_world"]["p025"]["uuid"]
        maya_uuid = ids["by_world"]["p018"]["uuid"]

        # Missing & invalid credentials -> 401 Gusto envelope + WWW-Authenticate
        for bad_hdr in ({}, bearer("gusto_invalid_token")):
            r = await client.get(f"{API}/v1/token_info", headers=bad_hdr)
            assert r.status_code == 401
            assert r.headers["www-authenticate"] == "Bearer"
            assert r.headers["x-gusto-api-version"] == "2025-06-15"
            assert r.json()["errors"][0]["error_key"] == "unauthorized"

        # Default sandbox token -> CompanyAdmin (Victoria Hale, p025)
        info_admin = (await client.get(f"{API}/v1/token_info", headers=ADMIN_HEADERS)).json()
        assert info_admin["resource"] == {"type": "Company", "uuid": company_uuid}
        assert info_admin["resource_owner"] == {"type": "CompanyAdmin", "uuid": cfo_uuid}
        assert "payrolls:run" in info_admin["scope"]

        # Minted user token for Maya Chen (regular employee) -> Employee
        maya_tok = await mint(client, API, user="maya.chen@halcyonadvisory.example")
        info_emp = (await client.get(f"{API}/v1/token_info", headers=bearer(maya_tok))).json()
        assert info_emp["resource_owner"] == {"type": "Employee", "uuid": maya_uuid}

        # Minted app_only token -> System admin
        app_resp = await client.post(f"{API}/_emulator/tokens", json={"app_only": True})
        assert app_resp.status_code == 200
        info_sys = (
            await client.get(f"{API}/v1/token_info", headers=bearer(app_resp.json()["access_token"]))
        ).json()
        assert info_sys["resource_owner"]["type"] == "System"

    # EMULATORS_GUSTO_TOKEN override
    monkeypatch.setenv("EMULATORS_GUSTO_TOKEN", "gusto_custom_override_tok")
    hub = EmulatorHub(providers=["gusto"], anchor="2026-10-16", webhook_mode="sync")
    async with httpx.AsyncClient(transport=hub.async_transport()) as custom_client:
        assert (await custom_client.get(f"{API}/v1/token_info", headers=ADMIN_HEADERS)).status_code == 401
        ok = await custom_client.get(f"{API}/v1/token_info", headers=bearer("gusto_custom_override_tok"))
        assert ok.status_code == 200
        assert ok.json()["resource_owner"]["type"] == "CompanyAdmin"


@pytest.mark.asyncio
async def test_oauth_pkce_exchange_and_refresh_rotation(make_client: Any) -> None:
    async with make_client("gusto") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{API}/oauth/authorize",
            params={
                "client_id": "gusto-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/gusto/callback",
                "response_type": "code",
                "scope": "companies:read employees:read",
            },
        )
        assert picker.status_code == 200
        assert "text/html" in picker.headers["content-type"]
        assert "victoria.hale@halcyonadvisory.example" in picker.text

        # With login_hint + PKCE S256 -> 302 redirect
        verifier, challenge = _pkce_pair("gusto-pkce-verifier-halcyon-0123456789abcdef")
        authz = await client.get(
            f"{API}/oauth/authorize",
            params={
                "client_id": "gusto-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/gusto/callback",
                "response_type": "code",
                "scope": "companies:read employees:read payrolls:read",
                "state": "gusto-state-77",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": "p025",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlsplit(authz.headers["location"]).query)
        assert qs["state"] == ["gusto-state-77"]
        code = qs["code"][0]

        # Wrong PKCE verifier -> OAuth RFC 6749 error envelope
        bad_pkce = await client.post(
            f"{API}/oauth/token",
            json={
                "client_id": "gusto-halcyon-app",
                "client_secret": "gusto-halcyon-secret",
                "redirect_uri": "https://app.halcyonadvisory.example/gusto/callback",
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_pkce.status_code == 400
        assert bad_pkce.json()["error"] == "invalid_grant"
        assert "error_description" in bad_pkce.json()

        # Valid authorization_code exchange
        tok_resp = await client.post(
            f"{API}/oauth/token",
            json={
                "client_id": "gusto-halcyon-app",
                "client_secret": "gusto-halcyon-secret",
                "redirect_uri": "https://app.halcyonadvisory.example/gusto/callback",
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200, tok_resp.text
        tok = tok_resp.json()
        assert tok["token_type"] == "Bearer"
        assert tok["expires_in"] == 7200
        assert tok["access_token"].startswith("gusto_at_")
        assert tok["refresh_token"].startswith("gusto_rt_")
        assert tok["scope"] == "companies:read employees:read payrolls:read"
        assert isinstance(tok["created_at"], int)

        # Single-use authorization code cannot be replayed
        replay = await client.post(
            f"{API}/oauth/token",
            json={
                "client_id": "gusto-halcyon-app",
                "client_secret": "gusto-halcyon-secret",
                "redirect_uri": "https://app.halcyonadvisory.example/gusto/callback",
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert replay.status_code == 400
        assert replay.json()["error"] == "invalid_grant"

        # Access token works on /v1/token_info
        info = await client.get(f"{API}/v1/token_info", headers=bearer(tok["access_token"]))
        assert info.status_code == 200
        assert info.json()["scope"] == "companies:read employees:read payrolls:read"

        # Refresh token exchange rotates refresh token
        ref = await client.post(
            f"{API}/oauth/token",
            data={
                "client_id": "gusto-halcyon-app",
                "client_secret": "gusto-halcyon-secret",
                "grant_type": "refresh_token",
                "refresh_token": tok["refresh_token"],
            },
        )
        assert ref.status_code == 200
        ref_data = ref.json()
        assert ref_data["access_token"] != tok["access_token"]
        assert ref_data["refresh_token"] != tok["refresh_token"]

        # Old refresh token was revoked on rotation
        old_ref = await client.post(
            f"{API}/oauth/token",
            data={
                "client_id": "gusto-halcyon-app",
                "client_secret": "gusto-halcyon-secret",
                "grant_type": "refresh_token",
                "refresh_token": tok["refresh_token"],
            },
        )
        assert old_ref.status_code == 400
        assert old_ref.json()["error"] == "invalid_grant"

        # System access grant (app-only Payroll Admin)
        sys_resp = await client.post(
            f"{API}/oauth/token",
            json={
                "client_id": "gusto-halcyon-app",
                "client_secret": "gusto-halcyon-secret",
                "grant_type": "system_access",
            },
        )
        assert sys_resp.status_code == 200
        sys_tok = sys_resp.json()["access_token"]
        sys_info = await client.get(f"{API}/v1/token_info", headers=bearer(sys_tok))
        assert sys_info.status_code == 200
        assert sys_info.json()["resource_owner"]["type"] == "System"


# ---------------------------------------------------------------------------
# 3. Deterministic Seeding & Performance
# ---------------------------------------------------------------------------


def test_deterministic_seeding_and_speed() -> None:
    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["gusto"], anchor="2026-10-16")
    assert (time.perf_counter() - t0) < 1.5

    t1 = time.perf_counter()
    hub1.reset("gusto")
    assert (time.perf_counter() - t1) < 0.3

    hub2 = EmulatorHub(providers=["gusto"], anchor="2026-10-16")
    s1 = hub1.contexts["gusto"].store
    s2 = hub2.contexts["gusto"].store

    assert len(s1["companies"]) == 1
    assert len(s1["locations"]) == 4
    assert len(s1["departments"]) == 8
    assert len(s1["employees"]) == 47
    assert sum(1 for e in s1["employees"] if not e["terminated"]) == 45
    assert sum(1 for e in s1["employees"] if e["terminated"]) == 2
    assert sum(1 for e in s1["employees"] if e["onboarding_status"] == "admin_onboarding_incomplete") == 2
    assert len(s1["pay_schedules"]) == 2
    assert len(s1["payrolls"]) == 5
    assert sum(1 for p in s1["payrolls"] if p["processed"]) == 4
    assert sum(1 for p in s1["payrolls"] if not p["processed"]) == 1
    assert len(s1["contractors"]) == 7
    assert len(s1["company_benefits"]) == 4
    assert len(s1["time_off_policies"]) == 2

    for coll in ("companies", "locations", "departments", "employees", "payrolls", "contractors"):
        assert s1[coll].ids() == s2[coll].ids()


# ---------------------------------------------------------------------------
# 4. Fail-Closed RBAC (Payroll Admin vs Regular Employee)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fail_closed_rbac_admin_vs_employee(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]
        maya = ids["by_world"]["p018"]  # Advisory Partner (non-admin regular employee)
        aisha = ids["by_world"]["p007"]  # Audit (non-admin regular employee)
        maya_job = ids["jobs_by_emp"][maya["uuid"]][0]
        aisha_job = ids["jobs_by_emp"][aisha["uuid"]][0]
        upcoming = next(p for p in ids["payrolls"] if not p["processed"])

        maya_hdr = bearer(await mint(client, API, user="p018"))

        # Regular employee CAN read company summary & own HR records
        assert (await client.get(f"{API}/v1/companies/{company_uuid}", headers=maya_hdr)).status_code == 200
        assert (await client.get(f"{API}/v1/employees/{maya['uuid']}", headers=maya_hdr)).status_code == 200
        assert (
            await client.get(f"{API}/v1/employees/{maya['uuid']}/jobs", headers=maya_hdr)
        ).status_code == 200
        assert (await client.get(f"{API}/v1/jobs/{maya_job['uuid']}", headers=maya_hdr)).status_code == 200
        assert (
            await client.get(f"{API}/v1/jobs/{maya_job['uuid']}/compensations", headers=maya_hdr)
        ).status_code == 200
        assert (
            await client.get(
                f"{API}/v1/compensations/{maya_job['current_compensation_uuid']}", headers=maya_hdr
            )
        ).status_code == 200
        assert (
            await client.get(f"{API}/v1/employees/{maya['uuid']}/onboarding_status", headers=maya_hdr)
        ).status_code == 200

        # Regular employee CANNOT read another employee, their compensations, or company payrolls
        forbidden_gets = [
            f"/v1/companies/{company_uuid}/employees",
            f"/v1/employees/{aisha['uuid']}",
            f"/v1/employees/{aisha['uuid']}/jobs",
            f"/v1/jobs/{aisha_job['uuid']}",
            f"/v1/jobs/{aisha_job['uuid']}/compensations",
            f"/v1/compensations/{aisha_job['current_compensation_uuid']}",
            f"/v1/employees/{aisha['uuid']}/onboarding_status",
            f"/v1/companies/{company_uuid}/pay_schedules",
            f"/v1/companies/{company_uuid}/payrolls",
            f"/v1/companies/{company_uuid}/payrolls/{upcoming['payroll_uuid']}",
            f"/v1/companies/{company_uuid}/contractors",
            f"/v1/companies/{company_uuid}/company_benefits",
            f"/v1/companies/{company_uuid}/time_off_policies",
            "/v1/webhook_subscriptions",
        ]
        for path in forbidden_gets:
            r = await client.get(f"{API}{path}", headers=maya_hdr)
            assert r.status_code == 403, f"Expected 403 for p018 on GET {path}, got {r.status_code}"
            assert r.json()["errors"][0]["error_key"] == "forbidden"

        # Regular employee CANNOT mutate another employee or submit payroll
        r_mut_other = await client.put(
            f"{API}/v1/employees/{aisha['uuid']}",
            headers=maya_hdr,
            json={"version": aisha["version"], "preferred_first_name": "Hacked"},
        )
        assert r_mut_other.status_code == 403

        # Regular employee CAN update own safe profile fields, but NOT restricted fields
        r_mut_self_ok = await client.put(
            f"{API}/v1/employees/{maya['uuid']}",
            headers=maya_hdr,
            json={"version": maya["version"], "preferred_first_name": "M."},
        )
        assert r_mut_self_ok.status_code == 200
        assert r_mut_self_ok.json()["preferred_first_name"] == "M."

        r_mut_self_restricted = await client.put(
            f"{API}/v1/employees/{maya['uuid']}",
            headers=maya_hdr,
            json={"version": r_mut_self_ok.json()["version"], "first_name": "Renamed"},
        )
        assert r_mut_self_restricted.status_code == 403

        r_sub_payroll = await client.put(
            f"{API}/v1/companies/{company_uuid}/payrolls/{upcoming['payroll_uuid']}/submit",
            headers=maya_hdr,
        )
        assert r_sub_payroll.status_code == 403

        # Payroll Admins (IT admin p035, Exec CEO p001, Finance CFO p025) CAN access payrolls & all employees
        for admin_user in ("p035", "p001", "p025"):
            hdr = bearer(await mint(client, API, user=admin_user))
            assert (
                await client.get(f"{API}/v1/companies/{company_uuid}/payrolls", headers=hdr)
            ).status_code == 200
            assert (
                await client.get(f"{API}/v1/jobs/{aisha_job['uuid']}/compensations", headers=hdr)
            ).status_code == 200


# ---------------------------------------------------------------------------
# 5. Companies, Locations, Departments, Employees, Jobs, Comps & Terminations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_locations_departments_and_employee_lifecycle(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]

        # Create location -> embedded in company response
        loc_resp = await client.post(
            f"{API}/v1/companies/{company_uuid}/locations",
            headers=ADMIN_HEADERS,
            json={
                "phone_number": "+14155550199",
                "street_1": "500 Market Street",
                "city": "San Francisco",
                "state": "CA",
                "zip": "94105",
                "country": "USA",
            },
        )
        assert loc_resp.status_code == 201
        comp = (await client.get(f"{API}/v1/companies/{company_uuid}", headers=ADMIN_HEADERS)).json()
        assert len(comp["locations"]) == 5

        # Department CRUD with optimistic concurrency
        dept_create = await client.post(
            f"{API}/v1/companies/{company_uuid}/departments",
            headers=ADMIN_HEADERS,
            json={"title": "AI Practice", "employees": [{"uuid": ids["by_world"]["p018"]["uuid"]}]},
        )
        assert dept_create.status_code == 201
        dept = dept_create.json()
        assert dept["title"] == "AI Practice"
        assert dept["employees"] == [{"uuid": ids["by_world"]["p018"]["uuid"]}]

        # Stale version rejected with 409
        assert (
            await client.put(
                f"{API}/v1/departments/{dept['uuid']}",
                headers=ADMIN_HEADERS,
                json={"version": "stale-ver", "title": "Applied AI Practice"},
            )
        ).status_code == 409

        dept_upd = await client.put(
            f"{API}/v1/departments/{dept['uuid']}",
            headers=ADMIN_HEADERS,
            json={"version": dept["version"], "title": "Applied AI Practice"},
        )
        assert dept_upd.status_code == 200
        assert dept_upd.json()["title"] == "Applied AI Practice"
        assert dept_upd.json()["version"] != dept["version"]

        assert (
            await client.delete(f"{API}/v1/departments/{dept['uuid']}", headers=ADMIN_HEADERS)
        ).status_code == 204
        assert (
            await client.get(f"{API}/v1/departments/{dept['uuid']}", headers=ADMIN_HEADERS)
        ).status_code == 404

        # Employee pagination & terminated filtering
        p1 = await client.get(
            f"{API}/v1/companies/{company_uuid}/employees",
            params={"page": 1, "per": 20},
            headers=ADMIN_HEADERS,
        )
        assert p1.status_code == 200
        assert len(p1.json()) == 20
        assert p1.headers["x-total-count"] == "47"
        assert p1.headers["x-total-pages"] == "3"

        term_only = (
            await client.get(
                f"{API}/v1/companies/{company_uuid}/employees",
                params={"terminated": "true"},
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert len(term_only) == 2
        assert all(e["terminated"] is True for e in term_only)

        active_only = (
            await client.get(
                f"{API}/v1/companies/{company_uuid}/employees",
                params={"terminated": "false", "per": 100},
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert len(active_only) == 45

        # Create employee -> optimistic concurrency -> job -> 2 compensations -> onboarding -> terminate -> delete
        emp_create = await client.post(
            f"{API}/v1/companies/{company_uuid}/employees",
            headers=ADMIN_HEADERS,
            json={
                "first_name": "Elena",
                "last_name": "Vance",
                "email": "elena.vance@halcyonadvisory.example",
                "date_of_birth": "1991-04-12",
            },
        )
        assert emp_create.status_code == 201
        emp = emp_create.json()
        assert emp["onboarding_status"] == "admin_onboarding_incomplete"
        assert emp["onboarded"] is False

        # Missing version -> 422; stale version -> 409; current version -> 200
        assert (
            await client.put(
                f"{API}/v1/employees/{emp['uuid']}",
                headers=ADMIN_HEADERS,
                json={"preferred_first_name": "El"},
            )
        ).status_code == 422
        r_stale = await client.put(
            f"{API}/v1/employees/{emp['uuid']}",
            headers=ADMIN_HEADERS,
            json={"version": "wrong-version", "preferred_first_name": "El"},
        )
        assert r_stale.status_code == 409
        assert r_stale.json()["errors"][0]["error_key"] == "stale_version"

        r_upd = await client.put(
            f"{API}/v1/employees/{emp['uuid']}",
            headers=ADMIN_HEADERS,
            json={"version": emp["version"], "preferred_first_name": "Ellie"},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["preferred_first_name"] == "Ellie"
        assert r_upd.json()["version"] != emp["version"]

        # Create & update job
        job_resp = await client.post(
            f"{API}/v1/employees/{emp['uuid']}/jobs",
            headers=ADMIN_HEADERS,
            json={"title": "Senior Analyst", "hire_date": "2026-10-01"},
        )
        assert job_resp.status_code == 201
        job = job_resp.json()
        assert job["primary"] is True

        job_upd = await client.put(
            f"{API}/v1/jobs/{job['uuid']}",
            headers=ADMIN_HEADERS,
            json={"version": job["version"], "title": "Lead Analyst"},
        )
        assert job_upd.status_code == 200
        assert job_upd.json()["title"] == "Lead Analyst"

        # Add two compensations -> verify include=all_compensations
        c1 = (
            await client.post(
                f"{API}/v1/jobs/{job['uuid']}/compensations",
                headers=ADMIN_HEADERS,
                json={"rate": "110000.00", "payment_unit": "Year", "flsa_status": "Exempt"},
            )
        ).json()
        c2 = (
            await client.post(
                f"{API}/v1/jobs/{job['uuid']}/compensations",
                headers=ADMIN_HEADERS,
                json={"rate": "125000.00", "payment_unit": "Year", "flsa_status": "Exempt"},
            )
        ).json()

        emp_default = (await client.get(f"{API}/v1/employees/{emp['uuid']}", headers=ADMIN_HEADERS)).json()
        assert len(emp_default["jobs"][0]["compensations"]) == 1
        assert emp_default["jobs"][0]["compensations"][0]["uuid"] == c2["uuid"]

        emp_all = (
            await client.get(
                f"{API}/v1/employees/{emp['uuid']}",
                params={"include": "all_compensations"},
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert {c["uuid"] for c in emp_all["jobs"][0]["compensations"]} == {c1["uuid"], c2["uuid"]}

        # Update compensation -> syncs job rate
        c2_upd = await client.put(
            f"{API}/v1/compensations/{c2['uuid']}",
            headers=ADMIN_HEADERS,
            json={"version": c2["version"], "rate": "130000.00"},
        )
        assert c2_upd.status_code == 200
        assert (await client.get(f"{API}/v1/jobs/{job['uuid']}", headers=ADMIN_HEADERS)).json()[
            "rate"
        ] == "130000.00"

        # Complete onboarding via PUT onboarding_status
        ob = await client.put(
            f"{API}/v1/employees/{emp['uuid']}/onboarding_status",
            headers=ADMIN_HEADERS,
            json={"onboarding_status": "onboarding_completed"},
        )
        assert ob.status_code == 200
        assert ob.json()["onboarding_status"] == "onboarding_completed"
        assert (await client.get(f"{API}/v1/employees/{emp['uuid']}", headers=ADMIN_HEADERS)).json()[
            "onboarded"
        ] is True

        # Terminate employee
        term = await client.post(
            f"{API}/v1/employees/{emp['uuid']}/terminations",
            headers=ADMIN_HEADERS,
            json={"effective_date": "2026-10-30", "run_termination_payroll": True},
        )
        assert term.status_code == 201
        terms = (
            await client.get(f"{API}/v1/employees/{emp['uuid']}/terminations", headers=ADMIN_HEADERS)
        ).json()
        assert len(terms) == 1
        assert (await client.get(f"{API}/v1/employees/{emp['uuid']}", headers=ADMIN_HEADERS)).json()[
            "terminated"
        ] is True

        # Delete job + delete unpaid created employee succeeds (204), while paid seeded employee is rejected (422)
        assert (await client.delete(f"{API}/v1/jobs/{job['uuid']}", headers=ADMIN_HEADERS)).status_code == 204
        assert (await client.get(f"{API}/v1/jobs/{job['uuid']}", headers=ADMIN_HEADERS)).status_code == 404
        assert (
            await client.delete(f"{API}/v1/employees/{emp['uuid']}", headers=ADMIN_HEADERS)
        ).status_code == 204
        assert (
            await client.delete(
                f"{API}/v1/employees/{ids['by_world']['p018']['uuid']}", headers=ADMIN_HEADERS
            )
        ).status_code == 422


# ---------------------------------------------------------------------------
# 6. Payrolls: Filtering, Update, Calculate, Submit & Post-Submit Immutability
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_payroll_calculate_submit_and_immutability(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]

        schedules = (
            await client.get(f"{API}/v1/companies/{company_uuid}/pay_schedules", headers=ADMIN_HEADERS)
        ).json()
        assert len(schedules) == 2
        assert {s["frequency"] for s in schedules} == {"Every other week", "Twice per month"}

        hist = (
            await client.get(
                f"{API}/v1/companies/{company_uuid}/payrolls",
                params={"processed": "true", "include": "totals"},
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert len(hist) == 4
        assert all(p["processed"] is True for p in hist)

        unproc = (
            await client.get(
                f"{API}/v1/companies/{company_uuid}/payrolls",
                params={"processed": "false", "include": "totals"},
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert len(unproc) == 1
        payroll = unproc[0]
        pid = payroll["payroll_uuid"]

        # Date range filter returns only payrolls within range
        ranged = (
            await client.get(
                f"{API}/v1/companies/{company_uuid}/payrolls",
                params={
                    "start_date": payroll["pay_period"]["start_date"],
                    "end_date": payroll["pay_period"]["end_date"],
                },
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert [p["payroll_uuid"] for p in ranged] == [pid]

        # Cannot mutate or recalculate an already-processed historical payroll -> 422
        old_pid = hist[0]["payroll_uuid"]
        r_mut_old = await client.put(
            f"{API}/v1/companies/{company_uuid}/payrolls/{old_pid}",
            headers=ADMIN_HEADERS,
            json={"employee_compensations": []},
        )
        assert r_mut_old.status_code == 422
        assert r_mut_old.json()["errors"][0]["error_key"] == "payroll_already_processed"
        assert (
            await client.put(
                f"{API}/v1/companies/{company_uuid}/payrolls/{old_pid}/calculate", headers=ADMIN_HEADERS
            )
        ).status_code == 422
        assert (
            await client.put(
                f"{API}/v1/companies/{company_uuid}/payrolls/{old_pid}/submit", headers=ADMIN_HEADERS
            )
        ).status_code == 422

        # Update unprocessed payroll: add $2,500.00 bonus to Maya (p018) and 4h Overtime to hourly p003
        before_gross = Decimal(payroll["totals"]["gross_pay"])
        maya_uuid = ids["by_world"]["p018"]["uuid"]
        priya_uuid = ids["by_world"]["p003"]["uuid"]  # Executive Assistant (hourly Nonexempt)
        priya_job = ids["jobs_by_emp"][priya_uuid][0]
        priya_rate = Decimal(priya_job["rate"])

        upd_resp = await client.put(
            f"{API}/v1/companies/{company_uuid}/payrolls/{pid}",
            headers=ADMIN_HEADERS,
            json={
                "employee_compensations": [
                    {
                        "employee_uuid": maya_uuid,
                        "fixed_compensations": [{"name": "Bonus", "amount": "2500.00"}],
                        "memo": "Q4 Advisory closing bonus",
                    },
                    {
                        "employee_uuid": priya_uuid,
                        "hourly_compensations": [
                            {"name": "Regular Hours", "hours": "80.000"},
                            {"name": "Overtime", "hours": "4.000", "compensation_multiplier": 1.5},
                        ],
                    },
                ]
            },
        )
        assert upd_resp.status_code == 200, upd_resp.text

        # Calculate recomputes gross_pay, taxes, and net_pay deterministically
        calc_resp = await client.put(
            f"{API}/v1/companies/{company_uuid}/payrolls/{pid}/calculate",
            headers=ADMIN_HEADERS,
        )
        assert calc_resp.status_code == 200, calc_resp.text
        calculated = calc_resp.json()
        expected_delta = Decimal("2500.00") + (Decimal("4.000") * priya_rate * Decimal("1.5"))
        after_gross = Decimal(calculated["totals"]["gross_pay"])
        assert after_gross == (before_gross + expected_delta).quantize(Decimal("0.01"))
        assert Decimal(calculated["totals"]["employee_taxes"]) > 0
        assert Decimal(calculated["totals"]["employer_taxes"]) > 0
        assert Decimal(calculated["totals"]["net_pay"]) == (
            after_gross
            - Decimal(calculated["totals"]["employee_taxes"])
            + Decimal(calculated["totals"]["reimbursements"])
        )

        # Submit marks payroll processed and locks it against future mutations
        sub_resp = await client.put(
            f"{API}/v1/companies/{company_uuid}/payrolls/{pid}/submit",
            headers=ADMIN_HEADERS,
        )
        assert sub_resp.status_code == 200
        submitted = sub_resp.json()
        assert submitted["processed"] is True
        assert submitted["processed_date"] is not None

        assert (
            await client.put(
                f"{API}/v1/companies/{company_uuid}/payrolls/{pid}",
                headers=ADMIN_HEADERS,
                json={"employee_compensations": []},
            )
        ).status_code == 422


# ---------------------------------------------------------------------------
# 7. Contractors, Benefits, Time-Off Policies, Webhooks, Actions, Faults & Reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_contractors_benefits_webhooks_actions_and_reset(make_client: Any) -> None:
    handshakes: list[dict[str, Any]] = []
    events: list[tuple[bytes, dict[str, str]]] = []
    receiver = FastAPI()

    @receiver.post("/gusto-hook")
    async def receive(request: Request) -> dict[str, bool]:
        raw = await request.body()
        data = json.loads(raw)
        if "verification_token" in data:
            handshakes.append(data)
        else:
            events.append((raw, {k.lower(): v for k, v in request.headers.items()}))
        return {"ok": True}

    async with make_client("gusto") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]

        # Contractors CRUD
        seeded_contractors = (
            await client.get(f"{API}/v1/companies/{company_uuid}/contractors", headers=ADMIN_HEADERS)
        ).json()
        assert len(seeded_contractors) == 7
        assert any(c["business_name"] == "Northstar IT Services" for c in seeded_contractors)

        new_con = await client.post(
            f"{API}/v1/companies/{company_uuid}/contractors",
            headers=ADMIN_HEADERS,
            json={
                "type": "Individual",
                "wage_type": "Hourly",
                "first_name": "Devon",
                "last_name": "Brooks",
                "email": "devon.brooks@contractor.example",
                "start_date": "2026-10-01",
                "hourly_rate": "140.00",
            },
        )
        assert new_con.status_code == 201
        con = new_con.json()
        assert con["hourly_rate"] == "140.00"

        assert (
            await client.put(
                f"{API}/v1/contractors/{con['uuid']}",
                headers=ADMIN_HEADERS,
                json={"version": "bad-ver", "hourly_rate": "155.00"},
            )
        ).status_code == 409
        con_upd = await client.put(
            f"{API}/v1/contractors/{con['uuid']}",
            headers=ADMIN_HEADERS,
            json={"version": con["version"], "hourly_rate": "155.00"},
        )
        assert con_upd.status_code == 200
        assert con_upd.json()["hourly_rate"] == "155.00"

        # Company Benefits & Time-Off Policies
        benefits = (
            await client.get(f"{API}/v1/companies/{company_uuid}/company_benefits", headers=ADMIN_HEADERS)
        ).json()
        assert len(benefits) == 4
        b_new = await client.post(
            f"{API}/v1/companies/{company_uuid}/company_benefits",
            headers=ADMIN_HEADERS,
            json={"benefit_type": 10, "description": "Commuter Transit Benefit"},
        )
        assert b_new.status_code == 201

        policies = (
            await client.get(f"{API}/v1/companies/{company_uuid}/time_off_policies", headers=ADMIN_HEADERS)
        ).json()
        assert {p["name"] for p in policies} == {"Paid Time Off", "Sick Leave"}

        # Webhook subscription handshake + verification + HMAC-SHA256 signed delivery
        sub_create = await client.post(
            f"{API}/v1/webhook_subscriptions",
            headers=ADMIN_HEADERS,
            json={
                "url": "http://consumer.test/gusto-hook",
                "subscription_types": ["Payroll", "Employee"],
            },
        )
        assert sub_create.status_code == 201
        sub = sub_create.json()
        assert sub["status"] == "pending"
        assert len(handshakes) == 1
        token = handshakes[0]["verification_token"]

        # Invalid verification_token -> 422
        bad_verify = await client.put(
            f"{API}/v1/webhook_subscriptions/{sub['uuid']}/verify",
            headers=ADMIN_HEADERS,
            json={"verification_token": "wrong-token"},
        )
        assert bad_verify.status_code == 422
        assert bad_verify.json()["errors"][0]["error_key"] == "invalid_verification_token"

        # Valid verification_token -> verified
        ok_verify = await client.put(
            f"{API}/v1/webhook_subscriptions/{sub['uuid']}/verify",
            headers=ADMIN_HEADERS,
            json={"verification_token": token},
        )
        assert ok_verify.status_code == 200
        assert ok_verify.json()["status"] == "verified"

        # Update subscription_types
        sub_upd = await client.put(
            f"{API}/v1/webhook_subscriptions/{sub['uuid']}",
            headers=ADMIN_HEADERS,
            json={"subscription_types": ["Payroll", "Employee", "Contractor"]},
        )
        assert sub_upd.status_code == 200
        assert "Contractor" in sub_upd.json()["subscription_types"]

        # Control-plane actions: complete_onboarding, terminate_employee, run_payroll
        act_ob = await client.post(
            f"{API}/_emulator/actions/complete_onboarding",
            json={"employee": "p044"},
        )
        assert act_ob.status_code == 200
        assert act_ob.json()["onboarding_status"] == "onboarding_completed"

        act_term = await client.post(
            f"{API}/_emulator/actions/terminate_employee",
            json={"employee": "p045", "effective_date": "2026-10-20"},
        )
        assert act_term.status_code == 200
        assert act_term.json()["effective_date"] == "2026-10-20"

        act_run = await client.post(f"{API}/_emulator/actions/run_payroll", json={})
        assert act_run.status_code == 200
        assert act_run.json()["processed"] is True

        # Verify all 3 signed webhook events arrived with valid X-Gusto-Webhook-Signature
        assert len(events) == 3
        event_types = []
        for raw_body, hdrs in events:
            expected_sig = hmac.new(token.encode(), raw_body, hashlib.sha256).hexdigest()
            assert hdrs["x-gusto-webhook-signature"] == expected_sig
            parsed = json.loads(raw_body)
            event_types.append(parsed["event_type"])
        assert event_types == ["employee.updated", "employee.terminated", "payroll.processed"]

        # Delete subscription
        assert (
            await client.delete(f"{API}/v1/webhook_subscriptions/{sub['uuid']}", headers=ADMIN_HEADERS)
        ).status_code == 204

        # Fault injection returns Gusto envelope + X-Gusto-API-Version
        await client.post(
            f"{API}/_emulator/faults", json={"path": "/v1/token_info", "status": 429, "times": 1}
        )
        throttled = await client.get(
            f"{API}/v1/token_info",
            headers={**ADMIN_HEADERS, "X-Gusto-API-Version": "2025-01-01"},
        )
        assert throttled.status_code == 429
        assert throttled.headers["retry-after"] == "2"
        assert throttled.headers["x-gusto-api-version"] == "2025-01-01"
        assert throttled.json()["errors"][0]["error_key"] == "rate_limit_exceeded"

        # Reset restores seeded state
        assert (await client.post(f"{API}/_emulator/reset")).status_code == 200
        restored_unproc = (
            await client.get(
                f"{API}/v1/companies/{company_uuid}/payrolls",
                params={"processed": "false"},
                headers=ADMIN_HEADERS,
            )
        ).json()
        assert len(restored_unproc) == 1
        assert (
            await client.get(
                f"{API}/v1/employees/{ids['by_world']['p044']['uuid']}/onboarding_status",
                headers=ADMIN_HEADERS,
            )
        ).json()["onboarding_status"] == "admin_onboarding_incomplete"


# ---------------------------------------------------------------------------
# 8. Native MCP Server (/_emulator/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gusto_mcp_server_tools_resources_prompts_and_acls(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]
        maya_uuid = ids["by_world"]["p018"]["uuid"]
        aisha_uuid = ids["by_world"]["p007"]["uuid"]
        upcoming = next(p for p in ids["payrolls"] if not p["processed"])

        # Metadata
        info = (await client.get(f"{API}/_emulator/mcp")).json()
        assert info["available"] is True
        assert info["serverName"] == "gusto-mcp"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert info["officialReference"] is None
        assert info["toolCount"] == 13
        assert set(info["tools"]) == {
            "get_company",
            "list_employees",
            "get_employee",
            "create_employee",
            "list_employee_jobs",
            "get_employee_onboarding_status",
            "list_pay_schedules",
            "list_payrolls",
            "get_payroll",
            "calculate_payroll",
            "submit_payroll",
            "list_contractors",
            "list_company_benefits",
        }

        # initialize, resource, prompt
        init = await _mcp_call(client, "initialize", req_id=1)
        assert init["result"]["serverInfo"]["name"] == "gusto-mcp"

        res = await _mcp_call(client, "resources/read", {"uri": "gusto://company"}, req_id=2)
        res_data = json.loads(res["result"]["contents"][0]["text"])
        assert res_data["company"]["uuid"] == company_uuid

        prompt = await _mcp_call(
            client,
            "prompts/get",
            {"name": "payroll_review", "arguments": {"payroll_id": upcoming["payroll_uuid"]}},
            req_id=3,
        )
        assert upcoming["payroll_uuid"] in prompt["result"]["messages"][0]["content"]["text"]

        # Exercise all 13 tools
        async def call_tool(name: str, arguments: dict[str, Any], **kw: Any) -> Any:
            reply = await _mcp_call(client, "tools/call", {"name": name, "arguments": arguments}, **kw)
            assert reply["result"]["isError"] is False, reply
            return json.loads(reply["result"]["content"][0]["text"])

        assert (await call_tool("get_company", {}, req_id=10))["ein"] == "00-0000042"
        assert len(await call_tool("list_employees", {"per": 100}, req_id=11)) == 47
        assert (await call_tool("get_employee", {"employee_id": maya_uuid}, req_id=12))[
            "first_name"
        ] == "Maya"

        created_emp = await call_tool(
            "create_employee",
            {"first_name": "Owen", "last_name": "Park", "email": "owen.park@halcyonadvisory.example"},
            req_id=13,
        )
        assert created_emp["first_name"] == "Owen"

        assert len(await call_tool("list_employee_jobs", {"employee_id": maya_uuid}, req_id=14)) == 1
        assert (await call_tool("get_employee_onboarding_status", {"employee_id": maya_uuid}, req_id=15))[
            "onboarding_status"
        ] == "onboarding_completed"
        assert len(await call_tool("list_pay_schedules", {}, req_id=16)) == 2
        assert len(await call_tool("list_payrolls", {"processed": False}, req_id=17)) == 1
        assert (await call_tool("get_payroll", {"payroll_id": upcoming["payroll_uuid"]}, req_id=18))[
            "payroll_uuid"
        ] == upcoming["payroll_uuid"]
        assert (await call_tool("calculate_payroll", {"payroll_id": upcoming["payroll_uuid"]}, req_id=19))[
            "totals"
        ]["gross_pay"]
        assert (await call_tool("submit_payroll", {"payroll_id": upcoming["payroll_uuid"]}, req_id=20))[
            "processed"
        ] is True
        assert len(await call_tool("list_contractors", {}, req_id=21)) == 7
        assert len(await call_tool("list_company_benefits", {}, req_id=22)) == 4

        # User-scoped MCP calls enforce fail-closed RBAC (regular employee p018)
        maya_self = await call_tool(
            "get_employee", {"employee_id": maya_uuid}, req_id=30, headers={"X-Emulator-User": "p018"}
        )
        assert maya_self["uuid"] == maya_uuid

        for denied_tool, denied_args in (
            ("list_employees", {}),
            ("get_employee", {"employee_id": aisha_uuid}),
            ("list_payrolls", {}),
            ("list_contractors", {}),
        ):
            denied = await _mcp_call(
                client,
                "tools/call",
                {"name": denied_tool, "arguments": denied_args},
                req_id=31,
                headers={"X-Emulator-User": "p018"},
            )
            assert denied["result"]["isError"] is True
            assert "HTTP 403" in denied["result"]["content"][0]["text"]


# ---------------------------------------------------------------------------
# 9. Token Scopes, Terminated Principals & Self-Service Email Uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_token_scopes_enforce_least_privilege(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]
        maya = ids["by_world"]["p018"]
        upcoming = next(p for p in ids["payrolls"] if not p["processed"])

        scoped_hdr = bearer(await mint(client, API, user="p025", scopes=["companies:read"]))
        info = await client.get(f"{API}/v1/token_info", headers=scoped_hdr)
        assert info.status_code == 200
        assert info.json()["scope"] == "companies:read"

        r_comp = await client.get(f"{API}/v1/companies/{company_uuid}", headers=scoped_hdr)
        assert r_comp.status_code == 200
        assert r_comp.json()["uuid"] == company_uuid

        denied_requests: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", f"/v1/companies/{company_uuid}/employees", None),
            ("GET", f"/v1/employees/{maya['uuid']}", None),
            (
                "POST",
                f"/v1/companies/{company_uuid}/employees",
                {"first_name": "Scope", "last_name": "Blocked", "email": "scope@halcyonadvisory.example"},
            ),
            (
                "PUT",
                f"/v1/employees/{maya['uuid']}",
                {"version": maya["version"], "preferred_first_name": "Blocked"},
            ),
            ("PUT", f"/v1/companies/{company_uuid}/payrolls/{upcoming['payroll_uuid']}/submit", None),
        ]
        for method, path, payload in denied_requests:
            resp = await client.request(method, f"{API}{path}", headers=scoped_hdr, json=payload)
            assert resp.status_code == 403, f"Expected 403 on {method} {path}, got {resp.status_code}"
            assert resp.json().get("errors")


@pytest.mark.asyncio
async def test_terminated_employee_rejected_in_oauth_mint_and_existing_grant(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        company_uuid = ids["company"]["uuid"]
        ines = ids["by_world"]["p045"]

        r_authz = await client.get(
            f"{API}/oauth/authorize",
            params={
                "client_id": "gusto-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/gusto/callback",
                "response_type": "code",
                "scope": "companies:read employees:read",
                "login_hint": "p046",
            },
            follow_redirects=False,
        )
        assert r_authz.status_code in (400, 403)
        assert "location" not in r_authz.headers

        r_mint = await client.post(f"{API}/_emulator/tokens", json={"user": "p046"})
        assert r_mint.status_code in (400, 403)
        assert "access_token" not in r_mint.json()

        ines_hdr = bearer(await mint(client, API, user="p045"))
        assert (await client.get(f"{API}/v1/token_info", headers=ines_hdr)).status_code == 200
        assert (await client.get(f"{API}/v1/employees/{ines['uuid']}", headers=ines_hdr)).status_code == 200

        r_term = await client.post(
            f"{API}/v1/employees/{ines['uuid']}/terminations",
            headers=ADMIN_HEADERS,
            json={"effective_date": "2026-10-20"},
        )
        assert r_term.status_code == 201

        for path in ("/v1/token_info", f"/v1/employees/{ines['uuid']}", f"/v1/companies/{company_uuid}"):
            r_revoked = await client.get(f"{API}{path}", headers=ines_hdr)
            assert r_revoked.status_code in (401, 403), f"Expected 401/403 on {path}"
            assert r_revoked.json().get("errors")


@pytest.mark.asyncio
async def test_self_service_duplicate_email_rejected(make_client: Any) -> None:
    async with make_client("gusto") as client:
        ids = _seed_lookup(client.hub)
        maya = ids["by_world"]["p018"]
        aisha = ids["by_world"]["p007"]
        maya_hdr = bearer(await mint(client, API, user="p018"))

        r_dup = await client.put(
            f"{API}/v1/employees/{maya['uuid']}",
            headers=maya_hdr,
            json={"version": maya["version"], "email": aisha["email"]},
        )
        assert r_dup.status_code == 422
        assert r_dup.json().get("errors")

        current = (await client.get(f"{API}/v1/employees/{maya['uuid']}", headers=maya_hdr)).json()
        assert current["email"] == maya["email"]
        assert current["version"] == maya["version"]
