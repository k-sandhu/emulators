"""Comprehensive tests for the ServiceNow ITSM & Knowledge Base emulator and its native MCP server."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import get_mcp_spec
from emulators.testing.helpers import bearer, mint

BASE = "https://halcyonadvisory.service-now.com"
ADMIN_AUTH = ("admin", "admin")


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _parse_links(header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in header.split(","):
        m = re.match(r'\s*<([^>]+)>\s*;\s*rel="([^"]+)"', part)
        if m:
            out[m.group(2)] = m.group(1)
    return out


# ---------------------------------------------------------------------------
# 1. Seeding speed, determinism, and directory integrity
# ---------------------------------------------------------------------------


def test_deterministic_seed_is_fast_and_complete() -> None:
    hub1 = EmulatorHub(providers=["servicenow"], anchor="2026-10-16")
    ctx1 = hub1.contexts["servicenow"]
    # Time provider.seed() directly (independent of shared World generation / provider discovery).
    ctx1.store.clear()
    t0 = time.perf_counter()
    ctx1.provider.seed(ctx1)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.3, f"ServiceNow seed took {elapsed:.3f}s (budget < 0.3s)"

    hub2 = EmulatorHub(providers=["servicenow"], anchor="2026-10-16")
    s1 = ctx1.store
    s2 = hub2.contexts["servicenow"].store

    assert len(s1["sys_user"]) == 48  # admin + 47 world employees
    assert len(s1["sys_user_group"]) == 11  # 8 departments + 3 ops groups
    assert len(s1["sys_user_grmember"]) >= 50
    assert len(s1["kb_knowledge_base"]) == 4
    assert len(s1["kb_knowledge"]) == 18
    assert len(s1["incident"]) == 20
    assert len(s1["change_request"]) == 10
    assert len(s1["sys_journal_field"]) >= 30

    # All sys_ids are 32-char lowercase hex and identical across runs.
    for table in ("sys_user", "sys_user_group", "kb_knowledge", "incident", "change_request"):
        ids1 = s1[table].ids()
        ids2 = s2[table].ids()
        assert ids1 == ids2
        for sid in ids1:
            assert re.fullmatch(r"[0-9a-f]{32}", sid), f"Bad sys_id {sid} in {table}"


# ---------------------------------------------------------------------------
# 2. Authentication: Basic, OAuth 2.0 (PKCE, password, client_credentials, refresh), Bearer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_basic_and_bearer_auth_and_error_envelope(make_client: Any) -> None:
    async with make_client("servicenow") as client:
        # Unauthenticated -> 401 ServiceNow error envelope
        r = await client.get(f"{BASE}/api/now/table/incident")
        assert r.status_code == 401
        body = r.json()
        assert body["status"] == "failure"
        assert "message" in body["error"] and "detail" in body["error"]
        assert "Basic" in r.headers.get("www-authenticate", "")

        # Basic admin:admin
        r_admin = await client.get(f"{BASE}/api/now/table/incident", auth=ADMIN_AUTH)
        assert r_admin.status_code == 200
        assert len(r_admin.json()["result"]) == 20

        # Basic employee <user_name>:halcyon
        r_emp = await client.get(f"{BASE}/api/now/table/incident", auth=("maya.chen", "halcyon"))
        assert r_emp.status_code == 200
        assert len(r_emp.json()["result"]) == 2

        # Wrong password -> 401
        r_bad = await client.get(f"{BASE}/api/now/table/incident", auth=("maya.chen", "wrong"))
        assert r_bad.status_code == 401

        # Inactive employee (Paul Henderson, p046) -> 401
        r_inactive = await client.get(f"{BASE}/api/now/table/incident", auth=("paul.henderson", "halcyon"))
        assert r_inactive.status_code == 401

        # Control plane token minting (user + app_only)
        tok_user = await mint(client, BASE, user="p018")
        r_u = await client.get(f"{BASE}/api/now/table/incident", headers=bearer(tok_user))
        assert r_u.status_code == 200
        assert len(r_u.json()["result"]) == 2

        tok_app = await mint(client, BASE, app_only=True)
        r_app = await client.get(f"{BASE}/api/now/table/incident", headers=bearer(tok_app))
        assert r_app.status_code == 200
        assert len(r_app.json()["result"]) == 20

        # Wildcard host alias routes to the same ServiceNow provider
        r_wild = await client.get(
            "https://dev99123.service-now.com/api/now/table/sys_user_group",
            headers=bearer(tok_app),
        )
        assert r_wild.status_code == 200
        assert len(r_wild.json()["result"]) == 11


@pytest.mark.asyncio
async def test_admin_password_override_setting() -> None:
    hub = EmulatorHub(
        providers=["servicenow"],
        anchor="2026-10-16",
        settings={"servicenow": {"ADMIN_PASSWORD": "custom-secret-pw"}},
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        r_old = await client.get(f"{BASE}/api/now/table/incident", auth=("admin", "admin"))
        assert r_old.status_code == 401
        r_new = await client.get(f"{BASE}/api/now/table/incident", auth=("admin", "custom-secret-pw"))
        assert r_new.status_code == 200


@pytest.mark.asyncio
async def test_oauth2_pkce_password_client_credentials_and_refresh(make_client: Any) -> None:
    async with make_client("servicenow") as client:
        # Account picker HTML when login_hint is omitted
        picker = await client.get(
            f"{BASE}/oauth_auth.do",
            params={
                "response_type": "code",
                "client_id": "servicenow-emulator-client",
                "redirect_uri": "https://app.example/cb",
            },
        )
        assert picker.status_code == 200
        assert "maya.chen" in picker.text

        # Authorization code + PKCE S256 with login_hint
        verifier = "super-secret-pkce-verifier-string-1234567890"
        challenge = _pkce_s256(verifier)
        authz = await client.get(
            f"{BASE}/oauth_auth.do",
            params={
                "response_type": "code",
                "client_id": "servicenow-emulator-client",
                "redirect_uri": "https://app.example/cb",
                "state": "xyz-state",
                "login_hint": "maya.chen",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlparse(authz.headers["location"]).query)
        assert qs["state"] == ["xyz-state"]
        code = qs["code"][0]

        # Wrong PKCE verifier rejected
        bad_exch = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "authorization_code",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
                "redirect_uri": "https://app.example/cb",
                "code": code,
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_exch.status_code == 400
        assert bad_exch.json()["error"] == "invalid_grant"

        # Valid PKCE exchange
        exch = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "authorization_code",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
                "redirect_uri": "https://app.example/cb",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert exch.status_code == 200
        tok_body = exch.json()
        assert tok_body["token_type"] == "Bearer"
        assert tok_body["access_token"]
        assert tok_body["refresh_token"]

        # Code is single-use
        replay = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "authorization_code",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
                "redirect_uri": "https://app.example/cb",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert replay.status_code == 400

        # Refresh token rotation
        refreshed = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "refresh_token",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
                "refresh_token": tok_body["refresh_token"],
            },
        )
        assert refreshed.status_code == 200
        new_tok = refreshed.json()["access_token"]
        r_ref = await client.get(f"{BASE}/api/now/table/incident", headers=bearer(new_tok))
        assert r_ref.status_code == 200
        assert len(r_ref.json()["result"]) == 2  # Still scoped to maya.chen!

        # Old refresh token is revoked
        old_ref = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "refresh_token",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
                "refresh_token": tok_body["refresh_token"],
            },
        )
        assert old_ref.status_code == 400

        # Password grant
        pw_res = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "password",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
                "username": "admin",
                "password": "admin",
            },
        )
        assert pw_res.status_code == 200
        r_pw = await client.get(
            f"{BASE}/api/now/table/incident", headers=bearer(pw_res.json()["access_token"])
        )
        assert len(r_pw.json()["result"]) == 20

        # Client credentials grant (app-only)
        cc_res = await client.post(
            f"{BASE}/oauth_token.do",
            data={
                "grant_type": "client_credentials",
                "client_id": "servicenow-emulator-client",
                "client_secret": "servicenow-emulator-secret",
            },
        )
        assert cc_res.status_code == 200
        assert "refresh_token" not in cc_res.json()
        r_cc = await client.get(
            f"{BASE}/api/now/table/kb_knowledge", headers=bearer(cc_res.json()["access_token"])
        )
        assert len(r_cc.json()["result"]) == 18


# ---------------------------------------------------------------------------
# 3. Role, Group & KB User-Criteria ACL Enforcement (Fail Closed)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_kb_user_criteria_and_incident_acl_fail_closed(make_client: Any) -> None:
    async with make_client("servicenow") as client:
        admin_kbs = (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge",
                params={"sysparm_display_value": "true"},
                auth=ADMIN_AUTH,
            )
        ).json()["result"]
        assert len(admin_kbs) == 18

        sec_article = next(a for a in admin_kbs if a["kb_knowledge_base"] == "Security Restricted KB")
        hr_article = next(a for a in admin_kbs if a["kb_knowledge_base"] == "HR Confidential KB")
        fin_article = next(a for a in admin_kbs if a["kb_knowledge_base"] == "Finance & Audit KB")
        it_article = next(
            a
            for a in admin_kbs
            if a["kb_knowledge_base"] == "IT Knowledge Base" and a["workflow_state"] == "Published"
        )
        draft_article = next(a for a in admin_kbs if a["workflow_state"] == "Draft")

        # 1) Maya Chen (p018, Advisory, standard snc_internal employee)
        tok_maya = await mint(client, BASE, user="p018")
        maya_kbs_resp = await client.get(
            f"{BASE}/api/now/table/kb_knowledge",
            params={"sysparm_display_value": "true"},
            headers=bearer(tok_maya),
        )
        assert maya_kbs_resp.status_code == 200
        maya_kbs = maya_kbs_resp.json()["result"]
        maya_kb_titles = {a["kb_knowledge_base"] for a in maya_kbs}
        assert maya_kb_titles == {"IT Knowledge Base", "Finance & Audit KB"}
        assert len(maya_kbs) == 11  # 7 published IT + 4 Finance & Audit
        assert maya_kbs_resp.headers["x-total-count"] == "11"

        # Direct GET allowed for IT & Finance/Audit, 403 fail-closed for Security, HR, and Draft
        assert (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge/{it_article['sys_id']}", headers=bearer(tok_maya)
            )
        ).status_code == 200
        assert (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge/{fin_article['sys_id']}", headers=bearer(tok_maya)
            )
        ).status_code == 200

        for blocked in (sec_article, hr_article, draft_article):
            res = await client.get(
                f"{BASE}/api/now/table/kb_knowledge/{blocked['sys_id']}", headers=bearer(tok_maya)
            )
            assert res.status_code == 403
            assert res.json()["status"] == "failure"

        # 2) Olivia Grant (p031, People & Culture) sees IT + HR, blocked on Finance & Security
        tok_olivia = await mint(client, BASE, user="p031")
        olivia_kbs = (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge",
                params={"sysparm_display_value": "true"},
                headers=bearer(tok_olivia),
            )
        ).json()["result"]
        assert {a["kb_knowledge_base"] for a in olivia_kbs} == {"IT Knowledge Base", "HR Confidential KB"}
        assert (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge/{fin_article['sys_id']}", headers=bearer(tok_olivia)
            )
        ).status_code == 403
        assert (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge/{sec_article['sys_id']}", headers=bearer(tok_olivia)
            )
        ).status_code == 403

        # 3) Natalie Cho (p040, Growth) sees IT Knowledge Base only
        tok_natalie = await mint(client, BASE, user="p040")
        natalie_kbs = (
            await client.get(
                f"{BASE}/api/now/table/kb_knowledge",
                params={"sysparm_display_value": "true"},
                headers=bearer(tok_natalie),
            )
        ).json()["result"]
        assert {a["kb_knowledge_base"] for a in natalie_kbs} == {"IT Knowledge Base"}

        # 4) Kwame Asante (p037, IT / Security Operations, itil role) sees all KBs & incidents
        tok_kwame = await mint(client, BASE, user="p037")
        kwame_kbs = (
            await client.get(f"{BASE}/api/now/table/kb_knowledge", headers=bearer(tok_kwame))
        ).json()["result"]
        assert len(kwame_kbs) == 18

        # 5) Incident ACLs: Maya sees only her own 2 incidents; direct GET on other user's incident -> 403
        all_incs = (await client.get(f"{BASE}/api/now/table/incident", auth=ADMIN_AUTH)).json()["result"]
        other_inc = next(i for i in all_incs if i["number"] == "INC0010002")  # p004 Daniel Kowalski
        maya_inc = next(i for i in all_incs if i["number"] == "INC0010001")  # p018 Maya Chen

        maya_inc_list = await client.get(f"{BASE}/api/now/table/incident", headers=bearer(tok_maya))
        assert maya_inc_list.headers["x-total-count"] == "2"
        assert {i["number"] for i in maya_inc_list.json()["result"]} == {"INC0010001", "INC0010008"}

        assert (
            await client.get(f"{BASE}/api/now/table/incident/{maya_inc['sys_id']}", headers=bearer(tok_maya))
        ).status_code == 200
        assert (
            await client.get(f"{BASE}/api/now/table/incident/{other_inc['sys_id']}", headers=bearer(tok_maya))
        ).status_code == 403

        # Standard employee cannot see internal work_notes in sys_journal_field
        maya_journals = (
            await client.get(f"{BASE}/api/now/table/sys_journal_field", headers=bearer(tok_maya))
        ).json()["result"]
        assert len(maya_journals) >= 2
        assert all(j["element"] == "comments" for j in maya_journals)

        # Standard employee cannot write work_notes, delete incidents, or create KB articles
        assert (
            await client.patch(
                f"{BASE}/api/now/table/incident/{maya_inc['sys_id']}",
                json={"work_notes": "Attempted internal note"},
                headers=bearer(tok_maya),
            )
        ).status_code == 403
        assert (
            await client.delete(
                f"{BASE}/api/now/table/incident/{maya_inc['sys_id']}",
                headers=bearer(tok_maya),
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{BASE}/api/now/table/kb_knowledge",
                json={"short_description": "Unauthorized KB"},
                headers=bearer(tok_maya),
            )
        ).status_code == 403


# ---------------------------------------------------------------------------
# 4. Encoded Query Engine (sysparm_query), Incremental Sync, Display Values & Pagination
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_encoded_query_engine_and_incremental_sync(make_client: Any) -> None:
    async with make_client("servicenow") as client:
        # Compound query with >= timestamp and ORDERBYDESC
        q = "active=true^priority<=2^sys_updated_on>=2026-10-10 00:00:00^ORDERBYDESCsys_updated_on"
        r = await client.get(
            f"{BASE}/api/now/table/incident",
            params={"sysparm_query": q},
            auth=ADMIN_AUTH,
        )
        assert r.status_code == 200
        rows = r.json()["result"]
        assert len(rows) >= 5
        timestamps = [row["sys_updated_on"] for row in rows]
        assert timestamps == sorted(timestamps, reverse=True)
        for row in rows:
            assert row["active"] == "true"
            assert int(row["priority"]) <= 2
            assert row["sys_updated_on"] >= "2026-10-10 00:00:00"

        # LIKE, STARTSWITH, IN, !=, ISEMPTY, ISNOTEMPTY, dot-walking, OR
        r_like = await client.get(
            f"{BASE}/api/now/table/incident",
            params={"sysparm_query": "short_descriptionLIKEVPN^ORshort_descriptionLIKESharePoint"},
            auth=ADMIN_AUTH,
        )
        assert len(r_like.json()["result"]) >= 3

        r_starts = await client.get(
            f"{BASE}/api/now/table/incident",
            params={"sysparm_query": "numberSTARTSWITHINC001001^stateIN1,2,3^ORDERBYnumber"},
            auth=ADMIN_AUTH,
        )
        starts_rows = r_starts.json()["result"]
        assert starts_rows
        assert [row["number"] for row in starts_rows] == sorted(row["number"] for row in starts_rows)
        assert all(
            row["number"].startswith("INC001001") and row["state"] in ("1", "2", "3") for row in starts_rows
        )

        r_empty = await client.get(
            f"{BASE}/api/now/table/incident",
            params={"sysparm_query": "closed_atISEMPTY^commentsISNOTEMPTY"},
            auth=ADMIN_AUTH,
        )
        assert all(row["closed_at"] == "" and row["comments"] != "" for row in r_empty.json()["result"])

        r_dot = await client.get(
            f"{BASE}/api/now/table/incident",
            params={"sysparm_query": "assignment_group.name=Security Operations^caller_id.user_name!=admin"},
            auth=ADMIN_AUTH,
        )
        assert len(r_dot.json()["result"]) == 3

        # Incremental sync after clock advance + new mutation
        client.hub.clock.freeze()
        watermark = "2026-10-16 00:00:00"
        client.hub.clock.advance(timedelta(hours=1))
        created = await client.post(
            f"{BASE}/api/now/table/incident",
            json={"short_description": "Incremental sync probe", "priority": "1"},
            auth=ADMIN_AUTH,
        )
        assert created.status_code == 201
        created_ts = created.json()["result"]["sys_updated_on"]

        r_inc = await client.get(
            f"{BASE}/api/now/table/incident",
            params={"sysparm_query": f"sys_updated_on>={created_ts}"},
            auth=ADMIN_AUTH,
        )
        inc_rows = r_inc.json()["result"]
        assert len(inc_rows) == 1
        assert inc_rows[0]["short_description"] == "Incremental sync probe"
        assert watermark < created_ts


@pytest.mark.asyncio
async def test_display_values_fields_and_pagination_headers(make_client: Any) -> None:
    async with make_client("servicenow") as client:
        # Page 1 of 5 with sysparm_fields & display_value modes
        r1 = await client.get(
            f"{BASE}/api/now/table/incident",
            params={
                "sysparm_limit": 5,
                "sysparm_offset": 0,
                "sysparm_fields": "sys_id,number,priority,caller_id",
                "sysparm_query": "ORDERBYnumber",
            },
            auth=ADMIN_AUTH,
        )
        assert r1.status_code == 200
        assert r1.headers["x-total-count"] == "20"
        links = _parse_links(r1.headers["link"])
        assert "first" in links and "next" in links and "last" in links and "prev" not in links
        assert links["next"].startswith(f"{BASE}/api/now/table/incident?")

        page1 = r1.json()["result"]
        assert len(page1) == 5
        assert set(page1[0].keys()) == {"sys_id", "number", "priority", "caller_id"}
        assert isinstance(page1[0]["caller_id"], dict)
        assert page1[0]["caller_id"]["link"].startswith(f"{BASE}/api/now/table/sys_user/")

        # Follow rel="next" directly
        r2 = await client.get(links["next"], auth=ADMIN_AUTH)
        assert r2.status_code == 200
        page2 = r2.json()["result"]
        assert len(page2) == 5
        assert page2[0]["number"] == "INC0010006"
        links2 = _parse_links(r2.headers["link"])
        assert "prev" in links2 and "next" in links2

        # sysparm_display_value=true and =all
        r_true = await client.get(
            f"{BASE}/api/now/table/incident/{page1[0]['sys_id']}",
            params={"sysparm_display_value": "true"},
            auth=ADMIN_AUTH,
        )
        inc_true = r_true.json()["result"]
        assert inc_true["caller_id"] == "Maya Chen"
        assert inc_true["priority"] == "2 - High"
        assert inc_true["state"] == "In Progress"

        r_all = await client.get(
            f"{BASE}/api/now/table/incident/{page1[0]['sys_id']}",
            params={"sysparm_display_value": "all"},
            auth=ADMIN_AUTH,
        )
        inc_all = r_all.json()["result"]
        assert inc_all["caller_id"]["display_value"] == "Maya Chen"
        assert len(inc_all["caller_id"]["value"]) == 32
        assert inc_all["priority"] == {"display_value": "2 - High", "value": "2"}


@pytest.mark.asyncio
async def test_prefix_mode_pagination_links(make_hub: Any) -> None:
    hub = make_hub("servicenow")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway), base_url="http://localhost:44080"
    ) as client:
        r = await client.get(
            "/servicenow/api/now/table/incident",
            params={"sysparm_limit": 5, "sysparm_offset": 0},
            auth=ADMIN_AUTH,
        )
        assert r.status_code == 200
        links = _parse_links(r.headers["link"])
        assert links["next"].startswith("http://localhost:44080/servicenow/api/now/table/incident?")


# ---------------------------------------------------------------------------
# 5. CRUD on incident, change_request, kb_knowledge, Stats API, Faults & Reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_crud_stats_faults_and_reset(make_client: Any) -> None:
    async with make_client("servicenow") as client:
        # Create incident
        c_inc = await client.post(
            f"{BASE}/api/now/table/incident",
            json={
                "short_description": "Database replica lag spike",
                "impact": "1",
                "urgency": "2",
                "caller_id": "maya.chen",
                "assignment_group": "IT Service Desk",
                "work_notes": "Initial investigation started.",
            },
            auth=ADMIN_AUTH,
        )
        assert c_inc.status_code == 201
        inc = c_inc.json()["result"]
        assert inc["number"] == "INC0010021"
        assert inc["priority"] == "2"
        assert c_inc.headers["location"].endswith(f"/api/now/table/incident/{inc['sys_id']}")

        # PATCH & PUT incident -> journal entry appended + close sets active=false
        p_inc = await client.patch(
            f"{BASE}/api/now/table/incident/{inc['sys_id']}",
            json={"state": "6", "comments": "Replica caught up after index rebuild."},
            auth=ADMIN_AUTH,
        )
        assert p_inc.status_code == 200
        assert p_inc.json()["result"]["resolved_at"] != ""

        put_inc = await client.put(
            f"{BASE}/api/now/table/incident/{inc['sys_id']}",
            json={"state": "7", "close_code": "Solved (Permanently)"},
            auth=ADMIN_AUTH,
        )
        assert put_inc.status_code == 200
        assert put_inc.json()["result"]["active"] == "false"
        assert put_inc.json()["result"]["closed_at"] != ""

        journals = (
            await client.get(
                f"{BASE}/api/now/table/sys_journal_field",
                params={"sysparm_query": f"element_id={inc['sys_id']}"},
                auth=ADMIN_AUTH,
            )
        ).json()["result"]
        assert {j["element"] for j in journals} == {"work_notes", "comments"}

        # DELETE incident
        d_inc = await client.delete(f"{BASE}/api/now/table/incident/{inc['sys_id']}", auth=ADMIN_AUTH)
        assert d_inc.status_code == 204
        assert (
            await client.get(f"{BASE}/api/now/table/incident/{inc['sys_id']}", auth=ADMIN_AUTH)
        ).status_code == 404

        # CRUD change_request
        c_chg = await client.post(
            f"{BASE}/api/now/table/change_request",
            json={"short_description": "Upgrade firewall rules", "type": "emergency", "risk": "2"},
            auth=ADMIN_AUTH,
        )
        assert c_chg.status_code == 201
        chg = c_chg.json()["result"]
        assert chg["number"] == "CHG0030011"
        assert chg["type"] == "emergency"
        assert (
            await client.patch(
                f"{BASE}/api/now/table/change_request/{chg['sys_id']}",
                json={"state": "3"},
                auth=ADMIN_AUTH,
            )
        ).json()["result"]["active"] == "false"

        # CRUD kb_knowledge
        c_kb = await client.post(
            f"{BASE}/api/now/table/kb_knowledge",
            json={
                "short_description": "New Zero Trust Runbook",
                "text": "Runbook steps.",
                "kb_knowledge_base": "IT Knowledge Base",
            },
            auth=ADMIN_AUTH,
        )
        assert c_kb.status_code == 201
        kb = c_kb.json()["result"]
        assert kb["number"] == "KB0010019"

        # Stats API (overall + grouped + ACL-filtered)
        st_all = (await client.get(f"{BASE}/api/now/stats/incident", auth=ADMIN_AUTH)).json()
        assert st_all["result"]["stats"]["count"] == "20"

        st_grp = (
            await client.get(
                f"{BASE}/api/now/stats/incident",
                params={"sysparm_group_by": "priority", "sysparm_query": "active=true"},
                auth=ADMIN_AUTH,
            )
        ).json()
        assert isinstance(st_grp["result"], list)
        assert sum(int(g["stats"]["count"]) for g in st_grp["result"]) == 17

        tok_maya = await mint(client, BASE, user="p018")
        st_maya = (await client.get(f"{BASE}/api/now/stats/incident", headers=bearer(tok_maya))).json()
        assert st_maya["result"]["stats"]["count"] == "2"

        # Fault injection returns ServiceNow error envelope + Retry-After
        await client.post(
            f"{BASE}/_emulator/faults",
            json={"path": "/api/now/table/incident", "status": 429, "times": 1},
        )
        throttled = await client.get(f"{BASE}/api/now/table/incident", auth=ADMIN_AUTH)
        assert throttled.status_code == 429
        assert throttled.headers["retry-after"] == "2"
        assert throttled.json()["status"] == "failure"

        # Reset restores seeded tables and number counters
        await client.post(f"{BASE}/_emulator/reset")
        after = (await client.get(f"{BASE}/api/now/table/change_request", auth=ADMIN_AUTH)).json()["result"]
        assert len(after) == 10
        c_again = await client.post(
            f"{BASE}/api/now/table/incident",
            json={"short_description": "Post-reset incident"},
            auth=ADMIN_AUTH,
        )
        assert c_again.json()["result"]["number"] == "INC0010021"


# ---------------------------------------------------------------------------
# 6. Native MCP Server (/_emulator/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_servicenow_mcp_server_tools_resources_prompts_and_acls(make_client: Any) -> None:
    spec = get_mcp_spec("servicenow")
    assert spec is not None
    assert spec.matches_official is False
    assert spec.official_status == "custom-full"
    assert spec.official_reference is None
    assert len(spec.tools) == 10
    assert len(spec.resources) == 1
    assert len(spec.prompts) == 1

    async with make_client("servicenow") as client:
        info = (await client.get(f"{BASE}/_emulator/mcp")).json()
        assert info["available"] is True
        assert info["provider"] == "servicenow"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert len(info["tools"]) == 10

        async def mcp_call(
            method: str,
            params: dict[str, Any] | None = None,
            *,
            user: str | None = None,
        ) -> dict[str, Any]:
            headers = {"X-Emulator-User": user} if user else {}
            r = await client.post(
                f"{BASE}/_emulator/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers=headers,
            )
            assert r.status_code == 200
            return r.json()

        # initialize + tools/list
        init = await mcp_call("initialize")
        assert init["result"]["serverInfo"]["provider"] == "servicenow"
        tools_list = await mcp_call("tools/list")
        tool_names = {t["name"] for t in tools_list["result"]["tools"]}
        assert tool_names == {
            "query_table",
            "list_incidents",
            "get_incident",
            "create_incident",
            "update_incident",
            "list_change_requests",
            "create_change_request",
            "search_knowledge_base",
            "list_users",
            "list_groups",
        }

        async def call_tool(name: str, arguments: dict[str, Any], *, user: str | None = None) -> Any:
            reply = await mcp_call("tools/call", {"name": name, "arguments": arguments}, user=user)
            res = reply["result"]
            assert res["isError"] is False, f"Tool {name} errored: {res}"
            return json.loads(res["content"][0]["text"])

        # 1. query_table
        qt = await call_tool("query_table", {"table": "sys_user_grmember", "limit": 5})
        assert len(qt["result"]) == 5

        # 2. list_incidents
        incs = await call_tool("list_incidents", {"active": True, "priority": "1"})
        assert len(incs["result"]) >= 2

        # 3. get_incident (with journal)
        one = await call_tool("get_incident", {"number": "INC0010001", "include_journal": True})
        assert one["result"]["number"] == "INC0010001"
        assert len(one["journal"]) >= 2

        # 4. create_incident
        new_inc = await call_tool(
            "create_incident",
            {"short_description": "MCP created VPN alert", "priority": "2", "caller_id": "maya.chen"},
        )
        new_inc_id = new_inc["result"]["sys_id"]
        assert new_inc["result"]["number"] == "INC0010021"

        # 5. update_incident
        upd_inc = await call_tool(
            "update_incident",
            {"sys_id": new_inc_id, "state": "2", "work_notes": "Assigned via MCP"},
        )
        assert upd_inc["result"]["state"] == "In Progress"

        # 6. list_change_requests
        chgs = await call_tool("list_change_requests", {"type": "emergency"})
        assert len(chgs["result"]) == 2

        # 7. create_change_request
        new_chg = await call_tool(
            "create_change_request",
            {"short_description": "MCP scheduled cert renewal", "type": "standard", "risk": "4"},
        )
        assert new_chg["result"]["number"] == "CHG0030011"

        # 8. search_knowledge_base (admin vs delegated user ACLs!)
        kb_admin = await call_tool("search_knowledge_base", {"query": "CONFIDENTIAL"})
        assert len(kb_admin["result"]) >= 4

        kb_maya = await call_tool("search_knowledge_base", {"query": "CONFIDENTIAL"}, user="p018")
        assert kb_maya["result"] == []  # Security & HR articles hidden for p018!

        kb_maya_vpn = await call_tool("search_knowledge_base", {"query": "VPN"}, user="p018")
        assert len(kb_maya_vpn["result"]) >= 1

        # 9. list_users
        users = await call_tool("list_users", {"active": True, "department": "Technology"})
        assert len(users["result"]) >= 5

        # 10. list_groups
        groups = await call_tool("list_groups", {"active": True})
        assert any(g["name"] == "Security Operations" for g in groups["result"])

        # Resource read
        res_read = await mcp_call("resources/read", {"uri": "emulators://servicenow/itsm-overview"})
        overview = json.loads(res_read["result"]["contents"][0]["text"])
        assert int(overview["active_incidents"]["count"]) >= 17
        assert len(overview["knowledge_bases"]) == 4

        # Prompt get
        prompt_res = await mcp_call(
            "prompts/get",
            {"name": "servicenow_incident_triage", "arguments": {"incident_number": "INC0010001"}},
        )
        assert "INC0010001" in prompt_res["result"]["messages"][0]["content"]["text"]
