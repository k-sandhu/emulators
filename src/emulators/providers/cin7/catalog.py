"""Locations, Bins, Products, and Product Availability endpoints for Cin7 Core / DEAR v2."""

from __future__ import annotations

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    authenticate,
    fail,
    paginate,
    parse_pagination,
    qparam,
    read_json_object,
    require_admin,
)


def _normalize_bins(ctx: ProviderContext, raw_bins: object) -> list[Record]:
    if not isinstance(raw_bins, list):
        raise fail(400, "Bins must be a list of bin objects.")
    bins: list[Record] = []
    seen: set[str] = set()
    for item in raw_bins:
        if isinstance(item, str):
            name = item.strip()
            bid = ctx.ids.guid()
            dep = False
            staging = False
        elif isinstance(item, dict):
            name = str(item.get("Name") or "").strip()
            bid = str(item.get("ID") or ctx.ids.guid())
            dep = bool(item.get("IsDeprecated", False))
            staging = bool(item.get("IsStaging", False))
        else:
            raise fail(400, "Each bin must be an object with a Name.")
        if not name:
            raise fail(400, "Bin Name is required.")
        if name.lower() in seen:
            raise fail(400, f"Duplicate bin name '{name}'.")
        seen.add(name.lower())
        bins.append({"ID": bid, "Name": name, "IsDeprecated": dep, "IsStaging": staging})
    return bins


def build_catalog_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ``/ExternalApi/v2/ref/location``, ``/product``, and ``/ref/productavailability``."""

    @app.get("/ExternalApi/v2/ref/location")
    async def list_locations(request: Request) -> Record:
        authenticate(request, ctx)
        page, limit = parse_pagination(request)
        loc_id = qparam(request, "ID")
        name = qparam(request, "Name")
        deprecated = qparam(request, "Deprecated")

        rows = ctx.store["locations"].values()
        if loc_id:
            rows = [r for r in rows if r["ID"].lower() == loc_id.lower()]
        if name:
            needle = name.lower()
            rows = [r for r in rows if needle in r["Name"].lower()]
        if deprecated is not None:
            want = deprecated.lower() in ("true", "1", "yes")
            rows = [r for r in rows if bool(r.get("IsDeprecated", False)) is want]
        return paginate(rows, page, limit, "LocationList")

    @app.post("/ExternalApi/v2/ref/location")
    async def create_location(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "creating a location")
        body = await read_json_object(request)
        name = str(body.get("Name") or "").strip()
        if not name:
            raise fail(400, "Location Name is required.")
        for existing in ctx.store["locations"]:
            if existing["Name"].lower() == name.lower():
                raise fail(400, f"Location '{name}' already exists.")

        bins = _normalize_bins(ctx, body.get("Bins", []))
        is_default = bool(body.get("IsDefault", False))
        if is_default:
            for loc in ctx.store["locations"]:
                loc["IsDefault"] = False

        loc_id = str(body.get("ID") or ctx.ids.guid())
        record: Record = {
            "ID": loc_id,
            "Name": name,
            "Code": str(body.get("Code") or f"LOC-{loc_id[:6].upper()}"),
            "IsDefault": is_default,
            "IsDeprecated": bool(body.get("IsDeprecated", False)),
            "Bins": bins,
            "FixedAssetsLocation": bool(body.get("FixedAssetsLocation", False)),
            "ParentID": body.get("ParentID"),
            "ReferenceCount": len(bins),
            "AddressLine1": str(body.get("AddressLine1") or ""),
            "AddressLine2": str(body.get("AddressLine2") or ""),
            "AddressCitySuburb": str(body.get("AddressCitySuburb") or ""),
            "AddressStateProvince": str(body.get("AddressStateProvince") or ""),
            "AddressZipPostCode": str(body.get("AddressZipPostCode") or ""),
            "AddressCountry": str(body.get("AddressCountry") or ""),
            "PickZones": str(body.get("PickZones") or ""),
            "IsShopfloor": bool(body.get("IsShopfloor", False)),
            "IsCoMan": bool(body.get("IsCoMan", False)),
            "IsStaging": bool(body.get("IsStaging", False)),
            "AllowNegativeInventory": bool(body.get("AllowNegativeInventory", False)),
        }
        return ctx.store["locations"].put_as(loc_id, record)

    @app.put("/ExternalApi/v2/ref/location")
    async def update_location(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "updating a location")
        body = await read_json_object(request)
        loc_id = body.get("ID")
        name = body.get("Name")

        target: Record | None = None
        if loc_id:
            target = ctx.store["locations"].get(str(loc_id))
        elif name:
            lower = str(name).strip().lower()
            target = next((loc for loc in ctx.store["locations"] if loc["Name"].lower() == lower), None)
        if target is None:
            raise fail(404, "Location not found.")

        old_name = target["Name"]
        if name is not None:
            new_name = str(name).strip()
            if not new_name:
                raise fail(400, "Location Name cannot be empty.")
            for other in ctx.store["locations"]:
                if other["ID"] != target["ID"] and other["Name"].lower() == new_name.lower():
                    raise fail(400, f"Location '{new_name}' already exists.")
            target["Name"] = new_name
            if new_name != old_name:
                for row in ctx.store["availability"]:
                    if row["Location"] == old_name:
                        row["Location"] = new_name
                for prod in ctx.store["products"]:
                    if prod.get("DefaultLocation") == old_name:
                        prod["DefaultLocation"] = new_name

        if "Bins" in body and body["Bins"] is not None:
            target["Bins"] = _normalize_bins(ctx, body["Bins"])
            target["ReferenceCount"] = len(target["Bins"])

        if body.get("IsDefault") is True:
            for loc in ctx.store["locations"]:
                loc["IsDefault"] = loc["ID"] == target["ID"]
        elif "IsDefault" in body:
            target["IsDefault"] = bool(body["IsDefault"])

        for field in (
            "Code",
            "IsDeprecated",
            "FixedAssetsLocation",
            "ParentID",
            "AddressLine1",
            "AddressLine2",
            "AddressCitySuburb",
            "AddressStateProvince",
            "AddressZipPostCode",
            "AddressCountry",
            "PickZones",
            "IsShopfloor",
            "IsCoMan",
            "IsStaging",
            "AllowNegativeInventory",
        ):
            if field in body:
                target[field] = body[field]
        return target

    @app.get("/ExternalApi/v2/product")
    async def list_products(request: Request) -> Record:
        authenticate(request, ctx)
        page, limit = parse_pagination(request)
        pid = qparam(request, "ID")
        sku = qparam(request, "Sku", "SKU")
        name = qparam(request, "Name")
        category = qparam(request, "Category")
        barcode = qparam(request, "Barcode")
        status = qparam(request, "Status")

        rows = ctx.store["products"].values()
        if pid:
            rows = [r for r in rows if r["ID"].lower() == pid.lower()]
        if sku:
            rows = [r for r in rows if r["SKU"].lower() == sku.lower()]
        if name:
            needle = name.lower()
            rows = [r for r in rows if needle in r["Name"].lower()]
        if category:
            rows = [r for r in rows if r.get("Category", "").lower() == category.lower()]
        if barcode:
            rows = [r for r in rows if r.get("Barcode", "").lower() == barcode.lower()]
        if status:
            rows = [r for r in rows if r.get("Status", "").lower() == status.lower()]
        return paginate(rows, page, limit, "Products")

    @app.post("/ExternalApi/v2/product")
    async def create_product(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "creating a product")
        body = await read_json_object(request)

        sku = str(body.get("SKU") or "").strip()
        name = str(body.get("Name") or "").strip()
        if not sku:
            raise fail(400, "SKU is required.")
        if not name:
            raise fail(400, "Product Name is required.")
        for existing in ctx.store["products"]:
            if existing["SKU"].lower() == sku.lower():
                raise fail(400, f"Product with SKU '{sku}' already exists.")

        default_loc = body.get("DefaultLocation")
        if not default_loc:
            default_loc_rec = next(
                (loc for loc in ctx.store["locations"] if loc.get("IsDefault")),
                next(iter(ctx.store["locations"]), None),
            )
            default_loc = default_loc_rec["Name"] if default_loc_rec else ""

        pid = str(body.get("ID") or ctx.ids.guid())
        price_tier_1 = float(body.get("PriceTier1", 0.0))
        record: Record = {
            "ID": pid,
            "SKU": sku,
            "Name": name,
            "Category": str(body.get("Category") or "General"),
            "Brand": str(body.get("Brand") or "Halcyon"),
            "Type": str(body.get("Type") or "Stock"),
            "CostingMethod": str(body.get("CostingMethod") or "FIFO"),
            "DropShipMode": str(body.get("DropShipMode") or "No Drop Ship"),
            "DefaultLocation": str(default_loc),
            "Length": float(body.get("Length", 0.0)),
            "Width": float(body.get("Width", 0.0)),
            "Height": float(body.get("Height", 0.0)),
            "DimensionsUnits": str(body.get("DimensionsUnits") or "in"),
            "Weight": float(body.get("Weight", 0.0)),
            "WeightUnits": str(body.get("WeightUnits") or "oz"),
            "UOM": str(body.get("UOM") or "Item"),
            "Barcode": str(body.get("Barcode") or ""),
            "MinimumBeforeReorder": float(body.get("MinimumBeforeReorder", 0.0)),
            "ReorderQuantity": float(body.get("ReorderQuantity", 0.0)),
            "AverageCost": float(body.get("AverageCost", 0.0)),
            "PriceTier1": price_tier_1,
            "PriceTiers": body.get("PriceTiers") or {"Tier 1": price_tier_1},
            "Status": str(body.get("Status") or "Active"),
            "BatchSerialNumberRequired": bool(body.get("BatchSerialNumberRequired", False)),
            "StockLocator": str(body.get("StockLocator") or ""),
            "Sellable": bool(body.get("Sellable", True)),
            "PickZones": str(body.get("PickZones") or ""),
            "LastModifiedOn": isoformat_z(ctx.clock.now()),
        }
        return ctx.store["products"].put_as(pid, record)

    @app.put("/ExternalApi/v2/product")
    async def update_product(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "updating a product")
        body = await read_json_object(request)

        pid = body.get("ID")
        sku = body.get("SKU")
        target: Record | None = None
        if pid:
            target = ctx.store["products"].get(str(pid))
        elif sku:
            lower = str(sku).strip().lower()
            target = next((p for p in ctx.store["products"] if p["SKU"].lower() == lower), None)
        if target is None:
            raise fail(404, "Product not found.")

        if sku is not None:
            new_sku = str(sku).strip()
            if not new_sku:
                raise fail(400, "SKU cannot be empty.")
            for other in ctx.store["products"]:
                if other["ID"] != target["ID"] and other["SKU"].lower() == new_sku.lower():
                    raise fail(400, f"Product with SKU '{new_sku}' already exists.")
            target["SKU"] = new_sku

        for field in (
            "Name",
            "Category",
            "Brand",
            "Type",
            "CostingMethod",
            "DropShipMode",
            "DefaultLocation",
            "DimensionsUnits",
            "WeightUnits",
            "UOM",
            "Barcode",
            "Status",
            "StockLocator",
            "PickZones",
        ):
            if field in body and body[field] is not None:
                target[field] = str(body[field])

        for num_field in (
            "Length",
            "Width",
            "Height",
            "Weight",
            "MinimumBeforeReorder",
            "ReorderQuantity",
            "AverageCost",
            "PriceTier1",
        ):
            if num_field in body and body[num_field] is not None:
                target[num_field] = float(body[num_field])

        if "PriceTier1" in body and body["PriceTier1"] is not None:
            tiers = dict(target.get("PriceTiers") or {})
            tiers["Tier 1"] = target["PriceTier1"]
            target["PriceTiers"] = tiers
        elif "PriceTiers" in body and isinstance(body["PriceTiers"], dict):
            target["PriceTiers"] = body["PriceTiers"]

        for bool_field in ("BatchSerialNumberRequired", "Sellable"):
            if bool_field in body and body[bool_field] is not None:
                target[bool_field] = bool(body[bool_field])

        target["LastModifiedOn"] = isoformat_z(ctx.clock.now())

        # Propagate SKU/Name/Barcode updates to availability rows.
        for row in ctx.store["availability"]:
            if row["ID"] == target["ID"]:
                row["SKU"] = target["SKU"]
                row["Name"] = target["Name"]
                row["Barcode"] = target["Barcode"]
        return target

    @app.get("/ExternalApi/v2/ref/productavailability")
    async def product_availability(request: Request) -> Record:
        authenticate(request, ctx)
        page, limit = parse_pagination(request)
        pid = qparam(request, "ID")
        sku = qparam(request, "SKU", "Sku")
        name = qparam(request, "Name")
        location = qparam(request, "Location")
        bin_name = qparam(request, "Bin")
        batch = qparam(request, "Batch", "BatchSN")

        # Resolve location filter if caller passed a Location ID or Code instead of Name.
        loc_match_name: str | None = None
        if location:
            loc_l = location.strip().lower()
            for loc in ctx.store["locations"]:
                if (
                    loc["ID"].lower() == loc_l
                    or loc["Name"].lower() == loc_l
                    or str(loc.get("Code", "")).lower() == loc_l
                ):
                    loc_match_name = loc["Name"].lower()
                    break
            if loc_match_name is None:
                loc_match_name = loc_l

        rows = ctx.store["availability"].values()
        if pid:
            rows = [r for r in rows if r["ID"].lower() == pid.lower()]
        if sku:
            rows = [r for r in rows if r["SKU"].lower() == sku.lower()]
        if name:
            needle = name.lower()
            rows = [r for r in rows if needle in r["Name"].lower()]
        if loc_match_name is not None:
            rows = [r for r in rows if r["Location"].lower() == loc_match_name]
        if bin_name is not None:
            rows = [r for r in rows if (r.get("Bin") or "").lower() == bin_name.lower()]
        if batch is not None:
            rows = [r for r in rows if (r.get("Batch") or "").lower() == batch.lower()]

        return paginate(rows, page, limit, "ProductAvailabilityList")
