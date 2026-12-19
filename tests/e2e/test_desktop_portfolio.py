"""Exercise the desktop gateway and the market readers used by the portfolio collector."""

from __future__ import annotations

import asyncio
import csv
import json
import runpy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from emulators.core.clock import Clock
from emulators.core.hub import EmulatorHub
from emulators.core.profiles import PROFILES


async def test_launcher_and_desktop_routes() -> None:
    for selection in (["@desktop"], ["lis"], ["questrade"]):
        hub = EmulatorHub(providers=selection, anchor="2026-10-16")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=hub.gateway), base_url="http://localhost:44080"
        ) as client:
            launcher = await client.get("/_emulator/desktop")
            assert launcher.status_code == 200
            names = [n for n in PROFILES["desktop"] if n in hub.providers]
            assert f"const enabled = {json.dumps(names)};" in launcher.text
            assert "/_emulator/desktop" in (await client.get("/_emulator/ui")).text
            for name in names:
                response = await client.get(f"/{name}/ui")
                assert response.status_code == 200
                assert "text/html" in response.headers["content-type"]


async def test_market_data_reconciles_across_collectors() -> None:
    hub = EmulatorHub(profiles=["portfolio"], anchor="2026-10-16")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.gateway)) as c:
        cboe = await c.get("https://www.cboe.com/us/options/market_statistics/symbol_data/csv/")
        assert cboe.content.startswith(b"Symbol,Call/Put")
        assert any(row["Symbol"] == "HAG" for row in csv.DictReader(cboe.text.splitlines()))
        yahoo = "https://query1.finance.yahoo.com/v8/finance/chart/"
        for ticker, ccy in [("HAG", "USD"), ("HAG.L", "USD"), ("HAG.TO", "CAD")]:
            chart = (await c.get(yahoo + ticker + "?interval=1d&range=5y")).json()["chart"]["result"][0]
            assert chart["meta"]["currency"] == ccy
            assert chart["meta"]["symbol"] == ticker
            assert len(chart["timestamp"]) == len(chart["indicators"]["adjclose"][0]["adjclose"]) > 1200
            assert chart["indicators"]["quote"][0]["close"][-1] == (135 if ccy == "CAD" else 100)
        chain = (
            await c.get(
                "https://api.nasdaq.com/api/quote/HAG/option-chain",
                params={
                    "assetclass": "stocks",
                    "fromdate": "2026-10-30",
                    "todate": "2027-01-17",
                    "limit": 5000,
                },
            )
        ).json()["data"]
        assert "$100" in chain["lastTrade"] and "AS OF OCT 16, 2026" in chain["lastTrade"].upper()
        assert len(chain["table"]["rows"]) >= int(chain["totalRecord"]) > 0

        async def call(provider: str, name: str, **arguments: Any) -> Any:
            result = (
                await c.post(
                    f"http://localhost:44080/{provider}/_emulator/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                )
            ).json()["result"]
            assert not result["isError"], result
            return json.loads(result["content"][0]["text"])

        series = await call("questrade", "get_option_chain", symbol_id=800000)
        pair = series["options"][0]["chainPerRoot"][0]["chainPerStrikePrice"][0]
        contract_ids = [pair["callSymbolId"], pair["putSymbolId"]]
        quotes = await call("questrade", "get_option_quotes", ids=contract_ids)
        assert [q["symbolId"] for q in quotes["quotes"]] == contract_ids
        assert (await call("macrodata", "bill_spread"))[-1]["date"] == "2026-10-16"
        assert (await call("marketfiles", "symbol_volumes", symbol="HAG"))["short_sales"]
        assert (await call("predictionmarkets", "market_overview"))["kalshi_kxfed"]
        assert (await call("yahoofinance", "get_market_overview"))["^VIX"]
        assert await call("yahoofinance", "get_corporate_actions", symbol="HAG")
        assert (await call("eodhd", "get_latest_close", symbol="HAG.US"))["close"] == 100


async def test_portfolio_credentials_stay_out_of_journal() -> None:
    hub = EmulatorHub(providers=["eodhd", "alpaca"], anchor="2026-10-16")
    async with httpx.AsyncClient(transport=hub.async_transport()) as c:
        token = (await c.post("https://eodhd.com/_emulator/tokens", json={})).json()["access_token"]
        response = await c.get(f"https://eodhd.com/api/eod/HAG.US?fmt=json&api%5Ftoken={token}")
        assert response.status_code == 200
        assert hub.context("eodhd").journal.entries()[-1]["query"] == "fmt=json&api%5Ftoken=<redacted>"
        keys = {"apca-api-key-id": "PK-TEST-p001", "apca-api-secret-key": "paper-secret-p001"}
        response = await c.get("https://data.alpaca.markets/v1beta1/options/snapshots/HAG", headers=keys)
        assert response.status_code == 200
        entry = hub.context("alpaca").journal.entries()[-1]
        assert all(entry["headers"][header] == "<redacted>" for header in keys)


async def test_broker_grant_journal_and_empty_portfolio() -> None:
    hub = EmulatorHub(providers=["questrade", "alpaca"], seed_mode="empty")
    async with httpx.AsyncClient(transport=hub.async_transport()) as c:
        await c.get(
            "https://login.questrade.com/oauth2/token?grant_type=refresh_token&refresh_token=local-marker"
        )
        await c.post("https://login.questrade.com/oauth2/revoke", data={"token": "local-marker"})
        # A fault drains the body even for paths that would otherwise miss a route.
        rules = await c.post(
            "https://login.questrade.com/_emulator/faults",
            json={"path": "token$", "status": 503, "times": 2},
        )
        assert rules.is_success
        for path in ("OAuth2//token", "oauth2/%2E/token"):
            response = await c.post(
                f"https://login.questrade.com/{path}", data={"refresh_token": "local-marker"}
            )
            assert response.status_code == 503
            assert hub.context("questrade").journal.entries()[-1]["body"] == "<redacted>"
        await c.post(
            "https://api.alpaca.markets/oauth/token",
            data={"client_secret": "local-marker", "code": "local-marker"},
        )
        for name in ("alpaca", "questrade"):
            entries = hub.context(name).journal.entries()
            assert entries and "local-marker" not in json.dumps(entries)
        token = hub.context("questrade").tokens.issue_access(client_id="empty", user_id="p001").token
        response = await c.get(
            "https://api01.iq.questrade.com/v1/accounts", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.json() == {"accounts": [], "userId": 510000}


async def test_deribit_freshness_uses_controlled_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_CRYPTOMARKETS_LIVE_QUOTES", "1")
    now = datetime(2026, 10, 17, 12, 15, tzinfo=UTC)
    hub = EmulatorHub(providers=["cryptomarkets"], clock=Clock(now))
    async with httpx.AsyncClient(
        transport=hub.async_transport(), base_url="https://www.deribit.com/api/v2/public/"
    ) as c:
        books = (await c.get("get_book_summary_by_currency?currency=BTC&kind=option")).json()
        index = (await c.get("get_index_price?index_name=btc_usd")).json()
        assert books["result"][0]["creation_timestamp"] == int(now.timestamp() * 1000)
        assert index["usOut"] // 1000 == books["result"][0]["creation_timestamp"]


@pytest.mark.parametrize("disconnect_ms", [0, 120])
async def test_rdp_delay_preserves_bytes_and_disconnects(disconnect_ms: int) -> None:
    relay_type = runpy.run_path(str(Path(__file__).parents[2] / "docker/rdp/relay.py"))["Relay"]
    payload = bytes(range(256)) * 900

    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(echo, "127.0.0.1", 0) as backend:
        relay = relay_type(15, 2, disconnect_ms, port=backend.sockets[0].getsockname()[1])
        async with await asyncio.start_server(relay.handle, "127.0.0.1", 0) as proxy:
            async with asyncio.timeout(5):
                reader, writer = await asyncio.open_connection("127.0.0.1", proxy.sockets[0].getsockname()[1])
                if not disconnect_ms:
                    start = asyncio.get_running_loop().time()
                    writer.write(payload)
                    await writer.drain()
                    assert await reader.readexactly(len(payload)) == payload
                    assert asyncio.get_running_loop().time() - start >= 0.020
                    relay.disconnect()
                assert await reader.read() == b""
                writer.close()
                await writer.wait_closed()
