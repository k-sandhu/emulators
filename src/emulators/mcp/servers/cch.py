"""Native Python MCP server for the CCH Axcess Tax emulator.

Calls the emulated CCH Axcess Tax REST API over HTTP with Bearer authentication
and full fail-closed delegated ACL enforcement.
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

HOST = "cch.emulators.local"


async def _cch_headers(call: McpCallContext) -> dict[str, str]:
    if call.access_token:
        return {"Authorization": f"Bearer {call.access_token}"}
    if call.user:
        token = await call.bearer_token(user=call.user, app_only=False, host=HOST)
        return {"Authorization": f"Bearer {token}"}
    token = await call.bearer_token(app_only=True, host=HOST)
    return {"Authorization": f"Bearer {token}"}


async def _cch_api(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    headers = await _cch_headers(call)
    return await call.api_json(
        method,
        path,
        host=HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


def _q(raw: Any) -> str:
    return quote(str(raw), safe="")


async def _get_me(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _cch_api(call, "GET", "/api/v1/me")


async def _list_clients(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _cch_api(call, "GET", "/api/v1/clients")


async def _list_returns(call: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "tax_year": args.get("tax_year"),
        "form_type": args.get("form_type"),
        "status": args.get("status"),
        "client_id": args.get("client_id"),
        "search": args.get("search"),
    }
    if args.get("only_errors") is not None:
        params["only_errors"] = str(bool(args["only_errors"])).lower()
    return await _cch_api(call, "GET", "/api/v1/returns", params=params)


async def _get_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _cch_api(call, "GET", f"/api/v1/returns/{_q(args['return_id'])}")


async def _get_diagnostics(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _cch_api(call, "GET", f"/api/v1/returns/{_q(args['return_id'])}/diagnostics")


async def _update_worksheet(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"values": args["values"]}
    if args.get("version") is not None:
        body["version"] = args["version"]
    return await _cch_api(
        call,
        "PUT",
        f"/api/v1/returns/{_q(args['return_id'])}/worksheets/{_q(args['worksheet_id'])}",
        json_body=body,
    )


async def _calculate_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _cch_api(call, "POST", f"/api/v1/returns/{_q(args['return_id'])}/calculate")


async def _submit_for_review(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {}
    if args.get("version") is not None:
        body["version"] = args["version"]
    if args.get("notes"):
        body["notes"] = args["notes"]
    return await _cch_api(
        call,
        "POST",
        f"/api/v1/returns/{_q(args['return_id'])}/submit-review",
        json_body=body,
    )


async def _review_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"decision": args["decision"]}
    if args.get("version") is not None:
        body["version"] = args["version"]
    if args.get("notes"):
        body["notes"] = args["notes"]
    return await _cch_api(
        call,
        "POST",
        f"/api/v1/returns/{_q(args['return_id'])}/review",
        json_body=body,
    )


async def _mark_ready(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {}
    if args.get("version") is not None:
        body["version"] = args["version"]
    if args.get("notes"):
        body["notes"] = args["notes"]
    return await _cch_api(
        call,
        "POST",
        f"/api/v1/returns/{_q(args['return_id'])}/mark-ready",
        json_body=body,
    )


async def _reopen_return(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {}
    if args.get("version") is not None:
        body["version"] = args["version"]
    if args.get("reason"):
        body["reason"] = args["reason"]
    return await _cch_api(
        call,
        "POST",
        f"/api/v1/returns/{_q(args['return_id'])}/reopen",
        json_body=body,
    )


async def _add_note(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"text": args["text"]}
    if args.get("worksheet_id"):
        body["worksheet_id"] = args["worksheet_id"]
    return await _cch_api(
        call,
        "POST",
        f"/api/v1/returns/{_q(args['return_id'])}/notes",
        json_body=body,
    )


async def _read_returns_resource(call: McpCallContext) -> str:
    data = await _cch_api(call, "GET", "/api/v1/returns")
    return json.dumps(data, indent=2, ensure_ascii=False)


def _render_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    return_id = args.get("return_id", "RET-2025-C001")
    text = (
        f"Review simulated CCH Axcess Tax return `{return_id}`:\n"
        f"1. Call `cch_get_return` and `cch_get_diagnostics` for `{return_id}`.\n"
        "2. Verify income, deductions, state apportionment, and zero severe diagnostics.\n"
        "3. Call `cch_calculate_return` to refresh simulated totals (no actual filing).\n"
        "4. Record a reviewer decision via `cch_review_return`, then call `cch_mark_ready`."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


CCH_SPEC = McpServerSpec(
    provider="cch",
    server_name="cch-axcess-tax-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom MCP server for the simulated CCH Axcess Tax return manager and worksheet tree "
        "emulator (client entities, income/deductions entry, diagnostics, review, mark ready). "
        "All tax figures are simulated; no actual IRS or state e-filing occurs."
    ),
    instructions=(
        "Use `cch_list_returns` and `cch_get_return` to inspect client tax returns and worksheet "
        "values. Update worksheets with `cch_update_worksheet`, check errors with "
        "`cch_get_diagnostics`, recalculate via `cch_calculate_return`, and advance workflow "
        "through `cch_submit_for_review`, `cch_review_return`, and `cch_mark_ready`."
    ),
    tools=[
        McpTool(
            name="cch_get_me",
            description="Return the authenticated CCH Axcess Tax user, role, and capabilities.",
            input_schema={"type": "object", "properties": {}},
            handler=_get_me,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="cch_list_clients",
            description="List client entities visible to the authenticated user.",
            input_schema={"type": "object", "properties": {}},
            handler=_list_clients,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="cch_list_returns",
            description="List simulated tax returns with optional filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "tax_year": {"type": "integer", "description": "Filter by tax year (e.g. 2025)."},
                    "form_type": {
                        "type": "string",
                        "enum": ["1120", "1120-S", "1065", "1040"],
                        "description": "Filter by federal form type.",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["In Progress", "In Review", "Ready for Filing"],
                        "description": "Filter by workflow status.",
                    },
                    "client_id": {"type": "string", "description": "Filter by client entity id (e.g. c001)."},
                    "search": {"type": "string", "description": "Search client name, return id, or staff."},
                    "only_errors": {
                        "type": "boolean",
                        "description": "Only returns with severe diagnostics.",
                    },
                },
            },
            handler=_list_returns,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="cch_get_return",
            description="Fetch a full simulated tax return including worksheet tree values and diagnostics.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID (e.g. RET-2025-C001)."}
                },
                "required": ["return_id"],
            },
            handler=_get_return,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="cch_get_diagnostics",
            description="Retrieve live severe/warning/info diagnostics and mark-ready eligibility.",
            input_schema={
                "type": "object",
                "properties": {"return_id": {"type": "string", "description": "Return ID."}},
                "required": ["return_id"],
            },
            handler=_get_diagnostics,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="cch_update_worksheet",
            description="Persist changes to a return worksheet and immediately recalculate totals/diagnostics.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID."},
                    "worksheet_id": {
                        "type": "string",
                        "enum": [
                            "general.basic_info",
                            "income.gross_receipts",
                            "deductions.operating",
                            "credits.estimated",
                            "state.nexus",
                            "review.signoff",
                        ],
                        "description": "Worksheet tree identifier.",
                    },
                    "values": {"type": "object", "description": "Key-value patch for worksheet fields."},
                    "version": {"type": "integer", "description": "Optional optimistic concurrency version."},
                },
                "required": ["return_id", "worksheet_id", "values"],
            },
            handler=_update_worksheet,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="cch_calculate_return",
            description="Recompute simulated tax totals and diagnostic checks for a return.",
            input_schema={
                "type": "object",
                "properties": {"return_id": {"type": "string", "description": "Return ID."}},
                "required": ["return_id"],
            },
            handler=_calculate_return,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="cch_submit_for_review",
            description="Move an editable return to In Review status.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID."},
                    "version": {"type": "integer"},
                    "notes": {"type": "string"},
                },
                "required": ["return_id"],
            },
            handler=_submit_for_review,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="cch_review_return",
            description="Record a manager/partner review decision (approve or request_changes).",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID."},
                    "decision": {"type": "string", "enum": ["approve", "request_changes"]},
                    "notes": {"type": "string"},
                    "version": {"type": "integer"},
                },
                "required": ["return_id", "decision"],
            },
            handler=_review_return,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="cch_mark_ready",
            description="Validate zero severe diagnostics and mark return Ready for Filing (simulated only).",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID."},
                    "version": {"type": "integer"},
                    "notes": {"type": "string"},
                },
                "required": ["return_id"],
            },
            handler=_mark_ready,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="cch_reopen_return",
            description="Reopen a Ready for Filing or In Review return back to In Progress.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID."},
                    "version": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["return_id"],
            },
            handler=_reopen_return,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="cch_add_note",
            description="Append a review note to a return or specific worksheet.",
            input_schema={
                "type": "object",
                "properties": {
                    "return_id": {"type": "string", "description": "Return ID."},
                    "text": {"type": "string", "description": "Note body."},
                    "worksheet_id": {"type": "string", "description": "Optional worksheet id."},
                },
                "required": ["return_id", "text"],
            },
            handler=_add_note,
            annotations={"readOnlyHint": False},
        ),
    ],
    resources=[
        McpResource(
            uri="cch://returns",
            name="CCH simulated tax returns",
            description="Current Return Manager listing visible to the active MCP principal.",
            mime_type="application/json",
            reader=_read_returns_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="tax_return_review",
            description="Structured diagnostic check and mark-ready review workflow for a simulated return.",
            arguments=[
                McpPromptArgument(
                    name="return_id",
                    description="Simulated return ID to review (e.g. RET-2025-C001).",
                    required=True,
                ),
            ],
            renderer=_render_review_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"cch": CCH_SPEC}
