"""Shopify Admin REST Orders, Fulfillments, Draft Orders, and simulation actions."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .auth import authenticate
from .common import (
    API_PREFIX,
    fail,
    filter_by_time,
    fmt_money,
    next_int_id,
    paginate_cursor,
    parse_csv_ints,
    project_fields,
    public,
    unwrap_resource,
)
from .inventory import adjust_inventory, get_level
from .webhooks import emit_event


def _primary_location_id(ctx: ProviderContext) -> int:
    shop = ctx.store.collection("shop").get("shop")
    if shop and shop.get("primary_location_id"):
        return int(shop["primary_location_id"])
    locs = ctx.store.collection("locations").values()
    return int(locs[0]["id"]) if locs else 61000001


def _find_variant(
    ctx: ProviderContext,
    *,
    variant_id: int | None = None,
    product_id: int | None = None,
    sku: str | None = None,
) -> tuple[Record, Record] | None:
    products = ctx.store.collection("products").values()
    if variant_id is not None:
        for prod in products:
            for var in prod.get("variants", []):
                if int(var["id"]) == variant_id:
                    return prod, var
        return None
    if sku:
        low = sku.strip().lower()
        for prod in products:
            for var in prod.get("variants", []):
                if str(var.get("sku") or "").strip().lower() == low:
                    return prod, var
    if product_id is not None:
        prod = ctx.store.collection("products").get(str(product_id))
        if prod and prod.get("variants"):
            return prod, prod["variants"][0]
    return None


def _customer_summary(customer: Record) -> Record:
    return {
        "id": int(customer["id"]),
        "email": customer.get("email"),
        "first_name": customer.get("first_name", ""),
        "last_name": customer.get("last_name", ""),
        "orders_count": int(customer.get("orders_count") or 0),
        "state": customer.get("state", "enabled"),
        "total_spent": str(customer.get("total_spent") or "0.00"),
        "verified_email": bool(customer.get("verified_email", True)),
        "currency": customer.get("currency", "USD"),
        "phone": customer.get("phone"),
        "default_address": customer.get("default_address"),
        "admin_graphql_api_id": customer.get("admin_graphql_api_id"),
    }


def _resolve_customer(ctx: ProviderContext, data: Record) -> Record | None:
    cust_coll = ctx.store.collection("customers")
    raw_cust = data.get("customer")
    if isinstance(raw_cust, dict):
        if raw_cust.get("id") is not None:
            found = cust_coll.get(str(int(raw_cust["id"])))
            if found is not None:
                return found
        if raw_cust.get("email"):
            em = str(raw_cust["email"]).strip().lower()
            for c in cust_coll.values():
                if (c.get("email") or "").lower() == em:
                    return c
    if data.get("email"):
        em = str(data["email"]).strip().lower()
        for c in cust_coll.values():
            if (c.get("email") or "").lower() == em:
                return c
    return None


def _build_line_items(
    ctx: ProviderContext,
    raw_items: Any,
    *,
    id_counter_name: str = "line_item",
    id_start: int = 11001001,
) -> tuple[list[Record], list[tuple[int, int]]]:
    """Build Shopify line items and return ``(line_items, [(inventory_item_id, qty), ...])``."""
    if not isinstance(raw_items, list) or not raw_items:
        raise fail(422, errors={"line_items": ["must contain at least one line item"]})

    items: list[Record] = []
    allocs: list[tuple[int, int]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise fail(422, errors={"line_items": ["each line item must be an object"]})
        qty_raw = raw.get("quantity", 1)
        try:
            qty = int(qty_raw)
        except (TypeError, ValueError) as exc:
            raise fail(422, errors={"line_items": ["quantity must be an integer"]}) from exc
        if qty <= 0:
            raise fail(422, errors={"line_items": ["quantity must be greater than 0"]})

        vid = int(raw["variant_id"]) if raw.get("variant_id") is not None else None
        pid = int(raw["product_id"]) if raw.get("product_id") is not None else None
        sku = str(raw["sku"]) if raw.get("sku") else None
        match = _find_variant(ctx, variant_id=vid, product_id=pid, sku=sku)

        if vid is not None and match is None:
            raise fail(422, errors={"line_items": [f"variant_id {vid} not found"]})

        li_id = next_int_id(ctx, id_counter_name, start=id_start)
        if match is not None:
            prod, var = match
            price = fmt_money(raw.get("price", var["price"]))
            title = str(raw.get("title") or prod["title"])
            v_title = str(var.get("title") or "")
            full_name = title if v_title in ("", "Default Title") else f"{title} - {v_title}"
            inv_item_id = int(var["inventory_item_id"])
            item: Record = {
                "id": li_id,
                "variant_id": int(var["id"]),
                "product_id": int(prod["id"]),
                "title": title,
                "name": full_name,
                "variant_title": "" if v_title == "Default Title" else v_title,
                "sku": str(var.get("sku") or ""),
                "vendor": str(prod.get("vendor") or ""),
                "quantity": qty,
                "fulfillable_quantity": qty,
                "fulfillment_service": str(var.get("fulfillment_service") or "manual"),
                "fulfillment_status": None,
                "grams": int(var.get("grams") or 0),
                "price": price,
                "total_discount": fmt_money(raw.get("total_discount", 0.0)),
                "requires_shipping": bool(var.get("requires_shipping", True)),
                "taxable": bool(raw.get("taxable", var.get("taxable", True))),
                "properties": list(raw.get("properties") or []),
                "admin_graphql_api_id": f"gid://shopify/LineItem/{li_id}",
                "_inventory_item_id": inv_item_id,
            }
            if var.get("inventory_management") is not None:
                allocs.append((inv_item_id, qty))
        else:
            title = str(raw.get("title") or "").strip()
            if not title:
                raise fail(422, errors={"line_items": ["custom line item requires title"]})
            price = fmt_money(raw.get("price", 0.0))
            item = {
                "id": li_id,
                "variant_id": None,
                "product_id": None,
                "title": title,
                "name": title,
                "variant_title": "",
                "sku": str(raw.get("sku") or ""),
                "vendor": str(raw.get("vendor") or ""),
                "quantity": qty,
                "fulfillable_quantity": qty,
                "fulfillment_service": "manual",
                "fulfillment_status": None,
                "grams": int(raw.get("grams") or 0),
                "price": price,
                "total_discount": fmt_money(raw.get("total_discount", 0.0)),
                "requires_shipping": bool(raw.get("requires_shipping", True)),
                "taxable": bool(raw.get("taxable", True)),
                "properties": list(raw.get("properties") or []),
                "admin_graphql_api_id": f"gid://shopify/LineItem/{li_id}",
            }
        items.append(item)

    return items, allocs


def _clean_order(order: Record) -> Record:
    """Strip internal fields from an order and its nested line_items/fulfillments."""
    out = public(order)
    out["line_items"] = [public(li) for li in order.get("line_items", [])]
    out["fulfillments"] = [
        {**public(f), "line_items": [public(li) for li in f.get("line_items", [])]}
        for f in order.get("fulfillments", [])
    ]
    return out


def _clean_draft_order(draft: Record) -> Record:
    out = public(draft)
    out["line_items"] = [public(li) for li in draft.get("line_items", [])]
    return out


async def _create_order_record(
    ctx: ProviderContext,
    data: Record,
    *,
    source_name: str = "web",
    default_financial_status: str = "paid",
) -> Record:
    location_id = (
        int(data["location_id"]) if data.get("location_id") is not None else _primary_location_id(ctx)
    )
    if ctx.store.collection("locations").get(str(location_id)) is None:
        raise fail(422, errors={"location_id": [f"Location {location_id} not found"]})

    line_items, allocs = _build_line_items(ctx, data.get("line_items"))
    inventory_behaviour = str(data.get("inventory_behaviour") or "decrement_ignoring_policy").lower()

    if inventory_behaviour == "decrement_obeying_policy":
        for inv_item_id, qty in allocs:
            lvl = get_level(ctx, inv_item_id, location_id)
            available = int(lvl.get("available") or 0) if lvl is not None else 0
            if available < qty:
                raise fail(
                    422,
                    errors={
                        "line_items": [
                            f"Unable to reserve inventory for item {inv_item_id} at location {location_id}"
                        ]
                    },
                )

    decremented: list[Record] = []
    if inventory_behaviour != "bypass":
        for inv_item_id, qty in allocs:
            await adjust_inventory(ctx, inv_item_id, location_id, -qty, emit=True)
            decremented.append(
                {"inventory_item_id": inv_item_id, "location_id": location_id, "quantity": qty}
            )

    subtotal = round(sum(float(li["price"]) * int(li["quantity"]) for li in line_items), 2)
    total_discounts = round(
        float(data.get("total_discounts", sum(float(li.get("total_discount") or 0.0) for li in line_items))),
        2,
    )
    total_tax = round(float(data.get("total_tax", 0.0)), 2)
    shipping_total = 0.0
    shipping_lines = data.get("shipping_lines") or []
    if isinstance(shipping_lines, list):
        shipping_total = round(
            sum(float(sl.get("price", 0.0)) for sl in shipping_lines if isinstance(sl, dict)), 2
        )
    total_price = round(max(0.0, subtotal - total_discounts + total_tax + shipping_total), 2)

    now = isoformat_z(ctx.clock.now())
    oid = next_int_id(ctx, "order", start=51001001)
    order_num = next_int_id(ctx, "order_number", start=1021)
    order_name = f"#{order_num}"

    customer = _resolve_customer(ctx, data)
    email = data.get("email") or (customer.get("email") if customer else None)
    phone = data.get("phone") or (customer.get("phone") if customer else None)

    shipping_addr = data.get("shipping_address") or (customer.get("default_address") if customer else None)
    billing_addr = data.get("billing_address") or shipping_addr

    tags = data.get("tags", "")
    if isinstance(tags, list):
        tags = ", ".join(str(t) for t in tags)

    financial_status = str(data.get("financial_status") or default_financial_status)
    currency = str(data.get("currency") or "USD")

    if customer is not None:
        customer["orders_count"] = int(customer.get("orders_count") or 0) + 1
        customer["total_spent"] = fmt_money(float(customer.get("total_spent") or 0.0) + total_price)
        customer["last_order_id"] = oid
        customer["last_order_name"] = order_name
        customer["updated_at"] = now
        ctx.store.collection("customers").put(customer)

    order: Record = {
        "id": oid,
        "admin_graphql_api_id": f"gid://shopify/Order/{oid}",
        "name": order_name,
        "number": order_num - 1000,
        "order_number": order_num,
        "email": email,
        "phone": phone,
        "created_at": now,
        "updated_at": now,
        "processed_at": now,
        "closed_at": None,
        "cancelled_at": None,
        "cancel_reason": None,
        "currency": currency,
        "financial_status": financial_status,
        "fulfillment_status": None,
        "location_id": location_id,
        "subtotal_price": fmt_money(subtotal),
        "total_line_items_price": fmt_money(subtotal),
        "total_discounts": fmt_money(total_discounts),
        "total_tax": fmt_money(total_tax),
        "total_price": fmt_money(total_price),
        "total_weight": sum(int(li.get("grams") or 0) * int(li["quantity"]) for li in line_items),
        "taxes_included": bool(data.get("taxes_included", False)),
        "test": bool(data.get("test", False)),
        "confirmed": True,
        "note": data.get("note"),
        "note_attributes": list(data.get("note_attributes") or []),
        "tags": str(tags),
        "source_name": str(data.get("source_name") or source_name),
        "buyer_accepts_marketing": bool(data.get("buyer_accepts_marketing", False)),
        "customer": _customer_summary(customer) if customer else None,
        "billing_address": billing_addr,
        "shipping_address": shipping_addr,
        "shipping_lines": shipping_lines if isinstance(shipping_lines, list) else [],
        "line_items": line_items,
        "fulfillments": [],
        "refunds": [],
        "_inventory_allocations": decremented,
    }
    ctx.store.collection("orders").put(order)
    await emit_event(ctx, "orders/create", _clean_order(order))
    return order


def _recompute_fulfillment_status(order: Record) -> None:
    items = order.get("line_items", [])
    if not items:
        order["fulfillment_status"] = None
        return
    total_qty = sum(int(li["quantity"]) for li in items)
    remaining = sum(int(li.get("fulfillable_quantity", li["quantity"])) for li in items)
    if remaining <= 0:
        order["fulfillment_status"] = "fulfilled"
    elif remaining < total_qty:
        order["fulfillment_status"] = "partial"
    else:
        order["fulfillment_status"] = None


async def create_fulfillment_for_order(
    ctx: ProviderContext,
    order_id: int,
    data: Record,
) -> tuple[Record, Record]:
    """Create a fulfillment for ``order_id``, update line items & status, and emit ``orders/fulfilled``."""
    orders_coll = ctx.store.collection("orders")
    order = orders_coll.get(str(order_id))
    if order is None:
        raise fail(404)
    if order.get("cancelled_at") is not None:
        raise fail(422, errors={"base": ["Cannot fulfill a cancelled order"]})

    location_id = (
        int(data["location_id"])
        if data.get("location_id") is not None
        else int(order.get("location_id") or _primary_location_id(ctx))
    )
    if ctx.store.collection("locations").get(str(location_id)) is None:
        raise fail(422, errors={"location_id": [f"Location {location_id} not found"]})

    items_by_id = {int(li["id"]): li for li in order.get("line_items", [])}
    raw_req_items = data.get("line_items")
    fulfilled_items: list[Record] = []

    if isinstance(raw_req_items, list) and raw_req_items:
        for req_li in raw_req_items:
            if not isinstance(req_li, dict) or req_li.get("id") is None:
                raise fail(422, errors={"line_items": ["each item must include id"]})
            li = items_by_id.get(int(req_li["id"]))
            if li is None:
                raise fail(422, errors={"line_items": [f"line item {req_li['id']} not found on order"]})
            avail = int(li.get("fulfillable_quantity", 0))
            qty = int(req_li.get("quantity", avail))
            if qty <= 0 or qty > avail:
                raise fail(
                    422,
                    errors={
                        "line_items": [
                            f"Cannot fulfill quantity {qty} for line item {li['id']} (remaining {avail})"
                        ]
                    },
                )
            li["fulfillable_quantity"] = avail - qty
            li["fulfillment_status"] = "fulfilled" if li["fulfillable_quantity"] == 0 else "partial"
            snap = public(li)
            snap["quantity"] = qty
            fulfilled_items.append(snap)
    else:
        for li in order.get("line_items", []):
            avail = int(li.get("fulfillable_quantity", 0))
            if avail <= 0:
                continue
            li["fulfillable_quantity"] = 0
            li["fulfillment_status"] = "fulfilled"
            snap = public(li)
            snap["quantity"] = avail
            fulfilled_items.append(snap)

    if not fulfilled_items:
        raise fail(422, errors={"base": ["Order has no remaining fulfillable line items"]})

    tracking_info = data.get("tracking_info") if isinstance(data.get("tracking_info"), dict) else {}
    tracking_company = (
        data.get("tracking_company") or tracking_info.get("company") or data.get("carrier") or "UPS"
    )
    tracking_number = (
        data.get("tracking_number")
        or tracking_info.get("number")
        or (
            data["tracking_numbers"][0]
            if isinstance(data.get("tracking_numbers"), list) and data["tracking_numbers"]
            else None
        )
        or f"1Z999SHP{ctx.ids.digits(10)}"
    )
    tracking_numbers = (
        list(data["tracking_numbers"])
        if isinstance(data.get("tracking_numbers"), list) and data["tracking_numbers"]
        else [str(tracking_number)]
    )
    tracking_url = (
        data.get("tracking_url")
        or tracking_info.get("url")
        or f"https://tracking.halcyonadvisory.example/{tracking_number}"
    )
    tracking_urls = (
        list(data["tracking_urls"])
        if isinstance(data.get("tracking_urls"), list) and data["tracking_urls"]
        else [str(tracking_url)]
    )

    now = isoformat_z(ctx.clock.now())
    fid = next_int_id(ctx, "fulfillment", start=52001001)
    f_index = len(order.get("fulfillments", [])) + 1
    fulfillment: Record = {
        "id": fid,
        "order_id": order_id,
        "status": "success",
        "created_at": now,
        "updated_at": now,
        "service": "manual",
        "tracking_company": str(tracking_company),
        "shipment_status": str(data.get("shipment_status") or "in_transit"),
        "location_id": location_id,
        "name": f"{order['name']}.{f_index}",
        "tracking_number": str(tracking_number),
        "tracking_numbers": tracking_numbers,
        "tracking_url": str(tracking_url),
        "tracking_urls": tracking_urls,
        "notify_customer": bool(data.get("notify_customer", False)),
        "line_items": fulfilled_items,
        "admin_graphql_api_id": f"gid://shopify/Fulfillment/{fid}",
    }

    order.setdefault("fulfillments", []).append(fulfillment)
    _recompute_fulfillment_status(order)
    order["updated_at"] = now
    orders_coll.put(order)
    ctx.store.collection("fulfillments").put(fulfillment)

    if order["fulfillment_status"] == "fulfilled":
        await emit_event(ctx, "orders/fulfilled", _clean_order(order))
    await emit_event(ctx, "orders/updated", _clean_order(order))
    return order, fulfillment


async def fulfill_order_action(ctx: ProviderContext, order_id: int, payload: Record) -> Record:
    """Control-plane action ``fulfill_order``: fulfill an order and emit ``orders/fulfilled``."""
    order, fulfillment = await create_fulfillment_for_order(ctx, order_id, payload)
    return {"order": _clean_order(order), "fulfillment": public(fulfillment)}


async def refund_order_action(ctx: ProviderContext, order_id: int, payload: Record) -> Record:
    """Control-plane action ``refund_order``: record a refund, update financial_status, optionally restock."""
    orders_coll = ctx.store.collection("orders")
    order = orders_coll.get(str(order_id))
    if order is None:
        raise fail(404)

    now = isoformat_z(ctx.clock.now())
    order_total = float(order.get("total_price") or 0.0)
    already_refunded = sum(
        float(tx.get("amount") or 0.0) for rf in order.get("refunds", []) for tx in rf.get("transactions", [])
    )
    remaining = round(max(0.0, order_total - already_refunded), 2)

    raw_amount = payload.get("amount")
    if raw_amount is not None:
        try:
            refund_amount = round(float(raw_amount), 2)
        except (TypeError, ValueError) as exc:
            raise fail(400, "amount must be numeric.") from exc
        if refund_amount <= 0:
            raise fail(422, errors={"amount": ["must be greater than 0"]})
    else:
        refund_amount = remaining if remaining > 0 else order_total

    restock = bool(payload.get("restock", True))
    location_id = int(payload.get("location_id") or order.get("location_id") or _primary_location_id(ctx))
    refund_line_items: list[Record] = []

    raw_rli = payload.get("refund_line_items")
    items_by_id = {int(li["id"]): li for li in order.get("line_items", [])}
    if isinstance(raw_rli, list) and raw_rli:
        for entry in raw_rli:
            if not isinstance(entry, dict) or entry.get("line_item_id") is None:
                continue
            li = items_by_id.get(int(entry["line_item_id"]))
            if li is None:
                continue
            qty = int(entry.get("quantity", li["quantity"]))
            sub = round(float(li["price"]) * qty, 2)
            refund_line_items.append(
                {
                    "id": next_int_id(ctx, "refund_line_item", start=54001001),
                    "line_item_id": int(li["id"]),
                    "quantity": qty,
                    "location_id": location_id,
                    "restock_type": "return" if restock else "no_restock",
                    "subtotal": sub,
                    "total_tax": 0.0,
                    "line_item": public(li),
                }
            )
            if restock and li.get("_inventory_item_id") is not None:
                await adjust_inventory(ctx, int(li["_inventory_item_id"]), location_id, qty, emit=True)
    elif restock and refund_amount >= remaining and remaining > 0:
        # Full refund restock across line items
        for li in order.get("line_items", []):
            qty = int(li["quantity"])
            sub = round(float(li["price"]) * qty, 2)
            refund_line_items.append(
                {
                    "id": next_int_id(ctx, "refund_line_item", start=54001001),
                    "line_item_id": int(li["id"]),
                    "quantity": qty,
                    "location_id": location_id,
                    "restock_type": "return",
                    "subtotal": sub,
                    "total_tax": 0.0,
                    "line_item": public(li),
                }
            )
            inv_id = li.get("_inventory_item_id")
            if inv_id is None and li.get("variant_id") is not None:
                match = _find_variant(ctx, variant_id=int(li["variant_id"]))
                if match:
                    inv_id = int(match[1]["inventory_item_id"])
            if inv_id is not None:
                await adjust_inventory(ctx, int(inv_id), location_id, qty, emit=True)

    refund_id = next_int_id(ctx, "refund", start=53001001)
    tx_id = next_int_id(ctx, "transaction", start=55001001)
    refund: Record = {
        "id": refund_id,
        "order_id": order_id,
        "created_at": now,
        "processed_at": now,
        "note": str(payload.get("note") or payload.get("reason") or ""),
        "restock": restock,
        "refund_line_items": refund_line_items,
        "transactions": [
            {
                "id": tx_id,
                "order_id": order_id,
                "kind": "refund",
                "gateway": "manual",
                "status": "success",
                "amount": fmt_money(refund_amount),
                "currency": order.get("currency", "USD"),
                "created_at": now,
            }
        ],
        "admin_graphql_api_id": f"gid://shopify/Refund/{refund_id}",
    }

    order.setdefault("refunds", []).append(refund)
    new_total_refunded = round(already_refunded + refund_amount, 2)
    order["financial_status"] = "refunded" if new_total_refunded >= order_total else "partially_refunded"
    order["updated_at"] = now
    orders_coll.put(order)

    await emit_event(ctx, "refunds/create", refund)
    await emit_event(ctx, "orders/updated", _clean_order(order))
    return {"order": _clean_order(order), "refund": refund}


def _filter_orders(request: Request, ctx: ProviderContext) -> list[Record]:
    qp = request.query_params
    rows = ctx.store.collection("orders").values()

    ids = parse_csv_ints(qp.get("ids"), "ids")
    if ids is not None:
        rows = [r for r in rows if int(r["id"]) in ids]

    since_id = qp.get("since_id")
    if since_id is not None:
        try:
            sid = int(since_id)
        except ValueError as exc:
            raise fail(400, "since_id must be an integer.") from exc
        rows = [r for r in rows if int(r["id"]) > sid]

    if qp.get("name"):
        nm = qp["name"].strip().lower()
        rows = [r for r in rows if str(r.get("name") or "").lower() == nm]

    status = (qp.get("status") or "open").lower()
    if status == "open":
        rows = [r for r in rows if r.get("closed_at") is None and r.get("cancelled_at") is None]
    elif status == "closed":
        rows = [r for r in rows if r.get("closed_at") is not None]
    elif status == "cancelled":
        rows = [r for r in rows if r.get("cancelled_at") is not None]
    elif status != "any":
        raise fail(400, f"Invalid status filter: {status!r}.")

    fin = qp.get("financial_status")
    if fin and fin.lower() != "any":
        wanted_fin = {f.strip().lower() for f in fin.split(",") if f.strip()}
        rows = [r for r in rows if str(r.get("financial_status") or "").lower() in wanted_fin]

    ful = qp.get("fulfillment_status")
    if ful and ful.lower() != "any":
        fl = ful.lower()
        if fl in ("shipped", "fulfilled"):
            rows = [r for r in rows if r.get("fulfillment_status") == "fulfilled"]
        elif fl == "partial":
            rows = [r for r in rows if r.get("fulfillment_status") == "partial"]
        elif fl in ("unshipped", "unfulfilled"):
            rows = [r for r in rows if r.get("fulfillment_status") is None]

    rows = filter_by_time(rows, "created_at", qp.get("created_at_min"), qp.get("created_at_max"))
    rows = filter_by_time(rows, "updated_at", qp.get("updated_at_min"), qp.get("updated_at_max"))
    rows.sort(key=lambda r: int(r["id"]))
    return rows


def build_order_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Orders, Fulfillments, and Draft Orders endpoints."""

    # --- Orders ----------------------------------------------------------------

    @app.get(f"{API_PREFIX}/orders/count.json")
    async def count_orders(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_orders")
        return {"count": len(_filter_orders(request, ctx))}

    @app.get(f"{API_PREFIX}/orders.json")
    async def list_orders(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_orders")
        rows = _filter_orders(request, ctx)
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"orders": [project_fields(_clean_order(r), fields) for r in page]}

    @app.post(f"{API_PREFIX}/orders.json", status_code=201)
    async def create_order(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_orders")
        data = unwrap_resource(body, "order")
        order = await _create_order_record(ctx, data)
        return {"order": _clean_order(order)}

    @app.get(f"{API_PREFIX}/orders/{{order_id}}.json")
    async def get_order(request: Request, order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_orders")
        order = ctx.store.collection("orders").get(str(order_id))
        if order is None:
            raise fail(404)
        return {"order": project_fields(_clean_order(order), request.query_params.get("fields"))}

    @app.put(f"{API_PREFIX}/orders/{{order_id}}.json")
    async def update_order(request: Request, order_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_orders")
        coll = ctx.store.collection("orders")
        order = coll.get(str(order_id))
        if order is None:
            raise fail(404)
        data = unwrap_resource(body, "order")
        for field in (
            "note",
            "email",
            "phone",
            "shipping_address",
            "billing_address",
            "note_attributes",
            "buyer_accepts_marketing",
        ):
            if field in data:
                order[field] = data[field]
        if "tags" in data:
            tags = data["tags"]
            order["tags"] = ", ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")
        order["updated_at"] = isoformat_z(ctx.clock.now())
        coll.put(order)
        await emit_event(ctx, "orders/updated", _clean_order(order))
        return {"order": _clean_order(order)}

    @app.post(f"{API_PREFIX}/orders/{{order_id}}/cancel.json")
    async def cancel_order(request: Request, order_id: int, body: Any = Body(default=None)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_orders")
        coll = ctx.store.collection("orders")
        order = coll.get(str(order_id))
        if order is None:
            raise fail(404)
        if order.get("cancelled_at") is not None:
            raise fail(422, errors={"base": ["Order has already been cancelled."]})

        opts = body if isinstance(body, dict) else {}
        reason = str(opts.get("reason") or "other")
        restock = bool(opts.get("restock", True))

        if restock:
            allocs = order.get("_inventory_allocations")
            if isinstance(allocs, list) and allocs:
                for alloc in allocs:
                    await adjust_inventory(
                        ctx,
                        int(alloc["inventory_item_id"]),
                        int(alloc["location_id"]),
                        int(alloc["quantity"]),
                        emit=True,
                    )
                order["_inventory_allocations"] = []
            else:
                loc_id = int(order.get("location_id") or _primary_location_id(ctx))
                for li in order.get("line_items", []):
                    qty = int(li.get("fulfillable_quantity", li.get("quantity", 0)))
                    if qty <= 0:
                        continue
                    inv_id = li.get("_inventory_item_id")
                    if inv_id is None and li.get("variant_id") is not None:
                        match = _find_variant(ctx, variant_id=int(li["variant_id"]))
                        if match:
                            inv_id = int(match[1]["inventory_item_id"])
                    if inv_id is not None:
                        await adjust_inventory(ctx, int(inv_id), loc_id, qty, emit=True)

        now = isoformat_z(ctx.clock.now())
        order["cancelled_at"] = now
        order["cancel_reason"] = reason
        if order.get("financial_status") in ("paid", "partially_paid"):
            order["financial_status"] = "refunded"
        else:
            order["financial_status"] = "voided"
        order["updated_at"] = now
        coll.put(order)

        await emit_event(ctx, "orders/cancelled", _clean_order(order))
        return {"order": _clean_order(order)}

    @app.post(f"{API_PREFIX}/orders/{{order_id}}/close.json")
    async def close_order(request: Request, order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_orders")
        coll = ctx.store.collection("orders")
        order = coll.get(str(order_id))
        if order is None:
            raise fail(404)
        now = isoformat_z(ctx.clock.now())
        order["closed_at"] = now
        order["updated_at"] = now
        coll.put(order)
        return {"order": _clean_order(order)}

    @app.post(f"{API_PREFIX}/orders/{{order_id}}/open.json")
    async def open_order(request: Request, order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_orders")
        coll = ctx.store.collection("orders")
        order = coll.get(str(order_id))
        if order is None:
            raise fail(404)
        order["closed_at"] = None
        order["updated_at"] = isoformat_z(ctx.clock.now())
        coll.put(order)
        return {"order": _clean_order(order)}

    # --- Fulfillments ----------------------------------------------------------

    @app.get(f"{API_PREFIX}/orders/{{order_id}}/fulfillments.json")
    async def list_fulfillments(request: Request, response: Response, order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_fulfillments", "read_orders")
        order = ctx.store.collection("orders").get(str(order_id))
        if order is None:
            raise fail(404)
        rows = sorted(order.get("fulfillments", []), key=lambda f: int(f["id"]))
        page = paginate_cursor(request, response, rows)
        return {"fulfillments": [public(f) for f in page]}

    @app.get(f"{API_PREFIX}/orders/{{order_id}}/fulfillments/{{fulfillment_id}}.json")
    async def get_fulfillment(request: Request, order_id: int, fulfillment_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_fulfillments", "read_orders")
        order = ctx.store.collection("orders").get(str(order_id))
        if order is None:
            raise fail(404)
        for f in order.get("fulfillments", []):
            if int(f["id"]) == fulfillment_id:
                return {"fulfillment": public(f)}
        raise fail(404)

    @app.post(f"{API_PREFIX}/orders/{{order_id}}/fulfillments.json", status_code=201)
    async def create_fulfillment(request: Request, order_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_fulfillments", "write_orders")
        data = unwrap_resource(body, "fulfillment")
        _, fulfillment = await create_fulfillment_for_order(ctx, order_id, data)
        return {"fulfillment": public(fulfillment)}

    @app.post(f"{API_PREFIX}/orders/{{order_id}}/fulfillments/{{fulfillment_id}}/cancel.json")
    async def cancel_fulfillment(request: Request, order_id: int, fulfillment_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_fulfillments", "write_orders")
        orders_coll = ctx.store.collection("orders")
        order = orders_coll.get(str(order_id))
        if order is None:
            raise fail(404)

        target: Record | None = None
        for f in order.get("fulfillments", []):
            if int(f["id"]) == fulfillment_id:
                target = f
                break
        if target is None:
            raise fail(404)
        if target.get("status") == "cancelled":
            raise fail(422, errors={"base": ["Fulfillment has already been cancelled."]})

        now = isoformat_z(ctx.clock.now())
        target["status"] = "cancelled"
        target["updated_at"] = now

        items_by_id = {int(li["id"]): li for li in order.get("line_items", [])}
        for fli in target.get("line_items", []):
            li = items_by_id.get(int(fli["id"]))
            if li is not None:
                restored = min(
                    int(li["quantity"]), int(li.get("fulfillable_quantity", 0)) + int(fli["quantity"])
                )
                li["fulfillable_quantity"] = restored
                if restored == int(li["quantity"]):
                    li["fulfillment_status"] = None
                else:
                    li["fulfillment_status"] = "partial"

        _recompute_fulfillment_status(order)
        order["updated_at"] = now
        orders_coll.put(order)
        ctx.store.collection("fulfillments").put(target)
        return {"fulfillment": public(target)}

    # --- Draft Orders ----------------------------------------------------------

    def _filter_draft_orders(request: Request) -> list[Record]:
        qp = request.query_params
        rows = ctx.store.collection("draft_orders").values()
        ids = parse_csv_ints(qp.get("ids"), "ids")
        if ids is not None:
            rows = [r for r in rows if int(r["id"]) in ids]
        since_id = qp.get("since_id")
        if since_id is not None:
            try:
                sid = int(since_id)
            except ValueError as exc:
                raise fail(400, "since_id must be an integer.") from exc
            rows = [r for r in rows if int(r["id"]) > sid]
        if qp.get("status"):
            st = qp["status"].lower()
            rows = [r for r in rows if str(r.get("status") or "").lower() == st]
        rows = filter_by_time(rows, "updated_at", qp.get("updated_at_min"), qp.get("updated_at_max"))
        rows.sort(key=lambda r: int(r["id"]))
        return rows

    @app.get(f"{API_PREFIX}/draft_orders/count.json")
    async def count_draft_orders(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_draft_orders")
        return {"count": len(_filter_draft_orders(request))}

    @app.get(f"{API_PREFIX}/draft_orders.json")
    async def list_draft_orders(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_draft_orders")
        rows = _filter_draft_orders(request)
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"draft_orders": [project_fields(_clean_draft_order(r), fields) for r in page]}

    @app.post(f"{API_PREFIX}/draft_orders.json", status_code=201)
    async def create_draft_order(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_draft_orders")
        data = unwrap_resource(body, "draft_order")

        line_items, _ = _build_line_items(
            ctx, data.get("line_items"), id_counter_name="draft_line_item", id_start=82001001
        )
        subtotal = round(sum(float(li["price"]) * int(li["quantity"]) for li in line_items), 2)
        total_tax = round(float(data.get("total_tax", 0.0)), 2)
        total_price = round(subtotal + total_tax, 2)

        now = isoformat_z(ctx.clock.now())
        did = next_int_id(ctx, "draft_order", start=81001001)
        dnum = next_int_id(ctx, "draft_order_number", start=3)
        customer = _resolve_customer(ctx, data)
        email = data.get("email") or (customer.get("email") if customer else None)
        shipping_addr = data.get("shipping_address") or (
            customer.get("default_address") if customer else None
        )
        billing_addr = data.get("billing_address") or shipping_addr

        tags = data.get("tags", "")
        if isinstance(tags, list):
            tags = ", ".join(str(t) for t in tags)

        draft: Record = {
            "id": did,
            "order_id": None,
            "name": f"#D{dnum}",
            "customer": _customer_summary(customer) if customer else None,
            "shipping_address": shipping_addr,
            "billing_address": billing_addr,
            "note": data.get("note"),
            "note_attributes": list(data.get("note_attributes") or []),
            "email": email,
            "currency": str(data.get("currency") or "USD"),
            "invoice_sent_at": None,
            "invoice_url": f"https://halcyonadvisory.myshopify.com/invoices/{did}",
            "line_items": line_items,
            "shipping_line": data.get("shipping_line"),
            "tags": str(tags),
            "tax_exempt": bool(data.get("tax_exempt", False)),
            "taxes_included": bool(data.get("taxes_included", False)),
            "total_tax": fmt_money(total_tax),
            "subtotal_price": fmt_money(subtotal),
            "total_price": fmt_money(total_price),
            "completed_at": None,
            "created_at": now,
            "updated_at": now,
            "status": "open",
            "location_id": int(data["location_id"])
            if data.get("location_id") is not None
            else _primary_location_id(ctx),
            "admin_graphql_api_id": f"gid://shopify/DraftOrder/{did}",
        }
        ctx.store.collection("draft_orders").put(draft)
        await emit_event(ctx, "draft_orders/create", _clean_draft_order(draft))
        return {"draft_order": _clean_draft_order(draft)}

    @app.get(f"{API_PREFIX}/draft_orders/{{draft_order_id}}.json")
    async def get_draft_order(request: Request, draft_order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_draft_orders")
        draft = ctx.store.collection("draft_orders").get(str(draft_order_id))
        if draft is None:
            raise fail(404)
        return {"draft_order": project_fields(_clean_draft_order(draft), request.query_params.get("fields"))}

    @app.put(f"{API_PREFIX}/draft_orders/{{draft_order_id}}.json")
    async def update_draft_order(request: Request, draft_order_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_draft_orders")
        coll = ctx.store.collection("draft_orders")
        draft = coll.get(str(draft_order_id))
        if draft is None:
            raise fail(404)
        if draft.get("status") == "completed":
            raise fail(422, errors={"base": ["Cannot modify a completed draft order."]})

        data = unwrap_resource(body, "draft_order")
        if "line_items" in data:
            line_items, _ = _build_line_items(
                ctx, data["line_items"], id_counter_name="draft_line_item", id_start=82001001
            )
            draft["line_items"] = line_items
            subtotal = round(sum(float(li["price"]) * int(li["quantity"]) for li in line_items), 2)
            total_tax = round(float(data.get("total_tax", draft.get("total_tax") or 0.0)), 2)
            draft["subtotal_price"] = fmt_money(subtotal)
            draft["total_tax"] = fmt_money(total_tax)
            draft["total_price"] = fmt_money(subtotal + total_tax)

        for field in (
            "note",
            "email",
            "shipping_address",
            "billing_address",
            "note_attributes",
            "tax_exempt",
        ):
            if field in data:
                draft[field] = data[field]
        if "tags" in data:
            tags = data["tags"]
            draft["tags"] = ", ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")

        draft["updated_at"] = isoformat_z(ctx.clock.now())
        coll.put(draft)
        await emit_event(ctx, "draft_orders/update", _clean_draft_order(draft))
        return {"draft_order": _clean_draft_order(draft)}

    @app.delete(f"{API_PREFIX}/draft_orders/{{draft_order_id}}.json")
    async def delete_draft_order(request: Request, draft_order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_draft_orders")
        if ctx.store.collection("draft_orders").delete(str(draft_order_id)) is None:
            raise fail(404)
        return {}

    @app.put(f"{API_PREFIX}/draft_orders/{{draft_order_id}}/complete.json")
    async def complete_draft_order(request: Request, draft_order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_draft_orders")
        coll = ctx.store.collection("draft_orders")
        draft = coll.get(str(draft_order_id))
        if draft is None:
            raise fail(404)
        if draft.get("status") == "completed":
            raise fail(422, errors={"base": ["This draft order has already been completed."]})

        payment_pending = request.query_params.get("payment_pending", "false").lower() in ("true", "1")
        order_payload: Record = {
            "line_items": [
                {
                    "variant_id": li.get("variant_id"),
                    "product_id": li.get("product_id"),
                    "sku": li.get("sku"),
                    "title": li.get("title"),
                    "price": li.get("price"),
                    "quantity": li.get("quantity"),
                    "taxable": li.get("taxable", True),
                    "requires_shipping": li.get("requires_shipping", True),
                }
                for li in draft.get("line_items", [])
            ],
            "customer": draft.get("customer"),
            "email": draft.get("email"),
            "shipping_address": draft.get("shipping_address"),
            "billing_address": draft.get("billing_address"),
            "note": draft.get("note"),
            "note_attributes": draft.get("note_attributes", []),
            "tags": draft.get("tags", ""),
            "currency": draft.get("currency", "USD"),
            "total_tax": draft.get("total_tax", "0.00"),
            "location_id": draft.get("location_id") or _primary_location_id(ctx),
            "financial_status": "pending" if payment_pending else "paid",
        }
        order = await _create_order_record(
            ctx,
            order_payload,
            source_name="shopify_draft_order",
            default_financial_status="pending" if payment_pending else "paid",
        )
        now = isoformat_z(ctx.clock.now())
        draft["status"] = "completed"
        draft["order_id"] = int(order["id"])
        draft["completed_at"] = now
        draft["updated_at"] = now
        coll.put(draft)
        await emit_event(ctx, "draft_orders/update", _clean_draft_order(draft))
        return {"draft_order": _clean_draft_order(draft)}
