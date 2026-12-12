"""Purchase Orders and Stock Receiving endpoints for Cin7 Core / DEAR v2."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    authenticate,
    emit_webhook,
    ensure_bin_on_location,
    fail,
    find_availability_rows,
    find_or_create_availability,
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


def _resolve_supplier(
    ctx: ProviderContext, supplier_id: str | None, supplier_name: str | None
) -> tuple[str, str]:
    if supplier_id:
        rec = ctx.store["_suppliers"].get(supplier_id)
        if rec is not None:
            return rec["ID"], rec["Name"]
    if supplier_name:
        lower = supplier_name.strip().lower()
        for rec in ctx.store["_suppliers"]:
            if rec["Name"].lower() == lower or rec.get("WorldVendorID", "").lower() == lower:
                return rec["ID"], rec["Name"]
        # Allow ad-hoc supplier names like real DEAR when supplier record isn't pre-matched.
        return supplier_id or ctx.ids.guid(), supplier_name.strip()
    if supplier_id:
        return supplier_id, supplier_id
    first = next(iter(ctx.store["_suppliers"]), None)
    if first is not None:
        return first["ID"], first["Name"]
    raise fail(400, "Supplier or SupplierID is required.")


def _resolve_purchase(ctx: ProviderContext, ref: str | None) -> Record:
    if not ref:
        raise fail(400, "Purchase ID / TaskID is required.")
    target = str(ref).strip()
    rec = ctx.store["purchases"].get(target)
    if rec is not None:
        return rec
    lower = target.lower()
    for p in ctx.store["purchases"]:
        if p["ID"].lower() == lower or p["OrderNumber"].lower() == lower:
            return p
    raise fail(404, f"Purchase '{target}' not found.")


def _parse_po_lines(ctx: ProviderContext, raw_lines: Any) -> tuple[list[Record], float, float, float]:
    if not isinstance(raw_lines, list):
        raise fail(400, "Purchase order Lines must be a list.")
    lines: list[Record] = []
    subtotal = 0.0
    total_tax = 0.0
    for item in raw_lines:
        if not isinstance(item, dict):
            raise fail(400, "Each purchase order line must be an object.")
        prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
        qty = float(item.get("Quantity", 0))
        if qty <= 0:
            raise fail(400, f"Quantity must be > 0 for SKU '{prod['SKU']}'.")
        price = float(item.get("Price", prod.get("AverageCost", 0.0)))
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
                "ReceivedQuantity": float(item.get("ReceivedQuantity", 0.0)),
            }
        )
    return lines, subtotal, total_tax, round(subtotal + total_tax, 2)


def _increment_on_order(ctx: ProviderContext, purchase: Record) -> None:
    loc = resolve_location(ctx, purchase["Location"])
    with ctx.store.lock:
        for line in purchase["Order"]["Lines"]:
            prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
            row = find_or_create_availability(ctx, prod, loc)
            row["OnOrder"] = round(float(row["OnOrder"]) + float(line["Quantity"]), 4)
            recompute_available(row)


def _decrement_on_order(
    ctx: ProviderContext, prod: Record, loc: Record, preferred_row: Record, qty: float
) -> None:
    remaining = qty
    if float(preferred_row.get("OnOrder", 0.0)) > 0:
        take = min(remaining, float(preferred_row["OnOrder"]))
        preferred_row["OnOrder"] = round(float(preferred_row["OnOrder"]) - take, 4)
        recompute_available(preferred_row)
        remaining = round(remaining - take, 4)
    if remaining > 0:
        for row in find_availability_rows(ctx, product_id=prod["ID"], location=loc["Name"]):
            if row is preferred_row or float(row.get("OnOrder", 0.0)) <= 0:
                continue
            take = min(remaining, float(row["OnOrder"]))
            row["OnOrder"] = round(float(row["OnOrder"]) - take, 4)
            recompute_available(row)
            remaining = round(remaining - take, 4)
            if remaining <= 0:
                break


async def receive_purchase_stock(
    ctx: ProviderContext,
    purchase: Record,
    raw_lines: list[Record] | None = None,
    *,
    status: str = "AUTHORISED",
    default_bin: str | None = None,
) -> Record:
    """Receive stock lines on ``purchase``, update availability/OnOrder, and fire webhooks."""
    if purchase["Status"] == "VOIDED":
        raise fail(400, f"Cannot receive stock on voided purchase '{purchase['OrderNumber']}'.")
    if purchase["StockReceivedStatus"] == "RECEIVED":
        raise fail(400, f"Purchase '{purchase['OrderNumber']}' has already been fully received.")

    norm_status = status.strip().upper()
    if norm_status == "COMPLETED":
        norm_status = "AUTHORISED"
    if norm_status not in ("DRAFT", "AUTHORISED"):
        raise fail(400, f"Invalid stock receive status '{status}'.")

    # Build default remaining lines if caller omitted Lines (e.g. receive_purchase action).
    if raw_lines is None:
        raw_lines = []
        for ol in purchase["Order"]["Lines"]:
            remaining = round(float(ol["Quantity"]) - float(ol.get("ReceivedQuantity", 0.0)), 4)
            if remaining > 0:
                raw_lines.append(
                    {
                        "ProductID": ol["ProductID"],
                        "SKU": ol["SKU"],
                        "Quantity": remaining,
                        "Location": purchase["Location"],
                        "Bin": default_bin,
                    }
                )
    if not isinstance(raw_lines, list) or not raw_lines:
        raise fail(400, "At least one stock receipt line is required.")

    now_iso = isoformat_z(ctx.clock.now())
    parsed_receipts: list[tuple[Record, Record, Record, float]] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            raise fail(400, "Each stock received line must be an object.")
        prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
        loc = resolve_location(ctx, item.get("Location") or item.get("LocationID") or purchase["Location"])
        qty = float(item.get("Quantity", 0))
        if qty <= 0:
            raise fail(400, f"Received Quantity must be > 0 for SKU '{prod['SKU']}'.")
        bin_name = item.get("Bin") or default_bin
        batch = item.get("BatchSN") if "BatchSN" in item else item.get("Batch")
        expiry = item.get("ExpiryDate")
        if bin_name:
            ensure_bin_on_location(loc, str(bin_name))
        line_rec: Record = {
            "Date": str(item.get("Date") or now_iso),
            "Quantity": qty,
            "ProductID": prod["ID"],
            "SKU": prod["SKU"],
            "Name": prod["Name"],
            "Location": loc["Name"],
            "LocationID": loc["ID"],
            "Bin": str(bin_name or ""),
            "BatchSN": batch,
            "ExpiryDate": expiry,
            "Received": norm_status == "AUTHORISED",
        }
        parsed_receipts.append((prod, loc, line_rec, qty))

    if norm_status == "DRAFT":
        purchase["StockReceived"]["Status"] = "DRAFT"
        purchase["StockReceived"]["Lines"] = [r[2] for r in parsed_receipts]
        return purchase["StockReceived"]

    changed_rows: list[Record] = []
    with ctx.store.lock:
        for prod, loc, line_rec, qty in parsed_receipts:
            row = find_or_create_availability(
                ctx,
                prod,
                loc,
                bin_name=line_rec["Bin"] or None,
                batch=line_rec["BatchSN"],
                expiry_date=line_rec["ExpiryDate"],
            )
            if not line_rec["Bin"] and row.get("Bin"):
                line_rec["Bin"] = row["Bin"]
            before = float(row["OnHand"])
            row["OnHand"] = round(before + qty, 4)
            recompute_available(row)
            _decrement_on_order(ctx, prod, loc, row, qty)

            # Update ReceivedQuantity on matching order line.
            for ol in purchase["Order"]["Lines"]:
                if ol["ProductID"] == prod["ID"] or ol["SKU"].lower() == prod["SKU"].lower():
                    ol["ReceivedQuantity"] = round(float(ol.get("ReceivedQuantity", 0.0)) + qty, 4)
                    break

            purchase["StockReceived"]["Lines"].append(line_rec)
            record_stock_transaction(
                ctx,
                kind="PurchaseStockReceived",
                task_id=purchase["ID"],
                reference=purchase["OrderNumber"],
                row=row,
                quantity_delta=qty,
                unit_cost=float(prod.get("AverageCost", 0.0)),
                before_on_hand=before,
                after_on_hand=row["OnHand"],
            )
            changed_rows.append(row)

        order_lines = purchase["Order"]["Lines"]
        all_received = bool(order_lines) and all(
            float(ol.get("ReceivedQuantity", 0.0)) >= float(ol["Quantity"]) for ol in order_lines
        )
        if all_received or not order_lines:
            purchase["StockReceivedStatus"] = "RECEIVED"
            purchase["StockReceived"]["Status"] = "AUTHORISED"
            purchase["Status"] = "COMPLETED"
        else:
            purchase["StockReceivedStatus"] = "PARTIALLY RECEIVED"
            purchase["StockReceived"]["Status"] = "PARTIALLY RECEIVED"
            purchase["Status"] = "RECEIVING"

    await emit_webhook(
        ctx,
        "Purchase/StockReceived",
        {
            "PurchaseID": purchase["ID"],
            "TaskID": purchase["ID"],
            "OrderNumber": purchase["OrderNumber"],
            "Supplier": purchase["Supplier"],
            "Location": purchase["Location"],
            "Status": purchase["Status"],
            "StockReceivedStatus": purchase["StockReceivedStatus"],
            "Lines": [r[2] for r in parsed_receipts],
        },
    )
    for row in changed_rows:
        await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))
    return purchase["StockReceived"]


async def receive_purchase_action(
    ctx: ProviderContext,
    purchase_ref: str,
    *,
    lines: list[Record] | None = None,
    bin_name: str | None = None,
) -> Record:
    """Control-plane action helper to receive stock on a purchase order."""
    purchase = _resolve_purchase(ctx, purchase_ref)
    await receive_purchase_stock(ctx, purchase, lines, status="AUTHORISED", default_bin=bin_name)
    return purchase


def build_purchasing_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ``/ExternalApi/v2/purchase``, ``/purchase/order``, and ``/purchase/stock``."""

    @app.get("/ExternalApi/v2/purchase")
    @app.get("/ExternalApi/v2/purchaseList")
    async def get_purchases(request: Request) -> Record:
        authenticate(request, ctx)
        pid = qparam(request, "ID", "TaskID")
        if pid:
            return _resolve_purchase(ctx, pid)

        page, limit = parse_pagination(request)
        status = qparam(request, "Status")
        supplier = qparam(request, "Supplier")
        location = qparam(request, "Location")
        order_number = qparam(request, "OrderNumber")
        search = qparam(request, "Search")

        rows = ctx.store["purchases"].values()
        if status:
            rows = [r for r in rows if r["Status"].lower() == status.lower()]
        if supplier:
            sl = supplier.lower()
            rows = [r for r in rows if sl in r["Supplier"].lower()]
        if location:
            ll = location.lower()
            rows = [r for r in rows if r["Location"].lower() == ll]
        if order_number:
            rows = [r for r in rows if r["OrderNumber"].lower() == order_number.lower()]
        if search:
            q = search.lower()
            rows = [r for r in rows if q in r["OrderNumber"].lower() or q in r["Supplier"].lower()]
        return paginate(rows, page, limit, "PurchaseList")

    @app.post("/ExternalApi/v2/purchase")
    async def create_purchase(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "creating a purchase order")
        body = await read_json_object(request)

        supplier_id, supplier_name = _resolve_supplier(ctx, body.get("SupplierID"), body.get("Supplier"))
        default_loc_rec = next(
            (loc for loc in ctx.store["locations"] if loc.get("IsDefault")),
            next(iter(ctx.store["locations"]), None),
        )
        loc_ref = body.get("Location") or (default_loc_rec["Name"] if default_loc_rec else None)
        loc = resolve_location(ctx, loc_ref)

        purchase_id = str(body.get("ID") or ctx.ids.guid())
        seq = next_seq(ctx, "purchase")
        order_number = str(body.get("OrderNumber") or f"PO-{ctx.world.anchor.year}-{seq:04d}")
        now_iso = isoformat_z(ctx.clock.now())

        raw_order = body.get("Order") if isinstance(body.get("Order"), dict) else {}
        raw_lines = raw_order.get("Lines") if "Lines" in raw_order else body.get("Lines")
        lines: list[Record] = []
        subtotal = 0.0
        tax = 0.0
        total = 0.0
        if raw_lines:
            lines, subtotal, tax, total = _parse_po_lines(ctx, raw_lines)

        requested_status = str(body.get("Status") or "DRAFT").strip().upper()
        order_status = (
            str(
                raw_order.get("Status")
                or body.get("OrderStatus")
                or ("AUTHORISED" if requested_status == "ORDERED" else "DRAFT")
            )
            .strip()
            .upper()
        )
        p_status = "ORDERED" if order_status == "AUTHORISED" else "DRAFT"

        record: Record = {
            "ID": purchase_id,
            "SupplierID": supplier_id,
            "Supplier": supplier_name,
            "OrderNumber": order_number,
            "Status": p_status,
            "OrderDate": str(body.get("OrderDate") or now_iso),
            "RequiredBy": str(body.get("RequiredBy") or now_iso),
            "Location": loc["Name"],
            "CurrencyRate": float(body.get("CurrencyRate", 1.0)),
            "TaxRule": str(body.get("TaxRule") or "Tax Exempt"),
            "OrderStatus": order_status,
            "StockReceivedStatus": "NOT RECEIVED",
            "InvoiceStatus": "NOT INVOICED",
            "Order": {
                "TaskID": purchase_id,
                "Status": order_status,
                "Memo": str(raw_order.get("Memo") or body.get("Memo") or ""),
                "Lines": lines,
                "TotalBeforeTax": subtotal,
                "Tax": tax,
                "Total": total,
            },
            "StockReceived": {
                "TaskID": purchase_id,
                "Status": "NOT RECEIVED",
                "Lines": [],
            },
        }
        ctx.store["purchases"].put_as(purchase_id, record)
        if order_status == "AUTHORISED" and lines:
            _increment_on_order(ctx, record)
        return record

    @app.get("/ExternalApi/v2/purchase/order")
    async def get_purchase_order(request: Request) -> Record:
        authenticate(request, ctx)
        task_id = qparam(request, "TaskID", "ID")
        purchase = _resolve_purchase(ctx, task_id)
        return purchase["Order"]

    @app.post("/ExternalApi/v2/purchase/order")
    async def save_purchase_order(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "saving a purchase order")
        body = await read_json_object(request)
        task_id = body.get("TaskID") or body.get("ID")
        purchase = _resolve_purchase(ctx, task_id)

        if purchase["Status"] in ("COMPLETED", "VOIDED"):
            raise fail(400, f"Cannot modify purchase order in status '{purchase['Status']}'.")

        was_authorised = purchase["OrderStatus"] == "AUTHORISED"
        new_status = str(body.get("Status") or "AUTHORISED").strip().upper()
        if new_status not in ("DRAFT", "AUTHORISED", "VOIDED"):
            raise fail(400, f"Invalid purchase order Status '{new_status}'.")

        if "Lines" in body and body["Lines"] is not None:
            lines, subtotal, tax, total = _parse_po_lines(ctx, body["Lines"])
            purchase["Order"]["Lines"] = lines
            purchase["Order"]["TotalBeforeTax"] = subtotal
            purchase["Order"]["Tax"] = tax
            purchase["Order"]["Total"] = total

        if "Memo" in body and body["Memo"] is not None:
            purchase["Order"]["Memo"] = str(body["Memo"])

        purchase["Order"]["Status"] = new_status
        purchase["OrderStatus"] = new_status
        if new_status == "AUTHORISED":
            purchase["Status"] = "ORDERED"
            if not was_authorised:
                _increment_on_order(ctx, purchase)
        elif new_status == "VOIDED":
            purchase["Status"] = "VOIDED"
            purchase["StockReceivedStatus"] = "VOIDED"
        else:
            purchase["Status"] = "DRAFT"

        return purchase["Order"]

    @app.get("/ExternalApi/v2/purchase/stock")
    async def get_purchase_stock(request: Request) -> Record:
        authenticate(request, ctx)
        task_id = qparam(request, "TaskID", "ID")
        purchase = _resolve_purchase(ctx, task_id)
        return purchase["StockReceived"]

    @app.post("/ExternalApi/v2/purchase/stock")
    async def post_purchase_stock(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "receiving purchase stock")
        body = await read_json_object(request)
        task_id = body.get("TaskID") or body.get("ID")
        purchase = _resolve_purchase(ctx, task_id)
        status = str(body.get("Status") or "AUTHORISED")
        raw_lines = body.get("Lines")
        return await receive_purchase_stock(ctx, purchase, raw_lines, status=status)
