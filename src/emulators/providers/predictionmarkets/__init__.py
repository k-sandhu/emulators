"""Synthetic public read-only prediction markets in Polymarket Gamma and Kalshi Trade API v2 dialects."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import FastAPI, Query

from emulators.core.clock import isoformat_z, utc
from emulators.core.errors import EmulatorError
from emulators.core.ids import b64url, b64url_decode, stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

POLY_HOST = "gamma-api.polymarket.com"
KALSHI_HOST = "external-api.kalshi.com"
POLY_COLLECTION = "polymarket_markets"
KALSHI_COLLECTION = "kalshi_markets"
POLY_ORDER_FIELDS = frozenset({"volume24hr", "volumeNum", "liquidityNum", "endDate", "updatedAt", "id"})
FED_STRIKES = ("3.50", "3.75", "4.00", "4.25", "4.50", "4.75")
MACRO_TAG = {"id": "604", "label": "Business & Macro", "slug": "business-macro"}
OTHER_TAG = {"id": "100", "label": "Technology", "slug": "technology"}
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_B64URL_RE = re.compile(r"[A-Za-z0-9_-]+")


def _anchor_weekday(anchor: datetime) -> date:
    """Return the UTC world anchor date rolled back to the nearest weekday (Mon-Fri)."""
    day = utc(anchor).date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _slugify(text: str) -> str:
    return _SLUG_RE.sub("-", text.lower()).strip("-")


def _issuers(ctx: ProviderContext) -> list[tuple[str, str, Decimal]]:
    """Build deterministic HAG (org) and HAG001.. (client) synthetic reference tickers."""
    issuers: list[tuple[str, str, Decimal]] = [("HAG", ctx.world.org.name, Decimal("100.00"))]
    for fallback_idx, client in enumerate(ctx.world.clients, start=1):
        suffix = client.id[1:] if len(client.id) > 1 and client.id[1:].isdigit() else ""
        index = int(suffix) if suffix else fallback_idx
        code = f"HAG{suffix}" if suffix else f"HAG{fallback_idx:03d}"
        price = (Decimal("100") + Decimal("2.50") * index).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        issuers.append((code, client.name, price))
    return issuers


def _pricing(
    key: str, day: date, *, active: bool
) -> tuple[Decimal, Decimal, Decimal, Decimal, float, float, float]:
    """Derive deterministic probability quotes, volumes, and liquidity."""
    noise = int(stable_hash(key, day.isoformat(), length=8), 16)
    yes_cents = 25 + (noise % 51)
    yes_prob = Decimal(yes_cents) / Decimal(100)
    no_prob = Decimal(1) - yes_prob
    bid = (yes_prob - Decimal("0.01")).quantize(Decimal("0.01"))
    ask = (yes_prob + Decimal("0.01")).quantize(Decimal("0.01"))
    vol_total = round(5000.0 + (noise % 95000) + ((noise // 100) % 100) / 100.0, 2)
    if active:
        vol_24h = round(250.0 + (noise % 4500) + ((noise // 17) % 100) / 100.0, 2)
        vol_total = max(vol_total, round(vol_24h * 2.5, 2))
        liquidity = round(10000.0 + (noise % 80000) + ((noise // 31) % 100) / 100.0, 2)
    else:
        vol_24h = 0.0
        liquidity = 0.0
    return yes_prob, no_prob, bid, ask, vol_24h, vol_total, liquidity


def _poly_record(
    *,
    market_id: str,
    question: str,
    slug: str,
    event_id: str,
    event_title: str,
    tag: dict[str, str],
    day: date,
    end_day: date,
    active: bool,
) -> Record:
    yes_prob, no_prob, bid, ask, vol_24h, vol_total, liquidity = _pricing(
        f"poly:{market_id}:{slug}", day, active=active
    )
    end_iso = isoformat_z(datetime.combine(end_day, time(21, 0), tzinfo=UTC))
    updated_iso = isoformat_z(datetime.combine(day, time(16, 0), tzinfo=UTC))
    return {
        "id": market_id,
        "question": question,
        "slug": slug,
        "active": active,
        "closed": not active,
        "acceptingOrders": active,
        "outcomes": json.dumps(["Yes", "No"]),
        "outcomePrices": json.dumps([f"{yes_prob:.2f}", f"{no_prob:.2f}"]),
        "bestBid": float(bid),
        "bestAsk": float(ask),
        "endDate": end_iso,
        "events": [
            {
                "id": event_id,
                "slug": _slugify(event_title),
                "title": event_title,
                "endDate": end_iso,
                "tags": [tag],
            }
        ],
        "volume24hr": vol_24h,
        "volumeNum": vol_total,
        "liquidityNum": liquidity,
        "updatedAt": updated_iso,
    }


def _kalshi_record(
    *,
    ticker: str,
    series_ticker: str,
    event_ticker: str,
    title: str,
    rules_primary: str,
    day: date,
    close_day: date,
    active: bool,
) -> Record:
    yes_prob, _no_prob, bid, ask, vol_24h, vol_total, liquidity = _pricing(
        f"kalshi:{ticker}", day, active=active
    )
    close_iso = isoformat_z(datetime.combine(close_day, time(21, 0), tzinfo=UTC))
    updated_iso = isoformat_z(datetime.combine(day, time(16, 0), tzinfo=UTC))
    return {
        "ticker": ticker,
        "title": title,
        "series_ticker": series_ticker,
        "event_ticker": event_ticker,
        "market_type": "binary",
        "status": "active" if active else "closed",
        "close_time": close_iso,
        "yes_bid_dollars": f"{bid:.4f}",
        "yes_ask_dollars": f"{ask:.4f}",
        "last_price_dollars": f"{yes_prob:.4f}",
        "volume_fp": f"{vol_total:.2f}",
        "volume_24h_fp": f"{vol_24h:.2f}",
        "liquidity_dollars": f"{liquidity:.4f}",
        "rules_primary": rules_primary,
        "updated_time": updated_iso,
    }


def _matches_tag(market: Record, tag_id: str) -> bool:
    if str(market.get("tag_id", "")) == tag_id:
        return True
    return any(
        str(tag.get("id", "")) == tag_id
        for event in market.get("events", [])
        if isinstance(event, dict)
        for tag in event.get("tags", [])
        if isinstance(tag, dict)
    )


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    if not _B64URL_RE.fullmatch(cursor):
        raise EmulatorError(
            400, {"error": {"code": "invalid_cursor", "message": "Invalid pagination cursor."}}
        )
    try:
        offset = int(b64url_decode(cursor).decode("ascii"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise EmulatorError(
            400, {"error": {"code": "invalid_cursor", "message": "Invalid pagination cursor."}}
        ) from exc
    if offset < 0:
        raise EmulatorError(
            400, {"error": {"code": "invalid_cursor", "message": "Invalid pagination cursor."}}
        )
    return offset


def _encode_cursor(offset: int) -> str:
    return b64url(str(offset).encode("ascii"))


def _seed_polymarket(ctx: ProviderContext, day: date, issuers: list[tuple[str, str, Decimal]]) -> None:
    coll = ctx.store[POLY_COLLECTION]
    next_id = 900001
    for i, (code, name, price) in enumerate(issuers):
        end_day = day + timedelta(days=30 + (i % 45))
        question = f"Will {name} ({code}) trade above USD ${price:.2f} by {end_day.isoformat()}?"
        coll.put(
            _poly_record(
                market_id=str(next_id),
                question=question,
                slug=_slugify(f"{code}-above-{price:.2f}-{end_day.isoformat()}"),
                event_id=f"ev-{code.lower()}-{day.strftime('%Y%m')}",
                event_title=f"{name} ({code}) Price Threshold",
                tag=MACRO_TAG,
                day=day,
                end_day=end_day,
                active=True,
            )
        )
        next_id += 1

    macro_end = day + timedelta(days=45)
    macro_specs = (
        (
            f"Will the Federal Reserve lower the target range before {macro_end.isoformat()}?",
            f"fed-rate-cut-{macro_end.isoformat()}",
            "ev-macro-fed",
            "Federal Reserve Policy Outlook",
            MACRO_TAG,
            macro_end,
            True,
        ),
        (
            f"Will US CPI year-over-year inflation finish below 3.0% by {macro_end.isoformat()}?",
            f"us-cpi-below-3-{macro_end.isoformat()}",
            "ev-macro-cpi",
            "US Inflation Outlook",
            MACRO_TAG,
            macro_end,
            True,
        ),
        (
            f"Will US real GDP growth exceed 2.0% for the quarter ending {macro_end.isoformat()}?",
            f"us-gdp-above-2-{macro_end.isoformat()}",
            "ev-macro-gdp",
            "US GDP Growth Outlook",
            MACRO_TAG,
            macro_end,
            True,
        ),
        (
            f"Did {ctx.world.org.name} (HAG) finish above USD $100.00 on "
            f"{(day - timedelta(days=7)).isoformat()}?",
            f"hag-prior-close-{(day - timedelta(days=7)).isoformat()}",
            "ev-hag-closed",
            f"{ctx.world.org.name} Prior Week Close",
            MACRO_TAG,
            day - timedelta(days=7),
            False,
        ),
        (
            f"Will enterprise AI adoption surpass 65% by {macro_end.isoformat()}?",
            f"enterprise-ai-adoption-{macro_end.isoformat()}",
            "ev-tech-ai",
            "Enterprise Technology Adoption",
            OTHER_TAG,
            macro_end,
            True,
        ),
    )
    for question, slug, event_id, event_title, tag, end_day, active in macro_specs:
        coll.put(
            _poly_record(
                market_id=str(next_id),
                question=question,
                slug=slug,
                event_id=event_id,
                event_title=event_title,
                tag=tag,
                day=day,
                end_day=end_day,
                active=active,
            )
        )
        next_id += 1


def _seed_kalshi(ctx: ProviderContext, day: date, issuers: list[tuple[str, str, Decimal]]) -> None:
    coll = ctx.store[KALSHI_COLLECTION]
    open_close_day = day + timedelta(days=30)
    prior_close_day = day - timedelta(days=7)
    fed_event = f"KXFED-{open_close_day.strftime('%y%b').upper()}"
    for strike in FED_STRIKES:
        ticker = f"{fed_event}-T{strike}"
        coll.put(
            _kalshi_record(
                ticker=ticker,
                series_ticker="KXFED",
                event_ticker=fed_event,
                title=f"Fed funds upper bound above {strike}% on {open_close_day.isoformat()}?",
                rules_primary=(
                    "Resolves Yes if the synthetic Federal Reserve target upper bound exceeds "
                    f"{strike}% as of {open_close_day.isoformat()}."
                ),
                day=day,
                close_day=open_close_day,
                active=True,
            ),
            key="ticker",
        )

    closed_event = f"KXFED-{prior_close_day.strftime('%y%b').upper()}"
    closed_ticker = f"{closed_event}-T5.00"
    coll.put(
        _kalshi_record(
            ticker=closed_ticker,
            series_ticker="KXFED",
            event_ticker=closed_event,
            title=f"Fed funds upper bound above 5.00% on {prior_close_day.isoformat()}?",
            rules_primary=(
                f"Historical synthetic market closed after {prior_close_day.isoformat()} settlement window."
            ),
            day=day,
            close_day=prior_close_day,
            active=False,
        ),
        key="ticker",
    )

    hag_event = f"KXHAG-{open_close_day.strftime('%y%b').upper()}"
    for i, (code, name, price) in enumerate(issuers):
        close_day = day + timedelta(days=30 + (i % 45))
        price_token = f"{int(price)}" if price == int(price) else f"{price:.2f}"
        ticker = f"{hag_event}-{code}-{price_token}"
        coll.put(
            _kalshi_record(
                ticker=ticker,
                series_ticker="KXHAG",
                event_ticker=hag_event,
                title=f"{name} ({code}) above USD ${price:.2f} on {close_day.isoformat()}?",
                rules_primary=(
                    f"Resolves Yes if synthetic reference ticker {code} ({name}) closes at or above "
                    f"USD ${price:.2f} on {close_day.isoformat()}."
                ),
                day=day,
                close_day=close_day,
                active=True,
            ),
            key="ticker",
        )


class PredictionMarkets(Provider):
    name = "predictionmarkets"
    title = "Prediction Markets"
    hosts = (POLY_HOST, KALSHI_HOST)
    default_port = 44178
    description = (
        "Deterministic public read-only prediction markets in Polymarket Gamma "
        "and Kalshi Trade API v2 dialects."
    )
    credentials = {}

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Record:
        path = str((scope or {}).get("path", ""))
        if path.startswith("/trade-api/"):
            return {"error": {"code": code.lower(), "message": message}}
        return {"error": message}

    def seed(self, ctx: ProviderContext) -> None:
        day = _anchor_weekday(ctx.world.anchor)
        issuers = _issuers(ctx)
        _seed_polymarket(ctx, day, issuers)
        _seed_kalshi(ctx, day, issuers)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/markets")
        async def polymarket_list_markets(
            tag_id: str | None = None,
            closed: bool | None = None,
            active: bool | None = None,
            order: str | None = None,
            ascending: bool = False,
            limit: int = Query(default=100, ge=1, le=500),
            offset: int = Query(default=0, ge=0),
        ) -> list[Record]:
            rows = ctx.store[POLY_COLLECTION].values()
            if tag_id is not None:
                wanted_tag = tag_id.strip()
                rows = [m for m in rows if _matches_tag(m, wanted_tag)]
            if closed is not None:
                rows = [m for m in rows if bool(m.get("closed")) is closed]
            if active is not None:
                rows = [m for m in rows if bool(m.get("active")) is active]
            if order is not None and order in POLY_ORDER_FIELDS:
                if order in ("volume24hr", "volumeNum", "liquidityNum"):
                    rows.sort(
                        key=lambda m: (float(m.get(order, 0.0)), str(m.get("id", ""))),
                        reverse=not ascending,
                    )
                else:
                    rows.sort(
                        key=lambda m: (str(m.get(order, "")), str(m.get("id", ""))),
                        reverse=not ascending,
                    )
            return rows[offset : offset + limit]

        @app.get("/markets/{market_id}")
        async def polymarket_get_market(market_id: str) -> Record:
            market = ctx.store[POLY_COLLECTION].get(market_id)
            if market is None:
                raise EmulatorError(404, {"error": "Market not found."})
            return market

        @app.get("/trade-api/v2/markets")
        async def kalshi_list_markets(
            status: str | None = None,
            series_ticker: str | None = None,
            event_ticker: str | None = None,
            tickers: str | None = None,
            limit: int = Query(default=100, ge=1, le=1000),
            cursor: str | None = None,
        ) -> Record:
            offset = _decode_cursor(cursor)
            rows = ctx.store[KALSHI_COLLECTION].values()
            if status is not None:
                wanted_status = status.strip().lower()
                if wanted_status in ("open", "active"):
                    rows = [m for m in rows if str(m.get("status", "")).lower() in ("active", "open")]
                else:
                    rows = [m for m in rows if str(m.get("status", "")).lower() == wanted_status]
            if series_ticker is not None:
                wanted_series = series_ticker.strip().upper()
                rows = [
                    m
                    for m in rows
                    if str(m.get("series_ticker", "")).upper() == wanted_series
                    or str(m.get("event_ticker", "")).upper().startswith(f"{wanted_series}-")
                ]
            if event_ticker is not None:
                wanted_event = event_ticker.strip().upper()
                rows = [m for m in rows if str(m.get("event_ticker", "")).upper() == wanted_event]
            if tickers is not None:
                wanted_tickers = {t.strip().upper() for t in tickers.split(",") if t.strip()}
                rows = [m for m in rows if str(m.get("ticker", "")).upper() in wanted_tickers]
            page = rows[offset : offset + limit]
            next_offset = offset + limit
            next_cursor = _encode_cursor(next_offset) if next_offset < len(rows) else ""
            return {"markets": page, "cursor": next_cursor}

        @app.get("/trade-api/v2/markets/{ticker}")
        async def kalshi_get_market(ticker: str) -> Record:
            market = ctx.store[KALSHI_COLLECTION].get(ticker.upper())
            if market is None:
                raise EmulatorError(404, {"error": {"code": "not_found", "message": "Market not found."}})
            return {"market": market}


PROVIDER = PredictionMarkets()
