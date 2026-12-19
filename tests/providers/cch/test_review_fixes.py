"""Regression tests for CCH Axcess Tax peer-review backend security and integrity fixes."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest

from emulators.providers.cch.tax_engine import q2, to_decimal
from emulators.testing.helpers import bearer, mint

HOST_BASE = "https://cch.emulators.local"


@pytest.mark.asyncio
async def test_create_return_acl_fail_closed_for_preparer(make_client: Any) -> None:
    async with make_client("cch") as client:
        p014_hdr = bearer(await mint(client, HOST_BASE, user="p014"))
        p013_hdr = bearer(await mint(client, HOST_BASE, user="p013"))
        p007_hdr = bearer(await mint(client, HOST_BASE, user="p007"))
        p001_hdr = bearer(await mint(client, HOST_BASE, user="p001"))

        # Confirm p014 cannot view unassigned client c002
        assert (await client.get(f"{HOST_BASE}/api/v1/clients/c002", headers=p014_hdr)).status_code == 403

        # Preparer p014 must be denied creating a return for unassigned client c002
        denied = await client.post(
            f"{HOST_BASE}/api/v1/returns",
            headers=p014_hdr,
            json={"client_id": "c002", "tax_year": 2026},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "Forbidden"

        # Confirm no return was created for c002
        assert (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2026-C002", headers=p001_hdr)
        ).status_code == 404

        # Preparer p014 also gets 403 on unknown client IDs (no client roster enumeration)
        unknown_prep = await client.post(
            f"{HOST_BASE}/api/v1/returns",
            headers=p014_hdr,
            json={"client_id": "c999", "tax_year": 2026},
        )
        assert unknown_prep.status_code == 403
        assert unknown_prep.json()["error"]["code"] == "Forbidden"

        # Preparer p014 can still legitimately create a new tax-year return for assigned client c001
        allowed = await client.post(
            f"{HOST_BASE}/api/v1/returns",
            headers=p014_hdr,
            json={"client_id": "c001", "tax_year": 2026},
        )
        assert allowed.status_code == 201, allowed.text
        body = allowed.json()
        assert body["id"] == "RET-2026-C001"
        assert body["preparer_id"] == "p014"

        # Manager p013 can create a return for any existing client (c002)
        mgr_created = await client.post(
            f"{HOST_BASE}/api/v1/returns",
            headers=p013_hdr,
            json={"client_id": "c002", "tax_year": 2026},
        )
        assert mgr_created.status_code == 201, mgr_created.text
        assert mgr_created.json()["id"] == "RET-2026-C002"

        # Admin p001 receives 400 BadRequest for unknown client_id
        bad_client = await client.post(
            f"{HOST_BASE}/api/v1/returns",
            headers=p001_hdr,
            json={"client_id": "c999", "tax_year": 2026},
        )
        assert bad_client.status_code == 400
        assert bad_client.json()["error"]["code"] == "BadRequest"

        # Viewer p007 remains blocked with 403
        viewer_denied = await client.post(
            f"{HOST_BASE}/api/v1/returns",
            headers=p007_hdr,
            json={"client_id": "c001", "tax_year": 2027},
        )
        assert viewer_denied.status_code == 403


@pytest.mark.asyncio
async def test_oversized_and_invalid_money_values_return_422_not_500(make_client: Any) -> None:
    # Direct unit checks on to_decimal and q2
    for bad in ("1e30", "9" * 29, "1e26", "NaN", "Infinity", "-Infinity", True, False, None, "abc"):
        with pytest.raises(ValueError):
            to_decimal(bad, field="gross_receipts")

    assert to_decimal("-0.00") == Decimal("0.00")
    assert str(to_decimal("-0.00")) == "0.00"
    assert q2(Decimal("-0.00")) == 0.0

    async with make_client("cch") as client:
        hdr = bearer(await mint(client, HOST_BASE, user="p001"))
        before = (await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002", headers=hdr)).json()
        orig_version = before["version"]
        orig_gross = before["worksheets"]["income.gross_receipts"]["gross_receipts"]

        # Oversized / non-finite currency values must return 422 ValidationError, never 500
        for raw_val in ("1e30", "9" * 29, "1e26", "1e25", 1e25, "NaN", "Infinity", True):
            resp = await client.put(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/income.gross_receipts",
                headers=hdr,
                json={"values": {"gross_receipts": raw_val}},
            )
            assert resp.status_code == 422, f"Expected 422 for {raw_val!r}, got {resp.status_code}"
            assert resp.json()["error"]["code"] == "ValidationError"

        # Oversized percent value also returns 422 ValidationError
        pct_resp = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/state.nexus",
            headers=hdr,
            json={"values": {"apportionment_pct": "1e30"}},
        )
        assert pct_resp.status_code == 422
        assert pct_resp.json()["error"]["code"] == "ValidationError"

        # Rejected updates must leave return version and stored worksheet values untouched
        unchanged = (await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002", headers=hdr)).json()
        assert unchanged["version"] == orig_version
        assert unchanged["worksheets"]["income.gross_receipts"]["gross_receipts"] == orig_gross

        # Large valid amount still works and recomputes accurately
        valid_big = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/income.gross_receipts",
            headers=hdr,
            json={"values": {"gross_receipts": 500_000_000_000.0}},
        )
        assert valid_big.status_code == 200, valid_big.text
        assert valid_big.json()["version"] == orig_version + 1

        # Invalid calendar date triggers severe DIAG-103
        bad_date = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/general.basic_info",
            headers=hdr,
            json={"values": {"fiscal_year_end": "2025-02-30"}},
        )
        assert bad_date.status_code == 200
        severe_codes = {d["code"] for d in bad_date.json()["diagnostics"] if d["severity"] == "severe"}
        assert "DIAG-103" in severe_codes


@pytest.mark.asyncio
async def test_calculate_enforces_lock_acl_and_optimistic_concurrency(make_client: Any) -> None:
    async with make_client("cch") as client:
        p001_hdr = bearer(await mint(client, HOST_BASE, user="p001"))
        p014_hdr = bearer(await mint(client, HOST_BASE, user="p014"))
        p007_hdr = bearer(await mint(client, HOST_BASE, user="p007"))

        # Locked return RET-2025-C005 (Ready for Filing) must reject /calculate with 409 ReturnLocked
        audit_before = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C005/audit", headers=p001_hdr)
        ).json()
        locked_calc = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C005/calculate",
            headers=p001_hdr,
        )
        assert locked_calc.status_code == 409
        assert locked_calc.json()["error"]["code"] == "ReturnLocked"

        # Audit trail must not mutate on rejected calculation
        audit_after = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C005/audit", headers=p001_hdr)
        ).json()
        assert audit_after["count"] == audit_before["count"]

        # Reopening RET-2025-C005 allows /calculate again
        reopened = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C005/reopen",
            headers=p001_hdr,
            json={"reason": "Unlock to verify calculate"},
        )
        assert reopened.status_code == 200
        calc_unlocked = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C005/calculate",
            headers=p001_hdr,
        )
        assert calc_unlocked.status_code == 200

        # Editable return RET-2025-C002 enforces ACL and optimistic concurrency on /calculate
        assert (
            await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate", headers=p007_hdr)
        ).status_code == 403
        assert (
            await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate", headers=p014_hdr)
        ).status_code == 403

        c002 = (await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002", headers=p001_hdr)).json()
        ver = c002["version"]
        c002_audit_before = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002/audit", headers=p001_hdr)
        ).json()["count"]

        # Stale body version -> 409 Conflict
        stale_body = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate",
            headers=p001_hdr,
            json={"version": ver + 99},
        )
        assert stale_body.status_code == 409
        assert stale_body.json()["error"]["code"] == "Conflict"

        # Stale and malformed If-Match headers -> 409 Conflict
        stale_hdr = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate",
            headers={**p001_hdr, "If-Match": f'"{ver + 99}"'},
        )
        assert stale_hdr.status_code == 409
        assert stale_hdr.json()["error"]["code"] == "Conflict"

        bad_etag = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate",
            headers={**p001_hdr, "If-Match": '"not-an-int"'},
        )
        assert bad_etag.status_code == 409
        assert bad_etag.json()["error"]["code"] == "Conflict"

        c002_audit_mid = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002/audit", headers=p001_hdr)
        ).json()["count"]
        assert c002_audit_mid == c002_audit_before

        # Matching body version, matching If-Match, and empty body all succeed
        ok_body = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate",
            headers=p001_hdr,
            json={"version": ver},
        )
        assert ok_body.status_code == 200

        ok_etag = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate",
            headers={**p001_hdr, "If-Match": f'"{ver}"'},
        )
        assert ok_etag.status_code == 200

        ok_empty = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/calculate",
            headers=p001_hdr,
        )
        assert ok_empty.status_code == 200


@pytest.mark.asyncio
async def test_notes_locking_acl_and_version_checks(make_client: Any) -> None:
    async with make_client("cch") as client:
        p001_hdr = bearer(await mint(client, HOST_BASE, user="p001"))
        p014_hdr = bearer(await mint(client, HOST_BASE, user="p014"))
        p007_hdr = bearer(await mint(client, HOST_BASE, user="p007"))

        # Unauthorized viewer and unassigned preparer are rejected
        assert (
            await client.post(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C002/notes",
                headers=p007_hdr,
                json={"text": "Unauthorized note"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C002/notes",
                headers=p014_hdr,
                json={"text": "Unassigned preparer note"},
            )
        ).status_code == 403

        # Stale version / If-Match returns 409 Conflict without creating a note
        stale = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/notes",
            headers={**p001_hdr, "If-Match": '"999"'},
            json={"text": "Should not save"},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "Conflict"

        # Concurrent note creation under store lock yields distinct sequential IDs
        responses = await asyncio.gather(
            *(
                client.post(
                    f"{HOST_BASE}/api/v1/returns/RET-2025-C002/notes",
                    headers=p001_hdr,
                    json={"text": f"Concurrent note {i}", "worksheet_id": "income.gross_receipts"},
                )
                for i in range(5)
            )
        )
        assert all(r.status_code == 201 for r in responses)
        note_ids = [r.json()["id"] for r in responses]
        assert len(set(note_ids)) == 5

        listed = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C002/notes", headers=p001_hdr)
        ).json()
        assert listed["count"] >= 5


@pytest.mark.asyncio
async def test_review_approve_blocks_severe_diagnostics_and_preserves_workflow_and_sod(
    make_client: Any,
) -> None:
    async with make_client("cch") as client:
        p012_hdr = bearer(await mint(client, HOST_BASE, user="p012"))
        p013_hdr = bearer(await mint(client, HOST_BASE, user="p013"))
        p014_hdr = bearer(await mint(client, HOST_BASE, user="p014"))
        p007_hdr = bearer(await mint(client, HOST_BASE, user="p007"))

        # Fail-closed ACL precedence: unauthorized callers get 403 even on malformed inputs
        bad_ws_unauth = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C002/worksheets/unknown.sheet",
            headers=p007_hdr,
            json={"values": {"bogus": 1}},
        )
        assert bad_ws_unauth.status_code == 403
        bad_dec_prep = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C001/review",
            headers=p014_hdr,
            json={"decision": "bogus"},
        )
        assert bad_dec_prep.status_code == 403

        # RET-2025-C003 has severe DIAG-101 (missing EIN): approve must fail with 422 without mutating
        c003_before = (await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C003", headers=p012_hdr)).json()
        approve_blocked = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/review",
            headers=p012_hdr,
            json={"decision": "approve", "notes": "Attempting premature approval"},
        )
        assert approve_blocked.status_code == 422
        err = approve_blocked.json()["error"]
        assert err["code"] == "SevereDiagnosticsBlocking"
        assert any(d["code"] == "DIAG-101" for d in err["details"])

        c003_after_block = (
            await client.get(f"{HOST_BASE}/api/v1/returns/RET-2025-C003", headers=p012_hdr)
        ).json()
        assert c003_after_block["version"] == c003_before["version"]
        assert c003_after_block["reviewed_by"] is None

        # request_changes remains allowed when severe diagnostics exist
        req_changes = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/review",
            headers=p012_hdr,
            json={"decision": "request_changes", "notes": "Please populate synthetic EIN."},
        )
        assert req_changes.status_code == 200, req_changes.text
        assert req_changes.json()["status"] == "In Progress"

        # Fix EIN, verify If-Match concurrency across workflow routes, then complete full workflow
        fix = await client.put(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/worksheets/general.basic_info",
            headers=p012_hdr,
            json={"values": {"ein": "00-0001003"}},
        )
        assert fix.status_code == 200
        assert fix.json()["diagnostic_counts"]["severe"] == 0

        for path, body in (
            ("submit-review", {}),
            ("review", {"decision": "approve"}),
            ("mark-ready", {}),
        ):
            stale = await client.post(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C003/{path}",
                headers={**p012_hdr, "If-Match": '"999"'},
                json=body,
            )
            assert stale.status_code == 409
            assert stale.json()["error"]["code"] == "Conflict"

        assert (
            await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/submit-review", headers=p012_hdr)
        ).status_code == 200
        assert (
            await client.post(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C003/review",
                headers=p012_hdr,
                json={"decision": "approve"},
            )
        ).status_code == 200
        assert (
            await client.post(f"{HOST_BASE}/api/v1/returns/RET-2025-C003/mark-ready", headers=p012_hdr)
        ).status_code == 200

        stale_reopen = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C003/reopen",
            headers={**p012_hdr, "If-Match": '"999"'},
            json={"reason": "Stale reopen"},
        )
        assert stale_reopen.status_code == 409
        assert stale_reopen.json()["error"]["code"] == "Conflict"

        # Segregation of duties: reviewer who is preparer_id cannot approve or mark ready
        ret_c001 = client.hub.contexts["cch"].store["returns"].get("RET-2025-C001")
        assert ret_c001 is not None
        ret_c001["preparer_id"] = "p012"

        sod_approve = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C001/review",
            headers=p012_hdr,
            json={"decision": "approve"},
        )
        assert sod_approve.status_code == 422
        assert sod_approve.json()["error"]["code"] == "SegregationOfDutiesViolation"

        sod_ready = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C001/mark-ready",
            headers=p012_hdr,
        )
        assert sod_ready.status_code == 422
        assert sod_ready.json()["error"]["code"] == "SegregationOfDutiesViolation"

        # Independent reviewer p013 can still approve and mark RET-2025-C001 ready
        assert (
            await client.post(
                f"{HOST_BASE}/api/v1/returns/RET-2025-C001/review",
                headers=p013_hdr,
                json={"decision": "approve"},
            )
        ).status_code == 200
        ready_ok = await client.post(
            f"{HOST_BASE}/api/v1/returns/RET-2025-C001/mark-ready",
            headers=p013_hdr,
        )
        assert ready_ok.status_code == 200
        assert ready_ok.json()["status"] == "Ready for Filing"
