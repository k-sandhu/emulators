"""Regression tests for Drake Tax backend review fixes (money, locks, concurrency, IDs, ACLs)."""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

import pytest

from emulators.core.errors import EmulatorError
from emulators.testing.helpers import bearer, mint

API = "https://drake.emulators.local"
ADMIN_HEADERS = bearer("drake_halcyon_local")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_value",
    ["1e30", "9" * 29, "1000000000000.00", "NaN", "Infinity", "-Infinity", "sNaN", True],
)
async def test_oversized_and_invalid_money_returns_422(make_client: Any, bad_value: Any) -> None:
    async with make_client("drake") as client:
        r12 = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/12",
            headers=ADMIN_HEADERS,
            json={"taxable_interest": bad_value},
        )
        assert r12.status_code == 422, r12.text
        assert r12.json()["error"]["code"] == "validation_error"

        r20 = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/20",
            headers=ADMIN_HEADERS,
            json={"ira_deduction": bad_value},
        )
        assert r20.status_code == 422, r20.text
        assert r20.json()["error"]["code"] == "validation_error"

        rw2 = await client.post(
            f"{API}/api/v1/returns/DRK-2025-001/w2",
            headers=ADMIN_HEADERS,
            json={"employer_ein": "00-1234567", "employer_name": "Big Co", "box1_wages": bad_value},
        )
        assert rw2.status_code == 422, rw2.text
        assert rw2.json()["error"]["code"] == "validation_error"


@pytest.mark.asyncio
async def test_max_money_calculates_cleanly_and_negative_zero_normalizes(make_client: Any) -> None:
    async with make_client("drake") as client:
        r_neg_zero = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/12",
            headers=ADMIN_HEADERS,
            json={"taxable_interest": "-0.00"},
        )
        assert r_neg_zero.status_code == 200
        assert r_neg_zero.json()["screens"]["12"]["taxable_interest"] == "0.00"

        r_max = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/12",
            headers=ADMIN_HEADERS,
            json={"taxable_interest": "999999999999.99"},
        )
        assert r_max.status_code == 200
        r_calc = await client.post(f"{API}/api/v1/returns/DRK-2025-001/calculate", headers=ADMIN_HEADERS)
        assert r_calc.status_code == 200
        assert Decimal(r_calc.json()["calculation"]["lines"]["line_2b_taxable_interest"]) == Decimal(
            "999999999999.99"
        )


@pytest.mark.asyncio
async def test_locked_return_blocks_calculate_and_delete_without_mutation(make_client: Any) -> None:
    async with make_client("drake") as client:
        before = (await client.get(f"{API}/api/v1/returns/DRK-2025-002", headers=ADMIN_HEADERS)).json()
        assert before["status"] == "review_ready"

        r_calc = await client.post(f"{API}/api/v1/returns/DRK-2025-002/calculate", headers=ADMIN_HEADERS)
        assert r_calc.status_code == 409
        assert r_calc.json()["error"]["code"] == "return_locked"

        r_del = await client.delete(f"{API}/api/v1/returns/DRK-2025-002", headers=ADMIN_HEADERS)
        assert r_del.status_code == 409
        assert r_del.json()["error"]["code"] == "return_locked"

        after = (await client.get(f"{API}/api/v1/returns/DRK-2025-002", headers=ADMIN_HEADERS)).json()
        assert after["version"] == before["version"]
        assert after["updated_at"] == before["updated_at"]
        assert after["calculated_at"] == before["calculated_at"]
        assert after["audit_log"] == before["audit_log"]

        # Control-plane calculate_return action also respects lock
        provider = client.hub.providers["drake"]
        ctx = client.hub.contexts["drake"]
        with pytest.raises(EmulatorError) as exc_info:
            provider.actions["calculate_return"](ctx, {"return_id": "DRK-2025-002"})
        assert exc_info.value.status == 409
        assert exc_info.value.body["error"]["code"] == "return_locked"

        # Unlocked calculated and in_progress returns can still calculate
        assert (
            await client.post(f"{API}/api/v1/returns/DRK-2025-001/calculate", headers=ADMIN_HEADERS)
        ).status_code == 200
        r_prog = await client.post(f"{API}/api/v1/returns/DRK-2025-005/calculate", headers=ADMIN_HEADERS)
        assert r_prog.status_code == 200
        assert r_prog.json()["status"] == "calculated"


@pytest.mark.asyncio
async def test_repeat_state_transitions_rejected_and_legitimate_transitions_allowed(
    make_client: Any,
) -> None:
    async with make_client("drake") as client:
        # Repeat review-ready on DRK-2025-002 -> 409 without overwriting sign-off metadata
        before_ready = (await client.get(f"{API}/api/v1/returns/DRK-2025-002", headers=ADMIN_HEADERS)).json()
        orig_review = copy.deepcopy(before_ready["review"])

        r_dup_ready = await client.post(
            f"{API}/api/v1/returns/DRK-2025-002/review-ready",
            headers=ADMIN_HEADERS,
            json={"notes": "Should not overwrite"},
        )
        assert r_dup_ready.status_code == 409
        assert r_dup_ready.json()["error"]["code"] == "already_review_ready"

        after_ready = (await client.get(f"{API}/api/v1/returns/DRK-2025-002", headers=ADMIN_HEADERS)).json()
        assert after_ready["review"] == orig_review
        assert after_ready["version"] == before_ready["version"]
        assert after_ready["audit_log"] == before_ready["audit_log"]

        # Control-plane mark_review_ready action also rejects repeat review_ready
        provider = client.hub.providers["drake"]
        ctx = client.hub.contexts["drake"]
        with pytest.raises(EmulatorError) as exc_info:
            provider.actions["mark_review_ready"](ctx, {"return_id": "DRK-2025-002"})
        assert exc_info.value.status == 409
        assert exc_info.value.body["error"]["code"] == "already_review_ready"

        # Repeat reopen on in_progress DRK-2025-003 -> 409 without mutating version/audit
        before_prog = (await client.get(f"{API}/api/v1/returns/DRK-2025-003", headers=ADMIN_HEADERS)).json()
        assert before_prog["status"] == "in_progress"
        r_dup_reopen = await client.post(f"{API}/api/v1/returns/DRK-2025-003/reopen", headers=ADMIN_HEADERS)
        assert r_dup_reopen.status_code == 409
        assert r_dup_reopen.json()["error"]["code"] == "already_in_progress"
        after_prog = (await client.get(f"{API}/api/v1/returns/DRK-2025-003", headers=ADMIN_HEADERS)).json()
        assert after_prog["version"] == before_prog["version"]
        assert after_prog["audit_log"] == before_prog["audit_log"]

        # Legitimate reopen on calculated return (DRK-2025-001) -> in_progress
        r_reopen_calc = await client.post(f"{API}/api/v1/returns/DRK-2025-001/reopen", headers=ADMIN_HEADERS)
        assert r_reopen_calc.status_code == 200
        assert r_reopen_calc.json()["status"] == "in_progress"

        # Legitimate reopen on review_ready return (DRK-2025-002) -> in_progress
        r_reopen_ready = await client.post(f"{API}/api/v1/returns/DRK-2025-002/reopen", headers=ADMIN_HEADERS)
        assert r_reopen_ready.status_code == 200
        assert r_reopen_ready.json()["status"] == "in_progress"
        assert r_reopen_ready.json()["review"]["ready"] is False


@pytest.mark.asyncio
async def test_optimistic_concurrency_enforced_across_mutating_routes(make_client: Any) -> None:
    async with make_client("drake") as client:
        rid = "DRK-2025-001"
        w2_id = "w2-001-1"
        stale_hdr = {**ADMIN_HEADERS, "If-Match": '"999"'}

        for method, path, body in (
            ("DELETE", f"/api/v1/returns/{rid}/w2/{w2_id}", None),
            ("DELETE", f"/api/v1/returns/{rid}/w2/{w2_id}", {"expected_version": 999}),
            ("DELETE", f"/api/v1/returns/{rid}", None),
            ("DELETE", f"/api/v1/returns/{rid}", {"expected_version": 999}),
            ("POST", f"/api/v1/returns/{rid}/calculate", None),
            ("POST", f"/api/v1/returns/{rid}/calculate", {"expected_version": 999}),
            ("POST", f"/api/v1/returns/{rid}/review-ready", None),
            ("POST", f"/api/v1/returns/{rid}/review-ready", {"expected_version": 999}),
            ("POST", f"/api/v1/returns/{rid}/reopen", None),
            ("POST", f"/api/v1/returns/{rid}/reopen", {"expected_version": 999}),
        ):
            headers = ADMIN_HEADERS if body is not None else stale_hdr
            r = await client.request(method, f"{API}{path}", headers=headers, json=body)
            assert r.status_code == 409, f"Expected 409 for {method} {path} body={body}"
            assert r.json()["error"]["code"] == "version_conflict"

        # Stale If-Match takes precedence even if body has matching expected_version
        r_both = await client.post(
            f"{API}/api/v1/returns/{rid}/calculate",
            headers=stale_hdr,
            json={"expected_version": 1},
        )
        assert r_both.status_code == 409
        assert r_both.json()["error"]["code"] == "version_conflict"

        # Stale If-Match on locked return also returns 409 version_conflict
        r_locked_stale = await client.post(
            f"{API}/api/v1/returns/DRK-2025-002/calculate",
            headers=stale_hdr,
        )
        assert r_locked_stale.status_code == 409
        assert r_locked_stale.json()["error"]["code"] == "version_conflict"

        # Unauthorized preparer gets 403 before version check (no version oracle leak)
        p014_hdr = {**bearer(await mint(client, API, user="p014")), "If-Match": '"999"'}
        r_acl = await client.post(f"{API}/api/v1/returns/DRK-2025-004/calculate", headers=p014_hdr)
        assert r_acl.status_code == 403
        assert r_acl.json()["error"]["code"] == "forbidden"

        # Non-object optional JSON body -> 422
        r_bad_json = await client.post(
            f"{API}/api/v1/returns/{rid}/calculate",
            headers=ADMIN_HEADERS,
            json=["not", "an", "object"],
        )
        assert r_bad_json.status_code == 422
        assert r_bad_json.json()["error"]["code"] == "validation_error"

        # Weak ETag matching current version succeeds and bumps version
        r_ok = await client.post(
            f"{API}/api/v1/returns/{rid}/calculate",
            headers={**ADMIN_HEADERS, "If-Match": 'W/"1"'},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["version"] == 2


@pytest.mark.asyncio
async def test_duplicate_w2_and_dependent_ids_rejected(make_client: Any) -> None:
    async with make_client("drake") as client:
        # POST /w2 with existing ID -> 409 duplicate_id
        r_dup_add = await client.post(
            f"{API}/api/v1/returns/DRK-2025-001/w2",
            headers=ADMIN_HEADERS,
            json={"id": "w2-001-1", "employer_ein": "00-1234567", "employer_name": "Dup Co"},
        )
        assert r_dup_add.status_code == 409
        assert r_dup_add.json()["error"]["code"] == "duplicate_id"

        # POST /w2 with bool ID -> 422 validation_error
        r_bad_id = await client.post(
            f"{API}/api/v1/returns/DRK-2025-001/w2",
            headers=ADMIN_HEADERS,
            json={"id": True, "employer_ein": "00-1234567", "employer_name": "Bad ID Co"},
        )
        assert r_bad_id.status_code == 422
        assert r_bad_id.json()["error"]["code"] == "validation_error"

        # PUT /screens/W2 with duplicate IDs -> 409 duplicate_id
        r_dup_w2_screen = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/W2",
            headers=ADMIN_HEADERS,
            json=[
                {"id": "w2-dup", "employer_ein": "00-1234567", "employer_name": "One Co"},
                {"id": "w2-dup", "employer_ein": "00-7654321", "employer_name": "Two Co"},
            ],
        )
        assert r_dup_w2_screen.status_code == 409
        assert r_dup_w2_screen.json()["error"]["code"] == "duplicate_id"

        # PUT /screens/W2 with blank IDs generates distinct IDs
        r_auto_w2 = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/W2",
            headers=ADMIN_HEADERS,
            json=[
                {"id": "", "employer_ein": "00-1234567", "employer_name": "Auto One"},
                {"id": "   ", "employer_ein": "00-7654321", "employer_name": "Auto Two"},
            ],
        )
        assert r_auto_w2.status_code == 200
        w2_ids = [item["id"] for item in r_auto_w2.json()["screens"]["W2"]]
        assert len(w2_ids) == 2
        assert len(set(w2_ids)) == 2
        assert all(i.strip() for i in w2_ids)

        # PUT /w2/{w2_id} trying to rename id to another existing W-2 keeps original id
        r_rename = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/w2/{w2_ids[0]}",
            headers=ADMIN_HEADERS,
            json={"id": w2_ids[1], "employer_name": "Auto One Updated"},
        )
        assert r_rename.status_code == 200
        assert r_rename.json()["w2"]["id"] == w2_ids[0]
        assert len({item["id"] for item in r_rename.json()["return"]["screens"]["W2"]}) == 2

        # PUT /screens/2 with duplicate IDs -> 409 duplicate_id
        r_dup_dep = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/2",
            headers=ADMIN_HEADERS,
            json=[
                {
                    "id": "dep-dup",
                    "first_name": "Alice",
                    "last_name": "Smith",
                    "ssn": "900-11-1111",
                    "relationship": "Child",
                },
                {
                    "id": "dep-dup",
                    "first_name": "Bob",
                    "last_name": "Smith",
                    "ssn": "900-22-2222",
                    "relationship": "Child",
                },
            ],
        )
        assert r_dup_dep.status_code == 409
        assert r_dup_dep.json()["error"]["code"] == "duplicate_id"

        # PUT /screens/2 with blank IDs generates distinct IDs
        r_auto_dep = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/2",
            headers=ADMIN_HEADERS,
            json=[
                {
                    "id": "",
                    "first_name": "Alice",
                    "last_name": "Smith",
                    "ssn": "900-11-1111",
                    "relationship": "Child",
                },
                {
                    "id": "",
                    "first_name": "Bob",
                    "last_name": "Smith",
                    "ssn": "900-22-2222",
                    "relationship": "Child",
                },
            ],
        )
        assert r_auto_dep.status_code == 200
        dep_ids = [item["id"] for item in r_auto_dep.json()["screens"]["2"]]
        assert len(dep_ids) == 2
        assert len(set(dep_ids)) == 2


@pytest.mark.asyncio
async def test_return_ids_are_monotonic_never_reused_and_reset_cleanly(make_client: Any) -> None:
    async with make_client("drake") as client:
        # Delete highest seeded 2025 return (DRK-2025-010)
        assert (
            await client.delete(f"{API}/api/v1/returns/DRK-2025-010", headers=ADMIN_HEADERS)
        ).status_code == 204

        r1 = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={"tax_year": 2025, "first_name": "First", "last_name": "Taxpayer"},
        )
        assert r1.status_code == 201
        assert r1.json()["id"] == "DRK-2025-011"

        assert (
            await client.delete(f"{API}/api/v1/returns/DRK-2025-011", headers=ADMIN_HEADERS)
        ).status_code == 204
        r2 = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={"tax_year": 2025, "first_name": "Second", "last_name": "Taxpayer"},
        )
        assert r2.status_code == 201
        assert r2.json()["id"] == "DRK-2025-012"

        # Independent sequence per tax year
        r2026_1 = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={"tax_year": 2026, "first_name": "Next", "last_name": "Year"},
        )
        assert r2026_1.status_code == 201
        assert r2026_1.json()["id"] == "DRK-2026-001"
        assert (
            await client.delete(f"{API}/api/v1/returns/DRK-2026-001", headers=ADMIN_HEADERS)
        ).status_code == 204
        r2026_2 = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={"tax_year": 2026, "first_name": "Next", "last_name": "YearTwo"},
        )
        assert r2026_2.status_code == 201
        assert r2026_2.json()["id"] == "DRK-2026-002"

        # Reset restores seeded snapshot and sequence deterministically
        assert (await client.post(f"{API}/_emulator/reset")).status_code == 200
        assert (
            await client.get(f"{API}/api/v1/returns/DRK-2025-010", headers=ADMIN_HEADERS)
        ).status_code == 200
        r_after_reset = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={"tax_year": 2025, "first_name": "Post", "last_name": "Reset"},
        )
        assert r_after_reset.status_code == 201
        assert r_after_reset.json()["id"] == "DRK-2025-011"
