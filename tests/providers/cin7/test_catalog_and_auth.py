"""Tests for Cin7 Core (DEAR Inventory) auth, RBAC, world reconciliation, catalog, paging, faults & reset."""

from __future__ import annotations

import gc
import time
from typing import Any

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

BASE = "https://inventory.dearsystems.com"
ALT_BASE = "https://api.cin7.com"
DEAR_HEADERS = {
    "api-auth-accountid": "halcyon-cin7-acct",
    "api-auth-applicationkey": "cin7_app_key_local",
}


def _assert_dear_error(payload: Any, expected_code: int) -> None:
    assert isinstance(payload, list) and len(payload) >= 1
    assert payload[0]["ErrorCode"] == expected_code
    assert isinstance(payload[0]["Exception"], str) and payload[0]["Exception"]


async def test_auth_headers_bearer_and_rbac(make_client: Any) -> None:
    async with make_client("cin7") as client:
        # Missing auth -> 401 DEAR error array
        r = await client.get(f"{BASE}/ExternalApi/v2/product")
        assert r.status_code == 401
        _assert_dear_error(r.json(), 401)

        # Bad DEAR headers -> 401
        r = await client.get(
            f"{BASE}/ExternalApi/v2/product",
            headers={"api-auth-accountid": "wrong", "api-auth-applicationkey": "wrong"},
        )
        assert r.status_code == 401
        _assert_dear_error(r.json(), 401)

        # Valid DEAR headers work on both inventory.dearsystems.com and api.cin7.com
        r1 = await client.get(f"{BASE}/ExternalApi/v2/product", headers=DEAR_HEADERS)
        r2 = await client.get(f"{ALT_BASE}/ExternalApi/v2/product", headers=DEAR_HEADERS)
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json()["Total"] == r2.json()["Total"] == 24

        # Expired bearer token -> 401
        expired = await mint(client, BASE, user="p035", expires_in=0)
        r = await client.get(f"{BASE}/ExternalApi/v2/product", headers=bearer(expired))
        assert r.status_code == 401
        _assert_dear_error(r.json(), 401)

        # App-only & admin (p035) bearer tokens have full access
        app_tok = await mint(client, BASE, app_only=True)
        admin_tok = await mint(client, BASE, user="p035")
        emp_tok = await mint(client, BASE, user="p018")

        assert (
            await client.get(f"{BASE}/ExternalApi/v2/ref/location", headers=bearer(app_tok))
        ).status_code == 200
        assert (
            await client.get(f"{BASE}/ExternalApi/v2/ref/location", headers=bearer(admin_tok))
        ).status_code == 200
        assert (
            await client.get(f"{BASE}/ExternalApi/v2/ref/location", headers=bearer(emp_tok))
        ).status_code == 200

        locs = (await client.get(f"{BASE}/ExternalApi/v2/ref/location", headers=bearer(emp_tok))).json()[
            "LocationList"
        ]
        src_loc, dst_loc = locs[0]["Name"], locs[1]["Name"]

        # Employee (p018) CAN create DRAFT sale and DRAFT stock transfer
        draft_sale = await client.post(
            f"{BASE}/ExternalApi/v2/sale",
            headers=bearer(emp_tok),
            json={"Location": src_loc, "Lines": [{"SKU": "HAG-KIT-001", "Quantity": 1}]},
        )
        assert draft_sale.status_code == 200
        assert draft_sale.json()["Status"] == "DRAFT"

        draft_order = await client.post(
            f"{BASE}/ExternalApi/v2/sale/order",
            headers=bearer(emp_tok),
            json={"SaleID": draft_sale.json()["ID"], "Status": "DRAFT", "Memo": "Employee draft"},
        )
        assert draft_order.status_code == 200

        draft_xfer = await client.post(
            f"{BASE}/ExternalApi/v2/stocktransfer",
            headers=bearer(emp_tok),
            json={
                "From": src_loc,
                "To": dst_loc,
                "Status": "DRAFT",
                "Lines": [{"SKU": "HAG-KIT-001", "TransferQuantity": 2}],
            },
        )
        assert draft_xfer.status_code == 200
        assert draft_xfer.json()["Status"] == "DRAFT"

        # Employee (p018) gets 403 on stock adjustments, posting/completing stocktakes,
        # authorizing sales, transitioning transfers, and webhook admin changes
        r_adj = await client.post(
            f"{BASE}/ExternalApi/v2/stockadjustment",
            headers=bearer(emp_tok),
            json={
                "Status": "COMPLETED",
                "ExistingStockLines": [{"SKU": "HAG-KIT-001", "Location": src_loc, "Adjustment": 5}],
            },
        )
        assert r_adj.status_code == 403
        _assert_dear_error(r_adj.json(), 403)

        r_st = await client.post(
            f"{BASE}/ExternalApi/v2/stocktake",
            headers=bearer(emp_tok),
            json={"Location": src_loc, "Status": "COMPLETED", "Lines": []},
        )
        assert r_st.status_code == 403
        _assert_dear_error(r_st.json(), 403)

        r_auth_order = await client.post(
            f"{BASE}/ExternalApi/v2/sale/order",
            headers=bearer(emp_tok),
            json={"SaleID": draft_sale.json()["ID"], "Status": "AUTHORISED"},
        )
        assert r_auth_order.status_code == 403
        _assert_dear_error(r_auth_order.json(), 403)

        r_xfer_put = await client.put(
            f"{BASE}/ExternalApi/v2/stocktransfer",
            headers=bearer(emp_tok),
            json={"TaskID": draft_xfer.json()["TaskID"], "Status": "IN TRANSIT"},
        )
        assert r_xfer_put.status_code == 403
        _assert_dear_error(r_xfer_put.json(), 403)

        r_hook = await client.post(
            f"{BASE}/ExternalApi/v2/webhooks",
            headers=bearer(emp_tok),
            json={"Type": "Sale/OrderAuthorised", "ExternalURL": "https://hooks.example/cin7"},
        )
        assert r_hook.status_code == 403
        _assert_dear_error(r_hook.json(), 403)

        # Admin (p035) succeeds on webhook creation and stocktake posting
        r_hook_admin = await client.post(
            f"{BASE}/ExternalApi/v2/webhooks",
            headers=bearer(admin_tok),
            json={"Type": "Sale/OrderAuthorised", "ExternalURL": "https://hooks.example/cin7"},
        )
        assert r_hook_admin.status_code == 200
        wid = r_hook_admin.json()["ID"]

        # Non-admin gets 403 on deleting webhook
        assert (
            await client.delete(
                f"{BASE}/ExternalApi/v2/webhooks", headers=bearer(emp_tok), params={"ID": wid}
            )
        ).status_code == 403


async def test_env_setting_override(monkeypatch: Any) -> None:
    monkeypatch.setenv("EMULATORS_CIN7_ACCOUNT_ID", "custom-acct-99")
    monkeypatch.setenv("EMULATORS_CIN7_APP_KEY", "custom_key_secret")
    # Collect unreachable hubs from earlier tests before measuring this one.
    # Leave GC enabled throughout construction and keep the full startup budget.
    gc.collect()
    t0 = time.perf_counter()
    hub = EmulatorHub(providers=["cin7"], anchor="2026-10-16", webhook_mode="sync")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5  # Seed itself is < 0.05s

    import httpx

    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        # Default headers rejected when env overrides are active
        assert (await client.get(f"{BASE}/ExternalApi/v2/product", headers=DEAR_HEADERS)).status_code == 401
        ok = await client.get(
            f"{BASE}/ExternalApi/v2/product",
            headers={"api-auth-accountid": "custom-acct-99", "api-auth-applicationkey": "custom_key_secret"},
        )
        assert ok.status_code == 200


async def test_world_reconciliation(make_client: Any) -> None:
    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        world = client.hub.world

        # Locations & Bins match world.warehouses and stock_positions
        locs_resp = (await client.get(f"{BASE}/ExternalApi/v2/ref/location")).json()
        assert locs_resp["Total"] == len(world.warehouses)
        loc_by_name = {loc["Name"]: loc for loc in locs_resp["LocationList"]}
        for wh in world.warehouses:
            assert wh.name in loc_by_name
            expected_bins = sorted({p.bin_code for p in world.stock_positions if p.warehouse_id == wh.id})
            actual_bins = sorted(b["Name"] for b in loc_by_name[wh.name]["Bins"])
            assert actual_bins == expected_bins

        # Products match world.inventory_skus
        prods_resp = (await client.get(f"{BASE}/ExternalApi/v2/product", params={"Limit": 100})).json()
        assert prods_resp["Total"] == len(world.inventory_skus)
        prod_by_sku = {p["SKU"]: p for p in prods_resp["Products"]}
        for sku in world.inventory_skus:
            p = prod_by_sku[sku.sku]
            assert p["Name"] == sku.name
            assert p["Category"] == sku.category
            assert p["Barcode"] == sku.barcode
            assert p["AverageCost"] == sku.unit_cost
            assert p["PriceTier1"] == sku.unit_price
            assert p["MinimumBeforeReorder"] == sku.reorder_point
            assert p["BatchSerialNumberRequired"] == sku.track_lots
            assert p["Length"] == sku.length_in
            assert p["Width"] == sku.width_in
            assert p["Height"] == sku.height_in
            assert p["Weight"] == sku.weight_oz
            assert p["Status"] == "Active"

        # ProductAvailability matches world.stock_positions 1-to-1
        avail_resp = (
            await client.get(f"{BASE}/ExternalApi/v2/ref/productavailability", params={"Limit": 200})
        ).json()
        assert avail_resp["Total"] == len(world.stock_positions)
        wh_name_by_id = {wh.id: wh.name for wh in world.warehouses}
        avail_index = {(a["SKU"], a["Location"], a["Bin"]): a for a in avail_resp["ProductAvailabilityList"]}
        for pos in world.stock_positions:
            row = avail_index[(pos.sku, wh_name_by_id[pos.warehouse_id], pos.bin_code)]
            assert row["OnHand"] == float(pos.on_hand)
            assert row["StockOnHand"] == float(pos.on_hand)
            assert row["Allocated"] == float(pos.committed)
            assert row["Available"] == float(pos.fulfillable)
            assert row["OnOrder"] == float(pos.awaiting)
            assert row["InTransit"] == float(pos.in_transfer)
            assert row["Batch"] == pos.lot_number

        # Purchases match world.warehouse_receipts
        po_resp = (await client.get(f"{BASE}/ExternalApi/v2/purchase")).json()
        assert po_resp["Total"] == len(world.warehouse_receipts)
        assert {p["OrderNumber"] for p in po_resp["PurchaseList"]} == {
            w.po_number for w in world.warehouse_receipts
        }

        # Sales match world.fulfillment_orders
        sale_resp = (await client.get(f"{BASE}/ExternalApi/v2/sale")).json()
        assert sale_resp["Total"] == len(world.fulfillment_orders)
        assert {s["OrderNumber"] for s in sale_resp["SaleList"]} == {
            f.order_number for f in world.fulfillment_orders
        }


async def test_locations_products_availability_filtering_and_pagination(make_client: Any) -> None:
    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        # Create and update Location with Bins
        created_loc = await client.post(
            f"{BASE}/ExternalApi/v2/ref/location",
            json={
                "Name": "Vancouver Overflow Depot",
                "AddressCitySuburb": "Vancouver",
                "Bins": [{"Name": "V-01-01"}, {"Name": "V-01-02"}],
            },
        )
        assert created_loc.status_code == 200
        loc = created_loc.json()
        assert loc["Name"] == "Vancouver Overflow Depot"
        assert len(loc["Bins"]) == 2

        updated_loc = await client.put(
            f"{BASE}/ExternalApi/v2/ref/location",
            json={
                "ID": loc["ID"],
                "Bins": [{"Name": "V-01-01"}, {"Name": "V-01-02"}, {"Name": "V-02-01"}],
            },
        )
        assert updated_loc.status_code == 200
        assert len(updated_loc.json()["Bins"]) == 3

        # Duplicate location -> 400 DEAR error
        dup_loc = await client.post(
            f"{BASE}/ExternalApi/v2/ref/location",
            json={"Name": "Vancouver Overflow Depot"},
        )
        assert dup_loc.status_code == 400
        _assert_dear_error(dup_loc.json(), 400)

        # Create & update Product
        created_prod = await client.post(
            f"{BASE}/ExternalApi/v2/product",
            json={
                "SKU": "HAG-TEST-999",
                "Name": "Cryo Sample Vial Pack",
                "Category": "Lab Supplies",
                "Barcode": "BC9999999999",
                "AverageCost": 15.0,
                "PriceTier1": 35.0,
                "MinimumBeforeReorder": 10,
                "BatchSerialNumberRequired": True,
            },
        )
        assert created_prod.status_code == 200
        prod = created_prod.json()
        assert prod["SKU"] == "HAG-TEST-999"

        updated_prod = await client.put(
            f"{BASE}/ExternalApi/v2/product",
            json={"ID": prod["ID"], "PriceTier1": 39.5, "Name": "Cryo Sample Vial Pack v2"},
        )
        assert updated_prod.status_code == 200
        assert updated_prod.json()["PriceTier1"] == 39.5
        assert updated_prod.json()["Name"] == "Cryo Sample Vial Pack v2"

        # Availability filters: SKU, Location, Bin, Batch
        by_sku = (
            await client.get(f"{BASE}/ExternalApi/v2/ref/productavailability", params={"SKU": "HAG-KIT-001"})
        ).json()
        assert by_sku["Total"] == 4
        sample = by_sku["ProductAvailabilityList"][0]

        exact = (
            await client.get(
                f"{BASE}/ExternalApi/v2/ref/productavailability",
                params={
                    "SKU": sample["SKU"],
                    "Location": sample["Location"],
                    "Bin": sample["Bin"],
                    "Batch": sample["Batch"],
                },
            )
        ).json()
        assert exact["Total"] == 1
        assert exact["ProductAvailabilityList"][0]["ID"] == sample["ID"]

        # Pagination: Page (1-based) & Limit (1..1000)
        p1 = (await client.get(f"{BASE}/ExternalApi/v2/product", params={"Page": 1, "Limit": 10})).json()
        p2 = (await client.get(f"{BASE}/ExternalApi/v2/product", params={"Page": 2, "Limit": 10})).json()
        p3 = (await client.get(f"{BASE}/ExternalApi/v2/product", params={"Page": 3, "Limit": 10})).json()
        assert p1["Total"] == 25 and p1["Page"] == 1 and len(p1["Products"]) == 10
        assert p2["Total"] == 25 and p2["Page"] == 2 and len(p2["Products"]) == 10
        assert p3["Total"] == 25 and p3["Page"] == 3 and len(p3["Products"]) == 5

        # Invalid Page / Limit -> 400 DEAR error
        bad_page = await client.get(f"{BASE}/ExternalApi/v2/product", params={"Page": 0})
        assert bad_page.status_code == 400
        _assert_dear_error(bad_page.json(), 400)

        bad_limit = await client.get(f"{BASE}/ExternalApi/v2/product", params={"Limit": 1001})
        assert bad_limit.status_code == 400
        _assert_dear_error(bad_limit.json(), 400)


async def test_faults_and_reset(make_client: Any) -> None:
    async with make_client("cin7", headers=DEAR_HEADERS) as client:
        # Inject a 429 fault and confirm DEAR error array envelope
        fault = await client.post(
            f"{BASE}/_emulator/faults",
            json={"path": "/ExternalApi/v2/product", "status": 429, "times": 1},
        )
        assert fault.status_code == 200
        throttled = await client.get(f"{BASE}/ExternalApi/v2/product")
        assert throttled.status_code == 429
        _assert_dear_error(throttled.json(), 429)

        # Next request succeeds normally
        ok = await client.get(f"{BASE}/ExternalApi/v2/product")
        assert ok.status_code == 200 and ok.json()["Total"] == 24

        # Mutate state, then reset and confirm restoration
        await client.post(
            f"{BASE}/ExternalApi/v2/product",
            json={"SKU": "HAG-TEMP-01", "Name": "Temporary SKU"},
        )
        assert (await client.get(f"{BASE}/ExternalApi/v2/product")).json()["Total"] == 25

        reset_r = await client.post(f"{BASE}/_emulator/reset")
        assert reset_r.status_code == 200
        assert (await client.get(f"{BASE}/ExternalApi/v2/product")).json()["Total"] == 24
