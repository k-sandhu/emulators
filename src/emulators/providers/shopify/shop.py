"""Shopify Admin REST Shop, Locations, and Products & Variants endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from . import admin_graphql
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
    slugify,
    unwrap_resource,
)
from .inventory import level_key, sync_variant_quantity
from .webhooks import emit_event


def _weight_grams(weight: float, unit: str) -> int:
    u = unit.lower()
    if u == "g":
        return round(weight)
    if u == "kg":
        return round(weight * 1000.0)
    if u == "lb":
        return round(weight * 453.59237)
    # Default Shopify / world unit: oz
    return round(weight * 28.349523125)


def _unique_handle(ctx: ProviderContext, base: str, *, exclude_id: int | None = None) -> str:
    existing = {
        str(p.get("handle"))
        for p in ctx.store.collection("products").values()
        if exclude_id is None or int(p["id"]) != exclude_id
    }
    if base not in existing:
        return base
    n = 2
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


def _primary_location_id(ctx: ProviderContext) -> int:
    shop = ctx.store.collection("shop").get("shop")
    if shop and shop.get("primary_location_id"):
        return int(shop["primary_location_id"])
    locs = ctx.store.collection("locations").values()
    return int(locs[0]["id"]) if locs else 61000001


def _build_variant(
    ctx: ProviderContext,
    *,
    product_id: int,
    raw: Record,
    position: int,
    now: str,
    existing: Record | None = None,
) -> tuple[Record, Record]:
    """Create or update a variant and its paired inventory_item record."""
    if existing is not None:
        vid = int(existing["id"])
        inv_item_id = int(existing["inventory_item_id"])
        created_at = str(existing.get("created_at") or now)
    else:
        vid = next_int_id(ctx, "variant", start=41001001)
        inv_item_id = next_int_id(ctx, "inventory_item", start=42001001)
        created_at = now

    option1 = raw.get("option1", existing["option1"] if existing else (raw.get("title") or "Default Title"))
    option2 = raw.get("option2", existing.get("option2") if existing else None)
    option3 = raw.get("option3", existing.get("option3") if existing else None)
    title_parts = [str(o) for o in (option1, option2, option3) if o]
    title = str(raw.get("title") or (" / ".join(title_parts) if title_parts else "Default Title"))

    price = fmt_money(raw.get("price", existing["price"] if existing else "0.00"))
    compare_at = raw.get("compare_at_price", existing.get("compare_at_price") if existing else None)
    if compare_at is not None:
        compare_at = fmt_money(compare_at)

    weight_unit = str(raw.get("weight_unit", existing["weight_unit"] if existing else "oz"))
    weight = float(raw.get("weight", existing["weight"] if existing else 0.0))
    grams = int(raw.get("grams", _weight_grams(weight, weight_unit)))
    sku = str(raw.get("sku", existing["sku"] if existing else ""))
    barcode = raw.get("barcode", existing.get("barcode") if existing else None)
    inv_qty = int(raw.get("inventory_quantity", existing["inventory_quantity"] if existing else 0))
    inv_mgmt = raw.get(
        "inventory_management",
        existing.get("inventory_management") if existing else "shopify",
    )

    variant: Record = {
        "id": vid,
        "product_id": product_id,
        "title": title,
        "price": price,
        "sku": sku,
        "position": int(raw.get("position", position)),
        "inventory_policy": str(
            raw.get("inventory_policy", existing["inventory_policy"] if existing else "deny")
        ),
        "compare_at_price": compare_at,
        "fulfillment_service": str(
            raw.get("fulfillment_service", existing["fulfillment_service"] if existing else "manual")
        ),
        "inventory_management": inv_mgmt,
        "option1": option1,
        "option2": option2,
        "option3": option3,
        "created_at": created_at,
        "updated_at": now,
        "taxable": bool(raw.get("taxable", existing["taxable"] if existing else True)),
        "barcode": barcode,
        "grams": grams,
        "weight": weight,
        "weight_unit": weight_unit,
        "inventory_item_id": inv_item_id,
        "inventory_quantity": inv_qty,
        "old_inventory_quantity": int(existing["inventory_quantity"]) if existing else inv_qty,
        "requires_shipping": bool(
            raw.get("requires_shipping", existing["requires_shipping"] if existing else True)
        ),
        "admin_graphql_api_id": f"gid://shopify/ProductVariant/{vid}",
    }

    existing_item = ctx.store.collection("inventory_items").get(str(inv_item_id))
    cost = raw.get("cost", existing_item.get("cost") if existing_item else None)
    inv_item: Record = {
        "id": inv_item_id,
        "sku": sku,
        "created_at": existing_item["created_at"] if existing_item else now,
        "updated_at": now,
        "requires_shipping": variant["requires_shipping"],
        "cost": fmt_money(cost) if cost is not None else None,
        "country_code_of_origin": existing_item.get("country_code_of_origin") if existing_item else "US",
        "tracked": inv_mgmt is not None,
        "admin_graphql_api_id": f"gid://shopify/InventoryItem/{inv_item_id}",
    }
    return variant, inv_item


def _filter_products(request: Request, ctx: ProviderContext) -> list[Record]:
    qp = request.query_params
    rows = ctx.store.collection("products").values()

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

    if qp.get("title"):
        t = qp["title"].lower()
        rows = [r for r in rows if str(r.get("title", "")).lower() == t]
    if qp.get("vendor"):
        v = qp["vendor"].lower()
        rows = [r for r in rows if str(r.get("vendor", "")).lower() == v]
    if qp.get("handle"):
        h = qp["handle"].lower()
        rows = [r for r in rows if str(r.get("handle", "")).lower() == h]
    if qp.get("product_type"):
        pt = qp["product_type"].lower()
        rows = [r for r in rows if str(r.get("product_type", "")).lower() == pt]
    if qp.get("status"):
        statuses = {s.strip().lower() for s in qp["status"].split(",") if s.strip()}
        rows = [r for r in rows if str(r.get("status", "")).lower() in statuses]

    rows = filter_by_time(rows, "created_at", qp.get("created_at_min"), qp.get("created_at_max"))
    rows = filter_by_time(rows, "updated_at", qp.get("updated_at_min"), qp.get("updated_at_max"))
    rows.sort(key=lambda r: int(r["id"]))
    return rows


def build_shop_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Shop, Locations, and Products endpoints."""

    # --- Shop ------------------------------------------------------------------

    @app.get(f"{API_PREFIX}/shop.json")
    async def get_shop(request: Request) -> Record:
        authenticate(request, ctx)
        shop = ctx.store.collection("shop").get("shop")
        if shop is None:
            raise fail(404)
        return {"shop": project_fields(shop, request.query_params.get("fields"))}

    # --- Locations -------------------------------------------------------------

    @app.get(f"{API_PREFIX}/locations/count.json")
    async def count_locations(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_locations")
        return {"count": len(ctx.store.collection("locations"))}

    @app.get(f"{API_PREFIX}/locations.json")
    async def list_locations(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_locations")
        rows = sorted(ctx.store.collection("locations").values(), key=lambda r: int(r["id"]))
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"locations": [project_fields(r, fields) for r in page]}

    @app.get(f"{API_PREFIX}/locations/{{location_id}}.json")
    async def get_location(request: Request, location_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_locations")
        loc = ctx.store.collection("locations").get(str(location_id))
        if loc is None:
            raise fail(404)
        return {"location": project_fields(loc, request.query_params.get("fields"))}

    # --- Products & Variants ---------------------------------------------------

    @app.get(f"{API_PREFIX}/products/count.json")
    async def count_products(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_products")
        return {"count": len(_filter_products(request, ctx))}

    @app.get(f"{API_PREFIX}/products.json")
    async def list_products(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_products")
        rows = _filter_products(request, ctx)
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"products": [project_fields(r, fields) for r in page]}

    @app.post(f"{API_PREFIX}/products.json", status_code=201)
    async def create_product(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_products")
        data = unwrap_resource(body, "product")

        title = str(data.get("title") or "").strip()
        if not title:
            raise fail(422, errors={"title": ["can't be blank"]})

        status = str(data.get("status") or "active").lower()
        if status not in ("active", "archived", "draft"):
            raise fail(422, errors={"status": ["is not included in the list"]})

        now = isoformat_z(ctx.clock.now())
        pid = next_int_id(ctx, "product", start=71001001)
        handle = _unique_handle(ctx, slugify(str(data.get("handle") or title)))

        raw_variants = data.get("variants")
        if not isinstance(raw_variants, list) or not raw_variants:
            raw_variants = [{}]

        primary_loc = _primary_location_id(ctx)
        variants: list[Record] = []
        inv_items_coll = ctx.store.collection("inventory_items")
        levels_coll = ctx.store.collection("inventory_levels")

        for idx, rv in enumerate(raw_variants, start=1):
            if not isinstance(rv, dict):
                raise fail(422, errors={"variants": ["each variant must be an object"]})
            variant, inv_item = _build_variant(ctx, product_id=pid, raw=rv, position=idx, now=now)
            variants.append(variant)
            inv_items_coll.put(inv_item)
            # Connect new inventory item to primary location with initial quantity.
            lvl = {
                "inventory_item_id": inv_item["id"],
                "location_id": primary_loc,
                "available": int(variant["inventory_quantity"]),
                "updated_at": now,
                "admin_graphql_api_id": f"gid://shopify/InventoryLevel/{inv_item['id']}?inventory_item_id={inv_item['id']}",
            }
            levels_coll.put_as(level_key(inv_item["id"], primary_loc), lvl)

        raw_options = data.get("options")
        if isinstance(raw_options, list) and raw_options:
            options = [
                {
                    "id": next_int_id(ctx, "option", start=43001001),
                    "product_id": pid,
                    "name": str(opt.get("name") or f"Option {idx}"),
                    "position": idx,
                    "values": list(opt.get("values") or ["Default Title"]),
                }
                for idx, opt in enumerate(raw_options, start=1)
                if isinstance(opt, dict)
            ]
        else:
            opt_values = list(dict.fromkeys(str(v.get("option1") or "Default Title") for v in variants))
            options = [
                {
                    "id": next_int_id(ctx, "option", start=43001001),
                    "product_id": pid,
                    "name": "Title",
                    "position": 1,
                    "values": opt_values,
                }
            ]

        tags = data.get("tags", "")
        if isinstance(tags, list):
            tags = ", ".join(str(t) for t in tags)

        record: Record = {
            "id": pid,
            "title": title,
            "body_html": str(data.get("body_html") or ""),
            "vendor": str(data.get("vendor") or ctx.world.org.name),
            "product_type": str(data.get("product_type") or ""),
            "created_at": now,
            "handle": handle,
            "updated_at": now,
            "published_at": now if status == "active" else None,
            "template_suffix": data.get("template_suffix"),
            "published_scope": str(data.get("published_scope") or "web"),
            "tags": str(tags),
            "status": status,
            "admin_graphql_api_id": f"gid://shopify/Product/{pid}",
            "variants": variants,
            "options": options,
            "images": list(data.get("images") or []),
            "image": data.get("image"),
        }
        ctx.store.collection("products").put(record)
        await emit_event(ctx, "products/create", public(record))
        return {"product": public(record)}

    @app.get(f"{API_PREFIX}/products/{{product_id}}.json")
    async def get_product(request: Request, product_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_products")
        record = ctx.store.collection("products").get(str(product_id))
        if record is None:
            raise fail(404)
        return {"product": project_fields(record, request.query_params.get("fields"))}

    @app.put(f"{API_PREFIX}/products/{{product_id}}.json")
    async def update_product(request: Request, product_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_products")
        coll = ctx.store.collection("products")
        record = coll.get(str(product_id))
        if record is None:
            raise fail(404)
        data = unwrap_resource(body, "product")

        now = isoformat_z(ctx.clock.now())
        if "title" in data:
            new_title = str(data["title"] or "").strip()
            if not new_title:
                raise fail(422, errors={"title": ["can't be blank"]})
            record["title"] = new_title
        if data.get("handle"):
            record["handle"] = _unique_handle(ctx, slugify(str(data["handle"])), exclude_id=product_id)
        for field in ("body_html", "vendor", "product_type", "template_suffix", "published_scope"):
            if field in data:
                record[field] = data[field]
        if "tags" in data:
            tags = data["tags"]
            record["tags"] = ", ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")
        if "status" in data:
            st = str(data["status"]).lower()
            if st not in ("active", "archived", "draft"):
                raise fail(422, errors={"status": ["is not included in the list"]})
            record["status"] = st
        if "variants" in data and isinstance(data["variants"], list):
            existing_by_id = {int(v["id"]): v for v in record.get("variants", [])}
            primary_loc = _primary_location_id(ctx)
            inv_items_coll = ctx.store.collection("inventory_items")
            levels_coll = ctx.store.collection("inventory_levels")
            new_variants: list[Record] = []
            for idx, rv in enumerate(data["variants"], start=1):
                if not isinstance(rv, dict):
                    continue
                existing_v = existing_by_id.get(int(rv["id"])) if rv.get("id") is not None else None
                variant, inv_item = _build_variant(
                    ctx,
                    product_id=product_id,
                    raw=rv,
                    position=idx,
                    now=now,
                    existing=existing_v,
                )
                new_variants.append(variant)
                inv_items_coll.put(inv_item)
                if existing_v is None:
                    levels_coll.put_as(
                        level_key(inv_item["id"], primary_loc),
                        {
                            "inventory_item_id": inv_item["id"],
                            "location_id": primary_loc,
                            "available": int(variant["inventory_quantity"]),
                            "updated_at": now,
                            "admin_graphql_api_id": f"gid://shopify/InventoryLevel/{inv_item['id']}?inventory_item_id={inv_item['id']}",
                        },
                    )
                else:
                    sync_variant_quantity(ctx, inv_item["id"])
            if new_variants:
                record["variants"] = new_variants

        record["updated_at"] = now
        coll.put(record)
        await emit_event(ctx, "products/update", public(record))
        return {"product": public(record)}

    @app.delete(f"{API_PREFIX}/products/{{product_id}}.json")
    async def delete_product(request: Request, product_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_products")
        coll = ctx.store.collection("products")
        record = coll.delete(str(product_id))
        if record is None:
            raise fail(404)
        inv_items_coll = ctx.store.collection("inventory_items")
        levels_coll = ctx.store.collection("inventory_levels")
        for variant in record.get("variants", []):
            inv_id = int(variant.get("inventory_item_id") or 0)
            inv_items_coll.delete(str(inv_id))
            for lvl in list(levels_coll.values()):
                if int(lvl["inventory_item_id"]) == inv_id:
                    levels_coll.delete(level_key(inv_id, int(lvl["location_id"])))
        await emit_event(ctx, "products/delete", {"id": product_id})
        return {}

    admin_graphql.register(app, ctx, create_product, update_product)
