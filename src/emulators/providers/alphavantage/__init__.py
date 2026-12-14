"""Synthetic market data in the Alpha Vantage query dialect."""

from __future__ import annotations

import csv
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import StringIO

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.auth import bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

FX = {"USD": Decimal(1), "CAD": Decimal("1.35"), "EUR": Decimal("0.92"), "GBP": Decimal("0.79")}
NAMES = {
    "USD": "United States Dollar",
    "CAD": "Canadian Dollar",
    "EUR": "Euro",
    "GBP": "British Pound Sterling",
}
COLUMNS = ["open", "high", "low", "close", "volume"]
SEARCH = [
    "symbol",
    "name",
    "type",
    "region",
    "marketOpen",
    "marketClose",
    "timezone",
    "currency",
    "matchScore",
]
QUOTE = [
    "symbol",
    "open",
    "high",
    "low",
    "price",
    "volume",
    "latest trading day",
    "previous close",
    "change",
    "change percent",
]
INVALID = {
    "Error Message": (
        "Invalid API call. Please retry or visit the documentation "
        "(https://www.alphavantage.co/documentation/)."
    )
}


def csv_response(columns: list[str], rows: list[list[str]]) -> Response:
    buf = StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(columns)
    writer.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv")


def numbered(columns: list[str], values: list[str], width: int = 1) -> Record:
    return {
        f"{i:0{width}d}. {name}": value
        for i, (name, value) in enumerate(zip(columns, values, strict=True), 1)
    }


def history(ctx: ProviderContext, security: Record, count: int) -> list[list[str]]:
    """Generate older bars lazily, keeping the provider snapshot small."""
    symbol = security["id"]
    day = ctx.world.anchor.date()
    anchor = Decimal(security["initial"])
    rows = []
    while len(rows) < count:
        if day.weekday() < 5:
            i = len(rows)
            noise = int(stable_hash(symbol, day, length=6), 16)
            close = anchor + Decimal(noise % 501 - 250) / 100 if i else Decimal(security["last"])
            opened = anchor + Decimal(noise % 201 - 100) / 100
            high = max(opened, close) + Decimal("0.25")
            low = min(opened, close) - Decimal("0.25")
            values = [f"{v:.4f}" for v in (opened, high, low, close)]
            rows.append([day.isoformat(), *values, str(10000 + noise % 200000)])
        day -= timedelta(days=1)
    return rows


def market_data(ctx: ProviderContext, security: Record, mode: str, full: bool, as_csv: bool) -> Response:
    symbol = security["id"]
    rows = history(ctx, security, 2 if mode == "GLOBAL_QUOTE" else 252 if full else 100)
    if mode == "GLOBAL_QUOTE":
        day, op, high, low, current, volume = rows[0]
        previous = rows[1][4]
        diff = Decimal(current) - Decimal(previous)
        values = [
            symbol,
            op,
            high,
            low,
            current,
            volume,
            day,
            previous,
            f"{diff:.4f}",
            f"{diff / Decimal(previous):.4%}",
        ]
        if as_csv:
            return csv_response(
                [
                    "symbol",
                    "open",
                    "high",
                    "low",
                    "price",
                    "volume",
                    "latestDay",
                    "previousClose",
                    "change",
                    "changePercent",
                ],
                [values],
            )
        return JSONResponse({"Global Quote": numbered(QUOTE, values, 2)})
    adjusted = mode == "TIME_SERIES_DAILY_ADJUSTED"
    columns = list(COLUMNS)
    if adjusted:
        columns = [
            "open",
            "high",
            "low",
            "close",
            "adjusted close",
            "volume",
            "dividend amount",
            "split coefficient",
        ]
        for row in rows:
            row.insert(5, row[4])
            row.extend(["0.0000", "1.0"])
    if as_csv:
        return csv_response(["timestamp", *(c.replace(" ", "_") for c in columns)], rows)
    info = (
        "Daily Time Series with Splits and Dividend Events"
        if adjusted
        else "Daily Prices (open, high, low, close) and Volumes"
    )
    return JSONResponse(
        {
            "Meta Data": {
                "1. Information": info,
                "2. Symbol": symbol,
                "3. Last Refreshed": rows[0][0],
                "4. Output Size": "Full size" if full else "Compact",
                "5. Time Zone": "US/Eastern",
            },
            "Time Series (Daily)": {row[0]: numbered(columns, row[1:]) for row in rows},
        }
    )


def search(ctx: ProviderContext, query: str, as_csv: bool) -> Response:
    if not query:
        return JSONResponse(INVALID)
    matches = []
    for sec in ctx.store["securities"]:
        symbol = sec["id"]
        if query not in symbol.casefold() and query not in sec["name"].casefold():
            continue
        canada = symbol.endswith(".TRT")
        score = (
            "1.0000"
            if query == symbol.casefold()
            else "0.9000"
            if symbol.casefold().startswith(query)
            else "0.8000"
        )
        matches.append(
            [
                symbol,
                sec["name"],
                "Equity",
                "Toronto" if canada else "United States",
                "09:30",
                "16:00",
                "UTC-05",
                "CAD" if canada else "USD",
                score,
            ]
        )
    matches.sort(key=lambda row: row[-1], reverse=True)
    if as_csv:
        return csv_response(SEARCH, matches[:10])
    return JSONResponse({"bestMatches": [numbered(SEARCH, row) for row in matches[:10]]})


def exchange(ctx: ProviderContext, src: str, dst: str) -> Response:
    if src not in FX or dst not in FX:
        return JSONResponse(INVALID)
    rate = FX[dst] / FX[src]
    return JSONResponse(
        {
            "Realtime Currency Exchange Rate": {
                "1. From_Currency Code": src,
                "2. From_Currency Name": NAMES[src],
                "3. To_Currency Code": dst,
                "4. To_Currency Name": NAMES[dst],
                "5. Exchange Rate": f"{rate:.8f}",
                "6. Last Refreshed": ctx.clock.now().strftime("%Y-%m-%d %H:%M:%S"),
                "7. Time Zone": "UTC",
                "8. Bid Price": f"{rate - Decimal('0.0001'):.8f}",
                "9. Ask Price": f"{rate + Decimal('0.0001'):.8f}",
            }
        }
    )


class AlphaVantage(Provider):
    name = "alphavantage"
    title = "Alpha Vantage"
    hosts = ("www.alphavantage.co", "alphavantage.co")
    default_port = 44144
    description = "Deterministic equity search, quotes, daily history and currency rates."
    credentials = {"apikey": "demo", "symbol": "HAG001"}

    def __init__(self) -> None:
        super().__init__()

        @self.action("set_price")
        def set_price(ctx: ProviderContext, payload: Record) -> Record:
            """Set the latest close of one synthetic listing."""
            sec = ctx.store["securities"].get(str(payload.get("symbol", "")).upper())
            if not sec:
                raise EmulatorError(404, {"Error Message": "Unknown symbol."})
            try:
                value = Decimal(str(payload["price"]))
                if not value.is_finite() or not Decimal("0.01") <= value <= Decimal("1000000"):
                    raise ValueError
                sec["last"] = f"{value.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP):.4f}"
            except (ValueError, InvalidOperation, KeyError) as exc:
                raise EmulatorError(400, {"Error Message": "Expected a positive price."}) from exc
            return {"symbol": sec["id"], "price": sec["last"]}

    def seed(self, ctx: ProviderContext) -> None:
        issuers = [
            ("HAG", ctx.world.org.name, 0),
            *(("HAG" + c.id[1:], c.name, int(c.id[1:])) for c in ctx.world.clients),
        ]
        for code, name, index in issuers:
            for suffix, ccy in (("", "USD"), (".TRT", "CAD")):
                amount = ((Decimal("100") + index * Decimal("2.50")) * FX[ccy]).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                ctx.store["securities"].put(
                    {"id": code + suffix, "name": name, "initial": str(amount), "last": str(amount)}
                )

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"Information" if status == 429 else "Error Message": message}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/query")
        async def query(request: Request) -> Response:
            q = request.query_params
            key = q.get("apikey") or bearer_token(request)
            if key != ctx.setting("API_KEY", "demo") and not ctx.tokens.resolve(key):
                return JSONResponse({"Information": "The parameter apikey is invalid or missing."})
            mode = q.get("function", "")
            if getattr(request.state, "usage_plan", None) == "free" and (
                mode == "TIME_SERIES_DAILY_ADJUSTED"
                or (mode == "TIME_SERIES_DAILY" and q.get("outputsize") == "full")
            ):
                return JSONResponse(
                    {"Information": "This is a premium endpoint. A premium subscription is required."}
                )
            as_csv = q.get("datatype", "json").lower() == "csv"
            if mode == "SYMBOL_SEARCH":
                return search(ctx, q.get("keywords", "").strip().casefold(), as_csv)
            if mode == "CURRENCY_EXCHANGE_RATE":
                return exchange(ctx, q.get("from_currency", "").upper(), q.get("to_currency", "").upper())
            symbol = q.get("symbol", "").upper()
            if mode not in ("GLOBAL_QUOTE", "TIME_SERIES_DAILY", "TIME_SERIES_DAILY_ADJUSTED") or not symbol:
                return JSONResponse(INVALID)
            sec = ctx.store["securities"].get(symbol)
            if not sec:
                return JSONResponse({"Global Quote": {}} if mode == "GLOBAL_QUOTE" else INVALID)
            return market_data(ctx, sec, mode, q.get("outputsize") == "full", as_csv)


PROVIDER = AlphaVantage()
