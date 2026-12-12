from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.sdk
def test_official_flight_shopping(emulator_intercept: Any) -> None:
    """The SDK uses urllib, so address the local gateway through its configurable host."""
    amadeus = pytest.importorskip("amadeus")
    host = emulator_intercept.url_for("amadeus").removeprefix("http://")
    api = amadeus.Client(client_id="local", client_secret="local-secret", host=host, port=80, ssl=False)
    response = api.shopping.flight_offers_search.get(
        originLocationCode="ORD", destinationLocationCode="JFK", departureDate="2090-06-01", adults=1
    )
    assert len(response.data) == 2
    confirmed = api.shopping.flight_offers.pricing.post(response.data[0])
    assert confirmed.data["flightOffers"][0]["price"] == response.data[0]["price"]
