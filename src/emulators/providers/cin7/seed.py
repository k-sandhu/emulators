"""Deterministic seeding for Cin7 Core (DEAR Inventory) from ``ctx.world``."""

from __future__ import annotations

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import availability_key


def _address_dict(addr: object) -> Record:
    return {
        "Line1": getattr(addr, "street", ""),
        "Line2": "",
        "City": getattr(addr, "city", ""),
        "State": getattr(addr, "state", ""),
        "Postcode": getattr(addr, "postal_code", ""),
        "Country": getattr(addr, "country", ""),
    }


def seed(ctx: ProviderContext) -> None:
    """Project Halcyon Advisory Group operational world records into DEAR v2 wire state."""
    world = ctx.world
    anchor_iso = isoformat_z(world.anchor)

    # Index world entities for O(1) lookups.
    wh_by_id = {wh.id: wh for wh in world.warehouses}
    sku_by_id = {sku.id: sku for sku in world.inventory_skus}
    vendor_by_id = {v.id: v for v in world.vendors}
    client_by_id = {c.id: c for c in world.clients}

    # Pre-group bin codes per warehouse from stock_positions.
    bins_by_wh: dict[str, list[str]] = {wh.id: [] for wh in world.warehouses}
    seen_bins: dict[str, set[str]] = {wh.id: set() for wh in world.warehouses}
    for pos in world.stock_positions:
        if pos.warehouse_id in seen_bins and pos.bin_code and pos.bin_code not in seen_bins[pos.warehouse_id]:
            seen_bins[pos.warehouse_id].add(pos.bin_code)
            bins_by_wh[pos.warehouse_id].append(pos.bin_code)

    # 1. Locations & Bins
    locations_coll = ctx.store["locations"]
    loc_id_by_wh: dict[str, str] = {}
    for idx, wh in enumerate(world.warehouses, start=1):
        loc_id = stable_guid("cin7", "location", wh.id)
        loc_id_by_wh[wh.id] = loc_id
        bins = [
            {
                "ID": stable_guid("cin7", "bin", wh.id, bcode),
                "Name": bcode,
                "IsDeprecated": False,
                "IsStaging": False,
            }
            for bcode in sorted(bins_by_wh[wh.id])
        ]
        locations_coll.put_as(
            loc_id,
            {
                "ID": loc_id,
                "Name": wh.name,
                "Code": wh.code,
                "IsDefault": idx == 1,
                "IsDeprecated": not wh.active,
                "Bins": bins,
                "FixedAssetsLocation": False,
                "ParentID": None,
                "ReferenceCount": len(bins),
                "AddressLine1": wh.address.street,
                "AddressLine2": "",
                "AddressCitySuburb": wh.address.city,
                "AddressStateProvince": wh.address.state,
                "AddressZipPostCode": wh.address.postal_code,
                "AddressCountry": wh.address.country,
                "PickZones": ",".join(wh.zones),
                "IsShopfloor": False,
                "IsCoMan": False,
                "IsStaging": False,
                "AllowNegativeInventory": False,
            },
        )

    default_location_name = world.warehouses[0].name if world.warehouses else "Main Warehouse"

    # 2. Suppliers & Customers reference maps
    suppliers_coll = ctx.store["_suppliers"]
    supplier_id_by_vid: dict[str, str] = {}
    for vendor in world.vendors:
        sid = stable_guid("cin7", "supplier", vendor.id)
        supplier_id_by_vid[vendor.id] = sid
        suppliers_coll.put_as(
            sid,
            {
                "ID": sid,
                "WorldVendorID": vendor.id,
                "Name": vendor.name,
                "Email": vendor.email,
                "Phone": vendor.phone,
                "PaymentTerm": f"{vendor.payment_terms_days} days",
            },
        )

    customers_coll = ctx.store["_customers"]
    customer_id_by_cid: dict[str, str] = {}
    for client in world.clients:
        cid = stable_guid("cin7", "customer", client.id)
        customer_id_by_cid[client.id] = cid
        customers_coll.put_as(
            cid,
            {
                "ID": cid,
                "WorldClientID": client.id,
                "Name": client.name,
                "Phone": client.phone,
                "Address": _address_dict(client.address),
                "PaymentTerm": f"{client.payment_terms_days} days",
            },
        )

    # 3. Products / SKUs
    products_coll = ctx.store["products"]
    prod_id_by_sku_id: dict[str, str] = {}
    for sku in world.inventory_skus:
        pid = stable_guid("cin7", "product", sku.id)
        prod_id_by_sku_id[sku.id] = pid
        if sku.track_expiry:
            costing = "FEFO - Batch"
        elif sku.track_lots:
            costing = "FIFO - Batch"
        else:
            costing = "FIFO"
        products_coll.put_as(
            pid,
            {
                "ID": pid,
                "SKU": sku.sku,
                "Name": sku.name,
                "Category": sku.category,
                "Brand": "Halcyon",
                "Type": "Stock",
                "CostingMethod": costing,
                "DropShipMode": "No Drop Ship",
                "DefaultLocation": default_location_name,
                "Length": sku.length_in,
                "Width": sku.width_in,
                "Height": sku.height_in,
                "DimensionsUnits": "in",
                "Weight": sku.weight_oz,
                "WeightUnits": "oz",
                "UOM": "Item",
                "Barcode": sku.barcode,
                "MinimumBeforeReorder": sku.reorder_point,
                "ReorderQuantity": sku.reorder_point * 2,
                "AverageCost": sku.unit_cost,
                "PriceTier1": sku.unit_price,
                "PriceTiers": {"Tier 1": sku.unit_price},
                "Status": "Active",
                "BatchSerialNumberRequired": sku.track_lots,
                "StockLocator": "",
                "Sellable": True,
                "PickZones": "COLD-CHAIN-B" if sku.track_expiry else "AMBIENT-A",
                "LastModifiedOn": anchor_iso,
            },
        )

    # 4. Product Availability (1-to-1 from ctx.world.stock_positions)
    avail_coll = ctx.store["availability"]
    bin_by_wh_sku: dict[tuple[str, str], str] = {}
    for pos in world.stock_positions:
        wh = wh_by_id[pos.warehouse_id]
        sku = sku_by_id[pos.sku_id]
        pid = prod_id_by_sku_id[pos.sku_id]
        bin_by_wh_sku[(pos.warehouse_id, pos.sku_id)] = pos.bin_code
        expiry_iso = f"{pos.expiration_date.isoformat()}T00:00:00Z" if pos.expiration_date else None
        key = availability_key(pid, wh.name, pos.bin_code, pos.lot_number)
        avail_coll.put_as(
            key,
            {
                "ID": pid,
                "SKU": pos.sku,
                "Name": sku.name,
                "Barcode": sku.barcode,
                "Location": wh.name,
                "Bin": pos.bin_code,
                "Batch": pos.lot_number,
                "ExpiryDate": expiry_iso,
                "OnHand": float(pos.on_hand),
                "Allocated": float(pos.committed),
                "Available": float(pos.fulfillable),
                "OnOrder": float(pos.awaiting),
                "StockOnHand": float(pos.on_hand),
                "InTransit": float(pos.in_transfer),
                "NextDeliveryDate": None,
            },
        )

    # 5. Purchase Orders (from ctx.world.warehouse_receipts)
    purchases_coll = ctx.store["purchases"]
    wro_status_map = {
        "Awaiting": ("ORDERED", "AUTHORISED", "NOT RECEIVED"),
        "Arrived": ("ORDERED", "AUTHORISED", "NOT RECEIVED"),
        "Processing": ("RECEIVING", "AUTHORISED", "PARTIALLY RECEIVED"),
        "Completed": ("COMPLETED", "AUTHORISED", "RECEIVED"),
        "Cancelled": ("VOIDED", "VOIDED", "VOIDED"),
    }
    for wro in world.warehouse_receipts:
        purchase_id = stable_guid("cin7", "purchase", wro.id)
        wh = wh_by_id[wro.warehouse_id]
        vendor = vendor_by_id[wro.vendor_id]
        p_status, o_status, sr_status = wro_status_map[wro.status]
        order_lines: list[Record] = []
        received_lines: list[Record] = []
        subtotal = 0.0
        for line in wro.lines:
            sku = sku_by_id[line.sku_id]
            pid = prod_id_by_sku_id[line.sku_id]
            line_total = round(line.expected_qty * sku.unit_cost, 2)
            subtotal = round(subtotal + line_total, 2)
            order_lines.append(
                {
                    "ProductID": pid,
                    "SKU": sku.sku,
                    "Name": sku.name,
                    "Quantity": float(line.expected_qty),
                    "Price": sku.unit_cost,
                    "Discount": 0.0,
                    "Tax": 0.0,
                    "Total": line_total,
                    "ReceivedQuantity": float(line.received_qty),
                }
            )
            if line.received_qty > 0:
                rec_date = isoformat_z(wro.completed_at or wro.arrived_at or wro.expected_arrival)
                exp_iso = f"{line.expiration_date.isoformat()}T00:00:00Z" if line.expiration_date else None
                received_lines.append(
                    {
                        "Date": rec_date,
                        "Quantity": float(line.received_qty),
                        "ProductID": pid,
                        "SKU": sku.sku,
                        "Name": sku.name,
                        "Location": wh.name,
                        "LocationID": loc_id_by_wh[wh.id],
                        "Bin": bin_by_wh_sku.get((wh.id, sku.id), ""),
                        "BatchSN": line.lot_number,
                        "ExpiryDate": exp_iso,
                        "Received": True,
                    }
                )
        sr_sub_status = (
            "AUTHORISED"
            if sr_status == "RECEIVED"
            else ("PARTIALLY RECEIVED" if sr_status == "PARTIALLY RECEIVED" else sr_status)
        )
        purchases_coll.put_as(
            purchase_id,
            {
                "ID": purchase_id,
                "SupplierID": supplier_id_by_vid[vendor.id],
                "Supplier": vendor.name,
                "OrderNumber": wro.po_number,
                "Status": p_status,
                "OrderDate": isoformat_z(wro.expected_arrival),
                "RequiredBy": isoformat_z(wro.expected_arrival),
                "Location": wh.name,
                "CurrencyRate": 1.0,
                "TaxRule": "Tax Exempt",
                "OrderStatus": o_status,
                "StockReceivedStatus": sr_status,
                "InvoiceStatus": "NOT INVOICED",
                "Order": {
                    "TaskID": purchase_id,
                    "Status": o_status,
                    "Memo": f"Seeded from {wro.id}",
                    "Lines": order_lines,
                    "TotalBeforeTax": subtotal,
                    "Tax": 0.0,
                    "Total": subtotal,
                },
                "StockReceived": {
                    "TaskID": purchase_id,
                    "Status": sr_sub_status,
                    "Lines": received_lines,
                },
            },
        )

    # 6. Sales Orders & Fulfilments (from ctx.world.fulfillment_orders)
    sales_coll = ctx.store["sales"]
    fo_status_map = {
        "Processing": ("ORDERED", "AUTHORISED", "NOT FULFILLED", "NOT PICKED", "NOT PACKED", "NOT SHIPPED"),
        "Completed": ("COMPLETED", "AUTHORISED", "FULFILLED", "PICKED", "PACKED", "SHIPPED"),
        "Cancelled": ("VOIDED", "VOIDED", "VOIDED", "VOIDED", "VOIDED", "VOIDED"),
        "Exception": (
            "BACKORDERED",
            "AUTHORISED",
            "NOT FULFILLED",
            "NOT PICKED",
            "NOT PACKED",
            "NOT SHIPPED",
        ),
        "OnHold": ("DRAFT", "DRAFT", "NOT AVAILABLE", "NOT AVAILABLE", "NOT AVAILABLE", "NOT AVAILABLE"),
    }
    for fo in world.fulfillment_orders:
        sale_id = stable_guid("cin7", "sale", fo.id)
        fulfil_task_id = stable_guid("cin7", "fulfilment", fo.id)
        client = client_by_id[fo.client_id]
        wh = wh_by_id[fo.warehouse_id]
        s_status, o_status, f_status, pick_st, pack_st, ship_st = fo_status_map[fo.status]
        order_lines = []
        subtotal = 0.0
        for line in fo.lines:
            sku = sku_by_id[line.sku_id]
            pid = prod_id_by_sku_id[line.sku_id]
            line_total = round(line.quantity * line.unit_price, 2)
            subtotal = round(subtotal + line_total, 2)
            order_lines.append(
                {
                    "ProductID": pid,
                    "SKU": sku.sku,
                    "Name": sku.name,
                    "Quantity": float(line.quantity),
                    "Price": line.unit_price,
                    "Discount": 0.0,
                    "Tax": 0.0,
                    "Total": line_total,
                }
            )
        ship_addr = _address_dict(fo.destination)
        pick_lines: list[Record] = []
        pack_lines: list[Record] = []
        ship_lines: list[Record] = []
        if fo.status == "Completed":
            for ol in order_lines:
                sku_match = next(s for s in world.inventory_skus if s.sku == ol["SKU"])
                bcode = bin_by_wh_sku.get((wh.id, sku_match.id), "")
                pick_lines.append(
                    {
                        "ProductID": ol["ProductID"],
                        "SKU": ol["SKU"],
                        "Name": ol["Name"],
                        "Location": wh.name,
                        "LocationID": loc_id_by_wh[wh.id],
                        "Bin": bcode,
                        "Quantity": ol["Quantity"],
                    }
                )
                pack_lines.append(
                    {
                        "ProductID": ol["ProductID"],
                        "SKU": ol["SKU"],
                        "Name": ol["Name"],
                        "Location": wh.name,
                        "LocationID": loc_id_by_wh[wh.id],
                        "Box": "Box 1",
                        "Quantity": ol["Quantity"],
                    }
                )
            ship_lines.append(
                {
                    "ShipmentDate": isoformat_z(fo.shipped_at or fo.created_at),
                    "Carrier": fo.carrier,
                    "Box": "Box 1",
                    "TrackingNumber": fo.tracking_number,
                    "TrackingURL": "",
                    "IsShipped": True,
                }
            )
        fulfilment: Record = {
            "TaskID": fulfil_task_id,
            "FulfillmentNumber": 1,
            "FulFilmentStatus": f_status,
            "Pick": {
                "Status": "AUTHORISED" if fo.status == "Completed" else pick_st,
                "Lines": pick_lines,
            },
            "Pack": {
                "Status": "AUTHORISED" if fo.status == "Completed" else pack_st,
                "Lines": pack_lines,
            },
            "Ship": {
                "Status": "AUTHORISED" if fo.status == "Completed" else ship_st,
                "RequireBy": None,
                "ShippingAddress": ship_addr,
                "ShippingNotes": "",
                "Lines": ship_lines,
            },
        }
        sales_coll.put_as(
            sale_id,
            {
                "ID": sale_id,
                "Customer": client.name,
                "CustomerID": customer_id_by_cid[client.id],
                "CustomerReference": fo.reference_id,
                "OrderNumber": fo.order_number,
                "Status": s_status,
                "SaleOrderDate": isoformat_z(fo.created_at),
                "Location": wh.name,
                "Carrier": fo.carrier,
                "ShippingMethod": fo.shipping_method,
                "ShippingAddress": ship_addr,
                "CurrencyRate": 1.0,
                "OrderStatus": o_status,
                "FulFilmentStatus": f_status,
                "CombinedPickingStatus": pick_st,
                "CombinedPackingStatus": pack_st,
                "CombinedShippingStatus": ship_st,
                "Order": {
                    "SaleID": sale_id,
                    "Status": o_status,
                    "Memo": f"Seeded from {fo.id}",
                    "Lines": order_lines,
                    "TotalBeforeTax": subtotal,
                    "Tax": 0.0,
                    "Total": subtotal,
                },
                "Fulfilments": [fulfilment],
            },
        )

    # 7. Seed one DRAFT stock transfer (does not alter stock_positions)
    if len(world.warehouses) >= 2 and world.inventory_skus:
        src_wh = world.warehouses[0]
        dst_wh = world.warehouses[1]
        first_sku = world.inventory_skus[0]
        transfer_id = stable_guid("cin7", "transfer", "seed-0001")
        ctx.store["stock_transfers"].put_as(
            transfer_id,
            {
                "TaskID": transfer_id,
                "Number": "ST-00001",
                "From": loc_id_by_wh[src_wh.id],
                "FromLocation": src_wh.name,
                "To": loc_id_by_wh[dst_wh.id],
                "ToLocation": dst_wh.name,
                "Status": "DRAFT",
                "DepartureDate": None,
                "CompletionDate": None,
                "RequiredByDate": anchor_iso,
                "CostDistributionType": "Cost",
                "InTransitAccount": "Inventory In Transit",
                "Reference": "Initial rebalancing draft",
                "SkipOrder": False,
                "Lines": [
                    {
                        "ProductID": prod_id_by_sku_id[first_sku.id],
                        "SKU": first_sku.sku,
                        "ProductName": first_sku.name,
                        "TransferQuantity": 10.0,
                        "SourceBin": bin_by_wh_sku.get((src_wh.id, first_sku.id), ""),
                        "DestinationBin": bin_by_wh_sku.get((dst_wh.id, first_sku.id), ""),
                        "BatchSN": None,
                        "ExpiryDate": None,
                        "Location": src_wh.name,
                        "Comments": "",
                    }
                ],
            },
        )

    # Touch empty collections so /_emulator/state and snapshots track them cleanly.
    for coll_name in (
        "stock_adjustments",
        "stocktakes",
        "stock_transactions",
        "webhooks",
        "_webhook_secrets",
    ):
        ctx.store.collection(coll_name)

    ctx.store.meta["sequences"] = {
        "stock_adjustment": 0,
        "stocktake": 0,
        "stock_transfer": 1,
        "purchase": len(world.warehouse_receipts),
        "sale": len(world.fulfillment_orders),
    }
