"""End-to-end HTTP, desktop UI, ACL, workflow, and MCP tests for the Drake Tax emulator."""

from __future__ import annotations

import json
import re
import time
from decimal import Decimal
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import get_mcp_spec
from emulators.testing.helpers import bearer, mint

API = "https://drake.emulators.local"
ADMIN_HEADERS = bearer("drake_halcyon_local")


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
# 1. Routing Modes (Host, Gateway Prefix, Dedicated App) & Self-Contained UI
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ui_shell_routing_modes_offline_and_safe(make_client: Any) -> None:
    async with make_client("drake") as client:
        hub: EmulatorHub = client.hub
        provider = hub.providers["drake"]
        assert provider.default_port == 44170
        assert provider.hosts == ("drake.emulators.local",)

        # Host mode: https://drake.emulators.local/ui
        r_host = await client.get(f"{API}/ui")
        assert r_host.status_code == 200
        assert "text/html" in r_host.headers["content-type"]
        html_body = r_host.text

        # Trailing slash redirects relative ../ui (works in all modes)
        r_slash = await client.get(f"{API}/ui/", follow_redirects=False)
        assert r_slash.status_code == 307
        assert r_slash.headers["location"] == "../ui"

        # Offline & DOM safety assertions
        assert "http://" not in html_body
        assert "https://" not in html_body
        assert "innerHTML" not in html_body
        assert "localStorage" not in html_body
        assert "sessionStorage" not in html_body
        assert "document.cookie" not in html_body
        assert "./_emulator/tokens" in html_body
        assert "./api/v1/" in html_body
        assert "NO ACTUAL IRS E-FILING OR TAX ADVICE" in html_body

        # Bootstrap contains only defaultUser (first active employee p001) & taxYear, no secrets/returns
        match = re.search(
            r'<script id="drake-bootstrap" type="application/json">(.*?)</script>',
            html_body,
            re.DOTALL,
        )
        assert match is not None
        bootstrap = json.loads(match.group(1))
        assert bootstrap["defaultUser"] == "p001"
        assert bootstrap["taxYear"] == 2025
        assert "drake_halcyon_local" not in html_body
        assert "DRK-2025-001" not in html_body
        seeded_ssn = hub.contexts["drake"].store["returns"].get("DRK-2025-001")["screens"]["1"]["ssn"]
        assert seeded_ssn not in html_body

        # Gateway prefix mode: http://localhost:44080/drake/ui + relative ./_emulator/tokens & ./api/v1/returns
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=hub.gateway),
            base_url="http://localhost:44080",
        ) as gw:
            r_gw_ui = await gw.get("/drake/ui")
            assert r_gw_ui.status_code == 200
            tok_resp = await gw.post("/drake/_emulator/tokens", json={"user": "p001"})
            assert tok_resp.status_code == 200
            tok = tok_resp.json()["access_token"]
            r_gw_ret = await gw.get("/drake/api/v1/returns", headers=bearer(tok))
            assert r_gw_ret.status_code == 200
            assert r_gw_ret.json()["count"] == 10
            assert r_gw_ret.json()["returns"][0]["self_url"].startswith(
                "http://localhost:44080/drake/api/v1/returns/"
            )

        # Dedicated provider port mode (direct ASGI app mounted at root)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=hub.apps["drake"]),
            base_url="http://localhost:44170",
        ) as direct:
            r_dir_ui = await direct.get("/ui")
            assert r_dir_ui.status_code == 200
            tok_resp = await direct.post("/_emulator/tokens", json={"user": "p001"})
            assert tok_resp.status_code == 200
            tok = tok_resp.json()["access_token"]
            r_dir_ret = await direct.get("/api/v1/returns", headers=bearer(tok))
            assert r_dir_ret.status_code == 200
            assert r_dir_ret.json()["count"] == 10
            assert r_dir_ret.json()["returns"][0]["self_url"].startswith(
                "http://localhost:44170/api/v1/returns/"
            )


# ---------------------------------------------------------------------------
# 2. Authentication, Token Minting, Env Override & Fail-Closed Delegated ACL
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_and_env_override(make_client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async with make_client("drake") as client:
        # Missing & invalid credentials -> 401 with WWW-Authenticate + Drake envelope
        for hdrs in ({}, bearer("invalid-drake-token")):
            r = await client.get(f"{API}/api/v1/returns", headers=hdrs)
            assert r.status_code == 401
            assert r.headers["www-authenticate"] == "Bearer"
            assert r.json()["error"]["code"] == "unauthorized"

        # Unknown user on /_emulator/tokens -> 400
        r_bad_user = await client.post(f"{API}/_emulator/tokens", json={"user": "ghost@nowhere.example"})
        assert r_bad_user.status_code == 400
        assert r_bad_user.json()["error"]["code"] == "unknown_user"

        # Mint by id, email, or username
        for ident in ("p001", "eleanor.whitfield@halcyonadvisory.example", "eleanor.whitfield"):
            tok_r = await client.post(f"{API}/_emulator/tokens", json={"user": ident})
            assert tok_r.status_code == 200
            data = tok_r.json()
            assert data["user_id"] == "p001"
            assert data["role"] == "tax_admin"
            sess = await client.get(f"{API}/api/v1/session", headers=bearer(data["access_token"]))
            assert sess.status_code == 200
            assert sess.json()["actor"]["user_id"] == "p001"

    # EMULATORS_DRAKE_TOKEN override
    monkeypatch.setenv("EMULATORS_DRAKE_TOKEN", "drake_custom_override")
    hub = EmulatorHub(providers=["drake"], anchor="2026-10-16")
    async with httpx.AsyncClient(transport=hub.async_transport()) as custom_cli:
        assert (await custom_cli.get(f"{API}/api/v1/session", headers=ADMIN_HEADERS)).status_code == 401
        ok = await custom_cli.get(f"{API}/api/v1/session", headers=bearer("drake_custom_override"))
        assert ok.status_code == 200
        assert ok.json()["actor"]["role"] == "tax_admin"


@pytest.mark.asyncio
async def test_fail_closed_delegated_acl(make_client: Any) -> None:
    async with make_client("drake") as client:
        # Practice admins (p001 CEO/first employee, p012 Tax Partner, p013 Tax Manager, p035 IT Admin)
        for admin_id in ("p001", "p012", "p013", "p035"):
            tok = await mint(client, API, user=admin_id)
            r = await client.get(f"{API}/api/v1/returns", headers=bearer(tok))
            assert r.status_code == 200
            assert r.json()["count"] == 10

        # Tax associate p014 sees ONLY assigned returns (DRK-2025-001..003)
        p014_hdr = bearer(await mint(client, API, user="p014"))
        r_p014 = await client.get(f"{API}/api/v1/returns", headers=p014_hdr)
        assert r_p014.status_code == 200
        p014_ids = [item["id"] for item in r_p014.json()["returns"]]
        assert p014_ids == ["DRK-2025-001", "DRK-2025-002", "DRK-2025-003"]

        # p014 can open own return, but gets 403 on p015's return (DRK-2025-004)
        assert (await client.get(f"{API}/api/v1/returns/DRK-2025-001", headers=p014_hdr)).status_code == 200
        for method, path, body in (
            ("GET", "/api/v1/returns/DRK-2025-004", None),
            ("GET", "/api/v1/returns/DRK-2025-004/screens/1", None),
            ("PUT", "/api/v1/returns/DRK-2025-004/screens/1", {"city": "Boston"}),
            ("POST", "/api/v1/returns/DRK-2025-004/calculate", None),
            ("POST", "/api/v1/returns/DRK-2025-004/review-ready", {}),
            ("DELETE", "/api/v1/returns/DRK-2025-004", None),
        ):
            r_deny = await client.request(method, f"{API}{path}", headers=p014_hdr, json=body)
            assert r_deny.status_code == 403, f"Expected 403 for p014 on {method} {path}"
            assert r_deny.json()["error"]["code"] == "forbidden"

        # Non-tax employees (p007 Audit, p018 Advisory) fail closed on all return endpoints
        for non_tax in ("p007", "p018"):
            hdr = bearer(await mint(client, API, user=non_tax))
            sess = await client.get(f"{API}/api/v1/session", headers=hdr)
            assert sess.status_code == 200
            assert sess.json()["actor"]["role"] == "unauthorized"
            assert sess.json()["actor"]["can_access_practice"] is False

            assert (await client.get(f"{API}/api/v1/returns", headers=hdr)).status_code == 403
            assert (await client.get(f"{API}/api/v1/returns/DRK-2025-001", headers=hdr)).status_code == 403
            assert (
                await client.post(
                    f"{API}/api/v1/returns",
                    headers=hdr,
                    json={"first_name": "Test", "last_name": "Denied"},
                )
            ).status_code == 403

        # Departed/inactive employee (p046) fails closed with 403 account_disabled
        p046_hdr = bearer(await mint(client, API, user="p046"))
        r_dis = await client.get(f"{API}/api/v1/session", headers=p046_hdr)
        assert r_dis.status_code == 403
        assert r_dis.json()["error"]["code"] == "account_disabled"


# ---------------------------------------------------------------------------
# 3. Deterministic Seeding, Fictional PII Hygiene & Reset
# ---------------------------------------------------------------------------


def test_deterministic_seeding_and_reset() -> None:
    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["drake"], anchor="2026-10-16")
    assert (time.perf_counter() - t0) < 1.5

    hub2 = EmulatorHub(providers=["drake"], anchor="2026-10-16")
    s1 = hub1.contexts["drake"].store
    s2 = hub2.contexts["drake"].store

    assert s1["returns"].ids() == s2["returns"].ids()
    assert len(s1["returns"]) == 10
    for rec in s1["returns"]:
        demo = rec["screens"]["1"]
        assert demo["ssn"].startswith("900-")
        assert demo["email"].endswith(".example")
        for w2 in rec["screens"]["W2"]:
            assert w2["employer_ein"].startswith("00-")

    # Mutate store & verify reset restores clean snapshot quickly
    s1["returns"].delete("DRK-2025-001")
    assert len(s1["returns"]) == 9
    t1 = time.perf_counter()
    hub1.reset("drake")
    assert (time.perf_counter() - t1) < 0.3
    assert len(s1["returns"]) == 10
    assert s1["returns"].get("DRK-2025-001") is not None


# ---------------------------------------------------------------------------
# 4. Individual 1040 Workflow: Screens, W-2, Calculation, Diagnostics, Review Ready & Reopen
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_1040_edit_save_calculate_diagnostics_review_reopen(make_client: Any) -> None:
    async with make_client("drake") as client:
        # Screen catalog & screen code alias lookup
        screens_r = await client.get(f"{API}/api/v1/screens", headers=ADMIN_HEADERS)
        assert screens_r.status_code == 200
        codes = [s["code"] for s in screens_r.json()["screens"]]
        assert codes == ["1", "2", "W2", "12", "20", "90", "95", "99"]

        s1 = await client.get(f"{API}/api/v1/returns/DRK-2025-001/screens/DEMO", headers=ADMIN_HEADERS)
        assert s1.status_code == 200
        assert s1.json()["screen_code"] == "1"

        sw2 = await client.get(f"{API}/api/v1/returns/DRK-2025-001/screens/10", headers=ADMIN_HEADERS)
        assert sw2.status_code == 200
        assert sw2.json()["screen_code"] == "W2"

        # Read-only screen rejects PUT; unknown screen returns 404
        r_ro = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/90", headers=ADMIN_HEADERS, json={}
        )
        assert r_ro.status_code == 400
        assert r_ro.json()["error"]["code"] == "screen_read_only"
        assert (
            await client.get(f"{API}/api/v1/returns/DRK-2025-001/screens/ZZZ", headers=ADMIN_HEADERS)
        ).status_code == 404

        # DRK-2025-003 has seeded blocking diagnostic EF-0103 (missing DOB)
        diag_before = (
            await client.get(f"{API}/api/v1/returns/DRK-2025-003/diagnostics", headers=ADMIN_HEADERS)
        ).json()
        assert diag_before["blocking_errors"] == 1
        assert diag_before["can_mark_review_ready"] is False
        assert any(d["code"] == "EF-0103" for d in diag_before["diagnostics"])

        # Attempting to mark review ready fails with 422 blocking_diagnostics
        r_blk = await client.post(f"{API}/api/v1/returns/DRK-2025-003/review-ready", headers=ADMIN_HEADERS)
        assert r_blk.status_code == 422
        assert r_blk.json()["error"]["code"] == "blocking_diagnostics"

        # Edit Screen 1 to supply DOB -> marks return dirty (stale calculation)
        r_fix = await client.put(
            f"{API}/api/v1/returns/DRK-2025-003/screens/1",
            headers=ADMIN_HEADERS,
            json={"date_of_birth": "1985-03-14"},
        )
        assert r_fix.status_code == 200
        assert r_fix.json()["dirty"] is True
        assert r_fix.json()["diagnostics_summary"]["blocking_errors"] == 0

        # Cannot mark review ready while dirty (422 calculation_stale)
        r_stale = await client.post(f"{API}/api/v1/returns/DRK-2025-003/review-ready", headers=ADMIN_HEADERS)
        assert r_stale.status_code == 422
        assert r_stale.json()["error"]["code"] == "calculation_stale"

        # Calculate clears dirty & transitions status to calculated
        r_calc = await client.post(f"{API}/api/v1/returns/DRK-2025-003/calculate", headers=ADMIN_HEADERS)
        assert r_calc.status_code == 200
        calc_ret = r_calc.json()
        assert calc_ret["dirty"] is False
        assert calc_ret["status"] == "calculated"
        assert calc_ret["diagnostics_summary"]["can_mark_review_ready"] is True

        # Mark Review Ready succeeds and locks return
        r_ready = await client.post(
            f"{API}/api/v1/returns/DRK-2025-003/review-ready",
            headers=ADMIN_HEADERS,
            json={"notes": "All EF diagnostics cleared and verified."},
        )
        assert r_ready.status_code == 200
        ready_ret = r_ready.json()
        assert ready_ret["status"] == "review_ready"
        assert ready_ret["review"]["ready"] is True
        assert ready_ret["review"]["notes"] == "All EF diagnostics cleared and verified."

        # Editing a review_ready return fails with 409 return_locked
        r_lock = await client.put(
            f"{API}/api/v1/returns/DRK-2025-003/screens/1",
            headers=ADMIN_HEADERS,
            json={"occupation": "Chief Strategist"},
        )
        assert r_lock.status_code == 409
        assert r_lock.json()["error"]["code"] == "return_locked"

        # Reopen unlocks the return for edits again
        r_reopen = await client.post(
            f"{API}/api/v1/returns/DRK-2025-003/reopen",
            headers=ADMIN_HEADERS,
            json={"reason": "Add second W-2 received late."},
        )
        assert r_reopen.status_code == 200
        assert r_reopen.json()["status"] == "in_progress"
        assert r_reopen.json()["review"]["ready"] is False

        r_edit_ok = await client.put(
            f"{API}/api/v1/returns/DRK-2025-003/screens/1",
            headers=ADMIN_HEADERS,
            json={"occupation": "Chief Strategist"},
        )
        assert r_edit_ok.status_code == 200
        assert r_edit_ok.json()["screens"]["1"]["occupation"] == "Chief Strategist"


@pytest.mark.asyncio
async def test_create_return_w2_crud_validation_and_math(make_client: Any) -> None:
    async with make_client("drake") as client:
        # Create a clean new Single 1040 return
        create_r = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={
                "first_name": "Clara",
                "last_name": "Vance",
                "ssn": "900-44-1234",
                "date_of_birth": "1989-07-04",
                "filing_status": "1",
                "street": "400 Wacker Drive",
                "city": "Chicago",
                "state": "IL",
                "zip_code": "60606",
            },
        )
        assert create_r.status_code == 201
        ret = create_r.json()
        rid = ret["id"]
        assert ret["screens"]["1"]["filing_status"] == "single"

        # Add a W-2 ($65,000 wages, $8,000 federal withheld)
        add_w2 = await client.post(
            f"{API}/api/v1/returns/{rid}/w2",
            headers=ADMIN_HEADERS,
            json={
                "employer_ein": "00-1234567",
                "employer_name": "Midwest Analytics Inc.",
                "box1_wages": "65000.00",
                "box2_federal_withheld": "8000.00",
                "box3_ss_wages": "65000.00",
                "box4_ss_tax": "4030.00",
                "box5_medicare_wages": "65000.00",
                "box6_medicare_tax": "942.50",
                "box15_state": "IL",
                "box16_state_wages": "65000.00",
                "box17_state_tax": "3217.50",
            },
        )
        assert add_w2.status_code == 201
        w2_id = add_w2.json()["w2"]["id"]

        # Update W-2 via PUT /w2/{w2_id} to $75,000 wages, $10,000 withheld
        upd_w2 = await client.put(
            f"{API}/api/v1/returns/{rid}/w2/{w2_id}",
            headers=ADMIN_HEADERS,
            json={"box1_wages": "75000.00", "box2_federal_withheld": "10000.00"},
        )
        assert upd_w2.status_code == 200

        # Add Screen 12 interest ($1,000) and Screen 20 IRA adjustment ($1,000) -> AGI = $75,000
        assert (
            await client.put(
                f"{API}/api/v1/returns/{rid}/screens/12",
                headers=ADMIN_HEADERS,
                json={"taxable_interest": "1000.00"},
            )
        ).status_code == 200
        assert (
            await client.put(
                f"{API}/api/v1/returns/{rid}/screens/20",
                headers=ADMIN_HEADERS,
                json={"ira_deduction": "1000.00", "state_local_taxes": "12000.00"},
            )
        ).status_code == 200

        # Calculate and verify exact progressive bracket math
        # AGI = 75000 + 1000 - 1000 = 75000
        # Standard deduction (single) = 15000 (itemized = min(12000, 10000) = 10000 -> standard chosen)
        # Taxable income = 75000 - 15000 = 60000
        # Bracket tax:
        #   11925 * 0.10 = 1192.50
        #   (48475 - 11925) * 0.12 = 36550 * 0.12 = 4386.00
        #   (60000 - 48475) * 0.22 = 11525 * 0.22 = 2535.50
        #   Total tax = 8114.00
        # Withholding = 10000.00 -> Refund = 1886.00
        calc_r = await client.post(f"{API}/api/v1/returns/{rid}/calculate", headers=ADMIN_HEADERS)
        assert calc_r.status_code == 200
        lines = calc_r.json()["calculation"]["lines"]
        assert Decimal(lines["line_1a_wages"]) == Decimal("75000.00")
        assert Decimal(lines["line_11_agi"]) == Decimal("75000.00")
        assert Decimal(lines["line_12_deduction"]) == Decimal("15000.00")
        assert Decimal(lines["line_15_taxable_income"]) == Decimal("60000.00")
        assert Decimal(lines["line_16_tax"]) == Decimal("8114.00")
        assert Decimal(lines["line_24_total_tax"]) == Decimal("8114.00")
        assert Decimal(lines["line_34_refund"]) == Decimal("1886.00")
        assert Decimal(lines["line_37_amount_owed"]) == Decimal("0.00")
        assert any(d["code"] == "WRN-2001" for d in calc_r.json()["diagnostics"])

        # Validation errors -> 422; version conflict -> 409
        assert (
            await client.put(
                f"{API}/api/v1/returns/{rid}/screens/1",
                headers=ADMIN_HEADERS,
                json={"filing_status": "invalid_status"},
            )
        ).status_code == 422
        assert (
            await client.put(
                f"{API}/api/v1/returns/{rid}/screens/1",
                headers=ADMIN_HEADERS,
                json={"state": "ILLINOIS"},
            )
        ).status_code == 422
        assert (
            await client.post(
                f"{API}/api/v1/returns/{rid}/w2",
                headers=ADMIN_HEADERS,
                json={"employer_ein": "00-1234567", "employer_name": "Neg Co", "box1_wages": "-50.00"},
            )
        ).status_code == 422
        assert (
            await client.put(
                f"{API}/api/v1/returns/{rid}/screens/1",
                headers=ADMIN_HEADERS,
                json={"city": "Austin", "expected_version": 999},
            )
        ).status_code == 409

        # Delete W-2 & delete created return
        del_w2 = await client.delete(f"{API}/api/v1/returns/{rid}/w2/{w2_id}", headers=ADMIN_HEADERS)
        assert del_w2.status_code == 200
        assert len(del_w2.json()["return"]["screens"]["W2"]) == 0
        assert (await client.delete(f"{API}/api/v1/returns/{rid}", headers=ADMIN_HEADERS)).status_code == 204
        assert (await client.get(f"{API}/api/v1/returns/{rid}", headers=ADMIN_HEADERS)).status_code == 404


# ---------------------------------------------------------------------------
# 5. Native MCP Server & Control-Plane Reset Integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_server_tools_resources_prompts_and_acl(make_client: Any) -> None:
    spec = get_mcp_spec("drake")
    assert spec is not None
    assert spec.matches_official is False
    assert spec.official_status == "custom-full"
    assert spec.official_reference is None

    async with make_client("drake") as client:
        # Initialize & list tools
        init = await _mcp_call(client, "initialize", {"protocolVersion": "2025-03-26"})
        assert init["result"]["serverInfo"]["name"] == "drake-mcp"

        tools_r = await _mcp_call(client, "tools/list", req_id=2)
        tool_names = {t["name"] for t in tools_r["result"]["tools"]}
        assert {
            "list_returns",
            "get_return",
            "create_return",
            "update_demographics",
            "add_w2",
            "calculate_return",
            "get_diagnostics",
            "mark_review_ready",
            "reopen_return",
        }.issubset(tool_names)

        # Call tools via HTTP -> verify end-to-end flow + journal recording
        listed = await _mcp_call(client, "tools/call", {"name": "list_returns", "arguments": {}}, req_id=3)
        assert listed["result"]["isError"] is False
        listed_data = json.loads(listed["result"]["content"][0]["text"])
        assert listed_data["count"] == 10

        # Fix DRK-2025-003 via MCP tools: update_demographics -> calculate_return -> mark_review_ready
        upd = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "update_demographics",
                "arguments": {"return_id": "DRK-2025-003", "date_of_birth": "1985-03-14"},
            },
            req_id=4,
        )
        assert upd["result"]["isError"] is False

        calc_call = await _mcp_call(
            client,
            "tools/call",
            {"name": "calculate_return", "arguments": {"return_id": "DRK-2025-003"}},
            req_id=5,
        )
        assert calc_call["result"]["isError"] is False
        calc_json = json.loads(calc_call["result"]["content"][0]["text"])
        assert calc_json["dirty"] is False

        ready_call = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "mark_review_ready",
                "arguments": {"return_id": "DRK-2025-003", "notes": "Cleared via MCP"},
            },
            req_id=6,
        )
        assert ready_call["result"]["isError"] is False
        assert json.loads(ready_call["result"]["content"][0]["text"])["status"] == "review_ready"

        # Resource & prompt
        res = await _mcp_call(client, "resources/read", {"uri": "drake://returns"}, req_id=7)
        assert json.loads(res["result"]["contents"][0]["text"])["count"] == 10

        prompt = await _mcp_call(
            client,
            "prompts/get",
            {"name": "prepare_1040_review", "arguments": {"return_id": "DRK-2025-001"}},
            req_id=8,
        )
        assert "DRK-2025-001" in prompt["result"]["messages"][0]["content"]["text"]

        # Delegated ACL via MCP X-Emulator-User
        p014_list = await _mcp_call(
            client,
            "tools/call",
            {"name": "list_returns", "arguments": {}},
            req_id=9,
            headers={"X-Emulator-User": "p014"},
        )
        assert p014_list["result"]["isError"] is False
        assert json.loads(p014_list["result"]["content"][0]["text"])["count"] == 3

        p014_deny = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_return", "arguments": {"return_id": "DRK-2025-004"}},
            req_id=10,
            headers={"X-Emulator-User": "p014"},
        )
        assert p014_deny["result"]["isError"] is True
        assert "403" in p014_deny["result"]["content"][0]["text"]

        p007_deny = await _mcp_call(
            client,
            "tools/call",
            {"name": "list_returns", "arguments": {}},
            req_id=11,
            headers={"X-Emulator-User": "p007"},
        )
        assert p007_deny["result"]["isError"] is True
        assert "403" in p007_deny["result"]["content"][0]["text"]

        # Verify MCP tool calls went through real provider HTTP (journaled)
        journal = (await client.get(f"{API}/_emulator/requests", params={"path": "/api/v1/returns"})).json()
        assert journal["count"] >= 5

        # Control-plane reset restores DRK-2025-003 back to in_progress with missing DOB
        assert (await client.post(f"{API}/_emulator/reset")).status_code == 200
        after_reset = (await client.get(f"{API}/api/v1/returns/DRK-2025-003", headers=ADMIN_HEADERS)).json()
        assert after_reset["status"] == "in_progress"
        assert after_reset["screens"]["1"]["date_of_birth"] == ""
