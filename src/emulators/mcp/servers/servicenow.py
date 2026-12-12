"""Native Python MCP 2025-03-26 server spec for ServiceNow ITSM & Knowledge Base.

Every tool, resource, and prompt drives the provider's real emulated HTTP Table API
and Stats API through :class:`McpCallContext`, honoring delegated user tokens when
``call.user`` is set and HTTP Basic admin auth otherwise.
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

_SERVICENOW_HOST = "halcyonadvisory.service-now.com"


def _json_text(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


async def _sn_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    headers: dict[str, str] = {"Accept": "application/json"}
    auth: tuple[str, str] | None = None
    if call.user:
        token = await call.bearer_token(user=call.user, app_only=False, host=_SERVICENOW_HOST)
        headers["Authorization"] = f"Bearer {token}"
    else:
        admin_pw = call.ctx.setting("ADMIN_PASSWORD", "admin") or "admin"
        auth = ("admin", admin_pw)

    return await call.api_json(
        method,
        path,
        host=_SERVICENOW_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
        auth=auth,
    )


def _table_params(
    *,
    query: str | None = None,
    fields: str | list[str] | None = None,
    limit: int | None = None,
    offset: int | None = None,
    display_value: str | None = None,
) -> dict[str, Any]:
    fields_str: str | None = None
    if isinstance(fields, list):
        fields_str = ",".join(str(f).strip() for f in fields if str(f).strip()) or None
    elif isinstance(fields, str) and fields.strip():
        fields_str = fields.strip()
    return {
        "sysparm_query": query or None,
        "sysparm_fields": fields_str,
        "sysparm_limit": limit,
        "sysparm_offset": offset,
        "sysparm_display_value": display_value,
    }


def _join_clauses(*clauses: str | None) -> str | None:
    parts = [c.strip() for c in clauses if c and c.strip()]
    return "^".join(parts) if parts else None


# ---------------------------------------------------------------------------
# Tool handlers (10 tools)
# ---------------------------------------------------------------------------


async def _sn_query_table(call: McpCallContext, args: dict[str, Any]) -> Any:
    table = quote(str(args["table"]).strip(), safe="")
    params = _table_params(
        query=args.get("query"),
        fields=args.get("fields"),
        limit=args.get("limit"),
        offset=args.get("offset"),
        display_value=args.get("display_value"),
    )
    return await _sn_call(call, "GET", f"/api/now/table/{table}", params=params)


async def _sn_list_incidents(call: McpCallContext, args: dict[str, Any]) -> Any:
    clauses: list[str] = []
    if args.get("active") is not None:
        clauses.append(f"active={'true' if args['active'] else 'false'}")
    if args.get("state") is not None:
        clauses.append(f"state={args['state']}")
    if args.get("priority") is not None:
        clauses.append(f"priority={args['priority']}")
    if args.get("assignment_group"):
        grp = str(args["assignment_group"]).strip()
        if len(grp) == 32 and all(c in "0123456789abcdef" for c in grp.lower()):
            clauses.append(f"assignment_group={grp}")
        else:
            clauses.append(f"assignment_group.name={grp}")
    if args.get("updated_since"):
        clauses.append(f"sys_updated_on>={args['updated_since']}")
    if args.get("query"):
        clauses.append(str(args["query"]))
    if not any("ORDERBY" in c for c in clauses):
        clauses.append("ORDERBYDESCsys_updated_on")

    params = _table_params(
        query=_join_clauses(*clauses),
        fields=args.get("fields"),
        limit=args.get("limit", 25),
        offset=args.get("offset", 0),
        display_value=args.get("display_value", "true"),
    )
    return await _sn_call(call, "GET", "/api/now/table/incident", params=params)


async def _sn_get_incident(call: McpCallContext, args: dict[str, Any]) -> Any:
    sys_id = args.get("sys_id")
    number = args.get("number")
    dv = args.get("display_value", "true")
    if not sys_id and not number:
        raise ValueError("Either 'sys_id' or 'number' must be provided.")

    if sys_id:
        data = await _sn_call(
            call,
            "GET",
            f"/api/now/table/incident/{quote(str(sys_id), safe='')}",
            params={"sysparm_display_value": dv},
        )
        incident = data.get("result")
        resolved_id = str(sys_id)
    else:
        listing = await _sn_call(
            call,
            "GET",
            "/api/now/table/incident",
            params={
                "sysparm_query": f"number={number}",
                "sysparm_limit": 1,
                "sysparm_display_value": dv,
            },
        )
        rows = listing.get("result") or []
        if not rows:
            raise ValueError(f"Incident '{number}' not found or not accessible.")
        incident = rows[0]
        resolved_id = str(incident.get("sys_id") or "")

    if args.get("include_journal") and resolved_id:
        journal = await _sn_call(
            call,
            "GET",
            "/api/now/table/sys_journal_field",
            params={
                "sysparm_query": f"name=incident^element_id={resolved_id}^ORDERBYsys_created_on",
            },
        )
        return {"result": incident, "journal": journal.get("result", [])}
    return {"result": incident}


async def _sn_create_incident(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {"short_description": str(args["short_description"])}
    for key in (
        "description",
        "priority",
        "impact",
        "urgency",
        "category",
        "caller_id",
        "assignment_group",
        "assigned_to",
        "comments",
        "work_notes",
    ):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await _sn_call(
        call,
        "POST",
        "/api/now/table/incident",
        params={"sysparm_display_value": args.get("display_value", "true")},
        json_body=payload,
    )


async def _sn_update_incident(call: McpCallContext, args: dict[str, Any]) -> Any:
    sys_id = quote(str(args["sys_id"]).strip(), safe="")
    payload: dict[str, Any] = {}
    for key in (
        "short_description",
        "description",
        "state",
        "priority",
        "impact",
        "urgency",
        "assigned_to",
        "assignment_group",
        "work_notes",
        "comments",
        "close_code",
        "close_notes",
    ):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await _sn_call(
        call,
        "PATCH",
        f"/api/now/table/incident/{sys_id}",
        params={"sysparm_display_value": args.get("display_value", "true")},
        json_body=payload,
    )


async def _sn_list_change_requests(call: McpCallContext, args: dict[str, Any]) -> Any:
    clauses: list[str] = []
    if args.get("active") is not None:
        clauses.append(f"active={'true' if args['active'] else 'false'}")
    if args.get("type"):
        clauses.append(f"type={args['type']}")
    if args.get("state") is not None:
        clauses.append(f"state={args['state']}")
    if args.get("risk") is not None:
        clauses.append(f"risk={args['risk']}")
    if args.get("updated_since"):
        clauses.append(f"sys_updated_on>={args['updated_since']}")
    if args.get("query"):
        clauses.append(str(args["query"]))
    if not any("ORDERBY" in c for c in clauses):
        clauses.append("ORDERBYDESCsys_updated_on")

    params = _table_params(
        query=_join_clauses(*clauses),
        fields=args.get("fields"),
        limit=args.get("limit", 25),
        offset=args.get("offset", 0),
        display_value=args.get("display_value", "true"),
    )
    return await _sn_call(call, "GET", "/api/now/table/change_request", params=params)


async def _sn_create_change_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {"short_description": str(args["short_description"])}
    for key in (
        "description",
        "type",
        "risk",
        "impact",
        "priority",
        "assignment_group",
        "assigned_to",
        "requested_by",
        "justification",
        "implementation_plan",
        "backout_plan",
        "test_plan",
        "start_date",
        "end_date",
    ):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await _sn_call(
        call,
        "POST",
        "/api/now/table/change_request",
        params={"sysparm_display_value": args.get("display_value", "true")},
        json_body=payload,
    )


async def _sn_search_knowledge_base(call: McpCallContext, args: dict[str, Any]) -> Any:
    clauses: list[str] = []
    keyword = str(args.get("query") or "").strip()
    if keyword:
        clauses.append(f"short_descriptionLIKE{keyword}^ORtextLIKE{keyword}")
    if args.get("knowledge_base"):
        kb = str(args["knowledge_base"]).strip()
        if len(kb) == 32 and all(c in "0123456789abcdef" for c in kb.lower()):
            clauses.append(f"kb_knowledge_base={kb}")
        else:
            clauses.append(f"kb_knowledge_base.title={kb}")
    if args.get("workflow_state"):
        clauses.append(f"workflow_state={args['workflow_state']}")
    if args.get("updated_since"):
        clauses.append(f"sys_updated_on>={args['updated_since']}")
    clauses.append("ORDERBYDESCsys_updated_on")

    params = _table_params(
        query=_join_clauses(*clauses),
        fields=args.get("fields"),
        limit=args.get("limit", 25),
        offset=args.get("offset", 0),
        display_value=args.get("display_value", "true"),
    )
    return await _sn_call(call, "GET", "/api/now/table/kb_knowledge", params=params)


async def _sn_list_users(call: McpCallContext, args: dict[str, Any]) -> Any:
    clauses: list[str] = []
    if args.get("active") is not None:
        clauses.append(f"active={'true' if args['active'] else 'false'}")
    if args.get("department"):
        dept = str(args["department"]).strip()
        if len(dept) == 32 and all(c in "0123456789abcdef" for c in dept.lower()):
            clauses.append(f"department={dept}")
        else:
            clauses.append(f"department.name={dept}")
    if args.get("query"):
        clauses.append(str(args["query"]))
    clauses.append("ORDERBYname")

    params = _table_params(
        query=_join_clauses(*clauses),
        fields=args.get("fields"),
        limit=args.get("limit", 50),
        offset=args.get("offset", 0),
        display_value=args.get("display_value", "true"),
    )
    return await _sn_call(call, "GET", "/api/now/table/sys_user", params=params)


async def _sn_list_groups(call: McpCallContext, args: dict[str, Any]) -> Any:
    clauses: list[str] = []
    if args.get("active") is not None:
        clauses.append(f"active={'true' if args['active'] else 'false'}")
    if args.get("query"):
        clauses.append(str(args["query"]))
    clauses.append("ORDERBYname")

    params = _table_params(
        query=_join_clauses(*clauses),
        fields=args.get("fields"),
        limit=args.get("limit", 50),
        offset=args.get("offset", 0),
        display_value=args.get("display_value", "true"),
    )
    return await _sn_call(call, "GET", "/api/now/table/sys_user_group", params=params)


# ---------------------------------------------------------------------------
# Resource & Prompt
# ---------------------------------------------------------------------------


async def _sn_itsm_overview_resource(call: McpCallContext) -> str:
    inc_stats = await _sn_call(
        call, "GET", "/api/now/stats/incident", params={"sysparm_query": "active=true"}
    )
    chg_stats = await _sn_call(
        call, "GET", "/api/now/stats/change_request", params={"sysparm_query": "active=true"}
    )
    kbs = await _sn_call(
        call, "GET", "/api/now/table/kb_knowledge_base", params={"sysparm_display_value": "true"}
    )
    high_prio = await _sn_call(
        call,
        "GET",
        "/api/now/table/incident",
        params={
            "sysparm_query": "active=true^priority<=2^ORDERBYDESCsys_updated_on",
            "sysparm_limit": 5,
            "sysparm_fields": "sys_id,number,short_description,priority,state,assignment_group,sys_updated_on",
            "sysparm_display_value": "true",
        },
    )
    return _json_text(
        {
            "instance": _SERVICENOW_HOST,
            "active_incidents": inc_stats.get("result", {}).get("stats", {}),
            "active_change_requests": chg_stats.get("result", {}).get("stats", {}),
            "knowledge_bases": [
                {"sys_id": kb.get("sys_id"), "title": kb.get("title")} for kb in kbs.get("result", [])
            ],
            "top_priority_incidents": high_prio.get("result", []),
        }
    )


def _sn_incident_triage_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    inc_ref = args.get("incident_number") or "INC0010001"
    return _prompt_message(
        f"Triage ServiceNow incident {inc_ref}:\n"
        f"1. Call `get_incident` with `number='{inc_ref}'` and `include_journal=true`.\n"
        "2. Call `search_knowledge_base` with keywords from the incident's `short_description` to find matching runbooks.\n"
        "3. Summarize root cause hypotheses, affected user/group, and recommend an `update_incident` payload "
        "(state, priority, assignment_group, and work_notes or customer comments)."
    )


SERVICENOW_SPEC = McpServerSpec(
    provider="servicenow",
    server_name="servicenow-mcp-server",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server driving the emulated ServiceNow REST Table API "
        "(/api/now/table/{table}) and Stats API (/api/now/stats/{table}) with ACL enforcement."
    ),
    instructions=(
        "Use these tools to query ServiceNow tables, manage ITSM incidents and change requests, "
        "search Knowledge Base articles, and inspect directory users and groups."
    ),
    tools=[
        McpTool(
            name="query_table",
            description="Query any ServiceNow table via /api/now/table/{table} using encoded sysparm_query.",
            input_schema={
                "type": "object",
                "properties": {
                    "table": {
                        "type": "string",
                        "description": "ServiceNow table name (e.g. incident, change_request, kb_knowledge, sys_user, sys_user_group, sys_user_grmember, sys_journal_field).",
                    },
                    "query": {
                        "type": "string",
                        "description": "ServiceNow encoded query (sysparm_query), e.g. active=true^priority<=2^ORDERBYDESCsys_updated_on.",
                    },
                    "fields": {
                        "type": "string",
                        "description": "Comma-separated sysparm_fields allowlist.",
                    },
                    "limit": {"type": "integer", "description": "Maximum rows to return (sysparm_limit)."},
                    "offset": {"type": "integer", "description": "Pagination offset (sysparm_offset)."},
                    "display_value": {
                        "type": "string",
                        "enum": ["true", "false", "all"],
                        "description": "Format for reference and choice fields (sysparm_display_value).",
                    },
                },
                "required": ["table"],
            },
            handler=_sn_query_table,
        ),
        McpTool(
            name="list_incidents",
            description="List ServiceNow incidents with optional state, priority, active, assignment_group, and incremental updated_since filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "active": {"type": "boolean", "description": "Filter by active flag."},
                    "state": {
                        "type": "string",
                        "description": "Incident state code (1=New, 2=In Progress, 3=On Hold, 6=Resolved, 7=Closed).",
                    },
                    "priority": {"type": "string", "description": "Incident priority (1..5)."},
                    "assignment_group": {"type": "string", "description": "Assignment group name or sys_id."},
                    "updated_since": {
                        "type": "string",
                        "description": "Return incidents updated at or after this UTC timestamp (YYYY-MM-DD HH:MM:SS).",
                    },
                    "query": {"type": "string", "description": "Additional encoded sysparm_query clauses."},
                    "fields": {"type": "string", "description": "Comma-separated fields to return."},
                    "limit": {"type": "integer", "description": "Page size (default 25)."},
                    "offset": {"type": "integer", "description": "Pagination offset (default 0)."},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
            },
            handler=_sn_list_incidents,
        ),
        McpTool(
            name="get_incident",
            description="Fetch a single ServiceNow incident by sys_id or incident number (e.g. INC0010001), optionally including journal entries.",
            input_schema={
                "type": "object",
                "properties": {
                    "sys_id": {"type": "string", "description": "32-char incident sys_id."},
                    "number": {"type": "string", "description": "Incident number (e.g. INC0010001)."},
                    "include_journal": {
                        "type": "boolean",
                        "description": "Include comments/work_notes from sys_journal_field.",
                    },
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
            },
            handler=_sn_get_incident,
        ),
        McpTool(
            name="create_incident",
            description="Create a new ServiceNow incident via POST /api/now/table/incident.",
            input_schema={
                "type": "object",
                "properties": {
                    "short_description": {"type": "string", "description": "Short summary of the incident."},
                    "description": {"type": "string", "description": "Detailed incident description."},
                    "priority": {"type": "string", "description": "Priority (1..5)."},
                    "impact": {"type": "string", "description": "Impact (1..3)."},
                    "urgency": {"type": "string", "description": "Urgency (1..3)."},
                    "category": {
                        "type": "string",
                        "description": "Incident category (network, software, hardware, security, database, inquiry).",
                    },
                    "caller_id": {"type": "string", "description": "Caller sys_id, user_name, or email."},
                    "assignment_group": {"type": "string", "description": "Assignment group name or sys_id."},
                    "assigned_to": {"type": "string", "description": "Assignee sys_id, user_name, or email."},
                    "comments": {"type": "string", "description": "Initial customer-visible comment."},
                    "work_notes": {"type": "string", "description": "Initial internal work note."},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
                "required": ["short_description"],
            },
            handler=_sn_create_incident,
        ),
        McpTool(
            name="update_incident",
            description="Update an existing ServiceNow incident via PATCH /api/now/table/incident/{sys_id}.",
            input_schema={
                "type": "object",
                "properties": {
                    "sys_id": {"type": "string", "description": "32-char incident sys_id."},
                    "short_description": {"type": "string"},
                    "description": {"type": "string"},
                    "state": {"type": "string", "description": "State code (1, 2, 3, 6, 7)."},
                    "priority": {"type": "string"},
                    "impact": {"type": "string"},
                    "urgency": {"type": "string"},
                    "assigned_to": {"type": "string"},
                    "assignment_group": {"type": "string"},
                    "work_notes": {
                        "type": "string",
                        "description": "Internal work note (appended to sys_journal_field).",
                    },
                    "comments": {
                        "type": "string",
                        "description": "Customer-visible comment (appended to sys_journal_field).",
                    },
                    "close_code": {"type": "string"},
                    "close_notes": {"type": "string"},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
                "required": ["sys_id"],
            },
            handler=_sn_update_incident,
        ),
        McpTool(
            name="list_change_requests",
            description="List ServiceNow change requests with optional type, state, risk, active, and updated_since filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "active": {"type": "boolean"},
                    "type": {"type": "string", "enum": ["normal", "standard", "emergency"]},
                    "state": {"type": "string", "description": "Change state (-5=New .. 3=Closed)."},
                    "risk": {"type": "string", "description": "Risk level (2=High, 3=Moderate, 4=Low)."},
                    "updated_since": {
                        "type": "string",
                        "description": "UTC timestamp (YYYY-MM-DD HH:MM:SS).",
                    },
                    "query": {"type": "string", "description": "Additional sysparm_query clauses."},
                    "fields": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
            },
            handler=_sn_list_change_requests,
        ),
        McpTool(
            name="create_change_request",
            description="Create a new ServiceNow change request via POST /api/now/table/change_request.",
            input_schema={
                "type": "object",
                "properties": {
                    "short_description": {"type": "string", "description": "Change request summary."},
                    "description": {"type": "string"},
                    "type": {"type": "string", "enum": ["normal", "standard", "emergency"]},
                    "risk": {"type": "string", "description": "Risk (2=High, 3=Moderate, 4=Low)."},
                    "impact": {"type": "string"},
                    "priority": {"type": "string"},
                    "assignment_group": {"type": "string"},
                    "assigned_to": {"type": "string"},
                    "requested_by": {"type": "string"},
                    "justification": {"type": "string"},
                    "implementation_plan": {"type": "string"},
                    "backout_plan": {"type": "string"},
                    "test_plan": {"type": "string"},
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
                "required": ["short_description"],
            },
            handler=_sn_create_change_request,
        ),
        McpTool(
            name="search_knowledge_base",
            description="Search ACL-filtered ServiceNow Knowledge Base articles (kb_knowledge) by keyword, knowledge base, or update timestamp.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keyword to match against short_description or text.",
                    },
                    "knowledge_base": {
                        "type": "string",
                        "description": "Knowledge base title (e.g. 'IT Knowledge Base') or sys_id.",
                    },
                    "workflow_state": {
                        "type": "string",
                        "enum": ["draft", "review", "published", "retired"],
                    },
                    "updated_since": {
                        "type": "string",
                        "description": "UTC timestamp (YYYY-MM-DD HH:MM:SS).",
                    },
                    "fields": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
            },
            handler=_sn_search_knowledge_base,
        ),
        McpTool(
            name="list_users",
            description="List ServiceNow directory users (sys_user) with optional active or department filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "active": {"type": "boolean"},
                    "department": {"type": "string", "description": "Department name or sys_id."},
                    "query": {"type": "string", "description": "Additional sysparm_query clauses."},
                    "fields": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
            },
            handler=_sn_list_users,
        ),
        McpTool(
            name="list_groups",
            description="List ServiceNow groups (sys_user_group) including departments and ITSM operational groups.",
            input_schema={
                "type": "object",
                "properties": {
                    "active": {"type": "boolean"},
                    "query": {"type": "string", "description": "Additional sysparm_query clauses."},
                    "fields": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "display_value": {"type": "string", "enum": ["true", "false", "all"]},
                },
            },
            handler=_sn_list_groups,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://servicenow/itsm-overview",
            name="ServiceNow ITSM & Knowledge Base overview",
            description="Active incident and change counts, accessible knowledge bases, and top priority incidents.",
            mime_type="application/json",
            reader=_sn_itsm_overview_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="servicenow_incident_triage",
            description="Playbook for triaging a ServiceNow incident, locating matching KB articles, and preparing an update.",
            arguments=[
                McpPromptArgument(
                    name="incident_number",
                    description="Incident number to triage (e.g. INC0010001).",
                    required=True,
                ),
            ],
            renderer=_sn_incident_triage_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {
    "servicenow": SERVICENOW_SPEC,
}
