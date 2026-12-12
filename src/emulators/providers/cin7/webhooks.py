"""Webhook subscription CRUD endpoints for Cin7 Core / DEAR v2."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import FastAPI, Request

from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    WEBHOOK_TOPICS,
    authenticate,
    fail,
    paginate,
    parse_pagination,
    public_webhook,
    qparam,
    read_json_object,
    require_admin,
)


def _validate_url(url: object) -> str:
    if not isinstance(url, str) or not url.strip():
        raise fail(400, "ExternalURL is required.")
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise fail(400, "ExternalURL must be a valid http or https URL.")
    return url.strip()


def _validate_topic(topic: object) -> str:
    if not isinstance(topic, str) or topic.strip() not in WEBHOOK_TOPICS:
        allowed = ", ".join(sorted(WEBHOOK_TOPICS))
        raise fail(400, f"Invalid webhook Type '{topic}'. Supported topics: {allowed}.")
    return topic.strip()


def _extract_secret(body: Record) -> str | None:
    for key in ("Secret", "SigningSecret", "ExternalBearerToken"):
        val = body.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def build_webhook_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ``/ExternalApi/v2/webhooks`` endpoints."""

    @app.get("/ExternalApi/v2/webhooks")
    async def list_webhooks(request: Request) -> Record:
        authenticate(request, ctx)
        page, limit = parse_pagination(request)
        wid = qparam(request, "ID")
        topic = qparam(request, "Type")
        rows = [public_webhook(r) for r in ctx.store["webhooks"].values()]
        if wid:
            rows = [r for r in rows if r["ID"].lower() == wid.lower()]
        if topic:
            rows = [r for r in rows if r["Type"].lower() == topic.lower()]
        return paginate(rows, page, limit, "Webhooks")

    @app.post("/ExternalApi/v2/webhooks")
    async def create_webhook(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "creating a webhook")
        body = await read_json_object(request)

        topic = _validate_topic(body.get("Type"))
        url = _validate_url(body.get("ExternalURL") or body.get("URL"))
        ext_headers = body.get("ExternalHeaders") or []
        if not isinstance(ext_headers, list):
            raise fail(400, "ExternalHeaders must be a list of {Key, Value} objects.")

        wid = str(body.get("ID") or ctx.ids.guid())
        record: Record = {
            "ID": wid,
            "Type": topic,
            "IsActive": bool(body.get("IsActive", True)),
            "ExternalURL": url,
            "ExternalAuthorizationType": str(body.get("ExternalAuthorizationType") or "noauth"),
            "ExternalHeaders": ext_headers,
        }
        ctx.store["webhooks"].put_as(wid, record)
        secret = _extract_secret(body)
        if secret is not None:
            ctx.store["_webhook_secrets"].put_as(wid, {"id": wid, "secret": secret})
        return public_webhook(record)

    @app.put("/ExternalApi/v2/webhooks")
    async def update_webhook(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "updating a webhook")
        body = await read_json_object(request)

        wid = str(body.get("ID") or "").strip()
        if not wid:
            raise fail(400, "Webhook ID is required.")
        record = ctx.store["webhooks"].get(wid)
        if record is None:
            raise fail(404, f"Webhook '{wid}' not found.")

        if "Type" in body and body["Type"] is not None:
            record["Type"] = _validate_topic(body["Type"])
        if "ExternalURL" in body or "URL" in body:
            record["ExternalURL"] = _validate_url(body.get("ExternalURL") or body.get("URL"))
        if "IsActive" in body and body["IsActive"] is not None:
            record["IsActive"] = bool(body["IsActive"])
        if "ExternalAuthorizationType" in body and body["ExternalAuthorizationType"] is not None:
            record["ExternalAuthorizationType"] = str(body["ExternalAuthorizationType"])
        if "ExternalHeaders" in body and body["ExternalHeaders"] is not None:
            if not isinstance(body["ExternalHeaders"], list):
                raise fail(400, "ExternalHeaders must be a list.")
            record["ExternalHeaders"] = body["ExternalHeaders"]

        secret = _extract_secret(body)
        if secret is not None:
            ctx.store["_webhook_secrets"].put_as(wid, {"id": wid, "secret": secret})
        return public_webhook(record)

    @app.delete("/ExternalApi/v2/webhooks")
    async def delete_webhook_query(request: Request) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "deleting a webhook")
        wid = qparam(request, "ID")
        if not wid:
            raise fail(400, "Query parameter ID is required to delete a webhook.")
        if ctx.store["webhooks"].delete(wid) is None:
            raise fail(404, f"Webhook '{wid}' not found.")
        ctx.store["_webhook_secrets"].delete(wid)
        return {"Status": "Deleted", "ID": wid}

    @app.delete("/ExternalApi/v2/webhooks/{webhook_id}")
    async def delete_webhook_path(request: Request, webhook_id: str) -> Record:
        auth = authenticate(request, ctx)
        require_admin(auth, "deleting a webhook")
        if ctx.store["webhooks"].delete(webhook_id) is None:
            raise fail(404, f"Webhook '{webhook_id}' not found.")
        ctx.store["_webhook_secrets"].delete(webhook_id)
        return {"Status": "Deleted", "ID": webhook_id}
