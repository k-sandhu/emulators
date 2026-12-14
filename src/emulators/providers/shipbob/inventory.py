"""ShipBob inventory levels, bin/lot tracking, immutable ledger, transfers, and cycle counts."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .auth import authenticate
from .common import (
    fail,
    next_int_id,
    paginate,
    parse_bool,
    parse_csv_ints,
    parse_csv_strs,
    public,
    public_list,
    qget,
    require_body_dict,
)
from .webhooks import emit_event


def get_fc(ctx: ProviderContext, fc_id: int) -> Record:
    fc = ctx.store.collection("fulfillment_centers").get(str(fc_id))
    if fc is None:
        raise fail(404, f"Fulfillment center {fc_id} not found.", code="FulfillmentCenterNotFound")
    return fc


def get_inventory(ctx: ProviderContext, inventory_id: int) -> Record:
    item = ctx.store.collection("inventory").get(str(inventory_id))
    if item is None:
        raise fail(404, f"Inventory item {inventory_id} not found.", code="InventoryNotFound")
    return item


def ensure_fc_entry(ctx: ProviderContext, item: Record, fc_id: int) -> Record:
    """Return the per-FC inventory breakdown entry for ``fc_id``, creating it if needed."""
    for entry in item["fulfillable_quantity_by_fulfillment_center"]:
        if int(entry["id"]) == int(fc_id):
            return entry
    fc = get_fc(ctx, fc_id)
    entry: Record = {
        "id": int(fc["id"]),
        "name": fc["name"],
        "fulfillable_quantity": 0,
        "onhand_quantity": 0,
        "committed_quantity": 0,
        "awaiting_quantity": 0,
        "internal_transfer_quantity": 0,
        "sellable_quantity": 0,
        "exception_quantity": 0,
        "backordered_quantity": 0,
        "bins": [],
    }
    item["fulfillable_quantity_by_fulfillment_center"].append(entry)
    item["fulfillable_quantity_by_fulfillment_center"].sort(key=lambda e: int(e["id"]))
    return entry


def recompute_inventory(item: Record) -> Record:
    """Recalculate per-FC quantities from bins and aggregate ``total_*`` fields."""
    total_fulfillable = 0
    total_onhand = 0
    total_committed = 0
    total_awaiting = 0
    total_transfer = 0
    total_sellable = 0
    total_exception = 0
    total_backordered = 0

    for entry in item["fulfillable_quantity_by_fulfillment_center"]:
        bins = entry.setdefault("bins", [])
        onhand = sum(int(b.get("quantity", 0)) for b in bins)
        committed = max(0, int(entry.get("committed_quantity", 0)))
        awaiting = max(0, int(entry.get("awaiting_quantity", 0)))
        transfer = max(0, int(entry.get("internal_transfer_quantity", 0)))
        exception = max(0, int(entry.get("exception_quantity", 0)))
        backordered = max(0, int(entry.get("backordered_quantity", 0)))
        fulfillable = max(0, onhand - committed)
        sellable = max(0, fulfillable - backordered)

        entry["onhand_quantity"] = onhand
        entry["committed_quantity"] = committed
        entry["awaiting_quantity"] = awaiting
        entry["internal_transfer_quantity"] = transfer
        entry["exception_quantity"] = exception
        entry["backordered_quantity"] = backordered
        entry["fulfillable_quantity"] = fulfillable
        entry["sellable_quantity"] = sellable

        total_onhand += onhand
        total_committed += committed
        total_awaiting += awaiting
        total_transfer += transfer
        total_exception += exception
        total_backordered += backordered
        total_fulfillable += fulfillable
        total_sellable += sellable

    item["total_onhand_quantity"] = total_onhand
    item["total_committed_quantity"] = total_committed
    item["total_awaiting_quantity"] = total_awaiting
    item["total_internal_transfer_quantity"] = total_transfer
    item["total_exception_quantity"] = total_exception
    item["total_backordered_quantity"] = total_backordered
    item["total_fulfillable_quantity"] = total_fulfillable
    item["total_sellable_quantity"] = total_sellable
    return item


def _find_bin(
    fc_entry: Record,
    bin_code: str,
    lot_number: str | None = None,
    expiration_date: str | None = None,
) -> Record | None:
    for row in fc_entry.setdefault("bins", []):
        if (
            row["bin_code"] == bin_code
            and row.get("lot_number") == lot_number
            and row.get("expiration_date") == expiration_date
        ):
            return row
    return None


def add_bin_stock(
    fc_entry: Record,
    quantity: int,
    *,
    bin_code: str = "A-01-01",
    lot_number: str | None = None,
    expiration_date: str | None = None,
) -> Record:
    if quantity < 0:
        raise fail(422, "Quantity to add must be non-negative.")
    row = _find_bin(fc_entry, bin_code, lot_number, expiration_date)
    if row is None:
        row = {
            "bin_code": bin_code,
            "lot_number": lot_number,
            "expiration_date": expiration_date,
            "quantity": 0,
        }
        fc_entry.setdefault("bins", []).append(row)
    row["quantity"] = int(row["quantity"]) + quantity
    return row


def set_bin_stock(
    fc_entry: Record,
    quantity: int,
    *,
    bin_code: str = "A-01-01",
    lot_number: str | None = None,
    expiration_date: str | None = None,
) -> tuple[int, Record]:
    if quantity < 0:
        raise fail(422, "Resulting bin quantity cannot be negative.")
    row = _find_bin(fc_entry, bin_code, lot_number, expiration_date)
    previous = int(row["quantity"]) if row is not None else 0
    if row is None:
        row = {
            "bin_code": bin_code,
            "lot_number": lot_number,
            "expiration_date": expiration_date,
            "quantity": quantity,
        }
        fc_entry.setdefault("bins", []).append(row)
    else:
        row["quantity"] = quantity
    return previous, row


def remove_bin_stock(
    fc_entry: Record,
    quantity: int,
    *,
    bin_code: str | None = None,
    lot_number: str | None = None,
    expiration_date: str | None = None,
) -> None:
    """Decrement physical stock from a specific bin or FEFO/FIFO across bins in ``fc_entry``."""
    if quantity <= 0:
        return
    bins = fc_entry.setdefault("bins", [])
    if bin_code is not None:
        row = _find_bin(fc_entry, bin_code, lot_number, expiration_date)
        if row is None or int(row["quantity"]) < quantity:
            avail = int(row["quantity"]) if row is not None else 0
            raise fail(
                422,
                f"Insufficient stock in bin {bin_code}: requested {quantity}, available {avail}.",
                code="InsufficientInventory",
            )
        row["quantity"] = int(row["quantity"]) - quantity
        return

    # FEFO (earliest expiration date first) then bin order
    candidates = [
        b
        for b in bins
        if int(b["quantity"]) > 0
        and (lot_number is None or b.get("lot_number") == lot_number)
        and (expiration_date is None or b.get("expiration_date") == expiration_date)
    ]
    candidates.sort(key=lambda b: (b.get("expiration_date") or "9999-12-31", b["bin_code"]))
    total_avail = sum(int(b["quantity"]) for b in candidates)
    if total_avail < quantity:
        raise fail(
            422,
            f"Insufficient on-hand stock at fulfillment center {fc_entry['id']}: "
            f"requested {quantity}, available {total_avail}.",
            code="InsufficientInventory",
        )
    remaining = quantity
    for row in candidates:
        take = min(int(row["quantity"]), remaining)
        row["quantity"] = int(row["quantity"]) - take
        remaining -= take
        if remaining == 0:
            break


def record_ledger(
    ctx: ProviderContext,
    item: Record,
    fc_entry: Record,
    *,
    change_type: str,
    quantity_delta: int,
    previous_onhand: int,
    new_onhand: int,
    bin_code: str | None = None,
    lot_number: str | None = None,
    expiration_date: str | None = None,
    reason: str = "",
    reference_type: str | None = None,
    reference_id: int | str | None = None,
    actor: str = "system",
    created_date: str | None = None,
) -> Record:
    """Append an immutable inventory ledger entry."""
    lid = next_int_id(ctx, "ledger", start=1)
    entry: Record = {
        "id": lid,
        "inventory_id": int(item["id"]),
        "sku": item["sku"],
        "fulfillment_center_id": int(fc_entry["id"]),
        "fulfillment_center_name": fc_entry["name"],
        "bin_code": bin_code,
        "lot_number": lot_number,
        "expiration_date": expiration_date,
        "change_type": change_type,
        "quantity_delta": int(quantity_delta),
        "previous_onhand": int(previous_onhand),
        "new_onhand": int(new_onhand),
        "reason": reason,
        "reference_type": reference_type,
        "reference_id": reference_id,
        "actor": actor,
        "created_date": created_date or isoformat_z(ctx.clock.now()),
    }
    ctx.store.collection("inventory_ledger").put(entry)
    return entry


def build_inventory_item(
    ctx: ProviderContext,
    *,
    inv_id: int,
    name: str,
    sku: str,
    reference_id: str,
    is_digital: bool = False,
    is_lot: bool = False,
) -> Record:
    """Create a fresh ``InventoryItem`` initialized across all active fulfillment centers."""
    fcs = ctx.store.collection("fulfillment_centers").values()
    item: Record = {
        "id": inv_id,
        "name": name,
        "sku": sku,
        "reference_id": reference_id,
        "is_digital": is_digital,
        "is_case_pick": False,
        "is_lot": is_lot,
        "is_active": True,
        "total_fulfillable_quantity": 0,
        "total_onhand_quantity": 0,
        "total_committed_quantity": 0,
        "total_awaiting_quantity": 0,
        "total_internal_transfer_quantity": 0,
        "total_sellable_quantity": 0,
        "total_exception_quantity": 0,
        "total_backordered_quantity": 0,
        "fulfillable_quantity_by_fulfillment_center": [
            {
                "id": int(fc["id"]),
                "name": fc["name"],
                "fulfillable_quantity": 0,
                "onhand_quantity": 0,
                "committed_quantity": 0,
                "awaiting_quantity": 0,
                "internal_transfer_quantity": 0,
                "sellable_quantity": 0,
                "exception_quantity": 0,
                "backordered_quantity": 0,
                "bins": [],
            }
            for fc in fcs
        ],
    }
    return item


async def complete_transfer(
    ctx: ProviderContext,
    transfer_id: int,
    *,
    items_override: list[Record] | None = None,
    actor: str = "system",
) -> Record:
    """Complete an ``InTransit`` inventory transfer and stow stock at the destination FC."""
    transfer = ctx.store.collection("inventory_transfers").get(str(transfer_id))
    if transfer is None:
        raise fail(404, f"Inventory transfer {transfer_id} not found.", code="TransferNotFound")
    if transfer["status"] != "InTransit":
        raise fail(
            422,
            f"Inventory transfer {transfer_id} cannot be received from status {transfer['status']!r}.",
            code="InvalidTransferStatus",
        )

    override_map: dict[int, Record] = {}
    if items_override:
        for row in items_override:
            if isinstance(row, dict) and "inventory_id" in row:
                override_map[int(row["inventory_id"])] = row

    dest_fc_id = int(transfer["destination_fulfillment_center_id"])
    affected_items: list[Record] = []

    with ctx.store.lock:
        for line in transfer["items"]:
            inv_id = int(line["inventory_id"])
            item = get_inventory(ctx, inv_id)
            dest_fc = ensure_fc_entry(ctx, item, dest_fc_id)
            override = override_map.get(inv_id, {})
            received_qty = int(override.get("received_quantity", line["quantity"]))
            if received_qty < 0:
                raise fail(422, "received_quantity cannot be negative.")
            dest_bin = str(
                override.get("destination_bin_code") or line.get("destination_bin_code") or "A-01-01"
            )

            prev_onhand = int(dest_fc["onhand_quantity"])
            dest_fc["internal_transfer_quantity"] = max(
                0, int(dest_fc["internal_transfer_quantity"]) - int(line["quantity"])
            )
            if received_qty > 0:
                add_bin_stock(
                    dest_fc,
                    received_qty,
                    bin_code=dest_bin,
                    lot_number=line.get("lot_number"),
                    expiration_date=line.get("expiration_date"),
                )
            recompute_inventory(item)
            line["received_quantity"] = received_qty
            line["destination_bin_code"] = dest_bin

            record_ledger(
                ctx,
                item,
                dest_fc,
                change_type="transfer_in",
                quantity_delta=received_qty,
                previous_onhand=prev_onhand,
                new_onhand=int(dest_fc["onhand_quantity"]),
                bin_code=dest_bin,
                lot_number=line.get("lot_number"),
                expiration_date=line.get("expiration_date"),
                reason=f"Received internal transfer #{transfer_id}",
                reference_type="inventory_transfer",
                reference_id=transfer_id,
                actor=actor,
            )
            affected_items.append(item)

        transfer["status"] = "Completed"
        transfer["received_date"] = isoformat_z(ctx.clock.now())

    for item in affected_items:
        await emit_event(ctx, "inventory_level_updated", public(item))
    return public(transfer)


def build_inventory_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ShipBob v1.0 & v2.0 inventory, adjustment, ledger, transfer, and cycle-count routes."""

    @app.get("/1.0/inventory")
    @app.get("/2.0/inventory-level")
    async def list_inventory(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        rows = ctx.store.collection("inventory").values()

        if ids := parse_csv_ints(qget(request, "IDs", "ids"), "IDs"):
            rows = [r for r in rows if int(r["id"]) in ids]
        if skus := parse_csv_strs(qget(request, "SKUs", "SKU", "sku", "skus")):
            low_skus = {s.lower() for s in skus}
            rows = [r for r in rows if str(r.get("sku", "")).lower() in low_skus]
        if search := qget(request, "Search", "search"):
            needle = search.lower()
            rows = [
                r
                for r in rows
                if needle in str(r.get("name", "")).lower() or needle in str(r.get("sku", "")).lower()
            ]
        if (is_active := parse_bool(qget(request, "IsActive", "Active"))) is not None:
            rows = [r for r in rows if bool(r.get("is_active", True)) == is_active]
        if (is_digital := parse_bool(qget(request, "IsDigital"))) is not None:
            rows = [r for r in rows if bool(r.get("is_digital", False)) == is_digital]
        if (is_lot := parse_bool(qget(request, "IsLot"))) is not None:
            rows = [r for r in rows if bool(r.get("is_lot", False)) == is_lot]
        if fc_raw := qget(request, "FulfillmentCenterId", "LocationId"):
            try:
                fc_id = int(fc_raw)
            except ValueError as exc:
                raise fail(400, "FulfillmentCenterId must be an integer.") from exc
            rows = [
                r
                for r in rows
                if any(int(e["id"]) == fc_id for e in r["fulfillable_quantity_by_fulfillment_center"])
            ]

        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/1.0/inventory/{inventory_id}")
    @app.get("/2.0/inventory-level/{inventory_id}")
    async def read_inventory(request: Request, inventory_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        return public(get_inventory(ctx, inventory_id))

    @app.post("/2.0/inventory-level/{inventory_id}/adjust")
    async def adjust_inventory(request: Request, inventory_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_inventory_write()
        data = require_body_dict(body)
        item = get_inventory(ctx, inventory_id)

        raw_fc = data.get("fulfillment_center_id")
        if raw_fc is None:
            raw_fc = data.get("location_id")
        if raw_fc is None:
            raise fail(
                422, "fulfillment_center_id is required.", errors={"fulfillment_center_id": ["Required"]}
            )
        try:
            fc_id = int(raw_fc)
        except (TypeError, ValueError) as exc:
            raise fail(422, "fulfillment_center_id must be an integer.") from exc

        action = str(data.get("action") or data.get("adjustment_type") or "").strip().lower()
        if action not in ("add", "subtract", "set"):
            raise fail(
                422,
                "action must be one of 'add', 'subtract', or 'set'.",
                errors={"action": ["Must be add, subtract, or set"]},
            )
        raw_qty = data.get("quantity")
        if raw_qty is None or isinstance(raw_qty, bool):
            raise fail(422, "quantity is required and must be an integer.", errors={"quantity": ["Required"]})
        try:
            qty = int(raw_qty)
        except (TypeError, ValueError) as exc:
            raise fail(422, "quantity must be an integer.") from exc
        if qty < 0 or (action in ("add", "subtract") and qty == 0):
            raise fail(422, "quantity must be positive for add/subtract and >= 0 for set.")

        bin_code = str(data.get("bin_code") or "A-01-01").strip() or "A-01-01"
        lot_number = data.get("lot_number")
        expiration_date = data.get("expiration_date")
        reason = str(data.get("reason") or f"Manual {action} adjustment")

        with ctx.store.lock:
            fc_entry = ensure_fc_entry(ctx, item, fc_id)
            prev_onhand = int(fc_entry["onhand_quantity"])
            if action == "add":
                add_bin_stock(
                    fc_entry,
                    qty,
                    bin_code=bin_code,
                    lot_number=lot_number,
                    expiration_date=expiration_date,
                )
                delta = qty
            elif action == "subtract":
                remove_bin_stock(
                    fc_entry,
                    qty,
                    bin_code=bin_code,
                    lot_number=lot_number,
                    expiration_date=expiration_date,
                )
                delta = -qty
            else:
                prev_bin, _ = set_bin_stock(
                    fc_entry,
                    qty,
                    bin_code=bin_code,
                    lot_number=lot_number,
                    expiration_date=expiration_date,
                )
                delta = qty - prev_bin

            recompute_inventory(item)
            ledger_entry = record_ledger(
                ctx,
                item,
                fc_entry,
                change_type=f"adjustment_{action}",
                quantity_delta=delta,
                previous_onhand=prev_onhand,
                new_onhand=int(fc_entry["onhand_quantity"]),
                bin_code=bin_code,
                lot_number=lot_number,
                expiration_date=expiration_date,
                reason=reason,
                reference_type="manual_adjustment",
                actor=auth.actor,
            )

        await emit_event(ctx, "inventory_level_updated", public(item))
        return {**public(item), "ledger_entry": ledger_entry}

    @app.get("/2.0/inventory-level/{inventory_id}/ledger")
    async def inventory_ledger(request: Request, response: Response, inventory_id: int) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        get_inventory(ctx, inventory_id)
        rows = [
            r
            for r in ctx.store.collection("inventory_ledger").values()
            if int(r["inventory_id"]) == inventory_id
        ]
        if fc_raw := qget(request, "FulfillmentCenterId", "LocationId"):
            try:
                fc_id = int(fc_raw)
            except ValueError as exc:
                raise fail(400, "FulfillmentCenterId must be an integer.") from exc
            rows = [r for r in rows if int(r["fulfillment_center_id"]) == fc_id]
        if change_type := qget(request, "ChangeType", "change_type"):
            rows = [r for r in rows if r["change_type"] == change_type]
        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/2.0/inventory-transfer")
    async def list_transfers(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        rows = ctx.store.collection("inventory_transfers").values()
        if status := qget(request, "Status", "status"):
            rows = [r for r in rows if r["status"].lower() == status.lower()]
        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/2.0/inventory-transfer/{transfer_id}")
    async def read_transfer(request: Request, transfer_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        transfer = ctx.store.collection("inventory_transfers").get(str(transfer_id))
        if transfer is None:
            raise fail(404, f"Inventory transfer {transfer_id} not found.", code="TransferNotFound")
        return public(transfer)

    @app.post("/2.0/inventory-transfer", status_code=201)
    async def create_transfer(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_inventory_write()
        data = require_body_dict(body)

        raw_src = data.get("source_fulfillment_center_id", data.get("source_location_id"))
        raw_dst = data.get("destination_fulfillment_center_id", data.get("destination_location_id"))
        if raw_src is None or raw_dst is None:
            raise fail(
                422, "source_fulfillment_center_id and destination_fulfillment_center_id are required."
            )
        try:
            src_fc_id, dst_fc_id = int(raw_src), int(raw_dst)
        except (TypeError, ValueError) as exc:
            raise fail(422, "Fulfillment center IDs must be integers.") from exc
        if src_fc_id == dst_fc_id:
            raise fail(422, "Source and destination fulfillment centers must be different.")
        src_fc_meta = get_fc(ctx, src_fc_id)
        dst_fc_meta = get_fc(ctx, dst_fc_id)

        raw_items = data.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise fail(422, "items must be a non-empty list.")

        validated: list[tuple[Record, int, str | None, str, str | None, str | None]] = []
        for entry in raw_items:
            if not isinstance(entry, dict) or "inventory_id" not in entry:
                raise fail(422, "Each transfer item requires inventory_id and quantity.")
            item = get_inventory(ctx, int(entry["inventory_id"]))
            qty = int(entry.get("quantity", 0))
            if qty <= 0:
                raise fail(422, "Transfer item quantity must be positive.")
            src_bin = entry.get("source_bin_code") or entry.get("bin_code")
            dst_bin = str(entry.get("destination_bin_code") or src_bin or "A-01-01")
            lot_no = entry.get("lot_number")
            exp_date = entry.get("expiration_date")
            src_entry = ensure_fc_entry(ctx, item, src_fc_id)
            if int(src_entry["fulfillable_quantity"]) < qty:
                raise fail(
                    422,
                    f"Insufficient fulfillable stock for inventory {item['id']} at FC {src_fc_id}: "
                    f"requested {qty}, available {src_entry['fulfillable_quantity']}.",
                    code="InsufficientInventory",
                )
            validated.append((item, qty, src_bin, dst_bin, lot_no, exp_date))

        tid = next_int_id(ctx, "transfer", start=7001)
        now = isoformat_z(ctx.clock.now())
        transfer_lines: list[Record] = []
        affected_items: list[Record] = []

        with ctx.store.lock:
            for item, qty, src_bin, dst_bin, lot_no, exp_date in validated:
                src_entry = ensure_fc_entry(ctx, item, src_fc_id)
                dst_entry = ensure_fc_entry(ctx, item, dst_fc_id)
                prev_onhand = int(src_entry["onhand_quantity"])
                remove_bin_stock(
                    src_entry,
                    qty,
                    bin_code=src_bin,
                    lot_number=lot_no,
                    expiration_date=exp_date,
                )
                dst_entry["internal_transfer_quantity"] = int(dst_entry["internal_transfer_quantity"]) + qty
                recompute_inventory(item)
                record_ledger(
                    ctx,
                    item,
                    src_entry,
                    change_type="transfer_out",
                    quantity_delta=-qty,
                    previous_onhand=prev_onhand,
                    new_onhand=int(src_entry["onhand_quantity"]),
                    bin_code=src_bin,
                    lot_number=lot_no,
                    expiration_date=exp_date,
                    reason=f"Initiated internal transfer #{tid} to FC {dst_fc_id}",
                    reference_type="inventory_transfer",
                    reference_id=tid,
                    actor=auth.actor,
                )
                transfer_lines.append(
                    {
                        "inventory_id": int(item["id"]),
                        "sku": item["sku"],
                        "name": item["name"],
                        "quantity": qty,
                        "received_quantity": 0,
                        "source_bin_code": src_bin,
                        "destination_bin_code": dst_bin,
                        "lot_number": lot_no,
                        "expiration_date": exp_date,
                    }
                )
                affected_items.append(item)

            record: Record = {
                "id": tid,
                "status": "InTransit",
                "source_fulfillment_center_id": src_fc_id,
                "source_fulfillment_center_name": src_fc_meta["name"],
                "destination_fulfillment_center_id": dst_fc_id,
                "destination_fulfillment_center_name": dst_fc_meta["name"],
                "items": transfer_lines,
                "notes": str(data.get("notes") or ""),
                "created_date": now,
                "received_date": None,
            }
            ctx.store.collection("inventory_transfers").put(record)

        for item in affected_items:
            await emit_event(ctx, "inventory_level_updated", public(item))
        return public(record)

    @app.post("/2.0/inventory-transfer/{transfer_id}/receive")
    async def receive_transfer(request: Request, transfer_id: int, body: Any = Body(default={})) -> Record:
        auth = authenticate(request, ctx)
        auth.require_inventory_write()
        data = body if isinstance(body, dict) else {}
        items_override = data.get("items") if isinstance(data.get("items"), list) else None
        return await complete_transfer(ctx, transfer_id, items_override=items_override, actor=auth.actor)

    @app.get("/2.0/cycle-count")
    async def list_cycle_counts(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        rows = ctx.store.collection("cycle_counts").values()
        if status := qget(request, "Status", "status"):
            rows = [r for r in rows if r["status"].lower() == status.lower()]
        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/2.0/cycle-count/{count_id}")
    async def read_cycle_count(request: Request, count_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("inventory_read")
        record = ctx.store.collection("cycle_counts").get(str(count_id))
        if record is None:
            raise fail(404, f"Cycle count {count_id} not found.", code="CycleCountNotFound")
        return public(record)

    @app.post("/2.0/cycle-count", status_code=201)
    async def create_cycle_count(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_inventory_write()
        data = require_body_dict(body)

        raw_fc = data.get("fulfillment_center_id", data.get("location_id"))
        if raw_fc is None:
            raise fail(422, "fulfillment_center_id is required.")
        fc_id = int(raw_fc)
        fc = get_fc(ctx, fc_id)

        raw_items = data.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise fail(422, "items must be a non-empty list.")

        lines: list[Record] = []
        for entry in raw_items:
            if not isinstance(entry, dict) or "inventory_id" not in entry or "counted_quantity" not in entry:
                raise fail(422, "Each cycle count item requires inventory_id and counted_quantity.")
            item = get_inventory(ctx, int(entry["inventory_id"]))
            counted = int(entry["counted_quantity"])
            if counted < 0:
                raise fail(422, "counted_quantity must be >= 0.")
            bin_code = str(entry.get("bin_code") or "A-01-01")
            lot_no = entry.get("lot_number")
            exp_date = entry.get("expiration_date")

            fc_entry = ensure_fc_entry(ctx, item, fc_id)
            bin_row = _find_bin(fc_entry, bin_code, lot_no, exp_date)
            expected = int(bin_row["quantity"]) if bin_row is not None else 0
            lines.append(
                {
                    "inventory_id": int(item["id"]),
                    "sku": item["sku"],
                    "bin_code": bin_code,
                    "lot_number": lot_no,
                    "expiration_date": exp_date,
                    "expected_quantity": expected,
                    "counted_quantity": counted,
                    "variance": counted - expected,
                }
            )

        cid = next_int_id(ctx, "cycle_count", start=8001)
        record: Record = {
            "id": cid,
            "fulfillment_center_id": fc_id,
            "fulfillment_center_name": fc["name"],
            "status": "PendingReconciliation",
            "items": lines,
            "notes": str(data.get("notes") or ""),
            "created_date": isoformat_z(ctx.clock.now()),
            "reconciled_date": None,
            "adjustments": [],
        }
        ctx.store.collection("cycle_counts").put(record)
        return public(record)

    @app.post("/2.0/cycle-count/{count_id}/reconcile")
    async def reconcile_cycle_count(request: Request, count_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_inventory_write()
        record = ctx.store.collection("cycle_counts").get(str(count_id))
        if record is None:
            raise fail(404, f"Cycle count {count_id} not found.", code="CycleCountNotFound")
        if record["status"] == "Reconciled":
            raise fail(422, f"Cycle count {count_id} has already been reconciled.", code="AlreadyReconciled")

        fc_id = int(record["fulfillment_center_id"])
        adjustments: list[Record] = []
        affected_items: list[Record] = []

        with ctx.store.lock:
            for line in record["items"]:
                item = get_inventory(ctx, int(line["inventory_id"]))
                fc_entry = ensure_fc_entry(ctx, item, fc_id)
                prev_onhand = int(fc_entry["onhand_quantity"])
                prev_bin, _ = set_bin_stock(
                    fc_entry,
                    int(line["counted_quantity"]),
                    bin_code=line["bin_code"],
                    lot_number=line.get("lot_number"),
                    expiration_date=line.get("expiration_date"),
                )
                variance = int(line["counted_quantity"]) - prev_bin
                line["expected_quantity"] = prev_bin
                line["variance"] = variance
                recompute_inventory(item)

                if variance != 0:
                    ledger_entry = record_ledger(
                        ctx,
                        item,
                        fc_entry,
                        change_type="cycle_count_reconciliation",
                        quantity_delta=variance,
                        previous_onhand=prev_onhand,
                        new_onhand=int(fc_entry["onhand_quantity"]),
                        bin_code=line["bin_code"],
                        lot_number=line.get("lot_number"),
                        expiration_date=line.get("expiration_date"),
                        reason=f"Cycle count #{count_id} variance reconciliation",
                        reference_type="cycle_count",
                        reference_id=count_id,
                        actor=auth.actor,
                    )
                    adjustments.append(ledger_entry)
                    affected_items.append(item)

            record["status"] = "Reconciled"
            record["reconciled_date"] = isoformat_z(ctx.clock.now())
            record["adjustments"] = adjustments

        for item in affected_items:
            await emit_event(ctx, "inventory_level_updated", public(item))
        return public(record)
