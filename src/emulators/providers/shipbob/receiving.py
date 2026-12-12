"""ShipBob Warehouse Receiving Orders (WROs) v1.0 & v2.0 + real PDF box labels."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.world.documents import make_pdf

from .auth import authenticate, filter_channel_id, resolve_channel
from .common import (
    MERCHANT_CHANNEL_IDS,
    fail,
    next_int_id,
    paginate,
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
)
from .webhooks import emit_event

PACKAGE_TYPES = ("Package", "Pallet", "FloorLoadedContainer")
BOX_PACKAGING_TYPES = ("OneSkuPerBox", "MultipleSkuPerBox", "EverythingInOneBox")
WRO_STATUSES = ("Awaiting", "Arrived", "Processing", "Completed", "Cancelled")


def _append_history(wro: Record, status: str, timestamp: str) -> None:
    history = wro.setdefault("status_history", [])
    history.append({"id": len(history) + 1, "status": status, "timestamp": timestamp})
    wro["status"] = status
    wro["last_updated_date"] = timestamp


def _parse_wro_items(ctx: ProviderContext, data: Record) -> tuple[list[Record], list[Record]]:
    """Accept either ``inventory_quantities`` or ShipBob's ``boxes`` payload and normalize both."""
    inv_rows: list[Record] = []
    boxes: list[Record] = []

    raw_iq = data.get("inventory_quantities")
    raw_boxes = data.get("boxes")

    if isinstance(raw_iq, list) and raw_iq:
        for idx, row in enumerate(raw_iq, 1):
            if not isinstance(row, dict) or "inventory_id" not in row:
                raise fail(
                    422, "Each inventory_quantities entry requires inventory_id and expected_quantity."
                )
            item = get_inventory(ctx, int(row["inventory_id"]))
            qty = int(row.get("expected_quantity", row.get("quantity", 0)))
            if qty <= 0:
                raise fail(422, "expected_quantity must be a positive integer.")
            lot_no = row.get("lot_number")
            exp_date = row.get("expiration_date")
            inv_rows.append(
                {
                    "inventory_id": int(item["id"]),
                    "sku": item["sku"],
                    "name": item["name"],
                    "expected_quantity": qty,
                    "received_quantity": 0,
                    "stowed_quantity": 0,
                    "lot_number": lot_no,
                    "expiration_date": exp_date,
                }
            )
            boxes.append(
                {
                    "box_number": idx,
                    "tracking_number": row.get("tracking_number") or "",
                    "box_items": [
                        {
                            "inventory_id": int(item["id"]),
                            "sku": item["sku"],
                            "quantity": qty,
                            "lot_number": lot_no,
                            "expiration_date": exp_date,
                        }
                    ],
                }
            )
    elif isinstance(raw_boxes, list) and raw_boxes:
        totals: dict[tuple[int, str | None, str | None], Record] = {}
        for idx, box in enumerate(raw_boxes, 1):
            if (
                not isinstance(box, dict)
                or not isinstance(box.get("box_items"), list)
                or not box["box_items"]
            ):
                raise fail(422, "Each box must contain a non-empty box_items array.")
            norm_items: list[Record] = []
            for bi in box["box_items"]:
                if not isinstance(bi, dict) or "inventory_id" not in bi:
                    raise fail(422, "Each box_item requires inventory_id and quantity.")
                item = get_inventory(ctx, int(bi["inventory_id"]))
                qty = int(bi.get("quantity", 0))
                if qty <= 0:
                    raise fail(422, "box_item quantity must be positive.")
                lot_no = bi.get("lot_number")
                exp_date = bi.get("expiration_date")
                norm_items.append(
                    {
                        "inventory_id": int(item["id"]),
                        "sku": item["sku"],
                        "quantity": qty,
                        "lot_number": lot_no,
                        "expiration_date": exp_date,
                    }
                )
                key = (int(item["id"]), lot_no, exp_date)
                if key not in totals:
                    totals[key] = {
                        "inventory_id": int(item["id"]),
                        "sku": item["sku"],
                        "name": item["name"],
                        "expected_quantity": 0,
                        "received_quantity": 0,
                        "stowed_quantity": 0,
                        "lot_number": lot_no,
                        "expiration_date": exp_date,
                    }
                totals[key]["expected_quantity"] += qty
            boxes.append(
                {
                    "box_number": int(box.get("box_number", idx)),
                    "tracking_number": str(box.get("tracking_number") or ""),
                    "box_items": norm_items,
                }
            )
        inv_rows = list(totals.values())
    else:
        raise fail(422, "Either inventory_quantities or boxes is required.")

    return inv_rows, boxes


def arrive_wro(ctx: ProviderContext, wro_id: int) -> Record:
    """Transition an ``Awaiting`` WRO to ``Arrived``."""
    wro = ctx.store.collection("receiving_orders").get(str(wro_id))
    if wro is None:
        raise fail(404, f"Warehouse receiving order {wro_id} not found.", code="WroNotFound")
    if wro["status"] != "Awaiting":
        raise fail(
            422,
            f"WRO {wro_id} cannot arrive from status {wro['status']!r}.",
            code="InvalidWroStatus",
        )
    now = isoformat_z(ctx.clock.now())
    wro["arrived_date"] = now
    _append_history(wro, "Arrived", now)
    return public(wro)


async def complete_wro(
    ctx: ProviderContext,
    wro_id: int,
    *,
    received_quantities: dict[str, int] | None = None,
    bin_code: str | None = None,
    actor: str = "warehouse",
) -> Record:
    """Complete a WRO: move awaiting stock into on-hand + fulfillable and emit webhooks."""
    wro = ctx.store.collection("receiving_orders").get(str(wro_id))
    if wro is None:
        raise fail(404, f"Warehouse receiving order {wro_id} not found.", code="WroNotFound")
    if wro["status"] in ("Completed", "Cancelled"):
        raise fail(
            422,
            f"WRO {wro_id} cannot be completed from status {wro['status']!r}.",
            code="InvalidWroStatus",
        )

    fc_id = int(wro["fulfillment_center"]["id"])
    now = isoformat_z(ctx.clock.now())
    qty_overrides = {int(k): int(v) for k, v in (received_quantities or {}).items()}
    affected_items: list[Record] = []

    with ctx.store.lock:
        for line in wro["inventory_quantities"]:
            inv_id = int(line["inventory_id"])
            item = get_inventory(ctx, inv_id)
            fc_entry = ensure_fc_entry(ctx, item, fc_id)
            expected = int(line["expected_quantity"])
            received = qty_overrides.get(inv_id, expected)
            if received < 0:
                raise fail(422, "received_quantity cannot be negative.")

            target_bin = bin_code or (
                "C-01-01" if line.get("lot_number") or item.get("is_lot") else "B-01-01"
            )
            prev_onhand = int(fc_entry["onhand_quantity"])
            fc_entry["awaiting_quantity"] = max(0, int(fc_entry["awaiting_quantity"]) - expected)
            if received > 0:
                add_bin_stock(
                    fc_entry,
                    received,
                    bin_code=target_bin,
                    lot_number=line.get("lot_number"),
                    expiration_date=line.get("expiration_date"),
                )
            recompute_inventory(item)
            line["received_quantity"] = received
            line["stowed_quantity"] = received

            record_ledger(
                ctx,
                item,
                fc_entry,
                change_type="wro_received",
                quantity_delta=received,
                previous_onhand=prev_onhand,
                new_onhand=int(fc_entry["onhand_quantity"]),
                bin_code=target_bin,
                lot_number=line.get("lot_number"),
                expiration_date=line.get("expiration_date"),
                reason=f"Completed WRO #{wro_id} ({wro['purchase_order_number']})",
                reference_type="wro",
                reference_id=wro_id,
                actor=actor,
            )
            affected_items.append(item)

        if wro["status"] == "Awaiting":
            wro["arrived_date"] = now
            _append_history(wro, "Arrived", now)
        if wro["status"] == "Arrived":
            _append_history(wro, "Processing", now)
        wro["completed_date"] = now
        _append_history(wro, "Completed", now)

    chan_id = int(wro["channel"]["id"])
    await emit_event(ctx, "wro_completed", public(wro), channel_id=chan_id)
    for item in affected_items:
        await emit_event(ctx, "inventory_level_updated", public(item))
    return public(wro)


def _render_box_labels_pdf(ctx: ProviderContext, wro: Record) -> bytes:
    """Render deterministic, parser-valid PDF box labels for ``wro`` and cache in blobs."""
    fc = ctx.store.collection("fulfillment_centers").get(str(wro["fulfillment_center"]["id"]))
    fc_addr = ""
    if fc is not None:
        a = fc["address"]
        fc_addr = f"{a['address1']}, {a['city']}, {a['state']} {a['zip_code']}, {a['country']}"

    paragraphs = [
        f"WRO ID: {wro['id']}   |   PO Number: {wro['purchase_order_number']}   |   Status: {wro['status']}",
        f"Destination Fulfillment Center: {wro['fulfillment_center']['name']} (ID {wro['fulfillment_center']['id']})",
        f"Ship-To Address: {fc_addr}" if fc_addr else "Ship-To Address: ShipBob Receiving Dock",
        f"Package Type: {wro['package_type']}   |   Box Packaging: {wro['box_packaging_type']}   |   Expected Arrival: {wro['expected_arrival_date']}",
    ]
    boxes = wro.get("boxes") or []
    total_boxes = max(1, len(boxes))
    for idx, box in enumerate(boxes, 1):
        lines = [f"BOX {idx} OF {total_boxes} — WRO-{wro['id']}-B{idx:03d}"]
        for item in box.get("box_items", []):
            lot = f" | Lot: {item['lot_number']}" if item.get("lot_number") else ""
            exp = f" | Exp: {item['expiration_date']}" if item.get("expiration_date") else ""
            lines.append(
                f"  SKU: {item['sku']} (Inv #{item['inventory_id']}) | Qty: {item['quantity']}{lot}{exp}"
            )
        paragraphs.append("\n".join(lines))

    pdf_bytes = make_pdf(
        f"ShipBob WRO #{wro['id']} Box Labels",
        paragraphs,
        author=ctx.world.org.name,
        created=ctx.clock.now(),
    )
    ctx.store.blobs.put(pdf_bytes)
    return pdf_bytes


def build_receiving_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ShipBob v1.0 & v2.0 Warehouse Receiving Order endpoints."""

    @app.get("/1.0/receiving")
    @app.get("/2.0/receiving")
    async def list_wros(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("receiving_read")
        cid = filter_channel_id(ctx, auth)
        rows = ctx.store.collection("receiving_orders").values()
        if cid is not None:
            rows = [r for r in rows if int(r["channel"]["id"]) == cid]
        elif auth.is_admin:
            rows = [r for r in rows if int(r["channel"]["id"]) in MERCHANT_CHANNEL_IDS]

        if status := qget(request, "Status", "status"):
            wanted = {s.strip().lower() for s in status.split(",") if s.strip()}
            rows = [r for r in rows if r["status"].lower() in wanted]
        if po := qget(request, "PurchaseOrderNumber", "purchase_order_number"):
            rows = [r for r in rows if r["purchase_order_number"] == po]
        if fc_raw := qget(request, "FulfillmentCenterId", "LocationId"):
            try:
                fc_id = int(fc_raw)
            except ValueError as exc:
                raise fail(400, "FulfillmentCenterId must be an integer.") from exc
            rows = [r for r in rows if int(r["fulfillment_center"]["id"]) == fc_id]

        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/1.0/receiving/{wro_id}")
    @app.get("/2.0/receiving/{wro_id}")
    async def read_wro(request: Request, wro_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("receiving_read")
        wro = ctx.store.collection("receiving_orders").get(str(wro_id))
        if wro is None:
            raise fail(404, f"Warehouse receiving order {wro_id} not found.", code="WroNotFound")
        auth.check_channel_access(int(wro["channel"]["id"]))
        return public(wro)

    @app.post("/1.0/receiving", status_code=201)
    @app.post("/2.0/receiving", status_code=201)
    async def create_wro(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("receiving_write")
        data = require_body_dict(body)
        channel = resolve_channel(ctx, auth, write=True)

        fc_obj = data.get("fulfillment_center")
        raw_fc_id = fc_obj.get("id") if isinstance(fc_obj, dict) else data.get("fulfillment_center_id")
        if raw_fc_id is None:
            raw_fc_id = data.get("location_id")
        if raw_fc_id is None:
            raise fail(422, "fulfillment_center.id is required.", errors={"fulfillment_center": ["Required"]})
        fc = get_fc(ctx, int(raw_fc_id))

        package_type = str(data.get("package_type") or "Package")
        if package_type not in PACKAGE_TYPES:
            raise fail(
                422,
                f"package_type must be one of {', '.join(PACKAGE_TYPES)}.",
                errors={"package_type": ["Invalid package_type"]},
            )
        box_packaging_type = str(data.get("box_packaging_type") or "OneSkuPerBox")
        if box_packaging_type not in BOX_PACKAGING_TYPES:
            raise fail(
                422,
                f"box_packaging_type must be one of {', '.join(BOX_PACKAGING_TYPES)}.",
                errors={"box_packaging_type": ["Invalid box_packaging_type"]},
            )

        inv_rows, boxes = _parse_wro_items(ctx, data)
        wid = next_int_id(ctx, "wro", start=3001)
        now = isoformat_z(ctx.clock.now())
        po_number = str(data.get("purchase_order_number") or f"PO-{wid}")
        expected_arrival = str(data.get("expected_arrival_date") or now)

        wro: Record = {
            "id": wid,
            "purchase_order_number": po_number,
            "status": "Awaiting",
            "package_type": package_type,
            "box_packaging_type": box_packaging_type,
            "fulfillment_center": {"id": int(fc["id"]), "name": fc["name"]},
            "expected_arrival_date": expected_arrival,
            "insert_date": now,
            "last_updated_date": now,
            "arrived_date": None,
            "completed_date": None,
            "inventory_quantities": inv_rows,
            "boxes": boxes,
            "status_history": [{"id": 1, "status": "Awaiting", "timestamp": now}],
            "channel": {"id": int(channel["id"]), "name": channel["name"]},
        }

        with ctx.store.lock:
            for line in inv_rows:
                item = get_inventory(ctx, int(line["inventory_id"]))
                fc_entry = ensure_fc_entry(ctx, item, int(fc["id"]))
                fc_entry["awaiting_quantity"] = int(fc_entry["awaiting_quantity"]) + int(
                    line["expected_quantity"]
                )
                recompute_inventory(item)
            ctx.store.collection("receiving_orders").put(wro)

        return public(wro)

    @app.post("/1.0/receiving/{wro_id}/cancel")
    @app.post("/2.0/receiving/{wro_id}/cancel")
    async def cancel_wro(request: Request, wro_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("receiving_write")
        wro = ctx.store.collection("receiving_orders").get(str(wro_id))
        if wro is None:
            raise fail(404, f"Warehouse receiving order {wro_id} not found.", code="WroNotFound")
        auth.check_channel_access(int(wro["channel"]["id"]))
        if wro["status"] in ("Completed", "Cancelled"):
            raise fail(
                422,
                f"WRO {wro_id} cannot be cancelled from status {wro['status']!r}.",
                code="InvalidWroStatus",
            )

        fc_id = int(wro["fulfillment_center"]["id"])
        now = isoformat_z(ctx.clock.now())
        with ctx.store.lock:
            for line in wro["inventory_quantities"]:
                item = get_inventory(ctx, int(line["inventory_id"]))
                fc_entry = ensure_fc_entry(ctx, item, fc_id)
                fc_entry["awaiting_quantity"] = max(
                    0, int(fc_entry["awaiting_quantity"]) - int(line["expected_quantity"])
                )
                recompute_inventory(item)
            _append_history(wro, "Cancelled", now)

        return public(wro)

    @app.get("/1.0/receiving/{wro_id}/box-labels")
    @app.get("/2.0/receiving/{wro_id}/box-labels")
    async def wro_box_labels(request: Request, wro_id: int) -> Response:
        auth = authenticate(request, ctx)
        auth.require_scope("receiving_read")
        wro = ctx.store.collection("receiving_orders").get(str(wro_id))
        if wro is None:
            raise fail(404, f"Warehouse receiving order {wro_id} not found.", code="WroNotFound")
        auth.check_channel_access(int(wro["channel"]["id"]))
        pdf_bytes = _render_box_labels_pdf(ctx, wro)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="wro-{wro_id}-box-labels.pdf"'},
        )
