"""Task CRUD, batching, autoAssign, metadata query, completion, and container queues."""

from __future__ import annotations

import copy
from typing import Any

from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.onfleet.common import (
    STATE_ACTIVE,
    STATE_COMPLETED,
    STATE_UNASSIGNED,
    VALID_TASK_STATES,
    AuthContext,
    authenticate,
    container_key,
    detach_task_from_container,
    emit_webhook,
    ensure_container,
    estimate_travel_seconds,
    haversine_meters,
    new_onfleet_id,
    new_short_id,
    normalize_container_type,
    now_ms,
    place_task_in_container,
    raise_error,
    render_container,
    render_task,
    require_super,
    require_task_access,
    require_team_access,
    require_worker_access,
    sync_route_plans_for_task,
    task_team_ids,
)
from emulators.providers.onfleet.routes_core import (
    resolve_or_create_destination,
    resolve_or_create_recipient,
)


def _worker_used_capacity(ctx: ProviderContext, worker: Record) -> int:
    total = 0
    for tid in worker.get("tasks", []):
        t = ctx.store["tasks"].get(tid)
        if t is not None and t["state"] != STATE_COMPLETED:
            total += int(t.get("quantity") or 0)
    return total


def _worker_anchor_location(ctx: ProviderContext, worker: Record) -> list[float] | None:
    tasks = worker.get("tasks", [])
    if tasks:
        last_task = ctx.store["tasks"].get(tasks[-1])
        if last_task and (last_task.get("destination") or {}).get("location"):
            return last_task["destination"]["location"]
    if worker.get("location"):
        return worker["location"]
    for tid in worker.get("teams", []):
        team = ctx.store["teams"].get(tid)
        if team and team.get("hub"):
            hub = ctx.store["hubs"].get(team["hub"])
            if hub and hub.get("location"):
                return hub["location"]
    return None


async def auto_assign_tasks(
    ctx: ProviderContext,
    auth: AuthContext,
    task_ids: list[str],
    options: dict[str, Any],
) -> dict[str, Any]:
    """Assign tasks across eligible on-duty workers by ``distance`` or ``load``."""
    mode = str(options.get("mode", "distance")).lower()
    if mode not in ("distance", "load"):
        raise raise_error(
            400, "InvalidArgument", f"Invalid autoAssign mode '{mode}'. Must be 'distance' or 'load'."
        )

    team_filter = options.get("team")
    if team_filter is not None:
        if ctx.store["teams"].get(team_filter) is None:
            raise raise_error(404, "ResourceNotFound", f"Team '{team_filter}' not found.")
        require_team_access(auth, team_filter)

    max_count = options.get("maxAssignedTaskCount")
    if max_count is not None and (not isinstance(max_count, int) or max_count < 1):
        raise raise_error(400, "InvalidArgument", "'maxAssignedTaskCount' must be a positive integer.")

    excluded = set(options.get("excludedWorkerIds") or [])
    consider_deps = bool(options.get("considerDependencies", False))

    candidates: list[Record] = []
    for w in ctx.store["workers"]:
        if w["id"] in excluded or not w.get("onDuty"):
            continue
        if team_filter is not None and team_filter not in w.get("teams", []):
            continue
        if not auth.is_super and (
            not auth.team_ids or not set(w.get("teams", [])).intersection(auth.team_ids)
        ):
            continue
        candidates.append(w)

    assigned_map: dict[str, str] = {}
    unassigned: list[str] = []

    for tid in task_ids:
        task = ctx.store["tasks"].get(tid)
        if task is None:
            raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
        if not auth.is_super:
            t_teams = task_team_ids(ctx, task)
            if t_teams and (not auth.team_ids or not t_teams.intersection(auth.team_ids)):
                raise raise_error(403, "Forbidden", f"No permission to auto-assign task '{tid}'.")
        if task["state"] in (STATE_ACTIVE, STATE_COMPLETED):
            unassigned.append(tid)
            continue

        task_qty = int(task.get("quantity") or 0)
        task_loc = (task.get("destination") or {}).get("location")

        # If considerDependencies and a dependency is already assigned to an eligible worker, prefer it.
        preferred_worker: Record | None = None
        if consider_deps and task.get("dependencies"):
            for dep_id in task["dependencies"]:
                dep = ctx.store["tasks"].get(dep_id)
                if dep and dep.get("worker"):
                    match = next((w for w in candidates if w["id"] == dep["worker"]), None)
                    if match is not None:
                        cap = int(match.get("capacity") or 0)
                        used = _worker_used_capacity(ctx, match)
                        if (max_count is None or len(match["tasks"]) < max_count) and (
                            cap <= 0 or used + task_qty <= cap
                        ):
                            preferred_worker = match
                            break

        chosen: Record | None = preferred_worker
        if chosen is None:
            eligible: list[Record] = []
            for w in candidates:
                if max_count is not None and len(w["tasks"]) >= max_count:
                    continue
                cap = int(w.get("capacity") or 0)
                if cap > 0 and _worker_used_capacity(ctx, w) + task_qty > cap:
                    continue
                eligible.append(w)

            if eligible:
                if mode == "load":

                    def _load_key(w: Record, target: list[float] | None = task_loc) -> tuple[int, float, str]:
                        w_loc = _worker_anchor_location(ctx, w)
                        d = haversine_meters(w_loc, target) if (w_loc and target) else 1e12
                        return (len(w["tasks"]), d, w["id"])

                    chosen = min(eligible, key=_load_key)
                else:

                    def _dist_key(w: Record, target: list[float] | None = task_loc) -> tuple[float, int, str]:
                        w_loc = _worker_anchor_location(ctx, w)
                        d = haversine_meters(w_loc, target) if (w_loc and target) else 1e12
                        return (d, len(w["tasks"]), w["id"])

                    chosen = min(eligible, key=_dist_key)

        if chosen is None:
            unassigned.append(tid)
            continue

        await place_task_in_container(ctx, task, "workers", chosen["id"], emit_events=True)
        assigned_map[tid] = chosen["id"]

    return {
        "assignedTasksCount": len(assigned_map),
        "assignedTasks": assigned_map,
        "unassignedTasks": unassigned,
    }


async def complete_task_record(
    ctx: ProviderContext,
    task: Record,
    *,
    success: bool = True,
    notes: str = "",
    failure_reason: str = "NONE",
    signature_upload_id: str | None = None,
    photo_upload_ids: list[str] | None = None,
    location: list[float] | None = None,
    admin_id: str | None = None,
    action_type: str = "API",
) -> Record:
    """Force or simulate task completion/failure, enforcing dependency order."""
    if task["state"] == STATE_COMPLETED:
        raise raise_error(412, "PreconditionFailed", f"Task '{task['id']}' is already completed.")

    if success:
        for dep_id in task.get("dependencies", []):
            dep = ctx.store["tasks"].get(dep_id)
            if dep is not None and dep["state"] != STATE_COMPLETED:
                raise raise_error(
                    412,
                    "PreconditionFailed",
                    f"Cannot complete task '{task['id']}' while dependency '{dep_id}' is incomplete.",
                )

    now = now_ms(ctx)
    worker_id = task.get("worker")
    worker = ctx.store["workers"].get(worker_id) if worker_id else None

    # Detach from active container and worker queue.
    detach_task_from_container(ctx, task)
    if worker is not None:
        if worker.get("activeTask") == task["id"]:
            worker["activeTask"] = None
            w_cont = ctx.store["containers"].get(container_key("workers", worker["id"]))
            if w_cont is not None:
                w_cont["activeTask"] = None
        if location is not None:
            worker["location"] = location
        elif (task.get("destination") or {}).get("location"):
            worker["location"] = list(task["destination"]["location"])
        worker["timeLastSeen"] = now
        worker["timeLastModified"] = now

        analytics = worker.setdefault(
            "analytics",
            {
                "events": {"completed": 0, "failed": 0},
                "distances": {"enroute": 0.0, "idle": 0.0},
                "times": {"enroute": 0, "idle": 0},
            },
        )
        if success:
            analytics["events"]["completed"] = int(analytics["events"].get("completed", 0)) + 1
        else:
            analytics["events"]["failed"] = int(analytics["events"].get("failed", 0)) + 1

        dest_loc = (task.get("destination") or {}).get("location")
        if dest_loc and worker.get("location"):
            first_loc = (task.get("completionDetails") or {}).get("firstLocation") or worker["location"]
            dist_m = haversine_meters(first_loc, dest_loc)
            vtype = (worker.get("vehicle") or {}).get("type", "CAR")
            analytics["distances"]["enroute"] = round(
                float(analytics["distances"].get("enroute", 0.0)) + dist_m, 1
            )
            analytics["times"]["enroute"] = int(
                analytics["times"].get("enroute", 0)
            ) + estimate_travel_seconds(dist_m, vtype)

    comp = task.get("completionDetails") or {}
    comp_loc = location or (task.get("destination") or {}).get("location") or []
    comp["success"] = success
    comp["time"] = now
    comp["notes"] = notes
    if not success:
        comp["failureNotes"] = notes
        comp["failureReason"] = failure_reason if failure_reason != "NONE" else "OTHER"
    else:
        comp["failureNotes"] = ""
        comp["failureReason"] = "NONE"
    if signature_upload_id is not None:
        comp["signatureUploadId"] = signature_upload_id
    if photo_upload_ids is not None:
        comp["photoUploadIds"] = list(photo_upload_ids)
    comp["lastLocation"] = list(comp_loc)
    if not comp.get("firstLocation") and comp_loc:
        comp["firstLocation"] = list(comp_loc)
    comp.setdefault("events", []).append(
        {"name": "completion" if success else "failure", "time": now, "location": list(comp_loc)}
    )
    task["completionDetails"] = comp
    task["state"] = STATE_COMPLETED
    task["eta"] = None
    task["timeLastModified"] = now

    trigger_id = 3 if success else 4
    await emit_webhook(
        ctx,
        trigger_id,
        {"task": task},
        task_id=task["id"],
        worker_id=worker_id,
        admin_id=admin_id,
        action_type=action_type,
    )
    await sync_route_plans_for_task(ctx, task["id"])
    return task


async def create_task_record(
    ctx: ProviderContext,
    auth: AuthContext,
    body: Record,
    *,
    emit_events: bool = True,
) -> Record:
    if not isinstance(body, dict):
        raise raise_error(400, "InvalidArgument", "Task payload must be a JSON object.")
    if "destination" not in body or body["destination"] is None:
        raise raise_error(400, "InvalidArgument", "Task 'destination' is required.")

    dest = resolve_or_create_destination(ctx, body["destination"])
    recipients_in = body.get("recipients") or []
    if not isinstance(recipients_in, list):
        raise raise_error(400, "InvalidArgument", "Task 'recipients' must be an array.")
    recipients = [dict(resolve_or_create_recipient(ctx, r)) for r in recipients_in]

    deps = list(body.get("dependencies") or [])
    for dep_id in deps:
        if ctx.store["tasks"].get(dep_id) is None:
            raise raise_error(404, "ResourceNotFound", f"Dependency task '{dep_id}' not found.")

    org_id = ctx.store.meta["org_id"]
    now = now_ms(ctx)
    task_id = new_onfleet_id(ctx)
    short_id = new_short_id(ctx)

    req_in = body.get("requirements") or {}
    requirements = {
        "signature": bool(req_in.get("signature", False)),
        "photo": bool(req_in.get("photo", False)),
        "notes": bool(req_in.get("notes", False)),
        "minimumAge": req_in.get("minimumAge"),
    }

    barcodes_in = body.get("barcodes")
    if isinstance(barcodes_in, list):
        barcodes = {"required": list(barcodes_in), "captured": []}
    elif isinstance(barcodes_in, dict):
        barcodes = {
            "required": list(barcodes_in.get("required") or []),
            "captured": list(barcodes_in.get("captured") or []),
        }
    else:
        barcodes = {"required": [], "captured": []}

    # Determine initial container (org by default; standard dispatchers default to their first team).
    container_in = body.get("container")
    auto_assign_in = body.get("autoAssign")
    target_ctype = "organizations"
    target_cid = org_id

    if isinstance(container_in, dict):
        raw_type = str(container_in.get("type", "ORGANIZATION"))
        target_ctype = normalize_container_type(raw_type)
        if target_ctype == "workers":
            target_cid = str(container_in.get("worker", ""))
            w = ctx.store["workers"].get(target_cid)
            if w is None:
                raise raise_error(404, "ResourceNotFound", f"Worker '{target_cid}' not found.")
            require_worker_access(auth, w)
        elif target_ctype == "teams":
            target_cid = str(container_in.get("team", ""))
            if ctx.store["teams"].get(target_cid) is None:
                raise raise_error(404, "ResourceNotFound", f"Team '{target_cid}' not found.")
            require_team_access(auth, target_cid)
        else:
            target_cid = str(container_in.get("organization") or org_id)
            require_super(auth, "creating organization-unassigned tasks")
    elif not auth.is_super:
        if not auth.team_ids:
            raise raise_error(403, "Forbidden", "Dispatcher has no assigned teams.")
        if isinstance(auto_assign_in, dict) and auto_assign_in.get("team"):
            target_ctype = "teams"
            target_cid = str(auto_assign_in["team"])
            require_team_access(auth, target_cid)
        else:
            target_ctype = "teams"
            target_cid = sorted(auth.team_ids)[0]

    task: Record = {
        "id": task_id,
        "timeCreated": now,
        "timeLastModified": now,
        "organization": org_id,
        "shortId": short_id,
        "trackingURL": f"https://onfleet.com/track/{short_id}",
        "worker": None,
        "merchant": str(body.get("merchant") or org_id),
        "executor": str(body.get("executor") or org_id),
        "creator": auth.admin_id or org_id,
        "dependencies": deps,
        "state": STATE_UNASSIGNED,
        "completeAfter": body.get("completeAfter"),
        "completeBefore": body.get("completeBefore"),
        "pickupTask": bool(body.get("pickupTask", False)),
        "notes": str(body.get("notes", "")),
        "completionDetails": {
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
        },
        "feedback": [],
        "metadata": list(body.get("metadata") or []),
        "overrides": dict(body.get("overrides") or {}),
        "quantity": int(body.get("quantity", 0)),
        "additionalQuantities": dict(
            body.get("additionalQuantities") or {"quantityA": 0, "quantityB": 0, "quantityC": 0}
        ),
        "serviceTime": int(body.get("serviceTime", 0)),
        "identity": {"failedScanCount": 0, "checksum": None},
        "appearance": dict(body.get("appearance") or {"triangleColor": None}),
        "requirements": requirements,
        "barcodes": barcodes,
        "container": {"type": "ORGANIZATION", "organization": org_id},
        "recipients": recipients,
        "destination": dict(dest),
        "eta": None,
        "trackingViewed": False,
        "estimatedCompletionTime": None,
        "estimatedArrivalTime": None,
    }
    ctx.store["tasks"].put(task)
    await place_task_in_container(ctx, task, target_ctype, target_cid, emit_events=False)

    if emit_events:
        await emit_webhook(
            ctx,
            6,
            {"task": task},
            task_id=task["id"],
            worker_id=task.get("worker"),
            admin_id=auth.admin_id,
        )
        if task.get("worker"):
            await emit_webhook(
                ctx,
                9,
                {"task": task},
                task_id=task["id"],
                worker_id=task["worker"],
                admin_id=auth.admin_id,
            )

    if isinstance(auto_assign_in, dict) and task["state"] == STATE_UNASSIGNED:
        await auto_assign_tasks(ctx, auth, [task["id"]], auto_assign_in)

    return task


def _matches_metadata(item_meta: list[dict[str, Any]], query_items: list[dict[str, Any]]) -> bool:
    for q in query_items:
        q_name = q.get("name")
        q_type = q.get("type")
        q_val = q.get("value")
        matched = False
        for m in item_meta:
            if m.get("name") != q_name:
                continue
            if q_type is not None and m.get("type") != q_type:
                continue
            if "value" in q and m.get("value") != q_val:
                continue
            matched = True
            break
        if not matched:
            return False
    return True


def register_task_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Paginated task listing (MUST precede /tasks/{task_id}) ---------------

    @app.get("/api/v2/tasks/all")
    async def list_all_tasks(
        request: Request,
        from_ms: int | None = Query(default=None, alias="from"),
        to_ms: int | None = Query(default=None, alias="to"),
        state: str | None = Query(default=None),
        worker: str | None = Query(default=None),
        lastId: str | None = Query(default=None),
        limit: int = Query(default=64),
    ) -> Record:
        auth = authenticate(request, ctx)
        if from_ms is None:
            raise raise_error(
                400,
                "InvalidArgument",
                "Query parameter 'from' (epoch milliseconds) is required.",
            )
        if limit < 1 or limit > 64:
            raise raise_error(400, "InvalidArgument", "Query parameter 'limit' must be between 1 and 64.")

        wanted_states: set[int] | None = None
        if state is not None and state.strip() != "":
            wanted_states = set()
            for part in state.split(","):
                part = part.strip()
                if not part.isdigit() or int(part) not in VALID_TASK_STATES:
                    raise raise_error(
                        400,
                        "InvalidArgument",
                        f"Invalid task state '{part}'. Expected comma-separated values from 0,1,2,3.",
                    )
                wanted_states.add(int(part))

        tasks: list[Record] = []
        for task in ctx.store["tasks"]:
            if not auth.is_super:
                t_teams = task_team_ids(ctx, task)
                if not auth.team_ids or not t_teams.intersection(auth.team_ids):
                    continue
            if task["timeCreated"] < from_ms:
                continue
            if to_ms is not None and task["timeCreated"] > to_ms:
                continue
            if wanted_states is not None and task["state"] not in wanted_states:
                continue
            if worker is not None and task.get("worker") != worker:
                continue
            tasks.append(task)

        tasks.sort(key=lambda t: (t["timeCreated"], t["id"]))
        if lastId is not None:
            ids = [t["id"] for t in tasks]
            tasks = tasks[ids.index(lastId) + 1 :] if lastId in ids else []

        page = tasks[:limit]
        result: Record = {"tasks": [render_task(request, t) for t in page]}
        if len(tasks) > limit:
            result["lastId"] = page[-1]["id"]
        return result

    # -- Short ID lookup (MUST precede /tasks/{task_id}) ----------------------

    @app.get("/api/v2/tasks/shortId/{short_id}")
    async def get_task_by_short_id(request: Request, short_id: str) -> Record:
        auth = authenticate(request, ctx)
        needle = short_id.strip().lower()
        for task in ctx.store["tasks"]:
            if task["shortId"].lower() == needle:
                require_task_access(auth, ctx, task)
                return render_task(request, task)
        raise raise_error(404, "ResourceNotFound", f"Task with shortId '{short_id}' not found.")

    # -- Batch creation -------------------------------------------------------

    @app.post("/api/v2/tasks/batch")
    async def batch_create_tasks(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        raw_tasks = body.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise raise_error(400, "InvalidArgument", "Batch requires a non-empty 'tasks' array.")
        if len(raw_tasks) > 50:
            raise raise_error(
                400,
                "InvalidArgument",
                "Synchronous batch supports at most 50 tasks. Use /tasks/batch-async for larger batches.",
            )
        created: list[Record] = []
        for item in raw_tasks:
            task = await create_task_record(ctx, auth, item, emit_events=True)
            created.append(render_task(request, task))
        return {"tasks": created}

    @app.post("/api/v2/tasks/batch-async")
    async def batch_create_tasks_async(request: Request, body: Record = Body(...)) -> JSONResponse:
        auth = authenticate(request, ctx)
        raw_tasks = body.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise raise_error(400, "InvalidArgument", "Async batch requires a non-empty 'tasks' array.")
        job_id = new_onfleet_id(ctx)
        created: list[Record] = []
        failed: list[dict[str, Any]] = []
        started_ms = now_ms(ctx)
        for idx, item in enumerate(raw_tasks):
            try:
                task = await create_task_record(ctx, auth, item, emit_events=True)
                created.append(render_task(request, task))
            except Exception as exc:
                failed.append({"index": idx, "error": str(exc)})

        job: Record = {
            "id": job_id,
            "jobId": job_id,
            "status": "succeeded" if not failed else "succeeded_with_errors",
            "tasksReceived": len(raw_tasks),
            "tasksCreated": len(created),
            "newTasksWithWarnings": [],
            "failedTasks": failed,
            "tasks": created,
            "timeCreated": started_ms,
            "timeCompleted": now_ms(ctx),
        }
        ctx.store["batch_jobs"].put(job)
        return JSONResponse({"jobId": job_id, "status": job["status"]}, status_code=202)

    @app.get("/api/v2/tasks/batch/{job_id}")
    async def get_batch_job(request: Request, job_id: str) -> Record:
        authenticate(request, ctx)
        job = ctx.store["batch_jobs"].get(job_id)
        if job is None:
            raise raise_error(404, "ResourceNotFound", f"Batch job '{job_id}' not found.")
        return {
            "jobId": job["jobId"],
            "status": job["status"],
            "tasksReceived": job["tasksReceived"],
            "tasksCreated": job["tasksCreated"],
            "newTasksWithWarnings": job["newTasksWithWarnings"],
            "failedTasks": job["failedTasks"],
            "tasks": [render_task(request, t) for t in job["tasks"]],
            "timeCreated": job["timeCreated"],
            "timeCompleted": job["timeCompleted"],
        }

    # -- Auto-assign & metadata query -----------------------------------------

    @app.post("/api/v2/tasks/autoAssign")
    async def post_auto_assign(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        task_ids = body.get("tasks")
        if not isinstance(task_ids, list) or not task_ids:
            raise raise_error(400, "InvalidArgument", "'tasks' must be a non-empty list of task IDs.")
        options = dict(body.get("options") or {})
        for k in ("mode", "team", "maxAssignedTaskCount", "excludedWorkerIds", "considerDependencies"):
            if k in body and k not in options:
                options[k] = body[k]
        return await auto_assign_tasks(ctx, auth, [str(t) for t in task_ids], options)

    @app.post("/api/v2/tasks/metadata")
    async def query_tasks_metadata(request: Request, body: Any = Body(...)) -> list[Record]:
        auth = authenticate(request, ctx)
        if isinstance(body, dict) and isinstance(body.get("metadata"), list):
            queries = body["metadata"]
        elif isinstance(body, list):
            queries = body
        else:
            raise raise_error(
                400, "InvalidArgument", "Metadata query body must be a JSON array of metadata filters."
            )
        matched: list[Record] = []
        for task in ctx.store["tasks"]:
            if not auth.is_super:
                t_teams = task_team_ids(ctx, task)
                if not auth.team_ids or not t_teams.intersection(auth.team_ids):
                    continue
            if _matches_metadata(task.get("metadata") or [], queries):
                matched.append(render_task(request, task))
        return matched

    # -- Single task CRUD, clone, force complete ------------------------------

    @app.post("/api/v2/tasks")
    async def create_task(request: Request, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        task = await create_task_record(ctx, auth, body, emit_events=True)
        return render_task(request, task)

    @app.get("/api/v2/tasks/{task_id}")
    async def get_task(request: Request, task_id: str) -> Record:
        auth = authenticate(request, ctx)
        task = ctx.store["tasks"].get(task_id)
        if task is None:
            raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")
        require_task_access(auth, ctx, task)
        return render_task(request, task)

    @app.put("/api/v2/tasks/{task_id}")
    async def update_task(request: Request, task_id: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        task = ctx.store["tasks"].get(task_id)
        if task is None:
            raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")
        require_task_access(auth, ctx, task)
        if task["state"] == STATE_COMPLETED:
            raise raise_error(412, "PreconditionFailed", "Cannot update a completed task.")

        if "destination" in body and body["destination"] is not None:
            task["destination"] = dict(resolve_or_create_destination(ctx, body["destination"]))
        if "recipients" in body and isinstance(body["recipients"], list):
            task["recipients"] = [dict(resolve_or_create_recipient(ctx, r)) for r in body["recipients"]]
        if "dependencies" in body and isinstance(body["dependencies"], list):
            for dep_id in body["dependencies"]:
                if dep_id == task_id:
                    raise raise_error(400, "InvalidArgument", "A task cannot depend on itself.")
                if ctx.store["tasks"].get(dep_id) is None:
                    raise raise_error(404, "ResourceNotFound", f"Dependency task '{dep_id}' not found.")
            task["dependencies"] = list(body["dependencies"])
        for key in (
            "notes",
            "completeAfter",
            "completeBefore",
            "pickupTask",
            "quantity",
            "serviceTime",
            "metadata",
            "overrides",
            "appearance",
            "merchant",
            "executor",
            "additionalQuantities",
        ):
            if key in body:
                task[key] = body[key]
        if "requirements" in body and isinstance(body["requirements"], dict):
            task["requirements"] = {**task["requirements"], **body["requirements"]}
        if "barcodes" in body:
            if isinstance(body["barcodes"], list):
                task["barcodes"] = {
                    "required": list(body["barcodes"]),
                    "captured": task["barcodes"]["captured"],
                }
            elif isinstance(body["barcodes"], dict):
                task["barcodes"] = {**task["barcodes"], **body["barcodes"]}
        task["timeLastModified"] = now_ms(ctx)

        await emit_webhook(
            ctx,
            7,
            {"task": task},
            task_id=task["id"],
            worker_id=task.get("worker"),
            admin_id=auth.admin_id,
        )
        return render_task(request, task)

    @app.delete("/api/v2/tasks/{task_id}")
    async def delete_task(request: Request, task_id: str) -> Record:
        auth = authenticate(request, ctx)
        task = ctx.store["tasks"].get(task_id)
        if task is None:
            raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")
        require_task_access(auth, ctx, task)
        if task["state"] in (STATE_ACTIVE, STATE_COMPLETED):
            raise raise_error(
                412,
                "PreconditionFailed",
                "Cannot delete an active or completed task.",
            )
        worker_id = detach_task_from_container(ctx, task)
        ctx.store["tasks"].delete(task_id)
        for plan in ctx.store["route_plans"]:
            if task_id in plan.get("tasks", []):
                plan["tasks"].remove(task_id)
        await emit_webhook(
            ctx,
            8,
            {"task": task},
            task_id=task_id,
            worker_id=worker_id,
            admin_id=auth.admin_id,
        )
        return {"id": task_id}

    @app.post("/api/v2/tasks/{task_id}/clone")
    async def clone_task(request: Request, task_id: str, body: Record = Body(default={})) -> Record:
        auth = authenticate(request, ctx)
        orig = ctx.store["tasks"].get(task_id)
        if orig is None:
            raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")
        require_task_access(auth, ctx, orig)

        now = now_ms(ctx)
        org_id = ctx.store.meta["org_id"]
        cloned_id = new_onfleet_id(ctx)
        cloned_short = new_short_id(ctx)

        overrides = body.get("overrides") if isinstance(body, dict) else None
        cloned: Record = copy.deepcopy(orig)
        cloned.update(
            {
                "id": cloned_id,
                "shortId": cloned_short,
                "trackingURL": f"https://onfleet.com/track/{cloned_short}",
                "timeCreated": now,
                "timeLastModified": now,
                "worker": None,
                "state": STATE_UNASSIGNED,
                "dependencies": [],
                "eta": None,
                "trackingViewed": False,
                "estimatedArrivalTime": None,
                "estimatedCompletionTime": None,
                "completionDetails": {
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
                },
            }
        )
        if isinstance(overrides, dict):
            for k in ("notes", "completeAfter", "completeBefore", "quantity", "serviceTime", "metadata"):
                if k in overrides:
                    cloned[k] = overrides[k]

        target_ctype = "organizations"
        target_cid = org_id
        if not auth.is_super and auth.team_ids:
            target_ctype = "teams"
            target_cid = sorted(auth.team_ids)[0]

        ctx.store["tasks"].put(cloned)
        await place_task_in_container(ctx, cloned, target_ctype, target_cid, emit_events=False)

        await emit_webhook(ctx, 13, {"task": cloned}, task_id=cloned_id, admin_id=auth.admin_id)
        await emit_webhook(ctx, 6, {"task": cloned}, task_id=cloned_id, admin_id=auth.admin_id)
        return render_task(request, cloned)

    @app.post("/api/v2/tasks/{task_id}/complete")
    async def force_complete_task(request: Request, task_id: str, body: Record = Body(default={})) -> Record:
        auth = authenticate(request, ctx)
        task = ctx.store["tasks"].get(task_id)
        if task is None:
            raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")
        require_task_access(auth, ctx, task)
        details = body.get("completionDetails") if isinstance(body, dict) else {}
        if details is None:
            details = {}
        if not isinstance(details, dict):
            raise raise_error(400, "InvalidArgument", "'completionDetails' must be an object.")
        success = bool(details.get("success", True))
        notes = str(details.get("notes", ""))
        updated = await complete_task_record(
            ctx,
            task,
            success=success,
            notes=notes,
            failure_reason=str(details.get("failureReason", "NONE")),
            admin_id=auth.admin_id,
        )
        return render_task(request, updated)

    # -- Containers (Dispatch Queues) -----------------------------------------

    @app.get("/api/v2/containers/{ctype}/{cid}")
    async def get_container(request: Request, ctype: str, cid: str) -> Record:
        auth = authenticate(request, ctx)
        norm = normalize_container_type(ctype)
        if norm == "organizations":
            require_super(auth, "reading organization container")
        elif norm == "teams":
            require_team_access(auth, cid)
        else:
            worker = ctx.store["workers"].get(cid)
            if worker is None:
                raise raise_error(404, "ResourceNotFound", f"Worker '{cid}' not found.")
            require_worker_access(auth, worker)
        cont = ensure_container(ctx, norm, cid)
        return render_container(ctx, cont)

    @app.put("/api/v2/containers/{ctype}/{cid}")
    async def update_container(request: Request, ctype: str, cid: str, body: Record = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        norm = normalize_container_type(ctype)
        if norm == "organizations":
            require_super(auth, "updating organization container")
        elif norm == "teams":
            require_team_access(auth, cid)
        else:
            worker = ctx.store["workers"].get(cid)
            if worker is None:
                raise raise_error(404, "ResourceNotFound", f"Worker '{cid}' not found.")
            require_worker_access(auth, worker)

        cont = ensure_container(ctx, norm, cid)
        raw_tasks = body.get("tasks")
        if not isinstance(raw_tasks, list):
            raise raise_error(400, "InvalidArgument", "Container update requires a 'tasks' array.")

        # Insert or append mode when first element is an int (e.g. [0, id1, id2] or [-1, id1]).
        if raw_tasks and isinstance(raw_tasks[0], int) and not isinstance(raw_tasks[0], bool):
            idx = raw_tasks[0]
            if idx < -1:
                raise raise_error(
                    400, "InvalidArgument", "Container insert index must be >= 0 or -1 for append."
                )
            to_insert = [str(tid) for tid in raw_tasks[1:]]
            for tid in to_insert:
                task = ctx.store["tasks"].get(tid)
                if task is None:
                    raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
                if not auth.is_super:
                    t_teams = task_team_ids(ctx, task)
                    if t_teams and (not auth.team_ids or not t_teams.intersection(auth.team_ids)):
                        raise raise_error(403, "Forbidden", f"No permission to move task '{tid}'.")
            for offset, tid in enumerate(to_insert):
                task = ctx.store["tasks"].get(tid)
                assert task is not None
                insert_pos = None if idx == -1 else idx + offset
                await place_task_in_container(ctx, task, norm, cid, index=insert_pos, emit_events=True)
            return render_container(ctx, cont)

        # Full replacement mode: validate every incoming task ID first.
        new_ids = [str(tid) for tid in raw_tasks]
        if len(set(new_ids)) != len(new_ids):
            raise raise_error(400, "InvalidArgument", "Duplicate task IDs in container update.")

        active_in_cont = None
        if norm == "workers":
            w = ctx.store["workers"].get(cid)
            active_in_cont = w.get("activeTask") if w else None

        if active_in_cont and active_in_cont not in new_ids:
            raise raise_error(
                412,
                "PreconditionFailed",
                f"Cannot remove active task '{active_in_cont}' from worker container.",
            )

        for tid in new_ids:
            task = ctx.store["tasks"].get(tid)
            if task is None:
                raise raise_error(404, "ResourceNotFound", f"Task '{tid}' not found.")
            if task["state"] == STATE_COMPLETED:
                raise raise_error(412, "PreconditionFailed", f"Task '{tid}' is completed.")
            if task["state"] == STATE_ACTIVE and tid != active_in_cont:
                raise raise_error(412, "PreconditionFailed", f"Task '{tid}' is currently active.")
            if not auth.is_super:
                t_teams = task_team_ids(ctx, task)
                if t_teams and (not auth.team_ids or not t_teams.intersection(auth.team_ids)):
                    raise raise_error(403, "Forbidden", f"No permission to move task '{tid}'.")

        # Move removed tasks back to org (or team for standard dispatchers) unassigned container.
        org_id = ctx.store.meta["org_id"]
        fallback_ctype = "organizations"
        fallback_cid = org_id
        if norm == "workers" and not auth.is_super and auth.team_ids:
            fallback_ctype = "teams"
            fallback_cid = sorted(auth.team_ids)[0]

        removed_ids = [tid for tid in list(cont["tasks"]) if tid not in new_ids]
        for tid in removed_ids:
            task = ctx.store["tasks"].get(tid)
            if task is None or task["state"] in (STATE_ACTIVE, STATE_COMPLETED):
                continue
            if norm == "organizations":
                # Already in org container — just leave out of list? Keep invariant: detach only if moving elsewhere.
                cont["tasks"].remove(tid)
            else:
                await place_task_in_container(ctx, task, fallback_ctype, fallback_cid, emit_events=True)

        # Place incoming tasks in exact order.
        for pos, tid in enumerate(new_ids):
            task = ctx.store["tasks"].get(tid)
            assert task is not None
            if task["state"] == STATE_ACTIVE and tid == active_in_cont:
                if tid in cont["tasks"]:
                    cont["tasks"].remove(tid)
                cont["tasks"].insert(pos, tid)
                w = ctx.store["workers"].get(cid)
                if w is not None:
                    w["tasks"] = list(cont["tasks"])
            else:
                await place_task_in_container(ctx, task, norm, cid, index=pos, emit_events=True)

        return render_container(ctx, cont)
