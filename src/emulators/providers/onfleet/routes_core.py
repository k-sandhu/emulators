"""Core entity routes: auth, organization, admins, hubs, teams, workers, destinations, recipients."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Body, FastAPI, Query, Request

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.onfleet.common import (
    STATE_ACTIVE,
    VEHICLE_TYPES,
    authenticate,
    city_coords_with_offset,
    container_key,
    emit_webhook,
    ensure_container,
    haversine_meters,
    new_onfleet_id,
    now_ms,
    parse_street_address,
    raise_error,
    render_task,
    require_super,
    require_team_access,
    require_worker_access,
    validate_location,
)


def _normalize_phone(phone: str) -> str:
    cleaned = re.sub(r"[\s\-().]+", "", phone.strip())
    if cleaned and not cleaned.startswith("+") and len(cleaned) == 10 and cleaned.isdigit():
        return "+1" + cleaned
    return cleaned


def resolve_or_create_destination(ctx: ProviderContext, raw: Any) -> Record:
    """Resolve an existing destination ID or create a new Destination record from a dict."""
    if isinstance(raw, str):
        dest = ctx.store["destinations"].get(raw)
        if dest is None:
            raise raise_error(404, "ResourceNotFound", f"Destination '{raw}' not found.")
        return dest
    if not isinstance(raw, dict):
        raise raise_error(400, "InvalidArgument", "Destination must be an ID string or object.")

    addr_in = raw.get("address")
    if isinstance(addr_in, dict) and isinstance(addr_in.get("unparsed"), str) and addr_in["unparsed"].strip():
        parts = [p.strip() for p in addr_in["unparsed"].split(",")]
        street_part = parts[0] if parts else ""
        city_part = parts[1] if len(parts) > 1 else "Toronto"
        state_zip = parts[2].split() if len(parts) > 2 else []
        state_part = state_zip[0] if state_zip else ""
        postal_part = " ".join(state_zip[1:]) if len(state_zip) > 1 else ""
        country_part = parts[3] if len(parts) > 3 else "United States"
        address = parse_street_address(
            street_part,
            city=city_part,
            state=state_part,
            postal_code=postal_part,
            country=country_part,
        )
    elif isinstance(addr_in, dict):
        address = {
            "apartment": str(addr_in.get("apartment", "")),
            "state": str(addr_in.get("state", "")),
            "postalCode": str(addr_in.get("postalCode", "")),
            "country": str(addr_in.get("country", "")),
            "city": str(addr_in.get("city", "")),
            "street": str(addr_in.get("street", "")),
            "number": str(addr_in.get("number", "")),
        }
    else:
        raise raise_error(400, "InvalidArgument", "Destination requires an 'address' object.")

    if "location" in raw and raw["location"] is not None:
        loc = validate_location(raw["location"])
    else:
        loc = city_coords_with_offset(
            address.get("city") or "Toronto",
            address.get("number", ""),
            address.get("street", ""),
            address.get("postalCode", ""),
        )

    now = now_ms(ctx)
    dest_id = new_onfleet_id(ctx)
    dest: Record = {
        "id": dest_id,
        "timeCreated": now,
        "timeLastModified": now,
        "location": loc,
        "address": address,
        "notes": str(raw.get("notes", "")),
        "metadata": list(raw.get("metadata") or []),
    }
    ctx.store["destinations"].put(dest)
    return dest


def resolve_or_create_recipient(ctx: ProviderContext, raw: Any) -> Record:
    """Resolve an existing recipient ID or create/update a Recipient from a dict."""
    if isinstance(raw, str):
        rec = ctx.store["recipients"].get(raw)
        if rec is None:
            raise raise_error(404, "ResourceNotFound", f"Recipient '{raw}' not found.")
        return rec
    if not isinstance(raw, dict):
        raise raise_error(400, "InvalidArgument", "Recipient must be an ID string or object.")

    name = raw.get("name")
    phone = raw.get("phone")
    if not isinstance(name, str) or not name.strip():
        raise raise_error(400, "InvalidArgument", "Recipient 'name' is required.")
    if not isinstance(phone, str) or not phone.strip():
        raise raise_error(400, "InvalidArgument", "Recipient 'phone' is required.")

    norm_phone = _normalize_phone(phone)
    now = now_ms(ctx)
    # Reuse existing recipient with matching phone if present (Onfleet upsert behavior).
    for existing in ctx.store["recipients"]:
        if _normalize_phone(existing["phone"]) == norm_phone:
            existing["name"] = name.strip()
            if "notes" in raw:
                existing["notes"] = str(raw["notes"])
            if "skipSMSNotifications" in raw:
                existing["skipSMSNotifications"] = bool(raw["skipSMSNotifications"])
            if "metadata" in raw and isinstance(raw["metadata"], list):
                existing["metadata"] = list(raw["metadata"])
            existing["timeLastModified"] = now
            return existing

    rec_id = new_onfleet_id(ctx)
    rec: Record = {
        "id": rec_id,
        "organization": ctx.store.meta["org_id"],
        "timeCreated": now,
        "timeLastModified": now,
        "name": name.strip(),
        "phone": norm_phone,
        "notes": str(raw.get("notes", "")),
        "skipSMSNotifications": bool(raw.get("skipSMSNotifications", False)),
        "metadata": list(raw.get("metadata") or []),
    }
    ctx.store["recipients"].put(rec)
    return rec


def register_core_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Auth test ------------------------------------------------------------

    @app.get("/api/v2/auth/test")
    async def auth_test(request: Request) -> Record:
        auth = authenticate(request, ctx)
        org = ctx.store["organizations"].get(ctx.store.meta["org_id"])
        assert org is not None
        return {"message": f"Hello organization '{org['name']}' with key '{auth.key_label}'."}

    # -- Organization ---------------------------------------------------------

    @app.get("/api/v2/organization")
    async def get_organization(request: Request) -> Record:
        authenticate(request, ctx)
        org = ctx.store["organizations"].get(ctx.store.meta["org_id"])
        assert org is not None
        return org

    @app.get("/api/v2/organizations/{org_id}")
    async def get_organization_by_id(request: Request, org_id: str) -> Record:
        authenticate(request, ctx)
        org = ctx.store["organizations"].get(org_id)
        if org is None:
            raise raise_error(404, "ResourceNotFound", f"Organization '{org_id}' not found.")
        return org

    # -- Administrators -------------------------------------------------------

    @app.get("/api/v2/admins")
    async def list_admins(request: Request) -> list[Record]:
        auth = authenticate(request, ctx)
        if auth.is_super:
            return ctx.store["admins"].values()
        return [
            a
            for a in ctx.store["admins"]
            if a["id"] == auth.admin_id
            or (auth.team_ids and set(a.get("teams", [])).intersection(auth.team_ids))
        ]

    @app.post("/api/v2/admins")
    async def create_admin(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "creating administrators")
        name = body.get("name")
        email = body.get("email")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "InvalidArgument", "Administrator 'name' is required.")
        if not isinstance(email, str) or "@" not in email:
            raise raise_error(400, "InvalidArgument", "Valid administrator 'email' is required.")
        for existing in ctx.store["admins"]:
            if existing["email"].lower() == email.strip().lower():
                raise raise_error(
                    409, "ResourceConflict", f"Administrator with email '{email}' already exists."
                )

        admin_type = body.get("type", "standard")
        if admin_type not in ("super", "standard"):
            raise raise_error(400, "InvalidArgument", "Administrator 'type' must be 'super' or 'standard'.")

        teams = list(body.get("teams") or [])
        for tid in teams:
            if ctx.store["teams"].get(tid) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{tid}' not found.")

        now = now_ms(ctx)
        admin_id = new_onfleet_id(ctx)
        rec: Record = {
            "id": admin_id,
            "timeCreated": now,
            "timeLastModified": now,
            "organization": ctx.store.meta["org_id"],
            "email": email.strip(),
            "type": admin_type,
            "name": name.strip(),
            "isActive": True,
            "isReadOnly": bool(body.get("isReadOnly", False)),
            "phone": str(body.get("phone", "")),
            "teams": teams if admin_type == "standard" else [],
            "metadata": list(body.get("metadata") or []),
        }
        ctx.store["admins"].put(rec)
        for tid in rec["teams"]:
            team = ctx.store["teams"].get(tid)
            if team is not None and admin_id not in team["managers"]:
                team["managers"].append(admin_id)
                team["timeLastModified"] = now
        return rec

    @app.put("/api/v2/admins/{admin_id}")
    async def update_admin(request: Request, admin_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "updating administrators")
        rec = ctx.store["admins"].get(admin_id)
        if rec is None:
            raise raise_error(404, "ResourceNotFound", f"Administrator '{admin_id}' not found.")
        now = now_ms(ctx)
        for key in ("name", "phone", "isReadOnly", "isActive", "metadata"):
            if key in body:
                rec[key] = body[key]
        if "teams" in body and isinstance(body["teams"], list):
            new_teams = list(body["teams"])
            for tid in new_teams:
                if ctx.store["teams"].get(tid) is None:
                    raise raise_error(404, "ResourceNotFound", f"Team '{tid}' not found.")
            for team in ctx.store["teams"]:
                if admin_id in team["managers"] and team["id"] not in new_teams:
                    team["managers"].remove(admin_id)
                elif team["id"] in new_teams and admin_id not in team["managers"]:
                    team["managers"].append(admin_id)
            rec["teams"] = new_teams
        rec["timeLastModified"] = now
        return rec

    @app.delete("/api/v2/admins/{admin_id}")
    async def delete_admin(request: Request, admin_id: str) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "deleting administrators")
        rec = ctx.store["admins"].delete(admin_id)
        if rec is None:
            raise raise_error(404, "ResourceNotFound", f"Administrator '{admin_id}' not found.")
        for team in ctx.store["teams"]:
            if admin_id in team["managers"]:
                team["managers"].remove(admin_id)
        return {"id": admin_id}

    # -- Hubs -----------------------------------------------------------------

    @app.get("/api/v2/hubs")
    async def list_hubs(request: Request) -> list[Record]:
        authenticate(request, ctx)
        return ctx.store["hubs"].values()

    @app.post("/api/v2/hubs")
    async def create_hub(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "creating hubs")
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "InvalidArgument", "Hub 'name' is required.")
        addr_in = body.get("address")
        if not isinstance(addr_in, dict):
            raise raise_error(400, "InvalidArgument", "Hub 'address' object is required.")
        dest_tmp = resolve_or_create_destination(ctx, {"address": addr_in, "location": body.get("location")})
        # Remove temporary destination record since this is a hub.
        ctx.store["destinations"].delete(dest_tmp["id"])
        teams = list(body.get("teams") or [])
        for tid in teams:
            if ctx.store["teams"].get(tid) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{tid}' not found.")
        hub_id = new_onfleet_id(ctx)
        hub: Record = {
            "id": hub_id,
            "name": name.strip(),
            "location": dest_tmp["location"],
            "address": dest_tmp["address"],
            "teams": teams,
        }
        ctx.store["hubs"].put(hub)
        for tid in teams:
            team = ctx.store["teams"].get(tid)
            if team is not None:
                team["hub"] = hub_id
        return hub

    @app.put("/api/v2/hubs/{hub_id}")
    async def update_hub(request: Request, hub_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "updating hubs")
        hub = ctx.store["hubs"].get(hub_id)
        if hub is None:
            raise raise_error(404, "ResourceNotFound", f"Hub '{hub_id}' not found.")
        if "name" in body and isinstance(body["name"], str) and body["name"].strip():
            hub["name"] = body["name"].strip()
        if "location" in body and body["location"] is not None:
            hub["location"] = validate_location(body["location"])
        if "address" in body and isinstance(body["address"], dict):
            hub["address"] = {**hub["address"], **body["address"]}
        if "teams" in body and isinstance(body["teams"], list):
            for tid in body["teams"]:
                if ctx.store["teams"].get(tid) is None:
                    raise raise_error(404, "ResourceNotFound", f"Team '{tid}' not found.")
            hub["teams"] = list(body["teams"])
            for tid in hub["teams"]:
                team = ctx.store["teams"].get(tid)
                if team is not None:
                    team["hub"] = hub_id
        return hub

    # -- Teams ----------------------------------------------------------------

    @app.get("/api/v2/teams")
    async def list_teams(request: Request) -> list[Record]:
        auth = authenticate(request, ctx)
        if auth.is_super:
            return ctx.store["teams"].values()
        return [t for t in ctx.store["teams"] if auth.can_access_team(t["id"])]

    @app.post("/api/v2/teams")
    async def create_team(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "creating teams")
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "InvalidArgument", "Team 'name' is required.")
        workers = list(body.get("workers") or [])
        managers = list(body.get("managers") or [])
        hub_id = body.get("hub")
        if hub_id is not None and ctx.store["hubs"].get(hub_id) is None:
            raise raise_error(404, "ResourceNotFound", f"Hub '{hub_id}' not found.")
        for wid in workers:
            if ctx.store["workers"].get(wid) is None:
                raise raise_error(404, "ResourceNotFound", f"Worker '{wid}' not found.")
        for mid in managers:
            if ctx.store["admins"].get(mid) is None:
                raise raise_error(404, "ResourceNotFound", f"Administrator '{mid}' not found.")

        now = now_ms(ctx)
        team_id = new_onfleet_id(ctx)
        team: Record = {
            "id": team_id,
            "timeCreated": now,
            "timeLastModified": now,
            "name": name.strip(),
            "workers": workers,
            "managers": managers,
            "hub": hub_id,
            "enableSelfAssignment": bool(body.get("enableSelfAssignment", False)),
        }
        ctx.store["teams"].put(team)
        ensure_container(ctx, "teams", team_id)
        for wid in workers:
            w = ctx.store["workers"].get(wid)
            if w is not None and team_id not in w["teams"]:
                w["teams"].append(team_id)
        for mid in managers:
            m = ctx.store["admins"].get(mid)
            if m is not None and team_id not in m.get("teams", []):
                m.setdefault("teams", []).append(team_id)
        if hub_id:
            hub = ctx.store["hubs"].get(hub_id)
            if hub is not None and team_id not in hub["teams"]:
                hub["teams"].append(team_id)
        return team

    @app.get("/api/v2/teams/{team_id}")
    async def get_team(request: Request, team_id: str) -> Record:
        auth = authenticate(request, ctx)
        team = ctx.store["teams"].get(team_id)
        if team is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
        require_team_access(auth, team_id)
        return team

    @app.put("/api/v2/teams/{team_id}")
    async def update_team(request: Request, team_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        team = ctx.store["teams"].get(team_id)
        if team is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
        require_team_access(auth, team_id)
        now = now_ms(ctx)
        if "name" in body and isinstance(body["name"], str) and body["name"].strip():
            team["name"] = body["name"].strip()
        if "enableSelfAssignment" in body:
            team["enableSelfAssignment"] = bool(body["enableSelfAssignment"])
        if "hub" in body:
            hub_id = body["hub"]
            if hub_id is not None and ctx.store["hubs"].get(hub_id) is None:
                raise raise_error(404, "ResourceNotFound", f"Hub '{hub_id}' not found.")
            team["hub"] = hub_id
            if hub_id:
                hub = ctx.store["hubs"].get(hub_id)
                if hub is not None and team_id not in hub["teams"]:
                    hub["teams"].append(team_id)
        if "workers" in body and isinstance(body["workers"], list):
            new_workers = list(body["workers"])
            for wid in new_workers:
                if ctx.store["workers"].get(wid) is None:
                    raise raise_error(404, "ResourceNotFound", f"Worker '{wid}' not found.")
            for w in ctx.store["workers"]:
                if team_id in w["teams"] and w["id"] not in new_workers:
                    w["teams"].remove(team_id)
                elif w["id"] in new_workers and team_id not in w["teams"]:
                    w["teams"].append(team_id)
            team["workers"] = new_workers
        if "managers" in body and isinstance(body["managers"], list):
            require_super(auth, "changing team managers")
            new_managers = list(body["managers"])
            for mid in new_managers:
                if ctx.store["admins"].get(mid) is None:
                    raise raise_error(404, "ResourceNotFound", f"Administrator '{mid}' not found.")
            for m in ctx.store["admins"]:
                if team_id in m.get("teams", []) and m["id"] not in new_managers:
                    m["teams"].remove(team_id)
                elif m["id"] in new_managers and team_id not in m.get("teams", []):
                    m.setdefault("teams", []).append(team_id)
            team["managers"] = new_managers
        team["timeLastModified"] = now
        return team

    @app.delete("/api/v2/teams/{team_id}")
    async def delete_team(request: Request, team_id: str) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "deleting teams")
        team = ctx.store["teams"].delete(team_id)
        if team is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
        ctx.store["containers"].delete(container_key("teams", team_id))
        for w in ctx.store["workers"]:
            if team_id in w["teams"]:
                w["teams"].remove(team_id)
        for m in ctx.store["admins"]:
            if team_id in m.get("teams", []):
                m["teams"].remove(team_id)
        for h in ctx.store["hubs"]:
            if team_id in h["teams"]:
                h["teams"].remove(team_id)
        return {"id": team_id}

    @app.get("/api/v2/teams/{team_id}/tasks")
    async def list_team_tasks(
        request: Request,
        team_id: str,
        isPickupTask: bool | None = Query(default=None),
        from_ms: int | None = Query(default=None, alias="from"),
        to_ms: int | None = Query(default=None, alias="to"),
        lastId: str | None = Query(default=None),
    ) -> Record:
        auth = authenticate(request, ctx)
        if ctx.store["teams"].get(team_id) is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
        require_team_access(auth, team_id)
        cont = ensure_container(ctx, "teams", team_id)
        tasks = [ctx.store["tasks"].get(tid) for tid in cont["tasks"]]
        filtered = [t for t in tasks if t is not None]
        if isPickupTask is not None:
            filtered = [t for t in filtered if bool(t.get("pickupTask")) == isPickupTask]
        if from_ms is not None:
            filtered = [t for t in filtered if t["timeCreated"] >= from_ms]
        if to_ms is not None:
            filtered = [t for t in filtered if t["timeCreated"] <= to_ms]
        if lastId is not None:
            ids = [t["id"] for t in filtered]
            filtered = filtered[ids.index(lastId) + 1 :] if lastId in ids else []
        page = filtered[:64]
        resp: Record = {"tasks": [render_task(request, t) for t in page]}
        if len(filtered) > 64:
            resp["lastId"] = page[-1]["id"]
        return resp

    # -- Workers --------------------------------------------------------------
    # NOTE: /workers/location MUST precede /workers/{worker_id}

    @app.get("/api/v2/workers/location")
    async def workers_by_location(
        request: Request,
        longitude: float = Query(...),
        latitude: float = Query(...),
        radius: float = Query(default=1000.0),
    ) -> Record:
        auth = authenticate(request, ctx)
        if radius < 0:
            raise raise_error(400, "InvalidArgument", "Query parameter 'radius' must be non-negative.")
        center = validate_location([longitude, latitude])
        matched: list[tuple[float, Record]] = []
        for worker in ctx.store["workers"]:
            if not auth.is_super and (
                not auth.team_ids or not set(worker.get("teams", [])).intersection(auth.team_ids)
            ):
                continue
            loc = worker.get("location")
            if not loc:
                continue
            dist = haversine_meters(center, loc)
            if dist <= radius:
                matched.append((dist, worker))
        matched.sort(key=lambda pair: pair[0])
        return {"workers": [w for _, w in matched]}

    @app.get("/api/v2/workers")
    async def list_workers(
        request: Request,
        teams: str | None = Query(default=None),
        states: str | None = Query(default=None),
        phones: str | None = Query(default=None),
    ) -> list[Record]:
        auth = authenticate(request, ctx)
        workers = ctx.store["workers"].values()
        if not auth.is_super:
            workers = [
                w for w in workers if auth.team_ids and set(w.get("teams", [])).intersection(auth.team_ids)
            ]
        if teams:
            wanted_teams = {t.strip() for t in teams.split(",") if t.strip()}
            workers = [w for w in workers if set(w.get("teams", [])).intersection(wanted_teams)]
        if states:
            wanted_states = {int(s.strip()) for s in states.split(",") if s.strip().isdigit()}

            # Onfleet worker state: 0=offDuty, 1=idle(onDuty, no activeTask), 2=active(activeTask)
            def _wstate(w: Record) -> int:
                if not w.get("onDuty"):
                    return 0
                return 2 if w.get("activeTask") else 1

            workers = [w for w in workers if _wstate(w) in wanted_states]
        if phones:
            wanted_phones = {_normalize_phone(p) for p in phones.split(",") if p.strip()}
            workers = [w for w in workers if _normalize_phone(w.get("phone", "")) in wanted_phones]
        return workers

    @app.post("/api/v2/workers")
    async def create_worker(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        name = body.get("name")
        phone = body.get("phone")
        teams = body.get("teams")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "InvalidArgument", "Worker 'name' is required.")
        if not isinstance(phone, str) or not phone.strip():
            raise raise_error(400, "InvalidArgument", "Worker 'phone' is required.")
        if not isinstance(teams, list) or not teams:
            raise raise_error(400, "InvalidArgument", "Worker 'teams' must be a non-empty list of team IDs.")
        for tid in teams:
            if ctx.store["teams"].get(tid) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{tid}' not found.")
            require_team_access(auth, tid)

        vehicle_in = body.get("vehicle")
        vehicle: dict[str, Any] | None = None
        now = now_ms(ctx)
        if isinstance(vehicle_in, dict):
            vtype = str(vehicle_in.get("type", "CAR")).upper()
            if vtype not in VEHICLE_TYPES:
                raise raise_error(
                    400,
                    "InvalidArgument",
                    f"Invalid vehicle type '{vtype}'. Must be one of {', '.join(VEHICLE_TYPES)}.",
                )
            vehicle = {
                "id": new_onfleet_id(ctx),
                "type": vtype,
                "description": str(vehicle_in.get("description", "")),
                "licensePlate": str(vehicle_in.get("licensePlate", "")),
                "color": str(vehicle_in.get("color", "")),
                "timeLastModified": now,
            }

        loc: list[float] | None = None
        if body.get("location") is not None:
            loc = validate_location(body["location"])
        else:
            first_team = ctx.store["teams"].get(teams[0])
            if first_team and first_team.get("hub"):
                hub = ctx.store["hubs"].get(first_team["hub"])
                if hub:
                    loc = list(hub["location"])

        worker_id = new_onfleet_id(ctx)
        worker: Record = {
            "id": worker_id,
            "timeCreated": now,
            "timeLastModified": now,
            "organization": ctx.store.meta["org_id"],
            "name": name.strip(),
            "displayName": str(body.get("displayName") or name.strip()),
            "phone": _normalize_phone(phone),
            "activeTask": None,
            "tasks": [],
            "onDuty": bool(body.get("onDuty", False)),
            "timeLastSeen": now,
            "capacity": int(body.get("capacity", 10)),
            "userData": {"appVersion": "2.48.0", "batteryLevel": 1.0},
            "accountStatus": "ACCEPTED",
            "metadata": list(body.get("metadata") or []),
            "timezone": str(body.get("timezone", "America/Toronto")),
            "imageUrl": None,
            "teams": list(teams),
            "delayTime": None,
            "location": loc,
            "vehicle": vehicle,
            "analytics": {
                "events": {"completed": 0, "failed": 0},
                "distances": {"enroute": 0.0, "idle": 0.0},
                "times": {"enroute": 0, "idle": 0},
            },
        }
        ctx.store["workers"].put(worker)
        ctx.store["worker_schedules"].put({"id": worker_id, "entries": []})
        ensure_container(ctx, "workers", worker_id)
        for tid in teams:
            team = ctx.store["teams"].get(tid)
            if team is not None and worker_id not in team["workers"]:
                team["workers"].append(worker_id)
                team["timeLastModified"] = now
        await emit_webhook(ctx, 14, {"worker": worker}, worker_id=worker_id, admin_id=auth.admin_id)
        return worker

    @app.get("/api/v2/workers/{worker_id}")
    async def get_worker(request: Request, worker_id: str) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        return worker

    @app.put("/api/v2/workers/{worker_id}")
    async def update_worker(request: Request, worker_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        now = now_ms(ctx)
        for key in ("name", "displayName", "capacity", "timezone", "metadata"):
            if key in body:
                worker[key] = body[key]
        if "phone" in body and isinstance(body["phone"], str):
            worker["phone"] = _normalize_phone(body["phone"])
        if "location" in body and body["location"] is not None:
            worker["location"] = validate_location(body["location"])
            worker["timeLastSeen"] = now
        if "vehicle" in body:
            if body["vehicle"] is None:
                worker["vehicle"] = None
            elif isinstance(body["vehicle"], dict):
                v_in = body["vehicle"]
                vtype = str(v_in.get("type") or (worker.get("vehicle") or {}).get("type") or "CAR").upper()
                if vtype not in VEHICLE_TYPES:
                    raise raise_error(400, "InvalidArgument", f"Invalid vehicle type '{vtype}'.")
                existing_v = worker.get("vehicle") or {"id": new_onfleet_id(ctx)}
                worker["vehicle"] = {
                    "id": existing_v["id"],
                    "type": vtype,
                    "description": str(v_in.get("description", existing_v.get("description", ""))),
                    "licensePlate": str(v_in.get("licensePlate", existing_v.get("licensePlate", ""))),
                    "color": str(v_in.get("color", existing_v.get("color", ""))),
                    "timeLastModified": now,
                }
        if "teams" in body and isinstance(body["teams"], list):
            new_teams = list(body["teams"])
            if not new_teams:
                raise raise_error(400, "InvalidArgument", "Worker must belong to at least one team.")
            for tid in new_teams:
                if ctx.store["teams"].get(tid) is None:
                    raise raise_error(404, "ResourceNotFound", f"Team '{tid}' not found.")
                require_team_access(auth, tid)
            for t in ctx.store["teams"]:
                if worker_id in t["workers"] and t["id"] not in new_teams:
                    t["workers"].remove(worker_id)
                elif t["id"] in new_teams and worker_id not in t["workers"]:
                    t["workers"].append(worker_id)
            worker["teams"] = new_teams
        worker["timeLastModified"] = now
        return worker

    @app.delete("/api/v2/workers/{worker_id}")
    async def delete_worker(request: Request, worker_id: str) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        if worker.get("activeTask"):
            raise raise_error(412, "PreconditionFailed", "Cannot delete a worker with an active task.")
        # Return any assigned tasks to org unassigned container.
        org_id = ctx.store.meta["org_id"]
        org_cont = ensure_container(ctx, "organizations", org_id)
        for tid in list(worker.get("tasks", [])):
            task = ctx.store["tasks"].get(tid)
            if task and task["state"] != STATE_ACTIVE:
                task["worker"] = None
                task["state"] = 0
                task["container"] = {"type": "ORGANIZATION", "organization": org_id}
                if tid not in org_cont["tasks"]:
                    org_cont["tasks"].append(tid)
        ctx.store["workers"].delete(worker_id)
        ctx.store["worker_schedules"].delete(worker_id)
        ctx.store["containers"].delete(container_key("workers", worker_id))
        for t in ctx.store["teams"]:
            if worker_id in t["workers"]:
                t["workers"].remove(worker_id)
        await emit_webhook(ctx, 15, {"worker": worker}, worker_id=worker_id, admin_id=auth.admin_id)
        return {"id": worker_id}

    @app.get("/api/v2/workers/{worker_id}/tasks")
    async def list_worker_tasks(
        request: Request,
        worker_id: str,
        from_ms: int | None = Query(default=None, alias="from"),
        to_ms: int | None = Query(default=None, alias="to"),
        lastId: str | None = Query(default=None),
    ) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        tasks = [ctx.store["tasks"].get(tid) for tid in worker.get("tasks", [])]
        filtered = [t for t in tasks if t is not None]
        if from_ms is not None:
            filtered = [t for t in filtered if t["timeCreated"] >= from_ms]
        if to_ms is not None:
            filtered = [t for t in filtered if t["timeCreated"] <= to_ms]
        if lastId is not None:
            ids = [t["id"] for t in filtered]
            filtered = filtered[ids.index(lastId) + 1 :] if lastId in ids else []
        page = filtered[:64]
        resp: Record = {"tasks": [render_task(request, t) for t in page]}
        if len(filtered) > 64:
            resp["lastId"] = page[-1]["id"]
        return resp

    @app.get("/api/v2/workers/{worker_id}/schedule")
    async def get_worker_schedule(request: Request, worker_id: str) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        sched = ctx.store["worker_schedules"].get(worker_id)
        return {"entries": list(sched["entries"]) if sched else []}

    @app.post("/api/v2/workers/{worker_id}/schedule")
    async def set_worker_schedule(request: Request, worker_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        entries = body.get("entries")
        if not isinstance(entries, list):
            raise raise_error(400, "InvalidArgument", "Schedule requires an 'entries' array.")
        validated: list[dict[str, Any]] = []
        for entry in entries:
            if (
                not isinstance(entry, dict)
                or not entry.get("date")
                or not isinstance(entry.get("shifts"), list)
            ):
                raise raise_error(400, "InvalidArgument", "Each schedule entry requires 'date' and 'shifts'.")
            for shift in entry["shifts"]:
                if (
                    not isinstance(shift, list)
                    or len(shift) != 2
                    or not all(isinstance(t, int) for t in shift)
                    or shift[0] >= shift[1]
                ):
                    raise raise_error(
                        400, "InvalidArgument", "Each shift must be [startMs, endMs] with startMs < endMs."
                    )
            validated.append(
                {
                    "date": str(entry["date"]),
                    "timezone": str(entry.get("timezone") or worker.get("timezone", "America/Toronto")),
                    "shifts": entry["shifts"],
                }
            )
        ctx.store["worker_schedules"].put({"id": worker_id, "entries": validated})
        worker["timeLastModified"] = now_ms(ctx)
        return {"entries": validated}

    @app.put("/api/v2/workers/{worker_id}/metadata")
    async def update_worker_metadata(request: Request, worker_id: str, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        worker = ctx.store["workers"].get(worker_id)
        if worker is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
        require_worker_access(auth, worker)
        if isinstance(body, dict) and isinstance(body.get("metadata"), list):
            items = body["metadata"]
        elif isinstance(body, list):
            items = body
        else:
            raise raise_error(
                400, "InvalidArgument", "Worker metadata must be an array or {'metadata': [...]}."
            )
        worker["metadata"] = list(items)
        worker["timeLastModified"] = now_ms(ctx)
        return worker

    # -- Destinations ---------------------------------------------------------

    @app.get("/api/v2/destinations")
    async def list_destinations(request: Request) -> list[Record]:
        authenticate(request, ctx)
        return ctx.store["destinations"].values()

    @app.post("/api/v2/destinations")
    async def create_destination(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        return resolve_or_create_destination(ctx, body)

    @app.get("/api/v2/destinations/{dest_id}")
    async def get_destination(request: Request, dest_id: str) -> Record:
        authenticate(request, ctx)
        dest = ctx.store["destinations"].get(dest_id)
        if dest is None:
            raise raise_error(404, "ResourceNotFound", f"Destination '{dest_id}' not found.")
        return dest

    # -- Recipients -----------------------------------------------------------
    # NOTE: /recipients/name/{name} and /recipients/phone/{phone} MUST precede /recipients/{recipient_id}

    @app.get("/api/v2/recipients/name/{name}")
    async def get_recipient_by_name(request: Request, name: str) -> Record:
        authenticate(request, ctx)
        needle = name.strip().lower()
        for rec in ctx.store["recipients"]:
            if rec["name"].strip().lower() == needle:
                return rec
        raise raise_error(404, "ResourceNotFound", f"Recipient with name '{name}' not found.")

    @app.get("/api/v2/recipients/phone/{phone}")
    async def get_recipient_by_phone(request: Request, phone: str) -> Record:
        authenticate(request, ctx)
        needle = _normalize_phone(phone)
        for rec in ctx.store["recipients"]:
            if _normalize_phone(rec["phone"]) == needle:
                return rec
        raise raise_error(404, "ResourceNotFound", f"Recipient with phone '{phone}' not found.")

    @app.get("/api/v2/recipients")
    async def list_recipients(request: Request) -> list[Record]:
        authenticate(request, ctx)
        return ctx.store["recipients"].values()

    @app.post("/api/v2/recipients")
    async def create_recipient(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        return resolve_or_create_recipient(ctx, body)

    @app.get("/api/v2/recipients/{recipient_id}")
    async def get_recipient(request: Request, recipient_id: str) -> Record:
        authenticate(request, ctx)
        rec = ctx.store["recipients"].get(recipient_id)
        if rec is None:
            raise raise_error(404, "ResourceNotFound", f"Recipient '{recipient_id}' not found.")
        return rec

    @app.put("/api/v2/recipients/{recipient_id}")
    async def update_recipient(request: Request, recipient_id: str, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        rec = ctx.store["recipients"].get(recipient_id)
        if rec is None:
            raise raise_error(404, "ResourceNotFound", f"Recipient '{recipient_id}' not found.")
        if "name" in body and isinstance(body["name"], str) and body["name"].strip():
            rec["name"] = body["name"].strip()
        if "notes" in body:
            rec["notes"] = str(body["notes"])
        if "skipSMSNotifications" in body:
            rec["skipSMSNotifications"] = bool(body["skipSMSNotifications"])
        if "metadata" in body and isinstance(body["metadata"], list):
            rec["metadata"] = list(body["metadata"])
        rec["timeLastModified"] = now_ms(ctx)
        return rec
