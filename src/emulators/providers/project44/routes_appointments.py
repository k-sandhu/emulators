"""Warehouse dock appointment scheduling, conflict detection, and check-in/out routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    ACTIVE_APPOINTMENT_STATUSES,
    APPOINTMENT_TRANSITIONS,
    DOCK_DOORS,
    VALID_APPOINTMENT_STATUSES,
    authenticate,
    emit_webhook,
    fail,
    paginate,
)


def _find_warehouse(ctx: ProviderContext, warehouse_id: str) -> Any:
    for wh in ctx.world.warehouses:
        if wh.id == warehouse_id or wh.code.lower() == warehouse_id.lower():
            return wh
    raise fail(400, f"Unknown warehouseId '{warehouse_id}'.")


def _parse_window(start_raw: Any, end_raw: Any) -> tuple[datetime, datetime]:
    if not start_raw or not end_raw:
        raise fail(400, "'startDateTime' and 'endDateTime' are required.")
    try:
        start_dt = parse_instant(str(start_raw))
        end_dt = parse_instant(str(end_raw))
    except ValueError as exc:
        raise fail(400, "Invalid ISO-8601 format for 'startDateTime' or 'endDateTime'.") from exc
    if end_dt <= start_dt:
        raise fail(400, "'endDateTime' must be strictly after 'startDateTime'.")
    return start_dt, end_dt


def _check_dock_conflict(
    ctx: ProviderContext,
    *,
    warehouse_id: str,
    dock_door: str,
    start_dt: datetime,
    end_dt: datetime,
    exclude_id: str | None = None,
) -> None:
    """Raise 409 Conflict if any active appointment overlaps on the same warehouse & dock door."""
    for existing in ctx.store.collection("appointments"):
        if exclude_id and existing["id"] == exclude_id:
            continue
        if existing.get("warehouseId") != warehouse_id or existing.get("dockDoor") != dock_door:
            continue
        if existing.get("status") not in ACTIVE_APPOINTMENT_STATUSES:
            continue
        ex_start = parse_instant(str(existing["startDateTime"]))
        ex_end = parse_instant(str(existing["endDateTime"]))
        if start_dt < ex_end and ex_start < end_dt:
            raise fail(
                409,
                (
                    f"Dock conflict at warehouse '{warehouse_id}' door '{dock_door}': "
                    f"overlaps appointment '{existing['id']}' "
                    f"({existing['startDateTime']} - {existing['endDateTime']})."
                ),
                code="DOCK_SLOT_CONFLICT",
            )


def register_appointment_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount Project44 v4 warehouse dock appointment routes."""

    @app.get("/api/v4/appointments")
    async def list_appointments(request: Request) -> Record:
        auth = authenticate(request, ctx)
        q = request.query_params
        acl_col = ctx.store.collection("_acl")

        rows = [
            a for a in ctx.store.collection("appointments").values() if auth.can_access(acl_col.get(a["id"]))
        ]

        if wh_id := q.get("warehouseId"):
            rows = [a for a in rows if a.get("warehouseId") == wh_id]
        if dock := q.get("dockDoor"):
            rows = [a for a in rows if str(a.get("dockDoor", "")).upper() == dock.upper()]
        if status := q.get("status"):
            rows = [a for a in rows if str(a.get("status", "")).upper() == status.upper()]
        if sid := q.get("shipmentId"):
            rows = [a for a in rows if a.get("shipmentId") == sid]
        if from_raw := q.get("fromDateTime"):
            try:
                from_dt = parse_instant(from_raw)
            except ValueError as exc:
                raise fail(400, "Invalid 'fromDateTime' filter.") from exc
            rows = [a for a in rows if parse_instant(str(a["endDateTime"])) >= from_dt]
        if to_raw := q.get("toDateTime"):
            try:
                to_dt = parse_instant(to_raw)
            except ValueError as exc:
                raise fail(400, "Invalid 'toDateTime' filter.") from exc
            rows = [a for a in rows if parse_instant(str(a["startDateTime"])) <= to_dt]

        rows.sort(key=lambda a: str(a.get("startDateTime") or ""))
        return paginate(request, rows)

    @app.post("/api/v4/appointments", status_code=201)
    async def create_appointment(request: Request, body: Record) -> Record:
        auth = authenticate(request, ctx)
        wh_raw = body.get("warehouseId")
        if not isinstance(wh_raw, str) or not wh_raw.strip():
            raise fail(400, "'warehouseId' is required.")
        wh = _find_warehouse(ctx, wh_raw.strip())

        if not auth.is_admin and wh.id not in auth.allowed_warehouse_ids:
            raise fail(
                403,
                f"User '{auth.actor}' cannot schedule dock appointments for warehouse '{wh.id}'.",
                code="FORBIDDEN",
            )

        dock_door = str(body.get("dockDoor") or "").strip().upper()
        if dock_door not in DOCK_DOORS:
            raise fail(400, f"Invalid 'dockDoor' '{dock_door}'. Allowed: {DOCK_DOORS[0]}..{DOCK_DOORS[-1]}.")

        start_dt, end_dt = _parse_window(body.get("startDateTime"), body.get("endDateTime"))

        shipment_id = body.get("shipmentId")
        if shipment_id is not None:
            shipment_id = str(shipment_id)
            if ctx.store.collection("shipments").get(shipment_id) is None:
                raise fail(404, f"Linked shipment '{shipment_id}' not found.", code="NOT_FOUND")

        appt_type = str(body.get("appointmentType") or "OUTBOUND").upper()
        if appt_type not in ("INBOUND", "OUTBOUND"):
            raise fail(400, "'appointmentType' must be 'INBOUND' or 'OUTBOUND'.")

        carrier_id = body.get("carrierIdentifier")
        if carrier_id is None and body.get("carrierScac"):
            carrier_id = {"type": "SCAC", "value": str(body["carrierScac"]).strip().upper()}

        with ctx.store.lock:
            _check_dock_conflict(
                ctx,
                warehouse_id=wh.id,
                dock_door=dock_door,
                start_dt=start_dt,
                end_dt=end_dt,
            )
            now = ctx.clock.now()
            appt_id = ctx.ids.guid()
            appt: Record = {
                "id": appt_id,
                "warehouseId": wh.id,
                "warehouseCode": wh.code,
                "dockDoor": dock_door,
                "appointmentType": appt_type,
                "status": "SCHEDULED",
                "startDateTime": isoformat_z(start_dt),
                "endDateTime": isoformat_z(end_dt),
                "shipmentId": shipment_id,
                "carrierIdentifier": carrier_id,
                "driverName": body.get("driverName"),
                "trailerNumber": body.get("trailerNumber"),
                "notes": body.get("notes") or "",
                "checkedInDateTime": None,
                "checkedOutDateTime": None,
                "createdDateTime": isoformat_z(now),
                "updatedDateTime": isoformat_z(now),
            }
            ctx.store.collection("appointments").put(appt)
            ctx.store.collection("_acl").put(
                {
                    "id": appt_id,
                    "kind": "appointment",
                    "client_id": None,
                    "warehouse_id": wh.id,
                    "office_id": wh.office_id,
                    "created_by": auth.user_id,
                }
            )

        await emit_webhook(
            ctx,
            "APPOINTMENT_UPDATED",
            {"action": "CREATED", "appointment": appt},
            shipment_id=shipment_id,
            appointment_id=appt_id,
        )
        return appt

    def _get_visible_appointment(request: Request, appointment_id: str) -> Record:
        auth = authenticate(request, ctx)
        appt = ctx.store.collection("appointments").get(appointment_id)
        if appt is None:
            raise fail(404, f"Appointment '{appointment_id}' not found.", code="NOT_FOUND")
        acl = ctx.store.collection("_acl").get(appointment_id)
        auth.require_access(acl, f"appointment '{appointment_id}'")
        return appt

    @app.get("/api/v4/appointments/{appointment_id}")
    async def get_appointment(request: Request, appointment_id: str) -> Record:
        return _get_visible_appointment(request, appointment_id)

    @app.patch("/api/v4/appointments/{appointment_id}")
    async def patch_appointment(request: Request, appointment_id: str, body: Record) -> Record:
        appt = _get_visible_appointment(request, appointment_id)
        now = ctx.clock.now()
        prev_status = str(appt["status"])

        new_dock = str(body.get("dockDoor") or appt["dockDoor"]).strip().upper()
        if new_dock not in DOCK_DOORS:
            raise fail(400, f"Invalid 'dockDoor' '{new_dock}'. Allowed: {DOCK_DOORS[0]}..{DOCK_DOORS[-1]}.")

        new_start_raw = body.get("startDateTime", appt["startDateTime"])
        new_end_raw = body.get("endDateTime", appt["endDateTime"])
        start_dt, end_dt = _parse_window(new_start_raw, new_end_raw)

        new_status = prev_status
        if "status" in body and body["status"] is not None:
            candidate = str(body["status"]).strip().upper()
            if candidate not in VALID_APPOINTMENT_STATUSES:
                raise fail(
                    400,
                    f"Invalid appointment status '{candidate}'. Allowed: {', '.join(VALID_APPOINTMENT_STATUSES)}.",
                )
            allowed_next = APPOINTMENT_TRANSITIONS.get(prev_status, frozenset())
            if candidate not in allowed_next:
                raise fail(
                    409,
                    f"Cannot transition appointment from '{prev_status}' to '{candidate}'.",
                    code="INVALID_STATE_TRANSITION",
                )
            new_status = candidate

        with ctx.store.lock:
            if new_status in ACTIVE_APPOINTMENT_STATUSES:
                _check_dock_conflict(
                    ctx,
                    warehouse_id=str(appt["warehouseId"]),
                    dock_door=new_dock,
                    start_dt=start_dt,
                    end_dt=end_dt,
                    exclude_id=appointment_id,
                )

            appt["dockDoor"] = new_dock
            appt["startDateTime"] = isoformat_z(start_dt)
            appt["endDateTime"] = isoformat_z(end_dt)
            appt["status"] = new_status
            if "driverName" in body:
                appt["driverName"] = body["driverName"]
            if "trailerNumber" in body:
                appt["trailerNumber"] = body["trailerNumber"]
            if "notes" in body:
                appt["notes"] = body["notes"]
            if new_status == "CHECKED_IN" and not appt.get("checkedInDateTime"):
                appt["checkedInDateTime"] = isoformat_z(now)
            if new_status in ("CHECKED_OUT", "COMPLETED") and not appt.get("checkedOutDateTime"):
                appt["checkedOutDateTime"] = isoformat_z(now)
            appt["updatedDateTime"] = isoformat_z(now)
            ctx.store.collection("appointments").put(appt)

        await emit_webhook(
            ctx,
            "APPOINTMENT_UPDATED",
            {"action": "UPDATED", "previousStatus": prev_status, "appointment": appt},
            shipment_id=appt.get("shipmentId"),
            appointment_id=appointment_id,
        )
        return appt

    @app.delete("/api/v4/appointments/{appointment_id}", status_code=204)
    async def delete_appointment(request: Request, appointment_id: str) -> Response:
        appt = _get_visible_appointment(request, appointment_id)
        ctx.store.collection("appointments").delete(appointment_id)
        ctx.store.collection("_acl").delete(appointment_id)
        await emit_webhook(
            ctx,
            "APPOINTMENT_UPDATED",
            {"action": "DELETED", "appointment": {**appt, "status": "CANCELLED"}},
            shipment_id=appt.get("shipmentId"),
            appointment_id=appointment_id,
        )
        return Response(status_code=204)
