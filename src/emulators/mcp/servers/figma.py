"""Native Python MCP server for the Figma REST API v1 emulator.

Matches the Figma Official MCP Server design-context workflow by calling the
emulated Figma REST API v1 over HTTP with authentic ``X-Figma-Token`` or OAuth
Bearer authentication and full team/project/file ACL enforcement.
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
from emulators.mcp.servers._tools import alias, tool


async def _figma_headers(call: McpCallContext) -> dict[str, str]:
    """Build Figma authentication headers for the active MCP caller.

    When an explicit user is bound to the MCP session (via ``X-Emulator-User`` or
    a Bearer token), mints a user-scoped OAuth Bearer token so ACLs apply to that
    user. Otherwise authenticates with the configured ``X-Figma-Token`` PAT.
    """
    if call.user or call.access_token:
        token = await call.bearer_token(user=call.user, app_only=False, host="api.figma.com")
        return {"Authorization": f"Bearer {token}"}
    pat = call.ctx.setting("TOKEN", "figd_halcyon_local") or "figd_halcyon_local"
    return {"X-Figma-Token": pat}


async def _figma_api(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    headers = await _figma_headers(call)
    return await call.api_json(
        method,
        path,
        host="api.figma.com",
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _get_me(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _figma_api(call, "GET", "/v1/me")


async def _list_team_projects(call: McpCallContext, args: dict[str, Any]) -> Any:
    team_id = quote(str(args["team_id"]), safe="")
    return await _figma_api(call, "GET", f"/v1/teams/{team_id}/projects")


async def _list_project_files(call: McpCallContext, args: dict[str, Any]) -> Any:
    project_id = quote(str(args["project_id"]), safe="")
    params: dict[str, Any] = {}
    if "branch_data" in args:
        params["branch_data"] = str(bool(args["branch_data"])).lower()
    return await _figma_api(call, "GET", f"/v1/projects/{project_id}/files", params=params or None)


async def _get_file(call: McpCallContext, args: dict[str, Any]) -> Any:
    file_key = quote(str(args["file_key"]), safe="")
    ids = args.get("ids")
    if isinstance(ids, list):
        ids = ",".join(str(i) for i in ids)
    return await _figma_api(
        call,
        "GET",
        f"/v1/files/{file_key}",
        params={
            "depth": args.get("depth"),
            "ids": ids,
            "version": args.get("version"),
        },
    )


async def _get_file_nodes(call: McpCallContext, args: dict[str, Any]) -> Any:
    file_key = quote(str(args["file_key"]), safe="")
    ids = args["ids"]
    if isinstance(ids, list):
        ids = ",".join(str(i) for i in ids)
    return await _figma_api(
        call,
        "GET",
        f"/v1/files/{file_key}/nodes",
        params={"ids": str(ids), "depth": args.get("depth")},
    )


async def _get_file_comments(call: McpCallContext, args: dict[str, Any]) -> Any:
    file_key = quote(str(args["file_key"]), safe="")
    params: dict[str, Any] = {}
    if "as_md" in args:
        params["as_md"] = str(bool(args["as_md"])).lower()
    return await _figma_api(call, "GET", f"/v1/files/{file_key}/comments", params=params or None)


async def _post_file_comment(call: McpCallContext, args: dict[str, Any]) -> Any:
    file_key = quote(str(args["file_key"]), safe="")
    body: dict[str, Any] = {"message": args["message"]}
    if args.get("comment_id"):
        body["comment_id"] = str(args["comment_id"])
    if args.get("client_meta") is not None:
        body["client_meta"] = args["client_meta"]
    return await _figma_api(call, "POST", f"/v1/files/{file_key}/comments", json_body=body)


async def _get_file_versions(call: McpCallContext, args: dict[str, Any]) -> Any:
    file_key = quote(str(args["file_key"]), safe="")
    return await _figma_api(
        call,
        "GET",
        f"/v1/files/{file_key}/versions",
        params={
            "page_size": args.get("page_size"),
            "before": args.get("before"),
            "after": args.get("after"),
        },
    )


async def _read_teams_resource(call: McpCallContext) -> str:
    headers = await _figma_headers(call)
    me = await call.api_json("GET", "/v1/me", host="api.figma.com", headers=headers)
    teams_out: list[dict[str, Any]] = []
    for team in call.ctx.store["teams"]:
        resp = await call.request(
            "GET",
            f"/v1/teams/{quote(team['id'], safe='')}/projects",
            host="api.figma.com",
            headers=headers,
        )
        if resp.status_code == 200:
            data = resp.json()
            teams_out.append(
                {
                    "id": team["id"],
                    "name": data["name"],
                    "projects": data["projects"],
                }
            )
    return json.dumps({"user": me, "teams": teams_out}, indent=2, ensure_ascii=False)


def _render_design_review_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    file_key = args.get("file_key", "<file_key>")
    focus = args.get("focus", "accessibility, typography consistency, and open design feedback")
    text = (
        f"Perform a structured design review for Figma file `{file_key}` focusing on {focus}.\n"
        f"1. Call `get_file` (with `depth=3`) to inspect pages, frames, text copy, components, and styles.\n"
        f"2. Call `get_file_comments` to review unresolved threads and stakeholder decisions.\n"
        f"3. Call `get_file_versions` to summarize recent revisions.\n"
        f"4. Optionally post actionable follow-up feedback using `post_file_comment`."
    )
    return [{"role": "user", "content": {"type": "text", "text": text}}]


FIGMA_SPEC = McpServerSpec(
    provider="figma",
    server_name="figma-mcp-server",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://developers.figma.com/docs/figma-mcp-server/ (Figma Official MCP Server)",
    official_notes=(
        "Matches Figma Official MCP Server design-inspection workflows over the local "
        "Figma REST API v1 emulator (user profile, team projects, project files, full and "
        "depth-bounded document trees, targeted node extraction, threaded comments, and versions)."
    ),
    instructions=(
        "Use `figma://teams` or `list_team_projects` / `list_project_files` to discover accessible "
        "design files, then inspect design tokens, frames, and text nodes with `get_file` or "
        "`get_file_nodes`, and collaborate via `get_file_comments` and `post_file_comment`."
    ),
    tools=[
        McpTool(
            name="get_me",
            description="Return the authenticated Figma user profile (id, handle, email, img_url).",
            input_schema={"type": "object", "properties": {}},
            handler=_get_me,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_team_projects",
            description="List all accessible Figma projects belonging to a team.",
            input_schema={
                "type": "object",
                "properties": {
                    "team_id": {"type": "string", "description": "Figma team identifier."},
                },
                "required": ["team_id"],
            },
            handler=_list_team_projects,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="list_project_files",
            description="List all accessible Figma design files inside a project.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "Figma project identifier."},
                    "branch_data": {
                        "type": "boolean",
                        "description": "Include branch metadata when true.",
                    },
                },
                "required": ["project_id"],
            },
            handler=_list_project_files,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_file",
            description=(
                "Retrieve a Figma file's document node tree, components, styles, and metadata. "
                "Use `depth` to limit tree traversal depth."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "file_key": {"type": "string", "description": "Figma file key."},
                    "depth": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Positive integer limiting node tree depth (e.g. 1=pages, 2=frames).",
                    },
                    "ids": {
                        "type": "string",
                        "description": "Optional comma-separated node IDs to filter the document tree.",
                    },
                    "version": {
                        "type": "string",
                        "description": "Optional specific version ID to inspect.",
                    },
                },
                "required": ["file_key"],
            },
            handler=_get_file,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_file_nodes",
            description="Fetch specific nodes and their subtrees by node ID from a Figma design file.",
            input_schema={
                "type": "object",
                "properties": {
                    "file_key": {"type": "string", "description": "Figma file key."},
                    "ids": {
                        "type": "string",
                        "description": "Comma-separated Figma node IDs (e.g. '1:2,1:3').",
                    },
                    "depth": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Optional positive integer limiting subtree depth.",
                    },
                },
                "required": ["file_key", "ids"],
            },
            handler=_get_file_nodes,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="get_file_comments",
            description="List threaded comments on a Figma design file, including anchor metadata and resolution status.",
            input_schema={
                "type": "object",
                "properties": {
                    "file_key": {"type": "string", "description": "Figma file key."},
                    "as_md": {
                        "type": "boolean",
                        "description": "Return comment text formatted as Markdown when true.",
                    },
                },
                "required": ["file_key"],
            },
            handler=_get_file_comments,
            annotations={"readOnlyHint": True},
        ),
        McpTool(
            name="post_file_comment",
            description="Post a new comment or threaded reply on a Figma design file.",
            input_schema={
                "type": "object",
                "properties": {
                    "file_key": {"type": "string", "description": "Figma file key."},
                    "message": {"type": "string", "description": "Comment body text."},
                    "comment_id": {
                        "type": "string",
                        "description": "Optional parent comment ID to reply to an existing thread.",
                    },
                    "client_meta": {
                        "type": "object",
                        "description": "Optional canvas coordinates ({x, y}) or node anchor ({node_id, node_offset}).",
                    },
                },
                "required": ["file_key", "message"],
            },
            handler=_post_file_comment,
            annotations={"readOnlyHint": False},
        ),
        McpTool(
            name="get_file_versions",
            description="Retrieve the version history of a Figma design file.",
            input_schema={
                "type": "object",
                "properties": {
                    "file_key": {"type": "string", "description": "Figma file key."},
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "description": "Number of versions to return (1-50, default 30).",
                    },
                    "before": {"type": "integer", "description": "Cursor version ID for older versions."},
                    "after": {"type": "integer", "description": "Cursor version ID for newer versions."},
                },
                "required": ["file_key"],
            },
            handler=_get_file_versions,
            annotations={"readOnlyHint": True},
        ),
    ],
    resources=[
        McpResource(
            uri="figma://teams",
            name="Figma accessible teams and projects",
            description="Summary of Figma teams and projects accessible to the authenticated caller.",
            mime_type="application/json",
            reader=_read_teams_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="design_review",
            description="Guide an AI reviewer through inspecting a Figma file's structure, comments, and revisions.",
            arguments=[
                McpPromptArgument(
                    name="file_key",
                    description="Figma file key to review.",
                    required=True,
                ),
                McpPromptArgument(
                    name="focus",
                    description="Optional review focus (e.g. 'accessibility', 'copy', 'design tokens').",
                    required=False,
                ),
            ],
            renderer=_render_design_review_prompt,
        ),
    ],
)


async def _design_context(call: McpCallContext, args: dict[str, Any]) -> Any:
    node = args["nodeId"].replace("-", ":")
    files = await _get_file_nodes(call, {"file_key": args["fileKey"], "ids": [node]})
    if not files.get("nodes", {}).get(node):
        raise ValueError("Node not found.")
    return files["nodes"][node]


FIGMA_SPEC.tools.extend(
    [
        alias(FIGMA_SPEC, "get_me", "whoami"),
        tool(
            "get_design_context",
            "Retrieve the selected design node and its component metadata.",
            _design_context,
            {"fileKey": {"type": "string"}, "nodeId": {"type": "string"}},
            "fileKey",
            "nodeId",
        ),
    ]
)

SPECS: dict[str, McpServerSpec] = {"figma": FIGMA_SPEC}
