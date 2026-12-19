"""Deterministic US equity prices and data API cursors."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext

from .book import CENT, Record, error, quote

NY = ZoneInfo("America/New_York")
STOCK_FEEDS = ("iex", "sip", "otc")
ADJUSTMENTS = ("raw", "split", "dividend", "spin-off", "all")


def instant(value: str) -> datetime:
    try:
        return parse_instant(value)
    except (ValueError, OverflowError) as exc:
        raise error(400, "invalid timestamp") from exc


def size(request: Request, default: int, maximum: int) -> int:
    try:
        limit = int(request.query_params.get("limit", default))
        if 1 <= limit <= maximum:
            return limit
    except ValueError:
        pass
    raise error(400, f"limit must be between 1 and {maximum}")


def choice(request: Request, name: str, allowed: tuple[str, ...], default: str) -> str:
    value = request.query_params.get(name) or default
    if value not in allowed:
        raise error(400, f"invalid {name}")
    return value


def last_weekday(anchor: date) -> date:
    day = anchor
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def symbols(request: Request) -> list[str]:
    values = request.query_params.get("symbols", "").upper().split(",")
    if not all(values):
        raise error(400, "symbols is required")
    return sorted(set(values))


def latest(ctx: ProviderContext, sym: str) -> Record:
    prices = quote(ctx, sym)
    return {
        "t": prices["time"],
        "ax": "V",
        "ap": float(prices["ask"]),
        "as": 10,
        "bx": "V",
        "bp": float(prices["bid"]),
        "bs": 10,
        "c": ["R"],
        "z": "B" if sym == "SPY" else "C",
    }


def series(ctx: ProviderContext, sym: str, frame: str) -> list[Record]:
    """Return a short fixture ending on the last weekday at the seed anchor."""
    day = last_weekday(ctx.world.anchor.date())
    days = frame in ("1D", "1Day")
    count = 21 if days else 60
    at = datetime(day.year, day.month, day.day, tzinfo=NY)
    if not days:
        at = at.replace(hour=15, minute=59)
    prices = quote(ctx, sym)
    price = Decimal(prices["mark"])
    bars = []
    for i in range(count):
        close = price if i == 0 else Decimal(prices["close"]) - i * CENT
        start = max(CENT, close - CENT)
        bars.append(
            {
                "t": isoformat_z(at),
                "o": float(start),
                "c": float(close),
                "h": float(close + CENT),
                "l": float(start),
                "v": 1000 + i,
                "n": 100 + i,
                "vw": float(close),
            }
        )
        if days:
            day = last_weekday(day - timedelta(days=1))
            at = datetime(day.year, day.month, day.day, tzinfo=NY)
        else:
            at -= timedelta(minutes=1)
    return bars


def history(ctx: ProviderContext, request: Request, syms: list[str], single: bool) -> Record:
    q = request.query_params
    frame = q.get("timeframe", "")
    sort = q.get("sort", "asc")
    if frame not in ("1D", "1Day", "1Min", "1T") or sort not in ("asc", "desc"):
        raise error(400, "invalid timeframe or sort")
    adjustment = choice(request, "adjustment", ADJUSTMENTS, "raw")
    feed = choice(request, "feed", STOCK_FEEDS, "iex")
    asof = q.get("asof") or "-"
    if asof != "-":
        instant(asof)
    start = instant(q["start"]) if q.get("start") else None
    end = instant(q["end"]) if q.get("end") else None
    if start and end and start > end:
        raise error(400, "start must not be after end")
    limit = size(request, 1000, 10000)
    signature = stable_hash(syms, frame, adjustment, feed, asof, start, end, sort, single)
    offset = 0
    if token := q.get("page_token"):
        cursor = ctx.store.collection("_bar_pages").get(token)
        if not cursor or cursor["signature"] != signature:
            raise error(400, "invalid page_token")
        offset = cursor["offset"]
    rows = []
    for sym in syms:
        if sym not in ctx.store["quotes"]:
            continue
        bars = series(ctx, sym, frame)
        day = bars[0]["t"][:10]
        if sort == "asc":
            bars.reverse()
        for bar in bars:
            at = instant(bar["t"])
            if (start and at < start) or (end and at > end) or (not start and at.date().isoformat() != day):
                continue
            rows.append((sym, bar))
    grouped: dict[str, list[Record]] = {}
    for sym, bar in rows[offset : offset + limit]:
        grouped.setdefault(sym, []).append(bar)
    cursor_id = None
    if offset + limit < len(rows):
        cursor_id = ctx.ids.urlsafe(32)
        ctx.store.collection("_bar_pages").put(
            {"id": cursor_id, "signature": signature, "offset": offset + limit}
        )
    if single:
        return {"symbol": syms[0], "bars": grouped.get(syms[0], []), "next_page_token": cursor_id}
    return {"bars": grouped, "next_page_token": cursor_id}


def build_data(app: FastAPI, ctx: ProviderContext, authenticate: Callable[[Request], Record]) -> None:
    @app.get("/v2/stocks/quotes/latest")
    async def quotes(request: Request) -> Record:
        authenticate(request)
        choice(request, "feed", STOCK_FEEDS, "iex")
        return {"quotes": {s: latest(ctx, s) for s in symbols(request) if s in ctx.store["quotes"]}}

    @app.get("/v2/stocks/{symbol}/quotes/latest")
    async def single_quote(request: Request, symbol: str) -> Record:
        authenticate(request)
        choice(request, "feed", STOCK_FEEDS, "iex")
        return {"symbol": symbol.upper(), "quote": latest(ctx, symbol.upper())}

    @app.get("/v2/stocks/bars/latest")
    async def bars_latest(request: Request) -> Record:
        authenticate(request)
        choice(request, "feed", STOCK_FEEDS, "iex")
        return {"bars": {s: series(ctx, s, "1Min")[0] for s in symbols(request) if s in ctx.store["quotes"]}}

    @app.get("/v2/stocks/{symbol}/bars/latest")
    async def single_latest(request: Request, symbol: str) -> Record:
        authenticate(request)
        choice(request, "feed", STOCK_FEEDS, "iex")
        return {"symbol": symbol.upper(), "bar": series(ctx, symbol.upper(), "1Min")[0]}

    @app.get("/v2/stocks/bars")
    async def bars(request: Request) -> Record:
        authenticate(request)
        return history(ctx, request, symbols(request), False)

    @app.get("/v2/stocks/{symbol}/bars")
    async def single_bars(request: Request, symbol: str) -> Record:
        authenticate(request)
        return history(ctx, request, [symbol.upper()], True)
