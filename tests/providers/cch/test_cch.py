"""Contract, ACL, workflow, UI safety, and MCP tests for the CCH Axcess Tax emulator."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

HOST_BASE = "https://cch.emulators.local"


def _expected_net(val: float | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"))


async def _mcp_call(
    client: httpx.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = await client.post(
        f"{HOST_BASE}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_metadata_routing_and_deterministic_seed(make_client: Any) -> None:
    async with make_client("cch") as client:
        info = (await client.get(f"{HOST_BASE}/_emulator/info")).json()
        assert info["name"] == "cch"
        assert info["default_port"] == 44171
        assert "cch.emulators.local" in info["hosts"]

        admin_tok = await mint(client, HOST_BASE, user="p001")
        hdr = bearer(admin_tok)

        # Host routing
        res_host = await client.get(f"{HOST_BASE}/api/v1/returns", headers=hdr)
        assert res_host.status_code == 200
        body = res_host.json()
        assert body["simulated"] is True
        assert body["filing_enabled"] is False
        assert body["count"] == 28  # 24 TY2025 + 4 TY2024

        # Gateway prefix routing
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway),
            base_url="http://localhost:44080",
        ) as gw:
            res_prefix = await gw.get("/cch/api/v1/returns", params={"tax_year": 2025}, headers=hdr)
            assert res_prefix.status_code == 200
            assert res_prefix.json()["count"] == 24

    # Deterministic across two independent hubs
    hub1 = EmulatorHub(providers=["cch"], anchor="2026-10-16")
    hub2 = EmulatorHub(providers=["cch"], anchor="2026-10-16")
    r1 = hub1.contexts["cch"].store["returns"]
    r2 = hub2.contexts["cch"].store["returns"]
    assert r1.ids() == r2.ids()
    assert r1.get("RET-2025-C001")["summary"] == r2.get("RET-2025-C001")["summary"]
    assert r1.get("RET-2025-C003")["diagnostic_counts"]["severe"] >= 1


@pytest.mark.asyncio
async def test_auth_errors_and_inactive_user_rejected(make_client: Any) -> None:
    async with make_client("cch") as client:
        for hdr in ({}, bearer("invalid-token-value")):
            resp = await client.get(f"{HOST_BASE}/api/v1/returns", headers=hdr)
            assert resp.status_code == 401
            assert resp.headers["www-authenticate"].startswith("Bearer")
            assert resp.json()["error"]["code"] == "Unauthorized"

        # Unknown and departed employees cannot mint tokens
        bad_user = await client.post(
            f"{HOST_BASE}/_emulator/tokens",
            json={"user": "nobody@halcyonadvisory.example"},
        )
        assert bad_user.status_code == 400
        assert bad_user.json()["error"]["code"] == "InvalidUser"

        inactive = await client.post(f"{HOST_BASE}/_emulator/tokens", json={"user": "p046"})
        assert inactive.status_code == 400
        assert inactive.json()["error"]["code"] == "InvalidUser"


@pytest.mark.asyncio
async def test_fail_closed_acl_and_segregation_of_duties(make_client: Any) -> None:
    async with make_client("cch") as client:
        # Non-tax Audit associate (p007) sees no returns and gets 403 on direct access
        p007_hdr = bearer(await mint(client, HOST_BASE, user="p007"))
        list_007 = (await client.get(f"{HOST_BASE}/api/v1/returns", headers=p007_hdr)).json()
        assert list_007["count"] == 0
        r_007 = await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C001", headers=p007_hdr)
        assert r_007.status_code == 403
        assert (await client.get(f"{HOST_BASE}/api/v1/clients/c001", headers=p007_hdr)).status_code == 403
        assert (
            await client.post(
                f"{HOST_BASE}/api/v1/returns",
                headers=p007_hdr,
                json={"client_id": "c001", "tax_year": 2026},
            )
        ).status_code == 403

        # Preparer p014 can access assigned RET-2025-C001, NOT unassigned RET-2025-C002
        p014_hdr = bearer(await mint(client, HOST_BASE, user="p014"))
        r_014_ok = await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C001", headers=p014_hdr)
        assert r_014_ok.status_code == 200
        r_014_no = await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002", headers=p014_hdr)
        assert r_014_no.status_code == 403
        # Preparer cannot review or mark ready
        assert (
            await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C001/mark-ready", headers=p014_hdr)
        ).status_code == 403
        assert (
            await client.post(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C001/review",
                headers=p014_hdr,
                json={"decision": "approve"},
            )
        ).status_code == 403

        # Tax partner p012 can view all and mark RET-2025-C001 ready (distinct from preparer p014)
        p012_hdr = bearer(await mint(client, HOST_BASE, user="p012"))
        r_012 = await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002", headers=p012_hdr)
        assert r_012.status_code == 200
        ready = await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C001/mark-ready", headers=p012_hdr)
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "Ready for Filing"
        assert ready.json()["actual_filing_performed"] is False


@pytest.mark.asyncio
async def test_worksheet_edit_validation_concurrency_and_math(make_client: Any) -> None:
    async with make_client("cch") as client:
        hdr = bearer(await mint(client, HOST_BASE, user="p001"))

        before = (await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002", headers=hdr)).json()
        orig_ver = before["version"]
        orig_gross = Decimal(str(before["worksheets"]["income.gross_receipts"]["gross_receipts"]))
        orig_total_inc = Decimal(str(before["summary"]["total_income"]))

        # Persist +$100,000 gross receipts update -> income & federal tax (21% 1120 proxy) rise accurately
        delta = Decimal("100000.00")
        upd = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/income.gross_receipts",
            headers=hdr,
            json={"version": orig_ver, "values": {"gross_receipts": float(orig_gross + delta)}},
        )
        assert upd.status_code == 200, upd.text
        after = upd.json()
        assert after["version"] == orig_ver + 1
        assert _expected_net(after["summary"]["total_income"]) == orig_total_inc + delta
        expected_fed = (Decimal(str(after["summary"]["taxable_income"])) * Decimal("0.21")).quantize(
            Decimal("0.01")
        )
        assert _expected_net(after["summary"]["federal_tax_before_credits"]) == expected_fed

        # Optimistic concurrency conflict with stale version -> 409
        stale = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/income.gross_receipts",
            headers=hdr,
            json={"version": orig_ver, "values": {"gross_receipts": 1.0}},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "Conflict"

        # Invalid field name -> 422
        bad_field = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/income.gross_receipts",
            headers=hdr,
            json={"values": {"nonexistent_line": 123}},
        )
        assert bad_field.status_code == 422
        assert bad_field.json()["error"]["code"] == "ValidationError"

        # Unknown worksheet -> 404
        bad_ws = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/unknown.sheet",
            headers=hdr,
            json={"values": {"foo": 1}},
        )
        assert bad_ws.status_code == 404

        # Negative deduction triggers severe DIAG-110
        neg_ded = await client.patch(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/deductions.operating",
            headers=hdr,
            json={"values": {"rents": -500.0}},
        )
        assert neg_ded.status_code == 200
        codes = {d["code"] for d in neg_ded.json()["diagnostics"] if d["severity"] == "severe"}
        assert "DIAG-110" in codes

        # Audit trail captures updates
        audit = (await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002/audit", headers=hdr)).json()
        assert any(e["action"] == "worksheet_updated" for e in audit["items"])


@pytest.mark.asyncio
async def test_diagnostics_block_mark_ready_and_clear_on_fix_then_lock_reopen(make_client: Any) -> None:
    async with make_client("cch") as client:
        hdr = bearer(await mint(client, HOST_BASE, user="p001"))

        # RET-2025-C003 starts with missing synthetic EIN -> DIAG-101 blocks Mark Ready
        diags = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/diagnostics", headers=hdr)
        ).json()
        assert diags["ready_eligible"] is False
        assert any(d["code"] == "DIAG-101" for d in diags["diagnostics"])

        blocked = await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/mark-ready", headers=hdr)
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "SevereDiagnosticsBlocking"

        # Fix EIN -> severe diagnostic clears
        fix = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/worksheets/general.basic_info",
            headers=hdr,
            json={"values": {"ein": "00-0001003"}},
        )
        assert fix.status_code == 200
        assert fix.json()["diagnostic_counts"]["severe"] == 0

        # Submit review -> approve -> mark ready -> locked against edits
        sub = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/submit-review",
            headers=hdr,
            json={"notes": "EIN updated and verified."},
        )
        assert sub.status_code == 200
        assert sub.json()["status"] == "In Review"

        rev = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/review",
            headers=hdr,
            json={"decision": "approve", "notes": "Cleared for simulated ready status."},
        )
        assert rev.status_code == 200

        ready = await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/mark-ready", headers=hdr)
        assert ready.status_code == 200
        assert ready.json()["status"] == "Ready for Filing"

        # Locked return rejects worksheet edits with 409 ReturnLocked
        locked = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/worksheets/income.gross_receipts",
            headers=hdr,
            json={"values": {"other_income": 100.0}},
        )
        assert locked.status_code == 409
        assert locked.json()["error"]["code"] == "ReturnLocked"

        # Actual e-file is always refused with 422 SimulationOnly
        efile = await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/efile", headers=hdr)
        assert efile.status_code == 422
        assert efile.json()["error"]["code"] == "SimulationOnly"

        # Reopen unlocks editing
        reopen = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/reopen",
            headers=hdr,
            json={"reason": "Late client adjustment."},
        )
        assert reopen.status_code == 200
        assert reopen.json()["status"] == "In Progress"

        # Reset restores seeded severe diagnostic on RET-2025-C003
        reset = await client.post(f"{HOST_BASE}/_emulator/reset")
        assert reset.status_code == 200
        hdr2 = bearer(await mint(client, HOST_BASE, user="p001"))
        after_reset = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/diagnostics", headers=hdr2)
        ).json()
        assert after_reset["ready_eligible"] is False
        assert any(d["code"] == "DIAG-101" for d in after_reset["diagnostics"])


@pytest.mark.asyncio
async def test_desktop_ui_offline_relative_and_dom_safe(make_client: Any) -> None:
    async with make_client("cch") as client:
        resp = await client.get(f"{HOST_BASE}/ui")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        assert "default-src 'none'" in resp.headers["content-security-policy"]
        html = resp.text

        # Relative redirect on trailing slash keeps ./ fetches pointed at provider root
        slash = await client.get(f"{HOST_BASE}/ui/", follow_redirects=False)
        assert slash.status_code == 307
        assert slash.headers["location"] == "../ui"

        # No external URLs, no browser storage, no unsafe innerHTML sinks
        assert "http://" not in html
        assert "https://" not in html
        assert "localStorage" not in html
        assert "sessionStorage" not in html
        assert "document.cookie" not in html
        assert "innerHTML" not in html
        assert "outerHTML" not in html
        assert "document.write" not in html

        # Uses relative ./ fetches and same-origin token minting
        assert "./_emulator/tokens" in html
        assert "./_emulator/reset" in html
        assert re.search(r'fetch\("\./', html) is not None

        # Clearly marks simulated amounts and no actual filing
        assert "SIMULATED AMOUNTS" in html
        assert "NO ACTUAL FILING" in html
        assert "CCH Axcess Tax" in html


@pytest.mark.asyncio
async def test_mcp_server_tools_and_acl_forwarding(make_client: Any) -> None:
    async with make_client("cch") as client:
        init = await _mcp_call(client, "initialize")
        srv = init["result"]["serverInfo"]
        assert srv["provider"] == "cch"
        assert srv["officialStatus"] == "custom-full"
        assert srv["matchesOfficial"] is False

        tools = (await _mcp_call(client, "tools/list"))["result"]["tools"]
        names = {t["name"] for t in tools}
        assert {
            "cch_list_returns",
            "cch_get_return",
            "cch_get_diagnostics",
            "cch_update_worksheet",
            "cch_calculate_return",
            "cch_mark_ready",
        }.issubset(names)

        # Tool execution via Streamable HTTP (app-only service token when omitted)
        listed = await _mcp_call(
            client,
            "tools/call",
            {"name": "cch_list_returns", "arguments": {"tax_year": 2025}},
        )
        assert listed["result"]["isError"] is False
        assert "RET-2025-C001" in listed["result"]["content"][0]["text"]

        # Fix C003 via MCP and verify diagnostics clear
        upd = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "cch_update_worksheet",
                "arguments": {
                    "return_id": "RET-2025-C003",
                    "worksheet_id": "general.basic_info",
                    "values": {"ein": "00-0001003"},
                },
            },
        )
        assert upd["result"]["isError"] is False
        diag = await _mcp_call(
            client,
            "tools/call",
            {"name": "cch_get_diagnostics", "arguments": {"return_id": "RET-2025-C003"}},
        )
        assert '"ready_eligible": true' in diag["result"]["content"][0]["text"].lower()

        # Delegated unauthorized user token forwarded through MCP fails closed
        p007_tok = await mint(client, HOST_BASE, user="p007")
        denied = await _mcp_call(
            client,
            "tools/call",
            {"name": "cch_get_return", "arguments": {"return_id": "RET-2025-C001"}},
            headers=bearer(p007_tok),
        )
        assert denied["result"]["isError"] is True
        assert "403" in denied["result"]["content"][0]["text"]
