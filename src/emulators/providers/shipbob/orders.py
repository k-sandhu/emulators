"""ShipBob Orders, Shipments (Pick/Pack/Ship), Shipping Estimates, and Returns."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .auth import authenticate, filter_channel_id, resolve_channel
from .common import (
    MERCHANT_CHANNEL_IDS,
    fail,
    next_int_id,
    paginate,
    parse_csv_ints,
    parse_csv_strs,
    public,
    public_list,
    qget,
    require_body_dict,
)
from .inventory import (
    add_bin_stock,
    ensure_fc_entry,
    get_fc,
    get_inventory,
    recompute_inventory,
    record_ledger,
    remove_bin_stock,
)
from .webhooks import emit_event

RETURN_ACTIONS = ("Restock", "Quarantine", "Dispose")
NON_CANCELLABLE_SHIPMENT_STATUSES = frozenset(
    {"Completed", "Shipped", "Delivered", "LabeledCreated", "Cancelled"}
)


def _find_product(ctx: ProviderContext, entry: Record, channel_id: int) -> Record | None:
    products = ctx.store.collection("products")
    if entry.get("id") is not None:
        prod = products.get(str(entry["id"]))
        if prod is not None:
            return prod
    if entry.get("reference_id"):
        ref = str(entry["reference_id"])
        for prod in products.values():
            if prod["reference_id"] == ref and int(prod["channel"]["id"]) == channel_id:
                return prod
        for prod in products.values():
            if prod["reference_id"] == ref:
                return prod
    if entry.get("sku"):
        sku = str(entry["sku"]).lower()
        for prod in products.values():
            if prod["sku"].lower() == sku and int(prod["channel"]["id"]) == channel_id:
                return prod
        for prod in products.values():
            if prod["sku"].lower() == sku:
                return prod
    return None


def _resolve_order_allocations(
    ctx: ProviderContext,
    raw_products: list[Any],
    channel_id: int,
) -> tuple[list[Record], list[tuple[int, int]], float]:
    """Resolve order product lines into wire products, ``(inventory_id, qty)`` pairs, and total weight."""
    order_products: list[Record] = []
    inv_needs: dict[int, int] = {}
    total_weight_oz = 0.0

    for raw in raw_products:
        if not isinstance(raw, dict):
            raise fail(422, "Each product entry in order must be an object.")
        qty = int(raw.get("quantity", 0))
        if qty <= 0:
            raise fail(422, "Product quantity must be a positive integer.")

        prod = _find_product(ctx, raw, channel_id)
        if prod is not None:
            unit_price = float(raw.get("unit_price", prod["unit_price"]))
            total_weight_oz += float(prod.get("weight", 16.0)) * qty
            line_inv_items: list[Record] = []
            for comp in prod.get("fulfillable_inventory_items", []):
                cid = int(comp["id"])
                need = int(comp.get("quantity", 1)) * qty
                if not prod.get("is_digital", False):
                    inv_needs[cid] = inv_needs.get(cid, 0) + need
                line_inv_items.append({"id": cid, "name": comp["name"], "quantity": need})
            order_products.append(
                {
                    "id": int(prod["id"]),
                    "reference_id": prod["reference_id"],
                    "sku": prod["sku"],
                    "name": prod["name"],
                    "quantity": qty,
                    "unit_price": round(unit_price, 2),
                    "is_digital": bool(prod.get("is_digital", False)),
                    "inventory_items": line_inv_items,
                }
            )
        elif raw.get("inventory_id") is not None:
            inv = get_inventory(ctx, int(raw["inventory_id"]))
            if not inv.get("is_digital", False):
                inv_needs[int(inv["id"])] = inv_needs.get(int(inv["id"]), 0) + qty
            total_weight_oz += 16.0 * qty
            order_products.append(
                {
                    "id": int(inv["id"]),
                    "reference_id": inv["reference_id"],
                    "sku": inv["sku"],
                    "name": inv["name"],
                    "quantity": qty,
                    "unit_price": round(float(raw.get("unit_price", 25.0)), 2),
                    "is_digital": bool(inv.get("is_digital", False)),
                    "inventory_items": [{"id": int(inv["id"]), "name": inv["name"], "quantity": qty}],
                }
            )
        else:
            raise fail(
                422,
                f"Product could not be resolved (provide valid id, reference_id, sku, or inventory_id): {raw!r}.",
                code="ProductNotFound",
            )

    return order_products, list(inv_needs.items()), round(total_weight_oz, 2)


def _select_fulfillment_center(
    ctx: ProviderContext,
    inv_pairs: list[tuple[int, int]],
    recipient_country: str,
) -> tuple[Record, bool]:
    """Select the nearest/best-stocked FC. Returns ``(fc, has_sufficient_stock)``."""
    fcs = ctx.store.collection("fulfillment_centers").values()
    if not fcs:
        raise fail(500, "No fulfillment centers configured.")

    country_low = recipient_country.strip().lower()

    def _country_match(fc: Record) -> int:
        addr = fc["address"]
        if country_low in (addr["country"].lower(), addr["country_code"].lower()):
            return 1
        return 0

    def _fc_min_surplus(fc: Record) -> tuple[bool, int]:
        fc_id = int(fc["id"])
        surplus = 0
        for inv_id, qty in inv_pairs:
            item = get_inventory(ctx, inv_id)
            fc_entry = ensure_fc_entry(ctx, item, fc_id)
            avail = int(fc_entry["fulfillable_quantity"])
            if avail < qty:
                return False, -1
            surplus += avail - qty
        return True, surplus

    candidates: list[tuple[int, int, Record]] = []
    for fc in fcs:
        if not fc.get("active", True):
            continue
        ok, surplus = _fc_min_surplus(fc)
        if ok:
            candidates.append((_country_match(fc), surplus, fc))

    if candidates:
        candidates.sort(key=lambda t: (t[0], t[1], -int(t[2]["id"])), reverse=True)
        return candidates[0][2], True

    # Out of stock everywhere: choose preferred regional FC for exception record
    fallback = sorted(fcs, key=lambda fc: (_country_match(fc), -int(fc["id"])), reverse=True)[0]
    return fallback, False


def _append_shipment_log(shipment: Record, log_type: str, text: str, timestamp: str) -> None:
    logs = shipment.setdefault("logs", [])
    logs.append(
        {
            "log_type_id": len(logs) + 1,
            "log_type_name": log_type,
            "log_type_text": text,
            "timestamp": timestamp,
        }
    )
    timeline = shipment.setdefault("timeline", [])
    timeline.append({"event": log_type, "description": text, "timestamp": timestamp})


def _sync_order_shipment(ctx: ProviderContext, shipment: Record) -> Record:
    """Keep the embedded shipment summary on the parent order synchronized with ``shipment``."""
    order = ctx.store.collection("orders").get(str(shipment["order_id"]))
    if order is None:
        return shipment
    summary = _shipment_summary(shipment)
    replaced = False
    for idx, existing in enumerate(order["shipments"]):
        if int(existing["id"]) == int(shipment["id"]):
            order["shipments"][idx] = summary
            replaced = True
            break
    if not replaced:
        order["shipments"].append(summary)

    statuses = {s["status"] for s in order["shipments"]}
    if statuses == {"Cancelled"}:
        order["status"] = "Cancelled"
    elif statuses == {"Completed"}:
        order["status"] = "Completed"
    elif "Exception" in statuses:
        order["status"] = "Exception"
    elif "OnHold" in statuses:
        order["status"] = "OnHold"
    else:
        order["status"] = "Processing"
    return order


def _shipment_summary(shipment: Record) -> Record:
    return {k: v for k, v in shipment.items() if not k.startswith("_") and k not in ("timeline", "logs")}


def _release_shipment_inventory(ctx: ProviderContext, shipment: Record) -> None:
    """Release committed or backordered/exception quantities when a shipment is cancelled."""
    fc_id = int(shipment["location"]["id"])
    allocs: list[dict[str, int]] = shipment.get("_allocations", [])
    was_exception = bool(shipment.get("_is_exception_alloc", False))
    for alloc in allocs:
        item = get_inventory(ctx, int(alloc["inventory_id"]))
        fc_entry = ensure_fc_entry(ctx, item, fc_id)
        qty = int(alloc["quantity"])
        if was_exception:
            fc_entry["backordered_quantity"] = max(0, int(fc_entry["backordered_quantity"]) - qty)
            fc_entry["exception_quantity"] = max(0, int(fc_entry["exception_quantity"]) - qty)
        else:
            fc_entry["committed_quantity"] = max(0, int(fc_entry["committed_quantity"]) - qty)
        recompute_inventory(item)


async def _cancel_shipment_record(ctx: ProviderContext, shipment: Record) -> Record:
    if shipment["status"] in NON_CANCELLABLE_SHIPMENT_STATUSES:
        raise fail(
            422,
            f"Shipment {shipment['id']} cannot be cancelled in status {shipment['status']!r}.",
            code="ShipmentNotCancellable",
        )
    now = isoformat_z(ctx.clock.now())
    with ctx.store.lock:
        _release_shipment_inventory(ctx, shipment)
        shipment["status"] = "Cancelled"
        shipment["status_details"] = [
            {"id": 99, "name": "Cancelled", "description": "Shipment cancelled before label creation"}
        ]
        _append_shipment_log(shipment, "Cancelled", "Shipment cancelled and inventory released.", now)
        _sync_order_shipment(ctx, shipment)

    await emit_event(
        ctx,
        "order_shipment_cancelled",
        _shipment_summary(shipment),
        channel_id=int(shipment["channel"]["id"]),
    )
    return _shipment_summary(shipment)


async def pack_shipment(ctx: ProviderContext, shipment_id: int, *, package_type: str = "Box") -> Record:
    """Action helper: mark a ``Processing`` shipment as packed and emit ``shipment_packed``."""
    shipment = ctx.store.collection("shipments").get(str(shipment_id))
    if shipment is None:
        raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
    if shipment["status"] != "Processing":
        raise fail(
            422,
            f"Shipment {shipment_id} cannot be packed from status {shipment['status']!r}.",
            code="InvalidShipmentStatus",
        )
    now = isoformat_z(ctx.clock.now())
    with ctx.store.lock:
        shipment["packed"] = True
        shipment["packed_date"] = now
        shipment["actual_package_type"] = package_type
        shipment["status_details"] = [
            {"id": 10, "name": "Packed", "description": f"Shipment packed in {package_type}"}
        ]
        _append_shipment_log(shipment, "Packed", f"Items picked and packed into {package_type}.", now)
        _sync_order_shipment(ctx, shipment)

    await emit_event(
        ctx,
        "shipment_packed",
        _shipment_summary(shipment),
        channel_id=int(shipment["channel"]["id"]),
    )
    return _shipment_summary(shipment)


async def ship_shipment(
    ctx: ProviderContext,
    shipment_id: int,
    *,
    carrier: str | None = None,
    tracking_number: str | None = None,
) -> Record:
    """Action helper: ship a shipment, decrement on-hand + committed, set tracking, emit webhooks."""
    shipment = ctx.store.collection("shipments").get(str(shipment_id))
    if shipment is None:
        raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
    if shipment["status"] in ("Completed", "Cancelled", "Exception"):
        raise fail(
            422,
            f"Shipment {shipment_id} cannot be shipped from status {shipment['status']!r}.",
            code="InvalidShipmentStatus",
        )

    now = isoformat_z(ctx.clock.now())
    chosen_carrier = carrier or ("UPS" if shipment["shipping_method"] != "Standard" else "USPS")
    chosen_tracking = tracking_number or (
        f"1Z999AA{shipment_id:010d}" if chosen_carrier == "UPS" else f"9400111899{shipment_id:012d}"
    )
    tracking_url = f"https://track.shipbob.example/{chosen_carrier.lower()}/{chosen_tracking}"
    fc_id = int(shipment["location"]["id"])
    affected_items: list[Record] = []

    with ctx.store.lock:
        for alloc in shipment.get("_allocations", []):
            item = get_inventory(ctx, int(alloc["inventory_id"]))
            fc_entry = ensure_fc_entry(ctx, item, fc_id)
            qty = int(alloc["quantity"])
            prev_onhand = int(fc_entry["onhand_quantity"])
            remove_bin_stock(fc_entry, qty)
            fc_entry["committed_quantity"] = max(0, int(fc_entry["committed_quantity"]) - qty)
            recompute_inventory(item)
            record_ledger(
                ctx,
                item,
                fc_entry,
                change_type="order_shipped",
                quantity_delta=-qty,
                previous_onhand=prev_onhand,
                new_onhand=int(fc_entry["onhand_quantity"]),
                reason=f"Shipped order #{shipment['order_id']} / shipment #{shipment_id}",
                reference_type="shipment",
                reference_id=shipment_id,
                actor="warehouse",
            )
            affected_items.append(item)

        shipment["status"] = "Completed"
        shipment["actual_fulfillment_date"] = now
        shipment["status_details"] = [
            {"id": 20, "name": "LabeledCreated", "description": f"Shipped via {chosen_carrier}"}
        ]
        shipment["tracking"] = {
            "tracking_number": chosen_tracking,
            "carrier": chosen_carrier,
            "carrier_service": shipment["shipping_method"],
            "tracking_url": tracking_url,
            "shipped_date": now,
            "delivered_date": None,
        }
        _append_shipment_log(
            shipment,
            "Shipped",
            f"Label created and handed to {chosen_carrier} (tracking {chosen_tracking}).",
            now,
        )
        _sync_order_shipment(ctx, shipment)

    chan_id = int(shipment["channel"]["id"])
    await emit_event(ctx, "order_shipped", _shipment_summary(shipment), channel_id=chan_id)
    for item in affected_items:
        await emit_event(ctx, "inventory_level_updated", public(item))
    return _shipment_summary(shipment)


async def deliver_shipment(ctx: ProviderContext, shipment_id: int) -> Record:
    """Action helper: mark a shipped shipment as delivered and emit ``order_shipment_delivered``."""
    shipment = ctx.store.collection("shipments").get(str(shipment_id))
    if shipment is None:
        raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
    if shipment["status"] != "Completed" or not (shipment.get("tracking") or {}).get("tracking_number"):
        raise fail(
            422,
            f"Shipment {shipment_id} must be shipped before it can be marked delivered.",
            code="InvalidShipmentStatus",
        )
    now = isoformat_z(ctx.clock.now())
    with ctx.store.lock:
        shipment["tracking"]["delivered_date"] = now
        shipment["delivery_status"] = "Delivered"
        shipment["status_details"] = [
            {"id": 30, "name": "Delivered", "description": "Delivered to recipient address"}
        ]
        _append_shipment_log(shipment, "Delivered", "Carrier confirmed delivery to recipient.", now)
        _sync_order_shipment(ctx, shipment)

    await emit_event(
        ctx,
        "order_shipment_delivered",
        _shipment_summary(shipment),
        channel_id=int(shipment["channel"]["id"]),
    )
    return _shipment_summary(shipment)


async def hold_shipment(ctx: ProviderContext, shipment_id: int, *, reason: str = "Manual hold") -> Record:
    """Action helper: place an active shipment on hold and emit ``order_shipment_on_hold``."""
    shipment = ctx.store.collection("shipments").get(str(shipment_id))
    if shipment is None:
        raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
    if shipment["status"] in ("Completed", "Cancelled"):
        raise fail(
            422,
            f"Shipment {shipment_id} cannot be placed on hold from status {shipment['status']!r}.",
            code="InvalidShipmentStatus",
        )
    now = isoformat_z(ctx.clock.now())
    with ctx.store.lock:
        shipment["status"] = "OnHold"
        shipment["status_details"] = [{"id": 40, "name": "OnHold", "description": reason}]
        _append_shipment_log(shipment, "OnHold", f"Shipment placed on hold: {reason}.", now)
        _sync_order_shipment(ctx, shipment)

    await emit_event(
        ctx,
        "order_shipment_on_hold",
        _shipment_summary(shipment),
        channel_id=int(shipment["channel"]["id"]),
    )
    return _shipment_summary(shipment)


async def complete_return(
    ctx: ProviderContext,
    return_id: int,
    *,
    bin_code: str = "A-01-01",
    actor: str = "warehouse",
) -> Record:
    """Action helper: complete a return (Restock / Quarantine / Dispose) and emit webhooks."""
    ret = ctx.store.collection("returns").get(str(return_id))
    if ret is None:
        raise fail(404, f"Return {return_id} not found.", code="ReturnNotFound")
    if ret["status"] in ("Completed", "Cancelled"):
        raise fail(
            422,
            f"Return {return_id} cannot be completed from status {ret['status']!r}.",
            code="InvalidReturnStatus",
        )

    fc_id = int(ret["fulfillment_center"]["id"])
    now = isoformat_z(ctx.clock.now())
    restocked_items: list[Record] = []

    with ctx.store.lock:
        for line in ret["inventory"]:
            inv_id = int(line["id"])
            item = get_inventory(ctx, inv_id)
            fc_entry = ensure_fc_entry(ctx, item, fc_id)
            qty = int(line["quantity"])
            action_info = line["action_requested"]
            action = action_info["action"] if isinstance(action_info, dict) else str(action_info)
            prev_onhand = int(fc_entry["onhand_quantity"])

            if action == "Restock":
                add_bin_stock(fc_entry, qty, bin_code=bin_code)
                recompute_inventory(item)
                record_ledger(
                    ctx,
                    item,
                    fc_entry,
                    change_type="return_restock",
                    quantity_delta=qty,
                    previous_onhand=prev_onhand,
                    new_onhand=int(fc_entry["onhand_quantity"]),
                    bin_code=bin_code,
                    reason=f"Restocked return #{return_id}",
                    reference_type="return",
                    reference_id=return_id,
                    actor=actor,
                )
                line["action_taken"] = {"action": "Restock", "quantity": qty}
                restocked_items.append(item)
            elif action == "Quarantine":
                fc_entry["exception_quantity"] = int(fc_entry["exception_quantity"]) + qty
                recompute_inventory(item)
                record_ledger(
                    ctx,
                    item,
                    fc_entry,
                    change_type="return_quarantine",
                    quantity_delta=0,
                    previous_onhand=prev_onhand,
                    new_onhand=int(fc_entry["onhand_quantity"]),
                    reason=f"Quarantined {qty} unit(s) from return #{return_id}",
                    reference_type="return",
                    reference_id=return_id,
                    actor=actor,
                )
                line["action_taken"] = {"action": "Quarantine", "quantity": qty}
            else:
                record_ledger(
                    ctx,
                    item,
                    fc_entry,
                    change_type="return_dispose",
                    quantity_delta=0,
                    previous_onhand=prev_onhand,
                    new_onhand=int(fc_entry["onhand_quantity"]),
                    reason=f"Disposed {qty} unit(s) from return #{return_id}",
                    reference_type="return",
                    reference_id=return_id,
                    actor=actor,
                )
                line["action_taken"] = {"action": "Dispose", "quantity": qty}

        ret["status"] = "Completed"
        ret["completed_date"] = now
        ret["status_history"].append({"status": "Completed", "timestamp": now})

    await emit_event(ctx, "return_completed", public(ret), channel_id=int(ret["channel"]["id"]))
    for item in restocked_items:
        await emit_event(ctx, "inventory_level_updated", public(item))
    return public(ret)


def build_order_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ShipBob Orders, Shipments, Estimates, and Returns routes."""

    @app.get("/1.0/order")
    async def list_orders(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read")
        cid = filter_channel_id(ctx, auth)
        rows = ctx.store.collection("orders").values()
        if cid is not None:
            rows = [r for r in rows if int(r["channel"]["id"]) == cid]
        elif auth.is_admin:
            rows = [r for r in rows if int(r["channel"]["id"]) in MERCHANT_CHANNEL_IDS]

        if ids := parse_csv_ints(qget(request, "IDs", "ids"), "IDs"):
            rows = [r for r in rows if int(r["id"]) in ids]
        if refs := parse_csv_strs(qget(request, "ReferenceIds", "reference_ids")):
            rows = [r for r in rows if r["reference_id"] in refs]
        if status := qget(request, "Status", "status"):
            wanted = {s.strip().lower() for s in status.split(",") if s.strip()}
            rows = [r for r in rows if r["status"].lower() in wanted]

        page = paginate(request, response, rows)
        return public_list(page)

    @app.post("/1.0/order/estimate")
    async def estimate_order(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read", "orders_write")
        data = require_body_dict(body)
        recipient = data.get("recipient") if isinstance(data.get("recipient"), dict) else {}
        address = recipient.get("address") if isinstance(recipient.get("address"), dict) else {}
        country = str(address.get("country") or address.get("country_code") or "US")

        raw_products = data.get("products")
        if not isinstance(raw_products, list) or not raw_products:
            raise fail(422, "products must be a non-empty list.")

        total_weight_oz = 0.0
        for raw in raw_products:
            if not isinstance(raw, dict):
                raise fail(422, "Each product entry must be an object.")
            qty = max(1, int(raw.get("quantity", 1)))
            prod = _find_product(ctx, raw, auth.default_channel_id)
            weight_oz = float(prod["weight"]) if prod is not None else 16.0
            total_weight_oz += weight_oz * qty

        fcs = ctx.store.collection("fulfillment_centers").values()
        country_low = country.lower()
        fc = next(
            (
                f
                for f in fcs
                if country_low in (f["address"]["country"].lower(), f["address"]["country_code"].lower())
            ),
            fcs[0],
        )
        international = country_low not in (
            fc["address"]["country"].lower(),
            fc["address"]["country_code"].lower(),
        )
        weight_lbs = max(0.5, total_weight_oz / 16.0)
        intl_surcharge = 14.0 if international else 0.0

        standard = round(5.75 + weight_lbs * 1.15 + intl_surcharge, 2)
        expedited = round(12.50 + weight_lbs * 2.10 + intl_surcharge * 1.5, 2)
        overnight = round(24.95 + weight_lbs * 3.85 + intl_surcharge * 2.2, 2)

        estimates = [
            {
                "shipping_method": "Standard",
                "estimated_price": standard,
                "currency": "USD",
                "estimated_transit_days": 7 if international else 4,
                "fulfillment_center": {"id": int(fc["id"]), "name": fc["name"]},
            },
            {
                "shipping_method": "Expedited",
                "estimated_price": expedited,
                "currency": "USD",
                "estimated_transit_days": 4 if international else 2,
                "fulfillment_center": {"id": int(fc["id"]), "name": fc["name"]},
            },
            {
                "shipping_method": "Overnight",
                "estimated_price": overnight,
                "currency": "USD",
                "estimated_transit_days": 2 if international else 1,
                "fulfillment_center": {"id": int(fc["id"]), "name": fc["name"]},
            },
        ]
        requested_methods = data.get("shipping_methods")
        if isinstance(requested_methods, list) and requested_methods:
            wanted = {str(m).lower() for m in requested_methods}
            filtered = [e for e in estimates if e["shipping_method"].lower() in wanted]
            if filtered:
                estimates = filtered

        return {
            "total_price": estimates[0]["estimated_price"],
            "total_weight_oz": round(total_weight_oz, 2),
            "estimated_fulfillment_center": {"id": int(fc["id"]), "name": fc["name"]},
            "estimates": estimates,
        }

    @app.get("/1.0/order/{order_id}")
    async def read_order(request: Request, order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read")
        order = ctx.store.collection("orders").get(str(order_id))
        if order is None:
            raise fail(404, f"Order {order_id} not found.", code="OrderNotFound")
        auth.check_channel_access(int(order["channel"]["id"]))
        return public(order)

    @app.post("/1.0/order", status_code=201)
    async def create_order(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_write")
        data = require_body_dict(body)
        channel = resolve_channel(ctx, auth, write=True)
        channel_id = int(channel["id"])

        reference_id = str(data.get("reference_id") or "").strip()
        if not reference_id:
            raise fail(422, "reference_id is required.", errors={"reference_id": ["Required"]})

        # Enforce unique reference_id per channel
        for existing in ctx.store.collection("orders").values():
            if int(existing["channel"]["id"]) == channel_id and existing["reference_id"] == reference_id:
                raise fail(
                    422,
                    f"Duplicate order reference_id '{reference_id}' on channel {channel_id}.",
                    code="DuplicateReferenceId",
                    errors={"reference_id": ["Order with this reference_id already exists on this channel."]},
                )

        recipient = data.get("recipient")
        if not isinstance(recipient, dict) or not str(recipient.get("name") or "").strip():
            raise fail(422, "recipient.name is required.", errors={"recipient": ["Required"]})
        address = recipient.get("address")
        if not isinstance(address, dict) or not str(address.get("address1") or "").strip():
            raise fail(
                422, "recipient.address.address1 is required.", errors={"recipient.address": ["Required"]}
            )

        raw_products = data.get("products")
        if not isinstance(raw_products, list) or not raw_products:
            raise fail(422, "products must be a non-empty list.", errors={"products": ["Required"]})

        order_products, inv_pairs, total_weight_oz = _resolve_order_allocations(ctx, raw_products, channel_id)
        order_type = str(data.get("type") or ("B2B" if channel_id == 1002 else "DTC"))
        if order_type not in ("DTC", "B2B"):
            raise fail(422, "type must be 'DTC' or 'B2B'.")

        shipping_method = str(data.get("shipping_method") or "Standard")
        now = isoformat_z(ctx.clock.now())
        order_id = next_int_id(ctx, "order", start=20100)
        shipment_id = next_int_id(ctx, "shipment", start=60100)
        order_number = str(data.get("order_number") or f"ORD-{order_id}")
        recipient_country = str(address.get("country") or address.get("country_code") or "US")

        with ctx.store.lock:
            fc, in_stock = _select_fulfillment_center(ctx, inv_pairs, recipient_country)
            fc_id = int(fc["id"])
            alloc_records = [{"inventory_id": inv_id, "quantity": qty} for inv_id, qty in inv_pairs]

            for inv_id, qty in inv_pairs:
                item = get_inventory(ctx, inv_id)
                fc_entry = ensure_fc_entry(ctx, item, fc_id)
                if in_stock:
                    fc_entry["committed_quantity"] = int(fc_entry["committed_quantity"]) + qty
                else:
                    fc_entry["backordered_quantity"] = int(fc_entry["backordered_quantity"]) + qty
                    fc_entry["exception_quantity"] = int(fc_entry["exception_quantity"]) + qty
                recompute_inventory(item)

            ship_status = "Processing" if in_stock else "Exception"
            status_details = (
                [{"id": 1, "name": "Processing", "description": "Inventory allocated and ready to pick"}]
                if in_stock
                else [{"id": 2, "name": "OutOfStock", "description": "Insufficient fulfillable inventory"}]
            )

            shipment: Record = {
                "id": shipment_id,
                "order_id": order_id,
                "reference_id": reference_id,
                "order_number": order_number,
                "created_date": now,
                "status": ship_status,
                "status_details": status_details,
                "shipping_method": shipping_method,
                "location": {"id": fc_id, "name": fc["name"]},
                "channel": {"id": channel_id, "name": channel["name"]},
                "recipient": {
                    "name": recipient["name"],
                    "email": recipient.get("email") or "",
                    "phone_number": recipient.get("phone_number") or recipient.get("phone") or "",
                    "address": {
                        "address1": address.get("address1", ""),
                        "address2": address.get("address2", ""),
                        "city": address.get("city", ""),
                        "state": address.get("state", ""),
                        "zip_code": address.get("zip_code", ""),
                        "country": recipient_country,
                    },
                },
                "products": order_products,
                "measurements": {
                    "total_weight_oz": total_weight_oz,
                    "length_in": 10.0,
                    "width_in": 8.0,
                    "height_in": 4.0,
                },
                "tracking": None,
                "actual_fulfillment_date": None,
                "delivery_status": None,
                "packed": False,
                "packed_date": None,
                "timeline": [],
                "logs": [],
                "_allocations": alloc_records,
                "_is_exception_alloc": not in_stock,
            }
            if in_stock:
                _append_shipment_log(
                    shipment,
                    "Created",
                    f"Order received and allocated to {fc['name']}.",
                    now,
                )
            else:
                _append_shipment_log(
                    shipment,
                    "Exception",
                    "Order placed in OutOfStock exception due to insufficient fulfillable inventory.",
                    now,
                )

            order: Record = {
                "id": order_id,
                "reference_id": reference_id,
                "order_number": order_number,
                "created_date": now,
                "purchase_date": str(data.get("purchase_date") or now),
                "status": ship_status,
                "shipping_method": shipping_method,
                "recipient": shipment["recipient"],
                "products": order_products,
                "shipments": [_shipment_summary(shipment)],
                "channel": {"id": channel_id, "name": channel["name"]},
                "tags": list(data.get("tags") or []),
                "type": order_type,
            }
            ctx.store.collection("shipments").put(shipment)
            ctx.store.collection("orders").put(order)

        if not in_stock:
            await emit_event(
                ctx,
                "order_shipment_exception",
                _shipment_summary(shipment),
                channel_id=channel_id,
            )
        return public(order)

    @app.post("/1.0/order/{order_id}/cancel")
    async def cancel_order(request: Request, order_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_write")
        order = ctx.store.collection("orders").get(str(order_id))
        if order is None:
            raise fail(404, f"Order {order_id} not found.", code="OrderNotFound")
        auth.check_channel_access(int(order["channel"]["id"]))

        shipments = [ctx.store.collection("shipments").get(str(s["id"])) for s in order["shipments"]]
        live_shipments = [s for s in shipments if s is not None]
        if not live_shipments or all(
            s["status"] in NON_CANCELLABLE_SHIPMENT_STATUSES for s in live_shipments
        ):
            raise fail(
                422,
                f"Order {order_id} cannot be cancelled because its shipment(s) are already shipped or cancelled.",
                code="OrderNotCancellable",
            )
        for ship in live_shipments:
            if ship["status"] not in NON_CANCELLABLE_SHIPMENT_STATUSES:
                await _cancel_shipment_record(ctx, ship)
        return public(order)

    @app.get("/1.0/order/{order_id}/shipment/{shipment_id}")
    async def read_order_shipment(request: Request, order_id: int, shipment_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read", "fulfillments_read")
        shipment = ctx.store.collection("shipments").get(str(shipment_id))
        if shipment is None or int(shipment["order_id"]) != order_id:
            raise fail(
                404, f"Shipment {shipment_id} for order {order_id} not found.", code="ShipmentNotFound"
            )
        auth.check_channel_access(int(shipment["channel"]["id"]))
        return _shipment_summary(shipment)

    @app.post("/1.0/order/{order_id}/shipment/{shipment_id}/cancel")
    async def cancel_order_shipment(request: Request, order_id: int, shipment_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_write")
        shipment = ctx.store.collection("shipments").get(str(shipment_id))
        if shipment is None or int(shipment["order_id"]) != order_id:
            raise fail(
                404, f"Shipment {shipment_id} for order {order_id} not found.", code="ShipmentNotFound"
            )
        auth.check_channel_access(int(shipment["channel"]["id"]))
        return await _cancel_shipment_record(ctx, shipment)

    @app.get("/1.0/shipment")
    async def list_shipments(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read", "fulfillments_read")
        cid = filter_channel_id(ctx, auth)
        rows = ctx.store.collection("shipments").values()
        if cid is not None:
            rows = [r for r in rows if int(r["channel"]["id"]) == cid]
        elif auth.is_admin:
            rows = [r for r in rows if int(r["channel"]["id"]) in MERCHANT_CHANNEL_IDS]

        if status := qget(request, "Status", "status"):
            wanted = {s.strip().lower() for s in status.split(",") if s.strip()}
            rows = [r for r in rows if r["status"].lower() in wanted]
        if oid := qget(request, "OrderId", "order_id"):
            try:
                order_id = int(oid)
            except ValueError as exc:
                raise fail(400, "OrderId must be an integer.") from exc
            rows = [r for r in rows if int(r["order_id"]) == order_id]

        page = paginate(request, response, rows)
        return [_shipment_summary(r) for r in page]

    @app.get("/1.0/shipment/{shipment_id}")
    async def read_shipment(request: Request, shipment_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read", "fulfillments_read")
        shipment = ctx.store.collection("shipments").get(str(shipment_id))
        if shipment is None:
            raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
        auth.check_channel_access(int(shipment["channel"]["id"]))
        return _shipment_summary(shipment)

    @app.get("/1.0/shipment/{shipment_id}/timeline")
    async def shipment_timeline(request: Request, shipment_id: int) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read", "fulfillments_read")
        shipment = ctx.store.collection("shipments").get(str(shipment_id))
        if shipment is None:
            raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
        auth.check_channel_access(int(shipment["channel"]["id"]))
        return list(shipment.get("timeline", []))

    @app.get("/1.0/shipment/{shipment_id}/logs")
    async def shipment_logs(request: Request, shipment_id: int) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("orders_read", "fulfillments_read")
        shipment = ctx.store.collection("shipments").get(str(shipment_id))
        if shipment is None:
            raise fail(404, f"Shipment {shipment_id} not found.", code="ShipmentNotFound")
        auth.check_channel_access(int(shipment["channel"]["id"]))
        return list(shipment.get("logs", []))

    @app.get("/1.0/return")
    async def list_returns(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("returns_read")
        cid = filter_channel_id(ctx, auth)
        rows = ctx.store.collection("returns").values()
        if cid is not None:
            rows = [r for r in rows if int(r["channel"]["id"]) == cid]
        elif auth.is_admin:
            rows = [r for r in rows if int(r["channel"]["id"]) in MERCHANT_CHANNEL_IDS]

        if status := qget(request, "Status", "status"):
            wanted = {s.strip().lower() for s in status.split(",") if s.strip()}
            rows = [r for r in rows if r["status"].lower() in wanted]
        if ref := qget(request, "ReferenceId", "reference_id"):
            rows = [r for r in rows if r.get("reference_id") == ref]

        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/1.0/return/{return_id}")
    async def read_return(request: Request, return_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("returns_read")
        ret = ctx.store.collection("returns").get(str(return_id))
        if ret is None:
            raise fail(404, f"Return {return_id} not found.", code="ReturnNotFound")
        auth.check_channel_access(int(ret["channel"]["id"]))
        return public(ret)

    @app.post("/1.0/return", status_code=201)
    async def create_return(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("returns_write")
        data = require_body_dict(body)
        channel = resolve_channel(ctx, auth, write=True)

        fc_obj = data.get("fulfillment_center")
        raw_fc = fc_obj.get("id") if isinstance(fc_obj, dict) else data.get("fulfillment_center_id")
        if raw_fc is None:
            raw_fc = 1
        fc = get_fc(ctx, int(raw_fc))

        raw_inv = data.get("inventory")
        if not isinstance(raw_inv, list) or not raw_inv:
            raise fail(422, "inventory must be a non-empty list of return items.")

        lines: list[Record] = []
        for entry in raw_inv:
            if not isinstance(entry, dict) or ("id" not in entry and "inventory_id" not in entry):
                raise fail(422, "Each return inventory entry requires id and quantity.")
            inv_id = int(entry.get("id", entry.get("inventory_id")))
            item = get_inventory(ctx, inv_id)
            qty = int(entry.get("quantity", 0))
            if qty <= 0:
                raise fail(422, "Return item quantity must be positive.")

            raw_action = entry.get("action_requested", "Restock")
            if isinstance(raw_action, dict):
                action = str(raw_action.get("action") or "Restock")
                instructions = str(raw_action.get("instructions") or "")
            else:
                action = str(raw_action)
                instructions = str(entry.get("instructions") or "")
            if action not in RETURN_ACTIONS:
                raise fail(
                    422,
                    f"action_requested must be one of {', '.join(RETURN_ACTIONS)}.",
                    errors={"action_requested": ["Invalid return action"]},
                )
            lines.append(
                {
                    "id": inv_id,
                    "name": item["name"],
                    "sku": item["sku"],
                    "quantity": qty,
                    "action_requested": {"action": action, "instructions": instructions},
                    "action_taken": None,
                }
            )

        rid = next_int_id(ctx, "return", start=4001)
        now = isoformat_z(ctx.clock.now())
        ret: Record = {
            "id": rid,
            "reference_id": str(data.get("reference_id") or f"RMA-{rid}"),
            "original_shipment_id": data.get("original_shipment_id"),
            "tracking_number": str(data.get("tracking_number") or f"RMA9400{rid:08d}"),
            "status": "AwaitingArrival",
            "fulfillment_center": {"id": int(fc["id"]), "name": fc["name"]},
            "channel": {"id": int(channel["id"]), "name": channel["name"]},
            "inventory": lines,
            "insert_date": now,
            "completed_date": None,
            "status_history": [{"status": "AwaitingArrival", "timestamp": now}],
        }
        ctx.store.collection("returns").put(ret)
        return public(ret)

    @app.post("/1.0/return/{return_id}/cancel")
    async def cancel_return(request: Request, return_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("returns_write")
        ret = ctx.store.collection("returns").get(str(return_id))
        if ret is None:
            raise fail(404, f"Return {return_id} not found.", code="ReturnNotFound")
        auth.check_channel_access(int(ret["channel"]["id"]))
        if ret["status"] in ("Completed", "Cancelled"):
            raise fail(
                422,
                f"Return {return_id} cannot be cancelled from status {ret['status']!r}.",
                code="InvalidReturnStatus",
            )
        now = isoformat_z(ctx.clock.now())
        ret["status"] = "Cancelled"
        ret["status_history"].append({"status": "Cancelled", "timestamp": now})
        return public(ret)
