"""Tests for the Nasdaq API, Nasdaq Trader symbol directories, reset, and native MCP server."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import httpx

from emulators.core.hub import EmulatorHub

API = "https://api.nasdaq.com"
TRADER = "https://www.nasdaqtrader.com"
MCP_HOST = "https://mcp.nasdaq.emulators.local/mcp"


async def test_option_chain_format_and_filtering(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        resp = await c.get(
            f"{API}/api/quote/HAG/option-chain",
            params={
                "assetclass": "stocks",
                "fromdate": "2026-10-16",
                "todate": "2027-01-31",
                "limit": "5000",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"]["rCode"] == 200
        data = body["data"]
        assert data["lastTrade"] == "$100.00 AS OF Oct 16, 2026"
        rows = data["table"]["rows"]
        assert data["totalRecord"] == len(rows)
        assert data["totalRecord"] > 0

        current_expiry: date | None = None
        contracts = 0
        for row in rows:
            if row["expirygroup"]:
                current_expiry = datetime.strptime(row["expirygroup"], "%B %d, %Y").date()
                assert date(2026, 10, 16) < current_expiry <= date(2027, 1, 31)
                assert row["strike"] is None
                continue
            assert current_expiry is not None
            strike = Decimal(row["strike"])
            mills = int(strike * 1000)
            expected_occ = f"HAG{current_expiry.strftime('%y%m%d')}C{mills:08d}"
            assert row["drillDownURL"].endswith("/" + expected_occ)
            assert Decimal("0") < Decimal(row["c_Bid"]) < Decimal(row["c_Ask"])
            assert Decimal("0") < Decimal(row["p_Bid"]) < Decimal(row["p_Ask"])
            assert int(row["c_Volume"]) > 0
            assert int(row["c_Openinterest"]) > 0
            assert int(row["p_Volume"]) > 0
            assert int(row["p_Openinterest"]) > 0
            contracts += 1
        assert contracts >= 14

        client_resp = await c.get(f"{API}/api/quote/hag001/option-chain", params={"assetclass": "stocks"})
        assert client_resp.status_code == 200
        client_data = client_resp.json()["data"]
        assert client_data["lastTrade"] == "$102.50 AS OF Oct 16, 2026"
        assert any(
            row["drillDownURL"] and "C00102500" in row["drillDownURL"] for row in client_data["table"]["rows"]
        )

        missing = await c.get(f"{API}/api/quote/UNKNOWN/option-chain")
        assert missing.status_code == 404
        assert missing.json()["data"] is None
        assert missing.json()["status"]["rCode"] == 404

        bad_date = await c.get(f"{API}/api/quote/HAG/option-chain", params={"fromdate": "not-a-date"})
        assert bad_date.status_code == 400
        assert bad_date.json()["status"]["rCode"] == 400


async def test_weekend_anchor_rolls_back_to_weekday() -> None:
    hub = EmulatorHub(providers=["nasdaq"], anchor="2026-12-19")
    async with httpx.AsyncClient(transport=hub.async_transport(), timeout=30) as c:
        resp = await c.get(
            f"{API}/api/quote/HAG/option-chain",
            params={"assetclass": "stocks", "limit": "5000"},
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["lastTrade"] == "$100.00 AS OF Dec 18, 2026"

        c1 = await c.get(f"{API}/api/quote/HAG001/option-chain")
        assert c1.status_code == 200
        assert c1.json()["data"]["lastTrade"] == "$102.50 AS OF Dec 18, 2026"


async def test_summary_short_interest_earnings_financials_and_screener(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        summary = (await c.get(f"{API}/api/quote/HAG/summary", params={"assetclass": "stocks"})).json()
        assert summary["status"]["rCode"] == 200
        assert summary["data"]["symbol"] == "HAG"
        sdata = summary["data"]["summaryData"]
        assert sdata["Exchange"]["value"] == "NASDAQ-GS"
        assert sdata["PreviousClose"]["value"].startswith("$")
        assert sdata["FiftTwoWeekHighLow"]["value"].startswith("$")
        assert int(sdata["MarketCap"]["value"].replace(",", "")) > 0

        si = (await c.get(f"{API}/api/quote/HAG001/short-interest")).json()
        assert si["data"]["symbol"] == "HAG001"
        si_rows = si["data"]["shortInterestTable"]["rows"]
        assert len(si_rows) == 12
        for row in si_rows:
            settle = datetime.strptime(row["settlementDate"], "%m/%d/%Y").date()
            assert settle <= date(2026, 10, 16)
            assert int(row["interest"].replace(",", "")) > 0
            assert int(row["avgDailyShareVolume"].replace(",", "")) > 0
            assert row["daysToCover"] > 0

        earn = (await c.get(f"{API}/api/calendar/earnings", params={"date": "2026-10-16"})).json()
        assert earn["data"]["asOf"] == "Fri, Oct 16, 2026"
        assert len(earn["data"]["rows"]) == 3
        assert earn["data"]["rows"][0]["symbol"].startswith("HAG")
        assert earn["data"]["rows"][0]["epsForecast"].startswith("$")

        weekend_earn = (await c.get(f"{API}/api/calendar/earnings", params={"date": "2026-10-17"})).json()
        assert weekend_earn["data"]["rows"] == []

        fin_ann = (await c.get(f"{API}/api/company/HAG001/financials", params={"frequency": "1"})).json()
        assert fin_ann["data"]["symbol"] == "HAG001"
        inc_rows = fin_ann["data"]["incomeStatementTable"]["rows"]
        assert inc_rows[0]["value1"] == "Total Revenue"
        assert inc_rows[0]["value2"] == "$96,000"
        assert fin_ann["data"]["balanceSheetTable"]["rows"]
        assert fin_ann["data"]["cashFlowTable"]["rows"]
        assert fin_ann["data"]["financialRatiosTable"]["rows"]

        fin_qtr = (await c.get(f"{API}/api/company/HAG001/financials", params={"frequency": "2"})).json()
        assert fin_qtr["data"]["incomeStatementTable"]["headers"]["value2"] == "09/30/2026"
        bad_freq = await c.get(f"{API}/api/company/HAG001/financials", params={"frequency": "9"})
        assert bad_freq.status_code == 400

        screener = (
            await c.get(
                f"{API}/api/screener/stocks",
                params={"download": "true", "limit": "25", "offset": "0"},
            )
        ).json()
        assert screener["data"]["totalrecords"] == 25
        by_sym = {row["symbol"]: row for row in screener["data"]["rows"]}
        assert by_sym["HAG"]["lastsale"] == "$100.00"
        assert by_sym["HAG001"]["lastsale"] == "$102.50"

        page = (
            await c.get(
                f"{API}/api/screener/stocks",
                params={"download": "true", "limit": "5", "offset": "5"},
            )
        ).json()
        assert len(page["data"]["rows"]) == 5
        assert page["data"]["rows"][0]["symbol"] == "HAG005"


async def test_symbol_directories_on_nasdaqtrader_host(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        r_nasdaq = await c.get(f"{TRADER}/dynamic/SymDir/nasdaqlisted.txt")
        assert r_nasdaq.status_code == 200
        assert "text/plain" in r_nasdaq.headers["content-type"]
        nasdaq_lines = r_nasdaq.text.strip().splitlines()
        assert nasdaq_lines[0].startswith("Symbol|Security Name|Market Category|")
        assert nasdaq_lines[-1] == "File Creation Time: 1016202617:00|||||||"
        nasdaq_syms = {line.split("|")[0] for line in nasdaq_lines[1:-1]}
        assert "HAG" in nasdaq_syms
        assert "HAG001" in nasdaq_syms

        r_other = await c.get(f"{TRADER}/dynamic/SymDir/otherlisted.txt")
        assert r_other.status_code == 200
        assert "text/plain" in r_other.headers["content-type"]
        other_lines = r_other.text.strip().splitlines()
        assert other_lines[0].startswith("ACT Symbol|Security Name|Exchange|")
        assert other_lines[-1] == "File Creation Time: 1016202617:00|||||||"
        other_syms = {line.split("|")[0] for line in other_lines[1:-1]}
        assert other_syms
        assert nasdaq_syms.isdisjoint(other_syms)
        assert len(nasdaq_syms | other_syms) == 25


async def test_set_price_action_and_reset(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        before_chain = (await c.get(f"{API}/api/quote/HAG/option-chain")).json()
        before_summary = (await c.get(f"{API}/api/quote/HAG/summary")).json()
        assert before_chain["data"]["lastTrade"] == "$100.00 AS OF Oct 16, 2026"

        moved = await c.post(f"{API}/_emulator/actions/set_price", json={"symbol": "HAG", "price": "125.00"})
        assert moved.status_code == 200
        assert moved.json() == {"symbol": "HAG", "price": "125.00"}

        after_chain = (await c.get(f"{API}/api/quote/HAG/option-chain")).json()
        assert after_chain["data"]["lastTrade"] == "$125.00 AS OF Oct 16, 2026"

        reset_resp = await c.post(f"{API}/_emulator/reset")
        assert reset_resp.status_code == 200
        assert (await c.get(f"{API}/api/quote/HAG/option-chain")).json() == before_chain
        assert (await c.get(f"{API}/api/quote/HAG/summary")).json() == before_summary


async def test_mcp_server_tools_via_http(make_client: Any) -> None:
    async with make_client("nasdaq") as c:
        init = await c.post(
            MCP_HOST,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init.status_code == 200
        info = init.json()["result"]["serverInfo"]
        assert info["provider"] == "nasdaq"
        assert info["officialStatus"] == "custom-full"
        assert info["matchesOfficial"] is False

        listed = await c.post(
            f"{API}/_emulator/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert listed.status_code == 200
        tool_names = {t["name"] for t in listed.json()["result"]["tools"]}
        assert {
            "get_option_chain",
            "get_quote_summary",
            "get_short_interest",
            "get_earnings_calendar",
            "get_company_financials",
            "screen_stocks",
            "get_symbol_directory",
        } <= tool_names

        chain_call = await c.post(
            MCP_HOST,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_option_chain", "arguments": {"symbol": "HAG"}},
            },
        )
        assert chain_call.status_code == 200
        chain_result = chain_call.json()["result"]
        assert chain_result["isError"] is False
        payload = json.loads(chain_result["content"][0]["text"])
        assert payload["data"]["lastTrade"] == "$100.00 AS OF Oct 16, 2026"

        dir_call = await c.post(
            MCP_HOST,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_symbol_directory", "arguments": {"directory": "nasdaqlisted"}},
            },
        )
        assert dir_call.status_code == 200
        dir_result = dir_call.json()["result"]
        assert dir_result["isError"] is False
        dir_payload = json.loads(dir_result["content"][0]["text"])
        assert "HAG|Halcyon Advisory Group - Common Stock|" in dir_payload["text"]

        journal = (await c.get(f"{API}/_emulator/requests")).json()["requests"]
        paths = {entry["path"] for entry in journal}
        assert "/api/quote/HAG/option-chain" in paths
        assert "/dynamic/SymDir/nasdaqlisted.txt" in paths
