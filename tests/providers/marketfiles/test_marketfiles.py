"""Tests for the marketfiles provider (Cboe, FINRA Reg SHO, iShares, ApeWisdom) and MCP server."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from io import StringIO

import httpx

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import build_mcp_server


async def test_cboe_symbol_data_csv(make_client) -> None:
    async with make_client("marketfiles") as client:
        resp = await client.get("https://www.cboe.com/us/options/market_statistics/symbol_data/csv/")
        assert resp.status_code == 200
        assert "text/csv" in resp.headers["content-type"]

        last_mod = parsedate_to_datetime(resp.headers["last-modified"])
        assert last_mod.date().isoformat() == "2026-10-16"
        assert last_mod.weekday() < 5

        lines = resp.text.splitlines()
        assert lines[0] == "Symbol,Call/Put,Volume"

        rows = list(csv.DictReader(StringIO(resp.text)))
        symbols = {r["Symbol"] for r in rows}
        assert "HAG" in symbols
        assert "HAG001" in symbols
        assert len(rows) == 2 * (len(client.hub.world.clients) + 1)
        assert {r["Call/Put"] for r in rows} == {"C", "P"}
        assert all(int(r["Volume"]) > 0 for r in rows)


async def test_finra_regsho_daily_and_validation(make_client) -> None:
    async with make_client("marketfiles") as client:
        ok = await client.get("https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261016.txt")
        assert ok.status_code == 200
        assert "text/plain" in ok.headers["content-type"]
        last_mod = parsedate_to_datetime(ok.headers["last-modified"])
        assert last_mod.date().isoformat() == "2026-10-16"

        lines = ok.text.splitlines()
        assert lines[0] == "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"
        rows = [line.split("|") for line in lines[1:]]
        assert len(rows) == len(client.hub.world.clients) + 1
        by_sym = {r[1]: r for r in rows}
        assert "HAG" in by_sym and "HAG001" in by_sym
        for date_str, _sym, sv, sev, tv, market in rows:
            assert date_str == "20261016"
            assert 0 <= int(sev) <= int(sv) <= int(tv)
            assert int(tv) > 0
            assert market

        # Prior weekday works deterministically and differs from anchor day.
        prev = await client.get("https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261015.txt")
        assert prev.status_code == 200
        assert prev.text != ok.text
        prev_again = await client.get("https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261015.txt")
        assert prev_again.text == prev.text

        # Weekend, future date, invalid date, and wrong filename return 404.
        for bad in (
            "CNMSshvol20261017.txt",
            "CNMSshvol20261019.txt",
            "CNMSshvol20260230.txt",
            "badname.txt",
        ):
            r = await client.get(f"https://cdn.finra.org/equity/regsho/daily/{bad}")
            assert r.status_code == 404


async def test_ishares_holdings_csv(make_client) -> None:
    async with make_client("marketfiles") as client:
        path = "/us/products/239594/ishares-msci-acwi-ex-u-s-etf/latest-holdings.csv"
        resp = await client.get(f"https://www.ishares.com{path}")
        assert resp.status_code == 200
        assert "text/csv" in resp.headers["content-type"]

        lines = resp.text.splitlines()
        assert lines[0] == "iShares MSCI ACWI ex U.S. ETF"
        assert lines[1] == 'Holdings as of,"Oct 16, 2026"'
        parsed_as_of = datetime.strptime(lines[1].split(",", 1)[1].strip('"'), "%b %d, %Y").date()
        assert parsed_as_of.isoformat() == "2026-10-16"

        rows = list(csv.DictReader(StringIO("\n".join(lines[2:]))))
        assert len(rows) == len(client.hub.world.clients) + 1

        by_ticker = {r["Ticker"]: r for r in rows}
        assert by_ticker["HAG"]["Name"] == client.hub.world.org.name
        assert Decimal(by_ticker["HAG"]["Price"]) == Decimal("100.00")
        assert Decimal(by_ticker["HAG001"]["Price"]) == Decimal("102.50")

        total_weight = sum((Decimal(r["Weight (%)"]) for r in rows), Decimal("0.00"))
        assert total_weight == Decimal("100.00")
        for r in rows:
            assert r["Asset Class"] == "Equity"
            assert r["Exchange"] == "London Stock Exchange"
            assert r["Location"]
            assert r["Market Currency"] == "USD"
            assert Decimal(r["Market Value"]) == Decimal(r["Quantity"]) * Decimal(r["Price"])


async def test_apewisdom_pagination_and_boards(make_client) -> None:
    async with make_client("marketfiles") as client:
        r1 = await client.get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/1")
        assert r1.status_code == 200
        d1 = r1.json()
        expected_total = len(client.hub.world.clients) + 1
        expected_pages = (expected_total + 9) // 10
        assert d1["current_page"] == 1
        assert d1["count"] == expected_total
        assert d1["pages"] == expected_pages
        assert len(d1["results"]) == 10

        expected_keys = {
            "rank",
            "ticker",
            "name",
            "mentions",
            "upvotes",
            "rank_24h_ago",
            "mentions_24h_ago",
        }
        seen: list[str] = []
        for page in range(1, d1["pages"] + 1):
            rp = await client.get(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}")
            assert rp.status_code == 200
            dp = rp.json()
            assert dp["current_page"] == page
            for item in dp["results"]:
                assert expected_keys <= set(item)
                seen.append(item["ticker"])
        assert len(seen) == expected_total
        assert len(set(seen)) == expected_total
        assert "HAG" in seen and "HAG001" in seen

        tail = await client.get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/99")
        assert tail.status_code == 200
        assert tail.json()["results"] == []

        wsb = await client.get("https://apewisdom.io/api/v1.0/filter/wallstreetbets/page/1")
        assert wsb.status_code == 200
        assert wsb.json()["count"] == expected_total

        missing_board = await client.get("https://apewisdom.io/api/v1.0/filter/unknown-board/page/1")
        assert missing_board.status_code == 404
        bad_page = await client.get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/0")
        assert bad_page.status_code == 400


async def test_weekend_anchor_rolls_back_to_weekday() -> None:
    hub = EmulatorHub(providers=["marketfiles"], anchor="2026-10-18")  # Sunday

    async with httpx.AsyncClient(transport=hub.async_transport(), timeout=30) as client:
        cboe = await client.get("https://www.cboe.com/us/options/market_statistics/symbol_data/csv/")
        assert cboe.status_code == 200
        assert parsedate_to_datetime(cboe.headers["last-modified"]).date().isoformat() == "2026-10-16"

        ishares = await client.get(
            "https://www.ishares.com/us/products/239594/ishares-msci-acwi-ex-u-s-etf/latest-holdings.csv"
        )
        assert ishares.status_code == 200
        assert ishares.text.splitlines()[1] == 'Holdings as of,"Oct 16, 2026"'

        finra_fri = await client.get("https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261016.txt")
        assert finra_fri.status_code == 200
        finra_sun = await client.get("https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261018.txt")
        assert finra_sun.status_code == 404


async def test_reset_restores_mutated_state(make_client) -> None:
    async with make_client("marketfiles") as client:
        original = await client.get("https://www.cboe.com/us/options/market_statistics/symbol_data/csv/")
        assert original.status_code == 200

        rec_resp = await client.get("https://www.cboe.com/_emulator/state/securities?id=HAG")
        assert rec_resp.status_code == 200
        rec = rec_resp.json()
        rec["options_volume"] = 999999
        put = await client.put("https://www.cboe.com/_emulator/state/securities", json=rec)
        assert put.status_code == 200

        mutated = await client.get("https://www.cboe.com/us/options/market_statistics/symbol_data/csv/")
        rows = csv.DictReader(StringIO(mutated.text))
        assert sum(int(row["Volume"]) for row in rows if row["Symbol"] == "HAG") == 999999

        reset = await client.post("https://www.cboe.com/_emulator/reset")
        assert reset.status_code == 200
        restored = await client.get("https://www.cboe.com/us/options/market_statistics/symbol_data/csv/")
        assert restored.text == original.text


async def test_mcp_server_tools_via_http(make_hub) -> None:
    hub = make_hub("marketfiles")
    ctx = hub.context("marketfiles")
    server = build_mcp_server("marketfiles", hub, ctx)
    try:
        init = await server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init is not None
        assert init["result"]["serverInfo"]["officialStatus"] == "custom-full"

        listed = await server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed is not None
        names = {t["name"] for t in listed["result"]["tools"]}
        assert names == {
            "symbol_volumes",
            "get_cboe_symbol_data",
            "get_finra_short_volume",
            "get_ishares_holdings",
            "get_apewisdom_filter",
        }

        cboe_res = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_cboe_symbol_data", "arguments": {}},
            }
        )
        assert cboe_res is not None and not cboe_res["result"]["isError"]
        cboe_payload = json.loads(cboe_res["result"]["content"][0]["text"])
        assert cboe_payload["text"].startswith("Symbol,Call/Put,Volume\n")

        finra_res = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_finra_short_volume", "arguments": {"date": "2026-10-16"}},
            }
        )
        assert finra_res is not None and not finra_res["result"]["isError"]
        finra_payload = json.loads(finra_res["result"]["content"][0]["text"])
        assert finra_payload["date"] == "20261016"
        assert "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market" in finra_payload["text"]

        ishares_res = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_ishares_holdings", "arguments": {}},
            }
        )
        assert ishares_res is not None and not ishares_res["result"]["isError"]
        ishares_payload = json.loads(ishares_res["result"]["content"][0]["text"])
        assert ishares_payload["text"].startswith("iShares MSCI ACWI ex U.S. ETF\n")

        ape_res = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "get_apewisdom_filter", "arguments": {"board": "all-stocks", "page": 1}},
            }
        )
        assert ape_res is not None and not ape_res["result"]["isError"]
        ape_payload = json.loads(ape_res["result"]["content"][0]["text"])
        assert ape_payload["current_page"] == 1
        assert ape_payload["count"] == len(hub.world.clients) + 1
    finally:
        await server.aclose()
