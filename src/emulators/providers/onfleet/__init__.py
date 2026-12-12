"""Onfleet Logistics Planning & Dispatching API v2 emulator."""

from __future__ import annotations

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.onfleet.common import (
    DEFAULT_API_KEY,
    STATE_ACTIVE,
    STATE_ASSIGNED,
    container_key,
    emit_webhook,
    ensure_container,
    estimate_travel_seconds,
    haversine_meters,
    now_ms,
    onfleet_error_body,
    place_task_in_container,
    raise_error,
    sync_route_plans_for_task,
    validate_location,
)
from emulators.providers.onfleet.routes_core import register_core_routes
from emulators.providers.onfleet.routes_dispatch import register_dispatch_routes
from emulators.providers.onfleet.routes_tasks import complete_task_record, register_task_routes
from emulators.providers.onfleet.seed import seed_onfleet


class Onfleet(Provider):
    name = "onfleet"
    title = "Onfleet Dispatch & Routing"
    default_port = 44149
    hosts = ("onfleet.com", "api.onfleet.com")
    description = (
        "Last-mile logistics planning, fleet dispatch, route optimization, container queues, "
        "and HMAC-SHA512 signed webhook events."
    )
    credentials = {
        "api_key": DEFAULT_API_KEY,
        "auth": "HTTP Basic username=<api_key>, empty password (or Bearer token from /_emulator/tokens)",
        "env_override": "EMULATORS_ONFLEET_API_KEY",
    }

    def error_body(self, status: int, code: str, message: str) -> Record:
        return onfleet_error_body(status, code, message)

    def seed(self, ctx: ProviderContext) -> None:
        seed_onfleet(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_core_routes(app, ctx)
        register_task_routes(app, ctx)
        register_dispatch_routes(app, ctx)


PROVIDER = Onfleet()


# -- Control-plane simulation actions -----------------------------------------


@PROVIDER.action("start_task")
async def action_start_task(ctx: ProviderContext, payload: Record) -> Record:
    """Transition an assigned task from state 1 -> 2 (Active), compute ETA, and emit trigger 0."""
    task_id = payload.get("taskId") or payload.get("id")
    if not task_id:
        raise raise_error(400, "InvalidArgument", "'taskId' is required.")
    task = ctx.store["tasks"].get(str(task_id))
    if task is None:
        raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")

    if payload.get("workerId") and task["state"] == 0:
        worker_check = ctx.store["workers"].get(str(payload["workerId"]))
        if worker_check is None:
            raise raise_error(404, "ResourceNotFound", f"Worker '{payload['workerId']}' not found.")
        await place_task_in_container(ctx, task, "workers", worker_check["id"], emit_events=True)

    if task["state"] != STATE_ASSIGNED or not task.get("worker"):
        raise raise_error(
            412,
            "PreconditionFailed",
            f"Task '{task['id']}' must be in Assigned state (1) with a worker to start.",
        )

    worker = ctx.store["workers"].get(task["worker"])
    if worker is None:
        raise raise_error(404, "ResourceNotFound", f"Assigned worker '{task['worker']}' not found.")
    if worker.get("activeTask") and worker["activeTask"] != task["id"]:
        raise raise_error(
            412,
            "PreconditionFailed",
            f"Worker '{worker['id']}' already has active task '{worker['activeTask']}'.",
        )

    now = now_ms(ctx)
    task["state"] = STATE_ACTIVE
    task["timeLastModified"] = now
    worker["activeTask"] = task["id"]
    worker["onDuty"] = True
    worker["timeLastSeen"] = now
    worker["timeLastModified"] = now

    w_cont = ensure_container(ctx, "workers", worker["id"])
    if task["id"] in w_cont["tasks"]:
        w_cont["tasks"].remove(task["id"])
    w_cont["tasks"].insert(0, task["id"])
    w_cont["activeTask"] = task["id"]
    w_cont["timeLastModified"] = now
    worker["tasks"] = list(w_cont["tasks"])

    dest_loc = (task.get("destination") or {}).get("location")
    w_loc = worker.get("location")
    eta_s = 0
    if dest_loc and w_loc:
        dist_m = haversine_meters(w_loc, dest_loc)
        vtype = str((worker.get("vehicle") or {}).get("type", "CAR")).upper()
        eta_s = estimate_travel_seconds(dist_m, vtype)
    task["eta"] = now + eta_s * 1000
    task["estimatedArrivalTime"] = task["eta"]
    task["estimatedCompletionTime"] = now + (eta_s + int(task.get("serviceTime") or 0)) * 1000

    comp = task.setdefault("completionDetails", {})
    if w_loc:
        comp["firstLocation"] = list(w_loc)
    comp.setdefault("events", []).append(
        {"name": "start", "time": now, "location": list(w_loc) if w_loc else []}
    )

    await emit_webhook(
        ctx,
        0,
        {"task": task},
        task_id=task["id"],
        worker_id=worker["id"],
        action_type="WORKER",
    )
    await sync_route_plans_for_task(ctx, task["id"])
    return task


@PROVIDER.action("arrive_task")
async def action_arrive_task(ctx: ProviderContext, payload: Record) -> Record:
    """Record worker arrival at an active task destination and emit trigger 2 (taskArrival)."""
    task_id = payload.get("taskId") or payload.get("id")
    if not task_id:
        raise raise_error(400, "InvalidArgument", "'taskId' is required.")
    task = ctx.store["tasks"].get(str(task_id))
    if task is None:
        raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")
    if task["state"] != STATE_ACTIVE:
        raise raise_error(
            412,
            "PreconditionFailed",
            f"Task '{task['id']}' must be Active (state 2) to record arrival.",
        )

    now = now_ms(ctx)
    loc: list[float] | None = None
    if payload.get("location") is not None:
        loc = validate_location(payload["location"])
    elif (task.get("destination") or {}).get("location"):
        loc = list(task["destination"]["location"])

    worker_id = task.get("worker")
    if worker_id:
        worker = ctx.store["workers"].get(worker_id)
        if worker is not None:
            if loc is not None:
                worker["location"] = loc
            worker["timeLastSeen"] = now
            worker["timeLastModified"] = now

    task["eta"] = now
    task["estimatedArrivalTime"] = now
    task["timeLastModified"] = now
    task.setdefault("completionDetails", {}).setdefault("events", []).append(
        {"name": "arrival", "time": now, "location": list(loc) if loc else []}
    )

    await emit_webhook(
        ctx,
        2,
        {"task": task},
        task_id=task["id"],
        worker_id=worker_id,
        action_type="WORKER",
    )
    return task


@PROVIDER.action("complete_task")
async def action_complete_task(ctx: ProviderContext, payload: Record) -> Record:
    """Complete a task with POD (signature/photo/notes), advance analytics, and emit trigger 3."""
    task_id = payload.get("taskId") or payload.get("id")
    if not task_id:
        raise raise_error(400, "InvalidArgument", "'taskId' is required.")
    task = ctx.store["tasks"].get(str(task_id))
    if task is None:
        raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")

    loc = validate_location(payload["location"]) if payload.get("location") is not None else None
    photo_ids = payload.get("photoUploadIds")
    if photo_ids is not None and not isinstance(photo_ids, list):
        raise raise_error(400, "InvalidArgument", "'photoUploadIds' must be a list of strings.")

    return await complete_task_record(
        ctx,
        task,
        success=True,
        notes=str(payload.get("notes", "")),
        signature_upload_id=payload.get("signatureUploadId"),
        photo_upload_ids=[str(p) for p in photo_ids] if photo_ids is not None else None,
        location=loc,
        action_type="WORKER",
    )


@PROVIDER.action("fail_task")
async def action_fail_task(ctx: ProviderContext, payload: Record) -> Record:
    """Fail a task (state -> 3 with success=False), update analytics, and emit trigger 4."""
    task_id = payload.get("taskId") or payload.get("id")
    if not task_id:
        raise raise_error(400, "InvalidArgument", "'taskId' is required.")
    task = ctx.store["tasks"].get(str(task_id))
    if task is None:
        raise raise_error(404, "ResourceNotFound", f"Task '{task_id}' not found.")

    loc = validate_location(payload["location"]) if payload.get("location") is not None else None
    return await complete_task_record(
        ctx,
        task,
        success=False,
        notes=str(payload.get("notes", "")),
        failure_reason=str(payload.get("failureReason", "UNABLE_TO_LOCATE")),
        location=loc,
        action_type="WORKER",
    )


@PROVIDER.action("update_worker_location")
async def action_update_worker_location(ctx: ProviderContext, payload: Record) -> Record:
    """Update worker GPS ``[lng, lat]``, recompute active task ETA, and fire trigger 1 (taskEta)."""
    worker_id = payload.get("workerId") or payload.get("id")
    if not worker_id:
        raise raise_error(400, "InvalidArgument", "'workerId' is required.")
    worker = ctx.store["workers"].get(str(worker_id))
    if worker is None:
        raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")

    if "location" in payload and payload["location"] is not None:
        loc = validate_location(payload["location"])
    elif "longitude" in payload and "latitude" in payload:
        loc = validate_location([payload["longitude"], payload["latitude"]])
    else:
        raise raise_error(400, "InvalidArgument", "'location' ([lng, lat]) is required.")

    now = now_ms(ctx)
    worker["location"] = loc
    worker["timeLastSeen"] = now
    worker["timeLastModified"] = now

    active_id = worker.get("activeTask")
    eta_ms: int | None = None
    eta_s: int | None = None
    if active_id:
        task = ctx.store["tasks"].get(active_id)
        if task is not None and task["state"] == STATE_ACTIVE:
            dest_loc = (task.get("destination") or {}).get("location")
            if dest_loc:
                dist_m = haversine_meters(loc, dest_loc)
                vtype = str((worker.get("vehicle") or {}).get("type", "CAR")).upper()
                eta_s = estimate_travel_seconds(dist_m, vtype)
                eta_ms = now + eta_s * 1000
                task["eta"] = eta_ms
                task["estimatedArrivalTime"] = eta_ms
                task["estimatedCompletionTime"] = now + (eta_s + int(task.get("serviceTime") or 0)) * 1000
                task["timeLastModified"] = now

                notified: dict[str, bool] = ctx.store.meta.setdefault("eta_notified", {})
                force_eta = bool(payload.get("forceEtaWebhook", False))
                for hook in ctx.store["webhooks"]:
                    if hook.get("trigger") != 1 or not hook.get("isEnabled", True):
                        continue
                    thresh = int(hook.get("threshold") or 300)
                    key = f"{task['id']}:{hook['id']}"
                    if eta_s <= thresh and (force_eta or not notified.get(key)):
                        notified[key] = True
                        await emit_webhook(
                            ctx,
                            1,
                            {"task": task, "worker": worker, "eta": eta_ms, "etaSeconds": eta_s},
                            task_id=task["id"],
                            worker_id=worker["id"],
                            action_type="WORKER",
                            hooks_filter=[hook],
                        )

    return {
        "worker": worker,
        "activeTask": active_id,
        "eta": eta_ms,
        "etaSeconds": eta_s,
    }


@PROVIDER.action("set_worker_duty")
async def action_set_worker_duty(ctx: ProviderContext, payload: Record) -> Record:
    """Toggle worker ``onDuty`` status and emit trigger 5 (workerDuty)."""
    worker_id = payload.get("workerId") or payload.get("id")
    if not worker_id:
        raise raise_error(400, "InvalidArgument", "'workerId' is required.")
    if "onDuty" not in payload or not isinstance(payload["onDuty"], bool):
        raise raise_error(400, "InvalidArgument", "'onDuty' boolean is required.")

    worker = ctx.store["workers"].get(str(worker_id))
    if worker is None:
        raise raise_error(404, "ResourceNotFound", f"Worker '{worker_id}' not found.")

    now = now_ms(ctx)
    worker["onDuty"] = payload["onDuty"]
    worker["timeLastSeen"] = now
    worker["timeLastModified"] = now

    w_cont = ctx.store["containers"].get(container_key("workers", worker["id"]))
    if w_cont is not None:
        w_cont["timeLastModified"] = now

    await emit_webhook(
        ctx,
        5,
        {"worker": worker, "status": 1 if worker["onDuty"] else 0},
        worker_id=worker["id"],
        action_type="WORKER",
    )
    return worker
