"""Stock Adjustments, Stocktakes, and Stock Transfers for Cin7 Core / DEAR v2."""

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

ADJUSTMENT_STATUSES = frozenset({"DRAFT", "COMPLETED", "VOIDED"})
STOCKTAKE_STATUSES = frozenset({"DRAFT", "COMPLETED", "VOIDED"})
TRANSFER_STATUSES = frozenset({"DRAFT", "ORDERED", "IN TRANSIT", "COMPLETED", "VOIDED"})


def _parse_adjustment_lines(
    ctx: ProviderContext,
    body: Record,
    default_location: str | None,
) -> tuple[list[Record], list[Record]]:
    """Normalize ``ExistingStockLines``, ``NewStockLines``, and optional ``Lines``."""
    existing_out: list[Record] = []
    new_out: list[Record] = []

    raw_existing = body.get("ExistingStockLines") or []
    raw_new = body.get("NewStockLines") or []
    raw_generic = body.get("Lines") or []

    if (
        not isinstance(raw_existing, list)
        or not isinstance(raw_new, list)
        or not isinstance(raw_generic, list)
    ):
        raise fail(400, "Stock adjustment line collections must be lists.")

    for line in raw_existing:
        if not isinstance(line, dict):
            raise fail(400, "Each stock adjustment line must be an object.")
        prod = resolve_product(ctx, product_id=line.get("ProductID"), sku=line.get("SKU"))
        loc = resolve_location(ctx, line.get("Location") or line.get("LocationID") or default_location)
        bin_name = line.get("Bin")
        batch = line.get("BatchSN") if "BatchSN" in line else line.get("Batch")
        expiry = line.get("ExpiryDate")
        unit_cost = float(line.get("UnitCost", prod.get("AverageCost", 0.0)))

        row = find_or_create_availability(ctx, prod, loc, bin_name=bin_name, batch=batch, expiry_date=expiry)
        before = float(row["OnHand"])
        if line.get("Adjustment") is not None:
            delta = float(line["Adjustment"])
            new_qty = round(before + delta, 4)
        elif line.get("NewQuantity") is not None:
            new_qty = float(line["NewQuantity"])
            delta = round(new_qty - before, 4)
        elif line.get("Quantity") is not None:
            new_qty = float(line["Quantity"])
            delta = round(new_qty - before, 4)
        else:
            raise fail(400, "ExistingStockLines item requires Adjustment, NewQuantity, or Quantity.")

        existing_out.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "ProductName": prod["Name"],
                "Location": loc["Name"],
                "LocationID": loc["ID"],
                "Bin": row.get("Bin", bin_name or ""),
                "BatchSN": row.get("Batch", batch),
                "ExpiryDate": row.get("ExpiryDate", expiry),
                "QuantityOnHand": before,
                "Adjustment": delta,
                "NewQuantity": new_qty,
                "Quantity": new_qty,
                "UnitCost": unit_cost,
                "Comment": str(line.get("Comment") or ""),
            }
        )

    for line in raw_new:
        if not isinstance(line, dict):
            raise fail(400, "Each NewStockLines item must be an object.")
        prod = resolve_product(ctx, product_id=line.get("ProductID"), sku=line.get("SKU"))
        loc = resolve_location(ctx, line.get("Location") or line.get("LocationID") or default_location)
        bin_name = line.get("Bin")
        batch = line.get("BatchSN") if "BatchSN" in line else line.get("Batch")
        expiry = line.get("ExpiryDate")
        qty_raw = line.get("Quantity") if line.get("Quantity") is not None else line.get("Adjustment")
        if qty_raw is None:
            raise fail(400, "NewStockLines item requires Quantity.")
        qty = float(qty_raw)
        if qty <= 0:
            raise fail(400, "NewStockLines Quantity must be > 0.")
        unit_cost = float(line.get("UnitCost", prod.get("AverageCost", 0.0)))
        new_out.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "ProductName": prod["Name"],
                "Location": loc["Name"],
                "LocationID": loc["ID"],
                "Bin": str(bin_name or ""),
                "BatchSN": batch,
                "ExpiryDate": expiry,
                "Quantity": qty,
                "UnitCost": unit_cost,
                "Comment": str(line.get("Comment") or ""),
            }
        )

    # Generic Lines convenience: signed Adjustment or Quantity delta.
    for line in raw_generic:
        if not isinstance(line, dict):
            raise fail(400, "Each Lines item must be an object.")
        prod = resolve_product(ctx, product_id=line.get("ProductID"), sku=line.get("SKU"))
        loc = resolve_location(ctx, line.get("Location") or line.get("LocationID") or default_location)
        bin_name = line.get("Bin")
        batch = line.get("BatchSN") if "BatchSN" in line else line.get("Batch")
        expiry = line.get("ExpiryDate")
        unit_cost = float(line.get("UnitCost", prod.get("AverageCost", 0.0)))
        delta_raw = line.get("Adjustment") if line.get("Adjustment") is not None else line.get("Quantity")
        if delta_raw is None:
            raise fail(400, "Stock adjustment line requires Adjustment or Quantity.")
        delta = float(delta_raw)
        row = find_or_create_availability(ctx, prod, loc, bin_name=bin_name, batch=batch, expiry_date=expiry)
        before = float(row["OnHand"])
        new_qty = round(before + delta, 4)
        existing_out.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "ProductName": prod["Name"],
                "Location": loc["Name"],
                "LocationID": loc["ID"],
                "Bin": row.get("Bin", bin_name or ""),
                "BatchSN": row.get("Batch", batch),
                "ExpiryDate": row.get("ExpiryDate", expiry),
                "QuantityOnHand": before,
                "Adjustment": delta,
                "NewQuantity": new_qty,
                "Quantity": new_qty,
                "UnitCost": unit_cost,
                "Comment": str(line.get("Comment") or ""),
            }
        )

    return existing_out, new_out


async def _apply_stock_adjustment(ctx: ProviderContext, record: Record) -> None:
    """Apply adjustment deltas atomically, write audit transactions, and fire webhooks."""
    existing_lines = record.get("ExistingStockLines") or []
    new_lines = record.get("NewStockLines") or []
    if not existing_lines and not new_lines:
        raise fail(400, "Stock adjustment must include at least one line to complete.")

    # Pre-validate that no line drives OnHand below 0.
    planned: list[tuple[Record, float, float, Record]] = []
    for line in existing_lines:
        prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
        loc = resolve_location(ctx, line["Location"])
        row = find_or_create_availability(
            ctx,
            prod,
            loc,
            bin_name=line.get("Bin") or None,
            batch=line.get("BatchSN"),
            expiry_date=line.get("ExpiryDate"),
        )
        before = float(row["OnHand"])
        delta = float(line["Adjustment"])
        after = round(before + delta, 4)
        if after < 0:
            raise fail(
                400,
                f"Adjustment for SKU '{prod['SKU']}' at '{loc['Name']}' would result in negative OnHand ({after}).",
            )
        planned.append((row, delta, float(line.get("UnitCost", prod["AverageCost"])), line))

    for line in new_lines:
        prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
        loc = resolve_location(ctx, line["Location"])
        row = find_or_create_availability(
            ctx,
            prod,
            loc,
            bin_name=line.get("Bin") or None,
            batch=line.get("BatchSN"),
            expiry_date=line.get("ExpiryDate"),
        )
        delta = float(line["Quantity"])
        planned.append((row, delta, float(line.get("UnitCost", prod["AverageCost"])), line))

    changed_rows: list[Record] = []
    txns: list[Record] = []
    with ctx.store.lock:
        for row, delta, unit_cost, line in planned:
            before = float(row["OnHand"])
            row["OnHand"] = round(before + delta, 4)
            recompute_available(row)
            if "QuantityOnHand" in line:
                line["QuantityOnHand"] = before
                line["NewQuantity"] = row["OnHand"]
                line["Quantity"] = row["OnHand"]
            txn = record_stock_transaction(
                ctx,
                kind="StockAdjustment",
                task_id=record["TaskID"],
                reference=record.get("StocktakeNumber") or record.get("Reference") or "",
                row=row,
                quantity_delta=delta,
                unit_cost=unit_cost,
                before_on_hand=before,
                after_on_hand=row["OnHand"],
            )
            txns.append(txn)
            changed_rows.append(row)

    record["Transactions"] = txns
    record["Status"] = "COMPLETED"
    for row in changed_rows:
        await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))


def _resolve_transfer(ctx: ProviderContext, ref: str | None) -> Record:
    if not ref:
        raise fail(400, "TaskID or transfer Number is required.")
    target = str(ref).strip()
    found = ctx.store["stock_transfers"].get(target)
    if found is not None:
        return found
    lower = target.lower()
    for rec in ctx.store["stock_transfers"]:
        if rec["TaskID"].lower() == lower or rec["Number"].lower() == lower:
            return rec
    raise fail(404, f"Stock transfer '{target}' not found.")


def _parse_transfer_lines(
    ctx: ProviderContext,
    raw_lines: Any,
    src_loc: Record,
    dst_loc: Record,
) -> list[Record]:
    if not isinstance(raw_lines, list) or not raw_lines:
        raise fail(400, "Stock transfer requires at least one line.")
    lines: list[Record] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            raise fail(400, "Each transfer line must be an object.")
        prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
        qty_raw = item.get("TransferQuantity")
        if qty_raw is None:
            qty_raw = item.get("Quantity")
        if qty_raw is None:
            raise fail(400, f"TransferQuantity is required for SKU '{prod['SKU']}'.")
        qty = float(qty_raw)
        if qty <= 0:
            raise fail(400, f"TransferQuantity must be > 0 for SKU '{prod['SKU']}'.")
        src_bin = item.get("SourceBin") or item.get("FromBin") or item.get("Bin")
        dst_bin = item.get("DestinationBin") or item.get("ToBin")
        batch = item.get("BatchSN") if "BatchSN" in item else item.get("Batch")
        expiry = item.get("ExpiryDate")

        # Default source bin from existing stock if omitted.
        if not src_bin:
            src_rows = find_availability_rows(
                ctx, product_id=prod["ID"], location=src_loc["Name"], batch=batch
            )
            if src_rows:
                src_bin = src_rows[0].get("Bin", "")
                if batch is None:
                    batch = src_rows[0].get("Batch")
                if expiry is None:
                    expiry = src_rows[0].get("ExpiryDate")

        if not dst_bin:
            dst_rows = find_availability_rows(ctx, product_id=prod["ID"], location=dst_loc["Name"])
            dst_bin = dst_rows[0].get("Bin", "") if dst_rows else (src_bin or "")

        lines.append(
            {
                "ProductID": prod["ID"],
                "SKU": prod["SKU"],
                "ProductName": prod["Name"],
                "TransferQuantity": qty,
                "SourceBin": str(src_bin or ""),
                "DestinationBin": str(dst_bin or ""),
                "BatchSN": batch,
                "ExpiryDate": expiry,
                "Location": src_loc["Name"],
                "Comments": str(item.get("Comments") or ""),
            }
        )
    return lines


def _source_row_for_transfer_line(ctx: ProviderContext, src_loc: Record, line: Record) -> Record:
    prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
    rows = find_availability_rows(
        ctx,
        product_id=prod["ID"],
        location=src_loc["Name"],
        bin_name=line.get("SourceBin") or None,
        batch=line.get("BatchSN"),
    )
    if not rows:
        rows = find_availability_rows(ctx, product_id=prod["ID"], location=src_loc["Name"])
    if not rows:
        raise fail(400, f"No stock available for SKU '{prod['SKU']}' at '{src_loc['Name']}'.")
    return rows[0]


async def transition_transfer(ctx: ProviderContext, transfer: Record, target_status: str) -> Record:
    """Execute a stock transfer state transition and maintain exact inventory accounting."""
    new_status = target_status.strip().upper()
    if new_status not in TRANSFER_STATUSES:
        raise fail(400, f"Invalid transfer status '{target_status}'.")

    old_status = transfer["Status"]
    if old_status == new_status:
        return transfer
    if old_status in ("COMPLETED", "VOIDED"):
        raise fail(400, f"Cannot modify stock transfer in status '{old_status}'.")

    src_loc = resolve_location(ctx, transfer["From"])
    dst_loc = resolve_location(ctx, transfer["To"])
    lines = transfer.get("Lines") or []
    changed_rows: list[Record] = []

    if new_status == "ORDERED":
        if old_status != "DRAFT":
            raise fail(400, f"Cannot transition stock transfer from '{old_status}' to 'ORDERED'.")
        transfer["Status"] = "ORDERED"
        return transfer

    if new_status == "VOIDED":
        with ctx.store.lock:
            if old_status == "IN TRANSIT":
                for line in lines:
                    qty = float(line["TransferQuantity"])
                    prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
                    src_row = _source_row_for_transfer_line(ctx, src_loc, line)
                    src_row["Allocated"] = round(max(0.0, float(src_row["Allocated"]) - qty), 4)
                    recompute_available(src_row)
                    dst_row = find_or_create_availability(
                        ctx,
                        prod,
                        dst_loc,
                        bin_name=line.get("DestinationBin") or None,
                        batch=line.get("BatchSN"),
                        expiry_date=line.get("ExpiryDate"),
                    )
                    dst_row["InTransit"] = round(max(0.0, float(dst_row["InTransit"]) - qty), 4)
                    recompute_available(dst_row)
                    changed_rows.append(src_row)
            transfer["Status"] = "VOIDED"
        for row in changed_rows:
            await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))
        return transfer

    if new_status == "IN TRANSIT":
        if old_status not in ("DRAFT", "ORDERED"):
            raise fail(400, f"Cannot transition stock transfer from '{old_status}' to 'IN TRANSIT'.")
        # Pre-validate available stock at source.
        pairs: list[tuple[Record, Record, float]] = []
        for line in lines:
            qty = float(line["TransferQuantity"])
            prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
            src_row = _source_row_for_transfer_line(ctx, src_loc, line)
            if float(src_row["Available"]) < qty:
                raise fail(
                    400,
                    f"Insufficient available stock for SKU '{prod['SKU']}' at '{src_loc['Name']}' "
                    f"(available={src_row['Available']}, requested={qty}).",
                )
            dst_bin = line.get("DestinationBin") or None
            if dst_bin:
                ensure_bin_on_location(dst_loc, dst_bin)
            dst_row = find_or_create_availability(
                ctx,
                prod,
                dst_loc,
                bin_name=dst_bin,
                batch=line.get("BatchSN"),
                expiry_date=line.get("ExpiryDate"),
            )
            pairs.append((src_row, dst_row, qty))

        with ctx.store.lock:
            for src_row, dst_row, qty in pairs:
                # Decrement source Available (via Allocated), increment destination InTransit.
                src_row["Allocated"] = round(float(src_row["Allocated"]) + qty, 4)
                recompute_available(src_row)
                dst_row["InTransit"] = round(float(dst_row["InTransit"]) + qty, 4)
                recompute_available(dst_row)
                changed_rows.extend([src_row, dst_row])
            transfer["Status"] = "IN TRANSIT"
            if not transfer.get("DepartureDate"):
                transfer["DepartureDate"] = isoformat_z(ctx.clock.now())

        for row in changed_rows:
            await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))
        return transfer

    if new_status == "COMPLETED":
        # Support completing from IN TRANSIT as well as directly from DRAFT/ORDERED.
        was_in_transit = old_status == "IN TRANSIT"
        triples: list[tuple[Record, Record, Record, float]] = []
        for line in lines:
            qty = float(line["TransferQuantity"])
            prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
            src_row = _source_row_for_transfer_line(ctx, src_loc, line)
            if was_in_transit:
                if float(src_row["OnHand"]) < qty:
                    raise fail(
                        400,
                        f"Insufficient OnHand stock for SKU '{prod['SKU']}' at '{src_loc['Name']}'.",
                    )
            else:
                if float(src_row["Available"]) < qty:
                    raise fail(
                        400,
                        f"Insufficient available stock for SKU '{prod['SKU']}' at '{src_loc['Name']}'.",
                    )
            dst_bin = line.get("DestinationBin") or None
            if dst_bin:
                ensure_bin_on_location(dst_loc, dst_bin)
            dst_row = find_or_create_availability(
                ctx,
                prod,
                dst_loc,
                bin_name=dst_bin,
                batch=line.get("BatchSN"),
                expiry_date=line.get("ExpiryDate"),
            )
            triples.append((prod, src_row, dst_row, qty))

        with ctx.store.lock:
            for prod, src_row, dst_row, qty in triples:
                src_before = float(src_row["OnHand"])
                dst_before = float(dst_row["OnHand"])

                src_row["OnHand"] = round(src_before - qty, 4)
                if was_in_transit:
                    src_row["Allocated"] = round(max(0.0, float(src_row["Allocated"]) - qty), 4)
                    dst_row["InTransit"] = round(max(0.0, float(dst_row["InTransit"]) - qty), 4)
                recompute_available(src_row)

                dst_row["OnHand"] = round(dst_before + qty, 4)
                recompute_available(dst_row)

                unit_cost = float(prod.get("AverageCost", 0.0))
                record_stock_transaction(
                    ctx,
                    kind="StockTransferOut",
                    task_id=transfer["TaskID"],
                    reference=transfer["Number"],
                    row=src_row,
                    quantity_delta=-qty,
                    unit_cost=unit_cost,
                    before_on_hand=src_before,
                    after_on_hand=src_row["OnHand"],
                )
                record_stock_transaction(
                    ctx,
                    kind="StockTransferIn",
                    task_id=transfer["TaskID"],
                    reference=transfer["Number"],
                    row=dst_row,
                    quantity_delta=qty,
                    unit_cost=unit_cost,
                    before_on_hand=dst_before,
                    after_on_hand=dst_row["OnHand"],
                )
                changed_rows.extend([src_row, dst_row])

            now_iso = isoformat_z(ctx.clock.now())
            if not transfer.get("DepartureDate"):
                transfer["DepartureDate"] = now_iso
            transfer["CompletionDate"] = now_iso
            transfer["Status"] = "COMPLETED"

        await emit_webhook(
            ctx,
            "StockTransfer/Completed",
            {
                "TaskID": transfer["TaskID"],
                "Number": transfer["Number"],
                "From": transfer["From"],
                "FromLocation": transfer["FromLocation"],
                "To": transfer["To"],
                "ToLocation": transfer["ToLocation"],
                "CompletionDate": transfer["CompletionDate"],
                "Lines": transfer["Lines"],
            },
        )
        for row in changed_rows:
            await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))
        return transfer

    raise fail(400, f"Unsupported transfer status '{new_status}'.")


async def complete_transfer(ctx: ProviderContext, transfer_ref: str) -> Record:
    """Control-plane helper to complete a stock transfer."""
    transfer = _resolve_transfer(ctx, transfer_ref)
    return await transition_transfer(ctx, transfer, "COMPLETED")


def build_inventory_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Stock Adjustment, Stocktake, and Stock Transfer routes."""

    # --- Stock Adjustments --------------------------------------------------------
    @app.get("/ExternalApi/v2/stockadjustment")
    @app.get("/ExternalApi/v2/stockAdjustmentList")
    async def get_stock_adjustments(request: Request) -> Record:
        authenticate(request, ctx)
        task_id = qparam(request, "TaskID", "ID")
        if task_id:
            rec = ctx.store["stock_adjustments"].get(task_id)
            if rec is None:
                raise fail(404, f"Stock adjustment '{task_id}' not found.")
            return rec

        page, limit = parse_pagination(request)
        status = qparam(request, "Status")
        location = qparam(request, "Location")
        rows = ctx.store["stock_adjustments"].values()
        if status:
            rows = [r for r in rows if r["Status"].lower() == status.lower()]
        if location:
            loc_l = location.lower()
            rows = [
                r
                for r in rows
                if any(
                    ln.get("Location", "").lower() == loc_l
                    for ln in (*(r.get("ExistingStockLines") or []), *(r.get("NewStockLines") or []))
                )
            ]
        return paginate(rows, page, limit, "StockAdjustmentList")

    @app.post("/ExternalApi/v2/stockadjustment")
    async def create_stock_adjustment(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "creating a stock adjustment")
        body = await read_json_object(request)

        status = str(body.get("Status") or "DRAFT").strip().upper()
        if status not in ADJUSTMENT_STATUSES:
            raise fail(400, f"Invalid stock adjustment Status '{status}'.")

        existing_lines, new_lines = _parse_adjustment_lines(ctx, body, body.get("Location"))
        task_id = str(body.get("TaskID") or ctx.ids.guid())
        seq = next_seq(ctx, "stock_adjustment")
        record: Record = {
            "TaskID": task_id,
            "EffectiveDate": str(body.get("EffectiveDate") or isoformat_z(ctx.clock.now())),
            "StocktakeNumber": str(body.get("StocktakeNumber") or f"SA-{seq:05d}"),
            "Status": "DRAFT",
            "Account": str(body.get("Account") or "Inventory Adjustment"),
            "Reference": str(body.get("Reference") or ""),
            "ExistingStockLines": existing_lines,
            "NewStockLines": new_lines,
            "Transactions": [],
        }

        if status == "COMPLETED":
            await _apply_stock_adjustment(ctx, record)
        else:
            record["Status"] = status

        return ctx.store["stock_adjustments"].put_as(task_id, record)

    @app.put("/ExternalApi/v2/stockadjustment")
    async def update_stock_adjustment(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "updating a stock adjustment")
        body = await read_json_object(request)

        task_id = str(body.get("TaskID") or body.get("ID") or "").strip()
        if not task_id:
            raise fail(400, "TaskID is required.")
        record = ctx.store["stock_adjustments"].get(task_id)
        if record is None:
            raise fail(404, f"Stock adjustment '{task_id}' not found.")
        if record["Status"] in ("COMPLETED", "VOIDED"):
            raise fail(400, f"Cannot update stock adjustment in status '{record['Status']}'.")

        if any(k in body for k in ("ExistingStockLines", "NewStockLines", "Lines")):
            existing_lines, new_lines = _parse_adjustment_lines(ctx, body, body.get("Location"))
            record["ExistingStockLines"] = existing_lines
            record["NewStockLines"] = new_lines

        for field in ("EffectiveDate", "Account", "Reference"):
            if field in body and body[field] is not None:
                record[field] = str(body[field])

        target_status = str(body.get("Status") or record["Status"]).strip().upper()
        if target_status not in ADJUSTMENT_STATUSES:
            raise fail(400, f"Invalid stock adjustment Status '{target_status}'.")
        if target_status == "COMPLETED":
            await _apply_stock_adjustment(ctx, record)
        else:
            record["Status"] = target_status
        return record

    # --- Stocktakes ---------------------------------------------------------------
    @app.get("/ExternalApi/v2/stocktake")
    @app.get("/ExternalApi/v2/stockTakeList")
    async def get_stocktakes(request: Request) -> Record:
        authenticate(request, ctx)
        task_id = qparam(request, "TaskID", "ID")
        if task_id:
            rec = ctx.store["stocktakes"].get(task_id)
            if rec is None:
                raise fail(404, f"Stocktake '{task_id}' not found.")
            return rec
        page, limit = parse_pagination(request)
        status = qparam(request, "Status")
        rows = ctx.store["stocktakes"].values()
        if status:
            rows = [r for r in rows if r["Status"].lower() == status.lower()]
        return paginate(rows, page, limit, "StockTakeList")

    @app.post("/ExternalApi/v2/stocktake")
    async def create_stocktake(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "posting a stocktake")
        body = await read_json_object(request)
        status = str(body.get("Status") or "DRAFT").strip().upper()
        if status not in STOCKTAKE_STATUSES:
            raise fail(400, f"Invalid stocktake Status '{status}'.")
        loc = resolve_location(ctx, body.get("Location") or body.get("LocationID"))
        raw_lines = body.get("NonZeroStockOnHandProducts") or body.get("Lines") or []
        if not isinstance(raw_lines, list):
            raise fail(400, "Stocktake lines must be a list.")

        parsed_lines: list[Record] = []
        for item in raw_lines:
            if not isinstance(item, dict):
                raise fail(400, "Each stocktake line must be an object.")
            prod = resolve_product(ctx, product_id=item.get("ProductID"), sku=item.get("SKU"))
            row = find_or_create_availability(
                ctx,
                prod,
                loc,
                bin_name=item.get("Bin"),
                batch=item.get("BatchSN") if "BatchSN" in item else item.get("Batch"),
                expiry_date=item.get("ExpiryDate"),
            )
            counted = float(item.get("QuantityOnHand", item.get("CountedQuantity", row["OnHand"])))
            if counted < 0:
                raise fail(400, "Counted stocktake quantity cannot be negative.")
            parsed_lines.append(
                {
                    "ProductID": prod["ID"],
                    "SKU": prod["SKU"],
                    "ProductName": prod["Name"],
                    "Location": loc["Name"],
                    "LocationID": loc["ID"],
                    "Bin": row.get("Bin", ""),
                    "BatchSN": row.get("Batch"),
                    "ExpectedQuantity": float(row["OnHand"]),
                    "QuantityOnHand": counted,
                    "Variance": round(counted - float(row["OnHand"]), 4),
                    "UnitCost": float(prod.get("AverageCost", 0.0)),
                }
            )

        task_id = str(body.get("TaskID") or ctx.ids.guid())
        seq = next_seq(ctx, "stocktake")
        record: Record = {
            "TaskID": task_id,
            "StocktakeNumber": str(body.get("StocktakeNumber") or f"STTAKE-{seq:05d}"),
            "Location": loc["Name"],
            "LocationID": loc["ID"],
            "EffectiveDate": str(body.get("EffectiveDate") or isoformat_z(ctx.clock.now())),
            "Status": "DRAFT",
            "Account": str(body.get("Account") or "Inventory Shrinkage"),
            "NonZeroStockOnHandProducts": parsed_lines,
            "Transactions": [],
        }
        if status == "COMPLETED":
            await _complete_stocktake(ctx, record)
        else:
            record["Status"] = status
        return ctx.store["stocktakes"].put_as(task_id, record)

    @app.put("/ExternalApi/v2/stocktake")
    async def update_stocktake(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "completing a stocktake")
        body = await read_json_object(request)
        task_id = str(body.get("TaskID") or body.get("ID") or "").strip()
        record = ctx.store["stocktakes"].get(task_id)
        if record is None:
            raise fail(404, f"Stocktake '{task_id}' not found.")
        if record["Status"] in ("COMPLETED", "VOIDED"):
            raise fail(400, f"Cannot update stocktake in status '{record['Status']}'.")
        target_status = str(body.get("Status") or record["Status"]).strip().upper()
        if target_status not in STOCKTAKE_STATUSES:
            raise fail(400, f"Invalid stocktake Status '{target_status}'.")
        if target_status == "COMPLETED":
            await _complete_stocktake(ctx, record)
        else:
            record["Status"] = target_status
        return record

    # --- Stock Transfers ----------------------------------------------------------
    @app.get("/ExternalApi/v2/stocktransfer")
    @app.get("/ExternalApi/v2/stockTransferList")
    async def get_stock_transfers(request: Request) -> Record:
        authenticate(request, ctx)
        task_id = qparam(request, "TaskID", "ID")
        if task_id:
            return _resolve_transfer(ctx, task_id)

        page, limit = parse_pagination(request)
        status = qparam(request, "Status")
        from_loc = qparam(request, "FromLocation", "From")
        to_loc = qparam(request, "ToLocation", "To")
        number = qparam(request, "Number")

        rows = ctx.store["stock_transfers"].values()
        if status:
            rows = [r for r in rows if r["Status"].lower() == status.lower()]
        if from_loc:
            fl = from_loc.lower()
            rows = [r for r in rows if r["FromLocation"].lower() == fl or r["From"].lower() == fl]
        if to_loc:
            tl = to_loc.lower()
            rows = [r for r in rows if r["ToLocation"].lower() == tl or r["To"].lower() == tl]
        if number:
            rows = [r for r in rows if r["Number"].lower() == number.lower()]
        return paginate(rows, page, limit, "StockTransferList")

    @app.post("/ExternalApi/v2/stocktransfer")
    async def create_stock_transfer(request: Request) -> Record:
        auth = authenticate(request, ctx)
        body = await read_json_object(request)

        requested_status = str(body.get("Status") or "DRAFT").strip().upper()
        if requested_status not in TRANSFER_STATUSES:
            raise fail(400, f"Invalid transfer status '{requested_status}'.")
        if requested_status != "DRAFT":
            require_admin(auth, f"creating a stock transfer with status '{requested_status}'")

        src_loc = resolve_location(ctx, body.get("From") or body.get("FromLocation"))
        dst_loc = resolve_location(ctx, body.get("To") or body.get("ToLocation"))
        if src_loc["ID"] == dst_loc["ID"]:
            raise fail(400, "Source and destination locations must be different.")

        lines = _parse_transfer_lines(ctx, body.get("Lines"), src_loc, dst_loc)
        task_id = str(body.get("TaskID") or ctx.ids.guid())
        seq = next_seq(ctx, "stock_transfer")
        transfer: Record = {
            "TaskID": task_id,
            "Number": str(body.get("Number") or f"ST-{seq:05d}"),
            "From": src_loc["ID"],
            "FromLocation": src_loc["Name"],
            "To": dst_loc["ID"],
            "ToLocation": dst_loc["Name"],
            "Status": "DRAFT",
            "DepartureDate": body.get("DepartureDate"),
            "CompletionDate": None,
            "RequiredByDate": body.get("RequiredByDate"),
            "CostDistributionType": str(body.get("CostDistributionType") or "Cost"),
            "InTransitAccount": str(body.get("InTransitAccount") or "Inventory In Transit"),
            "Reference": str(body.get("Reference") or ""),
            "SkipOrder": bool(body.get("SkipOrder", False)),
            "Lines": lines,
        }
        ctx.store["stock_transfers"].put_as(task_id, transfer)

        if requested_status != "DRAFT":
            try:
                await transition_transfer(ctx, transfer, requested_status)
            except Exception:
                ctx.store["stock_transfers"].delete(task_id)
                raise
        return transfer

    @app.put("/ExternalApi/v2/stocktransfer")
    async def update_stock_transfer(request: Request) -> Record:
        auth = authenticate(request, ctx)
        body = await read_json_object(request)
        task_id = str(body.get("TaskID") or body.get("ID") or "").strip()
        transfer = _resolve_transfer(ctx, task_id)

        target_status = str(body.get("Status") or transfer["Status"]).strip().upper()
        if target_status != "DRAFT" or transfer["Status"] != "DRAFT":
            require_admin(auth, f"transitioning stock transfer to '{target_status}'")

        if transfer["Status"] in ("COMPLETED", "VOIDED"):
            raise fail(400, f"Cannot modify stock transfer in status '{transfer['Status']}'.")

        if transfer["Status"] == "DRAFT":
            if body.get("From") or body.get("FromLocation"):
                src = resolve_location(ctx, body.get("From") or body.get("FromLocation"))
                transfer["From"] = src["ID"]
                transfer["FromLocation"] = src["Name"]
            if body.get("To") or body.get("ToLocation"):
                dst = resolve_location(ctx, body.get("To") or body.get("ToLocation"))
                transfer["To"] = dst["ID"]
                transfer["ToLocation"] = dst["Name"]
            if transfer["From"] == transfer["To"]:
                raise fail(400, "Source and destination locations must be different.")
            if "Lines" in body and body["Lines"] is not None:
                src = resolve_location(ctx, transfer["From"])
                dst = resolve_location(ctx, transfer["To"])
                transfer["Lines"] = _parse_transfer_lines(ctx, body["Lines"], src, dst)

        for field in ("Reference", "DepartureDate", "RequiredByDate", "InTransitAccount"):
            if field in body and body[field] is not None:
                transfer[field] = body[field]

        return await transition_transfer(ctx, transfer, target_status)


async def _complete_stocktake(ctx: ProviderContext, record: Record) -> None:
    loc = resolve_location(ctx, record["Location"])
    changed_rows: list[Record] = []
    txns: list[Record] = []
    with ctx.store.lock:
        for line in record.get("NonZeroStockOnHandProducts") or []:
            prod = resolve_product(ctx, product_id=line["ProductID"], sku=line["SKU"])
            row = find_or_create_availability(
                ctx,
                prod,
                loc,
                bin_name=line.get("Bin") or None,
                batch=line.get("BatchSN"),
            )
            before = float(row["OnHand"])
            counted = float(line["QuantityOnHand"])
            delta = round(counted - before, 4)
            row["OnHand"] = counted
            recompute_available(row)
            line["ExpectedQuantity"] = before
            line["Variance"] = delta
            if delta != 0:
                txns.append(
                    record_stock_transaction(
                        ctx,
                        kind="Stocktake",
                        task_id=record["TaskID"],
                        reference=record["StocktakeNumber"],
                        row=row,
                        quantity_delta=delta,
                        unit_cost=float(line.get("UnitCost", prod["AverageCost"])),
                        before_on_hand=before,
                        after_on_hand=counted,
                    )
                )
                changed_rows.append(row)
        record["Transactions"] = txns
        record["Status"] = "COMPLETED"
    for row in changed_rows:
        await emit_webhook(ctx, "Stock/AvailableStockLevelChanged", stock_change_payload(row))
