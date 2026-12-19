"""Synthetic US equity market data in the Nasdaq API and Nasdaq Trader directory dialects."""

from __future__ import annotations

import calendar
import math
from datetime import UTC, date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

OPTION_HEADERS: dict[str, str] = {
    "expiryDate": "Exp. Date",
    "c_Last": "Last",
    "c_Change": "Change",
    "c_Bid": "Bid",
    "c_Ask": "Ask",
    "c_Volume": "Volume",
    "c_Openinterest": "Open Int.",
    "strike": "Strike",
    "p_Last": "Last",
    "p_Change": "Change",
    "p_Bid": "Bid",
    "p_Ask": "Ask",
    "p_Volume": "Volume",
    "p_Openinterest": "Open Int.",
}

SHORT_INTEREST_HEADERS: dict[str, str] = {
    "settlementDate": "SETTLEMENT DATE",
    "interest": "SHORT INTEREST",
    "avgDailyShareVolume": "AVG. DAILY SHARE VOLUME",
    "daysToCover": "DAYS TO COVER",
}

EARNINGS_HEADERS: dict[str, str] = {
    "symbol": "Symbol",
    "name": "Company Name",
    "lastYearRptDt": "Last Year's Report Date",
    "lastYearEPS": "Last Year's EPS*",
    "time": "Time",
    "marketCap": "Market Cap",
    "fiscalQuarterEnding": "Fiscal Quarter Ending",
    "epsForecast": "Consensus EPS* Forecast",
    "noOfEsts": "# of Ests",
}

SCREENER_HEADERS: dict[str, str] = {
    "symbol": "Symbol",
    "name": "Name",
    "lastsale": "Last Sale",
    "netchange": "Net Change",
    "pctchange": "% Change",
    "marketCap": "Market Cap",
    "country": "Country",
    "ipoyear": "IPO Year",
    "volume": "Volume",
    "sector": "Sector",
    "industry": "Industry",
    "url": "Url",
}

FINANCIAL_TABS: dict[str, str] = {
    "incomeStatementTable": "Income Statement",
    "balanceSheetTable": "Balance Sheet",
    "cashFlowTable": "Cash Flow",
    "financialRatiosTable": "Financial Ratios",
}

EARNINGS_TIMES = ("time-pre-market", "time-after-hours", "time-not-supplied")

NASDAQ_LISTED_HEADER = (
    "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares"
)
OTHER_LISTED_HEADER = (
    "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
)

_MIN_QUERY_YEAR = 1900
_MAX_QUERY_YEAR = 2100


def _nasdaq_ok(data: Any, message: str | None = None) -> Record:
    return {
        "data": data,
        "message": message,
        "status": {
            "rCode": 200,
            "bCodeMessage": None,
            "developerMessage": None,
        },
    }


def _nasdaq_error_body(status: int, code: str | int, message: str) -> Record:
    return {
        "data": None,
        "message": message,
        "status": {
            "rCode": status,
            "bCodeMessage": [{"code": code, "errorMessage": message}],
            "developerMessage": None,
        },
    }


def _anchor_weekday(ctx: ProviderContext) -> date:
    anchor = ctx.world.anchor
    day = anchor.astimezone(UTC).date() if anchor.tzinfo else anchor.date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _roll_back_weekday(day: date) -> date:
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _sector_for(industry: str) -> str:
    lower = industry.lower()
    if any(k in lower for k in ("health", "dental", "bio", "pharma", "medical")):
        return "Health Care"
    if any(k in lower for k in ("software", "tech", "data", "cloud", "cyber", "saas")):
        return "Technology"
    if any(k in lower for k in ("finance", "accounting", "bank", "insurance", "capital")):
        return "Finance"
    if any(k in lower for k in ("energy", "oil", "gas", "solar", "power", "utility")):
        return "Energy"
    if any(k in lower for k in ("food", "beverage", "grocery", "seafood")):
        return "Consumer Staples"
    if any(k in lower for k in ("real estate", "property", "reit")):
        return "Real Estate"
    if any(k in lower for k in ("logistics", "transport", "robot", "automat", "manufact", "industrial")):
        return "Industrials"
    return "Consumer Discretionary"


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_prices(spot: float, strike: float, years: float, rate: float, sigma: float) -> tuple[float, float]:
    root_t = math.sqrt(max(years, 1.0 / 365.0))
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * years) / (sigma * root_t)
    d2 = d1 - sigma * root_t
    disc = math.exp(-rate * years)
    call = max(0.05, spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2))
    put = max(0.05, strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1))
    return call, put


def _quote_spread(mid: float) -> tuple[Decimal, Decimal, Decimal]:
    mid_dec = max(Decimal("0.05"), _money(Decimal(str(mid))))
    spread = Decimal("0.10") if mid_dec < Decimal("5.00") else Decimal("0.20")
    bid = max(Decimal("0.05"), _money(mid_dec - spread / 2))
    ask = _money(bid + spread)
    return bid, ask, _money((bid + ask) / 2)


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    offset = (4 - first.weekday()) % 7
    return first + timedelta(days=offset + 14)


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _prev_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _parse_iso_date(raw: str | None, param: str) -> date | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() == "all":
        return None
    if len(cleaned) != 10 or cleaned[4] != "-" or cleaned[7] != "-":
        raise EmulatorError(
            400,
            _nasdaq_error_body(400, 1002, f"Invalid {param} parameter; expected YYYY-MM-DD."),
        )
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise EmulatorError(
            400,
            _nasdaq_error_body(400, 1002, f"Invalid {param} parameter; expected YYYY-MM-DD."),
        ) from exc
    if not _MIN_QUERY_YEAR <= parsed.year <= _MAX_QUERY_YEAR:
        raise EmulatorError(
            400,
            _nasdaq_error_body(
                400,
                1002,
                f"Parameter {param} must be between {_MIN_QUERY_YEAR}-01-01 and {_MAX_QUERY_YEAR}-12-31.",
            ),
        )
    return parsed


def _parse_int(raw: str | None, default: int, param: str, *, minimum: int = 0, maximum: int = 5000) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise EmulatorError(
            400,
            _nasdaq_error_body(400, 1002, f"Invalid {param} parameter; expected an integer."),
        ) from exc
    if not minimum <= value <= maximum:
        raise EmulatorError(
            400,
            _nasdaq_error_body(400, 1002, f"Parameter {param} must be between {minimum} and {maximum}."),
        )
    return value


def _expirations(day: date, from_dt: date | None, to_dt: date | None) -> list[date]:
    if day >= date.max:
        return []
    days_to_fri = (4 - day.weekday()) % 7
    next_fri_offset = days_to_fri if days_to_fri > 0 else 7
    next_fri = day + timedelta(days=next_fri_offset) if (date.max - day).days >= next_fri_offset else None
    if from_dt is None and to_dt is None:
        dates: set[date] = {next_fri} if next_fri is not None else set()
        year, month = day.year, day.month
        while len(dates) < 4 and year <= date.max.year:
            candidate = _third_friday(year, month)
            if candidate > day:
                dates.add(candidate)
            year, month = _next_month(year, month)
        return sorted(dates)

    min_start = day + timedelta(days=1)
    start = max(from_dt, min_start) if from_dt else min_start
    if to_dt is not None:
        end = to_dt
    elif (date.max - start).days <= 365:
        end = date.max
    else:
        end = start + timedelta(days=365)
    if end < start:
        return []

    found: set[date] = set()
    if next_fri is not None:
        for week in range(4):
            if (date.max - next_fri).days < 7 * week:
                break
            wk_fri = next_fri + timedelta(days=7 * week)
            if start <= wk_fri <= end:
                found.add(wk_fri)

    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month) and len(found) < 24:
        monthly = _third_friday(year, month)
        if start <= monthly <= end:
            found.add(monthly)
        year, month = _next_month(year, month)
    return sorted(found)[:24]


def _daily_metrics(sec: Record, day: date) -> dict[str, Any]:
    symbol = sec["symbol"]
    spot = Decimal(sec["last"])
    seed = int(stable_hash(symbol, day, "metrics", length=8), 16)
    delta = _money(Decimal(seed % 201 - 100) / Decimal("100"))
    prev_close = max(Decimal("0.50"), _money(spot - delta))
    pct = (delta / prev_close * Decimal("100")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    day_high = _money(max(spot, prev_close) + Decimal("0.65") + Decimal(seed % 45) / Decimal("100"))
    day_low = max(
        Decimal("0.01"),
        _money(min(spot, prev_close) - Decimal("0.55") - Decimal((seed >> 4) % 45) / Decimal("100")),
    )
    high_52 = _money(max(day_high, spot * Decimal("1.18") + Decimal(seed % 300) / Decimal("100")))
    low_52 = max(
        Decimal("0.01"),
        _money(min(day_low, spot * Decimal("0.82") - Decimal((seed >> 8) % 250) / Decimal("100"))),
    )
    avg_vol = 650_000 + (seed % 1_450_000)
    share_vol = max(50_000, int(avg_vol * (0.85 + ((seed >> 12) % 35) / 100.0)))
    market_cap = int((spot * Decimal(sec["shares"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    eps = max(Decimal("0.50"), _money(spot / Decimal(str(16 + (seed % 12)))))
    pe = (spot / eps).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    fwd_pe = (pe * Decimal("0.92")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    dividend = _money(Decimal(40 + (seed % 180)) / Decimal("100"))
    div_yield = (dividend / spot * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    beta = (Decimal("0.75") + Decimal(seed % 65) / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    target = _money(spot * (Decimal("1.06") + Decimal(seed % 12) / Decimal("100")))
    return {
        "spot": spot,
        "delta": delta,
        "prev_close": prev_close,
        "pct": pct,
        "day_high": day_high,
        "day_low": day_low,
        "high_52": high_52,
        "low_52": low_52,
        "avg_vol": avg_vol,
        "share_vol": share_vol,
        "market_cap": market_cap,
        "eps": eps,
        "pe": pe,
        "fwd_pe": fwd_pe,
        "dividend": dividend,
        "div_yield": div_yield,
        "beta": beta,
        "target": target,
    }


def _lookup_security(ctx: ProviderContext, raw_symbol: str) -> Record:
    symbol = raw_symbol.strip().upper()
    sec = ctx.store["securities"].get(symbol)
    if sec is None:
        raise EmulatorError(404, _nasdaq_error_body(404, 1001, f"Symbol {symbol} not found."))
    return sec


def _expiry_header_row(expiry: date) -> Record:
    return {
        "expirygroup": expiry.strftime("%B %d, %Y"),
        "expiryDate": None,
        "c_Last": None,
        "c_Change": None,
        "c_Bid": None,
        "c_Ask": None,
        "c_Volume": None,
        "c_Openinterest": None,
        "c_colour": False,
        "strike": None,
        "p_Last": None,
        "p_Change": None,
        "p_Bid": None,
        "p_Ask": None,
        "p_Volume": None,
        "p_Openinterest": None,
        "p_colour": False,
        "drillDownURL": None,
    }


def _option_chain_payload(
    ctx: ProviderContext,
    sec: Record,
    *,
    from_dt: date | None,
    to_dt: date | None,
    limit: int,
    offset: int,
) -> Record:
    symbol = sec["symbol"]
    spot = Decimal(sec["last"])
    spot_f = float(spot)
    day = _anchor_weekday(ctx)
    last_trade = f"${spot:,.2f} AS OF {day.strftime('%b %d, %Y')}"
    expiries = _expirations(day, from_dt, to_dt)

    center = (spot / Decimal("2.50")).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * Decimal("2.50")
    strikes = [center + Decimal("2.50") * k for k in range(-3, 4) if center + Decimal("2.50") * k > 0]
    base_vol = 0.22 + (int(stable_hash(symbol, "iv", length=4), 16) % 160) / 1000.0

    contracts: list[tuple[date, Record]] = []
    for expiry in expiries:
        years = max((expiry - day).days, 1) / 365.0
        for strike in strikes:
            strike_f = float(strike)
            moneyness = abs(strike_f - spot_f) / max(spot_f, 1.0)
            sigma = base_vol + 0.15 * moneyness
            call_mid, put_mid = _bs_prices(spot_f, strike_f, years, 0.045, sigma)
            c_bid, c_ask, c_last = _quote_spread(call_mid)
            p_bid, p_ask, p_last = _quote_spread(put_mid)

            seed = int(stable_hash(symbol, expiry.isoformat(), f"{strike:.2f}", length=8), 16)
            atm_weight = max(1, int(4 - round(moneyness * 20)))
            c_vol = (25 + (seed % 160)) * atm_weight
            c_oi = (220 + ((seed >> 6) % 980)) * atm_weight
            p_vol = (20 + ((seed >> 12) % 140)) * atm_weight
            p_oi = (180 + ((seed >> 18) % 860)) * atm_weight
            c_chg = _money(Decimal(seed % 41 - 20) / Decimal("100"))
            p_chg = _money(Decimal((seed >> 5) % 41 - 20) / Decimal("100"))

            mills = int((strike * Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            occ_call = f"{symbol}{expiry.strftime('%y%m%d')}C{mills:08d}"
            contracts.append(
                (
                    expiry,
                    {
                        "expirygroup": "",
                        "expiryDate": expiry.strftime("%b %d"),
                        "c_Last": f"{c_last:.2f}",
                        "c_Change": f"{c_chg:.2f}",
                        "c_Bid": f"{c_bid:.2f}",
                        "c_Ask": f"{c_ask:.2f}",
                        "c_Volume": str(c_vol),
                        "c_Openinterest": str(c_oi),
                        "c_colour": strike <= spot,
                        "strike": f"{strike:.2f}",
                        "p_Last": f"{p_last:.2f}",
                        "p_Change": f"{p_chg:.2f}",
                        "p_Bid": f"{p_bid:.2f}",
                        "p_Ask": f"{p_ask:.2f}",
                        "p_Volume": str(p_vol),
                        "p_Openinterest": str(p_oi),
                        "p_colour": strike >= spot,
                        "drillDownURL": (
                            f"/market-activity/stocks/{symbol.lower()}"
                            f"/option-chain/call-put-options/{occ_call}"
                        ),
                    },
                )
            )

    paged_contracts = contracts[offset : offset + limit]
    paged: list[Record] = []
    active_expiry: date | None = None
    for expiry, contract_row in paged_contracts:
        if expiry != active_expiry:
            paged.append(_expiry_header_row(expiry))
            active_expiry = expiry
        paged.append(contract_row)

    return _nasdaq_ok(
        {
            "totalRecord": len(contracts),
            "lastTrade": last_trade,
            "table": {
                "asOf": None,
                "headers": OPTION_HEADERS,
                "rows": paged,
            },
            "filterlist": {
                "fromdate": {
                    "label": "Expiration",
                    "filter": [
                        {"label": exp.strftime("%b %d, %Y"), "value": f"{exp.isoformat()}|0"}
                        for exp in expiries
                    ],
                },
            },
        }
    )


def _summary_payload(ctx: ProviderContext, sec: Record, asset_class: str) -> Record:
    day = _anchor_weekday(ctx)
    m = _daily_metrics(sec, day)
    ex_div = _roll_back_weekday(day - timedelta(days=28))
    pay_div = _roll_back_weekday(day - timedelta(days=12))
    spot = m["spot"]
    summary_data = {
        "Exchange": {"label": "Exchange", "value": sec["exchange"]},
        "Sector": {"label": "Sector", "value": sec["sector"]},
        "Industry": {"label": "Industry", "value": sec["industry"]},
        "OneYrTarget": {"label": "1 Year Target", "value": f"${m['target']:,.2f}"},
        "TodayHighLow": {
            "label": "Today's High/Low",
            "value": f"${m['day_high']:,.2f}/${m['day_low']:,.2f}",
        },
        "ShareVolume": {"label": "Share Volume", "value": f"{m['share_vol']:,}"},
        "AverageVolume": {"label": "Average Volume", "value": f"{m['avg_vol']:,}"},
        "PreviousClose": {"label": "Previous Close", "value": f"${m['prev_close']:,.2f}"},
        "FiftTwoWeekHighLow": {
            "label": "52 Week High/Low",
            "value": f"${m['high_52']:,.2f}/${m['low_52']:,.2f}",
        },
        "MarketCap": {"label": "Market Cap", "value": f"{m['market_cap']:,}"},
        "PERatio": {"label": "P/E Ratio", "value": f"{m['pe']:.2f}"},
        "ForwardPE1Yr": {"label": "Forward P/E 1 Yr.", "value": f"{m['fwd_pe']:.2f}"},
        "EarningsPerShare": {"label": "Earnings Per Share(EPS)", "value": f"${m['eps']:.2f}"},
        "AnnualizedDividend": {"label": "Annualized Dividend", "value": f"${m['dividend']:.2f}"},
        "ExDividendDate": {"label": "Ex Dividend Date", "value": ex_div.strftime("%b %d, %Y")},
        "DividendPaymentDate": {"label": "Dividend Pay Date", "value": pay_div.strftime("%b %d, %Y")},
        "Yield": {"label": "Current Yield", "value": f"{m['div_yield']:.2f}%"},
        "Beta": {"label": "Beta", "value": f"{m['beta']:.2f}"},
    }
    return _nasdaq_ok(
        {
            "symbol": sec["symbol"],
            "summaryData": summary_data,
            "assetClass": asset_class.upper(),
            "additionalData": None,
            "bidask": {
                "bidPrice": f"${max(Decimal('0.01'), _money(spot - Decimal('0.05'))):,.2f}",
                "bidSize": "200",
                "askPrice": f"${_money(spot + Decimal('0.05')):,.2f}",
                "askSize": "300",
            },
        }
    )


def _short_interest_dates(day: date, count: int = 12) -> list[date]:
    dates: list[date] = []
    year, month = day.year, day.month
    while len(dates) < count:
        last_dom = calendar.monthrange(year, month)[1]
        for dom in (last_dom, 15):
            candidate = _roll_back_weekday(date(year, month, dom))
            if candidate <= day:
                dates.append(candidate)
                if len(dates) == count:
                    break
        year, month = _prev_month(year, month)
    return dates


def _short_interest_payload(ctx: ProviderContext, sec: Record) -> Record:
    day = _anchor_weekday(ctx)
    symbol = sec["symbol"]
    base_vol = _daily_metrics(sec, day)["avg_vol"]
    rows: list[Record] = []
    for settle in _short_interest_dates(day, count=12):
        seed = int(stable_hash(symbol, settle.isoformat(), "si", length=8), 16)
        avg_vol = max(100_000, int(base_vol * (0.85 + (seed % 31) / 100.0)))
        interest = int(avg_vol * (1.4 + ((seed >> 8) % 240) / 100.0))
        days_to_cover = round(interest / avg_vol, 2)
        rows.append(
            {
                "settlementDate": settle.strftime("%m/%d/%Y"),
                "interest": f"{interest:,}",
                "avgDailyShareVolume": f"{avg_vol:,}",
                "daysToCover": days_to_cover,
            }
        )
    return _nasdaq_ok(
        {
            "symbol": symbol,
            "title": f"Short Interest - {symbol}",
            "shortInterestTable": {
                "headers": SHORT_INTEREST_HEADERS,
                "rows": rows,
            },
        }
    )


def _fiscal_quarter_label(report_date: date) -> str:
    prev_quarter_month = ((report_date.month - 1) // 3) * 3
    if prev_quarter_month == 0:
        return f"Dec/{report_date.year - 1}"
    return f"{date(report_date.year, prev_quarter_month, 1).strftime('%b')}/{report_date.year}"


def _earnings_payload(ctx: ProviderContext, target_date: date) -> Record:
    as_of = target_date.strftime("%a, %b %d, %Y")
    securities = ctx.store["securities"].values()
    if target_date.weekday() >= 5 or not securities:
        return _nasdaq_ok({"asOf": as_of, "headers": EARNINGS_HEADERS, "rows": []})

    count = min(3, len(securities))
    start_idx = target_date.toordinal() % len(securities)
    rows: list[Record] = []
    for offset in range(count):
        sec = securities[(start_idx + offset) % len(securities)]
        symbol = sec["symbol"]
        m = _daily_metrics(sec, target_date)
        seed = int(stable_hash(symbol, target_date.isoformat(), "earn", length=8), 16)
        q_eps = max(Decimal("0.15"), _money(m["eps"] / Decimal("4")))
        prior_eps = max(Decimal("0.10"), _money(q_eps * Decimal("0.92")))
        if target_date.year <= date.min.year:
            last_year_rpt_dt = "N/A"
        else:
            prev_year = target_date.year - 1
            last_year = (
                date(prev_year, 2, 28)
                if target_date.month == 2 and target_date.day == 29
                else target_date.replace(year=prev_year)
            )
            last_year_rpt_dt = _roll_back_weekday(last_year).strftime("%m/%d/%Y")
        rows.append(
            {
                "lastYearRptDt": last_year_rpt_dt,
                "lastYearEPS": f"${prior_eps:.2f}",
                "time": EARNINGS_TIMES[seed % len(EARNINGS_TIMES)],
                "symbol": symbol,
                "name": sec["name"],
                "marketCap": f"${m['market_cap']:,}",
                "fiscalQuarterEnding": _fiscal_quarter_label(target_date),
                "epsForecast": f"${q_eps:.2f}",
                "noOfEsts": str(4 + (seed % 11)),
            }
        )
    return _nasdaq_ok({"asOf": as_of, "headers": EARNINGS_HEADERS, "rows": rows})


def _financial_periods(day: date, frequency: int) -> list[str]:
    if frequency == 1:
        return [f"12/31/{day.year - i}" for i in range(1, 5)]
    quarter_ends = ((3, 31), (6, 30), (9, 30), (12, 31))
    candidates: list[date] = []
    for yr in (day.year, day.year - 1, day.year - 2):
        for mo, dom in quarter_ends:
            dt = date(yr, mo, dom)
            if dt < day:
                candidates.append(dt)
    candidates.sort(reverse=True)
    return [dt.strftime("%m/%d/%Y") for dt in candidates[:4]]


def _fmt_thousands(value: int) -> str:
    return f"${value:,}" if value >= 0 else f"-${abs(value):,}"


def _fin_row(label: str, values: list[str]) -> Record:
    return {
        "value1": label,
        "value2": values[0],
        "value3": values[1],
        "value4": values[2],
        "value5": values[3],
    }


def _financials_payload(ctx: ProviderContext, sec: Record, frequency: int) -> Record:
    day = _anchor_weekday(ctx)
    periods = _financial_periods(day, frequency)
    headers = {
        "value1": "Period Ending:",
        "value2": periods[0],
        "value3": periods[1],
        "value4": periods[2],
        "value5": periods[3],
    }
    seed = int(stable_hash(sec["symbol"], "fin", length=8), 16)
    base_rev_k = max(5_000, int(sec["revenue"]) // 1000)
    scale = 1.0 if frequency == 1 else 0.25
    gross_ratio = 0.56 + (seed % 14) / 100.0
    op_margin = 0.17 + ((seed >> 4) % 9) / 100.0
    net_margin = max(0.08, op_margin - 0.04)

    revs: list[int] = []
    cogs: list[int] = []
    gross: list[int] = []
    opex: list[int] = []
    opinc: list[int] = []
    netinc: list[int] = []

    cash: list[int] = []
    curr_assets: list[int] = []
    tot_assets: list[int] = []
    curr_liab: list[int] = []
    lt_debt: list[int] = []
    tot_liab: list[int] = []
    equity: list[int] = []

    ocf: list[int] = []
    capex: list[int] = []
    icf: list[int] = []
    fcf_fin: list[int] = []
    free_cf: list[int] = []

    curr_ratios: list[str] = []
    gross_margins: list[str] = []
    op_margins: list[str] = []
    net_margins: list[str] = []
    roe_vals: list[str] = []

    for i in range(4):
        decay = 0.93**i if frequency == 1 else 0.985**i
        rev = round(base_rev_k * scale * decay)
        gp = round(rev * gross_ratio)
        cr = rev - gp
        oi = round(rev * op_margin)
        oe = gp - oi
        ni = round(rev * net_margin)

        revs.append(rev)
        cogs.append(cr)
        gross.append(gp)
        opex.append(oe)
        opinc.append(oi)
        netinc.append(ni)

        ann_rev = round(base_rev_k * decay)
        c_val = round(ann_rev * 0.28)
        ca = round(ann_rev * 0.52)
        ta = round(ann_rev * 1.35)
        cl = round(ann_rev * 0.26)
        ltd = round(ann_rev * 0.34)
        tl = cl + ltd
        eq = ta - tl

        cash.append(c_val)
        curr_assets.append(ca)
        tot_assets.append(ta)
        curr_liab.append(cl)
        lt_debt.append(ltd)
        tot_liab.append(tl)
        equity.append(eq)

        op_cf = round(ni * 1.25)
        cx = -round(rev * 0.05)
        inv_cf = cx - round(rev * 0.02)
        fin_cf = -round(ni * 0.30)
        ocf.append(op_cf)
        capex.append(cx)
        icf.append(inv_cf)
        fcf_fin.append(fin_cf)
        free_cf.append(op_cf + cx)

        curr_ratios.append(f"{ca / max(cl, 1):.2f}")
        gross_margins.append(f"{gp / max(rev, 1) * 100:.2f}%")
        op_margins.append(f"{oi / max(rev, 1) * 100:.2f}%")
        net_margins.append(f"{ni / max(rev, 1) * 100:.2f}%")
        ann_ni = ni if frequency == 1 else ni * 4
        roe_vals.append(f"{ann_ni / max(eq, 1) * 100:.2f}%")

    return _nasdaq_ok(
        {
            "symbol": sec["symbol"],
            "tabs": FINANCIAL_TABS,
            "incomeStatementTable": {
                "headers": headers,
                "rows": [
                    _fin_row("Total Revenue", [_fmt_thousands(v) for v in revs]),
                    _fin_row("Cost of Revenue", [_fmt_thousands(v) for v in cogs]),
                    _fin_row("Gross Profit", [_fmt_thousands(v) for v in gross]),
                    _fin_row("Operating Expenses", [_fmt_thousands(v) for v in opex]),
                    _fin_row("Operating Income", [_fmt_thousands(v) for v in opinc]),
                    _fin_row("Net Income", [_fmt_thousands(v) for v in netinc]),
                ],
            },
            "balanceSheetTable": {
                "headers": headers,
                "rows": [
                    _fin_row("Cash and Cash Equivalents", [_fmt_thousands(v) for v in cash]),
                    _fin_row("Total Current Assets", [_fmt_thousands(v) for v in curr_assets]),
                    _fin_row("Total Assets", [_fmt_thousands(v) for v in tot_assets]),
                    _fin_row("Total Current Liabilities", [_fmt_thousands(v) for v in curr_liab]),
                    _fin_row("Long-Term Debt", [_fmt_thousands(v) for v in lt_debt]),
                    _fin_row("Total Liabilities", [_fmt_thousands(v) for v in tot_liab]),
                    _fin_row("Total Equity", [_fmt_thousands(v) for v in equity]),
                ],
            },
            "cashFlowTable": {
                "headers": headers,
                "rows": [
                    _fin_row("Operating Cash Flow", [_fmt_thousands(v) for v in ocf]),
                    _fin_row("Capital Expenditures", [_fmt_thousands(v) for v in capex]),
                    _fin_row("Investing Cash Flow", [_fmt_thousands(v) for v in icf]),
                    _fin_row("Financing Cash Flow", [_fmt_thousands(v) for v in fcf_fin]),
                    _fin_row("Free Cash Flow", [_fmt_thousands(v) for v in free_cf]),
                ],
            },
            "financialRatiosTable": {
                "headers": headers,
                "rows": [
                    _fin_row("Current Ratio", curr_ratios),
                    _fin_row("Gross Margin", gross_margins),
                    _fin_row("Operating Margin", op_margins),
                    _fin_row("Profit Margin", net_margins),
                    _fin_row("Return on Equity", roe_vals),
                ],
            },
        }
    )


def _screener_payload(
    ctx: ProviderContext,
    *,
    exchange: str | None,
    sector: str | None,
    country: str | None,
    limit: int | None,
    offset: int,
) -> Record:
    day = _anchor_weekday(ctx)
    as_of = day.strftime("%b %d, %Y")
    rows: list[Record] = []
    for sec in ctx.store["securities"]:
        if exchange and exchange.lower() not in sec["exchange"].lower():
            continue
        if sector and sector.lower() not in sec["sector"].lower():
            continue
        if country and country.lower() not in sec["country"].lower():
            continue
        m = _daily_metrics(sec, day)
        rows.append(
            {
                "symbol": sec["symbol"],
                "name": sec["name"],
                "lastsale": f"${m['spot']:,.2f}",
                "netchange": f"{m['delta']:.2f}",
                "pctchange": f"{m['pct']:.3f}%",
                "volume": str(m["share_vol"]),
                "marketCap": str(m["market_cap"]),
                "country": sec["country"],
                "ipoyear": sec["ipo_year"],
                "industry": sec["industry"],
                "sector": sec["sector"],
                "url": f"/market-activity/stocks/{sec['symbol'].lower()}",
            }
        )

    total = len(rows)
    paged = rows[offset : offset + limit] if limit is not None and limit > 0 else rows[offset:]
    return _nasdaq_ok(
        {
            "asOf": as_of,
            "headers": SCREENER_HEADERS,
            "totalrecords": total,
            "rows": paged,
            "table": {
                "asOf": as_of,
                "headers": SCREENER_HEADERS,
                "rows": paged,
            },
        }
    )


def _symbol_directory_text(ctx: ProviderContext, *, nasdaq_listed: bool) -> str:
    day = _anchor_weekday(ctx)
    stamp = f"{day.strftime('%m%d%Y')}17:00"
    if nasdaq_listed:
        lines = [NASDAQ_LISTED_HEADER]
        for sec in ctx.store["securities"]:
            if not sec["nasdaq_listed"]:
                continue
            sym = sec["symbol"]
            cat = sec["market_category"]
            lines.append(f"{sym}|{sec['name']} - Common Stock|{cat}|N|N|100|N|N")
        lines.append(f"File Creation Time: {stamp}|||||||")
    else:
        lines = [OTHER_LISTED_HEADER]
        for sec in ctx.store["securities"]:
            if sec["nasdaq_listed"]:
                continue
            sym = sec["symbol"]
            exch = sec["other_exchange"]
            lines.append(f"{sym}|{sec['name']} - Common Stock|{exch}|{sym}|N|100|N|{sym}")
        lines.append(f"File Creation Time: {stamp}|||||||")
    return "\n".join(lines) + "\n"


class Nasdaq(Provider):
    name = "nasdaq"
    title = "Nasdaq"
    hosts = ("api.nasdaq.com", "www.nasdaqtrader.com")
    default_port = 44174
    description = (
        "Public read-only Nasdaq equity quotes, option chains, short interest, "
        "earnings calendar, company financials, stock screener and Nasdaq Trader symbol directories."
    )
    credentials: dict[str, Any] = {}

    def __init__(self) -> None:
        super().__init__()

        @self.action("set_price")
        def set_price(ctx: ProviderContext, payload: Record) -> Record:
            """Update one synthetic ticker's reference spot price."""
            symbol = str(payload.get("symbol", "")).strip().upper()
            sec = ctx.store["securities"].get(symbol)
            if sec is None:
                raise EmulatorError(404, _nasdaq_error_body(404, 1001, f"Symbol {symbol} not found."))
            try:
                value = Decimal(str(payload["price"]))
                if not value.is_finite() or not Decimal("0.01") <= value <= Decimal("1000000"):
                    raise ValueError
                sec["last"] = f"{_money(value):.2f}"
            except (ValueError, InvalidOperation, KeyError) as exc:
                raise EmulatorError(
                    400,
                    _nasdaq_error_body(400, 1002, "Expected a positive price between 0.01 and 1000000."),
                ) from exc
            return {"symbol": sec["symbol"], "price": sec["last"]}

    def seed(self, ctx: ProviderContext) -> None:
        org = ctx.world.org
        ctx.store["securities"].put(
            {
                "id": "HAG",
                "symbol": "HAG",
                "name": org.name,
                "initial": "100.00",
                "last": "100.00",
                "exchange": "NASDAQ-GS",
                "nasdaq_listed": True,
                "market_category": "Q",
                "other_exchange": "",
                "sector": _sector_for(org.industry),
                "industry": org.industry,
                "country": org.address.country,
                "ipo_year": str(org.founded.year),
                "revenue": 120_000_000,
                "shares": 50_000_000,
            }
        )
        clients = ctx.world.clients
        nasdaq_cutoff = max(1, (len(clients) * 3) // 4) if len(clients) > 1 else len(clients)
        for pos, client in enumerate(clients, 1):
            idx = int(client.id[1:]) if len(client.id) > 1 and client.id[1:].isdigit() else pos
            symbol = f"HAG{idx:03d}"
            price = _money(Decimal("100.00") + Decimal("2.50") * idx)
            is_nasdaq = pos <= nasdaq_cutoff
            exchange = ("NASDAQ-GS" if idx % 2 == 1 else "NASDAQ-GM") if is_nasdaq else "NYSE"
            shares = max(5_000_000, (client.annual_revenue // 2 // 100_000) * 100_000)
            ctx.store["securities"].put(
                {
                    "id": symbol,
                    "symbol": symbol,
                    "name": client.name,
                    "initial": f"{price:.2f}",
                    "last": f"{price:.2f}",
                    "exchange": exchange,
                    "nasdaq_listed": is_nasdaq,
                    "market_category": ("Q" if exchange == "NASDAQ-GS" else "G") if is_nasdaq else "",
                    "other_exchange": "" if is_nasdaq else "N",
                    "sector": _sector_for(client.industry),
                    "industry": client.industry,
                    "country": client.address.country,
                    "ipo_year": str(client.client_since.year),
                    "revenue": client.annual_revenue,
                    "shares": shares,
                }
            )

    def error_body(self, status: int, code: str, message: str) -> Record:
        return _nasdaq_error_body(status, code, message)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/api/quote/{symbol}/option-chain")
        async def option_chain(symbol: str, request: Request) -> JSONResponse:
            sec = _lookup_security(ctx, symbol)
            q = request.query_params
            from_dt = _parse_iso_date(q.get("fromdate"), "fromdate")
            to_dt = _parse_iso_date(q.get("todate"), "todate")
            limit = _parse_int(q.get("limit"), 5000, "limit", minimum=1, maximum=5000)
            offset = _parse_int(q.get("offset"), 0, "offset", minimum=0, maximum=50000)
            return JSONResponse(
                _option_chain_payload(ctx, sec, from_dt=from_dt, to_dt=to_dt, limit=limit, offset=offset)
            )

        @app.get("/api/quote/{symbol}/summary")
        async def quote_summary(symbol: str, request: Request) -> JSONResponse:
            sec = _lookup_security(ctx, symbol)
            asset_class = request.query_params.get("assetclass", "stocks").strip() or "stocks"
            return JSONResponse(_summary_payload(ctx, sec, asset_class))

        @app.get("/api/quote/{symbol}/short-interest")
        async def short_interest(symbol: str) -> JSONResponse:
            sec = _lookup_security(ctx, symbol)
            return JSONResponse(_short_interest_payload(ctx, sec))

        @app.get("/api/calendar/earnings")
        async def earnings_calendar(request: Request) -> JSONResponse:
            raw_date = request.query_params.get("date")
            target = _parse_iso_date(raw_date, "date") if raw_date else _anchor_weekday(ctx)
            return JSONResponse(_earnings_payload(ctx, target or _anchor_weekday(ctx)))

        @app.get("/api/company/{symbol}/financials")
        async def company_financials(symbol: str, request: Request) -> JSONResponse:
            sec = _lookup_security(ctx, symbol)
            freq = _parse_int(request.query_params.get("frequency"), 1, "frequency", minimum=1, maximum=2)
            return JSONResponse(_financials_payload(ctx, sec, freq))

        @app.get("/api/screener/stocks")
        async def screener_stocks(request: Request) -> JSONResponse:
            q = request.query_params
            download = q.get("download", "").lower() == "true"
            has_limit = q.get("limit") not in (None, "")
            parsed_limit = (
                _parse_int(q.get("limit"), 25, "limit", minimum=0, maximum=5000)
                if has_limit or not download
                else None
            )
            limit = None if parsed_limit == 0 else parsed_limit
            offset = _parse_int(q.get("offset"), 0, "offset", minimum=0, maximum=50000)
            return JSONResponse(
                _screener_payload(
                    ctx,
                    exchange=(q.get("exchange") or "").strip() or None,
                    sector=(q.get("sector") or "").strip() or None,
                    country=(q.get("country") or "").strip() or None,
                    limit=limit,
                    offset=offset,
                )
            )

        @app.get("/dynamic/SymDir/nasdaqlisted.txt")
        async def nasdaq_listed() -> Response:
            return Response(
                _symbol_directory_text(ctx, nasdaq_listed=True),
                media_type="text/plain; charset=utf-8",
            )

        @app.get("/dynamic/SymDir/otherlisted.txt")
        async def other_listed() -> Response:
            return Response(
                _symbol_directory_text(ctx, nasdaq_listed=False),
                media_type="text/plain; charset=utf-8",
            )


PROVIDER = Nasdaq()
