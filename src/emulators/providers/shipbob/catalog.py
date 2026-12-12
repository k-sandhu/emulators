"""ShipBob channels, fulfillment centers / locations, and product catalog endpoints (v1.0 & v2.0)."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .auth import AuthContext, authenticate, filter_channel_id, resolve_channel
from .common import (
    MERCHANT_CHANNEL_IDS,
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
from .inventory import build_inventory_item, get_fc


def _create_product_record(
    ctx: ProviderContext,
    data: Record,
    channel: Record,
    *,
    seen_refs: set[str] | None = None,
    seen_skus: set[str] | None = None,
) -> tuple[Record, Record | None]:
    name = str(data.get("name") or "").strip()
    if not name:
        raise fail(422, "Product name is required.", errors={"name": ["Required"]})

    channel_id = int(channel["id"])
    ref_id = str(data.get("reference_id") or "").strip()
    sku = str(data.get("sku") or "").strip()
    if not ref_id:
        ref_id = f"REF-{next_int_id(ctx, 'product_ref', start=5000)}"
    if not sku:
        sku = f"SKU-{next_int_id(ctx, 'product_sku', start=5000)}"

    existing_products = ctx.store.collection("products").values()
    if (seen_refs is not None and ref_id in seen_refs) or any(
        p["channel"]["id"] == channel_id and p["reference_id"] == ref_id for p in existing_products
    ):
        raise fail(
            422,
            f"Duplicate product reference_id '{ref_id}' on channel {channel_id}.",
            code="DuplicateReferenceId",
            errors={"reference_id": ["Must be unique per channel"]},
        )
    if (seen_skus is not None and sku in seen_skus) or any(
        p["channel"]["id"] == channel_id and p["sku"].lower() == sku.lower() for p in existing_products
    ):
        raise fail(
            422,
            f"Duplicate product SKU '{sku}' on channel {channel_id}.",
            code="DuplicateSku",
            errors={"sku": ["Must be unique per channel"]},
        )
    if seen_refs is not None:
        seen_refs.add(ref_id)
    if seen_skus is not None:
        seen_skus.add(sku)

    prod_id = next_int_id(ctx, "product", start=10100)
    is_bundle = bool(data.get("is_bundle", False))
    is_digital = bool(data.get("is_digital", False))
    is_lot = bool(data.get("is_lot", False))

    dims = data.get("dimensions") if isinstance(data.get("dimensions"), dict) else {}
    length = float(data.get("length", dims.get("length", 8.0)))
    width = float(data.get("width", dims.get("width", 6.0)))
    height = float(data.get("height", dims.get("height", 4.0)))
    weight = float(data.get("weight", dims.get("weight", 16.0)))
    unit_price = float(data.get("unit_price", 25.0))

    barcode = str(data.get("barcode") or f"8400{prod_id:08d}")
    upc = str(data.get("upc") or barcode[:12])
    gtin = str(data.get("gtin") or f"00{upc}")

    inv_record: Record | None = None
    fulfillable_items: list[Record] = []
    bundle_root = data.get("bundle_root_information")

    if isinstance(data.get("fulfillable_inventory_items"), list) and data["fulfillable_inventory_items"]:
        for entry in data["fulfillable_inventory_items"]:
            if not isinstance(entry, dict) or "id" not in entry:
                raise fail(422, "Each fulfillable_inventory_items entry needs an id.")
            inv_obj = ctx.store.collection("inventory").get(str(entry["id"]))
            if inv_obj is None:
                raise fail(422, f"Referenced inventory item {entry['id']} does not exist.")
            fulfillable_items.append(
                {
                    "id": int(inv_obj["id"]),
                    "name": inv_obj["name"],
                    "quantity": int(entry.get("quantity", 1)),
                }
            )
    else:
        inv_id = next_int_id(ctx, "inventory", start=50100)
        inv_record = build_inventory_item(
            ctx,
            inv_id=inv_id,
            name=name,
            sku=sku,
            reference_id=ref_id,
            is_digital=is_digital,
            is_lot=is_lot,
        )
        fulfillable_items = [{"id": inv_id, "name": name, "quantity": 1}]

    if is_bundle and bundle_root is None:
        bundle_root = {
            "bundle_id": prod_id,
            "components": [
                {"inventory_id": item["id"], "quantity": item["quantity"]} for item in fulfillable_items
            ],
        }

    product: Record = {
        "id": prod_id,
        "reference_id": ref_id,
        "sku": sku,
        "name": name,
        "barcode": barcode,
        "gtin": gtin,
        "upc": upc,
        "unit_price": round(unit_price, 2),
        "created_date": isoformat_z(ctx.clock.now()),
        "channel": {"id": channel_id, "name": channel["name"]},
        "is_bundle": is_bundle,
        "is_digital": is_digital,
        "is_lot": is_lot,
        "length": length,
        "width": width,
        "height": height,
        "weight": weight,
        "dimensions": {
            "length": length,
            "width": width,
            "height": height,
            "weight": weight,
        },
        "fulfillable_inventory_items": fulfillable_items,
        "bundle_root_information": bundle_root,
        "taxonomy": data.get("taxonomy") or {"id": 1, "name": "General Merchandise"},
    }
    return product, inv_record


def _filter_products(request: Request, ctx: ProviderContext, auth: AuthContext) -> list[Record]:
    rows = ctx.store.collection("products").values()
    if auth.header_channel_id is not None:
        cid = filter_channel_id(ctx, auth)
        rows = [r for r in rows if int(r["channel"]["id"]) == cid]
    elif not auth.is_admin:
        # Delegated users can see shared merchant catalog + their own channel's products
        allowed = MERCHANT_CHANNEL_IDS | {auth.default_channel_id}
        rows = [r for r in rows if int(r["channel"]["id"]) in allowed]
    else:
        rows = [r for r in rows if int(r["channel"]["id"]) in MERCHANT_CHANNEL_IDS]

    if ids := parse_csv_ints(qget(request, "IDs", "ids"), "IDs"):
        rows = [r for r in rows if int(r["id"]) in ids]
    if refs := parse_csv_strs(qget(request, "ReferenceIds", "reference_ids")):
        rows = [r for r in rows if r["reference_id"] in refs]
    if skus := parse_csv_strs(qget(request, "SKU", "SKUs", "sku")):
        low = {s.lower() for s in skus}
        rows = [r for r in rows if r["sku"].lower() in low]
    if search := qget(request, "Search", "search"):
        needle = search.lower()
        rows = [
            r
            for r in rows
            if needle in r["name"].lower()
            or needle in r["sku"].lower()
            or needle in r["reference_id"].lower()
        ]
    if (is_bundle := parse_bool(qget(request, "IsBundle"))) is not None:
        rows = [r for r in rows if bool(r.get("is_bundle", False)) == is_bundle]
    if (is_digital := parse_bool(qget(request, "IsDigital"))) is not None:
        rows = [r for r in rows if bool(r.get("is_digital", False)) == is_digital]
    return rows


def build_catalog_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ShipBob channel, fulfillment center/location, and product routes."""

    @app.get("/1.0/channel")
    @app.get("/2.0/channel")
    async def list_channels(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("channels_read")
        all_channels = ctx.store.collection("channels").values()
        if auth.is_admin:
            rows = [c for c in all_channels if c.get("_is_merchant_channel", True)]
        else:
            rows = [c for c in all_channels if int(c["id"]) == auth.default_channel_id]
        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/1.0/fulfillment-center")
    @app.get("/2.0/location")
    async def list_fulfillment_centers(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("fulfillments_read", "inventory_read", "channels_read")
        rows = ctx.store.collection("fulfillment_centers").values()
        if (active := parse_bool(qget(request, "Active", "IsActive"))) is not None:
            rows = [r for r in rows if bool(r.get("active", True)) == active]
        if country := qget(request, "Country", "country"):
            low = country.lower()
            rows = [
                r
                for r in rows
                if r["address"]["country"].lower() == low or r["address"]["country_code"].lower() == low
            ]
        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/1.0/fulfillment-center/{fc_id}")
    @app.get("/2.0/location/{fc_id}")
    async def read_fulfillment_center(request: Request, fc_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("fulfillments_read", "inventory_read", "channels_read")
        return public(get_fc(ctx, fc_id))

    @app.get("/1.0/product")
    @app.get("/2.0/product")
    async def list_products(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("products_read")
        rows = _filter_products(request, ctx, auth)
        page = paginate(request, response, rows)
        return public_list(page)

    @app.get("/1.0/product/{product_id}")
    @app.get("/2.0/product/{product_id}")
    async def read_product(request: Request, product_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("products_read")
        product = ctx.store.collection("products").get(str(product_id))
        if product is None:
            raise fail(404, f"Product {product_id} not found.", code="ProductNotFound")
        auth.check_channel_access(int(product["channel"]["id"]), allow_merchant_read=True)
        return public(product)

    @app.post("/1.0/product", status_code=201)
    @app.post("/2.0/product", status_code=201)
    async def create_product(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("products_write")
        data = require_body_dict(body)
        channel = resolve_channel(ctx, auth, write=True)
        with ctx.store.lock:
            product, inv_record = _create_product_record(ctx, data, channel)
            if inv_record is not None:
                ctx.store.collection("inventory").put(inv_record)
            ctx.store.collection("products").put(product)
        return public(product)

    @app.post("/1.0/product/batch", status_code=201)
    @app.post("/2.0/product/batch", status_code=201)
    async def batch_create_products(request: Request, body: Any = Body(...)) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("products_write")
        if not isinstance(body, list) or not body:
            raise fail(422, "Batch product payload must be a non-empty JSON array.")
        if len(body) > 100:
            raise fail(422, "Batch create supports at most 100 products per request.")
        channel = resolve_channel(ctx, auth, write=True)

        created: list[tuple[Record, Record | None]] = []
        seen_refs: set[str] = set()
        seen_skus: set[str] = set()
        with ctx.store.lock:
            for item_body in body:
                data = require_body_dict(item_body, "Each batch item")
                created.append(
                    _create_product_record(ctx, data, channel, seen_refs=seen_refs, seen_skus=seen_skus)
                )
            for product, inv_record in created:
                if inv_record is not None:
                    ctx.store.collection("inventory").put(inv_record)
                ctx.store.collection("products").put(product)
        return [public(product) for product, _ in created]

    @app.put("/1.0/product/{product_id}")
    @app.put("/2.0/product/{product_id}")
    async def update_product(request: Request, product_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("products_write")
        data = require_body_dict(body)
        product = ctx.store.collection("products").get(str(product_id))
        if product is None:
            raise fail(404, f"Product {product_id} not found.", code="ProductNotFound")
        auth.check_channel_access(int(product["channel"]["id"]))
        # Also ensure the product's channel is write-enabled
        chan = ctx.store.collection("channels").get(str(product["channel"]["id"]))
        if chan is not None and not chan.get("write_enabled", False):
            raise fail(403, f"Channel {chan['id']} is not write-enabled.", code="ChannelNotWriteEnabled")

        with ctx.store.lock:
            for field in ("name", "sku", "barcode", "gtin", "upc", "reference_id"):
                if field in data and data[field] is not None:
                    product[field] = str(data[field]).strip()
            if "unit_price" in data and data["unit_price"] is not None:
                product["unit_price"] = round(float(data["unit_price"]), 2)
            for flag in ("is_bundle", "is_digital", "is_lot"):
                if flag in data and isinstance(data[flag], bool):
                    product[flag] = data[flag]

            dims = data.get("dimensions") if isinstance(data.get("dimensions"), dict) else {}
            for dim_key in ("length", "width", "height", "weight"):
                if dim_key in data and data[dim_key] is not None:
                    val = float(data[dim_key])
                    product[dim_key] = val
                    product["dimensions"][dim_key] = val
                elif dim_key in dims and dims[dim_key] is not None:
                    val = float(dims[dim_key])
                    product[dim_key] = val
                    product["dimensions"][dim_key] = val

            # Sync primary inventory item name/sku/flags if 1:1
            if len(product["fulfillable_inventory_items"]) == 1:
                inv_id = product["fulfillable_inventory_items"][0]["id"]
                inv_obj = ctx.store.collection("inventory").get(str(inv_id))
                if inv_obj is not None:
                    inv_obj["name"] = product["name"]
                    inv_obj["sku"] = product["sku"]
                    inv_obj["is_digital"] = product["is_digital"]
                    inv_obj["is_lot"] = product["is_lot"]
                    product["fulfillable_inventory_items"][0]["name"] = product["name"]
        return public(product)
