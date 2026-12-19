"""Native Python MCP 2025-03-26 server spec for the cryptomarkets provider.

All tools and resources call the provider's real emulated Binance Spot and Deribit HTTP
endpoints via :class:`McpCallContext` so journalling, faults, and reset apply identically.
"""

from __future__ import annotations

import json
from typing import Any

from emulators.mcp.protocol import (
    McpCallContext,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServerSpec,
    McpTool,
)

_BINANCE_HOST = "api.binance.com"
_DERIBIT_HOST = "www.deribit.com"


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _json_str(value: Any) -> str:
    return json.dumps(value, indent=2, default=str, ensure_ascii=False)


def _bool_str(value: bool) -> str:
    return "true" if value else "false"


async def _binance_exchange_info(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "symbol": str(args["symbol"]).upper() if args.get("symbol") else None,
        "permissions": args.get("permissions"),
    }
    if args.get("symbols"):
        params["symbols"] = json.dumps([str(s).upper() for s in args["symbols"]])
    if "show_permission_sets" in args and args["show_permission_sets"] is not None:
        params["showPermissionSets"] = _bool_str(bool(args["show_permission_sets"]))
    return await c.api_json("GET", "/api/v3/exchangeInfo", host=_BINANCE_HOST, params=params)


async def _binance_klines(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v3/klines",
        host=_BINANCE_HOST,
        params={
            "symbol": str(args["symbol"]).upper(),
            "interval": str(args.get("interval", "1d")),
            "limit": args.get("limit"),
            "startTime": args.get("start_time"),
            "endTime": args.get("end_time"),
        },
    )


async def _binance_agg_trades(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v3/aggTrades",
        host=_BINANCE_HOST,
        params={
            "symbol": str(args["symbol"]).upper(),
            "limit": args.get("limit"),
            "fromId": args.get("from_id"),
            "startTime": args.get("start_time"),
            "endTime": args.get("end_time"),
        },
    )


async def _deribit_get_instruments(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "currency": str(args["currency"]).upper(),
        "kind": args.get("kind", "option"),
    }
    if "expired" in args and args["expired"] is not None:
        params["expired"] = _bool_str(bool(args["expired"]))
    return await c.api_json("GET", "/api/v2/public/get_instruments", host=_DERIBIT_HOST, params=params)


async def _deribit_get_book_summary(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/public/get_book_summary_by_currency",
        host=_DERIBIT_HOST,
        params={
            "currency": str(args["currency"]).upper(),
            "kind": args.get("kind", "option"),
        },
    )


async def _deribit_get_index_price(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/public/get_index_price",
        host=_DERIBIT_HOST,
        params={"index_name": str(args["index_name"]).lower()},
    )


async def _set_simulated_price(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/_emulator/actions/set_price",
        host=_BINANCE_HOST,
        json_body={"symbol": str(args["symbol"]).upper(), "price": str(args["price"])},
    )


async def _market_overview_resource(c: McpCallContext) -> str:
    exchange = await c.api_json(
        "GET",
        "/api/v3/exchangeInfo",
        host=_BINANCE_HOST,
        params={"permissions": "SPOT", "showPermissionSets": "false"},
    )
    btc_idx = await c.api_json(
        "GET",
        "/api/v2/public/get_index_price",
        host=_DERIBIT_HOST,
        params={"index_name": "btc_usd"},
    )
    eth_idx = await c.api_json(
        "GET",
        "/api/v2/public/get_index_price",
        host=_DERIBIT_HOST,
        params={"index_name": "eth_usd"},
    )
    return _json_str(
        {
            "symbol_count": len(exchange.get("symbols", [])),
            "btc_usd": btc_idx.get("result", {}),
            "eth_usd": eth_idx.get("result", {}),
        }
    )


CRYPTOMARKETS_SPEC = McpServerSpec(
    provider="cryptomarkets",
    server_name="cryptomarkets-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by the emulated public Binance Spot "
        "(/api/v3/exchangeInfo, /api/v3/klines, /api/v3/aggTrades) and Deribit "
        "(/api/v2/public/get_instruments, get_book_summary_by_currency, get_index_price) HTTP APIs."
    ),
    instructions=(
        "Use cryptomarkets MCP tools to query synthetic Binance Spot symbols, klines, and "
        "aggregate trades alongside Deribit inverse BTC/ETH option specs, books, and indexes."
    ),
    tools=[
        McpTool(
            name="binance_exchange_info",
            description="Retrieve Binance Spot exchange metadata and trading symbol definitions.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Single symbol filter (e.g. 'BTCUSDT')."},
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of symbols to filter.",
                    },
                    "permissions": {"type": "string", "description": "Permission filter (e.g. 'SPOT')."},
                    "show_permission_sets": {
                        "type": "boolean",
                        "description": "Include permissionSets on each symbol (default true).",
                    },
                },
            },
            handler=_binance_exchange_info,
        ),
        McpTool(
            name="binance_klines",
            description="Retrieve Binance OHLCV candlestick bars for a spot symbol.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Spot symbol (e.g. 'BTCUSDT', 'ETHUSDT')."},
                    "interval": {"type": "string", "description": "Candle interval (e.g. '1d', '1h')."},
                    "limit": {"type": "integer", "description": "Number of bars to return (1-1000)."},
                    "start_time": {"type": "integer", "description": "Inclusive start time in epoch ms."},
                    "end_time": {"type": "integer", "description": "Inclusive end time in epoch ms."},
                },
                "required": ["symbol"],
            },
            handler=_binance_klines,
        ),
        McpTool(
            name="binance_agg_trades",
            description="Retrieve compressed aggregate trades for a Binance spot symbol.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Spot symbol (e.g. 'BTCUSDT')."},
                    "limit": {"type": "integer", "description": "Number of trades to return (1-1000)."},
                    "from_id": {"type": "integer", "description": "Inclusive aggregate trade ID cursor."},
                    "start_time": {"type": "integer", "description": "Inclusive start time in epoch ms."},
                    "end_time": {"type": "integer", "description": "Inclusive end time in epoch ms."},
                },
                "required": ["symbol"],
            },
            handler=_binance_agg_trades,
        ),
        McpTool(
            name="deribit_get_instruments",
            description="List Deribit inverse option instrument specifications for BTC or ETH.",
            input_schema={
                "type": "object",
                "properties": {
                    "currency": {
                        "type": "string",
                        "enum": ["BTC", "ETH", "any"],
                        "description": "Option underlying currency.",
                    },
                    "kind": {"type": "string", "description": "Instrument kind (default 'option')."},
                    "expired": {
                        "type": "boolean",
                        "description": "Return expired instruments (default false).",
                    },
                },
                "required": ["currency"],
            },
            handler=_deribit_get_instruments,
        ),
        McpTool(
            name="deribit_get_book_summary",
            description="Retrieve Deribit option order book summaries for BTC or ETH.",
            input_schema={
                "type": "object",
                "properties": {
                    "currency": {
                        "type": "string",
                        "enum": ["BTC", "ETH"],
                        "description": "Option underlying currency.",
                    },
                    "kind": {"type": "string", "description": "Instrument kind (default 'option')."},
                },
                "required": ["currency"],
            },
            handler=_deribit_get_book_summary,
        ),
        McpTool(
            name="deribit_get_index_price",
            description="Retrieve a Deribit USD index price (e.g. 'btc_usd' or 'eth_usd').",
            input_schema={
                "type": "object",
                "properties": {
                    "index_name": {
                        "type": "string",
                        "description": "Deribit index name ('btc_usd' or 'eth_usd').",
                    },
                },
                "required": ["index_name"],
            },
            handler=_deribit_get_index_price,
        ),
        McpTool(
            name="set_simulated_price",
            description="Update a synthetic spot price via the emulator control action.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Spot symbol (e.g. 'BTCUSDT')."},
                    "price": {"type": "string", "description": "New decimal price (e.g. '72000.00')."},
                },
                "required": ["symbol", "price"],
            },
            handler=_set_simulated_price,
        ),
    ],
    resources=[
        McpResource(
            uri="cryptomarkets://market/overview",
            name="Crypto markets overview",
            description="Binance Spot symbol count and Deribit BTC/ETH USD index prices.",
            reader=_market_overview_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="crypto_options_snapshot",
            description="Summarize BTC or ETH spot candles, Deribit index price, and option book skew.",
            arguments=[
                McpPromptArgument(
                    name="currency",
                    description="Underlying coin ('BTC' or 'ETH', default 'BTC').",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Call deribit_get_index_price ({args.get('currency', 'BTC').lower()}_usd), "
                f"deribit_get_instruments and deribit_get_book_summary for {args.get('currency', 'BTC')}, "
                f"and binance_klines for {args.get('currency', 'BTC')}USDT (interval='1d', limit=14) "
                "to produce a concise spot and options surface summary."
            ),
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {
    "cryptomarkets": CRYPTOMARKETS_SPEC,
}
