"""Shopify Admin REST webhook subscription management and HMAC-SHA256 signed event delivery."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_b64

from .auth import authenticate
from .common import (
    API_PREFIX,
    API_VERSION,
    DEFAULT_WEBHOOK_SECRET,
    SHOP_DOMAIN,
    WEBHOOK_TOPICS,
    fail,
    filter_by_time,
    next_int_id,
    paginate_cursor,
    project_fields,
    public,
    unwrap_resource,
)


def _validate_address(address: Any) -> str:
    if not isinstance(address, str) or not address.strip():
        raise fail(422, errors={"address": ["can't be blank"]})
    parsed = urlsplit(address.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise fail(422, errors={"address": ["is not a valid URL"]})
    return address.strip()


def _validate_topic(topic: Any) -> str:
    if not isinstance(topic, str) or not topic.strip():
        raise fail(422, errors={"topic": ["can't be blank"]})
    val = topic.strip()
    if val not in WEBHOOK_TOPICS:
        raise fail(
            422,
            errors={"topic": [f"Invalid topic specified: {val}. Supported: {', '.join(WEBHOOK_TOPICS)}"]},
        )
    return val


async def emit_event(ctx: ProviderContext, topic: str, payload: Record) -> None:
    """Deliver a Shopify-signed webhook event to all matching subscriptions."""
    subs = [s for s in ctx.store.collection("webhooks").values() if s.get("topic") == topic]
    if not subs:
        return

    shop_rec = ctx.store.collection("shop").get("shop")
    shop_domain = str(shop_rec["myshopify_domain"]) if shop_rec else SHOP_DOMAIN
    default_secret = ctx.setting("WEBHOOK_SECRET", DEFAULT_WEBHOOK_SECRET) or DEFAULT_WEBHOOK_SECRET
    triggered_at = isoformat_z(ctx.clock.now())

    for sub in subs:
        clean_payload = public(payload)
        fields = sub.get("fields")
        if isinstance(fields, list) and fields:
            wanted = {str(f) for f in fields}
            clean_payload = {k: v for k, v in clean_payload.items() if k in wanted}
        body_bytes = json.dumps(clean_payload, separators=(",", ":")).encode("utf-8")
        secret = str(sub.get("_secret") or default_secret)
        signature = hmac_sha256_b64(secret, body_bytes)
        headers = {
            "X-Shopify-Topic": topic,
            "X-Shopify-Hmac-Sha256": signature,
            "X-Shopify-Shop-Domain": shop_domain,
            "X-Shopify-API-Version": API_VERSION,
            "X-Shopify-Webhook-Id": ctx.ids.guid(),
            "X-Shopify-Triggered-At": triggered_at,
        }
        await ctx.webhooks.deliver(
            sub["address"],
            body_bytes,
            headers=headers,
            event_type=topic,
            metadata={"webhook_id": sub["id"], "topic": topic},
        )


def _filter_webhooks(request: Request, ctx: ProviderContext) -> list[Record]:
    qp = request.query_params
    rows = ctx.store.collection("webhooks").values()
    topic = qp.get("topic")
    if topic:
        rows = [r for r in rows if r.get("topic") == topic]
    address = qp.get("address")
    if address:
        rows = [r for r in rows if r.get("address") == address]
    since_id = qp.get("since_id")
    if since_id is not None:
        try:
            sid = int(since_id)
        except ValueError as exc:
            raise fail(400, "since_id must be an integer.") from exc
        rows = [r for r in rows if int(r["id"]) > sid]
    rows = filter_by_time(rows, "created_at", qp.get("created_at_min"), qp.get("created_at_max"))
    rows = filter_by_time(rows, "updated_at", qp.get("updated_at_min"), qp.get("updated_at_max"))
    rows.sort(key=lambda r: int(r["id"]))
    return rows


def build_webhook_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Shopify Admin REST webhook endpoints."""

    @app.get(f"{API_PREFIX}/webhooks.json")
    async def list_webhooks(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_webhooks")
        rows = _filter_webhooks(request, ctx)
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"webhooks": [project_fields(r, fields) for r in page]}

    @app.get(f"{API_PREFIX}/webhooks/count.json")
    async def count_webhooks(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_webhooks")
        return {"count": len(_filter_webhooks(request, ctx))}

    @app.get(f"{API_PREFIX}/webhooks/{{webhook_id}}.json")
    async def get_webhook(request: Request, webhook_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_webhooks")
        record = ctx.store.collection("webhooks").get(str(webhook_id))
        if record is None:
            raise fail(404)
        return {"webhook": project_fields(record, request.query_params.get("fields"))}

    @app.post(f"{API_PREFIX}/webhooks.json", status_code=201)
    async def create_webhook(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_webhooks")
        data = unwrap_resource(body, "webhook")
        topic = _validate_topic(data.get("topic"))
        address = _validate_address(data.get("address"))
        fmt = str(data.get("format") or "json").lower()
        if fmt not in ("json", "xml"):
            raise fail(422, errors={"format": ["is not included in the list"]})

        coll = ctx.store.collection("webhooks")
        for existing in coll.values():
            if existing.get("topic") == topic and existing.get("address") == address:
                raise fail(422, errors={"address": ["for this topic has already been taken"]})

        fields = data.get("fields") or []
        if not isinstance(fields, list):
            raise fail(422, errors={"fields": ["must be an array"]})
        namespaces = data.get("metafield_namespaces") or []
        private_ns = data.get("private_metafield_namespaces") or []
        secret_override = data.get("secret")
        if secret_override is not None and (not isinstance(secret_override, str) or not secret_override):
            raise fail(422, errors={"secret": ["must be a non-empty string"]})

        now = isoformat_z(ctx.clock.now())
        wid = next_int_id(ctx, "webhook", start=91000001)
        record: Record = {
            "id": wid,
            "address": address,
            "topic": topic,
            "created_at": now,
            "updated_at": now,
            "format": fmt,
            "fields": [str(f) for f in fields],
            "metafield_namespaces": [str(n) for n in namespaces],
            "api_version": API_VERSION,
            "private_metafield_namespaces": [str(n) for n in private_ns],
            "_secret": secret_override,
        }
        coll.put(record)
        return {"webhook": public(record)}

    @app.put(f"{API_PREFIX}/webhooks/{{webhook_id}}.json")
    async def update_webhook(request: Request, webhook_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_webhooks")
        coll = ctx.store.collection("webhooks")
        record = coll.get(str(webhook_id))
        if record is None:
            raise fail(404)
        data = unwrap_resource(body, "webhook")
        if "address" in data:
            new_addr = _validate_address(data["address"])
            for other in coll.values():
                if (
                    int(other["id"]) != webhook_id
                    and other.get("topic") == record["topic"]
                    and other.get("address") == new_addr
                ):
                    raise fail(422, errors={"address": ["for this topic has already been taken"]})
            record["address"] = new_addr
        if "fields" in data:
            if not isinstance(data["fields"], list):
                raise fail(422, errors={"fields": ["must be an array"]})
            record["fields"] = [str(f) for f in data["fields"]]
        if "metafield_namespaces" in data and isinstance(data["metafield_namespaces"], list):
            record["metafield_namespaces"] = [str(n) for n in data["metafield_namespaces"]]
        record["updated_at"] = isoformat_z(ctx.clock.now())
        coll.put(record)
        return {"webhook": public(record)}

    @app.delete(f"{API_PREFIX}/webhooks/{{webhook_id}}.json")
    async def delete_webhook(request: Request, webhook_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_webhooks")
        coll = ctx.store.collection("webhooks")
        if coll.delete(str(webhook_id)) is None:
            raise fail(404)
        return {}
