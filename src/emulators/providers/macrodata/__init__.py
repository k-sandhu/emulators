"""Deterministic public Bank of Canada Valet and FRED macroeconomic time series."""

from __future__ import annotations

import csv
import html
import math
from datetime import UTC, date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from io import StringIO
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

BOC_HOST = "www.bankofcanada.ca"
FRED_HOST = "fred.stlouisfed.org"
BOC_TERMS_URL = "https://www.bankofcanada.ca/terms/"
BOC_DOCS_URL = "https://www.bankofcanada.ca/valet/docs"

# Six full calendar years plus buffer comfortably exceeds the 5-year weekday minimum.
HISTORY_CALENDAR_DAYS = 365 * 6 + 14

SERIES_SEED: tuple[Record, ...] = (
    {
        "id": "FXUSDCAD",
        "source": "boc",
        "label": "USD/CAD",
        "description": "US dollar to Canadian dollar daily exchange rate",
        "units": "CAD per USD",
        "frequency": "Daily",
        "seasonal_adjustment": "Not Seasonally Adjusted",
        "base_value": "1.3500",
        "decimals": 4,
    },
    {
        "id": "TB.CDN.90D.MID",
        "source": "boc",
        "label": "Treasury Bills - 3 month",
        "description": "Government of Canada Treasury Bills - 3 month",
        "units": "Percent",
        "frequency": "Daily",
        "seasonal_adjustment": "Not Seasonally Adjusted",
        "base_value": "3.85",
        "decimals": 2,
    },
    {
        "id": "DTB3",
        "source": "fred",
        "label": "DTB3",
        "description": "3-Month Treasury Bill Secondary Market Rate, Discount Basis",
        "units": "Percent",
        "frequency": "Daily",
        "seasonal_adjustment": "Not Seasonally Adjusted",
        "source_agency": "Board of Governors of the Federal Reserve System (US)",
        "base_value": "4.25",
        "decimals": 2,
    },
)


def _anchor_weekday(ctx: ProviderContext) -> date:
    """UTC world anchor date rolled back to the most recent weekday (Mon-Fri)."""
    anchor = ctx.world.anchor
    day = anchor.astimezone(UTC).date() if anchor.tzinfo is not None else anchor.date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _history_bounds(ctx: ProviderContext) -> tuple[date, date]:
    end_day = _anchor_weekday(ctx)
    start_day = end_day - timedelta(days=HISTORY_CALENDAR_DAYS)
    while start_day.weekday() >= 5:
        start_day += timedelta(days=1)
    return start_day, end_day


def _request_host(request: Request) -> str:
    header = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return header.lower().split(":")[0]


def _scope_host(scope: dict[str, Any] | None) -> str:
    if not scope:
        return ""
    host = ""
    for key, value in scope.get("headers", ()):
        lower = key.lower()
        if lower == b"x-forwarded-host":
            host = value.decode("latin-1")
            break
        if lower == b"host":
            host = value.decode("latin-1")
    return host.lower().split(":")[0]


def _scope_is_fred(scope: dict[str, Any] | None) -> bool:
    host = _scope_host(scope)
    if host == FRED_HOST:
        return True
    if host == BOC_HOST:
        return False
    path = (scope or {}).get("path", "")
    root = (scope or {}).get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root) :] or "/"
    return path.startswith(("/data/", "/graph/"))


def _boc_error(status: int, message: str) -> EmulatorError:
    return EmulatorError(status, {"message": message, "docs": BOC_DOCS_URL})


def _fred_error(status: int, code: str, message: str) -> EmulatorError:
    return EmulatorError(status, {"error": {"code": code, "message": message}})


def _parse_iso_date(raw: str | None, param: str, *, boc: bool) -> date | None:
    if not raw:
        return None
    msg = f"Bad {param} format, expected YYYY-MM-DD."
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise (_boc_error(400, msg) if boc else _fred_error(400, "BadRequest", msg)) from exc
    if parsed.isoformat() != raw:
        raise _boc_error(400, msg) if boc else _fred_error(400, "BadRequest", msg)
    return parsed


def _causal_value(spec: Record, day: date) -> str:
    """Compute a deterministic value that depends only on series metadata and ``day``."""
    series_id = str(spec["id"])
    base = float(Decimal(str(spec["base_value"])))
    decimals = int(spec["decimals"])
    ordinal = day.toordinal()
    jitter_raw = int(stable_hash(series_id, day.isoformat(), length=6), 16)

    if series_id == "FXUSDCAD":
        delta = (
            0.035 * math.sin(ordinal / 190.0)
            + 0.015 * math.cos(ordinal / 67.0)
            + (jitter_raw % 41 - 20) / 10000.0
        )
        floor = Decimal("0.5000")
    elif series_id == "TB.CDN.90D.MID":
        delta = (
            0.90 * math.sin(ordinal / 230.0) + 0.35 * math.cos(ordinal / 83.0) + (jitter_raw % 11 - 5) / 100.0
        )
        floor = Decimal("0.05")
    else:
        delta = (
            0.85 * math.sin(ordinal / 245.0) + 0.30 * math.cos(ordinal / 79.0) + (jitter_raw % 11 - 5) / 100.0
        )
        floor = Decimal("0.05")

    quant = Decimal(1).scaleb(-decimals)
    value = max(floor, Decimal(str(base + delta)).quantize(quant, rounding=ROUND_HALF_UP))
    return f"{value:.{decimals}f}"


def _weekdays_between(start: date, end: date) -> list[date]:
    if start > end:
        return []
    days: list[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _select_rows(
    ctx: ProviderContext,
    spec: Record,
    start: date | None = None,
    end: date | None = None,
    recent: int | None = None,
    *,
    desc: bool = False,
) -> list[tuple[str, str]]:
    min_day, max_day = _history_bounds(ctx)
    if recent is not None:
        days: list[date] = []
        cur = max_day
        while cur >= min_day and len(days) < recent:
            if cur.weekday() < 5:
                days.append(cur)
            cur -= timedelta(days=1)
        if not desc:
            days.reverse()
    else:
        eff_start = max(start, min_day) if start is not None else min_day
        eff_end = min(end, max_day) if end is not None else max_day
        days = _weekdays_between(eff_start, eff_end)
        if desc:
            days.reverse()
    return [(d.isoformat(), _causal_value(spec, d)) for d in days]


def _render_fred_html(spec: Record, rows: list[tuple[str, str]]) -> str:
    sid = html.escape(str(spec["id"]))
    title = html.escape(str(spec["description"]))
    units = html.escape(str(spec["units"]))
    frequency = html.escape(str(spec["frequency"]))
    adj = html.escape(str(spec["seasonal_adjustment"]))
    source = html.escape(str(spec.get("source_agency", "Federal Reserve Economic Data")))
    pre_lines = "\n".join(f"#{d}| {v}" for d, v in rows)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>"
        '<meta charset="utf-8">'
        f"<title>{title} ({sid}) | FRED | St. Louis Fed</title>"
        "</head>\n"
        "<body>\n"
        "<table>\n"
        f"<tr><th>Series ID</th><td>{sid}</td></tr>\n"
        f"<tr><th>Title</th><td>{title}</td></tr>\n"
        f"<tr><th>Units</th><td>{units}</td></tr>\n"
        f"<tr><th>Frequency</th><td>{frequency}</td></tr>\n"
        f"<tr><th>Seasonal Adjustment</th><td>{adj}</td></tr>\n"
        f"<tr><th>Source</th><td>{source}</td></tr>\n"
        "</table>\n"
        f"<pre>\n{pre_lines}\n</pre>\n"
        "</body>\n"
        "</html>\n"
    )


def _render_fred_csv(series_id: str, rows: list[tuple[str, str]]) -> str:
    buf = StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["observation_date", series_id])
    writer.writerows(rows)
    return buf.getvalue()


class MacroData(Provider):
    """Public Bank of Canada Valet and FRED macro series emulator."""

    name = "macrodata"
    title = "Macro Data (Bank of Canada & FRED)"
    hosts = (BOC_HOST, FRED_HOST)
    default_port = 44175
    description = (
        "Deterministic public Bank of Canada Valet and FRED macro series (FXUSDCAD, TB.CDN.90D.MID, DTB3)."
    )
    credentials: dict[str, Any] = {}

    def seed(self, ctx: ProviderContext) -> None:
        min_day, max_day = _history_bounds(ctx)
        ctx.store.meta["anchor_day"] = max_day.isoformat()
        ctx.store.meta["min_day"] = min_day.isoformat()

        for spec in SERIES_SEED:
            ctx.store["series"].put(dict(spec))

        issuers = [
            ("HAG", ctx.world.org.name, 0),
            *(("HAG" + c.id[1:], c.name, int(c.id[1:])) for c in ctx.world.clients),
        ]
        for code, name, index in issuers:
            price = (Decimal("100") + index * Decimal("2.50")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            ctx.store["securities"].put(
                {
                    "id": code,
                    "name": name,
                    "currency": "USD",
                    "price": f"{price:.2f}",
                }
            )

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"message": message, "docs": BOC_DOCS_URL}

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Any:
        if _scope_is_fred(scope):
            return {"error": {"code": code, "message": message}}
        return {"message": message, "docs": BOC_DOCS_URL}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/valet/observations/{series}/json")
        async def valet_observations(series: str, request: Request) -> JSONResponse:
            if _request_host(request) == FRED_HOST:
                raise _fred_error(404, "NotFound", "Resource not found.")

            spec = ctx.store["series"].get(series)
            if not spec or spec.get("source") != "boc":
                raise _boc_error(404, f"Series {series} not found.")

            q = request.query_params
            raw_start = q.get("start_date")
            raw_end = q.get("end_date")
            raw_recent = q.get("recent")
            order_dir = q.get("order_dir", "asc").lower()

            if order_dir not in ("asc", "desc"):
                raise _boc_error(400, "Bad order_dir parameter, expected 'asc' or 'desc'.")

            if raw_recent is not None and (raw_start is not None or raw_end is not None):
                raise _boc_error(
                    400,
                    "Bad recent observations request parameters, "
                    "you can not mix recent and start_date or end_date.",
                )

            recent: int | None = None
            if raw_recent is not None:
                try:
                    recent = int(raw_recent)
                except ValueError as exc:
                    raise _boc_error(400, "Bad recent parameter, expected a positive integer.") from exc
                if recent <= 0:
                    raise _boc_error(400, "Bad recent parameter, expected a positive integer.")

            start = _parse_iso_date(raw_start, "start_date", boc=True)
            end = _parse_iso_date(raw_end, "end_date", boc=True)
            if start is not None and end is not None and start > end:
                raise _boc_error(400, "Start date can not be after end date.")

            rows = _select_rows(ctx, spec, start=start, end=end, recent=recent, desc=(order_dir == "desc"))
            return JSONResponse(
                {
                    "terms": {"url": BOC_TERMS_URL},
                    "seriesDetail": {
                        series: {
                            "label": spec["label"],
                            "description": spec["description"],
                            "dimension": {"key": "d", "name": "Date"},
                        }
                    },
                    "observations": [{"d": d, series: {"v": v}} for d, v in rows],
                }
            )

        @app.get("/data/{series}")
        async def fred_data_html(series: str, request: Request) -> HTMLResponse:
            if _request_host(request) == BOC_HOST:
                raise _boc_error(404, "Resource not found.")

            spec = ctx.store["series"].get(series)
            if not spec or spec.get("source") != "fred":
                raise _fred_error(404, "NotFound", f"Series '{series}' not found.")

            q = request.query_params
            start = _parse_iso_date(q.get("cosd") or q.get("start_date"), "cosd", boc=False)
            end = _parse_iso_date(q.get("coed") or q.get("end_date"), "coed", boc=False)
            if start is not None and end is not None and start > end:
                raise _fred_error(400, "BadRequest", "Start date can not be after end date.")

            rows = _select_rows(ctx, spec, start=start, end=end)
            return HTMLResponse(_render_fred_html(spec, rows))

        @app.get("/graph/fredgraph.csv")
        async def fred_graph_csv(request: Request) -> Response:
            if _request_host(request) == BOC_HOST:
                raise _boc_error(404, "Resource not found.")

            q = request.query_params
            series = q.get("id", "").strip()
            if not series:
                raise _fred_error(400, "BadRequest", "Missing required query parameter 'id'.")

            spec = ctx.store["series"].get(series)
            if not spec or spec.get("source") != "fred":
                raise _fred_error(404, "NotFound", f"Series '{series}' not found.")

            start = _parse_iso_date(q.get("cosd"), "cosd", boc=False)
            end = _parse_iso_date(q.get("coed"), "coed", boc=False)
            if start is not None and end is not None and start > end:
                raise _fred_error(400, "BadRequest", "Start date can not be after end date.")

            rows = _select_rows(ctx, spec, start=start, end=end)
            return Response(
                _render_fred_csv(series, rows),
                media_type="text/csv; charset=utf-8",
            )


PROVIDER = MacroData()
