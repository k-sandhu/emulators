"""Native Python MCP server for the synthetic Bloomberg Terminal emulator.

All tools call the emulated Bloomberg HTTP API with delegated employee Bearer
authentication so fail-closed ACLs, request journaling, and fault injection always apply.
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

HOST = "bloomberg.emulators.local"


async def _bloomberg_headers(call: McpCallContext) -> dict[str, str]:
    """Build delegated Bearer auth headers for the active MCP caller."""
    if call.access_token:
        return {"Authorization": f"Bearer {call.access_token}", "Accept": "application/json"}
    default_user = call.ctx.world.active_employees[0].id if call.ctx.world.active_employees else "p001"
    user = call.user or default_user
    token = await call.bearer_token(user=user, app_only=False, host=HOST)
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


async def _bbg_api(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    headers = await _bloomberg_headers(call)
    return await call.api_json(
        method,
        path,
        host=HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _list_securities(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bbg_api(
        call,
        "GET",
        "/v1/securities",
        params={
            "q": args.get("query"),
            "industry": args.get("industry"),
            "limit": args.get("limit"),
        },
    )


async def _get_security_description(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticker = quote(str(args["ticker"]), safe="")
    return await _bbg_api(call, "GET", f"/v1/securities/{ticker}")


async def _get_price_chart(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticker = quote(str(args["ticker"]), safe="")
    return await _bbg_api(
        call,
        "GET",
        f"/v1/securities/{ticker}/chart",
        params={"range": args.get("range"), "days": args.get("days")},
    )


async def _get_historical_prices(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticker = quote(str(args["ticker"]), safe="")
    return await _bbg_api(
        call,
        "GET",
        f"/v1/securities/{ticker}/history",
        params={"days": args.get("days")},
    )


async def _get_watchlist(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _bbg_api(call, "GET", "/v1/watchlist")


async def _add_to_watchlist(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bbg_api(call, "POST", "/v1/watchlist", json_body={"ticker": args["ticker"]})


async def _remove_from_watchlist(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticker = quote(str(args["ticker"]), safe="")
    return await _bbg_api(call, "DELETE", f"/v1/watchlist/{ticker}")


async def _run_terminal_command(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"command": args["command"]}
    if args.get("active_security"):
        body["active_security"] = args["active_security"]
    return await _bbg_api(call, "POST", "/v1/commands", json_body=body)


async def _get_command_history(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bbg_api(call, "GET", "/v1/history", params={"limit": args.get("limit")})


async def _get_help(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bbg_api(call, "GET", "/v1/help", params={"topic": args.get("topic")})


async def _read_securities_resource(call: McpCallContext) -> str:
    data = await _bbg_api(call, "GET", "/v1/securities")
    return json.dumps(data, indent=2, ensure_ascii=False)


async def _read_watchlist_resource(call: McpCallContext) -> str:
    data = await _bbg_api(call, "GET", "/v1/watchlist")
    return json.dumps(data, indent=2, ensure_ascii=False)


def _render_equity_research_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    ticker = args.get("ticker") or "HAG"
    text = (
        f"Prepare a concise Bloomberg Terminal research brief for `{ticker} US Equity`.\n"
        f"1. Call `get_security_description` for `{ticker}` (DES) to review quote tape, issuer profile, and valuation.\n"
        f"2. Call `get_price_chart` for `{ticker}` with `range='3M'` (GP) to inspect trend and SMA-10.\n"
        f"3. Call `get_historical_prices` for `{ticker}` with `days=10` (HP) to check recent sessions.\n"
        f"4. Optionally add `{ticker}` to the user's watchlist with `add_to_watchlist` (MON)."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


BLOOMBERG_SPEC = McpServerSpec(
    provider="bloomberg",
    server_name="bloomberg-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for the synthetic Bloomberg Terminal emulator "
        "(DES, GP, HP, MON watchlist management, command execution, history, and help) "
        "backed directly by authenticated HTTP endpoints."
    ),
    instructions=(
        "Use `list_securities` or `bloomberg://securities` to discover synthetic US Equity tickers "
        "(HAG, HAG001..HAG024), `get_security_description` for DES, `get_price_chart` for GP, "
        "`get_historical_prices` for HP, `get_watchlist`/`add_to_watchlist`/`remove_from_watchlist` "
        "for MON, and `run_terminal_command` to execute Bloomberg syntax directly."
    ),
    tools=[
        tool(
            "list_securities",
            "List or search synthetic US Equity securities available in the Bloomberg Terminal.",
            _list_securities,
            {
                "query": {
                    "type": "string",
                    "description": "Optional substring filter on ticker, issuer name, or industry.",
                },
                "industry": {
                    "type": "string",
                    "description": "Optional industry filter.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of securities to return (1-200).",
                },
            },
        ),
        tool(
            "get_security_description",
            "Fetch DES Security Description, live quote, identifiers, and issuer fundamentals for a ticker.",
            _get_security_description,
            {
                "ticker": {
                    "type": "string",
                    "description": "Ticker or Bloomberg security string (e.g. 'HAG' or 'HAG001 US Equity').",
                },
            },
            "ticker",
        ),
        tool(
            "get_price_chart",
            "Fetch GP historical OHLCV price series, SMA-10 overlay, and period summary for a ticker.",
            _get_price_chart,
            {
                "ticker": {
                    "type": "string",
                    "description": "Ticker or Bloomberg security string (e.g. 'HAG001').",
                },
                "range": {
                    "type": "string",
                    "enum": ["1M", "3M", "6M", "1Y"],
                    "description": "Chart timeframe preset (default '3M').",
                },
                "days": {
                    "type": "integer",
                    "description": "Optional explicit trading day count (1-252), overriding range.",
                },
            },
            "ticker",
        ),
        tool(
            "get_historical_prices",
            "Fetch HP daily historical OHLCV price table (newest first) for a ticker.",
            _get_historical_prices,
            {
                "ticker": {
                    "type": "string",
                    "description": "Ticker or Bloomberg security string (e.g. 'HAG001').",
                },
                "days": {
                    "type": "integer",
                    "description": "Number of trading days to return (1-252, default 30).",
                },
            },
            "ticker",
        ),
        tool(
            "get_watchlist",
            "Retrieve the authenticated employee's MON watchlist enriched with live quotes.",
            _get_watchlist,
            {},
        ),
        tool(
            "add_to_watchlist",
            "Add a synthetic US Equity security to the authenticated employee's MON watchlist.",
            _add_to_watchlist,
            {
                "ticker": {
                    "type": "string",
                    "description": "Ticker or Bloomberg security string to add (e.g. 'HAG005 US Equity').",
                },
            },
            "ticker",
        ),
        tool(
            "remove_from_watchlist",
            "Remove a security from the authenticated employee's MON watchlist.",
            _remove_from_watchlist,
            {
                "ticker": {
                    "type": "string",
                    "description": "Ticker or Bloomberg security string to remove.",
                },
            },
            "ticker",
        ),
        tool(
            "run_terminal_command",
            "Execute a Bloomberg Terminal command (e.g. 'HAG001 US Equity DES', 'GP 3M', 'HP 10', 'MON ADD HAG005', 'HELP').",
            _run_terminal_command,
            {
                "command": {
                    "type": "string",
                    "description": "Terminal command string to execute.",
                },
                "active_security": {
                    "type": "string",
                    "description": "Optional active security context for function-only commands like 'GP' or 'HP'.",
                },
            },
            "command",
        ),
        tool(
            "get_command_history",
            "Retrieve the authenticated employee's Bloomberg Terminal command history.",
            _get_command_history,
            {
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of recent command entries to return (1-100).",
                },
            },
        ),
        tool(
            "get_help",
            "Retrieve the Bloomberg Terminal command reference and keyboard shortcuts.",
            _get_help,
            {
                "topic": {
                    "type": "string",
                    "description": "Optional function mnemonic to filter (DES, GP, HP, MON, SECF, HISTORY, HELP).",
                },
            },
        ),
    ],
    resources=[
        McpResource(
            uri="bloomberg://securities",
            name="Bloomberg synthetic securities",
            description="All synthetic US Equity securities derived from Halcyon Advisory Group and its clients.",
            mime_type="application/json",
            reader=_read_securities_resource,
        ),
        McpResource(
            uri="bloomberg://watchlist",
            name="Bloomberg MON watchlist",
            description="The active employee's personal MON watchlist with live synthetic quotes.",
            mime_type="application/json",
            reader=_read_watchlist_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="equity_research_brief",
            description="Run DES, GP, and HP on a synthetic US Equity and summarize findings.",
            arguments=[
                McpPromptArgument(
                    name="ticker",
                    description="Synthetic equity ticker (e.g. HAG or HAG001).",
                    required=False,
                ),
            ],
            renderer=_render_equity_research_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"bloomberg": BLOOMBERG_SPEC}
