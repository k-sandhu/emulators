"""Native Python MCP 2025-03-26 server spec for the Nasdaq market data provider."""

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
    McpTool,
)

_API_HOST = "api.nasdaq.com"
_TRADER_HOST = "www.nasdaqtrader.com"


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _json_str(value: Any) -> str:
    return json.dumps(value, indent=2, default=str, ensure_ascii=False)


async def _nasdaq_option_chain(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = quote(str(args["symbol"]).strip().upper(), safe="")
    params: dict[str, Any] = {
        "assetclass": args.get("assetclass", "stocks"),
        "fromdate": args.get("fromdate"),
        "todate": args.get("todate"),
        "limit": args.get("limit"),
        "offset": args.get("offset"),
    }
    return await c.api_json("GET", f"/api/quote/{symbol}/option-chain", host=_API_HOST, params=params)


async def _nasdaq_quote_summary(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = quote(str(args["symbol"]).strip().upper(), safe="")
    return await c.api_json(
        "GET",
        f"/api/quote/{symbol}/summary",
        host=_API_HOST,
        params={"assetclass": args.get("assetclass", "stocks")},
    )


async def _nasdaq_short_interest(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = quote(str(args["symbol"]).strip().upper(), safe="")
    return await c.api_json(
        "GET",
        f"/api/quote/{symbol}/short-interest",
        host=_API_HOST,
        params={"assetClass": args.get("assetclass", "stocks")},
    )


async def _nasdaq_earnings_calendar(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/calendar/earnings",
        host=_API_HOST,
        params={"date": args.get("date")},
    )


async def _nasdaq_company_financials(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = quote(str(args["symbol"]).strip().upper(), safe="")
    return await c.api_json(
        "GET",
        f"/api/company/{symbol}/financials",
        host=_API_HOST,
        params={"frequency": args.get("frequency", 1)},
    )


async def _nasdaq_screen_stocks(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "limit": args.get("limit", 25),
        "offset": args.get("offset", 0),
        "exchange": args.get("exchange"),
        "sector": args.get("sector"),
        "country": args.get("country"),
    }
    if args.get("download"):
        params["download"] = "true"
    return await c.api_json("GET", "/api/screener/stocks", host=_API_HOST, params=params)


async def _nasdaq_symbol_directory(c: McpCallContext, args: dict[str, Any]) -> Any:
    directory = str(args.get("directory", "nasdaqlisted"))
    filename = "otherlisted.txt" if directory == "otherlisted" else "nasdaqlisted.txt"
    return await c.api_json("GET", f"/dynamic/SymDir/{filename}", host=_TRADER_HOST)


async def _nasdaq_screener_resource(c: McpCallContext) -> str:
    data = await c.api_json(
        "GET",
        "/api/screener/stocks",
        host=_API_HOST,
        params={"download": "true", "limit": 25, "offset": 0},
    )
    return _json_str(data)


NASDAQ_SPEC = McpServerSpec(
    provider="nasdaq",
    server_name="nasdaq-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by the public read-only Nasdaq API "
        "(option chains, quote summary, short interest, earnings calendar, company financials, "
        "and stock screener) and Nasdaq Trader pipe-delimited symbol directories."
    ),
    instructions=(
        "Use Nasdaq MCP tools to inspect synthetic US equity quotes, option chains, short interest, "
        "earnings schedules, company financials, stock screener rows, and Nasdaq Trader symbol directories."
    ),
    tools=[
        McpTool(
            name="get_option_chain",
            description="Retrieve the synthetic Nasdaq option chain (calls and puts) for a ticker.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol (e.g. 'HAG' or 'HAG001')."},
                    "assetclass": {
                        "type": "string",
                        "description": "Asset class (default 'stocks').",
                    },
                    "fromdate": {
                        "type": "string",
                        "description": "Optional start expiration date (YYYY-MM-DD).",
                    },
                    "todate": {
                        "type": "string",
                        "description": "Optional end expiration date (YYYY-MM-DD).",
                    },
                    "limit": {"type": "integer", "description": "Maximum rows to return (default 5000)."},
                    "offset": {"type": "integer", "description": "Row offset for pagination."},
                },
                "required": ["symbol"],
            },
            handler=_nasdaq_option_chain,
        ),
        McpTool(
            name="get_quote_summary",
            description="Retrieve Nasdaq quote summary metrics (exchange, market cap, P/E, EPS).",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol (e.g. 'HAG')."},
                    "assetclass": {"type": "string", "description": "Asset class (default 'stocks')."},
                },
                "required": ["symbol"],
            },
            handler=_nasdaq_quote_summary,
        ),
        McpTool(
            name="get_short_interest",
            description="Retrieve semi-monthly short interest history and days-to-cover for a ticker.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol (e.g. 'HAG001')."},
                    "assetclass": {"type": "string", "description": "Asset class (default 'stocks')."},
                },
                "required": ["symbol"],
            },
            handler=_nasdaq_short_interest,
        ),
        McpTool(
            name="get_earnings_calendar",
            description="Retrieve the Nasdaq earnings calendar for a specific YYYY-MM-DD date.",
            input_schema={
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "Optional calendar date (YYYY-MM-DD); defaults to anchor weekday.",
                    },
                },
            },
            handler=_nasdaq_earnings_calendar,
        ),
        McpTool(
            name="get_company_financials",
            description="Retrieve annual (frequency=1) or quarterly (frequency=2) financial statements.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol (e.g. 'HAG')."},
                    "frequency": {
                        "type": "integer",
                        "enum": [1, 2],
                        "description": "1 for annual statements (default), 2 for quarterly.",
                    },
                },
                "required": ["symbol"],
            },
            handler=_nasdaq_company_financials,
        ),
        McpTool(
            name="screen_stocks",
            description="Query the Nasdaq stock screener with optional exchange, sector, or country filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "download": {"type": "boolean", "description": "Include download mode flag."},
                    "limit": {"type": "integer", "description": "Maximum rows to return (default 25)."},
                    "offset": {"type": "integer", "description": "Row offset for pagination (default 0)."},
                    "exchange": {"type": "string", "description": "Exchange filter (e.g. 'NASDAQ')."},
                    "sector": {"type": "string", "description": "Optional sector filter (e.g. 'Finance')."},
                    "country": {"type": "string", "description": "Optional country filter."},
                },
            },
            handler=_nasdaq_screen_stocks,
        ),
        McpTool(
            name="get_symbol_directory",
            description="Fetch the Nasdaq Trader pipe-delimited nasdaqlisted.txt or otherlisted.txt file.",
            input_schema={
                "type": "object",
                "properties": {
                    "directory": {
                        "type": "string",
                        "enum": ["nasdaqlisted", "otherlisted"],
                        "description": "Symbol directory file to fetch (default 'nasdaqlisted').",
                    },
                },
            },
            handler=_nasdaq_symbol_directory,
        ),
    ],
    resources=[
        McpResource(
            uri="nasdaq://market/screener",
            name="Nasdaq stock screener snapshot",
            description="All seeded synthetic US equity listings from the Nasdaq stock screener.",
            reader=_nasdaq_screener_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="nasdaq_equity_snapshot",
            description="Summarize quote fundamentals, options activity, short interest, and financials.",
            arguments=[
                McpPromptArgument(
                    name="symbol",
                    description="Ticker symbol to summarize (default HAG).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Call get_quote_summary, get_option_chain, get_short_interest, and "
                f"get_company_financials for {args.get('symbol', 'HAG')} to compile a concise equity brief."
            ),
        ),
    ],
)


SPECS: dict[str, McpServerSpec] = {
    "nasdaq": NASDAQ_SPEC,
}
