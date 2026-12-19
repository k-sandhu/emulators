"""End-to-end HTTP, Job Board, RBAC, webhook, action, and MCP tests for Greenhouse Recruiting."""

from __future__ import annotations

import base64
import io
import json
import re
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.hub import EmulatorHub
from emulators.core.introspect import analyze_store
from emulators.core.webhooks import hmac_sha256_hex
from emulators.testing.helpers import bearer, mint

HARVEST = "https://harvest.greenhouse.io"
BOARDS = "https://boards-api.greenhouse.io"
PREFIX_BASE = "http://localhost:44080/greenhouse"
ADMIN_AUTH = ("gh_harvest_halcyon_local", "")


def _parse_link_header(header: str) -> dict[str, str]:
    return {m.group(2): m.group(1) for m in re.finditer(r'<([^>]+)>;\s*rel="([^"]+)"', header)}


def _seed_lookup(hub: EmulatorHub) -> dict[str, Any]:
    store = hub.contexts["greenhouse"].store
    users_by_world = {u["_world_id"]: u for u in store["users"]}
    jobs_by_req = {j["requisition_id"]: j for j in store["jobs"]}
    cands_by_email = {c["email_addresses"][0]["value"]: c for c in store["candidates"]}
    return {
        "store": store,
        "users": users_by_world,
        "jobs": jobs_by_req,
        "candidates": cands_by_email,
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
        f"{HARVEST}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Authentication, env override, Bearer tokens, and On-Behalf-Of header
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_basic_bearer_and_errors(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        # Missing auth -> 401 Harvest envelope
        r_missing = await client.get(f"{HARVEST}/v1/jobs")
        assert r_missing.status_code == 401
        assert "WWW-Authenticate" in r_missing.headers
        body = r_missing.json()
        assert "message" in body and isinstance(body["errors"], list) and "field" in body["errors"][0]

        # Wrong API key -> 401
        r_bad_basic = await client.get(f"{HARVEST}/v1/jobs", auth=("wrong_key", ""))
        assert r_bad_basic.status_code == 401

        # Non-empty password with valid key -> 401
        r_bad_pw = await client.get(f"{HARVEST}/v1/jobs", auth=("gh_harvest_halcyon_local", "extra"))
        assert r_bad_pw.status_code == 401

        # Wrong Bearer -> 401
        r_bad_bearer = await client.get(f"{HARVEST}/v1/jobs", headers=bearer("gh_tok_invalid"))
        assert r_bad_bearer.status_code == 401

        # Valid Harvest Basic auth -> 200 with all 8 seeded jobs (including confidential)
        r_ok = await client.get(f"{HARVEST}/v1/jobs", auth=ADMIN_AUTH)
        assert r_ok.status_code == 200
        assert len(r_ok.json()) == 8

        # Valid app_only Bearer token -> Site Admin access
        app_tok = await mint(client, HARVEST, app_only=True)
        r_app = await client.get(f"{HARVEST}/v1/jobs", headers=bearer(app_tok))
        assert r_app.status_code == 200
        assert len(r_app.json()) == 8

        # Valid user Bearer token by email
        maya_tok = await mint(client, HARVEST, user="maya.chen@halcyonadvisory.example")
        r_maya = await client.get(f"{HARVEST}/v1/users", headers=bearer(maya_tok))
        assert r_maya.status_code == 200
        assert len(r_maya.json()) >= 40


@pytest.mark.asyncio
async def test_api_key_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_GREENHOUSE_API_KEY", "gh_harvest_custom_secret")
    hub = EmulatorHub(providers=["greenhouse"], anchor="2026-10-16", webhook_mode="sync")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        assert (await client.get(f"{HARVEST}/v1/jobs", auth=ADMIN_AUTH)).status_code == 401
        ok = await client.get(f"{HARVEST}/v1/jobs", auth=("gh_harvest_custom_secret", ""))
        assert ok.status_code == 200
        assert len(ok.json()) == 8


@pytest.mark.asyncio
async def test_on_behalf_of_validation_and_auditing(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        leila = seed["users"]["p033"]
        elena = seed["candidates"]["elena.vance@candidates.example"]

        # Non-existent On-Behalf-Of -> 400 with field="On-Behalf-Of"
        r_bad = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            auth=ADMIN_AUTH,
            headers={"On-Behalf-Of": "99999999"},
            json={"body": "Should fail"},
        )
        assert r_bad.status_code == 400
        assert r_bad.json()["errors"][0]["field"] == "On-Behalf-Of"

        # Malformed On-Behalf-Of -> 400
        r_nan = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            auth=ADMIN_AUTH,
            headers={"On-Behalf-Of": "not-an-id"},
            json={"body": "Should fail"},
        )
        assert r_nan.status_code == 400

        # Valid On-Behalf-Of -> note attributed to Leila Farahani
        r_ok = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            auth=ADMIN_AUTH,
            headers={"On-Behalf-Of": str(leila["id"])},
            json={"body": "Confirmed CPA license status.", "visibility": "public"},
        )
        assert r_ok.status_code == 201
        note = r_ok.json()
        assert note["user"]["id"] == leila["id"]
        assert note["user"]["name"] == "Leila Farahani"


# ---------------------------------------------------------------------------
# 2. Public Job Board API (unauthenticated, boards-api.greenhouse.io + prefix)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_public_job_board_unauthenticated_and_filters_confidential(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        open_pub_job = seed["jobs"]["REQ-2026-001"]
        conf_job = seed["jobs"]["REQ-2026-006"]
        closed_job = seed["jobs"]["REQ-2026-007"]
        draft_job = seed["jobs"]["REQ-2026-008"]

        # Unknown board token -> 404
        assert (await client.get(f"{BOARDS}/v1/boards/unknown_org/jobs")).status_code == 404
        assert (await client.get(f"{BOARDS}/v1/boards/unknown_org/departments")).status_code == 404
        assert (await client.get(f"{BOARDS}/v1/boards/unknown_org/offices")).status_code == 404

        # List jobs WITHOUT any auth headers
        r_jobs = await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/jobs")
        assert r_jobs.status_code == 200
        payload = r_jobs.json()
        assert payload["meta"]["total"] == 5
        returned_ids = {j["id"] for j in payload["jobs"]}
        assert open_pub_job["id"] in returned_ids
        assert conf_job["id"] not in returned_ids
        assert closed_job["id"] not in returned_ids
        assert draft_job["id"] not in returned_ids
        # Content omitted unless ?content=true
        assert all("content" not in j for j in payload["jobs"])
        assert payload["jobs"][0]["absolute_url"].startswith(
            "https://app.greenhouse.io/halcyonadvisory/jobs/"
        )

        # With ?content=true -> includes HTML description
        r_content = await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/jobs", params={"content": "true"})
        assert r_content.status_code == 200
        assert all("content" in j and "<div" in j["content"] for j in r_content.json()["jobs"])

        # Single public job -> 200 with content
        r_one = await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/jobs/{open_pub_job['id']}")
        assert r_one.status_code == 200
        assert r_one.json()["title"] == "Senior Audit Associate"
        assert "content" in r_one.json()

        # Confidential, closed, and draft jobs -> 404 on Public Job Board
        assert (
            await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/jobs/{conf_job['id']}")
        ).status_code == 404
        assert (
            await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/jobs/{closed_job['id']}")
        ).status_code == 404
        assert (
            await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/jobs/{draft_job['id']}")
        ).status_code == 404

        # Departments & Offices public views never leak confidential/closed/draft
        r_depts = await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/departments")
        assert r_depts.status_code == 200
        dept_job_ids = {j["id"] for d in r_depts.json()["departments"] for j in d["jobs"]}
        assert dept_job_ids == returned_ids

        r_offices = await client.get(f"{BOARDS}/v1/boards/halcyonadvisory/offices")
        assert r_offices.status_code == 200
        office_job_ids = {
            j["id"] for o in r_offices.json()["offices"] for d in o["departments"] for j in d["jobs"]
        }
        assert office_job_ids == returned_ids

        # Prefix mode also works unauthenticated for Job Board & sets prefix URLs
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway), base_url="http://localhost:44080"
        ) as gw:
            r_pref = await gw.get(f"{PREFIX_BASE}/v1/boards/halcyonadvisory/jobs")
            assert r_pref.status_code == 200
            assert r_pref.json()["meta"]["total"] == 5
            assert r_pref.json()["jobs"][0]["absolute_url"].startswith(f"{PREFIX_BASE}/halcyonadvisory/jobs/")


# ---------------------------------------------------------------------------
# 3. Fail-Closed RBAC & ACLs (Site Admin, Hiring Manager, Interviewer, Basic)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fail_closed_rbac_confidential_offers_and_interviewer(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        store = seed["store"]
        audit_job = seed["jobs"]["REQ-2026-001"]  # HM: p006, Interviewer: p007
        advisory_job = seed["jobs"]["REQ-2026-003"]  # HM: p019
        conf_job = seed["jobs"]["REQ-2026-006"]  # Confidential; HM: p001/p002, Recruiter: p031

        elena = seed["candidates"]["elena.vance@candidates.example"]  # Audit job
        catherine = seed["candidates"]["catherine.beaumont@candidates.example"]  # Confidential ONLY

        audit_offer = next(o for o in store["offers"] if o["job_id"] == audit_job["id"])
        advisory_offer = next(
            o for o in store["offers"] if o["job_id"] == advisory_job["id"] and o["status"] == "unresolved"
        )
        conf_offer = next(o for o in store["offers"] if o["job_id"] == conf_job["id"])
        elena_app = next(a for a in store["applications"] if a["candidate_id"] == elena["id"])
        priyanka_app = next(a for a in store["applications"] if a["id"] == advisory_offer["application_id"])

        # Mint tokens for each persona
        admin_h = bearer(await mint(client, HARVEST, user="p035"))  # Site Admin (Arjun)
        hm_audit_h = bearer(await mint(client, HARVEST, user="p006"))  # HM on Audit (James Thornton)
        exec_rec_h = bearer(await mint(client, HARVEST, user="p031"))  # Recruiter on Confidential (Olivia)
        interviewer_h = bearer(await mint(client, HARVEST, user="p007"))  # Interviewer on Audit (Aisha)
        basic_h = bearer(await mint(client, HARVEST, user="p044"))  # Basic user (Rebecca Stein)

        # --- Site Admin ---
        assert (await client.get(f"{HARVEST}/v1/jobs/{conf_job['id']}", headers=admin_h)).status_code == 200
        assert (
            await client.get(f"{HARVEST}/v1/offers/{conf_offer['id']}", headers=admin_h)
        ).status_code == 200
        assert len((await client.get(f"{HARVEST}/v1/offers", headers=admin_h)).json()) == 5

        # --- Hiring Manager on Audit (p006) ---
        hm_jobs = (await client.get(f"{HARVEST}/v1/jobs", headers=hm_audit_h)).json()
        assert len(hm_jobs) == 7  # all non-confidential jobs; confidential excluded
        assert all(not j["confidential"] for j in hm_jobs)
        assert (
            await client.get(f"{HARVEST}/v1/jobs/{conf_job['id']}", headers=hm_audit_h)
        ).status_code == 403
        # Cannot see confidential-only candidate
        assert (
            await client.get(f"{HARVEST}/v1/candidates/{catherine['id']}", headers=hm_audit_h)
        ).status_code == 403
        hm_cand_ids = {
            c["id"] for c in (await client.get(f"{HARVEST}/v1/candidates", headers=hm_audit_h)).json()
        }
        assert catherine["id"] not in hm_cand_ids
        # Offers: sees ONLY offers on jobs where p006 is in hiring_team
        hm_offers = (await client.get(f"{HARVEST}/v1/offers", headers=hm_audit_h)).json()
        assert {o["id"] for o in hm_offers} == {audit_offer["id"]}
        assert (
            await client.get(f"{HARVEST}/v1/offers/{advisory_offer['id']}", headers=hm_audit_h)
        ).status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/offers/{conf_offer['id']}", headers=hm_audit_h)
        ).status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/applications/{priyanka_app['id']}/offers", headers=hm_audit_h)
        ).status_code == 403
        # Cannot reject or manage unrelated job's application
        assert (
            await client.post(f"{HARVEST}/v1/applications/{priyanka_app['id']}/reject", headers=hm_audit_h)
        ).status_code == 403
        # Cannot manage webhooks
        assert (await client.get(f"{HARVEST}/v1/webhooks", headers=hm_audit_h)).status_code == 403

        # --- Authorized Confidential Search Team Member (p031) ---
        assert (
            await client.get(f"{HARVEST}/v1/jobs/{conf_job['id']}", headers=exec_rec_h)
        ).status_code == 200
        assert (
            await client.get(f"{HARVEST}/v1/candidates/{catherine['id']}", headers=exec_rec_h)
        ).status_code == 200
        assert (
            await client.get(f"{HARVEST}/v1/offers/{conf_offer['id']}", headers=exec_rec_h)
        ).status_code == 200

        # --- Interviewer (p007, Aisha Bello — interviews on Audit only) ---
        iv_jobs = (await client.get(f"{HARVEST}/v1/jobs", headers=interviewer_h)).json()
        assert {j["id"] for j in iv_jobs} == {audit_job["id"]}
        assert (
            await client.get(f"{HARVEST}/v1/jobs/{conf_job['id']}", headers=interviewer_h)
        ).status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/jobs/{advisory_job['id']}", headers=interviewer_h)
        ).status_code == 403

        # Sees ONLY her own scheduled interviews and scorecards
        iv_list = (await client.get(f"{HARVEST}/v1/scheduled_interviews", headers=interviewer_h)).json()
        assert len(iv_list) >= 1
        aisha_uid = seed["users"]["p007"]["id"]
        assert all(any(m["id"] == aisha_uid for m in iv["interviewers"]) for iv in iv_list)

        sc_list = (await client.get(f"{HARVEST}/v1/scorecards", headers=interviewer_h)).json()
        assert len(sc_list) >= 1
        assert all(sc["interviewer"]["id"] == aisha_uid for sc in sc_list)

        # Cannot see other users' private notes on Elena's activity feed
        elena_feed_admin = (
            await client.get(f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed", headers=admin_h)
        ).json()
        assert any(n["private"] for n in elena_feed_admin["notes"])
        elena_feed_iv = (
            await client.get(f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed", headers=interviewer_h)
        ).json()
        assert len(elena_feed_iv["notes"]) >= 1
        assert all(not n["private"] for n in elena_feed_iv["notes"])

        # Cannot read offers, hire, reject, move, or advance
        assert (await client.get(f"{HARVEST}/v1/offers", headers=interviewer_h)).status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/offers/{audit_offer['id']}", headers=interviewer_h)
        ).status_code == 403
        assert (
            await client.post(f"{HARVEST}/v1/applications/{elena_app['id']}/hire", headers=interviewer_h)
        ).status_code == 403
        assert (
            await client.post(f"{HARVEST}/v1/applications/{elena_app['id']}/reject", headers=interviewer_h)
        ).status_code == 403
        assert (
            await client.post(f"{HARVEST}/v1/applications/{elena_app['id']}/advance", headers=interviewer_h)
        ).status_code == 403

        # --- Basic User (p044) ---
        assert (await client.get(f"{HARVEST}/v1/jobs", headers=basic_h)).json() == []
        assert (await client.get(f"{HARVEST}/v1/candidates", headers=basic_h)).json() == []
        assert (await client.get(f"{HARVEST}/v1/applications", headers=basic_h)).json() == []
        assert (await client.get(f"{HARVEST}/v1/offers", headers=basic_h)).status_code == 403
        assert (
            await client.post(f"{HARVEST}/v1/jobs", headers=basic_h, json={"name": "Nope"})
        ).status_code == 403


@pytest.mark.asyncio
async def test_link_candidate_requires_candidate_and_job_management(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        p006 = seed["users"]["p006"]
        audit_job = seed["jobs"]["REQ-2026-001"]  # HM: p006
        advisory_job = seed["jobs"]["REQ-2026-003"]  # HM: p019
        elena = seed["candidates"]["elena.vance@candidates.example"]  # Audit only (managed by p006)
        priyanka = seed["candidates"]["priyanka.deshmukh@candidates.example"]  # Advisory/IT (not p006)
        catherine = seed["candidates"]["catherine.beaumont@candidates.example"]  # Confidential only

        r_job2 = await client.post(
            f"{HARVEST}/v1/jobs",
            auth=ADMIN_AUTH,
            json={
                "name": "Audit Manager",
                "hiring_team": {"hiring_managers": [{"id": p006["id"]}]},
            },
        )
        assert r_job2.status_code == 201
        audit_job_2 = r_job2.json()

        hm_audit_h = bearer(await mint(client, HARVEST, user="p006"))
        apps_before = len((await client.get(f"{HARVEST}/v1/applications", auth=ADMIN_AUTH)).json())

        # Has candidate management (Elena), lacks job management (Advisory) -> 403
        r_app_no_job = await client.post(
            f"{HARVEST}/v1/applications",
            headers=hm_audit_h,
            json={"candidate_id": elena["id"], "job_id": advisory_job["id"]},
        )
        assert r_app_no_job.status_code == 403
        r_cand_app_no_job = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/applications",
            headers=hm_audit_h,
            json={"job_id": advisory_job["id"]},
        )
        assert r_cand_app_no_job.status_code == 403

        # Lacks candidate management (Priyanka, readable), has job management (Audit) -> 403
        r_app_no_cand = await client.post(
            f"{HARVEST}/v1/applications",
            headers=hm_audit_h,
            json={"candidate_id": priyanka["id"], "job_id": audit_job["id"]},
        )
        assert r_app_no_cand.status_code == 403
        r_cand_app_no_cand = await client.post(
            f"{HARVEST}/v1/candidates/{priyanka['id']}/applications",
            headers=hm_audit_h,
            json={"job_id": audit_job["id"]},
        )
        assert r_cand_app_no_cand.status_code == 403

        # Hidden confidential-only candidate (Catherine), has job management (Audit) -> 403 or 404
        r_app_hidden = await client.post(
            f"{HARVEST}/v1/applications",
            headers=hm_audit_h,
            json={"candidate_id": catherine["id"], "job_id": audit_job["id"]},
        )
        assert r_app_hidden.status_code in (403, 404)
        r_cand_app_hidden = await client.post(
            f"{HARVEST}/v1/candidates/{catherine['id']}/applications",
            headers=hm_audit_h,
            json={"job_id": audit_job["id"]},
        )
        assert r_cand_app_hidden.status_code in (403, 404)

        apps_after_denied = len((await client.get(f"{HARVEST}/v1/applications", auth=ADMIN_AUTH)).json())
        assert apps_after_denied == apps_before

        # Has both candidate management (Elena) and job management (Audit Manager) -> 201
        r_allowed = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/applications",
            headers=hm_audit_h,
            json={"job_id": audit_job_2["id"]},
        )
        assert r_allowed.status_code == 201
        assert r_allowed.json()["candidate_id"] == elena["id"]
        assert r_allowed.json()["jobs"][0]["id"] == audit_job_2["id"]

        # An admin can link a second job, but the original confidential search
        # still limits access to the candidate and their activity feed.
        linked = await client.post(
            f"{HARVEST}/v1/applications",
            auth=ADMIN_AUTH,
            json={"candidate_id": catherine["id"], "job_id": audit_job["id"]},
        )
        assert linked.status_code == 201
        for suffix in ("", "/activity_feed"):
            hidden = await client.get(
                f"{HARVEST}/v1/candidates/{catherine['id']}{suffix}", headers=hm_audit_h
            )
            assert hidden.status_code in (403, 404)


@pytest.mark.asyncio
async def test_create_candidate_requires_job_management(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        audit_job = seed["jobs"]["REQ-2026-001"]  # HM: p006
        advisory_job = seed["jobs"]["REQ-2026-003"]  # HM: p019
        conf_job = seed["jobs"]["REQ-2026-006"]  # Confidential; HM: p001/p002, Recruiter: p031
        hm_audit_h = bearer(await mint(client, HARVEST, user="p006"))

        def _payload(email: str, job_ids: list[int]) -> dict[str, Any]:
            return {
                "first_name": "Sam",
                "last_name": "Tester",
                "email_addresses": [{"value": email, "type": "personal"}],
                "applications": [{"job_id": jid} for jid in job_ids],
            }

        # Non-confidential job outside p006 hiring team -> 403 and no candidate created
        unmanaged_email = "sam.unmanaged@candidates.example"
        r_unmanaged = await client.post(
            f"{HARVEST}/v1/candidates",
            headers=hm_audit_h,
            json=_payload(unmanaged_email, [advisory_job["id"]]),
        )
        assert r_unmanaged.status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/candidates", auth=ADMIN_AUTH, params={"email": unmanaged_email})
        ).json() == []

        # Confidential job outside p006 hiring team -> 403 and no candidate created
        conf_email = "sam.conf@candidates.example"
        r_conf = await client.post(
            f"{HARVEST}/v1/candidates",
            headers=hm_audit_h,
            json=_payload(conf_email, [conf_job["id"]]),
        )
        assert r_conf.status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/candidates", auth=ADMIN_AUTH, params={"email": conf_email})
        ).json() == []

        # Mixed managed + unmanaged jobs -> 403 and atomic (no candidate created)
        mixed_email = "sam.mixed@candidates.example"
        r_mixed = await client.post(
            f"{HARVEST}/v1/candidates",
            headers=hm_audit_h,
            json=_payload(mixed_email, [audit_job["id"], advisory_job["id"]]),
        )
        assert r_mixed.status_code == 403
        assert (
            await client.get(f"{HARVEST}/v1/candidates", auth=ADMIN_AUTH, params={"email": mixed_email})
        ).json() == []

        # Job managed by p006 -> 201 with application linked
        allowed_email = "sam.allowed@candidates.example"
        r_ok = await client.post(
            f"{HARVEST}/v1/candidates",
            headers=hm_audit_h,
            json=_payload(allowed_email, [audit_job["id"]]),
        )
        assert r_ok.status_code == 201
        created = r_ok.json()
        assert len(created["applications"]) == 1
        assert created["applications"][0]["jobs"][0]["id"] == audit_job["id"]


@pytest.mark.asyncio
async def test_delegated_on_behalf_of_and_note_user_id_restricted_to_self(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        p006 = seed["users"]["p006"]
        leila = seed["users"]["p033"]
        audit_job = seed["jobs"]["REQ-2026-001"]
        elena = seed["candidates"]["elena.vance@candidates.example"]
        catherine = seed["candidates"]["catherine.beaumont@candidates.example"]

        hm_audit_h = bearer(await mint(client, HARVEST, user="p006"))
        admin_h = bearer(await mint(client, HARVEST, user="p035"))

        # Non-admin delegated token cannot spoof On-Behalf-Of or note user_id
        r_obo_other = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            headers={**hm_audit_h, "On-Behalf-Of": str(leila["id"])},
            json={"body": "Attempted OBO impersonation"},
        )
        assert r_obo_other.status_code == 403

        r_uid_other = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            headers=hm_audit_h,
            json={"body": "Attempted user_id impersonation", "user_id": leila["id"]},
        )
        assert r_uid_other.status_code == 403

        r_job_obo_other = await client.patch(
            f"{HARVEST}/v1/jobs/{audit_job['id']}",
            headers={**hm_audit_h, "On-Behalf-Of": str(leila["id"])},
            json={"notes": "<p>Should not update</p>"},
        )
        assert r_job_obo_other.status_code == 403

        # Non-admin delegated token targeting self succeeds
        r_self = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            headers={**hm_audit_h, "On-Behalf-Of": str(p006["id"])},
            json={"body": "Self-attributed note", "user_id": p006["id"]},
        )
        assert r_self.status_code == 201
        assert r_self.json()["user"]["id"] == p006["id"]

        # Hidden candidate note denied with 403 or 404
        r_hidden_note = await client.post(
            f"{HARVEST}/v1/candidates/{catherine['id']}/activity_feed/notes",
            headers=hm_audit_h,
            json={"body": "Should not see confidential candidate"},
        )
        assert r_hidden_note.status_code in (403, 404)

        # Site Admin Bearer token can delegate On-Behalf-Of and note user_id
        r_admin_obo = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            headers={**admin_h, "On-Behalf-Of": str(leila["id"])},
            json={"body": "Site admin OBO note"},
        )
        assert r_admin_obo.status_code == 201
        assert r_admin_obo.json()["user"]["id"] == leila["id"]

        r_admin_uid = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            headers=admin_h,
            json={"body": "Site admin user_id note", "user_id": leila["id"]},
        )
        assert r_admin_uid.status_code == 201
        assert r_admin_uid.json()["user"]["id"] == leila["id"]

        # Harvest API key can delegate On-Behalf-Of and note user_id
        r_key_obo = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            auth=ADMIN_AUTH,
            headers={"On-Behalf-Of": str(leila["id"])},
            json={"body": "API key OBO note"},
        )
        assert r_key_obo.status_code == 201
        assert r_key_obo.json()["user"]["id"] == leila["id"]

        r_key_uid = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/activity_feed/notes",
            auth=ADMIN_AUTH,
            json={"body": "API key user_id note", "user_id": leila["id"]},
        )
        assert r_key_uid.status_code == 201
        assert r_key_uid.json()["user"]["id"] == leila["id"]


# ---------------------------------------------------------------------------
# 4. Jobs, Reference Data, Candidates, Attachments (Blobs), Pipeline Transitions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jobs_reference_data_and_candidates_blobs(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        # Reference endpoints
        depts = (await client.get(f"{HARVEST}/v1/departments", auth=ADMIN_AUTH)).json()
        offices = (await client.get(f"{HARVEST}/v1/offices", auth=ADMIN_AUTH)).json()
        sources = (await client.get(f"{HARVEST}/v1/sources", auth=ADMIN_AUTH)).json()
        rej_reasons = (await client.get(f"{HARVEST}/v1/rejection_reasons", auth=ADMIN_AUTH)).json()
        close_reasons = (await client.get(f"{HARVEST}/v1/close_reasons", auth=ADMIN_AUTH)).json()
        assert len(depts) >= 5 and len(offices) >= 4
        assert len(sources) >= 5 and len(rej_reasons) >= 5 and len(close_reasons) >= 3

        # Create & patch a job
        r_new_job = await client.post(
            f"{HARVEST}/v1/jobs",
            auth=ADMIN_AUTH,
            json={
                "name": "Staff Security Engineer",
                "department_ids": [depts[0]["id"]],
                "office_ids": [offices[0]["id"]],
                "number_of_openings": 2,
                "status": "open",
            },
        )
        assert r_new_job.status_code == 201, r_new_job.text
        job = r_new_job.json()
        assert len(job["openings"]) == 2

        r_stages = await client.get(f"{HARVEST}/v1/jobs/{job['id']}/stages", auth=ADMIN_AUTH)
        assert r_stages.status_code == 200
        assert [s["name"] for s in r_stages.json()] == [
            "Application Review",
            "Recruiter Screen",
            "Technical / Case Interview",
            "Partner Panel",
            "Offer",
        ]
        assert len((await client.get(f"{HARVEST}/v1/jobs/{job['id']}/openings", auth=ADMIN_AUTH)).json()) == 2
        assert (
            "hiring_managers"
            in (await client.get(f"{HARVEST}/v1/jobs/{job['id']}/hiring_team", auth=ADMIN_AUTH)).json()
        )

        r_patch = await client.patch(
            f"{HARVEST}/v1/jobs/{job['id']}",
            auth=ADMIN_AUTH,
            json={"name": "Principal Security Engineer"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["name"] == "Principal Security Engineer"

        # Seeded candidate PDF resume is real, parser-valid PDF
        seed = _seed_lookup(client.hub)
        elena = seed["candidates"]["elena.vance@candidates.example"]
        cand_wire = (await client.get(f"{HARVEST}/v1/candidates/{elena['id']}", auth=ADMIN_AUTH)).json()
        resume_att = next(a for a in cand_wire["attachments"] if a["type"] == "resume")
        assert resume_att["url"].startswith(f"{HARVEST}/v1/candidates/{elena['id']}/attachments/")

        r_pdf = await client.get(resume_att["url"], auth=ADMIN_AUTH)
        assert r_pdf.status_code == 200
        assert r_pdf.headers["content-type"].startswith("application/pdf")
        assert r_pdf.content.startswith(b"%PDF-1.4")
        # Verify pypdf parses it if installed
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(r_pdf.content))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            assert "Elena Vance" in text
        except ImportError:
            assert b"Elena Vance" in r_pdf.content

        # Prefix mode attachment URL uses prefix base and round-trips
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway), base_url="http://localhost:44080"
        ) as gw:
            cand_pref = (await gw.get(f"{PREFIX_BASE}/v1/candidates/{elena['id']}", auth=ADMIN_AUTH)).json()
            pref_url = cand_pref["attachments"][0]["url"]
            assert pref_url.startswith(f"{PREFIX_BASE}/v1/candidates/{elena['id']}/attachments/")
            assert (await gw.get(pref_url, auth=ADMIN_AUTH)).status_code == 200

        # Upload base64 JSON attachment & multipart attachment and read both back
        sample_b64 = base64.b64encode(b"Portfolio case study summary\n").decode("ascii")
        r_up1 = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/attachments",
            auth=ADMIN_AUTH,
            json={"filename": "case_study.txt", "type": "other", "content": sample_b64},
        )
        assert r_up1.status_code == 201
        r_dl1 = await client.get(r_up1.json()["url"], auth=ADMIN_AUTH)
        assert r_dl1.status_code == 200 and r_dl1.content == b"Portfolio case study summary\n"

        r_up2 = await client.post(
            f"{HARVEST}/v1/candidates/{elena['id']}/attachments",
            auth=ADMIN_AUTH,
            data={"type": "cover_letter"},
            files={"file": ("letter.txt", b"Hello Halcyon!", "text/plain")},
        )
        assert r_up2.status_code == 201
        r_dl2 = await client.get(r_up2.json()["url"], auth=ADMIN_AUTH)
        assert r_dl2.status_code == 200 and r_dl2.content == b"Hello Halcyon!"


@pytest.mark.asyncio
async def test_application_pipeline_move_advance_reject_unreject_hire_and_offers(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        audit_job = seed["jobs"]["REQ-2026-001"]
        stages = (await client.get(f"{HARVEST}/v1/jobs/{audit_job['id']}/stages", auth=ADMIN_AUTH)).json()
        rej_reasons = (await client.get(f"{HARVEST}/v1/rejection_reasons", auth=ADMIN_AUTH)).json()

        # Create candidate with application
        r_cand = await client.post(
            f"{HARVEST}/v1/candidates",
            auth=ADMIN_AUTH,
            json={
                "first_name": "Jordan",
                "last_name": "Mercer",
                "email_addresses": [{"value": "jordan.mercer@candidates.example", "type": "personal"}],
                "phone_numbers": [{"value": "+14165550191", "type": "mobile"}],
                "tags": ["CPA"],
                "applications": [{"job_id": audit_job["id"]}],
            },
        )
        assert r_cand.status_code == 201
        cand = r_cand.json()
        app_id = cand["application_ids"][0]
        assert cand["applications"][0]["current_stage"]["id"] == stages[0]["id"]

        # Move with wrong from_stage_id -> 422
        r_bad_move = await client.post(
            f"{HARVEST}/v1/applications/{app_id}/move",
            auth=ADMIN_AUTH,
            json={"from_stage_id": stages[2]["id"], "to_stage_id": stages[3]["id"]},
        )
        assert r_bad_move.status_code == 422

        # Move to Recruiter Screen (stage 1)
        r_move = await client.post(
            f"{HARVEST}/v1/applications/{app_id}/move",
            auth=ADMIN_AUTH,
            json={"from_stage_id": stages[0]["id"], "to_stage_id": stages[1]["id"]},
        )
        assert r_move.status_code == 200
        assert r_move.json()["current_stage"]["name"] == "Recruiter Screen"

        # Advance to Technical / Case Interview (stage 2)
        r_adv = await client.post(f"{HARVEST}/v1/applications/{app_id}/advance", auth=ADMIN_AUTH)
        assert r_adv.status_code == 200
        assert r_adv.json()["current_stage"]["name"] == "Technical / Case Interview"

        # Reject -> Unreject
        r_rej = await client.post(
            f"{HARVEST}/v1/applications/{app_id}/reject",
            auth=ADMIN_AUTH,
            json={"rejection_reason_id": rej_reasons[0]["id"], "notes": "Paused temporarily"},
        )
        assert r_rej.status_code == 200
        assert r_rej.json()["status"] == "rejected"
        assert r_rej.json()["rejected_at"] is not None
        assert r_rej.json()["rejection_reason"]["id"] == rej_reasons[0]["id"]

        r_unrej = await client.post(f"{HARVEST}/v1/applications/{app_id}/unreject", auth=ADMIN_AUTH)
        assert r_unrej.status_code == 200
        assert r_unrej.json()["status"] == "active"
        assert r_unrej.json()["rejected_at"] is None

        # Create v1 offer, then v2 offer (auto-deprecates v1!)
        r_o1 = await client.post(
            f"{HARVEST}/v1/offers",
            auth=ADMIN_AUTH,
            json={"application_id": app_id, "starts_at": "2026-11-16", "custom_fields": {"salary": 85000}},
        )
        assert r_o1.status_code == 201 and r_o1.json()["version"] == 1
        r_o2 = await client.post(
            f"{HARVEST}/v1/offers",
            auth=ADMIN_AUTH,
            json={"application_id": app_id, "starts_at": "2026-11-23", "custom_fields": {"salary": 90000}},
        )
        assert r_o2.status_code == 201 and r_o2.json()["version"] == 2
        o1_after = (await client.get(f"{HARVEST}/v1/offers/{r_o1.json()['id']}", auth=ADMIN_AUTH)).json()
        assert o1_after["status"] == "deprecated"

        # Patch offer v2
        r_op = await client.patch(
            f"{HARVEST}/v1/offers/{r_o2.json()['id']}",
            auth=ADMIN_AUTH,
            json={"starts_at": "2026-12-01"},
        )
        assert r_op.status_code == 200 and r_op.json()["starts_at"] == "2026-12-01"

        # Hire application -> closes open opening & marks v2 offer accepted
        r_hire = await client.post(
            f"{HARVEST}/v1/applications/{app_id}/hire",
            auth=ADMIN_AUTH,
            json={"start_date": "2026-12-01"},
        )
        assert r_hire.status_code == 200
        assert r_hire.json()["status"] == "hired"
        o2_after = (await client.get(f"{HARVEST}/v1/offers/{r_o2.json()['id']}", auth=ADMIN_AUTH)).json()
        assert o2_after["status"] == "accepted"

        # Schedule, update, and delete an interview on another active application
        other_app = next(
            a for a in seed["store"]["applications"] if a["status"] == "active" and a["id"] != app_id
        )
        aisha = seed["users"]["p007"]
        r_iv = await client.post(
            f"{HARVEST}/v1/scheduled_interviews",
            auth=ADMIN_AUTH,
            json={
                "application_id": other_app["id"],
                "start": "2026-10-22T14:00:00Z",
                "end": "2026-10-22T15:00:00Z",
                "interviewers": [{"id": aisha["id"]}],
            },
        )
        assert r_iv.status_code == 201
        iv_id = r_iv.json()["id"]
        r_iv_patch = await client.patch(
            f"{HARVEST}/v1/scheduled_interviews/{iv_id}",
            auth=ADMIN_AUTH,
            json={"status": "complete", "location": "Boardroom 24A"},
        )
        assert r_iv_patch.status_code == 200 and r_iv_patch.json()["location"] == "Boardroom 24A"
        r_iv_del = await client.delete(f"{HARVEST}/v1/scheduled_interviews/{iv_id}", auth=ADMIN_AUTH)
        assert r_iv_del.status_code == 200
        assert (
            await client.get(f"{HARVEST}/v1/scheduled_interviews/{iv_id}", auth=ADMIN_AUTH)
        ).status_code == 404


# ---------------------------------------------------------------------------
# 5. RFC 5988 Link Pagination & Timestamp Filtering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rfc5988_link_pagination_and_timestamp_filters(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        # Walk all candidates with per_page=5 using RFC 5988 Link headers
        collected: list[int] = []
        url: str | None = f"{HARVEST}/v1/candidates?per_page=5&page=1"
        pages_seen = 0
        while url is not None:
            resp = await client.get(url, auth=ADMIN_AUTH)
            assert resp.status_code == 200
            batch = resp.json()
            collected.extend(c["id"] for c in batch)
            links = _parse_link_header(resp.headers.get("link", ""))
            pages_seen += 1
            if pages_seen == 1:
                assert "next" in links and "last" in links and "prev" not in links
                assert links["next"].startswith(f"{HARVEST}/v1/candidates?")
            elif pages_seen == 2:
                assert "prev" in links and "last" in links
            url = links.get("next")

        assert pages_seen == 4  # 16 candidates / 5 per_page = 4 pages
        assert len(collected) == 16
        assert len(set(collected)) == 16

        # Prefix mode Link headers stay on prefix base without doubling /greenhouse
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway), base_url="http://localhost:44080"
        ) as gw:
            r_pref = await gw.get(f"{PREFIX_BASE}/v1/candidates?per_page=5&page=1", auth=ADMIN_AUTH)
            assert r_pref.status_code == 200
            pref_links = _parse_link_header(r_pref.headers["link"])
            assert pref_links["next"].startswith(f"{PREFIX_BASE}/v1/candidates?")
            assert "/greenhouse/greenhouse/" not in pref_links["next"]
            assert (await gw.get(pref_links["next"], auth=ADMIN_AUTH)).status_code == 200

        # Timestamp filters + invalid timestamp 400
        r_after = await client.get(
            f"{HARVEST}/v1/candidates",
            auth=ADMIN_AUTH,
            params={"created_after": "2026-09-25T00:00:00Z", "created_before": "2026-10-16T23:59:59Z"},
        )
        assert r_after.status_code == 200
        assert 0 < len(r_after.json()) < 16

        r_bad_ts = await client.get(
            f"{HARVEST}/v1/candidates",
            auth=ADMIN_AUTH,
            params={"updated_after": "not-a-timestamp"},
        )
        assert r_bad_ts.status_code == 400


# ---------------------------------------------------------------------------
# 6. Signed Webhooks & Control-Plane Actions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_signed_webhooks_delivery_and_verification(make_client: Any) -> None:
    received: list[tuple[dict[str, str], bytes]] = []
    receiver = FastAPI()

    @receiver.post("/gh-hook")
    async def _receive(request: Request) -> dict[str, bool]:
        raw = await request.body()
        received.append((dict(request.headers), raw))
        return {"ok": True}

    async with make_client("greenhouse") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        secret = "gh_whsec_halcyon_test_99"
        r_wh = await client.post(
            f"{HARVEST}/v1/webhooks",
            auth=ADMIN_AUTH,
            json={
                "name": "All Pipeline Events",
                "endpoint": "http://receiver.local/gh-hook",
                "secret_key": secret,
                "events": [
                    "candidate_stage_change",
                    "application_updated",
                    "offer_created",
                    "candidate_hired",
                ],
            },
        )
        assert r_wh.status_code == 201
        wh_id = r_wh.json()["id"]
        assert "_secret_key" not in r_wh.json()

        seed = _seed_lookup(client.hub)
        elena = seed["candidates"]["elena.vance@candidates.example"]
        elena_app = next(a for a in seed["store"]["applications"] if a["candidate_id"] == elena["id"])

        # 1) Advance -> candidate_stage_change
        assert (
            await client.post(f"{HARVEST}/v1/applications/{elena_app['id']}/advance", auth=ADMIN_AUTH)
        ).status_code == 200
        # 2) Create offer -> offer_created
        assert (
            await client.post(
                f"{HARVEST}/v1/offers",
                auth=ADMIN_AUTH,
                json={"application_id": elena_app["id"], "starts_at": "2026-11-30"},
            )
        ).status_code == 201
        # 3) Hire -> candidate_hired
        assert (
            await client.post(f"{HARVEST}/v1/applications/{elena_app['id']}/hire", auth=ADMIN_AUTH)
        ).status_code == 200

        assert len(received) == 3
        actions_seen: list[str] = []
        for hdrs, raw_body in received:
            expected_sig = f"sha256 {hmac_sha256_hex(secret, raw_body)}"
            assert hdrs.get("signature") == expected_sig
            parsed = json.loads(raw_body)
            assert "action" in parsed and "payload" in parsed
            actions_seen.append(parsed["action"])
        assert actions_seen == ["candidate_stage_change", "offer_created", "candidate_hired"]

        # Delete webhook -> stops deliveries
        assert (await client.delete(f"{HARVEST}/v1/webhooks/{wh_id}", auth=ADMIN_AUTH)).status_code == 204
        received.clear()
        other_app = next(a for a in seed["store"]["applications"] if a["status"] == "active")
        assert (
            await client.post(f"{HARVEST}/v1/applications/{other_app['id']}/reject", auth=ADMIN_AUTH)
        ).status_code == 200
        assert received == []


@pytest.mark.asyncio
async def test_control_plane_actions(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        seed = _seed_lookup(client.hub)
        tax_job = seed["jobs"]["REQ-2026-002"]

        # 1. submit_application
        r_sub = await client.post(
            f"{HARVEST}/_emulator/actions/submit_application",
            json={
                "job_id": tax_job["id"],
                "first_name": "Claire",
                "last_name": "Bennett",
                "email": "claire.bennett@candidates.example",
                "phone": "+13125550195",
                "resume_text": "CPA with 7 years in corporate tax planning.",
            },
        )
        assert r_sub.status_code == 200, r_sub.text
        app_id = r_sub.json()["application"]["id"]

        # 2. submit_scorecard
        r_sc = await client.post(
            f"{HARVEST}/_emulator/actions/submit_scorecard",
            json={
                "application_id": app_id,
                "user": "p014",
                "overall_recommendation": "strong_yes",
                "attributes": [{"name": "Tax Provision", "type": "Skills", "rating": "strong_yes"}],
            },
        )
        assert r_sc.status_code == 200
        assert r_sc.json()["overall_recommendation"] == "strong_yes"
        cards = (await client.get(f"{HARVEST}/v1/applications/{app_id}/scorecards", auth=ADMIN_AUTH)).json()
        assert len(cards) == 1

        # 3. accept_offer on seeded unresolved offer (Priyanka v2)
        unresolved = next(
            o
            for o in seed["store"]["offers"]
            if o["status"] == "unresolved" and o["job_id"] == seed["jobs"]["REQ-2026-003"]["id"]
        )
        r_acc = await client.post(
            f"{HARVEST}/_emulator/actions/accept_offer",
            json={"offer_id": unresolved["id"]},
        )
        assert r_acc.status_code == 200
        assert r_acc.json()["offer"]["status"] == "accepted"
        assert r_acc.json()["application"]["status"] == "hired"

        # 4. reject_application
        r_rej = await client.post(
            f"{HARVEST}/_emulator/actions/reject_application",
            json={"application_id": app_id, "notes": "Position filled internally"},
        )
        assert r_rej.status_code == 200
        assert r_rej.json()["status"] == "rejected"


# ---------------------------------------------------------------------------
# 7. Native MCP Server over Streamable HTTP (incl. ACL enforcement)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_server_tools_resources_prompts_and_acls(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        info = await client.get(f"{HARVEST}/_emulator/mcp")
        assert info.status_code == 200
        meta = info.json()
        assert meta["serverName"] == "greenhouse-mcp"
        assert meta["matchesOfficial"] is False
        assert meta["officialStatus"] == "custom-full"
        assert meta["officialReference"] is None
        expected_tools = {
            "list_jobs",
            "get_job",
            "list_job_stages",
            "list_candidates",
            "get_candidate",
            "create_candidate",
            "add_candidate_note",
            "list_applications",
            "move_application_stage",
            "advance_application",
            "reject_application",
            "hire_application",
            "list_scheduled_interviews",
            "list_scorecards",
            "list_offers",
        }
        assert expected_tools.issubset(set(meta["tools"]))

        # Initialize & list tools
        init = await _mcp_call(client, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})
        assert init["result"]["serverInfo"]["name"] == "greenhouse-mcp"
        tlist = await _mcp_call(client, "tools/list", req_id=2)
        assert expected_tools.issubset({t["name"] for t in tlist["result"]["tools"]})

        # Read resource & prompt
        res = await _mcp_call(client, "resources/read", {"uri": "greenhouse://pipeline"}, req_id=3)
        pipe = json.loads(res["result"]["contents"][0]["text"])
        assert len(pipe["open_jobs"]) == 6  # 5 public + 1 confidential open

        prompt = await _mcp_call(
            client,
            "prompts/get",
            {"name": "candidate_pipeline_review", "arguments": {"job_id": "40002001"}},
            req_id=4,
        )
        assert "40002001" in prompt["result"]["messages"][0]["content"]["text"]

        # Exercise key tools as default admin
        async def call_tool(
            name: str, arguments: dict[str, Any], headers: dict[str, str] | None = None
        ) -> dict[str, Any]:
            r = await _mcp_call(client, "tools/call", {"name": name, "arguments": arguments}, headers=headers)
            return r["result"]

        jobs_res = await call_tool("list_jobs", {"status": "open"})
        assert not jobs_res.get("isError")
        open_jobs = json.loads(jobs_res["content"][0]["text"])
        audit_job = next(j for j in open_jobs if j["requisition_id"] == "REQ-2026-001")

        one_job = json.loads((await call_tool("get_job", {"job_id": audit_job["id"]}))["content"][0]["text"])
        assert one_job["id"] == audit_job["id"]

        stages = json.loads(
            (await call_tool("list_job_stages", {"job_id": audit_job["id"]}))["content"][0]["text"]
        )
        assert len(stages) == 5

        created = json.loads(
            (
                await call_tool(
                    "create_candidate",
                    {
                        "first_name": "Nora",
                        "last_name": "Lin",
                        "email": "nora.lin@candidates.example",
                        "job_id": audit_job["id"],
                    },
                )
            )["content"][0]["text"]
        )
        cid = created["id"]
        aid = created["application_ids"][0]

        fetched = json.loads((await call_tool("get_candidate", {"candidate_id": cid}))["content"][0]["text"])
        assert fetched["first_name"] == "Nora"

        note_res = await call_tool(
            "add_candidate_note", {"candidate_id": cid, "body": "Great resume via MCP"}
        )
        assert not note_res.get("isError")

        moved = json.loads(
            (
                await call_tool(
                    "move_application_stage",
                    {"application_id": aid, "from_stage_id": stages[0]["id"], "to_stage_id": stages[1]["id"]},
                )
            )["content"][0]["text"]
        )
        assert moved["current_stage"]["id"] == stages[1]["id"]

        advanced = json.loads(
            (await call_tool("advance_application", {"application_id": aid}))["content"][0]["text"]
        )
        assert advanced["current_stage"]["id"] == stages[2]["id"]

        hired = json.loads(
            (await call_tool("hire_application", {"application_id": aid}))["content"][0]["text"]
        )
        assert hired["status"] == "hired"

        assert len(json.loads((await call_tool("list_candidates", {}))["content"][0]["text"])) == 17
        assert len(json.loads((await call_tool("list_applications", {}))["content"][0]["text"])) == 22
        assert len(json.loads((await call_tool("list_scheduled_interviews", {}))["content"][0]["text"])) >= 10
        assert len(json.loads((await call_tool("list_scorecards", {}))["content"][0]["text"])) >= 10
        assert len(json.loads((await call_tool("list_offers", {}))["content"][0]["text"])) == 5

        # Reject another active application via MCP
        apps = json.loads((await call_tool("list_applications", {"status": "active"}))["content"][0]["text"])
        rej = json.loads(
            (await call_tool("reject_application", {"application_id": apps[0]["id"], "notes": "MCP reject"}))[
                "content"
            ][0]["text"]
        )
        assert rej["status"] == "rejected"

        # MCP ACL enforcement: Interviewer (p007) via X-Emulator-User
        iv_headers = {"X-Emulator-User": "p007"}
        iv_jobs = json.loads((await call_tool("list_jobs", {}, headers=iv_headers))["content"][0]["text"])
        assert len(iv_jobs) == 1
        assert iv_jobs[0]["requisition_id"] == "REQ-2026-001"
        assert all(not j["confidential"] for j in iv_jobs)

        # Interviewer calling list_offers -> HTTP 403 surfaced as MCP tool error
        iv_offers_err = await call_tool("list_offers", {}, headers=iv_headers)
        assert iv_offers_err.get("isError") is True
        assert "403" in iv_offers_err["content"][0]["text"]


# ---------------------------------------------------------------------------
# 8. Reset, Determinism & Workbench Introspection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reset_determinism_and_workbench_introspection(make_client: Any) -> None:
    async with make_client("greenhouse") as client:
        before_jobs = (await client.get(f"{HARVEST}/v1/jobs", auth=ADMIN_AUTH)).json()
        before_cands = (await client.get(f"{HARVEST}/v1/candidates", auth=ADMIN_AUTH)).json()

        # Mutate state
        r_new = await client.post(f"{HARVEST}/v1/jobs", auth=ADMIN_AUTH, json={"name": "Temporary Role"})
        assert r_new.status_code == 201
        assert len((await client.get(f"{HARVEST}/v1/jobs", auth=ADMIN_AUTH)).json()) == len(before_jobs) + 1

        # Reset restores exact seeded state and deterministic ID counters
        r_reset = await client.post(f"{HARVEST}/_emulator/reset")
        assert r_reset.status_code == 200
        after_jobs = (await client.get(f"{HARVEST}/v1/jobs", auth=ADMIN_AUTH)).json()
        after_cands = (await client.get(f"{HARVEST}/v1/candidates", auth=ADMIN_AUTH)).json()
        assert [j["id"] for j in after_jobs] == [j["id"] for j in before_jobs]
        assert [c["id"] for c in after_cands] == [c["id"] for c in before_cands]

        # Workbench introspection discovers Kanban boards, ER foreign keys, and PDF blobs
        analysis = analyze_store(client.hub.contexts["greenhouse"])
        by_name = {c["name"]: c for c in analysis["collections"]}
        assert "board" in by_name["applications"]["supported_views"]
        assert "board" in by_name["jobs"]["supported_views"]
        assert "board" in by_name["offers"]["supported_views"]
        assert "blob_sha256" in by_name["attachments"]["blob_fields"]
        rel_pairs = {(r["from_collection"], r["to_collection"]) for r in analysis["relations"]}
        assert ("applications", "candidates") in rel_pairs
        assert ("applications", "jobs") in rel_pairs
        assert ("offers", "applications") in rel_pairs
        assert ("scorecards", "applications") in rel_pairs


@pytest.mark.asyncio
async def test_world_interview_meetings_are_seeded(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    import emulators.core.hub as hub_module
    from emulators.world.generator import build_world
    from emulators.world.model import Meeting

    base_world = build_world("halcyon-gh-iv", datetime(2026, 10, 16, tzinfo=UTC))
    start = datetime(2026, 10, 20, 15, 0, tzinfo=UTC)
    meeting = Meeting(
        id="m9999",
        title="Panel Interview — Senior Audit Associate",
        description="World interview meeting",
        organizer_id="p032",
        attendee_ids=("p006", "p007"),
        optional_ids=(),
        start=start,
        end=start + timedelta(minutes=45),
        timezone="America/Toronto",
        platform="zoom",
        kind="interview",
        series_id=None,
        recurrence=None,
        client_id=None,
        engagement_id=None,
        location="Toronto Boardroom 24B",
        cancelled=False,
        happened=False,
        recorded=False,
        transcribed=False,
        participations=(),
        transcript=(),
        chat=(),
    )
    copied_world = replace(base_world, meetings=[*base_world.meetings, meeting], _index={})
    assert all(m.id != "m9999" for m in base_world.meetings)
    monkeypatch.setattr(hub_module, "load_world", lambda _plugin, _seed, _anchor: copied_world)
    hub = EmulatorHub(
        providers=["greenhouse"], seed="halcyon-gh-iv", anchor="2026-10-16", webhook_mode="sync"
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        interviews = (await client.get(f"{HARVEST}/v1/scheduled_interviews", auth=ADMIN_AUTH)).json()
        matched = [iv for iv in interviews if iv.get("external_event_id") == "m9999"]
        assert len(matched) == 1
        assert matched[0]["location"] == "Toronto Boardroom 24B"
        assert len(matched[0]["interviewers"]) == 2
