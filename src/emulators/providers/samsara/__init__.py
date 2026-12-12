"""Samsara Fleet, Telematics & Dispatch REST API emulator."""

from __future__ import annotations

import copy
from typing import Any

from fastapi import FastAPI

from emulators.core.clock import isoformat_z
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.samsara.common import (
    DEFAULT_API_KEY,
    VALID_HOS_STATUSES,
    append_location_event,
    append_route_audit,
    emit_webhook,
    estimate_eta_iso,
    evaluate_geofences_and_notify,
    haversine_meters,
    raise_error,
    resolve_by_id_or_external,
    samsara_error_body,
    strip_internal,
)
from emulators.providers.samsara.routes_auth import register_auth_routes
from emulators.providers.samsara.routes_dispatch import register_dispatch_routes
from emulators.providers.samsara.routes_fleet import register_fleet_routes
from emulators.providers.samsara.seed import seed_samsara


class Samsara(Provider):
    name = "samsara"
    title = "Samsara Fleet & Dispatch"
    default_port = 44154
    hosts = ("api.samsara.com", "api.eu.samsara.com")
    description = (
        "Fleet vehicles, drivers, real-time GPS feeds, telematics stats, geofenced addresses, "
        "dispatch routes, HOS clocks/logs, and v1 HMAC-SHA256 signed webhooks."
    )
    credentials = {
        "api_key": DEFAULT_API_KEY,
        "auth": "Authorization: Bearer <api_key|oauth_token> (OAuth 2.0 /oauth2/token or /_emulator/tokens)",
        "env_override": "EMULATORS_SAMSARA_API_KEY",
    }

    def error_body(self, status: int, code: str, message: str) -> Record:
        return samsara_error_body(message)

    def seed(self, ctx: ProviderContext) -> None:
        seed_samsara(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_auth_routes(app, ctx)
        register_fleet_routes(app, ctx)
        register_dispatch_routes(app, ctx)


PROVIDER = Samsara()


def _find_route_and_stop(ctx: ProviderContext, route_id: Any, stop_id: Any) -> tuple[Record, Record, int]:
    if not stop_id:
        raise raise_error(400, "'stopId' is required.")
    stop_key = str(stop_id)

    def _match_stop(route: Record) -> tuple[Record, int] | None:
        for idx, stp in enumerate(route.get("stops") or []):
            if stp["id"] == stop_key:
                return stp, idx
            if ":" in stop_key:
                ek, _, ev = stop_key.partition(":")
                if str((stp.get("externalIds") or {}).get(ek, "")) == ev:
                    return stp, idx
        return None

    if route_id:
        route = resolve_by_id_or_external(ctx.store["routes"], str(route_id))
        if route is None:
            raise raise_error(404, f"Route '{route_id}' not found.")
        matched = _match_stop(route)
        if matched is None:
            raise raise_error(404, f"Stop '{stop_id}' not found on route '{route['id']}'.")
        return route, matched[0], matched[1]

    for route in ctx.store["routes"].values():
        matched = _match_stop(route)
        if matched is not None:
            return route, matched[0], matched[1]
    raise raise_error(404, f"Stop '{stop_id}' not found on any route.")


def _stop_coords(ctx: ProviderContext, stop: Record) -> tuple[float, float] | None:
    sl = stop.get("singleUseLocation")
    if isinstance(sl, dict) and sl.get("latitude") is not None and sl.get("longitude") is not None:
        return float(sl["latitude"]), float(sl["longitude"])
    addr_ref = stop.get("address")
    if isinstance(addr_ref, dict) and addr_ref.get("id"):
        addr = ctx.store["addresses"].get(addr_ref["id"])
        if addr is not None:
            return float(addr["latitude"]), float(addr["longitude"])
    return None


# -- Control-plane simulation actions -----------------------------------------


@PROVIDER.action("move_vehicle")
async def action_move_vehicle(ctx: ProviderContext, payload: Record) -> Record:
    """Move a vehicle's GPS position, update odometer/fuel/engine stats, append locations feed,
    evaluate geofence entry/exit webhooks, and recompute active route stop ETA."""
    raw_vid = payload.get("vehicleId") or payload.get("id")
    if not raw_vid:
        raise raise_error(400, "'vehicleId' is required.")
    veh = resolve_by_id_or_external(ctx.store["vehicles"], str(raw_vid))
    if veh is None:
        raise raise_error(404, f"Vehicle '{raw_vid}' not found.")

    try:
        lat = float(payload["latitude"])
        lng = float(payload["longitude"])
    except (KeyError, TypeError, ValueError) as exc:
        raise raise_error(400, "Numeric 'latitude' and 'longitude' are required.") from exc
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise raise_error(400, "Coordinates out of valid WGS-84 range.")

    telem = ctx.store["vehicle_telemetry"].get(veh["id"])
    if telem is None:
        raise raise_error(404, f"Telemetry state not found for vehicle '{veh['id']}'.")

    now = ctx.clock.now()
    now_iso = isoformat_z(now)
    prev_loc = telem["location"]
    dist_m = haversine_meters(float(prev_loc["latitude"]), float(prev_loc["longitude"]), lat, lng)

    speed_mph = (
        float(payload["speed"]) if payload.get("speed") is not None else (35.0 if dist_m > 10.0 else 0.0)
    )
    heading = (
        float(payload["heading"])
        if payload.get("heading") is not None
        else float(prev_loc.get("heading", 0.0))
    )
    rev_geo = (
        str(payload["reverseGeo"])
        if payload.get("reverseGeo") is not None
        else prev_loc.get("reverseGeo", {}).get("formattedLocation", f"{lat:.4f}, {lng:.4f}")
    )

    new_loc: Record = {
        "latitude": lat,
        "longitude": lng,
        "heading": heading,
        "speed": speed_mph,
        "reverseGeo": {"formattedLocation": rev_geo},
        "time": now_iso,
    }
    telem["location"] = new_loc

    # Update odometer
    prev_odo = int(telem["obdOdometerMeters"]["value"])
    if payload.get("odometerMeters") is not None:
        new_odo = int(payload["odometerMeters"])
    elif payload.get("odometerKm") is not None:
        new_odo = round(float(payload["odometerKm"]) * 1000.0)
    else:
        new_odo = prev_odo + round(dist_m)
    telem["obdOdometerMeters"] = {"time": now_iso, "value": new_odo}
    telem["gpsOdometerMeters"] = {"time": now_iso, "value": new_odo}

    # Update fuel percent
    prev_fuel = int(telem["fuelPercents"]["value"])
    if payload.get("fuelPercent") is not None:
        new_fuel = max(0, min(100, int(payload["fuelPercent"])))
    else:
        burn = int(dist_m // 5_000)
        new_fuel = max(0, prev_fuel - burn)
    telem["fuelPercents"] = {"time": now_iso, "value": new_fuel}

    # Update engine state
    engine_state = (
        str(payload["engineState"])
        if payload.get("engineState") is not None
        else ("On" if speed_mph > 0.0 else "Idle")
    )
    telem["engineStates"] = {"time": now_iso, "value": engine_state}

    # Append to incremental locations feed
    feed_event = append_location_event(ctx, veh, new_loc)

    # Evaluate geofences and emit GeofenceEntry / GeofenceExit
    entered, exited = await evaluate_geofences_and_notify(ctx, veh, lat, lng, event_time=now_iso)

    # Recompute ETA for active route stop(s) assigned to this vehicle
    updated_etas: list[Record] = []
    for route in ctx.store["routes"].values():
        r_veh = route.get("vehicle")
        if not isinstance(r_veh, dict) or r_veh.get("id") != veh["id"]:
            continue
        target_stop = next(
            (s for s in route.get("stops") or [] if s.get("state") == "enRoute"),
            None,
        )
        if target_stop is None:
            target_stop = next(
                (s for s in route.get("stops") or [] if s.get("state") == "scheduled"),
                None,
            )
        if target_stop is None:
            continue
        coords = _stop_coords(ctx, target_stop)
        if coords is None:
            continue
        new_eta = estimate_eta_iso(now, lat, lng, coords[0], coords[1], speed_mph=speed_mph)
        target_stop["eta"] = new_eta
        eta_info = {
            "routeId": route["id"],
            "stopId": target_stop["id"],
            "stopName": target_stop["name"],
            "eta": new_eta,
        }
        updated_etas.append(eta_info)
        await emit_webhook(
            ctx,
            "RouteStopETA",
            {
                "happenedAtTime": now_iso,
                "route": {"id": route["id"], "name": route["name"]},
                "stop": copy.deepcopy(target_stop),
                "vehicle": {"id": veh["id"], "name": veh["name"]},
                "eta": new_eta,
            },
        )

    # Optional diagnostic fault code simulation
    if payload.get("faultCode"):
        fault = {
            "code": str(payload["faultCode"]),
            "description": str(payload.get("faultDescription") or "Engine diagnostic fault"),
            "severity": str(payload.get("faultSeverity") or "warning"),
            "time": now_iso,
        }
        telem.setdefault("faultCodes", {"time": now_iso, "value": []})
        telem["faultCodes"]["time"] = now_iso
        telem["faultCodes"]["value"].append(fault)
        await emit_webhook(
            ctx,
            "VehicleFault",
            {
                "happenedAtTime": now_iso,
                "vehicle": {"id": veh["id"], "name": veh["name"], "vin": veh.get("vin")},
                "fault": fault,
            },
        )

    return {
        "vehicleId": veh["id"],
        "location": copy.deepcopy(new_loc),
        "feedSequence": feed_event["seq"],
        "stats": {
            "obdOdometerMeters": copy.deepcopy(telem["obdOdometerMeters"]),
            "fuelPercents": copy.deepcopy(telem["fuelPercents"]),
            "engineStates": copy.deepcopy(telem["engineStates"]),
        },
        "geofenceEntries": entered,
        "geofenceExits": exited,
        "updatedEtas": updated_etas,
    }


@PROVIDER.action("arrive_stop")
async def action_arrive_stop(ctx: ProviderContext, payload: Record) -> Record:
    """Mark a dispatch route stop as ``arrived``, append route audit log, and emit RouteStopArrival."""
    route, stop, _ = _find_route_and_stop(ctx, payload.get("routeId"), payload.get("stopId"))
    now = ctx.clock.now()
    now_iso = isoformat_z(now)

    prev_state = stop.get("state")
    stop["state"] = "arrived"
    stop["actualArrivalTime"] = now_iso
    stop["eta"] = now_iso
    if not route.get("actualRouteStartTime"):
        route["actualRouteStartTime"] = now_iso

    # Optionally snap vehicle GPS to the stop coordinates if a vehicle is assigned
    coords = None
    if payload.get("latitude") is not None and payload.get("longitude") is not None:
        coords = (float(payload["latitude"]), float(payload["longitude"]))
    else:
        coords = _stop_coords(ctx, stop)

    r_veh = route.get("vehicle")
    if coords and isinstance(r_veh, dict) and r_veh.get("id"):
        veh = ctx.store["vehicles"].get(r_veh["id"])
        telem = ctx.store["vehicle_telemetry"].get(r_veh["id"])
        if veh is not None and telem is not None:
            new_loc = {
                "latitude": coords[0],
                "longitude": coords[1],
                "heading": telem["location"].get("heading", 0.0),
                "speed": 0.0,
                "reverseGeo": {"formattedLocation": stop.get("name", "")},
                "time": now_iso,
            }
            telem["location"] = new_loc
            telem["engineStates"] = {"time": now_iso, "value": "Idle"}
            append_location_event(ctx, veh, new_loc)
            await evaluate_geofences_and_notify(ctx, veh, coords[0], coords[1], event_time=now_iso)

    append_route_audit(
        ctx,
        route,
        "stopArrived",
        changes={"stopId": stop["id"], "previousState": prev_state, "newState": "arrived"},
        happened_at=now_iso,
    )
    await emit_webhook(
        ctx,
        "RouteStopArrival",
        {
            "happenedAtTime": now_iso,
            "route": {"id": route["id"], "name": route["name"], "externalIds": route.get("externalIds", {})},
            "stop": copy.deepcopy(stop),
            "vehicle": copy.deepcopy(route.get("vehicle")),
            "driver": copy.deepcopy(route.get("driver")),
        },
    )
    return {"route": strip_internal(route), "stop": copy.deepcopy(stop)}


@PROVIDER.action("depart_stop")
async def action_depart_stop(ctx: ProviderContext, payload: Record) -> Record:
    """Mark a dispatch route stop as ``departed`` (or ``completed``/``skipped``), advance the next
    stop to ``enRoute``, append route audit log, and emit RouteStopDeparture."""
    route, stop, stop_idx = _find_route_and_stop(ctx, payload.get("routeId"), payload.get("stopId"))
    target_state = str(payload.get("state") or "departed")
    if target_state not in ("departed", "completed", "skipped"):
        raise raise_error(400, "'state' must be 'departed', 'completed', or 'skipped'.")

    now = ctx.clock.now()
    now_iso = isoformat_z(now)
    prev_state = stop.get("state")
    if not stop.get("actualArrivalTime") and target_state != "skipped":
        stop["actualArrivalTime"] = now_iso
    stop["actualDepartureTime"] = now_iso
    stop["state"] = target_state
    if not route.get("actualRouteStartTime"):
        route["actualRouteStartTime"] = now_iso

    # Advance next scheduled stop to enRoute
    stops = route.get("stops") or []
    next_stop = next(
        (s for s in stops[stop_idx + 1 :] if s.get("state") == "scheduled"),
        None,
    )
    if next_stop is not None:
        next_stop["state"] = "enRoute"
        r_veh = route.get("vehicle")
        if isinstance(r_veh, dict) and r_veh.get("id"):
            telem = ctx.store["vehicle_telemetry"].get(r_veh["id"])
            coords = _stop_coords(ctx, next_stop)
            if telem is not None and coords is not None:
                loc = telem["location"]
                next_stop["eta"] = estimate_eta_iso(
                    now,
                    float(loc["latitude"]),
                    float(loc["longitude"]),
                    coords[0],
                    coords[1],
                    speed_mph=30.0,
                )

    if stops and all(s.get("state") in ("departed", "completed", "skipped") for s in stops):
        route["actualRouteEndTime"] = now_iso

    append_route_audit(
        ctx,
        route,
        "stopDeparted",
        changes={"stopId": stop["id"], "previousState": prev_state, "newState": target_state},
        happened_at=now_iso,
    )
    await emit_webhook(
        ctx,
        "RouteStopDeparture",
        {
            "happenedAtTime": now_iso,
            "route": {"id": route["id"], "name": route["name"], "externalIds": route.get("externalIds", {})},
            "stop": copy.deepcopy(stop),
            "vehicle": copy.deepcopy(route.get("vehicle")),
            "driver": copy.deepcopy(route.get("driver")),
        },
    )
    return {"route": strip_internal(route), "stop": copy.deepcopy(stop)}


@PROVIDER.action("change_duty_status")
async def action_change_duty_status(ctx: ProviderContext, payload: Record) -> Record:
    """Update a driver's HOS duty status, append a new HOS log segment, and emit DriverDutyStatusChanged."""
    raw_did = payload.get("driverId") or payload.get("id")
    if not raw_did:
        raise raise_error(400, "'driverId' is required.")
    drv = resolve_by_id_or_external(ctx.store["drivers"], str(raw_did))
    if drv is None:
        raise raise_error(404, f"Driver '{raw_did}' not found.")

    status = payload.get("hosStatusType") or payload.get("status")
    if not isinstance(status, str) or status not in VALID_HOS_STATUSES:
        raise raise_error(
            400,
            f"Invalid 'hosStatusType' '{status}'. Supported: {', '.join(VALID_HOS_STATUSES)}.",
        )

    clock = ctx.store["hos_clocks"].get(drv["id"])
    log = ctx.store["hos_logs"].get(drv["id"])
    if clock is None or log is None:
        raise raise_error(404, f"HOS records not found for driver '{drv['id']}'.")

    now_iso = isoformat_z(ctx.clock.now())
    prev_status = clock["currentDutyStatus"]["hosStatusType"]
    clock["currentDutyStatus"] = {"hosStatusType": status}

    if payload.get("driveRemainingDurationMs") is not None:
        clock["clocks"]["drive"]["driveRemainingDurationMs"] = max(
            0, int(payload["driveRemainingDurationMs"])
        )
    if payload.get("shiftRemainingDurationMs") is not None:
        clock["clocks"]["shift"]["shiftRemainingDurationMs"] = max(
            0, int(payload["shiftRemainingDurationMs"])
        )
    if payload.get("cycleRemainingDurationMs") is not None:
        clock["clocks"]["cycle"]["cycleRemainingDurationMs"] = max(
            0, int(payload["cycleRemainingDurationMs"])
        )

    v_ref = clock.get("currentVehicle")
    if payload.get("vehicleId"):
        veh = resolve_by_id_or_external(ctx.store["vehicles"], str(payload["vehicleId"]))
        if veh is None:
            raise raise_error(404, f"Vehicle '{payload['vehicleId']}' not found.")
        v_ref = {"id": veh["id"], "name": veh["name"]}
        clock["currentVehicle"] = v_ref

    lat, lng = 0.0, 0.0
    if isinstance(v_ref, dict) and v_ref.get("id"):
        telem = ctx.store["vehicle_telemetry"].get(v_ref["id"])
        if telem is not None:
            lat = float(telem["location"]["latitude"])
            lng = float(telem["location"]["longitude"])

    entries = log["hosLogs"]
    if entries and entries[-1].get("logEndTime") is None:
        entries[-1]["logEndTime"] = now_iso
    entries.append(
        {
            "hosStatusType": status,
            "logStartTime": now_iso,
            "logEndTime": None,
            "logRecordedLocation": {"latitude": lat, "longitude": lng},
            "vehicle": copy.deepcopy(v_ref),
            "remark": str(payload.get("remark") or f"Status changed to {status}"),
        }
    )

    await emit_webhook(
        ctx,
        "DriverDutyStatusChanged",
        {
            "happenedAtTime": now_iso,
            "driver": copy.deepcopy(clock["driver"]),
            "vehicle": copy.deepcopy(v_ref),
            "previousDutyStatus": prev_status,
            "currentDutyStatus": status,
        },
    )

    return {
        "driver": copy.deepcopy(clock["driver"]),
        "currentVehicle": copy.deepcopy(clock["currentVehicle"]),
        "currentDutyStatus": copy.deepcopy(clock["currentDutyStatus"]),
        "clocks": copy.deepcopy(clock["clocks"]),
        "violations": copy.deepcopy(clock["violations"]),
    }
