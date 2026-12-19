"""Native Python MCP server for the BambooHR HRIS REST API v1 emulator.

Calls the emulated BambooHR REST API over HTTP with authentic HTTP Basic API key
or user-scoped OAuth Bearer authentication so fail-closed HR/Manager/Employee ACLs,
request journaling, and fault injection always apply.
"""

from __future__ import annotations

import base64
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
from emulators.providers.bamboohr.common import DEFAULT_API_KEY


async def _bamboohr_headers(call: McpCallContext) -> dict[str, str]:
    """Build BambooHR auth headers for the active MCP caller.

    When bound to a specific user (via ``X-Emulator-User`` or a Bearer token), uses
    a user-scoped OAuth Bearer token so fail-closed RBAC applies to that employee.
    Otherwise authenticates with the configured HTTP Basic HR Admin API key.
    """
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host="api.bamboohr.com")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    api_key = call.ctx.setting("API_KEY", DEFAULT_API_KEY) or DEFAULT_API_KEY
    encoded = base64.b64encode(f"{api_key}:x".encode()).decode("ascii")
    return {"Authorization": f"Basic {encoded}", "Accept": "application/json"}


def _gateway_path(call: McpCallContext, suffix: str) -> str:
    slug = quote(call.ctx.world.org.slug, safe="")
    clean = suffix if suffix.startswith("/") else f"/{suffix}"
    return f"/api/gateway.php/{slug}/v1{clean}"


async def _bamboohr_api(
    call: McpCallContext,
    method: str,
    suffix: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    headers = await _bamboohr_headers(call)
    return await call.api_json(
        method,
        _gateway_path(call, suffix),
        host="api.bamboohr.com",
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _get_employee_directory(call: McpCallContext, args: dict[str, Any]) -> Any:
    data = await _bamboohr_api(call, "GET", "/employees/directory")
    department = args.get("department")
    location = args.get("location")
    if department or location:
        employees = data.get("employees", [])
        if department:
            dept_needle = str(department).strip().lower()
            employees = [e for e in employees if dept_needle in str(e.get("department") or "").lower()]
        if location:
            loc_needle = str(location).strip().lower()
            employees = [e for e in employees if loc_needle in str(e.get("location") or "").lower()]
        return {"fields": data.get("fields", []), "employees": employees}
    return data


async def _get_employee(call: McpCallContext, args: dict[str, Any]) -> Any:
    emp_id = quote(str(args["employee_id"]), safe="")
    fields = args.get("fields")
    if isinstance(fields, list):
        fields = ",".join(str(f) for f in fields)
    return await _bamboohr_api(
        call,
        "GET",
        f"/employees/{emp_id}",
        params={"fields": fields} if fields else None,
    )


async def _create_employee(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "firstName": args["firstName"],
        "lastName": args["lastName"],
    }
    for key in (
        "jobTitle",
        "department",
        "division",
        "location",
        "workEmail",
        "supervisorId",
        "hireDate",
        "payRate",
        "payType",
        "payPer",
        "workPhone",
        "mobilePhone",
    ):
        if args.get(key) is not None:
            body[key] = args[key]
    return await _bamboohr_api(call, "POST", "/employees/", json_body=body)


async def _update_employee(call: McpCallContext, args: dict[str, Any]) -> Any:
    emp_id = quote(str(args["employee_id"]), safe="")
    fields = args["fields"]
    if not isinstance(fields, dict) or not fields:
        raise ValueError("fields must be a non-empty object of BambooHR employee field updates.")
    return await _bamboohr_api(call, "POST", f"/employees/{emp_id}", json_body=fields)


async def _get_employee_table(call: McpCallContext, args: dict[str, Any]) -> Any:
    emp_id = quote(str(args["employee_id"]), safe="")
    table = quote(str(args["table"]), safe="")
    return await _bamboohr_api(call, "GET", f"/employees/{emp_id}/tables/{table}")


async def _list_time_off_requests(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bamboohr_api(
        call,
        "GET",
        "/time_off/requests",
        params={
            "start": args.get("start"),
            "end": args.get("end"),
            "employeeId": args.get("employee_id"),
            "status": args.get("status"),
            "type": args.get("type"),
        },
    )


async def _request_time_off(call: McpCallContext, args: dict[str, Any]) -> Any:
    emp_id = quote(str(args["employee_id"]), safe="")
    body: dict[str, Any] = {
        "start": args["start"],
        "end": args["end"],
        "timeOffTypeId": str(args.get("time_off_type_id", "1")),
        "status": str(args.get("status", "requested")),
    }
    if args.get("amount") is not None:
        body["amount"] = str(args["amount"])
    if args.get("note"):
        body["notes"] = [{"from": "employee", "note": str(args["note"])}]
    return await _bamboohr_api(call, "PUT", f"/employees/{emp_id}/time_off/request", json_body=body)


async def _update_time_off_status(call: McpCallContext, args: dict[str, Any]) -> Any:
    req_id = quote(str(args["request_id"]), safe="")
    body: dict[str, Any] = {"status": args["status"]}
    if args.get("note"):
        body["note"] = str(args["note"])
    return await _bamboohr_api(call, "PUT", f"/time_off/requests/{req_id}/status", json_body=body)


async def _get_whos_out(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bamboohr_api(
        call,
        "GET",
        "/time_off/whos_out",
        params={"start": args.get("start"), "end": args.get("end")},
    )


async def _run_custom_report(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "title": str(args.get("title") or "Custom HR Report"),
        "fields": list(args["fields"]),
    }
    if isinstance(args.get("filters"), dict):
        body["filters"] = args["filters"]
    params: dict[str, Any] = {}
    if args.get("only_current") is not None:
        params["onlyCurrent"] = str(bool(args["only_current"])).lower()
    return await _bamboohr_api(call, "POST", "/reports/custom", params=params or None, json_body=body)


async def _list_webhooks(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _bamboohr_api(call, "GET", "/webhooks")


async def _list_meta_fields(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _bamboohr_api(call, "GET", "/meta/fields")


async def _read_directory_resource(call: McpCallContext) -> str:
    directory = await _bamboohr_api(call, "GET", "/employees/directory")
    return json.dumps(directory, indent=2, ensure_ascii=False)


def _render_pto_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    start = args.get("start", "")
    end = args.get("end", "")
    window = f" between `{start}` and `{end}`" if start or end else ""
    text = (
        f"Review pending BambooHR time-off requests{window}.\n"
        "1. Call `list_time_off_requests` with `status='requested'` to inspect awaiting requests.\n"
        "2. Call `get_whos_out` for overlapping dates to check team coverage.\n"
        "3. Call `update_time_off_status` with `status='approved'` or `'denied'` and a brief manager note."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


BAMBOOHR_SPEC = McpServerSpec(
    provider="bamboohr",
    server_name="bamboohr-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by the BambooHR REST API v1 emulator "
        "(directory, employee profiles & tables, time-off lifecycle, who's out, custom reports, "
        "metadata fields, and webhooks) with strict fail-closed RBAC."
    ),
    instructions=(
        "Use `get_employee_directory` or `bamboohr://directory` to look up Halcyon employees and "
        "numeric IDs, `get_employee` / `get_employee_table` to inspect profile and history tables, "
        "`list_time_off_requests` / `request_time_off` / `update_time_off_status` / `get_whos_out` "
        "for PTO workflows, and `run_custom_report` for ad-hoc HR reporting."
    ),
    tools=[
        tool(
            "get_employee_directory",
            "List active employees from the BambooHR company directory with optional department or location filters.",
            _get_employee_directory,
            {
                "department": {
                    "type": "string",
                    "description": "Optional substring filter on department name.",
                },
                "location": {
                    "type": "string",
                    "description": "Optional substring filter on office location.",
                },
            },
        ),
        tool(
            "get_employee",
            "Fetch specific fields for a BambooHR employee (use '0' for the authenticated caller).",
            _get_employee,
            {
                "employee_id": {
                    "type": "string",
                    "description": "BambooHR numeric employee ID or '0' for self.",
                },
                "fields": {
                    "type": "string",
                    "description": "Comma-separated BambooHR field aliases (e.g. 'firstName,lastName,jobTitle,payRate').",
                },
            },
            "employee_id",
        ),
        tool(
            "create_employee",
            "Create a new BambooHR employee record (HR Administrator only).",
            _create_employee,
            {
                "firstName": {"type": "string", "description": "Employee first name."},
                "lastName": {"type": "string", "description": "Employee last name."},
                "jobTitle": {"type": "string", "description": "Job title."},
                "department": {"type": "string", "description": "Department name."},
                "division": {"type": "string", "description": "Division name."},
                "location": {"type": "string", "description": "Office location name."},
                "workEmail": {"type": "string", "description": "Work email address."},
                "supervisorId": {"type": "string", "description": "Numeric BambooHR ID of direct manager."},
                "hireDate": {"type": "string", "description": "Hire date (YYYY-MM-DD)."},
                "payRate": {"type": "string", "description": "Compensation rate (e.g. '115000.00')."},
            },
            "firstName",
            "lastName",
        ),
        tool(
            "update_employee",
            "Update fields on an existing BambooHR employee record (respects HR Admin and self-service ACLs).",
            _update_employee,
            {
                "employee_id": {
                    "type": "string",
                    "description": "BambooHR numeric employee ID or '0' for self.",
                },
                "fields": {
                    "type": "object",
                    "description": "Key-value map of BambooHR fields to update (e.g. {'jobTitle': 'Director'}).",
                },
            },
            "employee_id",
            "fields",
        ),
        tool(
            "get_employee_table",
            "Read a tabular sub-record table for an employee (jobInfo, compensation, employmentStatus, emergencyContacts).",
            _get_employee_table,
            {
                "employee_id": {
                    "type": "string",
                    "description": "BambooHR numeric employee ID or '0' for self.",
                },
                "table": {
                    "type": "string",
                    "enum": ["jobInfo", "compensation", "employmentStatus", "emergencyContacts"],
                    "description": "BambooHR employee table name.",
                },
            },
            "employee_id",
            "table",
        ),
        tool(
            "list_time_off_requests",
            "List BambooHR time-off requests filtered by date window, employee, status, or time-off type.",
            _list_time_off_requests,
            {
                "start": {"type": "string", "description": "Window start date (YYYY-MM-DD)."},
                "end": {"type": "string", "description": "Window end date (YYYY-MM-DD)."},
                "employee_id": {
                    "type": "string",
                    "description": "Optional employee ID (or comma-separated IDs).",
                },
                "status": {
                    "type": "string",
                    "description": "Optional status filter (requested, approved, denied, canceled).",
                },
                "type": {
                    "type": "string",
                    "description": "Optional time-off type ID or name (e.g. '1' or 'Vacation').",
                },
            },
        ),
        tool(
            "request_time_off",
            "Submit a new BambooHR time-off request for an employee.",
            _request_time_off,
            {
                "employee_id": {
                    "type": "string",
                    "description": "BambooHR numeric employee ID or '0' for self.",
                },
                "start": {"type": "string", "description": "First day of leave (YYYY-MM-DD)."},
                "end": {"type": "string", "description": "Last day of leave (YYYY-MM-DD)."},
                "time_off_type_id": {
                    "type": "string",
                    "description": "Time-off type ID ('1'=Vacation, '2'=Sick, '3'=Personal, '4'=Parental).",
                },
                "amount": {"type": "string", "description": "Optional total days/hours override."},
                "note": {"type": "string", "description": "Optional employee note for the approver."},
            },
            "employee_id",
            "start",
            "end",
            "time_off_type_id",
        ),
        tool(
            "update_time_off_status",
            "Approve, deny, or cancel a BambooHR time-off request (manager/HR Admin ACL enforced).",
            _update_time_off_status,
            {
                "request_id": {"type": "string", "description": "Time-off request ID."},
                "status": {
                    "type": "string",
                    "enum": ["approved", "denied", "canceled"],
                    "description": "Target status.",
                },
                "note": {"type": "string", "description": "Optional manager/employee note."},
            },
            "request_id",
            "status",
        ),
        tool(
            "get_whos_out",
            "List employees with approved time off overlapping a date range.",
            _get_whos_out,
            {
                "start": {"type": "string", "description": "Start date (YYYY-MM-DD)."},
                "end": {"type": "string", "description": "End date (YYYY-MM-DD)."},
            },
        ),
        tool(
            "run_custom_report",
            "Run an ad-hoc BambooHR custom report across employees for the requested fields (RBAC enforced on restricted fields).",
            _run_custom_report,
            {
                "title": {"type": "string", "description": "Report title."},
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of BambooHR field aliases to include in the report.",
                },
                "filters": {
                    "type": "object",
                    "description": "Optional filters object (e.g. {'department': 'Audit & Assurance'}).",
                },
                "only_current": {
                    "type": "boolean",
                    "description": "Include only current values (default true).",
                },
            },
            "fields",
        ),
        tool(
            "list_webhooks",
            "List configured BambooHR webhook subscriptions (HR Administrator only).",
            _list_webhooks,
            {},
        ),
        tool(
            "list_meta_fields",
            "List BambooHR metadata field definitions (id, type, name, alias).",
            _list_meta_fields,
            {},
        ),
    ],
    resources=[
        McpResource(
            uri="bamboohr://directory",
            name="BambooHR employee directory",
            description="Active Halcyon Advisory Group employee directory from BambooHR.",
            mime_type="application/json",
            reader=_read_directory_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="pto_review_queue",
            description="Review pending time-off requests against Who's Out coverage and take approval action.",
            arguments=[
                McpPromptArgument(
                    name="start", description="Optional window start date (YYYY-MM-DD).", required=False
                ),
                McpPromptArgument(
                    name="end", description="Optional window end date (YYYY-MM-DD).", required=False
                ),
            ],
            renderer=_render_pto_review_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"bamboohr": BAMBOOHR_SPEC}
