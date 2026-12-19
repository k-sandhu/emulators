"""Tests for the EODHD market data emulator and its MCP server."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import build_mcp_server, discover_mcp_specs
from emulators.testing.helpers import bearer, mint

HOST = "https://eodhd.com"
GATEWAY_PREFIX = "http://localhost:44080/eodhd"
BAR_KEYS = {"date", "open", "high", "low", "close", "adjusted_close", "volume"}
BULK_KEYS = BAR_KEYS | {"code", "exchange_short_name"}


def _assert_ohlc(row: dict[str, Any]) -> None:
    assert row["low"] <= row["open"] <= row["high"]
    assert row["low"] <= row["close"] <= row["high"]
    assert row["adjusted_close"] == row["close"]
    assert type(row["volume"]) is int and row["volume"] > 0


async def test_auth_requires_local_query_token(make_client: Any) -> None:
    async with make_client("eodhd") as c:
        for params in (None, {"api_token": ""}, {"api_token": "invalid"}, {"api_token": "demo"}):
            for path in ("/api/eod/HAG.US", "/api/eod-bulk-last-day/US"):
                r = await c.get(HOST + path, params=params)
                assert r.status_code == 401
                assert r.json() == {"message": "Unauthenticated."}

        minted = await mint(c, HOST, app_only=True, expires_in=60)
        # Bearer header without api_token query param must be denied.
        no_param = await c.get(HOST + "/api/eod/HAG.US", headers=bearer(minted))
        assert no_param.status_code == 401

        ok = await c.get(HOST + "/api/eod/HAG.US", params={"api_token": minted})
        assert ok.status_code == 200

        seeded = c.hub.providers["eodhd"].credentials["api_token"]
        assert (await c.get(HOST + "/api/eod/HAG.US", params={"api_token": seeded})).status_code == 200

        c.hub.clock.advance(timedelta(seconds=61))
        expired = await c.get(HOST + "/api/eod/HAG.US", params={"api_token": minted})
        assert expired.status_code == 401


async def test_eod_symbols_pricing_dates_and_validation(make_client: Any) -> None:
    async with make_client("eodhd") as c:
        token = await mint(c, HOST, app_only=True)
        expected = {
            "HAG.US": 100.0,
            "HAG.TO": 135.0,
            "HAG.LSE": 79.0,
            "HAG001.US": 102.5,
            "HAG001.TO": 138.38,
            "hag001.us": 102.5,
        }
        for symbol, close in expected.items():
            r = await c.get(
                f"{HOST}/api/eod/{symbol}",
                params={
                    "api_token": token,
                    "fmt": "json",
                    "period": "d",
                    "order": "a",
                    "from": "2026-10-12",
                    "to": "2026-10-16",
                },
            )
            assert r.status_code == 200
            rows = r.json()
            assert [row["date"] for row in rows] == [
                "2026-10-12",
                "2026-10-13",
                "2026-10-14",
                "2026-10-15",
                "2026-10-16",
            ]
            for row in rows:
                assert set(row) == BAR_KEYS
                _assert_ohlc(row)
            assert rows[-1]["close"] == close

        desc = await c.get(
            HOST + "/api/eod/HAG.US",
            params={"api_token": token, "order": "d", "from": "2026-10-12", "to": "2026-10-16"},
        )
        assert desc.status_code == 200
        assert desc.json()[0]["date"] == "2026-10-16"

        default_rows = (await c.get(HOST + "/api/eod/HAG.US", params={"api_token": token})).json()
        assert len(default_rows) == 100
        assert default_rows[-1]["date"] == "2026-10-16"

        # Weekend-only, reversed range, and future dates return empty lists.
        for params in (
            {"from": "2026-10-17", "to": "2026-10-18"},
            {"from": "2026-10-16", "to": "2026-10-12"},
            {"from": "2026-10-19", "to": "2026-10-20"},
        ):
            empty = await c.get(HOST + "/api/eod/HAG.US", params={"api_token": token, **params})
            assert empty.status_code == 200 and empty.json() == []

        # End date beyond anchor clamps to anchor.
        clamped = await c.get(
            HOST + "/api/eod/HAG.US",
            params={"api_token": token, "from": "2026-10-15", "to": "2026-10-20"},
        )
        assert [row["date"] for row in clamped.json()] == ["2026-10-15", "2026-10-16"]

        # Validation and read-only checks.
        assert (await c.get(HOST + "/api/eod/UNKNOWN.US", params={"api_token": token})).status_code == 404
        for bad in (
            {"fmt": "csv"},
            {"period": "w"},
            {"order": "z"},
            {"from": "20261016"},
            {"to": "2026-02-30"},
            {"from": "2010-01-01", "to": "2026-10-16"},
        ):
            resp = await c.get(HOST + "/api/eod/HAG.US", params={"api_token": token, **bad})
            assert resp.status_code == 400 and "message" in resp.json()

        assert (await c.post(HOST + "/api/eod/HAG.US", params={"api_token": token})).status_code == 405


async def test_bulk_last_day_markets_and_weekend_anchor_rollback() -> None:
    for anchor in ("2026-10-17", "2026-10-18"):  # Saturday and Sunday roll back to Friday 2026-10-16.
        hub = EmulatorHub(providers=["eodhd"], anchor=anchor)
        async with httpx.AsyncClient(transport=hub.async_transport()) as c:
            token = await mint(c, HOST, app_only=True)
            expected_count = 1 + len(hub.world.clients)
            for market, expected_hag in (("US", 100.0), ("TO", 135.0), ("LSE", 79.0)):
                r = await c.get(
                    f"{HOST}/api/eod-bulk-last-day/{market}",
                    params={"api_token": token, "fmt": "json", "date": "2026-10-16"},
                )
                assert r.status_code == 200
                rows = r.json()
                assert len(rows) == expected_count
                by_code = {row["code"]: row for row in rows}
                assert set(by_code["HAG"]) == BULK_KEYS
                assert by_code["HAG"]["exchange_short_name"] == market
                assert by_code["HAG"]["date"] == "2026-10-16"
                assert by_code["HAG"]["close"] == expected_hag
                _assert_ohlc(by_code["HAG"])

                single = (
                    await c.get(
                        f"{HOST}/api/eod/HAG.{market}",
                        params={"api_token": token, "from": "2026-10-16", "to": "2026-10-16"},
                    )
                ).json()[0]
                assert {k: by_code["HAG"][k] for k in BAR_KEYS} == single

            # Default date rolls back from weekend anchor to Friday.
            default_bulk = (
                await c.get(HOST + "/api/eod-bulk-last-day/US", params={"api_token": token})
            ).json()
            assert default_bulk[0]["date"] == "2026-10-16"

            # Weekend and future dates return empty arrays.
            for day in ("2026-10-17", "2026-10-19"):
                empty = await c.get(
                    HOST + "/api/eod-bulk-last-day/US",
                    params={"api_token": token, "date": day},
                )
                assert empty.status_code == 200 and empty.json() == []

            assert (
                await c.get(HOST + "/api/eod-bulk-last-day/NOPE", params={"api_token": token})
            ).status_code == 404
            assert (
                await c.get(HOST + "/api/eod-bulk-last-day/US", params={"api_token": token, "fmt": "csv"})
            ).status_code == 400
            assert (
                await c.get(HOST + "/api/eod-bulk-last-day/US", params={"api_token": token, "date": "bad"})
            ).status_code == 400


async def test_determinism_gateway_prefix_and_reset(make_client: Any) -> None:
    hub_a = EmulatorHub(providers=["eodhd"], anchor="2026-10-16", seed="eodhd-det")
    hub_b = EmulatorHub(providers=["eodhd"], anchor="2026-10-16", seed="eodhd-det")
    async with (
        httpx.AsyncClient(transport=hub_a.async_transport()) as ca,
        httpx.AsyncClient(transport=hub_b.async_transport()) as cb,
    ):
        ta = await mint(ca, HOST, app_only=True)
        tb = await mint(cb, HOST, app_only=True)
        pa = (await ca.get(HOST + "/api/eod-bulk-last-day/US", params={"api_token": ta})).json()
        pb = (await cb.get(HOST + "/api/eod-bulk-last-day/US", params={"api_token": tb})).json()
        assert pa == pb

    async with make_client("eodhd") as c:
        token = await mint(c, HOST, app_only=True)
        expected = (await c.get(HOST + "/api/eod-bulk-last-day/TO", params={"api_token": token})).json()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.hub.gateway)) as gw:
            via_prefix = await gw.get(
                GATEWAY_PREFIX + "/api/eod-bulk-last-day/TO",
                params={"api_token": token},
            )
            assert via_prefix.status_code == 200 and via_prefix.json() == expected
            via_host = await gw.get(HOST + "/api/eod-bulk-last-day/TO", params={"api_token": token})
            assert via_host.status_code == 200 and via_host.json() == expected

        # Active fault rule and minted token are cleared on reset.
        await c.post(HOST + "/_emulator/faults", json={"status": 503, "path": r"^/api/eod/", "times": None})
        assert (await c.get(HOST + "/api/eod/HAG.US", params={"api_token": token})).status_code == 503
        assert (await c.post(HOST + "/_emulator/reset")).status_code == 200
        assert (await c.get(HOST + "/api/eod/HAG.US", params={"api_token": token})).status_code == 401
        fresh = await mint(c, HOST, app_only=True)
        assert (await c.get(HOST + "/api/eod/HAG.US", params={"api_token": fresh})).status_code == 200


async def test_mcp_server_tools_call_http_api(make_client: Any) -> None:
    specs = discover_mcp_specs()
    spec = specs["eodhd"]
    assert spec.matches_official is False
    assert spec.official_status == "custom-full"
    assert len(spec.tools) >= 5

    async with make_client("eodhd") as c:
        server = build_mcp_server("eodhd", c.hub, c.hub.context("eodhd"))
        try:

            async def call(name: str, arguments: dict[str, Any]) -> Any:
                reply = await server.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    }
                )
                assert reply is not None and "result" in reply
                assert reply["result"]["isError"] is False
                return json.loads(reply["result"]["content"][0]["text"])

            latest = await call("get_latest_close", {"symbol": "HAG.US"})
            assert latest["close"] == 100.0 and latest["date"] == "2026-10-16"

            compared = await call("compare_listings", {"code": "HAG", "date": "2026-10-16"})
            assert compared["listings"]["US"]["close"] == 100.0
            assert compared["listings"]["TO"]["close"] == 135.0
            assert compared["listings"]["LSE"]["close"] == 79.0

            summary = await call("summarize_market", {"market": "US", "date": "2026-10-16"})
            assert summary["count"] == 1 + len(c.hub.world.clients)
            assert summary["min_close"]["code"] == "HAG"

            period = await call(
                "get_period_summary",
                {"symbol": "HAG001.US", "from_date": "2026-10-12", "to_date": "2026-10-16"},
            )
            assert period["trading_days"] == 5 and period["end_close"] == 102.5

            bulk = await call("get_bulk_eod", {"market": "TO", "date": "2026-10-16"})
            assert bulk[0]["code"] == "HAG" and bulk[0]["exchange_short_name"] == "TO"

            hist = await call(
                "get_eod_history",
                {"symbol": "HAG.US", "from_date": "2026-10-15", "to_date": "2026-10-16", "order": "a"},
            )
            assert [row["date"] for row in hist] == ["2026-10-15", "2026-10-16"]

            journal_paths = [entry["path"] for entry in c.hub.context("eodhd").journal.entries()]
            assert "/api/eod/HAG.US" in journal_paths
            assert "/api/eod-bulk-last-day/US" in journal_paths
        finally:
            await server.aclose()
