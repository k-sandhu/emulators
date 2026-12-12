"""Shared wire types, auth/RBAC, geo-routing, containers, and webhooks for Onfleet."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from fastapi import Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.ids import BASE62, stable_hash
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record

DEFAULT_API_KEY = "onfleet_test_key_local"

STATE_UNASSIGNED = 0
STATE_ASSIGNED = 1
STATE_ACTIVE = 2
STATE_COMPLETED = 3

VALID_TASK_STATES = {STATE_UNASSIGNED, STATE_ASSIGNED, STATE_ACTIVE, STATE_COMPLETED}
VEHICLE_TYPES = ("CAR", "TRUCK", "MOTORCYCLE", "BICYCLE")
ROUTE_PLAN_STATES = ("pending", "in_progress", "completed")

VEHICLE_SPEED_MPS: dict[str, float] = {
    "CAR": 11.0,
    "TRUCK": 9.0,
    "MOTORCYCLE": 12.5,
    "BICYCLE": 4.5,
}

# Real Onfleet API v2 webhook trigger IDs.
TRIGGERS: dict[int, str] = {
    0: "taskStarted",
    1: "taskEta",
    2: "taskArrival",
    3: "taskCompleted",
    4: "taskFailed",
    5: "workerDuty",
    6: "taskCreated",
    7: "taskUpdated",
    8: "taskDeleted",
    9: "taskAssigned",
    10: "taskUnassigned",
    11: "predictedTaskDelay",
    12: "taskDelayed",
    13: "taskCloned",
    14: "workerCreated",
    15: "workerDeleted",
    16: "autoDispatchJobCompleted",
    17: "smsRecipientResponseMissed",
    29: "routePlanCreated",
    30: "routePlanStarted",
    31: "routePlanCompleted",
    32: "routePlanUpdated",
}

STATUS_ERROR_NUM: dict[int, int] = {
    400: 1000,
    401: 1102,
    403: 1107,
    404: 1402,
    409: 1403,
    412: 1004,
    422: 1000,
    429: 2300,
    500: 2500,
    502: 2502,
    503: 2503,
    504: 2504,
}

# GeoJSON [longitude, latitude] coordinates for world offices and client cities.
CITY_COORDS: dict[str, list[float]] = {
    "toronto": [-79.3802, 43.6476],
    "new york": [-73.9857, 40.7484],
    "brooklyn": [-73.9903, 40.7033],
    "chicago": [-87.6359, 41.8789],
    "london": [-0.0803, 51.5145],
    "halifax": [-63.5752, 44.6488],
    "calgary": [-114.0719, 51.0447],
    "waterloo": [-80.5204, 43.4643],
    "boston": [-71.0518, 42.3584],
    "denver": [-104.9867, 39.7439],
    "austin": [-97.7495, 30.2655],
    "boulder": [-105.2797, 40.0176],
    "madison": [-89.3842, 43.0747],
    "miami": [-80.1918, 25.7617],
    "montréal": [-73.5715, 45.5023],
    "montreal": [-73.5715, 45.5023],
    "portland": [-122.6819, 45.5236],
    "ottawa": [-75.7024, 45.4196],
    "asheville": [-82.5540, 35.5919],
    "los angeles": [-118.3267, 34.0983],
    "cleveland": [-81.6897, 41.5034],
    "vancouver": [-123.1225, 49.2862],
    "columbus": [-83.0017, 39.9612],
}

OFFICE_TEAM_META: dict[str, tuple[str, str]] = {
    "toronto": ("Toronto Metro Fleet", "America/Toronto"),
    "new_york": ("New York Dispatch", "America/New_York"),
    "chicago": ("Chicago Freight", "America/Chicago"),
    "london": ("London Courier Ops", "Europe/London"),
}


# -- IDs & timestamps ---------------------------------------------------------


def onfleet_id_from(*parts: object) -> str:
    """Deterministic 24-character alphanumeric ID derived from stable parts."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).digest()
    num = int.from_bytes(digest, "big")
    chars: list[str] = []
    base = len(BASE62)
    for _ in range(24):
        num, rem = divmod(num, base)
        chars.append(BASE62[rem])
    return "".join(chars)


def new_onfleet_id(ctx: ProviderContext) -> str:
    return ctx.ids.base62(24)


def short_id_from(*parts: object) -> str:
    return stable_hash(*parts, length=8)


def new_short_id(ctx: ProviderContext) -> str:
    return ctx.ids.hex(8)


def now_ms(ctx: ProviderContext) -> int:
    return int(ctx.clock.now().timestamp() * 1000)


def dt_to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


# -- Errors -------------------------------------------------------------------


def onfleet_error_body(
    status: int,
    code: str | int,
    message: str,
    *,
    cause: str | None = None,
    error_num: int | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Exact Onfleet API v2 error envelope."""
    num = error_num if error_num is not None else STATUS_ERROR_NUM.get(status, 2500)
    return {
        "code": code,
        "message": {
            "error": num,
            "message": message,
            "cause": cause if cause is not None else message,
            "request": request_id or str(uuid.uuid4()),
        },
    }


def raise_error(
    status: int,
    code: str | int,
    message: str,
    *,
    cause: str | None = None,
    error_num: int | None = None,
) -> EmulatorError:
    return EmulatorError(
        status,
        onfleet_error_body(status, code, message, cause=cause, error_num=error_num),
    )


# -- Geo & routing math -------------------------------------------------------


def haversine_meters(loc1: list[float], loc2: list[float]) -> float:
    """Great-circle distance in meters between GeoJSON ``[lng, lat]`` points."""
    lng1, lat1 = float(loc1[0]), float(loc1[1])
    lng2, lat2 = float(loc2[0]), float(loc2[1])
    r = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def estimate_travel_seconds(distance_m: float, vehicle_type: str = "CAR") -> int:
    speed = VEHICLE_SPEED_MPS.get(vehicle_type.upper(), 11.0)
    if distance_m <= 1.0:
        return 0
    return max(60, round(distance_m / speed))


def route_distance(
    origin: list[float], coords: list[list[float]], *, return_to_origin: bool = False
) -> float:
    if not coords:
        return 0.0
    total = haversine_meters(origin, coords[0])
    for i in range(len(coords) - 1):
        total += haversine_meters(coords[i], coords[i + 1])
    if return_to_origin:
        total += haversine_meters(coords[-1], origin)
    return total


def optimize_route_stops(
    origin: list[float],
    stops: list[tuple[str, list[float]]],
    *,
    return_to_origin: bool = False,
) -> list[tuple[str, list[float]]]:
    """Nearest-neighbor construction followed by 2-opt local improvement over haversine distance."""
    if len(stops) <= 1:
        return list(stops)

    remaining = list(stops)
    ordered: list[tuple[str, list[float]]] = []
    current = origin
    while remaining:
        best_idx = min(range(len(remaining)), key=lambda i: haversine_meters(current, remaining[i][1]))
        chosen = remaining.pop(best_idx)
        ordered.append(chosen)
        current = chosen[1]

    # 2-opt refinement until no improving swap exists.
    n = len(ordered)
    if n >= 3:
        best_dist = route_distance(origin, [s[1] for s in ordered], return_to_origin=return_to_origin)
        improved = True
        iterations = 0
        while improved and iterations < 100:
            improved = False
            iterations += 1
            for i in range(n - 1):
                for j in range(i + 1, n):
                    candidate = ordered[:i] + list(reversed(ordered[i : j + 1])) + ordered[j + 1 :]
                    cand_dist = route_distance(
                        origin, [s[1] for s in candidate], return_to_origin=return_to_origin
                    )
                    if cand_dist + 1e-6 < best_dist:
                        ordered = candidate
                        best_dist = cand_dist
                        improved = True
                        break
                if improved:
                    break
    return ordered


def city_coords_with_offset(city: str, *seed_parts: object, spread: float = 0.025) -> list[float]:
    """Deterministic city-local GeoJSON ``[lng, lat]`` coordinate."""
    base = CITY_COORDS.get(city.strip().lower(), CITY_COORDS["toronto"])
    h = int(stable_hash("coord", city, *seed_parts, length=12), 16)
    dlng = (((h & 0xFFFFFF) / 0xFFFFFF) - 0.5) * 2.0 * spread
    dlat = ((((h >> 24) & 0xFFFFFF) / 0xFFFFFF) - 0.5) * 2.0 * spread
    return [round(base[0] + dlng, 6), round(base[1] + dlat, 6)]


def parse_street_address(
    street_line: str,
    city: str = "",
    state: str = "",
    postal_code: str = "",
    country: str = "",
) -> dict[str, Any]:
    """Split a world street line into Onfleet structured address fields."""
    apartment = ""
    main = street_line.strip()
    if "," in main:
        main, apartment = [p.strip() for p in main.split(",", 1)]
    parts = main.split(" ", 1)
    if len(parts) == 2 and any(ch.isdigit() for ch in parts[0]):
        number, street = parts[0], parts[1]
    else:
        number, street = "", main
    return {
        "apartment": apartment,
        "state": state,
        "postalCode": postal_code,
        "country": country,
        "city": city,
        "street": street,
        "number": number,
    }


def validate_location(loc: Any) -> list[float]:
    if (
        not isinstance(loc, list)
        or len(loc) != 2
        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in loc)
    ):
        raise raise_error(400, "InvalidArgument", "Location must be a [longitude, latitude] numeric array.")
    lng, lat = float(loc[0]), float(loc[1])
    if not (-180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
        raise raise_error(400, "InvalidArgument", "Location coordinates out of bounds.")
    return [round(lng, 6), round(lat, 6)]


# -- Auth & RBAC --------------------------------------------------------------


@dataclass
class AuthContext:
    is_super: bool
    key_label: str
    principal_id: str
    admin_id: str | None
    team_ids: set[str] | None  # None means unrestricted (super admin)

    def can_access_team(self, team_id: str) -> bool:
        return self.is_super or (self.team_ids is not None and team_id in self.team_ids)


def authenticate(request: Request, ctx: ProviderContext) -> AuthContext:
    expected_key = ctx.setting("API_KEY", DEFAULT_API_KEY) or DEFAULT_API_KEY
    basic = basic_credentials(request)
    if basic is not None:
        username, password = basic
        if username == expected_key and password == "":
            org_id = ctx.store.meta["org_id"]
            return AuthContext(
                is_super=True,
                key_label=username,
                principal_id=org_id,
                admin_id=None,
                team_ids=None,
            )
        raise raise_error(
            401,
            "InvalidAPIKey",
            "The API key provided is invalid.",
            error_num=1102,
        )

    token = bearer_token(request)
    if token is not None:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            raise raise_error(
                401,
                "InvalidAPIKey",
                "Access token is invalid or has expired.",
                error_num=1102,
            )
        org_id = ctx.store.meta["org_id"]
        if grant.app_only:
            return AuthContext(
                is_super=True,
                key_label=token,
                principal_id=org_id,
                admin_id=None,
                team_ids=None,
            )
        person = None
        for emp in ctx.world.active_employees:
            if grant.user_id in (emp.id, emp.email):
                person = emp
                break
        if person is None:
            raise raise_error(403, "Forbidden", "Authenticated user is not an active organization member.")

        admin_map = ctx.store["_admin_users"].get(person.id)
        admin_id = admin_map["admin_id"] if admin_map else None
        admin_rec = ctx.store["admins"].get(admin_id) if admin_id else None

        if person.is_admin or (admin_rec is not None and admin_rec.get("type") == "super"):
            return AuthContext(
                is_super=True,
                key_label=token,
                principal_id=person.id,
                admin_id=admin_id,
                team_ids=None,
            )

        # Standard dispatcher: collect assigned teams (from teams.managers and admin_rec.teams).
        assigned: set[str] = set()
        if admin_rec is not None:
            assigned.update(admin_rec.get("teams", []))
            for team in ctx.store["teams"]:
                if admin_id in team.get("managers", []):
                    assigned.add(team["id"])
        return AuthContext(
            is_super=False,
            key_label=token,
            principal_id=person.id,
            admin_id=admin_id,
            team_ids=assigned,
        )

    raise raise_error(
        401,
        "Unauthorized",
        "Missing authentication credentials. Provide HTTP Basic API key or Bearer token.",
        error_num=1102,
    )


def require_super(auth: AuthContext, action_desc: str = "this operation") -> None:
    if not auth.is_super:
        raise raise_error(
            403,
            "Forbidden",
            f"Organization administrator privileges are required for {action_desc}.",
        )


def require_team_access(auth: AuthContext, team_id: str) -> None:
    if not auth.can_access_team(team_id):
        raise raise_error(
            403,
            "Forbidden",
            f"Dispatcher does not have permission to access team '{team_id}'.",
        )


def require_worker_access(auth: AuthContext, worker: Record) -> None:
    if auth.is_super:
        return
    worker_teams = set(worker.get("teams", []))
    if not auth.team_ids or not worker_teams.intersection(auth.team_ids):
        raise raise_error(
            403,
            "Forbidden",
            f"Dispatcher does not have permission to access worker '{worker['id']}'.",
        )


def task_team_ids(ctx: ProviderContext, task: Record) -> set[str]:
    container = task.get("container") or {}
    ctype = container.get("type")
    if ctype == "TEAM" and container.get("team"):
        return {container["team"]}
    if ctype == "WORKER" and container.get("worker"):
        worker = ctx.store["workers"].get(container["worker"])
        if worker:
            return set(worker.get("teams", []))
    if task.get("worker"):
        worker = ctx.store["workers"].get(task["worker"])
        if worker:
            return set(worker.get("teams", []))
    return set()


def require_task_access(auth: AuthContext, ctx: ProviderContext, task: Record) -> None:
    if auth.is_super:
        return
    teams = task_team_ids(ctx, task)
    if not auth.team_ids or not teams.intersection(auth.team_ids):
        raise raise_error(
            403,
            "Forbidden",
            f"Dispatcher does not have permission to access task '{task['id']}'.",
        )


def require_route_plan_access(auth: AuthContext, ctx: ProviderContext, plan: Record) -> None:
    if auth.is_super:
        return
    plan_teams: set[str] = set()
    if plan.get("team"):
        plan_teams.add(plan["team"])
    if plan.get("worker"):
        worker = ctx.store["workers"].get(plan["worker"])
        if worker:
            plan_teams.update(worker.get("teams", []))
    if not auth.team_ids or not plan_teams.intersection(auth.team_ids):
        raise raise_error(
            403,
            "Forbidden",
            f"Dispatcher does not have permission to access route plan '{plan['id']}'.",
        )


# -- Webhooks -----------------------------------------------------------------


def sign_webhook(secret_hex: str, payload: bytes) -> str:
    """Real Onfleet HMAC-SHA512 hex digest keyed with hex-decoded webhook secret."""
    key_bytes = bytes.fromhex(secret_hex)
    return hmac.new(key_bytes, payload, hashlib.sha512).hexdigest()


async def verify_webhook_url(ctx: ProviderContext, url: str) -> None:
    """Real Onfleet GET ?check=<challenge> webhook verification handshake."""
    challenge = ctx.ids.hex(32)
    sep = "&" if "?" in url else "?"
    check_url = f"{url}{sep}check={challenge}"
    try:
        resp = await ctx.webhooks.request("GET", check_url)
    except httpx.HTTPError as exc:
        raise raise_error(
            400,
            "InvalidArgument",
            f"Webhook URL validation request failed: {exc}",
        ) from exc
    if resp.status_code != 200 or resp.text.strip() != challenge:
        raise raise_error(
            400,
            "InvalidArgument",
            "Webhook URL failed validation handshake: expected HTTP 200 with exact check token.",
        )


async def emit_webhook(
    ctx: ProviderContext,
    trigger_id: int,
    data: dict[str, Any],
    *,
    task_id: str | None = None,
    worker_id: str | None = None,
    admin_id: str | None = None,
    action_type: str = "API",
    hooks_filter: list[Record] | None = None,
) -> None:
    trigger_name = TRIGGERS.get(trigger_id)
    if trigger_name is None:
        return
    hooks = (
        hooks_filter
        if hooks_filter is not None
        else [h for h in ctx.store["webhooks"] if h.get("trigger") == trigger_id and h.get("isEnabled", True)]
    )
    if not hooks:
        return

    payload_obj: dict[str, Any] = {
        "taskId": task_id,
        "workerId": worker_id,
        "adminId": admin_id,
        "data": data,
        "actionContext": {"type": action_type, "id": admin_id or ctx.store.meta["org_id"]},
        "triggerId": trigger_id,
        "triggerName": trigger_name,
        "time": now_ms(ctx),
    }
    body = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    secret_hex = ctx.store.meta["webhook_secret"]
    signature = sign_webhook(secret_hex, body)

    for hook in hooks:
        hook["count"] = int(hook.get("count", 0)) + 1
        await ctx.webhooks.deliver(
            hook["url"],
            body,
            headers={"X-Onfleet-Signature": signature},
            event_type=trigger_name,
            metadata={"triggerId": trigger_id, "webhookId": hook["id"]},
        )


# -- Containers & Task Helpers ------------------------------------------------


def container_key(ctype: str, cid: str) -> str:
    return f"{ctype}:{cid}"


def normalize_container_type(ctype: str) -> str:
    mapping = {
        "organizations": "organizations",
        "organization": "organizations",
        "ORGANIZATION": "organizations",
        "teams": "teams",
        "team": "teams",
        "TEAM": "teams",
        "workers": "workers",
        "worker": "workers",
        "WORKER": "workers",
    }
    norm = mapping.get(ctype)
    if norm is None:
        raise raise_error(
            400,
            "InvalidArgument",
            f"Invalid container type '{ctype}'. Expected organizations, teams, or workers.",
        )
    return norm


def ensure_container(ctx: ProviderContext, ctype: str, cid: str) -> Record:
    ctype = normalize_container_type(ctype)
    key = container_key(ctype, cid)
    existing = ctx.store["containers"].get(key)
    if existing is not None:
        return existing

    org_id = ctx.store.meta["org_id"]
    now = now_ms(ctx)
    if ctype == "organizations":
        if cid != org_id:
            raise raise_error(404, "ResourceNotFound", f"Organization '{cid}' not found.")
        rec: Record = {
            "id": key,
            "entityId": cid,
            "timeCreated": now,
            "timeLastModified": now,
            "organization": org_id,
            "type": "ORGANIZATION",
            "tasks": [],
        }
    elif ctype == "teams":
        if ctx.store["teams"].get(cid) is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{cid}' not found.")
        rec = {
            "id": key,
            "entityId": cid,
            "timeCreated": now,
            "timeLastModified": now,
            "organization": org_id,
            "type": "TEAM",
            "team": cid,
            "tasks": [],
        }
    else:
        worker = ctx.store["workers"].get(cid)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{cid}' not found.")
        rec = {
            "id": key,
            "entityId": cid,
            "timeCreated": now,
            "timeLastModified": now,
            "organization": org_id,
            "type": "WORKER",
            "worker": cid,
            "activeTask": worker.get("activeTask"),
            "tasks": list(worker.get("tasks", [])),
        }
    return ctx.store["containers"].put(rec)


def render_container(ctx: ProviderContext, container: Record) -> Record:
    out: Record = {
        "id": container["entityId"],
        "timeCreated": container["timeCreated"],
        "timeLastModified": container["timeLastModified"],
        "organization": container["organization"],
        "type": container["type"],
        "tasks": list(container["tasks"]),
    }
    if container["type"] == "WORKER":
        worker = ctx.store["workers"].get(container["entityId"])
        out["worker"] = container["entityId"]
        out["activeTask"] = worker.get("activeTask") if worker else None
    elif container["type"] == "TEAM":
        out["team"] = container["entityId"]
    return out


def task_container_ref(ctype: str, cid: str) -> dict[str, str]:
    ctype = normalize_container_type(ctype)
    if ctype == "workers":
        return {"type": "WORKER", "worker": cid}
    if ctype == "teams":
        return {"type": "TEAM", "team": cid}
    return {"type": "ORGANIZATION", "organization": cid}


def container_key_from_task(ctx: ProviderContext, task: Record) -> str:
    ref = task.get("container") or {}
    t = ref.get("type")
    if t == "WORKER" and ref.get("worker"):
        return container_key("workers", ref["worker"])
    if t == "TEAM" and ref.get("team"):
        return container_key("teams", ref["team"])
    return container_key("organizations", ref.get("organization") or ctx.store.meta["org_id"])


def detach_task_from_container(ctx: ProviderContext, task: Record) -> str | None:
    """Remove ``task`` from its current container (and worker tasks list). Returns previous worker id."""
    prev_worker: str | None = task.get("worker")
    prev_key = container_key_from_task(ctx, task)
    prev_cont = ctx.store["containers"].get(prev_key)
    if prev_cont is not None and task["id"] in prev_cont["tasks"]:
        prev_cont["tasks"].remove(task["id"])
        prev_cont["timeLastModified"] = now_ms(ctx)
    if prev_worker:
        worker = ctx.store["workers"].get(prev_worker)
        if worker is not None and task["id"] in worker["tasks"]:
            worker["tasks"].remove(task["id"])
            worker["timeLastModified"] = now_ms(ctx)
    return prev_worker


async def place_task_in_container(
    ctx: ProviderContext,
    task: Record,
    target_type: str,
    target_id: str,
    *,
    index: int | None = None,
    emit_events: bool = True,
) -> None:
    """Atomically move ``task`` into ``target_type/target_id`` and emit assignment webhooks."""
    if task["state"] in (STATE_ACTIVE, STATE_COMPLETED):
        raise raise_error(
            412,
            "PreconditionFailed",
            f"Task '{task['id']}' is active or completed and cannot be reassigned.",
        )

    target_type = normalize_container_type(target_type)
    target_cont = ensure_container(ctx, target_type, target_id)
    now = now_ms(ctx)

    prev_worker = detach_task_from_container(ctx, task)

    tasks_list: list[str] = target_cont["tasks"]
    if task["id"] in tasks_list:
        tasks_list.remove(task["id"])
    if index is None or index < 0 or index >= len(tasks_list):
        tasks_list.append(task["id"])
    else:
        tasks_list.insert(index, task["id"])
    target_cont["timeLastModified"] = now

    new_worker_id: str | None = target_id if target_type == "workers" else None
    if new_worker_id is not None:
        worker = ctx.store["workers"].get(new_worker_id)
        assert worker is not None
        worker["tasks"] = list(target_cont["tasks"])
        worker["timeLastModified"] = now
        task["worker"] = new_worker_id
        task["state"] = STATE_ASSIGNED
        task["container"] = task_container_ref("workers", new_worker_id)
    else:
        task["worker"] = None
        task["state"] = STATE_UNASSIGNED
        task["container"] = task_container_ref(target_type, target_id)
    task["timeLastModified"] = now

    if emit_events:
        if prev_worker and prev_worker != new_worker_id:
            await emit_webhook(
                ctx,
                10,
                {"task": task},
                task_id=task["id"],
                worker_id=prev_worker,
            )
        if new_worker_id and new_worker_id != prev_worker:
            await emit_webhook(
                ctx,
                9,
                {"task": task},
                task_id=task["id"],
                worker_id=new_worker_id,
            )


def render_task(request: Request | None, task: Record) -> Record:
    """Return task dict with ``trackingURL`` formatted for the current request base."""
    out = dict(task)
    if request is not None:
        out["trackingURL"] = f"{external_base(request)}/track/{task['shortId']}"
    return out


def recompute_route_plan_metrics(ctx: ProviderContext, plan: Record) -> Record:
    """Recompute ``taskStates``, ``totalDistanceMeters``, ``totalDurationSeconds``, and ``state``."""
    task_ids: list[str] = plan.get("tasks", [])
    states: list[int] = []
    coords: list[list[float]] = []
    service_seconds = 0
    for tid in task_ids:
        task = ctx.store["tasks"].get(tid)
        if task is None:
            continue
        states.append(int(task["state"]))
        dest = task.get("destination") or {}
        if dest.get("location"):
            coords.append(dest["location"])
        service_seconds += int(task.get("serviceTime") or 0)

    origin: list[float] | None = None
    if plan.get("worker"):
        w = ctx.store["workers"].get(plan["worker"])
        if w and w.get("location"):
            origin = w["location"]
    if origin is None and plan.get("team"):
        t = ctx.store["teams"].get(plan["team"])
        if t and t.get("hub"):
            h = ctx.store["hubs"].get(t["hub"])
            if h and h.get("location"):
                origin = h["location"]
    if origin is None and coords:
        origin = coords[0]

    total_dist = 0.0
    if origin is not None and coords:
        total_dist = route_distance(origin, coords, return_to_origin=False)
    vehicle_type = plan.get("vehicleType") or "CAR"
    travel_s = estimate_travel_seconds(total_dist, vehicle_type) if total_dist > 0 else 0

    plan["taskStates"] = states
    plan["totalDistanceMeters"] = round(total_dist, 1)
    plan["totalDurationSeconds"] = travel_s + service_seconds
    if states:
        if all(s == STATE_COMPLETED for s in states):
            plan["state"] = "completed"
        elif any(s == STATE_ACTIVE for s in states) or any(s == STATE_COMPLETED for s in states):
            plan["state"] = "in_progress"
        else:
            plan["state"] = "pending"
    return plan


async def sync_route_plans_for_task(ctx: ProviderContext, task_id: str) -> None:
    """Update route plan states when a member task starts/completes/fails."""
    for plan in ctx.store["route_plans"]:
        if task_id not in plan.get("tasks", []):
            continue
        prev_state = plan.get("state")
        recompute_route_plan_metrics(ctx, plan)
        plan["timeLastModified"] = now_ms(ctx)
        new_state = plan.get("state")
        if prev_state != new_state:
            if new_state == "in_progress":
                await emit_webhook(
                    ctx,
                    30,
                    {"routePlan": plan},
                    worker_id=plan.get("worker"),
                )
            elif new_state == "completed":
                plan["endTime"] = now_ms(ctx)
                await emit_webhook(
                    ctx,
                    31,
                    {"routePlan": plan},
                    worker_id=plan.get("worker"),
                )
