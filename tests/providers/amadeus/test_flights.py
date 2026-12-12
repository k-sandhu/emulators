from __future__ import annotations

from datetime import timedelta
from typing import Any

from emulators.testing.helpers import bearer, mint

HOST = "https://test.api.amadeus.com"
SEARCH = HOST + "/v2/shopping/flight-offers"
PRICE = HOST + "/v1/shopping/flight-offers/pricing"
PARAMS = {
    "originLocationCode": "YYZ",
    "destinationLocationCode": "LON",
    "departureDate": "2090-05-10",
    "adults": 2,
}


async def test_oauth_search_and_price(make_client: Any) -> None:
    async with make_client("amadeus") as c:
        assert (await c.get(SEARCH, params=PARAMS)).status_code == 401
        form = {"client_id": "local", "client_secret": "local-secret", "grant_type": "client_credentials"}
        auth = (await c.post(HOST + "/v1/security/oauth2/token", data=form)).json()
        c.headers.update(bearer(auth["access_token"]))
        params = {
            **PARAMS,
            "returnDate": "2090-05-12",
            "children": 1,
            "infants": 1,
            "currencyCode": "USD",
            "max": 1,
        }
        page = (await c.get(SEARCH, params=params)).json()
        assert (await c.get(page["meta"]["links"]["self"])).json() == page
        assert page["meta"]["count"] == 1
        offer = page["data"][0]
        assert offer["itineraries"][1]["segments"][0]["departure"]["iataCode"] == "LHR"
        assert offer["travelerPricings"][-1]["associatedAdultId"] == "1"
        assert sum(float(t["price"]["total"]) for t in offer["travelerPricings"]) == float(
            offer["price"]["total"]
        )
        payload = {"data": {"type": "flight-offers-pricing", "flightOffers": [offer]}}
        assert (await c.post(PRICE, json=payload)).json() == payload
        other = bearer(await mint(c, HOST, client_id="other"))
        assert (await c.post(PRICE, headers=other, json=payload)).status_code == 400
        await c.post(HOST + "/_emulator/actions/set_availability", json={"route": "LHRYYZ", "seats": 2})
        assert (await c.post(PRICE, json=payload)).json()["errors"][0]["code"] == 34651
        assert (await c.get(SEARCH, params=params)).json()["data"] == []
        c.hub.clock.advance(timedelta(minutes=30))
        assert (await c.get(SEARCH, params=params)).status_code == 401


async def test_filters_and_invalid_parameters(make_client: Any) -> None:
    async with make_client("amadeus") as c:
        c.headers.update(bearer(await mint(c, HOST)))
        for params in ({}, {"infants": 3}, {"departureDate": "yesterday"}, {"adults": 12}):
            assert (await c.get(SEARCH, params={**PARAMS, **params} if params else {})).status_code == 400
        for params in ({"originLocationCode": "MAD"}, {"maxPrice": 20}, {"excludedAirlineCodes": "6X"}):
            assert (await c.get(SEARCH, params={**PARAMS, **params})).json()["data"] == []
        assert (await c.post(PRICE, json={"data": {}})).status_code == 400
