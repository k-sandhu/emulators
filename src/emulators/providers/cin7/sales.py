"""Sales Orders and Pick / Pack / Ship Fulfillment endpoints for Cin7 Core / DEAR v2."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    authenticate,
    emit_webhook,
    fail,
    find_availability_rows,
    next_seq,
    paginate,
    parse_pagination,
    qparam,
    read_json_object,
    recompute_available,
    record_stock_transaction,
    require_admin,
    resolve_location,
    resolve_product,
    stock_change_payload,
)


def _resolve_customer(
    ctx: ProviderContext,
    customer_id: str | None,
    customer_name: str | None,
) -> tuple[str, str, Record]:
    empty_addr: Record = {
        "Line1": "",
        "Line2": "",
        "City": "",
        "State": "",
        "Postcode": "",
        "Country": "",
    }
    if customer_id:
        rec = ctx.store["_customers"].get(customer_id)
        if rec is not None:
            return rec["ID"], rec["Name"], dict(rec.get("Address") or empty_addr)
    if customer_name:
        lower = customer_name.strip().lower()
        for rec in ctx.store["_customers"]:
            if rec["Name"].lower() == lower or rec.get("WorldClientID", "").lower() == lower:
                return rec["ID"], rec["Name"], dict(rec.get("Address") or empty_addr)
        return customer_id or ctx.ids.guid(), customer_name.strip(), empty_addr
    if customer_id:
        return customer_id, customer_id, empty_addr
    first = next(iter(ctx.store["_customers"]), None)
    if first is not None:
        return first["ID"], first["Name"], dict(first.get("Address") or empty_addr)
    raise fail(400, "Customer or CustomerID is required.")


def _resolve_sale(ctx: ProviderContext, ref: str | None) -> Record:
    if not ref:
        raise fail(400, "Sale ID / SaleID is required.")
    target = str(ref).strip()
    rec = ctx.store["sales"].get(target)
    if rec is not None:
        return rec
    lower = target.lower()
    for sale in ctx.store["sales"]:
        if (
            sale["ID"].lower() == lower
            or sale["OrderNumber"].lower() == lower
            or str(sale.get("CustomerReference", "")).lower() == lower
        ):
            return sale
        for f in sale.get("Fulfilments") or []:
            if f["TaskID"].lower() == lower:
                return sale
    raise fail(404, f"Sale '{target}' not found.")


def _resolve_fulfilment(ctx: ProviderContext, task_or_sale_id: str | None) -> tuple[Record, Record]:
    if not task_or_sale_id:
        raise fail(400, "TaskID or SaleID is required.")
    target = str(task_or_sale_id).strip().lower()
    for sale in ctx.store["sales"]:
        for f in sale.get("Fulfilments") or []:
            if f["TaskID"].lower() == target:
                return sale, f
    sale = _resolve_sale(ctx, task_or_sale_id)
    fulfilments = sale.setdefault("Fulfilments", [])
    if not fulfilments:
        fulfilments.append(_new_fulfilment(ctx, sale))
    return sale, fulfilments[0]


def _new_fulfilment(ctx: ProviderContext, sale: Record) -> Record:
    return {
        "TaskID": ctx.ids.guid(),
        "FulfillmentNumber": len(sale.get("Fulfilments") or []) + 1,
        "FulFilmentStatus": "NOT FULFILLED",
        "Pick": {"Status": "NOT PICKED", "Lines": []},
        "Pack": {"Status": "NOT PACKED", "Lines": []},
        "Ship": {
            "Status": "NOT SHIPPED",
            "RequireBy": None,
            "ShippingAddress": dict(sale.get("ShippingAddress") or {}),
            "ShippingNotes": "",
            "Lines": [],
        },
    }


def _parse_sale_lines(ctx: ProviderContext, raw_lines: Any) -> tuple[list[Record], float, float, float]:
    if not isinstance(raw_lines, list):
        raise fail(400, "Sale order Lines must be a list.")
    lines: list[Record] = []
    subtotal = 0.0
    total_tax = 0.0
    for item in raw_lines:
        if not isinstance(item, dict):
            raise fail(400, "Each sale order line must be an object.")
        prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
        qty = float(item.get("Quantity", 0))
        if qty <= 0:
            raise fail(400, f"Quantity must be > 0 for SKU '{prod['SKU']}'.")
        price = float(item.get("Price", prod.get("PriceTier1", 0.0)))
        discount = float(item.get("Discount", 0.0))
        tax = float(item.get("Tax", 0.0))
        line_total = round(qty * price * (1.0 - discount / 100.0), 2)
        subtotal = round(subtotal + line_total, 2)
        total_tax = round(total_tax + tax, 2)
        lines.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "Name": prod["Name"],
                "Quantity": qty,
                "Price": price,
                "Discount": discount,
                "Tax": tax,
                "Total": line_total,
            }
        )
    return lines, subtotal, total_tax, round(subtotal + total_tax, 2)


async def _authorise_sale_order(ctx: ProviderContext, sale: Record) -> None:
    """Allocate stock for all order lines and emit ``Sale/OrderAuthorised``."""
    lines = sale["Order"]["Lines"]
    if not lines:
        raise fail(400, "Cannot authorise a sale order with no lines.")
    loc = resolve_location(ctx, sale["Location"])

    # Pre-validate available stock for every line before mutating.
    alloc_plan: list[tuple[Record, float, Record]] = []
    # Track pending allocations per row key in case a SKU appears on multiple lines.
    pending_by_row: dict[int, float] = {}
    for line in lines:
        qty = float(line["Quantity"])
        rows = find_availability_rows(ctx, product_id=line["ProductID"], location=loc["Name"])
        chosen: Record | None = None
        for row in rows:
            effective_avail = float(row["Available"]) - pending_by_row.get(id(row), 0.0)
            if effective_avail >= qty:
                chosen = row
                break
        if chosen is None:
            avail_total = sum(float(r["Available"]) for r in rows)
            raise fail(
                400,
                f"Insufficient available stock for SKU '{line['SKU']}' at '{loc['Name']}' "
                f"(available={avail_total}, requested={qty}).",
            )
        pending_by_row[id(chosen)] = pending_by_row.get(id(chosen), 0.0) + qty
        alloc_plan.append((chosen, qty, line))

    changed_rows: list[Record] = []
    with ctx.store.lock:
        for row, qty, line in alloc_plan:
            row["Allocated"] = round(float(row["Allocated"]) + qty, 4)
            recompute_available(row)
            line["Bin"] = row.get("Bin", "")
            line["BatchSN"] = row.get("Batch")
            changed_rows.append(row)

        sale["Order"]["Status"] = "AUTHORISED"
        sale["OrderStatus"] = "AUTHORISED"
        sale["Status"] = "ORDERED"
        sale["FulFilmentStatus"] = "NOT FULFILLED"
        sale["CombinedPickingStatus"] = "NOT PICKED"
        sale["CombinedPackingStatus"] = "NOT PACKED"
        sale["CombinedShippingStatus"] = "NOT SHIPPED"
        if sale.get("Fulfilments"):
            sale["Fulfilments"][0]["FulFilmentStatus"] = "NOT FULFILLED"
            sale["Fulfilments"][0]["Pick"]["Status"] = "NOT PICKED"
            sale["Fulfilments"][0]["Pack"]["Status"] = "NOT PACKED"
            sale["Fulfilments"][0]["Ship"]["Status"] = "NOT SHIPPED"

    await emit_webhook(
        ctx,
        "Sale/OrderAuthorised",
        {
            "SaleID": sale["ID"],
            "SaleOrderNumber": sale["OrderNumber"],
            "Customer": sale["Customer"],
            "Location": sale["Location"],
            "Total": sale["Order"]["Total"],
            "Lines": sale["Order"]["Lines"],
        },
    )
    for row in changed_rows:
        await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))


def _execute_pick(
    ctx: ProviderContext,
    sale: Record,
    fulfilment: Record,
    raw_lines: list[Record] | None,
    *,
    status: str = "AUTHORISED",
) -> Record:
    if sale["OrderStatus"] != "AUTHORISED":
        raise fail(400, f"Sale '{sale['OrderNumber']}' order must be AUTHORISED before picking.")
    if fulfilment["Ship"]["Status"] == "AUTHORISED":
        raise fail(400, f"Sale '{sale['OrderNumber']}' has already been shipped.")

    norm_status = status.strip().upper()
    if norm_status not in ("DRAFT", "AUTHORISED"):
        raise fail(400, f"Invalid pick Status '{status}'.")

    loc = resolve_location(ctx, sale["Location"])
    lines_out: list[Record] = []
    source_lines = raw_lines if raw_lines is not None else sale["Order"]["Lines"]
    if not isinstance(source_lines, list) or not source_lines:
        raise fail(400, "At least one pick line is required.")

    for item in source_lines:
        if not isinstance(item, dict):
            raise fail(400, "Each pick line must be an object.")
        prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
        qty = float(item.get("Quantity", 0))
        if qty <= 0:
            raise fail(400, f"Pick Quantity must be > 0 for SKU '{prod['SKU']}'.")
        line_loc = resolve_location(ctx, item.get("Location") or item.get("LocationID") or loc["Name"])
        bin_name = item.get("Bin")
        batch = item.get("BatchSN") if "BatchSN" in item else item.get("Batch")
        if not bin_name:
            rows = find_availability_rows(ctx, product_id=prod["ID"], location=line_loc["Name"], batch=batch)
            if rows:
                bin_name = rows[0].get("Bin", "")
                if batch is None:
                    batch = rows[0].get("Batch")
        lines_out.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "Name": prod["Name"],
                "Location": line_loc["Name"],
                "LocationID": line_loc["ID"],
                "Bin": str(bin_name or ""),
                "BatchSN": batch,
                "Quantity": qty,
            }
        )

    fulfilment["Pick"] = {"Status": norm_status, "Lines": lines_out}
    if norm_status == "AUTHORISED":
        sale["CombinedPickingStatus"] = "PICKED"
        sale["Status"] = "PICKED"
    else:
        sale["CombinedPickingStatus"] = "PICKING"
    return {"TaskID": fulfilment["TaskID"], **fulfilment["Pick"]}


def _execute_pack(
    ctx: ProviderContext,
    sale: Record,
    fulfilment: Record,
    raw_lines: list[Record] | None,
    *,
    status: str = "AUTHORISED",
) -> Record:
    if fulfilment["Pick"]["Status"] != "AUTHORISED":
        raise fail(400, f"Sale '{sale['OrderNumber']}' must be picked (AUTHORISED) before packing.")
    if fulfilment["Ship"]["Status"] == "AUTHORISED":
        raise fail(400, f"Sale '{sale['OrderNumber']}' has already been shipped.")

    norm_status = status.strip().upper()
    if norm_status not in ("DRAFT", "AUTHORISED"):
        raise fail(400, f"Invalid pack Status '{status}'.")

    source_lines = raw_lines if raw_lines is not None else fulfilment["Pick"]["Lines"]
    if not isinstance(source_lines, list) or not source_lines:
        raise fail(400, "At least one pack line is required.")

    loc = resolve_location(ctx, sale["Location"])
    lines_out: list[Record] = []
    for item in source_lines:
        if not isinstance(item, dict):
            raise fail(400, "Each pack line must be an object.")
        prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
        qty = float(item.get("Quantity", 0))
        if qty <= 0:
            raise fail(400, f"Pack Quantity must be > 0 for SKU '{prod['SKU']}'.")
        line_loc = resolve_location(ctx, item.get("Location") or item.get("LocationID") or loc["Name"])
        lines_out.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "Name": prod["Name"],
                "Location": line_loc["Name"],
                "LocationID": line_loc["ID"],
                "Box": str(item.get("Box") or "Box 1"),
                "BatchSN": item.get("BatchSN") if "BatchSN" in item else item.get("Batch"),
                "Quantity": qty,
            }
        )

    fulfilment["Pack"] = {"Status": norm_status, "Lines": lines_out}
    if norm_status == "AUTHORISED":
        sale["CombinedPackingStatus"] = "PACKED"
        sale["Status"] = "PACKED"
    else:
        sale["CombinedPackingStatus"] = "PACKING"
    return {"TaskID": fulfilment["TaskID"], **fulfilment["Pack"]}


async def _execute_ship(
    ctx: ProviderContext,
    sale: Record,
    fulfilment: Record,
    *,
    status: str = "AUTHORISED",
    raw_lines: list[Record] | None = None,
    carrier: str | None = None,
    tracking_number: str | None = None,
    shipping_notes: str | None = None,
    shipping_address: Record | None = None,
) -> Record:
    if fulfilment["Pack"]["Status"] != "AUTHORISED":
        raise fail(400, f"Sale '{sale['OrderNumber']}' must be packed (AUTHORISED) before shipping.")
    if fulfilment["Ship"]["Status"] == "AUTHORISED":
        raise fail(400, f"Sale '{sale['OrderNumber']}' has already been shipped.")

    norm_status = status.strip().upper()
    if norm_status not in ("DRAFT", "AUTHORISED"):
        raise fail(400, f"Invalid ship Status '{status}'.")

    now_iso = isoformat_z(ctx.clock.now())
    ship_lines: list[Record] = []
    if raw_lines is not None:
        if not isinstance(raw_lines, list) or not raw_lines:
            raise fail(400, "Ship Lines must be a non-empty list when provided.")
        for item in raw_lines:
            if not isinstance(item, dict):
                raise fail(400, "Each ship line must be an object.")
            ship_lines.append(
                {
                    "ShipmentDate": str(item.get("ShipmentDate") or now_iso),
                    "Carrier": str(item.get("Carrier") or carrier or sale.get("Carrier") or "UPS"),
                    "Box": str(item.get("Box") or "Box 1"),
                    "TrackingNumber": str(
                        item.get("TrackingNumber") or tracking_number or f"1Z999CIN7{ctx.ids.digits(8)}"
                    ),
                    "TrackingURL": str(item.get("TrackingURL") or ""),
                    "IsShipped": bool(item.get("IsShipped", norm_status == "AUTHORISED")),
                }
            )
    else:
        ship_lines.append(
            {
                "ShipmentDate": now_iso,
                "Carrier": str(carrier or sale.get("Carrier") or "UPS"),
                "Box": "Box 1",
                "TrackingNumber": str(tracking_number or f"1Z999CIN7{ctx.ids.digits(8)}"),
                "TrackingURL": "",
                "IsShipped": norm_status == "AUTHORISED",
            }
        )

    if shipping_address is not None:
        fulfilment["Ship"]["ShippingAddress"] = shipping_address
    if shipping_notes is not None:
        fulfilment["Ship"]["ShippingNotes"] = shipping_notes
    fulfilment["Ship"]["Lines"] = ship_lines
    fulfilment["Ship"]["Status"] = norm_status

    if norm_status == "DRAFT":
        return {"TaskID": fulfilment["TaskID"], **fulfilment["Ship"]}

    # Decrement OnHand & Allocated for each picked line.
    deduct_source = fulfilment["Pick"]["Lines"] or sale["Order"]["Lines"]
    deduct_plan: list[tuple[Record, Record, float]] = []
    for line in deduct_source:
        prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
        loc = resolve_location(ctx, line.get("Location") or sale["Location"])
        qty = float(line["Quantity"])
        rows = find_availability_rows(
            ctx,
            product_id=prod["ID"],
            location=loc["Name"],
            bin_name=line.get("Bin") or None,
            batch=line.get("BatchSN"),
        )
        if not rows:
            rows = find_availability_rows(ctx, product_id=prod["ID"], location=loc["Name"])
        if not rows or float(rows[0]["OnHand"]) < qty:
            raise fail(
                400,
                f"Insufficient OnHand stock to ship SKU '{prod['SKU']}' at '{loc['Name']}'.",
            )
        deduct_plan.append((prod, rows[0], qty))

    changed_rows: list[Record] = []
    with ctx.store.lock:
        for prod, row, qty in deduct_plan:
            before = float(row["OnHand"])
            row["OnHand"] = round(before - qty, 4)
            row["Allocated"] = round(max(0.0, float(row["Allocated"]) - qty), 4)
            recompute_available(row)
            record_stock_transaction(
                ctx,
                kind="SaleShipment",
                task_id=fulfilment["TaskID"],
                reference=sale["OrderNumber"],
                row=row,
                quantity_delta=-qty,
                unit_cost=float(prod.get("AverageCost", 0.0)),
                before_on_hand=before,
                after_on_hand=row["OnHand"],
            )
            changed_rows.append(row)

        if ship_lines:
            sale["Carrier"] = ship_lines[0]["Carrier"]
        fulfilment["FulFilmentStatus"] = "FULFILLED"
        sale["FulFilmentStatus"] = "FULFILLED"
        sale["CombinedShippingStatus"] = "SHIPPED"
        sale["Status"] = "COMPLETED"

    await emit_webhook(
        ctx,
        "Sale/ShipmentAuthorised",
        {
            "SaleID": sale["ID"],
            "TaskID": fulfilment["TaskID"],
            "SaleOrderNumber": sale["OrderNumber"],
            "Customer": sale["Customer"],
            "Location": sale["Location"],
            "Carrier": ship_lines[0]["Carrier"] if ship_lines else "",
            "TrackingNumber": ship_lines[0]["TrackingNumber"] if ship_lines else "",
            "ShipLines": ship_lines,
        },
    )
    for row in changed_rows:
        await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))
    return {"TaskID": fulfilment["TaskID"], **fulfilment["Ship"]}


async def ship_sale_action(
    ctx: ProviderContext,
    sale_ref: str,
    *,
    carrier: str | None = None,
    tracking_number: str | None = None,
) -> Record:
    """Control-plane action helper to authorize (if draft), pick, pack, and ship a sale."""
    sale, fulfilment = _resolve_fulfilment(ctx, sale_ref)
    if sale["OrderStatus"] == "DRAFT":
        await _authorise_sale_order(ctx, sale)
    if fulfilment["Pick"]["Status"] != "AUTHORISED":
        _execute_pick(ctx, sale, fulfilment, None, status="AUTHORISED")
    if fulfilment["Pack"]["Status"] != "AUTHORISED":
        _execute_pack(ctx, sale, fulfilment, None, status="AUTHORISED")
    await _execute_ship(
        ctx,
        sale,
        fulfilment,
        status="AUTHORISED",
        carrier=carrier,
        tracking_number=tracking_number,
    )
    return sale


def build_sales_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ``/ExternalApi/v2/sale``, ``/sale/order``, and ``/sale/fulfilment/*``."""

    @app.get("/ExternalApi/v2/sale")
    @app.get("/ExternalApi/v2/saleList")
    async def get_sales(request: Request) -> Record:
        authenticate(request, ctx)
        sid = qparam(request, "ID", "SaleID", "TaskID")
        if sid:
            return _resolve_sale(ctx, sid)

        page, limit = parse_pagination(request)
        status = qparam(request, "Status")
        customer = qparam(request, "Customer")
        location = qparam(request, "Location")
        order_number = qparam(request, "OrderNumber")
        cust_ref = qparam(request, "CustomerReference")
        search = qparam(request, "Search")

        rows = ctx.store["sales"].values()
        if status:
            rows = [r for r in rows if r["Status"].lower() == status.lower()]
        if customer:
            cl = customer.lower()
            rows = [r for r in rows if cl in r["Customer"].lower()]
        if location:
            ll = location.lower()
            rows = [r for r in rows if r["Location"].lower() == ll]
        if order_number:
            rows = [r for r in rows if r["OrderNumber"].lower() == order_number.lower()]
        if cust_ref:
            rows = [r for r in rows if str(r.get("CustomerReference", "")).lower() == cust_ref.lower()]
        if search:
            q = search.lower()
            rows = [
                r
                for r in rows
                if q in r["OrderNumber"].lower()
                or q in r["Customer"].lower()
                or q in str(r.get("CustomerReference", "")).lower()
            ]
        return paginate(rows, page, limit, "SaleList")

    @app.post("/ExternalApi/v2/sale")
    async def create_sale(request: Request) -> Record:
        auth = authenticate(request, ctx)
        body = await read_json_object(request)

        requested_status = str(body.get("Status") or "DRAFT").strip().upper()
        raw_order = body.get("Order") if isinstance(body.get("Order"), dict) else {}
        requested_order_status = (
            str(
                raw_order.get("Status")
                or body.get("OrderStatus")
                or ("AUTHORISED" if requested_status == "ORDERED" else "DRAFT")
            )
            .strip()
            .upper()
        )
        if requested_status != "DRAFT" or requested_order_status != "DRAFT":
            require_admin(auth, "creating a non-draft sale")

        cust_id, cust_name, cust_addr = _resolve_customer(ctx, body.get("CustomerID"), body.get("Customer"))
        default_loc_rec = next(
            (loc for loc in ctx.store["locations"] if loc.get("IsDefault")),
            next(iter(ctx.store["locations"]), None),
        )
        loc_ref = body.get("Location") or (default_loc_rec["Name"] if default_loc_rec else None)
        loc = resolve_location(ctx, loc_ref)

        sale_id = str(body.get("ID") or ctx.ids.guid())
        seq = next_seq(ctx, "sale")
        order_number = str(body.get("OrderNumber") or f"SO-{seq:05d}")
        now_iso = isoformat_z(ctx.clock.now())
        ship_addr = (
            body.get("ShippingAddress") if isinstance(body.get("ShippingAddress"), dict) else cust_addr
        )

        raw_lines = raw_order.get("Lines") if "Lines" in raw_order else body.get("Lines")
        lines: list[Record] = []
        subtotal = 0.0
        tax = 0.0
        total = 0.0
        if raw_lines:
            lines, subtotal, tax, total = _parse_sale_lines(ctx, raw_lines)

        sale: Record = {
            "ID": sale_id,
            "Customer": cust_name,
            "CustomerID": cust_id,
            "CustomerReference": str(body.get("CustomerReference") or ""),
            "OrderNumber": order_number,
            "Status": "DRAFT",
            "SaleOrderDate": str(body.get("SaleOrderDate") or now_iso),
            "Location": loc["Name"],
            "Carrier": str(body.get("Carrier") or "UPS"),
            "ShippingMethod": str(body.get("ShippingMethod") or "Standard"),
            "ShippingAddress": ship_addr,
            "CurrencyRate": float(body.get("CurrencyRate", 1.0)),
            "OrderStatus": "DRAFT",
            "FulFilmentStatus": "NOT AVAILABLE",
            "CombinedPickingStatus": "NOT AVAILABLE",
            "CombinedPackingStatus": "NOT AVAILABLE",
            "CombinedShippingStatus": "NOT AVAILABLE",
            "Order": {
                "SaleID": sale_id,
                "Status": "DRAFT",
                "Memo": str(raw_order.get("Memo") or body.get("Memo") or ""),
                "Lines": lines,
                "TotalBeforeTax": subtotal,
                "Tax": tax,
                "Total": total,
            },
            "Fulfilments": [],
        }
        sale["Fulfilments"].append(_new_fulfilment(ctx, sale))
        ctx.store["sales"].put_as(sale_id, sale)

        if requested_order_status == "AUTHORISED":
            try:
                await _authorise_sale_order(ctx, sale)
            except Exception:
                ctx.store["sales"].delete(sale_id)
                raise
        return sale

    @app.get("/ExternalApi/v2/sale/order")
    async def get_sale_order(request: Request) -> Record:
        authenticate(request, ctx)
        sale_id = qparam(request, "SaleID", "ID", "TaskID")
        sale = _resolve_sale(ctx, sale_id)
        return sale["Order"]

    @app.post("/ExternalApi/v2/sale/order")
    async def save_sale_order(request: Request) -> Record:
        auth = authenticate(request, ctx)
        body = await read_json_object(request)
        sale_id = body.get("SaleID") or body.get("ID") or body.get("TaskID")
        sale = _resolve_sale(ctx, sale_id)

        new_status = str(body.get("Status") or "AUTHORISED").strip().upper()
        if new_status not in ("DRAFT", "AUTHORISED", "VOIDED"):
            raise fail(400, f"Invalid sale order Status '{new_status}'.")
        if new_status != "DRAFT":
            require_admin(auth, f"setting sale order status to '{new_status}'")

        if sale["Status"] in ("COMPLETED", "VOIDED"):
            raise fail(400, f"Cannot modify sale order in status '{sale['Status']}'.")

        was_authorised = sale["OrderStatus"] == "AUTHORISED"
        if "Lines" in body and body["Lines"] is not None:
            if was_authorised:
                raise fail(400, "Cannot replace lines on an already authorised sale order.")
            lines, subtotal, tax, total = _parse_sale_lines(ctx, body["Lines"])
            sale["Order"]["Lines"] = lines
            sale["Order"]["TotalBeforeTax"] = subtotal
            sale["Order"]["Tax"] = tax
            sale["Order"]["Total"] = total

        if "Memo" in body and body["Memo"] is not None:
            sale["Order"]["Memo"] = str(body["Memo"])

        if new_status == "AUTHORISED":
            if not was_authorised:
                await _authorise_sale_order(ctx, sale)
        elif new_status == "VOIDED":
            sale["Order"]["Status"] = "VOIDED"
            sale["OrderStatus"] = "VOIDED"
            sale["Status"] = "VOIDED"
            sale["FulFilmentStatus"] = "VOIDED"
        else:
            sale["Order"]["Status"] = "DRAFT"
            sale["OrderStatus"] = "DRAFT"
            sale["Status"] = "DRAFT"

        return sale["Order"]

    @app.get("/ExternalApi/v2/sale/fulfilment/pick")
    async def get_pick(request: Request) -> Record:
        authenticate(request, ctx)
        ref = qparam(request, "TaskID", "SaleID", "ID")
        _, fulfilment = _resolve_fulfilment(ctx, ref)
        return {"TaskID": fulfilment["TaskID"], **fulfilment["Pick"]}

    @app.post("/ExternalApi/v2/sale/fulfilment/pick")
    async def post_pick(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "picking a sale fulfilment")
        body = await read_json_object(request)
        ref = body.get("TaskID") or body.get("SaleID") or body.get("ID")
        sale, fulfilment = _resolve_fulfilment(ctx, ref)
        status = str(body.get("Status") or "AUTHORISED")
        return _execute_pick(ctx, sale, fulfilment, body.get("Lines"), status=status)

    @app.get("/ExternalApi/v2/sale/fulfilment/pack")
    async def get_pack(request: Request) -> Record:
        authenticate(request, ctx)
        ref = qparam(request, "TaskID", "SaleID", "ID")
        _, fulfilment = _resolve_fulfilment(ctx, ref)
        return {"TaskID": fulfilment["TaskID"], **fulfilment["Pack"]}

    @app.post("/ExternalApi/v2/sale/fulfilment/pack")
    async def post_pack(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "packing a sale fulfilment")
        body = await read_json_object(request)
        ref = body.get("TaskID") or body.get("SaleID") or body.get("ID")
        sale, fulfilment = _resolve_fulfilment(ctx, ref)
        status = str(body.get("Status") or "AUTHORISED")
        return _execute_pack(ctx, sale, fulfilment, body.get("Lines"), status=status)

    @app.get("/ExternalApi/v2/sale/fulfilment/ship")
    async def get_ship(request: Request) -> Record:
        authenticate(request, ctx)
        ref = qparam(request, "TaskID", "SaleID", "ID")
        _, fulfilment = _resolve_fulfilment(ctx, ref)
        return {"TaskID": fulfilment["TaskID"], **fulfilment["Ship"]}

    @app.post("/ExternalApi/v2/sale/fulfilment/ship")
    async def post_ship(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "shipping a sale fulfilment")
        body = await read_json_object(request)
        ref = body.get("TaskID") or body.get("SaleID") or body.get("ID")
        sale, fulfilment = _resolve_fulfilment(ctx, ref)
        status = str(body.get("Status") or "AUTHORISED")
        return await _execute_ship(
            ctx,
            sale,
            fulfilment,
            status=status,
            raw_lines=body.get("Lines"),
            carrier=body.get("Carrier"),
            tracking_number=body.get("TrackingNumber"),
            shipping_notes=body.get("ShippingNotes"),
            shipping_address=body.get("ShippingAddress")
            if isinstance(body.get("ShippingAddress"), dict)
            else None,
        )
