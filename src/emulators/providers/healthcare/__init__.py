"""Cloud Healthcare API v1 for storing, acknowledging and retrieving HL7v2 messages."""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timedelta

from fastapi import FastAPI, Request

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import b64url, stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from .hl7 import acknowledge, parse

DEFAULT_STORE = "projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main"
SCOPES = (
    "https://www.googleapis.com/auth/cloud-healthcare",
    "https://www.googleapis.com/auth/cloud-platform",
)
STATUS = {
    400: "INVALID_ARGUMENT",
    401: "UNAUTHENTICATED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "ALREADY_EXISTS",
    429: "RESOURCE_EXHAUSTED",
    503: "UNAVAILABLE",
}


def _error(status: int, message: str) -> EmulatorError:
    return EmulatorError(status, PROVIDER.error_body(status, "", message))


def _authorize(ctx: ProviderContext, req: Request, *, write: bool = False) -> str | None:
    """An unscoped local app grant models store admin. External OAuth grants require an explicit scope."""
    token = bearer_token(req)
    grant = ctx.tokens.resolve(token)
    if not grant and (google := ctx.hub.contexts.get("google")):
        grant = google.tokens.resolve(token)
        if grant and not grant.has_scope(*SCOPES):
            raise _error(403, "Request had insufficient authentication scopes.")
    if not grant:
        raise _error(401, "Request had invalid authentication credentials.")
    if grant.scopes and not grant.has_scope(*SCOPES):
        raise _error(403, "Request had insufficient authentication scopes.")
    if grant.app_only:
        return None
    person = next((p for p in ctx.world.active_employees if grant.user_id in (p.email, p.id)), None)
    if not person or (write and not person.is_admin):
        raise _error(403, "Permission denied on HL7v2 store.")
    return None if person.is_admin else person.id


def _visible(record: Record, user: str | None) -> bool:
    ids = record.get("patientIds", [])
    return user is None or (bool(ids) and all(i["value"] == user and i.get("type") == "MRN" for i in ids))


def _save(ctx: ProviderContext, parent: str, raw: bytes, labels: Record, now: datetime) -> Record:
    name = f"{parent}/messages/{b64url(hashlib.sha256(raw).digest())}"
    record = {**parse(raw), "name": name, "createTime": isoformat_z(now, timespec="milliseconds")}
    if labels:
        record["labels"] = labels
    with ctx.store.lock:
        if previous := ctx.store["messages"].get(name):
            return previous
        record["_blob"] = ctx.store.blobs.put(raw)
        return ctx.store["messages"].put(record, key="name")


def _view(ctx: ProviderContext, record: Record, view: str) -> Record:
    if view == "BASIC":
        return {"name": record["name"]}
    result = {k: v for k, v in record.items() if k not in {"_blob", "parsedData"}}
    if view in ("FULL", "RAW_ONLY"):
        result["data"] = base64.b64encode(ctx.store.blobs.get(record["_blob"])).decode()
    if view in ("FULL", "PARSED_ONLY"):
        result["parsedData"] = record["parsedData"]
    return result


def _filter(records: list[Record], expression: str) -> list[Record]:
    if not expression:
        return records
    for part in re.split(r"\s+AND\s+", expression):
        if match := re.fullmatch(r'PatientId\("([^"]+)",\s*"([^"]+)"\)', part):
            patient = dict(zip(("value", "type"), match.groups(), strict=True))
            records = [r for r in records if patient in r.get("patientIds", [])]
        elif match := re.fullmatch(r'(message_type|send_facility|labels\."?[\w-]+"?)\s*=\s*"([^"]+)"', part):
            field, value = match.groups()
            if field.startswith("labels."):
                key = field[7:].strip('"')
                records = [r for r in records if value in r.get("labels", {}).get(key, "")]
            else:
                key = "messageType" if field == "message_type" else "sendFacility"
                records = [r for r in records if value in r.get(key, "")]
        else:
            raise _error(400, "Invalid filter expression.")
    return records


def _requested_view(req: Request, default: str) -> str:
    view = req.query_params.get("view", default)
    if view == "MESSAGE_VIEW_UNSPECIFIED":
        return default
    if view not in ("BASIC", "FULL", "RAW_ONLY", "PARSED_ONLY", "SCHEMATIZED_ONLY"):
        raise _error(400, "Invalid message view.")
    return view


class Healthcare(Provider):
    name = "healthcare"
    title = "Google Cloud Healthcare API"
    hosts = ("healthcare.googleapis.com",)
    default_port = 44137
    description = "HL7v2 message ingestion, acknowledgements and retrieval."
    credentials = {
        "store": DEFAULT_STORE,
        "auth": "POST /_emulator/tokens or Google OAuth cloud-healthcare scope",
    }

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": {"code": status, "message": message, "status": STATUS.get(status, "INTERNAL")}}

    def seed(self, ctx: ProviderContext) -> None:
        for n, p in enumerate(ctx.world.active_employees):
            when = ctx.world.anchor - timedelta(minutes=n + 1)
            stamp = when.strftime("%Y%m%d%H%M%S")
            raw = (
                f"MSH|^~\\&|EMR|{p.office_id}|EXCHANGE|{ctx.world.org.slug}|{stamp}||ADT^A01|{p.id}-{stamp}|T|2.5\r"
                f"EVN|A01|{stamp}\rPID|1||{p.id}^^^EMR^MRN||{p.last_name}^{p.first_name}\rPV1|1|I\r"
            )
            _save(ctx, ctx.setting("STORE") or DEFAULT_STORE, raw.encode(), {}, when)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        parent = ctx.setting("STORE") or DEFAULT_STORE
        path = f"/v1/{parent}/messages"

        @app.post(path)
        @app.post(path + ":ingest")
        async def receive(req: Request, body: Record) -> Record:
            _authorize(ctx, req, write=True)
            ingest = req.url.path.endswith(":ingest")
            item = body.get("message")
            if not isinstance(item, dict) or not isinstance(item.get("data"), str):
                raise _error(400, "Missing message.data.")
            labels = item.get("labels", {})
            if (
                not isinstance(labels, dict)
                or len(labels) > 64
                or any(
                    not re.fullmatch("[a-z][a-z0-9_-]{0,62}", k)
                    or not isinstance(v, str)
                    or not re.fullmatch("[a-z0-9_-]{0,63}", v)
                    for k, v in labels.items()
                )
            ):
                raise _error(400, "Invalid labels.")
            try:
                raw = base64.b64decode(item["data"], validate=True)
            except ValueError as exc:
                raise _error(400, "Invalid base64 data.") from exc
            try:
                record = _save(ctx, parent, raw, labels, ctx.clock.now())
            except (ValueError, OverflowError) as exc:
                if ingest:
                    return {"hl7Ack": acknowledge(ctx, raw, "AR")}
                raise _error(400, "Invalid HL7v2 message.") from exc
            result = _view(ctx, record, "RAW_ONLY")
            return {"message": result, "hl7Ack": acknowledge(ctx, raw, "AA")} if ingest else result

        @app.get(path)
        async def listing(req: Request) -> Record:
            user = _authorize(ctx, req)
            q = req.query_params
            view = _requested_view(req, "BASIC")
            expr, order = q.get("filter", ""), q.get("orderBy", "")
            if order not in ("", "send_time", "send_time asc", "send_time desc"):
                raise _error(400, "Invalid orderBy.")
            records = _filter([r for r in ctx.store["messages"] if _visible(r, user)], expr)
            if order:
                records.sort(key=lambda r: r.get("sendTime", ""), reverse=order.endswith("desc"))
            try:
                size = int(q.get("pageSize", "100")) or 100
                if not 1 <= size <= 1000:
                    raise ValueError
                offset = 0
                if cursor := q.get("pageToken"):
                    offset = next(
                        i + 1
                        for i, r in enumerate(records)
                        if stable_hash(parent, user, expr, order, r["name"]) == cursor
                    )
            except (ValueError, StopIteration) as exc:
                raise _error(400, "Invalid page size or token.") from exc
            page = records[offset : offset + size]
            result = {"hl7V2Messages": [_view(ctx, r, view) for r in page]} if page else {}
            if len(records) > offset + size:
                result["nextPageToken"] = stable_hash(parent, user, expr, order, page[-1]["name"])
            return result

        @app.get(path + "/{message_id}")
        @app.delete(path + "/{message_id}")
        async def message(req: Request, message_id: str) -> Record:
            user = _authorize(ctx, req, write=req.method != "GET")
            name = f"{parent}/messages/{message_id}"
            record = ctx.store["messages"].get(name)
            if not record or not _visible(record, user):
                raise _error(404, "Message not found.")
            if req.method == "DELETE":
                ctx.store["messages"].delete(name)
                return {}
            return _view(ctx, record, _requested_view(req, "FULL"))


PROVIDER = Healthcare()
