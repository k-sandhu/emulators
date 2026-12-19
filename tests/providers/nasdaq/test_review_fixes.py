"""Regression tests for Nasdaq review fixes (boundary dates, screener limit=0, option-chain pagination)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from emulators.providers.nasdaq import _expirations

API = "https://api.nasdaq.com"


@pytest.mark.parametrize(
    "bad_date",
    [
        "0001-01-01",
        "1899-12-31",
        "2101-01-01",
        "9999-12-31",
        "2026-02-29",
        "20261016",
    ],
)
async def test_earnings_calendar_rejects_out_of_range_and_malformed_dates(
    make_client: Any, bad_date: str
) -> None:
    async with make_client("nasdaq") as c:
        resp = await c.get(f"{API}/api/calendar/earnings", params={"date": bad_date})
        assert resp.status_code == 400
        body = resp.json()
        assert body["data"] is None
        assert body["status"]["rCode"] == 400
        assert body["status"]["bCodeMessage"][0]["code"] == 1002


async def test_earnings_calendar_handles_leap_day_and_valid_boundary_years(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        leap = await c.get(f"{API}/api/calendar/earnings", params={"date": "2024-02-29"})
        assert leap.status_code == 200
        leap_data = leap.json()["data"]
        assert leap_data["asOf"] == "Thu, Feb 29, 2024"
        assert len(leap_data["rows"]) == 3
        assert all(row["lastYearRptDt"] == "02/28/2023" for row in leap_data["rows"])

        min_year = await c.get(f"{API}/api/calendar/earnings", params={"date": "1900-01-01"})
        assert min_year.status_code == 200
        min_data = min_year.json()["data"]
        assert min_data["asOf"] == "Mon, Jan 01, 1900"
        assert len(min_data["rows"]) == 3
        assert all(row["lastYearRptDt"] == "12/30/1898" for row in min_data["rows"])
        assert all(row["fiscalQuarterEnding"] == "Dec/1899" for row in min_data["rows"])

        max_year = await c.get(f"{API}/api/calendar/earnings", params={"date": "2100-12-31"})
        assert max_year.status_code == 200
        max_data = max_year.json()["data"]
        assert max_data["asOf"] == "Fri, Dec 31, 2100"
        assert len(max_data["rows"]) == 3
        assert all(row["lastYearRptDt"] == "12/31/2099" for row in max_data["rows"])


@pytest.mark.parametrize(
    "params",
    [
        {"fromdate": "9999-12-20"},
        {"fromdate": "0001-01-01"},
        {"todate": "9999-12-31"},
        {"fromdate": "1899-12-31"},
        {"fromdate": "20261016"},
    ],
)
async def test_option_chain_rejects_boundary_and_malformed_dates(
    make_client: Any, params: dict[str, str]
) -> None:
    async with make_client("nasdaq") as c:
        resp = await c.get(f"{API}/api/quote/HAG/option-chain", params=params)
        assert resp.status_code == 400
        body = resp.json()
        assert body["data"] is None
        assert body["status"]["rCode"] == 400
        assert body["status"]["bCodeMessage"][0]["code"] == 1002


async def test_option_chain_allows_valid_upper_boundary_fromdate(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        resp = await c.get(f"{API}/api/quote/HAG/option-chain", params={"fromdate": "2100-12-20"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["totalRecord"] > 0
        assert data["table"]["rows"][0]["expirygroup"]


def test_expirations_clamps_against_date_max() -> None:
    assert _expirations(date(2026, 10, 16), date(9999, 12, 20), None) == []
    assert _expirations(date(2026, 10, 16), date(9999, 12, 1), None) == [date(9999, 12, 17)]
    assert _expirations(date.max, None, None) == []


async def test_screener_limit_zero_returns_all_matching_rows(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        resp = await c.get(
            f"{API}/api/screener/stocks",
            params={"tableonly": "true", "limit": "0", "download": "true"},
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["totalrecords"] == 25
        assert len(data["rows"]) == 25
        assert len(data["table"]["rows"]) == 25
        assert {row["symbol"] for row in data["rows"]} >= {"HAG", "HAG001", "HAG024"}

        no_download = await c.get(f"{API}/api/screener/stocks", params={"limit": "0"})
        assert no_download.status_code == 200
        no_dl_data = no_download.json()["data"]
        assert no_dl_data["totalrecords"] == 25
        assert len(no_dl_data["rows"]) == 25
        assert len(no_dl_data["table"]["rows"]) == 25

        with_offset = await c.get(f"{API}/api/screener/stocks", params={"limit": "0", "offset": "5"})
        assert with_offset.status_code == 200
        offset_data = with_offset.json()["data"]
        assert offset_data["totalrecords"] == 25
        assert len(offset_data["rows"]) == 20
        assert offset_data["rows"][0]["symbol"] == "HAG005"

        filtered = await c.get(
            f"{API}/api/screener/stocks",
            params={"tableonly": "true", "limit": "0", "exchange": "NYSE"},
        )
        assert filtered.status_code == 200
        filtered_data = filtered.json()["data"]
        assert filtered_data["totalrecords"] == 6
        assert len(filtered_data["rows"]) == 6
        assert len(filtered_data["table"]["rows"]) == 6

        past_end = await c.get(f"{API}/api/screener/stocks", params={"limit": "0", "offset": "100"})
        assert past_end.status_code == 200
        past_data = past_end.json()["data"]
        assert past_data["totalrecords"] == 25
        assert past_data["rows"] == []
        assert past_data["table"]["rows"] == []

        negative = await c.get(f"{API}/api/screener/stocks", params={"limit": "-1"})
        assert negative.status_code == 400


def _parse_option_chain_page(rows: list[dict[str, Any]]) -> list[tuple[date, str, str]]:
    """Parse an option-chain page, asserting every strike row has an active expiry header."""
    current_expiry: date | None = None
    parsed: list[tuple[date, str, str]] = []
    pending_header = False
    for row in rows:
        if row["expirygroup"]:
            assert not pending_header, "Consecutive expirygroup headers with no strike rows"
            assert row["strike"] is None
            current_expiry = datetime.strptime(row["expirygroup"], "%B %d, %Y").date()
            pending_header = True
            continue
        assert current_expiry is not None, "Orphaned strike row before any expirygroup header"
        pending_header = False
        assert row["expiryDate"] == current_expiry.strftime("%b %d")
        strike = Decimal(row["strike"])
        mills = int(strike * 1000)
        expected_occ = f"HAG{current_expiry.strftime('%y%m%d')}C{mills:08d}"
        assert row["drillDownURL"].endswith("/" + expected_occ)
        parsed.append((current_expiry, row["strike"], row["drillDownURL"]))
    assert not pending_header, "Dangling expirygroup header with no strike rows"
    return parsed


async def test_option_chain_pagination_reemits_expiry_headers_and_counts_contracts(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        full_resp = await c.get(f"{API}/api/quote/HAG/option-chain", params={"limit": "5000"})
        assert full_resp.status_code == 200
        full_data = full_resp.json()["data"]
        full_rows = full_data["table"]["rows"]
        full_contracts = _parse_option_chain_page(full_rows)
        header_count = sum(1 for row in full_rows if row["expirygroup"])
        assert header_count == 4
        assert full_data["totalRecord"] == len(full_contracts)
        assert len(full_rows) == len(full_contracts) + header_count

        mid_resp = await c.get(f"{API}/api/quote/HAG/option-chain", params={"limit": "5", "offset": "5"})
        assert mid_resp.status_code == 200
        mid_data = mid_resp.json()["data"]
        mid_rows = mid_data["table"]["rows"]
        assert mid_data["totalRecord"] == len(full_contracts)
        assert mid_rows[0]["expirygroup"]
        assert mid_rows[0]["strike"] is None
        mid_contracts = _parse_option_chain_page(mid_rows)
        assert mid_contracts == full_contracts[5:10]

        reconstructed: list[tuple[date, str, str]] = []
        limit = 5
        for offset in range(0, full_data["totalRecord"], limit):
            page_resp = await c.get(
                f"{API}/api/quote/HAG/option-chain",
                params={"limit": str(limit), "offset": str(offset)},
            )
            assert page_resp.status_code == 200
            page_data = page_resp.json()["data"]
            assert page_data["totalRecord"] == full_data["totalRecord"]
            page_contracts = _parse_option_chain_page(page_data["table"]["rows"])
            assert 0 < len(page_contracts) <= limit
            reconstructed.extend(page_contracts)
        assert reconstructed == full_contracts

        past_end = await c.get(
            f"{API}/api/quote/HAG/option-chain",
            params={"limit": "5", "offset": str(full_data["totalRecord"])},
        )
        assert past_end.status_code == 200
        past_data = past_end.json()["data"]
        assert past_data["totalRecord"] == full_data["totalRecord"]
        assert past_data["table"]["rows"] == []

        empty_range = await c.get(
            f"{API}/api/quote/HAG/option-chain",
            params={"fromdate": "2027-02-01", "todate": "2027-01-01"},
        )
        assert empty_range.status_code == 200
        empty_data = empty_range.json()["data"]
        assert empty_data["totalRecord"] == 0
        assert empty_data["table"]["rows"] == []
