"""Native Python MCP 2025-03-26 server spec for the GitLab REST API v4 emulator.

Every tool, resource, and prompt drives the emulated GitLab HTTP API (``/api/v4/...``)
through :class:`McpCallContext` using real GitLab authentication headers
(``PRIVATE-TOKEN`` or delegated OAuth ``Authorization: Bearer``) and URL-encoded
project/file paths.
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

_GITLAB_HOST = "gitlab.com"


async def _gitlab_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        token = await call.bearer_token(user=call.user, app_only=False, host=_GITLAB_HOST)
        return {"Authorization": f"Bearer {token}"}
    token = call.ctx.setting("TOKEN", "glpat_halcyon_local") or "glpat_halcyon_local"
    return {"PRIVATE-TOKEN": token}


async def _gitlab_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    headers = await _gitlab_headers(call)
    return await call.api_json(
        method,
        path,
        host=_GITLAB_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


def _enc_project(project_id: Any) -> str:
    return quote(str(project_id).strip("/"), safe="")


def _csv(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        parts = [str(v).strip() for v in val if v is not None and str(v).strip()]
        return ",".join(parts) if parts else None
    text = str(val).strip()
    return text or None


def _bool_param(val: Any) -> str | None:
    if val is None:
        return None
    return "true" if bool(val) else "false"


# -- Tool handlers -------------------------------------------------------------


async def _gitlab_get_current_user(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _gitlab_call(call, "GET", "/api/v4/user")


async def _gitlab_list_groups(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _gitlab_call(
        call,
        "GET",
        "/api/v4/groups",
        params={
            "search": args.get("search"),
            "visibility": args.get("visibility"),
            "min_access_level": args.get("min_access_level"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _gitlab_list_projects(call: McpCallContext, args: dict[str, Any]) -> Any:
    group_id = args.get("group_id")
    params: dict[str, Any] = {
        "search": args.get("search"),
        "visibility": args.get("visibility"),
        "membership": _bool_param(args.get("membership")),
        "per_page": args.get("per_page"),
        "page": args.get("page"),
    }
    if group_id is not None and str(group_id).strip():
        return await _gitlab_call(
            call, "GET", f"/api/v4/groups/{_enc_project(group_id)}/projects", params=params
        )
    return await _gitlab_call(call, "GET", "/api/v4/projects", params=params)


async def _gitlab_get_project_tree(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    return await _gitlab_call(
        call,
        "GET",
        f"/api/v4/projects/{pid}/repository/tree",
        params={
            "ref": args.get("ref"),
            "path": args.get("path"),
            "recursive": _bool_param(args.get("recursive")),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _gitlab_get_file_contents(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    enc_path = quote(str(args["file_path"]).strip("/"), safe="")
    data = await _gitlab_call(
        call,
        "GET",
        f"/api/v4/projects/{pid}/repository/files/{enc_path}",
        params={"ref": args.get("ref") or "main"},
    )
    if isinstance(data, dict) and data.get("encoding") == "base64" and isinstance(data.get("content"), str):
        try:
            decoded = base64.b64decode(data["content"]).decode("utf-8")
            return {**data, "decoded_content": decoded}
        except Exception:
            return data
    return data


async def _gitlab_list_issues(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    return await _gitlab_call(
        call,
        "GET",
        f"/api/v4/projects/{pid}/issues",
        params={
            "state": args.get("state"),
            "labels": _csv(args.get("labels")),
            "author_username": args.get("author_username"),
            "assignee_username": args.get("assignee_username"),
            "search": args.get("search"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _gitlab_create_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    body: dict[str, Any] = {"title": str(args["title"])}
    for field in ("description", "labels", "assignee_ids", "confidential", "due_date"):
        if args.get(field) is not None:
            body[field] = args[field]
    return await _gitlab_call(call, "POST", f"/api/v4/projects/{pid}/issues", json_body=body)


async def _gitlab_list_merge_requests(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    return await _gitlab_call(
        call,
        "GET",
        f"/api/v4/projects/{pid}/merge_requests",
        params={
            "state": args.get("state"),
            "source_branch": args.get("source_branch"),
            "target_branch": args.get("target_branch"),
            "labels": _csv(args.get("labels")),
            "search": args.get("search"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _gitlab_create_merge_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    body: dict[str, Any] = {
        "source_branch": str(args["source_branch"]),
        "target_branch": str(args["target_branch"]),
        "title": str(args["title"]),
    }
    for field in ("description", "labels", "assignee_ids", "reviewer_ids", "remove_source_branch", "draft"):
        if args.get(field) is not None:
            body[field] = args[field]
    return await _gitlab_call(call, "POST", f"/api/v4/projects/{pid}/merge_requests", json_body=body)


async def _gitlab_merge_merge_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    iid = int(args["iid"])
    body: dict[str, Any] = {}
    for field in ("sha", "squash", "should_remove_source_branch", "merge_commit_message"):
        if args.get(field) is not None:
            body[field] = args[field]
    return await _gitlab_call(
        call, "PUT", f"/api/v4/projects/{pid}/merge_requests/{iid}/merge", json_body=body
    )


async def _gitlab_list_wiki_pages(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _enc_project(args["project_id"])
    return await _gitlab_call(
        call,
        "GET",
        f"/api/v4/projects/{pid}/wikis",
        params={
            "with_content": _bool_param(args.get("with_content")),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _gitlab_search(call: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "scope": str(args["scope"]),
        "search": str(args["search"]),
        "per_page": args.get("per_page"),
        "page": args.get("page"),
    }
    project_id = args.get("project_id")
    if project_id is not None and str(project_id).strip():
        return await _gitlab_call(
            call, "GET", f"/api/v4/projects/{_enc_project(project_id)}/search", params=params
        )
    return await _gitlab_call(call, "GET", "/api/v4/search", params=params)


# -- Resource & Prompt ---------------------------------------------------------


async def _read_projects_resource(call: McpCallContext) -> str:
    projects = await _gitlab_call(call, "GET", "/api/v4/projects", params={"per_page": 100})
    summary = [
        {
            "id": p.get("id"),
            "path_with_namespace": p.get("path_with_namespace"),
            "visibility": p.get("visibility"),
            "default_branch": p.get("default_branch"),
            "description": p.get("description"),
        }
        for p in (projects if isinstance(projects, list) else [])
    ]
    return json.dumps({"count": len(summary), "projects": summary}, indent=2)


def _render_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    project = args.get("project_id", "halcyon/platform")
    focus = args.get("focus", "open issues and merge requests")
    return [
        {
            "role": "user",
            "content": {
                "type": "text",
                "text": (
                    f"Review GitLab project '{project}' focusing on {focus}. "
                    "Use list_issues, list_merge_requests, get_project_tree, and list_wiki_pages "
                    "to summarize current engineering status, blockers, and next actions."
                ),
            },
        }
    ]


# -- Spec Registration ---------------------------------------------------------

GITLAB_SPEC = McpServerSpec(
    provider="gitlab",
    server_name="gitlab-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-featured GitLab MCP server aligned with community GitLab MCP conventions "
        "and backed directly by the emulated GitLab REST API v4 (/api/v4/*) with full visibility "
        "and role ACL enforcement."
    ),
    instructions=(
        "Use these tools to inspect and manage GitLab groups, projects, repository trees/files, "
        "issues, merge requests, wikis, and ACL-filtered search. Project IDs accept either numeric IDs "
        "(e.g. 1001) or full paths (e.g. 'halcyon/platform')."
    ),
    tools=[
        McpTool(
            name="get_current_user",
            description="Return the authenticated GitLab user profile (/api/v4/user).",
            input_schema={"type": "object", "properties": {}},
            handler=_gitlab_get_current_user,
        ),
        McpTool(
            name="list_groups",
            description="List GitLab groups visible to the caller, with optional search and visibility filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "Filter groups by name or path substring."},
                    "visibility": {"type": "string", "enum": ["public", "internal", "private"]},
                    "min_access_level": {
                        "type": "integer",
                        "description": "Minimum GitLab access level (10-50).",
                    },
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_list_groups,
        ),
        McpTool(
            name="list_projects",
            description="List accessible GitLab projects globally or within a specific group.",
            input_schema={
                "type": "object",
                "properties": {
                    "group_id": {
                        "type": "string",
                        "description": "Optional group ID or path to scope listing.",
                    },
                    "search": {"type": "string"},
                    "visibility": {"type": "string", "enum": ["public", "internal", "private"]},
                    "membership": {"type": "boolean"},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_list_projects,
        ),
        McpTool(
            name="get_project_tree",
            description="List files and directories in a GitLab project repository tree.",
            input_schema={
                "type": "object",
                "required": ["project_id"],
                "properties": {
                    "project_id": {
                        "type": "string",
                        "description": "Numeric project ID or 'namespace/path'.",
                    },
                    "ref": {
                        "type": "string",
                        "description": "Branch name or commit SHA (defaults to default branch).",
                    },
                    "path": {"type": "string", "description": "Subdirectory path inside the repository."},
                    "recursive": {"type": "boolean"},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_get_project_tree,
        ),
        McpTool(
            name="get_file_contents",
            description="Fetch a file from a GitLab repository (includes base64 metadata and decoded UTF-8 text).",
            input_schema={
                "type": "object",
                "required": ["project_id", "file_path"],
                "properties": {
                    "project_id": {
                        "type": "string",
                        "description": "Numeric project ID or 'namespace/path'.",
                    },
                    "file_path": {"type": "string", "description": "Repository-relative file path."},
                    "ref": {"type": "string", "description": "Branch or commit SHA (default: main)."},
                },
            },
            handler=_gitlab_get_file_contents,
        ),
        McpTool(
            name="list_issues",
            description="List issues in a GitLab project with state, label, assignee, and text filters.",
            input_schema={
                "type": "object",
                "required": ["project_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "state": {"type": "string", "enum": ["opened", "closed", "all"]},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "author_username": {"type": "string"},
                    "assignee_username": {"type": "string"},
                    "search": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_list_issues,
        ),
        McpTool(
            name="create_issue",
            description="Create a new issue in a GitLab project.",
            input_schema={
                "type": "object",
                "required": ["project_id", "title"],
                "properties": {
                    "project_id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "assignee_ids": {"type": "array", "items": {"type": "integer"}},
                    "confidential": {"type": "boolean"},
                    "due_date": {"type": "string"},
                },
            },
            handler=_gitlab_create_issue,
        ),
        McpTool(
            name="list_merge_requests",
            description="List merge requests in a GitLab project.",
            input_schema={
                "type": "object",
                "required": ["project_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "state": {"type": "string", "enum": ["opened", "closed", "merged", "all"]},
                    "source_branch": {"type": "string"},
                    "target_branch": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "search": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_list_merge_requests,
        ),
        McpTool(
            name="create_merge_request",
            description="Open a new merge request between two branches in a GitLab project.",
            input_schema={
                "type": "object",
                "required": ["project_id", "source_branch", "target_branch", "title"],
                "properties": {
                    "project_id": {"type": "string"},
                    "source_branch": {"type": "string"},
                    "target_branch": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "assignee_ids": {"type": "array", "items": {"type": "integer"}},
                    "reviewer_ids": {"type": "array", "items": {"type": "integer"}},
                    "remove_source_branch": {"type": "boolean"},
                    "draft": {"type": "boolean"},
                },
            },
            handler=_gitlab_create_merge_request,
        ),
        McpTool(
            name="merge_merge_request",
            description="Merge an open GitLab merge request into its target branch.",
            input_schema={
                "type": "object",
                "required": ["project_id", "iid"],
                "properties": {
                    "project_id": {"type": "string"},
                    "iid": {"type": "integer"},
                    "sha": {"type": "string"},
                    "squash": {"type": "boolean"},
                    "should_remove_source_branch": {"type": "boolean"},
                    "merge_commit_message": {"type": "string"},
                },
            },
            handler=_gitlab_merge_merge_request,
        ),
        McpTool(
            name="list_wiki_pages",
            description="List wiki pages for a GitLab project (optionally including markdown content).",
            input_schema={
                "type": "object",
                "required": ["project_id"],
                "properties": {
                    "project_id": {"type": "string"},
                    "with_content": {"type": "boolean"},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_list_wiki_pages,
        ),
        McpTool(
            name="search_gitlab",
            description="Run ACL-filtered GitLab search across projects, issues, merge_requests, or blobs.",
            input_schema={
                "type": "object",
                "required": ["scope", "search"],
                "properties": {
                    "scope": {"type": "string", "enum": ["projects", "issues", "merge_requests", "blobs"]},
                    "search": {"type": "string"},
                    "project_id": {
                        "type": "string",
                        "description": "Optional project ID/path to narrow search.",
                    },
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
            },
            handler=_gitlab_search,
        ),
    ],
    resources=[
        McpResource(
            uri="gitlab://projects",
            name="Accessible GitLab Projects",
            description="Summary of all GitLab projects visible to the authenticated MCP caller.",
            mime_type="application/json",
            reader=_read_projects_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="review_project_activity",
            description="Summarize open issues, merge requests, and wiki docs for a GitLab project.",
            arguments=[
                McpPromptArgument(
                    name="project_id",
                    description="Numeric project ID or 'namespace/path' (e.g. halcyon/platform).",
                    required=True,
                ),
                McpPromptArgument(
                    name="focus",
                    description="Optional review focus (e.g. security, release readiness, open MRs).",
                    required=False,
                ),
            ],
            renderer=_render_review_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {"gitlab": GITLAB_SPEC}
