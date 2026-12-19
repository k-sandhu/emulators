"""Deterministic public Yahoo Finance chart and fundamentals timeseries emulator."""

from __future__ import annotations

import calendar
import math
import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request

from emulators.core.clock import utc
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

FX_CAD = Decimal("1.35")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

INTRADAY_MINUTES: dict[str, int] = {
    "1m": 1,
    "2m": 2,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "60m": 60,
    "90m": 90,
    "1h": 60,
}
DAILY_INTERVALS: tuple[str, ...] = ("1d", "5d", "1wk", "1mo", "3mo")
VALID_INTERVALS: tuple[str, ...] = (*INTRADAY_MINUTES, *DAILY_INTERVALS)
VALID_RANGES: tuple[str, ...] = (
    "1d",
    "5d",
    "1mo",
    "3mo",
    "6mo",
    "1y",
    "2y",
    "5y",
    "10y",
    "ytd",
    "max",
)
TIMESERIES_KEY_RE = re.compile(r"^(annual|quarterly|trailing)([A-Z][A-Za-z0-9]{1,80})$")
NON_MONETARY_METRICS: frozenset[str] = frozenset(
    {
        "BasicAverageShares",
        "DilutedAverageShares",
        "OrdinarySharesNumber",
        "ShareIssued",
        "PeRatio",
        "ForwardPeRatio",
        "PbRatio",
        "PsRatio",
        "EnterpriseValueEbitdaRatio",
        "PegRatio",
    }
)
BALANCE_OR_RATIO_METRICS: frozenset[str] = frozenset(
    {
        "TotalAssets",
        "CurrentAssets",
        "CashAndCashEquivalents",
        "CashCashEquivalentsAndShortTermInvestments",
        "TotalLiabilitiesNetMinorityInterest",
        "CurrentLiabilities",
        "TotalDebt",
        "CurrentDebt",
        "LongTermDebt",
        "NetDebt",
        "StockholdersEquity",
        "CommonStockEquity",
        "TotalEquityGrossMinorityInterest",
        "TangibleBookValue",
        "RetainedEarnings",
        "WorkingCapital",
        "InvestedCapital",
        "TotalCapitalization",
        "MarketCap",
        "EnterpriseValue",
        *NON_MONETARY_METRICS,
    }
)


def _chart_error(status: int, code: str, description: str) -> EmulatorError:
    return EmulatorError(
        status,
        {"chart": {"result": None, "error": {"code": code, "description": description}}},
    )


def _timeseries_error(status: int, code: str, description: str) -> EmulatorError:
    return EmulatorError(
        status,
        {"timeseries": {"result": None, "error": {"code": code, "description": description}}},
    )


def _anchor_weekday(ctx: ProviderContext) -> date:
    """Return the UTC world anchor date rolled back to a weekday (Mon-Fri)."""
    day = utc(ctx.world.anchor).date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _epoch_to_date(ts: int) -> date:
    clamped = max(0, min(ts, 4_102_444_800))
    return (EPOCH + timedelta(seconds=clamped)).date()


def _shift_months(day: date, months: int) -> date:
    total = day.year * 12 + (day.month - 1) - months
    year, month_zero = divmod(total, 12)
    month = month_zero + 1
    dom = min(day.day, calendar.monthrange(year, month)[1])
    return date(year, month, dom)


def _first_weekday_on_or_after(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def _session_bounds(day: date, tz_name: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    if tz_name == "Europe/London":
        return datetime(day.year, day.month, day.day, 8, tzinfo=tz), datetime(
            day.year, day.month, day.day, 16, 30, tzinfo=tz
        )
    open_hour = 8 if tz_name == "America/Chicago" else 9
    close_hour = 15 if tz_name == "America/Chicago" else 16
    start = datetime(day.year, day.month, day.day, open_hour, 30, tzinfo=tz)
    end = datetime(day.year, day.month, day.day, close_hour, 0, tzinfo=tz)
    return start, end


def _bar_ts(day: date, tz_name: str) -> int:
    start, _ = _session_bounds(day, tz_name)
    return int(start.timestamp())


def _parse_epoch(raw: str | None, name: str, *, timeseries: bool = False) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError("non-finite epoch")
        return int(val)
    except (ValueError, OverflowError) as exc:
        err = _timeseries_error if timeseries else _chart_error
        raise err(400, "Bad Request", f"Invalid {name} timestamp '{raw}'.") from exc


def _symbol_phase(symbol: str) -> float:
    return (int(stable_hash(symbol, "phase", length=6), 16) % 6283) / 1000.0


def _daily_bar(sec: Record, day: date, anchor_day: date) -> dict[str, Any]:
    """Generate one deterministic OHLCV bar independent of the requested query window."""
    symbol = sec["symbol"]
    is_index = sec["instrumentType"] == "INDEX"
    initial = float(Decimal(sec["initial"]))
    last = float(Decimal(sec["last"]))
    days_ago = max(0, (anchor_day - day).days)
    h = int(stable_hash(symbol, day.isoformat(), length=12), 16)

    if day == anchor_day:
        close = round(last, 2)
    else:
        phase = _symbol_phase(symbol)
        if is_index:
            s1 = math.sin(days_ago / 37.0 + phase)
            c1 = math.cos(days_ago / 11.0 + phase)
            wave = 1.0 + 0.16 * s1 + 0.08 * c1
            jitter = ((h % 301) - 150) / 10000.0
            close = round(max(9.0, initial * wave * (1.0 + jitter)), 2)
        else:
            years_ago = days_ago / 365.25
            trend = initial / (1.0 + 0.06 * years_ago)
            s1 = math.sin(days_ago / 45.0 + phase)
            c1 = math.cos(days_ago / 13.0 + phase)
            wave = 1.0 + 0.04 * s1 + 0.02 * c1
            jitter = ((h % 201) - 100) / 10000.0
            close = round(max(0.01, trend * wave * (1.0 + jitter)), 2)

    open_delta = (((h >> 8) % 141) - 70) / 10000.0
    opened = round(max(0.01, close * (1.0 + open_delta)), 2)
    spread_up = 0.002 + (((h >> 16) % 90) / 10000.0)
    spread_dn = 0.002 + (((h >> 24) % 90) / 10000.0)
    high = max(round(max(opened, close) * (1.0 + spread_up), 2), opened, close)
    low = min(round(max(0.01, min(opened, close) * (1.0 - spread_dn)), 2), opened, close)
    volume = 0 if is_index else 50_000 + ((h >> 32) % 450_000)

    return {
        "day": day,
        "ts": _bar_ts(day, sec["exchangeTimezoneName"]),
        "open": opened,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _corporate_events(
    sec: Record,
    first_day: date,
    anchor_day: date,
) -> tuple[list[tuple[date, float]], list[date]]:
    """Deterministic quarterly dividends and a historical 2:1 split for equities."""
    if sec["instrumentType"] != "EQUITY":
        return [], []
    initial = float(Decimal(sec["initial"]))
    div_amount = round(initial * 0.0045, 4)
    dividends: list[tuple[date, float]] = []
    for year in range(first_day.year, anchor_day.year + 1):
        for month in (3, 6, 9, 12):
            ex_day = _first_weekday_on_or_after(date(year, month, 15))
            if first_day <= ex_day < anchor_day:
                dividends.append((ex_day, div_amount))

    split_day = _first_weekday_on_or_after(date(anchor_day.year - 3, 6, 15))
    splits = [split_day] if first_day <= split_day < anchor_day else []
    return dividends, splits


def _adjclose_values(
    sec: Record,
    bars: list[dict[str, Any]],
    dividends: list[tuple[date, float]],
    anchor_day: date,
) -> list[float]:
    """Discount historical closes by subsequent dividend events; latest anchor bar is unadjusted."""
    if not bars or sec["instrumentType"] != "EQUITY":
        return [b["close"] for b in bars]

    div_factors: list[tuple[date, float]] = []
    for ex_day, amount in dividends:
        ref_close = _daily_bar(sec, ex_day, anchor_day)["close"]
        factor = max(0.5, 1.0 - amount / ref_close) if ref_close > 0 else 1.0
        div_factors.append((ex_day, factor))

    adjusted: list[float] = []
    for bar in bars:
        day = bar["day"]
        cum = 1.0
        for ex_day, factor in div_factors:
            if ex_day > day:
                cum *= factor
        adjusted.append(bar["close"] if cum == 1.0 else round(bar["close"] * cum, 4))
    return adjusted


def _range_start_day(range_key: str, anchor_day: date, first_trade_day: date) -> date:
    if range_key == "1d":
        return anchor_day
    if range_key == "5d":
        day = anchor_day
        seen = 1
        while seen < 5:
            day -= timedelta(days=1)
            if day.weekday() < 5:
                seen += 1
        return day
    month_map = {"1mo": 1, "3mo": 3, "6mo": 6, "1y": 12, "2y": 24, "5y": 60, "10y": 120}
    if range_key in month_map:
        return _shift_months(anchor_day, month_map[range_key])
    if range_key == "ytd":
        return date(anchor_day.year, 1, 1)
    return first_trade_day


def _weekdays_between(start_day: date, end_day: date) -> list[date]:
    days: list[date] = []
    cur = start_day
    while cur <= end_day:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _aggregate_bars(daily: list[dict[str, Any]], interval: str) -> list[dict[str, Any]]:
    if interval == "1d" or not daily:
        return daily
    groups: list[list[dict[str, Any]]] = []
    if interval == "5d":
        rem = len(daily) % 5
        idx = 0
        if rem:
            groups.append(daily[:rem])
            idx = rem
        while idx < len(daily):
            groups.append(daily[idx : idx + 5])
            idx += 5
    else:
        buckets: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for bar in daily:
            d: date = bar["day"]
            if interval == "1wk":
                iso = d.isocalendar()
                key = (iso.year, iso.week)
            elif interval == "1mo":
                key = (d.year, d.month)
            else:
                key = (d.year, (d.month - 1) // 3)
            buckets.setdefault(key, []).append(bar)
        groups = list(buckets.values())

    return [
        {
            "day": chunk[-1]["day"],
            "start_day": chunk[0]["day"],
            "end_day": chunk[-1]["day"],
            "ts": chunk[0]["ts"],
            "end_ts": chunk[-1]["ts"],
            "open": chunk[0]["open"],
            "high": max(b["high"] for b in chunk),
            "low": min(b["low"] for b in chunk),
            "close": chunk[-1]["close"],
            "volume": sum(b["volume"] for b in chunk),
        }
        for chunk in groups
    ]


def _intraday_bars(
    sec: Record,
    days: list[date],
    step_minutes: int,
    anchor_day: date,
) -> list[dict[str, Any]]:
    symbol = sec["symbol"]
    tz_name = sec["exchangeTimezoneName"]
    is_index = sec["instrumentType"] == "INDEX"
    bars: list[dict[str, Any]] = []

    for day in days:
        daily = _daily_bar(sec, day, anchor_day)
        session_start, session_end = _session_bounds(day, tz_name)
        session_minutes = int((session_end - session_start).total_seconds() // 60)
        slots = list(range(0, session_minutes, step_minutes))
        n_slots = len(slots)
        day_open = daily["open"]
        day_close = daily["close"]
        day_vol = daily["volume"]
        per_bar_vol = max(1, day_vol // n_slots) if not is_index else 0
        prev_close = day_open

        for idx, offset_min in enumerate(slots):
            bar_dt = session_start + timedelta(minutes=offset_min)
            ts = int(bar_dt.timestamp())
            frac = (idx + 1) / n_slots
            h = int(stable_hash(symbol, ts, length=8), 16)
            if idx == n_slots - 1:
                close = day_close
            else:
                interp = day_open + (day_close - day_open) * frac
                noise = (((h % 41) - 20) / 10000.0) * interp
                close = round(max(0.01, interp + noise), 2)
            opened = prev_close
            bump = 0.0005 + (((h >> 8) % 20) / 10000.0)
            high = max(round(max(opened, close) * (1.0 + bump), 2), opened, close)
            low = min(round(max(0.01, min(opened, close) * (1.0 - bump)), 2), opened, close)
            volume = 0 if is_index else per_bar_vol + ((h >> 16) % max(10, per_bar_vol // 4 + 1))
            bars.append(
                {
                    "day": day,
                    "ts": ts,
                    "open": opened,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                }
            )
            prev_close = close
    return bars


def _build_chart_response(
    ctx: ProviderContext,
    sec: Record,
    interval: str,
    range_param: str | None,
    period1: int | None,
    period2: int | None,
    events_param: str | None,
    include_adjusted_close: bool,
) -> Record:
    anchor_day = _anchor_weekday(ctx)
    first_trade_day = _first_weekday_on_or_after(_shift_months(anchor_day, 120))
    tz_name = sec["exchangeTimezoneName"]
    is_intraday = interval in INTRADAY_MINUTES
    default_range = "1d" if is_intraday else "1mo"

    if range_param and range_param not in VALID_RANGES:
        msg = f"Invalid input - range={range_param} is not supported."
        raise _chart_error(400, "Bad Request", msg)

    if period1 is not None or period2 is not None:
        _, anchor_close_dt = _session_bounds(anchor_day, tz_name)
        p2 = period2 if period2 is not None else int(anchor_close_dt.timestamp())
        if period1 is None:
            rkey = range_param or default_range
            default_start = _range_start_day(rkey, anchor_day, first_trade_day)
            p1 = _bar_ts(default_start, tz_name)
        else:
            p1 = period1
        if p1 > p2:
            raise _chart_error(400, "Bad Request", "Start date cannot be after end date.")
        start_day = max(first_trade_day, _epoch_to_date(p1) - timedelta(days=1))
        end_day = min(anchor_day, _epoch_to_date(p2) + timedelta(days=1))
        effective_range = range_param or ""
    else:
        effective_range = range_param or default_range
        start_day = max(first_trade_day, _range_start_day(effective_range, anchor_day, first_trade_day))
        end_day = anchor_day
        p1 = None
        p2 = None

    trading_days = _weekdays_between(start_day, end_day) if start_day <= end_day else []
    if is_intraday:
        max_days = 7 if interval == "1m" else 60
        if len(trading_days) > max_days:
            trading_days = trading_days[-max_days:]
        bars = _intraday_bars(sec, trading_days, INTRADAY_MINUTES[interval], anchor_day)
    else:
        daily = [_daily_bar(sec, d, anchor_day) for d in trading_days]
        bars = _aggregate_bars(daily, interval)

    if p1 is not None and p2 is not None:
        bars = [b for b in bars if p1 <= b["ts"] <= p2]

    anchor_bar = _daily_bar(sec, anchor_day, anchor_day)
    prev_day = anchor_day - timedelta(days=1)
    while prev_day.weekday() >= 5:
        prev_day -= timedelta(days=1)
    prev_bar = _daily_bar(sec, prev_day, anchor_day)

    year_days = _weekdays_between(max(first_trade_day, _shift_months(anchor_day, 12)), anchor_day)
    year_bars = [_daily_bar(sec, d, anchor_day) for d in year_days]
    fifty_two_high = max(b["high"] for b in year_bars) if year_bars else anchor_bar["high"]
    fifty_two_low = min(b["low"] for b in year_bars) if year_bars else anchor_bar["low"]

    session_start, session_end = _session_bounds(anchor_day, tz_name)
    tz_abbr = session_end.tzname() or "EST"
    gmtoffset = int((session_end.utcoffset() or timedelta(0)).total_seconds())
    reg_start = int(session_start.timestamp())
    reg_end = int(session_end.timestamp())

    chart_prev_close = prev_bar["close"]
    if bars:
        first_bar_day = bars[0].get("start_day", bars[0]["day"])
        first_bar_prev = first_bar_day - timedelta(days=1)
        while first_bar_prev.weekday() >= 5:
            first_bar_prev -= timedelta(days=1)
        chart_prev_close = _daily_bar(sec, first_bar_prev, anchor_day)["close"]

    meta: Record = {
        "currency": sec["currency"],
        "symbol": sec["symbol"],
        "exchangeName": sec["exchangeName"],
        "fullExchangeName": sec["fullExchangeName"],
        "instrumentType": sec["instrumentType"],
        "firstTradeDate": _bar_ts(first_trade_day, tz_name),
        "regularMarketTime": reg_end,
        "hasPrePostMarketData": False,
        "gmtoffset": gmtoffset,
        "timezone": tz_abbr,
        "exchangeTimezoneName": tz_name,
        "regularMarketPrice": anchor_bar["close"],
        "fiftyTwoWeekHigh": fifty_two_high,
        "fiftyTwoWeekLow": fifty_two_low,
        "regularMarketDayHigh": anchor_bar["high"],
        "regularMarketDayLow": anchor_bar["low"],
        "regularMarketVolume": anchor_bar["volume"],
        "longName": sec["longName"],
        "shortName": sec["shortName"],
        "chartPreviousClose": chart_prev_close,
        "previousClose": prev_bar["close"],
        "scale": 3,
        "priceHint": 2,
        "currentTradingPeriod": {
            "pre": {
                "timezone": tz_abbr,
                "start": reg_start - 19800,
                "end": reg_start,
                "gmtoffset": gmtoffset,
            },
            "regular": {
                "timezone": tz_abbr,
                "start": reg_start,
                "end": reg_end,
                "gmtoffset": gmtoffset,
            },
            "post": {
                "timezone": tz_abbr,
                "start": reg_end,
                "end": reg_end + 14400,
                "gmtoffset": gmtoffset,
            },
        },
        "dataGranularity": interval,
        "range": effective_range,
        "validRanges": list(VALID_RANGES),
    }

    dividends, splits = _corporate_events(sec, first_trade_day, anchor_day)
    indicators: Record = {
        "quote": [
            {
                "open": [b["open"] for b in bars],
                "high": [b["high"] for b in bars],
                "low": [b["low"] for b in bars],
                "close": [b["close"] for b in bars],
                "volume": [b["volume"] for b in bars],
            }
        ]
    }
    if not is_intraday and include_adjusted_close:
        indicators["adjclose"] = [{"adjclose": _adjclose_values(sec, bars, dividends, anchor_day)}]

    result: Record = {
        "meta": meta,
        "timestamp": [b["ts"] for b in bars],
        "indicators": indicators,
    }

    if events_param:
        wanted = {tok.strip().lower() for tok in re.split(r"[,|]", events_param) if tok.strip()}
        want_div = bool(wanted & {"div", "dividend", "dividends", "history"})
        want_split = bool(wanted & {"split", "splits", "history"})
        if bars:
            min_ts = bars[0]["ts"]
            max_ts = bars[-1].get("end_ts", bars[-1]["ts"])
            if p2 is not None:
                max_ts = min(max_ts, p2)
        else:
            min_ts, max_ts = 0, -1
        events_obj: Record = {}
        if want_div and dividends:
            div_map: Record = {}
            for ex_day, amount in dividends:
                ts = _bar_ts(ex_day, tz_name)
                if min_ts <= ts <= max_ts:
                    div_map[str(ts)] = {"amount": amount, "date": ts}
            if div_map:
                events_obj["dividends"] = div_map
        if want_split and splits:
            split_map: Record = {}
            for sp_day in splits:
                ts = _bar_ts(sp_day, tz_name)
                if min_ts <= ts <= max_ts:
                    split_map[str(ts)] = {
                        "date": ts,
                        "numerator": 2,
                        "denominator": 1,
                        "splitRatio": "2:1",
                    }
            if split_map:
                events_obj["splits"] = split_map
        if events_obj:
            result["events"] = events_obj

    return {"chart": {"result": [result], "error": None}}


def _fmt_number(value: float) -> str:
    abs_val = abs(value)
    if abs_val >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if abs_val >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs_val >= 1_000:
        return f"{value / 1_000:.2f}k"
    return f"{value:.2f}"


def _fundamental_value(sec: Record, metric: str, as_of: date, anchor_day: date, prefix: str) -> float:
    """Compute an accounting-coherent deterministic fundamental figure for one fiscal period."""
    base_rev = float(sec["annualRevenue"])
    base_price = float(Decimal(sec["initial"]))
    years_back = max(0, anchor_day.year - 1 - as_of.year)
    h = int(stable_hash(sec["symbol"], as_of.isoformat(), length=8), 16)
    growth_factor = 1.0 / (1.07**years_back)
    rev_jitter = 1.0 + (((h % 41) - 20) / 1000.0)
    rev = round(base_rev * growth_factor * rev_jitter, 2)

    cost_of_rev = round(rev * 0.58, 2)
    gross_profit = round(rev - cost_of_rev, 2)
    rd = round(rev * 0.06, 2)
    sga = round(rev * 0.18, 2)
    op_exp = round(rd + sga, 2)
    op_income = round(gross_profit - op_exp, 2)
    depreciation = round(rev * 0.04, 2)
    ebitda = round(op_income + depreciation, 2)
    interest_exp = round(rev * 0.015, 2)
    pretax = round(op_income - interest_exp, 2)
    tax = round(pretax * 0.24, 2)
    net_income = round(pretax - tax, 2)

    shares = max(100_000.0, round((net_income * 20.0) / max(base_price, 1.0)))
    diluted_shares = round(shares * 1.02)
    basic_eps = round(net_income / shares, 2)
    diluted_eps = round(net_income / diluted_shares, 2)

    cash = round(rev * 0.25, 2)
    current_assets = round(rev * 0.55, 2)
    total_assets = round(rev * 1.65, 2)
    current_liab = round(rev * 0.30, 2)
    current_debt = round(rev * 0.08, 2)
    long_term_debt = round(rev * 0.32, 2)
    total_debt = round(current_debt + long_term_debt, 2)
    net_debt = round(total_debt - cash, 2)
    total_liab = round(rev * 0.85, 2)
    equity = round(total_assets - total_liab, 2)
    retained = round(rev * 0.50, 2)
    working_cap = round(current_assets - current_liab, 2)
    invested_cap = round(total_debt + equity, 2)
    total_cap = round(long_term_debt + equity, 2)

    op_cf = round(net_income + depreciation + rev * 0.01, 2)
    capex = round(-rev * 0.05, 2)
    fcf = round(op_cf + capex, 2)
    div_paid = round(-shares * base_price * 0.018, 2)

    bar_close = _daily_bar(sec, min(as_of, anchor_day), anchor_day)["close"]
    market_cap = round(shares * bar_close, 2)
    ev = round(market_cap + total_debt - cash, 2)

    metrics: dict[str, float] = {
        "TotalRevenue": rev,
        "OperatingRevenue": rev,
        "CostOfRevenue": cost_of_rev,
        "GrossProfit": gross_profit,
        "ResearchAndDevelopment": rd,
        "SellingGeneralAndAdministration": sga,
        "OperatingExpense": op_exp,
        "OperatingIncome": op_income,
        "EBIT": op_income,
        "ReconciledDepreciation": depreciation,
        "DepreciationAndAmortization": depreciation,
        "EBITDA": ebitda,
        "NormalizedEBITDA": ebitda,
        "InterestExpense": interest_exp,
        "PretaxIncome": pretax,
        "TaxProvision": tax,
        "NetIncome": net_income,
        "NetIncomeCommonStockholders": net_income,
        "NetIncomeContinuousOperations": net_income,
        "NetIncomeFromContinuingOperationNetMinorityInterest": net_income,
        "BasicAverageShares": shares,
        "DilutedAverageShares": diluted_shares,
        "OrdinarySharesNumber": shares,
        "ShareIssued": shares,
        "BasicEPS": basic_eps,
        "DilutedEPS": diluted_eps,
        "CashAndCashEquivalents": cash,
        "CashCashEquivalentsAndShortTermInvestments": cash,
        "CurrentAssets": current_assets,
        "TotalAssets": total_assets,
        "CurrentLiabilities": current_liab,
        "CurrentDebt": current_debt,
        "LongTermDebt": long_term_debt,
        "TotalDebt": total_debt,
        "NetDebt": net_debt,
        "TotalLiabilitiesNetMinorityInterest": total_liab,
        "StockholdersEquity": equity,
        "CommonStockEquity": equity,
        "TotalEquityGrossMinorityInterest": equity,
        "TangibleBookValue": equity,
        "RetainedEarnings": retained,
        "WorkingCapital": working_cap,
        "InvestedCapital": invested_cap,
        "TotalCapitalization": total_cap,
        "OperatingCashFlow": op_cf,
        "CapitalExpenditure": capex,
        "FreeCashFlow": fcf,
        "CashDividendsPaid": div_paid,
        "MarketCap": market_cap,
        "EnterpriseValue": ev,
        "PeRatio": round(market_cap / max(net_income, 1.0), 2),
        "ForwardPeRatio": round(market_cap / max(net_income * 1.07, 1.0), 2),
        "PbRatio": round(market_cap / max(equity, 1.0), 2),
        "PsRatio": round(market_cap / max(rev, 1.0), 2),
        "EnterpriseValueEbitdaRatio": round(ev / max(ebitda, 1.0), 2),
    }
    if metric in metrics:
        value = metrics[metric]
    else:
        mh = int(stable_hash(sec["symbol"], metric, length=6), 16)
        value = round(rev * (0.02 + (mh % 180) / 1000.0), 2)

    if prefix == "quarterly" and metric not in BALANCE_OR_RATIO_METRICS:
        value = round(value / 4.0, 2)
    return value


def _fiscal_dates(prefix: str, anchor_day: date) -> list[date]:
    if prefix == "annual":
        return [
            date(year, 12, 31)
            for year in range(anchor_day.year - 10, anchor_day.year)
            if date(year, 12, 31) <= anchor_day
        ]
    dates: list[date] = []
    for year in range(anchor_day.year - 4, anchor_day.year + 1):
        for month, dom in ((3, 31), (6, 30), (9, 30), (12, 31)):
            d = date(year, month, dom)
            if d <= anchor_day:
                dates.append(d)
    return dates


def _build_timeseries_response(
    ctx: ProviderContext,
    sec: Record,
    raw_types: str,
    period1: int | None,
    period2: int | None,
) -> Record:
    keys = [tok.strip() for tok in raw_types.split(",") if tok.strip()]
    if not keys:
        raise _timeseries_error(400, "Bad Request", "Missing required query parameter 'type'.")

    parsed_keys: list[tuple[str, str, str]] = []
    for key in keys:
        match = TIMESERIES_KEY_RE.fullmatch(key)
        if not match:
            raise _timeseries_error(400, "Bad Request", f"Invalid timeseries type '{key}'.")
        parsed_keys.append((key, match.group(1), match.group(2)))

    anchor_day = _anchor_weekday(ctx)
    five_years_ago = _shift_months(anchor_day, 60)
    default_p1 = int(
        datetime(five_years_ago.year, five_years_ago.month, five_years_ago.day, tzinfo=UTC).timestamp()
    )
    default_p2 = int(
        datetime(anchor_day.year, anchor_day.month, anchor_day.day, 23, 59, 59, tzinfo=UTC).timestamp()
    )
    p1 = default_p1 if period1 is None else period1
    p2 = default_p2 if period2 is None else period2
    if p1 > p2:
        raise _timeseries_error(400, "Bad Request", "period1 must be less than or equal to period2.")

    symbol = sec["symbol"]
    is_equity = sec["instrumentType"] == "EQUITY"
    period_type_map = {"annual": "12M", "quarterly": "3M", "trailing": "TTM"}
    results: list[Record] = []

    for key, prefix, metric in parsed_keys:
        timestamps: list[int] = []
        series: list[Record] = []
        if is_equity:
            data_id = 20000 + (int(stable_hash(key, length=4), 16) % 9000)
            for as_of in _fiscal_dates(prefix, anchor_day):
                ts = int(datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC).timestamp())
                if ts < p1 or ts > p2:
                    continue
                val = _fundamental_value(sec, metric, as_of, anchor_day, prefix)
                entry: Record = {
                    "dataId": data_id,
                    "asOfDate": as_of.isoformat(),
                    "periodType": period_type_map[prefix],
                    "reportedValue": {"raw": val, "fmt": _fmt_number(val)},
                }
                if metric not in NON_MONETARY_METRICS:
                    entry["currencyCode"] = sec["currency"]
                timestamps.append(ts)
                series.append(entry)
        results.append(
            {
                "meta": {"symbol": [symbol], "type": [key]},
                "timestamp": timestamps,
                key: series,
            }
        )

    return {"timeseries": {"result": results, "error": None}}


class YahooFinance(Provider):
    name = "yahoofinance"
    title = "Yahoo Finance"
    hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
    default_port = 44173
    description = "Public read-only synthetic Yahoo Finance v8 chart and fundamentals timeseries API."
    credentials = {"auth": "none", "symbol": "HAG001"}

    def __init__(self) -> None:
        super().__init__()

        @self.action("set_price")
        def set_price(ctx: ProviderContext, payload: Record) -> Record:
            """Set the latest weekday closing price for one synthetic symbol."""
            symbol = str(payload.get("symbol", "")).strip().upper()
            sec = ctx.store["securities"].get(symbol)
            if not sec:
                raise _chart_error(404, "Not Found", f"Unknown symbol '{symbol}'.")
            try:
                value = Decimal(str(payload["price"]))
                if not value.is_finite() or not Decimal("0.01") <= value <= Decimal("1000000"):
                    raise ValueError
                sec["last"] = f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"
            except (ValueError, InvalidOperation, KeyError) as exc:
                raise _chart_error(400, "Bad Request", "Expected a positive numeric price.") from exc
            return {"symbol": sec["symbol"], "price": float(Decimal(sec["last"]))}

    def seed(self, ctx: ProviderContext) -> None:
        org_revenue = max(25_000_000, sum(c.annual_revenue for c in ctx.world.clients) // 10)
        issuers: list[tuple[str, str, int, int]] = [("HAG", ctx.world.org.name, 0, org_revenue)]
        for offset, client in enumerate(ctx.world.clients, 1):
            idx = int(client.id[1:]) if len(client.id) > 1 and client.id[1:].isdigit() else offset
            issuers.append((f"HAG{idx:03d}", client.name, idx, max(5_000_000, client.annual_revenue)))
        listings = (
            ("", "USD", "NYQ", "NYSE", "America/New_York", Decimal("1")),
            (".TO", "CAD", "TOR", "Toronto", "America/Toronto", FX_CAD),
            (".L", "USD", "LSE", "London Stock Exchange", "Europe/London", Decimal("1")),
        )
        for code, name, index, revenue_usd in issuers:
            base_usd = Decimal("100") + Decimal(index) * Decimal("2.50")
            for suffix, ccy, ex_code, ex_name, tz_name, fx in listings:
                amount = (base_usd * fx).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                ticker = code + suffix
                ctx.store["securities"].put(
                    {
                        "id": ticker,
                        "symbol": ticker,
                        "longName": name,
                        "shortName": name,
                        "currency": ccy,
                        "exchangeName": ex_code,
                        "fullExchangeName": ex_name,
                        "exchangeTimezoneName": tz_name,
                        "instrumentType": "EQUITY",
                        "initial": f"{amount:.2f}",
                        "last": f"{amount:.2f}",
                        "annualRevenue": int(Decimal(revenue_usd) * fx),
                        "index": index,
                    }
                )

        indices = (
            ("^VIX", "CBOE Volatility Index", Decimal("18.50")),
            ("^VIX3M", "CBOE 3-Month Volatility Index", Decimal("21.25")),
        )
        for ticker, name, level in indices:
            ctx.store["securities"].put(
                {
                    "id": ticker,
                    "symbol": ticker,
                    "longName": name,
                    "shortName": name,
                    "currency": "USD",
                    "exchangeName": "WCB",
                    "fullExchangeName": "Chicago Options",
                    "exchangeTimezoneName": "America/Chicago",
                    "instrumentType": "INDEX",
                    "initial": f"{level:.2f}",
                    "last": f"{level:.2f}",
                    "annualRevenue": 0,
                    "index": -1,
                }
            )

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"chart": {"result": None, "error": {"code": code, "description": message}}}

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Record:
        path = str((scope or {}).get("path", ""))
        if path.startswith("/ws/fundamentals-timeseries"):
            return {"timeseries": {"result": None, "error": {"code": code, "description": message}}}
        return self.error_body(status, code, message)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/v8/finance/chart/{symbol:path}")
        async def chart(symbol: str, request: Request) -> Record:
            q = request.query_params
            ticker = unquote(symbol).strip().upper()
            interval = q.get("interval", "1d").strip()
            if interval not in VALID_INTERVALS:
                msg = f"Invalid input - interval={interval} is not supported."
                raise _chart_error(400, "Bad Request", msg)
            period1 = _parse_epoch(q.get("period1"), "period1")
            period2 = _parse_epoch(q.get("period2"), "period2")
            sec = ctx.store["securities"].get(ticker)
            if not sec:
                raise _chart_error(404, "Not Found", "No data found, symbol may be delisted")
            include_adj = q.get("includeAdjustedClose", "true").lower() != "false"
            return _build_chart_response(
                ctx,
                sec,
                interval=interval,
                range_param=q.get("range"),
                period1=period1,
                period2=period2,
                events_param=q.get("events"),
                include_adjusted_close=include_adj,
            )

        @app.get("/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol:path}")
        async def fundamentals_timeseries(symbol: str, request: Request) -> Record:
            q = request.query_params
            ticker = unquote(symbol).strip().upper()
            period1 = _parse_epoch(q.get("period1"), "period1", timeseries=True)
            period2 = _parse_epoch(q.get("period2"), "period2", timeseries=True)
            sec = ctx.store["securities"].get(ticker)
            if not sec:
                raise _timeseries_error(404, "Not Found", f"No fundamentals data found for '{ticker}'.")
            return _build_timeseries_response(
                ctx,
                sec,
                raw_types=q.get("type", ""),
                period1=period1,
                period2=period2,
            )


PROVIDER = YahooFinance()
