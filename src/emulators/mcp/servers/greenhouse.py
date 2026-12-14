"""Native Python MCP server for the Greenhouse Recruiting (Harvest API v1) emulator.

Every tool invokes the real Greenhouse Harvest HTTP API over ``call.api_json(...)``
using either the caller's delegated Bearer token (enforcing full fail-closed RBAC) or
HTTP Basic Harvest API key authentication.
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
    McpTool,
)
from emulators.providers.greenhouse.common import DEFAULT_API_KEY


async def _gh_headers(call: McpCallContext, *, on_behalf_of: int | str | None = None) -> dict[str, str]:
    """Build Greenhouse Harvest auth headers respecting ``call.user`` / ``call.access_token`` ACLs."""
    headers: dict[str, str] = {}
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host="harvest.greenhouse.io")
        headers["Authorization"] = f"Bearer {token}"
    else:
        api_key = call.ctx.setting("API_KEY", DEFAULT_API_KEY) or DEFAULT_API_KEY
        encoded = base64.b64encode(f"{api_key}:".encode()).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    if on_behalf_of is not None:
        headers["On-Behalf-Of"] = str(on_behalf_of)
    return headers


async def _gh_api(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    on_behalf_of: int | str | None = None,
) -> Any:
    headers = await _gh_headers(call, on_behalf_of=on_behalf_of)
    return await call.api_json(
        method,
        path,
        host="harvest.greenhouse.io",
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _list_jobs(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gh_api(
        call,
        "GET",
        "/v1/jobs",
        params={
            "status": args.get("status"),
            "department_id": args.get("department_id"),
            "office_id": args.get("office_id"),
            "requisition_id": args.get("requisition_id"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _get_job(call: McpCallContext, args: dict[str, Any]) -> Any:
    job_id = quote(str(args["job_id"]), safe="")
    return await _gh_api(call, "GET", f"/v1/jobs/{job_id}")


async def _list_job_stages(call: McpCallContext, args: dict[str, Any]) -> Any:
    job_id = quote(str(args["job_id"]), safe="")
    return await _gh_api(call, "GET", f"/v1/jobs/{job_id}/stages")


async def _list_candidates(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gh_api(
        call,
        "GET",
        "/v1/candidates",
        params={
            "job_id": args.get("job_id"),
            "email": args.get("email"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _get_candidate(call: McpCallContext, args: dict[str, Any]) -> Any:
    candidate_id = quote(str(args["candidate_id"]), safe="")
    return await _gh_api(call, "GET", f"/v1/candidates/{candidate_id}")


async def _create_candidate(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "first_name": args["first_name"],
        "last_name": args["last_name"],
    }
    for opt in ("company", "title", "tags", "is_private"):
        if opt in args and args[opt] is not None:
            body[opt] = args[opt]
    if args.get("email"):
        body["email_addresses"] = [{"value": str(args["email"]), "type": "personal"}]
    if args.get("phone"):
        body["phone_numbers"] = [{"value": str(args["phone"]), "type": "mobile"}]
    if args.get("job_id") is not None:
        app_entry: dict[str, Any] = {"job_id": int(args["job_id"])}
        if args.get("source_id") is not None:
            app_entry["source_id"] = int(args["source_id"])
        body["applications"] = [app_entry]
    return await _gh_api(
        call,
        "POST",
        "/v1/candidates",
        json_body=body,
        on_behalf_of=args.get("on_behalf_of"),
    )


async def _add_candidate_note(call: McpCallContext, args: dict[str, Any]) -> Any:
    candidate_id = quote(str(args["candidate_id"]), safe="")
    body: dict[str, Any] = {
        "body": args["body"],
        "visibility": args.get("visibility", "public"),
    }
    if "private" in args:
        body["private"] = bool(args["private"])
    return await _gh_api(
        call,
        "POST",
        f"/v1/candidates/{candidate_id}/activity_feed/notes",
        json_body=body,
        on_behalf_of=args.get("on_behalf_of"),
    )


async def _list_applications(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gh_api(
        call,
        "GET",
        "/v1/applications",
        params={
            "job_id": args.get("job_id"),
            "candidate_id": args.get("candidate_id"),
            "status": args.get("status"),
            "stage_id": args.get("stage_id"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _move_application_stage(call: McpCallContext, args: dict[str, Any]) -> Any:
    app_id = quote(str(args["application_id"]), safe="")
    body: dict[str, Any] = {"to_stage_id": int(args["to_stage_id"])}
    if args.get("from_stage_id") is not None:
        body["from_stage_id"] = int(args["from_stage_id"])
    return await _gh_api(
        call,
        "POST",
        f"/v1/applications/{app_id}/move",
        json_body=body,
        on_behalf_of=args.get("on_behalf_of"),
    )


async def _advance_application(call: McpCallContext, args: dict[str, Any]) -> Any:
    app_id = quote(str(args["application_id"]), safe="")
    body: dict[str, Any] = {}
    if args.get("from_stage_id") is not None:
        body["from_stage_id"] = int(args["from_stage_id"])
    return await _gh_api(
        call,
        "POST",
        f"/v1/applications/{app_id}/advance",
        json_body=body,
        on_behalf_of=args.get("on_behalf_of"),
    )


async def _reject_application(call: McpCallContext, args: dict[str, Any]) -> Any:
    app_id = quote(str(args["application_id"]), safe="")
    body: dict[str, Any] = {}
    if args.get("rejection_reason_id") is not None:
        body["rejection_reason_id"] = int(args["rejection_reason_id"])
    if args.get("notes"):
        body["notes"] = str(args["notes"])
    return await _gh_api(
        call,
        "POST",
        f"/v1/applications/{app_id}/reject",
        json_body=body,
        on_behalf_of=args.get("on_behalf_of"),
    )


async def _hire_application(call: McpCallContext, args: dict[str, Any]) -> Any:
    app_id = quote(str(args["application_id"]), safe="")
    body: dict[str, Any] = {}
    if args.get("start_date"):
        body["start_date"] = str(args["start_date"])
    if args.get("opening_id") is not None:
        body["opening_id"] = int(args["opening_id"])
    if args.get("close_reason_id") is not None:
        body["close_reason_id"] = int(args["close_reason_id"])
    return await _gh_api(
        call,
        "POST",
        f"/v1/applications/{app_id}/hire",
        json_body=body,
        on_behalf_of=args.get("on_behalf_of"),
    )


async def _list_scheduled_interviews(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gh_api(
        call,
        "GET",
        "/v1/scheduled_interviews",
        params={
            "application_id": args.get("application_id"),
            "starts_after": args.get("starts_after"),
            "starts_before": args.get("starts_before"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _list_scorecards(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gh_api(
        call,
        "GET",
        "/v1/scorecards",
        params={
            "application_id": args.get("application_id"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _list_offers(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gh_api(
        call,
        "GET",
        "/v1/offers",
        params={
            "application_id": args.get("application_id"),
            "status": args.get("status"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _read_pipeline_resource(call: McpCallContext) -> str:
    jobs = await _gh_api(call, "GET", "/v1/jobs", params={"status": "open"})
    apps = await _gh_api(call, "GET", "/v1/applications", params={"status": "active"})
    summary = [
        {
            "job_id": j["id"],
            "name": j["name"],
            "requisition_id": j.get("requisition_id"),
            "confidential": j.get("confidential"),
            "active_applications": sum(
                1 for a in apps if any(aj["id"] == j["id"] for aj in (a.get("jobs") or ()))
            ),
        }
        for j in jobs
    ]
    return json.dumps({"open_jobs": summary, "total_active_applications": len(apps)}, indent=2)


def _render_pipeline_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    job_id = args.get("job_id", "<job_id>")
    text = (
        f"Review the active Greenhouse recruiting pipeline for job `{job_id}`.\n"
        f"1. Call `get_job` and `list_job_stages` for job `{job_id}`.\n"
        f"2. Call `list_applications` with `job_id={job_id}` and `status='active'`.\n"
        f"3. Call `list_scorecards` and `list_scheduled_interviews` to summarize candidate momentum.\n"
        f"4. Recommend next stage transitions using `advance_application` or `move_application_stage`."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


GREENHOUSE_SPEC = McpServerSpec(
    provider="greenhouse",
    server_name="greenhouse-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Full-coverage native MCP server over the local Greenhouse Harvest API v1 emulator "
        "covering jobs, stages, candidates, notes, application pipeline transitions, "
        "scheduled interviews, scorecards, and offers with strict fail-closed RBAC."
    ),
    instructions=(
        "Use `list_jobs` and `list_job_stages` to inspect open requisitions and interview stages, "
        "`list_candidates` / `list_applications` to review applicants, `list_scheduled_interviews` "
        "and `list_scorecards` to evaluate feedback, and `move_application_stage`, "
        "`advance_application`, `reject_application`, or `hire_application` to drive recruiting transitions."
    ),
    tools=[
        McpTool(
            name="list_jobs",
            description="List accessible Greenhouse jobs with optional status, department, office, or requisition filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "closed", "draft"]},
                    "department_id": {"type": "integer"},
                    "office_id": {"type": "integer"},
                    "requisition_id": {"type": "string"},
                    "per_page": {"type": "integer", "minimum": 1, "maximum": 500},
                    "page": {"type": "integer", "minimum": 1},
                },
            },
            handler=_list_jobs,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_job",
            description="Retrieve full details for a single Greenhouse job including openings and hiring team.",
            input_schema={
                "type": "object",
                "properties": {"job_id": {"type": "integer", "description": "Greenhouse job ID."}},
                "required": ["job_id"],
            },
            handler=_get_job,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_job_stages",
            description="List ordered interview pipeline stages for a Greenhouse job.",
            input_schema={
                "type": "object",
                "properties": {"job_id": {"type": "integer", "description": "Greenhouse job ID."}},
                "required": ["job_id"],
            },
            handler=_list_job_stages,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_candidates",
            description="List accessible Greenhouse candidates, optionally filtered by job_id or email.",
            input_schema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "integer"},
                    "email": {"type": "string"},
                    "per_page": {"type": "integer", "minimum": 1, "maximum": 500},
                    "page": {"type": "integer", "minimum": 1},
                },
            },
            handler=_list_candidates,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_candidate",
            description="Retrieve full profile, applications, and resume attachments for a Greenhouse candidate.",
            input_schema={
                "type": "object",
                "properties": {
                    "candidate_id": {"type": "integer", "description": "Greenhouse candidate ID."}
                },
                "required": ["candidate_id"],
            },
            handler=_get_candidate,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_candidate",
            description="Create a new Greenhouse candidate and optionally submit an initial application to a job.",
            input_schema={
                "type": "object",
                "properties": {
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "company": {"type": "string"},
                    "title": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "job_id": {"type": "integer", "description": "Optional job ID to attach an application."},
                    "source_id": {"type": "integer"},
                    "is_private": {"type": "boolean"},
                    "on_behalf_of": {
                        "type": "integer",
                        "description": "Optional Greenhouse user ID for audit.",
                    },
                },
                "required": ["first_name", "last_name"],
            },
            handler=_create_candidate,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="add_candidate_note",
            description="Add a public or private note to a candidate's Greenhouse activity feed.",
            input_schema={
                "type": "object",
                "properties": {
                    "candidate_id": {"type": "integer"},
                    "body": {"type": "string"},
                    "visibility": {"type": "string", "enum": ["public", "private", "admin_only"]},
                    "private": {"type": "boolean"},
                    "on_behalf_of": {"type": "integer"},
                },
                "required": ["candidate_id", "body"],
            },
            handler=_add_candidate_note,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="list_applications",
            description="List accessible Greenhouse applications filtered by job, candidate, status, or stage.",
            input_schema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "integer"},
                    "candidate_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["active", "rejected", "hired"]},
                    "stage_id": {"type": "integer"},
                    "per_page": {"type": "integer", "minimum": 1, "maximum": 500},
                    "page": {"type": "integer", "minimum": 1},
                },
            },
            handler=_list_applications,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="move_application_stage",
            description="Move an active Greenhouse application to a specific stage on its job.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "from_stage_id": {"type": "integer"},
                    "to_stage_id": {"type": "integer"},
                    "on_behalf_of": {"type": "integer"},
                },
                "required": ["application_id", "to_stage_id"],
            },
            handler=_move_application_stage,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="advance_application",
            description="Advance an active Greenhouse application to the next pipeline stage.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "from_stage_id": {"type": "integer"},
                    "on_behalf_of": {"type": "integer"},
                },
                "required": ["application_id"],
            },
            handler=_advance_application,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="reject_application",
            description="Reject a Greenhouse application with an optional rejection reason and note.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "rejection_reason_id": {"type": "integer"},
                    "notes": {"type": "string"},
                    "on_behalf_of": {"type": "integer"},
                },
                "required": ["application_id"],
            },
            handler=_reject_application,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="hire_application",
            description="Mark a Greenhouse application as hired, closing an opening and accepting an unresolved offer.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "start_date": {"type": "string", "description": "Optional YYYY-MM-DD start date."},
                    "opening_id": {"type": "integer"},
                    "close_reason_id": {"type": "integer"},
                    "on_behalf_of": {"type": "integer"},
                },
                "required": ["application_id"],
            },
            handler=_hire_application,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="list_scheduled_interviews",
            description="List accessible scheduled interviews, optionally filtered by application or start window.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "starts_after": {"type": "string"},
                    "starts_before": {"type": "string"},
                    "per_page": {"type": "integer", "minimum": 1, "maximum": 500},
                    "page": {"type": "integer", "minimum": 1},
                },
            },
            handler=_list_scheduled_interviews,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_scorecards",
            description="List accessible interview scorecards and recommendations, optionally filtered by application.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "per_page": {"type": "integer", "minimum": 1, "maximum": 500},
                    "page": {"type": "integer", "minimum": 1},
                },
            },
            handler=_list_scorecards,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_offers",
            description="List accessible employment offers (Site Admins and job hiring team members only).",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "integer"},
                    "status": {
                        "type": "string",
                        "enum": ["unresolved", "accepted", "rejected", "deprecated"],
                    },
                    "per_page": {"type": "integer", "minimum": 1, "maximum": 500},
                    "page": {"type": "integer", "minimum": 1},
                },
            },
            handler=_list_offers,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="greenhouse://pipeline",
            name="Greenhouse open recruiting pipeline",
            description="Summary of accessible open jobs and active application counts.",
            mime_type="application/json",
            reader=_read_pipeline_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="candidate_pipeline_review",
            description="Guide an AI recruiter through inspecting a job's pipeline, interviews, and scorecards.",
            arguments=[
                McpPromptArgument(
                    name="job_id",
                    description="Greenhouse job ID to review.",
                    required=True,
                ),
            ],
            renderer=_render_pipeline_review_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"greenhouse": GREENHOUSE_SPEC}
