"""End-to-end HTTP, RBAC, webhook, UI-introspection, and MCP tests for the BambooHR emulator."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import xml.etree.ElementTree as ET
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.hub import EmulatorHub
from emulators.core.introspect import analyze_collection
from emulators.core.webhooks import hmac_sha256_hex
from emulators.testing.helpers import bearer, mint

API = "https://api.bamboohr.com"
SUB = "https://halcyonadvisory.bamboohr.com"
PREFIX_BASE = "http://localhost:44080/bamboohr"
GW = f"{API}/api/gateway.php/halcyonadvisory/v1"

ADMIN_AUTH = ("bhr_halcyon_admin_local", "x")
MANAGER_AUTH = ("bhr_halcyon_manager_local", "x")
EMPLOYEE_AUTH = ("bhr_halcyon_employee_local", "x")


def _pkce_pair(verifier: str) -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def _emp_id(hub: EmulatorHub, world_id: str) -> str:
    for emp in hub.contexts["bamboohr"].store["employees"]:
        if emp.get("_world_id") == world_id:
            return str(emp["id"])
    raise AssertionError(f"Employee with world_id={world_id} not found")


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
# 1. Authentication, Basic API keys, env override, OAuth 2.0 + PKCE, Accept XML/JSON
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_basic_bearer_errors_and_xml_negotiation(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        # Missing auth -> 401 with X-BambooHR-Error-Message + JSON envelope
        r_missing = await client.get(f"{GW}/employees/directory")
        assert r_missing.status_code == 401
        assert "x-bamboohr-error-message" in r_missing.headers
        assert "www-authenticate" in r_missing.headers
        body = r_missing.json()
        assert body["status"] == 401
        assert body["errors"][0]["error"]

        # Missing auth with Accept: application/xml -> 401 XML + header
        r_xml_err = await client.get(
            f"{GW}/employees/directory",
            headers={"Accept": "application/xml"},
        )
        assert r_xml_err.status_code == 401
        assert "x-bamboohr-error-message" in r_xml_err.headers
        assert "application/xml" in r_xml_err.headers["content-type"]
        root = ET.fromstring(r_xml_err.text)
        assert root.tag == "error"
        assert root.findtext("status") == "401"

        # Invalid API key & invalid Bearer -> 401
        assert (await client.get(f"{GW}/employees/directory", auth=("bad_key", "x"))).status_code == 401
        assert (
            await client.get(f"{GW}/employees/directory", headers=bearer("bhr_at_invalid"))
        ).status_code == 401

        # Default admin API key -> Olivia Grant (p031) via employees/0
        r_admin = await client.get(
            f"{GW}/employees/0",
            params={"fields": "firstName,lastName,workEmail,department"},
            auth=ADMIN_AUTH,
        )
        assert r_admin.status_code == 200
        assert r_admin.json()["workEmail"] == "olivia.grant@halcyonadvisory.example"

        # Role API keys (manager p005, employee p007)
        r_mgr = await client.get(f"{GW}/employees/0", params={"fields": "workEmail"}, auth=MANAGER_AUTH)
        assert r_mgr.status_code == 200
        assert r_mgr.json()["workEmail"] == "sofia.alvarez@halcyonadvisory.example"

        r_emp = await client.get(f"{GW}/employees/0", params={"fields": "workEmail"}, auth=EMPLOYEE_AUTH)
        assert r_emp.status_code == 200
        assert r_emp.json()["workEmail"] == "aisha.bello@halcyonadvisory.example"

        # POST /_emulator/tokens by world ID, email, employee numeric ID, and app_only
        aisha_id = _emp_id(client.hub, "p007")
        for ident in ("p007", "aisha.bello@halcyonadvisory.example", aisha_id):
            tok = await mint(client, API, user=ident)
            r = await client.get(f"{GW}/employees/0", params={"fields": "workEmail"}, headers=bearer(tok))
            assert r.status_code == 200
            assert r.json()["workEmail"] == "aisha.bello@halcyonadvisory.example"

        # app_only token authenticates as HR Admin
        app_resp = await client.post(f"{API}/_emulator/tokens", json={"app_only": True})
        assert app_resp.status_code == 200
        app_tok = app_resp.json()["access_token"]
        assert app_resp.json()["role"] == "admin"
        r_app = await client.get(
            f"{GW}/employees/{aisha_id}",
            params={"fields": "firstName,payRate,ssn"},
            headers=bearer(app_tok),
        )
        assert r_app.status_code == 200
        assert r_app.json()["payRate"]
        assert r_app.json()["ssn"].startswith("900-00-")

        # Expired Bearer token -> 401
        short_resp = await client.post(
            f"{API}/_emulator/tokens",
            json={"user": "p007", "expires_in": 10},
        )
        short_tok = short_resp.json()["access_token"]
        client.hub.clock.advance(timedelta(seconds=30))
        expired = await client.get(f"{GW}/employees/0", headers=bearer(short_tok))
        assert expired.status_code == 401
        assert "expired" in expired.headers["x-bamboohr-error-message"].lower()

        # Departed/Inactive employee cannot authenticate -> 401
        dep_resp = await client.post(f"{API}/_emulator/tokens", json={"user": "p046"})
        assert dep_resp.status_code == 200
        dep_check = await client.get(
            f"{GW}/employees/0",
            headers=bearer(dep_resp.json()["access_token"]),
        )
        assert dep_check.status_code == 401


@pytest.mark.asyncio
async def test_api_key_override_via_env_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_BAMBOOHR_API_KEY", "bhr_custom_secret_override")
    hub = EmulatorHub(providers=["bamboohr"], anchor="2026-10-16", webhook_mode="sync")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        assert (await client.get(f"{GW}/employees/directory", auth=ADMIN_AUTH)).status_code == 401
        ok = await client.get(
            f"{GW}/employees/directory",
            auth=("bhr_custom_secret_override", "x"),
        )
        assert ok.status_code == 200
        assert len(ok.json()["employees"]) == 45


@pytest.mark.asyncio
async def test_oauth_authorize_pkce_refresh_and_client_credentials(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{SUB}/authorize.php",
            params={
                "request": "authorize",
                "client_id": "bamboohr-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/cb",
                "scope": "openid email employee:read",
                "state": "bhr-state-1",
            },
        )
        assert picker.status_code == 200
        assert "text/html" in picker.headers["content-type"]
        assert "sofia.alvarez@halcyonadvisory.example" in picker.text

        # With login_hint + PKCE S256 -> 302 redirect with code & state
        verifier, challenge = _pkce_pair("bamboohr-pkce-verifier-halcyon-0123456789")
        authz = await client.get(
            f"{SUB}/authorize.php",
            params={
                "client_id": "bamboohr-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/cb",
                "response_type": "code",
                "scope": "employee:read time_off:write",
                "state": "pkce-state-42",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": "sofia.alvarez@halcyonadvisory.example",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlsplit(authz.headers["location"]).query)
        assert qs["state"] == ["pkce-state-42"]
        code = qs["code"][0]

        # Wrong PKCE verifier -> 400
        bad_pkce = await client.post(
            f"{SUB}/token.php",
            auth=("bamboohr-halcyon-app", "bamboohr-halcyon-secret"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.halcyonadvisory.example/cb",
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_pkce.status_code == 400

        # Valid code exchange
        tok_resp = await client.post(
            f"{SUB}/token.php",
            auth=("bamboohr-halcyon-app", "bamboohr-halcyon-secret"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.halcyonadvisory.example/cb",
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200, tok_resp.text
        tok_data = tok_resp.json()
        assert tok_data["access_token"].startswith("bhr_at_")
        assert tok_data["refresh_token"].startswith("bhr_rt_")
        assert tok_data["companyDomain"] == "halcyonadvisory"

        # Code is single-use
        replay = await client.post(
            f"{SUB}/token.php",
            auth=("bamboohr-halcyon-app", "bamboohr-halcyon-secret"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.halcyonadvisory.example/cb",
                "code_verifier": verifier,
            },
        )
        assert replay.status_code == 400

        # Access token works on API
        me = await client.get(
            f"{GW}/employees/0",
            params={"fields": "workEmail"},
            headers=bearer(tok_data["access_token"]),
        )
        assert me.status_code == 200
        assert me.json()["workEmail"] == "sofia.alvarez@halcyonadvisory.example"

        # Refresh token grant
        ref = await client.post(
            f"{SUB}/token.php",
            auth=("bamboohr-halcyon-app", "bamboohr-halcyon-secret"),
            data={"grant_type": "refresh_token", "refresh_token": tok_data["refresh_token"]},
        )
        assert ref.status_code == 200
        assert ref.json()["access_token"] != tok_data["access_token"]

        # client_credentials grant -> app-only HR admin
        cc = await client.post(
            f"{SUB}/token.php",
            auth=("bamboohr-halcyon-app", "bamboohr-halcyon-secret"),
            data={"grant_type": "client_credentials"},
        )
        assert cc.status_code == 200
        cc_tok = cc.json()["access_token"]
        hooks = await client.get(f"{GW}/webhooks", headers=bearer(cc_tok))
        assert hooks.status_code == 200


# ---------------------------------------------------------------------------
# 2. Deterministic Seeding, Speed, Empty Seed Mode & Procedural UI Introspection
# ---------------------------------------------------------------------------


def test_deterministic_seeding_speed_and_ui_introspection() -> None:
    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["bamboohr"], anchor="2026-10-16")
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.5

    t1 = time.perf_counter()
    hub1.reset("bamboohr")
    assert (time.perf_counter() - t1) < 0.3

    hub2 = EmulatorHub(providers=["bamboohr"], anchor="2026-10-16")
    s1 = hub1.contexts["bamboohr"].store
    s2 = hub2.contexts["bamboohr"].store

    # All 47 world employees seeded (45 Active + 2 Inactive with terminationDate)
    assert len(s1["employees"]) == 47
    active = [e for e in s1["employees"] if e["status"] == "Active"]
    inactive = [e for e in s1["employees"] if e["status"] == "Inactive"]
    assert len(active) == 45
    assert len(inactive) == 2
    assert all(e["terminationDate"] for e in inactive)
    assert s1["employees"].ids() == s2["employees"].ids()
    assert s1["time_off_requests"].ids() == s2["time_off_requests"].ids()
    assert s1["employee_files"].ids() == s2["employee_files"].ids()

    # Verify procedural UI introspection infers Directory, Org-Chart Tree on supervisorId,
    # Kanban Board on time_off_requests.status, blob preview, and proven FK edges.
    ctx = hub1.contexts["bamboohr"]
    emp_spec, emp_rels = analyze_collection(ctx, "employees")
    assert "directory" in emp_spec["supported_views"]
    assert "tree" in emp_spec["supported_views"]
    assert emp_spec["parent_field"] == "supervisorId"
    assert any(
        r["field"] == "supervisorId" and r["to_collection"] == "employees" and r["self_ref"] for r in emp_rels
    )

    pto_spec, pto_rels = analyze_collection(ctx, "time_off_requests")
    assert "board" in pto_spec["supported_views"]
    assert pto_spec["status_field"] == "status"
    assert any(r["field"] == "employeeId" and r["to_collection"] == "employees" for r in pto_rels)
    assert any(r["field"] == "typeId" and r["to_collection"] == "time_off_types" for r in pto_rels)

    files_spec, files_rels = analyze_collection(ctx, "employee_files")
    assert "blob_sha256" in files_spec["blob_fields"]
    assert any(r["field"] == "employeeId" and r["to_collection"] == "employees" for r in files_rels)

    for sub_coll in ("job_info", "compensations", "employment_status", "goals"):
        _, rels = analyze_collection(ctx, sub_coll)
        assert any(r["field"] == "employeeId" and r["to_collection"] == "employees" for r in rels)

    # Empty seed mode must initialize cleanly without errors.
    empty_hub = EmulatorHub(providers=["bamboohr"], seed_mode="empty")
    assert len(empty_hub.contexts["bamboohr"].store["employees"]) == 0


# ---------------------------------------------------------------------------
# 3. Fail-Closed RBAC (HR Admin vs Manager vs Regular Employee)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fail_closed_rbac_admin_manager_employee(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        eleanor_id = _emp_id(client.hub, "p001")  # CEO (exec -> HR Admin)
        sofia_id = _emp_id(client.hub, "p005")  # Senior Audit Manager (manages p007, p010)
        aisha_id = _emp_id(client.hub, "p007")  # Senior Audit Associate (reports to p005)
        maya_id = _emp_id(client.hub, "p018")  # Partner, Advisory (unrelated to Sofia/Aisha)
        chloe_id = _emp_id(client.hub, "p020")  # Senior Consultant (reports to p019, not Sofia)
        paul_id = _emp_id(client.hub, "p046")  # Departed Inactive employee

        admin_hdr = bearer(await mint(client, API, user="p035"))  # Arjun Mehta (is_admin=True)
        mgr_hdr = bearer(await mint(client, API, user="p005"))  # Sofia Alvarez
        emp_hdr = bearer(await mint(client, API, user="p007"))  # Aisha Bello

        # Find pending PTO requests for Aisha (Sofia's report) and Chloe (NOT Sofia's report)
        all_reqs = (
            await client.get(f"{GW}/time_off/requests", params={"status": "requested"}, auth=ADMIN_AUTH)
        ).json()
        aisha_req = next(r for r in all_reqs if r["employeeId"] == aisha_id)
        chloe_req = next(r for r in all_reqs if r["employeeId"] == chloe_id)

        # --- Regular Employee (Aisha, p007) ---
        # CAN read public directory & own full profile (payRate + ssn) & own tables & own shared files
        assert (await client.get(f"{GW}/employees/directory", headers=emp_hdr)).status_code == 200
        own_prof = await client.get(
            f"{GW}/employees/0",
            params={"fields": "firstName,payRate,ssn,dateOfBirth"},
            headers=emp_hdr,
        )
        assert own_prof.status_code == 200
        assert own_prof.json()["payRate"]
        assert own_prof.json()["ssn"]
        assert (
            await client.get(f"{GW}/employees/{aisha_id}/tables/compensation", headers=emp_hdr)
        ).status_code == 200
        assert (
            await client.get(f"{GW}/employees/{aisha_id}/tables/jobInfo", headers=emp_hdr)
        ).status_code == 200

        # CAN read public directory fields of another active employee
        pub_maya = await client.get(
            f"{GW}/employees/{maya_id}",
            params={"fields": "firstName,lastName,jobTitle,department"},
            headers=emp_hdr,
        )
        assert pub_maya.status_code == 200

        # CANNOT read other employee's compensation table, jobInfo, payRate, ssn, files, or inactive employee
        for denied_path in (
            f"/employees/{maya_id}?fields=firstName,payRate",
            f"/employees/{maya_id}?fields=ssn",
            f"/employees/{maya_id}/tables/compensation",
            f"/employees/{maya_id}/tables/jobInfo",
            f"/employees/{maya_id}/files/view",
            f"/employees/{paul_id}?fields=firstName",
            f"/time_off/requests?employeeId={maya_id}",
            "/webhooks",
        ):
            r = await client.get(f"{GW}{denied_path}", headers=emp_hdr)
            assert r.status_code == 403, f"Expected 403 for employee on {denied_path}, got {r.status_code}"
            assert "x-bamboohr-error-message" in r.headers

        # Employee's unfiltered /time_off/requests only returns own requests
        emp_reqs = (await client.get(f"{GW}/time_off/requests", headers=emp_hdr)).json()
        assert emp_reqs and all(r["employeeId"] == aisha_id for r in emp_reqs)

        # Employee CANNOT mutate other employees, escalate own payRate, self-approve PTO, or run restricted report
        assert (
            await client.post(
                f"{GW}/employees/{maya_id}", headers=emp_hdr, json={"mobilePhone": "+12125550199"}
            )
        ).status_code == 403
        assert (
            await client.post(f"{GW}/employees/{aisha_id}", headers=emp_hdr, json={"payRate": "500000.00"})
        ).status_code == 403
        assert (
            await client.post(
                f"{GW}/employees/", headers=emp_hdr, json={"firstName": "New", "lastName": "Hire"}
            )
        ).status_code == 403
        assert (
            await client.put(
                f"{GW}/employees/{aisha_id}/time_off/request",
                headers=emp_hdr,
                json={"start": "2026-12-01", "end": "2026-12-02", "timeOffTypeId": "1", "status": "approved"},
            )
        ).status_code == 403
        assert (
            await client.put(
                f"{GW}/time_off/requests/{aisha_req['id']}/status",
                headers=emp_hdr,
                json={"status": "approved"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{GW}/reports/custom",
                headers=emp_hdr,
                json={"title": "Leak", "fields": ["firstName", "payRate"]},
            )
        ).status_code == 403

        # Employee CAN self-service update own preferredName/mobilePhone
        self_upd = await client.post(
            f"{GW}/employees/{aisha_id}",
            headers=emp_hdr,
            json={"preferredName": "Aisha B.", "mobilePhone": "+19175550188"},
        )
        assert self_upd.status_code == 200
        assert self_upd.json()["preferredName"] == "Aisha B."

        # --- Manager (Sofia, p005) ---
        # CAN read direct report's jobInfo and time-off requests
        assert (
            await client.get(f"{GW}/employees/{aisha_id}/tables/jobInfo", headers=mgr_hdr)
        ).status_code == 200
        rep_reqs = await client.get(
            f"{GW}/time_off/requests",
            params={"employeeId": aisha_id},
            headers=mgr_hdr,
        )
        assert rep_reqs.status_code == 200
        assert any(r["id"] == aisha_req["id"] for r in rep_reqs.json())

        # Manager CANNOT read direct report's SSN, CANNOT read unrelated employee's compensation/jobInfo/time-off
        assert (
            await client.get(f"{GW}/employees/{aisha_id}", params={"fields": "ssn"}, headers=mgr_hdr)
        ).status_code == 403
        assert (
            await client.get(f"{GW}/employees/{chloe_id}/tables/compensation", headers=mgr_hdr)
        ).status_code == 403
        assert (
            await client.get(f"{GW}/employees/{maya_id}/tables/compensation", headers=mgr_hdr)
        ).status_code == 403
        assert (
            await client.get(f"{GW}/employees/{maya_id}", params={"fields": "payRate"}, headers=mgr_hdr)
        ).status_code == 403
        assert (
            await client.get(f"{GW}/time_off/requests", params={"employeeId": chloe_id}, headers=mgr_hdr)
        ).status_code == 403

        # Manager CANNOT approve non-report's PTO (Chloe) -> 403
        deny_non_report = await client.put(
            f"{GW}/time_off/requests/{chloe_req['id']}/status",
            headers=mgr_hdr,
            json={"status": "approved", "note": "Unauthorized approval attempt"},
        )
        assert deny_non_report.status_code == 403

        # Manager CAN approve direct report's PTO (Aisha) -> 200
        ok_approve = await client.put(
            f"{GW}/time_off/requests/{aisha_req['id']}/status",
            headers=mgr_hdr,
            json={"status": "approved", "note": "Approved by Sofia"},
        )
        assert ok_approve.status_code == 200
        assert ok_approve.json()["status"]["status"] == "approved"
        assert ok_approve.json()["status"]["lastChangedByUserId"] == sofia_id

        # --- HR Admin (Arjun p035 is_admin & Eleanor p001 exec & Olivia API key) ---
        for hdr in (admin_hdr, bearer(await mint(client, API, user="p001"))):
            assert (
                await client.get(f"{GW}/employees/{eleanor_id}/tables/compensation", headers=hdr)
            ).status_code == 200
            assert (
                await client.get(
                    f"{GW}/employees/{paul_id}", params={"fields": "status,terminationDate"}, headers=hdr
                )
            ).status_code == 200
            r_rep = await client.post(
                f"{GW}/reports/custom",
                headers=hdr,
                json={"title": "Comp Audit", "fields": ["firstName", "department", "payRate", "ssn"]},
            )
            assert r_rep.status_code == 200
            assert len(r_rep.json()["employees"]) == 47


# ---------------------------------------------------------------------------
# 4. Routing Modes, Employee CRUD, Changed Feed & Tabular Sub-Records
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_employee_crud_tables_changed_and_routing_modes(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        # Invalid company domain -> 404 with X-BambooHR-Error-Message
        bad_co = await client.get(f"{API}/api/gateway.php/wrongcorp/v1/employees/directory", auth=ADMIN_AUTH)
        assert bad_co.status_code == 404
        assert "x-bamboohr-error-message" in bad_co.headers

        # Directory on real host, subdomain host, wildcard host, and /v1 alias
        for url in (
            f"{GW}/employees/directory",
            f"{SUB}/api/gateway.php/halcyonadvisory/v1/employees/directory",
            "https://custom.bamboohr.com/api/gateway.php/halcyonadvisory/v1/employees/directory",
            f"{API}/v1/employees/directory",
        ):
            r = await client.get(url, auth=ADMIN_AUTH)
            assert r.status_code == 200, f"Failed on {url}: {r.text}"
            data = r.json()
            assert len(data["employees"]) == 45
            assert len(data["fields"]) >= 10
            assert "payRate" not in data["employees"][0]

        # Directory & employee creation via gateway prefix mode (/bamboohr/...)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway),
            base_url="http://localhost:44080",
        ) as gw_client:
            pref_dir = await gw_client.get(
                "/bamboohr/api/gateway.php/halcyonadvisory/v1/employees/directory",
                auth=ADMIN_AUTH,
            )
            assert pref_dir.status_code == 200, pref_dir.text
            assert len(pref_dir.json()["employees"]) == 45
            assert pref_dir.json()["employees"][0]["photoUrl"].startswith(f"{PREFIX_BASE}/")

            pref_created = await gw_client.post(
                "/bamboohr/api/gateway.php/halcyonadvisory/v1/employees/",
                auth=ADMIN_AUTH,
                json={"firstName": "Prefix", "lastName": "Hire", "jobTitle": "Analyst"},
            )
            assert pref_created.status_code == 201
            pref_loc = pref_created.headers["location"]
            assert pref_loc.startswith(f"{PREFIX_BASE}/api/gateway.php/halcyonadvisory/v1/employees/")
            assert (await gw_client.get(pref_loc, auth=ADMIN_AUTH)).status_code == 200

        # Directory XML response when Accept: application/xml
        dir_xml = await client.get(
            f"{GW}/employees/directory",
            auth=ADMIN_AUTH,
            headers={"Accept": "application/xml"},
        )
        assert dir_xml.status_code == 200
        assert "application/xml" in dir_xml.headers["content-type"]
        root = ET.fromstring(dir_xml.text)
        assert root.tag == "directory"
        assert len(root.findall("./employees/employee")) == 46

        # Create employee in host mode -> 201 + Location header round-trips!
        sofia_id = _emp_id(client.hub, "p005")
        created = await client.post(
            f"{GW}/employees/",
            auth=ADMIN_AUTH,
            json={
                "firstName": "Elena",
                "lastName": "Vance",
                "jobTitle": "Audit Associate",
                "department": "Audit & Assurance",
                "location": "New York",
                "supervisorId": sofia_id,
                "payRate": "84000.00",
            },
        )
        assert created.status_code == 201, created.text
        loc = created.headers["location"]
        assert loc.startswith(f"{GW}/employees/")
        new_id = created.json()["id"]

        fetched = await client.get(
            loc,
            params={"fields": "firstName,lastName,supervisor,supervisorId,payRate"},
            auth=ADMIN_AUTH,
        )
        assert fetched.status_code == 200
        assert fetched.json()["supervisor"] == "Sofia Alvarez"
        assert fetched.json()["payRate"] == "84000.00"

        # Update employee + verify /employees/changed?since=&type=updated
        client.hub.clock.advance(timedelta(minutes=5))
        since_ts = client.hub.clock.now().isoformat()
        client.hub.clock.advance(timedelta(seconds=5))
        upd = await client.post(
            f"{GW}/employees/{new_id}",
            auth=ADMIN_AUTH,
            json={"jobTitle": "Senior Audit Associate", "payRate": "98000.00"},
        )
        assert upd.status_code == 200
        changed = (
            await client.get(
                f"{GW}/employees/changed",
                params={"since": since_ts, "type": "updated"},
                auth=ADMIN_AUTH,
            )
        ).json()
        assert new_id in changed["employees"]
        assert changed["employees"][new_id]["action"] == "Updated"

        # Tabular endpoints: jobInfo, compensation, employmentStatus, emergencyContacts
        comp_rows = (await client.get(f"{GW}/employees/{new_id}/tables/compensation", auth=ADMIN_AUTH)).json()
        assert len(comp_rows) == 2  # initial hire + update
        assert comp_rows[-1]["rate"]["value"] == "98000.00"

        add_comp = await client.post(
            f"{GW}/employees/{new_id}/tables/compensation",
            auth=ADMIN_AUTH,
            json={
                "startDate": "2026-11-01",
                "rate": {"value": "105000.00", "currency": "USD"},
                "type": "Salary",
                "reason": "Promotion",
            },
        )
        assert add_comp.status_code == 201
        assert (
            await client.get(f"{GW}/employees/{new_id}", params={"fields": "payRate"}, auth=ADMIN_AUTH)
        ).json()["payRate"] == "105000.00"

        add_emerg = await client.post(
            f"{GW}/employees/{new_id}/tables/emergencyContacts",
            auth=ADMIN_AUTH,
            json={"name": "Victor Vance", "relationship": "Spouse", "mobilePhone": "+12125550177"},
        )
        assert add_emerg.status_code == 201
        ec_rows = (
            await client.get(f"{GW}/employees/{new_id}/tables/emergencyContacts", auth=ADMIN_AUTH)
        ).json()
        assert any(r["name"] == "Victor Vance" for r in ec_rows)


# ---------------------------------------------------------------------------
# 5. Time Off Lifecycle, Who's Out, Calculator, Files/Blobs & Custom Reports
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_time_off_lifecycle_files_meta_and_reports(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        aisha_id = _emp_id(client.hub, "p007")
        emp_hdr = bearer(await mint(client, API, user="p007"))
        mgr_hdr = bearer(await mint(client, API, user="p005"))

        # Time off types
        types_resp = (await client.get(f"{GW}/meta/time_off/types", headers=emp_hdr)).json()
        type_names = {t["name"] for t in types_resp["timeOffTypes"]}
        assert {"Vacation", "Sick", "Personal", "Parental"} == type_names

        # Baseline calculator balance for Aisha
        calc_before = (
            await client.post(
                f"{GW}/employees/{aisha_id}/time_off/calculator",
                headers=emp_hdr,
                json={"end": "2026-12-31"},
            )
        ).json()
        vac_before = float(next(x for x in calc_before if x["name"] == "Vacation")["balance"])

        # Aisha submits a new 3-day vacation request
        sub = await client.put(
            f"{GW}/employees/{aisha_id}/time_off/request",
            headers=emp_hdr,
            json={
                "start": "2026-11-16",
                "end": "2026-11-18",
                "timeOffTypeId": "1",
                "status": "requested",
                "notes": [{"from": "employee", "note": "November long weekend"}],
            },
        )
        assert sub.status_code == 201, sub.text
        req_id = sub.json()["id"]
        assert sub.json()["status"]["status"] == "requested"
        assert sub.json()["amount"]["amount"] == "3"

        # Before approval, NOT in whos_out
        out_before = (
            await client.get(
                f"{GW}/time_off/whos_out",
                params={"start": "2026-11-15", "end": "2026-11-20"},
                headers=emp_hdr,
            )
        ).json()
        assert all(entry["id"] != req_id for entry in out_before)

        # Sofia approves Aisha's request
        appr = await client.put(
            f"{GW}/time_off/requests/{req_id}/status",
            headers=mgr_hdr,
            json={"status": "approved", "note": "Coverage looks good."},
        )
        assert appr.status_code == 200
        assert appr.json()["status"]["status"] == "approved"

        # Now appears in whos_out AND calculator balance decreased by 3.0 days!
        out_after = (
            await client.get(
                f"{GW}/time_off/whos_out",
                params={"start": "2026-11-15", "end": "2026-11-20"},
                headers=emp_hdr,
            )
        ).json()
        assert any(entry["id"] == req_id and entry["employeeId"] == aisha_id for entry in out_after)

        calc_after = (
            await client.post(
                f"{GW}/employees/{aisha_id}/time_off/calculator",
                headers=emp_hdr,
                json={"end": "2026-12-31"},
            )
        ).json()
        vac_after = float(next(x for x in calc_after if x["name"] == "Vacation")["balance"])
        assert vac_after == pytest.approx(vac_before - 3.0, abs=0.1)

        # Employee can cancel their own request
        cancel = await client.put(
            f"{GW}/time_off/requests/{req_id}/status",
            headers=emp_hdr,
            json={"status": "canceled", "note": "Trip rescheduled"},
        )
        assert cancel.status_code == 200
        assert cancel.json()["status"]["status"] == "canceled"

        # --- Employee Files & Real Blob Bytes ---
        # Admin sees all 3 files for Aisha (Offer PDF, Onboarding TXT, HR Confidential Comp Memo PDF)
        admin_files = (await client.get(f"{GW}/employees/{aisha_id}/files/view", auth=ADMIN_AUTH)).json()
        admin_flat = [f for cat in admin_files["categories"] for f in cat["files"]]
        assert len(admin_flat) == 3
        conf_file = next(f for f in admin_flat if f["shareWithEmployee"] == "no")
        offer_pdf = next(
            f
            for f in admin_flat
            if f["originalFileName"].endswith(".pdf") and f["shareWithEmployee"] == "yes"
        )

        # Employee only sees the 2 shared files; direct download of confidential file -> 403!
        emp_files = (await client.get(f"{GW}/employees/{aisha_id}/files/view", headers=emp_hdr)).json()
        emp_flat = [f for cat in emp_files["categories"] for f in cat["files"]]
        assert len(emp_flat) == 2
        assert all(f["id"] != conf_file["id"] for f in emp_flat)
        assert (
            await client.get(f"{GW}/employees/{aisha_id}/files/{conf_file['id']}", headers=emp_hdr)
        ).status_code == 403

        # Employee downloads shared Offer Letter PDF -> real valid PDF bytes!
        dl = await client.get(f"{GW}/employees/{aisha_id}/files/{offer_pdf['id']}", headers=emp_hdr)
        assert dl.status_code == 200
        assert dl.headers["content-type"] == "application/pdf"
        assert dl.content.startswith(b"%PDF-1.4")
        assert b"Aisha Bello" in dl.content

        # --- Meta Fields, Meta Lists & Custom Reports (JSON + CSV) ---
        meta_fields = (await client.get(f"{GW}/meta/fields", auth=ADMIN_AUTH)).json()
        assert any(f["alias"] == "payRate" for f in meta_fields)

        meta_lists = (await client.get(f"{GW}/meta/lists", auth=ADMIN_AUTH)).json()
        dept_list = next(item for item in meta_lists if item["alias"] == "department")
        assert any(opt["name"] == "Audit & Assurance" for opt in dept_list["options"])

        csv_rep = await client.post(
            f"{GW}/reports/custom",
            params={"format": "csv"},
            auth=ADMIN_AUTH,
            json={
                "title": "Audit Roster",
                "fields": ["firstName", "lastName", "department", "jobTitle"],
                "filters": {"department": "Audit & Assurance", "status": "Active"},
            },
        )
        assert csv_rep.status_code == 200
        assert "text/csv" in csv_rep.headers["content-type"]
        assert "Aisha,Bello,Audit & Assurance" in csv_rep.text


# ---------------------------------------------------------------------------
# 6. Signed Webhooks (HMAC-SHA256), Control-Plane Actions, Faults & Reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_signed_webhooks_actions_faults_and_reset(make_client: Any) -> None:
    received: list[tuple[bytes, dict[str, str]]] = []
    receiver = FastAPI()

    @receiver.post("/bhr-hook")
    async def receive_hook(request: Request) -> dict[str, bool]:
        raw = await request.body()
        received.append((raw, {k.lower(): v for k, v in request.headers.items()}))
        return {"ok": True}

    async with make_client("bamboohr") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        aisha_id = _emp_id(client.hub, "p007")

        # Monitor fields metadata
        mf = (await client.get(f"{GW}/webhooks/monitor_fields", auth=ADMIN_AUTH)).json()
        assert any(f["alias"] == "jobTitle" for f in mf["fields"])

        # Create active webhook monitoring jobTitle and timeOff
        created_hook = await client.post(
            f"{GW}/webhooks",
            auth=ADMIN_AUTH,
            json={
                "name": "HRIS Change Stream",
                "monitorFields": ["jobTitle", "timeOff", "status"],
                "postFields": {"firstName": "First Name", "jobTitle": "Job Title", "status": "Status"},
                "url": "http://consumer.test/bhr-hook",
                "format": "json",
                "includeCompanyDomain": True,
            },
        )
        assert created_hook.status_code == 201, created_hook.text
        hook = created_hook.json()
        private_key = hook["privateKey"]
        assert len(private_key) == 64

        # List, get, and update webhook
        listed = (await client.get(f"{GW}/webhooks", auth=ADMIN_AUTH)).json()["webhooks"]
        assert any(h["id"] == hook["id"] for h in listed)
        got = (await client.get(f"{GW}/webhooks/{hook['id']}", auth=ADMIN_AUTH)).json()
        assert got["name"] == "HRIS Change Stream"
        upd_hook = (
            await client.put(
                f"{GW}/webhooks/{hook['id']}",
                auth=ADMIN_AUTH,
                json={"name": "HRIS Change Stream v2"},
            )
        ).json()
        assert upd_hook["name"] == "HRIS Change Stream v2"

        # Employee update triggers signed webhook delivery!
        await client.post(
            f"{GW}/employees/{aisha_id}",
            auth=ADMIN_AUTH,
            json={"jobTitle": "Audit Manager"},
        )
        assert len(received) == 1
        raw_body, hdrs = received[0]
        ts = hdrs["x-bamboohr-timestamp"]
        expected_sig = hmac_sha256_hex(private_key, raw_body + ts.encode("utf-8"))
        assert hdrs["x-bamboohr-signature"] == expected_sig
        event_json = json.loads(raw_body)
        assert event_json["companyDomain"] == "halcyonadvisory"
        assert event_json["employees"][0]["id"] == aisha_id
        assert event_json["employees"][0]["fields"]["Job Title"]["value"] == "Audit Manager"

        # Time-off approval triggers signed webhook delivery too!
        reqs = (
            await client.get(
                f"{GW}/time_off/requests",
                params={"employeeId": aisha_id, "status": "requested"},
                auth=ADMIN_AUTH,
            )
        ).json()
        await client.put(
            f"{GW}/time_off/requests/{reqs[0]['id']}/status",
            auth=ADMIN_AUTH,
            json={"status": "approved", "note": "Approved"},
        )
        assert len(received) == 2
        raw2, hdrs2 = received[1]
        assert hdrs2["x-bamboohr-signature"] == hmac_sha256_hex(
            private_key, raw2 + hdrs2["x-bamboohr-timestamp"].encode("utf-8")
        )
        assert json.loads(raw2)["event"] == "time_off.status_updated"

        # --- Control-Plane Actions ---
        hired = await client.post(
            f"{API}/_emulator/actions/hire_employee",
            json={
                "firstName": "Marcus",
                "lastName": "Vega",
                "jobTitle": "Consultant",
                "department": "Advisory",
                "location": "Chicago",
                "payRate": "102000.00",
            },
        )
        assert hired.status_code == 200
        vega_id = hired.json()["id"]

        submitted_pto = await client.post(
            f"{API}/_emulator/actions/submit_time_off",
            json={"employeeId": vega_id, "start": "2026-12-10", "end": "2026-12-11", "timeOffTypeId": "1"},
        )
        assert submitted_pto.status_code == 200
        pto_id = submitted_pto.json()["id"]

        approved_pto = await client.post(
            f"{API}/_emulator/actions/approve_time_off",
            json={"requestId": pto_id, "note": "Action approved"},
        )
        assert approved_pto.status_code == 200
        assert approved_pto.json()["status"] == "approved"

        # Mint token for Vega, then terminate_employee action revokes token!
        vega_tok = await mint(client, API, user=vega_id)
        assert (await client.get(f"{GW}/employees/0", headers=bearer(vega_tok))).status_code == 200
        term = await client.post(
            f"{API}/_emulator/actions/terminate_employee",
            json={"employeeId": vega_id, "reason": "End of contract"},
        )
        assert term.status_code == 200
        assert term.json()["status"] == "Inactive"
        assert (await client.get(f"{GW}/employees/0", headers=bearer(vega_tok))).status_code == 401

        # Delete webhook
        del_hook = await client.delete(f"{GW}/webhooks/{hook['id']}", auth=ADMIN_AUTH)
        assert del_hook.status_code == 200
        assert (await client.get(f"{GW}/webhooks/{hook['id']}", auth=ADMIN_AUTH)).status_code == 404

        # Fault injection returns BambooHR error envelope + X-BambooHR-Error-Message
        await client.post(
            f"{API}/_emulator/faults",
            json={
                "path": "/api/gateway.php/halcyonadvisory/v1/employees/directory",
                "status": 429,
                "times": 1,
            },
        )
        throttled = await client.get(f"{GW}/employees/directory", auth=ADMIN_AUTH)
        assert throttled.status_code == 429
        assert throttled.headers["retry-after"] == "2"
        assert "x-bamboohr-error-message" in throttled.headers
        assert throttled.json()["status"] == 429

        # Reset cleanly restores seeded employees & state
        assert (await client.post(f"{API}/_emulator/reset")).status_code == 200
        after_dir = (await client.get(f"{GW}/employees/directory", auth=ADMIN_AUTH)).json()
        assert len(after_dir["employees"]) == 45
        aisha_after = (
            await client.get(f"{GW}/employees/{aisha_id}", params={"fields": "jobTitle"}, auth=ADMIN_AUTH)
        ).json()
        assert aisha_after["jobTitle"] == "Senior Audit Associate"


# ---------------------------------------------------------------------------
# 7. Native MCP Server (/_emulator/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bamboohr_mcp_server_all_tools_resources_prompts_and_acls(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        aisha_id = _emp_id(client.hub, "p007")
        maya_id = _emp_id(client.hub, "p018")

        # GET /_emulator/mcp metadata & official parity status
        info = (await client.get(f"{API}/_emulator/mcp")).json()
        assert info["available"] is True
        assert info["serverName"] == "bamboohr-mcp"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert info["officialReference"] is None
        assert info["toolCount"] == 12
        assert set(info["tools"]) == {
            "get_employee_directory",
            "get_employee",
            "create_employee",
            "update_employee",
            "get_employee_table",
            "list_time_off_requests",
            "request_time_off",
            "update_time_off_status",
            "get_whos_out",
            "run_custom_report",
            "list_webhooks",
            "list_meta_fields",
        }

        # initialize, resources/read, prompts/get
        init = await _mcp_call(client, "initialize", req_id=1)
        assert init["result"]["serverInfo"]["name"] == "bamboohr-mcp"

        res = await _mcp_call(client, "resources/read", {"uri": "bamboohr://directory"}, req_id=2)
        dir_res = json.loads(res["result"]["contents"][0]["text"])
        assert len(dir_res["employees"]) == 45

        prompt = await _mcp_call(
            client,
            "prompts/get",
            {"name": "pto_review_queue", "arguments": {"start": "2026-10-16", "end": "2026-11-30"}},
            req_id=3,
        )
        assert "list_time_off_requests" in prompt["result"]["messages"][0]["content"]["text"]

        # Exercise all 12 tools end-to-end
        r_dir = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_employee_directory", "arguments": {"department": "Audit"}},
            req_id=10,
        )
        assert r_dir["result"]["isError"] is False
        assert len(json.loads(r_dir["result"]["content"][0]["text"])["employees"]) >= 7

        r_emp = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "get_employee",
                "arguments": {"employee_id": aisha_id, "fields": "firstName,jobTitle,payRate"},
            },
            req_id=11,
        )
        assert r_emp["result"]["isError"] is False
        assert json.loads(r_emp["result"]["content"][0]["text"])["firstName"] == "Aisha"

        r_create = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "create_employee",
                "arguments": {
                    "firstName": "Nora",
                    "lastName": "Sato",
                    "jobTitle": "Tax Analyst",
                    "department": "Tax",
                    "location": "Chicago",
                },
            },
            req_id=12,
        )
        assert r_create["result"]["isError"] is False
        nora_id = json.loads(r_create["result"]["content"][0]["text"])["id"]

        r_upd = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "update_employee",
                "arguments": {"employee_id": nora_id, "fields": {"jobTitle": "Senior Tax Analyst"}},
            },
            req_id=13,
        )
        assert r_upd["result"]["isError"] is False
        assert json.loads(r_upd["result"]["content"][0]["text"])["jobTitle"] == "Senior Tax Analyst"

        r_tbl = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_employee_table", "arguments": {"employee_id": nora_id, "table": "jobInfo"}},
            req_id=14,
        )
        assert r_tbl["result"]["isError"] is False
        assert len(json.loads(r_tbl["result"]["content"][0]["text"])) >= 2

        r_req = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "request_time_off",
                "arguments": {
                    "employee_id": nora_id,
                    "start": "2026-12-07",
                    "end": "2026-12-08",
                    "time_off_type_id": "1",
                    "note": "Winter break",
                },
            },
            req_id=15,
        )
        assert r_req["result"]["isError"] is False
        new_req_id = json.loads(r_req["result"]["content"][0]["text"])["id"]

        r_list_req = await _mcp_call(
            client,
            "tools/call",
            {"name": "list_time_off_requests", "arguments": {"employee_id": nora_id, "status": "requested"}},
            req_id=16,
        )
        assert r_list_req["result"]["isError"] is False
        assert any(r["id"] == new_req_id for r in json.loads(r_list_req["result"]["content"][0]["text"]))

        r_status = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "update_time_off_status",
                "arguments": {"request_id": new_req_id, "status": "approved", "note": "Approved via MCP"},
            },
            req_id=17,
        )
        assert r_status["result"]["isError"] is False
        assert json.loads(r_status["result"]["content"][0]["text"])["status"]["status"] == "approved"

        r_out = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_whos_out", "arguments": {"start": "2026-12-07", "end": "2026-12-09"}},
            req_id=18,
        )
        assert r_out["result"]["isError"] is False
        assert any(x["employeeId"] == nora_id for x in json.loads(r_out["result"]["content"][0]["text"]))

        r_rep = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "run_custom_report",
                "arguments": {"title": "MCP Comp Report", "fields": ["firstName", "department", "payRate"]},
            },
            req_id=19,
        )
        assert r_rep["result"]["isError"] is False
        assert len(json.loads(r_rep["result"]["content"][0]["text"])["employees"]) >= 47

        r_hooks = await _mcp_call(client, "tools/call", {"name": "list_webhooks", "arguments": {}}, req_id=20)
        assert r_hooks["result"]["isError"] is False
        assert "webhooks" in json.loads(r_hooks["result"]["content"][0]["text"])

        r_fields = await _mcp_call(
            client, "tools/call", {"name": "list_meta_fields", "arguments": {}}, req_id=21
        )
        assert r_fields["result"]["isError"] is False
        assert any(f["alias"] == "department" for f in json.loads(r_fields["result"]["content"][0]["text"]))

        # User-scoped MCP call enforces fail-closed RBAC (regular employee p007 cannot read Maya's comp or run comp report)
        denied_tbl = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_employee_table", "arguments": {"employee_id": maya_id, "table": "compensation"}},
            req_id=30,
            headers={"X-Emulator-User": "p007"},
        )
        assert denied_tbl["result"]["isError"] is True
        assert "HTTP 403" in denied_tbl["result"]["content"][0]["text"]

        denied_rep = await _mcp_call(
            client,
            "tools/call",
            {"name": "run_custom_report", "arguments": {"title": "Blocked", "fields": ["firstName", "ssn"]}},
            req_id=31,
            headers={"X-Emulator-User": "p007"},
        )
        assert denied_rep["result"]["isError"] is True
        assert "HTTP 403" in denied_rep["result"]["content"][0]["text"]


# ---------------------------------------------------------------------------
# 8. ACL & Token Grant Regressions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inactive_employee_acl_time_off_approvals_and_photos(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        aisha_id = _emp_id(client.hub, "p007")
        paul_id = _emp_id(client.hub, "p046")
        mgr_hdr = bearer(await mint(client, API, user="p005"))
        p006_hdr = bearer(await mint(client, API, user="p006"))

        pending = (
            await client.get(f"{GW}/time_off/requests", params={"status": "requested"}, auth=ADMIN_AUTH)
        ).json()
        aisha_req = next(r for r in pending if r["employeeId"] == aisha_id)

        term = await client.post(
            f"{API}/_emulator/actions/terminate_employee",
            json={"employeeId": aisha_id, "reason": "Voluntary resignation"},
        )
        assert term.status_code == 200

        unfiltered = await client.get(f"{GW}/time_off/requests", headers=mgr_hdr)
        assert unfiltered.status_code == 200
        assert all(r["employeeId"] != aisha_id for r in unfiltered.json())

        calc = {"end": "2026-12-31"}
        status_url = f"{GW}/time_off/requests/{aisha_req['id']}/status"
        denied = (
            await client.get(f"{GW}/time_off/requests", params={"employeeId": aisha_id}, headers=mgr_hdr),
            await client.post(f"{GW}/employees/{aisha_id}/time_off/calculator", headers=mgr_hdr, json=calc),
            await client.put(status_url, headers=mgr_hdr, json={"status": "approved"}),
            await client.put(status_url, headers=mgr_hdr, json={"status": "canceled"}),
            await client.get(f"{GW}/employees/{aisha_id}/photo/small", headers=mgr_hdr),
            await client.get(f"{GW}/time_off/requests", params={"employeeId": paul_id}, headers=p006_hdr),
            await client.post(f"{GW}/employees/{paul_id}/time_off/calculator", headers=p006_hdr, json=calc),
            await client.get(f"{GW}/employees/{paul_id}/photo/small", headers=p006_hdr),
        )
        for resp in denied:
            assert resp.status_code == 403
            assert "x-bamboohr-error-message" in resp.headers

        pto = await client.get(f"{GW}/time_off/requests", params={"employeeId": aisha_id}, auth=ADMIN_AUTH)
        assert pto.status_code == 200
        for url in (f"{GW}/employees/{aisha_id}/photo/small", f"{GW}/employees/{paul_id}/photo/small"):
            assert (await client.get(url, auth=ADMIN_AUTH)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("via_job_table", [False, True])
async def test_department_transfer_removes_hr_admin(make_client: Any, via_job_table: bool) -> None:
    async with make_client("bamboohr") as client:
        ethan_id = _emp_id(client.hub, "p032")
        aisha_id = _emp_id(client.hub, "p007")
        hdr = bearer(await mint(client, API, user="p032"))
        pay = {"fields": "payRate"}

        assert (await client.get(f"{GW}/webhooks", headers=hdr)).status_code == 200
        assert (await client.get(f"{GW}/employees/{aisha_id}", params=pay, headers=hdr)).status_code == 200

        if via_job_table:
            xfer = await client.post(
                f"{GW}/employees/{ethan_id}/tables/jobInfo",
                auth=ADMIN_AUTH,
                json={"date": "2026-10-16", "department": "Advisory", "jobTitle": "Consultant"},
            )
            assert xfer.status_code == 201
        else:
            xfer = await client.post(
                f"{GW}/employees/{ethan_id}",
                auth=ADMIN_AUTH,
                json={"department": "Advisory"},
            )
            assert xfer.status_code == 200

        r_hooks = await client.get(f"{GW}/webhooks", headers=hdr)
        assert r_hooks.status_code == 403
        assert "x-bamboohr-error-message" in r_hooks.headers
        assert (await client.get(f"{GW}/employees/{aisha_id}", params=pay, headers=hdr)).status_code == 403

        tok = await client.post(f"{API}/_emulator/tokens", json={"user": "p032"})
        assert tok.status_code == 200
        assert tok.json()["role"] == "employee"


@pytest.mark.asyncio
async def test_token_grant_rejects_missing_user_with_app_only_false(make_client: Any) -> None:
    async with make_client("bamboohr") as client:
        for payload in ({"app_only": False}, {"user": None, "app_only": False}):
            resp = await client.post(f"{API}/_emulator/tokens", json=payload)
            assert resp.status_code == 400
            assert "x-bamboohr-error-message" in resp.headers
            assert resp.json()["status"] == 400
