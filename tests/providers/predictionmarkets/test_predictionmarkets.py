"""Tests for the predictionmarkets provider (Polymarket Gamma and Kalshi Trade API v2)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import build_mcp_server, get_mcp_spec

POLY_BASE = "https://gamma-api.polymarket.com"
KALSHI_BASE = "https://external-api.kalshi.com"
POLY_FIELDS = {
    "active",
    "closed",
    "acceptingOrders",
    "outcomes",
    "outcomePrices",
    "bestBid",
    "bestAsk",
    "endDate",
    "id",
    "question",
    "slug",
    "events",
    "volume24hr",
    "volumeNum",
    "liquidityNum",
    "updatedAt",
}
KALSHI_FIELDS = {
    "ticker",
    "title",
    "event_ticker",
    "close_time",
    "yes_bid_dollars",
    "yes_ask_dollars",
    "last_price_dollars",
    "volume_fp",
    "volume_24h_fp",
    "liquidity_dollars",
    "rules_primary",
    "updated_time",
}


async def test_provider_metadata(make_hub: Any) -> None:
    hub: EmulatorHub = make_hub("predictionmarkets")
    provider = hub.providers["predictionmarkets"]
    assert provider.name == "predictionmarkets"
    assert provider.default_port == 44178
    assert set(provider.hosts) == {"gamma-api.polymarket.com", "external-api.kalshi.com"}


async def test_polymarket_list_filter_sort_paging_and_detail(make_client: Any) -> None:
    async with make_client("predictionmarkets") as client:
        resp = await client.get(
            f"{POLY_BASE}/markets",
            params={
                "tag_id": "604",
                "closed": "false",
                "active": "true",
                "order": "volume24hr",
                "ascending": "false",
                "limit": 100,
                "offset": 0,
            },
        )
        assert resp.status_code == 200
        rows = resp.json()
        assert isinstance(rows, list)
        assert len(rows) >= 27
        volumes = [r["volume24hr"] for r in rows]
        assert volumes == sorted(volumes, reverse=True)

        for row in rows:
            assert POLY_FIELDS.issubset(row)
            assert row["active"] is True
            assert row["closed"] is False
            assert row["acceptingOrders"] is True
            assert isinstance(row["outcomes"], str)
            assert isinstance(row["outcomePrices"], str)
            outcomes = json.loads(row["outcomes"])
            prices = [Decimal(p) for p in json.loads(row["outcomePrices"])]
            assert outcomes == ["Yes", "No"]
            assert len(prices) == 2
            assert sum(prices) == Decimal("1.00")
            assert row["bestBid"] < row["bestAsk"]
            assert row["volumeNum"] >= row["volume24hr"]
            assert row["events"]
            assert any(t["id"] == "604" for ev in row["events"] for t in ev["tags"])

        questions = "\n".join(r["question"] for r in rows)
        assert "Halcyon Advisory Group (HAG) trade above USD $100.00" in questions
        assert "(HAG001) trade above USD $102.50" in questions

        # Ascending sort reverses ordering.
        asc = (
            await client.get(
                f"{POLY_BASE}/markets",
                params={
                    "tag_id": "604",
                    "closed": "false",
                    "active": "true",
                    "order": "volume24hr",
                    "ascending": "true",
                    "limit": 100,
                    "offset": 0,
                },
            )
        ).json()
        assert [r["id"] for r in asc] == [r["id"] for r in reversed(rows)]

        # Offset/limit paging returns disjoint slices.
        page1 = (
            await client.get(
                f"{POLY_BASE}/markets",
                params={"tag_id": "604", "order": "volume24hr", "limit": 5, "offset": 0},
            )
        ).json()
        page2 = (
            await client.get(
                f"{POLY_BASE}/markets",
                params={"tag_id": "604", "order": "volume24hr", "limit": 5, "offset": 5},
            )
        ).json()
        assert len(page1) == 5
        assert len(page2) == 5
        assert not ({r["id"] for r in page1} & {r["id"] for r in page2})

        # Unfiltered includes closed market and other tag market.
        all_rows = (await client.get(f"{POLY_BASE}/markets")).json()
        assert any(r["closed"] is True for r in all_rows)
        assert len(all_rows) == len(rows) + 2

        # Detail endpoint and vendor-shaped errors.
        first_id = rows[0]["id"]
        detail = await client.get(f"{POLY_BASE}/markets/{first_id}")
        assert detail.status_code == 200
        assert detail.json()["id"] == first_id

        missing = await client.get(f"{POLY_BASE}/markets/999999")
        assert missing.status_code == 404
        assert "error" in missing.json()

        bad_limit = await client.get(f"{POLY_BASE}/markets", params={"limit": 0})
        assert bad_limit.status_code == 400
        assert "error" in bad_limit.json()


async def test_kalshi_list_filter_cursor_paging_and_detail(make_client: Any) -> None:
    async with make_client("predictionmarkets") as client:
        resp = await client.get(
            f"{KALSHI_BASE}/trade-api/v2/markets",
            params={"status": "open", "series_ticker": "KXFED", "limit": 150},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["cursor"] == ""
        rows = body["markets"]
        assert len(rows) == 6
        for row in rows:
            assert KALSHI_FIELDS.issubset(row)
            assert row["market_type"] == "binary"
            assert row["status"] == "active"
            assert row["event_ticker"].startswith("KXFED-")
            bid = Decimal(row["yes_bid_dollars"])
            ask = Decimal(row["yes_ask_dollars"])
            last = Decimal(row["last_price_dollars"])
            assert bid < last < ask
            assert Decimal(row["volume_fp"]) >= Decimal(row["volume_24h_fp"])
            assert Decimal(row["liquidity_dollars"]) > 0

        # Closed KXFED market is excluded from status=open.
        all_fed = (
            await client.get(f"{KALSHI_BASE}/trade-api/v2/markets", params={"series_ticker": "KXFED"})
        ).json()["markets"]
        assert len(all_fed) == 7
        assert any(r["status"] == "closed" for r in all_fed)

        # Synthetic org/client KXHAG series.
        hag_rows = (
            await client.get(
                f"{KALSHI_BASE}/trade-api/v2/markets",
                params={"status": "open", "series_ticker": "KXHAG", "limit": 150},
            )
        ).json()["markets"]
        titles = "\n".join(r["title"] for r in hag_rows)
        assert "Halcyon Advisory Group (HAG) above USD $100.00" in titles
        assert "(HAG001) above USD $102.50" in titles

        # Cursor paging across KXFED rows.
        collected: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            params: dict[str, Any] = {"status": "open", "series_ticker": "KXFED", "limit": 2}
            if cursor:
                params["cursor"] = cursor
            page = (await client.get(f"{KALSHI_BASE}/trade-api/v2/markets", params=params)).json()
            pages += 1
            collected.extend(m["ticker"] for m in page["markets"])
            cursor = page["cursor"]
            if not cursor:
                break
        assert pages == 3
        assert len(collected) == len(set(collected)) == 6

        # Invalid cursor and missing ticker return Kalshi error envelope.
        bad_cursor = await client.get(f"{KALSHI_BASE}/trade-api/v2/markets", params={"cursor": "!!!"})
        assert bad_cursor.status_code == 400
        assert bad_cursor.json()["error"]["code"] == "invalid_cursor"

        ticker = rows[0]["ticker"]
        detail = await client.get(f"{KALSHI_BASE}/trade-api/v2/markets/{ticker}")
        assert detail.status_code == 200
        assert detail.json()["market"]["ticker"] == ticker

        missing = await client.get(f"{KALSHI_BASE}/trade-api/v2/markets/KXNOPE-00")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "not_found"


async def test_prefix_routing_weekend_anchor_and_reset() -> None:
    # Friday 2026-10-16 and Sunday 2026-10-18 both roll back to 2026-10-16.
    friday_hub = EmulatorHub(providers=["predictionmarkets"], anchor="2026-10-16")
    sunday_hub = EmulatorHub(providers=["predictionmarkets"], anchor="2026-10-18")
    async with (
        httpx.AsyncClient(transport=friday_hub.async_transport()) as fri_client,
        httpx.AsyncClient(transport=sunday_hub.async_transport()) as sun_client,
    ):
        fri_poly = (await fri_client.get(f"{POLY_BASE}/markets", params={"limit": 5})).json()
        sun_poly = (await sun_client.get(f"{POLY_BASE}/markets", params={"limit": 5})).json()
        assert fri_poly == sun_poly
        assert fri_poly[0]["updatedAt"] == "2026-10-16T16:00:00Z"

        fri_kalshi = (
            await fri_client.get(f"{KALSHI_BASE}/trade-api/v2/markets", params={"series_ticker": "KXFED"})
        ).json()
        sun_kalshi = (
            await sun_client.get(f"{KALSHI_BASE}/trade-api/v2/markets", params={"series_ticker": "KXFED"})
        ).json()
        assert fri_kalshi == sun_kalshi
        assert fri_kalshi["markets"][0]["updated_time"] == "2026-10-16T16:00:00Z"

    # Prefix routing and reset restoration.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=friday_hub.gateway)) as client:
        prefix_poly = await client.get(
            "http://localhost:44080/predictionmarkets/markets", params={"limit": 5}
        )
        assert prefix_poly.status_code == 200
        poly_id = prefix_poly.json()[0]["id"]

        prefix_kalshi = await client.get(
            "http://localhost:44080/predictionmarkets/trade-api/v2/markets",
            params={"status": "open", "series_ticker": "KXFED"},
        )
        assert prefix_kalshi.status_code == 200
        kalshi_ticker = prefix_kalshi.json()["markets"][0]["ticker"]

        del_poly = await client.delete(f"{POLY_BASE}/_emulator/state/polymarket_markets/{poly_id}")
        assert del_poly.json()["deleted"] is True
        assert (await client.get(f"{POLY_BASE}/markets/{poly_id}")).status_code == 404

        del_kalshi = await client.delete(f"{KALSHI_BASE}/_emulator/state/kalshi_markets/{kalshi_ticker}")
        assert del_kalshi.json()["deleted"] is True
        assert (await client.get(f"{KALSHI_BASE}/trade-api/v2/markets/{kalshi_ticker}")).status_code == 404

        reset = await client.post(f"{POLY_BASE}/_emulator/reset")
        assert reset.status_code == 200
        assert (await client.get(f"{POLY_BASE}/markets/{poly_id}")).status_code == 200
        assert (await client.get(f"{KALSHI_BASE}/trade-api/v2/markets/{kalshi_ticker}")).status_code == 200


async def test_mcp_server_calls_http_endpoints(make_hub: Any) -> None:
    spec = get_mcp_spec("predictionmarkets")
    assert spec is not None
    assert spec.official_status == "custom-full"
    assert spec.matches_official is False

    hub: EmulatorHub = make_hub("predictionmarkets")
    server = build_mcp_server("predictionmarkets", hub, hub.contexts["predictionmarkets"])
    try:
        poly_res = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "polymarket_list_markets",
                    "arguments": {
                        "tag_id": "604",
                        "closed": False,
                        "active": True,
                        "order": "volume24hr",
                        "ascending": False,
                        "limit": 3,
                        "offset": 0,
                    },
                },
            }
        )
        assert poly_res is not None
        assert poly_res["result"]["isError"] is False
        poly_rows = json.loads(poly_res["result"]["content"][0]["text"])
        assert len(poly_rows) == 3

        poly_one = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "polymarket_get_market", "arguments": {"id": poly_rows[0]["id"]}},
            }
        )
        assert poly_one is not None
        assert json.loads(poly_one["result"]["content"][0]["text"])["id"] == poly_rows[0]["id"]

        kalshi_res = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "kalshi_list_markets",
                    "arguments": {"status": "open", "series_ticker": "KXFED", "limit": 150},
                },
            }
        )
        assert kalshi_res is not None
        assert kalshi_res["result"]["isError"] is False
        kalshi_rows = json.loads(kalshi_res["result"]["content"][0]["text"])["markets"]
        assert len(kalshi_rows) == 6

        kalshi_one = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "kalshi_get_market",
                    "arguments": {"ticker": kalshi_rows[0]["ticker"]},
                },
            }
        )
        assert kalshi_one is not None
        one_market = json.loads(kalshi_one["result"]["content"][0]["text"])["market"]
        assert one_market["ticker"] == kalshi_rows[0]["ticker"]

        overview = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "resources/read",
                "params": {"uri": "predictionmarkets://markets/overview"},
            }
        )
        assert overview is not None
        payload = json.loads(overview["result"]["contents"][0]["text"])
        assert len(payload["polymarket_top"]) == 5
        assert len(payload["kalshi_kxfed"]) == 5
    finally:
        await server.aclose()
