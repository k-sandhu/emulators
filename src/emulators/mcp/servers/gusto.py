"""Native Python MCP server for the Gusto Payroll & HR API v1 emulator.

Calls the emulated Gusto REST API v1 over HTTP with Bearer OAuth authentication and
full fail-closed Payroll Admin vs Employee RBAC enforcement.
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

DEFAULT_TOKEN = "gusto_halcyon_local"


async def _gusto_headers(call: McpCallContext) -> dict[str, str]:
    """Build Gusto Bearer authentication headers for the active MCP caller.

    When an explicit user or Bearer token is bound to the MCP session (via
    ``X-Emulator-User`` or ``Authorization``), mints or forwards a user-scoped Bearer
    token so fail-closed ACLs apply to that identity. Otherwise authenticates with
    the configured default sandbox Bearer token.
    """
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host="api.gusto.com")
        return {"Authorization": f"Bearer {token}"}
    token = call.ctx.setting("TOKEN", DEFAULT_TOKEN) or DEFAULT_TOKEN
    return {"Authorization": f"Bearer {token}"}


async def _gusto_api(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    headers = await _gusto_headers(call)
    return await call.api_json(
        method,
        path,
        host="api.gusto.com",
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _resolve_company_id(call: McpCallContext, args: dict[str, Any]) -> str:
    raw = args.get("company_id") or args.get("company_uuid")
    if raw:
        return quote(str(raw), safe="")
    info = await _gusto_api(call, "GET", "/v1/token_info")
    company_uuid = (info.get("resource") or {}).get("uuid")
    if not company_uuid:
        raise ValueError("company_id is required when no default company is bound to the token.")
    return quote(str(company_uuid), safe="")


async def _get_company(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    return await _gusto_api(call, "GET", f"/v1/companies/{company_id}")


async def _list_employees(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    params: dict[str, Any] = {
        "page": args.get("page"),
        "per": args.get("per"),
        "include": args.get("include"),
    }
    if "terminated" in args and args["terminated"] is not None:
        params["terminated"] = str(bool(args["terminated"])).lower()
    return await _gusto_api(call, "GET", f"/v1/companies/{company_id}/employees", params=params)


async def _get_employee(call: McpCallContext, args: dict[str, Any]) -> Any:
    employee_id = quote(str(args["employee_id"]), safe="")
    params = {"include": args.get("include")} if args.get("include") else None
    return await _gusto_api(call, "GET", f"/v1/employees/{employee_id}", params=params)


async def _create_employee(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    body: dict[str, Any] = {
        "first_name": args["first_name"],
        "last_name": args["last_name"],
    }
    for optional in ("email", "date_of_birth", "preferred_first_name", "phone", "self_onboarding"):
        if optional in args and args[optional] is not None:
            body[optional] = args[optional]
    return await _gusto_api(call, "POST", f"/v1/companies/{company_id}/employees", json_body=body)


async def _list_employee_jobs(call: McpCallContext, args: dict[str, Any]) -> Any:
    employee_id = quote(str(args["employee_id"]), safe="")
    params = {"include": args.get("include")} if args.get("include") else None
    return await _gusto_api(call, "GET", f"/v1/employees/{employee_id}/jobs", params=params)


async def _get_employee_onboarding_status(call: McpCallContext, args: dict[str, Any]) -> Any:
    employee_id = quote(str(args["employee_id"]), safe="")
    return await _gusto_api(call, "GET", f"/v1/employees/{employee_id}/onboarding_status")


async def _list_pay_schedules(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    return await _gusto_api(call, "GET", f"/v1/companies/{company_id}/pay_schedules")


async def _list_payrolls(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    params: dict[str, Any] = {
        "start_date": args.get("start_date"),
        "end_date": args.get("end_date"),
        "include": args.get("include"),
    }
    if "processed" in args and args["processed"] is not None:
        params["processed"] = str(bool(args["processed"])).lower()
    return await _gusto_api(call, "GET", f"/v1/companies/{company_id}/payrolls", params=params)


async def _get_payroll(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    payroll_id = quote(str(args["payroll_id"]), safe="")
    return await _gusto_api(call, "GET", f"/v1/companies/{company_id}/payrolls/{payroll_id}")


async def _calculate_payroll(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    payroll_id = quote(str(args["payroll_id"]), safe="")
    return await _gusto_api(call, "PUT", f"/v1/companies/{company_id}/payrolls/{payroll_id}/calculate")


async def _submit_payroll(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    payroll_id = quote(str(args["payroll_id"]), safe="")
    return await _gusto_api(call, "PUT", f"/v1/companies/{company_id}/payrolls/{payroll_id}/submit")


async def _list_contractors(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    params: dict[str, Any] = {
        "page": args.get("page"),
        "per": args.get("per"),
    }
    if "is_active" in args and args["is_active"] is not None:
        params["is_active"] = str(bool(args["is_active"])).lower()
    return await _gusto_api(call, "GET", f"/v1/companies/{company_id}/contractors", params=params)


async def _list_company_benefits(call: McpCallContext, args: dict[str, Any]) -> Any:
    company_id = await _resolve_company_id(call, args)
    params: dict[str, Any] = {}
    if "active" in args and args["active"] is not None:
        params["active"] = str(bool(args["active"])).lower()
    return await _gusto_api(
        call, "GET", f"/v1/companies/{company_id}/company_benefits", params=params or None
    )


async def _read_company_resource(call: McpCallContext) -> str:
    token_info = await _gusto_api(call, "GET", "/v1/token_info")
    company_uuid = (token_info.get("resource") or {}).get("uuid")
    company = await _gusto_api(call, "GET", f"/v1/companies/{company_uuid}") if company_uuid else None
    return json.dumps({"token_info": token_info, "company": company}, indent=2, ensure_ascii=False)


def _render_payroll_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    payroll_id = args.get("payroll_id", "<unprocessed_payroll_uuid>")
    text = (
        f"Perform a pre-submission payroll audit for Gusto payroll `{payroll_id}`.\n"
        f"1. Call `get_company` and `list_pay_schedules` to confirm the pay schedule and entity details.\n"
        f"2. Call `get_payroll` for `{payroll_id}` to verify employee compensations, hours, and bonuses.\n"
        f"3. Call `calculate_payroll` to recompute gross pay, net pay, employee taxes, and employer taxes.\n"
        f"4. Verify totals and onboarding readiness via `list_employees` before calling `submit_payroll`."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


GUSTO_SPEC = McpServerSpec(
    provider="gusto",
    server_name="gusto-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Full-coverage custom MCP server over the local Gusto Payroll & HR API v1 emulator "
        "(companies, employees, jobs, onboarding status, pay schedules, payroll calculation and "
        "submission, independent contractors, and company benefits) with fail-closed RBAC."
    ),
    instructions=(
        "Use `get_company` or `gusto://company` to inspect company details, `list_employees` and "
        "`get_employee` for HR directory workflows, and `list_payrolls` / `calculate_payroll` / "
        "`submit_payroll` for payroll administration. Optional `company_id` defaults to the "
        "authenticated token's company."
    ),
    tools=[
        McpTool(
            name="get_company",
            description="Retrieve Gusto company details including EIN, payroll admin, and office locations.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                },
            },
            handler=_get_company,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_employees",
            description="List company employees with optional pagination, termination filter, and compensation history.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "page": {"type": "integer", "minimum": 1, "description": "Page number (1-indexed)."},
                    "per": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "description": "Items per page (default 25).",
                    },
                    "terminated": {
                        "type": "boolean",
                        "description": "Filter by termination state (true=terminated, false=active).",
                    },
                    "include": {
                        "type": "string",
                        "description": "Optional include flag such as 'all_compensations'.",
                    },
                },
            },
            handler=_list_employees,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_employee",
            description="Retrieve a single Gusto employee record including jobs, compensations, and onboarding status.",
            input_schema={
                "type": "object",
                "properties": {
                    "employee_id": {"type": "string", "description": "Gusto employee UUID."},
                    "include": {
                        "type": "string",
                        "description": "Optional include flag such as 'all_compensations'.",
                    },
                },
                "required": ["employee_id"],
            },
            handler=_get_employee,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_employee",
            description="Create a new employee in Gusto under the company.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "first_name": {"type": "string", "description": "Employee legal first name."},
                    "last_name": {"type": "string", "description": "Employee legal last name."},
                    "email": {"type": "string", "description": "Employee email address."},
                    "date_of_birth": {
                        "type": "string",
                        "description": "Date of birth in ISO YYYY-MM-DD format.",
                    },
                    "self_onboarding": {
                        "type": "boolean",
                        "description": "Enable employee self-onboarding invite flow when true.",
                    },
                },
                "required": ["first_name", "last_name"],
            },
            handler=_create_employee,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="list_employee_jobs",
            description="List all jobs (and nested compensations) for a Gusto employee.",
            input_schema={
                "type": "object",
                "properties": {
                    "employee_id": {"type": "string", "description": "Gusto employee UUID."},
                    "include": {
                        "type": "string",
                        "description": "Optional include flag such as 'all_compensations'.",
                    },
                },
                "required": ["employee_id"],
            },
            handler=_list_employee_jobs,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_employee_onboarding_status",
            description="Retrieve an employee's current onboarding status and required onboarding steps.",
            input_schema={
                "type": "object",
                "properties": {
                    "employee_id": {"type": "string", "description": "Gusto employee UUID."},
                },
                "required": ["employee_id"],
            },
            handler=_get_employee_onboarding_status,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_pay_schedules",
            description="List all pay schedules configured for a Gusto company.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                },
            },
            handler=_list_pay_schedules,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_payrolls",
            description="List historical and upcoming payroll runs for a company.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "processed": {
                        "type": "boolean",
                        "description": "Filter by processed state (true=historical, false=unprocessed).",
                    },
                    "start_date": {
                        "type": "string",
                        "description": "Filter payrolls starting on or after YYYY-MM-DD.",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "Filter payrolls ending on or before YYYY-MM-DD.",
                    },
                    "include": {
                        "type": "string",
                        "description": "Optional include flags (e.g. 'totals').",
                    },
                },
            },
            handler=_list_payrolls,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_payroll",
            description="Fetch a single payroll run with totals and employee compensation line items.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "payroll_id": {"type": "string", "description": "Gusto payroll UUID."},
                },
                "required": ["payroll_id"],
            },
            handler=_get_payroll,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="calculate_payroll",
            description="Deterministically recalculate gross pay, net pay, and taxes for an unprocessed payroll.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "payroll_id": {"type": "string", "description": "Unprocessed Gusto payroll UUID."},
                },
                "required": ["payroll_id"],
            },
            handler=_calculate_payroll,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="submit_payroll",
            description="Submit an unprocessed payroll run, marking it processed and emitting payroll.processed.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "payroll_id": {"type": "string", "description": "Unprocessed Gusto payroll UUID."},
                },
                "required": ["payroll_id"],
            },
            handler=_submit_payroll,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="list_contractors",
            description="List independent contractors for a Gusto company.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "page": {"type": "integer", "minimum": 1, "description": "Page number (1-indexed)."},
                    "per": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "description": "Items per page (default 25).",
                    },
                    "is_active": {"type": "boolean", "description": "Filter by active contractor status."},
                },
            },
            handler=_list_contractors,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_company_benefits",
            description="List company benefits (401k, Medical, Dental, Vision) configured in Gusto.",
            input_schema={
                "type": "object",
                "properties": {
                    "company_id": {
                        "type": "string",
                        "description": "Gusto company UUID (defaults to active token company).",
                    },
                    "active": {"type": "boolean", "description": "Filter by active benefit status."},
                },
            },
            handler=_list_company_benefits,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="gusto://company",
            name="Gusto company summary",
            description="Active Gusto token info and Halcyon Advisory Group company summary.",
            mime_type="application/json",
            reader=_read_company_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="payroll_review",
            description="Step-by-step pre-submission payroll verification workflow.",
            arguments=[
                McpPromptArgument(
                    name="payroll_id",
                    description="Unprocessed payroll UUID to review before submission.",
                    required=True,
                ),
            ],
            renderer=_render_payroll_review_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"gusto": GUSTO_SPEC}
