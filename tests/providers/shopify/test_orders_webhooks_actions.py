"""Tests for Shopify orders, inventory reservation/restock, fulfillments, draft orders, webhooks, and actions."""

from __future__ import annotations

import json

import httpx
import pytest

from emulators.core.webhooks import hmac_sha256_b64

SHOP = "https://halcyonadvisory.myshopify.com"
API = f"{SHOP}/admin/api/2024-10"
TOKEN_HDR = {"X-Shopify-Access-Token": "shpat_halcyon_local"}
WEBHOOK_SECRET = "shpss_halcyon_webhook_secret"


async def _get_avail(client: httpx.AsyncClient, item_id: int, loc_id: int) -> int:
    r = await client.get(
        f"{API}/inventory_levels.json",
        params={"inventory_item_ids": str(item_id), "location_ids": str(loc_id)},
        headers=TOKEN_HDR,
    )
    assert r.status_code == 200
    return int(r.json()["inventory_levels"][0]["available"])


@pytest.mark.asyncio
async def test_orders_seeded_create_decrements_cancel_restores_and_close(make_client) -> None:
    async with make_client("shopify") as client:
        world = client.hub.world

        # Seeded 1-to-1 from ctx.world.fulfillment_orders (20 orders)
        cnt = await client.get(f"{API}/orders/count.json", headers=TOKEN_HDR)
        assert cnt.status_code == 200
        assert cnt.json()["count"] == len(world.fulfillment_orders)

        orders_r = await client.get(f"{API}/orders.json", headers=TOKEN_HDR)
        assert orders_r.status_code == 200
        orders = orders_r.json()["orders"]
        assert len(orders) == len(world.fulfillment_orders)

        # Check inventory before creating order at location 61000001 for SKU-001 (variant 41000001, inv_item 42000001)
        loc_id = 61000001
        inv_id = 42000001
        before = await _get_avail(client, inv_id, loc_id)

        # Create order -> decrements inventory by 4
        create_r = await client.post(
            f"{API}/orders.json",
            headers=TOKEN_HDR,
            json={
                "order": {
                    "location_id": loc_id,
                    "customer": {"id": 63000001},
                    "line_items": [{"variant_id": 41000001, "quantity": 4}],
                    "tags": "rush, b2b",
                }
            },
        )
        assert create_r.status_code == 201
        order = create_r.json()["order"]
        oid = order["id"]
        assert order["financial_status"] == "paid"
        assert order["fulfillment_status"] is None
        assert float(order["total_price"]) == round(world.inventory_skus[0].unit_price * 4, 2)
        assert await _get_avail(client, inv_id, loc_id) == before - 4

        # Update order note
        upd_r = await client.put(
            f"{API}/orders/{oid}.json",
            headers=TOKEN_HDR,
            json={"order": {"note": "Deliver to loading dock B"}},
        )
        assert upd_r.status_code == 200
        assert upd_r.json()["order"]["note"] == "Deliver to loading dock B"

        # Cancel order -> restores inventory back to `before`
        cancel_r = await client.post(
            f"{API}/orders/{oid}/cancel.json",
            headers=TOKEN_HDR,
            json={"reason": "customer"},
        )
        assert cancel_r.status_code == 200
        cancelled = cancel_r.json()["order"]
        assert cancelled["cancelled_at"] is not None
        assert cancelled["cancel_reason"] == "customer"
        assert cancelled["financial_status"] == "refunded"
        assert await _get_avail(client, inv_id, loc_id) == before

        # Double cancel -> 422
        dup_cancel = await client.post(f"{API}/orders/{oid}/cancel.json", headers=TOKEN_HDR)
        assert dup_cancel.status_code == 422

        # Out-of-stock check with decrement_obeying_policy
        oos = await client.post(
            f"{API}/orders.json",
            headers=TOKEN_HDR,
            json={
                "order": {
                    "location_id": loc_id,
                    "inventory_behaviour": "decrement_obeying_policy",
                    "line_items": [{"variant_id": 41000001, "quantity": before + 500}],
                }
            },
        )
        assert oos.status_code == 422

        # Close an open order -> excluded from default status=open, included in status=closed & status=any
        open_id = orders[0]["id"]
        close_r = await client.post(f"{API}/orders/{open_id}/close.json", headers=TOKEN_HDR)
        assert close_r.status_code == 200
        assert close_r.json()["order"]["closed_at"] is not None

        closed_list = await client.get(f"{API}/orders.json?status=closed", headers=TOKEN_HDR)
        assert [o["id"] for o in closed_list.json()["orders"]] == [open_id]
        cancelled_list = await client.get(f"{API}/orders.json?status=cancelled", headers=TOKEN_HDR)
        assert [o["id"] for o in cancelled_list.json()["orders"]] == [oid]
        any_count = await client.get(f"{API}/orders/count.json?status=any", headers=TOKEN_HDR)
        assert any_count.json()["count"] == len(world.fulfillment_orders) + 1


@pytest.mark.asyncio
async def test_fulfillments_partial_full_and_cancel(make_client) -> None:
    async with make_client("shopify") as client:
        # Create an order with 2 line items
        order_r = await client.post(
            f"{API}/orders.json",
            headers=TOKEN_HDR,
            json={
                "order": {
                    "location_id": 61000001,
                    "line_items": [
                        {"variant_id": 41000001, "quantity": 3},
                        {"variant_id": 41000002, "quantity": 2},
                    ],
                }
            },
        )
        assert order_r.status_code == 201
        order = order_r.json()["order"]
        oid = order["id"]
        li1, _li2 = order["line_items"]

        # Partial fulfillment of first line item (qty 2 of 3)
        f1_r = await client.post(
            f"{API}/orders/{oid}/fulfillments.json",
            headers=TOKEN_HDR,
            json={
                "fulfillment": {
                    "location_id": 61000001,
                    "tracking_company": "FedEx",
                    "tracking_number": "794699990001",
                    "line_items": [{"id": li1["id"], "quantity": 2}],
                }
            },
        )
        assert f1_r.status_code == 201
        f1 = f1_r.json()["fulfillment"]
        assert f1["status"] == "success"
        assert f1["tracking_company"] == "FedEx"

        o_mid = (await client.get(f"{API}/orders/{oid}.json", headers=TOKEN_HDR)).json()["order"]
        assert o_mid["fulfillment_status"] == "partial"

        # Fulfill all remaining line items
        f2_r = await client.post(
            f"{API}/orders/{oid}/fulfillments.json",
            headers=TOKEN_HDR,
            json={"fulfillment": {"tracking_company": "UPS", "tracking_number": "1Z999AA10002"}},
        )
        assert f2_r.status_code == 201
        f2 = f2_r.json()["fulfillment"]

        o_full = (await client.get(f"{API}/orders/{oid}.json", headers=TOKEN_HDR)).json()["order"]
        assert o_full["fulfillment_status"] == "fulfilled"

        # List fulfillments
        flist = await client.get(f"{API}/orders/{oid}/fulfillments.json", headers=TOKEN_HDR)
        assert flist.status_code == 200
        assert len(flist.json()["fulfillments"]) == 2

        # Cancel second fulfillment -> reverts order to partial
        fc = await client.post(
            f"{API}/orders/{oid}/fulfillments/{f2['id']}/cancel.json",
            headers=TOKEN_HDR,
        )
        assert fc.status_code == 200
        assert fc.json()["fulfillment"]["status"] == "cancelled"

        o_after = (await client.get(f"{API}/orders/{oid}.json", headers=TOKEN_HDR)).json()["order"]
        assert o_after["fulfillment_status"] == "partial"


@pytest.mark.asyncio
async def test_draft_orders_create_and_complete_converts_to_order(make_client) -> None:
    async with make_client("shopify") as client:
        # Seeded open draft orders exist
        seeded = await client.get(f"{API}/draft_orders.json", headers=TOKEN_HDR)
        assert seeded.status_code == 200
        assert len(seeded.json()["draft_orders"]) == 2

        before_avail = await _get_avail(client, 42000003, 61000001)

        # Create a new draft order
        cr = await client.post(
            f"{API}/draft_orders.json",
            headers=TOKEN_HDR,
            json={
                "draft_order": {
                    "customer": {"id": 63000002},
                    "location_id": 61000001,
                    "note": "Quarterly stock replenishment",
                    "line_items": [{"variant_id": 41000003, "quantity": 5}],
                }
            },
        )
        assert cr.status_code == 201
        draft = cr.json()["draft_order"]
        did = draft["id"]
        assert draft["status"] == "open"
        assert draft["order_id"] is None
        # Draft creation does NOT decrement inventory yet
        assert await _get_avail(client, 42000003, 61000001) == before_avail

        # Complete draft order with payment_pending=true -> converts to real order & decrements stock
        comp = await client.put(
            f"{API}/draft_orders/{did}/complete.json?payment_pending=true",
            headers=TOKEN_HDR,
        )
        assert comp.status_code == 200
        completed = comp.json()["draft_order"]
        assert completed["status"] == "completed"
        real_order_id = completed["order_id"]
        assert isinstance(real_order_id, int)

        real_order_r = await client.get(f"{API}/orders/{real_order_id}.json", headers=TOKEN_HDR)
        assert real_order_r.status_code == 200
        real_order = real_order_r.json()["order"]
        assert real_order["financial_status"] == "pending"
        assert real_order["source_name"] == "shopify_draft_order"
        assert await _get_avail(client, 42000003, 61000001) == before_avail - 5

        # Double complete rejected
        again = await client.put(f"{API}/draft_orders/{did}/complete.json", headers=TOKEN_HDR)
        assert again.status_code == 422


@pytest.mark.asyncio
async def test_webhooks_hmac_sha256_and_actions(make_client) -> None:
    async with make_client("shopify") as client:
        captured: list[tuple[str, dict[str, str], bytes]] = []

        def _sink(request: httpx.Request) -> httpx.Response:
            captured.append((str(request.url), dict(request.headers), request.content))
            return httpx.Response(200, json={"ok": True})

        client.hub.webhook_transport = httpx.MockTransport(_sink)

        topics = [
            "orders/create",
            "orders/cancelled",
            "orders/fulfilled",
            "products/create",
            "products/update",
            "inventory_levels/update",
        ]
        created_wh_ids: list[int] = []
        for topic in topics:
            wr = await client.post(
                f"{API}/webhooks.json",
                headers=TOKEN_HDR,
                json={"webhook": {"topic": topic, "address": "https://hooks.consumer.example/shopify"}},
            )
            assert wr.status_code == 201
            created_wh_ids.append(wr.json()["webhook"]["id"])

        # Duplicate topic + address -> 422
        dup = await client.post(
            f"{API}/webhooks.json",
            headers=TOKEN_HDR,
            json={"webhook": {"topic": "orders/create", "address": "https://hooks.consumer.example/shopify"}},
        )
        assert dup.status_code == 422

        # List webhooks
        wlist = await client.get(f"{API}/webhooks.json", headers=TOKEN_HDR)
        assert wlist.status_code == 200
        assert len(wlist.json()["webhooks"]) == len(topics)

        # 1. products/create & products/update
        p_r = await client.post(
            f"{API}/products.json",
            headers=TOKEN_HDR,
            json={
                "product": {
                    "title": "Webhook Test Kit",
                    "variants": [{"price": "50.00", "inventory_quantity": 20}],
                }
            },
        )
        assert p_r.status_code == 201
        pid = p_r.json()["product"]["id"]
        vid = p_r.json()["product"]["variants"][0]["id"]
        inv_id = p_r.json()["product"]["variants"][0]["inventory_item_id"]

        u_r = await client.put(
            f"{API}/products/{pid}.json",
            headers=TOKEN_HDR,
            json={"product": {"title": "Webhook Test Kit v2"}},
        )
        assert u_r.status_code == 200

        # 2. orders/create (+ inventory_levels/update)
        o_r = await client.post(
            f"{API}/orders.json",
            headers=TOKEN_HDR,
            json={"order": {"location_id": 61000001, "line_items": [{"variant_id": vid, "quantity": 2}]}},
        )
        assert o_r.status_code == 201
        oid = o_r.json()["order"]["id"]

        # 3. Action: fulfill_order -> fires orders/fulfilled
        act_ful = await client.post(
            f"{SHOP}/_emulator/actions/fulfill_order",
            json={"order_id": oid, "tracking_company": "DHL", "tracking_number": "DHL-777888"},
        )
        assert act_ful.status_code == 200
        assert act_ful.json()["order"]["fulfillment_status"] == "fulfilled"
        assert act_ful.json()["fulfillment"]["tracking_number"] == "DHL-777888"

        # 4. Action: refund_order (partial then full with restock)
        avail_before_refund = await _get_avail(client, inv_id, 61000001)
        act_ref1 = await client.post(
            f"{SHOP}/_emulator/actions/refund_order",
            json={"order_id": oid, "amount": "25.00", "restock": False, "reason": "Late delivery credit"},
        )
        assert act_ref1.status_code == 200
        assert act_ref1.json()["order"]["financial_status"] == "partially_refunded"
        assert await _get_avail(client, inv_id, 61000001) == avail_before_refund

        act_ref2 = await client.post(
            f"{SHOP}/_emulator/actions/refund_order",
            json={"order_id": oid, "restock": True, "reason": "Full return"},
        )
        assert act_ref2.status_code == 200
        assert act_ref2.json()["order"]["financial_status"] == "refunded"
        assert len(act_ref2.json()["order"]["refunds"]) == 2
        assert await _get_avail(client, inv_id, 61000001) == avail_before_refund + 2

        # 5. orders/cancelled
        c_r = await client.post(f"{API}/orders/{oid}/cancel.json", headers=TOKEN_HDR, json={"restock": False})
        assert c_r.status_code == 200

        # Verify every captured webhook delivery has valid base64 HMAC-SHA256 and Shopify headers
        seen_topics: set[str] = set()
        for url, hdrs, raw_body in captured:
            assert url == "https://hooks.consumer.example/shopify"
            lower_hdrs = {k.lower(): v for k, v in hdrs.items()}
            topic = lower_hdrs["x-shopify-topic"]
            seen_topics.add(topic)
            assert lower_hdrs["x-shopify-shop-domain"] == "halcyonadvisory.myshopify.com"
            assert lower_hdrs["x-shopify-api-version"] == "2024-10"
            expected_sig = hmac_sha256_b64(WEBHOOK_SECRET, raw_body)
            assert lower_hdrs["x-shopify-hmac-sha256"] == expected_sig
            # Payload is valid JSON resource
            parsed = json.loads(raw_body.decode("utf-8"))
            assert isinstance(parsed, dict)

        assert seen_topics == set(topics)

        # Delete a webhook
        del_wh = await client.delete(f"{API}/webhooks/{created_wh_ids[0]}.json", headers=TOKEN_HDR)
        assert del_wh.status_code == 200
        assert (
            len((await client.get(f"{API}/webhooks.json", headers=TOKEN_HDR)).json()["webhooks"])
            == len(topics) - 1
        )

        # Reset restores pristine seeded state
        reset_r = await client.post(f"{SHOP}/_emulator/reset")
        assert reset_r.status_code == 200
        assert (await client.get(f"{API}/webhooks.json", headers=TOKEN_HDR)).json()["webhooks"] == []
        assert (await client.get(f"{API}/products/count.json", headers=TOKEN_HDR)).json()["count"] == 24
