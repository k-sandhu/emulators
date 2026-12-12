"""A consumer can reconcile a Plaid position with any of three pricing sources."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from emulators.testing.helpers import bearer, mint


@pytest.mark.e2e
async def test_value_investments_across_market_feeds(make_client: Any) -> None:
    async with make_client("questrade", "alpaca", "plaid", "alphavantage") as c:
        plaid = "https://sandbox.plaid.com"
        access = await mint(c, plaid, user="p001", scopes=["investments"])
        portfolio = await c.post(plaid + "/investments/holdings/get", headers=bearer(access), json={})
        portfolio.raise_for_status()
        securities = {s["security_id"]: s for s in portfolio.json()["securities"]}
        qt = "https://api01.iq.questrade.com"
        qt_headers = bearer(await mint(c, qt, user="p001"))
        holdings = portfolio.json()["holdings"]
        assert len(holdings) == 3
        for position in holdings:
            ticker = securities[position["security_id"]]["ticker_symbol"]
            ref = await c.get(qt + "/v1/symbols", params={"names": ticker}, headers=qt_headers)
            sid = ref.json()["symbols"][0]["symbolId"]
            price = await c.get(qt + f"/v1/markets/quotes/{sid}", headers=qt_headers)
            mark = Decimal(str(price.json()["quotes"][0]["lastTradePrice"]))
            av = await c.get(
                "https://www.alphavantage.co/query",
                params={"function": "GLOBAL_QUOTE", "symbol": ticker, "apikey": "demo"},
            )
            assert Decimal(av.json()["Global Quote"]["05. price"]) == mark
            bars = await c.get(
                "https://data.alpaca.markets/v2/stocks/bars/latest",
                params={"symbols": ticker},
                headers={"APCA-API-KEY-ID": "PK-TEST-p001", "APCA-API-SECRET-KEY": "paper-secret-p001"},
            )
            assert Decimal(str(bars.json()["bars"][ticker]["c"])) == mark
            assert mark * Decimal(str(position["quantity"])) == Decimal(str(position["institution_value"]))
