from __future__ import annotations

from typing import Any

import pytest
import requests


@pytest.mark.sdk
def test_square_seller_inventory(emulator_intercept: Any) -> None:
    square = pytest.importorskip("square")
    base = "https://connect.squareup.com"
    response = requests.post(base + "/_emulator/tokens", json={}, timeout=10)
    response.raise_for_status()
    api = square.Square(token=response.json()["access_token"], base_url=base)
    locations = api.locations.list().locations
    (item,) = api.catalog.search_items(text_filter="HAG-AUDIT").items
    variation = item.item_data.variations[0]
    assert variation.item_variation_data.sku == "HAG-AUDIT"
    counts = list(api.inventory.batch_get_counts(catalog_object_ids=[variation.id], limit=1))
    assert {row.location_id for row in counts} == {location.id for location in locations}
    assert all(row.state == "IN_STOCK" and int(row.quantity) > 0 for row in counts)
