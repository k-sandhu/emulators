from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from emulators.core.hub import EmulatorHub

BINANCE = "https://api.binance.com"
BINANCE_DATA = "https://data-api.binance.vision"
DERIBIT = "https://www.deribit.com"
DAY_MS = 86_400_000


async def test_binance_exchange_info_klines_and_agg_trades(make_client: Any) -> None:
    async with make_client("cryptomarkets") as c:
        info = await c.get(
            BINANCE + "/api/v3/exchangeInfo",
            params={"permissions": "SPOT", "showPermissionSets": "false"},
        )
        assert info.status_code == 200
        body = info.json()
        assert body["timezone"] == "UTC"
        symbols = {s["symbol"]: s for s in body["symbols"]}
        assert {"BTCUSDT", "ETHUSDT", "HAGUSDT", "HAG001USDT"}.issubset(symbols)
        assert "permissionSets" not in symbols["BTCUSDT"]
        assert symbols["BTCUSDT"]["permissions"] == ["SPOT"]

        mirror = await c.get(
            BINANCE_DATA + "/api/v3/exchangeInfo",
            params={"symbols": '["BTCUSDT","ETHUSDT"]'},
        )
        assert mirror.status_code == 200
        assert [s["symbol"] for s in mirror.json()["symbols"]] == ["BTCUSDT", "ETHUSDT"]
        assert mirror.json()["symbols"][0]["permissionSets"] == [["SPOT"]]

        hag = await c.get(
            BINANCE + "/api/v3/klines",
            params={"symbol": "HAGUSDT", "interval": "1d", "limit": 2},
        )
        hag1 = await c.get(
            BINANCE + "/api/v3/klines",
            params={"symbol": "HAG001USDT", "interval": "1d", "limit": 2},
        )
        assert hag.json()[-1][4] == "100.00000000"
        assert hag1.json()[-1][4] == "102.50000000"

        klines_resp = await c.get(
            BINANCE_DATA + "/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1d", "limit": 10},
        )
        klines = klines_resp.json()
        assert len(klines) == 10
        anchor_open_ms = int(datetime(2026, 10, 16, tzinfo=UTC).timestamp() * 1000)
        assert klines[-1][0] == anchor_open_ms
        assert klines[-1][6] == anchor_open_ms + DAY_MS - 1
        for bar in klines:
            assert len(bar) == 12
            op, hi, lo, cl = (Decimal(bar[i]) for i in (1, 2, 3, 4))
            assert Decimal(0) < lo <= op <= hi and lo <= cl <= hi

        older_resp = await c.get(
            BINANCE + "/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1d", "limit": 5, "endTime": klines[0][0] - 1},
        )
        older = older_resp.json()
        assert len(older) == 5
        assert older[-1][0] == klines[0][0] - DAY_MS

        trades_resp = await c.get(BINANCE + "/api/v3/aggTrades", params={"symbol": "ETHUSDT", "limit": 8})
        trades = trades_resp.json()
        assert len(trades) == 8
        assert all({"a", "p", "q", "f", "l", "T", "m", "M"}.issubset(t) for t in trades)
        assert [t["a"] for t in trades] == sorted(t["a"] for t in trades)
        assert all(t["l"] >= t["f"] for t in trades)

        next_resp = await c.get(
            BINANCE + "/api/v3/aggTrades",
            params={"symbol": "ETHUSDT", "fromId": trades[0]["a"], "limit": 4},
        )
        assert [t["a"] for t in next_resp.json()] == [t["a"] for t in trades[:4]]

        bad_sym = await c.get(BINANCE + "/api/v3/klines", params={"symbol": "NOPEUSDT", "interval": "1d"})
        assert bad_sym.status_code == 400 and bad_sym.json()["code"] == -1121
        bad_int = await c.get(BINANCE + "/api/v3/klines", params={"symbol": "BTCUSDT", "interval": "99y"})
        assert bad_int.status_code == 400 and bad_int.json()["code"] == -1120


async def test_deribit_options_books_and_index(make_client: Any) -> None:
    async with make_client("cryptomarkets") as c:
        for coin in ("BTC", "ETH"):
            idx_name = f"{coin.lower()}_usd"
            idx_resp = await c.get(
                DERIBIT + "/api/v2/public/get_index_price", params={"index_name": idx_name}
            )
            assert idx_resp.status_code == 200
            idx_env = idx_resp.json()
            assert idx_env["jsonrpc"] == "2.0" and idx_env["testnet"] is False
            assert isinstance(idx_env["usOut"], int) and idx_env["usOut"] > 10**15
            index_price = idx_env["result"]["index_price"]
            assert index_price > 0

            spot_resp = await c.get(
                BINANCE + "/api/v3/klines",
                params={"symbol": f"{coin}USDT", "interval": "1d", "limit": 1},
            )
            assert Decimal(spot_resp.json()[0][4]) == Decimal(str(index_price))

            inst_resp = await c.get(
                DERIBIT + "/api/v2/public/get_instruments",
                params={"currency": coin, "kind": "option", "expired": "false"},
            )
            assert inst_resp.status_code == 200
            inst_env = inst_resp.json()
            assert inst_env["testnet"] is False and isinstance(inst_env["usOut"], int)
            instruments = inst_env["result"]
            assert len(instruments) == 20

            book_resp = await c.get(
                DERIBIT + "/api/v2/public/get_book_summary_by_currency",
                params={"currency": coin, "kind": "option"},
            )
            assert book_resp.status_code == 200
            books = book_resp.json()["result"]
            assert {b["instrument_name"] for b in books} == {i["instrument_name"] for i in instruments}

            pairs: dict[tuple[int, float], set[str]] = {}
            expiries: set[int] = set()
            for row in instruments:
                assert row["base_currency"] == coin and row["quote_currency"] == coin
                assert row["settlement_currency"] == coin and row["counter_currency"] == "USD"
                assert row["is_active"] is True and row["state"] == "open"
                assert row["kind"] == "option" and row["instrument_type"] == "reversed"
                assert row["price_index"] == idx_name and row["contract_size"] == 1
                assert row["min_trade_amount"] > 0 and row["strike"] > 0
                assert row["option_type"] in ("call", "put")
                expiries.add(row["expiration_timestamp"])
                pairs.setdefault((row["expiration_timestamp"], row["strike"]), set()).add(row["option_type"])
            assert all(opts == {"call", "put"} for opts in pairs.values())

            snap_ms = books[0]["creation_timestamp"]
            assert sorted(expiries) == [snap_ms + 17 * DAY_MS, snap_ms + 70 * DAY_MS]
            for book in books:
                assert book["creation_timestamp"] == snap_ms
                assert 0 < book["bid_price"] < book["ask_price"]
                assert book["underlying_price"] > 0 and book["mark_iv"] > 0
                assert book["volume"] > 0 and book["open_interest"] > 0

        bad = await c.get(DERIBIT + "/api/v2/public/get_index_price", params={"index_name": "doge_usd"})
        assert bad.status_code == 400
        assert bad.json()["testnet"] is False and bad.json()["error"]["code"] == -32602


async def test_weekend_trading_set_price_and_reset(make_client: Any) -> None:
    weekend_hub = EmulatorHub(providers=["cryptomarkets"], anchor="2026-10-18")
    async with httpx.AsyncClient(transport=weekend_hub.async_transport(), timeout=30) as wc:
        bars_resp = await wc.get(
            BINANCE + "/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1d", "limit": 1},
        )
        sunday_ms = int(datetime(2026, 10, 18, tzinfo=UTC).timestamp() * 1000)
        assert bars_resp.json()[0][0] == sunday_ms

    async with make_client("cryptomarkets") as c:
        before_idx_resp = await c.get(
            DERIBIT + "/api/v2/public/get_index_price",
            params={"index_name": "btc_usd"},
        )
        before_idx = before_idx_resp.json()["result"]
        before_book_resp = await c.get(
            DERIBIT + "/api/v2/public/get_book_summary_by_currency",
            params={"currency": "BTC"},
        )
        before_book = before_book_resp.json()["result"]

        upd = await c.post(
            BINANCE + "/_emulator/actions/set_price",
            json={"symbol": "BTCUSDT", "price": "74500.00"},
        )
        assert upd.status_code == 200
        after_idx_resp = await c.get(
            DERIBIT + "/api/v2/public/get_index_price",
            params={"index_name": "btc_usd"},
        )
        assert after_idx_resp.json()["result"]["index_price"] == 74500.0
        after_bar_resp = await c.get(
            BINANCE + "/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1d", "limit": 1},
        )
        assert after_bar_resp.json()[0][4] == "74500.00000000"

        await c.post(BINANCE + "/_emulator/reset")
        restored_idx_resp = await c.get(
            DERIBIT + "/api/v2/public/get_index_price",
            params={"index_name": "btc_usd"},
        )
        restored_book_resp = await c.get(
            DERIBIT + "/api/v2/public/get_book_summary_by_currency",
            params={"currency": "BTC"},
        )
        assert restored_idx_resp.json()["result"] == before_idx
        assert restored_book_resp.json()["result"] == before_book


async def test_mcp_tools_and_resources_via_http(make_client: Any) -> None:
    async with make_client("cryptomarkets") as c:
        mcp_url = BINANCE + "/_emulator/mcp"
        init = await c.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init.status_code == 200
        assert init.json()["result"]["serverInfo"]["name"] == "cryptomarkets-mcp"

        tools_resp = await c.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        names = {t["name"] for t in tools_resp.json()["result"]["tools"]}
        assert {
            "binance_exchange_info",
            "binance_klines",
            "binance_agg_trades",
            "deribit_get_instruments",
            "deribit_get_book_summary",
            "deribit_get_index_price",
        }.issubset(names)

        kline_call = await c.post(
            mcp_url,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "binance_klines", "arguments": {"symbol": "BTCUSDT", "limit": 3}},
            },
        )
        kline_res = kline_call.json()["result"]
        assert kline_res["isError"] is False
        assert len(json.loads(kline_res["content"][0]["text"])) == 3

        idx_call = await c.post(
            mcp_url,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "deribit_get_index_price", "arguments": {"index_name": "eth_usd"}},
            },
        )
        idx_res = idx_call.json()["result"]
        assert idx_res["isError"] is False
        assert json.loads(idx_res["content"][0]["text"])["result"]["index_price"] > 0

        res_read = await c.post(
            mcp_url,
            json={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "resources/read",
                "params": {"uri": "cryptomarkets://market/overview"},
            },
        )
        overview = json.loads(res_read.json()["result"]["contents"][0]["text"])
        assert overview["symbol_count"] >= 2 and overview["btc_usd"]["index_price"] > 0
