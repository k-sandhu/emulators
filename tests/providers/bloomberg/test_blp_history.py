"""Contract tests for the BLPAPI v3 HistoricalDataRequest HTTP adapter."""

from __future__ import annotations

import ast
import math
from pathlib import Path
from typing import Any

import httpx
import pytest

from emulators.providers.bloomberg.blp_history import MAX_HISTORY_DAYS, SUPPORTED_FIELDS, history
from emulators.testing.helpers import bearer, mint

HOST_BASE = "https://bloomberg.emulators.local"
PREFIX_BASE = "http://localhost:44080/bloomberg"
ALL_OHLCV_FIELDS = [
    "PX_OPEN",
    "PX_HIGH",
    "PX_LOW",
    "PX_LAST",
    "PX_CLOSE_1D",
    "CHG_NET_1D",
    "CHG_PCT_1D",
    "PX_VOLUME",
]
STATIC_FIELDS = ["NAME", "SECURITY_NAME", "TICKER", "CRNCY", "PX_BID", "PX_ASK", "CUR_MKT_CAP"]


def _assert_error_info(err: Any, *, category: str | None = None, subcategory: str | None = None) -> None:
    assert isinstance(err, dict)
    assert set(err.keys()) == {"source", "code", "category", "message", "subcategory"}
    assert err["source"] == "blp"
    assert isinstance(err["code"], int) and not isinstance(err["code"], bool)
    for key in ("category", "message", "subcategory"):
        assert isinstance(err[key], str) and err[key]
    if category is not None:
        assert err["category"] == category
    if subcategory is not None:
        assert err["subcategory"] == subcategory


def test_blp_history_has_no_blpapi_or_direct_store_imports() -> None:
    src_path = Path(__file__).resolve().parents[3] / "src" / "emulators" / "providers" / "bloomberg"
    target = src_path / "blp_history.py"
    tree = ast.parse(target.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "blpapi" not in alias.name
                assert "emulators.core" not in alias.name
                assert "questrade" not in alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert "blpapi" not in node.module
            assert "emulators.core" not in node.module
            assert "emulators.providers.bloomberg" not in node.module
            assert "questrade" not in node.module


async def test_history_daily_ohlcv_exact_schema_types_and_http_journal(make_client: Any) -> None:
    async with make_client("bloomberg") as raw_client:
        hdr = bearer(await mint(raw_client, HOST_BASE, user="p001"))
        raw_chart = (
            await raw_client.get(
                f"{HOST_BASE}/v1/securities/HAG/chart",
                params={"days": MAX_HISTORY_DAYS},
                headers=hdr,
            )
        ).json()
        expected_bars = [b for b in raw_chart["bars"] if "2026-10-05" <= b["date"] <= "2026-10-16"]

        raw_client.hub.contexts["bloomberg"].journal.clear()
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=hdr,
        ) as client:
            payloads = await history(
                client,
                {
                    "securities": ["HAG", "HAG001 US Equity"],
                    "fields": ALL_OHLCV_FIELDS,
                    "startDate": "20261005",
                    "endDate": "20261016",
                },
            )

        assert len(payloads) == 2
        journal_entries = raw_client.hub.contexts["bloomberg"].journal.entries()
        journal_paths = [entry["path"] for entry in journal_entries]
        assert "/v1/securities/HAG/chart" in journal_paths
        assert "/v1/securities/HAG001/chart" in journal_paths

        first = payloads[0]["securityData"]
        second = payloads[1]["securityData"]
        assert "securityError" not in first
        assert "securityError" not in second
        assert first["security"] == "HAG"
        assert first["sequenceNumber"] == 0
        assert first["fieldExceptions"] == []
        assert second["security"] == "HAG001 US Equity"
        assert second["sequenceNumber"] == 1
        assert second["fieldExceptions"] == []

        rows = first["fieldData"]
        assert len(rows) == len(expected_bars)
        assert [r["date"] for r in rows] == sorted(r["date"] for r in rows)
        for row, bar in zip(rows, expected_bars, strict=True):
            assert set(row.keys()) == {"date", *SUPPORTED_FIELDS}
            assert row["date"] == bar["date"]
            assert row["PX_OPEN"] == bar["open"]
            assert row["PX_HIGH"] == bar["high"]
            assert row["PX_LOW"] == bar["low"]
            assert row["PX_LAST"] == bar["close"]
            assert row["PX_CLOSE_1D"] == round(float(bar["close"]) - float(bar["change"]), 2)
            assert row["CHG_NET_1D"] == bar["change"]
            assert row["CHG_PCT_1D"] == bar["change_pct"]
            assert row["PX_VOLUME"] == bar["volume"]
            for field in (
                "PX_OPEN",
                "PX_HIGH",
                "PX_LOW",
                "PX_LAST",
                "PX_CLOSE_1D",
                "CHG_NET_1D",
                "CHG_PCT_1D",
            ):
                assert isinstance(row[field], float) and math.isfinite(row[field])
            assert isinstance(row["PX_VOLUME"], int) and not isinstance(row["PX_VOLUME"], bool)

        assert rows[-1]["date"] == "2026-10-16"
        assert rows[-1]["PX_LAST"] == 100.0
        assert second["fieldData"][-1]["PX_LAST"] == 102.5


async def test_history_weekly_monthly_max_data_points_and_date_windows(make_client: Any) -> None:
    async with make_client("bloomberg") as raw_client:
        hdr = bearer(await mint(raw_client, HOST_BASE, user="p001"))
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=hdr,
        ) as client:
            daily_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_OPEN", "PX_HIGH", "PX_LOW", "PX_LAST", "PX_VOLUME"],
                    "startDate": "20260601",
                    "endDate": "20260831",
                    "periodicitySelection": "DAILY",
                },
            )
            weekly_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_OPEN", "PX_HIGH", "PX_LOW", "PX_LAST", "PX_VOLUME"],
                    "startDate": "20260601",
                    "endDate": "20260831",
                    "periodicitySelection": "weekly",
                },
            )
            monthly_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_OPEN", "PX_HIGH", "PX_LOW", "PX_LAST", "PX_VOLUME"],
                    "startDate": "20260601",
                    "endDate": "20260831",
                    "periodicitySelection": "MONTHLY",
                    "maxDataPoints": 2,
                },
            )
            year_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_LAST"],
                    "startDate": "20251016",
                    "endDate": "20261016",
                },
            )
            june_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_LAST"],
                    "startDate": "20260601",
                    "endDate": "20260630",
                },
            )
            weekend_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_LAST"],
                    "startDate": "20261017",
                    "endDate": "20261018",
                },
            )
            future_resp = await history(
                client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_LAST"],
                    "startDate": "20270101",
                    "endDate": "20270110",
                },
            )

        daily_rows = daily_resp[0]["securityData"]["fieldData"]
        weekly_rows = weekly_resp[0]["securityData"]["fieldData"]
        monthly_rows = monthly_resp[0]["securityData"]["fieldData"]
        assert len(daily_rows) > len(weekly_rows) > len(monthly_rows) == 2

        # Monthly rows keep the most recent two months (July & August 2026).
        assert monthly_rows[0]["date"].startswith("2026-07-")
        assert monthly_rows[1]["date"].startswith("2026-08-")
        aug_daily = [r for r in daily_rows if r["date"].startswith("2026-08-")]
        assert monthly_rows[1]["date"] == aug_daily[-1]["date"]
        assert monthly_rows[1]["PX_OPEN"] == aug_daily[0]["PX_OPEN"]
        assert monthly_rows[1]["PX_HIGH"] == max(r["PX_HIGH"] for r in aug_daily)
        assert monthly_rows[1]["PX_LOW"] == min(r["PX_LOW"] for r in aug_daily)
        assert monthly_rows[1]["PX_LAST"] == aug_daily[-1]["PX_LAST"]
        assert monthly_rows[1]["PX_VOLUME"] == sum(r["PX_VOLUME"] for r in aug_daily)

        # 1Y calendar range (>252 weekdays) clips cleanly to provider's 252-day limit.
        year_rows = year_resp[0]["securityData"]["fieldData"]
        assert 1 <= len(year_rows) <= MAX_HISTORY_DAYS
        assert year_rows[-1]["date"] == "2026-10-16"

        # Mid-year range still resolves against the full 252-day window.
        june_rows = june_resp[0]["securityData"]["fieldData"]
        assert june_rows
        assert all(r["date"].startswith("2026-06-") for r in june_rows)

        # Weekend-only and future windows return empty fieldData without errors.
        assert weekend_resp[0]["securityData"]["fieldData"] == []
        assert "securityError" not in weekend_resp[0]["securityData"]
        assert future_resp[0]["securityData"]["fieldData"] == []
        assert "securityError" not in future_resp[0]["securityData"]


async def test_history_field_exceptions_and_deduplication(make_client: Any) -> None:
    async with make_client("bloomberg") as raw_client:
        hdr = bearer(await mint(raw_client, HOST_BASE, user="p001"))
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=hdr,
        ) as client:
            mixed = await history(
                client,
                {
                    "securities": ["HAG", "HAG001"],
                    "fields": ["PX_LAST", "px_last", *STATIC_FIELDS, "name", "BOGUS_FIELD"],
                    "startDate": "20261012",
                    "endDate": "20261016",
                },
            )
            only_bad = await history(
                client,
                {
                    "securities": ["HAG"],
                    "fields": ["NAME", "UNKNOWN_X"],
                    "startDate": "20261012",
                    "endDate": "20261016",
                },
            )

        assert len(mixed) == 2
        for payload in mixed:
            sec_data = payload["securityData"]
            assert "securityError" not in sec_data
            assert sec_data["fieldData"]
            for row in sec_data["fieldData"]:
                assert set(row.keys()) == {"date", "PX_LAST"}
            exc_by_id = {item["fieldId"]: item["errorInfo"] for item in sec_data["fieldExceptions"]}
            assert set(exc_by_id.keys()) == {*STATIC_FIELDS, "BOGUS_FIELD"}
            for field in STATIC_FIELDS:
                _assert_error_info(
                    exc_by_id[field],
                    category="BAD_FLD",
                    subcategory="NOT_APPLICABLE_TO_HIST_DATA",
                )
            _assert_error_info(exc_by_id["BOGUS_FIELD"], category="BAD_FLD", subcategory="INVALID_FIELD")

        only_bad_data = only_bad[0]["securityData"]
        assert "securityError" not in only_bad_data
        assert only_bad_data["fieldData"] == []
        assert len(only_bad_data["fieldExceptions"]) == 2


async def test_history_strict_security_validation_no_fallback(make_client: Any) -> None:
    async with make_client("bloomberg") as raw_client:
        hdr = bearer(await mint(raw_client, HOST_BASE, user="p001"))
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=hdr,
        ) as client:
            securities = [
                "HAG",
                "hag us equity",
                "ZZZZ US Equity",
                "HAG US",
                "HAG Equity",
                "HAG LN Equity",
                "HAG US Corp",
                "HAG US Equity DES",
                "",
                "../../etc",
                123,
            ]
            payloads = await history(
                client,
                {
                    "securities": securities,
                    "fields": ["PX_LAST"],
                    "startDate": "20261012",
                    "endDate": "20261016",
                },
            )

        assert len(payloads) == len(securities)
        for idx, payload in enumerate(payloads):
            assert payload["securityData"]["sequenceNumber"] == idx

        assert "securityError" not in payloads[0]["securityData"]
        assert "securityError" not in payloads[1]["securityData"]
        assert payloads[1]["securityData"]["security"] == "hag us equity"
        assert payloads[1]["securityData"]["fieldData"][-1]["PX_LAST"] == 100.0

        for idx in range(2, len(securities)):
            sec_data = payloads[idx]["securityData"]
            assert sec_data["fieldData"] == []
            assert sec_data["fieldExceptions"] == []
            _assert_error_info(
                sec_data["securityError"],
                category="BAD_SEC",
                subcategory="INVALID_SECURITY",
            )


@pytest.mark.parametrize(
    ("bad_request", "subcategory"),
    [
        ("not-a-dict", "INVALID_REQUEST"),
        ({"fields": ["PX_LAST"], "startDate": "20261001", "endDate": "20261016"}, "INVALID_SECURITIES"),
        (
            {"securities": [], "fields": ["PX_LAST"], "startDate": "20261001", "endDate": "20261016"},
            "INVALID_SECURITIES",
        ),
        (
            {"securities": "HAG", "fields": ["PX_LAST"], "startDate": "20261001", "endDate": "20261016"},
            "INVALID_SECURITIES",
        ),
        ({"securities": ["HAG"], "startDate": "20261001", "endDate": "20261016"}, "INVALID_FIELDS"),
        (
            {"securities": ["HAG"], "fields": [], "startDate": "20261001", "endDate": "20261016"},
            "INVALID_FIELDS",
        ),
        (
            {"securities": ["HAG"], "fields": ["   "], "startDate": "20261001", "endDate": "20261016"},
            "INVALID_FIELDS",
        ),
        (
            {"securities": ["HAG"], "fields": [42], "startDate": "20261001", "endDate": "20261016"},
            "INVALID_FIELDS",
        ),
        (
            {"securities": ["HAG"], "fields": ["PX_LAST"], "startDate": "2026-10-01", "endDate": "20261016"},
            "INVALID_DATE",
        ),
        (
            {"securities": ["HAG"], "fields": ["PX_LAST"], "startDate": "20260230", "endDate": "20261016"},
            "INVALID_DATE",
        ),
        (
            {"securities": ["HAG"], "fields": ["PX_LAST"], "startDate": 20261001, "endDate": "20261016"},
            "INVALID_DATE",
        ),
        (
            {"securities": ["HAG"], "fields": ["PX_LAST"], "startDate": "20261001", "endDate": "bad"},
            "INVALID_DATE",
        ),
        (
            {"securities": ["HAG"], "fields": ["PX_LAST"], "startDate": "20261017", "endDate": "20261016"},
            "INVALID_DATE_RANGE",
        ),
        (
            {
                "securities": ["HAG"],
                "fields": ["PX_LAST"],
                "startDate": "20261001",
                "endDate": "20261016",
                "periodicitySelection": "QUARTERLY",
            },
            "INVALID_PERIODICITY",
        ),
        (
            {
                "securities": ["HAG"],
                "fields": ["PX_LAST"],
                "startDate": "20261001",
                "endDate": "20261016",
                "periodicitySelection": "",
            },
            "INVALID_PERIODICITY",
        ),
        (
            {
                "securities": ["HAG"],
                "fields": ["PX_LAST"],
                "startDate": "20261001",
                "endDate": "20261016",
                "maxDataPoints": 0,
            },
            "INVALID_MAX_DATA_POINTS",
        ),
        (
            {
                "securities": ["HAG"],
                "fields": ["PX_LAST"],
                "startDate": "20261001",
                "endDate": "20261016",
                "maxDataPoints": -3,
            },
            "INVALID_MAX_DATA_POINTS",
        ),
        (
            {
                "securities": ["HAG"],
                "fields": ["PX_LAST"],
                "startDate": "20261001",
                "endDate": "20261016",
                "maxDataPoints": True,
            },
            "INVALID_MAX_DATA_POINTS",
        ),
        (
            {
                "securities": ["HAG"],
                "fields": ["PX_LAST"],
                "startDate": "20261001",
                "endDate": "20261016",
                "maxDataPoints": 2.5,
            },
            "INVALID_MAX_DATA_POINTS",
        ),
    ],
)
async def test_history_invalid_requests_return_single_response_error(
    make_client: Any,
    bad_request: Any,
    subcategory: str,
) -> None:
    async with make_client("bloomberg") as raw_client:
        hdr = bearer(await mint(raw_client, HOST_BASE, user="p001"))
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=hdr,
        ) as client:
            payloads = await history(client, bad_request)

    assert len(payloads) == 1
    assert set(payloads[0].keys()) == {"responseError"}
    _assert_error_info(payloads[0]["responseError"], category="BAD_ARGS", subcategory=subcategory)


async def test_history_auth_faults_and_prefix_routing(make_client: Any) -> None:
    async with make_client("bloomberg") as raw_client:
        base_req = {
            "securities": ["HAG", "HAG001"],
            "fields": ["PX_LAST"],
            "startDate": "20261012",
            "endDate": "20261016",
        }

        # Missing auth -> 401 NO_AUTH
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
        ) as unauth_client:
            unauth = await history(unauth_client, base_req)
        assert len(unauth) == 1
        _assert_error_info(
            unauth[0]["responseError"],
            category="NO_AUTH",
            subcategory="UNAUTHENTICATED",
        )
        assert unauth[0]["responseError"]["code"] == 401

        # App-only token -> 403 NO_AUTH
        app_hdr = bearer(await mint(raw_client, HOST_BASE, app_only=True))
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=app_hdr,
        ) as app_client:
            forbidden = await history(app_client, base_req)
        _assert_error_info(
            forbidden[0]["responseError"],
            category="NO_AUTH",
            subcategory="PERMISSION_DENIED",
        )
        assert forbidden[0]["responseError"]["code"] == 403

        # Injected 503 fault affects only HAG; HAG001 still succeeds.
        fault_resp = await raw_client.post(
            f"{HOST_BASE}/_emulator/faults",
            json={"path": r"^/v1/securities/HAG/chart$", "method": "GET", "status": 503, "times": 1},
        )
        assert fault_resp.status_code == 200, fault_resp.text
        user_hdr = bearer(await mint(raw_client, HOST_BASE, user="p001"))
        async with httpx.AsyncClient(
            transport=raw_client.hub.async_transport(),
            base_url=HOST_BASE,
            headers=user_hdr,
        ) as auth_client:
            faulted = await history(auth_client, base_req)
        _assert_error_info(
            faulted[0]["securityData"]["securityError"],
            category="INTERNAL_ERROR",
            subcategory="HTTP_ERROR",
        )
        assert faulted[0]["securityData"]["securityError"]["code"] == 503
        assert "securityError" not in faulted[1]["securityData"]
        assert faulted[1]["securityData"]["fieldData"][-1]["PX_LAST"] == 102.5

        # Gateway prefix routing (/bloomberg) round-trips cleanly.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=raw_client.hub.gateway),
            base_url=PREFIX_BASE,
            headers=user_hdr,
        ) as prefix_client:
            prefixed = await history(
                prefix_client,
                {
                    "securities": ["HAG US Equity"],
                    "fields": ["PX_LAST"],
                    "startDate": "20261015",
                    "endDate": "20261016",
                },
            )
        assert "securityError" not in prefixed[0]["securityData"]
        assert prefixed[0]["securityData"]["fieldData"][-1]["PX_LAST"] == 100.0


async def test_history_transport_and_malformed_upstream_guards() -> None:
    req = {
        "securities": ["HAG"],
        "fields": ["PX_LAST"],
        "startDate": "20261012",
        "endDate": "20261016",
    }

    def _connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    def _rate_limited(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "Too many requests"}})

    def _invalid_json(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{not-json")

    def _nan_bar(_request: httpx.Request) -> httpx.Response:
        # Raw bytes deliver NaN on the wire because httpx encodes json= with allow_nan=False.
        body = (
            b'{"bars":[{"date":"2026-10-16","open":100.0,"high":101.0,"low":99.0,'
            b'"close":NaN,"change":0.0,"change_pct":0.0,"volume":1000}]}'
        )
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    def _bool_volume(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "bars": [
                    {
                        "date": "2026-10-16",
                        "open": 100.0,
                        "high": 101.0,
                        "low": 99.0,
                        "close": 100.0,
                        "change": 0.0,
                        "change_pct": 0.0,
                        "volume": True,
                    }
                ]
            },
        )

    cases = [
        (_connect_error, 503, "INTERNAL_ERROR", "TRANSPORT_ERROR"),
        (_rate_limited, 429, "LIMIT", "RATE_LIMITED"),
        (_invalid_json, 502, "INTERNAL_ERROR", "INVALID_RESPONSE"),
        (_nan_bar, 502, "INTERNAL_ERROR", "INVALID_RESPONSE"),
        (_bool_volume, 502, "INTERNAL_ERROR", "INVALID_RESPONSE"),
    ]
    for handler, expected_code, expected_cat, expected_sub in cases:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url=HOST_BASE,
        ) as client:
            payloads = await history(client, req)
        assert len(payloads) == 1
        err = (
            payloads[0]["responseError"]
            if expected_code == 429
            else payloads[0]["securityData"]["securityError"]
        )
        _assert_error_info(err, category=expected_cat, subcategory=expected_sub)
        assert err["code"] == expected_code
