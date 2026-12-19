"""Public read-only market reference files (Cboe, FINRA Reg SHO, iShares) and ApeWisdom sentiment."""

from __future__ import annotations

import csv
import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from email.utils import format_datetime
from io import StringIO

from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import utc
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

ISHARES_FUND = "iShares MSCI ACWI ex U.S. ETF"
ISHARES_EXCHANGE = "London Stock Exchange"
ISHARES_HEADER = [
    "Ticker",
    "Name",
    "Sector",
    "Asset Class",
    "Market Value",
    "Weight (%)",
    "Notional Value",
    "Quantity",
    "Price",
    "Location",
    "Exchange",
    "Currency",
    "FX Rate",
    "Market Currency",
    "Accrual Date",
]
FINRA_HEADER = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"
FINRA_FILE_RE = re.compile(r"^CNMSshvol(\d{8})\.txt$")
APEWISDOM_PAGE_SIZE = 10
BOARDS: tuple[str, ...] = (
    "all",
    "all-stocks",
    "all-crypto",
    "wallstreetbets",
    "stocks",
    "investing",
    "options",
    "pennystocks",
    "spac",
    "superstonk",
    "4chan",
)
_BOARD_SET = frozenset(BOARDS)


def _anchor_weekday(anchor: datetime) -> date:
    day = utc(anchor).date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _as_of_date(ctx: ProviderContext) -> date:
    raw = ctx.store.meta.get("as_of_date")
    if isinstance(raw, str):
        return date.fromisoformat(raw)
    return _anchor_weekday(ctx.world.anchor)


def _last_modified(day: date) -> str:
    return format_datetime(datetime(day.year, day.month, day.day, 21, 0, 0, tzinfo=UTC), usegmt=True)


def _daily_volumes(symbol: str, day: date) -> tuple[int, int, int]:
    seed_val = int(stable_hash(symbol, day.isoformat(), "vol", length=8), 16)
    total = 250_000 + seed_val % 2_250_000
    short_ratio = 25 + (seed_val >> 8) % 31  # 25%..55%
    short_vol = max(1, (total * short_ratio) // 100)
    exempt_ratio = (seed_val >> 16) % 4  # 0%..3%
    exempt_vol = (short_vol * exempt_ratio) // 100
    return short_vol, exempt_vol, total


def _cboe_csv(ctx: ProviderContext) -> Response:
    day = _as_of_date(ctx)
    rows = sorted(
        ctx.store["securities"].values(),
        key=lambda rec: (-int(rec["options_volume"]), rec["id"]),
    )
    buf = StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Symbol", "Call/Put", "Volume"])
    for rec in rows:
        volume = int(rec["options_volume"])
        calls = volume * 3 // 5
        writer.writerow([rec["id"], "C", calls])
        writer.writerow([rec["id"], "P", volume - calls])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Last-Modified": _last_modified(day)},
    )


def _finra_txt(ctx: ProviderContext, filename: str, provider: MarketFiles) -> Response:
    match = FINRA_FILE_RE.fullmatch(filename)
    if match is None:
        raise EmulatorError(404, provider.error_body(404, "NotFound", f"File '{filename}' not found."))
    day_str = match.group(1)
    try:
        req_date = datetime.strptime(day_str, "%Y%m%d").date()
    except ValueError as exc:
        raise EmulatorError(
            404, provider.error_body(404, "NotFound", f"Invalid date in '{filename}'.")
        ) from exc

    anchor_day = _as_of_date(ctx)
    if req_date.weekday() >= 5 or req_date > anchor_day:
        raise EmulatorError(
            404,
            provider.error_body(404, "NotFound", f"No Reg SHO file published for {req_date.isoformat()}."),
        )

    lines = [FINRA_HEADER]
    for rec in sorted(ctx.store["securities"].values(), key=lambda r: r["id"]):
        symbol = rec["id"]
        if req_date == anchor_day:
            short_vol = int(rec["short_volume"])
            exempt_vol = int(rec["short_exempt_volume"])
            total_vol = int(rec["total_volume"])
        else:
            short_vol, exempt_vol, total_vol = _daily_volumes(symbol, req_date)
        market = rec.get("market", "B,Q,N")
        lines.append(f"{day_str}|{symbol}|{short_vol}|{exempt_vol}|{total_vol}|{market}")

    return Response(
        "\n".join(lines) + "\n",
        media_type="text/plain",
        headers={"Last-Modified": _last_modified(req_date)},
    )


def _ishares_csv(ctx: ProviderContext) -> Response:
    day = _as_of_date(ctx)
    valued: list[tuple[Record, Decimal]] = []
    for rec in ctx.store["securities"].values():
        price = Decimal(str(rec["price"]))
        qty = Decimal(int(rec["quantity"]))
        mv = (price * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        valued.append((rec, mv))
    valued.sort(key=lambda item: (-item[1], item[0]["id"]))

    total_mv = sum((mv for _, mv in valued), Decimal("0.00"))
    weights: list[Decimal] = []
    if total_mv > 0:
        for _, mv in valued:
            pct = (mv * Decimal("100") / total_mv).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            weights.append(pct)
        diff = Decimal("100.00") - sum(weights, Decimal("0.00"))
        if weights and diff != 0:
            weights[0] += diff
    else:
        weights = [Decimal("0.00") for _ in valued]

    buf = StringIO(newline="")
    buf.write(f"{ISHARES_FUND}\n")
    buf.write(f'Holdings as of,"{day.strftime("%b %d, %Y")}"\n')
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(ISHARES_HEADER)
    for (rec, mv), weight in zip(valued, weights, strict=True):
        price = Decimal(str(rec["price"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        writer.writerow(
            [
                rec["id"],
                rec["name"],
                rec["sector"],
                rec.get("asset_class", "Equity"),
                f"{mv:.2f}",
                f"{weight:.2f}",
                f"{mv:.2f}",
                str(int(rec["quantity"])),
                f"{price:.2f}",
                rec["location"],
                rec.get("exchange", ISHARES_EXCHANGE),
                rec.get("currency", "USD"),
                "1.00",
                rec.get("currency", "USD"),
                "",
            ]
        )

    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Last-Modified": _last_modified(day)},
    )


def _apewisdom_page(ctx: ProviderContext, board: str, page: int, provider: MarketFiles) -> JSONResponse:
    if board not in _BOARD_SET:
        raise EmulatorError(404, provider.error_body(404, "NotFound", f"Unknown board '{board}'."))
    if page < 1:
        raise EmulatorError(400, provider.error_body(400, "BadRequest", "Page must be >= 1."))

    scaled: list[Record] = []
    for rec in ctx.store["securities"].values():
        symbol = rec["id"]
        mentions = int(rec["mentions"])
        mentions_24h = int(rec["mentions_24h_ago"])
        upvotes = int(rec["upvotes"])
        if board not in ("all", "all-stocks"):
            pct = 30 + int(stable_hash(board, symbol, "board", length=4), 16) % 66
            mentions = (mentions * pct) // 100
            mentions_24h = (mentions_24h * pct) // 100
            upvotes = (upvotes * pct) // 100
        scaled.append(
            {
                "ticker": symbol,
                "name": rec["name"],
                "mentions": mentions,
                "upvotes": upvotes,
                "mentions_24h_ago": mentions_24h,
            }
        )

    prev_order = sorted(scaled, key=lambda r: (-r["mentions_24h_ago"], r["ticker"]))
    rank_24h = {r["ticker"]: idx for idx, r in enumerate(prev_order, start=1)}

    curr_order = sorted(scaled, key=lambda r: (-r["mentions"], r["ticker"]))
    ranked = [
        {
            "rank": idx,
            "ticker": r["ticker"],
            "name": r["name"],
            "mentions": r["mentions"],
            "upvotes": r["upvotes"],
            "rank_24h_ago": rank_24h[r["ticker"]],
            "mentions_24h_ago": r["mentions_24h_ago"],
        }
        for idx, r in enumerate(curr_order, start=1)
    ]

    count = len(ranked)
    pages = (count + APEWISDOM_PAGE_SIZE - 1) // APEWISDOM_PAGE_SIZE if count else 0
    start = (page - 1) * APEWISDOM_PAGE_SIZE
    return JSONResponse(
        {
            "count": count,
            "pages": pages,
            "current_page": page,
            "results": ranked[start : start + APEWISDOM_PAGE_SIZE],
        }
    )


class MarketFiles(Provider):
    name = "marketfiles"
    title = "Market Reference Files"
    hosts = ("www.cboe.com", "cdn.finra.org", "www.ishares.com", "apewisdom.io")
    default_port = 44176
    description = (
        "Public read-only market reference CSV/TXT files (Cboe, FINRA Reg SHO, iShares) "
        "and ApeWisdom social sentiment pagination."
    )
    credentials = {}

    def seed(self, ctx: ProviderContext) -> None:
        day = _anchor_weekday(ctx.world.anchor)
        ctx.store.meta["as_of_date"] = day.isoformat()

        issuers: list[tuple[str, str, int, str, str, str]] = [
            (
                "HAG",
                ctx.world.org.name,
                0,
                ctx.world.org.address.country,
                ctx.world.org.address.country_code,
                ctx.world.org.industry,
            )
        ]
        for fallback_idx, client in enumerate(ctx.world.clients, start=1):
            suffix = (
                client.id[1:] if len(client.id) > 1 and client.id[1:].isdigit() else f"{fallback_idx:03d}"
            )
            index = int(suffix)
            issuers.append(
                (
                    f"HAG{suffix}",
                    client.name,
                    index,
                    client.address.country,
                    client.address.country_code,
                    client.industry,
                )
            )

        for symbol, name, index, country, country_code, sector in issuers:
            price = (Decimal("100") + Decimal("2.50") * index).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            seed_val = int(stable_hash(symbol, day.isoformat(), "ref", length=8), 16)
            short_vol, exempt_vol, total_vol = _daily_volumes(symbol, day)
            options_volume = 1_200 + seed_val % 25_000
            quantity = 1_000 + (seed_val >> 6) % 9_000
            mentions = 20 + (seed_val >> 10) % 480
            mentions_24h = 10 + (seed_val >> 16) % 400
            upvotes = mentions * (3 + (seed_val >> 22) % 10)
            ctx.store["securities"].put(
                {
                    "id": symbol,
                    "name": name,
                    "index": index,
                    "price": f"{price:.2f}",
                    "currency": "USD",
                    "location": country,
                    "country_code": country_code,
                    "sector": sector,
                    "exchange": ISHARES_EXCHANGE,
                    "asset_class": "Equity",
                    "options_volume": options_volume,
                    "short_volume": short_vol,
                    "short_exempt_volume": exempt_vol,
                    "total_volume": total_vol,
                    "market": "B,Q,N",
                    "quantity": quantity,
                    "mentions": mentions,
                    "mentions_24h_ago": mentions_24h,
                    "upvotes": upvotes,
                }
            )

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": message, "code": code, "status": status}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        provider = self

        @app.get("/us/options/market_statistics/symbol_data/csv/")
        async def cboe_symbol_data() -> Response:
            return _cboe_csv(ctx)

        @app.get("/equity/regsho/daily/{filename}")
        async def finra_regsho(filename: str) -> Response:
            return _finra_txt(ctx, filename, provider)

        @app.get("/us/products/239594/ishares-msci-acwi-ex-u-s-etf/latest-holdings.csv")
        async def ishares_holdings() -> Response:
            return _ishares_csv(ctx)

        @app.get("/api/v1.0/filter/{board}/page/{page}")
        async def apewisdom_filter(board: str, page: int) -> JSONResponse:
            return _apewisdom_page(ctx, board, page, provider)


PROVIDER = MarketFiles()
