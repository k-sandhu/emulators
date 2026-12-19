"""Regression tests for Yahoo Finance review fixes (invalid epochs, LSE session, event aggregation)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from emulators.core.hub import EmulatorHub

Q1 = "https://query1.finance.yahoo.com"
NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")


@pytest.mark.parametrize("param", ["period1", "period2"])
@pytest.mark.parametrize("bad_value", ["inf", "-inf", "Infinity", "-Infinity", "nan", "1e309", "-1e309"])
async def test_non_finite_epoch_returns_400(make_client: Any, param: str, bad_value: str) -> None:
    async with make_client("yahoofinance") as c:
        chart_r = await c.get(f"{Q1}/v8/finance/chart/HAG", params={param: bad_value})
        assert chart_r.status_code == 400
        chart_body = chart_r.json()["chart"]
        assert chart_body["result"] is None
        assert chart_body["error"]["code"] == "Bad Request"
        assert param in chart_body["error"]["description"]

        ts_r = await c.get(
            f"{Q1}/ws/fundamentals-timeseries/v1/finance/timeseries/HAG",
            params={"type": "annualTotalRevenue", param: bad_value},
        )
        assert ts_r.status_code == 400
        ts_body = ts_r.json()["timeseries"]
        assert ts_body["result"] is None
        assert ts_body["error"]["code"] == "Bad Request"
        assert param in ts_body["error"]["description"]


@pytest.mark.parametrize(
    ("interval", "expected_count", "expected_last_hm"),
    [
        ("1m", 510, "16:29"),
        ("5m", 102, "16:25"),
        ("15m", 34, "16:15"),
        ("60m", 9, "16:00"),
        ("1h", 9, "16:00"),
    ],
)
async def test_london_intraday_session_matches_full_lse_hours(
    make_client: Any,
    interval: str,
    expected_count: int,
    expected_last_hm: str,
) -> None:
    async with make_client("yahoofinance") as c:
        r = await c.get(
            f"{Q1}/v8/finance/chart/HAG.L",
            params={"interval": interval, "range": "1d"},
        )
        assert r.status_code == 200
        res = r.json()["chart"]["result"][0]
        meta = res["meta"]
        ts = res["timestamp"]
        closes = res["indicators"]["quote"][0]["close"]

        assert meta["currency"] == "USD"
        assert meta["exchangeTimezoneName"] == "Europe/London"
        assert len(ts) == expected_count
        assert ts == sorted(ts)
        assert ts[0] == meta["currentTradingPeriod"]["regular"]["start"]
        assert datetime.fromtimestamp(ts[0], tz=LONDON).strftime("%H:%M") == "08:00"
        assert datetime.fromtimestamp(ts[-1], tz=LONDON).strftime("%H:%M") == expected_last_hm
        assert ts[-1] < meta["regularMarketTime"]
        assert closes[-1] == meta["regularMarketPrice"] == 100.0


async def test_london_intraday_5d_and_us_session_unchanged(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        lse_5d = await c.get(
            f"{Q1}/v8/finance/chart/HAG.L",
            params={"interval": "1m", "range": "5d"},
        )
        assert lse_5d.status_code == 200
        lse_res = lse_5d.json()["chart"]["result"][0]
        assert len(lse_res["timestamp"]) == 510 * 5
        assert lse_res["timestamp"][-1] == lse_res["meta"]["regularMarketTime"] - 60
        assert lse_res["indicators"]["quote"][0]["close"][-1] == lse_res["meta"]["regularMarketPrice"]

        us_1d = await c.get(
            f"{Q1}/v8/finance/chart/HAG",
            params={"interval": "1m", "range": "1d"},
        )
        assert us_1d.status_code == 200
        us_res = us_1d.json()["chart"]["result"][0]
        assert len(us_res["timestamp"]) == 390
        assert datetime.fromtimestamp(us_res["timestamp"][0], tz=NY).strftime("%H:%M") == "09:30"
        assert datetime.fromtimestamp(us_res["timestamp"][-1], tz=NY).strftime("%H:%M") == "15:59"


@pytest.mark.parametrize("interval", ["5d", "1wk", "1mo", "3mo"])
async def test_aggregated_intervals_include_final_bucket_events(interval: str) -> None:
    hub = EmulatorHub(providers=["yahoofinance"], anchor="2026-12-19")
    async with httpx.AsyncClient(transport=hub.async_transport(), timeout=30) as c:
        r = await c.get(
            f"{Q1}/v8/finance/chart/HAG",
            params={"interval": interval, "range": "1y", "events": "div,splits"},
        )
        assert r.status_code == 200
        res = r.json()["chart"]["result"][0]
        div_dates = {
            datetime.fromtimestamp(entry["date"], tz=NY).date().isoformat()
            for entry in res["events"]["dividends"].values()
        }
        assert "2026-12-15" in div_dates
        assert {"2026-03-16", "2026-06-15", "2026-09-15", "2026-12-15"} == div_dates


async def test_aggregated_events_bounded_by_period2() -> None:
    hub = EmulatorHub(providers=["yahoofinance"], anchor="2026-12-19")
    async with httpx.AsyncClient(transport=hub.async_transport(), timeout=30) as c:
        p1 = int(datetime(2026, 12, 1, 14, 30, tzinfo=UTC).timestamp())
        p2_before = int(datetime(2026, 12, 14, 21, 0, tzinfo=UTC).timestamp())
        r_before = await c.get(
            f"{Q1}/v8/finance/chart/HAG",
            params={"interval": "1mo", "period1": p1, "period2": p2_before, "events": "div"},
        )
        assert r_before.status_code == 200
        assert "events" not in r_before.json()["chart"]["result"][0]

        p2_after = int(datetime(2026, 12, 15, 21, 0, tzinfo=UTC).timestamp())
        r_after = await c.get(
            f"{Q1}/v8/finance/chart/HAG",
            params={"interval": "1mo", "period1": p1, "period2": p2_after, "events": "div"},
        )
        assert r_after.status_code == 200
        divs = r_after.json()["chart"]["result"][0]["events"]["dividends"]
        div_dates = {datetime.fromtimestamp(v["date"], tz=NY).date().isoformat() for v in divs.values()}
        assert div_dates == {"2026-12-15"}


@pytest.mark.parametrize("interval", ["5d", "1wk", "1mo", "3mo"])
async def test_aggregated_chart_previous_close_uses_bucket_start(make_client: Any, interval: str) -> None:
    async with make_client("yahoofinance") as c:
        daily_2y = (
            await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "2y"})
        ).json()["chart"]["result"][0]
        daily_by_date = {
            datetime.fromtimestamp(ts, tz=NY).date(): close
            for ts, close in zip(
                daily_2y["timestamp"],
                daily_2y["indicators"]["quote"][0]["close"],
                strict=True,
            )
        }

        agg_r = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": interval, "range": "1y"})
        assert agg_r.status_code == 200
        agg_res = agg_r.json()["chart"]["result"][0]
        first_bar_date = datetime.fromtimestamp(agg_res["timestamp"][0], tz=NY).date()
        prev_dates = [d for d in sorted(daily_by_date) if d < first_bar_date]
        expected_prev_close = daily_by_date[prev_dates[-1]]
        assert agg_res["meta"]["chartPreviousClose"] == expected_prev_close


@pytest.mark.parametrize(
    "params",
    [
        {"period2": 1792195200, "range": "99y"},
        {"period1": 1700000000, "period2": 1792195200, "range": "99y"},
        {"period1": 1700000000, "range": "bad"},
        {"range": "99y"},
    ],
)
async def test_invalid_range_rejected_even_with_period_params(
    make_client: Any,
    params: dict[str, Any],
) -> None:
    async with make_client("yahoofinance") as c:
        r = await c.get(f"{Q1}/v8/finance/chart/HAG", params=params)
        assert r.status_code == 400
        body = r.json()["chart"]
        assert body["result"] is None
        assert body["error"]["code"] == "Bad Request"


async def test_valid_and_empty_range_allowed_with_period2(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        anchor_res = (
            await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "1d"})
        ).json()["chart"]["result"][0]
        p2 = anchor_res["meta"]["regularMarketTime"]

        r_empty = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"period2": p2, "range": ""})
        assert r_empty.status_code == 200
        assert r_empty.json()["chart"]["result"][0]["meta"]["range"] == ""

        r_valid = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"period2": p2, "range": "5d"})
        assert r_valid.status_code == 200
        assert r_valid.json()["chart"]["result"][0]["meta"]["range"] == "5d"
