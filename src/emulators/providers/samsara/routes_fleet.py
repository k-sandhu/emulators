"""Fleet vehicles, drivers, GPS locations/feed, vehicle telematics stats, and HOS endpoints."""

from __future__ import annotations

import copy
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.samsara.common import (
    VALID_STAT_TYPES,
    authenticate,
    decode_cursor,
    encode_cursor,
    matches_tag_filter,
    new_samsara_id,
    paginate_list,
    parse_csv_param,
    parse_limit,
    raise_error,
    require_admin,
    require_depot_access,
    resolve_by_id_or_external,
    strip_internal,
    visible_for_principal,
)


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


def _filter_time_after(records: list[Record], field: str, raw_time: str | None) -> list[Record]:
    if not raw_time:
        return records
    try:
        cutoff = parse_instant(raw_time)
    except ValueError as exc:
        raise raise_error(400, f"Invalid RFC 3339 timestamp '{raw_time}'.") from exc
    out: list[Record] = []
    for rec in records:
        val = rec.get(field)
        if isinstance(val, str):
            try:
                if parse_instant(val) >= cutoff:
                    out.append(rec)
            except ValueError:
                continue
    return out


def register_fleet_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Vehicle Locations & Telematics Feeds (must precede /fleet/vehicles/{id}) --

    @app.get("/fleet/vehicles/locations/feed")
    async def vehicle_locations_feed(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        vehicle_ids = set(parse_csv_param(qp.get("vehicleIds")))
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        after_seq = 0
        if after:
            decoded = decode_cursor(after)
            seq_val = decoded.get("seq")
            if not isinstance(seq_val, int) or seq_val < 0:
                raise raise_error(400, f"Invalid locations feed cursor '{after}'.")
            after_seq = seq_val

        matching: list[Record] = []
        for ev in ctx.store["location_feed"].values():
            if int(ev["seq"]) <= after_seq:
                continue
            if not visible_for_principal(principal, ev):
                continue
            if vehicle_ids and ev["vehicleId"] not in vehicle_ids:
                continue
            if tag_ids and not matches_tag_filter(ev, tag_ids):
                continue
            matching.append(ev)

        matching.sort(key=lambda e: int(e["seq"]))
        page_events = matching[:limit]
        has_next = len(matching) > limit
        end_seq = int(page_events[-1]["seq"]) if page_events else after_seq

        grouped: dict[str, Record] = {}
        order: list[str] = []
        for ev in page_events:
            vid = ev["vehicleId"]
            if vid not in grouped:
                order.append(vid)
                grouped[vid] = {
                    "id": vid,
                    "name": ev["vehicleName"],
                    "locations": [],
                }
            grouped[vid]["locations"].append(copy.deepcopy(ev["location"]))

        return {
            "data": [grouped[vid] for vid in order],
            "pagination": {
                "endCursor": encode_cursor({"seq": end_seq}),
                "hasNextPage": has_next,
            },
        }

    @app.get("/fleet/vehicles/locations")
    async def vehicle_locations(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        vehicle_ids = set(parse_csv_param(qp.get("vehicleIds")))
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        rows: list[Record] = []
        for veh in ctx.store["vehicles"].values():
            if not visible_for_principal(principal, veh):
                continue
            if vehicle_ids and veh["id"] not in vehicle_ids:
                continue
            if tag_ids and not matches_tag_filter(veh, tag_ids):
                continue
            telem = ctx.store["vehicle_telemetry"].get(veh["id"])
            if telem is None:
                continue
            rows.append(
                {
                    "id": veh["id"],
                    "name": veh["name"],
                    "location": copy.deepcopy(telem["location"]),
                }
            )
        return paginate_list(rows, limit=limit, after=after)

    @app.get("/fleet/vehicles/stats")
    async def vehicle_stats(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        raw_types = parse_csv_param(qp.get("types"))
        if not raw_types:
            raise raise_error(
                400,
                "Query parameter 'types' is required (e.g. types=gps,obdOdometerMeters,fuelPercents,engineStates).",
            )
        invalid = [t for t in raw_types if t not in VALID_STAT_TYPES]
        if invalid:
            raise raise_error(
                400,
                f"Unsupported stat type(s): {', '.join(invalid)}. Supported: {', '.join(VALID_STAT_TYPES)}.",
            )

        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        vehicle_ids = set(parse_csv_param(qp.get("vehicleIds")))
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        rows: list[Record] = []
        for veh in ctx.store["vehicles"].values():
            if not visible_for_principal(principal, veh):
                continue
            if vehicle_ids and veh["id"] not in vehicle_ids:
                continue
            if tag_ids and not matches_tag_filter(veh, tag_ids):
                continue
            telem = ctx.store["vehicle_telemetry"].get(veh["id"])
            if telem is None:
                continue

            entry: Record = {
                "id": veh["id"],
                "name": veh["name"],
                "externalIds": copy.deepcopy(veh.get("externalIds", {})),
            }
            for stype in raw_types:
                if stype == "gps":
                    loc = telem["location"]
                    entry["gps"] = {
                        "time": loc["time"],
                        "latitude": loc["latitude"],
                        "longitude": loc["longitude"],
                        "headingDegrees": loc["heading"],
                        "speedMilesPerHour": loc["speed"],
                        "reverseGeo": copy.deepcopy(loc["reverseGeo"]),
                    }
                elif stype in telem:
                    entry[stype] = copy.deepcopy(telem[stype])
            rows.append(entry)

        return paginate_list(rows, limit=limit, after=after)

    # -- Vehicles CRUD --------------------------------------------------------

    @app.get("/fleet/vehicles")
    async def list_vehicles(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        rows = [
            veh
            for veh in ctx.store["vehicles"].values()
            if visible_for_principal(principal, veh) and matches_tag_filter(veh, tag_ids)
        ]
        rows = _filter_time_after(rows, "createdAtTime", qp.get("createdAfterTime"))
        rows = _filter_time_after(rows, "updatedAtTime", qp.get("updatedAfterTime"))
        return paginate_list([strip_internal(r) for r in rows], limit=limit, after=after)

    @app.get("/fleet/vehicles/{vehicle_id}")
    async def get_vehicle(request: Request, vehicle_id: str) -> Record:
        principal = authenticate(request, ctx)
        veh = resolve_by_id_or_external(ctx.store["vehicles"], vehicle_id)
        if veh is None:
            raise raise_error(404, f"Vehicle '{vehicle_id}' not found.")
        require_depot_access(principal, veh, resource_name=f"vehicle '{vehicle_id}'")
        return {"data": strip_internal(veh)}

    @app.patch("/fleet/vehicles/{vehicle_id}")
    async def update_vehicle(request: Request, vehicle_id: str, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "modify vehicles")
        veh = resolve_by_id_or_external(ctx.store["vehicles"], vehicle_id)
        if veh is None:
            raise raise_error(404, f"Vehicle '{vehicle_id}' not found.")

        now_iso = isoformat_z(ctx.clock.now())
        for field in ("name", "notes", "licensePlate", "vin", "vehicleRegulationMode"):
            if field in body and body[field] is not None:
                veh[field] = str(body[field])

        if "externalIds" in body:
            if not isinstance(body["externalIds"], dict):
                raise raise_error(400, "'externalIds' must be a JSON object.")
            veh["externalIds"] = {str(k): str(v) for k, v in body["externalIds"].items()}

        if "tagIds" in body:
            if not isinstance(body["tagIds"], list):
                raise raise_error(400, "'tagIds' must be a list of tag IDs.")
            tags, depot_id = _resolve_tags(ctx, [str(t) for t in body["tagIds"]])
            veh["tags"] = tags
            if depot_id:
                veh["_depotId"] = depot_id

        if "staticAssignedDriverId" in body:
            prev_drv_ref = veh.get("staticAssignedDriver")
            if isinstance(prev_drv_ref, dict) and prev_drv_ref.get("id"):
                prev_drv = ctx.store["drivers"].get(prev_drv_ref["id"])
                if prev_drv and (prev_drv.get("staticAssignedVehicle") or {}).get("id") == veh["id"]:
                    prev_drv["staticAssignedVehicle"] = None
            raw_drv_id = body["staticAssignedDriverId"]
            if not raw_drv_id:
                veh["staticAssignedDriver"] = None
            else:
                drv = resolve_by_id_or_external(ctx.store["drivers"], str(raw_drv_id))
                if drv is None:
                    raise raise_error(404, f"Driver '{raw_drv_id}' not found.")
                veh["staticAssignedDriver"] = {"id": drv["id"], "name": drv["name"]}
                drv["staticAssignedVehicle"] = {"id": veh["id"], "name": veh["name"]}
                drv["updatedAtTime"] = now_iso

        if "odometerMeters" in body and body["odometerMeters"] is not None:
            try:
                odo = int(body["odometerMeters"])
                if odo < 0:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise raise_error(400, "'odometerMeters' must be a non-negative integer.") from exc
            telem = ctx.store["vehicle_telemetry"].get(veh["id"])
            if telem is not None:
                telem["obdOdometerMeters"] = {"time": now_iso, "value": odo}

        telem = ctx.store["vehicle_telemetry"].get(veh["id"])
        if telem is not None:
            telem["vehicleName"] = veh["name"]
            telem["_depotId"] = veh.get("_depotId")

        veh["updatedAtTime"] = now_iso
        return {"data": strip_internal(veh)}

    # -- Drivers CRUD ---------------------------------------------------------

    @app.get("/fleet/drivers")
    async def list_drivers(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        status_filter = qp.get("driverActivationStatus")
        if status_filter and status_filter not in ("active", "deactivated"):
            raise raise_error(400, "driverActivationStatus must be 'active' or 'deactivated'.")
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        rows = [
            drv
            for drv in ctx.store["drivers"].values()
            if visible_for_principal(principal, drv)
            and matches_tag_filter(drv, tag_ids)
            and (not status_filter or drv.get("driverActivationStatus") == status_filter)
        ]
        rows = _filter_time_after(rows, "createdAtTime", qp.get("createdAfterTime"))
        rows = _filter_time_after(rows, "updatedAtTime", qp.get("updatedAfterTime"))
        return paginate_list([strip_internal(r) for r in rows], limit=limit, after=after)

    @app.post("/fleet/drivers", status_code=201)
    async def create_driver(request: Request, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "create drivers")

        name = body.get("name")
        username = body.get("username")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "'name' is required.")
        if not isinstance(username, str) or not username.strip():
            raise raise_error(400, "'username' is required.")
        username_clean = username.strip()
        for existing in ctx.store["drivers"].values():
            if existing.get("username", "").lower() == username_clean.lower():
                raise raise_error(409, f"Driver username '{username_clean}' is already in use.")

        tags: list[Record] = []
        depot_id: str | None = None
        if "tagIds" in body and body["tagIds"] is not None:
            if not isinstance(body["tagIds"], list):
                raise raise_error(400, "'tagIds' must be a list of tag IDs.")
            tags, depot_id = _resolve_tags(ctx, [str(t) for t in body["tagIds"]])

        static_veh_ref: Record | None = None
        veh_to_link: Record | None = None
        if body.get("staticAssignedVehicleId"):
            veh_to_link = resolve_by_id_or_external(
                ctx.store["vehicles"], str(body["staticAssignedVehicleId"])
            )
            if veh_to_link is None:
                raise raise_error(404, f"Vehicle '{body['staticAssignedVehicleId']}' not found.")
            static_veh_ref = {"id": veh_to_link["id"], "name": veh_to_link["name"]}
            if depot_id is None:
                depot_id = veh_to_link.get("_depotId")

        if depot_id is None and ctx.world.fleet_depots:
            depot_id = ctx.world.fleet_depots[0].id
        if not tags and depot_id:
            tag_rec = next(
                (t for t in ctx.store["tags"].values() if t.get("_depotId") == depot_id),
                None,
            )
            if tag_rec is not None:
                tags = [{"id": tag_rec["id"], "name": tag_rec["name"]}]

        now_iso = isoformat_z(ctx.clock.now())
        did = new_samsara_id(ctx)
        eld_settings = body.get("eldSettings") or {
            "rulesets": [
                {
                    "break": "Property (off-duty/sleeper)",
                    "cycle": "USA 70 hour / 8 day",
                    "restart": "34-hour Restart",
                    "shift": "US Interstate Property",
                }
            ]
        }
        ext_ids = (
            {str(k): str(v) for k, v in body["externalIds"].items()}
            if isinstance(body.get("externalIds"), dict)
            else {}
        )
        if depot_id and "depotId" not in ext_ids:
            ext_ids["depotId"] = depot_id

        driver_rec: Record = {
            "id": did,
            "name": name.strip(),
            "username": username_clean,
            "phone": str(body.get("phone") or ""),
            "licenseNumber": str(body.get("licenseNumber") or ""),
            "licenseState": str(body.get("licenseState") or ""),
            "driverActivationStatus": str(body.get("driverActivationStatus") or "active"),
            "eldExempt": bool(body.get("eldExempt", False)),
            "eldSettings": eld_settings,
            "staticAssignedVehicle": static_veh_ref,
            "tags": tags,
            "timezone": str(body.get("timezone") or "America/New_York"),
            "notes": str(body.get("notes") or ""),
            "externalIds": ext_ids,
            "createdAtTime": now_iso,
            "updatedAtTime": now_iso,
            "_depotId": depot_id,
        }
        ctx.store["drivers"].put(driver_rec)

        if veh_to_link is not None:
            veh_to_link["staticAssignedDriver"] = {"id": did, "name": driver_rec["name"]}
            veh_to_link["updatedAtTime"] = now_iso

        # Initialize HOS clock and log for the new driver
        d_ref = {"id": did, "name": driver_rec["name"]}
        tag_id_list = [t["id"] for t in tags]
        ctx.store["hos_clocks"].put(
            {
                "id": did,
                "_depotId": depot_id,
                "tagIds": tag_id_list,
                "driver": d_ref,
                "currentVehicle": static_veh_ref,
                "currentDutyStatus": {"hosStatusType": "offDuty"},
                "clocks": {
                    "break": {"timeUntilBreakDurationMs": 28_800_000},
                    "drive": {"driveRemainingDurationMs": 39_600_000},
                    "shift": {"shiftRemainingDurationMs": 50_400_000},
                    "cycle": {
                        "cycleRemainingDurationMs": 252_000_000,
                        "cycleTomorrowDurationMs": 50_400_000,
                        "cycleStartedAtTime": now_iso,
                    },
                },
                "violations": {
                    "cycleViolationDurationMs": 0,
                    "shiftDrivingViolationDurationMs": 0,
                },
            }
        )
        ctx.store["hos_logs"].put(
            {
                "id": did,
                "_depotId": depot_id,
                "tagIds": tag_id_list,
                "driver": d_ref,
                "hosLogs": [
                    {
                        "hosStatusType": "offDuty",
                        "logStartTime": now_iso,
                        "logEndTime": None,
                        "logRecordedLocation": {"latitude": 0.0, "longitude": 0.0},
                        "vehicle": static_veh_ref,
                        "remark": "Driver created",
                    }
                ],
            }
        )
        return {"data": strip_internal(driver_rec)}

    @app.get("/fleet/drivers/{driver_id}")
    async def get_driver(request: Request, driver_id: str) -> Record:
        principal = authenticate(request, ctx)
        drv = resolve_by_id_or_external(ctx.store["drivers"], driver_id)
        if drv is None:
            raise raise_error(404, f"Driver '{driver_id}' not found.")
        require_depot_access(principal, drv, resource_name=f"driver '{driver_id}'")
        return {"data": strip_internal(drv)}

    @app.patch("/fleet/drivers/{driver_id}")
    async def update_driver(request: Request, driver_id: str, body: dict[str, Any]) -> Record:
        principal = authenticate(request, ctx)
        require_admin(principal, "modify drivers")
        drv = resolve_by_id_or_external(ctx.store["drivers"], driver_id)
        if drv is None:
            raise raise_error(404, f"Driver '{driver_id}' not found.")

        now_iso = isoformat_z(ctx.clock.now())
        if "username" in body and body["username"] is not None:
            new_u = str(body["username"]).strip()
            for other in ctx.store["drivers"].values():
                if other["id"] != drv["id"] and other.get("username", "").lower() == new_u.lower():
                    raise raise_error(409, f"Driver username '{new_u}' is already in use.")
            drv["username"] = new_u

        if "driverActivationStatus" in body and body["driverActivationStatus"] is not None:
            st = str(body["driverActivationStatus"])
            if st not in ("active", "deactivated"):
                raise raise_error(400, "driverActivationStatus must be 'active' or 'deactivated'.")
            drv["driverActivationStatus"] = st

        for field in ("name", "phone", "licenseNumber", "licenseState", "timezone", "notes"):
            if field in body and body[field] is not None:
                drv[field] = str(body[field])

        if "eldExempt" in body and isinstance(body["eldExempt"], bool):
            drv["eldExempt"] = body["eldExempt"]

        if "eldSettings" in body and isinstance(body["eldSettings"], dict):
            drv["eldSettings"] = body["eldSettings"]

        if "externalIds" in body:
            if not isinstance(body["externalIds"], dict):
                raise raise_error(400, "'externalIds' must be a JSON object.")
            drv["externalIds"] = {str(k): str(v) for k, v in body["externalIds"].items()}

        if "tagIds" in body:
            if not isinstance(body["tagIds"], list):
                raise raise_error(400, "'tagIds' must be a list of tag IDs.")
            tags, depot_id = _resolve_tags(ctx, [str(t) for t in body["tagIds"]])
            drv["tags"] = tags
            if depot_id:
                drv["_depotId"] = depot_id

        if "staticAssignedVehicleId" in body:
            prev_v_ref = drv.get("staticAssignedVehicle")
            if isinstance(prev_v_ref, dict) and prev_v_ref.get("id"):
                prev_v = ctx.store["vehicles"].get(prev_v_ref["id"])
                if prev_v and (prev_v.get("staticAssignedDriver") or {}).get("id") == drv["id"]:
                    prev_v["staticAssignedDriver"] = None
            raw_vid = body["staticAssignedVehicleId"]
            if not raw_vid:
                drv["staticAssignedVehicle"] = None
            else:
                veh = resolve_by_id_or_external(ctx.store["vehicles"], str(raw_vid))
                if veh is None:
                    raise raise_error(404, f"Vehicle '{raw_vid}' not found.")
                drv["staticAssignedVehicle"] = {"id": veh["id"], "name": veh["name"]}
                veh["staticAssignedDriver"] = {"id": drv["id"], "name": drv["name"]}
                veh["updatedAtTime"] = now_iso

        drv["updatedAtTime"] = now_iso

        # Keep HOS driver reference synced
        clock = ctx.store["hos_clocks"].get(drv["id"])
        if clock is not None:
            clock["driver"] = {"id": drv["id"], "name": drv["name"]}
            clock["currentVehicle"] = drv.get("staticAssignedVehicle")
            clock["_depotId"] = drv.get("_depotId")
            clock["tagIds"] = [t["id"] for t in drv.get("tags", [])]
        log = ctx.store["hos_logs"].get(drv["id"])
        if log is not None:
            log["driver"] = {"id": drv["id"], "name": drv["name"]}
            log["_depotId"] = drv.get("_depotId")
            log["tagIds"] = [t["id"] for t in drv.get("tags", [])]

        return {"data": strip_internal(drv)}

    # -- HOS (Hours of Service) -----------------------------------------------

    @app.get("/fleet/hos/clocks")
    async def hos_clocks(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        driver_ids = set(parse_csv_param(qp.get("driverIds")))
        tag_ids = set(parse_csv_param(qp.get("tagIds")) + parse_csv_param(qp.get("parentTagIds")))

        rows: list[Record] = []
        for rec in ctx.store["hos_clocks"].values():
            if not visible_for_principal(principal, rec):
                continue
            if driver_ids and rec["id"] not in driver_ids:
                continue
            if tag_ids and not matches_tag_filter(rec, tag_ids):
                continue
            wire = {
                "driver": copy.deepcopy(rec["driver"]),
                "currentVehicle": copy.deepcopy(rec["currentVehicle"]),
                "currentDutyStatus": copy.deepcopy(rec["currentDutyStatus"]),
                "clocks": copy.deepcopy(rec["clocks"]),
                "violations": copy.deepcopy(rec["violations"]),
            }
            rows.append(wire)
        return paginate_list(rows, limit=limit, after=after)

    @app.get("/fleet/hos/logs")
    async def hos_logs(request: Request) -> Record:
        principal = authenticate(request, ctx)
        qp = request.query_params
        limit = parse_limit(qp.get("limit"))
        after = qp.get("after")
        driver_ids = set(parse_csv_param(qp.get("driverIds")))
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
        for rec in ctx.store["hos_logs"].values():
            if not visible_for_principal(principal, rec):
                continue
            if driver_ids and rec["id"] not in driver_ids:
                continue
            if tag_ids and not matches_tag_filter(rec, tag_ids):
                continue

            entries = []
            for log_entry in rec["hosLogs"]:
                ls = parse_instant(log_entry["logStartTime"])
                le = parse_instant(log_entry["logEndTime"]) if log_entry.get("logEndTime") else None
                if start_dt and le is not None and le < start_dt:
                    continue
                if end_dt and ls > end_dt:
                    continue
                entries.append(copy.deepcopy(log_entry))

            rows.append(
                {
                    "driver": copy.deepcopy(rec["driver"]),
                    "hosLogs": entries,
                }
            )
        return paginate_list(rows, limit=limit, after=after)
