"""ShipBob webhook subscription CRUD (v1.0 & v2.0) and HMAC-SHA256 signed event delivery."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

from .auth import authenticate, filter_channel_id, resolve_channel
from .common import (
    DEFAULT_CHANNEL_ID,
    MERCHANT_CHANNEL_IDS,
    WEBHOOK_TOPICS,
    fail,
    next_int_id,
    paginate,
    public,
    public_list,
    require_body_dict,
)


def _validate_url(url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        raise fail(422, "A valid subscription_url is required.", errors={"subscription_url": ["Required"]})
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise fail(
            422,
            "subscription_url must be an absolute http(s) URL.",
            errors={"subscription_url": ["Invalid URL"]},
        )
    return url.strip()


def _validate_topics(body: Record) -> list[str]:
    raw_topics = body.get("topics")
    raw_topic = body.get("topic")
    topics: list[str] = []
    if raw_topics is not None:
        if not isinstance(raw_topics, list) or not raw_topics:
            raise fail(422, "topics must be a non-empty list of valid ShipBob webhook topics.")
        topics = [str(t).strip() for t in raw_topics]
    elif raw_topic is not None:
        topics = [str(raw_topic).strip()]
    else:
        raise fail(422, "topic (or topics) is required.", errors={"topic": ["Required"]})

    invalid = [t for t in topics if t not in WEBHOOK_TOPICS]
    if invalid:
        raise fail(
            422,
            f"Unsupported webhook topic(s): {', '.join(invalid)}.",
            errors={"topic": [f"Supported topics: {', '.join(WEBHOOK_TOPICS)}"]},
        )
    # Deduplicate preserving order
    return list(dict.fromkeys(topics))


async def emit_event(
    ctx: ProviderContext,
    topic: str,
    data: Record,
    *,
    channel_id: int | None = None,
) -> None:
    """Deliver a signed ShipBob webhook event to all matching subscriptions."""
    if topic not in WEBHOOK_TOPICS:
        return
    subs = ctx.store.collection("webhooks").values()
    if not subs:
        return

    payload_obj: Record = {
        "topic": topic,
        "timestamp": isoformat_z(ctx.clock.now()),
        "data": data,
    }
    if channel_id is not None:
        payload_obj["channel_id"] = channel_id
    body_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")

    for sub in subs:
        if topic not in sub.get("topics", [sub.get("topic")]):
            continue
        sub_scope_channel = sub.get("_scope_channel_id")
        if sub_scope_channel is not None:
            # Scoped subscription (e.g., non-admin user or explicit channel header):
            # deliver matching channel events or warehouse-wide inventory events.
            if channel_id is not None and channel_id != sub_scope_channel:
                continue
        else:
            # Merchant-wide subscription: ignore non-merchant delegated user channels
            if channel_id is not None and channel_id not in MERCHANT_CHANNEL_IDS:
                continue

        secret = str(sub.get("_secret") or "shipbob_webhook_secret")
        signature = hmac_sha256_hex(secret, body_bytes)
        headers = {
            "shipbob-signature-sha256": signature,
            "shipbob-topic": topic,
            "shipbob-subscription-id": str(sub["id"]),
        }
        await ctx.webhooks.deliver(
            sub["subscription_url"],
            body_bytes,
            headers=headers,
            event_type=topic,
            metadata={"subscription_id": sub["id"], "channel_id": channel_id},
        )


def build_webhook_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register v1.0 and v2.0 webhook management routes."""

    def _list_webhooks(request: Request, response: Response) -> list[Record]:
        auth = authenticate(request, ctx)
        auth.require_scope("webhooks_read")
        cid = filter_channel_id(ctx, auth)
        rows = ctx.store.collection("webhooks").values()
        if cid is not None:
            rows = [r for r in rows if r.get("channel_id") == cid]
        elif auth.is_admin:
            rows = [r for r in rows if r.get("channel_id") in MERCHANT_CHANNEL_IDS]
        page = paginate(request, response, rows)
        return public_list(page)

    def _create_webhook(request: Request, body: Any) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("webhooks_write")
        data = require_body_dict(body)
        channel = resolve_channel(ctx, auth, write=True)
        topics = _validate_topics(data)
        url = _validate_url(data.get("subscription_url") or data.get("url"))
        secret = data.get("secret")
        if secret is not None and (not isinstance(secret, str) or not secret):
            raise fail(422, "secret must be a non-empty string if provided.")
        signing_secret = secret or f"whsec_{ctx.ids.hex(24)}"

        wid = next_int_id(ctx, "webhook", start=1)
        # If PAT/admin did not explicitly specify a channel header, subscribe merchant-wide.
        scope_channel = (
            int(channel["id"]) if (not auth.is_admin or auth.header_channel_id is not None) else None
        )
        record: Record = {
            "id": wid,
            "topic": topics[0],
            "topics": topics,
            "subscription_url": url,
            "url": url,
            "channel_id": int(channel["id"]) if channel else DEFAULT_CHANNEL_ID,
            "description": str(data.get("description") or ""),
            "created_date": isoformat_z(ctx.clock.now()),
            "secret": signing_secret,
            "_secret": signing_secret,
            "_scope_channel_id": scope_channel,
        }
        ctx.store.collection("webhooks").put(record)
        return public(record)

    def _delete_webhook(request: Request, webhook_id: int) -> Response:
        auth = authenticate(request, ctx)
        auth.require_scope("webhooks_write")
        record = ctx.store.collection("webhooks").get(str(webhook_id))
        if record is None:
            raise fail(404, f"Webhook subscription {webhook_id} not found.")
        auth.check_channel_access(record.get("channel_id"))
        ctx.store.collection("webhooks").delete(str(webhook_id))
        return Response(status_code=204)

    @app.get("/1.0/webhook")
    @app.get("/2.0/webhook")
    async def list_webhooks(request: Request, response: Response) -> list[Record]:
        return _list_webhooks(request, response)

    @app.post("/1.0/webhook", status_code=201)
    @app.post("/2.0/webhook", status_code=201)
    async def create_webhook(request: Request, body: Any = Body(...)) -> Record:
        return _create_webhook(request, body)

    @app.delete("/1.0/webhook/{webhook_id}", status_code=204)
    @app.delete("/2.0/webhook/{webhook_id}", status_code=204)
    async def delete_webhook(request: Request, webhook_id: int) -> Response:
        return _delete_webhook(request, webhook_id)
