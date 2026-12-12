"""Shared wire helpers, auth/RBAC, pagination, geofencing, and webhook signing for Samsara."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import b64url, b64url_decode
from emulators.core.provider import ProviderContext
from emulators.core.store import Collection, Record

DEFAULT_API_KEY = "samsara_api_local"
ORG_ID = 500001
DEFAULT_WEBHOOK_VERSION = "2018-01-01"

WEBHOOK_EVENT_TYPES: tuple[str, ...] = (
    "RouteStopArrival",
    "RouteStopDeparture",
    "RouteStopETA",
    "GeofenceEntry",
    "GeofenceExit",
    "VehicleFault",
    "DriverDutyStatusChanged",
)

VALID_STAT_TYPES: tuple[str, ...] = (
    "gps",
    "obdOdometerMeters",
    "fuelPercents",
    "engineStates",
    "gpsOdometerMeters",
    "faultCodes",
)

VALID_STOP_STATES: tuple[str, ...] = (
    "unassigned",
    "scheduled",
    "enRoute",
    "arrived",
    "departed",
    "completed",
    "skipped",
)

VALID_HOS_STATUSES: tuple[str, ...] = (
    "driving",
    "onDuty",
    "sleeperBed",
    "offDuty",
)

# Deterministic city coordinates for world clients when not linked to a dispatch stop.
CITY_COORDS: dict[str, tuple[float, float]] = {
    "toronto": (43.6476, -79.3802),
    "new york": (40.7484, -73.9857),
    "brooklyn": (40.7033, -73.9903),
    "chicago": (41.8789, -87.6359),
    "london": (51.5145, -0.0803),
    "halifax": (44.6488, -63.5752),
    "calgary": (51.0447, -114.0719),
    "waterloo": (43.4643, -80.5204),
    "boston": (42.3584, -71.0518),
    "denver": (39.7439, -104.9867),
    "austin": (30.2655, -97.7495),
    "boulder": (40.0176, -105.2797),
    "madison": (43.0747, -89.3842),
    "miami": (25.7617, -80.1918),
    "montréal": (45.5023, -73.5715),
    "montreal": (45.5023, -73.5715),
    "portland": (45.5236, -122.6819),
    "ottawa": (45.4196, -75.7024),
    "asheville": (35.5919, -82.5540),
    "los angeles": (34.0983, -118.3267),
    "cleveland": (41.5034, -81.6897),
    "vancouver": (49.2862, -123.1225),
    "columbus": (39.9612, -83.0017),
}


# -- IDs & errors -------------------------------------------------------------


def samsara_id(*parts: object) -> str:
    """Deterministic 15-digit numeric Samsara resource ID derived from stable parts."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).digest()
    num = int.from_bytes(digest[:8], "big") % 899_999_999_999_999
    return str(100_000_000_000_000 + num)


def new_samsara_id(ctx: ProviderContext) -> str:
    """Runtime 15-digit numeric Samsara resource ID."""
    return ctx.ids.digits(15, leading_nonzero=True)


def samsara_error_body(message: str, *, request_id: str | None = None) -> Record:
    """Exact Samsara REST API error envelope."""
    return {"message": message, "requestId": request_id or str(uuid.uuid4())}


def raise_error(status: int, message: str) -> EmulatorError:
    return EmulatorError(status, samsara_error_body(message))


# -- Auth & RBAC --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Principal:
    is_admin: bool
    user_id: str | None = None
    office_id: str | None = None
    depot_id: str | None = None
    tag_id: str | None = None


def authenticate(request: Request, ctx: ProviderContext) -> Principal:
    """Validate Samsara Bearer API token, OAuth 2.0 access token, or control-plane token."""
    token = bearer_token(request)
    if not token:
        raise raise_error(401, "Missing or invalid Authorization header. Expected 'Bearer <token>'.")

    api_key = ctx.setting("API_KEY", DEFAULT_API_KEY)
    if api_key and token == api_key:
        return Principal(is_admin=True)

    grant = ctx.tokens.resolve(token)
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise raise_error(401, "Access token has expired.")
        raise raise_error(401, "Invalid API token.")

    if grant.app_only or not grant.user_id:
        return Principal(is_admin=True)

    person = next(
        (p for p in ctx.world.active_employees if grant.user_id in (p.id, p.email)),
        None,
    )
    if person is None:
        raise raise_error(403, f"User '{grant.user_id}' is not an active organization member.")

    if person.is_admin:
        return Principal(is_admin=True, user_id=person.id, office_id=person.office_id)

    depot = next((d for d in ctx.world.fleet_depots if d.office_id == person.office_id), None)
    depot_id = depot.id if depot else None
    tag_id = samsara_id("tag", depot_id) if depot_id else None
    return Principal(
        is_admin=False,
        user_id=person.id,
        office_id=person.office_id,
        depot_id=depot_id,
        tag_id=tag_id,
    )


def require_admin(principal: Principal, action: str = "perform this operation") -> None:
    if not principal.is_admin:
        raise raise_error(403, f"Insufficient permissions to {action}. Admin or API token required.")


def resource_depot_id(record: Record) -> str | None:
    """Extract the depot ID associated with a stored record (via internal field or externalIds)."""
    depot = record.get("_depotId")
    if isinstance(depot, str) and depot:
        return depot
    ext = record.get("externalIds")
    if isinstance(ext, dict):
        dep = ext.get("depotId") or ext.get("worldDepotId")
        if isinstance(dep, str) and dep:
            return dep
    return None


def resource_tag_ids(record: Record) -> set[str]:
    tags: set[str] = set()
    raw_tags = record.get("tags")
    if isinstance(raw_tags, list):
        for t in raw_tags:
            if isinstance(t, dict) and t.get("id"):
                tags.add(str(t["id"]))
    raw_tag_ids = record.get("tagIds")
    if isinstance(raw_tag_ids, list):
        for tid in raw_tag_ids:
            tags.add(str(tid))
    return tags


def visible_for_principal(principal: Principal, record: Record, *, shared_if_unscoped: bool = False) -> bool:
    if principal.is_admin:
        return True
    depot_id = resource_depot_id(record)
    if depot_id is not None:
        return depot_id == principal.depot_id
    if principal.tag_id and principal.tag_id in resource_tag_ids(record):
        return True
    return shared_if_unscoped


def require_depot_access(
    principal: Principal,
    record: Record,
    *,
    resource_name: str = "resource",
    shared_if_unscoped: bool = False,
) -> None:
    if not visible_for_principal(principal, record, shared_if_unscoped=shared_if_unscoped):
        raise raise_error(
            403,
            f"Forbidden: {resource_name} is outside your assigned office/depot tag scope.",
        )


def strip_internal(record: Record) -> Record:
    """Return a shallow wire copy with internal ``_`` keys omitted."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


# -- Lookup & filtering helpers -----------------------------------------------


def resolve_by_id_or_external(collection: Collection, raw_id: str) -> Record | None:
    """Resolve by Samsara numeric ID or ``externalIdKey:externalIdValue`` syntax."""
    direct = collection.get(raw_id)
    if direct is not None:
        return direct
    if ":" in raw_id:
        ext_key, _, ext_val = raw_id.partition(":")
        if ext_key and ext_val:
            for rec in collection:
                ext = rec.get("externalIds")
                if isinstance(ext, dict) and str(ext.get(ext_key, "")) == ext_val:
                    return rec
    return None


def parse_csv_param(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def parse_limit(raw: str | None, *, default: int = 100, maximum: int = 512) -> int:
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise raise_error(
            400, f"Invalid 'limit' parameter: '{raw}'. Must be an integer 1..{maximum}."
        ) from exc
    if val < 1 or val > maximum:
        raise raise_error(400, f"'limit' must be between 1 and {maximum} (got {val}).")
    return val


def encode_cursor(payload: dict[str, Any]) -> str:
    return b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))


def decode_cursor(token: str) -> dict[str, Any]:
    try:
        data = json.loads(b64url_decode(token).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Cursor payload is not a JSON object.")
        return data
    except Exception as exc:
        raise raise_error(400, f"Invalid pagination cursor '{token}'.") from exc


def paginate_list(
    items: list[Record],
    *,
    limit: int,
    after: str | None,
) -> Record:
    """Standard Samsara cursor pagination over an ordered list of records."""
    start = 0
    if after:
        decoded = decode_cursor(after)
        offset = decoded.get("offset")
        if not isinstance(offset, int) or offset < 0:
            raise raise_error(400, f"Invalid pagination cursor '{after}'.")
        start = offset

    page = items[start : start + limit]
    next_offset = start + len(page)
    has_next = next_offset < len(items)
    end_cursor = encode_cursor({"offset": next_offset}) if has_next else ""
    return {
        "data": page,
        "pagination": {
            "endCursor": end_cursor,
            "hasNextPage": has_next,
        },
    }


def matches_tag_filter(record: Record, tag_ids: set[str]) -> bool:
    if not tag_ids:
        return True
    return bool(resource_tag_ids(record).intersection(tag_ids))


# -- Geo & geofencing ---------------------------------------------------------


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in meters between two WGS-84 coordinates."""
    r = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def point_in_polygon(lat: float, lng: float, vertices: list[dict[str, Any]]) -> bool:
    """Ray-casting point-in-polygon check over ``[{latitude, longitude}, ...]``."""
    n = len(vertices)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        yi = float(vertices[i]["latitude"])
        xi = float(vertices[i]["longitude"])
        yj = float(vertices[j]["latitude"])
        xj = float(vertices[j]["longitude"])
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def point_in_geofence(lat: float, lng: float, geofence: dict[str, Any] | None) -> bool:
    if not isinstance(geofence, dict):
        return False
    circle = geofence.get("circle")
    if isinstance(circle, dict):
        try:
            clat = float(circle["latitude"])
            clng = float(circle["longitude"])
            radius = float(circle["radiusMeters"])
        except (KeyError, TypeError, ValueError):
            return False
        return haversine_meters(lat, lng, clat, clng) <= radius
    polygon = geofence.get("polygon")
    if isinstance(polygon, dict):
        vertices = polygon.get("vertices")
        if isinstance(vertices, list) and len(vertices) >= 3:
            return point_in_polygon(lat, lng, vertices)
    return False


def validate_geofence(geofence: Any) -> dict[str, Any]:
    """Validate Samsara circle or polygon geofence payload."""
    if not isinstance(geofence, dict):
        raise raise_error(400, "'geofence' must be an object containing 'circle' or 'polygon'.")
    circle = geofence.get("circle")
    polygon = geofence.get("polygon")
    if circle is not None:
        if not isinstance(circle, dict):
            raise raise_error(400, "'geofence.circle' must be an object.")
        try:
            clat = float(circle["latitude"])
            clng = float(circle["longitude"])
            radius = float(circle["radiusMeters"])
        except (KeyError, TypeError, ValueError) as exc:
            raise raise_error(
                400, "'geofence.circle' requires numeric 'latitude', 'longitude', and 'radiusMeters'."
            ) from exc
        if not (-90.0 <= clat <= 90.0 and -180.0 <= clng <= 180.0) or radius <= 0:
            raise raise_error(400, "Invalid circle geofence coordinates or radiusMeters.")
        return {"circle": {"latitude": clat, "longitude": clng, "radiusMeters": radius}}
    if polygon is not None:
        if not isinstance(polygon, dict) or not isinstance(polygon.get("vertices"), list):
            raise raise_error(400, "'geofence.polygon' requires a 'vertices' list.")
        verts: list[dict[str, float]] = []
        for v in polygon["vertices"]:
            if not isinstance(v, dict):
                raise raise_error(
                    400, "Each polygon vertex must be an object with 'latitude' and 'longitude'."
                )
            try:
                vlat = float(v["latitude"])
                vlng = float(v["longitude"])
            except (KeyError, TypeError, ValueError) as exc:
                raise raise_error(
                    400, "Polygon vertices require numeric 'latitude' and 'longitude'."
                ) from exc
            if not (-90.0 <= vlat <= 90.0 and -180.0 <= vlng <= 180.0):
                raise raise_error(400, "Polygon vertex coordinates out of range.")
            verts.append({"latitude": vlat, "longitude": vlng})
        if len(verts) < 3:
            raise raise_error(400, "Polygon geofence requires at least 3 vertices.")
        return {"polygon": {"vertices": verts}}
    raise raise_error(400, "'geofence' must define either 'circle' or 'polygon'.")


def estimate_eta_iso(
    now: datetime,
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
    *,
    speed_mph: float | None = None,
) -> str:
    """Compute an ISO-8601Z ETA from distance and vehicle speed (fallback ~27 mph / 12 m/s)."""
    dist_m = haversine_meters(lat1, lng1, lat2, lng2)
    speed_mps = (speed_mph * 0.44704) if (speed_mph and speed_mph > 2.0) else 12.0
    seconds = max(30, round(dist_m / speed_mps)) if dist_m > 50.0 else 0
    return isoformat_z(now + timedelta(seconds=seconds))


# -- Feed & audit log writers -------------------------------------------------


def next_seq(ctx: ProviderContext, name: str) -> int:
    seqs: dict[str, int] = ctx.store.meta.setdefault("sequences", {})
    val = int(seqs.get(name, 0)) + 1
    seqs[name] = val
    return val


def append_location_event(ctx: ProviderContext, vehicle: Record, location: dict[str, Any]) -> Record:
    seq = next_seq(ctx, "location_feed")
    entry: Record = {
        "id": f"loc-{seq:08d}",
        "seq": seq,
        "vehicleId": vehicle["id"],
        "vehicleName": vehicle["name"],
        "_depotId": resource_depot_id(vehicle),
        "tagIds": list(resource_tag_ids(vehicle)),
        "location": copy.deepcopy(location),
    }
    ctx.store["location_feed"].put(entry)
    return entry


def append_route_audit(
    ctx: ProviderContext,
    route: Record,
    operation: str,
    *,
    changes: dict[str, Any] | None = None,
    happened_at: str | None = None,
) -> Record:
    seq = next_seq(ctx, "route_audit")
    entry: Record = {
        "id": f"raud-{seq:08d}",
        "seq": seq,
        "_depotId": resource_depot_id(route),
        "tagIds": list(resource_tag_ids(route)),
        "happenedAtTime": happened_at or isoformat_z(ctx.clock.now()),
        "operation": operation,
        "route": copy.deepcopy(strip_internal(route)),
        "changes": changes or {},
    }
    ctx.store["route_audit_logs"].put(entry)
    return entry


# -- Webhooks & Samsara v1 HMAC-SHA256 signing --------------------------------


def validate_webhook_url(raw_url: Any) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise raise_error(400, "A valid webhook 'url' is required.")
    parsed = urlsplit(raw_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise raise_error(400, f"Invalid webhook URL '{raw_url}'.")
    return raw_url.strip()


def sign_samsara_webhook(secret_key_b64: str, timestamp: str, body: bytes) -> str:
    """Real Samsara webhook signature: ``v1=<hmac_sha256_hex>`` over ``v1:{timestamp}:{body}``."""
    secret_bytes = base64.b64decode(secret_key_b64)
    message = f"v1:{timestamp}:".encode() + body
    digest = hmac.new(secret_bytes, message, hashlib.sha256).hexdigest()
    return f"v1={digest}"


async def emit_webhook(ctx: ProviderContext, event_type: str, data: dict[str, Any]) -> list[Record]:
    """Deliver a Samsara event to all matching webhook subscriptions with v1 HMAC-SHA256 signing."""
    deliveries: list[Record] = []
    now = ctx.clock.now()
    event_ms = int(now.timestamp() * 1000)
    event_time = isoformat_z(now)

    for hook in ctx.store["webhooks"].values():
        subscribed = hook.get("eventTypes") or []
        if subscribed and event_type not in subscribed:
            continue

        payload = {
            "eventId": ctx.ids.guid(),
            "eventMs": event_ms,
            "eventTime": event_time,
            "eventType": event_type,
            "orgId": ORG_ID,
            "webhookId": hook["id"],
            "data": data,
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        extra_headers: dict[str, str] = {}
        for hdr in hook.get("customHeaders") or []:
            if isinstance(hdr, dict) and hdr.get("key"):
                extra_headers[str(hdr["key"])] = str(hdr.get("value", ""))

        secret_b64 = str(hook["secretKey"])

        def _sign(raw_body: bytes, _attempt: int, _secret: str = secret_b64) -> dict[str, str]:
            ts = str(int(ctx.clock.now().timestamp()))
            sig = sign_samsara_webhook(_secret, ts, raw_body)
            return {
                "X-Samsara-Timestamp": ts,
                "X-Samsara-Signature": sig,
            }

        delivery = await ctx.webhooks.deliver(
            hook["url"],
            body,
            headers=extra_headers,
            event_type=event_type,
            sign=_sign,
            metadata={"webhookId": hook["id"], "eventId": payload["eventId"]},
        )
        deliveries.append(delivery)
    return deliveries


async def evaluate_geofences_and_notify(
    ctx: ProviderContext,
    vehicle: Record,
    lat: float,
    lng: float,
    *,
    event_time: str,
) -> tuple[list[Record], list[Record]]:
    """Compare vehicle's new position against all geofences, emitting Entry/Exit webhooks."""
    memberships: dict[str, list[str]] = ctx.store.meta.setdefault("vehicle_geofences", {})
    prev_ids = set(memberships.get(vehicle["id"], []))

    curr_ids: set[str] = set()
    addr_by_id: dict[str, Record] = {}
    for addr in ctx.store["addresses"].values():
        addr_by_id[addr["id"]] = addr
        if point_in_geofence(lat, lng, addr.get("geofence")):
            curr_ids.add(addr["id"])

    entered_ids = sorted(curr_ids - prev_ids)
    exited_ids = sorted(prev_ids - curr_ids)
    memberships[vehicle["id"]] = sorted(curr_ids)

    entered: list[Record] = []
    exited: list[Record] = []
    v_ref = {
        "id": vehicle["id"],
        "name": vehicle["name"],
        "vin": vehicle.get("vin"),
        "externalIds": vehicle.get("externalIds", {}),
    }

    for aid in entered_ids:
        addr = addr_by_id[aid]
        entered.append(strip_internal(addr))
        await emit_webhook(
            ctx,
            "GeofenceEntry",
            {
                "happenedAtTime": event_time,
                "vehicle": v_ref,
                "address": {
                    "id": addr["id"],
                    "name": addr["name"],
                    "formattedAddress": addr.get("formattedAddress", ""),
                    "externalIds": addr.get("externalIds", {}),
                },
                "location": {"latitude": lat, "longitude": lng},
            },
        )

    for aid in exited_ids:
        addr = addr_by_id.get(aid)
        if addr is None:
            continue
        exited.append(strip_internal(addr))
        await emit_webhook(
            ctx,
            "GeofenceExit",
            {
                "happenedAtTime": event_time,
                "vehicle": v_ref,
                "address": {
                    "id": addr["id"],
                    "name": addr["name"],
                    "formattedAddress": addr.get("formattedAddress", ""),
                    "externalIds": addr.get("externalIds", {}),
                },
                "location": {"latitude": lat, "longitude": lng},
            },
        )

    return entered, exited
