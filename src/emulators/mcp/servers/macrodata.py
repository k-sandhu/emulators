"""Native Python MCP 2025-03-26 server spec for the Macro Data provider.

Calls the emulated Bank of Canada Valet and FRED HTTP endpoints via
:class:`McpCallContext` so routing, request journalling, faults, and reset behave
identically to external HTTP clients.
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
    McpTool,
)
from emulators.mcp.servers._tools import tool

_BOC_HOST = "www.bankofcanada.ca"
_FRED_HOST = "fred.stlouisfed.org"


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


async def _get_boc_observations(c: McpCallContext, args: dict[str, Any]) -> Any:
    series = quote(str(args["series"]), safe=".")
    params: dict[str, Any] = {
        "start_date": args.get("start_date"),
        "end_date": args.get("end_date"),
        "recent": args.get("recent"),
        "order_dir": args.get("order_dir"),
    }
    return await c.api_json(
        "GET",
        f"/valet/observations/{series}/json",
        host=_BOC_HOST,
        params=params,
    )


async def _get_fred_csv(c: McpCallContext, args: dict[str, Any]) -> str:
    resp = await c.request(
        "GET",
        "/graph/fredgraph.csv",
        host=_FRED_HOST,
        params={
            "id": str(args.get("id", "DTB3")),
            "cosd": args.get("cosd"),
            "coed": args.get("coed"),
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} on GET /graph/fredgraph.csv: {resp.text[:600]}")
    return resp.text


async def _get_fred_data(c: McpCallContext, args: dict[str, Any]) -> str:
    series = quote(str(args.get("series", "DTB3")), safe=".")
    resp = await c.request(
        "GET",
        f"/data/{series}",
        host=_FRED_HOST,
        params={
            "cosd": args.get("cosd"),
            "coed": args.get("coed"),
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} on GET /data/{series}: {resp.text[:600]}")
    return resp.text


async def _latest_rates_resource(c: McpCallContext) -> str:
    fx = await c.api_json(
        "GET",
        "/valet/observations/FXUSDCAD/json",
        host=_BOC_HOST,
        params={"recent": 5},
    )
    cad_tb = await c.api_json(
        "GET",
        "/valet/observations/TB.CDN.90D.MID/json",
        host=_BOC_HOST,
        params={"recent": 5},
    )
    csv_resp = await c.request(
        "GET",
        "/graph/fredgraph.csv",
        host=_FRED_HOST,
        params={"id": "DTB3"},
    )
    csv_resp.raise_for_status()
    lines = csv_resp.text.strip().splitlines()
    dtb3_tail = lines[-5:] if len(lines) > 5 else lines[1:]
    return json.dumps(
        {
            "FXUSDCAD": fx.get("observations", []),
            "TB.CDN.90D.MID": cad_tb.get("observations", []),
            "DTB3": dtb3_tail,
        },
        indent=2,
    )


async def _latest_rates(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return json.loads(await _latest_rates_resource(c))


async def _spread(c: McpCallContext, _args: dict[str, Any]) -> Any:
    data = await _latest_rates(c, {})
    us = dict(row.split(",") for row in data["DTB3"])
    return [
        {
            "date": row["d"],
            "canada_minus_us_bps": round(100 * (float(row["TB.CDN.90D.MID"]["v"]) - float(us[row["d"]])), 2),
        }
        for row in data["TB.CDN.90D.MID"]
        if row["d"] in us and us[row["d"]] != "."
    ]


MACRODATA_SPEC = McpServerSpec(
    provider="macrodata",
    server_name="macrodata-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom MCP server wrapping the public Bank of Canada Valet JSON endpoint and "
        "FRED DTB3 CSV/HTML endpoints. Neither source ships an official vendor MCP server."
    ),
    instructions=(
        "Use Macro Data MCP tools to query synthetic Bank of Canada Valet FX/T-bill series "
        "and FRED 3-month Treasury bill rates."
    ),
    tools=[
        tool("latest_rates", "Get the latest FX and three-month bill observations.", _latest_rates, {}),
        tool("bill_spread", "Compare Canadian and US three-month bills on matching dates.", _spread, {}),
        McpTool(
            name="get_boc_observations",
            description=(
                "Fetch Bank of Canada Valet JSON observations for FXUSDCAD or TB.CDN.90D.MID "
                "using either recent or start_date/end_date."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "series": {
                        "type": "string",
                        "enum": ["FXUSDCAD", "TB.CDN.90D.MID"],
                        "description": "Bank of Canada Valet series identifier.",
                    },
                    "start_date": {
                        "type": "string",
                        "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Inclusive start date (YYYY-MM-DD). Cannot be combined with recent.",
                    },
                    "end_date": {
                        "type": "string",
                        "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Inclusive end date (YYYY-MM-DD). Cannot be combined with recent.",
                    },
                    "recent": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Number of most recent observations. Cannot be combined with dates.",
                    },
                    "order_dir": {
                        "type": "string",
                        "enum": ["asc", "desc"],
                        "description": "Sort direction by observation date (default asc).",
                    },
                },
                "required": ["series"],
            },
            handler=_get_boc_observations,
        ),
        McpTool(
            name="get_fred_csv",
            description="Fetch FRED CSV observations (observation_date,DTB3) for DTB3.",
            input_schema={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "enum": ["DTB3"],
                        "description": "FRED series identifier (default DTB3).",
                    },
                    "cosd": {
                        "type": "string",
                        "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Optional inclusive start date (YYYY-MM-DD).",
                    },
                    "coed": {
                        "type": "string",
                        "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Optional inclusive end date (YYYY-MM-DD).",
                    },
                },
            },
            handler=_get_fred_csv,
        ),
        McpTool(
            name="get_fred_data",
            description="Fetch FRED HTML series page (/data/DTB3) containing metadata table and <pre> lines.",
            input_schema={
                "type": "object",
                "properties": {
                    "series": {
                        "type": "string",
                        "enum": ["DTB3"],
                        "description": "FRED series identifier (default DTB3).",
                    },
                    "cosd": {
                        "type": "string",
                        "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Optional inclusive start date (YYYY-MM-DD).",
                    },
                    "coed": {
                        "type": "string",
                        "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Optional inclusive end date (YYYY-MM-DD).",
                    },
                },
            },
            handler=_get_fred_data,
        ),
    ],
    resources=[
        McpResource(
            uri="macrodata://rates/latest",
            name="Latest FX and 3-month T-bill rates",
            description="Most recent 5 weekday observations for FXUSDCAD, TB.CDN.90D.MID, and DTB3.",
            reader=_latest_rates_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="macrodata_rate_snapshot",
            description="Summarize the latest USD/CAD exchange rate and Canada/US 3-month T-bill yields.",
            arguments=[
                McpPromptArgument(
                    name="recent",
                    description="Number of recent Bank of Canada observations to inspect (default 5).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Call get_boc_observations for FXUSDCAD and TB.CDN.90D.MID with recent="
                f"{args.get('recent', '5')} and get_fred_csv for DTB3 to summarize current FX and "
                "short-rate levels."
            ),
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {
    "macrodata": MACRODATA_SPEC,
}
