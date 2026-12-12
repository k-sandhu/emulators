"""Deterministic seeding of Samsara fleet, telematics, geofence, route, and HOS state from ``ctx.world``."""

from __future__ import annotations

from datetime import timedelta

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.samsara.common import (
    CITY_COORDS,
    append_location_event,
    append_route_audit,
    estimate_eta_iso,
    point_in_geofence,
    samsara_id,
)

STOP_STATE_MAP: dict[str, str] = {
    "unassigned": "unassigned",
    "assigned": "scheduled",
    "active": "enRoute",
    "completed": "completed",
}


def seed_samsara(ctx: ProviderContext) -> None:
    """Project Halcyon's fleet depots, vehicles, drivers, stops, and route plans into Samsara wire records."""
    world = ctx.world
    anchor = world.anchor
    anchor_iso = isoformat_z(anchor)
    shift_start_iso = isoformat_z(anchor + timedelta(hours=6))
    rest_start_iso = isoformat_z(anchor - timedelta(hours=2))

    # 1. Depot tags & depot addresses -----------------------------------------
    depot_by_id = {d.id: d for d in world.fleet_depots}
    tag_by_depot: dict[str, Record] = {}

    for depot in world.fleet_depots:
        tid = samsara_id("tag", depot.id)
        tag_rec: Record = {
            "id": tid,
            "name": depot.name,
            "externalIds": {"worldDepotId": depot.id, "officeId": depot.office_id},
            "_depotId": depot.id,
        }
        ctx.store["tags"].put(tag_rec)
        tag_by_depot[depot.id] = {"id": tid, "name": depot.name}

        aid = samsara_id("address", "depot", depot.id)
        ctx.store["addresses"].put(
            {
                "id": aid,
                "name": depot.name,
                "formattedAddress": depot.address.one_line(),
                "latitude": depot.latitude,
                "longitude": depot.longitude,
                "geofence": {
                    "circle": {
                        "latitude": depot.latitude,
                        "longitude": depot.longitude,
                        "radiusMeters": 250.0,
                    }
                },
                "addressTypes": ["yard"],
                "notes": f"Halcyon fleet depot ({depot.id})",
                "tags": [tag_by_depot[depot.id]],
                "externalIds": {"worldDepotId": depot.id, "officeId": depot.office_id},
                "createdAtTime": anchor_iso,
                "_depotId": depot.id,
            }
        )

    # 2. Client addresses & circular geofences --------------------------------
    stop_coords_by_client: dict[str, tuple[float, float]] = {}
    stop_depot_by_client: dict[str, str] = {}
    for stp in world.dispatch_stops:
        stop_coords_by_client.setdefault(stp.client_id, (stp.latitude, stp.longitude))
        stop_depot_by_client.setdefault(stp.client_id, stp.depot_id)

    client_addr_by_id: dict[str, Record] = {}
    for client in world.clients:
        aid = samsara_id("address", "client", client.id)
        coords = stop_coords_by_client.get(client.id)
        if coords is None:
            coords = CITY_COORDS.get(client.address.city.lower(), (43.6532, -79.3832))
        lat, lng = coords
        linked_depot = stop_depot_by_client.get(client.id)
        tags = [tag_by_depot[linked_depot]] if linked_depot and linked_depot in tag_by_depot else []
        addr_rec: Record = {
            "id": aid,
            "name": client.name,
            "formattedAddress": client.address.one_line(),
            "latitude": lat,
            "longitude": lng,
            "geofence": {
                "circle": {
                    "latitude": lat,
                    "longitude": lng,
                    "radiusMeters": 150.0,
                }
            },
            "addressTypes": ["customer"],
            "notes": f"Client site ({client.industry})",
            "tags": tags,
            "externalIds": {"worldClientId": client.id},
            "createdAtTime": anchor_iso,
        }
        ctx.store["addresses"].put(addr_rec)
        client_addr_by_id[client.id] = addr_rec

    # 3. Vehicles & Drivers (1-to-1 with world.fleet_vehicles / fleet_drivers)
    driver_by_vehicle_world_id = {d.vehicle_id: d for d in world.fleet_drivers}
    vehicle_by_world_id: dict[str, Record] = {}
    driver_by_world_id: dict[str, Record] = {}
    world_vehicle_by_id = {v.id: v for v in world.fleet_vehicles}

    for idx, v in enumerate(world.fleet_vehicles, start=1):
        vid = samsara_id("vehicle", v.id)
        depot = depot_by_id[v.depot_id]
        drv = driver_by_vehicle_world_id.get(v.id)
        assigned_driver_ref: Record | None = None
        if drv is not None:
            person = world.person(drv.person_id)
            assigned_driver_ref = {
                "id": samsara_id("driver", drv.id),
                "name": person.display_name,
            }

        serial = f"G9M-{stable_hash('vg', v.id, length=8).upper()}"
        veh_rec: Record = {
            "id": vid,
            "name": v.name,
            "vin": v.vin,
            "licensePlate": v.license_plate,
            "make": v.make,
            "model": v.model,
            "year": str(v.year),
            "serial": serial,
            "gateway": {"serial": serial, "model": "VG54-NA"},
            "vehicleRegulationMode": "regulated",
            "notes": f"Type: {v.vehicle_type} | Capacity: {v.capacity_units} | Status: {v.status}",
            "externalIds": {
                "worldVehicleId": v.id,
                "depotId": v.depot_id,
            },
            "staticAssignedDriver": assigned_driver_ref,
            "tags": [tag_by_depot[v.depot_id]],
            "createdAtTime": anchor_iso,
            "updatedAtTime": anchor_iso,
            "_depotId": v.depot_id,
        }
        ctx.store["vehicles"].put(veh_rec)
        vehicle_by_world_id[v.id] = veh_rec

        # Seed initial vehicle GPS location & telematics stats
        lat = drv.latitude if drv is not None else depot.latitude
        lng = drv.longitude if drv is not None else depot.longitude
        speed_mph = 32.5 if v.status == "active" else 0.0
        heading = float((idx * 37) % 360)
        engine_state = "On" if v.status == "active" else ("Idle" if v.status == "idle" else "Off")
        loc_time = isoformat_z(anchor + timedelta(hours=8, minutes=idx))
        reverse_geo = f"Near {depot.address.city}, {depot.address.state}"
        location_obj: Record = {
            "latitude": lat,
            "longitude": lng,
            "heading": heading,
            "speed": speed_mph,
            "reverseGeo": {"formattedLocation": reverse_geo},
            "time": loc_time,
        }
        ctx.store["vehicle_telemetry"].put(
            {
                "id": vid,
                "vehicleId": vid,
                "vehicleName": v.name,
                "_depotId": v.depot_id,
                "location": location_obj,
                "obdOdometerMeters": {"time": loc_time, "value": int(v.odometer_km * 1000)},
                "gpsOdometerMeters": {"time": loc_time, "value": int(v.odometer_km * 1000)},
                "fuelPercents": {"time": loc_time, "value": int(v.fuel_level_pct)},
                "engineStates": {"time": loc_time, "value": engine_state},
                "faultCodes": {"time": loc_time, "value": []},
            }
        )
        append_location_event(ctx, veh_rec, location_obj)

    for d in world.fleet_drivers:
        did = samsara_id("driver", d.id)
        person = world.person(d.person_id)
        depot = depot_by_id[d.depot_id]
        veh_rec = vehicle_by_world_id.get(d.vehicle_id)
        world_veh = world_vehicle_by_id.get(d.vehicle_id)

        driver_rec: Record = {
            "id": did,
            "name": person.display_name,
            "username": person.username,
            "phone": person.phone_mobile or person.phone_business or depot.address.country_code,
            "licenseNumber": d.license_number,
            "licenseState": depot.address.state,
            "driverActivationStatus": "active",
            "eldExempt": False,
            "eldSettings": {
                "rulesets": [
                    {
                        "break": "Property (off-duty/sleeper)",
                        "cycle": "USA 70 hour / 8 day",
                        "restart": "34-hour Restart",
                        "shift": "US Interstate Property",
                    }
                ]
            },
            "staticAssignedVehicle": (
                {"id": veh_rec["id"], "name": veh_rec["name"]} if veh_rec is not None else None
            ),
            "tags": [tag_by_depot[d.depot_id]],
            "timezone": depot.timezone,
            "notes": f"Office: {person.office_id or depot.office_id}",
            "externalIds": {
                "worldDriverId": d.id,
                "personId": d.person_id,
                "depotId": d.depot_id,
            },
            "createdAtTime": anchor_iso,
            "updatedAtTime": anchor_iso,
            "_depotId": d.depot_id,
        }
        ctx.store["drivers"].put(driver_rec)
        driver_by_world_id[d.id] = driver_rec

        # Seed HOS clocks & logs from FleetDriver
        if d.on_duty:
            duty_status = "driving" if (world_veh and world_veh.status == "active") else "onDuty"
        else:
            duty_status = "offDuty"
        drive_ms = int(d.hos_driving_remaining_min) * 60_000
        shift_ms = int(d.hos_shift_remaining_min) * 60_000
        cycle_ms = min(252_000_000, (int(d.hos_shift_remaining_min) + 2400) * 60_000)
        break_ms = min(28_800_000, drive_ms)

        v_ref = {"id": veh_rec["id"], "name": veh_rec["name"]} if veh_rec is not None else None
        d_ref = {"id": did, "name": person.display_name}

        ctx.store["hos_clocks"].put(
            {
                "id": did,
                "_depotId": d.depot_id,
                "tagIds": [tag_by_depot[d.depot_id]["id"]],
                "driver": d_ref,
                "currentVehicle": v_ref,
                "currentDutyStatus": {"hosStatusType": duty_status},
                "clocks": {
                    "break": {"timeUntilBreakDurationMs": break_ms},
                    "drive": {"driveRemainingDurationMs": drive_ms},
                    "shift": {"shiftRemainingDurationMs": shift_ms},
                    "cycle": {
                        "cycleRemainingDurationMs": cycle_ms,
                        "cycleTomorrowDurationMs": shift_ms,
                        "cycleStartedAtTime": isoformat_z(anchor - timedelta(days=4)),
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
                "_depotId": d.depot_id,
                "tagIds": [tag_by_depot[d.depot_id]["id"]],
                "driver": d_ref,
                "hosLogs": [
                    {
                        "hosStatusType": "offDuty",
                        "logStartTime": rest_start_iso,
                        "logEndTime": shift_start_iso,
                        "logRecordedLocation": {
                            "latitude": depot.latitude,
                            "longitude": depot.longitude,
                        },
                        "vehicle": v_ref,
                        "remark": "Pre-shift off-duty rest",
                    },
                    {
                        "hosStatusType": duty_status,
                        "logStartTime": shift_start_iso,
                        "logEndTime": None,
                        "logRecordedLocation": {
                            "latitude": d.latitude,
                            "longitude": d.longitude,
                        },
                        "vehicle": v_ref,
                        "remark": "Active dispatch shift" if d.on_duty else "Off-duty schedule",
                    },
                ],
            }
        )

    # 4. Snapshot initial vehicle geofence memberships -------------------------
    memberships: dict[str, list[str]] = {}
    all_addresses = ctx.store["addresses"].values()
    for telem in ctx.store["vehicle_telemetry"].values():
        loc = telem["location"]
        inside = [
            addr["id"]
            for addr in all_addresses
            if point_in_geofence(loc["latitude"], loc["longitude"], addr.get("geofence"))
        ]
        memberships[telem["vehicleId"]] = sorted(inside)
    ctx.store.meta["vehicle_geofences"] = memberships

    # 5. Dispatch Routes & Stops from world.route_plans & dispatch_stops ------
    stop_by_world_id = {s.id: s for s in world.dispatch_stops}
    for rp in world.route_plans:
        rid = samsara_id("route", rp.id)
        drv_rec = driver_by_world_id[rp.driver_id]
        veh_rec = vehicle_by_world_id[rp.vehicle_id]
        telem = ctx.store["vehicle_telemetry"].get(veh_rec["id"])
        veh_lat = telem["location"]["latitude"] if telem else depot_by_id[rp.depot_id].latitude
        veh_lng = telem["location"]["longitude"] if telem else depot_by_id[rp.depot_id].longitude

        stops_wire: list[Record] = []
        for stp_world_id in rp.stop_ids:
            stp = stop_by_world_id[stp_world_id]
            client = world.client(stp.client_id)
            addr_rec = client_addr_by_id[stp.client_id]
            sam_state = STOP_STATE_MAP.get(stp.state, "scheduled")
            sched_arr = isoformat_z(stp.window_start)
            sched_dep = isoformat_z(stp.window_start + timedelta(minutes=stp.service_minutes))

            actual_arr: str | None = None
            actual_dep: str | None = None
            eta: str | None = None
            if sam_state == "completed":
                comp_dt = stp.completed_at or (stp.window_start + timedelta(minutes=stp.service_minutes))
                actual_arr = isoformat_z(comp_dt - timedelta(minutes=stp.service_minutes))
                actual_dep = isoformat_z(comp_dt)
                eta = actual_arr
            elif sam_state in ("enRoute", "scheduled"):
                eta = estimate_eta_iso(
                    anchor + timedelta(hours=8),
                    veh_lat,
                    veh_lng,
                    stp.latitude,
                    stp.longitude,
                    speed_mph=30.0,
                )

            ext_ids: dict[str, str] = {
                "worldStopId": stp.id,
                "jobNumber": stp.job_number,
                "trackingCode": stp.tracking_code,
            }
            if stp.fulfillment_order_id:
                ext_ids["fulfillmentOrderId"] = stp.fulfillment_order_id

            stops_wire.append(
                {
                    "id": samsara_id("stop", stp.id),
                    "name": f"{client.name} ({stp.job_number})",
                    "address": {"id": addr_rec["id"], "name": addr_rec["name"]},
                    "singleUseLocation": {
                        "address": stp.address.one_line(),
                        "latitude": stp.latitude,
                        "longitude": stp.longitude,
                    },
                    "scheduledArrivalTime": sched_arr,
                    "scheduledDepartureTime": sched_dep,
                    "actualArrivalTime": actual_arr,
                    "actualDepartureTime": actual_dep,
                    "eta": eta,
                    "state": sam_state,
                    "notes": f"{stp.stop_type} | priority: {stp.priority} | qty: {stp.quantity}",
                    "externalIds": ext_ids,
                }
            )

        route_rec: Record = {
            "id": rid,
            "name": rp.name,
            "driver": {"id": drv_rec["id"], "name": drv_rec["name"]},
            "vehicle": {"id": veh_rec["id"], "name": veh_rec["name"]},
            "scheduledRouteStartTime": isoformat_z(rp.start_time),
            "scheduledRouteEndTime": isoformat_z(rp.end_time),
            "actualRouteStartTime": isoformat_z(rp.start_time)
            if rp.state in ("in_progress", "completed")
            else None,
            "actualRouteEndTime": isoformat_z(rp.end_time) if rp.state == "completed" else None,
            "stops": stops_wire,
            "notes": f"Seeded from {rp.id} ({rp.total_distance_km} km, {rp.total_duration_min} min)",
            "externalIds": {
                "worldRoutePlanId": rp.id,
                "depotId": rp.depot_id,
            },
            "settings": {
                "routeCompletionCondition": "departLastStop",
                "routeStartingCondition": "departFirstStop",
            },
            "tagIds": [tag_by_depot[rp.depot_id]["id"]],
            "_depotId": rp.depot_id,
        }
        ctx.store["routes"].put(route_rec)
        append_route_audit(ctx, route_rec, "routeCreated", happened_at=anchor_iso)
