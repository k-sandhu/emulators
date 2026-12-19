"""Native Python MCP 2025-03-26 server spec for the EODHD market data emulator."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from emulators.mcp.protocol import (
    McpCallContext,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServerSpec,
)
from emulators.mcp.servers._tools import tool

_S, _D = {"type": "string"}, {"type": "string"}
_M = {"type": "string", "enum": ["US", "TO", "LSE"]}


async def _get_eod(c: McpCallContext, args: dict[str, Any]) -> Any:
    sym = quote(str(args["symbol"]).upper(), safe="")
    params = {
        "api_token": await c.bearer_token(),
        "fmt": "json",
        "period": args.get("period", "d"),
        "order": args.get("order", "a"),
        "from": args.get("from_date"),
        "to": args.get("to_date"),
    }
    return await c.api_json("GET", f"/api/eod/{sym}", params=params)


async def _get_bulk(c: McpCallContext, args: dict[str, Any]) -> Any:
    mkt = quote(str(args["market"]).upper(), safe="")
    params = {"api_token": await c.bearer_token(), "fmt": "json", "date": args.get("date")}
    return await c.api_json("GET", f"/api/eod-bulk-last-day/{mkt}", params=params)


async def _latest_close(c: McpCallContext, args: dict[str, Any]) -> Any:
    sym, d = str(args["symbol"]).upper(), args.get("date")
    rows = await _get_eod(c, {"symbol": sym, "order": "d", "from_date": d, "to_date": d})
    return {"symbol": sym, **rows[0]} if rows else {"symbol": sym, "bar": None}


async def _compare_listings(c: McpCallContext, args: dict[str, Any]) -> Any:
    code, d = str(args["code"]).upper(), args.get("date")
    markets = [str(m).upper() for m in (args.get("markets") or ["US", "TO", "LSE"])]
    token = await c.bearer_token()
    listings: dict[str, Any] = {}
    for m in markets:
        sym = quote(f"{code}.{m}", safe="")
        params = {"api_token": token, "fmt": "json", "period": "d", "order": "d", "from": d, "to": d}
        rows = await c.api_json("GET", f"/api/eod/{sym}", params=params)
        listings[m] = rows[0] if rows else None
    resolved = d or next((b["date"] for b in listings.values() if b), None)
    return {"code": code, "date": resolved, "listings": listings}


async def _summarize_market(c: McpCallContext, args: dict[str, Any]) -> Any:
    mkt = str(args["market"]).upper()
    rows = await _get_bulk(c, {"market": mkt, "date": args.get("date")})
    if not rows:
        return {"market": mkt, "date": args.get("date"), "count": 0}
    lo, hi = min(rows, key=lambda r: r["close"]), max(rows, key=lambda r: r["close"])
    return {
        "market": mkt,
        "date": rows[0]["date"],
        "count": len(rows),
        "avg_close": round(sum(r["close"] for r in rows) / len(rows), 2),
        "total_volume": sum(r["volume"] for r in rows),
        "min_close": {"code": lo["code"], "close": lo["close"]},
        "max_close": {"code": hi["code"], "close": hi["close"]},
    }


async def _period_summary(c: McpCallContext, args: dict[str, Any]) -> Any:
    sym = str(args["symbol"]).upper()
    rows = await _get_eod(c, {**args, "symbol": sym, "order": "a"})
    if not rows:
        return {"symbol": sym, "trading_days": 0}
    first, last = rows[0], rows[-1]
    change = round(last["close"] - first["close"], 2)
    return {
        "symbol": sym,
        "start_date": first["date"],
        "end_date": last["date"],
        "trading_days": len(rows),
        "start_close": first["close"],
        "end_close": last["close"],
        "change": change,
        "change_pct": round((change / first["close"]) * 100, 2) if first["close"] else None,
        "high": max(r["high"] for r in rows),
        "low": min(r["low"] for r in rows),
        "total_volume": sum(r["volume"] for r in rows),
    }


async def _us_latest_resource(c: McpCallContext) -> str:
    return json.dumps(await _get_bulk(c, {"market": "US"}), indent=2)


def _brief_prompt(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    code = args.get("code", "HAG")
    return [
        {
            "role": "user",
            "content": {"type": "text", "text": f"Summarize US market breadth and compare {code} listings."},
        }
    ]


_SD = {"symbol": _S, "date": _D}
_RANGE = {"symbol": _S, "from_date": _D, "to_date": _D}
_MKT = {"market": _M, "date": _D}
_CMP = {"code": _S, "markets": {"type": "array", "items": _M}, "date": _D}
_HIST = {
    **_RANGE,
    "order": {"type": "string", "enum": ["a", "d"]},
    "period": {"type": "string", "enum": ["d"]},
}

EODHD_SPEC = McpServerSpec(
    provider="eodhd",
    server_name="eodhd-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom MCP server over EODHD daily historical and bulk endpoints plus summary helpers.",
    instructions="Use EODHD MCP tools to fetch daily OHLCV bars, bulk market snapshots, and summaries.",
    tools=[
        tool("get_eod_history", "Daily EOD OHLCV bars.", _get_eod, _HIST, "symbol"),
        tool("get_bulk_eod", "Bulk EOD snapshot (US/TO/LSE).", _get_bulk, _MKT, "market"),
        tool("get_latest_close", "Latest or dated close.", _latest_close, _SD, "symbol"),
        tool("compare_listings", "Compare US/TO/LSE closes.", _compare_listings, _CMP, "code"),
        tool("summarize_market", "Market breadth and volume.", _summarize_market, _MKT, "market"),
        tool("get_period_summary", "Range return and volume.", _period_summary, _RANGE, "symbol"),
    ],
    resources=[
        McpResource(
            uri="eodhd://markets/us/latest",
            name="EODHD US latest bulk snapshot",
            description="Synthetic US market bulk end-of-day snapshot at the anchor trading day.",
            reader=_us_latest_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="eodhd_market_brief",
            description="Summarize US market breadth and cross-listing pricing for one synthetic issuer.",
            arguments=[McpPromptArgument(name="code", description="Issuer code (default HAG).")],
            renderer=_brief_prompt,
        )
    ],
)

SPECS: dict[str, McpServerSpec] = {"eodhd": EODHD_SPEC}
