"""Shopify Admin REST Inventory Levels endpoints and shared inventory mutation helpers."""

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
    paginate_cursor,
    parse_csv_ints,
    public,
    require_body_dict,
)
from .webhooks import emit_event


def level_key(inventory_item_id: int, location_id: int) -> str:
    return f"{inventory_item_id}:{location_id}"


def sync_variant_quantity(ctx: ProviderContext, inventory_item_id: int) -> None:
    """Keep each product variant's aggregate ``inventory_quantity`` in sync with location levels."""
    levels = [
        lvl
        for lvl in ctx.store.collection("inventory_levels").values()
        if int(lvl["inventory_item_id"]) == inventory_item_id
    ]
    total = sum(int(lvl.get("available") or 0) for lvl in levels)
    for prod in ctx.store.collection("products").values():
        changed = False
        for variant in prod.get("variants", []):
            if int(variant.get("inventory_item_id") or 0) == inventory_item_id:
                variant["old_inventory_quantity"] = int(variant.get("inventory_quantity") or 0)
                variant["inventory_quantity"] = total
                changed = True
        if changed:
            prod["updated_at"] = isoformat_z(ctx.clock.now())


def get_level(ctx: ProviderContext, inventory_item_id: int, location_id: int) -> Record | None:
    return ctx.store.collection("inventory_levels").get(level_key(inventory_item_id, location_id))


async def adjust_inventory(
    ctx: ProviderContext,
    inventory_item_id: int,
    location_id: int,
    delta: int,
    *,
    emit: bool = True,
) -> Record:
    """Adjust ``available`` at ``(inventory_item_id, location_id)`` by ``delta``."""
    if ctx.store.collection("locations").get(str(location_id)) is None:
        raise fail(404, f"Location {location_id} not found.")
    if ctx.store.collection("inventory_items").get(str(inventory_item_id)) is None:
        raise fail(404, f"Inventory item {inventory_item_id} not found.")

    coll = ctx.store.collection("inventory_levels")
    key = level_key(inventory_item_id, location_id)
    now = isoformat_z(ctx.clock.now())
    record = coll.get(key)
    if record is None:
        record = {
            "inventory_item_id": inventory_item_id,
            "location_id": location_id,
            "available": delta,
            "updated_at": now,
            "admin_graphql_api_id": f"gid://shopify/InventoryLevel/{inventory_item_id}?inventory_item_id={inventory_item_id}",
        }
        coll.put_as(key, record)
    else:
        record["available"] = int(record.get("available") or 0) + delta
        record["updated_at"] = now
        coll.put_as(key, record)

    sync_variant_quantity(ctx, inventory_item_id)
    if emit:
        await emit_event(ctx, "inventory_levels/update", public(record))
    return record


async def set_inventory(
    ctx: ProviderContext,
    inventory_item_id: int,
    location_id: int,
    available: int,
    *,
    emit: bool = True,
) -> Record:
    """Set ``available`` at ``(inventory_item_id, location_id)`` to an exact integer."""
    if ctx.store.collection("locations").get(str(location_id)) is None:
        raise fail(404, f"Location {location_id} not found.")
    if ctx.store.collection("inventory_items").get(str(inventory_item_id)) is None:
        raise fail(404, f"Inventory item {inventory_item_id} not found.")

    coll = ctx.store.collection("inventory_levels")
    key = level_key(inventory_item_id, location_id)
    now = isoformat_z(ctx.clock.now())
    record = coll.get(key)
    if record is None:
        record = {
            "inventory_item_id": inventory_item_id,
            "location_id": location_id,
            "available": available,
            "updated_at": now,
            "admin_graphql_api_id": f"gid://shopify/InventoryLevel/{inventory_item_id}?inventory_item_id={inventory_item_id}",
        }
    else:
        record["available"] = available
        record["updated_at"] = now
    coll.put_as(key, record)

    sync_variant_quantity(ctx, inventory_item_id)
    if emit:
        await emit_event(ctx, "inventory_levels/update", public(record))
    return record


def _require_int_field(data: Record, field: str) -> int:
    val = data.get(field)
    if val is None or isinstance(val, bool):
        raise fail(422, errors={field: ["is required"]})
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise fail(422, errors={field: ["must be an integer"]}) from exc


def build_inventory_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Shopify Admin REST inventory level endpoints."""

    @app.get(f"{API_PREFIX}/inventory_levels.json")
    async def list_inventory_levels(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_inventory")
        qp = request.query_params
        item_ids = parse_csv_ints(qp.get("inventory_item_ids"), "inventory_item_ids")
        loc_ids = parse_csv_ints(qp.get("location_ids"), "location_ids")

        rows = ctx.store.collection("inventory_levels").values()
        if item_ids is not None:
            rows = [r for r in rows if int(r["inventory_item_id"]) in item_ids]
        if loc_ids is not None:
            rows = [r for r in rows if int(r["location_id"]) in loc_ids]
        rows = filter_by_time(rows, "updated_at", qp.get("updated_at_min"), None)
        rows.sort(key=lambda r: (int(r["location_id"]), int(r["inventory_item_id"])))
        page = paginate_cursor(request, response, rows)
        return {"inventory_levels": [public(r) for r in page]}

    @app.post(f"{API_PREFIX}/inventory_levels/adjust.json")
    async def adjust_level(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_inventory")
        data = require_body_dict(body)
        location_id = _require_int_field(data, "location_id")
        inventory_item_id = _require_int_field(data, "inventory_item_id")
        delta = _require_int_field(data, "available_adjustment")
        record = await adjust_inventory(ctx, inventory_item_id, location_id, delta, emit=True)
        return {"inventory_level": public(record)}

    @app.post(f"{API_PREFIX}/inventory_levels/set.json")
    async def set_level(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_inventory")
        data = require_body_dict(body)
        location_id = _require_int_field(data, "location_id")
        inventory_item_id = _require_int_field(data, "inventory_item_id")
        available = _require_int_field(data, "available")
        record = await set_inventory(ctx, inventory_item_id, location_id, available, emit=True)
        return {"inventory_level": public(record)}
