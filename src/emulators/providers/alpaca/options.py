"""Deterministic synthetic option chain snapshots for Alpaca market data."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date, datetime, timedelta

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext

from .book import Record, error, quote
from .data import NY, choice, last_weekday, size

OPTION_FEEDS = ("indicative", "opra")
RISK_FREE_RATE = 0.04


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def _expiries(anchor: date, count: int = 2) -> list[date]:
    found: list[date] = []
    year, month = anchor.year, anchor.month
    while len(found) < count:
        expiry = _third_friday(year, month)
        if expiry > anchor:
            found.append(expiry)
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return found


def _strikes(spot: float) -> list[float]:
    step = 1.0 if spot < 50 else 5.0 if spot < 200 else 10.0
    atm = round(spot / step) * step
    return [round(atm + offset * step, 2) for offset in (-2, -1, 0, 1, 2) if atm + offset * step > 0]


def occ_symbol(underlying: str, expiry: date, side: str, strike: float) -> str:
    return f"{underlying}{expiry:%y%m%d}{side}{round(strike * 1000):08d}"


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _black_scholes(
    spot: float, strike: float, dte: int, iv: float, is_call: bool
) -> tuple[float, dict[str, float]]:
    t = max(dte, 1) / 365.0
    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (RISK_FREE_RATE + 0.5 * iv * iv) * t) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    discount = math.exp(-RISK_FREE_RATE * t)
    pdf_d1 = _norm_pdf(d1)
    if is_call:
        nd1 = _norm_cdf(d1)
        nd2 = _norm_cdf(d2)
        price = spot * nd1 - strike * discount * nd2
        delta = nd1
        theta = (-(spot * pdf_d1 * iv) / (2.0 * sqrt_t) - RISK_FREE_RATE * strike * discount * nd2) / 365.0
        rho = strike * t * discount * nd2 / 100.0
    else:
        n_neg_d1 = _norm_cdf(-d1)
        n_neg_d2 = _norm_cdf(-d2)
        price = strike * discount * n_neg_d2 - spot * n_neg_d1
        delta = _norm_cdf(d1) - 1.0
        theta = (
            -(spot * pdf_d1 * iv) / (2.0 * sqrt_t) + RISK_FREE_RATE * strike * discount * n_neg_d2
        ) / 365.0
        rho = -strike * t * discount * n_neg_d2 / 100.0
    gamma = pdf_d1 / (spot * iv * sqrt_t)
    vega = spot * pdf_d1 * sqrt_t / 100.0
    return (
        max(0.02, round(price, 2)),
        {
            "delta": round(delta, 4),
            "theta": round(theta, 4),
            "gamma": round(gamma, 4),
            "rho": round(rho, 4),
            "vega": round(vega, 4),
        },
    )


def _snapshot(
    underlying: str,
    spot: float,
    quote_time: str,
    bar_time: str,
    anchor: date,
    expiry: date,
    side: str,
    strike: float,
) -> tuple[str, Record]:
    occ = occ_symbol(underlying, expiry, side, strike)
    dte = (expiry - anchor).days
    iv = round(max(0.10, 0.28 + 0.4 * abs(math.log(strike / spot)) + (0.02 if dte > 45 else 0.0)), 4)
    price, greeks = _black_scholes(spot, strike, dte, iv, side == "C")
    half = max(0.01, round(price * 0.02, 2))
    bid = round(max(0.01, price - half), 2)
    ask = round(max(bid + 0.01, price + half), 2)
    trade_price = round((bid + ask) / 2.0, 2)
    open_price = round(max(0.01, trade_price - 0.02), 2)
    low_price = round(max(0.01, min(open_price, trade_price) - 0.01), 2)
    high_price = round(max(open_price, trade_price) + 0.02, 2)
    vwap = round((open_price + trade_price) / 2.0, 2)
    digest = int(stable_hash(occ, length=6), 16)
    volume = 50 + (digest >> 10) % 500
    trades = max(1, volume // (2 + (digest >> 16) % 5))
    return occ, {
        "latestQuote": {
            "t": quote_time,
            "ax": "C",
            "ap": ask,
            "as": 5 + (digest >> 4) % 20,
            "bx": "C",
            "bp": bid,
            "bs": 5 + digest % 20,
            "c": "A",
        },
        "latestTrade": {
            "t": quote_time,
            "x": "C",
            "p": trade_price,
            "s": 1 + (digest >> 8) % 10,
            "c": "a",
        },
        "dailyBar": {
            "t": bar_time,
            "o": open_price,
            "h": high_price,
            "l": low_price,
            "c": trade_price,
            "v": volume,
            "n": trades,
            "vw": vwap,
        },
        "impliedVolatility": iv,
        "greeks": greeks,
    }


def build_options(app: FastAPI, ctx: ProviderContext, authenticate: Callable[[Request], Record]) -> None:
    @app.get("/v1beta1/options/snapshots/{symbol}")
    async def option_snapshots(request: Request, symbol: str) -> Record:
        authenticate(request)
        feed = choice(request, "feed", OPTION_FEEDS, "indicative")
        limit = size(request, 100, 1000)
        underlying = symbol.upper()
        prices = quote(ctx, underlying)
        signature = stable_hash("options_snapshots", underlying, feed)
        offset = 0
        if token := request.query_params.get("page_token"):
            cursor = ctx.store.collection("_option_pages").get(token)
            if not cursor or cursor["signature"] != signature:
                raise error(400, "invalid page_token")
            offset = cursor["offset"]
        anchor = last_weekday(ctx.world.anchor.date())
        bar_time = isoformat_z(datetime(anchor.year, anchor.month, anchor.day, tzinfo=NY))
        spot = float(prices["mark"])
        contracts = sorted(
            (
                _snapshot(underlying, spot, prices["time"], bar_time, anchor, expiry, side, strike)
                for expiry in _expiries(anchor)
                for strike in _strikes(spot)
                for side in ("C", "P")
            ),
            key=lambda item: item[0],
        )
        page = dict(contracts[offset : offset + limit])
        cursor_id = None
        if offset + limit < len(contracts):
            cursor_id = ctx.ids.urlsafe(32)
            ctx.store.collection("_option_pages").put(
                {"id": cursor_id, "signature": signature, "offset": offset + limit}
            )
        return {"snapshots": page, "next_page_token": cursor_id}
