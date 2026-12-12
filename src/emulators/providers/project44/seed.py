"""Deterministic seeding of Project44 shipments, telemetry, quotes, and dock appointments."""

from __future__ import annotations

from datetime import timedelta

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    DOCK_DOORS,
    address_to_p44,
    compute_predicted_eta,
    coords_for_address,
    default_client_credentials,
)

CARRIER_SCAC_MAP: dict[str, str] = {
    "UPS": "UPSN",
    "FedEx": "FEDX",
    "DHL": "DHLW",
    "Halcyon Fleet": "HLFG",
}


def _mode_for_order(shipping_method: str, index: int) -> str:
    if shipping_method == "FreightLTL":
        return "LTL"
    if shipping_method == "Overnight":
        return "AIR"
    if shipping_method == "Expedited":
        return "TL"
    if index in (5, 17):
        return "OCEAN"
    return "PARCEL"


def _status_for_order(fo_status: str, shipped_at: object, delivered_at: object, index: int) -> str:
    if fo_status == "Cancelled":
        return "CANCELLED"
    if fo_status == "Exception":
        return "EXCEPTION"
    if delivered_at is not None:
        return "DELIVERED"
    if shipped_at is not None:
        return "IN_TRANSIT"
    if fo_status == "OnHold":
        return "AT_PICKUP"
    return "DISPATCHED" if index % 2 == 1 else "CREATED"


def _midpoint(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    return (round((lat1 + lat2) / 2.0, 6), round((lon1 + lon2) / 2.0, 6))


def seed_project44(ctx: ProviderContext) -> None:
    """Project Halcyon's fulfillment orders, warehouses, stops, and clients into Project44 v4."""
    world = ctx.world
    client_id, client_secret = default_client_credentials(ctx)
    ctx.tokens.register_client(client_id, client_secret, name="Halcyon Project44 Integration")

    warehouses_by_id = {wh.id: wh for wh in world.warehouses}
    clients_by_id = {c.id: c for c in world.clients}
    stops_by_fo = {s.fulfillment_order_id: s for s in world.dispatch_stops if s.fulfillment_order_id}

    shipments_col = ctx.store.collection("shipments")
    events_col = ctx.store.collection("events")
    appointments_col = ctx.store.collection("appointments")
    quotes_col = ctx.store.collection("quotes")
    acl_col = ctx.store.collection("_acl")

    seeded_shipments: list[tuple[Record, str, str]] = []

    for idx, fo in enumerate(world.fulfillment_orders, start=1):
        wh = warehouses_by_id[fo.warehouse_id]
        client = clients_by_id[fo.client_id]
        dstop = stops_by_fo.get(fo.id)

        sid = stable_guid("project44", "shipment", fo.id)
        mode = _mode_for_order(fo.shipping_method, idx)
        scac = "MAEU" if mode == "OCEAN" else CARRIER_SCAC_MAP.get(fo.carrier, "HLFG")
        status = _status_for_order(fo.status, fo.shipped_at, fo.delivered_at, idx)

        dest_lat, dest_lng = (
            (dstop.latitude, dstop.longitude)
            if dstop is not None
            else coords_for_address(address_to_p44(fo.destination))
        )

        pickup_start = fo.created_at + timedelta(hours=2)
        pickup_end = pickup_start + timedelta(hours=2)
        if dstop is not None:
            deliv_start = dstop.window_start
            deliv_end = dstop.window_end
        else:
            deliv_start = fo.created_at + timedelta(days=2)
            deliv_end = deliv_start + timedelta(hours=4)

        identifiers: list[Record] = [
            {"type": "ORDER", "value": fo.order_number},
            {"type": "BILL_OF_LADING", "value": f"BOL-{fo.id.upper()}"},
            {"type": "PRO", "value": fo.tracking_number},
            {"type": "CUSTOMER_REFERENCE", "value": fo.reference_id},
        ]
        if mode == "OCEAN":
            identifiers.append({"type": "CONTAINER_ID", "value": f"HLCU{1000000 + idx}"})

        equipment: list[Record] = []
        if dstop is not None and dstop.vehicle_id:
            equipment.append({"type": "VEHICLE_ID", "value": dstop.vehicle_id})
        if mode in ("TL", "LTL"):
            equipment.append({"type": "TRAILER_ID", "value": f"TRL-{idx:04d}"})
        elif mode == "OCEAN":
            equipment.append({"type": "CONTAINER_ID", "value": f"HLCU{1000000 + idx}"})

        stops: list[Record] = [
            {
                "stopNumber": 1,
                "stopType": "ORIGIN",
                "appointmentWindow": {
                    "startDateTime": isoformat_z(pickup_start),
                    "endDateTime": isoformat_z(pickup_end),
                },
                "location": {
                    "name": wh.name,
                    "warehouseId": wh.id,
                    "officeId": wh.office_id,
                    "address": address_to_p44(wh.address),
                    "geoCoordinates": {"latitude": wh.latitude, "longitude": wh.longitude},
                },
            },
            {
                "stopNumber": 2,
                "stopType": "DESTINATION",
                "appointmentWindow": {
                    "startDateTime": isoformat_z(deliv_start),
                    "endDateTime": isoformat_z(deliv_end),
                },
                "location": {
                    "name": client.name,
                    "clientId": client.id,
                    "address": address_to_p44(fo.destination),
                    "geoCoordinates": {"latitude": dest_lat, "longitude": dest_lng},
                },
            },
        ]

        attributes: list[Record] = [
            {"name": "fulfillmentOrderId", "value": fo.id},
            {"name": "warehouseId", "value": wh.id},
            {"name": "warehouseCode", "value": wh.code},
            {"name": "officeId", "value": wh.office_id},
            {"name": "clientId", "value": client.id},
            {"name": "clientName", "value": client.name},
            {"name": "referenceId", "value": fo.reference_id},
            {"name": "shippingMethod", "value": fo.shipping_method},
        ]

        shipment: Record = {
            "id": sid,
            "mode": mode,
            "carrierIdentifier": {"type": "SCAC", "value": scac},
            "shipmentIdentifiers": identifiers,
            "shipmentStops": stops,
            "equipmentIdentifiers": equipment,
            "attributes": attributes,
            "status": status,
            "latestStatusUpdate": None,
            "predictedEta": None,
            "createdDateTime": isoformat_z(fo.created_at),
            "updatedDateTime": isoformat_z(fo.delivered_at or fo.shipped_at or fo.created_at),
        }

        # Build deterministic milestone history matching the order's lifecycle.
        ev_defs: list[tuple[str, object, tuple[float, float], int | None, str, int]] = []
        mid_lat, mid_lng = _midpoint(wh.latitude, wh.longitude, dest_lat, dest_lng)

        ev_defs.append(
            (
                "DISPATCHED",
                fo.created_at + timedelta(hours=1),
                (wh.latitude, wh.longitude),
                1,
                f"Shipment tendered to {fo.carrier} ({scac}) at {wh.name}.",
                0,
            )
        )
        if status in ("AT_PICKUP", "IN_TRANSIT", "AT_DELIVERY", "DELIVERED", "EXCEPTION"):
            ev_defs.append(
                (
                    "ARRIVED_AT_PICKUP",
                    pickup_start,
                    (wh.latitude, wh.longitude),
                    1,
                    f"Carrier arrived at {wh.name}.",
                    0,
                )
            )
        if status in ("IN_TRANSIT", "AT_DELIVERY", "DELIVERED", "EXCEPTION"):
            dep_ts = fo.shipped_at or (pickup_start + timedelta(hours=1))
            ev_defs.append(
                (
                    "DEPARTED_PICKUP",
                    dep_ts,
                    (wh.latitude, wh.longitude),
                    1,
                    f"Departed {wh.name} en route to {client.name}.",
                    0,
                )
            )
            ev_defs.append(
                (
                    "IN_TRANSIT",
                    dep_ts + timedelta(hours=4),
                    (mid_lat, mid_lng),
                    None,
                    f"In transit toward {fo.destination.city}, {fo.destination.state}.",
                    0,
                )
            )
        if status == "EXCEPTION":
            exc_ts = (fo.shipped_at or fo.created_at) + timedelta(hours=6)
            ev_defs.append(
                (
                    "DELAYED_TRAFFIC",
                    exc_ts,
                    (mid_lat, mid_lng),
                    None,
                    "Severe corridor congestion delaying transit.",
                    180,
                )
            )
        if status == "DELIVERED":
            deliv_ts = fo.delivered_at or deliv_start
            ev_defs.append(
                (
                    "ARRIVED_AT_DELIVERY",
                    deliv_ts - timedelta(minutes=25),
                    (dest_lat, dest_lng),
                    2,
                    f"Arrived at {client.name} receiving dock.",
                    0,
                )
            )
            ev_defs.append(
                (
                    "DELIVERED",
                    deliv_ts,
                    (dest_lat, dest_lng),
                    2,
                    f"Delivered to {client.name} in {fo.destination.city}.",
                    0,
                )
            )

        last_ev: Record | None = None
        last_coords: tuple[float, float] = (wh.latitude, wh.longitude)
        last_delay = 0
        last_ev_type = "DISPATCHED"
        last_ts = fo.created_at

        for ev_idx, (ev_type, ev_ts, ev_xy, stop_num, desc, delay_min) in enumerate(ev_defs, start=1):
            ev_id = stable_guid("project44", "event", fo.id, ev_idx)
            ev_record: Record = {
                "id": ev_id,
                "shipmentId": sid,
                "eventType": ev_type,
                "statusCode": ev_type,
                "timestamp": isoformat_z(ev_ts),
                "description": desc,
                "stopNumber": stop_num,
                "geoCoordinates": {"latitude": ev_xy[0], "longitude": ev_xy[1]},
                "location": {
                    "city": wh.address.city if stop_num == 1 else fo.destination.city,
                    "state": wh.address.state if stop_num == 1 else fo.destination.state,
                    "country": wh.address.country_code if stop_num == 1 else fo.destination.country_code,
                },
            }
            if delay_min:
                ev_record["delayMinutes"] = delay_min
            events_col.put(ev_record)
            last_ev = ev_record
            last_coords = ev_xy
            last_delay = delay_min
            last_ev_type = ev_type
            last_ts = ev_ts  # type: ignore[assignment]

        shipment["latestStatusUpdate"] = last_ev
        shipment["predictedEta"] = compute_predicted_eta(
            shipment,
            now=last_ts,
            current_coords=last_coords,
            extra_delay_minutes=last_delay,
            event_type=last_ev_type,
        )
        shipment["updatedDateTime"] = isoformat_z(last_ts)

        shipments_col.put(shipment)
        acl_col.put(
            {
                "id": sid,
                "kind": "shipment",
                "client_id": client.id,
                "warehouse_id": wh.id,
                "office_id": wh.office_id,
                "created_by": None,
            }
        )
        seeded_shipments.append((shipment, wh.id, wh.office_id))

    # Seed 8 deterministic dock appointments (2 per warehouse) on DOCK-01 and DOCK-02.
    anchor = world.anchor
    for idx, wh in enumerate(world.warehouses):
        wh_shipments = [s for s, wid, _ in seeded_shipments if wid == wh.id]
        for slot_i in range(2):
            appt_id = stable_guid("project44", "appointment", wh.id, slot_i + 1)
            linked = wh_shipments[slot_i] if slot_i < len(wh_shipments) else None
            start_dt = anchor + timedelta(hours=9 + slot_i * 3)
            end_dt = start_dt + timedelta(hours=2)
            appt_status = "CHECKED_IN" if slot_i == 0 and idx % 2 == 0 else "SCHEDULED"
            appt: Record = {
                "id": appt_id,
                "warehouseId": wh.id,
                "warehouseCode": wh.code,
                "dockDoor": DOCK_DOORS[slot_i],
                "appointmentType": "OUTBOUND" if slot_i == 0 else "INBOUND",
                "status": appt_status,
                "startDateTime": isoformat_z(start_dt),
                "endDateTime": isoformat_z(end_dt),
                "shipmentId": linked["id"] if linked else None,
                "carrierIdentifier": linked["carrierIdentifier"]
                if linked
                else {"type": "SCAC", "value": "ODFL"},
                "driverName": f"Driver {wh.code}-{slot_i + 1}",
                "trailerNumber": f"TRL-{idx + 1}{slot_i + 1:03d}",
                "notes": f"Seeded dock slot at {wh.name}.",
                "checkedInDateTime": isoformat_z(start_dt) if appt_status == "CHECKED_IN" else None,
                "checkedOutDateTime": None,
                "createdDateTime": isoformat_z(anchor - timedelta(days=1)),
                "updatedDateTime": isoformat_z(anchor),
            }
            appointments_col.put(appt)
            acl_col.put(
                {
                    "id": appt_id,
                    "kind": "appointment",
                    "client_id": None,
                    "warehouse_id": wh.id,
                    "office_id": wh.office_id,
                    "created_by": None,
                }
            )

    # Seed 4 deterministic LTL rate quotes (one per warehouse -> sample client).
    for idx, wh in enumerate(world.warehouses):
        client = world.clients[idx]
        qid = stable_guid("project44", "quote", wh.id, client.id)
        pickup_date = (anchor + timedelta(days=1)).date()
        quote: Record = {
            "id": qid,
            "quoteId": qid,
            "mode": "LTL",
            "createdDateTime": isoformat_z(anchor - timedelta(hours=2)),
            "expirationDateTime": isoformat_z(anchor + timedelta(days=7)),
            "originAddress": address_to_p44(wh.address),
            "destinationAddress": address_to_p44(client.address),
            "lineItems": [
                {
                    "totalWeight": 1200.0,
                    "weightUnit": "LB",
                    "freightClass": "85",
                    "packagingType": "PALLET",
                    "packageUnits": 2,
                }
            ],
            "accessorialServices": ["LIFTGATE_DELIVERY"],
            "rateQuotes": [
                {
                    "rateQuoteId": stable_guid("project44", "rate", qid, "ODFL"),
                    "carrierIdentifier": {"type": "SCAC", "value": "ODFL"},
                    "carrierName": "Old Dominion Freight Line",
                    "serviceLevel": "STANDARD_LTL",
                    "transitDays": 3,
                    "guaranteedDeliveryDate": (pickup_date + timedelta(days=3)).isoformat(),
                    "guaranteedDeliveryDateTime": f"{(pickup_date + timedelta(days=3)).isoformat()}T17:00:00Z",
                    "rateQuoteDetail": {
                        "baseRate": 420.0,
                        "fuelSurcharge": 96.6,
                        "accessorialCharges": [
                            {"code": "LIFTGATE_DELIVERY", "description": "Liftgate Delivery", "amount": 85.0}
                        ],
                        "accessorialTotal": 85.0,
                        "total": 601.6,
                        "currency": "USD",
                    },
                    "baseRate": 420.0,
                    "fuelSurcharge": 96.6,
                    "accessorialCharges": 85.0,
                    "totalCharge": 601.6,
                    "currency": "USD",
                    "expirationDateTime": isoformat_z(anchor + timedelta(days=7)),
                }
            ],
        }
        quotes_col.put(quote)
        acl_col.put(
            {
                "id": qid,
                "kind": "quote",
                "client_id": client.id,
                "warehouse_id": wh.id,
                "office_id": wh.office_id,
                "created_by": None,
            }
        )
