from __future__ import annotations

from datetime import timedelta
from typing import Any

from emulators.testing.helpers import bearer, mint

LOGIN = "https://login.questrade.com"
HOST = "https://api01.iq.questrade.com"
API = HOST + "/v1"
ACCOUNT = API + "/accounts/71000001"


async def test_refresh_rotation_and_portfolio_permissions(make_client: Any) -> None:
    async with make_client("questrade") as c:
        assert (await c.get(API + "/accounts")).json()["code"] == 1014
        form = {"grant_type": "refresh_token", "refresh_token": "local-questrade-refresh"}
        token = (await c.post(LOGIN + "/oauth2/token", data=form)).json()
        assert (await c.post(LOGIN + "/oauth2/token", data=form)).status_code == 400
        assert token["api_server"] == HOST + "/"
        c.headers.update(bearer(token["access_token"]))
        accounts = (await c.get(API + "/accounts")).json()
        assert [a["type"] for a in accounts["accounts"]] == ["Margin", "TFSA"]
        assert accounts["accounts"][0]["number"] == "71000001"
        assert (await c.get(API + "/accounts/71000003/balances")).json()["code"] == 1018
        c.hub.clock.advance(timedelta(minutes=30))
        assert (await c.get(API + "/accounts")).json()["code"] == 1017
        fresh = await c.get(LOGIN + "/oauth2/token", params={**form, "refresh_token": token["refresh_token"]})
        assert fresh.status_code == 200
        c.headers.update(bearer(await mint(c, HOST, user="p002", scopes=["read_acc"])))
        assert (await c.get(ACCOUNT + "/positions")).status_code == 404
        assert (await c.get(API + "/markets/quotes/800001")).status_code == 403
        assert (await c.get(API + "/accounts/71000003/positions")).status_code == 200


async def test_market_move_deposit_and_snapshot(make_client: Any) -> None:
    async with make_client("questrade") as c:
        c.headers.update(bearer(await mint(c, HOST, user="p001")))
        symbols = (await c.get(API + "/symbols?names=HAG.TO")).json()["symbols"]
        assert symbols[0]["symbolId"] == 800001
        before = (await c.get(ACCOUNT + "/balances")).json()
        price = {"price": 141.25, "symbolId": 800001}
        assert (await c.post(HOST + "/_emulator/actions/set_quote", json=price)).status_code == 200
        quotes = (await c.get(API + "/markets/quotes?ids=800001,800002")).json()["quotes"]
        assert quotes[0]["lastTradePrice"] == 141.25
        position = (await c.get(ACCOUNT + "/positions")).json()["positions"][0]
        assert position["currentMarketValue"] == 1412.5 and position["openPnl"] == 112.5
        body = {"number": "71000001", "amount": 100.01}
        await c.post(HOST + "/_emulator/actions/deposit", json=body)
        after = (await c.get(ACCOUNT + "/balances")).json()
        assert before["sodCombinedBalances"] == after["sodCombinedBalances"]
        assert after["perCurrencyBalances"][0]["totalEquity"] == 4012.51
        now = c.hub.clock.now()
        params = {"startTime": (now - timedelta(days=1)).isoformat(), "endTime": now.isoformat()}
        events = (await c.get(ACCOUNT + "/activities", params=params)).json()["activities"]
        assert events[0]["netAmount"] == 100.01
        params["startTime"] = (now - timedelta(days=32)).isoformat()
        assert (await c.get(ACCOUNT + "/activities", params=params)).status_code == 400
        await c.post(HOST + "/_emulator/reset")
        c.headers.update(bearer(await mint(c, HOST, user="p001")))
        assert (await c.get(ACCOUNT + "/balances")).json() == before
