"""Deterministic seeding of Onfleet entities from ``ctx.world``."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.onfleet.common import (
    CITY_COORDS,
    OFFICE_TEAM_META,
    STATE_ACTIVE,
    STATE_ASSIGNED,
    STATE_COMPLETED,
    STATE_UNASSIGNED,
    city_coords_with_offset,
    container_key,
    dt_to_ms,
    estimate_travel_seconds,
    haversine_meters,
    onfleet_id_from,
    parse_street_address,
    recompute_route_plan_metrics,
    short_id_from,
)

# Regional standard dispatch managers (person IDs from world.active_employees).
TEAM_MANAGER_PIDS: dict[str, tuple[str, ...]] = {
    "toronto": ("p004", "p006"),
    "new_york": ("p005", "p018"),
    "chicago": ("p012", "p021"),
    "london": ("p022",),
}

VEHICLE_SPECS: tuple[tuple[str, str, str, int], ...] = (
    ("CAR", "2025 Toyota Prius Hybrid", "Silver", 10),
    ("TRUCK", "2024 Ford E-Transit Cargo Van", "White", 25),
    ("MOTORCYCLE", "2024 Honda CB500X Courier", "Blue", 5),
    ("BICYCLE", "2025 Urban Arrow Cargo E-Bike", "Black", 3),
)


def _webhook_secret(seed: str, org_id: str) -> str:
    """Deterministic 128-character hex webhook secret (64 bytes)."""
    a = hashlib.sha256(f"{seed}:{org_id}:whsec:1".encode()).hexdigest()
    b = hashlib.sha256(f"{seed}:{org_id}:whsec:2".encode()).hexdigest()
    return a + b


def _empty_completion_details() -> dict[str, Any]:
    return {
        "failureNotes": "",
        "failureReason": "NONE",
        "events": [],
        "actions": [],
        "time": None,
        "firstLocation": [],
        "lastLocation": [],
        "unavailableAttachments": [],
        "signatureUploadId": None,
        "photoUploadIds": [],
        "notes": "",
    }


def _office_for_client(city: str, country_code: str, index: int) -> str:
    c = city.strip().lower()
    if country_code == "GB" or c == "london":
        return "london"
    if c in ("toronto", "waterloo", "ottawa", "halifax", "calgary", "vancouver", "montréal", "montreal"):
        return "toronto"
    if c in ("new york", "brooklyn", "boston", "miami", "asheville"):
        return "new_york"
    if c in ("chicago", "madison", "cleveland", "columbus", "denver", "boulder", "austin"):
        return "chicago"
    offices = ("toronto", "new_york", "chicago", "london")
    return offices[index % len(offices)]


def seed_onfleet(ctx: ProviderContext) -> None:
    world = ctx.world
    anchor = world.anchor
    created_base = dt_to_ms(anchor - timedelta(days=180))
    now_anchor_ms = dt_to_ms(anchor)

    # 1. Organization
    org_id = onfleet_id_from("onfleet", "org", world.org.slug)
    wh_secret = _webhook_secret(world.seed, org_id)
    ctx.store.meta["org_id"] = org_id
    ctx.store.meta["webhook_secret"] = wh_secret
    ctx.store.meta["eta_notified"] = {}

    org_record: Record = {
        "id": org_id,
        "timeCreated": created_base,
        "timeLastModified": now_anchor_ms,
        "name": world.org.name,
        "email": f"dispatch@{world.org.domain}",
        "country": world.org.address.country,
        "timezone": world.offices[0].timezone if world.offices else "America/Toronto",
        "image": None,
        "delegatees": [],
    }
    ctx.store["organizations"].put(org_record)
    ctx.store["containers"].put(
        {
            "id": container_key("organizations", org_id),
            "entityId": org_id,
            "timeCreated": created_base,
            "timeLastModified": now_anchor_ms,
            "organization": org_id,
            "type": "ORGANIZATION",
            "tasks": [],
        }
    )

    # 2. Hubs & Teams (one hub + one regional team per world office)
    office_to_hub: dict[str, str] = {}
    office_to_team: dict[str, str] = {}
    hub_coords: dict[str, list[float]] = {}

    for office in world.offices:
        hub_id = onfleet_id_from("onfleet", "hub", office.id)
        team_id = onfleet_id_from("onfleet", "team", office.id)
        office_to_hub[office.id] = hub_id
        office_to_team[office.id] = team_id

        coords = list(CITY_COORDS.get(office.address.city.lower(), CITY_COORDS["toronto"]))
        hub_coords[office.id] = coords

        hub_rec: Record = {
            "id": hub_id,
            "name": f"{office.name} Depot",
            "location": coords,
            "address": parse_street_address(
                office.address.street,
                city=office.address.city,
                state=office.address.state,
                postal_code=office.address.postal_code,
                country=office.address.country,
            ),
            "teams": [team_id],
        }
        ctx.store["hubs"].put(hub_rec)

        team_name, _ = OFFICE_TEAM_META.get(office.id, (f"{office.name} Fleet", office.timezone))
        team_rec: Record = {
            "id": team_id,
            "timeCreated": created_base,
            "timeLastModified": now_anchor_ms,
            "name": team_name,
            "workers": [],
            "managers": [],
            "hub": hub_id,
            "enableSelfAssignment": office.id in ("toronto", "new_york"),
        }
        ctx.store["teams"].put(team_rec)
        ctx.store["containers"].put(
            {
                "id": container_key("teams", team_id),
                "entityId": team_id,
                "timeCreated": created_base,
                "timeLastModified": now_anchor_ms,
                "organization": org_id,
                "type": "TEAM",
                "team": team_id,
                "tasks": [],
            }
        )

    # 3. Administrators (super admins from is_admin + standard managers per regional team)
    reserved_pids: set[str] = set()
    super_admin_id: str | None = None

    for emp in world.active_employees:
        if emp.is_admin:
            admin_id = onfleet_id_from("onfleet", "admin", emp.id)
            if super_admin_id is None:
                super_admin_id = admin_id
            reserved_pids.add(emp.id)
            ctx.store["admins"].put(
                {
                    "id": admin_id,
                    "timeCreated": created_base,
                    "timeLastModified": now_anchor_ms,
                    "organization": org_id,
                    "email": emp.email,
                    "type": "super",
                    "name": emp.display_name,
                    "isActive": True,
                    "isReadOnly": False,
                    "phone": emp.phone_mobile or emp.phone_business or "+14165550199",
                    "teams": [],
                    "metadata": [{"name": "worldPersonId", "type": "string", "value": emp.id}],
                }
            )
            ctx.store["_admin_users"].put({"id": emp.id, "admin_id": admin_id, "email": emp.email})

    for office_id, pids in TEAM_MANAGER_PIDS.items():
        team_id = office_to_team.get(office_id)
        if not team_id:
            continue
        team_rec = ctx.store["teams"].get(team_id)
        assert team_rec is not None
        for pid in pids:
            try:
                emp = world.person(pid)
            except KeyError:
                continue
            if not emp.active or emp.id in reserved_pids:
                continue
            reserved_pids.add(emp.id)
            admin_id = onfleet_id_from("onfleet", "admin", emp.id)
            ctx.store["admins"].put(
                {
                    "id": admin_id,
                    "timeCreated": created_base,
                    "timeLastModified": now_anchor_ms,
                    "organization": org_id,
                    "email": emp.email,
                    "type": "standard",
                    "name": emp.display_name,
                    "isActive": True,
                    "isReadOnly": False,
                    "phone": emp.phone_mobile or emp.phone_business or "+14165550198",
                    "teams": [team_id],
                    "metadata": [{"name": "worldPersonId", "type": "string", "value": emp.id}],
                }
            )
            ctx.store["_admin_users"].put({"id": emp.id, "admin_id": admin_id, "email": emp.email})
            team_rec["managers"].append(admin_id)

    # 4. Workers (~12 drivers from ctx.world.active_employees, 3 per regional team)
    candidate_pool = [e for e in world.active_employees if e.id not in reserved_pids]
    used_worker_pids: set[str] = set()
    team_workers: dict[str, list[Record]] = {oid: [] for oid in office_to_team}

    # First pass: assign employees from matching office (up to 3 per team)
    for office in world.offices:
        for emp in candidate_pool:
            if len(team_workers[office.id]) >= 3:
                break
            if emp.office_id == office.id and emp.id not in used_worker_pids:
                used_worker_pids.add(emp.id)
                team_workers[office.id].append({"emp": emp, "office": office})

    # Second pass: fill any team with fewer than 3 drivers (e.g. London) from remaining active employees
    for office in world.offices:
        for emp in candidate_pool:
            if len(team_workers[office.id]) >= 3:
                break
            if emp.id not in used_worker_pids:
                used_worker_pids.add(emp.id)
                team_workers[office.id].append({"emp": emp, "office": office})

    office_worker_ids: dict[str, list[str]] = {oid: [] for oid in office_to_team}
    worker_index = 0
    for office in world.offices:
        team_id = office_to_team[office.id]
        team_rec = ctx.store["teams"].get(team_id)
        assert team_rec is not None
        for slot, entry in enumerate(team_workers[office.id]):
            emp = entry["emp"]
            worker_id = onfleet_id_from("onfleet", "worker", emp.id)
            vehicle_id = onfleet_id_from("onfleet", "vehicle", emp.id)
            vtype, vdesc, vcolor, vcap = VEHICLE_SPECS[(worker_index + slot) % len(VEHICLE_SPECS)]
            loc = city_coords_with_offset(office.address.city, "worker", emp.id, spread=0.015)
            on_duty = slot < 2  # 2 of 3 drivers on duty per team
            plate_prefix = {"toronto": "ON", "new_york": "NY", "chicago": "IL", "london": "LD"}[office.id]
            plate = f"{plate_prefix}-{100 + worker_index * 7}"

            shift_start = dt_to_ms(anchor.replace(hour=8, minute=0, second=0, microsecond=0))
            shift_end = dt_to_ms(anchor.replace(hour=17, minute=0, second=0, microsecond=0))
            worker_rec: Record = {
                "id": worker_id,
                "timeCreated": created_base,
                "timeLastModified": now_anchor_ms,
                "organization": org_id,
                "name": emp.display_name,
                "displayName": emp.display_name,
                "phone": emp.phone_mobile or emp.phone_business or f"+141655501{10 + worker_index:02d}",
                "activeTask": None,
                "tasks": [],
                "onDuty": on_duty,
                "timeLastSeen": now_anchor_ms - (slot * 90_000),
                "capacity": vcap,
                "userData": {"appVersion": "2.48.0", "batteryLevel": 0.92 - slot * 0.05},
                "accountStatus": "ACCEPTED",
                "metadata": [
                    {"name": "worldPersonId", "type": "string", "value": emp.id},
                    {"name": "office", "type": "string", "value": office.id},
                ],
                "timezone": office.timezone,
                "imageUrl": None,
                "teams": [team_id],
                "delayTime": None,
                "location": loc,
                "vehicle": {
                    "id": vehicle_id,
                    "type": vtype,
                    "description": vdesc,
                    "licensePlate": plate,
                    "color": vcolor,
                    "timeLastModified": now_anchor_ms,
                },
                "analytics": {
                    "events": {
                        "completed": 0,
                        "failed": 0,
                    },
                    "distances": {
                        "enroute": 0.0,
                        "idle": 1200.0 + worker_index * 150.0,
                    },
                    "times": {
                        "enroute": 0,
                        "idle": 900,
                    },
                },
            }
            ctx.store["workers"].put(worker_rec)
            ctx.store["worker_schedules"].put(
                {
                    "id": worker_id,
                    "entries": [
                        {
                            "date": anchor.strftime("%Y-%m-%d"),
                            "timezone": office.timezone,
                            "shifts": [[shift_start, shift_end]],
                        }
                    ],
                }
            )
            ctx.store["containers"].put(
                {
                    "id": container_key("workers", worker_id),
                    "entityId": worker_id,
                    "timeCreated": created_base,
                    "timeLastModified": now_anchor_ms,
                    "organization": org_id,
                    "type": "WORKER",
                    "worker": worker_id,
                    "activeTask": None,
                    "tasks": [],
                }
            )
            team_rec["workers"].append(worker_id)
            office_worker_ids[office.id].append(worker_id)
            worker_index += 1

    # 5. Recipients & Destinations from ctx.world.clients and primary contacts
    client_destinations: list[tuple[str, Record, Record, str]] = []
    for idx, client in enumerate(world.clients):
        contact = world.person(client.primary_contact_id)
        rec_id = onfleet_id_from("onfleet", "recipient", contact.id)
        phone = contact.phone_mobile or contact.phone_business or client.phone
        recipient_rec: Record = {
            "id": rec_id,
            "organization": org_id,
            "timeCreated": created_base + idx * 1000,
            "timeLastModified": now_anchor_ms,
            "name": contact.display_name,
            "phone": phone,
            "notes": f"{client.name} ({client.industry})",
            "skipSMSNotifications": False,
            "metadata": [
                {"name": "clientId", "type": "string", "value": client.id},
                {"name": "company", "type": "string", "value": client.name},
            ],
        }
        ctx.store["recipients"].put(recipient_rec)

        dest_id = onfleet_id_from("onfleet", "destination", client.id)
        office_id = _office_for_client(client.address.city, client.address.country_code, idx)
        dest_loc = city_coords_with_offset(client.address.city, "dest", client.id, spread=0.025)
        dest_rec: Record = {
            "id": dest_id,
            "timeCreated": created_base + idx * 1000,
            "timeLastModified": now_anchor_ms,
            "location": dest_loc,
            "address": parse_street_address(
                client.address.street,
                city=client.address.city,
                state=client.address.state,
                postal_code=client.address.postal_code,
                country=client.address.country,
            ),
            "notes": f"Deliver to reception at {client.name}",
            "metadata": [{"name": "clientId", "type": "string", "value": client.id}],
        }
        ctx.store["destinations"].put(dest_rec)
        client_destinations.append((office_id, dest_rec, recipient_rec, client.name))

    # 6. Tasks (24 tasks across states 0, 1, 2, 3, including linked pickup->dropoff pairs)
    # Assign regional hub-local coordinates for smooth routing/dispatch tests.
    creator_id = super_admin_id or org_id
    offices_order = [o.id for o in world.offices]

    # Pre-plan 24 task blueprints:
    # 0..5:   State 3 Completed (including pair 0 pickup -> 1 dropoff)
    # 6..9:   State 2 Active (one per office's lead on-duty driver; 6 is a pickup with dependent 10)
    # 10..17: State 1 Assigned (2 per office across on-duty drivers; 10 depends on 6; 12 pickup -> 13 dropoff)
    # 18..23: State 0 Unassigned (18..21 in regional team containers, 22..23 in org unassigned container)
    created_task_ids: list[str] = []
    for i in range(24):
        task_id = onfleet_id_from("onfleet", "task", i)
        created_task_ids.append(task_id)

    for i in range(24):
        task_id = created_task_ids[i]
        short_id = short_id_from("onfleet", "task-short", i)
        _, base_dest, recipient_rec, client_name = client_destinations[i % len(client_destinations)]

        if i < 6:
            state = STATE_COMPLETED
            office_id = offices_order[i % len(offices_order)]
        elif i < 10:
            state = STATE_ACTIVE
            office_id = offices_order[i - 6]
        elif i < 18:
            state = STATE_ASSIGNED
            office_id = offices_order[(i - 10) % len(offices_order)]
        else:
            state = STATE_UNASSIGNED
            office_id = offices_order[(i - 18) % len(offices_order)]

        office = world.office(office_id)
        team_id = office_to_team[office_id]

        # Build a city-local destination copy near the assigned office hub for tasks whose client
        # lives in another city, while preserving the real client's destination for matching cities.
        dest_obj = dict(base_dest)
        if base_dest["address"]["city"].lower() != office.address.city.lower():
            local_dest_id = onfleet_id_from("onfleet", "task-dest", i)
            local_loc = city_coords_with_offset(office.address.city, "task", i, spread=0.03)
            dest_obj = {
                "id": local_dest_id,
                "timeCreated": dt_to_ms(anchor - timedelta(hours=12 - (i % 8))),
                "timeLastModified": now_anchor_ms,
                "location": local_loc,
                "address": {
                    **base_dest["address"],
                    "city": office.address.city,
                    "state": office.address.state,
                    "country": office.address.country,
                },
                "notes": f"Regional courier stop for {client_name}",
                "metadata": list(base_dest["metadata"]),
            }
            ctx.store["destinations"].put(dest_obj)

        pickup_task = i in (0, 6, 12, 18)
        dependencies: list[str] = []
        if i == 1:
            dependencies = [created_task_ids[0]]  # completed dropoff depending on completed pickup
        elif i == 10:
            dependencies = [created_task_ids[6]]  # assigned dropoff depending on active pickup
        elif i == 13:
            dependencies = [created_task_ids[12]]  # assigned dropoff depending on assigned pickup
        elif i == 19:
            dependencies = [created_task_ids[18]]  # unassigned dropoff depending on unassigned pickup

        t_created = dt_to_ms(anchor - timedelta(hours=6) + timedelta(minutes=i * 10))
        comp_after = (
            dt_to_ms(anchor - timedelta(hours=1)) if i >= 6 else dt_to_ms(anchor - timedelta(hours=5))
        )
        comp_before = (
            dt_to_ms(anchor + timedelta(hours=6)) if i >= 6 else dt_to_ms(anchor - timedelta(hours=1))
        )

        worker_id: str | None = None
        container_ref: dict[str, str]
        eta: int | None = None
        est_arrival: int | None = None
        completion_details = _empty_completion_details()

        if state == STATE_COMPLETED:
            worker_id = office_worker_ids[office_id][i % 2]
            container_ref = {"type": "WORKER", "worker": worker_id}
            comp_time = dt_to_ms(anchor - timedelta(hours=2) + timedelta(minutes=i * 12))
            completion_details = {
                "success": True,
                "failureNotes": "",
                "failureReason": "NONE",
                "events": [
                    {"name": "start", "time": comp_time - 900_000, "location": hub_coords[office_id]},
                    {"name": "arrival", "time": comp_time - 120_000, "location": dest_obj["location"]},
                ],
                "actions": [],
                "time": comp_time,
                "firstLocation": hub_coords[office_id],
                "lastLocation": dest_obj["location"],
                "unavailableAttachments": [],
                "signatureUploadId": onfleet_id_from("onfleet", "sig", i),
                "photoUploadIds": [onfleet_id_from("onfleet", "photo", i)],
                "notes": f"Signed at {client_name} front desk.",
            }
            worker_rec = ctx.store["workers"].get(worker_id)
            assert worker_rec is not None
            dist_m = haversine_meters(worker_rec["location"], dest_obj["location"])
            worker_rec["analytics"]["events"]["completed"] += 1
            worker_rec["analytics"]["distances"]["enroute"] = round(
                worker_rec["analytics"]["distances"]["enroute"] + dist_m, 1
            )
            worker_rec["analytics"]["times"]["enroute"] += estimate_travel_seconds(
                dist_m, worker_rec["vehicle"]["type"]
            )
        elif state == STATE_ACTIVE:
            worker_id = office_worker_ids[office_id][0]
            container_ref = {"type": "WORKER", "worker": worker_id}
            worker_rec = ctx.store["workers"].get(worker_id)
            assert worker_rec is not None
            worker_rec["activeTask"] = task_id
            worker_rec["tasks"].append(task_id)
            w_cont = ctx.store["containers"].get(container_key("workers", worker_id))
            assert w_cont is not None
            w_cont["activeTask"] = task_id
            w_cont["tasks"].append(task_id)
            dist_m = haversine_meters(worker_rec["location"], dest_obj["location"])
            eta_s = estimate_travel_seconds(dist_m, worker_rec["vehicle"]["type"])
            est_arrival = now_anchor_ms + eta_s * 1000
            eta = est_arrival
            completion_details["events"] = [
                {"name": "start", "time": now_anchor_ms - 300_000, "location": list(worker_rec["location"])}
            ]
        elif state == STATE_ASSIGNED:
            # Spread across the 2 on-duty workers per office; keep dependency pairs on same driver.
            if i == 10:
                worker_id = office_worker_ids[offices_order[0]][0]
                office_id = offices_order[0]
            elif i == 13:
                worker_id = office_worker_ids[offices_order[(12 - 10) % len(offices_order)]][1]
                office_id = offices_order[(12 - 10) % len(offices_order)]
            else:
                slot = 0 if i < 14 else 1
                worker_id = office_worker_ids[office_id][slot]
            container_ref = {"type": "WORKER", "worker": worker_id}
            worker_rec = ctx.store["workers"].get(worker_id)
            assert worker_rec is not None
            worker_rec["tasks"].append(task_id)
            w_cont = ctx.store["containers"].get(container_key("workers", worker_id))
            assert w_cont is not None
            w_cont["tasks"].append(task_id)
        else:
            # Unassigned: 18..21 go to team containers (one per team), 22..23 go to org container.
            if i < 22:
                container_ref = {"type": "TEAM", "team": team_id}
                t_cont = ctx.store["containers"].get(container_key("teams", team_id))
                assert t_cont is not None
                t_cont["tasks"].append(task_id)
            else:
                container_ref = {"type": "ORGANIZATION", "organization": org_id}
                o_cont = ctx.store["containers"].get(container_key("organizations", org_id))
                assert o_cont is not None
                o_cont["tasks"].append(task_id)

        task_rec: Record = {
            "id": task_id,
            "timeCreated": t_created,
            "timeLastModified": now_anchor_ms,
            "organization": org_id,
            "shortId": short_id,
            "trackingURL": f"https://onfleet.com/track/{short_id}",
            "worker": worker_id,
            "merchant": org_id,
            "executor": org_id,
            "creator": creator_id,
            "dependencies": dependencies,
            "state": state,
            "completeAfter": comp_after,
            "completeBefore": comp_before,
            "pickupTask": pickup_task,
            "notes": f"{'Pickup' if pickup_task else 'Delivery'} courier package for {client_name}.",
            "completionDetails": completion_details,
            "feedback": [],
            "metadata": [
                {"name": "region", "type": "string", "value": office_id},
                {"name": "priority", "type": "string", "value": "express" if i % 3 == 0 else "standard"},
            ],
            "overrides": {},
            "quantity": (i % 4) + 1,
            "additionalQuantities": {"quantityA": 0, "quantityB": 0, "quantityC": 0},
            "serviceTime": 300 if pickup_task else 180,
            "identity": {"failedScanCount": 0, "checksum": None},
            "appearance": {"triangleColor": None},
            "requirements": {
                "signature": not pickup_task and i % 2 == 0,
                "photo": i % 3 == 0,
                "notes": False,
                "minimumAge": None,
            },
            "barcodes": {
                "required": [{"data": f"HAL-{1000 + i}", "blockCompletion": False}] if i % 4 == 0 else [],
                "captured": [],
            },
            "container": container_ref,
            "recipients": [dict(recipient_rec)],
            "destination": dest_obj,
            "eta": eta,
            "trackingViewed": state in (STATE_ACTIVE, STATE_COMPLETED),
            "estimatedCompletionTime": (est_arrival + 180_000) if est_arrival else None,
            "estimatedArrivalTime": est_arrival,
        }
        ctx.store["tasks"].put(task_rec)

    # 7. Route Plans (2 seeded plans: Toronto active route, New York pending route)
    to_worker = ctx.store["workers"].get(office_worker_ids["toronto"][0])
    ny_worker = ctx.store["workers"].get(office_worker_ids["new_york"][1])
    for idx, (name, office_id, worker_rec) in enumerate(
        (
            ("Toronto Morning Courier Route", "toronto", to_worker),
            ("New York Afternoon Dispatch Route", "new_york", ny_worker),
        )
    ):
        if worker_rec is None:
            continue
        plan_id = onfleet_id_from("onfleet", "route-plan", idx)
        team_id = office_to_team[office_id]
        plan_rec: Record = {
            "id": plan_id,
            "shortId": short_id_from("onfleet", "route-plan-short", idx),
            "name": name,
            "timeCreated": dt_to_ms(anchor - timedelta(hours=3)),
            "timeLastModified": now_anchor_ms,
            "startTime": dt_to_ms(anchor - timedelta(hours=1)),
            "endTime": None,
            "organization": org_id,
            "worker": worker_rec["id"],
            "team": team_id,
            "tasks": list(worker_rec["tasks"]),
            "taskStates": [],
            "state": "pending",
            "vehicleType": worker_rec["vehicle"]["type"],
            "totalDistanceMeters": 0.0,
            "totalDurationSeconds": 0,
            "timezone": worker_rec["timezone"],
        }
        recompute_route_plan_metrics(ctx, plan_rec)
        ctx.store["route_plans"].put(plan_rec)
