"""Clio's immediate confirmation handshake and signed matter events."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
from fastapi import FastAPI, Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

from . import auth, records
from .http import DEFAULT, body, error, fields, project, single

BASE = "/api/v4/webhooks"
TRANSITIONS = {"Open": "matter_opened", "Pending": "matter_pended", "Closed": "matter_closed"}
KINDS = {"activity": "activities", "matter": "matters"}


async def notify(ctx: ProviderContext, model: str, event: str, row: Record) -> None:
    kind = KINDS[model]
    for hook in ctx.store["webhooks"].where(model=model, status="enabled"):
        if event not in hook["events"] or parse_instant(hook["expires_at"]) <= ctx.clock.now():
            continue
        owner = auth.identity(ctx, str(hook["user"]["id"]))
        if not records.visible(ctx, owner, kind, row):
            continue
        data = project(ctx, kind, row, fields(kind, hook["fields"]))
        message = {"data": data, "meta": {"event": event, "webhook_id": hook["id"]}}
        content = json.dumps(message, separators=(",", ":")).encode()
        signature = hmac_sha256_hex(hook["_secret"], content)
        await ctx.webhooks.deliver(
            hook["url"], content, headers={"X-Hook-Signature": signature}, event_type=event
        )


def install(app: FastAPI, ctx: ProviderContext) -> None:
    @app.post(BASE + ".json", status_code=201)
    @app.post(BASE, status_code=201)
    async def subscribe(request: Request) -> Response:
        actor = auth.current(ctx, request)
        selection = fields("webhooks", request.query_params.get("fields", DEFAULT))
        data = await body(request)
        model = str(data.get("model"))
        model = {"1": "matter", "2": "activity"}.get(model, model)
        if model not in KINDS or not isinstance(data.get("fields"), str):
            raise error(422, "Model and fields are required.")
        fields(KINDS[model], data["fields"])
        available = ["created", "updated", "deleted"]
        if model == "matter":
            available.extend(TRANSITIONS.values())
        events = data.get("events", available)
        if not isinstance(events, list) or not events or any(e not in available for e in events):
            raise error(422, "Invalid events.")
        now = ctx.clock.now()
        try:
            endpoint = httpx.URL(str(data.get("url", "")))
            if endpoint.scheme != "https" or not endpoint.host:
                raise ValueError
            expiry = (
                parse_instant(str(data["expires_at"])) if "expires_at" in data else now + timedelta(days=3)
            )
            if not now < expiry <= now + timedelta(days=31):
                raise ValueError
        except (ValueError, httpx.InvalidURL) as exc:
            raise error(422, "Expected an HTTPS endpoint and expiration within 31 days.") from exc

        secret = ctx.ids.hex(64)
        hook = records.save(
            ctx,
            "webhooks",
            {
                "id": ctx.ids.sequence("hooks"),
                "url": str(endpoint),
                "model": model,
                "status": "pending",
                "_secret": secret,
                "events": events,
                "user": {"id": int(actor.id[1:])},
                "expires_at": isoformat_z(expiry),
                "fields": data["fields"],
            },
            now,
        )
        try:
            reply = await ctx.webhooks.request(
                "POST",
                hook["url"],
                headers={"X-Hook-Secret": secret, "Content-Type": "application/json"},
                content=json.dumps({"data": {"id": hook["id"]}}).encode(),
            )
        except httpx.HTTPError:
            pass
        else:
            if reply.status_code == 200 and reply.headers.get("X-Hook-Secret") == secret:
                hook = records.save(ctx, "webhooks", {**hook, "status": "enabled"}, ctx.clock.now())
        return single(ctx, request, "webhooks", hook, selection)

    @app.delete(BASE + "/{id}.json", status_code=204)
    @app.delete(BASE + "/{id:int}", status_code=204)
    async def unsubscribe(request: Request, id: int) -> Response:
        actor = auth.current(ctx, request)
        records.lookup(ctx, actor, "webhooks", str(id))
        ctx.store["webhooks"].delete(str(id))
        return Response(status_code=204)
