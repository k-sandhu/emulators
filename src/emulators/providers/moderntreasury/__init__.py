"""Modern Treasury test-mode cash accounts, outbound orders and bank reconciliation."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date

from fastapi import APIRouter, Depends, FastAPI, Request, Response

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_guid
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

RESOURCES = ("internal_accounts", "external_accounts", "counterparties", "payment_orders", "transactions")
TRANSITIONS = {
    "pending": ("processing", "cancelled", "failed"),
    "processing": ("sent", "failed"),
    "sent": ("completed", "failed"),
}
EVENTS = {"processing": "begin_processing", "sent": "finish_processing"}


def _error(message: str, status: int = 422) -> EmulatorError:
    return EmulatorError(status, PROVIDER.error_body(status, "", message))


def _base(kind: str, key: str, stamp: str) -> Record:
    return {
        "object": kind,
        "id": key,
        "created_at": stamp,
        "updated_at": stamp,
        "live_mode": False,
        "metadata": {},
    }


def _get(ctx: ProviderContext, resource: str, key: str) -> Record:
    if resource not in RESOURCES or not (obj := ctx.store[resource].get(key)):
        raise _error("Resource not found.", 404)
    return obj


def _page(ctx: ProviderContext, req: Request, response: Response, resource: str) -> list[Record]:
    if resource not in RESOURCES:
        raise _error("Resource not found.", 404)
    query = req.query_params
    rows = list(reversed(ctx.store[resource].values()))
    for key in (
        "status",
        "type",
        "direction",
        "counterparty_id",
        "internal_account_id",
        "originating_account_id",
        "receiving_account_id",
        "external_id",
        "name",
    ):
        if key in query:
            rows = [r for r in rows if r.get(key) == query[key]]
    try:
        size = int(query.get("per_page", "25"))
        if not 1 <= size <= 100:
            raise ValueError
        if after := query.get("after_cursor"):
            start = next(i + 1 for i, r in enumerate(rows) if r["id"] == after)
            rows = rows[start:]
    except (ValueError, StopIteration) as exc:
        raise _error("Invalid pagination parameters.", 400) from exc
    response.headers["X-Per-Page"] = str(size)
    if len(rows) > size:
        response.headers["X-After-Cursor"] = rows[size - 1]["id"]
    return rows[:size]


def _create(ctx: ProviderContext, body: Record) -> Record:
    kind = body.get("type")
    direction = body.get("direction")
    amount = body.get("amount")
    if kind not in ("ach", "wire", "book") or direction not in ("credit", "debit"):
        raise _error("Invalid payment type or direction.")
    if type(amount) is not int or amount <= 0 or body.get("currency", "USD") != "USD":
        raise _error("Expected a positive integer amount in USD cents.")
    origin = ctx.store["internal_accounts"].get(body.get("originating_account_id"))
    target = ctx.store["internal_accounts" if kind == "book" else "external_accounts"].get(
        body.get("receiving_account_id")
    )
    if not origin or not target or target == origin or (kind == "book" and direction != "credit"):
        raise _error("Invalid originating or receiving account.")
    if (external_id := body.get("external_id")) is not None and (
        not isinstance(external_id, str) or ctx.store["payment_orders"].first(external_id=external_id)
    ):
        raise _error("Invalid or duplicate external_id.")
    metadata = body.get("metadata", {})
    if not isinstance(metadata, dict) or not all(isinstance(v, str) for v in metadata.values()):
        raise _error("Invalid metadata.")
    now = ctx.clock.now()
    try:
        effective = date.fromisoformat(body.get("effective_date", now.date().isoformat()))
    except (ValueError, TypeError) as exc:
        raise _error("Invalid effective_date.") from exc
    obj = {
        **_base("payment_order", ctx.ids.guid(), isoformat_z(now)),
        "amount": amount,
        "type": kind,
        "direction": direction,
        "currency": "USD",
        "status": "pending",
        "effective_date": effective.isoformat(),
        "description": body.get("description"),
        "external_id": external_id,
        "originating_account_id": origin["id"],
        "originating_account_type": "internal_account",
        "receiving_account_id": target["id"],
        "receiving_account_type": target["object"],
        "counterparty_id": target.get("counterparty_id"),
        "metadata": metadata,
        "accounting": {"account_id": None, "class_id": None},
        "accounting_category_id": None,
        "reconciliation_status": "unreconciled",
        "reference_numbers": [],
        "transaction_ids": [],
        "priority": "normal",
        "nsf_protected": False,
        "ledger_transaction_id": None,
        "statement_descriptor": body.get("statement_descriptor"),
        "subtype": body.get("subtype"),
    }
    return ctx.store["payment_orders"].put(obj)


def _post(ctx: ProviderContext, order: Record, account: Record, side: str, when: str) -> None:
    """Record bank-side entries. An outgoing credit order debits the originating account."""
    amount = order["amount"]
    transaction = ctx.store["transactions"].put(
        {
            **_base("transaction", ctx.ids.guid(), when),
            "internal_account_id": account["id"],
            "amount": amount,
            "amount_string": str(amount),
            "currency": "USD",
            "direction": side,
            "type": order["type"],
            "as_of_date": when[:10],
            "posted": True,
            "reconciled": True,
            "custom_identifiers": {},
            "vendor_description": order["description"],
        }
    )
    order["transaction_ids"].append(transaction["id"])
    account["updated_at"] = when
    for balance in account["latest_balances"]:
        balance["amount"] += amount if side == "credit" else -amount
        balance.update(amount_string=str(balance["amount"]), as_of_date=when[:10], updated_at=when)


async def _advance(ctx: ProviderContext, key: str, status: str) -> Record:
    with ctx.store.lock:
        order = _get(ctx, "payment_orders", key)
        if status not in TRANSITIONS.get(order["status"], ()):
            raise _error("Invalid payment order transition.")
        now = isoformat_z(ctx.clock.now())
        if status == "completed":
            origin = _get(ctx, "internal_accounts", order["originating_account_id"])
            target = (
                _get(ctx, "internal_accounts", order["receiving_account_id"])
                if order["type"] == "book"
                else None
            )
            if order["direction"] == "credit" and origin["latest_balances"][0]["amount"] < order["amount"]:
                status = "failed"
            else:
                _post(ctx, order, origin, "debit" if order["direction"] == "credit" else "credit", now)
                if target:
                    _post(ctx, order, target, "credit", now)
                order["reconciliation_status"] = "reconciled"
        order.update(status=status, updated_at=now)
        changed = deepcopy(order)
    if url := ctx.setting("WEBHOOK_URL"):
        event = EVENTS.get(status, status)
        body = json.dumps({"event": event, "data": changed}, separators=(",", ":")).encode()
        secret = ctx.setting("WEBHOOK_SECRET") or PROVIDER.credentials["webhook_secret"]
        await ctx.webhooks.deliver(
            url,
            body,
            event_type=f"payment_order.{event}",
            headers={
                "X-Signature": hmac_sha256_hex(secret, body),
                "X-Event-ID": ctx.ids.guid(),
                "X-Webhook-ID": ctx.ids.guid(),
                "X-Event-Time": f"{ctx.clock.now().timestamp():.9f}",
            },
            sign=lambda _body, _attempt: {"X-Delivery-ID": ctx.ids.guid()},
        )
    return changed


class ModernTreasury(Provider):
    name = "moderntreasury"
    title = "Modern Treasury"
    default_port = 44146
    hosts = ("app.moderntreasury.com",)
    description = "Synthetic USD payment orders, internal accounts and reconciliation."
    credentials = {
        "organization_id": "org-local",
        "api_key": "mt_test_local",
        "webhook_secret": "mt_webhook_local",
    }

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"errors": {"base": [message]}}

    def seed(self, ctx: ProviderContext) -> None:
        stamp = isoformat_z(ctx.world.anchor)
        org = ctx.world.org
        connection = {
            **_base("connection", stable_guid("mt", org.slug), stamp),
            "vendor_id": stable_guid("mt-vendor", org.slug),
            "vendor_name": org.name,
        }
        for name in ("Operating", "Reserve"):
            key = stable_guid("mt-account", org.slug, name)
            balances = [
                {
                    **_base("balance", stable_guid(key, kind), stamp),
                    "amount": 10000000,
                    "amount_string": "10000000",
                    "currency": "USD",
                    "balance_type": kind,
                    "as_of_date": stamp[:10],
                }
                for kind in ("current_available", "current_ledger")
            ]
            ctx.store["internal_accounts"].put(
                {
                    **_base("internal_account", key, stamp),
                    "account_details": [],
                    "routing_details": [],
                    "connection": connection,
                    "currency": "USD",
                    "name": name,
                    "title": name,
                    "party_name": org.name,
                    "party_type": "business",
                    "account_type": "checking",
                    "status": "active",
                    "debitable": True,
                    "latest_balances": balances,
                }
            )
        for client in ctx.world.clients:
            cid = stable_guid("mt-party", client.id)
            external = ctx.store["external_accounts"].put(
                {
                    **_base("external_account", stable_guid("mt-external", client.id), stamp),
                    "account_details": [],
                    "routing_details": [],
                    "account_type": "checking",
                    "party_name": client.name,
                    "party_type": "business",
                    "counterparty_id": cid,
                    "name": client.name,
                    "verification_status": "verified",
                    "external_id": client.id,
                }
            )
            ctx.store["counterparties"].put(
                {
                    **_base("counterparty", cid, stamp),
                    "name": client.name,
                    "external_id": client.id,
                    "email": ctx.world.person(client.primary_contact_id).email,
                    "send_remittance_advice": False,
                    "accounts": [external],
                    "verification_status": "verified",
                }
            )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        async def require(req: Request) -> None:
            if basic_credentials(req) == (self.credentials["organization_id"], self.credentials["api_key"]):
                return
            grant = ctx.tokens.resolve(bearer_token(req))
            if not grant:
                raise _error("Authentication required.", 401)
            if not grant.app_only:
                raise _error("Organization key required.", 403)

        api = APIRouter(prefix="/api", dependencies=[Depends(require)])

        @api.get("/{resource}")
        async def listing(req: Request, response: Response, resource: str) -> list[Record]:
            return _page(ctx, req, response, resource)

        @api.get("/{resource}/{key}")
        async def get(resource: str, key: str) -> Record:
            return _get(ctx, resource, key)

        @api.post("/payment_orders", status_code=201)
        async def create(req: Request, body: Record) -> Record:
            key = req.headers.get("Idempotency-Key")
            with ctx.store.lock:
                if key:
                    if len(key) > 180:
                        raise _error("Idempotency key exceeds 180 characters.")
                    previous = ctx.store["_idempotency"].get(key)
                    if previous and previous["expires"] > ctx.clock.timestamp():
                        return previous["response"]
                order = _create(ctx, body)
                if key:
                    ctx.store["_idempotency"].put_as(
                        key, {"expires": ctx.clock.timestamp() + 86400, "response": deepcopy(order)}
                    )
                return order

        @api.patch("/payment_orders/{key}")
        async def cancel(key: str, body: Record) -> Record:
            if body != {"status": "cancelled"}:
                raise _error("Only pending order cancellation is supported.")
            return await _advance(ctx, key, "cancelled")

        app.include_router(api)


PROVIDER = ModernTreasury()


@PROVIDER.action("advance_payment")
async def advance(ctx: ProviderContext, payload: Record) -> Record:
    return await _advance(ctx, payload.get("id", ""), payload.get("status", ""))
