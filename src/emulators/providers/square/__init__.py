"""Square catalog and stock for Halcyon's printed training materials."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from . import inventory
from .common import body, envelope, error, install_auth, page, require, square_id, strings


def catalog(ctx: ProviderContext, kinds: list[str]) -> list[Record]:
    result = []
    if not kinds or "ITEM" in kinds:
        result.extend(ctx.store["items"])
    if "ITEM_VARIATION" in kinds:
        result.extend(ctx.store["variations"])
    return result


def matches_text(row: Record, keywords: list[str]) -> bool:
    detail = row[row["type"].lower() + "_data"]
    values = [detail.get(k, "").casefold() for k in ("name", "description", "sku", "upc", "abbreviation")]
    return all(any(term.casefold() in value for value in values) for term in keywords)


def item_search(ctx: ProviderContext, data: Record) -> Record:
    query = str(data.get("text_filter", "")).casefold()
    locations = strings(data, "enabled_location_ids") or ctx.store["locations"].ids()
    product_types = strings(data, "product_types")
    levels = strings(data, "stock_levels")
    if data.get("sort_order", "ASC") not in ("ASC", "DESC"):
        raise error("Invalid sort order.")
    matches = []
    for obj in ctx.store["items"]:
        info = obj["item_data"]
        variant = info["variations"][0]
        detail = variant["item_variation_data"]
        if data.get("archived_state") == "ARCHIVED_STATE_ARCHIVED" or data.get("category_ids"):
            continue
        if product_types and info["product_type"] not in product_types:
            continue
        if not any(
            query in s.casefold() for s in (info["name"], info["description"], detail["sku"], detail["name"])
        ):
            continue
        quantities = [
            Decimal(r["quantity"])
            for r in ctx.store["counts"].where(catalog_object_id=variant["id"], state="IN_STOCK")
            if r["location_id"] in locations
        ]
        if not quantities:
            continue
        if levels and not any(
            ("OUT" in levels and q <= 0) or ("LOW" in levels and 0 < q <= detail["inventory_alert_threshold"])
            for q in quantities
        ):
            continue
        matches.append(obj)
    matches.sort(key=lambda r: r["item_data"]["name"], reverse=data.get("sort_order") == "DESC")
    result = page(data, "items", matches, 100)
    if result["items"]:
        result["matched_variation_ids"] = [obj["item_data"]["variations"][0]["id"] for obj in result["items"]]
    return result


class Square(Provider):
    name = "square"
    title = "Square"
    hosts = ("connect.squareup.com", "connect.squareupsandbox.com")
    description = "Retail locations, catalog items, stock adjustments and physical recounts."
    credentials = {"client_id": "sandbox-sq0idb-local", "client_secret": "local-test", "seller": "p001"}
    default_port = 44140

    def error_body(self, status: int, code: str, message: str) -> Record:
        mapped = {
            400: "BAD_REQUEST",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            429: "RATE_LIMITED",
            500: "INTERNAL_SERVER_ERROR",
            503: "SERVICE_UNAVAILABLE",
        }
        return envelope(status, mapped.get(status, code), message)

    def seed(self, ctx: ProviderContext) -> None:
        merchant = square_id("merchant", ctx.world.org.slug, length=13)
        ctx.store.meta["merchant_id"] = merchant
        stamp = ctx.world.anchor - timedelta(days=3)
        for office in ctx.world.offices:
            addr = office.address
            ctx.store["locations"].put(
                {
                    "id": square_id("location", office.id, length=13),
                    "name": office.name,
                    "merchant_id": merchant,
                    "timezone": office.timezone,
                    "type": "PHYSICAL",
                    "status": "ACTIVE",
                    "business_name": ctx.world.org.name,
                    "currency": ctx.world.org.currency,
                    "country": addr.country_code,
                    "address": {
                        "address_line_1": addr.street,
                        "locality": addr.city,
                        "administrative_district_level_1": addr.state,
                        "postal_code": addr.postal_code,
                        "country": addr.country_code,
                    },
                }
            )
        common = {
            "version": int(stamp.timestamp() * 1000),
            "updated_at": isoformat_z(stamp, timespec="milliseconds"),
            "is_deleted": False,
            "present_at_all_locations": True,
        }
        for index, dept in enumerate(ctx.world.departments):
            iid = square_id("item", dept.id)
            vid = square_id("variation", dept.id)
            variant = ctx.store["variations"].put(
                {
                    **common,
                    "id": vid,
                    "type": "ITEM_VARIATION",
                    "item_variation_data": {
                        "item_id": iid,
                        "name": "Paperback",
                        "sku": "HAG-" + dept.id.upper(),
                        "ordinal": 0,
                        "pricing_type": "FIXED_PRICING",
                        "track_inventory": True,
                        "inventory_alert_type": "LOW_QUANTITY",
                        "inventory_alert_threshold": 5,
                        "price_money": {"amount": 1295 + index * 100, "currency": ctx.world.org.currency},
                    },
                }
            )
            ctx.store["items"].put(
                {
                    **common,
                    "type": "ITEM",
                    "id": iid,
                    "item_data": {
                        "name": dept.name + " field guide",
                        "description": dept.description,
                        "product_type": "REGULAR",
                        "variations": [variant],
                        "is_archived": False,
                    },
                }
            )
            for place in ctx.store["locations"]:
                key = vid + ":" + place["id"]
                ctx.store["_history"].put_as(key, {"opening": 20 + index, "events": []})
                inventory.recompute(ctx, key, stamp, False)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        install_auth(app, ctx)
        inventory.install(app, ctx)

        @app.get("/v2/locations")
        async def locations(request: Request) -> Record:
            require(ctx, request, "MERCHANT_PROFILE_READ")
            return {"locations": ctx.store["locations"].values()}

        @app.get("/v2/catalog/list")
        async def objects(request: Request) -> Record:
            require(ctx, request, "ITEMS_READ")
            q = request.query_params
            kinds = [kind.strip().upper() for kind in q.get("types", "").split(",") if kind]
            params = {"types": kinds, "cursor": q.get("cursor")}
            return page(params, "objects", catalog(ctx, kinds), 100)

        @app.get("/v2/catalog/object/{object_id}")
        async def retrieve(request: Request, object_id: str) -> Record:
            require(ctx, request, "ITEMS_READ")
            obj = ctx.store["items"].get(object_id) or ctx.store["variations"].get(object_id)
            if not obj:
                raise error("Object not found.", "NOT_FOUND", 404)
            return {"object": obj}

        @app.post("/v2/catalog/search-catalog-items")
        async def search(request: Request) -> Record:
            require(ctx, request, "ITEMS_READ")
            return item_search(ctx, await body(request))

        @app.post("/v2/catalog/search")
        async def search_objects(request: Request) -> Record:
            require(ctx, request, "ITEMS_READ")
            data = await body(request)
            rows = catalog(ctx, strings(data, "object_types"))
            query = data.get("query", {})
            if not isinstance(query, dict):
                raise error("Invalid query.")
            if "text_query" in query and isinstance(query["text_query"], dict):
                tokens = strings(query["text_query"], "keywords")
                rows = [r for r in rows if matches_text(r, tokens)]
            elif "exact_query" in query and isinstance(query["exact_query"], dict):
                exact = query["exact_query"]
                rows = [
                    r
                    for r in rows
                    if r[r["type"].lower() + "_data"].get(str(exact.get("attribute_name")))
                    == exact.get("attribute_value", "")
                ]
            elif query:
                raise error("Unsupported catalog query.")
            return page(data, "objects", rows, 1000)


PROVIDER = Square()
