"""Alpaca paper ledger, account isolation and US equity data contracts."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from emulators.testing.helpers import bearer, mint

HOST = "https://paper-api.alpaca.markets"
TRADE = HOST + "/v2"
DATA = "https://data.alpaca.markets/v2/stocks"
ACTIONS = HOST + "/_emulator/actions"
ACCOUNT = TRADE + "/account"
ORDERS = TRADE + "/orders"
POSITIONS = TRADE + "/positions"
KEYS = {"APCA-API-KEY-ID": "PK-TEST-p001", "APCA-API-SECRET-KEY": "paper-secret-p001"}
OTHER = {"APCA-API-KEY-ID": "PK-TEST-p002", "APCA-API-SECRET-KEY": "paper-secret-p002"}
BUY = {
    "symbol": "MSFT",
    "qty": "4",
    "type": "limit",
    "side": "buy",
    "limit_price": "390",
    "time_in_force": "day",
}


@pytest.mark.parametrize("scopes", ["", "trading"])
async def test_oauth_paper_authorization(make_client: Any, scopes: str) -> None:
    async with make_client("alpaca") as client:
        oauth = "https://app.alpaca.markets/oauth/authorize"
        token = "https://api.alpaca.markets/oauth/token"
        params = {
            "response_type": "code",
            "client_id": "demo",
            "redirect_uri": "https://test.example/callback",
            "env": "paper",
            "state": "abc",
            "scope": scopes,
            "login_hint": "p002",
        }
        assert (await client.get(oauth, params={**params, "env": "live"})).status_code == 400
        redirect = await client.get(oauth, params=params)
        query = parse_qs(urlsplit(redirect.headers["location"]).query)
        assert query["state"] == ["abc"]
        data = {
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "client_id": "demo",
            "client_secret": "dummy",
            "redirect_uri": params["redirect_uri"],
        }
        grant = (await client.post(token, data=data)).json()
        assert grant["scope"] == scopes
        assert (await client.post(token, data=data)).status_code == 400
        headers = bearer(grant["access_token"])
        assert (await client.get(ACCOUNT, headers=headers)).json() == (
            await client.get(ACCOUNT, headers=OTHER)
        ).json()
        assert (await client.post(ORDERS, headers=headers, json=BUY)).status_code == (200 if scopes else 403)
        assert (await client.get("https://api.alpaca.markets/v2/account", headers=headers)).status_code == 404


async def test_account_boundary_and_scopes(make_client: Any) -> None:
    async with make_client("alpaca") as client:
        for headers in (
            {},
            {**KEYS, "APCA-API-SECRET-KEY": "wrong"},
            bearer(await mint(client, HOST, user="p001", expires_in=-1)),
        ):
            err = await client.get(ACCOUNT, headers=headers)
            assert err.status_code == 401 and err.json()["code"] == 40110000
        assert (await client.get("https://data.alpaca.markets/v2/account", headers=KEYS)).status_code == 404
        assert (
            await client.get(HOST + "/v2/stocks/quotes/latest?symbols=MSFT", headers=KEYS)
        ).status_code == 404
        first = (await client.get(ACCOUNT, headers=KEYS)).json()
        token = await mint(client, HOST, user="p001", scopes=["account:read"])
        assert (await client.get(ACCOUNT, headers=bearer(token))).json()["id"] == first["id"]
        assert (await client.post(ORDERS, headers=bearer(token), json=BUY)).status_code == 403
        order = (await client.post(ORDERS, headers=KEYS, json={**BUY, "client_order_id": "local"})).json()
        url = ORDERS + "/" + order["id"]
        assert (await client.get(url, headers=OTHER)).status_code == 404
        assert (await client.delete(url, headers=OTHER)).status_code == 404
        assert (await client.get(ORDERS, headers=OTHER)).json() == []
        assert (await client.get(ACCOUNT, headers=OTHER)).json()["buying_power"] == "98000"
        assert (
            await client.post(ORDERS, headers=OTHER, json={**BUY, "client_order_id": "local"})
        ).status_code == 200
        assert (
            await client.post(ORDERS, headers=KEYS, json={**BUY, "client_order_id": "local"})
        ).status_code == 422


async def test_partial_execution_price_improvement_portfolio_and_reset(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        order = (await client.post(ORDERS, json=BUY)).json()
        assert order["status"] == "new"
        assert (await client.get(ACCOUNT)).json()["buying_power"] == "96440"
        execute = {"order_id": order["id"], "qty": "1.5"}
        assert (
            await client.post(ACTIONS + "/fill_order", json={**execute, "price": "391"})
        ).status_code == 422
        partial = (await client.post(ACTIONS + "/fill_order", json={**execute, "price": "389"})).json()
        assert partial["status"] == "partially_filled"
        account = (await client.get(ACCOUNT)).json()
        assert account["cash"] == "97416.5" and account["buying_power"] == "96441.5"
        quote = {"symbol": "MSFT", "bid": "387.98", "ask": "388"}
        assert (await client.post(ACTIONS + "/set_quote", json=quote)).json()["filled_order_ids"] == [
            order["id"]
        ]
        done = (await client.get(ORDERS + "/" + order["id"])).json()
        assert done["filled_avg_price"] == "388.375" and done["status"] == "filled"
        assert (await client.get(ORDERS)).json() == []
        assert (await client.get(ORDERS + "?status=closed")).json() == [done]
        pos = (await client.get(POSITIONS + "/MSFT")).json()
        assert pos["qty"] == "4" and pos["avg_entry_price"] == "388.375"
        assert pos["cost_basis"] == "1553.5" and pos["unrealized_pl"] == "-1.54"
        account = (await client.get(ACCOUNT)).json()
        assert account["cash"] == account["buying_power"] == "96446.5"
        assert account["equity"] == "99998.46"
        series = (await client.get(ACCOUNT + "/portfolio/history?period=7D&timeframe=1D")).json()
        assert series["equity"][-1] == 99998.46 and series["profit_loss"][-1] == -1.54
        activity = ACCOUNT + "/activities/FILL?page_size=1"
        last = (await client.get(activity)).json()[0]
        assert last["order_id"] == order["id"] and last["qty"] == "2.5"
        prior = (await client.get(activity + "&page_token=" + last["id"])).json()[0]
        assert prior["type"] == "partial_fill" and prior["qty"] == "1.5"
        assert (await client.get(ACCOUNT + "/activities", headers=OTHER)).json() == []
        sold = (await client.delete(POSITIONS + "/MSFT?percentage=25")).json()
        assert sold["qty"] == "1" and sold["filled_avg_price"] == "387.98"
        assert (await client.get(POSITIONS + "/MSFT")).json()["cost_basis"] == "1165.125"
        assert (await client.delete(POSITIONS + "/MSFT")).status_code == 200
        assert (await client.get(POSITIONS + "/MSFT")).status_code == 404
        assert (await client.get(ACCOUNT)).json()["cash"] == "97998.42"
        await client.post(HOST + "/_emulator/reset")
        assert (await client.get(ORDERS + "?status=all")).json() == []
        assert (await client.get(ACCOUNT)).json()["equity"] == "100000"
        assert (await client.get(DATA + "/MSFT/quotes/latest")).json()["quote"]["ap"] == 400.01


async def test_replacement_and_reservation_release(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        sell = {**BUY, "symbol": "AAPL", "side": "sell", "qty": "8", "client_order_id": "original"}
        original = (await client.post(ORDERS, json=sell)).json()
        url = ORDERS + "/" + original["id"]
        assert (await client.get(POSITIONS + "/AAPL")).json()["qty_available"] == "2"
        assert (await client.post(ORDERS, json={**sell, "client_order_id": "extra"})).status_code == 403
        assert (await client.patch(url, json={"qty": "12"})).status_code == 403
        assert (await client.get(url)).json()["status"] == "new"
        replacement = (await client.patch(url, json={"qty": "5", "client_order_id": "changed"})).json()
        assert replacement["replaces"] == original["id"]
        assert (await client.get(url)).json()["replaced_by"] == replacement["id"]
        assert (await client.get(POSITIONS + "/AAPL")).json()["qty_available"] == "5"
        assert (await client.delete(url)).status_code == 422
        canceled = await client.delete(ORDERS + "/" + replacement["id"])
        assert canceled.status_code == 204 and canceled.content == b""
        assert (await client.get(POSITIONS + "/AAPL")).json()["qty_available"] == "10"
        await client.post(ORDERS, json=BUY)
        await client.post(ORDERS, json=BUY)
        response = await client.delete(ORDERS)
        assert response.status_code == 207 and len(response.json()) == 2
        assert (await client.get(ACCOUNT)).json()["buying_power"] == "98000"
        assert (await client.get(ORDERS + "?status=all&side=sell&direction=asc&limit=1")).json()[0][
            "id"
        ] == original["id"]


@pytest.mark.parametrize(
    "change",
    [
        {"qty": "NaN"},
        {"qty": "Infinity"},
        {"qty": 0},
        {"qty": -2},
        {"type": "invalid"},
        {"qty": "0.0000000001"},
        {"limit_price": "1.234"},
        {"time_in_force": "invalid"},
    ],
)
async def test_invalid_order_does_not_mutate(make_client: Any, change: dict[str, Any]) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        err = await client.post(ORDERS, json={**BUY, **change})
        assert err.status_code == 422 and err.json()["code"] == 42210000
        assert (await client.get(ORDERS + "?status=all")).json() == []
        assert (await client.get(ACCOUNT)).json()["buying_power"] == "98000"


async def test_market_order_math_and_insufficient_cash(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        market = {"symbol": "MSFT", "type": "market", "side": "buy", "time_in_force": "day"}
        assert (await client.post(ORDERS, json={**market, "qty": 250})).status_code == 403
        order = (await client.post(ORDERS, json={**market, "qty": "0.125"})).json()
        assert order["status"] == "filled" and order["filled_avg_price"] == "400.01"
        cash = Decimal((await client.get(ACCOUNT)).json()["cash"])
        assert cash == Decimal("98000") - Decimal("400.01") * Decimal("0.125")


async def test_market_data_paging_and_dates(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        quotes = (await client.get(DATA + "/quotes/latest?symbols=MSFT,AAPL")).json()["quotes"]
        assert quotes["AAPL"]["bp"] == 199.99 and quotes["MSFT"]["ap"] == 400.01
        assert (await client.get(DATA + "/AAPL/bars/latest")).json()["bar"]["c"] == 200
        url = DATA + "/bars"
        q = {
            "timeframe": "1D",
            "symbols": "MSFT,AAPL",
            "limit": 2,
            "start": "2026-10-14",
            "end": "2026-10-16T23:00:00Z",
        }
        page = (await client.get(url, params=q)).json()
        assert list(page["bars"]) == ["AAPL"]
        assert page["bars"]["AAPL"][0]["t"].startswith("2026-10-14")
        q["page_token"] = page["next_page_token"]
        page = (await client.get(url, params=q)).json()
        assert list(page["bars"]) == ["AAPL", "MSFT"]
        q["page_token"] = page["next_page_token"]
        assert (await client.get(url, params=q)).json()["next_page_token"] is None
        assert (await client.get(url, params={**q, "symbols": "SPY"})).status_code == 400
        assert (await client.get(url, params={"symbols": "MSFT", "timeframe": "invalid"})).status_code == 400
