"""Public read-only Binance Spot and Deribit options market data emulators."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.clock import utc
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

BINANCE_HOSTS = ("api.binance.com", "data-api.binance.vision")
DERIBIT_HOST = "www.deribit.com"
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
DAY_MS = 86_400_000
TRADE_STEP_MS = 5_000
EXPIRY_OFFSETS = (17, 70)
CARRY_RATE = 0.04
VALID_DERIBIT_KINDS = ("future", "option", "spot", "future_combo", "option_combo")
INTERVAL_MS: dict[str, int] = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": DAY_MS,
    "3d": 3 * DAY_MS,
    "1w": 7 * DAY_MS,
}
CRYPTO_SPEC: dict[str, dict[str, Any]] = {
    "BTC": {
        "name": "Bitcoin",
        "base": Decimal("68000.00"),
        "spread_mod": 4000,
        "strike_step": 1000,
        "strike_offsets": (-10000, -5000, 0, 5000, 10000),
        "tick_size": Decimal("0.0001"),
        "min_trade_amount": 0.1,
        "base_iv": 52.0,
        "qty_step": "0.00001000",
    },
    "ETH": {
        "name": "Ethereum",
        "base": Decimal("3100.00"),
        "spread_mod": 400,
        "strike_step": 100,
        "strike_offsets": (-500, -200, 0, 200, 500),
        "tick_size": Decimal("0.0005"),
        "min_trade_amount": 1.0,
        "base_iv": 62.0,
        "qty_step": "0.00010000",
    },
}


def _anchor_day(ctx: ProviderContext) -> date:
    return utc(ctx.world.anchor).date()


def _quote_time_us(ctx: ProviderContext) -> int:
    """Opt into clocked snapshots for collectors enforcing a 60-second freshness check."""
    if ctx.setting("LIVE_QUOTES") == "1":
        return int(ctx.clock.timestamp() * 1_000_000)
    return _deribit_snapshot_ms(_anchor_day(ctx)) * 1000


def _anchor_open_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def _deribit_snapshot_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 8, 0, 0, tzinfo=UTC).timestamp() * 1000)


def _expiry_code(day: date) -> str:
    return f"{day.day}{MONTHS[day.month - 1]}{day.year % 100:02d}"


def _fmt8(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.00000001'), rounding=ROUND_HALF_UP):.8f}"


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _round_tick(value: float, tick: Decimal) -> Decimal:
    steps = (Decimal(str(value)) / tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return steps * tick


def _black76_inverse(forward: float, strike: float, t_years: float, iv_pct: float, is_call: bool) -> float:
    sigma = iv_pct / 100.0
    vol_sqrt_t = sigma * math.sqrt(t_years)
    d1 = (math.log(forward / strike) + 0.5 * sigma * sigma * t_years) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    if is_call:
        return max(0.0, _norm_cdf(d1) - (strike / forward) * _norm_cdf(d2))
    return max(0.0, (strike / forward) * _norm_cdf(-d2) - _norm_cdf(-d1))


def _binance_error(status: int, code: int, msg: str) -> EmulatorError:
    return EmulatorError(status, {"code": code, "msg": msg})


def _deribit_envelope(result: Any, snapshot_us: int, req_id: Any = None) -> Record:
    body: Record = {"jsonrpc": "2.0"}
    if req_id is not None:
        body["id"] = req_id
    body.update(
        {
            "result": result,
            "usIn": snapshot_us,
            "usOut": snapshot_us + 250,
            "usDiff": 250,
            "testnet": False,
        }
    )
    return body


def _deribit_error(
    status: int, code: int, message: str, snapshot_us: int, data: Record | None = None
) -> EmulatorError:
    err: Record = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return EmulatorError(
        status,
        {
            "jsonrpc": "2.0",
            "error": err,
            "usIn": snapshot_us,
            "usOut": snapshot_us + 250,
            "usDiff": 250,
            "testnet": False,
        },
    )


def _parse_int(
    raw: str | None, name: str, *, default: int | None = None, min_val: int | None = None
) -> int | None:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise _binance_error(400, -1100, f"Illegal characters found in parameter '{name}'.") from exc
    if min_val is not None and value < min_val:
        raise _binance_error(400, -1100, f"Parameter '{name}' must be >= {min_val}.")
    return value


def _parse_limit(raw: str | None) -> int:
    value = _parse_int(raw, "limit", default=500, min_val=1)
    return min(value if value is not None else 500, 1000)


def _parse_bool(raw: str | None, default: bool) -> bool | None:
    if raw is None or raw == "":
        return default
    lowered = raw.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return None


def _parse_str_list(raw: str, name: str) -> list[str]:
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise _binance_error(400, -1100, f"Parameter '{name}' is malformed JSON.") from exc
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise _binance_error(400, -1100, f"Parameter '{name}' must be a JSON array of strings.")
        return parsed
    return [raw]


def _symbol_wire(rec: Record, *, show_permission_sets: bool) -> Record:
    entry: Record = {
        "symbol": rec["id"],
        "status": "TRADING",
        "baseAsset": rec["baseAsset"],
        "baseAssetPrecision": 8,
        "quoteAsset": rec["quoteAsset"],
        "quotePrecision": 8,
        "quoteAssetPrecision": 8,
        "baseCommissionPrecision": 8,
        "quoteCommissionPrecision": 8,
        "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET", "STOP_LOSS_LIMIT", "TAKE_PROFIT_LIMIT"],
        "icebergAllowed": True,
        "ocoAllowed": True,
        "otoAllowed": True,
        "quoteOrderQtyMarketAllowed": True,
        "allowTrailingStop": True,
        "cancelReplaceAllowed": True,
        "isSpotTradingAllowed": True,
        "isMarginTradingAllowed": False,
        "filters": [
            {
                "filterType": "PRICE_FILTER",
                "minPrice": "0.01000000",
                "maxPrice": "1000000.00000000",
                "tickSize": "0.01000000",
            },
            {
                "filterType": "LOT_SIZE",
                "minQty": rec["qtyStep"],
                "maxQty": "9000000.00000000",
                "stepSize": rec["qtyStep"],
            },
            {
                "filterType": "NOTIONAL",
                "minNotional": "5.00000000",
                "applyMinToMarket": True,
                "maxNotional": "9000000.00000000",
                "applyMaxToMarket": False,
                "avgPriceMins": 5,
            },
        ],
        "permissions": ["SPOT"],
        "defaultSelfTradePreventionMode": "EXPIRE_MAKER",
        "allowedSelfTradePreventionModes": ["EXPIRE_TAKER", "EXPIRE_MAKER", "EXPIRE_BOTH"],
    }
    if show_permission_sets:
        entry["permissionSets"] = [["SPOT"]]
    return entry


def _bar_close(
    symbol: str, base_price: Decimal, last_price: Decimal, open_ms: int, anchor_open_ms: int
) -> Decimal:
    if open_ms == anchor_open_ms:
        return last_price
    days_delta = (open_ms - anchor_open_ms) / float(DAY_MS)
    wave = math.sin(days_delta / 19.0) * 0.045 + math.cos(days_delta / 47.0) * 0.035
    digest = int(stable_hash(symbol, open_ms, length=6), 16)
    jitter = ((digest % 301) - 150) / 10000.0
    factor = Decimal(f"{max(0.25, 1.0 + wave + jitter):.6f}")
    return (base_price * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _build_kline(sec: Record, open_ms: int, interval_ms: int, anchor_open_ms: int) -> list[Any]:
    symbol = sec["id"]
    base_price = Decimal(sec["initial"])
    last_price = Decimal(sec["last"])
    open_p = _bar_close(symbol, base_price, last_price, open_ms - interval_ms, anchor_open_ms)
    close_p = _bar_close(symbol, base_price, last_price, open_ms, anchor_open_ms)
    digest = int(stable_hash(symbol, open_ms, interval_ms, length=8), 16)
    hi_pad = Decimal(f"{1.0 + (20 + (digest % 130)) / 10000.0:.6f}")
    lo_pad = Decimal(f"{1.0 - (20 + ((digest >> 8) % 130)) / 10000.0:.6f}")
    high_p = (max(open_p, close_p) * hi_pad).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    low_p = max(
        Decimal("0.01"), (min(open_p, close_p) * lo_pad).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )
    scale = Decimal(interval_ms) / Decimal(DAY_MS)
    if symbol == "BTCUSDT":
        base_vol = Decimal("500")
    elif symbol == "ETHUSDT":
        base_vol = Decimal("4000")
    else:
        base_vol = Decimal("12000")
    vol_mult = Decimal(f"{0.6 + ((digest >> 16) % 80) / 100.0:.2f}")
    vol = max(Decimal("0.000100"), (base_vol * scale * vol_mult).quantize(Decimal("0.000001")))
    mid_p = (open_p + close_p) / Decimal(2)
    quote_vol = (vol * mid_p).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
    taker_ratio = Decimal(f"{0.42 + ((digest >> 24) % 16) / 100.0:.2f}")
    taker_base = (vol * taker_ratio).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    taker_quote = (taker_base * mid_p).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
    trades = max(1, int((1500 + (digest % 5000)) * float(scale)))
    return [
        open_ms,
        _fmt8(open_p),
        _fmt8(high_p),
        _fmt8(low_p),
        _fmt8(close_p),
        _fmt8(vol),
        open_ms + interval_ms - 1,
        _fmt8(quote_vol),
        trades,
        _fmt8(taker_base),
        _fmt8(taker_quote),
        "0",
    ]


def _build_agg_trade(
    sec: Record, slot: int, anchor_slot: int, base_agg_id: int, anchor_open_ms: int
) -> Record:
    symbol = sec["id"]
    ts_ms = slot * TRADE_STEP_MS
    agg_id = base_agg_id + (slot - anchor_slot)
    day_open_ms = (ts_ms // DAY_MS) * DAY_MS
    ref_p = _bar_close(symbol, Decimal(sec["initial"]), Decimal(sec["last"]), day_open_ms, anchor_open_ms)
    digest = int(stable_hash(symbol, ts_ms, length=8), 16)
    offset = Decimal(f"{((digest % 41) - 20) / 10000.0:.6f}")
    price = max(
        Decimal("0.01"), (ref_p * (Decimal(1) + offset)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )
    if symbol == "BTCUSDT":
        qty_base = Decimal("0.05")
    elif symbol == "ETHUSDT":
        qty_base = Decimal("0.8")
    else:
        qty_base = Decimal("5.0")
    qty_mult = Decimal(f"{0.2 + ((digest >> 8) % 300) / 100.0:.2f}")
    qty = (qty_base * qty_mult).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    first_id = agg_id * 3
    return {
        "a": agg_id,
        "p": _fmt8(price),
        "q": _fmt8(qty),
        "f": first_id,
        "l": first_id + (digest % 4),
        "T": ts_ms,
        "m": bool((digest >> 16) & 1),
        "M": True,
    }


def _reprice_deribit_books(ctx: ProviderContext, coin: str, spot_price: Decimal, day: date) -> None:
    """Recompute Deribit index and matched call/put inverse option book rows."""
    cfg = CRYPTO_SPEC[coin]
    tick: Decimal = cfg["tick_size"]
    snapshot_ms = _deribit_snapshot_ms(day)
    spot_f = float(spot_price)
    index_name = f"{coin.lower()}_usd"
    ctx.store["indexes"].put(
        {
            "id": index_name,
            "currency": coin,
            "index_price": spot_f,
            "estimated_delivery_price": spot_f,
        }
    )
    world_iv_shift = (int(stable_hash(ctx.world.seed, coin, "iv", length=4), 16) % 40) / 10.0
    for inst in ctx.store["instruments"].where(base_currency=coin):
        name = inst["instrument_name"]
        strike = float(inst["strike"])
        t_days = max(1.0, (inst["expiration_timestamp"] - snapshot_ms) / float(DAY_MS))
        t_years = t_days / 365.0
        forward = round(spot_f * (1.0 + CARRY_RATE * t_years), 2)
        term_bump = 0.0 if t_days <= 30.0 else 4.0
        moneyness = math.log(strike / forward)
        mark_iv = round(cfg["base_iv"] + world_iv_shift + term_bump + 18.0 * moneyness * moneyness, 2)
        theo = _black76_inverse(forward, strike, t_years, mark_iv, inst["option_type"] == "call")
        mark_d = max(tick * 2, _round_tick(theo, tick))
        bid_d = max(tick, min(mark_d - tick, _round_tick(float(mark_d) * 0.985, tick)))
        ask_d = max(mark_d + tick, _round_tick(float(mark_d) * 1.015, tick))
        mid_d = (bid_d + ask_d) / Decimal(2)
        mark_price = float(mark_d)
        bid_price = float(bid_d)
        ask_price = float(ask_d)
        mid_price = float(mid_d)
        digest = int(stable_hash(name, day.isoformat(), length=8), 16)
        weight = max(0.35, 1.0 - abs(moneyness) * 2.5)
        volume = round((10.0 + (digest % 190)) * weight, 1)
        open_interest = round(volume * (2.5 + ((digest >> 8) % 45) / 10.0), 1)
        expiry_day = datetime.fromtimestamp(inst["expiration_timestamp"] / 1000, tz=UTC).date()
        ctx.store["book_summaries"].put(
            {
                "id": name,
                "instrument_name": name,
                "base_currency": coin,
                "quote_currency": coin,
                "kind": "option",
                "underlying_index": f"SYN.{coin}-{_expiry_code(expiry_day)}",
                "underlying_price": forward,
                "estimated_delivery_price": spot_f,
                "creation_timestamp": snapshot_ms,
                "bid_price": bid_price,
                "ask_price": ask_price,
                "mid_price": mid_price,
                "mark_price": mark_price,
                "last": mark_price,
                "mark_iv": mark_iv,
                "interest_rate": 0.0,
                "volume": volume,
                "volume_usd": round(volume * forward, 2),
                "open_interest": open_interest,
                "high": ask_price,
                "low": bid_price,
                "price_change": 0.0,
            }
        )


def _strip_internal(row: Record, *extra_keys: str) -> Record:
    skip = {"id", *extra_keys}
    return {k: v for k, v in row.items() if k not in skip}


class CryptoMarkets(Provider):
    name = "cryptomarkets"
    title = "Crypto Markets (Binance Spot & Deribit Options)"
    hosts = (*BINANCE_HOSTS, DERIBIT_HOST)
    default_port = 44177
    description = (
        "Public read-only Binance Spot market data (exchangeInfo, klines, aggTrades) "
        "and Deribit inverse BTC/ETH option specs, book summaries, and index prices."
    )
    credentials: dict[str, Any] = {}

    def __init__(self) -> None:
        super().__init__()

        @self.action("set_price")
        def set_price(ctx: ProviderContext, payload: Record) -> Record:
            """Update one spot symbol's latest price and reprice matching Deribit books."""
            raw_symbol = str(payload.get("symbol", "")).upper()
            sec = ctx.store["symbols"].get(raw_symbol)
            if not sec and raw_symbol:
                sec = ctx.store["symbols"].get(raw_symbol + "USDT")
            if not sec:
                raise _binance_error(404, -1121, "Invalid symbol.")
            try:
                value = Decimal(str(payload["price"]))
                if not value.is_finite() or not Decimal("0.01") <= value <= Decimal("1000000"):
                    raise ValueError
            except (ValueError, InvalidOperation, KeyError) as exc:
                raise _binance_error(400, -1100, "Expected a finite positive price.") from exc
            quantized = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            sec["last"] = str(quantized)
            if sec["baseAsset"] in CRYPTO_SPEC:
                _reprice_deribit_books(ctx, sec["baseAsset"], quantized, _anchor_day(ctx))
            return {"symbol": sec["id"], "price": _fmt8(quantized)}

    def error_body(self, status: int, code: str, message: str) -> Record:
        bcode = {400: -1100, 404: -1121, 429: -1003}.get(status, -1000)
        return {"code": bcode, "msg": message}

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Record:
        path = (scope or {}).get("path", "")
        if path.startswith("/api/v2/"):
            rpc_code = {400: -32602, 404: -32601, 429: 10028}.get(status, -32603)
            return {
                "jsonrpc": "2.0",
                "error": {"code": rpc_code, "message": message},
                "testnet": False,
            }
        return self.error_body(status, code, message)

    def seed(self, ctx: ProviderContext) -> None:
        day = _anchor_day(ctx)
        snapshot_ms = _deribit_snapshot_ms(day)
        created_ms = snapshot_ms - 30 * DAY_MS
        ctx.store.meta["anchor_day"] = day.isoformat()

        crypto_prices: dict[str, Decimal] = {}
        for coin, cfg in CRYPTO_SPEC.items():
            seed_hash = int(stable_hash(ctx.world.seed, ctx.world.org.slug, coin, length=4), 16)
            offset = seed_hash % cfg["spread_mod"]
            price = (cfg["base"] + Decimal(offset)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            crypto_prices[coin] = price
            ctx.store["symbols"].put(
                {
                    "id": f"{coin}USDT",
                    "symbol": f"{coin}USDT",
                    "ticker": coin,
                    "name": cfg["name"],
                    "baseAsset": coin,
                    "quoteAsset": "USDT",
                    "initial": str(price),
                    "last": str(price),
                    "qtyStep": cfg["qty_step"],
                }
            )

        issuers = [
            ("HAG", ctx.world.org.name, 0),
            *((f"HAG{i:03d}", client.name, i) for i, client in enumerate(ctx.world.clients, 1)),
        ]
        for ticker, name, index in issuers:
            amount = (Decimal("100") + Decimal("2.50") * index).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            ctx.store["symbols"].put(
                {
                    "id": f"{ticker}USDT",
                    "symbol": f"{ticker}USDT",
                    "ticker": ticker,
                    "name": name,
                    "baseAsset": ticker,
                    "quoteAsset": "USDT",
                    "initial": str(amount),
                    "last": str(amount),
                    "qtyStep": "0.01000000",
                }
            )

        inst_seq = 100000
        for coin, cfg in CRYPTO_SPEC.items():
            spot = crypto_prices[coin]
            step = int(cfg["strike_step"])
            atm = max(step, round(float(spot) / step) * step)
            for days_ahead in EXPIRY_OFFSETS:
                expiry_day = day + timedelta(days=days_ahead)
                expiry_ms = snapshot_ms + days_ahead * DAY_MS
                code = _expiry_code(expiry_day)
                for strike_offset in cfg["strike_offsets"]:
                    strike = max(step, atm + int(strike_offset))
                    for option_type, suffix in (("call", "C"), ("put", "P")):
                        inst_seq += 1
                        inst_name = f"{coin}-{code}-{strike}-{suffix}"
                        ctx.store["instruments"].put(
                            {
                                "id": inst_name,
                                "instrument_name": inst_name,
                                "instrument_id": inst_seq,
                                "base_currency": coin,
                                "quote_currency": coin,
                                "settlement_currency": coin,
                                "counter_currency": "USD",
                                "settlement_period": "month",
                                "kind": "option",
                                "instrument_type": "reversed",
                                "option_type": option_type,
                                "strike": float(strike),
                                "contract_size": 1,
                                "min_trade_amount": cfg["min_trade_amount"],
                                "tick_size": float(cfg["tick_size"]),
                                "price_index": f"{coin.lower()}_usd",
                                "creation_timestamp": created_ms,
                                "expiration_timestamp": expiry_ms,
                                "is_active": True,
                                "state": "open",
                                "rfq": False,
                                "maker_commission": 0.0003,
                                "taker_commission": 0.0003,
                                "block_trade_commission": 0.0003,
                            }
                        )
            _reprice_deribit_books(ctx, coin, spot, day)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/api/v3/exchangeInfo")
        async def binance_exchange_info(request: Request) -> Record:
            q = request.query_params
            day = _anchor_day(ctx)
            symbol_arg = q.get("symbol")
            symbols_arg = q.get("symbols")
            if symbol_arg and symbols_arg:
                raise _binance_error(400, -1128, "Combination of optional parameters invalid.")

            show_sets = _parse_bool(q.get("showPermissionSets"), True)
            if show_sets is None:
                raise _binance_error(400, -1100, "Illegal value for 'showPermissionSets'.")

            perm_raw = q.get("permissions")
            perms = [p.upper() for p in _parse_str_list(perm_raw, "permissions")] if perm_raw else None

            if symbol_arg:
                rec = ctx.store["symbols"].get(symbol_arg.upper())
                if not rec:
                    raise _binance_error(400, -1121, "Invalid symbol.")
                records = [rec]
            elif symbols_arg:
                wanted = [s.upper() for s in _parse_str_list(symbols_arg, "symbols")]
                records = []
                for sym in wanted:
                    rec = ctx.store["symbols"].get(sym)
                    if not rec:
                        raise _binance_error(400, -1121, "Invalid symbol.")
                    records.append(rec)
            else:
                records = ctx.store["symbols"].values()

            if perms is not None and "SPOT" not in perms:
                records = []

            return {
                "timezone": "UTC",
                "serverTime": _deribit_snapshot_ms(day),
                "rateLimits": [
                    {
                        "rateLimitType": "REQUEST_WEIGHT",
                        "interval": "MINUTE",
                        "intervalNum": 1,
                        "limit": 6000,
                    },
                    {
                        "rateLimitType": "ORDERS",
                        "interval": "SECOND",
                        "intervalNum": 10,
                        "limit": 100,
                    },
                ],
                "exchangeFilters": [],
                "symbols": [_symbol_wire(r, show_permission_sets=show_sets) for r in records],
            }

        @app.get("/api/v3/klines")
        async def binance_klines(request: Request) -> list[list[Any]]:
            q = request.query_params
            symbol = (q.get("symbol") or "").upper()
            if not symbol:
                raise _binance_error(400, -1102, "Mandatory parameter 'symbol' was not sent.")
            sec = ctx.store["symbols"].get(symbol)
            if not sec:
                raise _binance_error(400, -1121, "Invalid symbol.")

            interval = q.get("interval") or ""
            if not interval:
                raise _binance_error(400, -1102, "Mandatory parameter 'interval' was not sent.")
            interval_ms = INTERVAL_MS.get(interval)
            if interval_ms is None:
                raise _binance_error(400, -1120, "Invalid interval.")

            limit = _parse_limit(q.get("limit"))
            start_time = _parse_int(q.get("startTime"), "startTime")
            end_time = _parse_int(q.get("endTime"), "endTime")
            if start_time is not None and end_time is not None and start_time > end_time:
                raise _binance_error(400, -1100, "startTime must be less than or equal to endTime.")

            anchor_open_ms = _anchor_open_ms(_anchor_day(ctx))
            upper_ms = min(end_time, anchor_open_ms) if end_time is not None else anchor_open_ms
            end_open_ms = (upper_ms // interval_ms) * interval_ms
            if end_open_ms < 0:
                return []

            if start_time is not None:
                first_open_ms = ((start_time + interval_ms - 1) // interval_ms) * interval_ms
                if first_open_ms > end_open_ms:
                    return []
                count = min(limit, ((end_open_ms - first_open_ms) // interval_ms) + 1)
                opens = [first_open_ms + i * interval_ms for i in range(count)]
            else:
                first_open_ms = max(0, end_open_ms - (limit - 1) * interval_ms)
                count = ((end_open_ms - first_open_ms) // interval_ms) + 1
                opens = [first_open_ms + i * interval_ms for i in range(count)]

            return [_build_kline(sec, open_ms, interval_ms, anchor_open_ms) for open_ms in opens]

        @app.get("/api/v3/aggTrades")
        async def binance_agg_trades(request: Request) -> list[Record]:
            q = request.query_params
            symbol = (q.get("symbol") or "").upper()
            if not symbol:
                raise _binance_error(400, -1102, "Mandatory parameter 'symbol' was not sent.")
            sec = ctx.store["symbols"].get(symbol)
            if not sec:
                raise _binance_error(400, -1121, "Invalid symbol.")

            limit = _parse_limit(q.get("limit"))
            from_id = _parse_int(q.get("fromId"), "fromId", min_val=0)
            start_time = _parse_int(q.get("startTime"), "startTime")
            end_time = _parse_int(q.get("endTime"), "endTime")
            if from_id is not None and (start_time is not None or end_time is not None):
                raise _binance_error(400, -1128, "Combination of optional parameters invalid.")
            if start_time is not None and end_time is not None and start_time > end_time:
                raise _binance_error(400, -1100, "startTime must be less than or equal to endTime.")

            anchor_open_ms = _anchor_open_ms(_anchor_day(ctx))
            anchor_trade_ms = min(int(ctx.clock.timestamp() * 1000), anchor_open_ms + DAY_MS - TRADE_STEP_MS)
            anchor_slot = anchor_open_ms // TRADE_STEP_MS
            max_slot = anchor_trade_ms // TRADE_STEP_MS
            base_agg_id = 100_000_000 + int(stable_hash(symbol, length=5), 16)

            if from_id is not None:
                start_slot = max(0, anchor_slot + (from_id - base_agg_id))
                if start_slot > max_slot:
                    return []
                end_slot = min(max_slot, start_slot + limit - 1)
            elif start_time is not None or end_time is not None:
                upper_ms = min(end_time, anchor_trade_ms) if end_time is not None else anchor_trade_ms
                end_slot = upper_ms // TRADE_STEP_MS
                if end_slot < 0:
                    return []
                if start_time is not None:
                    start_slot = max(0, (start_time + TRADE_STEP_MS - 1) // TRADE_STEP_MS)
                    if start_slot > end_slot:
                        return []
                    end_slot = min(end_slot, start_slot + limit - 1)
                else:
                    start_slot = max(0, end_slot - limit + 1)
            else:
                end_slot = max_slot
                start_slot = max(0, end_slot - limit + 1)

            return [
                _build_agg_trade(sec, slot, anchor_slot, base_agg_id, anchor_open_ms)
                for slot in range(start_slot, end_slot + 1)
            ]

        @app.get("/api/v2/public/get_instruments")
        async def deribit_get_instruments(request: Request) -> Record:
            q = request.query_params
            snapshot_us = _quote_time_us(ctx)
            currency = (q.get("currency") or "").upper()
            if currency not in ("BTC", "ETH", "ANY"):
                raise _deribit_error(
                    400, -32602, "Invalid params", snapshot_us, {"param": "currency", "reason": "invalid"}
                )
            kind = q.get("kind")
            if kind is not None and kind not in VALID_DERIBIT_KINDS:
                raise _deribit_error(
                    400, -32602, "Invalid params", snapshot_us, {"param": "kind", "reason": "invalid"}
                )
            expired = _parse_bool(q.get("expired"), False)
            if expired is None:
                raise _deribit_error(
                    400, -32602, "Invalid params", snapshot_us, {"param": "expired", "reason": "invalid"}
                )

            if expired or (kind is not None and kind != "option"):
                rows: list[Record] = []
            elif currency == "ANY":
                rows = [_strip_internal(r) for r in ctx.store["instruments"]]
            else:
                rows = [_strip_internal(r) for r in ctx.store["instruments"].where(base_currency=currency)]
            return _deribit_envelope(rows, snapshot_us, q.get("id"))

        @app.get("/api/v2/public/get_book_summary_by_currency")
        async def deribit_get_book_summary_by_currency(request: Request) -> Record:
            q = request.query_params
            snapshot_us = _quote_time_us(ctx)
            currency = (q.get("currency") or "").upper()
            if currency not in ("BTC", "ETH"):
                raise _deribit_error(
                    400, -32602, "Invalid params", snapshot_us, {"param": "currency", "reason": "invalid"}
                )
            kind = q.get("kind")
            if kind is not None and kind not in VALID_DERIBIT_KINDS:
                raise _deribit_error(
                    400, -32602, "Invalid params", snapshot_us, {"param": "kind", "reason": "invalid"}
                )
            if kind is not None and kind != "option":
                rows: list[Record] = []
            else:
                rows = [
                    {**_strip_internal(r, "kind"), "creation_timestamp": snapshot_us // 1000}
                    for r in ctx.store["book_summaries"].where(base_currency=currency)
                ]
            return _deribit_envelope(rows, snapshot_us, q.get("id"))

        @app.get("/api/v2/public/get_index_price")
        async def deribit_get_index_price(request: Request) -> Record:
            q = request.query_params
            snapshot_us = _quote_time_us(ctx)
            index_name = (q.get("index_name") or "").lower()
            entry = ctx.store["indexes"].get(index_name)
            if not entry:
                raise _deribit_error(
                    400, -32602, "Invalid params", snapshot_us, {"param": "index_name", "reason": "invalid"}
                )
            result = {
                "estimated_delivery_price": entry["estimated_delivery_price"],
                "index_price": entry["index_price"],
            }
            return _deribit_envelope(result, snapshot_us, q.get("id"))


PROVIDER = CryptoMarkets()
