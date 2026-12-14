"""Project world cash flows and synthetic securities into a separate ledger for each linked Item."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record


def fail(
    ctx: ProviderContext, code: str, message: str, kind: str = "INVALID_REQUEST", status: int = 400
) -> EmulatorError:
    return EmulatorError(
        status,
        {
            **ctx.provider.error_body(status, code, message),
            "error_type": kind,
            "request_id": ctx.ids.base62(15),
        },
    )


def money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def amount(ctx: ProviderContext, value: Any) -> Decimal:
    if type(value) not in (int, float) or not -1_000_000_000 <= value <= 1_000_000_000:
        raise fail(ctx, "INVALID_FIELD", "Expected a numeric amount")
    result = Decimal(str(value))
    if result != result.quantize(Decimal("0.01")):
        raise fail(ctx, "INVALID_FIELD", "Expected at most two decimal places")
    return result


def parse_date(ctx: ProviderContext, value: Any) -> date:
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise fail(ctx, "INVALID_FIELD", "Expected a date in YYYY-MM-DD format") from exc


def account(ctx: ProviderContext, item_id: str, name: str, kind: str, subtype: str, balance: float) -> Record:
    return {
        "account_id": stable_hash(item_id, name, length=37),
        "name": name,
        "official_name": name,
        "mask": ctx.ids.digits(4),
        "type": kind,
        "subtype": subtype,
        "balances": {
            "available": balance,
            "current": balance,
            "limit": None,
            "margin_loan_amount": None,
            "iso_currency_code": ctx.world.org.currency,
            "unofficial_currency_code": None,
            "last_updated_datetime": None,
        },
    }


def transaction(ctx: ProviderContext, bank: Record, data: Record) -> Record:
    posted = parse_date(ctx, data.get("date_posted"))
    authorized = parse_date(ctx, data.get("date_transacted"))
    name = data.get("description")
    if posted < authorized or not isinstance(name, str) or not name.strip():
        raise fail(ctx, "INVALID_FIELD", "Expected a description and valid posting date")
    if "account_id" in data and data["account_id"] != bank["account_id"]:
        raise fail(ctx, "INVALID_ACCOUNT_ID", "Unknown checking account", "INVALID_INPUT")
    return {
        "transaction_id": ctx.ids.base62(37),
        "account_id": bank["account_id"],
        "date": posted.isoformat(),
        "authorized_date": authorized.isoformat(),
        "amount": float(amount(ctx, data.get("amount"))),
        "name": name,
        "iso_currency_code": ctx.world.org.currency,
        "unofficial_currency_code": None,
        "merchant_name": None,
        "pending": False,
        "pending_transaction_id": None,
        "category": None,
        "category_id": None,
        "location": dict.fromkeys(
            ("address", "city", "country", "lat", "lon", "postal_code", "region", "store_number")
        ),
        "payment_meta": dict.fromkeys(
            (
                "by_order_of",
                "payee",
                "payer",
                "payment_method",
                "payment_processor",
                "ppd_id",
                "reason",
                "reference_number",
            )
        ),
        "payment_channel": "other",
        "transaction_code": None,
        "transaction_type": "special",
        "account_owner": None,
        "datetime": None,
        "authorized_datetime": None,
        "personal_finance_category": None,
        "check_number": None,
        "counterparties": [],
        "website": None,
        "logo_url": None,
        "merchant_entity_id": None,
        "personal_finance_category_icon_url": None,
    }


def change(ledger: Record, kind: str, row: Record) -> None:
    """Keep signed cash movement and the immutable sync history consistent."""
    key = row["transaction_id"]
    old = ledger["posted"].pop(key, None)
    delta = Decimal(str(old["amount"])) if old else Decimal(0)
    if kind != "removed":
        ledger["posted"][key] = row
        delta -= Decimal(str(row["amount"]))
    else:
        row = {"transaction_id": key, "account_id": row["account_id"]}
    balances = ledger["bank"]["balances"]
    balances["current"] = balances["available"] = money(Decimal(str(balances["current"])) + delta)
    ledger["events"].append((kind, row))


def seed(ctx: ProviderContext) -> None:
    bank = next(a for a in ctx.world.accounts if a.type == "Bank")
    vendors = {v.id: v.name for v in ctx.world.vendors}
    clients = {c.id: c.name for c in ctx.world.clients}
    entries = [
        (p.date, clients[p.client_id], -p.amount)
        for p in ctx.world.payments
        if p.deposit_account_id == bank.id
    ]
    entries.extend((b.paid_date, vendors[b.vendor_id], b.total) for b in ctx.world.bills if b.paid_date)
    ctx.store.meta["bank"] = {"name": bank.name, "opening": bank.opening_balance}
    for day, name, total in sorted(entries):
        if day <= ctx.world.anchor.date():
            ctx.store["cashflows"].put_as(
                ctx.ids.hex(24),
                {
                    "date_posted": day.isoformat(),
                    "date_transacted": day.isoformat(),
                    "description": name,
                    "amount": total,
                },
            )
    for i, client in enumerate(ctx.world.clients[:3]):
        ctx.store["securities"].put(
            {
                "security_id": stable_hash("plaid", client.id, length=37),
                "name": client.name,
                **dict.fromkeys(
                    (
                        "cfi_code",
                        "figi",
                        "fixed_income",
                        "industry",
                        "market_identifier_code",
                        "option_contract",
                        "sector",
                    )
                ),
                "ticker_symbol": f"HAG{i + 1:03}",
                "is_cash_equivalent": False,
                "type": "equity",
                "close_price": 100 + (i + 1) * 2.50,
                "close_price_as_of": ctx.world.anchor.date().isoformat(),
                "iso_currency_code": ctx.world.org.currency,
                "unofficial_currency_code": None,
                "cusip": None,
                "isin": None,
                "sedol": None,
                "institution_id": None,
                "institution_security_id": None,
                "proxy_security_id": None,
            },
            key="security_id",
        )


def ledger_for(ctx: ProviderContext, item: Record) -> Record:
    key = item["item_id"]
    ledger: Record = {
        "events": [],
        "posted": {},
        "accounts": [],
        "securities": [],
        "holdings": [],
        "trades": [],
    }
    if "transactions" in item["consented_products"]:
        source = ctx.store.meta["bank"]
        bank = account(ctx, key, source["name"], "depository", "checking", source["opening"])
        ledger["accounts"].append(bank)
        ledger["bank"] = bank
        for flow in ctx.store["cashflows"]:
            change(ledger, "added", transaction(ctx, bank, flow))
    if "investments" in item["consented_products"]:
        account_record = account(
            ctx, key, ctx.world.org.name + " Brokerage", "investment", "brokerage", 25000.0
        )
        ledger["accounts"].append(account_record)
        ledger["broker"] = account_record
        for i, security in enumerate(ctx.store["securities"]):
            ledger["securities"].append(security.copy())
            execute(
                ctx,
                ledger,
                {
                    "security_id": security["security_id"],
                    "quantity": 20 * (i + 1),
                    "price": [40.25, 87.13, 110.66][i],
                    "fees": 1.0,
                },
                ctx.world.anchor.date() - timedelta(days=45 - 10 * i),
            )
    return ctx.store["_ledgers"].put_as(key, ledger)


def execute(ctx: ProviderContext, ledger: Record, data: Record, day: date) -> Record:
    """Post one synthetic fill, applying fees to cash and average-cost inventory."""
    security = next((s for s in ledger["securities"] if s["security_id"] == data.get("security_id")), None)
    if not security:
        raise fail(ctx, "INVALID_FIELD", "Unknown investment security")
    quantity = data.get("quantity")
    price = amount(ctx, data.get("price", security["close_price"]))
    fees = amount(ctx, data.get("fees", 0))
    if type(quantity) is not int or quantity == 0 or abs(quantity) > 1_000_000 or price <= 0 or fees < 0:
        raise fail(ctx, "INVALID_FIELD", "Use non-zero whole units, positive price and non-negative fees")
    account_record = ledger["broker"]
    balances = account_record["balances"]
    holding = next((h for h in ledger["holdings"] if h["security_id"] == security["security_id"]), None)
    previous = holding["quantity"] if holding else 0
    total = previous + quantity
    debit = quantity * price + fees
    cash = Decimal(str(balances["available"])) - debit
    if total < 0 or cash < 0 or (quantity < 0 and debit >= 0):
        raise fail(ctx, "INVALID_FIELD", "Insufficient holdings, cash or sale proceeds")
    common = {
        "account_id": account_record["account_id"],
        "security_id": security["security_id"],
        "iso_currency_code": ctx.world.org.currency,
        "unofficial_currency_code": None,
    }
    basis = Decimal(str(holding["cost_basis"])) if holding else Decimal(0)
    basis = basis + debit if quantity > 0 else basis * total / previous
    if holding:
        ledger["holdings"].remove(holding)
    if total:
        ledger["holdings"].append(
            {
                **common,
                "quantity": total,
                "institution_price": security["close_price"],
                "institution_price_as_of": security["close_price_as_of"],
                "institution_price_datetime": None,
                "institution_value": money(total * Decimal(str(security["close_price"]))),
                "cost_basis": money(basis),
                "vested_quantity": None,
                "vested_value": None,
                "tax_lots": [],
            }
        )
    balances["available"] = money(cash)
    balances["current"] = money(cash + sum(Decimal(str(h["institution_value"])) for h in ledger["holdings"]))
    side = "buy" if quantity > 0 else "sell"
    trade = {
        **common,
        "investment_transaction_id": ctx.ids.base62(37),
        "date": day.isoformat(),
        "quantity": quantity,
        "name": f"{side.upper()} {security['ticker_symbol']}",
        "amount": money(debit),
        "fees": float(fees),
        "price": float(price),
        "type": side,
        "subtype": side,
        "cancel_transaction_id": None,
        "transaction_datetime": None,
    }
    ledger["trades"].insert(0, trade)
    return trade
