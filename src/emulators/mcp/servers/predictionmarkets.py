"""Native Python MCP 2025-03-26 server spec for the predictionmarkets provider.

Every tool and resource calls the provider's public read-only HTTP endpoints via
:class:`McpCallContext` so routing, journalling, faults, and reset apply uniformly.
"""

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

_POLYMARKET_HOST = "gamma-api.polymarket.com"
_KALSHI_HOST = "external-api.kalshi.com"


def _bool_str(value: bool) -> str:
    return "true" if value else "false"


async def _polymarket_list_markets(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "tag_id": args.get("tag_id"),
        "order": args.get("order"),
        "limit": args.get("limit"),
        "offset": args.get("offset"),
    }
    if args.get("closed") is not None:
        params["closed"] = _bool_str(bool(args["closed"]))
    if args.get("active") is not None:
        params["active"] = _bool_str(bool(args["active"]))
    if args.get("ascending") is not None:
        params["ascending"] = _bool_str(bool(args["ascending"]))
    return await c.api_json("GET", "/markets", host=_POLYMARKET_HOST, params=params)


async def _polymarket_get_market(c: McpCallContext, args: dict[str, Any]) -> Any:
    market_id = quote(str(args["id"]), safe="")
    return await c.api_json("GET", f"/markets/{market_id}", host=_POLYMARKET_HOST)


async def _kalshi_list_markets(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "status": args.get("status"),
        "series_ticker": args.get("series_ticker"),
        "event_ticker": args.get("event_ticker"),
        "tickers": args.get("tickers"),
        "limit": args.get("limit"),
        "cursor": args.get("cursor"),
    }
    return await c.api_json("GET", "/trade-api/v2/markets", host=_KALSHI_HOST, params=params)


async def _kalshi_get_market(c: McpCallContext, args: dict[str, Any]) -> Any:
    ticker = quote(str(args["ticker"]).upper(), safe="")
    return await c.api_json("GET", f"/trade-api/v2/markets/{ticker}", host=_KALSHI_HOST)


async def _overview_resource(c: McpCallContext) -> str:
    poly = await c.api_json(
        "GET",
        "/markets",
        host=_POLYMARKET_HOST,
        params={
            "tag_id": "604",
            "closed": "false",
            "active": "true",
            "order": "volume24hr",
            "ascending": "false",
            "limit": 5,
            "offset": 0,
        },
    )
    kalshi = await c.api_json(
        "GET",
        "/trade-api/v2/markets",
        host=_KALSHI_HOST,
        params={"status": "open", "series_ticker": "KXFED", "limit": 5},
    )
    return json.dumps({"polymarket_top": poly, "kalshi_kxfed": kalshi.get("markets", [])}, indent=2)


async def _overview(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return json.loads(await _overview_resource(c))


PREDICTIONMARKETS_SPEC = McpServerSpec(
    provider="predictionmarkets",
    server_name="predictionmarkets-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom read-only MCP adapter covering the emulated Polymarket Gamma /markets endpoints "
        "and Kalshi Trade API v2 /trade-api/v2/markets endpoints."
    ),
    instructions=(
        "Use these read-only tools to inspect synthetic Polymarket Gamma and Kalshi Trade API v2 "
        "markets seeded from the Halcyon world."
    ),
    tools=[
        tool("market_overview", "Compare top Polymarket and open Kalshi rate markets.", _overview, {}),
        tool(
            "polymarket_list_markets",
            "List synthetic Polymarket Gamma markets with tag, status, sort, and offset paging filters.",
            _polymarket_list_markets,
            {
                "tag_id": {"type": "string", "description": "Optional tag ID filter (e.g. '604')."},
                "closed": {"type": "boolean", "description": "Filter by closed status."},
                "active": {"type": "boolean", "description": "Filter by active status."},
                "order": {
                    "type": "string",
                    "enum": ["volume24hr", "volumeNum", "liquidityNum", "endDate", "updatedAt", "id"],
                },
                "ascending": {"type": "boolean", "description": "Sort ascending when true."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        tool(
            "polymarket_get_market",
            "Retrieve a single synthetic Polymarket Gamma market by ID.",
            _polymarket_get_market,
            {"id": {"type": "string", "description": "Polymarket market ID (e.g. '900001')."}},
            "id",
        ),
        tool(
            "kalshi_list_markets",
            "List synthetic Kalshi Trade API v2 binary markets with status, series, and cursor paging.",
            _kalshi_list_markets,
            {
                "status": {"type": "string", "description": "Market status filter (e.g. 'open', 'closed')."},
                "series_ticker": {"type": "string", "description": "Series ticker (e.g. 'KXFED', 'KXHAG')."},
                "event_ticker": {"type": "string", "description": "Optional event ticker filter."},
                "tickers": {"type": "string", "description": "Optional comma-separated market tickers."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                "cursor": {"type": "string", "description": "Opaque pagination cursor."},
            },
        ),
        tool(
            "kalshi_get_market",
            "Retrieve a single synthetic Kalshi Trade API v2 market by ticker.",
            _kalshi_get_market,
            {"ticker": {"type": "string", "description": "Kalshi market ticker."}},
            "ticker",
        ),
    ],
    resources=[
        McpResource(
            uri="predictionmarkets://markets/overview",
            name="Prediction markets overview",
            description="Top synthetic Polymarket tag 604 markets and open Kalshi KXFED markets.",
            reader=_overview_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="predictionmarkets_snapshot",
            description="Summarize top active Polymarket and Kalshi markets for a series.",
            arguments=[
                McpPromptArgument(
                    name="series_ticker",
                    description="Kalshi series ticker to inspect (default KXFED).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            "Call polymarket_list_markets (tag_id='604', closed=false, active=true, "
                            "order='volume24hr', ascending=false, limit=5) and kalshi_list_markets "
                            f"(status='open', series_ticker='{args.get('series_ticker', 'KXFED')}') "
                            "to summarize implied probabilities and liquidity."
                        ),
                    },
                }
            ],
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"predictionmarkets": PREDICTIONMARKETS_SPEC}
