"""Shared constants, error formatting, RBAC, geo/ETA math, and webhook helpers for Project44."""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any

from fastapi import Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex
from emulators.world.model import Address, Person

DEFAULT_CLIENT_ID = "p44_client_local"
DEFAULT_CLIENT_SECRET = "p44_secret_local"

VALID_MODES: tuple[str, ...] = ("TL", "LTL", "PARCEL", "OCEAN", "AIR")
VALID_CARRIER_ID_TYPES: tuple[str, ...] = ("SCAC", "DOT_NUMBER", "MC_NUMBER")
VALID_SHIPMENT_ID_TYPES: tuple[str, ...] = (
    "BILL_OF_LADING",
    "PRO",
    "ORDER",
    "CONTAINER_ID",
    "CUSTOMER_REFERENCE",
    "PURCHASE_ORDER",
    "AIR_WAYBILL",
)
VALID_SHIPMENT_STATUSES: tuple[str, ...] = (
    "CREATED",
    "DISPATCHED",
    "IN_TRANSIT",
    "AT_PICKUP",
    "AT_DELIVERY",
    "DELIVERED",
    "EXCEPTION",
    "CANCELLED",
)
VALID_EVENT_TYPES: tuple[str, ...] = (
    "DISPATCHED",
    "ARRIVED_AT_PICKUP",
    "DEPARTED_PICKUP",
    "IN_TRANSIT",
    "POSITION",
    "ARRIVED_AT_DELIVERY",
    "DELIVERED",
    "DELAYED_TRAFFIC",
    "CUSTOMS_HOLD",
)
EVENT_TO_STATUS: dict[str, str] = {
    "DISPATCHED": "DISPATCHED",
    "ARRIVED_AT_PICKUP": "AT_PICKUP",
    "DEPARTED_PICKUP": "IN_TRANSIT",
    "IN_TRANSIT": "IN_TRANSIT",
    "POSITION": "IN_TRANSIT",
    "ARRIVED_AT_DELIVERY": "AT_DELIVERY",
    "DELIVERED": "DELIVERED",
    "DELAYED_TRAFFIC": "EXCEPTION",
    "CUSTOMS_HOLD": "EXCEPTION",
}

VALID_WEBHOOK_EVENTS: tuple[str, ...] = (
    "SHIPMENT_STATUS_UPDATE",
    "SHIPMENT_ETA_UPDATE",
    "SHIPMENT_EXCEPTION",
    "SHIPMENT_DELIVERED",
    "APPOINTMENT_UPDATED",
)

DOCK_DOORS: tuple[str, ...] = tuple(f"DOCK-{i:02d}" for i in range(1, 9))
VALID_APPOINTMENT_STATUSES: tuple[str, ...] = (
    "SCHEDULED",
    "CHECKED_IN",
    "IN_PROGRESS",
    "CHECKED_OUT",
    "COMPLETED",
    "CANCELLED",
)
ACTIVE_APPOINTMENT_STATUSES: frozenset[str] = frozenset({"SCHEDULED", "CHECKED_IN", "IN_PROGRESS"})
APPOINTMENT_TRANSITIONS: dict[str, frozenset[str]] = {
    "SCHEDULED": frozenset({"SCHEDULED", "CHECKED_IN", "CANCELLED"}),
    "CHECKED_IN": frozenset({"CHECKED_IN", "IN_PROGRESS", "CHECKED_OUT", "COMPLETED", "CANCELLED"}),
    "IN_PROGRESS": frozenset({"IN_PROGRESS", "CHECKED_OUT", "COMPLETED", "CANCELLED"}),
    "CHECKED_OUT": frozenset({"CHECKED_OUT", "COMPLETED"}),
    "COMPLETED": frozenset({"COMPLETED"}),
    "CANCELLED": frozenset({"CANCELLED"}),
}

MODE_SPEED_KMH: dict[str, float] = {
    "AIR": 650.0,
    "PARCEL": 75.0,
    "TL": 80.0,
    "LTL": 65.0,
    "OCEAN": 35.0,
}

# Approximate city coordinates for deterministic rate quoting and fallback geocoding.
CITY_COORDS: dict[str, tuple[float, float]] = {
    "toronto": (43.6532, -79.3832),
    "new york": (40.7128, -74.0060),
    "chicago": (41.8781, -87.6298),
    "london": (51.5074, -0.1278),
    "halifax": (44.6488, -63.5752),
    "calgary": (51.0447, -114.0719),
    "waterloo": (43.4643, -80.5204),
    "vancouver": (49.2827, -123.1207),
    "montreal": (45.5017, -73.5673),
    "ottawa": (45.4215, -75.6972),
    "boston": (42.3601, -71.0589),
    "los angeles": (34.0522, -118.2437),
    "san francisco": (37.7749, -122.4194),
    "seattle": (47.6062, -122.3321),
    "dallas": (32.7767, -96.7970),
    "atlanta": (33.7490, -84.3880),
    "miami": (25.7617, -80.1918),
    "denver": (39.7392, -104.9903),
    "austin": (30.2672, -97.7431),
    "philadelphia": (39.9526, -75.1652),
    "detroit": (42.3314, -83.0458),
    "minneapolis": (44.9778, -93.2650),
    "manchester": (53.4808, -2.2426),
}


def p44_error_body(
    status: int,
    code: str,
    message: str,
    *,
    errors: list[dict[str, Any]] | None = None,
    support_reference_id: str | None = None,
) -> Record:
    """Build Project44's standard v4 error envelope."""
    try:
        http_message = HTTPStatus(status).phrase
    except ValueError:
        http_message = "Error"
    error_list = (
        errors
        if errors is not None
        else [
            {
                "severity": "ERROR",
                "message": message,
                "diagnostic": code,
                "source": "SYSTEM",
            }
        ]
    )
    return {
        "httpStatusCode": status,
        "httpMessage": http_message,
        "errorMessage": message,
        "errors": error_list,
        "supportReferenceId": support_reference_id or str(uuid.uuid4()),
    }


def fail(
    status: int,
    message: str,
    *,
    code: str = "INVALID_REQUEST",
    errors: list[dict[str, Any]] | None = None,
) -> EmulatorError:
    """Create a Project44-shaped :class:`EmulatorError`."""
    return EmulatorError(status, p44_error_body(status, code, message, errors=errors))


@dataclass(frozen=True)
class AuthContext:
    """Resolved authentication and RBAC scope for one Project44 request."""

    is_admin: bool
    user_id: str | None
    actor: str
    allowed_client_ids: frozenset[str]
    allowed_office_ids: frozenset[str]
    allowed_warehouse_ids: frozenset[str]

    def require_admin(self, action: str) -> None:
        if not self.is_admin:
            raise fail(
                403,
                f"User '{self.actor}' does not have permission to {action}.",
                code="FORBIDDEN",
            )

    def can_access(self, acl: Record | None) -> bool:
        if self.is_admin:
            return True
        if acl is None:
            return False
        if self.user_id and acl.get("created_by") == self.user_id:
            return True
        if acl.get("client_id") and acl["client_id"] in self.allowed_client_ids:
            return True
        if acl.get("office_id") and acl["office_id"] in self.allowed_office_ids:
            return True
        return bool(acl.get("warehouse_id") and acl["warehouse_id"] in self.allowed_warehouse_ids)

    def require_access(self, acl: Record | None, resource: str = "resource") -> None:
        if not self.can_access(acl):
            raise fail(
                403,
                f"Access denied to {resource} for user '{self.actor}'.",
                code="FORBIDDEN",
            )


def find_employee(ctx: ProviderContext, identifier: str) -> Person | None:
    low = identifier.lower()
    for person in ctx.world.active_employees:
        if person.id.lower() == low or person.email.lower() == low:
            return person
    return None


def default_client_credentials(ctx: ProviderContext) -> tuple[str, str]:
    client_id = ctx.setting("CLIENT_ID", DEFAULT_CLIENT_ID) or DEFAULT_CLIENT_ID
    client_secret = ctx.setting("CLIENT_SECRET", DEFAULT_CLIENT_SECRET) or DEFAULT_CLIENT_SECRET
    return client_id, client_secret


def authenticate(request: Request, ctx: ProviderContext) -> AuthContext:
    """Authenticate via HTTP Basic or OAuth2/control-plane Bearer token and build RBAC scope."""
    basic = basic_credentials(request)
    if basic is not None:
        exp_id, exp_secret = default_client_credentials(ctx)
        user, password = basic
        if user == exp_id and password == exp_secret:
            return AuthContext(
                is_admin=True,
                user_id=None,
                actor=f"basic:{user}",
                allowed_client_ids=frozenset(),
                allowed_office_ids=frozenset(),
                allowed_warehouse_ids=frozenset(),
            )
        raise fail(401, "Invalid HTTP Basic credentials.", code="UNAUTHORIZED")

    token = bearer_token(request)
    if not token:
        raise fail(401, "Missing or invalid Authorization header.", code="UNAUTHORIZED")

    grant = ctx.tokens.resolve(token, "access")
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise fail(401, "Access token has expired.", code="TOKEN_EXPIRED")
        raise fail(401, "Invalid or revoked access token.", code="UNAUTHORIZED")

    if grant.app_only or not grant.user_id:
        return AuthContext(
            is_admin=True,
            user_id=None,
            actor=f"app:{grant.client_id}",
            allowed_client_ids=frozenset(),
            allowed_office_ids=frozenset(),
            allowed_warehouse_ids=frozenset(),
        )

    person = find_employee(ctx, grant.user_id)
    if person is None:
        raise fail(403, "Token principal is not an active employee.", code="FORBIDDEN")

    if person.is_admin:
        return AuthContext(
            is_admin=True,
            user_id=person.id,
            actor=person.email,
            allowed_client_ids=frozenset(),
            allowed_office_ids=frozenset(),
            allowed_warehouse_ids=frozenset(),
        )

    office_ids = frozenset({person.office_id}) if person.office_id else frozenset()
    warehouse_ids = frozenset(wh.id for wh in ctx.world.warehouses if wh.office_id in office_ids)
    client_ids = frozenset(c.id for c in ctx.world.clients if c.owner_id == person.id)
    return AuthContext(
        is_admin=False,
        user_id=person.id,
        actor=person.email,
        allowed_client_ids=client_ids,
        allowed_office_ids=office_ids,
        allowed_warehouse_ids=warehouse_ids,
    )


def paginate(request: Request, items: list[Record]) -> Record:
    """Apply Project44 0-based page/size pagination (`size` 1..100, default 25)."""
    q = request.query_params
    try:
        page = int(q.get("page", "0"))
        size = int(q.get("size", "25"))
    except ValueError as exc:
        raise fail(400, "Pagination parameters 'page' and 'size' must be integers.") from exc
    if page < 0:
        raise fail(400, "'page' must be >= 0.")
    if size < 1 or size > 100:
        raise fail(400, "'size' must be between 1 and 100.")
    total = len(items)
    start = page * size
    page_items = items[start : start + size]
    return {
        "results": page_items,
        "totalCount": total,
        "page": page,
        "size": size,
        "hasMore": (start + len(page_items)) < total,
    }


def address_to_p44(addr: Address) -> Record:
    return {
        "postalCode": addr.postal_code,
        "addressLines": [addr.street],
        "city": addr.city,
        "state": addr.state,
        "country": addr.country_code,
    }


def coords_for_address(addr: dict[str, Any] | None) -> tuple[float, float]:
    """Resolve deterministic lat/lng coordinates from a Project44 address dict."""
    if not isinstance(addr, dict):
        return (40.7128, -74.0060)
    city = str(addr.get("city") or "").strip().lower()
    if city in CITY_COORDS:
        return CITY_COORDS[city]
    state = str(addr.get("state") or "").strip().upper()
    state_defaults: dict[str, tuple[float, float]] = {
        "ON": (43.6532, -79.3832),
        "QC": (45.5017, -73.5673),
        "NS": (44.6488, -63.5752),
        "AB": (51.0447, -114.0719),
        "BC": (49.2827, -123.1207),
        "NY": (40.7128, -74.0060),
        "IL": (41.8781, -87.6298),
        "CA": (34.0522, -118.2437),
        "TX": (32.7767, -96.7970),
        "MA": (42.3601, -71.0589),
        "WA": (47.6062, -122.3321),
        "GA": (33.7490, -84.3880),
        "FL": (25.7617, -80.1918),
        "CO": (39.7392, -104.9903),
        "PA": (39.9526, -75.1652),
        "ENG": (51.5074, -0.1278),
    }
    if state in state_defaults:
        return state_defaults[state]
    # Deterministic hash fallback inside continental NA bounds.
    seed_text = f"{city}:{state}:{addr.get('postalCode', '')}"
    h = sum(ord(ch) * (i + 1) for i, ch in enumerate(seed_text))
    lat = round(33.0 + (h % 1400) / 100.0, 4)
    lng = round(-118.0 + ((h // 7) % 4400) / 100.0, 4)
    return (lat, lng)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 coordinates."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a))), 2)


def delay_risk_for_minutes(delay_minutes: int) -> str:
    """Classify ETA lateness into Project44 delay risk buckets."""
    if delay_minutes > 120:
        return "LATE"
    if delay_minutes >= 30:
        return "AT_RISK"
    return "ON_TIME"


def destination_stop(shipment: Record) -> Record | None:
    stops = shipment.get("shipmentStops") or []
    if not stops:
        return None
    for stop in reversed(stops):
        if str(stop.get("stopType", "")).upper() == "DESTINATION":
            return stop
    return stops[-1]


def stop_coords(stop: Record | None) -> tuple[float, float] | None:
    if not isinstance(stop, dict):
        return None
    loc = stop.get("location")
    if not isinstance(loc, dict):
        return None
    geo = loc.get("geoCoordinates")
    if isinstance(geo, dict) and geo.get("latitude") is not None and geo.get("longitude") is not None:
        return (float(geo["latitude"]), float(geo["longitude"]))
    if isinstance(loc.get("address"), dict):
        return coords_for_address(loc["address"])
    return None


def compute_predicted_eta(
    shipment: Record,
    *,
    now: datetime,
    current_coords: tuple[float, float] | None = None,
    extra_delay_minutes: int = 0,
    event_type: str | None = None,
) -> Record:
    """Recalculate predicted ETA, remaining distance, delay minutes, and delay risk."""
    dest = destination_stop(shipment)
    dest_stop_num = int(dest.get("stopNumber", 2)) if dest else 2
    prev_eta = shipment.get("predictedEta") or {}

    window = (dest or {}).get("appointmentWindow") or {}
    scheduled_raw = (
        window.get("endDateTime") or window.get("startDateTime") or prev_eta.get("scheduledArrivalDateTime")
    )
    scheduled_dt = parse_instant(str(scheduled_raw)) if scheduled_raw else now + timedelta(days=2)

    mode = str(shipment.get("mode") or "LTL").upper()
    speed_kmh = MODE_SPEED_KMH.get(mode, 65.0)
    dest_xy = stop_coords(dest)

    if event_type == "DELIVERED" or shipment.get("status") == "DELIVERED":
        eta_dt = now
        dist_km = 0.0
    elif event_type in ("DELAYED_TRAFFIC", "CUSTOMS_HOLD") or extra_delay_minutes > 0:
        base_raw = prev_eta.get("estimatedArrivalDateTime")
        base_dt = parse_instant(str(base_raw)) if base_raw else scheduled_dt
        if base_dt < now:
            base_dt = now + timedelta(hours=2)
        eta_dt = base_dt + timedelta(minutes=extra_delay_minutes)
        if current_coords and dest_xy:
            dist_km = haversine_km(current_coords[0], current_coords[1], dest_xy[0], dest_xy[1])
        else:
            dist_km = float(prev_eta.get("distanceRemainingKm") or 0.0)
    elif event_type == "ARRIVED_AT_DELIVERY":
        eta_dt = now
        dist_km = 0.0
    elif current_coords and dest_xy:
        dist_km = haversine_km(current_coords[0], current_coords[1], dest_xy[0], dest_xy[1])
        travel_hours = max(0.25, dist_km / speed_kmh) if dist_km > 0.5 else 0.0
        eta_dt = now + timedelta(hours=travel_hours)
    else:
        origin_xy = stop_coords((shipment.get("shipmentStops") or [None])[0])
        if origin_xy and dest_xy:
            dist_km = haversine_km(origin_xy[0], origin_xy[1], dest_xy[0], dest_xy[1])
        else:
            dist_km = float(prev_eta.get("distanceRemainingKm") or 0.0)
        eta_dt = scheduled_dt

    delta_minutes = max(0, int((eta_dt - scheduled_dt).total_seconds() // 60))
    risk = delay_risk_for_minutes(delta_minutes)
    if event_type in ("DELAYED_TRAFFIC", "CUSTOMS_HOLD") and risk == "ON_TIME":
        risk = "AT_RISK"

    return {
        "estimatedArrivalDateTime": isoformat_z(eta_dt),
        "scheduledArrivalDateTime": isoformat_z(scheduled_dt),
        "delayRisk": risk,
        "delayMinutes": delta_minutes,
        "distanceRemainingKm": round(dist_km, 2),
        "lastCalculatedDateTime": isoformat_z(now),
        "stopNumber": dest_stop_num,
    }


async def emit_webhook(
    ctx: ProviderContext,
    event_type: str,
    data: Record,
    *,
    shipment_id: str | None = None,
    appointment_id: str | None = None,
) -> None:
    """Deliver HMAC-SHA256 signed Project44 webhook events to all matching active subscriptions."""
    hooks = [
        h
        for h in ctx.store.collection("webhooks")
        if h.get("active", True) and event_type in (h.get("eventTypes") or [])
    ]
    if not hooks:
        return

    payload: Record = {
        "eventId": ctx.ids.guid(),
        "eventType": event_type,
        "timestamp": isoformat_z(ctx.clock.now()),
        "data": data,
    }
    if shipment_id is not None:
        payload["shipmentId"] = shipment_id
    if appointment_id is not None:
        payload["appointmentId"] = appointment_id

    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    for hook in hooks:
        delivery_id = ctx.ids.guid()
        headers = {
            "X-P44-Event-Type": event_type,
            "X-P44-Delivery-Id": delivery_id,
        }
        secret = hook.get("secret")
        if secret:
            headers["X-P44-Signature"] = hmac_sha256_hex(str(secret), body)
        await ctx.webhooks.deliver(
            str(hook["url"]),
            body,
            headers=headers,
            event_type=event_type,
            metadata={"webhookId": hook["id"], "deliveryId": delivery_id},
        )
