"""End-to-end WMS tests: inventory, ledger, transfers, cycle counts, WROs + PDF, orders/shipments, returns, webhooks."""

from __future__ import annotations

import io
import json

import httpx
import pytest
from fastapi import FastAPI, Request
from pypdf import PdfReader

from emulators.core.webhooks import hmac_sha256_hex
from emulators.testing.helpers import bearer

API = "https://api.shipbob.com"
PAT = bearer("sb_pat_local")


def _make_webhook_receiver() -> tuple[httpx.ASGITransport, list[dict[str, object]]]:
    received: list[dict[str, object]] = []
    receiver = FastAPI()

    @receiver.post("/hooks")
    async def ingest(request: Request) -> dict[str, bool]:
        raw = await request.body()
        received.append(
            {
                "raw": raw,
                "json": json.loads(raw.decode("utf-8")),
                "headers": dict(request.headers),
            }
        )
        return {"ok": True}

    return httpx.ASGITransport(app=receiver), received


@pytest.mark.asyncio
async def test_inventory_adjustments_ledger_transfers_and_cycle_counts(make_client) -> None:
    async with make_client("shipbob") as client:
        # Read v1.0 & v2.0 inventory levels + lot tracking verification
        inv1 = (await client.get(f"{API}/1.0/inventory/50001", headers=PAT)).json()
        inv2 = (await client.get(f"{API}/2.0/inventory-level/50002", headers=PAT)).json()
        assert inv1["total_onhand_quantity"] > 0
        assert (
            inv1["total_fulfillable_quantity"]
            == inv1["total_onhand_quantity"] - inv1["total_committed_quantity"]
        )
        assert inv2["is_lot"] is True
        fc1_lot_bins = inv2["fulfillable_quantity_by_fulfillment_center"][0]["bins"]
        assert any(b["lot_number"] and b["expiration_date"] for b in fc1_lot_bins)

        # Adjust inventory (add -> subtract -> set) with bin + lot + expiration
        before_onhand = inv1["total_onhand_quantity"]
        r_add = await client.post(
            f"{API}/2.0/inventory-level/50001/adjust",
            headers=PAT,
            json={
                "fulfillment_center_id": 1,
                "action": "add",
                "quantity": 25,
                "bin_code": "B-03-01",
                "lot_number": "LOT-ADJ-01",
                "expiration_date": "2028-01-15",
                "reason": "Found pallet during audit",
            },
        )
        assert r_add.status_code == 200
        assert r_add.json()["total_onhand_quantity"] == before_onhand + 25
        assert r_add.json()["ledger_entry"]["quantity_delta"] == 25

        # Subtract 10 from same bin/lot
        r_sub = await client.post(
            f"{API}/2.0/inventory-level/50001/adjust",
            headers=PAT,
            json={
                "fulfillment_center_id": 1,
                "action": "subtract",
                "quantity": 10,
                "bin_code": "B-03-01",
                "lot_number": "LOT-ADJ-01",
                "expiration_date": "2028-01-15",
                "reason": "Damaged units removed",
            },
        )
        assert r_sub.status_code == 200
        assert r_sub.json()["total_onhand_quantity"] == before_onhand + 15

        # Subtracting more than bin holds -> 422
        r_over = await client.post(
            f"{API}/2.0/inventory-level/50001/adjust",
            headers=PAT,
            json={
                "fulfillment_center_id": 1,
                "action": "subtract",
                "quantity": 9999,
                "bin_code": "B-03-01",
                "lot_number": "LOT-ADJ-01",
                "expiration_date": "2028-01-15",
            },
        )
        assert r_over.status_code == 422

        # Immutable ledger records all changes
        ledger = (await client.get(f"{API}/2.0/inventory-level/50001/ledger", headers=PAT)).json()
        types = [e["change_type"] for e in ledger]
        assert "opening_balance" in types
        assert "adjustment_add" in types
        assert "adjustment_subtract" in types

        # Inventory transfer: FC 1 -> internal_transfer_quantity -> FC 2
        inv3_before = (await client.get(f"{API}/2.0/inventory-level/50003", headers=PAT)).json()
        fc1_before = inv3_before["fulfillable_quantity_by_fulfillment_center"][0]["onhand_quantity"]
        fc2_before = inv3_before["fulfillable_quantity_by_fulfillment_center"][1]["onhand_quantity"]

        t_create = await client.post(
            f"{API}/2.0/inventory-transfer",
            headers=PAT,
            json={
                "source_fulfillment_center_id": 1,
                "destination_fulfillment_center_id": 2,
                "items": [{"inventory_id": 50003, "quantity": 12, "destination_bin_code": "A-02-01"}],
                "notes": "Rebalance to NY",
            },
        )
        assert t_create.status_code == 201
        tid = t_create.json()["id"]
        assert t_create.json()["status"] == "InTransit"

        inv3_mid = (await client.get(f"{API}/2.0/inventory-level/50003", headers=PAT)).json()
        assert inv3_mid["fulfillable_quantity_by_fulfillment_center"][0]["onhand_quantity"] == fc1_before - 12
        assert inv3_mid["fulfillable_quantity_by_fulfillment_center"][1]["internal_transfer_quantity"] == 12
        assert inv3_mid["total_internal_transfer_quantity"] == 12

        # Receive transfer
        t_recv = await client.post(f"{API}/2.0/inventory-transfer/{tid}/receive", headers=PAT)
        assert t_recv.status_code == 200
        assert t_recv.json()["status"] == "Completed"

        inv3_after = (await client.get(f"{API}/2.0/inventory-level/50003", headers=PAT)).json()
        assert inv3_after["fulfillable_quantity_by_fulfillment_center"][1]["internal_transfer_quantity"] == 0
        assert (
            inv3_after["fulfillable_quantity_by_fulfillment_center"][1]["onhand_quantity"] == fc2_before + 12
        )

        # Seeded transfer 7001 can also be completed via control-plane action
        act_tr = await client.post(f"{API}/_emulator/actions/complete_transfer", json={"id": 7001})
        assert act_tr.status_code == 200
        assert act_tr.json()["status"] == "Completed"

        # Cycle count create + reconcile variance
        inv4 = (await client.get(f"{API}/2.0/inventory-level/50004", headers=PAT)).json()
        fc1_bin_a = next(
            b
            for b in inv4["fulfillable_quantity_by_fulfillment_center"][0]["bins"]
            if b["bin_code"] == "A-01-01"
        )
        expected_qty = fc1_bin_a["quantity"]
        counted_qty = expected_qty - 4

        cc_create = await client.post(
            f"{API}/2.0/cycle-count",
            headers=PAT,
            json={
                "fulfillment_center_id": 1,
                "items": [{"inventory_id": 50004, "bin_code": "A-01-01", "counted_quantity": counted_qty}],
            },
        )
        assert cc_create.status_code == 201
        cc_id = cc_create.json()["id"]
        assert cc_create.json()["items"][0]["variance"] == -4

        cc_rec = await client.post(f"{API}/2.0/cycle-count/{cc_id}/reconcile", headers=PAT)
        assert cc_rec.status_code == 200
        assert cc_rec.json()["status"] == "Reconciled"
        assert len(cc_rec.json()["adjustments"]) == 1
        assert cc_rec.json()["adjustments"][0]["quantity_delta"] == -4

        # Double reconcile rejected with 422
        assert (await client.post(f"{API}/2.0/cycle-count/{cc_id}/reconcile", headers=PAT)).status_code == 422

        inv4_after = (await client.get(f"{API}/2.0/inventory-level/50004", headers=PAT)).json()
        assert inv4_after["total_onhand_quantity"] == inv4["total_onhand_quantity"] - 4


@pytest.mark.asyncio
async def test_wro_lifecycle_pdf_box_labels_and_webhooks(make_client) -> None:
    transport, received = _make_webhook_receiver()
    async with make_client("shipbob") as client:
        client.hub.webhook_transport = transport
        secret = "test_wro_secret_123"

        # Register webhook for wro_completed & inventory_level_updated
        wh = await client.post(
            f"{API}/2.0/webhook",
            headers=PAT,
            json={
                "topics": ["wro_completed", "inventory_level_updated"],
                "subscription_url": "https://receiver.example/hooks",
                "secret": secret,
            },
        )
        assert wh.status_code == 201
        wh_id = wh.json()["id"]

        inv_before = (await client.get(f"{API}/2.0/inventory-level/50006", headers=PAT)).json()
        fc2_before = inv_before["fulfillable_quantity_by_fulfillment_center"][1]

        # Create WRO -> awaiting_quantity increases
        wro_r = await client.post(
            f"{API}/1.0/receiving",
            headers=PAT,
            json={
                "purchase_order_number": "PO-TEST-9001",
                "package_type": "Pallet",
                "box_packaging_type": "OneSkuPerBox",
                "fulfillment_center": {"id": 2},
                "expected_arrival_date": "2026-10-25T10:00:00Z",
                "inventory_quantities": [
                    {
                        "inventory_id": 50006,
                        "expected_quantity": 60,
                        "lot_number": "LOT-NEW-9001",
                        "expiration_date": "2028-06-30",
                    }
                ],
            },
        )
        assert wro_r.status_code == 201
        wro = wro_r.json()
        wro_id = wro["id"]
        assert wro["status"] == "Awaiting"

        inv_await = (await client.get(f"{API}/2.0/inventory-level/50006", headers=PAT)).json()
        assert (
            inv_await["fulfillable_quantity_by_fulfillment_center"][1]["awaiting_quantity"]
            == fc2_before["awaiting_quantity"] + 60
        )

        # Box labels return a real parser-valid PDF
        pdf_r = await client.get(f"{API}/1.0/receiving/{wro_id}/box-labels", headers=PAT)
        assert pdf_r.status_code == 200
        assert pdf_r.headers["content-type"] == "application/pdf"
        reader = PdfReader(io.BytesIO(pdf_r.content))
        assert len(reader.pages) >= 1
        pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        assert f"WRO #{wro_id}" in pdf_text
        assert "PO-TEST-9001" in pdf_text
        assert inv_before["sku"] in pdf_text

        # Arrive WRO -> Complete WRO
        arr = await client.post(f"{API}/_emulator/actions/arrive_wro", json={"id": wro_id})
        assert arr.status_code == 200
        assert arr.json()["status"] == "Arrived"

        comp = await client.post(f"{API}/_emulator/actions/complete_wro", json={"id": wro_id})
        assert comp.status_code == 200
        assert comp.json()["status"] == "Completed"
        assert comp.json()["inventory_quantities"][0]["stowed_quantity"] == 60

        inv_done = (await client.get(f"{API}/2.0/inventory-level/50006", headers=PAT)).json()
        fc2_done = inv_done["fulfillable_quantity_by_fulfillment_center"][1]
        assert fc2_done["awaiting_quantity"] == fc2_before["awaiting_quantity"]
        assert fc2_done["onhand_quantity"] == fc2_before["onhand_quantity"] + 60
        assert fc2_done["fulfillable_quantity"] == fc2_before["fulfillable_quantity"] + 60
        assert any(b["lot_number"] == "LOT-NEW-9001" and b["quantity"] == 60 for b in fc2_done["bins"])

        # Cannot cancel completed WRO -> 422
        assert (await client.post(f"{API}/1.0/receiving/{wro_id}/cancel", headers=PAT)).status_code == 422

        # Verify signed webhooks delivered with valid HMAC-SHA256
        topics = [item["headers"]["shipbob-topic"] for item in received]
        assert "wro_completed" in topics
        assert "inventory_level_updated" in topics
        for item in received:
            expected_sig = hmac_sha256_hex(secret, item["raw"])
            assert item["headers"]["shipbob-signature-sha256"] == expected_sig
            assert item["headers"]["shipbob-subscription-id"] == str(wh_id)

        # Cancel an Awaiting WRO decrements awaiting_quantity cleanly
        wro2 = (
            await client.post(
                f"{API}/2.0/receiving",
                headers=PAT,
                json={
                    "fulfillment_center": {"id": 1},
                    "boxes": [{"box_items": [{"inventory_id": 50007, "quantity": 30}]}],
                },
            )
        ).json()
        inv7_await = (await client.get(f"{API}/1.0/inventory/50007", headers=PAT)).json()
        assert inv7_await["total_awaiting_quantity"] >= 30
        c2 = await client.post(f"{API}/2.0/receiving/{wro2['id']}/cancel", headers=PAT)
        assert c2.status_code == 200
        assert c2.json()["status"] == "Cancelled"
        inv7_after = (await client.get(f"{API}/1.0/inventory/50007", headers=PAT)).json()
        assert inv7_after["total_awaiting_quantity"] == inv7_await["total_awaiting_quantity"] - 30


@pytest.mark.asyncio
async def test_orders_shipments_estimates_returns_and_webhooks(make_client) -> None:
    transport, received = _make_webhook_receiver()
    async with make_client("shipbob") as client:
        client.hub.webhook_transport = transport
        secret = "orders_wh_secret"

        for topic in (
            "order_shipped",
            "order_shipment_delivered",
            "order_shipment_cancelled",
            "order_shipment_on_hold",
            "order_shipment_exception",
            "shipment_packed",
            "return_completed",
        ):
            r = await client.post(
                f"{API}/1.0/webhook",
                headers=PAT,
                json={"topic": topic, "subscription_url": "https://receiver.example/hooks", "secret": secret},
            )
            assert r.status_code == 201

        # Order shipping estimate
        est = await client.post(
            f"{API}/1.0/order/estimate",
            headers=PAT,
            json={
                "recipient": {"address": {"country": "US", "state": "NY", "zip_code": "10118"}},
                "products": [{"id": 10001, "quantity": 2}],
            },
        )
        assert est.status_code == 200
        methods = [e["shipping_method"] for e in est.json()["estimates"]]
        assert methods == ["Standard", "Expedited", "Overnight"]
        prices = [e["estimated_price"] for e in est.json()["estimates"]]
        assert prices[0] < prices[1] < prices[2]

        # Create in-stock order -> commits inventory
        inv8_before = (await client.get(f"{API}/1.0/inventory/50008", headers=PAT)).json()
        ord_payload = {
            "reference_id": "TEST-ORDER-1001",
            "shipping_method": "Expedited",
            "recipient": {
                "name": "Alex Rivera",
                "email": "alex@northwind.example",
                "phone_number": "+12125550199",
                "address": {
                    "address1": "100 Main St",
                    "city": "New York",
                    "state": "NY",
                    "zip_code": "10001",
                    "country": "US",
                },
            },
            "products": [{"id": 10008, "quantity": 3}],
        }
        o1 = await client.post(f"{API}/1.0/order", headers=PAT, json=ord_payload)
        assert o1.status_code == 201
        order1 = o1.json()
        assert order1["status"] == "Processing"
        ship1_id = order1["shipments"][0]["id"]

        inv8_comm = (await client.get(f"{API}/1.0/inventory/50008", headers=PAT)).json()
        assert inv8_comm["total_committed_quantity"] == inv8_before["total_committed_quantity"] + 3
        assert inv8_comm["total_fulfillable_quantity"] == inv8_before["total_fulfillable_quantity"] - 3

        # Duplicate reference_id on same channel -> 422
        assert (await client.post(f"{API}/1.0/order", headers=PAT, json=ord_payload)).status_code == 422

        # Pack -> Ship -> Deliver lifecycle
        p_r = await client.post(f"{API}/_emulator/actions/pack_shipment", json={"id": ship1_id})
        assert p_r.status_code == 200
        assert p_r.json()["packed"] is True

        s_r = await client.post(
            f"{API}/_emulator/actions/ship_shipment",
            json={"id": ship1_id, "carrier": "UPS", "tracking_number": "1ZTEST000001"},
        )
        assert s_r.status_code == 200
        assert s_r.json()["status"] == "Completed"
        assert s_r.json()["tracking"]["tracking_number"] == "1ZTEST000001"

        # Shipped decremented on-hand AND committed
        inv8_ship = (await client.get(f"{API}/1.0/inventory/50008", headers=PAT)).json()
        assert inv8_ship["total_onhand_quantity"] == inv8_before["total_onhand_quantity"] - 3
        assert inv8_ship["total_committed_quantity"] == inv8_before["total_committed_quantity"]

        # Cannot cancel already-shipped order or shipment -> 422
        assert (await client.post(f"{API}/1.0/order/{order1['id']}/cancel", headers=PAT)).status_code == 422
        assert (
            await client.post(f"{API}/1.0/order/{order1['id']}/shipment/{ship1_id}/cancel", headers=PAT)
        ).status_code == 422

        d_r = await client.post(f"{API}/_emulator/actions/deliver_shipment", json={"id": ship1_id})
        assert d_r.status_code == 200
        assert d_r.json()["delivery_status"] == "Delivered"

        # Timeline & logs reflect full lifecycle
        tl = (await client.get(f"{API}/1.0/shipment/{ship1_id}/timeline", headers=PAT)).json()
        logs = (await client.get(f"{API}/1.0/shipment/{ship1_id}/logs", headers=PAT)).json()
        assert [e["event"] for e in tl] == ["Created", "Packed", "Shipped", "Delivered"]
        assert len(logs) == 4

        # Out-of-stock order triggers Exception + backordered/exception quantities
        inv21_before = (await client.get(f"{API}/1.0/inventory/50021", headers=PAT)).json()
        oos = await client.post(
            f"{API}/1.0/order",
            headers=PAT,
            json={
                **ord_payload,
                "reference_id": "TEST-ORDER-OOS",
                "products": [{"id": 10021, "quantity": 50}],
            },
        )
        assert oos.status_code == 201
        assert oos.json()["status"] == "Exception"
        assert oos.json()["shipments"][0]["status_details"][0]["name"] == "OutOfStock"
        inv21_after = (await client.get(f"{API}/1.0/inventory/50021", headers=PAT)).json()
        assert inv21_after["total_backordered_quantity"] == inv21_before["total_backordered_quantity"] + 50
        assert inv21_after["total_exception_quantity"] == inv21_before["total_exception_quantity"] + 50

        # Hold + Cancel releases committed stock back to fulfillable
        o2 = (
            await client.post(
                f"{API}/1.0/order",
                headers=PAT,
                json={
                    **ord_payload,
                    "reference_id": "TEST-ORDER-CANCEL",
                    "products": [{"id": 10009, "quantity": 4}],
                },
            )
        ).json()
        ship2_id = o2["shipments"][0]["id"]
        inv9_comm = (await client.get(f"{API}/1.0/inventory/50009", headers=PAT)).json()

        hold = await client.post(
            f"{API}/_emulator/actions/hold_shipment", json={"id": ship2_id, "reason": "Fraud review"}
        )
        assert hold.status_code == 200
        assert hold.json()["status"] == "OnHold"

        canc = await client.post(f"{API}/1.0/order/{o2['id']}/cancel", headers=PAT)
        assert canc.status_code == 200
        assert canc.json()["status"] == "Cancelled"
        inv9_rel = (await client.get(f"{API}/1.0/inventory/50009", headers=PAT)).json()
        assert inv9_rel["total_committed_quantity"] == inv9_comm["total_committed_quantity"] - 4
        assert inv9_rel["total_fulfillable_quantity"] == inv9_comm["total_fulfillable_quantity"] + 4

        # Returns: Restock increments onhand + fulfillable; Quarantine increments exception only
        inv10_before = (await client.get(f"{API}/1.0/inventory/50010", headers=PAT)).json()
        ret_r = await client.post(
            f"{API}/1.0/return",
            headers=PAT,
            json={
                "fulfillment_center": {"id": 1},
                "original_shipment_id": ship1_id,
                "reference_id": "RMA-TEST-1",
                "inventory": [
                    {"id": 50010, "quantity": 2, "action_requested": {"action": "Restock"}},
                    {"id": 50011, "quantity": 1, "action_requested": "Quarantine"},
                ],
            },
        )
        assert ret_r.status_code == 201
        ret_id = ret_r.json()["id"]
        inv11_before = (await client.get(f"{API}/1.0/inventory/50011", headers=PAT)).json()

        ret_done = await client.post(f"{API}/_emulator/actions/complete_return", json={"id": ret_id})
        assert ret_done.status_code == 200
        assert ret_done.json()["status"] == "Completed"

        inv10_after = (await client.get(f"{API}/1.0/inventory/50010", headers=PAT)).json()
        inv11_after = (await client.get(f"{API}/1.0/inventory/50011", headers=PAT)).json()
        assert inv10_after["total_onhand_quantity"] == inv10_before["total_onhand_quantity"] + 2
        assert inv10_after["total_fulfillable_quantity"] == inv10_before["total_fulfillable_quantity"] + 2
        assert inv11_after["total_fulfillable_quantity"] == inv11_before["total_fulfillable_quantity"]
        assert inv11_after["total_exception_quantity"] == inv11_before["total_exception_quantity"] + 1

        # Verify all expected webhook topics arrived with valid HMAC signatures
        seen_topics = {item["headers"]["shipbob-topic"] for item in received}
        assert {
            "shipment_packed",
            "order_shipped",
            "order_shipment_delivered",
            "order_shipment_exception",
            "order_shipment_on_hold",
            "order_shipment_cancelled",
            "return_completed",
        }.issubset(seen_topics)
        for item in received:
            assert item["headers"]["shipbob-signature-sha256"] == hmac_sha256_hex(secret, item["raw"])

        # Verify shipment read & list routes + return cancellation rules
        ord_ship = await client.get(f"{API}/1.0/order/{order1['id']}/shipment/{ship1_id}", headers=PAT)
        assert ord_ship.status_code == 200
        assert ord_ship.json()["id"] == ship1_id
        ship_list = await client.get(f"{API}/1.0/shipment", params={"OrderId": order1["id"]}, headers=PAT)
        assert ship_list.status_code == 200
        assert len(ship_list.json()) == 1

        # Completed return cannot be cancelled (422), open return 4001 can be cancelled
        assert (await client.post(f"{API}/1.0/return/{ret_id}/cancel", headers=PAT)).status_code == 422
        ret_canc = await client.post(f"{API}/1.0/return/4001/cancel", headers=PAT)
        assert ret_canc.status_code == 200
        assert ret_canc.json()["status"] == "Cancelled"

        # Delete webhook subscription cleanly
        subs = (await client.get(f"{API}/1.0/webhook", headers=PAT)).json()
        assert len(subs) == 7
        del_r = await client.delete(f"{API}/1.0/webhook/{subs[0]['id']}", headers=PAT)
        assert del_r.status_code == 204
