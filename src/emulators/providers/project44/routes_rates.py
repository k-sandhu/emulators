"""LTL / TL multi-carrier freight rate quoting endpoints for Project44 API v4."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import authenticate, coords_for_address, fail, haversine_km, paginate

VALID_FREIGHT_CLASSES: dict[str, float] = {
    "50": 0.85,
    "55": 0.90,
    "60": 0.95,
    "65": 1.00,
    "70": 1.08,
    "77.5": 1.16,
    "85": 1.25,
    "92.5": 1.36,
    "100": 1.48,
    "110": 1.62,
    "125": 1.78,
    "150": 2.05,
    "175": 2.35,
    "200": 2.65,
    "250": 3.10,
    "300": 3.60,
    "400": 4.20,
    "500": 4.90,
}

VALID_PACKAGING_TYPES: frozenset[str] = frozenset({"PALLET", "BOX", "CRATE", "DRUM", "ROLL", "SKID"})

ACCESSORIAL_CATALOG: dict[str, tuple[str, float]] = {
    "LIFTGATE_DELIVERY": ("Liftgate Delivery", 85.00),
    "INSIDE_DELIVERY": ("Inside Delivery", 125.00),
    "TEMP_CONTROLLED": ("Temperature Controlled / Protect From Freeze", 240.00),
    "LIFTGATE_PICKUP": ("Liftgate Pickup", 75.00),
    "RESIDENTIAL_DELIVERY": ("Residential Delivery", 95.00),
    "LIMITED_ACCESS_DELIVERY": ("Limited Access Delivery", 110.00),
    "APPOINTMENT_DELIVERY": ("Delivery Appointment Required", 45.00),
    "HAZMAT": ("Hazardous Materials Handling", 185.00),
}

# (scac, name, base_rate_factor, fuel_pct, transit_speed_factor, service_level)
LTL_CARRIERS: tuple[tuple[str, str, float, float, float, str], ...] = (
    ("FEDX", "FedEx Freight", 1.08, 0.25, 0.90, "PRIORITY_LTL"),
    ("ODFL", "Old Dominion Freight Line", 1.02, 0.23, 0.95, "STANDARD_LTL"),
    ("XPO", "XPO Logistics Freight", 0.96, 0.24, 1.05, "STANDARD_LTL"),
    ("SAIA", "Saia LTL Freight", 0.92, 0.22, 1.15, "ECONOMY_LTL"),
)


def _add_business_days(start: date, business_days: int) -> date:
    current = start
    remaining = max(1, business_days)
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def _parse_weight_lb(item: Record) -> float:
    raw_weight = item.get("totalWeight")
    unit = str(item.get("weightUnit") or "LB").upper()
    if raw_weight is None and "weight" in item:
        w = item["weight"]
        if isinstance(w, dict):
            raw_weight = w.get("weight", w.get("value"))
            unit = str(w.get("weightUnit") or w.get("unit") or unit).upper()
        else:
            raw_weight = w
    if raw_weight is None:
        raise fail(400, "Each line item must specify 'totalWeight' or 'weight'.")
    try:
        val = float(raw_weight)
    except (TypeError, ValueError) as exc:
        raise fail(400, "Line item weight must be a positive number.") from exc
    if val <= 0:
        raise fail(400, "Line item weight must be > 0.")
    if unit in ("KG", "KGS", "KILOGRAM", "KILOGRAMS"):
        val *= 2.20462
    return round(val, 2)


def _normalize_freight_class(raw: Any) -> str:
    if raw is None:
        raise fail(400, "Each line item must specify 'freightClass' (50..500).")
    text = str(raw).strip()
    if text.endswith(".0"):
        text = text[:-2]
    if text not in VALID_FREIGHT_CLASSES:
        raise fail(
            400,
            f"Invalid freightClass '{raw}'. Valid NMFC classes: {', '.join(VALID_FREIGHT_CLASSES)}.",
        )
    return text


def _normalize_accessorials(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise fail(400, "'accessorialServices' must be a list.")
    codes: list[str] = []
    for entry in raw:
        code = str(entry.get("code") if isinstance(entry, dict) else entry).strip().upper()
        if code not in ACCESSORIAL_CATALOG:
            raise fail(
                400,
                f"Unknown accessorial service '{code}'. Allowed: {', '.join(ACCESSORIAL_CATALOG)}.",
            )
        if code not in codes:
            codes.append(code)
    return codes


def _validate_address(raw: Any, label: str) -> Record:
    if not isinstance(raw, dict):
        raise fail(400, f"'{label}' must be an address object.")
    if not (raw.get("postalCode") or raw.get("city")):
        raise fail(400, f"'{label}' must include at least 'postalCode' or 'city'.")
    return {
        "postalCode": str(raw.get("postalCode") or ""),
        "addressLines": list(raw.get("addressLines") or []),
        "city": str(raw.get("city") or ""),
        "state": str(raw.get("state") or ""),
        "country": str(raw.get("country") or "US"),
    }


def _infer_scope(
    ctx: ProviderContext, body: Record, origin: Record, dest: Record
) -> tuple[str | None, str | None, str | None]:
    client_id = str(body["clientId"]) if body.get("clientId") else None
    warehouse_id = str(body["warehouseId"]) if body.get("warehouseId") else None
    office_id = str(body["officeId"]) if body.get("officeId") else None

    origin_postal = origin.get("postalCode", "").strip().lower()
    origin_city = origin.get("city", "").strip().lower()
    if not warehouse_id:
        for wh in ctx.world.warehouses:
            if (origin_postal and wh.address.postal_code.lower() == origin_postal) or (
                origin_city and wh.address.city.lower() == origin_city
            ):
                warehouse_id = wh.id
                office_id = office_id or wh.office_id
                break
    elif not office_id:
        for wh in ctx.world.warehouses:
            if wh.id == warehouse_id:
                office_id = wh.office_id
                break

    dest_postal = dest.get("postalCode", "").strip().lower()
    if not client_id and dest_postal:
        for client in ctx.world.clients:
            if client.address.postal_code.lower() == dest_postal:
                client_id = client.id
                break

    return client_id, warehouse_id, office_id


def register_rate_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount LTL/TL rate quote query and retrieval endpoints."""

    @app.post("/api/v4/ltl/quotes/rates/query")
    async def query_ltl_rates(request: Request, body: Record) -> Record:
        auth = authenticate(request, ctx)
        origin = _validate_address(body.get("originAddress"), "originAddress")
        dest = _validate_address(body.get("destinationAddress"), "destinationAddress")

        raw_items = body.get("lineItems")
        if not isinstance(raw_items, list) or not raw_items:
            raise fail(400, "'lineItems' must be a non-empty list.")

        normalized_items: list[Record] = []
        total_weight_lb = 0.0
        weighted_class_sum = 0.0

        for item in raw_items:
            if not isinstance(item, dict):
                raise fail(400, "Each item in 'lineItems' must be an object.")
            weight_lb = _parse_weight_lb(item)
            fclass = _normalize_freight_class(item.get("freightClass"))
            pkg_type = str(item.get("packagingType") or "PALLET").strip().upper()
            if pkg_type not in VALID_PACKAGING_TYPES:
                raise fail(
                    400,
                    f"Invalid packagingType '{pkg_type}'. Allowed: {', '.join(sorted(VALID_PACKAGING_TYPES))}.",
                )
            units = int(item.get("packageUnits") or item.get("quantity") or 1)
            if units < 1:
                raise fail(400, "'packageUnits' must be >= 1.")
            total_weight_lb += weight_lb
            weighted_class_sum += weight_lb * VALID_FREIGHT_CLASSES[fclass]
            normalized_items.append(
                {
                    "totalWeight": weight_lb,
                    "weightUnit": "LB",
                    "freightClass": fclass,
                    "packagingType": pkg_type,
                    "packageUnits": units,
                }
            )

        accessorial_codes = _normalize_accessorials(body.get("accessorialServices"))
        mode = str(body.get("mode") or "LTL").upper()
        if mode not in ("LTL", "TL"):
            raise fail(400, "Rate quote 'mode' must be 'LTL' or 'TL'.")

        now = ctx.clock.now()
        pickup_window = body.get("pickupWindow")
        if isinstance(pickup_window, dict) and pickup_window.get("date"):
            try:
                pickup_date = parse_instant(str(pickup_window["date"])).date()
            except ValueError as exc:
                raise fail(400, "Invalid pickupWindow.date.") from exc
        elif body.get("pickupDate"):
            try:
                pickup_date = parse_instant(str(body["pickupDate"])).date()
            except ValueError as exc:
                raise fail(400, "Invalid pickupDate.") from exc
        else:
            pickup_date = (now + timedelta(days=1)).date()

        o_lat, o_lng = coords_for_address(origin)
        d_lat, d_lng = coords_for_address(dest)
        dist_km = max(160.0, haversine_km(o_lat, o_lng, d_lat, d_lng))
        dist_miles = dist_km * 0.621371

        avg_class_mult = weighted_class_sum / total_weight_lb
        cwt = max(1.0, total_weight_lb / 100.0)
        # Base formula scales monotonically with distance, weight (cwt), and freight class.
        mode_factor = 1.65 if mode == "TL" else 1.0
        raw_base = (95.0 + cwt * 14.5 + dist_miles * 0.32) * avg_class_mult * mode_factor
        base_transit_days = max(1, min(7, math.ceil(dist_miles / 450.0)))

        expiration = isoformat_z(now + timedelta(days=7))
        rate_quotes: list[Record] = []

        for scac, carrier_name, rate_factor, fuel_pct, speed_factor, service_level in LTL_CARRIERS:
            base_rate = round(raw_base * rate_factor, 2)
            fuel_surcharge = round(base_rate * fuel_pct, 2)
            acc_breakdown: list[Record] = []
            acc_total = 0.0
            for code in accessorial_codes:
                desc, base_fee = ACCESSORIAL_CATALOG[code]
                fee = round(base_fee * (0.95 + 0.1 * rate_factor), 2)
                acc_breakdown.append({"code": code, "description": desc, "amount": fee})
                acc_total += fee
            acc_total = round(acc_total, 2)
            total_charge = round(base_rate + fuel_surcharge + acc_total, 2)
            transit_days = max(1, math.ceil(base_transit_days * speed_factor))
            guaranteed_date = _add_business_days(pickup_date, transit_days)

            rate_quotes.append(
                {
                    "rateQuoteId": ctx.ids.guid(),
                    "carrierIdentifier": {"type": "SCAC", "value": scac},
                    "carrierName": carrier_name,
                    "serviceLevel": service_level,
                    "transitDays": transit_days,
                    "guaranteedDeliveryDate": guaranteed_date.isoformat(),
                    "guaranteedDeliveryDateTime": f"{guaranteed_date.isoformat()}T17:00:00Z",
                    "rateQuoteDetail": {
                        "baseRate": base_rate,
                        "fuelSurcharge": fuel_surcharge,
                        "accessorialCharges": acc_breakdown,
                        "accessorialTotal": acc_total,
                        "total": total_charge,
                        "currency": "USD",
                    },
                    "baseRate": base_rate,
                    "fuelSurcharge": fuel_surcharge,
                    "accessorialCharges": acc_total,
                    "totalCharge": total_charge,
                    "currency": "USD",
                    "expirationDateTime": expiration,
                }
            )

        rate_quotes.sort(key=lambda r: float(r["totalCharge"]))

        qid = ctx.ids.guid()
        quote: Record = {
            "id": qid,
            "quoteId": qid,
            "mode": mode,
            "createdDateTime": isoformat_z(now),
            "expirationDateTime": expiration,
            "originAddress": origin,
            "destinationAddress": dest,
            "lineItems": normalized_items,
            "accessorialServices": accessorial_codes,
            "rateQuotes": rate_quotes,
        }
        ctx.store.collection("quotes").put(quote)

        client_id, warehouse_id, office_id = _infer_scope(ctx, body, origin, dest)
        ctx.store.collection("_acl").put(
            {
                "id": qid,
                "kind": "quote",
                "client_id": client_id,
                "warehouse_id": warehouse_id,
                "office_id": office_id,
                "created_by": auth.user_id,
            }
        )
        return quote

    @app.get("/api/v4/ltl/quotes/rates")
    async def list_ltl_quotes(request: Request) -> Record:
        auth = authenticate(request, ctx)
        acl_col = ctx.store.collection("_acl")
        rows = [q for q in ctx.store.collection("quotes").values() if auth.can_access(acl_col.get(q["id"]))]
        return paginate(request, rows)

    @app.get("/api/v4/ltl/quotes/rates/{quote_id}")
    async def get_ltl_quote(request: Request, quote_id: str) -> Record:
        auth = authenticate(request, ctx)
        quote = ctx.store.collection("quotes").get(quote_id)
        if quote is None:
            raise fail(404, f"Rate quote '{quote_id}' not found.", code="NOT_FOUND")
        acl = ctx.store.collection("_acl").get(quote_id)
        auth.require_access(acl, f"rate quote '{quote_id}'")
        return quote
