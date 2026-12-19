"""Native Python MCP server for the Drake Tax Individual 1040 emulator.

All tools call the emulated Drake Tax REST API over HTTP with Bearer authentication so
delegated preparer ACLs, validation, request journaling, and fault injection apply.
Simulated local workflow only — no actual IRS filing or tax advice.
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

DEFAULT_TOKEN = "drake_halcyon_local"
DRAKE_HOST = "drake.emulators.local"


async def _drake_headers(call: McpCallContext) -> dict[str, str]:
    """Build Bearer auth headers preserving delegated MCP caller identity when present."""
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host=DRAKE_HOST)
        return {"Authorization": f"Bearer {token}"}
    token = call.ctx.setting("TOKEN", DEFAULT_TOKEN) or DEFAULT_TOKEN
    return {"Authorization": f"Bearer {token}"}


async def _drake_api(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    headers = await _drake_headers(call)
    return await call.api_json(
        method,
        path,
        host=DRAKE_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _list_returns(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "q": args.get("q"),
        "status": args.get("status"),
        "filing_status": args.get("filing_status"),
        "tax_year": args.get("tax_year"),
    }
    return await _drake_api(call, "GET", "/api/v1/returns", params=params)


async def _get_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    return await _drake_api(call, "GET", f"/api/v1/returns/{return_id}")


async def _create_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "first_name": args["first_name"],
        "last_name": args["last_name"],
    }
    for key in (
        "tax_year",
        "filing_status",
        "ssn",
        "date_of_birth",
        "occupation",
        "street",
        "city",
        "state",
        "zip_code",
        "email",
        "phone",
        "assigned_preparer_id",
        "notes",
    ):
        if key in args and args[key] is not None:
            body[key] = args[key]
    return await _drake_api(call, "POST", "/api/v1/returns", json_body=body)


async def _get_screen(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    screen_code = quote(str(args["screen_code"]), safe="")
    return await _drake_api(call, "GET", f"/api/v1/returns/{return_id}/screens/{screen_code}")


async def _update_demographics(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    body = {k: v for k, v in args.items() if k != "return_id" and v is not None}
    return await _drake_api(call, "PUT", f"/api/v1/returns/{return_id}/screens/1", json_body=body)


async def _add_w2(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    body = {k: v for k, v in args.items() if k != "return_id" and v is not None}
    return await _drake_api(call, "POST", f"/api/v1/returns/{return_id}/w2", json_body=body)


async def _update_screen(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    screen_code = quote(str(args["screen_code"]), safe="")
    return await _drake_api(
        call,
        "PUT",
        f"/api/v1/returns/{return_id}/screens/{screen_code}",
        json_body=args["data"],
    )


async def _calculate_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    return await _drake_api(call, "POST", f"/api/v1/returns/{return_id}/calculate")


async def _get_diagnostics(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    return await _drake_api(call, "GET", f"/api/v1/returns/{return_id}/diagnostics")


async def _mark_review_ready(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    body: dict[str, Any] = {}
    if args.get("notes") is not None:
        body["notes"] = args["notes"]
    return await _drake_api(call, "POST", f"/api/v1/returns/{return_id}/review-ready", json_body=body)


async def _reopen_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    return_id = quote(str(args["return_id"]), safe="")
    body: dict[str, Any] = {}
    if args.get("reason") is not None:
        body["reason"] = args["reason"]
    return await _drake_api(call, "POST", f"/api/v1/returns/{return_id}/reopen", json_body=body)


async def _read_returns_resource(call: McpCallContext) -> str:
    data = await _drake_api(call, "GET", "/api/v1/returns")
    return json.dumps(data, indent=2, ensure_ascii=False)


def _render_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    return_id = args.get("return_id", "DRK-2025-001")
    text = (
        f"Prepare and review simulated Individual Form 1040 return `{return_id}` in Drake Tax.\n"
        f"1. Call `get_return` for `{return_id}` to inspect Screen 1 demographics and Screen W2 statements.\n"
        f"2. Resolve any missing fields via `update_demographics` or `add_w2` / `update_screen`.\n"
        f"3. Call `calculate_return` and inspect simulated 1040 totals and `get_diagnostics`.\n"
        f"4. Once zero blocking EF diagnostics remain, call `mark_review_ready`.\n"
        f"Note: Simulated local testing only — no actual IRS filing or tax advice."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


DRAKE_SPEC = McpServerSpec(
    provider="drake",
    server_name="drake-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom local MCP server over the Drake Tax Individual 1040 emulator HTTP API "
        "(return selector, numbered data entry screens, W-2 wage input, deterministic simulated "
        "1040 calculation, EF diagnostics, review-ready sign-off, and reopen). Simulated local "
        "testing only — no actual IRS e-filing or tax advice."
    ),
    instructions=(
        "Use `list_returns` to find accessible Form 1040 returns, `get_return` / `get_screen` to "
        "inspect screen codes (1, 2, W2, 12, 20, 90, 95, 99), `update_demographics` / `add_w2` / "
        "`update_screen` to edit, `calculate_return` to recompute simulated 1040 totals and EF "
        "diagnostics, and `mark_review_ready` / `reopen_return` to manage review status."
    ),
    tools=[
        McpTool(
            name="list_returns",
            description="List simulated Individual 1040 returns visible to the authenticated preparer.",
            input_schema={
                "type": "object",
                "properties": {
                    "q": {
                        "type": "string",
                        "description": "Search query matching return ID, name, or SSN last 4.",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["in_progress", "calculated", "review_ready"],
                        "description": "Filter by workflow status.",
                    },
                    "filing_status": {
                        "type": "string",
                        "description": "Filter by filing status (single/1, mfj/2, mfs/3, hoh/4, qss/5).",
                    },
                    "tax_year": {"type": "integer", "description": "Filter by tax year (e.g. 2025)."},
                },
            },
            handler=_list_returns,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_return",
            description="Open a Form 1040 return including all data entry screens, calculation, and diagnostics.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {
                        "type": "string",
                        "description": "Drake return identifier (e.g. DRK-2025-001).",
                    },
                },
                "required": ["return_id"],
            },
            handler=_get_return,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_return",
            description="Create a new simulated Form 1040 return in Drake Tax.",
            input_schema={
                "type": "object",
                "properties": {
                    "first_name": {"type": "string", "description": "Taxpayer legal first name."},
                    "last_name": {"type": "string", "description": "Taxpayer legal last name."},
                    "tax_year": {"type": "integer", "description": "Tax year (defaults to anchor year - 1)."},
                    "filing_status": {
                        "type": "string",
                        "description": "Filing status (single/1, mfj/2, mfs/3, hoh/4, qss/5).",
                    },
                    "ssn": {"type": "string", "description": "Synthetic SSN in 900-XX-XXXX format."},
                    "date_of_birth": {"type": "string", "description": "Date of birth (YYYY-MM-DD)."},
                    "street": {"type": "string"},
                    "city": {"type": "string"},
                    "state": {"type": "string", "description": "2-letter US state code."},
                    "zip_code": {"type": "string"},
                    "assigned_preparer_id": {
                        "type": "string",
                        "description": "Admin-only optional preparer world ID.",
                    },
                },
                "required": ["first_name", "last_name"],
            },
            handler=_create_return,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="get_screen",
            description="Read a specific Drake numbered screen (1, 2, W2, 12, 20, 90, 95, 99) on a return.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                    "screen_code": {
                        "type": "string",
                        "description": "Screen code or alias (1, DEMO, 2, W2, 10, 12, 20, 90, 95, 99).",
                    },
                },
                "required": ["return_id", "screen_code"],
            },
            handler=_get_screen,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="update_demographics",
            description="Update Screen 1 taxpayer demographics and filing status on an unlocked 1040 return.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "ssn": {"type": "string"},
                    "date_of_birth": {"type": "string"},
                    "occupation": {"type": "string"},
                    "filing_status": {"type": "string"},
                    "spouse_first_name": {"type": "string"},
                    "spouse_last_name": {"type": "string"},
                    "spouse_ssn": {"type": "string"},
                    "street": {"type": "string"},
                    "city": {"type": "string"},
                    "state": {"type": "string"},
                    "zip_code": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["return_id"],
            },
            handler=_update_demographics,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="add_w2",
            description="Add a Form W-2 wage and tax statement to a Form 1040 return.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                    "employer_ein": {"type": "string", "description": "Synthetic employer EIN (00-XXXXXXX)."},
                    "employer_name": {"type": "string", "description": "Employer legal name."},
                    "box1_wages": {
                        "type": ["string", "number"],
                        "description": "Box 1 wages, tips, other compensation.",
                    },
                    "box2_federal_withheld": {
                        "type": ["string", "number"],
                        "description": "Box 2 federal income tax withheld.",
                    },
                    "box3_ss_wages": {"type": ["string", "number"]},
                    "box4_ss_tax": {"type": ["string", "number"]},
                    "box5_medicare_wages": {"type": ["string", "number"]},
                    "box6_medicare_tax": {"type": ["string", "number"]},
                    "box15_state": {"type": "string"},
                    "box16_state_wages": {"type": ["string", "number"]},
                    "box17_state_tax": {"type": ["string", "number"]},
                },
                "required": ["return_id", "employer_ein", "employer_name", "box1_wages"],
            },
            handler=_add_w2,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="update_screen",
            description="Save full payload to an editable Drake screen code (1, 2, W2, 12, or 20).",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                    "screen_code": {
                        "type": "string",
                        "description": "Editable screen code (1, 2, W2, 12, 20).",
                    },
                    "data": {"type": ["object", "array"], "description": "Screen JSON payload."},
                },
                "required": ["return_id", "screen_code", "data"],
            },
            handler=_update_screen,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="calculate_return",
            description="Run deterministic simulated Form 1040 calculation and refresh diagnostics.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                },
                "required": ["return_id"],
            },
            handler=_calculate_return,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="get_diagnostics",
            description="Retrieve EF diagnostic errors, warnings, notes, and review-ready eligibility.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                },
                "required": ["return_id"],
            },
            handler=_get_diagnostics,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="mark_review_ready",
            description="Mark a cleanly calculated return as Review Ready (local workflow only; no IRS filing).",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                    "notes": {"type": "string", "description": "Optional reviewer sign-off notes."},
                },
                "required": ["return_id"],
            },
            handler=_mark_review_ready,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="reopen_return",
            description="Reopen a Review Ready or Calculated return to unlock data entry screens for edits.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Drake return ID."},
                    "reason": {"type": "string", "description": "Optional audit reason for reopening."},
                },
                "required": ["return_id"],
            },
            handler=_reopen_return,
            annotations={"readOnlyHint": False},
        ),
    ],
    resources=[
        McpResource(
            uri="drake://returns",
            name="Drake Tax Form 1040 return list",
            description="Simulated Individual 1040 returns visible to the authenticated preparer.",
            mime_type="application/json",
            reader=_read_returns_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="prepare_1040_review",
            description="Step-by-step simulated Form 1040 preparation, calculation, diagnostics, and review workflow.",
            arguments=[
                McpPromptArgument(
                    name="return_id",
                    description="Drake return identifier (e.g. DRK-2025-001).",
                    required=True,
                ),
            ],
            renderer=_render_review_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"drake": DRAKE_SPEC}
