"""Project44 Multimodal Freight Visibility & TMS API v4 emulator provider."""

from __future__ import annotations

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from .auth import register_auth_routes
from .common import DEFAULT_CLIENT_ID, DEFAULT_CLIENT_SECRET, fail, p44_error_body
from .routes_appointments import register_appointment_routes
from .routes_rates import register_rate_routes
from .routes_shipments import record_tracking_event, register_shipment_routes
from .routes_webhooks import register_webhook_routes
from .seed import seed_project44


class Project44(Provider):
    name = "project44"
    title = "Project44 Multimodal TMS & Visibility"
    default_port = 44155
    hosts = ("na12.api.project44.com", "eu12.api.project44.com", "api.project44.com")
    description = (
        "Multimodal freight visibility & TMS API v4 (shipments, GPS telemetry, ETA & delay risk, "
        "LTL/TL rate quoting, warehouse dock appointments, OAuth 2.0, and HMAC-SHA256 webhooks)."
    )
    credentials = {
        "client_id": DEFAULT_CLIENT_ID,
        "client_secret": DEFAULT_CLIENT_SECRET,
        "auth": (
            "OAuth 2.0 POST /api/v4/oauth2/token (client_credentials), HTTP Basic, "
            "or Bearer tokens from /_emulator/tokens"
        ),
        "env_override": "EMULATORS_PROJECT44_CLIENT_ID / EMULATORS_PROJECT44_CLIENT_SECRET",
    }

    def error_body(self, status: int, code: str, message: str) -> Record:
        return p44_error_body(status, code, message)

    def seed(self, ctx: ProviderContext) -> None:
        seed_project44(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_auth_routes(app, ctx)
        register_shipment_routes(app, ctx)
        register_rate_routes(app, ctx)
        register_appointment_routes(app, ctx)
        register_webhook_routes(app, ctx)


PROVIDER = Project44()


def _resolve_shipment(ctx: ProviderContext, payload: Record) -> Record:
    sid = payload.get("shipmentId") or payload.get("id")
    if not sid:
        raise fail(400, "'shipmentId' is required.")
    shipment = ctx.store.collection("shipments").get(str(sid))
    if shipment is None:
        raise fail(404, f"Shipment '{sid}' not found.", code="NOT_FOUND")
    return shipment


@PROVIDER.action("post_milestone")
async def action_post_milestone(ctx: ProviderContext, payload: Record) -> Record:
    """Record a carrier milestone/telemetry event on a shipment, recalculate ETA, and emit webhooks."""
    shipment = _resolve_shipment(ctx, payload)
    event, eta = await record_tracking_event(ctx, shipment, payload)
    return {"shipment": shipment, "event": event, "predictedEta": eta}


@PROVIDER.action("trigger_delay")
async def action_trigger_delay(ctx: ProviderContext, payload: Record) -> Record:
    """Inject a traffic or customs delay exception, push predicted ETA, and fire exception webhooks."""
    shipment = _resolve_shipment(ctx, payload)
    ev_type = str(payload.get("eventType") or "DELAYED_TRAFFIC").upper()
    if ev_type not in ("DELAYED_TRAFFIC", "CUSTOMS_HOLD"):
        raise fail(400, "'eventType' for trigger_delay must be 'DELAYED_TRAFFIC' or 'CUSTOMS_HOLD'.")
    delay_minutes = payload.get("delayMinutes", 180 if ev_type == "DELAYED_TRAFFIC" else 720)
    ev_payload: Record = {
        **payload,
        "eventType": ev_type,
        "delayMinutes": delay_minutes,
        "description": payload.get("description")
        or (
            "Carrier delayed due to highway congestion."
            if ev_type == "DELAYED_TRAFFIC"
            else "Shipment held at customs inspection."
        ),
    }
    event, eta = await record_tracking_event(ctx, shipment, ev_payload)
    return {"shipment": shipment, "event": event, "predictedEta": eta}


@PROVIDER.action("deliver_shipment")
async def action_deliver_shipment(ctx: ProviderContext, payload: Record) -> Record:
    """Mark a shipment delivered at its destination stop and emit SHIPMENT_DELIVERED webhooks."""
    shipment = _resolve_shipment(ctx, payload)
    ev_payload: Record = {
        **payload,
        "eventType": "DELIVERED",
        "description": payload.get("description") or "Shipment delivered and signed at destination.",
    }
    event, eta = await record_tracking_event(ctx, shipment, ev_payload)
    return {"shipment": shipment, "event": event, "predictedEta": eta}
