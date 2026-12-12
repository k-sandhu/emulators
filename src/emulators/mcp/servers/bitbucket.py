"""Native Python MCP 2025-03-26 server specification for the Bitbucket Cloud provider."""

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

_BITBUCKET_HOST = "api.bitbucket.org"
_DEFAULT_WORKSPACE = "halcyonadvisory"


async def _bb_request(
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
        token = await call.bearer_token(user=call.user, app_only=False, host=_BITBUCKET_HOST)
        headers["Authorization"] = f"Bearer {token}"
    else:
        app_password = call.ctx.setting("APP_PASSWORD", "bb_app_local") or "bb_app_local"
        auth = ("arjun.mehta", app_password)

    return await call.api_json(
        method,
        path,
        host=_BITBUCKET_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
        auth=auth,
    )


async def _bb_get_me(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _bb_request(call, "GET", "/2.0/user")


async def _bb_list_workspaces(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _bb_request(
        call,
        "GET",
        "/2.0/workspaces",
        params={
            "role": args.get("role"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_list_repositories(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    return await _bb_request(
        call,
        "GET",
        f"/2.0/repositories/{workspace}",
        params={
            "q": args.get("q"),
            "role": args.get("role"),
            "sort": args.get("sort"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_get_source(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    commit = str(args.get("commit") or "").strip()
    raw_path = str(args.get("path") or "").strip("/")

    if not commit and not raw_path:
        endpoint = f"/2.0/repositories/{workspace}/{repo_slug}/src"
    else:
        effective_commit = commit or "main"
        encoded_commit = "/".join(quote(seg, safe="") for seg in effective_commit.split("/"))
        if raw_path:
            encoded_path = "/".join(quote(seg, safe="") for seg in raw_path.split("/"))
            endpoint = f"/2.0/repositories/{workspace}/{repo_slug}/src/{encoded_commit}/{encoded_path}"
        else:
            endpoint = f"/2.0/repositories/{workspace}/{repo_slug}/src/{encoded_commit}"

    return await _bb_request(
        call,
        "GET",
        endpoint,
        params={
            "format": args.get("format"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_list_branches(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    return await _bb_request(
        call,
        "GET",
        f"/2.0/repositories/{workspace}/{repo_slug}/refs/branches",
        params={
            "q": args.get("q"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_list_commits(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    return await _bb_request(
        call,
        "GET",
        f"/2.0/repositories/{workspace}/{repo_slug}/commits",
        params={
            "include": args.get("include"),
            "exclude": args.get("exclude"),
            "path": args.get("path"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_list_pull_requests(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    return await _bb_request(
        call,
        "GET",
        f"/2.0/repositories/{workspace}/{repo_slug}/pullrequests",
        params={
            "state": args.get("state"),
            "q": args.get("q"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_create_pull_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    body: dict[str, Any] = {
        "title": str(args["title"]),
        "source": {"branch": {"name": str(args["source_branch"])}},
    }
    if args.get("destination_branch"):
        body["destination"] = {"branch": {"name": str(args["destination_branch"])}}
    if args.get("description") is not None:
        body["description"] = str(args["description"])
    if args.get("close_source_branch") is not None:
        body["close_source_branch"] = bool(args["close_source_branch"])
    return await _bb_request(
        call,
        "POST",
        f"/2.0/repositories/{workspace}/{repo_slug}/pullrequests",
        json_body=body,
    )


async def _bb_list_issues(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    return await _bb_request(
        call,
        "GET",
        f"/2.0/repositories/{workspace}/{repo_slug}/issues",
        params={
            "state": args.get("state"),
            "kind": args.get("kind"),
            "priority": args.get("priority"),
            "q": args.get("q"),
            "pagelen": args.get("pagelen"),
            "page": args.get("page"),
        },
    )


async def _bb_create_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    workspace = quote(str(args.get("workspace") or _DEFAULT_WORKSPACE), safe="")
    repo_slug = quote(str(args["repo_slug"]), safe="")
    body: dict[str, Any] = {"title": str(args["title"])}
    if args.get("content") is not None:
        body["content"] = {"raw": str(args["content"])}
    for field in ("kind", "priority", "state"):
        if args.get(field) is not None:
            body[field] = str(args[field])
    if args.get("assignee") is not None:
        body["assignee"] = {"username": str(args["assignee"])}
    return await _bb_request(
        call,
        "POST",
        f"/2.0/repositories/{workspace}/{repo_slug}/issues",
        json_body=body,
    )


async def _read_workspace_overview(call: McpCallContext) -> str:
    ws = await _bb_request(call, "GET", f"/2.0/workspaces/{_DEFAULT_WORKSPACE}")
    repos = await _bb_request(call, "GET", f"/2.0/repositories/{_DEFAULT_WORKSPACE}", params={"pagelen": 50})
    return json.dumps({"workspace": ws, "repositories": repos.get("values", [])}, indent=2, default=str)


async def _render_review_pr_prompt(call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    workspace = quote(args.get("workspace") or _DEFAULT_WORKSPACE, safe="")
    repo_slug = quote(args.get("repo_slug") or "platform", safe="")
    pr_id = args.get("pr_id") or "1"
    pr = await _bb_request(call, "GET", f"/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}")
    comments = await _bb_request(
        call, "GET", f"/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}/comments"
    )
    text = (
        f"Review Bitbucket pull request #{pr.get('id')} in {workspace}/{repo_slug}:\n"
        f"Title: {pr.get('title')}\n"
        f"State: {pr.get('state')}\n"
        f"Source: {pr.get('source', {}).get('branch', {}).get('name')} -> "
        f"Destination: {pr.get('destination', {}).get('branch', {}).get('name')}\n"
        f"Description:\n{pr.get('description') or '(none)'}\n\n"
        f"Existing comments ({comments.get('size', 0)}):\n"
        f"{json.dumps(comments.get('values', []), indent=2, default=str)}\n\n"
        "Identify correctness, security, and maintainability feedback."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


SPECS: dict[str, McpServerSpec] = {
    "bitbucket": McpServerSpec(
        provider="bitbucket",
        server_name="bitbucket-cloud-mcp",
        server_version="1.0.0",
        matches_official=False,
        official_status="custom-full",
        official_reference=None,
        official_notes=(
            "Custom MCP server for the Bitbucket Cloud REST API 2.0 emulator covering "
            "workspaces, repositories, source browsing, branches, commits, pull requests, and issues."
        ),
        instructions=(
            "Use these tools to inspect and manage Bitbucket Cloud workspaces, repositories, "
            "source files, branches, commits, pull requests, and issues in the Halcyon Advisory workspace."
        ),
        tools=[
            McpTool(
                name="get_me",
                description="Return the authenticated Bitbucket Cloud user profile.",
                input_schema={"type": "object", "properties": {}},
                handler=_bb_get_me,
            ),
            McpTool(
                name="list_workspaces",
                description="List Bitbucket Cloud workspaces accessible to the authenticated user.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "role": {
                            "type": "string",
                            "description": "Optional role filter (owner, collaborator).",
                        },
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_list_workspaces,
            ),
            McpTool(
                name="list_repositories",
                description="List visible repositories in a Bitbucket workspace (respecting ACLs).",
                input_schema={
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "q": {"type": "string", "description": "Optional Bitbucket query filter."},
                        "role": {"type": "string"},
                        "sort": {"type": "string"},
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_list_repositories,
            ),
            McpTool(
                name="get_source",
                description=(
                    "Browse a repository directory or fetch raw file contents at a branch or commit hash."
                ),
                input_schema={
                    "type": "object",
                    "required": ["repo_slug"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "commit": {
                            "type": "string",
                            "description": "Branch name or commit hash (default main).",
                        },
                        "path": {
                            "type": "string",
                            "description": "File or directory path inside the repository.",
                        },
                        "format": {
                            "type": "string",
                            "description": "Optional 'meta' for file metadata JSON.",
                        },
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_get_source,
            ),
            McpTool(
                name="list_branches",
                description="List branches in a Bitbucket repository.",
                input_schema={
                    "type": "object",
                    "required": ["repo_slug"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "q": {"type": "string"},
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_list_branches,
            ),
            McpTool(
                name="list_commits",
                description="List commits in a Bitbucket repository.",
                input_schema={
                    "type": "object",
                    "required": ["repo_slug"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "include": {"type": "string", "description": "Branch or commit hash to start from."},
                        "exclude": {"type": "string", "description": "Branch or commit hash to exclude."},
                        "path": {"type": "string", "description": "Filter commits modifying this file path."},
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_list_commits,
            ),
            McpTool(
                name="list_pull_requests",
                description="List pull requests in a Bitbucket repository.",
                input_schema={
                    "type": "object",
                    "required": ["repo_slug"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "state": {
                            "type": "string",
                            "description": "OPEN, MERGED, DECLINED, SUPERSEDED, or ALL.",
                        },
                        "q": {"type": "string"},
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_list_pull_requests,
            ),
            McpTool(
                name="create_pull_request",
                description="Create a new pull request in a Bitbucket repository.",
                input_schema={
                    "type": "object",
                    "required": ["repo_slug", "title", "source_branch"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "title": {"type": "string"},
                        "source_branch": {"type": "string"},
                        "destination_branch": {"type": "string", "default": "main"},
                        "description": {"type": "string"},
                        "close_source_branch": {"type": "boolean"},
                    },
                },
                handler=_bb_create_pull_request,
            ),
            McpTool(
                name="list_issues",
                description="List issues in a Bitbucket repository.",
                input_schema={
                    "type": "object",
                    "required": ["repo_slug"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "state": {"type": "string"},
                        "kind": {"type": "string"},
                        "priority": {"type": "string"},
                        "q": {"type": "string"},
                        "pagelen": {"type": "integer"},
                        "page": {"type": "integer"},
                    },
                },
                handler=_bb_list_issues,
            ),
            McpTool(
                name="create_issue",
                description="Create a new issue in a Bitbucket repository.",
                input_schema={
                    "type": "object",
                    "required": ["repo_slug", "title"],
                    "properties": {
                        "workspace": {"type": "string", "default": _DEFAULT_WORKSPACE},
                        "repo_slug": {"type": "string"},
                        "title": {"type": "string"},
                        "content": {"type": "string"},
                        "kind": {"type": "string", "enum": ["bug", "enhancement", "proposal", "task"]},
                        "priority": {
                            "type": "string",
                            "enum": ["trivial", "minor", "major", "critical", "blocker"],
                        },
                        "state": {"type": "string"},
                        "assignee": {"type": "string"},
                    },
                },
                handler=_bb_create_issue,
            ),
        ],
        resources=[
            McpResource(
                uri="emulators://bitbucket/workspace/halcyonadvisory",
                name="Bitbucket Halcyon Advisory workspace overview",
                description="Workspace metadata and visible repositories in halcyonadvisory.",
                mime_type="application/json",
                reader=_read_workspace_overview,
            ),
        ],
        prompts=[
            McpPrompt(
                name="review_pull_request",
                description="Gather a Bitbucket pull request and its comments for structured code review.",
                arguments=[
                    McpPromptArgument(
                        name="workspace",
                        description="Workspace slug (default halcyonadvisory).",
                        required=False,
                    ),
                    McpPromptArgument(
                        name="repo_slug",
                        description="Repository slug (e.g. platform).",
                        required=True,
                    ),
                    McpPromptArgument(
                        name="pr_id",
                        description="Numeric pull request ID (e.g. 1).",
                        required=True,
                    ),
                ],
                renderer=_render_review_pr_prompt,
            ),
        ],
    )
}
