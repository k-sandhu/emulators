"""Addresses & geofences, dispatch routes & audit logs, and webhooks for Samsara."""

from __future__ import annotations

import base64
import copy
from typing import Any

from fastapi import FastAPI, Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.samsara.common import (
    DEFAULT_WEBHOOK_VERSION,
    VALID_STOP_STATES,
    WEBHOOK_EVENT_TYPES,
    Principal,
    append_route_audit,
    authenticate,
    decode_cursor,
    encode_cursor,
    estimate_eta_iso,
    matches_tag_filter,
    new_samsara_id,
    paginate_list,
    parse_csv_param,
    parse_limit,
    point_in_geofence,
    raise_error,
    require_admin,
    require_depot_access,
    resolve_by_id_or_external,
    strip_internal,
    validate_geofence,
    validate_webhook_url,
    visible_for_principal,
)


def _geofence_center(geofence: dict[str, Any]) -> tuple[float, float]:
    circle = geofence.get("circle")
    if isinstance(circle, dict):
        return float(circle["latitude"]), float(circle["longitude"])
    verts = geofence["polygon"]["vertices"]
    lat = sum(float(v["latitude"]) for v in verts) / len(verts)
    lng = sum(float(v["longitude"]) for v in verts) / len(verts)
    return round(lat, 6), round(lng, 6)


def _resolve_tags(ctx: ProviderContext, tag_ids: list[str]) -> tuple[list[Record], str | None]:
    resolved: list[Record] = []
    depot_id: str | None = None
    for tid in tag_ids:
        tag = ctx.store["tags"].get(str(tid))
        if tag is None:
            raise raise_error(400, f"Unknown tag ID '{tid}'.")
        resolved.append({"id": tag["id"], "name": tag["name"]})
        if depot_id is None and tag.get("_depotId"):
            depot_id = str(tag["_depotId"])
    return resolved, depot_id


def _sync_address_geofence_membership(ctx: ProviderContext, addr: Record) -> None:
    """Record which vehicles are already inside a newly created or updated geofence."""
    memberships: dict[str, list[str]] = ctx.store.meta.setdefault("vehicle_geofences", {})
    aid = addr["id"]
    for telem in ctx.store["vehicle_telemetry"].values():
        vid = telem["vehicleId"]
        loc = telem["location"]
        inside = point_in_geofence(loc["latitude"], loc["longitude"], addr.get("geofence"))
        current = set(memberships.get(vid, []))
        if inside:
            current.add(aid)
        else:
            current.discard(aid)
        memberships[vid] = sorted(current)


def _build_stops(
    ctx: ProviderContext,
    raw_stops: Any,
    *,
    has_assignment: bool,
    veh_location: dict[str, Any] | None,
) -> list[Record]:
    if not isinstance(raw_stops, list) or not raw_stops:
        raise raise_error(400, "'stops' must be a non-empty list of stop objects.")

    now = ctx.clock.now()
    stops_out: list[Record] = []
    for idx, item in enumerate(raw_stops, start=1):
        if not isinstance(item, dict):
            raise raise_error(400, f"Stop at index {idx - 1} must be a JSON object.")

        stop_id = str(item.get("id") or new_samsara_id(ctx))
        addr_ref: Record | None = None
        single_loc: Record | None = None

        raw_addr_id = item.get("addressId")
        if not raw_addr_id and isinstance(item.get("address"), dict):
            raw_addr_id = item["address"].get("id")

        if raw_addr_id:
            addr = resolve_by_id_or_external(ctx.store["addresses"], str(raw_addr_id))
            if addr is None:
                raise raise_error(404, f"Address '{raw_addr_id}' not found.")
            addr_ref = {"id": addr["id"], "name": addr["name"]}
            single_loc = {
                "address": addr.get("formattedAddress", ""),
                "latitude": addr["latitude"],
                "longitude": addr["longitude"],
            }

        if isinstance(item.get("singleUseLocation"), dict):
            sl = item["singleUseLocation"]
            try:
                slat = float(sl["latitude"])
                slng = float(sl["longitude"])
            except (KeyError, TypeError, ValueError) as exc:
                raise raise_error(
                    400, "singleUseLocation requires numeric 'latitude' and 'longitude'."
                ) from exc
            single_loc = {
                "address": str(sl.get("address") or ""),
                "latitude": slat,
                "longitude": slng,
            }

        if addr_ref is None and single_loc is None:
            raise raise_error(
                400, f"Stop at index {idx - 1} must specify 'addressId' or 'singleUseLocation'."
            )

        name = str(item.get("name") or (addr_ref["name"] if addr_ref else f"Stop #{idx}"))
        state = str(item.get("state") or ("scheduled" if has_assignment else "unassigned"))
        if state not in VALID_STOP_STATES:
            raise raise_error(400, f"Invalid stop state '{state}'. Valid: {', '.join(VALID_STOP_STATES)}.")

        sched_arr = item.get("scheduledArrivalTime")
        sched_dep = item.get("scheduledDepartureTime")
        actual_arr = item.get("actualArrivalTime")
        actual_dep = item.get("actualDepartureTime")
        eta = item.get("eta")

        if eta is None and state in ("scheduled", "enRoute") and veh_location and single_loc:
            eta = estimate_eta_iso(
                now,
                float(veh_location["latitude"]),
                float(veh_location["longitude"]),
                float(single_loc["latitude"]),
                float(single_loc["longitude"]),
                speed_mph=float(veh_location.get("speed") or 0.0),
            )

        ext_ids = (
            {str(k): str(v) for k, v in item["externalIds"].items()}
            if isinstance(item.get("externalIds"), dict)
            else {}
        )

        stops_out.append(
            {
                "id": stop_id,
                "name": name,
                "address": addr_ref,
                "singleUseLocation": single_loc,
                "scheduledArrivalTime": sched_arr,
                "scheduledDepartureTime": sched_dep,
                "actualArrivalTime": actual_arr,
                "actualDepartureTime": actual_dep,
                "eta": eta,
                "state": state,
                "notes": str(item.get("notes") or ""),
                "externalIds": ext_ids,
            }
        )
    return stops_out


def _resolve_route_actors(
    ctx: ProviderContext,
    principal: Principal,
    body: dict[str, Any],
) -> tuple[Record | None, Record | None, str | None, list[str]]:
    drv_ref: Record | None = None
    veh_ref: Record | None = None
    depot_id: str | None = None
    tag_ids: list[str] = []

    raw_driver_id = body.get("driverId")
    if not raw_driver_id and isinstance(body.get("driver"), dict):
        raw_driver_id = body["driver"].get("id")
    if raw_driver_id:
        drv = resolve_by_id_or_external(ctx.store["drivers"], str(raw_driver_id))
        if drv is None:
            raise raise_error(404, f"Driver '{raw_driver_id}' not found.")
        require_depot_access(principal, drv, resource_name=f"driver '{raw_driver_id}'")
        drv_ref = {"id": drv["id"], "name": drv["name"]}
        depot_id = drv.get("_depotId")
        tag_ids = [t["id"] for t in drv.get("tags", [])]

    raw_vehicle_id = body.get("vehicleId")
    if not raw_vehicle_id and isinstance(body.get("vehicle"), dict):
        raw_vehicle_id = body["vehicle"].get("id")
    if raw_vehicle_id:
        veh = resolve_by_id_or_external(ctx.store["vehicles"], str(raw_vehicle_id))
        if veh is None:
            raise raise_error(404, f"Vehicle '{raw_vehicle_id}' not found.")
        require_depot_access(principal, veh, resource_name=f"vehicle '{raw_vehicle_id}'")
        veh_ref = {"id": veh["id"], "name": veh["name"]}
        if depot_id is None:
            depot_id = veh.get("_depotId")
        if not tag_ids:
            tag_ids = [t["id"] for t in veh.get("tags", [])]

    if "tagIds" in body and isinstance(body["tagIds"], list):
        tags, tag_depot = _resolve_tags(ctx, [str(t) for t in body["tagIds"]])
        tag_ids = [t["id"] for t in tags]
        if tag_depot:
            if not principal.is_admin and tag_depot != principal.depot_id:
                raise raise_error(403, "Forbidden: cannot assign route to another office/depot tag.")
            depot_id = tag_depot

    if depot_id is None and not principal.is_admin:
        depot_id = principal.depot_id
        if principal.tag_id and not tag_ids:
            tag_ids = [principal.tag_id]

    return drv_ref, veh_ref, depot_id, tag_ids


def register_dispatch_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Addresses & Geofences ------------------------------------------------

    @app.get("/addresses")
    async def list_addresses(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        created_after = None
        if qp.get("createdAfterTime"):
            try:
                created_after = parse_instant(qp["createdAfterTime"])
            except ValueError as exc:
                raise raise_error(400, "Invalid 'createdAfterTime' RFC 3339 timestamp.") from exc

        rows: list[Record] = []
        for addr in ctx.store["addresses"].values():
            if not visible_for_principal(principal, addr, shared_if_unscoped=True):
                continue
            if tag_ids and not matches_tag_filter(addr, tag_ids):
                continue
            if (
                created_after
                and addr.get("createdAtTime")
                and parse_instant(addr["createdAtTime"]) < created_after
            ):
                continue
            rows.append(strip_internal(addr))
        return paginate_list(rows, limit=limit, after=after)

    @app.post("/addresses", status_code=201)
    async def create_address(request: Request, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        name = body.get("name")
        formatted = body.get("formattedAddress")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "'name' is required.")
        if not isinstance(formatted, str) or not formatted.strip():
            raise raise_error(400, "'formattedAddress' is required.")

        geofence = validate_geofence(body.get("geofence"))
        center_lat, center_lng = _geofence_center(geofence)
        lat = float(body["latitude"]) if body.get("latitude") is not None else center_lat
        lng = float(body["longitude"]) if body.get("longitude") is not None else center_lng

        tags: list[Record] = []
        depot_id: str | None = None
        if "tagIds" in body and body["tagIds"] is not None:
            if not isinstance(body["tagIds"], list):
                raise raise_error(400, "'tagIds' must be a list of tag IDs.")
            tags, depot_id = _resolve_tags(ctx, [str(t) for t in body["tagIds"]])
            if not principal.is_admin and depot_id and depot_id != principal.depot_id:
                raise raise_error(403, "Forbidden: cannot create an address for another depot.")
        elif not principal.is_admin and principal.depot_id and principal.tag_id:
            depot_id = principal.depot_id
            tag_rec = ctx.store["tags"].get(principal.tag_id)
            if tag_rec:
                tags = [{"id": tag_rec["id"], "name": tag_rec["name"]}]

        aid = new_samsara_id(ctx)
        ext_ids = (
            {str(k): str(v) for k, v in body["externalIds"].items()}
            if isinstance(body.get("externalIds"), dict)
            else {}
        )
        addr_types = (
            [str(t) for t in body["addressTypes"]] if isinstance(body.get("addressTypes"), list) else []
        )
        addr: Record = {
            "id": aid,
            "name": name.strip(),
            "formattedAddress": formatted.strip(),
            "latitude": lat,
            "longitude": lng,
            "geofence": geofence,
            "addressTypes": addr_types,
            "notes": str(body.get("notes") or ""),
            "tags": tags,
            "externalIds": ext_ids,
            "createdAtTime": isoformat_z(ctx.clock.now()),
        }
        if depot_id:
            addr["_depotId"] = depot_id

        ctx.store["addresses"].put(addr)
        _sync_address_geofence_membership(ctx, addr)
        return {"data": strip_internal(addr)}

    @app.get("/addresses/{address_id}")
    async def get_address(request: Request, address_id: str) -> Record:
        principal = authenticate(request, ctx)
        addr = resolve_by_id_or_external(ctx.store["addresses"], address_id)
        if addr is None:
            raise raise_error(404, f"Address '{address_id}' not found.")
        require_depot_access(
            principal, addr, resource_name=f"address '{address_id}'", shared_if_unscoped=True
        )
        return {"data": strip_internal(addr)}

    @app.patch("/addresses/{address_id}")
    async def update_address(request: Request, address_id: str, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        addr = resolve_by_id_or_external(ctx.store["addresses"], address_id)
        if addr is None:
            raise raise_error(404, f"Address '{address_id}' not found.")
        require_depot_access(principal, addr, resource_name=f"address '{address_id}'")

        for field in ("name", "formattedAddress", "notes"):
            if field in body and body[field] is not None:
                addr[field] = str(body[field])

        if "geofence" in body and body["geofence"] is not None:
            addr["geofence"] = validate_geofence(body["geofence"])
            clat, clng = _geofence_center(addr["geofence"])
            if "latitude" not in body:
                addr["latitude"] = clat
            if "longitude" not in body:
                addr["longitude"] = clng

        if "latitude" in body and body["latitude"] is not None:
            addr["latitude"] = float(body["latitude"])
        if "longitude" in body and body["longitude"] is not None:
            addr["longitude"] = float(body["longitude"])

        if "addressTypes" in body and isinstance(body["addressTypes"], list):
            addr["addressTypes"] = [str(t) for t in body["addressTypes"]]

        if "externalIds" in body:
            if not isinstance(body["externalIds"], dict):
                raise raise_error(400, "'externalIds' must be a JSON object.")
            addr["externalIds"] = {str(k): str(v) for k, v in body["externalIds"].items()}

        if "tagIds" in body:
            if not isinstance(body["tagIds"], list):
                raise raise_error(400, "'tagIds' must be a list of tag IDs.")
            tags, depot_id = _resolve_tags(ctx, [str(t) for t in body["tagIds"]])
            if not principal.is_admin and depot_id and depot_id != principal.depot_id:
                raise raise_error(403, "Forbidden: cannot reassign address to another depot.")
            addr["tags"] = tags
            if depot_id:
                addr["_depotId"] = depot_id

        _sync_address_geofence_membership(ctx, addr)
        return {"data": strip_internal(addr)}

    @app.delete("/addresses/{address_id}", status_code=204)
    async def delete_address(request: Request, address_id: str) -> Response:
        principal = authenticate(request, ctx)
        addr = resolve_by_id_or_external(ctx.store["addresses"], address_id)
        if addr is None:
            raise raise_error(404, f"Address '{address_id}' not found.")
        require_depot_access(principal, addr, resource_name=f"address '{address_id}'")

        ctx.store["addresses"].delete(addr["id"])
        memberships: dict[str, list[str]] = ctx.store.meta.setdefault("vehicle_geofences", {})
        for vid, aids in memberships.items():
            if addr["id"] in aids:
                memberships[vid] = [x for x in aids if x != addr["id"]]
        return Response(status_code=204)

    # -- Dispatch Routes & Audit Logs (feed registered BEFORE /fleet/routes/{id}) --

    @app.get("/fleet/routes/audit-logs/feed")
    async def route_audit_logs_feed(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        after_seq = 0
        if after:
            decoded = decode_cursor(after)
            seq_val = decoded.get("seq")
            if not isinstance(seq_val, int) or seq_val < 0:
                raise raise_error(400, f"Invalid route audit-logs cursor '{after}'.")
            after_seq = seq_val

        matching: list[Record] = []
        for entry in ctx.store["route_audit_logs"].values():
            if int(entry["seq"]) <= after_seq:
                continue
            if not visible_for_principal(principal, entry):
                continue
            if tag_ids and not matches_tag_filter(entry, tag_ids):
                continue
            matching.append(entry)

        matching.sort(key=lambda e: int(e["seq"]))
        page = matching[:limit]
        has_next = len(matching) > limit
        end_seq = int(page[-1]["seq"]) if page else after_seq

        data = [
            {
                "route": copy.deepcopy(e["route"]),
                "operation": e["operation"],
                "happenedAtTime": e["happenedAtTime"],
                "changes": copy.deepcopy(e.get("changes", {})),
            }
            for e in page
        ]
        return {
            "data": data,
            "pagination": {
                "endCursor": encode_cursor({"seq": end_seq}),
                "hasNextPage": has_next,
            },
        }

    @app.get("/fleet/routes")
    async def list_routes(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        start_dt = None
        end_dt = None
        try:
            if qp.get("startTime"):
                start_dt = parse_instant(qp["startTime"])
            if qp.get("endTime"):
                end_dt = parse_instant(qp["endTime"])
        except ValueError as exc:
            raise raise_error(400, "Invalid 'startTime' or 'endTime' RFC 3339 timestamp.") from exc

        rows: list[Record] = []
        for route in ctx.store["routes"].values():
            if not visible_for_principal(principal, route):
                continue
            if tag_ids and not matches_tag_filter(route, tag_ids):
                continue
            if (
                start_dt
                and route.get("scheduledRouteEndTime")
                and parse_instant(route["scheduledRouteEndTime"]) < start_dt
            ):
                continue
            if (
                end_dt
                and route.get("scheduledRouteStartTime")
                and parse_instant(route["scheduledRouteStartTime"]) > end_dt
            ):
                continue
            rows.append(strip_internal(route))

        return paginate_list(rows, limit=limit, after=after)

    @app.post("/fleet/routes", status_code=201)
    async def create_route(request: Request, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "'name' is required.")

        drv_ref, veh_ref, depot_id, tag_ids = _resolve_route_actors(ctx, principal, body)
        veh_loc = None
        if veh_ref is not None:
            telem = ctx.store["vehicle_telemetry"].get(veh_ref["id"])
            if telem:
                veh_loc = telem["location"]

        stops = _build_stops(
            ctx,
            body.get("stops"),
            has_assignment=bool(drv_ref or veh_ref),
            veh_location=veh_loc,
        )

        sched_starts = [s["scheduledArrivalTime"] for s in stops if s.get("scheduledArrivalTime")]
        sched_ends = [
            s.get("scheduledDepartureTime") or s.get("scheduledArrivalTime")
            for s in stops
            if s.get("scheduledDepartureTime") or s.get("scheduledArrivalTime")
        ]
        now_iso = isoformat_z(ctx.clock.now())
        sched_route_start = body.get("scheduledRouteStartTime") or (
            sched_starts[0] if sched_starts else now_iso
        )
        sched_route_end = body.get("scheduledRouteEndTime") or (
            sched_ends[-1] if sched_ends else sched_route_start
        )

        ext_ids = (
            {str(k): str(v) for k, v in body["externalIds"].items()}
            if isinstance(body.get("externalIds"), dict)
            else {}
        )
        if depot_id and "depotId" not in ext_ids:
            ext_ids["depotId"] = depot_id

        rid = new_samsara_id(ctx)
        route: Record = {
            "id": rid,
            "name": name.strip(),
            "driver": drv_ref,
            "vehicle": veh_ref,
            "scheduledRouteStartTime": sched_route_start,
            "scheduledRouteEndTime": sched_route_end,
            "actualRouteStartTime": body.get("actualRouteStartTime"),
            "actualRouteEndTime": body.get("actualRouteEndTime"),
            "stops": stops,
            "notes": str(body.get("notes") or ""),
            "externalIds": ext_ids,
            "settings": body.get("settings")
            or {
                "routeCompletionCondition": "departLastStop",
                "routeStartingCondition": "departFirstStop",
            },
            "tagIds": tag_ids,
            "_depotId": depot_id,
        }
        ctx.store["routes"].put(route)
        append_route_audit(ctx, route, "routeCreated")
        return {"data": strip_internal(route)}

    @app.get("/fleet/routes/{route_id}")
    async def get_route(request: Request, route_id: str) -> Record:
        principal = authenticate(request, ctx)
        route = resolve_by_id_or_external(ctx.store["routes"], route_id)
        if route is None:
            raise raise_error(404, f"Route '{route_id}' not found.")
        require_depot_access(principal, route, resource_name=f"route '{route_id}'")
        return {"data": strip_internal(route)}

    @app.patch("/fleet/routes/{route_id}")
    async def update_route(request: Request, route_id: str, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        route = resolve_by_id_or_external(ctx.store["routes"], route_id)
        if route is None:
            raise raise_error(404, f"Route '{route_id}' not found.")
        require_depot_access(principal, route, resource_name=f"route '{route_id}'")

        changes: dict[str, Any] = {}
        if "name" in body and body["name"] is not None:
            route["name"] = str(body["name"]).strip()
            changes["name"] = route["name"]
        if "notes" in body and body["notes"] is not None:
            route["notes"] = str(body["notes"])
            changes["notes"] = route["notes"]
        if "settings" in body and isinstance(body["settings"], dict):
            route["settings"] = body["settings"]
        if "externalIds" in body:
            if not isinstance(body["externalIds"], dict):
                raise raise_error(400, "'externalIds' must be a JSON object.")
            route["externalIds"] = {str(k): str(v) for k, v in body["externalIds"].items()}

        if any(k in body for k in ("driverId", "driver", "vehicleId", "vehicle", "tagIds")):
            drv_ref, veh_ref, new_depot, new_tags = _resolve_route_actors(ctx, principal, body)
            if "driverId" in body or "driver" in body:
                route["driver"] = drv_ref
                changes["driver"] = drv_ref
            if "vehicleId" in body or "vehicle" in body:
                route["vehicle"] = veh_ref
                changes["vehicle"] = veh_ref
            if "tagIds" in body:
                route["tagIds"] = new_tags
            if new_depot:
                route["_depotId"] = new_depot

        if "stops" in body and body["stops"] is not None:
            veh_loc = None
            if isinstance(route.get("vehicle"), dict) and route["vehicle"].get("id"):
                telem = ctx.store["vehicle_telemetry"].get(route["vehicle"]["id"])
                if telem:
                    veh_loc = telem["location"]
            route["stops"] = _build_stops(
                ctx,
                body["stops"],
                has_assignment=bool(route.get("driver") or route.get("vehicle")),
                veh_location=veh_loc,
            )
            changes["stopsCount"] = len(route["stops"])

        for field in (
            "scheduledRouteStartTime",
            "scheduledRouteEndTime",
            "actualRouteStartTime",
            "actualRouteEndTime",
        ):
            if field in body:
                route[field] = body[field]

        append_route_audit(ctx, route, "routeUpdated", changes=changes)
        return {"data": strip_internal(route)}

    @app.delete("/fleet/routes/{route_id}", status_code=204)
    async def delete_route(request: Request, route_id: str) -> Response:
        principal = authenticate(request, ctx)
        route = resolve_by_id_or_external(ctx.store["routes"], route_id)
        if route is None:
            raise raise_error(404, f"Route '{route_id}' not found.")
        require_depot_access(principal, route, resource_name=f"route '{route_id}'")

        ctx.store["routes"].delete(route["id"])
        append_route_audit(ctx, route, "routeDeleted")
        return Response(status_code=204)

    # -- Webhooks CRUD --------------------------------------------------------

    @app.get("/webhooks")
    async def list_webhooks(request: Request) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "list webhooks")
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        rows = [strip_internal(h) for h in ctx.store["webhooks"].values()]
        return paginate_list(rows, limit=limit, after=after)

    @app.post("/webhooks", status_code=201)
    async def create_webhook(request: Request, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "create webhooks")

        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "'name' is required.")
        url = validate_webhook_url(body.get("url"))

        raw_events = body.get("eventTypes")
        if raw_events is None:
            event_types = list(WEBHOOK_EVENT_TYPES)
        elif isinstance(raw_events, list) and raw_events:
            invalid = [e for e in raw_events if e not in WEBHOOK_EVENT_TYPES]
            if invalid:
                raise raise_error(
                    400,
                    f"Unsupported eventTypes: {', '.join(str(x) for x in invalid)}. "
                    f"Supported: {', '.join(WEBHOOK_EVENT_TYPES)}.",
                )
            event_types = [str(e) for e in raw_events]
        else:
            raise raise_error(400, "'eventTypes' must be a non-empty list of valid Samsara event types.")

        raw_secret = body.get("secretKey")
        if raw_secret is not None:
            if not isinstance(raw_secret, str) or not raw_secret.strip():
                raise raise_error(400, "'secretKey' must be a base64-encoded string.")
            try:
                decoded = base64.b64decode(raw_secret.strip(), validate=True)
                if not decoded:
                    raise ValueError
            except Exception as exc:
                raise raise_error(400, "'secretKey' must be valid base64.") from exc
            secret_b64 = raw_secret.strip()
        else:
            secret_bytes = bytes.fromhex(ctx.ids.hex(64))
            secret_b64 = base64.b64encode(secret_bytes).decode("ascii")

        custom_headers: list[Record] = []
        if body.get("customHeaders") is not None:
            if not isinstance(body["customHeaders"], list):
                raise raise_error(400, "'customHeaders' must be a list of {key, value} objects.")
            for hdr in body["customHeaders"]:
                if not isinstance(hdr, dict) or not hdr.get("key"):
                    raise raise_error(400, "Each customHeader must have a 'key' string.")
                custom_headers.append({"key": str(hdr["key"]), "value": str(hdr.get("value", ""))})

        hid = new_samsara_id(ctx)
        hook: Record = {
            "id": hid,
            "name": name.strip(),
            "url": url,
            "secretKey": secret_b64,
            "eventTypes": event_types,
            "version": str(body.get("version") or DEFAULT_WEBHOOK_VERSION),
            "customHeaders": custom_headers,
        }
        ctx.store["webhooks"].put(hook)
        return strip_internal(hook)

    @app.get("/webhooks/{webhook_id}")
    async def get_webhook(request: Request, webhook_id: str) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "view webhooks")
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise raise_error(404, f"Webhook '{webhook_id}' not found.")
        return strip_internal(hook)

    @app.patch("/webhooks/{webhook_id}")
    async def update_webhook(request: Request, webhook_id: str, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "modify webhooks")
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise raise_error(404, f"Webhook '{webhook_id}' not found.")

        if "name" in body and body["name"] is not None:
            hook["name"] = str(body["name"]).strip()
        if "url" in body and body["url"] is not None:
            hook["url"] = validate_webhook_url(body["url"])
        if "version" in body and body["version"] is not None:
            hook["version"] = str(body["version"])
        if "eventTypes" in body and body["eventTypes"] is not None:
            raw_events = body["eventTypes"]
            if not isinstance(raw_events, list) or not raw_events:
                raise raise_error(400, "'eventTypes' must be a non-empty list.")
            invalid = [e for e in raw_events if e not in WEBHOOK_EVENT_TYPES]
            if invalid:
                raise raise_error(
                    400,
                    f"Unsupported eventTypes: {', '.join(str(x) for x in invalid)}.",
                )
            hook["eventTypes"] = [str(e) for e in raw_events]
        if "customHeaders" in body and body["customHeaders"] is not None:
            if not isinstance(body["customHeaders"], list):
                raise raise_error(400, "'customHeaders' must be a list.")
            hook["customHeaders"] = [
                {"key": str(h["key"]), "value": str(h.get("value", ""))}
                for h in body["customHeaders"]
                if isinstance(h, dict) and h.get("key")
            ]

        return strip_internal(hook)

    @app.delete("/webhooks/{webhook_id}", status_code=204)
    async def delete_webhook(request: Request, webhook_id: str) -> Response:
        principal = authenticate(request, ctx)
        require_admin(principal, "delete webhooks")
        if ctx.store["webhooks"].delete(webhook_id) is None:
            raise raise_error(404, f"Webhook '{webhook_id}' not found.")
        return Response(status_code=204)
