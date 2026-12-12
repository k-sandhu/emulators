from __future__ import annotations

import csv
from typing import Any

from emulators.testing.helpers import mint

BASE = "https://www.alphavantage.co"
QUERY = BASE + "/query"
PARAMS = {"apikey": "demo", "symbol": "HAG001", "function": "GLOBAL_QUOTE"}


async def test_quote_history_and_price_update(make_client: Any) -> None:
    async with make_client("alphavantage") as client:
        quote = (await client.get(QUERY, params=PARAMS)).json()["Global Quote"]
        assert quote["05. price"] == "102.5000"
        changed = await client.post(
            BASE + "/_emulator/actions/set_price", json={"symbol": "HAG001", "price": "110.125"}
        )
        assert changed.status_code == 200
        now = (await client.get(QUERY, params=PARAMS)).json()["Global Quote"]
        assert now["05. price"] == "110.1250" and now["08. previous close"] == quote["08. previous close"]
        daily = {**PARAMS, "function": "TIME_SERIES_DAILY"}
        series = (await client.get(QUERY, params=daily)).json()["Time Series (Daily)"]
        assert len(series) == 100
        assert series[now["07. latest trading day"]]["4. close"] == now["05. price"]
        raw = await client.get(QUERY, params={**daily, "datatype": "csv", "outputsize": "full"})
        parsed = list(csv.DictReader(raw.text.splitlines()))
        assert len(parsed) == 252 and parsed[0]["close"] == now["05. price"]
        await client.post(BASE + "/_emulator/reset")
        assert (await client.get(QUERY, params=PARAMS)).json()["Global Quote"] == quote


async def test_currency_and_search(make_client: Any) -> None:
    async with make_client("alphavantage") as client:
        key = await mint(client, BASE)
        result = await client.get(
            QUERY, params={"function": "SYMBOL_SEARCH", "apikey": key, "keywords": "Northwind"}
        )
        hits = result.json()["bestMatches"]
        assert hits[0]["1. symbol"] == "HAG001" and hits[1]["1. symbol"] == "HAG001.TRT"
        cad = await client.get(QUERY, params={**PARAMS, "symbol": "HAG001.TRT"})
        assert cad.json()["Global Quote"]["05. price"] == "138.3800"
        rate = await client.get(
            QUERY,
            params={
                "function": "CURRENCY_EXCHANGE_RATE",
                "from_currency": "USD",
                "to_currency": "CAD",
                "apikey": key,
            },
        )
        assert rate.json()["Realtime Currency Exchange Rate"]["5. Exchange Rate"] == "1.35000000"
        assert "Information" in (await client.get(QUERY, params={**PARAMS, "apikey": "invalid"})).json()
        unknown = await client.get(QUERY, params={**PARAMS, "symbol": "UNKNOWN"})
        assert unknown.json() == {"Global Quote": {}}
        invalid = await client.post(
            BASE + "/_emulator/actions/set_price", json={"symbol": "HAG", "price": "NaN"}
        )
        assert invalid.status_code == 400
