"""Auto-dispatch, delivery estimation, route plans, 2-opt route optimization, and webhooks."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Query, Request

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.onfleet.common import (
    CITY_COORDS,
    ROUTE_PLAN_STATES,
    STATE_ACTIVE,
    STATE_COMPLETED,
    STATE_UNASSIGNED,
    TRIGGERS,
    VEHICLE_TYPES,
    authenticate,
    emit_webhook,
    ensure_container,
    estimate_travel_seconds,
    haversine_meters,
    new_onfleet_id,
    new_short_id,
    now_ms,
    optimize_route_stops,
    place_task_in_container,
    raise_error,
    recompute_route_plan_metrics,
    require_route_plan_access,
    require_super,
    require_task_access,
    require_team_access,
    require_worker_access,
    route_distance,
    validate_location,
    verify_webhook_url,
)


def _worker_used_quantity(ctx: ProviderContext, worker: Record, extra_ids: list[str]) -> int:
    seen = set(worker.get("tasks", [])) | set(extra_ids)
    total = 0
    for tid in seen:
        t = ctx.store["tasks"].get(tid)
        if t is not None and t["state"] != STATE_COMPLETED:
            total += int(t.get("quantity") or 0)
    return total


def _hub_origin_for_team(ctx: ProviderContext, team_id: str | None) -> list[float]:
    if team_id:
        team = ctx.store["teams"].get(team_id)
        if team and team.get("hub"):
            hub = ctx.store["hubs"].get(team["hub"])
            if hub and hub.get("location"):
                return list(hub["location"])
    return list(CITY_COORDS["toronto"])


def register_dispatch_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Team delivery time estimate ------------------------------------------

    @app.post("/api/v2/teams/{team_id}/estimate")
    async def estimate_team_delivery(request: Request, team_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        team = ctx.store["teams"].get(team_id)
        if team is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
        require_team_access(auth, team_id)

        dropoff_raw = body.get("dropoffLocation")
        if dropoff_raw is None:
            raise raise_error(400, "InvalidArgument", "'dropoffLocation' [lng, lat] is required.")
        dropoff = validate_location(dropoff_raw)
        pickup = validate_location(body["pickupLocation"]) if body.get("pickupLocation") is not None else None
        restricted = {str(v).upper() for v in (body.get("restrictedVehicles") or [])}
        service_time = int(body.get("serviceTime") or 180)
        now = now_ms(ctx)
        requested_pickup_time = int(body["pickupTime"]) if body.get("pickupTime") is not None else now

        # Find nearest eligible on-duty worker in this team.
        best_worker: Record | None = None
        best_dist = float("inf")
        first_target = pickup or dropoff
        for wid in team.get("workers", []):
            w = ctx.store["workers"].get(wid)
            if w is None or not w.get("onDuty"):
                continue
            vtype = str((w.get("vehicle") or {}).get("type", "CAR")).upper()
            if vtype in restricted:
                continue
            w_loc = w.get("location") or _hub_origin_for_team(ctx, team_id)
            dist = haversine_meters(w_loc, first_target)
            if dist < best_dist:
                best_dist = dist
                best_worker = w

        if best_worker is None:
            raise raise_error(
                404,
                "ResourceNotFound",
                f"No eligible on-duty workers available in team '{team_id}'.",
            )

        vtype = str((best_worker.get("vehicle") or {}).get("type", "CAR")).upper()
        w_loc = best_worker.get("location") or _hub_origin_for_team(ctx, team_id)

        steps: list[dict[str, Any]] = []
        if pickup is not None:
            leg1_m = haversine_meters(w_loc, pickup)
            leg1_s = estimate_travel_seconds(leg1_m, vtype)
            pickup_arrival_ms = max(now + leg1_s * 1000, requested_pickup_time)
            leg2_m = haversine_meters(pickup, dropoff)
            leg2_s = estimate_travel_seconds(leg2_m, vtype)
            dropoff_arrival_ms = pickup_arrival_ms + (service_time + leg2_s) * 1000
            total_m = leg1_m + leg2_m
            pickup_eta_s = max(0, int((pickup_arrival_ms - now) // 1000))
            dropoff_eta_s = max(0, int((dropoff_arrival_ms - now) // 1000))
            steps = [
                {
                    "location": pickup,
                    "travelTime": leg1_s,
                    "distance": round(leg1_m, 1),
                    "serviceTime": service_time,
                    "arrivalTime": pickup_arrival_ms,
                },
                {
                    "location": dropoff,
                    "travelTime": leg2_s,
                    "distance": round(leg2_m, 1),
                    "serviceTime": service_time,
                    "arrivalTime": dropoff_arrival_ms,
                },
            ]
        else:
            leg_m = haversine_meters(w_loc, dropoff)
            leg_s = estimate_travel_seconds(leg_m, vtype)
            pickup_arrival_ms = now
            dropoff_arrival_ms = now + leg_s * 1000
            total_m = leg_m
            pickup_eta_s = 0
            dropoff_eta_s = leg_s
            steps = [
                {
                    "location": dropoff,
                    "travelTime": leg_s,
                    "distance": round(leg_m, 1),
                    "serviceTime": service_time,
                    "arrivalTime": dropoff_arrival_ms,
                }
            ]

        return {
            "workerId": best_worker["id"],
            "pickupTime": pickup_arrival_ms,
            "dropoffTime": dropoff_arrival_ms,
            "pickupEtaSeconds": pickup_eta_s,
            "dropoffEtaSeconds": dropoff_eta_s,
            "distanceMeters": round(total_m, 1),
            "steps": steps,
        }

    # -- Team auto-dispatch ---------------------------------------------------

    @app.post("/api/v2/teams/{team_id}/dispatch")
    async def auto_dispatch_team(request: Request, team_id: str, body: Record = Body(default={})) -> Record:
        auth = authenticate(request, ctx)
        team = ctx.store["teams"].get(team_id)
        if team is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
        require_team_access(auth, team_id)

        max_tasks_per_route = body.get("maxTasksPerRoute")
        if max_tasks_per_route is not None and (
            not isinstance(max_tasks_per_route, int) or max_tasks_per_route < 1
        ):
            raise raise_error(400, "InvalidArgument", "'maxTasksPerRoute' must be a positive integer.")

        route_end = str(body.get("routeEnd", "teams://DEFAULT"))
        return_to_hub = route_end.upper() == "HUB"

        # Determine tasks to dispatch.
        if "tasks" in body and body["tasks"] is not None:
            if not isinstance(body["tasks"], list):
                raise raise_error(400, "InvalidArgument", "'tasks' must be a list of task IDs.")
            candidate_task_ids = [str(tid) for tid in body["tasks"]]
        else:
            team_cont = ensure_container(ctx, "teams", team_id)
            candidate_task_ids = list(team_cont["tasks"])

        tasks_to_plan: list[Record] = []
        unassigned_ids: list[str] = []
        for tid in candidate_task_ids:
            t = ctx.store["tasks"].get(tid)
            if t is None:
                raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
            if t["state"] != STATE_UNASSIGNED:
                unassigned_ids.append(tid)
                continue
            tasks_to_plan.append(t)

        # Eligible on-duty team workers.
        allowed_workers = set(body.get("workers") or [])
        workers: list[Record] = []
        for wid in team.get("workers", []):
            if allowed_workers and wid not in allowed_workers:
                continue
            w = ctx.store["workers"].get(wid)
            if w is not None and w.get("onDuty"):
                workers.append(w)

        now = now_ms(ctx)
        hub_origin = _hub_origin_for_team(ctx, team_id)

        # Sort tasks by time window urgency (completeBefore, completeAfter, id).
        tasks_to_plan.sort(
            key=lambda t: (
                t.get("completeBefore") if t.get("completeBefore") is not None else 10**18,
                t.get("completeAfter") if t.get("completeAfter") is not None else 0,
                t["id"],
            )
        )

        # Bucket tasks per worker minimizing incremental distance while honoring capacity,
        # maxTasksPerRoute, and time windows.
        planned: dict[str, list[Record]] = {w["id"]: [] for w in workers}
        worker_cursor_loc: dict[str, list[float]] = {
            w["id"]: list(w.get("location") or hub_origin) for w in workers
        }
        worker_cursor_time: dict[str, int] = {w["id"]: now for w in workers}

        for task in tasks_to_plan:
            task_qty = int(task.get("quantity") or 0)
            task_loc = (task.get("destination") or {}).get("location") or hub_origin
            comp_before = task.get("completeBefore")
            comp_after = task.get("completeAfter")

            best_w: Record | None = None
            best_score: tuple[int, float, int] | None = None

            for w in workers:
                wid = w["id"]
                current_count = len(w.get("tasks", [])) + len(planned[wid])
                if max_tasks_per_route is not None and current_count >= max_tasks_per_route:
                    continue
                cap = int(w.get("capacity") or 0)
                if cap > 0:
                    used = _worker_used_quantity(ctx, w, [t["id"] for t in planned[wid]])
                    if used + task_qty > cap:
                        continue

                dist_m = haversine_meters(worker_cursor_loc[wid], task_loc)
                vtype = str((w.get("vehicle") or {}).get("type", "CAR")).upper()
                travel_s = estimate_travel_seconds(dist_m, vtype)
                arrival_ms = worker_cursor_time[wid] + travel_s * 1000
                if comp_after is not None and arrival_ms < comp_after:
                    arrival_ms = comp_after

                window_penalty = 0
                if comp_before is not None and arrival_ms > comp_before:
                    window_penalty = 1

                score = (window_penalty, dist_m, current_count)
                if best_score is None or score < best_score:
                    best_score = score
                    best_w = w

            if best_w is None:
                unassigned_ids.append(task["id"])
                continue

            wid = best_w["id"]
            planned[wid].append(task)
            dist_m = haversine_meters(worker_cursor_loc[wid], task_loc)
            vtype = str((best_w.get("vehicle") or {}).get("type", "CAR")).upper()
            travel_s = estimate_travel_seconds(dist_m, vtype)
            arrival_ms = worker_cursor_time[wid] + travel_s * 1000
            if comp_after is not None and arrival_ms < comp_after:
                arrival_ms = comp_after
            worker_cursor_time[wid] = arrival_ms + int(task.get("serviceTime") or 0) * 1000
            worker_cursor_loc[wid] = task_loc

        # Optimize each worker's assigned stop order using nearest-neighbor + 2-opt,
        # then commit to worker containers and emit taskAssigned webhooks.
        routes_out: list[dict[str, Any]] = []
        assigned_total = 0
        for w in workers:
            wid = w["id"]
            assigned_list = planned[wid]
            if not assigned_list:
                continue
            origin = list(w.get("location") or hub_origin)
            stops = [
                (t["id"], (t.get("destination") or {}).get("location") or hub_origin) for t in assigned_list
            ]
            optimized = optimize_route_stops(origin, stops, return_to_origin=return_to_hub)
            ordered_ids = [tid for tid, _ in optimized]
            ordered_coords = [loc for _, loc in optimized]

            for tid in ordered_ids:
                t = ctx.store["tasks"].get(tid)
                assert t is not None
                await place_task_in_container(ctx, t, "workers", wid, emit_events=True)
                assigned_total += 1

            total_dist = route_distance(origin, ordered_coords, return_to_origin=return_to_hub)
            vtype = str((w.get("vehicle") or {}).get("type", "CAR")).upper()
            service_s = sum(int(t.get("serviceTime") or 0) for t in assigned_list)
            total_dur = estimate_travel_seconds(total_dist, vtype) + service_s
            routes_out.append(
                {
                    "worker": wid,
                    "tasks": ordered_ids,
                    "totalDistanceMeters": round(total_dist, 1),
                    "totalDurationSeconds": total_dur,
                }
            )

        dispatch_id = new_onfleet_id(ctx)
        summary: Record = {
            "dispatchId": dispatch_id,
            "team": team_id,
            "assignedTasksCount": assigned_total,
            "unassignedTasksCount": len(unassigned_ids),
            "routes": routes_out,
            "unassignedTasks": unassigned_ids,
        }
        await emit_webhook(
            ctx,
            16,
            {"autoDispatch": summary},
            admin_id=auth.admin_id,
        )
        return summary

    # -- Route Plans CRUD -----------------------------------------------------

    @app.get("/api/v2/routePlans")
    async def list_route_plans(
        request: Request,
        worker: str | None = Query(default=None),
        team: str | None = Query(default=None),
        state: str | None = Query(default=None),
    ) -> list[Record]:
        auth = authenticate(request, ctx)
        plans: list[Record] = []
        for plan in ctx.store["route_plans"]:
            if not auth.is_super:
                p_teams = set()
                if plan.get("team"):
                    p_teams.add(plan["team"])
                if plan.get("worker"):
                    w = ctx.store["workers"].get(plan["worker"])
                    if w:
                        p_teams.update(w.get("teams", []))
                if not auth.team_ids or not p_teams.intersection(auth.team_ids):
                    continue
            if worker is not None and plan.get("worker") != worker:
                continue
            if team is not None and plan.get("team") != team:
                continue
            if state is not None and plan.get("state") != state:
                continue
            recompute_route_plan_metrics(ctx, plan)
            plans.append(plan)
        return plans

    @app.post("/api/v2/routePlans")
    async def create_route_plan(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise raise_error(400, "InvalidArgument", "Route plan 'name' is required.")

        worker_id = body.get("worker")
        team_id = body.get("team")
        worker_rec: Record | None = None
        if worker_id is not None:
            worker_rec = ctx.store["workers"].get(worker_id)
            if worker_rec is None:
                raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
            require_worker_access(auth, worker_rec)
            if team_id is None and worker_rec.get("teams"):
                team_id = worker_rec["teams"][0]
        if team_id is not None:
            if ctx.store["teams"].get(team_id) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
            require_team_access(auth, team_id)
        elif not auth.is_super:
            if not auth.team_ids:
                raise raise_error(403, "Forbidden", "Dispatcher has no assigned teams.")
            team_id = sorted(auth.team_ids)[0]

        task_ids = [str(tid) for tid in (body.get("tasks") or [])]
        for tid in task_ids:
            t = ctx.store["tasks"].get(tid)
            if t is None:
                raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
            if not auth.is_super:
                require_task_access(auth, ctx, t)

        vtype = str(
            body.get("vehicleType")
            or ((worker_rec.get("vehicle") or {}).get("type") if worker_rec else "CAR")
        ).upper()
        if vtype not in VEHICLE_TYPES:
            raise raise_error(400, "InvalidArgument", f"Invalid vehicleType '{vtype}'.")

        state = str(body.get("state", "pending"))
        if state not in ROUTE_PLAN_STATES:
            raise raise_error(
                400,
                "InvalidArgument",
                f"Invalid route plan state '{state}'. Must be one of {', '.join(ROUTE_PLAN_STATES)}.",
            )

        now = now_ms(ctx)
        plan_id = new_onfleet_id(ctx)
        plan: Record = {
            "id": plan_id,
            "shortId": new_short_id(ctx),
            "name": name.strip(),
            "timeCreated": now,
            "timeLastModified": now,
            "startTime": int(body["startTime"]) if body.get("startTime") is not None else now,
            "endTime": int(body["endTime"]) if body.get("endTime") is not None else None,
            "organization": ctx.store.meta["org_id"],
            "worker": worker_id,
            "team": team_id,
            "tasks": task_ids,
            "taskStates": [],
            "state": state,
            "vehicleType": vtype,
            "totalDistanceMeters": 0.0,
            "totalDurationSeconds": 0,
            "timezone": str(
                body.get("timezone") or (worker_rec.get("timezone") if worker_rec else "America/Toronto")
            ),
        }

        if worker_id is not None:
            for tid in task_ids:
                t = ctx.store["tasks"].get(tid)
                if t is not None and t["state"] not in (STATE_ACTIVE, STATE_COMPLETED):
                    await place_task_in_container(ctx, t, "workers", worker_id, emit_events=True)

        recompute_route_plan_metrics(ctx, plan)
        ctx.store["route_plans"].put(plan)
        await emit_webhook(
            ctx,
            29,
            {"routePlan": plan},
            worker_id=worker_id,
            admin_id=auth.admin_id,
        )
        return plan

    @app.get("/api/v2/routePlans/{plan_id}")
    async def get_route_plan(request: Request, plan_id: str) -> Record:
        auth = authenticate(request, ctx)
        plan = ctx.store["route_plans"].get(plan_id)
        if plan is None:
            raise raise_error(404, "ResourceNotFound", f"Route plan '{plan_id}' not found.")
        require_route_plan_access(auth, ctx, plan)
        recompute_route_plan_metrics(ctx, plan)
        return plan

    @app.put("/api/v2/routePlans/{plan_id}")
    async def update_route_plan(request: Request, plan_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        plan = ctx.store["route_plans"].get(plan_id)
        if plan is None:
            raise raise_error(404, "ResourceNotFound", f"Route plan '{plan_id}' not found.")
        require_route_plan_access(auth, ctx, plan)

        prev_state = plan["state"]
        if "name" in body and isinstance(body["name"], str) and body["name"].strip():
            plan["name"] = body["name"].strip()
        if "startTime" in body and body["startTime"] is not None:
            plan["startTime"] = int(body["startTime"])
        if "endTime" in body:
            plan["endTime"] = int(body["endTime"]) if body["endTime"] is not None else None
        if "timezone" in body and isinstance(body["timezone"], str):
            plan["timezone"] = body["timezone"]
        if "vehicleType" in body and body["vehicleType"] is not None:
            vtype = str(body["vehicleType"]).upper()
            if vtype not in VEHICLE_TYPES:
                raise raise_error(400, "InvalidArgument", f"Invalid vehicleType '{vtype}'.")
            plan["vehicleType"] = vtype
        if "team" in body and body["team"] is not None:
            if ctx.store["teams"].get(body["team"]) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{body['team']}' not found.")
            require_team_access(auth, body["team"])
            plan["team"] = body["team"]
        if "worker" in body:
            wid = body["worker"]
            if wid is not None:
                w = ctx.store["workers"].get(wid)
                if w is None:
                    raise raise_error(404, "ResourceNotFound", f"Worker '{wid}' not found.")
                require_worker_access(auth, w)
            plan["worker"] = wid
        if "tasks" in body and isinstance(body["tasks"], list):
            new_tasks = [str(tid) for tid in body["tasks"]]
            for tid in new_tasks:
                t = ctx.store["tasks"].get(tid)
                if t is None:
                    raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
                if not auth.is_super:
                    require_task_access(auth, ctx, t)
            plan["tasks"] = new_tasks
        if "state" in body and body["state"] is not None:
            st = str(body["state"])
            if st not in ROUTE_PLAN_STATES:
                raise raise_error(400, "InvalidArgument", f"Invalid route plan state '{st}'.")
            plan["state"] = st

        recompute_route_plan_metrics(ctx, plan)
        # Preserve explicit state transition if caller set it explicitly on an empty/pending plan.
        if "state" in body and body["state"] in ROUTE_PLAN_STATES:
            plan["state"] = body["state"]
        plan["timeLastModified"] = now_ms(ctx)

        await emit_webhook(
            ctx,
            32,
            {"routePlan": plan},
            worker_id=plan.get("worker"),
            admin_id=auth.admin_id,
        )
        if prev_state != plan["state"]:
            if plan["state"] == "in_progress":
                await emit_webhook(ctx, 30, {"routePlan": plan}, worker_id=plan.get("worker"))
            elif plan["state"] == "completed":
                await emit_webhook(ctx, 31, {"routePlan": plan}, worker_id=plan.get("worker"))
        return plan

    @app.delete("/api/v2/routePlans/{plan_id}")
    async def delete_route_plan(request: Request, plan_id: str) -> Record:
        auth = authenticate(request, ctx)
        plan = ctx.store["route_plans"].get(plan_id)
        if plan is None:
            raise raise_error(404, "ResourceNotFound", f"Route plan '{plan_id}' not found.")
        require_route_plan_access(auth, ctx, plan)
        ctx.store["route_plans"].delete(plan_id)
        return {"id": plan_id}

    async def _mutate_route_plan_tasks(
        request: Request, plan_id: str, body: Record, *, replace: bool
    ) -> Record:
        auth = authenticate(request, ctx)
        plan = ctx.store["route_plans"].get(plan_id)
        if plan is None:
            raise raise_error(404, "ResourceNotFound", f"Route plan '{plan_id}' not found.")
        require_route_plan_access(auth, ctx, plan)

        raw_tasks = body.get("tasks")
        if not isinstance(raw_tasks, list):
            raise raise_error(400, "InvalidArgument", "'tasks' must be an array of task IDs.")

        # Support [index, id1, ...] insertion syntax on POST as well as direct list.
        if not replace and raw_tasks and isinstance(raw_tasks[0], int) and not isinstance(raw_tasks[0], bool):
            idx = raw_tasks[0]
            if idx < -1:
                raise raise_error(400, "InvalidArgument", "Insert index must be >= 0 or -1.")
            add_ids = [str(tid) for tid in raw_tasks[1:]]
            for tid in add_ids:
                t = ctx.store["tasks"].get(tid)
                if t is None:
                    raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
                if not auth.is_super:
                    require_task_access(auth, ctx, t)
            for offset, tid in enumerate(add_ids):
                if tid in plan["tasks"]:
                    plan["tasks"].remove(tid)
                if idx == -1 or idx + offset >= len(plan["tasks"]):
                    plan["tasks"].append(tid)
                else:
                    plan["tasks"].insert(idx + offset, tid)
        else:
            task_ids = [str(tid) for tid in raw_tasks]
            for tid in task_ids:
                t = ctx.store["tasks"].get(tid)
                if t is None:
                    raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
                if not auth.is_super:
                    require_task_access(auth, ctx, t)
            if replace:
                plan["tasks"] = task_ids
            else:
                for tid in task_ids:
                    if tid not in plan["tasks"]:
                        plan["tasks"].append(tid)

        if plan.get("worker"):
            for tid in plan["tasks"]:
                t = ctx.store["tasks"].get(tid)
                if t is not None and t["state"] not in (STATE_ACTIVE, STATE_COMPLETED):
                    await place_task_in_container(ctx, t, "workers", plan["worker"], emit_events=True)

        recompute_route_plan_metrics(ctx, plan)
        plan["timeLastModified"] = now_ms(ctx)
        await emit_webhook(
            ctx,
            32,
            {"routePlan": plan},
            worker_id=plan.get("worker"),
            admin_id=auth.admin_id,
        )
        return plan

    @app.post("/api/v2/routePlans/{plan_id}/tasks")
    async def add_route_plan_tasks(request: Request, plan_id: str, body: Record = Body(...)) -> Record:
        return await _mutate_route_plan_tasks(request, plan_id, body, replace=False)

    @app.put("/api/v2/routePlans/{plan_id}/tasks")
    async def replace_route_plan_tasks(request: Request, plan_id: str, body: Record = Body(...)) -> Record:
        return await _mutate_route_plan_tasks(request, plan_id, body, replace=True)

    # -- Route Optimization (Nearest-Neighbor + 2-Opt) ------------------------

    @app.post("/api/v2/optimize")
    async def optimize_route(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        worker_id = body.get("worker")
        team_id = body.get("team")
        plan_id = body.get("routePlan")
        hub_id = body.get("hub")
        apply_changes = bool(body.get("apply", False))
        return_to_origin = bool(body.get("returnToOrigin", False))
        start_time_ms = int(body["startTime"]) if body.get("startTime") is not None else now_ms(ctx)

        worker_rec: Record | None = None
        plan_rec: Record | None = None
        task_ids: list[str] = []

        if worker_id is not None:
            worker_rec = ctx.store["workers"].get(worker_id)
            if worker_rec is None:
                raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")
            require_worker_access(auth, worker_rec)
        if team_id is not None:
            if ctx.store["teams"].get(team_id) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{team_id}' not found.")
            require_team_access(auth, team_id)
        if plan_id is not None:
            plan_rec = ctx.store["route_plans"].get(plan_id)
            if plan_rec is None:
                raise raise_error(404, "ResourceNotFound", f"Route plan '{plan_id}' not found.")
            require_route_plan_access(auth, ctx, plan_rec)

        if "tasks" in body and body["tasks"] is not None:
            if not isinstance(body["tasks"], list) or not body["tasks"]:
                raise raise_error(400, "InvalidArgument", "'tasks' must be a non-empty list of task IDs.")
            task_ids = [str(tid) for tid in body["tasks"]]
        elif plan_rec is not None:
            task_ids = list(plan_rec["tasks"])
        elif worker_rec is not None:
            task_ids = list(worker_rec["tasks"])
        elif team_id is not None:
            task_ids = list(ensure_container(ctx, "teams", team_id)["tasks"])
        else:
            raise raise_error(
                400,
                "InvalidArgument",
                "Provide 'tasks', 'worker', 'team', or 'routePlan' to optimize.",
            )

        if not task_ids:
            raise raise_error(400, "InvalidArgument", "No tasks available to optimize.")

        tasks_resolved: list[Record] = []
        for tid in task_ids:
            t = ctx.store["tasks"].get(tid)
            if t is None:
                raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
            if not auth.is_super:
                require_task_access(auth, ctx, t)
            tasks_resolved.append(t)

        # Resolve origin [lng, lat].
        origin: list[float]
        if body.get("origin") is not None:
            origin = validate_location(body["origin"])
        elif hub_id is not None:
            hub = ctx.store["hubs"].get(hub_id)
            if hub is None:
                raise raise_error(404, "ResourceNotFound", f"Hub '{hub_id}' not found.")
            origin = list(hub["location"])
        elif worker_rec is not None and worker_rec.get("location"):
            origin = list(worker_rec["location"])
        elif team_id is not None:
            origin = _hub_origin_for_team(ctx, team_id)
        elif plan_rec is not None and plan_rec.get("team"):
            origin = _hub_origin_for_team(ctx, plan_rec["team"])
        else:
            origin = list(CITY_COORDS["toronto"])

        vtype = str(
            body.get("vehicleType")
            or ((worker_rec.get("vehicle") or {}).get("type") if worker_rec else "CAR")
        ).upper()
        if vtype not in VEHICLE_TYPES:
            raise raise_error(400, "InvalidArgument", f"Invalid vehicleType '{vtype}'.")

        stops_in = [(t["id"], (t.get("destination") or {}).get("location") or origin) for t in tasks_resolved]
        original_dist = route_distance(
            origin, [loc for _, loc in stops_in], return_to_origin=return_to_origin
        )
        optimized_stops = optimize_route_stops(origin, stops_in, return_to_origin=return_to_origin)
        optimized_ids = [tid for tid, _ in optimized_stops]

        # Compute leg-by-leg metrics and ETAs.
        stops_detail: list[dict[str, Any]] = []
        cursor_loc = origin
        cursor_ms = start_time_ms
        total_dist = 0.0
        total_dur_s = 0

        for tid, loc in optimized_stops:
            t = ctx.store["tasks"].get(tid)
            assert t is not None
            leg_m = haversine_meters(cursor_loc, loc)
            leg_s = estimate_travel_seconds(leg_m, vtype)
            service_s = int(t.get("serviceTime") or 0)
            arrival_ms = cursor_ms + leg_s * 1000
            if t.get("completeAfter") is not None and arrival_ms < int(t["completeAfter"]):
                arrival_ms = int(t["completeAfter"])
            departure_ms = arrival_ms + service_s * 1000
            stops_detail.append(
                {
                    "taskId": tid,
                    "shortId": t["shortId"],
                    "location": loc,
                    "legDistanceMeters": round(leg_m, 1),
                    "legDurationSeconds": leg_s,
                    "serviceTimeSeconds": service_s,
                    "estimatedArrivalTime": arrival_ms,
                    "estimatedDepartureTime": departure_ms,
                }
            )
            total_dist += leg_m
            total_dur_s += leg_s + service_s
            cursor_loc = loc
            cursor_ms = departure_ms

        if return_to_origin and optimized_stops:
            ret_m = haversine_meters(cursor_loc, origin)
            total_dist += ret_m
            total_dur_s += estimate_travel_seconds(ret_m, vtype)

        if apply_changes:
            if plan_rec is not None:
                plan_rec["tasks"] = list(optimized_ids)
                recompute_route_plan_metrics(ctx, plan_rec)
                plan_rec["timeLastModified"] = now_ms(ctx)
            if worker_rec is not None:
                cont = ensure_container(ctx, "workers", worker_rec["id"])
                active = worker_rec.get("activeTask")
                new_order = list(optimized_ids)
                if active and active in new_order:
                    new_order.remove(active)
                    new_order.insert(0, active)
                cont["tasks"] = new_order
                worker_rec["tasks"] = list(new_order)
                worker_rec["timeLastModified"] = now_ms(ctx)

        return {
            "origin": origin,
            "vehicleType": vtype,
            "returnToOrigin": return_to_origin,
            "tasks": optimized_ids,
            "stops": stops_detail,
            "originalDistanceMeters": round(original_dist, 1),
            "totalDistanceMeters": round(total_dist, 1),
            "distanceSavedMeters": round(max(0.0, original_dist - total_dist), 1),
            "totalDurationSeconds": total_dur_s,
        }

    # -- Webhooks -------------------------------------------------------------
    # NOTE: /webhooks/secret MUST precede /webhooks/{webhook_id}

    @app.get("/api/v2/webhooks/secret")
    async def get_webhook_secret(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "reading organization webhook secret")
        return {"secret": ctx.store.meta["webhook_secret"]}

    @app.get("/api/v2/webhooks")
    async def list_webhooks(request: Request) -> list[Record]:
        auth = authenticate(request, ctx)
        require_super(auth, "listing webhooks")
        return ctx.store["webhooks"].values()

    @app.post("/api/v2/webhooks")
    async def create_webhook(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "creating webhooks")

        url = body.get("url")
        trigger = body.get("trigger")
        if not isinstance(url, str) or not url.strip():
            raise raise_error(400, "InvalidArgument", "Webhook 'url' is required.")
        parsed = urlsplit(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise raise_error(400, "InvalidArgument", "Webhook 'url' must be a valid HTTP(S) URL.")
        if not isinstance(trigger, int) or isinstance(trigger, bool) or trigger not in TRIGGERS:
            raise raise_error(
                400,
                "InvalidArgument",
                f"Invalid webhook trigger '{trigger}'. Must be a valid Onfleet trigger ID.",
            )

        threshold: int | None = None
        if trigger == 1:
            raw_thresh = body.get("threshold", 300)
            if not isinstance(raw_thresh, int) or isinstance(raw_thresh, bool) or raw_thresh <= 0:
                raise raise_error(
                    400,
                    "InvalidArgument",
                    "Trigger 1 (taskEta) requires a positive integer 'threshold' in seconds.",
                )
            threshold = raw_thresh
        elif body.get("threshold") is not None:
            threshold = int(body["threshold"])

        # Real Onfleet creation handshake: GET <url>?check=<challenge> expecting 200 + body==challenge
        await verify_webhook_url(ctx, url.strip())

        hook_id = new_onfleet_id(ctx)
        hook: Record = {
            "id": hook_id,
            "name": str(body.get("name") or f"Webhook {TRIGGERS[trigger]}"),
            "url": url.strip(),
            "trigger": trigger,
            "threshold": threshold,
            "count": 0,
            "isEnabled": True,
        }
        ctx.store["webhooks"].put(hook)
        return hook

    @app.delete("/api/v2/webhooks/{webhook_id}")
    async def delete_webhook(request: Request, webhook_id: str) -> Record:
        auth = authenticate(request, ctx)
        require_super(auth, "deleting webhooks")
        hook = ctx.store["webhooks"].delete(webhook_id)
        if hook is None:
            raise raise_error(404, "ResourceNotFound", f"Webhook '{webhook_id}' not found.")
        return {"id": webhook_id}
