"""Local transfer lifecycle with retry-safe creation and atomic balance debits."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from fastapi import FastAPI, Request

from emulators.core.clock import parse_instant
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import QUARTER, balance, body, fail, owned, profile

WAITING = "incoming_payment_waiting"
STATES = {
    WAITING: "processing",
    "processing": "funds_converted",
    "funds_converted": "outgoing_payment_sent",
    "outgoing_payment_sent": "bounced_back",
    "bounced_back": "funds_refunded",
}


def create(ctx: ProviderContext, owner: Record, data: Record) -> Record:
    pid = owner["id"]
    try:
        key = str(UUID(str(data.get("customerTransactionId"))))
    except ValueError as exc:
        raise fail("invalid.request", "A UUID customerTransactionId is required.") from exc
    if not data.get("targetAccount") or not data.get("quoteUuid"):
        raise fail("null.property.error", "A targetAccount and quoteUuid are required.")
    details = data.get("details") or {}
    if not isinstance(details, dict) or not isinstance(details.get("reference", ""), str):
        raise fail("invalid.request", "Invalid transfer details.")
    fingerprint = stable_hash(data["targetAccount"], data["quoteUuid"], details.get("reference"))
    replay = ctx.store["_requests"].get(f"{pid}:{key}")
    if replay:
        if replay["fingerprint"] != fingerprint:
            raise fail("duplicate.transaction", "Transaction ID already used.", 409)
        return owned(ctx, "transfers", replay["id"], pid)
    quote = owned(ctx, "quotes", data["quoteUuid"], pid)
    if parse_instant(quote["expirationTime"]) <= ctx.clock.now():
        raise fail("quote.expired", "Quote has expired.")
    if ctx.store["transfers"].first(quoteUuid=quote["id"]):
        raise fail("quote.used", "Quote already used.", 409)
    account = owned(ctx, "accounts", data["targetAccount"], pid)
    if account["currency"] != quote["targetCurrency"] or quote["targetAccount"] not in (None, account["id"]):
        raise fail("INVALID_RECIPIENT", "Recipient does not match quote.")
    ref = details.get("reference")
    row = ctx.store["transfers"].put(
        {
            "id": ctx.ids.sequence("transfer", 16521000),
            "profile": pid,
            "user": owner["userId"],
            "targetAccount": account["id"],
            "sourceAccount": None,
            "quote": None,
            "quoteUuid": quote["id"],
            "status": WAITING,
            "reference": ref,
            "rate": quote["rate"],
            "created": ctx.clock.now().strftime("%Y-%m-%d %H:%M:%S"),
            "business": None,
            "transferRequest": None,
            "details": {"reference": ref},
            "hasActiveIssues": False,
            "sourceCurrency": quote["sourceCurrency"],
            "sourceValue": quote["sourceAmount"],
            "targetCurrency": quote["targetCurrency"],
            "targetValue": quote["targetAmount"],
            "customerTransactionId": key,
            "payinSessionId": ctx.ids.guid(),
            "type": "standard",
        }
    )
    ctx.store["_requests"].put_as(f"{pid}:{key}", {"fingerprint": fingerprint, "id": row["id"]})
    return row


def public(row: Record) -> Record:
    return {k: v for k, v in row.items() if k != "profile"}


def refund(ctx: ProviderContext, row: Record) -> None:
    debit = ctx.store["_payments"].get(str(row["id"]))
    if debit and not debit["refunded"]:
        balance(ctx, row["profile"], row["sourceCurrency"])["cents"] += debit["cents"]
        debit["refunded"] = True


def install(app: FastAPI, ctx: ProviderContext) -> None:
    @app.post(QUARTER + "/transfers")
    @app.post("/v1/transfers")
    async def transfer(request: Request) -> Record:
        owner = profile(ctx, request)
        data = await body(request)
        with ctx.store.lock:
            return public(create(ctx, owner, data))

    @app.get(QUARTER + "/transfers/{tid}")
    @app.get("/v1/transfers/{tid}")
    async def read(request: Request, tid: int) -> Record:
        owner = profile(ctx, request)
        return public(owned(ctx, "transfers", tid, owner["id"]))

    @app.put(QUARTER + "/transfers/{tid}/cancel")
    @app.put("/v1/transfers/{tid}/cancel")
    async def cancel(request: Request, tid: int) -> Record:
        owner = profile(ctx, request)
        with ctx.store.lock:
            row = owned(ctx, "transfers", tid, owner["id"])
            if row["status"] not in (WAITING, "processing"):
                raise fail("transfer.cancellation.not.allowed", "Transfer cannot be cancelled.", 409)
            refund(ctx, row)
            row["status"] = "cancelled"
            return public(row)

    @app.post(QUARTER + "/profiles/{pid}/transfers/{tid}/payments", status_code=201)
    @app.post("/v3/profiles/{pid}/transfers/{tid}/payments", status_code=201)
    async def fund(request: Request, pid: int, tid: int) -> Record:
        profile(ctx, request, pid)
        data = await body(request)
        if data.get("type") != "BALANCE":
            raise fail("payment.option-unavailable", "Use BALANCE funding.")
        with ctx.store.lock:
            row = owned(ctx, "transfers", tid, pid)
            if ctx.store["_payments"].get(str(tid)):
                raise fail("payment.exists", "Transfer already funded.", 409)
            if row["status"] != WAITING:
                raise fail("transfer.invalid-state", "Cannot fund this transfer.", 409)
            source = balance(ctx, pid, row["sourceCurrency"])
            cents = int(Decimal(str(row["sourceValue"])) * 100)
            if source["cents"] < cents:
                raise fail("balance.insufficient-funds", "Insufficient balance.", 422)
            source["cents"] -= cents
            txn = ctx.ids.sequence("debit", 90000000)
            ctx.store["_payments"].put_as(str(tid), {"id": txn, "cents": cents, "refunded": False})
            row["status"] = "processing"
            return {"type": "BALANCE", "status": "COMPLETED", "balanceTransactionId": txn}

    @app.get("/v1/simulation/transfers/{tid}/{state}")
    async def simulate(request: Request, tid: int, state: str) -> Record:
        if request.url.hostname in ("api.wise.com", "api.transferwise.com"):
            raise fail("not.found", "Sandbox operation.", 404)
        owner = profile(ctx, request)
        with ctx.store.lock:
            row = owned(ctx, "transfers", tid, owner["id"])
            if STATES.get(row["status"]) != state:
                raise fail("transfer.invalid-state", "Invalid transfer transition.", 409)
            if state == "funds_refunded":
                refund(ctx, row)
            row["status"] = state
            return public(row)
