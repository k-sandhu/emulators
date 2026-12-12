"""Webhook subscription administration routes for Project44 API v4."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import VALID_WEBHOOK_EVENTS, authenticate, fail, paginate


def register_webhook_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount admin-only Project44 webhook subscription endpoints."""

    @app.get("/api/v4/webhooks")
    async def list_webhooks(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_admin("administer webhooks")
        hooks = ctx.store.collection("webhooks").values()
        return paginate(request, hooks)

    @app.post("/api/v4/webhooks", status_code=201)
    async def create_webhook(request: Request, body: Record) -> Record:
        auth = authenticate(request, ctx)
        auth.require_admin("administer webhooks")

        raw_url = body.get("url") or body.get("callbackUrl")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise fail(400, "'url' is required.")
        parsed = urlsplit(raw_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise fail(400, "'url' must be a valid http(s) URL.")

        raw_events = body.get("eventTypes")
        if raw_events is None:
            raw_events = body.get("events")
        if raw_events is None:
            event_types = list(VALID_WEBHOOK_EVENTS)
        else:
            if not isinstance(raw_events, list) or not raw_events:
                raise fail(400, "'eventTypes' must be a non-empty list of supported event types.")
            event_types = []
            for ev in raw_events:
                name = str(ev).strip().upper()
                if name not in VALID_WEBHOOK_EVENTS:
                    raise fail(
                        400,
                        f"Unsupported webhook eventType '{name}'. Allowed: {', '.join(VALID_WEBHOOK_EVENTS)}.",
                    )
                if name not in event_types:
                    event_types.append(name)

        secret = body.get("secret")
        if secret is not None and not isinstance(secret, str):
            raise fail(400, "'secret' must be a string.")
        signing_secret = secret if secret else f"whsec_p44_{ctx.ids.hex(24)}"

        active = body.get("active", True)
        if not isinstance(active, bool):
            raise fail(400, "'active' must be a boolean.")

        now = ctx.clock.now()
        wid = ctx.ids.guid()
        record: Record = {
            "id": wid,
            "url": raw_url.strip(),
            "eventTypes": event_types,
            "secret": signing_secret,
            "active": active,
            "description": str(body.get("description") or ""),
            "createdDateTime": isoformat_z(now),
        }
        return ctx.store.collection("webhooks").put(record)

    @app.get("/api/v4/webhooks/{webhook_id}")
    async def get_webhook(request: Request, webhook_id: str) -> Record:
        auth = authenticate(request, ctx)
        auth.require_admin("administer webhooks")
        hook = ctx.store.collection("webhooks").get(webhook_id)
        if hook is None:
            raise fail(404, f"Webhook '{webhook_id}' not found.", code="NOT_FOUND")
        return hook

    @app.delete("/api/v4/webhooks/{webhook_id}", status_code=204)
    async def delete_webhook(request: Request, webhook_id: str) -> Response:
        auth = authenticate(request, ctx)
        auth.require_admin("administer webhooks")
        hook = ctx.store.collection("webhooks").get(webhook_id)
        if hook is None:
            raise fail(404, f"Webhook '{webhook_id}' not found.", code="NOT_FOUND")
        ctx.store.collection("webhooks").delete(webhook_id)
        return Response(status_code=204)
