"""Native Python MCP 2025-03-26 server spec for Yahoo Finance market and fundamentals data."""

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
from emulators.mcp.servers._tools import tool


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _json_str(value: Any) -> str:
    return json.dumps(value, indent=2, default=str, ensure_ascii=False)


async def _yf_get_chart(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = quote(str(args["symbol"]).strip().upper(), safe="")
    params: dict[str, Any] = {
        "interval": args.get("interval", "1d"),
        "range": args.get("range"),
        "period1": args.get("period1"),
        "period2": args.get("period2"),
        "events": args.get("events"),
    }
    return await c.api_json("GET", f"/v8/finance/chart/{symbol}", params=params)


async def _yf_get_fundamentals_timeseries(c: McpCallContext, args: dict[str, Any]) -> Any:
    symbol = quote(str(args["symbol"]).strip().upper(), safe="")
    raw_types = args["type"]
    if isinstance(raw_types, list):
        raw_types = ",".join(str(item) for item in raw_types)
    params: dict[str, Any] = {
        "type": str(raw_types),
        "period1": args.get("period1"),
        "period2": args.get("period2"),
    }
    return await c.api_json(
        "GET",
        f"/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}",
        params=params,
    )


async def _yf_set_simulated_price(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/_emulator/actions/set_price",
        json_body={"symbol": str(args["symbol"]).strip().upper(), "price": str(args["price"])},
    )


async def _yf_market_overview_resource(c: McpCallContext) -> str:
    hag = await c.api_json("GET", "/v8/finance/chart/HAG", params={"interval": "1d", "range": "5d"})
    hag_to = await c.api_json("GET", "/v8/finance/chart/HAG.TO", params={"interval": "1d", "range": "5d"})
    vix = await c.api_json("GET", "/v8/finance/chart/%5EVIX", params={"interval": "1d", "range": "5d"})
    return _json_str({"HAG": hag, "HAG.TO": hag_to, "^VIX": vix})


async def _overview(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return json.loads(await _yf_market_overview_resource(c))


async def _corporate_actions(c: McpCallContext, args: dict[str, Any]) -> Any:
    chart = await _yf_get_chart(c, {"symbol": args["symbol"], "range": "5y", "events": "div,splits"})
    return chart["chart"]["result"][0].get("events", {})


YAHOOFINANCE_SPEC = McpServerSpec(
    provider="yahoofinance",
    server_name="yahoofinance-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by the public read-only Yahoo Finance v8 chart "
        "API (/v8/finance/chart/{symbol}), fundamentals timeseries API "
        "(/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}), and local set_price action."
    ),
    instructions=(
        "Use Yahoo Finance MCP tools to query deterministic OHLCV charts, dividends/splits, "
        "volatility indices (^VIX, ^VIX3M), and annual fundamentals time series."
    ),
    tools=[
        tool("get_market_overview", "Compare recent US, Canadian and volatility charts.", _overview, {}),
        tool(
            "get_corporate_actions",
            "Read five years of simulated dividends and splits.",
            _corporate_actions,
            {"symbol": {"type": "string", "minLength": 1}},
            "symbol",
        ),
        McpTool(
            name="get_chart",
            description="Retrieve Yahoo Finance v8 OHLCV chart bars, metadata, adjclose, and events.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "Ticker symbol (e.g. 'HAG', 'HAG001', 'HAG.TO', '^VIX', '^VIX3M').",
                    },
                    "interval": {
                        "type": "string",
                        "description": "Bar interval ('1m', '5m', '1d', '1wk', '1mo'). Defaults to '1d'.",
                    },
                    "range": {
                        "type": "string",
                        "description": "Lookback range ('1d', '5d', '1mo', '1y', '5y', 'ytd', 'max').",
                    },
                    "period1": {
                        "type": "integer",
                        "description": "Optional start Unix timestamp in seconds.",
                    },
                    "period2": {
                        "type": "integer",
                        "description": "Optional end Unix timestamp in seconds.",
                    },
                    "events": {
                        "type": "string",
                        "description": "Optional comma-separated events (e.g. 'div,splits').",
                    },
                },
                "required": ["symbol"],
            },
            handler=_yf_get_chart,
        ),
        McpTool(
            name="get_fundamentals_timeseries",
            description="Retrieve Yahoo Finance fundamentals timeseries for comma-separated keys.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "Equity ticker symbol (e.g. 'HAG', 'HAG001', 'HAG.TO').",
                    },
                    "type": {
                        "type": "string",
                        "description": "Comma-separated keys (e.g. 'annualTotalRevenue,annualNetIncome').",
                    },
                    "period1": {
                        "type": "integer",
                        "description": "Optional start Unix timestamp in seconds.",
                    },
                    "period2": {
                        "type": "integer",
                        "description": "Optional end Unix timestamp in seconds.",
                    },
                },
                "required": ["symbol", "type"],
            },
            handler=_yf_get_fundamentals_timeseries,
        ),
        McpTool(
            name="set_simulated_price",
            description="Update a synthetic listing's latest weekday close via the emulator action.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol to update (e.g. 'HAG')."},
                    "price": {"type": "string", "description": "New closing price (e.g. '112.50')."},
                },
                "required": ["symbol", "price"],
            },
            handler=_yf_set_simulated_price,
        ),
    ],
    resources=[
        McpResource(
            uri="yahoofinance://market/overview",
            name="Yahoo Finance synthetic market snapshot",
            description="Five-day charts for HAG, HAG.TO, and ^VIX.",
            reader=_yf_market_overview_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="yahoofinance_equity_review",
            description="Review chart history, corporate events, and annual fundamentals for a ticker.",
            arguments=[
                McpPromptArgument(
                    name="symbol",
                    description="Ticker symbol to review (default HAG).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                "Call get_chart (range='5y', interval='1d', events='div,splits') and "
                "get_fundamentals_timeseries (type='annualTotalRevenue,annualNetIncome,annualFreeCashFlow') "
                f"for {args.get('symbol', 'HAG')} to summarize performance and fundamentals."
            ),
        ),
    ],
)


SPECS: dict[str, McpServerSpec] = {
    "yahoofinance": YAHOOFINANCE_SPEC,
}
