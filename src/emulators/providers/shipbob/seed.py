"""Deterministic seeding of ShipBob WMS & Inventory state from ``ctx.world``."""

from __future__ import annotations

import re
from datetime import timedelta

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import ALL_SCOPES
from .inventory import (
    add_bin_stock,
    build_inventory_item,
    ensure_fc_entry,
    recompute_inventory,
    record_ledger,
)

_NON_ALNUM = re.compile(r"[^A-Z0-9]+")

_PRODUCT_CATEGORIES = (
    "Fulfillment Starter Pack",
    "Cold-Chain Shipping Kit",
    "Clinical Supply Case",
    "Automation Sensor Module",
    "Enterprise Hardware Kit",
    "Specialty Packaging Bundle",
    "Diagnostic Test Kit",
    "Precision Component Set",
    "Retail Display Unit",
    "Warehouse Scanner Dock",
    "Thermal Label Roll Pack",
    "Protective Transit Case",
)

_LOT_TRACKED_INDICES = frozenset({2, 3, 6, 12, 19, 20, 21})


def _sku_code(name: str, index: int) -> str:
    tokens = _NON_ALNUM.sub("", name.upper())[:4] or "ITEM"
    return f"HAL-{tokens}-{index:03d}"


def seed(ctx: ProviderContext) -> None:
    """Populate channels, FCs, products, inventory, orders, WROs, returns, transfers, and cycle counts."""
    world = ctx.world
    anchor = world.anchor
    read_only_scopes = [s for s in ALL_SCOPES if s.endswith("_read")]

    # 1. Channels (3 merchant channels)
    channels_coll = ctx.store.collection("channels")
    merchant_channels = [
        {
            "id": 1001,
            "name": "Halcyon Direct Storefront",
            "application_name": "Halcyon Direct",
            "scopes": list(ALL_SCOPES),
            "write_enabled": True,
            "_is_merchant_channel": True,
        },
        {
            "id": 1002,
            "name": "Halcyon B2B Wholesale",
            "application_name": "Halcyon B2B",
            "scopes": list(ALL_SCOPES),
            "write_enabled": True,
            "_is_merchant_channel": True,
        },
        {
            "id": 1003,
            "name": "Read-Only Marketplace",
            "application_name": "Halcyon Marketplace",
            "scopes": read_only_scopes,
            "write_enabled": False,
            "_is_merchant_channel": True,
        },
    ]
    for ch in merchant_channels:
        channels_coll.put(ch)

    # Register default OAuth client
    ctx.tokens.register_client(
        "shipbob-test-client",
        "shipbob-test-secret",
        name="Halcyon WMS Integration",
    )

    # 2. Fulfillment Centers / Locations from ctx.world.offices
    fc_coll = ctx.store.collection("fulfillment_centers")
    fcs: list[Record] = []
    for idx, office in enumerate(world.offices, 1):
        bins = [
            "A-01-01",
            "A-01-02",
            "A-02-01",
            "A-02-02",
            "B-01-01",
            "B-02-04",
            "B-03-01",
            "C-01-01",
            "C-01-02",
        ]
        fc_rec: Record = {
            "id": idx,
            "name": f"ShipBob {office.address.city} ({office.id.upper()})",
            "code": f"FC-{office.id[:3].upper()}-{idx:02d}",
            "active": True,
            "is_active": True,
            "address": {
                "address1": office.address.street,
                "address2": "",
                "city": office.address.city,
                "state": office.address.state,
                "zip_code": office.address.postal_code,
                "country": office.address.country,
                "country_code": office.address.country_code,
            },
            "timezone": office.timezone,
            "phone_number": office.phone,
            "email": f"fc-{office.id}@{world.org.domain}",
            "services": ["Fulfillment", "Receiving", "Returns"],
            "zones": [
                {
                    "zone_code": "A",
                    "name": "Fast-Moving Pick Zone",
                    "aisles": ["A-01-01", "A-01-02", "A-02-01", "A-02-02"],
                },
                {
                    "zone_code": "B",
                    "name": "Bulk & Pallet Storage",
                    "aisles": ["B-01-01", "B-02-04", "B-03-01"],
                },
                {
                    "zone_code": "C",
                    "name": "Lot & Controlled Storage",
                    "aisles": ["C-01-01", "C-01-02"],
                },
            ],
            "bins": bins,
        }
        fc_coll.put(fc_rec)
        fcs.append(fc_rec)

    # 3. Products & Inventory Items (24 items derived deterministically from ctx.world.clients)
    products_coll = ctx.store.collection("products")
    inv_coll = ctx.store.collection("inventory")

    clients = world.clients[:24]
    for idx, client in enumerate(clients, 1):
        prod_id = 10000 + idx
        inv_id = 50000 + idx
        sku = _sku_code(client.name, idx)
        ref_id = f"REF-{client.id.upper()}"
        category = _PRODUCT_CATEGORIES[(idx - 1) % len(_PRODUCT_CATEGORIES)]
        is_bundle = idx in (22, 23)
        is_digital = idx == 24
        is_lot = idx in _LOT_TRACKED_INDICES

        if is_bundle:
            name = f"{client.name} Executive Bundle"
        elif is_digital:
            name = f"{client.name} Digital Compliance License"
        else:
            name = f"{client.name} {category}"

        channel = merchant_channels[0] if idx % 3 != 0 else merchant_channels[1]
        barcode = f"8400{prod_id:08d}"
        upc = barcode[:12]
        gtin = f"00{upc}"
        unit_price = round(19.5 + (idx * 7.25) % 140.0, 2)
        length = round(6.0 + (idx % 6) * 1.5, 1)
        width = round(4.0 + (idx % 5) * 1.2, 1)
        height = round(2.5 + (idx % 4) * 1.0, 1)
        weight = 0.0 if is_digital else round(8.0 + (idx % 10) * 4.5, 1)
        created_dt = anchor - timedelta(days=90 - idx)

        inv_item = build_inventory_item(
            ctx,
            inv_id=inv_id,
            name=name,
            sku=sku,
            reference_id=ref_id,
            is_digital=is_digital,
            is_lot=is_lot,
        )

        if not is_digital and not is_bundle:
            # Distribute deterministic stock across FCs with realistic bin/lot records
            for fc_idx, _fc in enumerate(fcs, 1):
                fc_entry = ensure_fc_entry(ctx, inv_item, fc_idx)
                if idx == 21:
                    # Low-stock SKU for easy OutOfStock testing
                    qty_a = 2 if fc_idx == 1 else 0
                    qty_b = 0
                else:
                    qty_a = 40 + ((idx * 13 + fc_idx * 17) % 80)
                    qty_b = 20 + ((idx * 7 + fc_idx * 11) % 45)
                lot_no = f"LOT-2026-{idx:03d}" if is_lot else None
                exp_date = f"2027-{((idx % 12) + 1):02d}-28" if is_lot else None
                primary_bin = "C-01-01" if is_lot else "A-01-01"
                secondary_bin = "C-01-02" if is_lot else "B-02-04"
                if qty_a > 0:
                    add_bin_stock(
                        fc_entry,
                        qty_a,
                        bin_code=primary_bin,
                        lot_number=lot_no,
                        expiration_date=exp_date,
                    )
                if qty_b > 0:
                    add_bin_stock(
                        fc_entry,
                        qty_b,
                        bin_code=secondary_bin,
                        lot_number=f"LOT-2026-{idx:03d}B" if is_lot else None,
                        expiration_date=f"2027-{(((idx + 3) % 12) + 1):02d}-28" if is_lot else None,
                    )
            recompute_inventory(inv_item)
            fc1_entry = ensure_fc_entry(ctx, inv_item, 1)
            if fc1_entry["onhand_quantity"] > 0:
                record_ledger(
                    ctx,
                    inv_item,
                    fc1_entry,
                    change_type="opening_balance",
                    quantity_delta=int(fc1_entry["onhand_quantity"]),
                    previous_onhand=0,
                    new_onhand=int(fc1_entry["onhand_quantity"]),
                    bin_code="C-01-01" if is_lot else "A-01-01",
                    lot_number=f"LOT-2026-{idx:03d}" if is_lot else None,
                    expiration_date=f"2027-{((idx % 12) + 1):02d}-28" if is_lot else None,
                    reason="Initial seeded stock balance",
                    reference_type="seed",
                    created_date=isoformat_z(ctx.world.anchor),
                    actor="system",
                )
        inv_coll.put(inv_item)

        if is_bundle:
            comp_a = 50001 if idx == 22 else 50003
            comp_b = 50002 if idx == 22 else 50004
            inv_a = inv_coll.get(str(comp_a))
            inv_b = inv_coll.get(str(comp_b))
            fulfillable_items = [
                {"id": comp_a, "name": inv_a["name"], "quantity": 1},
                {"id": comp_b, "name": inv_b["name"], "quantity": 1},
            ]
            bundle_root: Record | None = {
                "bundle_id": prod_id,
                "components": [
                    {"inventory_id": comp_a, "quantity": 1},
                    {"inventory_id": comp_b, "quantity": 1},
                ],
            }
        else:
            fulfillable_items = [{"id": inv_id, "name": name, "quantity": 1}]
            bundle_root = None

        product: Record = {
            "id": prod_id,
            "reference_id": ref_id,
            "sku": sku,
            "name": name,
            "barcode": barcode,
            "gtin": gtin,
            "upc": upc,
            "unit_price": unit_price,
            "created_date": isoformat_z(created_dt),
            "channel": {"id": int(channel["id"]), "name": channel["name"]},
            "is_bundle": is_bundle,
            "is_digital": is_digital,
            "is_lot": is_lot,
            "length": length,
            "width": width,
            "height": height,
            "weight": weight,
            "dimensions": {
                "length": length,
                "width": width,
                "height": height,
                "weight": weight,
            },
            "fulfillable_inventory_items": fulfillable_items,
            "bundle_root_information": bundle_root,
            "taxonomy": {"id": (idx % 6) + 1, "name": client.industry},
        }
        products_coll.put(product)

    # 4. Seed 20 Orders & Shipments across Processing, Completed, Exception, OnHold
    orders_coll = ctx.store.collection("orders")
    shipments_coll = ctx.store.collection("shipments")
    status_plan = ["Processing"] * 8 + ["Completed"] * 8 + ["Exception"] * 2 + ["OnHold"] * 2
    shipping_methods = ("Standard", "Expedited", "Overnight")

    for idx, (client, status) in enumerate(zip(clients[:20], status_plan, strict=True), 1):
        order_id = 20000 + idx
        shipment_id = 60000 + idx
        channel = merchant_channels[0] if idx % 2 == 1 else merchant_channels[1]
        order_type = "DTC" if channel["id"] == 1001 else "B2B"
        method = shipping_methods[(idx - 1) % len(shipping_methods)]
        created_dt = anchor - timedelta(days=22 - idx, hours=idx % 8)
        created_iso = isoformat_z(created_dt)

        contact = world.person(client.primary_contact_id)
        prod_idx = ((idx - 1) % 18) + 1
        prod = products_coll.get(str(10000 + prod_idx))
        inv_id = 50000 + prod_idx
        inv_item = inv_coll.get(str(inv_id))
        qty = (idx % 3) + 1

        # Pick FC matching client country when available
        fc = next(
            (f for f in fcs if f["address"]["country_code"] == client.address.country_code),
            fcs[(idx - 1) % len(fcs)],
        )
        fc_id = int(fc["id"])
        fc_entry = ensure_fc_entry(ctx, inv_item, fc_id)

        if status in ("Processing", "OnHold"):
            fc_entry["committed_quantity"] = int(fc_entry["committed_quantity"]) + qty
        elif status == "Exception":
            fc_entry["backordered_quantity"] = int(fc_entry["backordered_quantity"]) + qty
            fc_entry["exception_quantity"] = int(fc_entry["exception_quantity"]) + qty

        tracking: Record | None = None
        actual_fulfillment_date: str | None = None
        delivery_status: str | None = None
        timeline: list[Record] = [
            {
                "event": "Created",
                "description": f"Order received and assigned to {fc['name']}.",
                "timestamp": created_iso,
            }
        ]
        logs: list[Record] = [
            {
                "log_type_id": 1,
                "log_type_name": "Created",
                "log_type_text": f"Order received and assigned to {fc['name']}.",
                "timestamp": created_iso,
            }
        ]

        if status == "Completed":
            shipped_iso = isoformat_z(created_dt + timedelta(hours=6))
            delivered_iso = isoformat_z(created_dt + timedelta(days=3))
            carrier = "UPS" if method != "Standard" else "USPS"
            trk_no = f"1Z999AA{shipment_id:010d}" if carrier == "UPS" else f"9400111899{shipment_id:012d}"
            tracking = {
                "tracking_number": trk_no,
                "carrier": carrier,
                "carrier_service": method,
                "tracking_url": f"https://track.shipbob.example/{carrier.lower()}/{trk_no}",
                "shipped_date": shipped_iso,
                "delivered_date": delivered_iso,
            }
            actual_fulfillment_date = shipped_iso
            delivery_status = "Delivered"
            status_details = [{"id": 30, "name": "Delivered", "description": "Delivered to recipient"}]
            timeline.extend(
                [
                    {"event": "Packed", "description": "Shipment packed in Box.", "timestamp": shipped_iso},
                    {
                        "event": "Shipped",
                        "description": f"Shipped via {carrier} ({trk_no}).",
                        "timestamp": shipped_iso,
                    },
                    {
                        "event": "Delivered",
                        "description": "Carrier confirmed delivery.",
                        "timestamp": delivered_iso,
                    },
                ]
            )
            logs.extend(
                [
                    {
                        "log_type_id": 2,
                        "log_type_name": "Packed",
                        "log_type_text": "Packed in Box.",
                        "timestamp": shipped_iso,
                    },
                    {
                        "log_type_id": 3,
                        "log_type_name": "Shipped",
                        "log_type_text": f"Shipped via {carrier}.",
                        "timestamp": shipped_iso,
                    },
                    {
                        "log_type_id": 4,
                        "log_type_name": "Delivered",
                        "log_type_text": "Delivered.",
                        "timestamp": delivered_iso,
                    },
                ]
            )
        elif status == "Exception":
            status_details = [
                {"id": 2, "name": "OutOfStock", "description": "Insufficient fulfillable inventory"}
            ]
            timeline.append(
                {
                    "event": "Exception",
                    "description": "Shipment held in OutOfStock exception.",
                    "timestamp": created_iso,
                }
            )
            logs.append(
                {
                    "log_type_id": 2,
                    "log_type_name": "Exception",
                    "log_type_text": "OutOfStock exception.",
                    "timestamp": created_iso,
                }
            )
        elif status == "OnHold":
            status_details = [{"id": 40, "name": "OnHold", "description": "Awaiting address confirmation"}]
            timeline.append(
                {
                    "event": "OnHold",
                    "description": "Shipment placed on hold pending address verification.",
                    "timestamp": created_iso,
                }
            )
            logs.append(
                {
                    "log_type_id": 2,
                    "log_type_name": "OnHold",
                    "log_type_text": "Pending address verification.",
                    "timestamp": created_iso,
                }
            )
        else:
            status_details = [
                {"id": 1, "name": "Processing", "description": "Inventory allocated and ready to pick"}
            ]

        recipient: Record = {
            "name": contact.display_name,
            "email": contact.email,
            "phone_number": contact.phone_business or client.phone,
            "address": {
                "address1": client.address.street,
                "address2": "",
                "city": client.address.city,
                "state": client.address.state,
                "zip_code": client.address.postal_code,
                "country": client.address.country,
            },
        }
        order_products = [
            {
                "id": int(prod["id"]),
                "reference_id": prod["reference_id"],
                "sku": prod["sku"],
                "name": prod["name"],
                "quantity": qty,
                "unit_price": prod["unit_price"],
                "is_digital": False,
                "inventory_items": [{"id": inv_id, "name": inv_item["name"], "quantity": qty}],
            }
        ]
        shipment: Record = {
            "id": shipment_id,
            "order_id": order_id,
            "reference_id": f"ORD-REF-{idx:04d}",
            "order_number": f"ORD-{order_id}",
            "created_date": created_iso,
            "status": status,
            "status_details": status_details,
            "shipping_method": method,
            "location": {"id": fc_id, "name": fc["name"]},
            "channel": {"id": int(channel["id"]), "name": channel["name"]},
            "recipient": recipient,
            "products": order_products,
            "measurements": {
                "total_weight_oz": round(float(prod["weight"]) * qty, 2),
                "length_in": prod["length"],
                "width_in": prod["width"],
                "height_in": prod["height"],
            },
            "tracking": tracking,
            "actual_fulfillment_date": actual_fulfillment_date,
            "delivery_status": delivery_status,
            "packed": status == "Completed",
            "packed_date": actual_fulfillment_date,
            "timeline": timeline,
            "logs": logs,
            "_allocations": [{"inventory_id": inv_id, "quantity": qty}],
            "_is_exception_alloc": status == "Exception",
        }
        shipments_coll.put(shipment)

        ship_summary = {
            k: v for k, v in shipment.items() if not k.startswith("_") and k not in ("timeline", "logs")
        }
        order: Record = {
            "id": order_id,
            "reference_id": f"ORD-REF-{idx:04d}",
            "order_number": f"ORD-{order_id}",
            "created_date": created_iso,
            "purchase_date": created_iso,
            "status": status,
            "shipping_method": method,
            "recipient": recipient,
            "products": order_products,
            "shipments": [ship_summary],
            "channel": {"id": int(channel["id"]), "name": channel["name"]},
            "tags": [client.industry.lower().split()[0], order_type.lower()],
            "type": order_type,
        }
        orders_coll.put(order)

    # 5. Seed 4 Warehouse Receiving Orders (Awaiting, Arrived, Processing, Completed)
    wro_coll = ctx.store.collection("receiving_orders")
    wro_specs = [
        (3001, "PO-2026-1001", "Awaiting", "Package", "OneSkuPerBox", 1, 50001, 50, None, None),
        (
            3002,
            "PO-2026-1002",
            "Arrived",
            "Pallet",
            "MultipleSkuPerBox",
            2,
            50002,
            80,
            "LOT-2026-R02",
            "2027-09-30",
        ),
        (
            3003,
            "PO-2026-1003",
            "Processing",
            "Package",
            "EverythingInOneBox",
            3,
            50003,
            40,
            "LOT-2026-R03",
            "2027-11-30",
        ),
        (
            3004,
            "PO-2026-1004",
            "Completed",
            "FloorLoadedContainer",
            "OneSkuPerBox",
            1,
            50004,
            100,
            None,
            None,
        ),
    ]
    for wid, po, status, pkg_type, box_type, fc_id, inv_id, qty, lot_no, exp_date in wro_specs:
        fc = fcs[fc_id - 1]
        inv_item = inv_coll.get(str(inv_id))
        fc_entry = ensure_fc_entry(ctx, inv_item, fc_id)
        if status != "Completed":
            fc_entry["awaiting_quantity"] = int(fc_entry["awaiting_quantity"]) + qty

        inserted = isoformat_z(anchor - timedelta(days=5))
        expected = isoformat_z(anchor + timedelta(days=2))
        history = [{"id": 1, "status": "Awaiting", "timestamp": inserted}]
        arrived_date = None
        completed_date = None
        if status in ("Arrived", "Processing", "Completed"):
            arrived_date = isoformat_z(anchor - timedelta(days=2))
            history.append({"id": 2, "status": "Arrived", "timestamp": arrived_date})
        if status in ("Processing", "Completed"):
            history.append(
                {"id": 3, "status": "Processing", "timestamp": isoformat_z(anchor - timedelta(days=1))}
            )
        if status == "Completed":
            completed_date = isoformat_z(anchor - timedelta(hours=12))
            history.append({"id": 4, "status": "Completed", "timestamp": completed_date})

        received = qty if status == "Completed" else 0
        wro_rec: Record = {
            "id": wid,
            "purchase_order_number": po,
            "status": status,
            "package_type": pkg_type,
            "box_packaging_type": box_type,
            "fulfillment_center": {"id": fc_id, "name": fc["name"]},
            "expected_arrival_date": expected,
            "insert_date": inserted,
            "last_updated_date": history[-1]["timestamp"],
            "arrived_date": arrived_date,
            "completed_date": completed_date,
            "inventory_quantities": [
                {
                    "inventory_id": inv_id,
                    "sku": inv_item["sku"],
                    "name": inv_item["name"],
                    "expected_quantity": qty,
                    "received_quantity": received,
                    "stowed_quantity": received,
                    "lot_number": lot_no,
                    "expiration_date": exp_date,
                }
            ],
            "boxes": [
                {
                    "box_number": 1,
                    "tracking_number": f"WROTRK{wid:06d}",
                    "box_items": [
                        {
                            "inventory_id": inv_id,
                            "sku": inv_item["sku"],
                            "quantity": qty,
                            "lot_number": lot_no,
                            "expiration_date": exp_date,
                        }
                    ],
                }
            ],
            "status_history": history,
            "channel": {"id": 1001, "name": merchant_channels[0]["name"]},
        }
        wro_coll.put(wro_rec)

    # 6. Seed 3 Returns
    returns_coll = ctx.store.collection("returns")
    return_specs = [
        (4001, "RMA-4001", 60009, "AwaitingArrival", 1, 50001, 2, "Restock"),
        (4002, "RMA-4002", 60010, "Processing", 2, 50002, 1, "Quarantine"),
        (4003, "RMA-4003", 60011, "Completed", 3, 50003, 1, "Restock"),
    ]
    for rid, ref, orig_ship_id, status, fc_id, inv_id, qty, action in return_specs:
        fc = fcs[fc_id - 1]
        inv_item = inv_coll.get(str(inv_id))
        ts = isoformat_z(anchor - timedelta(days=3))
        ret_rec: Record = {
            "id": rid,
            "reference_id": ref,
            "original_shipment_id": orig_ship_id,
            "tracking_number": f"RMA9400{rid:08d}",
            "status": status,
            "fulfillment_center": {"id": fc_id, "name": fc["name"]},
            "channel": {"id": 1001, "name": merchant_channels[0]["name"]},
            "inventory": [
                {
                    "id": inv_id,
                    "name": inv_item["name"],
                    "sku": inv_item["sku"],
                    "quantity": qty,
                    "action_requested": {"action": action, "instructions": f"Standard {action.lower()}"},
                    "action_taken": {"action": action, "quantity": qty} if status == "Completed" else None,
                }
            ],
            "insert_date": ts,
            "completed_date": isoformat_z(anchor - timedelta(days=1)) if status == "Completed" else None,
            "status_history": [{"status": status, "timestamp": ts}],
        }
        returns_coll.put(ret_rec)

    # 7. Seed 1 InTransit Inventory Transfer & 1 Pending Cycle Count
    transfers_coll = ctx.store.collection("inventory_transfers")
    inv5 = inv_coll.get("50005")
    fc2_entry = ensure_fc_entry(ctx, inv5, 2)
    fc2_entry["internal_transfer_quantity"] = int(fc2_entry["internal_transfer_quantity"]) + 15
    transfers_coll.put(
        {
            "id": 7001,
            "status": "InTransit",
            "source_fulfillment_center_id": 1,
            "source_fulfillment_center_name": fcs[0]["name"],
            "destination_fulfillment_center_id": 2,
            "destination_fulfillment_center_name": fcs[1]["name"],
            "items": [
                {
                    "inventory_id": 50005,
                    "sku": inv5["sku"],
                    "name": inv5["name"],
                    "quantity": 15,
                    "received_quantity": 0,
                    "source_bin_code": "A-01-01",
                    "destination_bin_code": "A-01-01",
                    "lot_number": None,
                    "expiration_date": None,
                }
            ],
            "notes": "Rebalancing East Coast stock",
            "created_date": isoformat_z(anchor - timedelta(days=1)),
            "received_date": None,
        }
    )

    # 8. Recompute every inventory item so totals match FC breakdowns and bins exactly
    for item in inv_coll.values():
        recompute_inventory(item)

    # Seed 1 pending cycle count referencing current bin quantity on 50001 at FC 1
    inv1 = inv_coll.get("50001")
    fc1_bin_qty = int(ensure_fc_entry(ctx, inv1, 1)["bins"][0]["quantity"])
    ctx.store.collection("cycle_counts").put(
        {
            "id": 8001,
            "fulfillment_center_id": 1,
            "fulfillment_center_name": fcs[0]["name"],
            "status": "PendingReconciliation",
            "items": [
                {
                    "inventory_id": 50001,
                    "sku": inv1["sku"],
                    "bin_code": "A-01-01",
                    "lot_number": None,
                    "expiration_date": None,
                    "expected_quantity": fc1_bin_qty,
                    "counted_quantity": max(0, fc1_bin_qty - 2),
                    "variance": max(0, fc1_bin_qty - 2) - fc1_bin_qty,
                }
            ],
            "notes": "Weekly Zone A spot check",
            "created_date": isoformat_z(anchor - timedelta(hours=6)),
            "reconciled_date": None,
            "adjustments": [],
        }
    )

    # Initialize monotonic counters cleanly past all seeded IDs
    counters: dict[str, int] = ctx.store.meta.setdefault("_counters", {})
    counters.setdefault("product", 10100)
    counters.setdefault("inventory", 50100)
    counters.setdefault("order", 20100)
    counters.setdefault("shipment", 60100)
    counters.setdefault("wro", 3100)
    counters.setdefault("return", 4100)
    counters.setdefault("transfer", 7100)
    counters.setdefault("cycle_count", 8100)
    counters.setdefault("webhook", 100)
    counters.setdefault("product_ref", 5000)
    counters.setdefault("product_sku", 5000)
