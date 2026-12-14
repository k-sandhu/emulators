"""Native Python MCP 2025-03-26 server specs for DevTools, Commerce & Support providers.

Covers: github, linear, shopify, zendesk, pagerduty.
Every tool, resource, and prompt drives the provider's real emulated HTTP API through
:class:`McpCallContext` using exact vendor authentication headers, query parameters,
and request/response wire shapes.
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
from emulators.mcp.servers._tools import alias, tool

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _creds(call: McpCallContext) -> dict[str, Any]:
    info = call.ctx.provider.info(call.ctx)
    return dict(info.get("credentials") or {})


def _json_text(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _csv_param(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        parts = [str(v).strip() for v in value if v is not None and str(v).strip()]
        return ",".join(parts) if parts else None
    text = str(value).strip()
    return text or None


def _bool_str(value: bool | None) -> str | None:
    if value is None:
        return None
    return "true" if value else "false"


# ---------------------------------------------------------------------------
# 1. GitHub (official-matched: github/github-mcp-server)
# ---------------------------------------------------------------------------

_GITHUB_HOST = "api.github.com"


async def _github_headers(call: McpCallContext) -> dict[str, str]:
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host=_GITHUB_HOST)
    else:
        token = call.ctx.setting("TOKEN", "ghp_halcyon_local") or "ghp_halcyon_local"
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


async def _github_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    headers = await _github_headers(call)
    return await call.api_json(
        method,
        path,
        host=_GITHUB_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _github_get_me(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _github_call(call, "GET", "/user")


async def _github_list_repositories(call: McpCallContext, args: dict[str, Any]) -> Any:
    org = args.get("org")
    username = args.get("username")
    params: dict[str, Any] = {
        "sort": args.get("sort"),
        "direction": args.get("direction"),
        "per_page": args.get("per_page"),
        "page": args.get("page"),
    }
    if org:
        params["type"] = args.get("type")
        return await _github_call(call, "GET", f"/orgs/{quote(str(org), safe='')}/repos", params=params)
    if username:
        return await _github_call(call, "GET", f"/users/{quote(str(username), safe='')}/repos", params=params)
    params["visibility"] = args.get("visibility") or args.get("type")
    return await _github_call(call, "GET", "/user/repos", params=params)


async def _github_get_file_contents(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    raw_path = str(args.get("path") or "").strip("/")
    endpoint = f"/repos/{owner}/{repo}/contents"
    if raw_path:
        encoded_path = "/".join(quote(seg, safe="") for seg in raw_path.split("/"))
        endpoint = f"{endpoint}/{encoded_path}"
    data = await _github_call(call, "GET", endpoint, params={"ref": args.get("ref")})
    if isinstance(data, dict) and data.get("type") == "file" and data.get("encoding") == "base64":
        raw_b64 = data.get("content")
        if isinstance(raw_b64, str):
            try:
                decoded = base64.b64decode(raw_b64).decode("utf-8")
                return {**data, "decoded_content": decoded}
            except Exception:
                return data
    return data


async def _github_create_or_update_file(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    clean_path = str(args["path"]).strip("/")
    encoded_path = "/".join(quote(seg, safe="") for seg in clean_path.split("/"))
    content_str = str(args["content"])
    content_b64 = base64.b64encode(content_str.encode("utf-8")).decode("ascii")
    body: dict[str, Any] = {
        "message": str(args["message"]),
        "content": content_b64,
        "branch": str(args["branch"]),
    }
    if args.get("sha"):
        body["sha"] = str(args["sha"])
    return await _github_call(
        call,
        "PUT",
        f"/repos/{owner}/{repo}/contents/{encoded_path}",
        json_body=body,
    )


async def _github_list_branches(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    return await _github_call(
        call,
        "GET",
        f"/repos/{owner}/{repo}/branches",
        params={"per_page": args.get("per_page"), "page": args.get("page")},
    )


async def _github_create_branch(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    branch = str(args["branch"]).strip()
    sha = args.get("sha")
    if not sha:
        from_branch = args.get("from_branch")
        if not from_branch:
            repo_meta = await _github_call(call, "GET", f"/repos/{owner}/{repo}")
            from_branch = repo_meta.get("default_branch", "main")
        encoded_from = "/".join(quote(seg, safe="") for seg in str(from_branch).strip("/").split("/"))
        ref_obj = await _github_call(call, "GET", f"/repos/{owner}/{repo}/git/ref/heads/{encoded_from}")
        sha = ref_obj["object"]["sha"]
    return await _github_call(
        call,
        "POST",
        f"/repos/{owner}/{repo}/git/refs",
        json_body={"ref": f"refs/heads/{branch}", "sha": str(sha)},
    )


async def _github_list_commits(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    return await _github_call(
        call,
        "GET",
        f"/repos/{owner}/{repo}/commits",
        params={
            "sha": args.get("sha"),
            "author": args.get("author"),
            "path": args.get("path"),
            "since": args.get("since"),
            "until": args.get("until"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _github_list_issues(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    return await _github_call(
        call,
        "GET",
        f"/repos/{owner}/{repo}/issues",
        params={
            "state": args.get("state"),
            "labels": _csv_param(args.get("labels")),
            "assignee": args.get("assignee"),
            "creator": args.get("creator"),
            "milestone": args.get("milestone"),
            "since": args.get("since"),
            "sort": args.get("sort"),
            "direction": args.get("direction"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _github_create_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    body: dict[str, Any] = {"title": str(args["title"])}
    for field in ("body", "assignees", "labels", "milestone"):
        if args.get(field) is not None:
            body[field] = args[field]
    return await _github_call(call, "POST", f"/repos/{owner}/{repo}/issues", json_body=body)


async def _github_add_issue_comment(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    issue_number = int(args["issue_number"])
    return await _github_call(
        call,
        "POST",
        f"/repos/{owner}/{repo}/issues/{issue_number}/comments",
        json_body={"body": str(args["body"])},
    )


async def _github_list_pull_requests(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    return await _github_call(
        call,
        "GET",
        f"/repos/{owner}/{repo}/pulls",
        params={
            "state": args.get("state"),
            "head": args.get("head"),
            "base": args.get("base"),
            "sort": args.get("sort"),
            "direction": args.get("direction"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _github_create_pull_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    body: dict[str, Any] = {
        "title": str(args["title"]),
        "head": str(args["head"]),
        "base": str(args["base"]),
    }
    if args.get("body") is not None:
        body["body"] = str(args["body"])
    if args.get("draft") is not None:
        body["draft"] = bool(args["draft"])
    return await _github_call(call, "POST", f"/repos/{owner}/{repo}/pulls", json_body=body)


async def _github_merge_pull_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    owner = quote(str(args["owner"]), safe="")
    repo = quote(str(args["repo"]), safe="")
    pull_number = int(args["pull_number"])
    body: dict[str, Any] = {}
    for field in ("commit_title", "commit_message", "sha", "merge_method"):
        if args.get(field) is not None:
            body[field] = str(args[field])
    return await _github_call(
        call,
        "PUT",
        f"/repos/{owner}/{repo}/pulls/{pull_number}/merge",
        json_body=body,
    )


async def _github_search_repositories(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _github_call(
        call,
        "GET",
        "/search/repositories",
        params={
            "q": str(args["query"]),
            "sort": args.get("sort"),
            "order": args.get("order"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _github_search_issues(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _github_call(
        call,
        "GET",
        "/search/issues",
        params={
            "q": str(args["query"]),
            "sort": args.get("sort"),
            "order": args.get("order"),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _github_search_code(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _github_call(
        call,
        "GET",
        "/search/code",
        params={
            "q": str(args["query"]),
            "per_page": args.get("per_page"),
            "page": args.get("page"),
        },
    )


async def _github_repositories_resource(call: McpCallContext) -> str:
    org_login = str(_creds(call).get("org") or "halcyonadvisory")
    org = await _github_call(call, "GET", f"/orgs/{org_login}")
    repos = await _github_call(call, "GET", "/user/repos", params={"per_page": 100})
    summary = [
        {
            "full_name": r["full_name"],
            "private": r["private"],
            "default_branch": r["default_branch"],
            "language": r.get("language"),
            "open_issues_count": r.get("open_issues_count", 0),
        }
        for r in repos
    ]
    return _json_text(
        {
            "organization": {"login": org["login"], "name": org.get("name"), "email": org.get("email")},
            "repositories": summary,
        }
    )


def _github_pr_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    owner = args.get("owner", "halcyonadvisory")
    repo = args.get("repo", "halcyon-platform")
    pull_number = args.get("pull_number", "4")
    return _prompt_message(
        f"Review pull request #{pull_number} in {owner}/{repo}. "
        "1) Call list_pull_requests to confirm the PR head/base branches and status. "
        "2) Call list_commits on the head branch and get_file_contents on key changed files. "
        "3) Summarize risks, test coverage, and add an actionable review comment via add_issue_comment "
        "before recommending whether to call merge_pull_request."
    )


GITHUB_SPEC = McpServerSpec(
    provider="github",
    server_name="github-mcp-server",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://github.com/github/github-mcp-server (GitHub Official MCP Server)",
    official_notes=(
        "Matches official github/github-mcp-server tool names and schemas against the local "
        "GitHub REST API v3 (api.github.com)."
    ),
    instructions=(
        "Use GitHub MCP tools to inspect repositories, read and commit file contents, manage branches, "
        "triage issues, open and merge pull requests, and run repository/issue/code searches."
    ),
    tools=[
        McpTool(
            name="get_me",
            description="Get details of the currently authenticated GitHub user.",
            input_schema={"type": "object", "properties": {}},
            handler=_github_get_me,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_repositories",
            description="List repositories accessible to the authenticated user, an org, or a username.",
            input_schema={
                "type": "object",
                "properties": {
                    "org": {
                        "type": "string",
                        "description": "Optional organization login (e.g. halcyonadvisory).",
                    },
                    "username": {"type": "string", "description": "Optional user login to list repos for."},
                    "type": {
                        "type": "string",
                        "enum": ["all", "public", "private"],
                        "description": "Repository visibility filter.",
                    },
                    "visibility": {
                        "type": "string",
                        "enum": ["all", "public", "private"],
                        "description": "Visibility filter for /user/repos.",
                    },
                    "sort": {
                        "type": "string",
                        "enum": ["created", "updated", "pushed", "full_name"],
                    },
                    "direction": {"type": "string", "enum": ["asc", "desc"]},
                    "per_page": {"type": "integer", "description": "Results per page (1-100)."},
                    "page": {"type": "integer", "description": "1-based page number."},
                },
            },
            handler=_github_list_repositories,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_file_contents",
            description="Get the contents of a file or directory in a GitHub repository.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner (org or username)."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "path": {
                        "type": "string",
                        "description": "File or directory path (omit or empty string for repo root).",
                    },
                    "ref": {"type": "string", "description": "Optional branch name or commit SHA."},
                },
                "required": ["owner", "repo"],
            },
            handler=_github_get_file_contents,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_or_update_file",
            description="Create or update a single UTF-8 file in a GitHub repository branch.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "path": {"type": "string", "description": "File path within the repository."},
                    "content": {"type": "string", "description": "Plain UTF-8 file content to commit."},
                    "message": {"type": "string", "description": "Git commit message."},
                    "branch": {"type": "string", "description": "Target branch name."},
                    "sha": {
                        "type": "string",
                        "description": "Current blob SHA of the file being replaced (required for updates).",
                    },
                },
                "required": ["owner", "repo", "path", "content", "message", "branch"],
            },
            handler=_github_create_or_update_file,
        ),
        McpTool(
            name="list_branches",
            description="List branches in a GitHub repository.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["owner", "repo"],
            },
            handler=_github_list_branches,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_branch",
            description="Create a new branch from an existing branch or commit SHA.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "branch": {"type": "string", "description": "New branch name (without refs/heads/)."},
                    "from_branch": {
                        "type": "string",
                        "description": "Source branch to branch from (defaults to repo default_branch).",
                    },
                    "sha": {"type": "string", "description": "Optional explicit commit SHA to branch from."},
                },
                "required": ["owner", "repo", "branch"],
            },
            handler=_github_create_branch,
        ),
        McpTool(
            name="list_commits",
            description="List commits on a branch or path in a GitHub repository.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "sha": {"type": "string", "description": "Branch name or commit SHA to start from."},
                    "author": {"type": "string", "description": "Filter by GitHub login or email."},
                    "path": {"type": "string", "description": "Only commits touching this file path."},
                    "since": {"type": "string", "description": "ISO 8601 start timestamp."},
                    "until": {"type": "string", "description": "ISO 8601 end timestamp."},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["owner", "repo"],
            },
            handler=_github_list_commits,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_issues",
            description="List issues in a GitHub repository with optional filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "state": {"type": "string", "enum": ["open", "closed", "all"]},
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Label names to filter by.",
                    },
                    "assignee": {"type": "string"},
                    "creator": {"type": "string"},
                    "milestone": {"type": "string"},
                    "since": {"type": "string"},
                    "sort": {"type": "string", "enum": ["created", "updated", "comments"]},
                    "direction": {"type": "string", "enum": ["asc", "desc"]},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["owner", "repo"],
            },
            handler=_github_list_issues,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_issue",
            description="Create a new issue in a GitHub repository.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "title": {"type": "string", "description": "Issue title."},
                    "body": {"type": "string", "description": "Issue markdown body."},
                    "assignees": {"type": "array", "items": {"type": "string"}},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "milestone": {"type": "integer"},
                },
                "required": ["owner", "repo", "title"],
            },
            handler=_github_create_issue,
        ),
        McpTool(
            name="add_issue_comment",
            description="Add a comment to an existing GitHub issue or pull request.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "issue_number": {"type": "integer", "description": "Issue or pull request number."},
                    "body": {"type": "string", "description": "Comment body text."},
                },
                "required": ["owner", "repo", "issue_number", "body"],
            },
            handler=_github_add_issue_comment,
        ),
        McpTool(
            name="list_pull_requests",
            description="List pull requests in a GitHub repository.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "state": {"type": "string", "enum": ["open", "closed", "all"]},
                    "head": {"type": "string", "description": "Filter by head branch name."},
                    "base": {"type": "string", "description": "Filter by base branch name."},
                    "sort": {"type": "string", "enum": ["created", "updated"]},
                    "direction": {"type": "string", "enum": ["asc", "desc"]},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["owner", "repo"],
            },
            handler=_github_list_pull_requests,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_pull_request",
            description="Create a new pull request between two branches in a GitHub repository.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "title": {"type": "string", "description": "Pull request title."},
                    "head": {"type": "string", "description": "Branch containing changes."},
                    "base": {"type": "string", "description": "Target branch to merge into."},
                    "body": {"type": "string", "description": "Pull request description."},
                    "draft": {"type": "boolean", "description": "Create as a draft pull request."},
                },
                "required": ["owner", "repo", "title", "head", "base"],
            },
            handler=_github_create_pull_request,
        ),
        McpTool(
            name="merge_pull_request",
            description="Merge an open pull request into its base branch.",
            input_schema={
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner."},
                    "repo": {"type": "string", "description": "Repository name."},
                    "pull_number": {"type": "integer", "description": "Pull request number to merge."},
                    "commit_title": {"type": "string", "description": "Optional merge commit title."},
                    "commit_message": {"type": "string", "description": "Optional merge commit body."},
                    "sha": {
                        "type": "string",
                        "description": "Optional expected head SHA for optimistic lock.",
                    },
                    "merge_method": {
                        "type": "string",
                        "enum": ["merge", "squash", "rebase"],
                        "description": "Merge strategy (default: merge).",
                    },
                },
                "required": ["owner", "repo", "pull_number"],
            },
            handler=_github_merge_pull_request,
        ),
        McpTool(
            name="search_repositories",
            description="Search visible GitHub repositories using GitHub search qualifiers.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (supports org:, user:, language:, is:public|private, topic:).",
                    },
                    "sort": {"type": "string", "enum": ["stars", "forks", "updated"]},
                    "order": {"type": "string", "enum": ["asc", "desc"]},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["query"],
            },
            handler=_github_search_repositories,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="search_issues",
            description="Search visible GitHub issues and pull requests using GitHub search qualifiers.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (supports repo:, org:, is:issue|pr|open|closed|merged, label:, author:).",
                    },
                    "sort": {"type": "string", "enum": ["created", "updated"]},
                    "order": {"type": "string", "enum": ["asc", "desc"]},
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["query"],
            },
            handler=_github_search_issues,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="search_code",
            description="Search default-branch file paths and contents across visible GitHub repositories.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Code search query (supports repo:, org:, filename:, path:, extension:).",
                    },
                    "per_page": {"type": "integer"},
                    "page": {"type": "integer"},
                },
                "required": ["query"],
            },
            handler=_github_search_code,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://github/repositories",
            name="GitHub organization repositories",
            description="Summary of the Halcyon Advisory GitHub organization and accessible repositories.",
            mime_type="application/json",
            reader=_github_repositories_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="github_pr_review",
            description="Structured checklist to review a GitHub pull request and post feedback.",
            arguments=[
                McpPromptArgument(name="owner", description="Repository owner", required=True),
                McpPromptArgument(name="repo", description="Repository name", required=True),
                McpPromptArgument(name="pull_number", description="Pull request number", required=True),
            ],
            renderer=_github_pr_review_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 2. Linear (official-matched: Linear Official MCP Server via POST /graphql)
# ---------------------------------------------------------------------------

_LINEAR_HOST = "api.linear.app"


async def _linear_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host=_LINEAR_HOST)
        auth_val = f"Bearer {tok}"
    else:
        default_emp = call.ctx.world.active_employees[0].id if call.ctx.world.active_employees else "local"
        api_key = call.ctx.setting("API_KEY", f"lin_api_{default_emp}") or f"lin_api_{default_emp}"
        auth_val = str(api_key)
    return {
        "Authorization": auth_val,
        "Content-Type": "application/json",
    }


async def _linear_gql(
    call: McpCallContext,
    query: str,
    variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    headers = await _linear_headers(call)
    body: dict[str, Any] = {"query": query}
    if variables is not None:
        clean_vars = {k: v for k, v in variables.items() if v is not None}
        if clean_vars:
            body["variables"] = clean_vars
    resp = await call.api_json(
        "POST",
        "/graphql",
        host=_LINEAR_HOST,
        json_body=body,
        headers=headers,
    )
    if isinstance(resp, dict) and resp.get("errors"):
        msgs = "; ".join(str(e.get("message", e)) for e in resp["errors"])
        raise RuntimeError(f"Linear GraphQL error: {msgs}")
    return dict(resp.get("data") or {})


async def _linear_resolve_team_id(call: McpCallContext, team_ref: str) -> str:
    if team_ref.startswith("team_"):
        return team_ref
    data = await _linear_gql(
        call, "query ResolveTeam($key: String!) { team(key: $key) { id } }", {"key": team_ref}
    )
    team = data.get("team")
    if isinstance(team, dict) and team.get("id"):
        return str(team["id"])
    return team_ref


async def _linear_resolve_issue_id(call: McpCallContext, issue_ref: str) -> str:
    if issue_ref.startswith("issue_") or issue_ref.startswith("iss_"):
        return issue_ref
    data = await _linear_gql(
        call, "query ResolveIssue($id: String!) { issue(id: $id) { id } }", {"id": issue_ref}
    )
    issue = data.get("issue")
    if isinstance(issue, dict) and issue.get("id"):
        return str(issue["id"])
    return issue_ref


async def _linear_get_viewer(call: McpCallContext, _args: dict[str, Any]) -> Any:
    query = """
    query Viewer {
      viewer {
        id
        name
        displayName
        email
        admin
        active
        timezone
      }
    }
    """
    data = await _linear_gql(call, query)
    return data["viewer"]


async def _linear_list_teams(call: McpCallContext, args: dict[str, Any]) -> Any:
    flt: dict[str, Any] | None = None
    if args.get("name"):
        flt = {"name": {"contains": str(args["name"])}}
    query = """
    query ListTeams($first: Int, $after: String, $filter: TeamFilter) {
      teams(first: $first, after: $after, filter: $filter) {
        nodes {
          id
          key
          name
          description
          private
          color
        }
        pageInfo {
          hasNextPage
          hasPreviousPage
          startCursor
          endCursor
        }
      }
    }
    """
    data = await _linear_gql(
        call,
        query,
        {
            "first": args.get("first"),
            "after": args.get("after"),
            "filter": flt,
        },
    )
    return data["teams"]


async def _linear_get_team(call: McpCallContext, args: dict[str, Any]) -> Any:
    query = """
    query GetTeam($id: String, $key: String) {
      team(id: $id, key: $key) {
        id
        key
        name
        description
        private
        color
      }
    }
    """
    variables = {"id": args.get("id"), "key": args.get("key")}
    data = await _linear_gql(call, query, variables)
    return data["team"]


async def _linear_list_issues(call: McpCallContext, args: dict[str, Any]) -> Any:
    flt: dict[str, Any] = {}
    if args.get("team"):
        team_id = await _linear_resolve_team_id(call, str(args["team"]))
        flt["team"] = {"id": team_id}
    if args.get("query"):
        flt["title"] = {"contains": str(args["query"])}
    if args.get("completedAt"):
        value = args["completedAt"]
        flt["completedAt"] = value if isinstance(value, dict) else {"gte": value}
    query = """
    query ListIssues($first: Int, $after: String, $filter: IssueFilter) {
      issues(first: $first, after: $after, filter: $filter) {
        nodes {
          id
          identifier
          title
          description
          priority
          priorityLabel
          url
          completedAt
          createdAt
          updatedAt
          team {
            id
            key
            name
          }
          state {
            id
            name
            type
          }
          assignee {
            id
            name
            email
          }
        }
        pageInfo {
          hasNextPage
          hasPreviousPage
          startCursor
          endCursor
        }
      }
    }
    """
    data = await _linear_gql(
        call,
        query,
        {
            "first": args.get("first"),
            "after": args.get("after"),
            "filter": flt or None,
        },
    )
    return data["issues"]


async def _linear_get_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    query = """
    query GetIssue($id: String!) {
      issue(id: $id) {
        id
        identifier
        title
        description
        priority
        priorityLabel
        url
        createdAt
        updatedAt
        team {
          id
          key
          name
        }
        state {
          id
          name
          type
        }
        assignee {
          id
          name
          email
        }
        creator {
          id
          name
          email
        }
        comments {
          id
          body
          createdAt
          user {
            id
            name
            email
          }
        }
      }
    }
    """
    data = await _linear_gql(call, query, {"id": str(args["id"])})
    return data["issue"]


async def _linear_create_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    team_id = await _linear_resolve_team_id(call, str(args["teamId"]))
    inp: dict[str, Any] = {
        "title": str(args["title"]),
        "teamId": team_id,
    }
    for field in ("description", "priority", "stateId", "assigneeId"):
        if args.get(field) is not None:
            inp[field] = args[field]
    mutation = """
    mutation CreateIssue($input: IssueCreateInput!) {
      issueCreate(input: $input) {
        success
        lastSyncId
        issue {
          id
          identifier
          title
          description
          priority
          priorityLabel
          url
          completedAt
          createdAt
          team {
            id
            key
            name
          }
          state {
            id
            name
            type
          }
          assignee {
            id
            name
            email
          }
        }
      }
    }
    """
    data = await _linear_gql(call, mutation, {"input": inp})
    return data["issueCreate"]


async def _linear_update_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    issue_id = await _linear_resolve_issue_id(call, str(args["id"]))
    inp: dict[str, Any] = {}
    for field in ("title", "description", "priority"):
        if field in args and args[field] is not None:
            inp[field] = args[field]
    mutation = """
    mutation UpdateIssue($id: String!, $input: IssueUpdateInput!) {
      issueUpdate(id: $id, input: $input) {
        success
        issue {
          id
          identifier
          title
          description
          priority
          priorityLabel
          updatedAt
          team {
            id
            key
            name
          }
          state {
            id
            name
            type
          }
          assignee {
            id
            name
            email
          }
        }
      }
    }
    """
    data = await _linear_gql(call, mutation, {"id": issue_id, "input": inp})
    return data["issueUpdate"]


async def _linear_create_comment(call: McpCallContext, args: dict[str, Any]) -> Any:
    issue_id = await _linear_resolve_issue_id(call, str(args["issueId"]))
    inp: dict[str, Any] = {
        "issueId": issue_id,
        "body": str(args["body"]),
    }
    mutation = """
    mutation CreateComment($input: CommentCreateInput!) {
      commentCreate(input: $input) {
        success
        comment {
          id
          body
          createdAt
          issue {
            id
            identifier
          }
          user {
            id
            name
            email
          }
        }
      }
    }
    """
    data = await _linear_gql(call, mutation, {"input": inp})
    return data["commentCreate"]


async def _linear_search_issues(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _linear_list_issues(
        call,
        {
            "query": str(args["query"]),
            "team": args.get("team"),
            "first": args.get("first"),
            "after": args.get("after"),
        },
    )


async def _linear_workspace_resource(call: McpCallContext) -> str:
    query = """
    query WorkspaceOverview {
      viewer {
        id
        name
        email
        admin
      }
      teams {
        nodes {
          id
          key
          name
          private
        }
      }
    }
    """
    data = await _linear_gql(call, query)
    return _json_text(data)


def _linear_sprint_triage_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    team = args.get("team", "HAL")
    return _prompt_message(
        f"Triage the current backlog for Linear team {team}. "
        "1) Call list_teams and list_issues filtered by team to find unassigned or urgent issues. "
        "2) Call get_issue on priority tickets to inspect existing comments. "
        "3) Recommend priority and ownership updates, then apply them with update_issue "
        "and record triage context via create_comment."
    )


LINEAR_SPEC = McpServerSpec(
    provider="linear",
    server_name="linear-mcp-server",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://linear.app/docs/mcp (Linear Official MCP Server)",
    official_notes=(
        "Matches official Linear MCP Server tool names and parameters, executing GraphQL queries "
        "and mutations against POST /graphql on api.linear.app."
    ),
    instructions=(
        "Use Linear MCP tools to inspect the authenticated viewer, teams, and issues, "
        "search issues by title, create or update issues, and post comments via Linear's GraphQL API."
    ),
    tools=[
        McpTool(
            name="get_viewer",
            description="Get the currently authenticated Linear viewer profile.",
            input_schema={"type": "object", "properties": {}},
            handler=_linear_get_viewer,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_teams",
            description="List Linear teams visible to the authenticated caller.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Optional team name substring filter."},
                    "first": {"type": "integer", "description": "Page size (default 50, max 100)."},
                    "after": {"type": "string", "description": "Relay pagination cursor."},
                },
            },
            handler=_linear_list_teams,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_team",
            description="Fetch a single Linear team by ID or key.",
            input_schema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Linear team ID."},
                    "key": {"type": "string", "description": "Linear team key (e.g. HALTM1)."},
                },
            },
            handler=_linear_get_team,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_issues",
            description="List Linear issues with optional team and title filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "completedAt": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    k: {"type": "string"} for k in ("gt", "gte", "lt", "lte", "eq")
                                },
                                "additionalProperties": False,
                            },
                        ]
                    },
                    "team": {"type": "string", "description": "Team key or ID."},
                    "query": {"type": "string", "description": "Title substring filter."},
                    "first": {"type": "integer"},
                    "after": {"type": "string"},
                },
            },
            handler=_linear_list_issues,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_issue",
            description="Retrieve full details (including comments) for a single Linear issue.",
            input_schema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Issue ID or human identifier."},
                },
                "required": ["id"],
            },
            handler=_linear_get_issue,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_issue",
            description="Create a new Linear issue via the issueCreate GraphQL mutation.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Issue title."},
                    "teamId": {"type": "string", "description": "Target team ID or key."},
                    "description": {"type": "string", "description": "Markdown issue description."},
                    "priority": {
                        "type": "integer",
                        "description": "Priority 0-4 (1=Urgent, 2=High, 3=Medium, 4=Low).",
                    },
                    "stateId": {"type": "string", "description": "Optional workflow state ID."},
                    "assigneeId": {"type": "string", "description": "Optional assignee ID."},
                },
                "required": ["title", "teamId"],
            },
            handler=_linear_create_issue,
        ),
        McpTool(
            name="update_issue",
            description="Update an existing Linear issue via the issueUpdate GraphQL mutation.",
            input_schema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Issue ID or identifier."},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "priority": {"type": "integer"},
                },
                "required": ["id"],
            },
            handler=_linear_update_issue,
        ),
        McpTool(
            name="create_comment",
            description="Add a comment to a Linear issue via the commentCreate GraphQL mutation.",
            input_schema={
                "type": "object",
                "properties": {
                    "issueId": {"type": "string", "description": "Issue ID or identifier."},
                    "body": {"type": "string", "description": "Markdown comment body."},
                },
                "required": ["issueId", "body"],
            },
            handler=_linear_create_comment,
        ),
        McpTool(
            name="search_issues",
            description="Search Linear issues by title substring, optionally scoped to a team.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Title search term."},
                    "team": {"type": "string", "description": "Optional team key or ID filter."},
                    "first": {"type": "integer"},
                    "after": {"type": "string"},
                },
                "required": ["query"],
            },
            handler=_linear_search_issues,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://linear/workspace",
            name="Linear workspace overview",
            description="Authenticated viewer and accessible teams in Linear.",
            mime_type="application/json",
            reader=_linear_workspace_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="linear_sprint_triage",
            description="Workflow prompt to review and triage open Linear issues for a team.",
            arguments=[
                McpPromptArgument(
                    name="team", description="Linear team key (e.g. ENG, OPS, SUP)", required=True
                ),
            ],
            renderer=_linear_sprint_triage_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 3. Shopify (official-matched: Shopify Admin MCP Server)
# ---------------------------------------------------------------------------

_SHOPIFY_HOST = "halcyonadvisory.myshopify.com"
_SHOPIFY_PREFIX = "/admin/api/2024-10"


async def _shopify_headers(call: McpCallContext) -> dict[str, str]:
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host=_SHOPIFY_HOST)
    else:
        token = call.ctx.setting("ACCESS_TOKEN", "shpat_halcyon_local") or "shpat_halcyon_local"
    return {
        "X-Shopify-Access-Token": str(token),
        "Accept": "application/json",
    }


async def _shopify_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    headers = await _shopify_headers(call)
    return await call.api_json(
        method,
        f"{_SHOPIFY_PREFIX}{path}",
        host=_SHOPIFY_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _shopify_graphql(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "POST",
        "/admin/api/2026-10/graphql.json",
        host=_SHOPIFY_HOST,
        headers=await _shopify_headers(call),
        json_body=args,
    )


async def _shopify_get_shop(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(call, "GET", "/shop.json", params={"fields": args.get("fields")})


async def _shopify_list_locations(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/locations.json",
        params={
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
            "fields": args.get("fields"),
        },
    )


async def _shopify_list_products(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/products.json",
        params={
            "ids": _csv_param(args.get("ids")),
            "since_id": args.get("since_id"),
            "title": args.get("title"),
            "vendor": args.get("vendor"),
            "handle": args.get("handle"),
            "product_type": args.get("product_type"),
            "status": args.get("status"),
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
            "fields": args.get("fields"),
        },
    )


async def _shopify_create_product(call: McpCallContext, args: dict[str, Any]) -> Any:
    product: dict[str, Any] = {"title": str(args["title"])}
    for field in ("body_html", "vendor", "product_type", "handle", "status", "tags", "variants", "options"):
        if args.get(field) is not None:
            product[field] = args[field]
    return await _shopify_call(call, "POST", "/products.json", json_body={"product": product})


async def _shopify_list_inventory_levels(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/inventory_levels.json",
        params={
            "inventory_item_ids": _csv_param(args.get("inventory_item_ids")),
            "location_ids": _csv_param(args.get("location_ids")),
            "updated_at_min": args.get("updated_at_min"),
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
        },
    )


async def _shopify_adjust_inventory_level(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "POST",
        "/inventory_levels/adjust.json",
        json_body={
            "inventory_item_id": int(args["inventory_item_id"]),
            "location_id": int(args["location_id"]),
            "available_adjustment": int(args["available_adjustment"]),
        },
    )


async def _shopify_list_customers(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/customers.json",
        params={
            "ids": _csv_param(args.get("ids")),
            "since_id": args.get("since_id"),
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
            "fields": args.get("fields"),
        },
    )


async def _shopify_search_customers(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/customers/search.json",
        params={
            "query": str(args["query"]),
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
            "fields": args.get("fields"),
        },
    )


async def _shopify_list_orders(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/orders.json",
        params={
            "ids": _csv_param(args.get("ids")),
            "since_id": args.get("since_id"),
            "name": args.get("name"),
            "status": args.get("status"),
            "financial_status": args.get("financial_status"),
            "fulfillment_status": args.get("fulfillment_status"),
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
            "fields": args.get("fields"),
        },
    )


async def _shopify_create_order(call: McpCallContext, args: dict[str, Any]) -> Any:
    order: dict[str, Any] = {"line_items": list(args["line_items"])}
    for field in (
        "customer",
        "email",
        "phone",
        "financial_status",
        "location_id",
        "note",
        "tags",
        "inventory_behaviour",
        "currency",
        "shipping_address",
        "billing_address",
        "test",
    ):
        if args.get(field) is not None:
            order[field] = args[field]
    return await _shopify_call(call, "POST", "/orders.json", json_body={"order": order})


async def _shopify_fulfill_order(call: McpCallContext, args: dict[str, Any]) -> Any:
    order_id = int(args["order_id"])
    fulfillment: dict[str, Any] = {}
    for field in (
        "location_id",
        "tracking_company",
        "tracking_number",
        "tracking_numbers",
        "tracking_url",
        "tracking_urls",
        "notify_customer",
        "line_items",
        "shipment_status",
    ):
        if args.get(field) is not None:
            fulfillment[field] = args[field]
    return await _shopify_call(
        call,
        "POST",
        f"/orders/{order_id}/fulfillments.json",
        json_body={"fulfillment": fulfillment},
    )


async def _shopify_list_draft_orders(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _shopify_call(
        call,
        "GET",
        "/draft_orders.json",
        params={
            "ids": _csv_param(args.get("ids")),
            "since_id": args.get("since_id"),
            "status": args.get("status"),
            "limit": args.get("limit"),
            "page_info": args.get("page_info"),
            "fields": args.get("fields"),
        },
    )


async def _shopify_store_resource(call: McpCallContext) -> str:
    shop = await _shopify_call(call, "GET", "/shop.json")
    locations = await _shopify_call(call, "GET", "/locations.json")
    products_count = await _shopify_call(call, "GET", "/products/count.json")
    orders_count = await _shopify_call(call, "GET", "/orders/count.json", params={"status": "any"})
    customers_count = await _shopify_call(call, "GET", "/customers/count.json")
    return _json_text(
        {
            "shop": shop.get("shop"),
            "locations": locations.get("locations", []),
            "counts": {
                "products": products_count.get("count"),
                "orders": orders_count.get("count"),
                "customers": customers_count.get("count"),
            },
        }
    )


def _shopify_fulfillment_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    order_id = args.get("order_id", "51000001")
    return _prompt_message(
        f"Prepare and execute fulfillment for Shopify order {order_id}. "
        "1) Call list_orders with ids set to the order ID and status='any' to inspect line items and status. "
        "2) Verify stock availability via list_inventory_levels and list_locations. "
        "3) Call fulfill_order with tracking details to mark the order fulfilled."
    )


SHOPIFY_SPEC = McpServerSpec(
    provider="shopify",
    server_name="shopify-admin-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="Shopify Admin MCP Server (products, inventory, orders, fulfillments, customers)",
    official_notes=(
        "Admin REST workflows plus shop and product GraphQL operations. "
        "The admin_graphql tool is a local adapter. Hosted tool schemas remain unverified."
    ),
    instructions=(
        "Use Shopify Admin MCP tools to inspect the storefront, manage catalog products and stock levels, "
        "search customers, create orders, and fulfill shipments."
    ),
    tools=[
        McpTool(
            name="admin_graphql",
            description="Run an Admin GraphQL shop or product operation against this store.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "variables": {"type": "object"},
                    "operationName": {"type": "string"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=_shopify_graphql,
        ),
        McpTool(
            name="get_shop",
            description="Retrieve the Shopify store profile and configuration.",
            input_schema={
                "type": "object",
                "properties": {
                    "fields": {"type": "string", "description": "Optional comma-separated field projection."},
                },
            },
            handler=_shopify_get_shop,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_locations",
            description="List Shopify fulfillment warehouse locations.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max locations to return (1-250)."},
                    "page_info": {"type": "string"},
                    "fields": {"type": "string"},
                },
            },
            handler=_shopify_list_locations,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_products",
            description="List Shopify products with optional filters and cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "since_id": {"type": "integer"},
                    "title": {"type": "string"},
                    "vendor": {"type": "string"},
                    "handle": {"type": "string"},
                    "product_type": {"type": "string"},
                    "status": {"type": "string", "enum": ["active", "archived", "draft"]},
                    "limit": {"type": "integer"},
                    "page_info": {"type": "string"},
                    "fields": {"type": "string"},
                },
            },
            handler=_shopify_list_products,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_product",
            description="Create a new Shopify product with optional variants and initial inventory.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Product title."},
                    "body_html": {"type": "string", "description": "HTML product description."},
                    "vendor": {"type": "string"},
                    "product_type": {"type": "string"},
                    "handle": {"type": "string"},
                    "status": {"type": "string", "enum": ["active", "archived", "draft"]},
                    "tags": {"type": ["string", "array"]},
                    "variants": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Variant definitions (e.g. price, sku, inventory_quantity).",
                    },
                    "options": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["title"],
            },
            handler=_shopify_create_product,
        ),
        McpTool(
            name="list_inventory_levels",
            description="List Shopify inventory levels filtered by inventory_item_ids and/or location_ids.",
            input_schema={
                "type": "object",
                "properties": {
                    "inventory_item_ids": {
                        "type": ["array", "string"],
                        "description": "Inventory item IDs (list of ints or comma-separated string).",
                    },
                    "location_ids": {
                        "type": ["array", "string"],
                        "description": "Location IDs (list of ints or comma-separated string).",
                    },
                    "updated_at_min": {"type": "string"},
                    "limit": {"type": "integer"},
                    "page_info": {"type": "string"},
                },
            },
            handler=_shopify_list_inventory_levels,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="adjust_inventory_level",
            description="Adjust available inventory quantity by a signed delta at a specific location.",
            input_schema={
                "type": "object",
                "properties": {
                    "inventory_item_id": {"type": "integer", "description": "Shopify inventory item ID."},
                    "location_id": {"type": "integer", "description": "Shopify location ID."},
                    "available_adjustment": {
                        "type": "integer",
                        "description": "Signed quantity delta (positive to restock, negative to deduct).",
                    },
                },
                "required": ["inventory_item_id", "location_id", "available_adjustment"],
            },
            handler=_shopify_adjust_inventory_level,
        ),
        McpTool(
            name="list_customers",
            description="List Shopify store customers.",
            input_schema={
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "since_id": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "page_info": {"type": "string"},
                    "fields": {"type": "string"},
                },
            },
            handler=_shopify_list_customers,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="search_customers",
            description="Search Shopify customers by plain text or field:value qualifiers (email:, country:, company:, tag:).",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Shopify customer search query."},
                    "limit": {"type": "integer"},
                    "page_info": {"type": "string"},
                    "fields": {"type": "string"},
                },
                "required": ["query"],
            },
            handler=_shopify_search_customers,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_orders",
            description="List Shopify orders with status, financial_status, and fulfillment_status filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "since_id": {"type": "integer"},
                    "name": {"type": "string", "description": "Order number name (e.g. #1001)."},
                    "status": {"type": "string", "enum": ["open", "closed", "cancelled", "any"]},
                    "financial_status": {"type": "string"},
                    "fulfillment_status": {"type": "string"},
                    "limit": {"type": "integer"},
                    "page_info": {"type": "string"},
                    "fields": {"type": "string"},
                },
            },
            handler=_shopify_list_orders,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_order",
            description="Create a new Shopify order with line items (automatically adjusts inventory).",
            input_schema={
                "type": "object",
                "properties": {
                    "line_items": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Non-empty list of line items ({variant_id|product_id|sku|title, quantity, price?}).",
                    },
                    "customer": {
                        "type": "object",
                        "description": "Optional customer object ({id} or {email}).",
                    },
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "financial_status": {"type": "string"},
                    "location_id": {"type": "integer"},
                    "note": {"type": "string"},
                    "tags": {"type": ["string", "array"]},
                    "inventory_behaviour": {
                        "type": "string",
                        "enum": ["bypass", "decrement_ignoring_policy", "decrement_obeying_policy"],
                    },
                    "currency": {"type": "string"},
                    "test": {"type": "boolean"},
                },
                "required": ["line_items"],
            },
            handler=_shopify_create_order,
        ),
        McpTool(
            name="fulfill_order",
            description="Create a fulfillment for an existing Shopify order (full or partial).",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "description": "Shopify order ID."},
                    "location_id": {"type": "integer", "description": "Optional fulfillment location ID."},
                    "tracking_company": {"type": "string", "description": "Carrier name (e.g. UPS, DHL)."},
                    "tracking_number": {"type": "string"},
                    "tracking_url": {"type": "string"},
                    "notify_customer": {"type": "boolean"},
                    "line_items": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Optional subset of line items ({id, quantity}) for partial fulfillment.",
                    },
                    "shipment_status": {"type": "string"},
                },
                "required": ["order_id"],
            },
            handler=_shopify_fulfill_order,
        ),
        McpTool(
            name="list_draft_orders",
            description="List Shopify draft orders.",
            input_schema={
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "since_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["open", "invoice_sent", "completed"]},
                    "limit": {"type": "integer"},
                    "page_info": {"type": "string"},
                    "fields": {"type": "string"},
                },
            },
            handler=_shopify_list_draft_orders,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://shopify/store-overview",
            name="Shopify store overview",
            description="Store profile, fulfillment locations, and catalog/order/customer counts.",
            mime_type="application/json",
            reader=_shopify_store_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="shopify_order_fulfillment",
            description="Step-by-step workflow to inspect inventory and fulfill a Shopify order.",
            arguments=[
                McpPromptArgument(name="order_id", description="Shopify numeric order ID", required=True),
            ],
            renderer=_shopify_fulfillment_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 4. Zendesk (custom-full)
# ---------------------------------------------------------------------------

_ZENDESK_HOST = "halcyon.zendesk.com"


async def _zendesk_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host=_ZENDESK_HOST)
        return await call.api_json(
            method,
            path,
            host=_ZENDESK_HOST,
            params=params,
            json_body=json_body,
            headers={"Authorization": f"Bearer {tok}"},
        )
    default_email = (
        call.ctx.world.active_employees[0].email
        if call.ctx.world.active_employees
        else "arjun.mehta@halcyonadvisory.example"
    )
    username = f"{default_email}/token"
    api_token = str(call.ctx.setting("API_TOKEN", "zendesk-dev-token") or "zendesk-dev-token")
    return await call.api_json(
        method,
        path,
        host=_ZENDESK_HOST,
        params=params,
        json_body=json_body,
        auth=(username, api_token),
    )


def _zendesk_page_params(args: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if args.get("page_size") is not None:
        params["page[size]"] = args["page_size"]
    elif args.get("per_page") is not None:
        params["page[size]"] = args["per_page"]
    if args.get("after_cursor"):
        params["page[after]"] = args["after_cursor"]
    if args.get("before_cursor"):
        params["page[before]"] = args["before_cursor"]
    return params


async def _zendesk_list_organizations(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _zendesk_call(call, "GET", "/api/v2/organizations.json", params=_zendesk_page_params(args))


async def _zendesk_get_organization(call: McpCallContext, args: dict[str, Any]) -> Any:
    org_id = int(args["organization_id"])
    return await _zendesk_call(call, "GET", f"/api/v2/organizations/{org_id}.json")


async def _zendesk_list_users(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _zendesk_call(call, "GET", "/api/v2/users.json", params=_zendesk_page_params(args))


async def _zendesk_get_user(call: McpCallContext, args: dict[str, Any]) -> Any:
    user_id = int(args["user_id"])
    return await _zendesk_call(call, "GET", f"/api/v2/users/{user_id}.json")


async def _zendesk_list_tickets(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _zendesk_page_params(args)
    if args.get("sort"):
        params["sort"] = str(args["sort"])
    return await _zendesk_call(call, "GET", "/api/v2/tickets.json", params=params)


async def _zendesk_get_ticket(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticket_id = int(args["ticket_id"])
    return await _zendesk_call(call, "GET", f"/api/v2/tickets/{ticket_id}.json")


def _normalize_zd_comment(raw_comment: Any, *, default_public: bool = True) -> dict[str, Any]:
    if isinstance(raw_comment, dict):
        return raw_comment
    return {"body": str(raw_comment), "public": default_public}


async def _zendesk_create_ticket(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticket: dict[str, Any] = {"subject": str(args["subject"])}
    if args.get("comment") is not None:
        ticket["comment"] = _normalize_zd_comment(
            args["comment"], default_public=bool(args.get("public", True))
        )
    elif args.get("description") is not None:
        ticket["description"] = str(args["description"])
    for field in (
        "description",
        "priority",
        "status",
        "type",
        "requester_id",
        "assignee_id",
        "tags",
        "custom_fields",
    ):
        if args.get(field) is not None and field not in ticket:
            ticket[field] = args[field]
    return await _zendesk_call(call, "POST", "/api/v2/tickets.json", json_body={"ticket": ticket})


async def _zendesk_update_ticket(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticket_id = int(args["ticket_id"])
    ticket: dict[str, Any] = {}
    if args.get("comment") is not None:
        ticket["comment"] = _normalize_zd_comment(
            args["comment"], default_public=bool(args.get("public", True))
        )
    for field in (
        "subject",
        "description",
        "status",
        "priority",
        "type",
        "assignee_id",
        "requester_id",
        "tags",
    ):
        if field in args and args[field] is not None:
            ticket[field] = args[field]
    return await _zendesk_call(
        call,
        "PUT",
        f"/api/v2/tickets/{ticket_id}.json",
        json_body={"ticket": ticket},
    )


async def _zendesk_list_ticket_comments(call: McpCallContext, args: dict[str, Any]) -> Any:
    ticket_id = int(args["ticket_id"])
    return await _zendesk_call(call, "GET", f"/api/v2/tickets/{ticket_id}/comments.json")


async def _zendesk_get_request(call: McpCallContext, args: dict[str, Any]) -> Any:
    request_id = int(args["request_id"])
    return await _zendesk_call(call, "GET", f"/api/v2/requests/{request_id}.json")


async def _zendesk_list_request_comments(call: McpCallContext, args: dict[str, Any]) -> Any:
    request_id = int(args["request_id"])
    return await _zendesk_call(call, "GET", f"/api/v2/requests/{request_id}/comments.json")


async def _zendesk_incremental_tickets(call: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {}
    if args.get("cursor"):
        params["cursor"] = str(args["cursor"])
    else:
        params["start_time"] = int(args.get("start_time", 0))
    if args.get("per_page") is not None:
        params["per_page"] = int(args["per_page"])
    return await _zendesk_call(call, "GET", "/api/v2/incremental/tickets/cursor.json", params=params)


async def _zendesk_queue_resource(call: McpCallContext) -> str:
    orgs = await _zendesk_call(call, "GET", "/api/v2/organizations.json", params={"page[size]": 25})
    users = await _zendesk_call(call, "GET", "/api/v2/users.json", params={"page[size]": 25})
    tickets = await _zendesk_call(call, "GET", "/api/v2/tickets.json", params={"page[size]": 25})
    return _json_text(
        {
            "organizations": [{"id": o["id"], "name": o.get("name")} for o in orgs.get("organizations", [])],
            "user_count": len(users.get("users", [])),
            "ticket_count": len(tickets.get("tickets", [])),
            "tickets": [
                {
                    "id": t["id"],
                    "subject": t.get("subject"),
                    "status": t.get("status"),
                    "priority": t.get("priority"),
                }
                for t in tickets.get("tickets", [])
            ],
        }
    )


def _zendesk_triage_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    ticket_id = args.get("ticket_id", "1")
    return _prompt_message(
        f"Triage Zendesk support ticket #{ticket_id}. "
        "1) Call get_ticket and list_ticket_comments to understand customer history and internal notes. "
        "2) Check requester and organization context using get_user and get_organization. "
        "3) Update status, priority, tags, and add a customer reply or internal note with update_ticket."
    )


ZENDESK_SPEC = McpServerSpec(
    provider="zendesk",
    server_name="zendesk-support-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-featured MCP server for the Zendesk Support REST API v2 covering organizations, "
        "users, tickets, comments, end-user requests, and cursor incremental exports."
    ),
    instructions=(
        "Use Zendesk Support MCP tools to inspect organizations, users, and tickets, "
        "create or update tickets with public/internal comments, view requester threads, "
        "and run incremental cursor exports."
    ),
    tools=[
        McpTool(
            name="list_organizations",
            description="List Zendesk customer organizations using cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "page_size": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_zendesk_list_organizations,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_organization",
            description="Fetch a single Zendesk organization by numeric ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "organization_id": {"type": "integer"},
                },
                "required": ["organization_id"],
            },
            handler=_zendesk_get_organization,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_users",
            description="List Zendesk users using cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "page_size": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_zendesk_list_users,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_user",
            description="Fetch a single Zendesk user by numeric ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "user_id": {"type": "integer"},
                },
                "required": ["user_id"],
            },
            handler=_zendesk_get_user,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_tickets",
            description="List Zendesk support tickets (agent scope) with cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "sort": {
                        "type": "string",
                        "enum": ["id", "-id", "updated_at", "-updated_at", "status", "-status"],
                    },
                    "page_size": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_zendesk_list_tickets,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_ticket",
            description="Retrieve a single Zendesk ticket by numeric ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "Zendesk ticket ID."},
                },
                "required": ["ticket_id"],
            },
            handler=_zendesk_get_ticket,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_ticket",
            description="Create a new Zendesk support ticket with an optional initial comment.",
            input_schema={
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Ticket subject."},
                    "comment": {
                        "type": ["string", "object"],
                        "description": "Initial comment text or {body, public} object.",
                    },
                    "description": {"type": "string"},
                    "public": {"type": "boolean"},
                    "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
                    "status": {
                        "type": "string",
                        "enum": ["new", "open", "pending", "hold", "solved", "closed"],
                    },
                    "type": {"type": "string", "enum": ["problem", "incident", "question", "task"]},
                    "requester_id": {"type": "integer"},
                    "assignee_id": {"type": "integer"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["subject"],
            },
            handler=_zendesk_create_ticket,
        ),
        McpTool(
            name="update_ticket",
            description="Update a Zendesk ticket's status, priority, assignee, tags, and/or add a comment.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "Zendesk ticket ID."},
                    "subject": {"type": "string"},
                    "description": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["new", "open", "pending", "hold", "solved", "closed"],
                    },
                    "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
                    "type": {"type": "string", "enum": ["problem", "incident", "question", "task"]},
                    "assignee_id": {"type": "integer"},
                    "requester_id": {"type": "integer"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "comment": {
                        "type": ["string", "object"],
                        "description": "Comment text or {body, public} object.",
                    },
                    "public": {
                        "type": "boolean",
                        "description": "Whether string comment is public (false for internal note).",
                    },
                },
                "required": ["ticket_id"],
            },
            handler=_zendesk_update_ticket,
        ),
        McpTool(
            name="list_ticket_comments",
            description="List all comments (public replies and staff internal notes) on a Zendesk ticket.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "Zendesk ticket ID."},
                },
                "required": ["ticket_id"],
            },
            handler=_zendesk_list_ticket_comments,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_request",
            description="Fetch a Zendesk end-user request (requires caller to be the ticket requester).",
            input_schema={
                "type": "object",
                "properties": {
                    "request_id": {"type": "integer"},
                },
                "required": ["request_id"],
            },
            handler=_zendesk_get_request,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_request_comments",
            description="List public comments on a Zendesk end-user request.",
            input_schema={
                "type": "object",
                "properties": {
                    "request_id": {"type": "integer"},
                },
                "required": ["request_id"],
            },
            handler=_zendesk_list_request_comments,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="export_tickets_incremental",
            description="Run a Zendesk cursor-based incremental ticket export.",
            input_schema={
                "type": "object",
                "properties": {
                    "start_time": {"type": "integer", "description": "Unix timestamp for initial export."},
                    "cursor": {
                        "type": "string",
                        "description": "Continuation cursor from previous response.",
                    },
                    "per_page": {"type": "integer"},
                },
            },
            handler=_zendesk_incremental_tickets,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://zendesk/queue-overview",
            name="Zendesk support queue overview",
            description="Customer organizations, user counts, and current ticket summary.",
            mime_type="application/json",
            reader=_zendesk_queue_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="zendesk_ticket_triage",
            description="Structured workflow to investigate and reply to a Zendesk ticket.",
            arguments=[
                McpPromptArgument(name="ticket_id", description="Zendesk numeric ticket ID", required=True),
            ],
            renderer=_zendesk_triage_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 5. PagerDuty (official-matched: PagerDuty/pagerduty-mcp-server)
# ---------------------------------------------------------------------------

_PD_API_HOST = "api.pagerduty.com"
_PD_EVENTS_HOST = "events.pagerduty.com"


async def _pd_headers(call: McpCallContext, *, from_email: str | None = None) -> dict[str, str]:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host=_PD_API_HOST)
        auth_val = f"Bearer {tok}"
    else:
        api_key = call.ctx.setting("API_KEY", "pd_test_token_local") or "pd_test_token_local"
        auth_val = f"Token token={api_key}"
    headers = {
        "Authorization": auth_val,
        "Accept": "application/vnd.pagerduty+json;version=2",
        "Content-Type": "application/json",
    }
    if from_email:
        headers["From"] = str(from_email)
    return headers


async def _pd_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    from_email: str | None = None,
) -> Any:
    headers = await _pd_headers(call, from_email=from_email)
    return await call.api_json(
        method,
        path,
        host=_PD_API_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


def _pd_page_params(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "limit": args.get("limit"),
        "offset": args.get("offset"),
        "total": _bool_str(args.get("total")) if args.get("total") is not None else None,
    }


async def _pd_list_services(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _pd_page_params(args)
    params["query"] = args.get("query")
    if args.get("team_ids"):
        params["team_ids[]"] = list(args["team_ids"])
    return await _pd_call(call, "GET", "/services", params=params)


async def _pd_list_users(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _pd_page_params(args)
    params["query"] = args.get("query")
    if args.get("team_ids"):
        params["team_ids[]"] = list(args["team_ids"])
    return await _pd_call(call, "GET", "/users", params=params)


async def _pd_list_teams(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _pd_page_params(args)
    params["query"] = args.get("query")
    return await _pd_call(call, "GET", "/teams", params=params)


async def _pd_list_escalation_policies(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _pd_page_params(args)
    params["query"] = args.get("query")
    if args.get("user_ids"):
        params["user_ids[]"] = list(args["user_ids"])
    if args.get("team_ids"):
        params["team_ids[]"] = list(args["team_ids"])
    return await _pd_call(call, "GET", "/escalation_policies", params=params)


async def _pd_list_schedules(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _pd_page_params(args)
    params["query"] = args.get("query")
    return await _pd_call(call, "GET", "/schedules", params=params)


async def _pd_list_oncalls(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = _pd_page_params(args)
    params["since"] = args.get("since")
    params["until"] = args.get("until")
    if args.get("earliest") is not None:
        params["earliest"] = _bool_str(bool(args["earliest"]))
    if args.get("schedule_ids"):
        params["schedule_ids[]"] = list(args["schedule_ids"])
    if args.get("escalation_policy_ids"):
        params["escalation_policy_ids[]"] = list(args["escalation_policy_ids"])
    if args.get("user_ids"):
        params["user_ids[]"] = list(args["user_ids"])
    return await _pd_call(call, "GET", "/oncalls", params=params)


async def _pd_list_incidents(call: McpCallContext, args: dict[str, Any]) -> Any:
    args = args.get("query_model", args)
    params = _pd_page_params(args)
    params["incident_key"] = args.get("incident_key")
    params["since"] = args.get("since")
    params["until"] = args.get("until")
    params["sort_by"] = args.get("sort_by")
    for list_field in ("statuses", "service_ids", "team_ids", "user_ids", "urgencies"):
        if args.get(list_field):
            params[f"{list_field}[]"] = list(args[list_field])
    return await _pd_call(call, "GET", "/incidents", params=params)


async def _pd_get_incident(call: McpCallContext, args: dict[str, Any]) -> Any:
    inc_id = quote(str(args["incident_id"]), safe="")
    return await _pd_call(call, "GET", f"/incidents/{inc_id}")


async def _pd_create_incident(call: McpCallContext, args: dict[str, Any]) -> Any:
    incident: dict[str, Any] = {
        "type": "incident",
        "title": str(args["title"]),
        "service": {"id": str(args["service_id"]), "type": "service_reference"},
    }
    if args.get("urgency"):
        incident["urgency"] = str(args["urgency"])
    if args.get("details") is not None:
        incident["body"] = {"type": "incident_body", "details": str(args["details"])}
    if args.get("incident_key"):
        incident["incident_key"] = str(args["incident_key"])
    if args.get("escalation_policy_id"):
        incident["escalation_policy"] = {
            "id": str(args["escalation_policy_id"]),
            "type": "escalation_policy_reference",
        }
    if args.get("assignee_ids"):
        incident["assignments"] = [
            {"assignee": {"id": str(uid), "type": "user_reference"}} for uid in args["assignee_ids"]
        ]
    return await _pd_call(
        call,
        "POST",
        "/incidents",
        json_body={"incident": incident},
        from_email=args.get("from_email"),
    )


async def _pd_manage_incidents(call: McpCallContext, args: dict[str, Any]) -> Any:
    normalized: list[dict[str, Any]] = []
    for raw in args["incidents"]:
        item: dict[str, Any] = {"id": str(raw["id"]), "type": "incident_reference"}
        for field in ("status", "urgency", "title", "resolution", "escalation_level"):
            if raw.get(field) is not None:
                item[field] = raw[field]
        if raw.get("escalation_policy_id"):
            item["escalation_policy"] = {
                "id": str(raw["escalation_policy_id"]),
                "type": "escalation_policy_reference",
            }
        elif raw.get("escalation_policy") is not None:
            item["escalation_policy"] = raw["escalation_policy"]
        if raw.get("assignee_ids"):
            item["assignments"] = [
                {"assignee": {"id": str(uid), "type": "user_reference"}} for uid in raw["assignee_ids"]
            ]
        elif raw.get("assignments") is not None:
            item["assignments"] = raw["assignments"]
        normalized.append(item)
    return await _pd_call(
        call,
        "PUT",
        "/incidents",
        json_body={"incidents": normalized},
        from_email=args.get("from_email"),
    )


async def _pd_create_incident_note(call: McpCallContext, args: dict[str, Any]) -> Any:
    inc_id = quote(str(args["incident_id"]), safe="")
    return await _pd_call(
        call,
        "POST",
        f"/incidents/{inc_id}/notes",
        json_body={"note": {"content": str(args["content"])}},
        from_email=args.get("from_email"),
    )


async def _pd_enqueue_event(call: McpCallContext, args: dict[str, Any]) -> Any:
    event_action = str(args["event_action"]).strip().lower()
    body: dict[str, Any] = {
        "routing_key": str(args["routing_key"]),
        "event_action": event_action,
    }
    if args.get("dedup_key"):
        body["dedup_key"] = str(args["dedup_key"])
    if args.get("client"):
        body["client"] = str(args["client"])
    if args.get("client_url"):
        body["client_url"] = str(args["client_url"])
    if event_action == "trigger":
        if isinstance(args.get("payload"), dict):
            ev_payload = dict(args["payload"])
        else:
            ev_payload = {
                "summary": str(args.get("summary") or ""),
                "source": str(args.get("source") or "mcp-client"),
                "severity": str(args.get("severity") or "error"),
            }
            if args.get("component") is not None:
                ev_payload["component"] = str(args["component"])
            if args.get("group") is not None:
                ev_payload["group"] = str(args["group"])
            if args.get("event_class") is not None:
                ev_payload["class"] = str(args["event_class"])
            if args.get("custom_details") is not None:
                ev_payload["custom_details"] = args["custom_details"]
        body["payload"] = ev_payload
    return await call.api_json(
        "POST",
        "/v2/enqueue",
        host=_PD_EVENTS_HOST,
        json_body=body,
        headers={"Content-Type": "application/json"},
    )


async def _pd_oncall_resource(call: McpCallContext) -> str:
    oncalls = await _pd_call(call, "GET", "/oncalls", params={"limit": 50})
    services = await _pd_call(call, "GET", "/services", params={"limit": 50})
    open_incidents = await _pd_call(
        call,
        "GET",
        "/incidents",
        params={"statuses[]": ["triggered", "acknowledged"], "limit": 50},
    )
    return _json_text(
        {
            "oncalls": [
                {
                    "escalation_level": o.get("escalation_level"),
                    "user": (o.get("user") or {}).get("summary"),
                    "schedule": (o.get("schedule") or {}).get("summary"),
                    "escalation_policy": (o.get("escalation_policy") or {}).get("summary"),
                }
                for o in oncalls.get("oncalls", [])
            ],
            "services": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "status": s.get("status"),
                    "routing_key": (
                        s["integrations"][0].get("integration_key") if s.get("integrations") else None
                    ),
                }
                for s in services.get("services", [])
            ],
            "open_incidents": [
                {
                    "id": i["id"],
                    "incident_number": i.get("incident_number"),
                    "title": i.get("title"),
                    "status": i.get("status"),
                    "urgency": i.get("urgency"),
                }
                for i in open_incidents.get("incidents", [])
            ],
        }
    )


def _pd_incident_response_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    incident_id = args.get("incident_id", "Q0000000000001")
    return _prompt_message(
        f"Coordinate response for PagerDuty incident {incident_id}. "
        "1) Call get_incident to inspect severity, service, and current assignments. "
        "2) Call list_oncalls to verify active L1/L2 on-call responders for the escalation policy. "
        "3) Record findings with create_incident_note and acknowledge or resolve via manage_incidents."
    )


PAGERDUTY_SPEC = McpServerSpec(
    provider="pagerduty",
    server_name="pagerduty-mcp-server",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://github.com/PagerDuty/pagerduty-mcp-server (PagerDuty Official MCP Server)",
    official_notes=(
        "Matches official PagerDuty/pagerduty-mcp-server tool names and schemas against the local "
        "PagerDuty REST API v2 (api.pagerduty.com) and Events API v2 (events.pagerduty.com)."
    ),
    instructions=(
        "Use PagerDuty MCP tools to inspect services, users, teams, escalation policies, schedules, "
        "and current on-call responders; manage incidents and notes; or enqueue Events API v2 alerts."
    ),
    tools=[
        McpTool(
            name="list_services",
            description="List PagerDuty services with optional search query and team_ids filter.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "team_ids": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_services,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_users",
            description="List PagerDuty users with optional search query and team_ids filter.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "team_ids": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_users,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_teams",
            description="List PagerDuty teams.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_teams,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_escalation_policies",
            description="List PagerDuty escalation policies.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "user_ids": {"type": "array", "items": {"type": "string"}},
                    "team_ids": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_escalation_policies,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_schedules",
            description="List PagerDuty on-call schedules.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_schedules,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_oncalls",
            description="List active PagerDuty on-call entries computed against the current clock.",
            input_schema={
                "type": "object",
                "properties": {
                    "schedule_ids": {"type": "array", "items": {"type": "string"}},
                    "escalation_policy_ids": {"type": "array", "items": {"type": "string"}},
                    "user_ids": {"type": "array", "items": {"type": "string"}},
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "earliest": {"type": "boolean"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_oncalls,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_incidents",
            description="List PagerDuty incidents filtered by status, service, team, user, urgency, or incident_key.",
            input_schema={
                "type": "object",
                "properties": {
                    "statuses": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["triggered", "acknowledged", "resolved"]},
                    },
                    "service_ids": {"type": "array", "items": {"type": "string"}},
                    "team_ids": {"type": "array", "items": {"type": "string"}},
                    "user_ids": {"type": "array", "items": {"type": "string"}},
                    "urgencies": {"type": "array", "items": {"type": "string", "enum": ["high", "low"]}},
                    "incident_key": {"type": "string"},
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "sort_by": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "total": {"type": "boolean"},
                },
            },
            handler=_pd_list_incidents,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_incident",
            description="Retrieve details for a single PagerDuty incident by ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "incident_id": {"type": "string", "description": "PagerDuty incident ID."},
                },
                "required": ["incident_id"],
            },
            handler=_pd_get_incident,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="create_incident",
            description="Create a new PagerDuty incident on a target service.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Incident summary title."},
                    "service_id": {"type": "string", "description": "Target PagerDuty service ID."},
                    "urgency": {"type": "string", "enum": ["high", "low"]},
                    "details": {"type": "string", "description": "Incident body details."},
                    "incident_key": {"type": "string", "description": "Optional deduplication key."},
                    "escalation_policy_id": {"type": "string"},
                    "assignee_ids": {"type": "array", "items": {"type": "string"}},
                    "from_email": {
                        "type": "string",
                        "description": "Optional acting PagerDuty user email for the From header.",
                    },
                },
                "required": ["title", "service_id"],
            },
            handler=_pd_create_incident,
        ),
        McpTool(
            name="manage_incidents",
            description="Bulk-update one or more PagerDuty incidents (acknowledge, resolve, reassign, escalate).",
            input_schema={
                "type": "object",
                "properties": {
                    "incidents": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": (
                            "List of incident updates ({id, status?, urgency?, title?, resolution?, "
                            "escalation_level?, assignee_ids?, escalation_policy_id?})."
                        ),
                    },
                    "from_email": {
                        "type": "string",
                        "description": "Optional acting PagerDuty user email for the From header.",
                    },
                },
                "required": ["incidents"],
            },
            handler=_pd_manage_incidents,
        ),
        McpTool(
            name="create_incident_note",
            description="Add an annotation note to a PagerDuty incident.",
            input_schema={
                "type": "object",
                "properties": {
                    "incident_id": {"type": "string", "description": "PagerDuty incident ID."},
                    "content": {"type": "string", "description": "Note text."},
                    "from_email": {
                        "type": "string",
                        "description": "Optional acting PagerDuty user email for the From header.",
                    },
                },
                "required": ["incident_id", "content"],
            },
            handler=_pd_create_incident_note,
        ),
        McpTool(
            name="enqueue_event",
            description="Send a PagerDuty Events API v2 event (trigger, acknowledge, or resolve) to events.pagerduty.com.",
            input_schema={
                "type": "object",
                "properties": {
                    "routing_key": {
                        "type": "string",
                        "description": "Service Events API v2 integration key (e.g. rk_halcyon_platform).",
                    },
                    "event_action": {
                        "type": "string",
                        "enum": ["trigger", "acknowledge", "resolve"],
                        "description": "Events API v2 action.",
                    },
                    "dedup_key": {"type": "string", "description": "Alert deduplication key."},
                    "summary": {"type": "string", "description": "Alert summary (required for trigger)."},
                    "source": {
                        "type": "string",
                        "description": "Alert source host/service (required for trigger).",
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["critical", "error", "warning", "info"],
                        "description": "Alert severity (default error for trigger).",
                    },
                    "component": {"type": "string"},
                    "group": {"type": "string"},
                    "event_class": {"type": "string"},
                    "custom_details": {"type": "object"},
                    "client": {"type": "string"},
                    "client_url": {"type": "string"},
                    "payload": {
                        "type": "object",
                        "description": "Optional raw Events API v2 payload object (overrides summary/source/severity).",
                    },
                },
                "required": ["routing_key", "event_action"],
            },
            handler=_pd_enqueue_event,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://pagerduty/oncall-status",
            name="PagerDuty on-call & active incidents",
            description="Current on-call responders, operational services (with routing keys), and open incidents.",
            mime_type="application/json",
            reader=_pd_oncall_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="pagerduty_incident_response",
            description="Incident response playbook for investigating, annotating, and resolving a PagerDuty incident.",
            arguments=[
                McpPromptArgument(name="incident_id", description="PagerDuty incident ID", required=True),
            ],
            renderer=_pd_incident_response_prompt,
        ),
    ],
)


async def _issue_read(call: McpCallContext, args: dict[str, Any]) -> Any:
    path = (
        f"/repos/{quote(args['owner'], safe='')}/{quote(args['repo'], safe='')}/issues/{args['issue_number']}"
    )
    suffix = {"get": "", "get_comments": "/comments", "get_labels": "/labels"}[args["method"]]
    return await _github_call(
        call, "GET", path + suffix, params={"page": args.get("page"), "per_page": args.get("perPage")}
    )


async def _issue_write(call: McpCallContext, args: dict[str, Any]) -> Any:
    if args["method"] == "create":
        if not args.get("title"):
            raise ValueError("Create requires a title.")
        return await _github_create_issue(call, args)
    if not args.get("issue_number"):
        raise ValueError("Update requires an issue number.")
    path = (
        f"/repos/{quote(args['owner'], safe='')}/{quote(args['repo'], safe='')}/issues/{args['issue_number']}"
    )
    body = {
        k: v
        for k, v in args.items()
        if k in ("title", "body", "state", "state_reason", "labels", "assignees", "milestone")
    }
    return await _github_call(call, "PATCH", path, json_body=body)


_issue_fields = {
    "owner": {"type": "string"},
    "repo": {"type": "string"},
    "issue_number": {"type": "integer", "minimum": 1},
}
GITHUB_SPEC.tools.extend(
    [
        tool(
            "issue_read",
            "Read a repository issue, comments or labels.",
            _issue_read,
            {
                **_issue_fields,
                "method": {"enum": ["get", "get_comments", "get_labels"]},
                "page": {"type": "integer"},
                "perPage": {"type": "integer"},
            },
            "owner",
            "repo",
            "method",
            "issue_number",
        ),
        tool(
            "issue_write",
            "Create or update a repository issue.",
            _issue_write,
            {
                **_issue_fields,
                **alias(GITHUB_SPEC, "create_issue", "issue_write").input_schema["properties"],
                "method": {"enum": ["create", "update"]},
                "state": {"enum": ["open", "closed"]},
                "state_reason": {"type": "string"},
            },
            "owner",
            "repo",
            "method",
        ),
    ]
)
_incidents = next(t for t in PAGERDUTY_SPEC.tools if t.name == "list_incidents")
_filters = _incidents.input_schema["properties"]
_filters["query_model"] = {"type": "object", "properties": dict(_filters), "additionalProperties": False}
PAGERDUTY_SPEC.tools.append(alias(PAGERDUTY_SPEC, "create_incident_note", "add_note_to_incident"))


SPECS: dict[str, McpServerSpec] = {
    "github": GITHUB_SPEC,
    "linear": LINEAR_SPEC,
    "shopify": SHOPIFY_SPEC,
    "zendesk": ZENDESK_SPEC,
    "pagerduty": PAGERDUTY_SPEC,
}
