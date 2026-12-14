"""Cash-only paper account ledger. All quantities and money remain decimal strings in snapshots."""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from starlette.datastructures import QueryParams

from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext

type Record = dict[str, Any]
OPEN = ("new", "partially_filled")
D = Decimal
ZERO = D(0)
CENT = D("0.01")
SHARE = D("0.000000001")
PRICES = {"AAPL": 200, "MSFT": 400, "SPY": 500, "TSLA": 250, "NVDA": 125}


def error(status: int, message: str, **fields: Any) -> EmulatorError:
    return EmulatorError(status, {"code": status * 100000 + 10000, "message": message, **fields})


def number(value: Any, name: str, precision: Decimal = SHARE) -> Decimal:
    try:
        parsed = D(str(value))
        if not parsed.is_finite() or parsed <= 0 or parsed > 10**12 or parsed.quantize(precision) != parsed:
            raise ValueError
        return parsed
    except (ValueError, InvalidOperation) as exc:
        raise error(422, f"invalid {name}") from exc


def fmt(value: Decimal) -> str:
    return format(value.normalize(), "f")


def seed(ctx: ProviderContext) -> None:
    issuers = {
        "HAG": ctx.world.org.name,
        **{f"HAG{i:03}": c.name for i, c in enumerate(ctx.world.clients, 1)},
    }
    local = {symbol: D(100) + D("2.50") * i for i, symbol in enumerate(issuers)}
    for symbol, mark in (PRICES | local).items():
        ctx.store.collection("assets").put(
            {
                "id": stable_guid("alpaca", symbol),
                "class": "us_equity",
                "exchange": "ARCA" if symbol == "SPY" else "NASDAQ",
                "symbol": symbol,
                "name": issuers.get(symbol, symbol),
                "status": "active",
                "tradable": True,
                "marginable": False,
                "shortable": False,
                "easy_to_borrow": False,
                "fractionable": True,
                "attributes": [],
            }
        )
        ctx.store.collection("quotes").put(
            {
                "id": symbol,
                "bid": fmt(mark - CENT),
                "ask": fmt(mark + CENT),
                "mark": str(mark),
                "close": str(mark),
                "time": isoformat_z(ctx.world.anchor),
            }
        )
    for index, person in enumerate(ctx.world.active_employees):
        aid = stable_guid("alpaca", person.id)
        ctx.store.collection("accounts").put(
            {
                "id": aid,
                "owner": person.id,
                "account_number": str(900000000 + index),
                "status": "ACTIVE",
                "currency": "USD",
                "cash": "98000",
                "created_at": isoformat_z(ctx.world.anchor - timedelta(days=60)),
            }
        )
        ctx.store.collection("lots").put(
            {"id": aid + ":AAPL", "account": aid, "symbol": "AAPL", "qty": "10", "cost": "2000"}
        )


def asset(ctx: ProviderContext, symbol: str) -> Record:
    coll = ctx.store.collection("assets")
    item = coll.get(symbol) or coll.first(symbol=symbol.upper())
    if not item:
        raise error(404, "asset not found")
    return item


def quote(ctx: ProviderContext, symbol: str) -> Record:
    item = ctx.store.collection("quotes").get(symbol)
    if not item:
        raise error(404, "symbol not found")
    return item


def lot(ctx: ProviderContext, account: Record, symbol: str) -> Record:
    key = account["id"] + ":" + symbol
    return ctx.store.collection("lots").get(key) or {
        "id": key,
        "account": account["id"],
        "symbol": symbol,
        "qty": "0",
        "cost": "0",
    }


def orders(ctx: ProviderContext, account: Record) -> list[Record]:
    return ctx.store.collection("orders").where(_account=account["id"])


def remaining(order: Record) -> Decimal:
    return D(order["qty"]) - D(order["filled_qty"])


def available(
    ctx: ProviderContext, account: Record, symbol: str | None = None, exclude: str | None = None
) -> Decimal:
    """An open buy reserves cash. An open sell reserves shares."""
    amount = D(account["cash"]) if symbol is None else D(lot(ctx, account, symbol)["qty"])
    for order in orders(ctx, account):
        if order["status"] not in OPEN or order["id"] == exclude:
            continue
        if symbol is None and order["side"] == "buy":
            amount -= remaining(order) * D(order["limit_price"])
        elif symbol == order["symbol"] and order["side"] == "sell":
            amount -= remaining(order)
    return amount


def position(ctx: ProviderContext, account: Record, item: Record) -> Record:
    sym = item["symbol"]
    info = asset(ctx, sym)
    prices = quote(ctx, sym)
    qty = D(item["qty"])
    cost = D(item["cost"])
    value = qty * D(prices["mark"])
    yesterday = qty * D(prices["close"])
    change = (value - yesterday) / yesterday
    return {
        "asset_id": info["id"],
        "asset_marginable": info["marginable"],
        "symbol": sym,
        "exchange": info["exchange"],
        "asset_class": "us_equity",
        "side": "long",
        "qty": fmt(qty),
        "qty_available": fmt(available(ctx, account, sym)),
        "avg_entry_price": fmt((cost / qty).quantize(SHARE)),
        "cost_basis": fmt(cost),
        "market_value": fmt(value),
        "current_price": prices["mark"],
        "lastday_price": prices["close"],
        "unrealized_pl": fmt(value - cost),
        "unrealized_plpc": fmt(((value - cost) / cost).quantize(SHARE)),
        "unrealized_intraday_pl": fmt(value - yesterday),
        "unrealized_intraday_plpc": fmt(change),
        "change_today": fmt(change),
    }


def balance(ctx: ProviderContext, account: Record) -> Record:
    lots = ctx.store.collection("lots").where(account=account["id"])
    market = sum((D(p["qty"]) * D(quote(ctx, p["symbol"])["mark"]) for p in lots), ZERO)
    equity = fmt(D(account["cash"]) + market)
    power = fmt(available(ctx, account))
    return {
        **{k: v for k, v in account.items() if k != "owner"},
        "equity": equity,
        "portfolio_value": equity,
        "last_equity": "100000",
        "buying_power": power,
        "regt_buying_power": power,
        "non_marginable_buying_power": power,
        "daytrading_buying_power": "0",
        "multiplier": "1",
        "long_market_value": fmt(market),
        "short_market_value": "0",
        "accrued_fees": "0",
        "shorting_enabled": False,
        "account_blocked": False,
        "trading_blocked": False,
        "transfers_blocked": False,
        "pattern_day_trader": False,
        "trade_suspended_by_user": False,
        "daytrade_count": 0,
        "initial_margin": "0",
        "maintenance_margin": "0",
        "last_maintenance_margin": "0",
        "sma": "0",
    }


def record_equity(ctx: ProviderContext, account: Record) -> None:
    """Keep a single end-of-day valuation per account, including simulated executions."""
    day = ctx.clock.now().date().isoformat()
    ctx.store.collection("_equity_history").put(
        {
            "id": account["id"] + ":" + day,
            "account": account["id"],
            "day": day,
            "value": balance(ctx, account)["equity"],
        }
    )


def portfolio(ctx: ProviderContext, account: Record, query: QueryParams) -> Record:
    """Replay recorded closing valuations across the selected weekdays."""
    if query.get("timeframe", "1D") != "1D":
        raise error(422, "only 1D history is available")
    period = re.fullmatch(r"([1-9][0-9]{0,2})([DWMYA])", query.get("period", "1M").upper())
    if not period:
        raise error(422, "invalid period")
    days = min(365, int(period[1]) * {"D": 1, "W": 7, "M": 30, "Y": 365, "A": 365}[period[2]])
    now = ctx.clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
    changes = {
        r["day"]: D(r["value"]) for r in ctx.store.collection("_equity_history").where(account=account["id"])
    }
    changes[now.date().isoformat()] = D(balance(ctx, account)["equity"])
    first = now - timedelta(days=days - 1)
    older = [k for k in changes if k < first.date().isoformat()]
    base = changes[max(older)] if older else D(100000)
    current = base
    timestamps = []
    equity = []
    pnl = []
    percent = []
    for i in range(days):
        at = first + timedelta(days=i)
        current = changes.get(at.date().isoformat(), current)
        if at.weekday() >= 5 and at != now:
            continue
        timestamps.append(int(at.timestamp()))
        equity.append(float(current))
        pnl.append(float(current - base))
        percent.append(float((current - base) / base) if base else None)
    return {
        "timestamp": timestamps,
        "equity": equity,
        "profit_loss": pnl,
        "profit_loss_pct": percent,
        "base_value": float(base),
        "timeframe": "1D",
    }


def public(order: Record) -> Record:
    return {key: value for key, value in order.items() if not key.startswith("_")}


def lookup(ctx: ProviderContext, account: Record, identifier: str) -> Record:
    order = ctx.store.collection("orders").get(identifier)
    if not order or order["_account"] != account["id"]:
        raise error(404, "order not found")
    return order


def fill(ctx: ProviderContext, order: Record, qty: Decimal, price: Decimal) -> Record:
    """Apply one execution without releasing reservations belonging to other orders."""
    if order["status"] not in OPEN or qty > remaining(order):
        raise error(422, "invalid fill quantity or order status")
    buy = order["side"] == "buy"
    if order["limit_price"]:
        limit = D(order["limit_price"])
        if (buy and price > limit) or (not buy and price < limit):
            raise error(422, "fill violates limit price")
    account = ctx.store.collection("accounts").get(order["_account"])
    item = lot(ctx, account, order["symbol"])
    prior = D(item["qty"])
    cost = D(item["cost"])
    total = price * qty
    if buy:
        cost += total
    else:
        cost = cost * (prior - qty) / prior
    shares = prior + qty if buy else prior - qty
    account["cash"] = fmt(D(account["cash"]) + (-total if buy else total))
    if shares:
        item.update(qty=fmt(shares), cost=fmt(cost))
        ctx.store.collection("lots").put(item)
    else:
        ctx.store.collection("lots").delete(item["id"])
    now = isoformat_z(ctx.clock.now(), timespec="microseconds")
    volume = D(order["filled_qty"]) + qty
    executed = D(order["_executed"]) + total
    complete = volume == D(order["qty"])
    order.update(
        status="filled" if complete else "partially_filled",
        updated_at=now,
        filled_at=now if complete else None,
        filled_qty=fmt(volume),
        _executed=fmt(executed),
        filled_avg_price=fmt((executed / volume).quantize(SHARE)),
    )
    ctx.store.collection("fills").put(
        {
            "id": ctx.ids.guid(),
            "_account": account["id"],
            "activity_type": "FILL",
            "transaction_time": now,
            "type": "fill" if complete else "partial_fill",
            "price": fmt(price),
            "qty": fmt(qty),
            "side": order["side"],
            "symbol": order["symbol"],
            "leaves_qty": fmt(remaining(order)),
            "order_id": order["id"],
            "cum_qty": fmt(volume),
            "order_status": order["status"],
        }
    )
    record_equity(ctx, account)
    return public(order)


def match(ctx: ProviderContext, order: Record) -> Record:
    prices = quote(ctx, order["symbol"])
    buy = order["side"] == "buy"
    price = D(prices["ask" if buy else "bid"])
    limit = D(order["limit_price"]) if order["limit_price"] else price
    if (buy and price <= limit) or (not buy and price >= limit):
        return fill(ctx, order, remaining(order), price)
    return public(order)


def submit(ctx: ProviderContext, account: Record, body: Record, old: Record | None = None) -> Record:
    if old:
        if old["status"] != "new":
            raise error(422, "order cannot be replaced")
        if not body.keys() & {"qty", "time_in_force", "limit_price"}:
            raise error(422, "no changes requested")
        body = {
            **old,
            "client_order_id": None,
            **{
                k: v
                for k, v in body.items()
                if k in ("qty", "limit_price", "client_order_id", "time_in_force")
            },
        }
    info = asset(ctx, str(body.get("symbol", "")))
    sym = info["symbol"]
    qty = number(body.get("qty"), "qty")
    side = body.get("side")
    kind = body.get("type")
    tif = body.get("time_in_force")
    if side not in ("buy", "sell") or kind not in ("limit", "market") or tif not in ("day", "gtc"):
        raise error(422, "invalid side, order type or time_in_force")
    if qty != int(qty) and tif != "day":
        raise error(422, "fractional orders must be DAY orders")
    if (
        body.get("notional") is not None
        or body.get("order_class", "simple") != "simple"
        or body.get("extended_hours")
    ):
        raise error(422, "only simple regular-hours quantity orders supported")
    limit = number(body.get("limit_price"), "limit_price", CENT) if kind == "limit" else None
    if kind == "market" and body.get("limit_price") is not None:
        raise error(422, "limit_price not allowed for market order")
    client_id = body.get("client_order_id") or ctx.ids.guid()
    if (
        not isinstance(client_id, str)
        or len(client_id) > 48
        or any(o["client_order_id"] == client_id for o in orders(ctx, account))
    ):
        raise error(422, "client_order_id must be unique and no longer than 48 characters")
    excluded = old["id"] if old else None
    if side == "buy":
        needed = qty * (limit or D(quote(ctx, sym)["ask"]))
        power = available(ctx, account, exclude=excluded)
        if needed > power:
            raise error(403, "insufficient buying power", buying_power=fmt(power), cost_basis=fmt(needed))
    elif qty > available(ctx, account, sym, excluded):
        raise error(403, "insufficient qty available for order")
    now = isoformat_z(ctx.clock.now(), timespec="microseconds")
    order = {
        "id": ctx.ids.guid(),
        "_account": account["id"],
        "_executed": "0",
        "client_order_id": client_id,
        "created_at": now,
        "updated_at": now,
        "submitted_at": now,
        "filled_at": None,
        "expired_at": None,
        "canceled_at": None,
        "failed_at": None,
        "replaced_at": None,
        "replaced_by": None,
        "replaces": excluded,
        "asset_id": info["id"],
        "asset_marginable": info["marginable"],
        "symbol": sym,
        "asset_class": "us_equity",
        "notional": None,
        "qty": fmt(qty),
        "filled_qty": "0",
        "filled_avg_price": None,
        "order_class": "simple",
        "order_type": kind,
        "type": kind,
        "side": side,
        "time_in_force": tif,
        "limit_price": fmt(limit) if limit else None,
        "stop_price": None,
        "status": "new",
        "extended_hours": False,
        "legs": None,
        "trail_percent": None,
        "trail_price": None,
        "hwm": None,
    }
    if old:
        old.update(status="replaced", replaced_by=order["id"], replaced_at=now, updated_at=now)
    ctx.store.collection("orders").put(order)
    return match(ctx, order)
