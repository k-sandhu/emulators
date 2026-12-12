"""Standalone carrier tracking and signed EasyPost events."""

from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from dateutil.relativedelta import relativedelta
from fastapi import FastAPI, Request, Response

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex
from emulators.world.model import Address

TEST_CODES = {
    f"EZ{n}00000000{n}": status
    for n, status in enumerate(
        (
            "pre_transit",
            "in_transit",
            "out_for_delivery",
            "delivered",
            "return_to_sender",
            "failure",
            "unknown",
        ),
        1,
    )
}
STATUSES = {*TEST_CODES.values(), "available_for_pickup", "cancelled", "error"}


def _error(status: int, code: str, message: str) -> EmulatorError:
    return EmulatorError(status, PROVIDER.error_body(status, code, message))


def _account(req: Request, ctx: ProviderContext) -> str:
    basic = basic_credentials(req)
    key = basic[0] if basic else bearer_token(req)
    if key == ctx.setting("API_KEY", "EZTK_local") and key:
        return "test"
    grant = ctx.tokens.resolve(key)
    if not grant:
        raise _error(401, "APIKEY.INACTIVE", "Invalid API Key.")
    if grant.app_only:
        return "test"
    for person in ctx.world.active_employees:
        if grant.user_id in (person.id, person.email):
            return person.id
    raise _error(403, "FORBIDDEN", "Invalid account.")


def _scan(row: Record, status: str, now: datetime, address: Address | None = None) -> None:
    detail = {"pre_transit": "label_created", "delivered": "status_update", "return_to_sender": "return"}.get(
        status, status
    )
    if detail not in (
        "label_created",
        "status_update",
        "return",
        "in_transit",
        "out_for_delivery",
        "failure",
        "cancelled",
    ):
        detail = "unknown"
    row.update(status=status, status_detail=detail, updated_at=isoformat_z(now))
    row["tracking_details"].append(
        {
            "object": "TrackingDetail",
            "message": status.replace("_", " ").capitalize(),
            "description": "",
            "status": status,
            "status_detail": detail,
            "datetime": row["updated_at"],
            "source": row["carrier"],
            "carrier_code": "",
            "tracking_location": {
                "object": "TrackingLocation",
                "city": address.city if address else None,
                "state": address.state if address else None,
                "country": address.country_code if address else None,
                "zip": address.postal_code if address else None,
            },
        }
    )


def _tracker(tid: str, code: str, carrier: str, now: datetime) -> Record:
    return {
        "id": tid,
        "object": "Tracker",
        "mode": "test",
        "tracking_code": code,
        "carrier": carrier,
        "created_at": isoformat_z(now),
        "tracking_details": [],
        "delivery_evidence": [],
        "fees": [],
        "carrier_detail": None,
        "shipment_id": None,
        "signed_by": None,
        "weight": None,
        "est_delivery_date": None,
        "public_url": None,
    }


async def _notify(ctx: ProviderContext, account: str, row: Record, previous: Record) -> None:
    hooks = ctx.store["_owners"].where(account=account, kind="hook")
    urls = [ctx.store["webhooks"].get(h["id"])["url"] for h in hooks]
    event_type = "tracker.updated" if previous else "tracker.created"
    event = {
        "id": "evt_" + ctx.ids.hex(),
        "object": "Event",
        "mode": "test",
        "created_at": row["updated_at"],
        "updated_at": row["updated_at"],
        "description": event_type,
        "previous_attributes": previous,
        "pending_urls": urls,
        "completed_urls": [],
        "result": row,
        "status": "pending",
    }
    data = json.dumps(event, separators=(",", ":")).encode()
    for hook, url in zip(hooks, urls, strict=True):
        headers = {}
        if secret := hook["secret"]:
            digest = hmac_sha256_hex(unicodedata.normalize("NFKD", secret), data)
            headers["X-Hmac-Signature"] = "hmac-sha256-hex=" + digest
        await ctx.webhooks.deliver(url, data, headers=headers, event_type=event_type)


def _owned(ctx: ProviderContext, account: str, collection: str, rid: str) -> Record:
    row = ctx.store[collection].get(rid)
    owner = ctx.store["_owners"].get(rid)
    if not row or not owner or owner["account"] != account:
        raise _error(404, "NOT_FOUND", "The requested resource could not be found.")
    return row


def _listing(ctx: ProviderContext, account: str, req: Request) -> Record:
    query = req.query_params
    rows = [
        t
        for t in reversed(ctx.store["trackers"].values())
        if ctx.store["_owners"].get(t["id"])["account"] == account
    ]
    rows.sort(key=lambda t: t["created_at"], reverse=True)
    if codes := query.getlist("tracking_codes[]"):
        rows = [r for r in rows if r["tracking_code"] in codes]
    for key in ("tracking_code", "carrier"):
        if key in query:
            rows = [r for r in rows if r[key] == query[key]]
    try:
        size = int(query.get("page_size", "20"))
        if size < 1 or size > 100 or ("before_id" in query and "after_id" in query):
            raise ValueError
        if "start_datetime" in query:
            start = parse_instant(query["start_datetime"])
            rows = [r for r in rows if parse_instant(r["created_at"]) >= start]
        if "end_datetime" in query:
            end = parse_instant(query["end_datetime"])
            rows = [r for r in rows if parse_instant(r["created_at"]) <= end]
        ids = [r["id"] for r in rows]
        if "before_id" in query:
            rows = rows[ids.index(query["before_id"]) + 1 :]
        if "after_id" in query:
            rows = rows[: ids.index(query["after_id"])]
    except ValueError as exc:
        raise _error(422, "PARAMETER.INVALID", "Invalid pagination or date filter.") from exc
    return {"trackers": rows[:size], "has_more": len(rows) > size}


class EasyPost(Provider):
    name = "easypost"
    title = "EasyPost"
    default_port = 44138
    hosts = ("api.easypost.com",)
    description = "Test-mode parcel tracking with carrier scans and signed webhook delivery."
    credentials = {"api_key": "EZTK_local", "auth": "HTTP Basic username, blank password"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": {"code": code, "message": message, "errors": []}}

    def seed(self, ctx: ProviderContext) -> None:
        for n, client in enumerate(ctx.world.clients, 1):
            tid = "trk_" + stable_hash("parcel", client.id, length=32)
            when = ctx.world.anchor - timedelta(days=n)
            row = _tracker(tid, f"9400{n:018}", "USPS", when)
            _scan(row, "pre_transit", when, ctx.world.org.address)
            _scan(row, "in_transit", when + timedelta(hours=4), client.address)
            ctx.store["trackers"].put(row)
            ctx.store["_owners"].put({"id": tid, "kind": "tracker", "account": "test", "is_return": False})

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/v2/trackers")
        async def listing(req: Request) -> Record:
            return _listing(ctx, _account(req, ctx), req)

        @app.get("/v2/trackers/{tid}")
        async def read(req: Request, tid: str) -> Record:
            return _owned(ctx, _account(req, ctx), "trackers", tid)

        @app.delete("/v2/trackers/{tid}")
        async def delete(req: Request, tid: str) -> Record:
            _owned(ctx, _account(req, ctx), "trackers", tid)
            ctx.store["trackers"].delete(tid)
            ctx.store["_owners"].delete(tid)
            return {"success": True}

        @app.post("/v2/trackers", status_code=201)
        async def track(req: Request, body: Record) -> Record:
            account = _account(req, ctx)
            data = body.get("tracker")
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("tracking_code"), str)
                or not data["tracking_code"].strip()
            ):
                raise _error(422, "TRACKER.TRACKING_CODE_REQUIRED", "A tracking code is required.")
            code = data["tracking_code"].strip()
            carrier = data.get("carrier") or ("UPS" if code.startswith("1Z") else "USPS")
            options = data.get("options", {})
            if (
                not isinstance(options, dict)
                or not isinstance(options.get("is_return", False), bool)
                or not isinstance(carrier, str)
            ):
                raise _error(422, "PARAMETER.INVALID", "Invalid tracker parameters.")
            is_return = options.get("is_return", False)
            now = ctx.clock.now()
            with ctx.store.lock:
                for row in ctx.store["trackers"].where(tracking_code=code, carrier=carrier):
                    owner = ctx.store["_owners"].get(row["id"])
                    if (
                        owner["account"] == account
                        and owner["is_return"] == is_return
                        and parse_instant(row["created_at"]) > now - relativedelta(months=3)
                    ):
                        return row
                tid = "trk_" + ctx.ids.hex()
                row = _tracker(tid, code, carrier, now)
                _scan(row, TEST_CODES.get(code, "unknown"), now)
                ctx.store["trackers"].put(row)
                ctx.store["_owners"].put(
                    {"id": tid, "kind": "tracker", "account": account, "is_return": is_return}
                )
            await _notify(ctx, account, row, {})
            return row

        @app.post("/v2/webhooks", status_code=201)
        async def create_hook(req: Request, body: Record) -> Record:
            account = _account(req, ctx)
            hook = body.get("webhook")
            if not isinstance(hook, dict) or not isinstance(hook.get("url"), str):
                raise _error(422, "PARAMETER.INVALID", "A webhook URL is required.")
            try:
                url = urlsplit(hook["url"])
                if (
                    url.scheme not in ("https", "http")
                    or not url.hostname
                    or not isinstance(hook.get("webhook_secret", ""), str)
                ):
                    raise ValueError
            except ValueError as exc:
                raise _error(422, "PARAMETER.INVALID", "Invalid webhook parameters.") from exc
            hid = "hook_" + ctx.ids.hex()
            ctx.store["_owners"].put(
                {"id": hid, "account": account, "kind": "hook", "secret": hook.get("webhook_secret")}
            )
            return ctx.store["webhooks"].put(
                {
                    "id": hid,
                    "object": "Webhook",
                    "mode": "test",
                    "url": hook["url"],
                    "created_at": isoformat_z(ctx.clock.now()),
                    "disabled_at": None,
                    "custom_headers": [],
                }
            )

        @app.get("/v2/webhooks")
        async def hooks(req: Request) -> Record:
            account = _account(req, ctx)
            return {
                "webhooks": [
                    ctx.store["webhooks"].get(h["id"])
                    for h in ctx.store["_owners"].where(account=account, kind="hook")
                ]
            }

        @app.delete("/v2/webhooks/{hid}", status_code=204)
        async def remove(req: Request, hid: str) -> Response:
            _owned(ctx, _account(req, ctx), "webhooks", hid)
            ctx.store["webhooks"].delete(hid)
            ctx.store["_owners"].delete(hid)
            return Response(status_code=204)


PROVIDER = EasyPost()


@PROVIDER.action("scan")
async def scan(ctx: ProviderContext, payload: Record) -> Record:
    row = ctx.store["trackers"].get(payload.get("id"))
    if not row:
        raise _error(404, "NOT_FOUND", "Tracker not found.")
    status = payload.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        raise _error(422, "PARAMETER.INVALID", "Invalid tracking status.")
    previous = {"status": row["status"], "status_detail": row["status_detail"]}
    _scan(row, status, ctx.clock.now())
    await _notify(ctx, ctx.store["_owners"].get(row["id"])["account"], row, previous)
    return row
