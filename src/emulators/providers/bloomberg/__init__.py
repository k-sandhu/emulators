"""Synthetic Bloomberg Terminal desktop UI, command engine, and market data API."""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.bloomberg.ui import render_terminal_html
from emulators.world.model import Person

MONEY_STEP = Decimal("0.01")
VALID_RANGES: dict[str, int] = {"1M": 22, "3M": 63, "6M": 126, "1Y": 252}
MAX_HISTORY_DAYS = 252
MAX_COMMAND_LENGTH = 256
MAX_HISTORY_ENTRIES = 100
DEFAULT_REFRESH_TOKEN = "local-bloomberg-refresh"
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,15}$")

HELP_CATALOG: dict[str, Any] = {
    "title": "Bloomberg Synthetic Terminal — Command Reference",
    "commands": [
        {
            "mnemonic": "DES",
            "syntax": "<TICKER> US Equity DES",
            "description": "Security Description: quote tape, issuer profile, IDs, and valuation.",
            "example": "HAG US Equity DES",
        },
        {
            "mnemonic": "GP",
            "syntax": "<TICKER> US Equity GP [1M|3M|6M|1Y]",
            "description": "Price Graph: historical close line, SMA-10 overlay, volume bars, and period KPIs.",
            "example": "HAG001 US Equity GP 3M",
        },
        {
            "mnemonic": "HP",
            "syntax": "<TICKER> US Equity HP [days]",
            "description": "Historical Prices: daily OHLCV table (1 to 252 trading days).",
            "example": "HAG001 US Equity HP 30",
        },
        {
            "mnemonic": "MON",
            "syntax": "MON | MON ADD <TICKER> | MON DEL <TICKER>",
            "description": "Personal Watchlist Monitor: view live quotes or add/remove securities.",
            "example": "MON",
        },
        {
            "mnemonic": "SECF",
            "syntax": "SECF [query]",
            "description": "Security Finder: list or filter synthetic US Equity securities.",
            "example": "SECF HAG",
        },
        {
            "mnemonic": "HISTORY",
            "syntax": "HIST | HISTORY",
            "description": "Display the authenticated user's terminal command history.",
            "example": "HISTORY",
        },
        {
            "mnemonic": "HELP",
            "syntax": "HELP [mnemonic]",
            "description": "Display this offline command and keyboard reference.",
            "example": "HELP",
        },
    ],
    "shortcuts": [
        {"key": "Enter / <GO>", "action": "Execute the command line"},
        {"key": "ArrowUp / ArrowDown", "action": "Cycle through command history"},
        {"key": "/", "action": "Focus the command line from anywhere"},
        {"key": "Escape", "action": "Clear command line or return focus to command bar"},
        {"key": "F1", "action": "Open HELP reference"},
        {"key": "F2", "action": "Run DES on active security"},
        {"key": "F3", "action": "Run GP price chart on active security"},
        {"key": "F4", "action": "Run HP historical prices on active security"},
        {"key": "F5", "action": "Open MON watchlist"},
        {"key": "F6", "action": "Open command HISTORY"},
        {"key": "F8", "action": "Insert 'US Equity ' yellow-key suffix into command bar"},
    ],
    "examples": [
        "HAG US Equity DES",
        "HAG001 US Equity DES",
        "HAG001 US Equity GP 3M",
        "HAG002 US Equity HP 30",
        "MON",
        "MON ADD HAG005",
        "MON DEL HAG005",
        "SECF",
        "HISTORY",
        "HELP",
    ],
    "notes": (
        "All issuers and prices are deterministic synthetic projections of Halcyon Advisory Group "
        "and its synthetic client universe. No live market feeds or real vendor credentials are used."
    ),
}

_UI_CSP = (
    "default-src 'self'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'"
)


def _money(amount: Decimal) -> float:
    return float(amount.quantize(MONEY_STEP, rounding=ROUND_HALF_UP))


def _error(
    status: int,
    code: str,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    return EmulatorError(
        status,
        {"error": {"code": code, "message": message, "status": status}},
        headers=headers,
    )


def _resolve_active_employee(ctx: ProviderContext, user_id: str | None) -> Person | None:
    if not user_id:
        return None
    needle = user_id.strip().lower()
    for person in ctx.world.active_employees:
        if needle in (person.id.lower(), person.email.lower(), person.username.lower()):
            return person
    return None


def _require_employee(ctx: ProviderContext, request: Request, *, write: bool = False) -> Person:
    if "authorization" not in request.headers:
        raise _error(
            401,
            "UNAUTHENTICATED",
            "Missing Authorization header. Provide a Bearer token.",
            headers={"WWW-Authenticate": 'Bearer realm="bloomberg"'},
        )
    token = bearer_token(request)
    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise _error(
            401,
            "INVALID_TOKEN",
            "Access token is invalid, revoked, or expired.",
            headers={"WWW-Authenticate": 'Bearer realm="bloomberg", error="invalid_token"'},
        )
    if grant.app_only:
        raise _error(
            403,
            "FORBIDDEN",
            "App-only tokens cannot access Bloomberg Terminal sessions; an active delegated user is required.",
        )
    allowed_scopes = (
        ("terminal:write", "terminal:all", "*")
        if write
        else ("terminal:read", "terminal:write", "terminal:all", "*")
    )
    if grant.scopes and not grant.has_scope(*allowed_scopes):
        needed = "terminal:write" if write else "terminal:read"
        raise _error(
            403,
            "INSUFFICIENT_SCOPE",
            f"Access token does not include required scope '{needed}'.",
        )
    person = _resolve_active_employee(ctx, grant.user_id)
    if person is None:
        raise _error(
            403,
            "FORBIDDEN",
            "Delegated principal is not an active employee with Bloomberg Terminal entitlement.",
        )
    return person


def _require_self_user(employee: Person, requested_user_id: str) -> None:
    needle = requested_user_id.strip().lower()
    if needle not in (employee.id.lower(), employee.email.lower(), employee.username.lower()):
        raise _error(
            403,
            "FORBIDDEN",
            f"Delegated user '{employee.id}' is not permitted to access resources for '{requested_user_id}'.",
        )


def _normalize_ticker(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    parts = [part.upper() for part in raw.strip().split() if part.strip()]
    if not parts:
        return None
    symbol = parts[0]
    if not _TICKER_RE.match(symbol):
        return None
    rest = parts[1:]
    if rest in ([], ["US"], ["EQUITY"], ["US", "EQUITY"]):
        return symbol
    return None


def _get_security(ctx: ProviderContext, raw_ticker: str | None) -> Record:
    ticker = _normalize_ticker(raw_ticker)
    if not ticker:
        raise _error(400, "INVALID_TICKER", f"Invalid security specification: {raw_ticker!r}.")
    sec = ctx.store["securities"].get(ticker)
    if sec is None:
        raise _error(404, "SECURITY_NOT_FOUND", f"Security '{ticker} US Equity' was not found.")
    return sec


def _parse_days(raw: str | int | None, *, default: int) -> int:
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        raise _error(400, "INVALID_PARAMETER", "Parameter 'days' must be an integer between 1 and 252.")
    if isinstance(raw, int):
        days = raw
    else:
        text = str(raw).strip().upper()
        if text in VALID_RANGES:
            return VALID_RANGES[text]
        if text.endswith("D") and text[:-1].isdigit():
            text = text[:-1]
        if not text.isdigit():
            raise _error(
                400,
                "INVALID_PARAMETER",
                f"Invalid range '{raw}'. Use 1M, 3M, 6M, 1Y, or 1 to {MAX_HISTORY_DAYS} days.",
            )
        days = int(text)
    if not 1 <= days <= MAX_HISTORY_DAYS:
        raise _error(
            400,
            "INVALID_PARAMETER",
            f"Parameter 'days' must be between 1 and {MAX_HISTORY_DAYS}.",
        )
    return days


def _latest_trading_day(anchor_date: date) -> date:
    day = anchor_date
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _trading_days(anchor_date: date, count: int) -> list[date]:
    """Return ``count`` consecutive weekday dates ending at the latest trading day, oldest first."""
    day = _latest_trading_day(anchor_date)
    days: list[date] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()
    return days


def _synthetic_close(ticker: str, initial: Decimal, phase: int, day: date) -> Decimal:
    digest = int(stable_hash(ticker, day.isoformat(), length=8), 16)
    ordinal = day.toordinal()
    wave = math.sin((ordinal + phase) / 9.0) * 0.035 + math.cos((ordinal + phase) / 23.0) * 0.025
    jitter = ((digest % 201) - 100) / 10000.0
    factor = Decimal(str(round(1.0 + wave + jitter, 6)))
    price = (initial * factor).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)
    return max(Decimal("1.00"), price)


def _build_bars(ctx: ProviderContext, sec: Record, count: int) -> list[Record]:
    """Deterministically generate ``count`` daily OHLCV bars (oldest -> newest) plus SMA-10."""
    # Generate 10 extra prior trading days so day-over-day change and SMA-10 are populated cleanly.
    pad = 10
    dates = _trading_days(ctx.world.anchor.date(), count + pad)
    latest_day = dates[-1]
    ticker = str(sec["ticker"])
    initial = Decimal(str(sec["initial_price"]))
    last_price = Decimal(str(sec["last_price"]))
    phase = int(stable_hash(ticker, "phase", length=4), 16) % 97
    avg_vol = int(sec["avg_volume_30d"])

    closes: list[Decimal] = []
    for day in dates:
        if day == latest_day:
            closes.append(last_price)
        else:
            closes.append(_synthetic_close(ticker, initial, phase, day))

    bars: list[Record] = []
    for idx in range(pad, len(dates)):
        day = dates[idx]
        close_px = closes[idx]
        prev_px = closes[idx - 1]
        digest = int(stable_hash(ticker, day.isoformat(), "ohlcv", length=8), 16)
        gap = Decimal(str(((digest % 61) - 30) / 10000.0))
        open_px = max(
            Decimal("1.00"),
            (prev_px * (Decimal("1") + gap)).quantize(MONEY_STEP, rounding=ROUND_HALF_UP),
        )
        spread_pct = Decimal(str(0.004 + ((digest >> 8) % 12) / 1000.0))
        spread = max(Decimal("0.15"), (close_px * spread_pct).quantize(MONEY_STEP, rounding=ROUND_HALF_UP))
        high_px = max(open_px, close_px) + spread
        low_px = max(Decimal("0.01"), min(open_px, close_px) - spread)
        volume = int(avg_vol * (0.65 + ((digest >> 16) % 75) / 100.0))
        change = close_px - prev_px
        change_pct = round(float(change / prev_px) * 100.0, 2) if prev_px > 0 else 0.0
        window = closes[idx - 9 : idx + 1]
        sma_10 = _money(sum(window, Decimal("0")) / Decimal(len(window)))
        bars.append(
            {
                "date": day.isoformat(),
                "open": _money(open_px),
                "high": _money(high_px),
                "low": _money(low_px),
                "close": _money(close_px),
                "change": _money(change),
                "change_pct": change_pct,
                "volume": volume,
                "sma_10": sma_10,
            }
        )
    return bars


def _summarize_bars(bars: list[Record]) -> Record:
    if not bars:
        return {
            "period_high": 0.0,
            "period_low": 0.0,
            "start_close": 0.0,
            "end_close": 0.0,
            "period_return_pct": 0.0,
            "avg_volume": 0,
        }
    start_close = float(bars[0]["close"])
    end_close = float(bars[-1]["close"])
    ret_pct = round(((end_close - start_close) / start_close) * 100.0, 2) if start_close > 0 else 0.0
    return {
        "period_high": max(float(b["high"]) for b in bars),
        "period_low": min(float(b["low"]) for b in bars),
        "start_close": start_close,
        "end_close": end_close,
        "period_return_pct": ret_pct,
        "avg_volume": round(sum(int(b["volume"]) for b in bars) / len(bars)),
    }


def _enrich_security(ctx: ProviderContext, sec: Record) -> Record:
    bars = _build_bars(ctx, sec, 2)
    prev_bar, latest_bar = bars[0], bars[1]
    last_dec = Decimal(str(sec["last_price"]))
    prev_dec = Decimal(str(prev_bar["close"]))
    change_dec = last_dec - prev_dec
    change_pct = round(float(change_dec / prev_dec) * 100.0, 2) if prev_dec > 0 else 0.0
    shares = int(sec["shares_outstanding"])
    market_cap = round(float(last_dec) * shares, 2)
    return {
        **sec,
        "last_price": _money(last_dec),
        "bid_price": _money(max(Decimal("0.01"), last_dec - Decimal("0.01"))),
        "ask_price": _money(last_dec + Decimal("0.01")),
        "open_price": latest_bar["open"],
        "high_price": latest_bar["high"],
        "low_price": latest_bar["low"],
        "prev_close": prev_bar["close"],
        "change": _money(change_dec),
        "change_pct": change_pct,
        "volume": latest_bar["volume"],
        "market_cap": market_cap,
        "week_52_high": max(float(sec["week_52_high"]), float(latest_bar["high"])),
        "week_52_low": min(float(sec["week_52_low"]), float(latest_bar["low"])),
    }


def _watchlist_record(ctx: ProviderContext, owner_id: str) -> Record:
    rec = ctx.store["watchlists"].get(owner_id)
    if rec is None:
        rec = ctx.store["watchlists"].put({"id": owner_id, "owner": owner_id, "tickers": []})
    return rec


def _watchlist_response(ctx: ProviderContext, owner_id: str) -> Record:
    rec = _watchlist_record(ctx, owner_id)
    items: list[Record] = []
    for ticker in rec["tickers"]:
        sec = ctx.store["securities"].get(ticker)
        if sec is not None:
            items.append(_enrich_security(ctx, sec))
    return {"owner": owner_id, "count": len(items), "items": items}


def _history_record(ctx: ProviderContext, owner_id: str) -> Record:
    rec = ctx.store["command_history"].get(owner_id)
    if rec is None:
        rec = ctx.store["command_history"].put({"id": owner_id, "owner": owner_id, "entries": []})
    return rec


def _append_history(
    ctx: ProviderContext,
    owner_id: str,
    command: str,
    view: str,
    security: str | None,
) -> list[Record]:
    with ctx.store.lock:
        rec = _history_record(ctx, owner_id)
        entries: list[Record] = rec["entries"]
        entries.append(
            {
                "id": f"cmd-{len(entries) + 1:04d}",
                "command": command,
                "view": view,
                "security": security,
                "executed_at": isoformat_z(ctx.clock.now()),
            }
        )
        if len(entries) > MAX_HISTORY_ENTRIES:
            del entries[:-MAX_HISTORY_ENTRIES]
        return list(entries)


def _add_to_watchlist(ctx: ProviderContext, owner_id: str, raw_ticker: str | None) -> Record:
    sec = _get_security(ctx, raw_ticker)
    ticker = str(sec["ticker"])
    with ctx.store.lock:
        rec = _watchlist_record(ctx, owner_id)
        if ticker in rec["tickers"]:
            raise _error(
                409,
                "ALREADY_IN_WATCHLIST",
                f"Security '{sec['bbg_ticker']}' is already in your MON watchlist.",
            )
        rec["tickers"].append(ticker)
    payload = _watchlist_response(ctx, owner_id)
    payload["added"] = sec["bbg_ticker"]
    return payload


def _remove_from_watchlist(ctx: ProviderContext, owner_id: str, raw_ticker: str | None) -> Record:
    ticker = _normalize_ticker(raw_ticker)
    if not ticker:
        raise _error(400, "INVALID_TICKER", f"Invalid security specification: {raw_ticker!r}.")
    with ctx.store.lock:
        rec = _watchlist_record(ctx, owner_id)
        if ticker not in rec["tickers"]:
            raise _error(
                404,
                "NOT_IN_WATCHLIST",
                f"Security '{ticker} US Equity' is not in your MON watchlist.",
            )
        rec["tickers"].remove(ticker)
    payload = _watchlist_response(ctx, owner_id)
    payload["removed"] = f"{ticker} US Equity"
    return payload


def _default_active_ticker(ctx: ProviderContext, active_security: str | None) -> str:
    candidate = _normalize_ticker(active_security)
    if candidate and ctx.store["securities"].get(candidate) is not None:
        return candidate
    first = next(iter(ctx.store["securities"]), None)
    if first is None:
        raise _error(404, "SECURITY_NOT_FOUND", "No securities are loaded in this terminal.")
    return str(first["ticker"])


def _parse_command(
    ctx: ProviderContext,
    raw_command: str,
    active_security: str | None,
) -> tuple[str, str | None, dict[str, Any]]:
    """Parse a Bloomberg Terminal command line into ``(action, ticker, params)``."""
    cleaned = " ".join(raw_command.strip().split())
    if not cleaned:
        raise _error(400, "EMPTY_COMMAND", "Command cannot be empty. Type HELP for available commands.")
    if len(cleaned) > MAX_COMMAND_LENGTH:
        raise _error(
            400,
            "COMMAND_TOO_LONG",
            f"Command exceeds maximum length of {MAX_COMMAND_LENGTH} characters.",
        )
    tokens = cleaned.split(" ")
    upper = [t.upper() for t in tokens]
    first = upper[0]

    if first in ("HELP", "?"):
        topic = upper[1] if len(upper) > 1 else None
        return "HELP", None, {"topic": topic}

    if first in ("HIST", "HISTORY"):
        if len(upper) > 1:
            raise _error(400, "INVALID_COMMAND", "HISTORY takes no arguments.")
        return "HISTORY", None, {}

    if first in ("SECF", "LIST", "EQS"):
        query = " ".join(tokens[1:]).strip()
        return "SECF", None, {"query": query}

    if first == "MON":
        if len(upper) == 1:
            return "MON", None, {}
        sub = upper[1]
        rest = " ".join(tokens[2:]).strip()
        if sub in ("ADD", "+"):
            if not rest:
                raise _error(400, "INVALID_COMMAND", "Usage: MON ADD <TICKER> [US Equity].")
            return "MON_ADD", rest, {}
        if sub in ("DEL", "REM", "REMOVE", "-"):
            if not rest:
                raise _error(400, "INVALID_COMMAND", "Usage: MON DEL <TICKER> [US Equity].")
            return "MON_DEL", rest, {}
        raise _error(
            400,
            "INVALID_COMMAND",
            f"Unknown MON subcommand '{tokens[1]}'. Use MON, MON ADD <TICKER>, or MON DEL <TICKER>.",
        )

    if first == "DES":
        if len(upper) > 1:
            raise _error(400, "INVALID_COMMAND", "Usage: DES or <TICKER> US Equity DES.")
        return "DES", _default_active_ticker(ctx, active_security), {}

    if first == "GP":
        if len(upper) > 2:
            raise _error(400, "INVALID_COMMAND", "Usage: GP [1M|3M|6M|1Y|<days>].")
        target = _default_active_ticker(ctx, active_security)
        return "GP", target, {"range": upper[1] if len(upper) == 2 else "3M"}

    if first == "HP":
        if len(upper) > 2:
            raise _error(400, "INVALID_COMMAND", "Usage: HP [<days>].")
        target = _default_active_ticker(ctx, active_security)
        return "HP", target, {"days": upper[1] if len(upper) == 2 else "30"}

    # Security-first form: "<TICKER> [US] [Equity] <DES|GP|HP|MON> [arg]"
    fn_idx: int | None = None
    for idx in range(1, len(upper)):
        if upper[idx] in ("DES", "GP", "HP", "MON"):
            fn_idx = idx
            break

    if fn_idx is not None:
        sec_expr = " ".join(tokens[:fn_idx])
        fn = upper[fn_idx]
        tail = upper[fn_idx + 1 :]
        if fn == "DES":
            if tail:
                raise _error(400, "INVALID_COMMAND", "DES does not accept trailing arguments.")
            return "DES", sec_expr, {}
        if fn == "GP":
            if len(tail) > 1:
                raise _error(400, "INVALID_COMMAND", "Usage: <TICKER> US Equity GP [1M|3M|6M|1Y|<days>].")
            return "GP", sec_expr, {"range": tail[0] if tail else "3M"}
        if fn == "HP":
            if len(tail) > 1:
                raise _error(400, "INVALID_COMMAND", "Usage: <TICKER> US Equity HP [<days>].")
            return "HP", sec_expr, {"days": tail[0] if tail else "30"}
        if fn == "MON":
            if not tail:
                return "MON", sec_expr, {}
            if len(tail) == 1 and tail[0] in ("ADD", "+"):
                return "MON_ADD", sec_expr, {}
            if len(tail) == 1 and tail[0] in ("DEL", "REM", "REMOVE", "-"):
                return "MON_DEL", sec_expr, {}
            raise _error(400, "INVALID_COMMAND", "Usage: <TICKER> US Equity MON [ADD|DEL].")

    # Bare security specification (e.g. "HAG US Equity" or "HAG001") defaults to DES
    normalized = _normalize_ticker(cleaned)
    if normalized and (len(upper) >= 2 or ctx.store["securities"].get(normalized) is not None):
        return "DES", cleaned, {}

    raise _error(
        400,
        "UNKNOWN_FUNCTION",
        f"Unrecognized command '{cleaned}'. Supported functions: DES, GP, HP, MON, SECF, HISTORY, HELP.",
    )


def _format_help(topic: str | None) -> Record:
    if not topic:
        return dict(HELP_CATALOG)
    needle = topic.strip().upper()
    matched = [c for c in HELP_CATALOG["commands"] if c["mnemonic"] == needle]
    if not matched:
        raise _error(
            404,
            "HELP_TOPIC_NOT_FOUND",
            f"No help topic found for '{topic}'. Run HELP for all commands.",
        )
    return {
        **HELP_CATALOG,
        "topic": needle,
        "commands": matched,
    }


class Bloomberg(Provider):
    name = "bloomberg"
    title = "Bloomberg Terminal"
    description = (
        "Synthetic keyboard-driven Bloomberg Terminal desktop UI and market data API "
        "(DES, GP, HP, MON, SECF, HISTORY, HELP)."
    )
    default_port = 44172
    hosts = ("bloomberg.emulators.local",)
    credentials = {"user": "p001", "refresh_token": DEFAULT_REFRESH_TOKEN}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": {"code": code, "message": message, "status": status}}

    def seed(self, ctx: ProviderContext) -> None:
        if ctx.world.active_employees:
            ctx.tokens.issue_refresh(
                client_id="bloomberg-desktop",
                user_id=ctx.world.active_employees[0].id,
                token=DEFAULT_REFRESH_TOKEN,
                scopes=["terminal:read", "terminal:write"],
                ttl=timedelta(days=7),
            )

        org = ctx.world.org
        org_revenue = max(
            15_000_000,
            int(sum(inv.total for inv in ctx.world.invoices) * 12) or 48_000_000,
        )

        # Derive ticker and last price with the same deterministic world rule as Questrade
        # (HAG = 100.00, HAG001..HAG024 = 100.00 + i * 2.50) without importing across providers.
        issuers: list[tuple[int, dict[str, Any]]] = [
            (
                0,
                {
                    "name": org.name,
                    "legal_name": org.legal_name,
                    "industry": org.industry,
                    "headquarters": org.address.one_line(),
                    "employees": len(ctx.world.active_employees),
                    "annual_revenue": org_revenue,
                    "website": org.website,
                    "status": "Active",
                    "rating": "Core",
                    "description": (
                        f"{org.legal_name} is a multidisciplinary professional services firm "
                        f"headquartered in {org.address.city}, {org.address.state}."
                    ),
                    "owner_id": ctx.world.active_employees[0].id if ctx.world.active_employees else None,
                },
            ),
            *(
                (
                    i,
                    {
                        "name": client.name,
                        "legal_name": client.legal_name,
                        "industry": client.industry,
                        "headquarters": client.address.one_line(),
                        "employees": client.employees,
                        "annual_revenue": client.annual_revenue,
                        "website": client.website,
                        "status": client.status,
                        "rating": client.rating,
                        "description": client.description,
                        "owner_id": client.owner_id,
                    },
                )
                for i, client in enumerate(ctx.world.clients, start=1)
            ),
        ]

        all_tickers: list[str] = []
        tickers_by_owner: dict[str, list[str]] = {}
        for i, meta in issuers:
            ticker = "HAG" if i == 0 else f"HAG{i:03d}"
            all_tickers.append(ticker)
            if meta["owner_id"]:
                tickers_by_owner.setdefault(str(meta["owner_id"]), []).append(ticker)

            raw_price = Decimal("100") + Decimal(i) * Decimal("2.50")
            price_dec = raw_price.quantize(MONEY_STEP, rounding=ROUND_HALF_UP)
            price_f = float(price_dec)
            digest = int(stable_hash("bloomberg", ticker, length=12), 16)
            shares_out = 5_000_000 + (digest % 45) * 500_000
            pe_ratio = round(12.0 + (digest % 180) / 10.0, 1)
            eps = round(price_f / pe_ratio, 2)
            div_yield = round(((digest >> 12) % 35) / 10.0, 2)
            beta = round(0.75 + ((digest >> 16) % 75) / 100.0, 2)
            avg_vol = 20_000 + ((digest >> 20) % 180) * 1_000
            figi = "BBG000" + stable_hash("figi", ticker, length=6).upper()
            isin = "US" + stable_hash("isin", ticker, length=10).upper()
            cusip = stable_hash("cusip", ticker, length=9).upper()

            sec_record: Record = {
                "id": ticker,
                "ticker": ticker,
                "bbg_ticker": f"{ticker} US Equity",
                "exchange_code": "US",
                "yellow_key": "Equity",
                "exchange": "NYSE",
                "currency": "USD",
                "name": meta["name"],
                "legal_name": meta["legal_name"],
                "industry": meta["industry"],
                "headquarters": meta["headquarters"],
                "employees": meta["employees"],
                "annual_revenue": meta["annual_revenue"],
                "website": meta["website"],
                "status": meta["status"],
                "rating": meta["rating"],
                "description": meta["description"],
                "figi": figi,
                "isin": isin,
                "cusip": cusip,
                "initial_price": price_f,
                "last_price": price_f,
                "bid_size": 100,
                "ask_size": 100,
                "shares_outstanding": shares_out,
                "pe_ratio": pe_ratio,
                "eps": eps,
                "dividend_yield": div_yield,
                "beta": beta,
                "avg_volume_30d": avg_vol,
                "week_52_high": _money(price_dec * Decimal("1.14")),
                "week_52_low": _money(price_dec * Decimal("0.84")),
                "last_trade_time": isoformat_z(ctx.world.anchor),
            }
            ctx.store["securities"].put(sec_record)

        client_tickers = [t for t in all_tickers if t != "HAG"]
        anchor = ctx.world.anchor
        for person in ctx.world.active_employees:
            wl: list[str] = ["HAG"] if "HAG" in all_tickers else []
            for owned in tickers_by_owner.get(person.id, []):
                if owned not in wl and len(wl) < 5:
                    wl.append(owned)
            if client_tickers:
                start_idx = int(stable_hash(person.id, "wl", length=6), 16) % len(client_tickers)
                step = 0
                while len(wl) < min(5, len(all_tickers)) and step < len(client_tickers):
                    cand = client_tickers[(start_idx + step) % len(client_tickers)]
                    if cand not in wl:
                        wl.append(cand)
                    step += 1
            ctx.store["watchlists"].put({"id": person.id, "owner": person.id, "tickers": wl})

            secondary = wl[1] if len(wl) > 1 else (wl[0] if wl else "HAG")
            ctx.store["command_history"].put(
                {
                    "id": person.id,
                    "owner": person.id,
                    "entries": [
                        {
                            "id": "cmd-0001",
                            "command": "HAG US Equity DES",
                            "view": "DES",
                            "security": "HAG US Equity",
                            "executed_at": isoformat_z(anchor - timedelta(minutes=15)),
                        },
                        {
                            "id": "cmd-0002",
                            "command": f"{secondary} US Equity GP 3M",
                            "view": "GP",
                            "security": f"{secondary} US Equity",
                            "executed_at": isoformat_z(anchor - timedelta(minutes=8)),
                        },
                        {
                            "id": "cmd-0003",
                            "command": "MON",
                            "view": "MON",
                            "security": None,
                            "executed_at": isoformat_z(anchor - timedelta(minutes=2)),
                        },
                    ],
                }
            )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/ui")
        async def terminal_ui() -> HTMLResponse:
            default_user = ctx.world.active_employees[0].id if ctx.world.active_employees else "p001"
            return HTMLResponse(
                content=render_terminal_html(default_user),
                headers={"Cache-Control": "no-store", "Content-Security-Policy": _UI_CSP},
            )

        @app.post("/oauth2/token")
        async def oauth_token(request: Request) -> Record:
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                try:
                    raw_body = await request.json()
                except ValueError as exc:
                    raise _error(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
                data = raw_body if isinstance(raw_body, dict) else {}
            else:
                form = await request.form()
                data = {**request.query_params, **form}
            if data.get("grant_type") != "refresh_token":
                raise _error(400, "UNSUPPORTED_GRANT_TYPE", "Only grant_type=refresh_token is supported.")
            with ctx.store.lock:
                prior = ctx.tokens.resolve(str(data.get("refresh_token") or ""), "refresh")
                if prior is None:
                    raise _error(400, "INVALID_GRANT", "Refresh token is invalid, revoked, or expired.")
                ctx.tokens.revoke(prior.token)
                access = ctx.tokens.issue_access(
                    client_id=prior.client_id,
                    user_id=prior.user_id,
                    scopes=prior.scopes,
                    ttl=timedelta(hours=1),
                )
                replacement = ctx.tokens.issue_refresh(
                    client_id=prior.client_id,
                    user_id=prior.user_id,
                    scopes=prior.scopes,
                    ttl=timedelta(days=7),
                )
            return {
                "access_token": access.token,
                "refresh_token": replacement.token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": " ".join(access.scopes),
            }

        @app.get("/v1/session")
        async def session_info(request: Request) -> Record:
            emp = _require_employee(ctx, request)
            dept_name = ctx.world.department(emp.department_id).name if emp.department_id else ""
            office_name = ctx.world.office(emp.office_id).name if emp.office_id else ""
            first_sec = next(iter(ctx.store["securities"]), None)
            return {
                "user": {
                    "id": emp.id,
                    "display_name": emp.display_name,
                    "email": emp.email,
                    "job_title": emp.job_title,
                    "department": dept_name,
                    "office": office_name,
                    "timezone": emp.timezone,
                },
                "terminal_time": isoformat_z(ctx.clock.now()),
                "default_security": first_sec["bbg_ticker"] if first_sec else None,
                "security_count": len(ctx.store["securities"]),
            }

        @app.get("/v1/securities")
        async def list_securities(
            request: Request,
            q: str = "",
            industry: str | None = None,
            limit: int = 100,
        ) -> Record:
            _require_employee(ctx, request)
            if not 1 <= limit <= 200:
                raise _error(400, "INVALID_PARAMETER", "Parameter 'limit' must be between 1 and 200.")
            needle = q.strip().casefold()
            ind_needle = industry.strip().casefold() if industry else ""
            rows: list[Record] = []
            for sec in ctx.store["securities"]:
                if needle and not any(
                    needle in str(sec[field]).casefold()
                    for field in ("ticker", "bbg_ticker", "name", "industry")
                ):
                    continue
                if ind_needle and ind_needle not in str(sec["industry"]).casefold():
                    continue
                rows.append(_enrich_security(ctx, sec))
                if len(rows) >= limit:
                    break
            return {"count": len(rows), "securities": rows}

        @app.get("/v1/securities/{ticker}")
        async def security_description(request: Request, ticker: str) -> Record:
            _require_employee(ctx, request)
            sec = _get_security(ctx, ticker)
            return _enrich_security(ctx, sec)

        @app.get("/v1/securities/{ticker}/chart")
        async def security_chart(
            request: Request,
            ticker: str,
            range: str | None = None,
            days: int | None = None,
        ) -> Record:
            _require_employee(ctx, request)
            sec = _get_security(ctx, ticker)
            if days is not None:
                bar_count = _parse_days(days, default=63)
                range_label = f"{bar_count}D"
            else:
                range_key = (range or "3M").strip().upper()
                bar_count = _parse_days(range_key, default=63)
                range_label = range_key if range_key in VALID_RANGES else f"{bar_count}D"
            bars = _build_bars(ctx, sec, bar_count)
            return {
                "security": _enrich_security(ctx, sec),
                "range": range_label,
                "days": bar_count,
                "bars": bars,
                "summary": _summarize_bars(bars),
            }

        @app.get("/v1/securities/{ticker}/history")
        async def security_history(
            request: Request,
            ticker: str,
            days: str | None = None,
        ) -> Record:
            _require_employee(ctx, request)
            sec = _get_security(ctx, ticker)
            bar_count = _parse_days(days, default=30)
            bars = _build_bars(ctx, sec, bar_count)
            rows = list(reversed(bars))
            return {
                "security": _enrich_security(ctx, sec),
                "days": bar_count,
                "count": len(rows),
                "rows": rows,
                "summary": _summarize_bars(bars),
            }

        @app.get("/v1/watchlist")
        async def get_watchlist(request: Request) -> Record:
            emp = _require_employee(ctx, request)
            return _watchlist_response(ctx, emp.id)

        @app.get("/v1/users/{user_id}/watchlist")
        async def get_user_watchlist(request: Request, user_id: str) -> Record:
            emp = _require_employee(ctx, request)
            _require_self_user(emp, user_id)
            return _watchlist_response(ctx, emp.id)

        @app.post("/v1/watchlist")
        async def add_watchlist(request: Request) -> JSONResponse:
            emp = _require_employee(ctx, request, write=True)
            try:
                body = await request.json()
            except ValueError as exc:
                raise _error(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
            if not isinstance(body, dict):
                raise _error(400, "INVALID_REQUEST", "Request body must be a JSON object.")
            raw_ticker = body.get("ticker") or body.get("security")
            if not isinstance(raw_ticker, str) or not raw_ticker.strip():
                raise _error(400, "MISSING_TICKER", "Field 'ticker' (or 'security') is required.")
            payload = _add_to_watchlist(ctx, emp.id, raw_ticker)
            return JSONResponse(payload, status_code=201)

        @app.delete("/v1/watchlist/{ticker}")
        async def delete_watchlist(request: Request, ticker: str) -> Record:
            emp = _require_employee(ctx, request, write=True)
            return _remove_from_watchlist(ctx, emp.id, ticker)

        @app.get("/v1/history")
        async def get_history(request: Request, limit: int = 50) -> Record:
            emp = _require_employee(ctx, request)
            if not 1 <= limit <= MAX_HISTORY_ENTRIES:
                raise _error(
                    400,
                    "INVALID_PARAMETER",
                    f"Parameter 'limit' must be between 1 and {MAX_HISTORY_ENTRIES}.",
                )
            entries = list(_history_record(ctx, emp.id)["entries"][-limit:])
            return {"owner": emp.id, "count": len(entries), "entries": entries}

        @app.get("/v1/users/{user_id}/history")
        async def get_user_history(request: Request, user_id: str, limit: int = 50) -> Record:
            emp = _require_employee(ctx, request)
            _require_self_user(emp, user_id)
            if not 1 <= limit <= MAX_HISTORY_ENTRIES:
                raise _error(
                    400,
                    "INVALID_PARAMETER",
                    f"Parameter 'limit' must be between 1 and {MAX_HISTORY_ENTRIES}.",
                )
            entries = list(_history_record(ctx, emp.id)["entries"][-limit:])
            return {"owner": emp.id, "count": len(entries), "entries": entries}

        @app.delete("/v1/history")
        async def clear_history(request: Request) -> Record:
            emp = _require_employee(ctx, request, write=True)
            with ctx.store.lock:
                rec = _history_record(ctx, emp.id)
                rec["entries"].clear()
            return {"owner": emp.id, "cleared": True, "entries": []}

        @app.get("/v1/help")
        async def get_help(request: Request, topic: str | None = None) -> Record:
            _require_employee(ctx, request)
            return _format_help(topic)

        @app.post("/v1/commands")
        async def run_command(request: Request) -> Record:
            emp = _require_employee(ctx, request)
            try:
                body = await request.json()
            except ValueError as exc:
                raise _error(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
            if not isinstance(body, dict):
                raise _error(400, "INVALID_REQUEST", "Request body must be a JSON object.")
            raw_cmd = body.get("command")
            if not isinstance(raw_cmd, str):
                raise _error(400, "MISSING_COMMAND", "Field 'command' must be a string.")
            active_sec = body.get("active_security")
            if active_sec is not None and not isinstance(active_sec, str):
                raise _error(400, "INVALID_PARAMETER", "Field 'active_security' must be a string.")

            action, raw_target, params = _parse_command(ctx, raw_cmd, active_sec)
            normalized_cmd = " ".join(raw_cmd.strip().split())

            if action in ("MON_ADD", "MON_DEL"):
                # Mutating commands require write scope when explicit scopes are present.
                _require_employee(ctx, request, write=True)

            resolved_security: str | None = None
            view = action
            message = f"Executed {normalized_cmd}"
            data: Any

            if action == "DES":
                sec = _get_security(ctx, raw_target)
                data = _enrich_security(ctx, sec)
                resolved_security = str(sec["bbg_ticker"])
                message = f"Loaded DES for {resolved_security}"
            elif action == "GP":
                sec = _get_security(ctx, raw_target)
                range_arg = str(params.get("range", "3M")).upper()
                bar_count = _parse_days(range_arg, default=63)
                range_label = range_arg if range_arg in VALID_RANGES else f"{bar_count}D"
                bars = _build_bars(ctx, sec, bar_count)
                resolved_security = str(sec["bbg_ticker"])
                data = {
                    "security": _enrich_security(ctx, sec),
                    "range": range_label,
                    "days": bar_count,
                    "bars": bars,
                    "summary": _summarize_bars(bars),
                }
                message = f"Loaded GP ({range_label}) for {resolved_security}"
            elif action == "HP":
                sec = _get_security(ctx, raw_target)
                bar_count = _parse_days(params.get("days"), default=30)
                bars = _build_bars(ctx, sec, bar_count)
                resolved_security = str(sec["bbg_ticker"])
                data = {
                    "security": _enrich_security(ctx, sec),
                    "days": bar_count,
                    "count": len(bars),
                    "rows": list(reversed(bars)),
                    "summary": _summarize_bars(bars),
                }
                message = f"Loaded HP ({bar_count}D) for {resolved_security}"
            elif action == "MON":
                if raw_target:
                    sec = _get_security(ctx, raw_target)
                    resolved_security = str(sec["bbg_ticker"])
                data = _watchlist_response(ctx, emp.id)
                message = f"Loaded MON watchlist ({data['count']} securities)"
            elif action == "MON_ADD":
                view = "MON"
                data = _add_to_watchlist(ctx, emp.id, raw_target)
                resolved_security = str(data["added"])
                message = f"Added {resolved_security} to MON watchlist"
            elif action == "MON_DEL":
                view = "MON"
                data = _remove_from_watchlist(ctx, emp.id, raw_target)
                message = f"Removed {data['removed']} from MON watchlist"
            elif action == "SECF":
                query = str(params.get("query", "")).casefold()
                matches = [
                    _enrich_security(ctx, sec)
                    for sec in ctx.store["securities"]
                    if not query
                    or any(
                        query in str(sec[field]).casefold()
                        for field in ("ticker", "bbg_ticker", "name", "industry")
                    )
                ]
                data = {"query": params.get("query", ""), "count": len(matches), "securities": matches}
                message = f"Found {len(matches)} securities"
            elif action == "HELP":
                data = _format_help(params.get("topic"))
                message = "Loaded terminal HELP reference"
            elif action == "HISTORY":
                history_entries = _append_history(ctx, emp.id, normalized_cmd, "HISTORY", None)
                return {
                    "command": normalized_cmd,
                    "view": "HISTORY",
                    "security": None,
                    "message": f"Loaded {len(history_entries)} history entries",
                    "data": {"owner": emp.id, "count": len(history_entries), "entries": history_entries},
                    "history": history_entries,
                    "executed_at": isoformat_z(ctx.clock.now()),
                }
            else:
                raise _error(400, "UNKNOWN_FUNCTION", f"Unsupported command '{normalized_cmd}'.")

            history_entries = _append_history(ctx, emp.id, normalized_cmd, view, resolved_security)
            return {
                "command": normalized_cmd,
                "view": view,
                "security": resolved_security,
                "message": message,
                "data": data,
                "history": history_entries,
                "executed_at": isoformat_z(ctx.clock.now()),
            }


PROVIDER = Bloomberg()


@PROVIDER.action("set_price")
def set_price(ctx: ProviderContext, payload: Record) -> Record:
    """Update the latest synthetic price for a security (``{"ticker": "HAG", "price": 108.50}``)."""
    sec = _get_security(ctx, payload.get("ticker") or payload.get("security"))
    raw_price = payload.get("price")
    if isinstance(raw_price, bool) or raw_price is None:
        raise _error(400, "INVALID_PRICE", "Field 'price' must be a positive number up to 1000000.")
    try:
        amount = Decimal(str(raw_price))
    except (InvalidOperation, ValueError) as exc:
        raise _error(400, "INVALID_PRICE", "Field 'price' must be a valid decimal number.") from exc
    if (
        not amount.is_finite()
        or not Decimal("0.01") <= amount <= Decimal("1000000")
        or amount.as_tuple().exponent < -2
    ):
        raise _error(
            400,
            "INVALID_PRICE",
            "Field 'price' must be between 0.01 and 1000000 with at most 2 decimal places.",
        )
    with ctx.store.lock:
        sec["last_price"] = _money(amount)
        sec["last_trade_time"] = isoformat_z(ctx.clock.now())
    return _enrich_security(ctx, sec)
