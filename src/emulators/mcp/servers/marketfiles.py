"""Native Python MCP 2025-03-26 server spec for the marketfiles provider.

Every tool calls the emulated public HTTP endpoints via :class:`McpCallContext`
so host routing, request journalling, faults, and reset behave identically to
external HTTP clients.
"""

from __future__ import annotations

import csv
from datetime import timedelta
from typing import Any

from emulators.core.clock import utc
from emulators.mcp.protocol import (
    McpCallContext,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServerSpec,
    McpTool,
)
from emulators.mcp.servers._tools import tool

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
}
_BOARDS = [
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
]


def _default_weekday(c: McpCallContext) -> str:
    raw = c.ctx.store.meta.get("as_of_date")
    if isinstance(raw, str) and len(raw) == 10:
        return raw.replace("-", "")
    day = utc(c.ctx.world.anchor).date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.strftime("%Y%m%d")


def _check_status(method: str, path: str, status_code: int, text: str) -> None:
    if status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} on {method} {path}: {text[:600]}")


async def _get_cboe_symbol_data(c: McpCallContext, _args: dict[str, Any]) -> Any:
    path = "/us/options/market_statistics/symbol_data/csv/"
    resp = await c.request("GET", path, host="www.cboe.com")
    _check_status("GET", path, resp.status_code, resp.text)
    lines = [line for line in resp.text.splitlines() if line]
    return {
        "content_type": resp.headers.get("content-type", ""),
        "last_modified": resp.headers.get("last-modified", ""),
        "row_count": max(0, len(lines) - 1),
        "text": resp.text,
    }


async def _get_finra_short_volume(c: McpCallContext, args: dict[str, Any]) -> Any:
    raw_date = str(args.get("date") or _default_weekday(c)).replace("-", "")
    path = f"/equity/regsho/daily/CNMSshvol{raw_date}.txt"
    resp = await c.request("GET", path, host="cdn.finra.org")
    _check_status("GET", path, resp.status_code, resp.text)
    lines = [line for line in resp.text.splitlines() if line]
    return {
        "date": raw_date,
        "content_type": resp.headers.get("content-type", ""),
        "last_modified": resp.headers.get("last-modified", ""),
        "row_count": max(0, len(lines) - 1),
        "text": resp.text,
    }


async def _get_ishares_holdings(c: McpCallContext, _args: dict[str, Any]) -> Any:
    path = "/us/products/239594/ishares-msci-acwi-ex-u-s-etf/latest-holdings.csv"
    resp = await c.request("GET", path, host="www.ishares.com")
    _check_status("GET", path, resp.status_code, resp.text)
    lines = [line for line in resp.text.splitlines() if line]
    return {
        "content_type": resp.headers.get("content-type", ""),
        "last_modified": resp.headers.get("last-modified", ""),
        "row_count": max(0, len(lines) - 3),
        "text": resp.text,
    }


async def _get_apewisdom_filter(c: McpCallContext, args: dict[str, Any]) -> Any:
    board = str(args.get("board", "all-stocks"))
    page = int(args.get("page", 1))
    return await c.api_json("GET", f"/api/v1.0/filter/{board}/page/{page}", host="apewisdom.io")


async def _volumes(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = args["symbol"].upper()
    cboe = await _get_cboe_symbol_data(c, {})
    finra = await _get_finra_short_volume(c, {})
    return {
        "date": finra["date"],
        "options": [r for r in csv.DictReader(cboe["text"].splitlines()) if r["Symbol"] == symbol],
        "short_sales": [
            r for r in csv.DictReader(finra["text"].splitlines(), delimiter="|") if r["Symbol"] == symbol
        ],
    }


async def _sentiment_resource(c: McpCallContext) -> str:
    resp = await c.request("GET", "/api/v1.0/filter/all-stocks/page/1", host="apewisdom.io")
    _check_status("GET", "/api/v1.0/filter/all-stocks/page/1", resp.status_code, resp.text)
    return resp.text


MARKETFILES_SPEC = McpServerSpec(
    provider="marketfiles",
    server_name="marketfiles-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom MCP server exposing read-only tools over the emulated Cboe, FINRA Reg SHO, "
        "iShares ACWX, and ApeWisdom public market reference HTTP endpoints."
    ),
    instructions=(
        "Use marketfiles MCP tools to fetch synthetic Cboe options volume CSV, FINRA Reg SHO "
        "short-sale volume TXT, iShares ACWX holdings CSV, and ApeWisdom sentiment rankings."
    ),
    tools=[
        tool(
            "symbol_volumes",
            "Compare Cboe and FINRA daily volume rows for a ticker.",
            _volumes,
            {"symbol": {"type": "string", "minLength": 1}},
            "symbol",
        ),
        McpTool(
            name="get_cboe_symbol_data",
            description="Fetch the Cboe options symbol volume CSV with Last-Modified header.",
            input_schema={"type": "object", "properties": {}},
            handler=_get_cboe_symbol_data,
            annotations=_READ_ONLY_ANNOTATIONS,
        ),
        McpTool(
            name="get_finra_short_volume",
            description="Fetch a FINRA Reg SHO CNMS daily short-sale volume pipe-delimited TXT file.",
            input_schema={
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "pattern": r"^(\d{8}|\d{4}-\d{2}-\d{2})$",
                        "description": "Trading date as YYYYMMDD or YYYY-MM-DD (defaults to anchor weekday).",
                    },
                },
            },
            handler=_get_finra_short_volume,
            annotations=_READ_ONLY_ANNOTATIONS,
        ),
        McpTool(
            name="get_ishares_holdings",
            description="Fetch the iShares MSCI ACWI ex U.S. ETF latest holdings CSV.",
            input_schema={"type": "object", "properties": {}},
            handler=_get_ishares_holdings,
            annotations=_READ_ONLY_ANNOTATIONS,
        ),
        McpTool(
            name="get_apewisdom_filter",
            description="Fetch a paginated ApeWisdom social sentiment ranking for a board.",
            input_schema={
                "type": "object",
                "properties": {
                    "board": {
                        "type": "string",
                        "enum": _BOARDS,
                        "description": "ApeWisdom filter board (default all-stocks).",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "1-based page index (default 1).",
                    },
                },
            },
            handler=_get_apewisdom_filter,
            annotations=_READ_ONLY_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="marketfiles://apewisdom/all-stocks/page/1",
            name="ApeWisdom all-stocks page 1",
            description="First page of synthetic ApeWisdom sentiment rankings across all-stocks.",
            mime_type="application/json",
            reader=_sentiment_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="marketfiles_daily_snapshot",
            description=(
                "Collect the full daily reference snapshot across Cboe, FINRA, iShares, and ApeWisdom."
            ),
            arguments=[
                McpPromptArgument(
                    name="date",
                    description="Optional FINRA trading date (YYYYMMDD or YYYY-MM-DD).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            "Call get_cboe_symbol_data, get_finra_short_volume"
                            + (f" (date={args['date']})" if args.get("date") else "")
                            + ", get_ishares_holdings, and get_apewisdom_filter (board=all-stocks, page=1) "
                            "to summarize the daily synthetic market reference snapshot."
                        ),
                    },
                }
            ],
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"marketfiles": MARKETFILES_SPEC}
