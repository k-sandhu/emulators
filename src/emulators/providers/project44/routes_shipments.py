"""Multimodal shipment CRUD, tracking views, ETA computation, and telemetry event routes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    EVENT_TO_STATUS,
    VALID_CARRIER_ID_TYPES,
    VALID_EVENT_TYPES,
    VALID_MODES,
    VALID_SHIPMENT_ID_TYPES,
    VALID_SHIPMENT_STATUSES,
    authenticate,
    compute_predicted_eta,
    coords_for_address,
    destination_stop,
    emit_webhook,
    fail,
    paginate,
    stop_coords,
)


def _validate_carrier_identifier(raw: Any) -> Record:
    if not isinstance(raw, dict):
        raise fail(400, "'carrierIdentifier' must be an object with 'type' and 'value'.")
    ctype = str(raw.get("type") or "").upper()
    value = str(raw.get("value") or "").strip()
    if ctype not in VALID_CARRIER_ID_TYPES:
        raise fail(
            400,
            f"Invalid carrierIdentifier.type '{ctype}'. Must be one of {', '.join(VALID_CARRIER_ID_TYPES)}.",
        )
    if not value:
        raise fail(400, "'carrierIdentifier.value' is required.")
    return {"type": ctype, "value": value}


def _validate_shipment_identifiers(raw: Any) -> list[Record]:
    if not isinstance(raw, list) or not raw:
        raise fail(400, "'shipmentIdentifiers' must be a non-empty list.")
    cleaned: list[Record] = []
    for item in raw:
        if not isinstance(item, dict):
            raise fail(400, "Each entry in 'shipmentIdentifiers' must be an object.")
        itype = str(item.get("type") or "").upper()
        value = str(item.get("value") or "").strip()
        if itype not in VALID_SHIPMENT_ID_TYPES:
            raise fail(
                400,
                f"Invalid shipment identifier type '{itype}'. Allowed: {', '.join(VALID_SHIPMENT_ID_TYPES)}.",
            )
        if not value:
            raise fail(400, "Each shipment identifier must include a non-empty 'value'.")
        cleaned.append({"type": itype, "value": value})
    return cleaned


def _normalize_stops(raw: Any, now: datetime) -> list[Record]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise fail(400, "'shipmentStops' must be a list.")
    stops: list[Record] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise fail(400, "Each stop in 'shipmentStops' must be an object.")
        stop_num = int(item.get("stopNumber") or idx)
        stop_type = str(item.get("stopType") or ("ORIGIN" if idx == 1 else "DESTINATION")).upper()
        loc = dict(item.get("location") or {})
        addr = loc.get("address")
        if isinstance(addr, dict) and not loc.get("geoCoordinates"):
            lat, lng = coords_for_address(addr)
            loc["geoCoordinates"] = {"latitude": lat, "longitude": lng}
        window = item.get("appointmentWindow")
        if not isinstance(window, dict):
            base = now + timedelta(days=0 if stop_num == 1 else 2)
            window = {
                "startDateTime": isoformat_z(base),
                "endDateTime": isoformat_z(base + timedelta(hours=2)),
            }
        stops.append(
            {
                "stopNumber": stop_num,
                "stopType": stop_type,
                "appointmentWindow": window,
                "location": loc,
            }
        )
    return stops


def _extract_scope_from_shipment(
    ctx: ProviderContext, stops: list[Record], attributes: list[Record]
) -> tuple[str | None, str | None, str | None]:
    client_id: str | None = None
    warehouse_id: str | None = None
    office_id: str | None = None
    for stop in stops:
        loc = stop.get("location") or {}
        if not warehouse_id and loc.get("warehouseId"):
            warehouse_id = str(loc["warehouseId"])
        if not office_id and loc.get("officeId"):
            office_id = str(loc["officeId"])
        if not client_id and loc.get("clientId"):
            client_id = str(loc["clientId"])
    for attr in attributes:
        if not isinstance(attr, dict):
            continue
        name = str(attr.get("name") or "")
        val = attr.get("value")
        if name == "clientId" and val and not client_id:
            client_id = str(val)
        elif name == "warehouseId" and val and not warehouse_id:
            warehouse_id = str(val)
        elif name == "officeId" and val and not office_id:
            office_id = str(val)
    if warehouse_id and not office_id:
        for wh in ctx.world.warehouses:
            if wh.id == warehouse_id:
                office_id = wh.office_id
                break
    return client_id, warehouse_id, office_id


def _shipment_events(ctx: ProviderContext, shipment_id: str) -> list[Record]:
    events = ctx.store.collection("events").where(shipmentId=shipment_id)
    events.sort(key=lambda e: str(e.get("timestamp") or ""))
    return events


def _matches_identifier(shipment: Record, id_type: str | None, id_value: str) -> bool:
    target = id_value.strip().lower()
    for ident in shipment.get("shipmentIdentifiers") or []:
        val = str(ident.get("value") or "").lower()
        itype = str(ident.get("type") or "").upper()
        if val == target and (id_type is None or itype == id_type.upper()):
            return True
    return False


async def record_tracking_event(
    ctx: ProviderContext,
    shipment: Record,
    payload: Record,
) -> tuple[Record, Record]:
    """Append a carrier telemetry/milestone event, recompute ETA & delay risk, and fire webhooks."""
    raw_type = payload.get("eventType") or payload.get("statusCode")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise fail(400, "'eventType' is required.")
    event_type = raw_type.strip().upper()
    if event_type not in VALID_EVENT_TYPES:
        raise fail(
            400,
            f"Unsupported eventType '{event_type}'. Allowed: {', '.join(VALID_EVENT_TYPES)}.",
        )

    raw_ts = payload.get("timestamp")
    if raw_ts is not None:
        try:
            event_dt = parse_instant(str(raw_ts))
        except ValueError as exc:
            raise fail(400, f"Invalid timestamp '{raw_ts}'.") from exc
    else:
        event_dt = ctx.clock.now()

    coords: tuple[float, float] | None = None
    raw_geo = payload.get("geoCoordinates")
    if isinstance(raw_geo, dict):
        if raw_geo.get("latitude") is None or raw_geo.get("longitude") is None:
            raise fail(400, "'geoCoordinates' must contain numeric 'latitude' and 'longitude'.")
        try:
            coords = (float(raw_geo["latitude"]), float(raw_geo["longitude"]))
        except (TypeError, ValueError) as exc:
            raise fail(400, "'geoCoordinates' latitude and longitude must be numbers.") from exc
    elif payload.get("latitude") is not None and payload.get("longitude") is not None:
        try:
            coords = (float(payload["latitude"]), float(payload["longitude"]))
        except (TypeError, ValueError) as exc:
            raise fail(400, "'latitude' and 'longitude' must be numbers.") from exc
    else:
        if event_type in ("DELIVERED", "ARRIVED_AT_DELIVERY"):
            coords = stop_coords(destination_stop(shipment))
        elif event_type in ("DISPATCHED", "ARRIVED_AT_PICKUP", "DEPARTED_PICKUP"):
            stops = shipment.get("shipmentStops") or []
            coords = stop_coords(stops[0]) if stops else None
        else:
            latest = shipment.get("latestStatusUpdate") or {}
            prev_geo = latest.get("geoCoordinates")
            if isinstance(prev_geo, dict) and prev_geo.get("latitude") is not None:
                coords = (float(prev_geo["latitude"]), float(prev_geo["longitude"]))
            else:
                stops = shipment.get("shipmentStops") or []
                coords = stop_coords(stops[0]) if stops else None

    default_delay = 180 if event_type == "DELAYED_TRAFFIC" else (720 if event_type == "CUSTOMS_HOLD" else 0)
    raw_delay = payload.get("delayMinutes")
    if raw_delay is not None:
        try:
            extra_delay = int(raw_delay)
        except (TypeError, ValueError) as exc:
            raise fail(400, "'delayMinutes' must be an integer.") from exc
        if extra_delay < 0:
            raise fail(400, "'delayMinutes' must be >= 0.")
    else:
        extra_delay = default_delay

    stop_num = payload.get("stopNumber")
    if stop_num is None:
        if event_type in ("DISPATCHED", "ARRIVED_AT_PICKUP", "DEPARTED_PICKUP"):
            stop_num = 1
        elif event_type in ("ARRIVED_AT_DELIVERY", "DELIVERED"):
            dest = destination_stop(shipment)
            stop_num = int(dest.get("stopNumber", 2)) if dest else 2

    description = str(payload.get("description") or f"{event_type.replace('_', ' ').title()} event recorded.")
    location = payload.get("location") if isinstance(payload.get("location"), dict) else {}

    event: Record = {
        "id": ctx.ids.guid(),
        "shipmentId": shipment["id"],
        "eventType": event_type,
        "statusCode": event_type,
        "timestamp": isoformat_z(event_dt),
        "description": description,
        "stopNumber": stop_num,
        "geoCoordinates": (
            {"latitude": round(coords[0], 6), "longitude": round(coords[1], 6)} if coords else None
        ),
        "location": location,
    }
    if extra_delay:
        event["delayMinutes"] = extra_delay
    if payload.get("signedBy"):
        event["signedBy"] = str(payload["signedBy"])

    prev_status = shipment.get("status")
    prev_eta = dict(shipment.get("predictedEta") or {})

    new_status = EVENT_TO_STATUS.get(event_type, str(prev_status or "IN_TRANSIT"))
    shipment["status"] = new_status
    shipment["latestStatusUpdate"] = event
    new_eta = compute_predicted_eta(
        shipment,
        now=event_dt,
        current_coords=coords,
        extra_delay_minutes=extra_delay,
        event_type=event_type,
    )
    shipment["predictedEta"] = new_eta
    shipment["updatedDateTime"] = isoformat_z(event_dt)

    ctx.store.collection("events").put(event)
    ctx.store.collection("shipments").put(shipment)

    await emit_webhook(
        ctx,
        "SHIPMENT_STATUS_UPDATE",
        {
            "shipmentId": shipment["id"],
            "previousStatus": prev_status,
            "status": new_status,
            "event": event,
            "predictedEta": new_eta,
        },
        shipment_id=shipment["id"],
    )

    if prev_eta.get("estimatedArrivalDateTime") != new_eta.get("estimatedArrivalDateTime") or prev_eta.get(
        "delayRisk"
    ) != new_eta.get("delayRisk"):
        await emit_webhook(
            ctx,
            "SHIPMENT_ETA_UPDATE",
            {
                "shipmentId": shipment["id"],
                "previousEta": prev_eta,
                "predictedEta": new_eta,
                "event": event,
            },
            shipment_id=shipment["id"],
        )

    if event_type in ("DELAYED_TRAFFIC", "CUSTOMS_HOLD"):
        await emit_webhook(
            ctx,
            "SHIPMENT_EXCEPTION",
            {
                "shipmentId": shipment["id"],
                "exceptionType": event_type,
                "delayMinutes": extra_delay,
                "event": event,
                "predictedEta": new_eta,
            },
            shipment_id=shipment["id"],
        )

    if event_type == "DELIVERED":
        await emit_webhook(
            ctx,
            "SHIPMENT_DELIVERED",
            {
                "shipmentId": shipment["id"],
                "deliveredDateTime": event["timestamp"],
                "event": event,
                "predictedEta": new_eta,
            },
            shipment_id=shipment["id"],
        )

    return event, new_eta


def register_shipment_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount Project44 v4 shipment, tracking, ETA, and telemetry event routes."""

    @app.get("/api/v4/shipments")
    async def list_shipments(request: Request) -> Record:
        auth = authenticate(request, ctx)
        q = request.query_params
        acl_col = ctx.store.collection("_acl")

        rows = [
            s for s in ctx.store.collection("shipments").values() if auth.can_access(acl_col.get(s["id"]))
        ]

        if mode := q.get("mode"):
            rows = [s for s in rows if str(s.get("mode", "")).upper() == mode.upper()]
        if status := q.get("status"):
            rows = [s for s in rows if str(s.get("status", "")).upper() == status.upper()]
        carrier = q.get("carrierScac") or q.get("carrier")
        if carrier:
            target_c = carrier.strip().lower()
            rows = [
                s
                for s in rows
                if str((s.get("carrierIdentifier") or {}).get("value", "")).lower() == target_c
            ]
        if wh_id := q.get("warehouseId"):
            rows = [s for s in rows if (acl_col.get(s["id"]) or {}).get("warehouse_id") == wh_id]
        if client_id := q.get("clientId"):
            rows = [s for s in rows if (acl_col.get(s["id"]) or {}).get("client_id") == client_id]

        id_type = q.get("identifierType")
        id_value = q.get("identifierValue")
        if id_value:
            rows = [s for s in rows if _matches_identifier(s, id_type, id_value)]
        if bol := q.get("billOfLading"):
            rows = [s for s in rows if _matches_identifier(s, "BILL_OF_LADING", bol)]
        if order_num := q.get("orderNumber"):
            rows = [s for s in rows if _matches_identifier(s, "ORDER", order_num)]
        if pro_num := q.get("proNumber"):
            rows = [s for s in rows if _matches_identifier(s, "PRO", pro_num)]
        if container := q.get("containerId"):
            rows = [s for s in rows if _matches_identifier(s, "CONTAINER_ID", container)]
        if search := (q.get("query") or q.get("q")):
            needle = search.strip().lower()
            rows = [
                s
                for s in rows
                if any(
                    needle in str(i.get("value", "")).lower() for i in (s.get("shipmentIdentifiers") or [])
                )
            ]

        return paginate(request, rows)

    @app.post("/api/v4/shipments", status_code=201)
    async def create_shipment(request: Request, body: Record) -> Record:
        auth = authenticate(request, ctx)
        mode = str(body.get("mode") or "").upper()
        if mode not in VALID_MODES:
            raise fail(400, f"Invalid or missing 'mode'. Allowed: {', '.join(VALID_MODES)}.")

        carrier_id = _validate_carrier_identifier(body.get("carrierIdentifier"))
        identifiers = _validate_shipment_identifiers(body.get("shipmentIdentifiers"))

        now = ctx.clock.now()
        stops = _normalize_stops(body.get("shipmentStops"), now)
        equipment = body.get("equipmentIdentifiers") or []
        if not isinstance(equipment, list):
            raise fail(400, "'equipmentIdentifiers' must be a list.")
        attributes = body.get("attributes") or []
        if not isinstance(attributes, list):
            raise fail(400, "'attributes' must be a list.")

        status = str(body.get("status") or "CREATED").upper()
        if status not in VALID_SHIPMENT_STATUSES:
            raise fail(
                400,
                f"Invalid 'status' '{status}'. Allowed: {', '.join(VALID_SHIPMENT_STATUSES)}.",
            )

        client_id, warehouse_id, office_id = _extract_scope_from_shipment(ctx, stops, attributes)
        if not auth.is_admin:
            if (
                client_id
                and client_id not in auth.allowed_client_ids
                and not (warehouse_id and warehouse_id in auth.allowed_warehouse_ids)
            ):
                raise fail(
                    403,
                    f"User '{auth.actor}' cannot create shipments for client '{client_id}'.",
                    code="FORBIDDEN",
                )
            if (
                warehouse_id
                and warehouse_id not in auth.allowed_warehouse_ids
                and not (client_id and client_id in auth.allowed_client_ids)
            ):
                raise fail(
                    403,
                    f"User '{auth.actor}' cannot create shipments for warehouse '{warehouse_id}'.",
                    code="FORBIDDEN",
                )

        sid = ctx.ids.guid()
        shipment: Record = {
            "id": sid,
            "mode": mode,
            "carrierIdentifier": carrier_id,
            "shipmentIdentifiers": identifiers,
            "shipmentStops": stops,
            "equipmentIdentifiers": equipment,
            "attributes": attributes,
            "status": status,
            "latestStatusUpdate": None,
            "predictedEta": None,
            "createdDateTime": isoformat_z(now),
            "updatedDateTime": isoformat_z(now),
        }

        origin_xy = stop_coords(stops[0]) if stops else None
        shipment["predictedEta"] = compute_predicted_eta(
            shipment,
            now=now,
            current_coords=origin_xy,
        )
        ctx.store.collection("shipments").put(shipment)
        ctx.store.collection("_acl").put(
            {
                "id": sid,
                "kind": "shipment",
                "client_id": client_id,
                "warehouse_id": warehouse_id,
                "office_id": office_id,
                "created_by": auth.user_id,
            }
        )

        await emit_webhook(
            ctx,
            "SHIPMENT_STATUS_UPDATE",
            {
                "shipmentId": sid,
                "previousStatus": None,
                "status": status,
                "predictedEta": shipment["predictedEta"],
            },
            shipment_id=sid,
        )
        return shipment

    def _get_visible_shipment(request: Request, shipment_id: str) -> tuple[Record, Any]:
        auth = authenticate(request, ctx)
        shipment = ctx.store.collection("shipments").get(shipment_id)
        if shipment is None:
            raise fail(404, f"Shipment '{shipment_id}' not found.", code="NOT_FOUND")
        acl = ctx.store.collection("_acl").get(shipment_id)
        auth.require_access(acl, f"shipment '{shipment_id}'")
        return shipment, auth

    @app.get("/api/v4/shipments/{shipment_id}")
    async def get_shipment(request: Request, shipment_id: str) -> Record:
        shipment, _ = _get_visible_shipment(request, shipment_id)
        return shipment

    @app.put("/api/v4/shipments/{shipment_id}")
    async def update_shipment(request: Request, shipment_id: str, body: Record) -> Record:
        shipment, _ = _get_visible_shipment(request, shipment_id)
        now = ctx.clock.now()
        prev_status = shipment.get("status")

        if "mode" in body and body["mode"] is not None:
            mode = str(body["mode"]).upper()
            if mode not in VALID_MODES:
                raise fail(400, f"Invalid 'mode' '{mode}'. Allowed: {', '.join(VALID_MODES)}.")
            shipment["mode"] = mode

        if "carrierIdentifier" in body and body["carrierIdentifier"] is not None:
            shipment["carrierIdentifier"] = _validate_carrier_identifier(body["carrierIdentifier"])

        if "shipmentIdentifiers" in body and body["shipmentIdentifiers"] is not None:
            shipment["shipmentIdentifiers"] = _validate_shipment_identifiers(body["shipmentIdentifiers"])

        if "shipmentStops" in body and body["shipmentStops"] is not None:
            shipment["shipmentStops"] = _normalize_stops(body["shipmentStops"], now)

        if "equipmentIdentifiers" in body and body["equipmentIdentifiers"] is not None:
            if not isinstance(body["equipmentIdentifiers"], list):
                raise fail(400, "'equipmentIdentifiers' must be a list.")
            shipment["equipmentIdentifiers"] = body["equipmentIdentifiers"]

        if "attributes" in body and body["attributes"] is not None:
            if not isinstance(body["attributes"], list):
                raise fail(400, "'attributes' must be a list.")
            shipment["attributes"] = body["attributes"]

        if "status" in body and body["status"] is not None:
            new_status = str(body["status"]).upper()
            if new_status not in VALID_SHIPMENT_STATUSES:
                raise fail(
                    400,
                    f"Invalid 'status' '{new_status}'. Allowed: {', '.join(VALID_SHIPMENT_STATUSES)}.",
                )
            shipment["status"] = new_status

        shipment["predictedEta"] = compute_predicted_eta(shipment, now=now)
        shipment["updatedDateTime"] = isoformat_z(now)
        ctx.store.collection("shipments").put(shipment)

        if shipment["status"] != prev_status:
            await emit_webhook(
                ctx,
                "SHIPMENT_STATUS_UPDATE",
                {
                    "shipmentId": shipment_id,
                    "previousStatus": prev_status,
                    "status": shipment["status"],
                    "predictedEta": shipment["predictedEta"],
                },
                shipment_id=shipment_id,
            )
            if shipment["status"] == "DELIVERED":
                await emit_webhook(
                    ctx,
                    "SHIPMENT_DELIVERED",
                    {
                        "shipmentId": shipment_id,
                        "deliveredDateTime": isoformat_z(now),
                        "predictedEta": shipment["predictedEta"],
                    },
                    shipment_id=shipment_id,
                )
            elif shipment["status"] == "EXCEPTION":
                await emit_webhook(
                    ctx,
                    "SHIPMENT_EXCEPTION",
                    {
                        "shipmentId": shipment_id,
                        "exceptionType": "STATUS_EXCEPTION",
                        "predictedEta": shipment["predictedEta"],
                    },
                    shipment_id=shipment_id,
                )

        return shipment

    @app.delete("/api/v4/shipments/{shipment_id}", status_code=204)
    async def delete_shipment(request: Request, shipment_id: str) -> Response:
        auth = authenticate(request, ctx)
        auth.require_admin("delete shipments")
        shipment = ctx.store.collection("shipments").get(shipment_id)
        if shipment is None:
            raise fail(404, f"Shipment '{shipment_id}' not found.", code="NOT_FOUND")
        ctx.store.collection("shipments").delete(shipment_id)
        ctx.store.collection("_acl").delete(shipment_id)
        events_col = ctx.store.collection("events")
        for ev in list(events_col.where(shipmentId=shipment_id)):
            events_col.delete(ev["id"])
        return Response(status_code=204)

    @app.get("/api/v4/shipments/{shipment_id}/tracking")
    async def get_shipment_tracking(request: Request, shipment_id: str) -> Record:
        shipment, _ = _get_visible_shipment(request, shipment_id)
        events = _shipment_events(ctx, shipment_id)
        return {
            "shipmentId": shipment["id"],
            "mode": shipment["mode"],
            "status": shipment["status"],
            "carrierIdentifier": shipment["carrierIdentifier"],
            "shipmentIdentifiers": shipment["shipmentIdentifiers"],
            "shipmentStops": shipment["shipmentStops"],
            "latestStatusUpdate": shipment["latestStatusUpdate"],
            "predictedEta": shipment["predictedEta"],
            "events": events,
        }

    @app.get("/api/v4/shipments/{shipment_id}/eta")
    async def get_shipment_eta(request: Request, shipment_id: str) -> Record:
        shipment, _ = _get_visible_shipment(request, shipment_id)
        eta = dict(shipment.get("predictedEta") or {})
        latest = shipment.get("latestStatusUpdate") or {}
        dest = destination_stop(shipment)
        return {
            "shipmentId": shipment["id"],
            "mode": shipment["mode"],
            "status": shipment["status"],
            **eta,
            "currentLocation": latest.get("geoCoordinates"),
            "destinationStop": dest,
        }

    @app.get("/api/v4/shipments/{shipment_id}/events")
    async def list_shipment_events(request: Request, shipment_id: str) -> Record:
        _get_visible_shipment(request, shipment_id)
        events = _shipment_events(ctx, shipment_id)
        if ev_type := request.query_params.get("eventType"):
            events = [e for e in events if str(e.get("eventType", "")).upper() == ev_type.upper()]
        return paginate(request, events)

    @app.post("/api/v4/shipments/{shipment_id}/events", status_code=201)
    async def create_shipment_event(request: Request, shipment_id: str, body: Record) -> Record:
        shipment, _ = _get_visible_shipment(request, shipment_id)
        event, new_eta = await record_tracking_event(ctx, shipment, body)
        return {
            **event,
            "shipmentStatus": shipment["status"],
            "predictedEta": new_eta,
        }
