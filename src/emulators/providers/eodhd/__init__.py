"""Synthetic end-of-day market data in the EODHD REST dialect."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import FastAPI, Request

from emulators.core.clock import utc
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

MARKETS = {"US": ("USD", Decimal("1")), "TO": ("CAD", Decimal("1.35")), "LSE": ("GBP", Decimal("0.79"))}
DEFAULT_BARS = 100
MAX_RANGE_DAYS = 3660
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PENNY = Decimal("0.01")


def _err(status: int, message: str) -> EmulatorError:
    return EmulatorError(status, {"message": message})


def _price(value: Decimal) -> float:
    return float(value.quantize(_PENNY, rounding=ROUND_HALF_UP))


def _anchor_day(ctx: ProviderContext) -> date:
    day = utc(ctx.world.anchor).date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _parse_date(raw: str | None, name: str) -> date | None:
    if not raw:
        return None
    if not _DATE_RE.fullmatch(raw):
        raise _err(400, f"Invalid '{name}' date; expected YYYY-MM-DD.")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise _err(400, f"Invalid '{name}' date; expected YYYY-MM-DD.") from exc


def _require_token(ctx: ProviderContext, request: Request) -> None:
    token = request.query_params.get("api_token")
    if not token or not ctx.tokens.resolve(token):
        raise _err(401, "Unauthenticated.")


def _bar(sec: Record, day: date, anchor_day: date) -> Record:
    base = Decimal(sec["anchor_close"])
    noise = int(stable_hash(sec["id"], day.isoformat(), length=6), 16)
    close = base if day == anchor_day else max(_PENNY, base + Decimal(noise % 501 - 250) / 100)
    opened = max(_PENNY, base + Decimal(noise % 201 - 100) / 100)
    c = _price(close)
    return {
        "date": day.isoformat(),
        "open": _price(opened),
        "high": _price(max(opened, close) + Decimal("0.25")),
        "low": _price(max(_PENNY, min(opened, close) - Decimal("0.25"))),
        "close": c,
        "adjusted_close": c,
        "volume": 10000 + noise % 200000,
    }


def _series(sec: Record, anchor_day: date, start: date | None, end: date | None) -> list[Record]:
    end_day = min(end, anchor_day) if end is not None else anchor_day
    rows: list[Record] = []
    if start is not None:
        if start > end_day:
            return []
        if (end_day - start).days > MAX_RANGE_DAYS:
            raise _err(400, f"Date range exceeds maximum of {MAX_RANGE_DAYS} days.")
        day = start
        while day <= end_day:
            if day.weekday() < 5:
                rows.append(_bar(sec, day, anchor_day))
            day += timedelta(days=1)
        return rows
    day = end_day
    while len(rows) < DEFAULT_BARS and day >= date(1970, 1, 1):
        if day.weekday() < 5:
            rows.append(_bar(sec, day, anchor_day))
        day -= timedelta(days=1)
    rows.reverse()
    return rows


class Eodhd(Provider):
    name = "eodhd"
    title = "EODHD"
    hosts = ("eodhd.com",)
    default_port = 44179
    description = "Deterministic read-only end-of-day equity history and bulk market snapshots."
    credentials = {"api_token": "local-eodhd-token", "symbol": "HAG.US"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"message": message}

    def seed(self, ctx: ProviderContext) -> None:
        ctx.tokens.issue_access(
            client_id="local",
            user_id=None,
            token=self.credentials["api_token"],
            app_only=True,
            ttl=timedelta(days=365),
        )
        issuers = [
            ("HAG", ctx.world.org.name, 0),
            *((f"HAG{i:03d}", c.name, i) for i, c in enumerate(ctx.world.clients, 1)),
        ]
        for code, name, index in issuers:
            usd = Decimal("100") + index * Decimal("2.50")
            for market, (ccy, fx) in MARKETS.items():
                ctx.store["securities"].put(
                    {
                        "id": f"{code}.{market}",
                        "code": code,
                        "exchange_short_name": market,
                        "name": name,
                        "currency": ccy,
                        "anchor_close": str((usd * fx).quantize(_PENNY, rounding=ROUND_HALF_UP)),
                    }
                )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/api/eod/{symbol}")
        async def eod(symbol: str, request: Request) -> list[Record]:
            _require_token(ctx, request)
            q = request.query_params
            if q.get("fmt", "json").lower() != "json":
                raise _err(400, "Unsupported format; only 'json' is supported.")
            if q.get("period", "d").lower() != "d":
                raise _err(400, "Unsupported period; only 'd' is supported.")
            order = q.get("order", "a").lower()
            if order not in ("a", "d"):
                raise _err(400, "Invalid 'order'; expected 'a' or 'd'.")
            start, end = _parse_date(q.get("from"), "from"), _parse_date(q.get("to"), "to")
            sec = ctx.store["securities"].get(symbol.upper())
            if sec is None:
                raise _err(404, "Ticker Not Found.")
            rows = _series(sec, _anchor_day(ctx), start, end)
            return rows[::-1] if order == "d" else rows

        @app.get("/api/eod-bulk-last-day/{market}")
        async def bulk_last_day(market: str, request: Request) -> list[Record]:
            _require_token(ctx, request)
            q = request.query_params
            if q.get("fmt", "json").lower() != "json":
                raise _err(400, "Unsupported format; only 'json' is supported.")
            anchor_day = _anchor_day(ctx)
            target_day = _parse_date(q.get("date"), "date") or anchor_day
            exchange = market.upper()
            if exchange not in MARKETS:
                raise _err(404, "Exchange Not Found.")
            if target_day.weekday() >= 5 or target_day > anchor_day:
                return []
            secs = sorted(
                ctx.store["securities"].where(exchange_short_name=exchange), key=lambda r: r["code"]
            )
            return [
                {"code": s["code"], "exchange_short_name": exchange, **_bar(s, target_day, anchor_day)}
                for s in secs
            ]


PROVIDER = Eodhd()
