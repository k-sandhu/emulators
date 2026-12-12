"""Wise profile isolation and synthetic pricing."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

FX = {"USD": Decimal("1"), "CAD": Decimal("1.35"), "GBP": Decimal("0.79"), "EUR": Decimal("0.92")}
CENT = Decimal("0.01")
QUARTER = "/2026Q4"


def envelope(status: int, code: str, message: str) -> Record:
    if status == 401:
        return {"error": "invalid_token", "error_description": message}
    return {"errors": [{"code": code, "message": message, "arguments": []}]}


def fail(code: str, message: str, status: int = 422) -> EmulatorError:
    return EmulatorError(status, envelope(status, code, message))


def profile(ctx: ProviderContext, request: Request, pid: int | None = None) -> Record:
    grant = ctx.tokens.resolve(bearer_token(request))
    if not grant:
        raise fail("invalid_token", "Invalid access token.", 401)
    if grant.app_only:
        raise fail("access.denied", "A user token is required.", 403)
    employee = next((p for p in ctx.world.active_employees if grant.user_id in (p.id, p.email)), None)
    if not employee:
        raise fail("invalid_token", "Unknown user.", 401)
    own = ctx.store["profiles"].get(employee.id)
    if pid is not None and pid != own["id"]:
        raise fail("profile.not-found", "Profile not found.", 404)
    return own


def owned(ctx: ProviderContext, kind: str, rid: object, pid: int) -> Record:
    row = ctx.store[kind].get(str(rid))
    if not row or row["profile"] != pid:
        raise fail("resource.not-found", "Resource not found.", 404)
    return row


async def body(request: Request) -> Record:
    try:
        data = json.loads(await request.body(), parse_float=Decimal)
    except ValueError as exc:
        raise fail("invalid.request", "Invalid JSON.", 400) from exc
    if not isinstance(data, dict):
        raise fail("invalid.request", "Expected a JSON object.", 400)
    return data


def amount(raw: object) -> Decimal:
    try:
        value = Decimal(str(raw))
        if (
            not value.is_finite()
            or not CENT <= value <= Decimal("1000000000")
            or value != value.quantize(CENT)
        ):
            raise ValueError
    except (InvalidOperation, ValueError) as exc:
        raise fail("invalid.amount", "Expected a positive amount with up to two decimals.") from exc
    return value


def balance(ctx: ProviderContext, pid: int, currency: str) -> Record:
    return ctx.store["balances"].first(profile=pid, currency=currency)


def public_balance(row: Record) -> Record:
    value = {"value": float(Decimal(row["cents"]) / 100), "currency": row["currency"]}
    return {
        "id": row["id"],
        "currency": row["currency"],
        "type": "STANDARD",
        "amount": value,
        "reservedAmount": {"value": 0, "currency": row["currency"]},
        "cashAmount": value,
        "totalWorth": value,
        "name": None,
        "visible": True,
        "investmentState": "NOT_INVESTED",
    }


def quote(ctx: ProviderContext, data: Record, owner: Record | None = None) -> Record:
    src = str(data.get("sourceCurrency"))
    dst = str(data.get("targetCurrency"))
    if src not in FX or dst not in FX:
        raise fail("invalid.currency", "Unsupported currency pair.")
    if (data.get("sourceAmount") is None) == (data.get("targetAmount") is None):
        raise fail("invalid.amount", "Supply sourceAmount or targetAmount.")
    recipient = data.get("targetAccount")
    if recipient is not None and (
        not owner or owned(ctx, "accounts", recipient, owner["id"])["currency"] != dst
    ):
        raise fail("INVALID_RECIPIENT", "Account does not match the target currency.")
    rate = (FX[dst] / FX[src]).quantize(Decimal(".00000001"), rounding=ROUND_HALF_UP)
    fee = Decimal("1.00")
    if data.get("targetAmount") is not None:
        target = amount(data["targetAmount"])
        source = (target / rate).quantize(CENT, rounding=ROUND_HALF_UP) + fee
    else:
        source = amount(data["sourceAmount"])
        target = ((source - fee) * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    if source <= fee or target <= 0:
        raise fail("invalid.amount", "Amount is too small for this route.")
    now = ctx.clock.now()
    expires = isoformat_z(now + timedelta(minutes=30), timespec="milliseconds")
    option = {
        "payIn": "BALANCE",
        "payOut": "BANK_TRANSFER",
        "disabled": False,
        "sourceAmount": float(source),
        "targetAmount": float(target),
        "fee": {"total": float(fee), "transferwise": float(fee), "discount": 0, "partner": 0, "payIn": 0},
        "price": {
            "total": {
                "type": "TOTAL",
                "label": "Total fees",
                "value": {"currency": src, "amount": float(fee), "label": f"{fee} {src}"},
            }
        },
        "estimatedDelivery": isoformat_z(now + timedelta(days=1)),
    }
    result = {
        "sourceCurrency": src,
        "targetCurrency": dst,
        "sourceAmount": float(source),
        "targetAmount": float(target),
        "rate": float(rate),
        "rateType": "FIXED",
        "payOut": "BANK_TRANSFER",
        "preferredPayIn": "BALANCE",
        "createdTime": isoformat_z(now),
        "rateExpirationTime": expires,
        "expirationTime": expires,
        "targetAmountAllowed": True,
        "paymentOptions": [option],
        "targetAccount": recipient,
    }
    if owner:
        result.update(id=ctx.ids.guid(), user=owner["userId"], profile=owner["id"])
        ctx.store["quotes"].put(result)
    return result
