from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from emulators.core.clock import isoformat_z
from emulators.testing.helpers import bearer, mint

BASE = "https://connect.squareupsandbox.com"
API = BASE + "/v2"
ITEMS = API + "/catalog/search-catalog-items"
BATCH = API + "/inventory/changes/batch-create"
COUNTS = API + "/inventory/counts/batch-retrieve"


async def setup_shop(client: httpx.AsyncClient) -> tuple[str, str]:
    client.headers.update(bearer(await mint(client, BASE)))
    loc = (await client.get(API + "/locations")).json()["locations"][0]
    found = (await client.post(ITEMS, json={"text_filter": "hag-audit"})).json()
    assert len(found["items"]) == 1
    variant = found["items"][0]["item_data"]["variations"][0]
    assert found["matched_variation_ids"] == [variant["id"]]
    assert variant["item_variation_data"]["sku"] == "HAG-AUDIT"
    return variant["id"], loc["id"]


async def test_catalog_and_cursor(make_client: Any) -> None:
    async with make_client("square") as client:
        vid, loc = await setup_shop(client)
        listed = (await client.get(API + "/catalog/list?types=item_variation")).json()["objects"]
        assert vid in {r["id"] for r in listed}
        variation = (await client.get(API + "/catalog/object/" + vid)).json()["object"]
        lookup = {
            "object_types": ["ITEM_VARIATION"],
            "query": {"exact_query": {"attribute_name": "sku", "attribute_value": "HAG-AUDIT"}},
        }
        assert (await client.post(API + "/catalog/search", json=lookup)).json()["objects"] == [variation]
        data = {"text_filter": "guide", "limit": 2, "enabled_location_ids": [loc]}
        page = (await client.post(ITEMS, json=data)).json()
        next_page = (await client.post(ITEMS, json={**data, "cursor": page["cursor"]})).json()
        assert len(next_page["items"]) == 2 and page["items"] != next_page["items"]
        assert (await client.post(ITEMS, json={"cursor": "!"})).status_code == 400
        assert (await client.get(API + "/catalog/object/unknown")).status_code == 404


async def test_physical_recount_and_late_sale(make_client: Any) -> None:
    async with make_client("square") as client:
        vid, loc = await setup_shop(client)
        now = client.hub.clock.freeze()
        url = API + f"/inventory/{vid}?location_ids={loc}"
        stock = (await client.get(url)).json()["counts"]
        assert len(stock) == 1 and stock[0]["quantity"] == "21"

        def change(minutes: int, qty: str, physical: bool = False) -> dict[str, Any]:
            event = {
                "catalog_object_id": vid,
                "location_id": loc,
                "quantity": qty,
                "occurred_at": isoformat_z(now - timedelta(minutes=minutes)),
            }
            if physical:
                return {"type": "PHYSICAL_COUNT", "physical_count": {**event, "state": "IN_STOCK"}}
            return {
                "type": "ADJUSTMENT",
                "adjustment": {**event, "from_state": "IN_STOCK", "to_state": "SOLD"},
            }

        order = {"idempotency_key": "order-1", "changes": [change(2, "0.125")]}
        sale = (await client.post(BATCH, json=order)).json()
        assert sale["counts"][0]["quantity"] == "20.875"
        recount = {"idempotency_key": "count-1", "changes": [change(10, "8", True), change(15, "7")]}
        assert (await client.post(BATCH, json=recount)).json()["counts"][0]["quantity"] == "7.875"
        assert (await client.post(BATCH, json=order)).json() == sale
        bad = await client.post(BATCH, json={**order, "changes": [change(1, "1")]})
        assert bad.status_code == 400 and bad.json()["errors"][0]["code"] == "IDEMPOTENCY_KEY_REUSED"
        invalid = {"idempotency_key": "bad", "changes": [change(1, "1"), change(1, "NaN")]}
        assert (await client.post(BATCH, json=invalid)).status_code == 400
        assert (await client.get(url)).json()["counts"][0]["quantity"] == "7.875"
        filtered = {"catalog_object_ids": [vid], "states": ["IN_STOCK"], "limit": 1}
        first = (await client.post(COUNTS, json=filtered)).json()
        assert first["counts"][0]["quantity"] == "7.875"
        second = (await client.post(COUNTS, json={**filtered, "cursor": first["cursor"]})).json()
        assert second["counts"][0]["location_id"] != loc
        assert second["counts"][0]["quantity"] == "21"
        await client.post(BASE + "/_emulator/reset")
        assert await setup_shop(client) == (vid, loc)
        assert (await client.get(url)).json()["counts"] == stock


async def test_out_of_stock_and_replenishment(make_client: Any) -> None:
    async with make_client("square") as client:
        vid, loc = await setup_shop(client)
        event = {
            "catalog_object_id": vid,
            "location_id": loc,
            "quantity": "21",
            "occurred_at": isoformat_z(client.hub.clock.now()),
        }
        search = {"enabled_location_ids": [loc], "stock_levels": ["OUT"]}
        for key, source, target in [("sold", "IN_STOCK", "SOLD"), ("receive", "NONE", "IN_STOCK")]:
            adjustment = {**event, "from_state": source, "to_state": target}
            result = await client.post(
                BATCH,
                json={"idempotency_key": key, "changes": [{"type": "ADJUSTMENT", "adjustment": adjustment}]},
            )
            assert result.status_code == 200
            rows = (await client.post(ITEMS, json=search)).json()["items"]
            assert len(rows) == (1 if key == "sold" else 0)


async def test_seller_oauth_and_scopes(make_client: Any) -> None:
    async with make_client("square") as client:
        auth = "https://connect.squareup.com/oauth2"
        assert (await client.get(API + "/locations")).status_code == 401
        expired = await mint(client, BASE, expires_in=-1)
        assert (await client.get(API + "/locations", headers=bearer(expired))).status_code == 401
        app = {"client_id": "local", "redirect_uri": "https://client.example/callback"}
        start = await client.get(
            auth + "/authorize", params={**app, "scope": "ITEMS_READ INVENTORY_READ", "state": "abc"}
        )
        params = parse_qs(urlsplit(start.headers["location"]).query)
        assert params["state"] == ["abc"]
        payload = {
            **app,
            "client_secret": "test",
            "grant_type": "authorization_code",
            "code": params["code"][0],
        }
        issued = (await client.post(auth + "/token", json=payload)).json()
        assert issued["token_type"] == "bearer" and "merchant_id" in issued
        assert (await client.post(auth + "/token", json=payload)).status_code == 400
        refresh = {
            **payload,
            "grant_type": "refresh_token",
            "refresh_token": issued["refresh_token"],
            "scopes": ["ITEMS_READ"],
        }
        fresh = (await client.post(auth + "/token", json=refresh)).json()
        client.headers.update(bearer(fresh["access_token"]))
        assert (await client.post(ITEMS, json={})).status_code == 200
        assert (await client.post(COUNTS, json={})).status_code == 403
        assert (await client.post(BATCH, json={})).status_code == 403
