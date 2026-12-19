"""Deterministic synthetic USD stock option chains, pricing, and Greeks for Questrade."""

from __future__ import annotations

import math
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

TORONTO = ZoneInfo("America/Toronto")
USD = "USD"
OPRA = "OPRA"
RISK_FREE_RATE = 0.045
_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_STRIKE_OFFSETS = (-10, -5, 0, 5, 10)
_OPTION_ID_BASE = 9_000_000


def _third_friday(year: int, month: int) -> date:
    """Return the standard monthly US equity option expiry (3rd Friday)."""
    first = date(year, month, 1)
    offset = (4 - first.weekday()) % 7
    return first.fromordinal(first.toordinal() + offset + 14)


def _expiry_dates(anchor_day: date, count: int = 3) -> list[date]:
    dates: list[date] = []
    year, month = anchor_day.year, anchor_day.month
    for _ in range(count):
        month += 1
        if month > 12:
            month = 1
            year += 1
        dates.append(_third_friday(year, month))
    return dates


def _expiry_stamp(day: date) -> str:
    return datetime(day.year, day.month, day.day, tzinfo=TORONTO).isoformat(timespec="microseconds")


def _strikes(spot: Decimal) -> list[float]:
    step = Decimal("5")
    atm = int((spot / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) * 5
    return [float(atm + offset) for offset in _STRIKE_OFFSETS]


def _option_ticker(root: str, expiry: date, strike: float, *, is_call: bool) -> str:
    right = "C" if is_call else "P"
    return f"{root}{expiry.day:02d}{_MONTHS[expiry.month]}{expiry.year % 100:02d}{right}{strike:.2f}"


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _price_option(spot: float, strike: float, years: float, iv: float, *, is_call: bool) -> dict[str, float]:
    """Compute synthetic Black-Scholes option prices and Questrade-shaped Greeks."""
    t = max(years, 1.0 / 365.0)
    sigma = max(iv, 0.05)
    sqrt_t = math.sqrt(t)
    vol_sqrt_t = sigma * sqrt_t
    d1 = (math.log(spot / strike) + (RISK_FREE_RATE + 0.5 * sigma * sigma) * t) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    nd1 = _norm_cdf(d1)
    nd2 = _norm_cdf(d2)
    pdf_d1 = _norm_pdf(d1)
    df = math.exp(-RISK_FREE_RATE * t)

    if is_call:
        theo = spot * nd1 - strike * df * nd2
        delta = nd1
        theta = (-(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) - RISK_FREE_RATE * strike * df * nd2) / 365.0
        rho = (strike * t * df * nd2) / 100.0
    else:
        n_neg_d1 = _norm_cdf(-d1)
        n_neg_d2 = _norm_cdf(-d2)
        theo = strike * df * n_neg_d2 - spot * n_neg_d1
        delta = nd1 - 1.0
        theta = (-(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) + RISK_FREE_RATE * strike * df * n_neg_d2) / 365.0
        rho = (-strike * t * df * n_neg_d2) / 100.0

    gamma = pdf_d1 / (spot * vol_sqrt_t)
    vega = (spot * pdf_d1 * sqrt_t) / 100.0

    mid = Decimal(str(max(theo, 0.05))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    half_spread = max(
        Decimal("0.01"),
        (mid * Decimal("0.015")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
    )
    bid_dec = max(Decimal("0.01"), mid - half_spread)
    ask_dec = max(bid_dec + Decimal("0.02"), mid + half_spread)
    last_dec = ((bid_dec + ask_dec) / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    last_dec = min(ask_dec, max(bid_dec, last_dec))

    return {
        "bidPrice": float(bid_dec),
        "askPrice": float(ask_dec),
        "lastTradePrice": float(last_dec),
        "volatility": round(sigma * 100.0, 6),
        "delta": round(delta, 6),
        "gamma": round(gamma, 6),
        "theta": round(theta, 6),
        "vega": round(vega, 6),
        "rho": round(rho, 6),
    }


def _contract_liquidity(world_seed: str, opt_sid: int, strike_idx: int, expiry_idx: int) -> dict[str, int]:
    """Derive deterministic bid/ask sizes, volume, and open interest for one contract."""
    atm_weight = max(1, 4 - abs(strike_idx - 2))
    term_weight = max(1, 3 - expiry_idx)
    raw = int(stable_hash(world_seed, opt_sid, length=8), 16)
    bid_size = 10 + (raw % 9) * 10 * atm_weight
    ask_size = 10 + ((raw >> 4) % 9) * 10 * atm_weight
    last_trade_size = 1 + ((raw >> 8) % 25) * atm_weight
    volume = (15 + ((raw >> 12) % 85)) * atm_weight * term_weight
    open_interest = volume * 3 + (100 + ((raw >> 20) % 400)) * atm_weight
    return {
        "bidSize": bid_size,
        "askSize": ask_size,
        "lastTradeSize": last_trade_size,
        "volume": volume,
        "openInterest": open_interest,
    }


def seed_options(ctx: ProviderContext, usd_stocks: list[tuple[int, Record, Decimal, str, str]]) -> None:
    """Seed deterministic option chains, option symbol metadata, and quotes for USD stocks.

    ``usd_stocks`` items are ``(issuer_index, symbol_record, spot_price, entity_id, industry)``.
    """
    anchor_dt = ctx.world.anchor
    anchor_day = anchor_dt.date()
    anchor_stamp = anchor_dt.astimezone(TORONTO).isoformat(timespec="microseconds")
    expiries = _expiry_dates(anchor_day, count=3)

    for issuer_idx, underlying, spot_dec, entity_id, industry in usd_stocks:
        underlying_sid = int(underlying["symbolId"])
        root = str(underlying["symbol"])
        description = str(underlying["description"])
        spot = float(spot_dec)
        strikes = _strikes(spot_dec)

        base_hash = int(stable_hash(ctx.world.seed, entity_id, root, industry, length=8), 16)
        base_iv = 0.24 + (base_hash % 201) / 1000.0
        chain_entries: list[Record] = []

        for expiry_idx, expiry_day in enumerate(expiries):
            expiry_iso = _expiry_stamp(expiry_day)
            years = max((expiry_day - anchor_day).days, 1) / 365.0
            strike_rows: list[Record] = []

            for strike_idx, strike in enumerate(strikes):
                base_opt_id = _OPTION_ID_BASE + issuer_idx * 1000 + expiry_idx * 100 + strike_idx * 2
                call_sid = base_opt_id
                put_sid = base_opt_id + 1
                strike_rows.append(
                    {
                        "strikePrice": strike,
                        "callSymbolId": call_sid,
                        "putSymbolId": put_sid,
                    }
                )

                moneyness = (strike - spot) / spot
                skew = 0.015 * expiry_idx - 0.12 * moneyness + 0.25 * moneyness**2
                iv = min(0.90, max(0.15, base_iv + skew))

                for opt_sid, is_call in ((call_sid, True), (put_sid, False)):
                    opt_ticker = _option_ticker(root, expiry_day, strike, is_call=is_call)
                    opt_type = "Call" if is_call else "Put"
                    pricing = _price_option(spot, strike, years, iv, is_call=is_call)
                    liquidity = _contract_liquidity(ctx.world.seed, opt_sid, strike_idx, expiry_idx)

                    ctx.store["option_symbols"].put(
                        {
                            "symbol": opt_ticker,
                            "symbolId": opt_sid,
                            "description": f"{description} {expiry_day.isoformat()} {strike:.2f} {opt_type}",
                            "securityType": "Option",
                            "listingExchange": OPRA,
                            "currency": USD,
                            "isTradable": True,
                            "isQuotable": True,
                            "hasOptions": False,
                            "optionType": opt_type,
                            "optionDurationType": "Monthly",
                            "optionRoot": root,
                            "optionExerciseType": "American",
                            "optionStrikePrice": strike,
                            "optionExpiryDate": expiry_iso,
                            "underlying": root,
                            "underlyingId": underlying_sid,
                            "multiplier": 100,
                        },
                        key="symbolId",
                    )

                    last_price = pricing["lastTradePrice"]
                    ctx.store["option_quotes"].put(
                        {
                            "underlying": root,
                            "underlyingId": underlying_sid,
                            "symbol": opt_ticker,
                            "symbolId": opt_sid,
                            "tier": "",
                            "bidPrice": pricing["bidPrice"],
                            "bidSize": liquidity["bidSize"],
                            "askPrice": pricing["askPrice"],
                            "askSize": liquidity["askSize"],
                            "lastTradePriceTrHrs": last_price,
                            "lastTradePrice": last_price,
                            "lastTradeSize": liquidity["lastTradeSize"],
                            "lastTradeTick": "Equal",
                            "lastTradeTime": anchor_stamp,
                            "quoteTime": anchor_stamp,
                            "volume": liquidity["volume"],
                            "openPrice": last_price,
                            "highPrice": last_price,
                            "lowPrice": last_price,
                            "VWAP": last_price,
                            "volatility": pricing["volatility"],
                            "delta": pricing["delta"],
                            "gamma": pricing["gamma"],
                            "theta": pricing["theta"],
                            "vega": pricing["vega"],
                            "rho": pricing["rho"],
                            "openInterest": liquidity["openInterest"],
                            "delay": 0,
                            "isHalted": False,
                        },
                        key="symbolId",
                    )

            chain_entries.append(
                {
                    "expiryDate": expiry_iso,
                    "description": "",
                    "listingExchange": OPRA,
                    "optionExerciseType": "American",
                    "chainPerRoot": [
                        {
                            "root": root,
                            "multiplier": 100,
                            "chainPerStrikePrice": strike_rows,
                        }
                    ],
                }
            )

        chain_record = {"symbolId": underlying_sid, "options": chain_entries}
        ctx.store["option_chains"].put(chain_record, key="symbolId")


def reprice_underlying_options(ctx: ProviderContext, underlying_id: int, spot: float, stamp: str) -> None:
    """Reprice seeded option quotes when their underlying stock moves via ``set_quote``."""
    chain = ctx.store["option_chains"].get(str(underlying_id))
    if not chain:
        return
    anchor_day = ctx.world.anchor.date()
    for expiry_block in chain["options"]:
        expiry_day = datetime.fromisoformat(expiry_block["expiryDate"]).date()
        years = max((expiry_day - anchor_day).days, 1) / 365.0
        for root_block in expiry_block["chainPerRoot"]:
            for strike_row in root_block["chainPerStrikePrice"]:
                strike = float(strike_row["strikePrice"])
                for key, is_call in (("callSymbolId", True), ("putSymbolId", False)):
                    quote = ctx.store["option_quotes"].get(str(strike_row[key]))
                    if not quote:
                        continue
                    iv = float(quote["volatility"]) / 100.0
                    pricing = _price_option(spot, strike, years, iv, is_call=is_call)
                    old_last = float(quote["lastTradePrice"])
                    new_last = pricing["lastTradePrice"]
                    tick = "Up" if new_last > old_last else "Down" if new_last < old_last else "Equal"
                    quote.update(
                        bidPrice=pricing["bidPrice"],
                        askPrice=pricing["askPrice"],
                        lastTradePrice=new_last,
                        lastTradePriceTrHrs=new_last,
                        lastTradeTime=stamp,
                        quoteTime=stamp,
                        highPrice=max(new_last, float(quote["highPrice"])),
                        lowPrice=min(new_last, float(quote["lowPrice"])),
                        lastTradeTick=tick,
                        delta=pricing["delta"],
                        gamma=pricing["gamma"],
                        theta=pricing["theta"],
                        vega=pricing["vega"],
                        rho=pricing["rho"],
                    )
