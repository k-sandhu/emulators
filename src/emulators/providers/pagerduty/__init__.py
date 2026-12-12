"""PagerDuty REST API v2 + Events API v2 + Webhooks v3 emulator."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.pagerduty.common import (
    DEFAULT_API_KEY,
    events_error_body,
    pd_error_body,
    raise_pd_error,
    render_wire,
)
from emulators.providers.pagerduty.routes_directory import register_directory_routes
from emulators.providers.pagerduty.routes_incidents import (
    escalate_incident_record,
    process_events_v2,
    register_incident_routes,
)
from emulators.providers.pagerduty.seed import SERVICE_SPECS, seed_pagerduty


class PagerDuty(Provider):
    name = "pagerduty"
    title = "PagerDuty Incident Management"
    default_port = 44161
    hosts = ("api.pagerduty.com", "events.pagerduty.com")
    description = (
        "Incident management, escalation policies, deterministic on-call schedules, services, "
        "Events API v2 trigger/acknowledge/resolve with deduplication, and HMAC-SHA256 signed Webhooks v3."
    )
    credentials = {
        "api_key": DEFAULT_API_KEY,
        "auth": "Authorization: Token token=pd_test_token_local (or Bearer <token> via /_emulator/tokens)",
        "env_override": "EMULATORS_PAGERDUTY_API_KEY",
        "events_routing_keys": {spec["name"]: spec["routing_key"] for spec in SERVICE_SPECS},
    }

    def error_body(self, status: int, code: str, message: str) -> Record:
        return pd_error_body(status, message, errors=[message])

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Record:
        if scope and str(scope.get("path", "")).startswith("/v2/enqueue"):
            return events_error_body(message, status_text=code.lower(), errors=[message])
        return self.error_body(status, code, message)

    def seed(self, ctx: ProviderContext) -> None:
        seed_pagerduty(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_directory_routes(app, ctx)
        register_incident_routes(app, ctx)


PROVIDER = PagerDuty()


# -- Control-plane simulation actions -----------------------------------------


@PROVIDER.action("trigger_event")
async def action_trigger_event(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate an Events API v2 event (trigger, acknowledge, or resolve) on a service."""
    routing_key = payload.get("routing_key")
    if not routing_key and payload.get("service_id"):
        svc = ctx.store["services"].get(str(payload["service_id"]))
        if svc is None:
            raise raise_pd_error(
                404,
                "Service Not Found",
                code=2100,
                errors=[f"Service '{payload['service_id']}' not found."],
            )
        integrations = svc.get("integrations") or []
        if integrations:
            routing_key = integrations[0].get("integration_key")
    if not routing_key:
        routing_key = SERVICE_SPECS[0]["routing_key"]

    event_action = str(payload.get("event_action") or "trigger").lower()
    event_body: Record = {
        "routing_key": str(routing_key),
        "event_action": event_action,
    }
    if payload.get("dedup_key"):
        event_body["dedup_key"] = str(payload["dedup_key"])
    if payload.get("client"):
        event_body["client"] = payload["client"]
    if payload.get("client_url"):
        event_body["client_url"] = payload["client_url"]

    if event_action == "trigger":
        nested = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        event_body["payload"] = {
            "summary": str(nested.get("summary") or payload.get("summary") or "Simulated alert event"),
            "source": str(nested.get("source") or payload.get("source") or "emulator.halcyon.internal"),
            "severity": str(nested.get("severity") or payload.get("severity") or "critical"),
            **{
                k: nested.get(k, payload.get(k))
                for k in ("timestamp", "component", "group", "class", "custom_details")
                if nested.get(k, payload.get(k)) is not None
            },
        }

    resp, incident, alert = await process_events_v2(ctx, event_body)
    return {
        **resp,
        "incident": render_wire(incident, None, ctx) if incident is not None else None,
        "alert": render_wire(alert, None, ctx) if alert is not None else None,
    }


@PROVIDER.action("escalate_incident")
async def action_escalate_incident(ctx: ProviderContext, payload: Record) -> Record:
    """Escalate an open incident to the next escalation policy level and emit ``incident.escalated``."""
    inc_id = payload.get("incident_id") or payload.get("id")
    if not inc_id:
        raise raise_pd_error(400, "Invalid Input Provided", errors=["'incident_id' is required."])
    inc = ctx.store["incidents"].get(str(inc_id))
    if inc is None:
        raise raise_pd_error(404, "Incident Not Found", code=2100, errors=[f"Incident '{inc_id}' not found."])
    target_level = payload.get("escalation_level")
    updated = await escalate_incident_record(
        ctx,
        inc,
        target_level=int(target_level) if target_level is not None else None,
    )
    return {
        "incident": render_wire(updated, None, ctx),
        "escalation_level": updated["_escalation_level"],
        "assignments": render_wire(updated["assignments"], None, ctx),
    }
