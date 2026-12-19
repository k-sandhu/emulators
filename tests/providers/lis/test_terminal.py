"""Tests for the LIS green-screen workstation HTML shell (5250 / 3270) and API workflow."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest

API = "https://api.lis.halcyonadvisory.example"
PREFIX = "http://localhost:44080/lis"
API_KEY_HEADER = {"X-API-Key": "lis_test_local"}
TERMINAL_HTML_PATH = Path(__file__).resolve().parents[3] / "src/emulators/providers/lis/terminal.html"


def _load_html() -> str:
    assert TERMINAL_HTML_PATH.is_file(), f"Missing terminal HTML at {TERMINAL_HTML_PATH}"
    return TERMINAL_HTML_PATH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Static HTML shell safety, offline, accessibility & dual-mode contract tests
# ---------------------------------------------------------------------------


def test_terminal_html_is_offline_safe_and_accessible() -> None:
    html = _load_html()
    lower = html.lower()

    assert lower.startswith("<!doctype html>")
    assert 'http-equiv="content-security-policy"' in lower
    assert "default-src 'none'" in html
    assert "connect-src 'self'" in html

    # Offline: no external URLs, scripts, fonts, or stylesheets.
    assert "http://" not in lower
    assert "https://" not in lower
    assert "@import" not in lower

    # Safe DOM: no raw HTML sinks, dynamic code execution, or persistent secret storage.
    forbidden_patterns = (
        r"\.innerHTML\b",
        r"\.outerHTML\b",
        r"\binsertAdjacentHTML\b",
        r"\bdocument\.write\b",
        r"\beval\s*\(",
        r"\bnew\s+Function\b",
        r"\blocalStorage\b",
        r"\bsessionStorage\b",
    )
    for pattern in forbidden_patterns:
        assert re.search(pattern, html) is None, f"Forbidden unsafe pattern found: {pattern}"

    # Accessibility essentials.
    assert "skip-link" in html
    assert 'role="status"' in html
    assert 'aria-live="polite"' in html
    assert "aria-pressed" in html
    assert "prefers-reduced-motion" in html
    assert ":focus-visible" in html
    assert 'el("caption"' in html


def test_terminal_html_supports_5250_and_3270_modes_and_relative_v1_api() -> None:
    html = _load_html()

    # Mode selection and switching.
    assert "mode-5250" in html
    assert "mode-3270" in html
    assert "URLSearchParams" in html
    assert 'params.get("mode")' in html
    assert "btn-mode-5250" in html
    assert "btn-mode-3270" in html
    assert "switchMode" in html

    # Visibly distinct 5250 vs 3270 labels, key layouts, and keyboard bindings.
    assert "Mode3270" in html
    assert "Mode5250" in html
    assert "PageUp" in html
    assert "PageDn" in html
    assert "Exit/Off" in html
    assert "SignOff" in html
    assert "PF1" in html
    assert "PF12" in html
    assert "PA1" in html
    assert "PA2" in html
    assert "Command ===" in html
    assert "Escape" in html
    assert "PageDown" in html
    assert "SIGNOFF" in html

    # Relative ./v1/... calls and X-API-Key header (no absolute /v1/ fetches).
    for expected_ref in (
        "./v1/orders",
        "./v1/specimens?accession_number=",
        "./v1/specimens/",
        "/receive",
        "/results",
        "/verify",
        "/custody",
        "./v1/patients/",
        "./v1/catalog/tests?limit=100",
        "X-API-Key",
        "lis_test_local",
    ):
        assert expected_ref in html, f"Missing expected API reference: {expected_ref}"

    assert re.search(r"""apiRequest\(\s*["']/v1/""", html) is None
    assert re.search(r"""fetch\(\s*["']/v1/""", html) is None


# ---------------------------------------------------------------------------
# Mounted GET /ui route tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_ui_mounts_terminal_html(make_hub: Any) -> None:
    expected_html = _load_html()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_hub("lis").gateway)) as client:
        for url in (
            f"{API}/ui",
            f"{API}/ui?mode=5250",
            f"{API}/ui?mode=3270",
            f"{PREFIX}/ui?mode=3270",
        ):
            resp = await client.get(url)
            assert resp.status_code == 200, f"Expected 200 for {url}, got {resp.status_code}"
            assert "text/html" in resp.headers["content-type"].lower()
            assert "Halcyon LIS Green Screen Terminal" in resp.text
            assert "mode-5250" in resp.text
            assert "mode-3270" in resp.text
            assert resp.text == expected_html


# ---------------------------------------------------------------------------
# Relative ./v1/... API workflow tests exercised by the workstation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_terminal_api_workflow_signon_paging_lookup_receive_results_verify(make_client: Any) -> None:
    async with make_client("lis") as client:
        # 1. Sign on validation (missing and invalid X-API-Key -> vendor 401).
        unauth = await client.get(f"{API}/v1/orders?limit=8")
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

        bad_key = await client.get(f"{API}/v1/orders?limit=8", headers={"X-API-Key": "bad_key"})
        assert bad_key.status_code == 401
        assert bad_key.json()["error"]["code"] == "INVALID_API_KEY"

        # 2. Cursor-paged worklist (limit=8 across 30 seeded orders -> 4 pages: 8, 8, 8, 6).
        seen_ids: list[str] = []
        cursor: str | None = None
        page_sizes: list[int] = []
        while True:
            params = {"limit": "8"}
            if cursor:
                params["cursor"] = cursor
            page_resp = await client.get(f"{API}/v1/orders", headers=API_KEY_HEADER, params=params)
            assert page_resp.status_code == 200
            page = page_resp.json()
            assert page["total"] == 30
            page_sizes.append(len(page["data"]))
            seen_ids.extend(row["id"] for row in page["data"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"]
            cursor = page["next_cursor"]
        assert page_sizes == [8, 8, 8, 6]
        assert len(set(seen_ids)) == 30

        # Invalid cursor validation error.
        bad_cursor = await client.get(
            f"{API}/v1/orders",
            headers=API_KEY_HEADER,
            params={"limit": "8", "cursor": "not-valid"},
        )
        assert bad_cursor.status_code == 400
        assert bad_cursor.json()["error"]["code"] == "INVALID_CURSOR"

        # 3. Lookup accession ACC-2026-000025 (ordered CBC for p022).
        missing = await client.get(
            f"{API}/v1/specimens",
            headers=API_KEY_HEADER,
            params={"accession_number": "ACC-2099-999999"},
        )
        assert missing.status_code == 200
        assert missing.json()["data"] == []

        lookup = await client.get(
            f"{API}/v1/specimens",
            headers=API_KEY_HEADER,
            params={"accession_number": "ACC-2026-000025"},
        )
        assert lookup.status_code == 200
        found = lookup.json()["data"]
        assert len(found) == 1
        spec_id = found[0]["id"]
        order_id = found[0]["order_id"]

        # Load order detail, patient, specimen, custody log, and empty results.
        ord_resp = await client.get(f"{API}/v1/orders/{order_id}", headers=API_KEY_HEADER)
        assert ord_resp.status_code == 200
        order = ord_resp.json()
        assert order["status"] == "ordered"
        assert order["patient_mrn"] == "p022"
        assert order["panels"] == ["CBC"]

        pat_resp = await client.get(f"{API}/v1/patients/{order['patient_mrn']}", headers=API_KEY_HEADER)
        assert pat_resp.status_code == 200
        assert pat_resp.json()["mrn"] == "p022"

        cust_resp = await client.get(f"{API}/v1/specimens/{spec_id}/custody", headers=API_KEY_HEADER)
        assert cust_resp.status_code == 200
        assert [ev["action"] for ev in cust_resp.json()["custody_log"]] == ["created"]

        res_empty = await client.get(f"{API}/v1/orders/{order_id}/results", headers=API_KEY_HEADER)
        assert res_empty.status_code == 200
        assert res_empty.json()["results"] == []

        # Catalog tests helper list used by result entry datalist.
        cat = await client.get(f"{API}/v1/catalog/tests?limit=100", headers=API_KEY_HEADER)
        assert cat.status_code == 200
        assert any(t["code"] == "6690-2" for t in cat.json()["data"])

        # 4. Validation error when verifying an order with no results.
        early_vfy = await client.post(
            f"{API}/v1/orders/{order_id}/verify",
            headers=API_KEY_HEADER,
            json={"verified_by": "LABTECH"},
        )
        assert early_vfy.status_code == 409
        assert early_vfy.json()["error"]["code"] == "NO_RESULTS"

        # 5. Receive specimen (invalid condition -> 400, valid -> 200 and order moves to in_lab).
        bad_rcv = await client.post(
            f"{API}/v1/specimens/{spec_id}/receive",
            headers=API_KEY_HEADER,
            json={"condition": "broken"},
        )
        assert bad_rcv.status_code == 400
        assert bad_rcv.json()["error"]["code"] == "INVALID_CONDITION"

        rcv = await client.post(
            f"{API}/v1/specimens/{spec_id}/receive",
            headers=API_KEY_HEADER,
            json={
                "condition": "acceptable",
                "volume_ml": 4.0,
                "storage_location": {"rack": "R-05", "box": "B-02", "slot": "C3"},
                "notes": "Received via green-screen terminal",
            },
        )
        assert rcv.status_code == 200
        assert rcv.json()["status"] == "received"
        assert rcv.json()["storage_location"] == {"rack": "R-05", "box": "B-02", "slot": "C3"}

        ord_after_rcv = (await client.get(f"{API}/v1/orders/{order_id}", headers=API_KEY_HEADER)).json()
        assert ord_after_rcv["status"] == "in_lab"
        cust_after = (
            await client.get(f"{API}/v1/specimens/{spec_id}/custody", headers=API_KEY_HEADER)
        ).json()
        assert [ev["action"] for ev in cust_after["custody_log"]] == ["created", "received"]

        # 6. Post result (non-numeric error -> 400, valid WBC -> 201 preliminary).
        bad_res = await client.post(
            f"{API}/v1/orders/{order_id}/results",
            headers=API_KEY_HEADER,
            json={"results": [{"test_code": "6690-2", "value": "not-a-number"}]},
        )
        assert bad_res.status_code == 400
        assert bad_res.json()["error"]["code"] == "INVALID_NUMERIC_VALUE"

        posted = await client.post(
            f"{API}/v1/orders/{order_id}/results",
            headers=API_KEY_HEADER,
            json={"results": [{"test_code": "6690-2", "value": 7.2, "notes": "Terminal entry"}]},
        )
        assert posted.status_code == 201
        posted_data = posted.json()
        assert posted_data["status"] == "preliminary"
        assert posted_data["results"][0]["abnormal_flag"] == "N"
        assert posted_data["critical_alerts"] == []

        # 7. Verify & release final results.
        verified = await client.post(
            f"{API}/v1/orders/{order_id}/verify",
            headers=API_KEY_HEADER,
            json={"verified_by": "LABTECH", "comments": "Verified via terminal"},
        )
        assert verified.status_code == 200
        vdata = verified.json()
        assert vdata["order"]["status"] == "final"
        assert vdata["order"]["verified_by"] == "LABTECH"
        assert vdata["results"][0]["status"] == "final"

        # 8. Reset restores seeded state cleanly.
        reset = await client.post(f"{API}/_emulator/reset")
        assert reset.status_code == 200
        restored = (await client.get(f"{API}/v1/orders/{order_id}", headers=API_KEY_HEADER)).json()
        assert restored["status"] == "ordered"
