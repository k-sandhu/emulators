"""Tests for the Yahoo Finance public market data and fundamentals emulator."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub

Q1 = "https://query1.finance.yahoo.com"
Q2 = "https://query2.finance.yahoo.com"


def _utc_date_str(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).date().isoformat()


async def test_hosts_info_and_public_read_only(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        info = await c.get(f"{Q1}/_emulator/info")
        assert info.status_code == 200
        meta = info.json()
        assert meta["default_port"] == 44173
        assert set(meta["hosts"]) == {"query1.finance.yahoo.com", "query2.finance.yahoo.com"}

        r1 = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "5d"})
        r2 = await c.get(f"{Q2}/v8/finance/chart/HAG", params={"interval": "1d", "range": "5d"})
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json() == r2.json()


async def test_chart_hag_clients_cad_and_volatility_indices(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        world = c.hub.world

        r = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "5y"})
        assert r.status_code == 200
        body = r.json()["chart"]
        assert body["error"] is None
        res = body["result"][0]
        meta = res["meta"]
        assert meta["symbol"] == "HAG"
        assert meta["currency"] == "USD"
        assert meta["exchangeTimezoneName"] == "America/New_York"
        assert meta["fullExchangeName"] == "NYSE"
        assert meta["longName"] == world.org.name
        assert meta["instrumentType"] == "EQUITY"
        assert meta["regularMarketPrice"] == 100.0

        ts = res["timestamp"]
        assert len(ts) > 1200
        assert ts == sorted(ts)
        assert len(ts) == len(set(ts))
        assert _utc_date_str(ts[-1]) == "2026-10-16"

        quote = res["indicators"]["quote"][0]
        adj = res["indicators"]["adjclose"][0]["adjclose"]
        for key in ("open", "high", "low", "close", "volume"):
            assert len(quote[key]) == len(ts)
        assert len(adj) == len(ts)
        assert quote["close"][-1] == 100.0
        assert adj[-1] == 100.0
        for o, h, lo, cl, v in zip(
            quote["open"],
            quote["high"],
            quote["low"],
            quote["close"],
            quote["volume"],
            strict=True,
        ):
            assert lo <= min(o, cl) <= max(o, cl) <= h
            assert v > 0

        # Client tickers: $100 + 2.50 * index starting at 1
        for idx, client in enumerate(world.clients[:3], 1):
            sym = f"HAG{idx:03d}"
            expected = 100.0 + 2.5 * idx
            cr = await c.get(f"{Q1}/v8/finance/chart/{sym}", params={"interval": "1d", "range": "1mo"})
            assert cr.status_code == 200
            cres = cr.json()["chart"]["result"][0]
            assert cres["meta"]["symbol"] == sym
            assert cres["meta"]["longName"] == client.name
            assert cres["meta"]["currency"] == "USD"
            assert cres["indicators"]["quote"][0]["close"][-1] == expected
            assert cres["indicators"]["adjclose"][0]["adjclose"][-1] == expected

        # CAD listing HAG.TO (x1.35) and client .TO listing
        to_r = await c.get(f"{Q1}/v8/finance/chart/HAG.TO", params={"interval": "1d", "range": "1mo"})
        assert to_r.status_code == 200
        to_res = to_r.json()["chart"]["result"][0]
        assert to_res["meta"]["symbol"] == "HAG.TO"
        assert to_res["meta"]["currency"] == "CAD"
        assert to_res["meta"]["exchangeTimezoneName"] == "America/Toronto"
        assert to_res["meta"]["fullExchangeName"] == "Toronto"
        assert to_res["meta"]["longName"] == world.org.name
        assert to_res["indicators"]["quote"][0]["close"][-1] == 135.0

        c1_to = await c.get(f"{Q1}/v8/finance/chart/HAG001.TO", params={"interval": "1d", "range": "5d"})
        assert c1_to.status_code == 200
        assert c1_to.json()["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1] == 138.38

        # Volatility indices ^VIX and ^VIX3M
        vix_r = await c.get(f"{Q1}/v8/finance/chart/%5EVIX", params={"interval": "1d", "range": "1y"})
        vix3m_r = await c.get(f"{Q2}/v8/finance/chart/%5EVIX3M", params={"interval": "1d", "range": "1y"})
        assert vix_r.status_code == 200
        assert vix3m_r.status_code == 200
        vix = vix_r.json()["chart"]["result"][0]
        vix3m = vix3m_r.json()["chart"]["result"][0]
        assert vix["meta"]["symbol"] == "^VIX"
        assert vix["meta"]["instrumentType"] == "INDEX"
        assert vix["meta"]["currency"] == "USD"
        assert vix["meta"]["exchangeTimezoneName"] == "America/Chicago"
        assert vix["meta"]["fullExchangeName"] == "Chicago Options"
        assert vix["indicators"]["quote"][0]["volume"][-1] == 0
        assert vix3m["meta"]["symbol"] == "^VIX3M"
        assert vix3m["meta"]["instrumentType"] == "INDEX"
        assert vix3m["indicators"]["quote"][0]["close"][-1] > vix["indicators"]["quote"][0]["close"][-1]


async def test_chart_ranges_intervals_intraday_periods_and_events(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        for rng in ("1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"):
            r = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": rng})
            assert r.status_code == 200
            res = r.json()["chart"]["result"][0]
            assert res["timestamp"] == sorted(res["timestamp"])
            assert res["indicators"]["quote"][0]["close"][-1] == 100.0

        # Weekly and monthly aggregated bars
        for iv in ("1wk", "1mo", "3mo"):
            r = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": iv, "range": "2y"})
            assert r.status_code == 200
            res = r.json()["chart"]["result"][0]
            assert len(res["timestamp"]) >= 6
            assert res["timestamp"] == sorted(res["timestamp"])
            assert res["indicators"]["quote"][0]["close"][-1] == 100.0

        # Intraday 1m bars for 1d and 5d
        intra = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1m", "range": "1d"})
        assert intra.status_code == 200
        ires = intra.json()["chart"]["result"][0]
        assert len(ires["timestamp"]) == 390
        assert ires["timestamp"] == sorted(ires["timestamp"])
        assert ires["indicators"]["quote"][0]["close"][-1] == 100.0
        assert ires["timestamp"][1] - ires["timestamp"][0] == 60

        intra5 = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1m", "range": "5d"})
        assert intra5.status_code == 200
        assert len(intra5.json()["chart"]["result"][0]["timestamp"]) == 390 * 5

        # period1 / period2 slice must match exact bars from range=5y
        full = (
            await c.get(
                f"{Q1}/v8/finance/chart/HAG",
                params={"interval": "1d", "range": "5y", "events": "div,splits"},
            )
        ).json()["chart"]["result"][0]
        p1 = full["timestamp"][100]
        p2 = full["timestamp"][120]
        sliced = (
            await c.get(
                f"{Q1}/v8/finance/chart/HAG",
                params={"interval": "1d", "period1": p1, "period2": p2},
            )
        ).json()["chart"]["result"][0]
        assert sliced["timestamp"] == full["timestamp"][100:121]
        assert sliced["indicators"]["quote"][0]["close"] == full["indicators"]["quote"][0]["close"][100:121]

        # Events: dividends and splits
        events = full["events"]
        assert len(events["dividends"]) >= 16
        assert len(events["splits"]) == 1
        split = next(iter(events["splits"].values()))
        assert split["splitRatio"] == "2:1"
        assert split["numerator"] == 2
        assert split["denominator"] == 1
        div = next(iter(events["dividends"].values()))
        assert div["amount"] > 0
        # Adjusted close discounts older bars for subsequent dividends
        full_closes = full["indicators"]["quote"][0]["close"]
        full_adj = full["indicators"]["adjclose"][0]["adjclose"]
        assert full_adj[0] < full_closes[0]
        assert full_adj[-1] == full_closes[-1]


@pytest.mark.parametrize("weekend_anchor", ["2026-10-17", "2026-10-18"])
async def test_weekend_anchor_rolls_back_to_friday(weekend_anchor: str) -> None:
    hub = EmulatorHub(providers=["yahoofinance"], anchor=weekend_anchor)
    async with httpx.AsyncClient(transport=hub.async_transport(), timeout=30) as c:
        r = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "5d"})
        assert r.status_code == 200
        res = r.json()["chart"]["result"][0]
        assert _utc_date_str(res["timestamp"][-1]) == "2026-10-16"
        assert res["indicators"]["quote"][0]["close"][-1] == 100.0


async def test_fundamentals_timeseries(make_client: Any) -> None:
    keys = (
        "annualTotalRevenue,annualNetIncome,annualOperatingIncome,annualBasicEPS,"
        "annualDilutedEPS,annualTotalAssets,annualTotalDebt,annualFreeCashFlow,"
        "annualStockholdersEquity,annualBasicAverageShares,annualAccountsReceivable"
    )
    p1 = int(datetime(2022, 1, 1, tzinfo=UTC).timestamp())
    p2 = int(datetime(2026, 10, 16, tzinfo=UTC).timestamp())

    async with make_client("yahoofinance") as c:
        r = await c.get(
            f"{Q1}/ws/fundamentals-timeseries/v1/finance/timeseries/HAG",
            params={"type": keys, "period1": p1, "period2": p2},
        )
        assert r.status_code == 200
        payload = r.json()["timeseries"]
        assert payload["error"] is None
        by_type = {entry["meta"]["type"][0]: entry for entry in payload["result"]}
        assert len(by_type) == len(keys.split(","))

        rev_entry = by_type["annualTotalRevenue"]
        assert rev_entry["meta"]["symbol"] == ["HAG"]
        assert rev_entry["timestamp"] == sorted(rev_entry["timestamp"])
        assert len(rev_entry["timestamp"]) == 4  # 2022, 2023, 2024, 2025
        latest_rev = rev_entry["annualTotalRevenue"][-1]
        assert latest_rev["asOfDate"] == "2025-12-31"
        assert latest_rev["periodType"] == "12M"
        assert latest_rev["currencyCode"] == "USD"
        assert latest_rev["reportedValue"]["raw"] > 0
        assert isinstance(latest_rev["reportedValue"]["fmt"], str)

        latest_op = by_type["annualOperatingIncome"]["annualOperatingIncome"][-1]["reportedValue"]["raw"]
        latest_ni = by_type["annualNetIncome"]["annualNetIncome"][-1]["reportedValue"]["raw"]
        latest_fcf = by_type["annualFreeCashFlow"]["annualFreeCashFlow"][-1]["reportedValue"]["raw"]
        latest_eps = by_type["annualBasicEPS"]["annualBasicEPS"][-1]["reportedValue"]["raw"]
        assert latest_rev["reportedValue"]["raw"] > latest_op > latest_ni > 0
        assert latest_fcf > 0
        assert latest_eps > 0
        assert "currencyCode" not in by_type["annualBasicAverageShares"]["annualBasicAverageShares"][-1]
        ar_series = by_type["annualAccountsReceivable"]["annualAccountsReceivable"]
        assert ar_series[-1]["reportedValue"]["raw"] > 0

        # CAD listing scales fundamentals by 1.35 and reports CAD currencyCode
        cad_r = await c.get(
            f"{Q2}/ws/fundamentals-timeseries/v1/finance/timeseries/HAG.TO",
            params={"type": "annualTotalRevenue", "period1": p1, "period2": p2},
        )
        assert cad_r.status_code == 200
        cad_rev = cad_r.json()["timeseries"]["result"][0]["annualTotalRevenue"][-1]
        assert cad_rev["currencyCode"] == "CAD"
        ratio = cad_rev["reportedValue"]["raw"] / latest_rev["reportedValue"]["raw"]
        assert 1.25 <= ratio <= 1.45

        # Indices return 200 with empty series
        vix_ts = await c.get(
            f"{Q1}/ws/fundamentals-timeseries/v1/finance/timeseries/%5EVIX",
            params={"type": "annualTotalRevenue", "period1": p1, "period2": p2},
        )
        assert vix_ts.status_code == 200
        assert vix_ts.json()["timeseries"]["result"][0]["annualTotalRevenue"] == []


async def test_errors_and_reset(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        bad_sym = await c.get(f"{Q1}/v8/finance/chart/UNKNOWN")
        assert bad_sym.status_code == 404
        assert bad_sym.json()["chart"]["result"] is None
        assert bad_sym.json()["chart"]["error"]["code"] == "Not Found"

        bad_iv = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "7m"})
        assert bad_iv.status_code == 400
        assert bad_iv.json()["chart"]["error"]["code"] == "Bad Request"

        bad_rng = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"range": "99y"})
        assert bad_rng.status_code == 400

        bad_win = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"period1": 2000, "period2": 1000})
        assert bad_win.status_code == 400

        missing_type = await c.get(f"{Q1}/ws/fundamentals-timeseries/v1/finance/timeseries/HAG")
        assert missing_type.status_code == 400
        assert missing_type.json()["timeseries"]["error"]["code"] == "Bad Request"

        unknown_ts = await c.get(
            f"{Q1}/ws/fundamentals-timeseries/v1/finance/timeseries/UNKNOWN",
            params={"type": "annualTotalRevenue"},
        )
        assert unknown_ts.status_code == 404
        assert unknown_ts.json()["timeseries"]["error"]["code"] == "Not Found"

        # Mutate via action, verify change, then reset via /_emulator/reset
        mut = await c.post(
            f"{Q1}/_emulator/actions/set_price",
            json={"symbol": "HAG", "price": "115.25"},
        )
        assert mut.status_code == 200
        assert mut.json() == {"symbol": "HAG", "price": 115.25}

        after_mut = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "5d"})
        assert after_mut.json()["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1] == 115.25

        rst = await c.post(f"{Q1}/_emulator/reset")
        assert rst.status_code == 200
        after_reset = await c.get(f"{Q1}/v8/finance/chart/HAG", params={"interval": "1d", "range": "5d"})
        assert after_reset.json()["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1] == 100.0


async def test_mcp_server_http(make_client: Any) -> None:
    async with make_client("yahoofinance") as c:
        info = await c.get(f"{Q1}/_emulator/mcp")
        assert info.status_code == 200
        meta = info.json()
        assert meta["available"] is True
        assert meta["provider"] == "yahoofinance"
        assert meta["officialStatus"] == "custom-full"
        assert meta["matchesOfficial"] is False
        assert "get_chart" in meta["tools"]
        assert "get_fundamentals_timeseries" in meta["tools"]

        init = await c.post(
            f"{Q1}/_emulator/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init.status_code == 200
        assert init.json()["result"]["serverInfo"]["name"] == "yahoofinance-mcp"

        chart_call = await c.post(
            f"{Q1}/_emulator/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "get_chart",
                    "arguments": {"symbol": "^VIX", "interval": "1d", "range": "1mo"},
                },
            },
        )
        assert chart_call.status_code == 200
        chart_res = chart_call.json()["result"]
        assert chart_res["isError"] is False
        parsed_chart = json.loads(chart_res["content"][0]["text"])
        assert parsed_chart["chart"]["result"][0]["meta"]["symbol"] == "^VIX"

        ts_call = await c.post(
            f"{Q1}/_emulator/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "get_fundamentals_timeseries",
                    "arguments": {
                        "symbol": "HAG001",
                        "type": "annualTotalRevenue,annualNetIncome",
                    },
                },
            },
        )
        assert ts_call.status_code == 200
        ts_res = ts_call.json()["result"]
        assert ts_res["isError"] is False
        parsed_ts = json.loads(ts_res["content"][0]["text"])
        assert len(parsed_ts["timeseries"]["result"]) == 2

        res_read = await c.post(
            f"{Q1}/_emulator/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "yahoofinance://market/overview"},
            },
        )
        assert res_read.status_code == 200
        overview = json.loads(res_read.json()["result"]["contents"][0]["text"])
        assert set(overview) == {"HAG", "HAG.TO", "^VIX"}

        # Confirm MCP tool calls flowed through the provider's HTTP routes
        journal = (await c.get(f"{Q1}/_emulator/requests")).json()["requests"]
        paths = [entry["path"] for entry in journal]
        assert any("/v8/finance/chart/" in p for p in paths)
        assert any("/ws/fundamentals-timeseries/v1/finance/timeseries/" in p for p in paths)
