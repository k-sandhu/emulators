"""Workflow tests for Cin7 Core (DEAR Inventory): adjustments, transfers, POs, sales, webhooks, actions."""

from __future__ import annotations

import hmac
import json
from typing import Any

import httpx

BASE = "https://inventory.dearsystems.com"
DEAR_HEADERS = {
    "api-auth-accountid": "halcyon-cin7-acct",
    "api-auth-applicationkey": "cin7_app_key_local",
}


async def _get_avail(
    client: httpx.AsyncClient, sku: str, location: str, bin_name: str | None = None
) -> dict[str, Any]:
    params: dict[str, Any] = {"SKU": sku, "Location": location}
    if bin_name:
        params["Bin"] = bin_name
    rows = (await client.get(f"{BASE}/ExternalApi/v2/ref/productavailability", params=params)).json()[
        "ProductAvailabilityList"
    ]
    assert len(rows) >= 1
    return rows[0]


async def test_stock_adjustment_draft_and_completed_math(make_client: Any) -> None:
    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        locs = (await client.get(f"{BASE}/ExternalApi/v2/ref/location")).json()["LocationList"]
        loc_name = locs[0]["Name"]
        before = await _get_avail(client, "HAG-KIT-001", loc_name)

        # DRAFT adjustment does NOT alter stock yet
        draft = (
            await client.post(
                f"{BASE}/ExternalApi/v2/stockadjustment",
                json={
                    "Status": "DRAFT",
                    "Account": "Inventory Shrinkage",
                    "Reference": "Damaged box count",
                    "ExistingStockLines": [
                        {
                            "SKU": "HAG-KIT-001",
                            "Location": loc_name,
                            "Bin": before["Bin"],
                            "BatchSN": before["Batch"],
                            "Adjustment": -7,
                        }
                    ],
                },
            )
        ).json()
        assert draft["Status"] == "DRAFT"
        assert draft["Transactions"] == []
        mid = await _get_avail(client, "HAG-KIT-001", loc_name, before["Bin"])
        assert mid["OnHand"] == before["OnHand"]

        # Transition DRAFT -> COMPLETED applies delta and writes audit transaction
        completed = (
            await client.put(
                f"{BASE}/ExternalApi/v2/stockadjustment",
                json={"TaskID": draft["TaskID"], "Status": "COMPLETED"},
            )
        ).json()
        assert completed["Status"] == "COMPLETED"
        assert len(completed["Transactions"]) == 1
        txn = completed["Transactions"][0]
        assert txn["QuantityDelta"] == -7.0
        assert txn["BeforeOnHand"] == before["OnHand"]
        assert txn["AfterOnHand"] == before["OnHand"] - 7.0

        after = await _get_avail(client, "HAG-KIT-001", loc_name, before["Bin"])
        assert after["OnHand"] == before["OnHand"] - 7.0
        assert after["StockOnHand"] == before["OnHand"] - 7.0
        assert after["Available"] == max(0.0, after["OnHand"] - after["Allocated"])

        # Completing again fails with 400 DEAR error
        retry = await client.put(
            f"{BASE}/ExternalApi/v2/stockadjustment",
            json={"TaskID": draft["TaskID"], "Status": "COMPLETED"},
        )
        assert retry.status_code == 400
        assert isinstance(retry.json(), list)

        # Direct COMPLETED adjustment with NewStockLines creates a new bin/batch bucket
        added = (
            await client.post(
                f"{BASE}/ExternalApi/v2/stockadjustment",
                json={
                    "Status": "COMPLETED",
                    "Reference": "Found pallet",
                    "NewStockLines": [
                        {
                            "SKU": "HAG-KIT-001",
                            "Location": loc_name,
                            "Bin": "Z-99-01",
                            "BatchSN": "LOT-FOUND-01",
                            "Quantity": 12,
                        }
                    ],
                },
            )
        ).json()
        assert added["Status"] == "COMPLETED"
        new_bucket = await _get_avail(client, "HAG-KIT-001", loc_name, "Z-99-01")
        assert new_bucket["OnHand"] == 12.0
        assert new_bucket["Available"] == 12.0
        assert new_bucket["Batch"] == "LOT-FOUND-01"

        # Negative adjustment exceeding OnHand -> 400 DEAR error
        too_much = await client.post(
            f"{BASE}/ExternalApi/v2/stockadjustment",
            json={
                "Status": "COMPLETED",
                "ExistingStockLines": [
                    {"SKU": "HAG-KIT-001", "Location": loc_name, "Bin": "Z-99-01", "Adjustment": -50}
                ],
            },
        )
        assert too_much.status_code == 400
        assert too_much.json()[0]["ErrorCode"] == 400

        # Audit transactions are stored in state
        txns_state = (await client.get(f"{BASE}/_emulator/state/stock_transactions")).json()
        assert txns_state["count"] == 2

        # Stocktake completion reconciles counted quantity
        st = (
            await client.post(
                f"{BASE}/ExternalApi/v2/stocktake",
                json={
                    "Location": loc_name,
                    "Status": "COMPLETED",
                    "Lines": [
                        {
                            "SKU": "HAG-KIT-001",
                            "Bin": "Z-99-01",
                            "BatchSN": "LOT-FOUND-01",
                            "QuantityOnHand": 10,
                        }
                    ],
                },
            )
        ).json()
        assert st["Status"] == "COMPLETED"
        assert st["NonZeroStockOnHandProducts"][0]["Variance"] == -2.0
        assert (await _get_avail(client, "HAG-KIT-001", loc_name, "Z-99-01"))["OnHand"] == 10.0


async def test_stock_transfer_full_lifecycle(make_client: Any) -> None:
    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        locs = (await client.get(f"{BASE}/ExternalApi/v2/ref/location")).json()["LocationList"]
        src_loc, dst_loc = locs[0]["Name"], locs[1]["Name"]
        sku = "HAG-SCN-010"  # non-lot-tracked SKU for single-bucket clarity

        src0 = await _get_avail(client, sku, src_loc)
        dst0 = await _get_avail(client, sku, dst_loc)
        qty = 10.0

        # 1. Create DRAFT
        xfer = (
            await client.post(
                f"{BASE}/ExternalApi/v2/stocktransfer",
                json={
                    "From": src_loc,
                    "To": dst_loc,
                    "Status": "DRAFT",
                    "Lines": [
                        {
                            "SKU": sku,
                            "TransferQuantity": qty,
                            "SourceBin": src0["Bin"],
                            "DestinationBin": dst0["Bin"],
                        }
                    ],
                },
            )
        ).json()
        assert xfer["Status"] == "DRAFT"
        tid = xfer["TaskID"]

        # 2. Transition DRAFT -> ORDERED (no stock change yet)
        ordered = (
            await client.put(
                f"{BASE}/ExternalApi/v2/stocktransfer", json={"TaskID": tid, "Status": "ORDERED"}
            )
        ).json()
        assert ordered["Status"] == "ORDERED"
        assert (await _get_avail(client, sku, src_loc))["Available"] == src0["Available"]
        assert (await _get_avail(client, sku, dst_loc))["InTransit"] == dst0["InTransit"]

        # 3. Transition ORDERED -> IN TRANSIT (decrements source Available, increments dest InTransit)
        in_transit = (
            await client.put(
                f"{BASE}/ExternalApi/v2/stocktransfer", json={"TaskID": tid, "Status": "IN TRANSIT"}
            )
        ).json()
        assert in_transit["Status"] == "IN TRANSIT"
        assert in_transit["DepartureDate"] is not None

        src_it = await _get_avail(client, sku, src_loc)
        dst_it = await _get_avail(client, sku, dst_loc)
        assert src_it["OnHand"] == src0["OnHand"]
        assert src_it["Available"] == src0["Available"] - qty
        assert dst_it["OnHand"] == dst0["OnHand"]
        assert dst_it["InTransit"] == dst0["InTransit"] + qty

        # 4. Transition IN TRANSIT -> COMPLETED (decrements source OnHand & dest InTransit,
        # increments dest OnHand & Available)
        done = (
            await client.put(
                f"{BASE}/ExternalApi/v2/stocktransfer", json={"TaskID": tid, "Status": "COMPLETED"}
            )
        ).json()
        assert done["Status"] == "COMPLETED"
        assert done["CompletionDate"] is not None

        src_done = await _get_avail(client, sku, src_loc)
        dst_done = await _get_avail(client, sku, dst_loc)
        assert src_done["OnHand"] == src0["OnHand"] - qty
        assert src_done["StockOnHand"] == src0["OnHand"] - qty
        assert src_done["Allocated"] == src0["Allocated"]
        assert src_done["Available"] == src0["Available"] - qty
        assert dst_done["InTransit"] == dst0["InTransit"]
        assert dst_done["OnHand"] == dst0["OnHand"] + qty
        assert dst_done["StockOnHand"] == dst0["OnHand"] + qty
        assert dst_done["Available"] == dst0["Available"] + qty

        # 5. VOIDED from IN TRANSIT rolls back source Available & dest InTransit
        xfer2 = (
            await client.post(
                f"{BASE}/ExternalApi/v2/stocktransfer",
                json={
                    "From": src_loc,
                    "To": dst_loc,
                    "Status": "IN TRANSIT",
                    "Lines": [
                        {
                            "SKU": sku,
                            "TransferQuantity": 5,
                            "SourceBin": src0["Bin"],
                            "DestinationBin": dst0["Bin"],
                        }
                    ],
                },
            )
        ).json()
        assert (await _get_avail(client, sku, dst_loc))["InTransit"] == 5.0
        voided = (
            await client.put(
                f"{BASE}/ExternalApi/v2/stocktransfer",
                json={"TaskID": xfer2["TaskID"], "Status": "VOIDED"},
            )
        ).json()
        assert voided["Status"] == "VOIDED"
        assert (await _get_avail(client, sku, src_loc))["Available"] == src_done["Available"]
        assert (await _get_avail(client, sku, dst_loc))["InTransit"] == 0.0


async def test_purchase_order_and_stock_receiving(make_client: Any) -> None:
    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        locs = (await client.get(f"{BASE}/ExternalApi/v2/ref/location")).json()["LocationList"]
        loc_name = locs[0]["Name"]
        sku = "HAG-LBL-009"

        before = await _get_avail(client, sku, loc_name)

        # Create DRAFT purchase, then authorise order lines -> increments OnOrder
        po = (
            await client.post(
                f"{BASE}/ExternalApi/v2/purchase",
                json={"Location": loc_name, "Supplier": "Northstar Lab Supply"},
            )
        ).json()
        assert po["Status"] == "DRAFT"

        order = (
            await client.post(
                f"{BASE}/ExternalApi/v2/purchase/order",
                json={
                    "TaskID": po["ID"],
                    "Status": "AUTHORISED",
                    "Lines": [{"SKU": sku, "Quantity": 40, "Price": 19.0}],
                },
            )
        ).json()
        assert order["Status"] == "AUTHORISED"
        assert order["Total"] == 760.0

        after_order = await _get_avail(client, sku, loc_name)
        assert after_order["OnOrder"] == before["OnOrder"] + 40.0

        # Partial receive 15 units
        rec1 = (
            await client.post(
                f"{BASE}/ExternalApi/v2/purchase/stock",
                json={
                    "TaskID": po["ID"],
                    "Status": "AUTHORISED",
                    "Lines": [{"SKU": sku, "Quantity": 15, "Bin": before["Bin"]}],
                },
            )
        ).json()
        assert rec1["Status"] == "PARTIALLY RECEIVED"
        po_mid = (await client.get(f"{BASE}/ExternalApi/v2/purchase", params={"ID": po["ID"]})).json()
        assert po_mid["Status"] == "RECEIVING"
        assert po_mid["StockReceivedStatus"] == "PARTIALLY RECEIVED"

        avail_mid = await _get_avail(client, sku, loc_name, before["Bin"])
        assert avail_mid["OnHand"] == before["OnHand"] + 15.0
        assert avail_mid["Available"] == before["Available"] + 15.0
        assert avail_mid["OnOrder"] == before["OnOrder"] + 25.0

        # Receive remaining 25 units -> COMPLETED
        rec2 = (
            await client.post(
                f"{BASE}/ExternalApi/v2/purchase/stock",
                json={
                    "TaskID": po["ID"],
                    "Status": "AUTHORISED",
                    "Lines": [{"SKU": sku, "Quantity": 25, "Bin": before["Bin"]}],
                },
            )
        ).json()
        assert rec2["Status"] == "AUTHORISED"
        po_done = (await client.get(f"{BASE}/ExternalApi/v2/purchase", params={"ID": po["ID"]})).json()
        assert po_done["Status"] == "COMPLETED"
        assert po_done["StockReceivedStatus"] == "RECEIVED"

        avail_done = await _get_avail(client, sku, loc_name, before["Bin"])
        assert avail_done["OnHand"] == before["OnHand"] + 40.0
        assert avail_done["Available"] == before["Available"] + 40.0
        assert avail_done["OnOrder"] == before["OnOrder"]


async def test_sale_order_pick_pack_ship_and_webhooks_hmac(make_client: Any) -> None:
    delivered: list[tuple[dict[str, str], dict[str, Any]]] = []
    webhook_secret = "cin7_test_hmac_secret"

    def receive_hook(request: httpx.Request) -> httpx.Response:
        expected_sig = hmac.digest(webhook_secret.encode(), request.content, "sha256").hex()
        assert request.headers["X-DEAR-Signature"] == expected_sig
        delivered.append((dict(request.headers), json.loads(request.content)))
        return httpx.Response(200)

    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        client.hub.webhook_transport = httpx.MockTransport(receive_hook)

        # Register webhooks for all 5 topics
        topics = [
            "Sale/OrderAuthorised",
            "Sale/ShipmentAuthorised",
            "Purchase/StockReceived",
            "Stock/AvailableStockLevelChanged",
            "StockTransfer/Completed",
        ]
        created_hooks: list[str] = []
        for topic in topics:
            hr = await client.post(
                f"{BASE}/ExternalApi/v2/webhooks",
                json={"Type": topic, "ExternalURL": "https://hooks.example/cin7", "Secret": webhook_secret},
            )
            assert hr.status_code == 200
            hook_data = hr.json()
            assert "Secret" not in hook_data
            created_hooks.append(hook_data["ID"])

        assert (await client.get(f"{BASE}/ExternalApi/v2/webhooks")).json()["Total"] == 5

        locs = (await client.get(f"{BASE}/ExternalApi/v2/ref/location")).json()["LocationList"]
        loc_name = locs[0]["Name"]
        sku = "HAG-LOG-011"
        before = await _get_avail(client, sku, loc_name)
        qty = 6.0

        # 1. Create DRAFT sale
        sale = (
            await client.post(
                f"{BASE}/ExternalApi/v2/sale",
                json={"Location": loc_name, "CustomerReference": "CUST-REF-42"},
            )
        ).json()
        assert sale["Status"] == "DRAFT"
        sale_id = sale["ID"]
        task_id = sale["Fulfilments"][0]["TaskID"]

        # Picking before authorizing -> 400
        early_pick = await client.post(
            f"{BASE}/ExternalApi/v2/sale/fulfilment/pick",
            json={"TaskID": task_id, "Status": "AUTHORISED"},
        )
        assert early_pick.status_code == 400

        # 2. Authorise sale order -> allocates stock (Allocated += qty, Available -= qty)
        order = (
            await client.post(
                f"{BASE}/ExternalApi/v2/sale/order",
                json={
                    "SaleID": sale_id,
                    "Status": "AUTHORISED",
                    "Lines": [{"SKU": sku, "Quantity": qty}],
                },
            )
        ).json()
        assert order["Status"] == "AUTHORISED"

        after_alloc = await _get_avail(client, sku, loc_name)
        assert after_alloc["OnHand"] == before["OnHand"]
        assert after_alloc["Allocated"] == before["Allocated"] + qty
        assert after_alloc["Available"] == before["Available"] - qty

        # Packing before picking -> 400
        early_pack = await client.post(
            f"{BASE}/ExternalApi/v2/sale/fulfilment/pack",
            json={"TaskID": task_id, "Status": "AUTHORISED"},
        )
        assert early_pack.status_code == 400

        # 3. Pick
        picked = (
            await client.post(
                f"{BASE}/ExternalApi/v2/sale/fulfilment/pick",
                json={"TaskID": task_id, "Status": "AUTHORISED"},
            )
        ).json()
        assert picked["Status"] == "AUTHORISED"
        assert picked["Lines"][0]["Quantity"] == qty

        # Shipping before packing -> 400
        early_ship = await client.post(
            f"{BASE}/ExternalApi/v2/sale/fulfilment/ship",
            json={"TaskID": task_id, "Status": "AUTHORISED"},
        )
        assert early_ship.status_code == 400

        # 4. Pack
        packed = (
            await client.post(
                f"{BASE}/ExternalApi/v2/sale/fulfilment/pack",
                json={"TaskID": task_id, "Status": "AUTHORISED"},
            )
        ).json()
        assert packed["Status"] == "AUTHORISED"

        # 5. Ship -> decrements OnHand & Allocated, records carrier & tracking
        shipped = (
            await client.post(
                f"{BASE}/ExternalApi/v2/sale/fulfilment/ship",
                json={
                    "TaskID": task_id,
                    "Status": "AUTHORISED",
                    "Lines": [
                        {
                            "Carrier": "FedEx",
                            "Box": "Box 1",
                            "TrackingNumber": "FX999888777",
                            "IsShipped": True,
                        }
                    ],
                },
            )
        ).json()
        assert shipped["Status"] == "AUTHORISED"
        assert shipped["Lines"][0]["Carrier"] == "FedEx"
        assert shipped["Lines"][0]["TrackingNumber"] == "FX999888777"

        after_ship = await _get_avail(client, sku, loc_name)
        assert after_ship["OnHand"] == before["OnHand"] - qty
        assert after_ship["StockOnHand"] == before["OnHand"] - qty
        assert after_ship["Allocated"] == before["Allocated"]
        assert after_ship["Available"] == before["Available"] - qty

        final_sale = (await client.get(f"{BASE}/ExternalApi/v2/sale", params={"ID": sale_id})).json()
        assert final_sale["Status"] == "COMPLETED"
        assert final_sale["FulFilmentStatus"] == "FULFILLED"
        assert final_sale["CombinedShippingStatus"] == "SHIPPED"

        # Verify webhooks delivered with valid HMAC signatures
        event_types = [ev["EventType"] for _, ev in delivered]
        assert "Sale/OrderAuthorised" in event_types
        assert "Sale/ShipmentAuthorised" in event_types
        assert "Stock/AvailableStockLevelChanged" in event_types

        # Trigger remaining actions (receive_purchase, complete_transfer, ship_sale) and verify their webhooks
        seeded_pos = (
            await client.get(f"{BASE}/ExternalApi/v2/purchase", params={"Status": "ORDERED"})
        ).json()["PurchaseList"]
        act_po = await client.post(
            f"{BASE}/_emulator/actions/receive_purchase",
            json={"id": seeded_pos[0]["ID"]},
        )
        assert act_po.status_code == 200
        assert act_po.json()["Status"] == "COMPLETED"

        seeded_xfers = (await client.get(f"{BASE}/ExternalApi/v2/stocktransfer")).json()["StockTransferList"]
        act_xfer = await client.post(
            f"{BASE}/_emulator/actions/complete_transfer",
            json={"id": seeded_xfers[0]["TaskID"]},
        )
        assert act_xfer.status_code == 200
        assert act_xfer.json()["Status"] == "COMPLETED"

        seeded_sales = (await client.get(f"{BASE}/ExternalApi/v2/sale", params={"Status": "ORDERED"})).json()[
            "SaleList"
        ]
        act_sale = await client.post(
            f"{BASE}/_emulator/actions/ship_sale",
            json={"id": seeded_sales[0]["ID"], "carrier": "DHL", "tracking_number": "DHL-77001"},
        )
        assert act_sale.status_code == 200
        assert act_sale.json()["Status"] == "COMPLETED"
        assert act_sale.json()["Fulfilments"][0]["Ship"]["Lines"][0]["TrackingNumber"] == "DHL-77001"

        all_events = {ev["EventType"] for _, ev in delivered}
        assert set(topics).issubset(all_events)

        # Delete webhook and confirm it stops receiving events
        del_r = await client.delete(f"{BASE}/ExternalApi/v2/webhooks", params={"ID": created_hooks[0]})
        assert del_r.status_code == 200
        assert (await client.get(f"{BASE}/ExternalApi/v2/webhooks")).json()["Total"] == 4
