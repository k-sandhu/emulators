"""Native Python MCP servers for Productivity, Collaboration & Messaging providers.

Covers: slack, notion, atlassian, asana, twilio, trello, airtable, zoom, webex, meta.
Every tool drives the provider's real HTTP API through :class:`McpCallContext` using
exact vendor authentication headers, query parameters, and request/response wire shapes.
"""

from __future__ import annotations

import json
from datetime import timedelta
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


def _zoom_path_key(value: str) -> str:
    """Zoom requires double URL-encoding for meeting UUIDs containing '/'."""
    encoded = quote(str(value), safe="")
    if "/" in str(value):
        return quote(encoded, safe="")
    return encoded


def _to_adf(value: str | dict[str, Any]) -> dict[str, Any]:
    """Convert plain text into Atlassian Document Format when a caller sends a string."""
    if isinstance(value, dict):
        return value
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": str(value)}],
            }
        ],
    }


def _to_notion_rich_text(value: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return value
    return [{"type": "text", "text": {"content": str(value)}}]


# ---------------------------------------------------------------------------
# 1. Slack (official-matched)
# ---------------------------------------------------------------------------


async def _slack_token(call: McpCallContext) -> str:
    """Resolve a Slack user token (supports both bot-compatible methods and search.messages)."""
    if call.user:
        cache_key = f"slack:user:{call.user}"
        if cache_key in call._cached_tokens:
            return call._cached_tokens[cache_key]
        cli = await call.client()
        resp = await cli.post(
            call.url("/_emulator/tokens", host="slack.com"),
            json={"user": call.user, "type": "user"},
        )
        resp.raise_for_status()
        tok = resp.json().get("access_token", "")
        if tok:
            call._cached_tokens[cache_key] = tok
        return tok
    tokens = _creds(call).get("tokens") or {}
    if isinstance(tokens, dict) and tokens.get("user:p001"):
        return str(tokens["user:p001"])
    return await call.bearer_token(user="p001", app_only=False, host="slack.com")


async def _slack_call(
    call: McpCallContext,
    method: str,
    api_method: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tok = await _slack_token(call)
    headers = {"Authorization": f"Bearer {tok}"}
    if json_body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    data = await call.api_json(
        method,
        f"/api/{api_method}",
        host="slack.com",
        params=params,
        json_body=json_body,
        headers=headers,
    )
    if isinstance(data, dict) and data.get("ok") is False:
        raise RuntimeError(f"Slack API error on {api_method}: {data.get('error', 'unknown_error')}")
    return data


async def _slack_list_channels(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "GET",
        "conversations.list",
        params={
            "types": args.get("types", "public_channel,private_channel"),
            "exclude_archived": args.get("exclude_archived"),
            "limit": args.get("limit", 100),
            "cursor": args.get("cursor"),
        },
    )


async def _slack_post_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"channel": args["channel"], "text": args["text"]}
    if args.get("thread_ts"):
        body["thread_ts"] = args["thread_ts"]
    if args.get("blocks") is not None:
        body["blocks"] = args["blocks"]
    return await _slack_call(call, "POST", "chat.postMessage", json_body=body)


async def _slack_reply_to_thread(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "channel": args["channel"],
        "thread_ts": args["thread_ts"],
        "text": args["text"],
    }
    if "reply_broadcast" in args:
        body["reply_broadcast"] = bool(args["reply_broadcast"])
    return await _slack_call(call, "POST", "chat.postMessage", json_body=body)


async def _slack_add_reaction(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "POST",
        "reactions.add",
        json_body={
            "channel": args["channel"],
            "timestamp": args["timestamp"],
            "name": args["name"],
        },
    )


async def _slack_get_channel_history(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "GET",
        "conversations.history",
        params={
            "channel": args["channel"],
            "limit": args.get("limit", 50),
            "oldest": args.get("oldest"),
            "latest": args.get("latest"),
            "cursor": args.get("cursor"),
        },
    )


async def _slack_get_thread_replies(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "GET",
        "conversations.replies",
        params={
            "channel": args["channel"],
            "ts": args["ts"],
            "limit": args.get("limit", 50),
            "cursor": args.get("cursor"),
        },
    )


async def _slack_get_users(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "GET",
        "users.list",
        params={"limit": args.get("limit", 100), "cursor": args.get("cursor")},
    )


async def _slack_get_user_profile(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "GET",
        "users.profile.get",
        params={"user": args.get("user")},
    )


async def _slack_search_messages(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _slack_call(
        call,
        "GET",
        "search.messages",
        params={
            "query": args["query"],
            "count": args.get("count", 20),
            "page": args.get("page"),
            "sort": args.get("sort"),
            "sort_dir": args.get("sort_dir"),
        },
    )


async def _slack_channels_resource(call: McpCallContext) -> str:
    data = await _slack_call(
        call,
        "GET",
        "conversations.list",
        params={"types": "public_channel,private_channel", "limit": 100},
    )
    summary = [
        {"id": ch["id"], "name": ch.get("name"), "is_private": ch.get("is_private", False)}
        for ch in data.get("channels", [])
    ]
    return _json_text({"channels": summary})


def _slack_digest_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    channel = args.get("channel", "general")
    limit = args.get("limit", "25")
    return _prompt_message(
        f"Use slack_get_channel_history on channel '{channel}' (limit={limit}) and "
        "slack_get_thread_replies for active threads, then summarize key decisions, blockers, and owners."
    )


SLACK_SPEC = McpServerSpec(
    provider="slack",
    server_name="slack-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://docs.slack.dev/ai/slack-mcp-server/ (Slack MCP)",
    official_notes=(
        "Matches the official Slack MCP server tool surface (channels, messaging, threads, "
        "reactions, history, users, and search) over the emulated Slack Web API."
    ),
    instructions="Use Slack tools to inspect Halcyon Advisory Group channels, users, threads, and search.",
    tools=[
        McpTool(
            name="slack_list_channels",
            description="List public and private Slack channels in the workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "types": {"type": "string", "description": "Comma-separated channel types."},
                    "exclude_archived": {"type": "boolean"},
                    "limit": {"type": "integer"},
                    "cursor": {"type": "string"},
                },
            },
            handler=_slack_list_channels,
        ),
        McpTool(
            name="slack_post_message",
            description="Post a new message to a Slack channel (ID, #name, or user ID).",
            input_schema={
                "type": "object",
                "properties": {
                    "channel": {"type": "string", "description": "Channel ID or #name."},
                    "text": {"type": "string", "description": "Message text."},
                    "thread_ts": {"type": "string", "description": "Optional parent thread timestamp."},
                    "blocks": {"type": "array", "description": "Optional Block Kit blocks."},
                },
                "required": ["channel", "text"],
            },
            handler=_slack_post_message,
        ),
        McpTool(
            name="slack_reply_to_thread",
            description="Reply to an existing Slack message thread.",
            input_schema={
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "thread_ts": {"type": "string"},
                    "text": {"type": "string"},
                    "reply_broadcast": {"type": "boolean"},
                },
                "required": ["channel", "thread_ts", "text"],
            },
            handler=_slack_reply_to_thread,
        ),
        McpTool(
            name="slack_add_reaction",
            description="Add an emoji reaction to a Slack message.",
            input_schema={
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "timestamp": {"type": "string", "description": "Message ts."},
                    "name": {"type": "string", "description": "Emoji name without colons."},
                },
                "required": ["channel", "timestamp", "name"],
            },
            handler=_slack_add_reaction,
        ),
        McpTool(
            name="slack_get_channel_history",
            description="Fetch recent messages from a Slack channel.",
            input_schema={
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "limit": {"type": "integer"},
                    "oldest": {"type": "string"},
                    "latest": {"type": "string"},
                    "cursor": {"type": "string"},
                },
                "required": ["channel"],
            },
            handler=_slack_get_channel_history,
        ),
        McpTool(
            name="slack_get_thread_replies",
            description="Retrieve replies in a Slack message thread.",
            input_schema={
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "ts": {"type": "string", "description": "Parent message ts."},
                    "limit": {"type": "integer"},
                    "cursor": {"type": "string"},
                },
                "required": ["channel", "ts"],
            },
            handler=_slack_get_thread_replies,
        ),
        McpTool(
            name="slack_get_users",
            description="List users in the Slack workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer"},
                    "cursor": {"type": "string"},
                },
            },
            handler=_slack_get_users,
        ),
        McpTool(
            name="slack_get_user_profile",
            description="Get detailed profile information for a Slack user.",
            input_schema={
                "type": "object",
                "properties": {
                    "user": {"type": "string", "description": "Slack user ID (U...)."},
                },
                "required": ["user"],
            },
            handler=_slack_get_user_profile,
        ),
        McpTool(
            name="slack_search_messages",
            description="Search workspace messages using Slack query syntax.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "count": {"type": "integer"},
                    "page": {"type": "integer"},
                    "sort": {"type": "string"},
                    "sort_dir": {"type": "string"},
                },
                "required": ["query"],
            },
            handler=_slack_search_messages,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://slack/channels",
            name="Slack workspace channels",
            description="List of public and private channels in the Halcyon Slack workspace.",
            mime_type="application/json",
            reader=_slack_channels_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="slack_channel_digest",
            description="Summarize recent messages and active threads in a Slack channel.",
            arguments=[
                McpPromptArgument(name="channel", description="Channel ID or name", required=True),
                McpPromptArgument(name="limit", description="Number of messages to review", required=False),
            ],
            renderer=_slack_digest_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 2. Notion (official-local-mirror)
# ---------------------------------------------------------------------------

NOTION_VERSION = "2026-03-11"


async def _notion_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host="api.notion.com")
    else:
        tok = str(_creds(call).get("internal_token", ""))
    return {
        "Authorization": f"Bearer {tok}",
        "Notion-Version": NOTION_VERSION,
    }


async def _notion_get_self(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET", "/v1/users/me", host="api.notion.com", headers=await _notion_headers(call)
    )


async def _notion_post_search(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {}
    for key in ("query", "filter", "sort", "start_cursor", "page_size"):
        if args.get(key) is not None:
            body[key] = args[key]
    return await call.api_json(
        "POST",
        "/v1/search",
        host="api.notion.com",
        json_body=body,
        headers=await _notion_headers(call),
    )


async def _notion_retrieve_page(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = quote(str(args["page_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/v1/pages/{pid}",
        host="api.notion.com",
        headers=await _notion_headers(call),
    )


async def _notion_patch_page(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = quote(str(args["page_id"]), safe="")
    body = {k: args[k] for k in ("properties", "icon", "cover", "archived", "in_trash") if k in args}
    return await call.api_json(
        "PATCH",
        f"/v1/pages/{pid}",
        host="api.notion.com",
        json_body=body,
        headers=await _notion_headers(call),
    )


async def _notion_post_page(call: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _notion_headers(call)
    parent = dict(args["parent"])
    if "database_id" in parent and "data_source_id" not in parent:
        db = await call.api_json(
            "GET",
            f"/v1/databases/{quote(str(parent['database_id']), safe='')}",
            host="api.notion.com",
            headers=headers,
        )
        sources = db.get("data_sources") or []
        if sources:
            parent = {"data_source_id": sources[0]["id"]}
    body: dict[str, Any] = {"parent": parent, "properties": args["properties"]}
    for key in ("children", "icon", "cover"):
        if args.get(key) is not None:
            body[key] = args[key]
    return await call.api_json(
        "POST",
        "/v1/pages",
        host="api.notion.com",
        json_body=body,
        headers=headers,
    )


async def _notion_get_block_children(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["block_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/v1/blocks/{bid}/children",
        host="api.notion.com",
        params={"start_cursor": args.get("start_cursor"), "page_size": args.get("page_size")},
        headers=await _notion_headers(call),
    )


async def _notion_patch_block_children(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["block_id"]), safe="")
    body: dict[str, Any] = {"children": args["children"]}
    if args.get("after"):
        body["after"] = args["after"]
    return await call.api_json(
        "PATCH",
        f"/v1/blocks/{bid}/children",
        host="api.notion.com",
        json_body=body,
        headers=await _notion_headers(call),
    )


async def _notion_retrieve_database(call: McpCallContext, args: dict[str, Any]) -> Any:
    did = quote(str(args["database_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/v1/databases/{did}",
        host="api.notion.com",
        headers=await _notion_headers(call),
    )


async def _notion_post_database_query(call: McpCallContext, args: dict[str, Any]) -> Any:
    """Query a Notion database or data source using Notion-Version 2026-03-11."""
    headers = await _notion_headers(call)
    target_id = str(args.get("data_source_id") or args.get("database_id") or "")
    if not target_id:
        raise ValueError("Provide database_id or data_source_id.")
    source_id = target_id
    if not args.get("data_source_id"):
        resp = await call.request(
            "GET",
            f"/v1/databases/{quote(target_id, safe='')}",
            host="api.notion.com",
            headers=headers,
        )
        if resp.status_code == 200:
            sources = resp.json().get("data_sources") or []
            if sources:
                source_id = sources[0]["id"]
    body: dict[str, Any] = {}
    for key in ("filter", "sorts", "start_cursor", "page_size", "filter_properties"):
        if args.get(key) is not None:
            body[key] = args[key]
    return await call.api_json(
        "POST",
        f"/v1/data_sources/{quote(source_id, safe='')}/query",
        host="api.notion.com",
        json_body=body,
        headers=headers,
    )


async def _notion_create_comment(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"rich_text": _to_notion_rich_text(args["rich_text"])}
    if args.get("parent") is not None:
        body["parent"] = args["parent"]
    if args.get("discussion_id"):
        body["discussion_id"] = args["discussion_id"]
    return await call.api_json(
        "POST",
        "/v1/comments",
        host="api.notion.com",
        json_body=body,
        headers=await _notion_headers(call),
    )


async def _notion_workspace_resource(call: McpCallContext) -> str:
    data = await _notion_post_search(call, {"page_size": 25})
    items = [{"id": r["id"], "object": r.get("object"), "url": r.get("url")} for r in data.get("results", [])]
    return _json_text({"notion_version": NOTION_VERSION, "results": items})


def _notion_brief_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    page_id = args.get("page_id", "")
    return _prompt_message(
        f"Call API-retrieve-a-page and API-get-block-children for page_id '{page_id}', "
        "then synthesize a structured executive brief with key facts and action items."
    )


NOTION_SPEC = McpServerSpec(
    provider="notion",
    server_name="notion-mcp",
    server_version="2.5.2",
    matches_official=True,
    official_status="official-local-mirror",
    official_reference="https://github.com/makenotion/notion-mcp-server (@notionhq/notion-mcp-server@2.5.2)",
    official_notes=(
        "Local Python mirror of @notionhq/notion-mcp-server@2.5.2 tool names and payloads "
        "using Notion-Version 2026-03-11 and the seeded internal integration token."
    ),
    instructions="Use Notion API-* tools to search, read, update, and comment on Halcyon workspace pages.",
    tools=[
        McpTool(
            name="API-get-self",
            description="Retrieve the authenticated Notion integration bot user.",
            input_schema={"type": "object", "properties": {}},
            handler=_notion_get_self,
        ),
        McpTool(
            name="API-post-search",
            description="Search Notion pages and data sources by title.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "filter": {"type": "object"},
                    "sort": {"type": "object"},
                    "start_cursor": {"type": "string"},
                    "page_size": {"type": "integer"},
                },
            },
            handler=_notion_post_search,
        ),
        McpTool(
            name="API-retrieve-a-page",
            description="Retrieve a Notion page by UUID.",
            input_schema={
                "type": "object",
                "properties": {"page_id": {"type": "string"}},
                "required": ["page_id"],
            },
            handler=_notion_retrieve_page,
        ),
        McpTool(
            name="API-patch-page",
            description="Update properties, icon, cover, or archive status of a Notion page.",
            input_schema={
                "type": "object",
                "properties": {
                    "page_id": {"type": "string"},
                    "properties": {"type": "object"},
                    "icon": {"type": "object"},
                    "cover": {"type": "object"},
                    "archived": {"type": "boolean"},
                    "in_trash": {"type": "boolean"},
                },
                "required": ["page_id"],
            },
            handler=_notion_patch_page,
        ),
        McpTool(
            name="API-post-page",
            description="Create a new Notion page under a parent page, database, or data source.",
            input_schema={
                "type": "object",
                "properties": {
                    "parent": {"type": "object"},
                    "properties": {"type": "object"},
                    "children": {"type": "array"},
                    "icon": {"type": "object"},
                    "cover": {"type": "object"},
                },
                "required": ["parent", "properties"],
            },
            handler=_notion_post_page,
        ),
        McpTool(
            name="API-get-block-children",
            description="Retrieve child blocks of a Notion page or block.",
            input_schema={
                "type": "object",
                "properties": {
                    "block_id": {"type": "string"},
                    "start_cursor": {"type": "string"},
                    "page_size": {"type": "integer"},
                },
                "required": ["block_id"],
            },
            handler=_notion_get_block_children,
        ),
        McpTool(
            name="API-patch-block-children",
            description="Append child blocks to a Notion page or block.",
            input_schema={
                "type": "object",
                "properties": {
                    "block_id": {"type": "string"},
                    "children": {"type": "array"},
                    "after": {"type": "string"},
                },
                "required": ["block_id", "children"],
            },
            handler=_notion_patch_block_children,
        ),
        McpTool(
            name="API-retrieve-a-database",
            description="Retrieve a Notion database container and its data sources.",
            input_schema={
                "type": "object",
                "properties": {"database_id": {"type": "string"}},
                "required": ["database_id"],
            },
            handler=_notion_retrieve_database,
        ),
        McpTool(
            name="API-post-database-query",
            description="Query rows in a Notion database (resolving its data source under 2026-03-11).",
            input_schema={
                "type": "object",
                "properties": {
                    "database_id": {"type": "string"},
                    "data_source_id": {"type": "string"},
                    "filter": {"type": "object"},
                    "sorts": {"type": "array"},
                    "start_cursor": {"type": "string"},
                    "page_size": {"type": "integer"},
                    "filter_properties": {"type": "array"},
                },
            },
            handler=_notion_post_database_query,
        ),
        McpTool(
            name="API-create-a-comment",
            description="Create a comment on a Notion page or reply to an existing discussion.",
            input_schema={
                "type": "object",
                "properties": {
                    "parent": {"type": "object", "description": "e.g. {'page_id': '...'}"},
                    "discussion_id": {"type": "string"},
                    "rich_text": {
                        "description": "Notion rich_text array or plain text string.",
                    },
                },
                "required": ["rich_text"],
            },
            handler=_notion_create_comment,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://notion/workspace",
            name="Notion workspace index",
            description="Top accessible pages and data sources in Halcyon's Notion workspace.",
            mime_type="application/json",
            reader=_notion_workspace_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="notion_page_summary",
            description="Produce an executive summary of a Notion page and its blocks.",
            arguments=[
                McpPromptArgument(name="page_id", description="Notion page UUID", required=True),
            ],
            renderer=_notion_brief_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 3. Atlassian (official-matched: Jira + Confluence)
# ---------------------------------------------------------------------------

ATLASSIAN_SITE_HOST = "halcyonadvisory.atlassian.net"


async def _atlassian_request(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    if call.user:
        return await call.api_json(
            method,
            path,
            host=ATLASSIAN_SITE_HOST,
            params=params,
            json_body=json_body,
            use_bearer=True,
            user=call.user,
            app_only=False,
        )
    creds = _creds(call)
    auth = (str(creds["email"]), str(creds["api_token"]))
    return await call.api_json(
        method,
        path,
        host=ATLASSIAN_SITE_HOST,
        params=params,
        json_body=json_body,
        auth=auth,
    )


async def _atl_get_jira_projects(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _atlassian_request(
        call,
        "GET",
        "/rest/api/3/project/search",
        params={
            "query": args.get("query"),
            "startAt": args.get("startAt"),
            "maxResults": args.get("maxResults"),
        },
    )


async def _atl_search_jira_jql(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "jql": args["jql"],
        "fields": args.get(
            "fields",
            ["summary", "status", "issuetype", "priority", "assignee", "project", "labels", "updated"],
        ),
    }
    if args.get("maxResults") is not None:
        body["maxResults"] = args["maxResults"]
    if args.get("nextPageToken"):
        body["nextPageToken"] = args["nextPageToken"]
    return await _atlassian_request(call, "POST", "/rest/api/3/search/jql", json_body=body)


async def _atl_get_jira_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    key = quote(str(args["issueIdOrKey"]), safe="")
    params = (
        {"fields": ",".join(args["fields"])}
        if isinstance(args.get("fields"), list)
        else ({"fields": args["fields"]} if args.get("fields") else None)
    )
    return await _atlassian_request(call, "GET", f"/rest/api/3/issue/{key}", params=params)


async def _atl_create_jira_issue(call: McpCallContext, args: dict[str, Any]) -> Any:
    fields: dict[str, Any] = {
        "project": {"key": args["projectKey"]},
        "issuetype": {"name": args.get("issueTypeName", "Task")},
        "summary": args["summary"],
    }
    if args.get("description") is not None:
        fields["description"] = _to_adf(args["description"])
    if args.get("priority"):
        fields["priority"] = (
            args["priority"] if isinstance(args["priority"], dict) else {"name": str(args["priority"])}
        )
    if args.get("labels") is not None:
        fields["labels"] = args["labels"]
    if args.get("assigneeAccountId"):
        fields["assignee"] = {"accountId": args["assigneeAccountId"]}
    if args.get("duedate"):
        fields["duedate"] = args["duedate"]
    return await _atlassian_request(call, "POST", "/rest/api/3/issue", json_body={"fields": fields})


async def _atl_add_jira_comment(call: McpCallContext, args: dict[str, Any]) -> Any:
    key = quote(str(args["issueIdOrKey"]), safe="")
    body: dict[str, Any] = {"body": _to_adf(args["body"])}
    if args.get("visibility") is not None:
        body["visibility"] = args["visibility"]
    return await _atlassian_request(call, "POST", f"/rest/api/3/issue/{key}/comment", json_body=body)


async def _atl_get_confluence_spaces(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _atlassian_request(
        call,
        "GET",
        "/wiki/api/v2/spaces",
        params={
            "keys": args.get("keys"),
            "type": args.get("type"),
            "status": args.get("status"),
            "limit": args.get("limit"),
            "cursor": args.get("cursor"),
        },
    )


async def _atl_search_confluence_cql(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _atlassian_request(
        call,
        "GET",
        "/wiki/rest/api/search",
        params={
            "cql": args["cql"],
            "limit": args.get("limit", 25),
            "start": args.get("start"),
            "cursor": args.get("cursor"),
            "excerpt": args.get("excerpt"),
        },
    )


async def _atl_get_confluence_page(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = quote(str(args["pageId"]), safe="")
    return await _atlassian_request(
        call,
        "GET",
        f"/wiki/api/v2/pages/{pid}",
        params={"body-format": args.get("bodyFormat", "storage")},
    )


async def _atl_create_confluence_page(call: McpCallContext, args: dict[str, Any]) -> Any:
    raw_body = args.get("body", "")
    if isinstance(raw_body, dict):
        page_body = raw_body
    else:
        page_body = {"representation": "storage", "value": str(raw_body)}
    payload: dict[str, Any] = {
        "spaceId": str(args["spaceId"]),
        "status": args.get("status", "current"),
        "title": args["title"],
        "body": page_body,
    }
    if args.get("parentId"):
        payload["parentId"] = str(args["parentId"])
    return await _atlassian_request(call, "POST", "/wiki/api/v2/pages", json_body=payload)


async def _atlassian_overview_resource(call: McpCallContext) -> str:
    projects = await _atl_get_jira_projects(call, {})
    spaces = await _atl_get_confluence_spaces(call, {"limit": 25})
    return _json_text(
        {
            "jiraProjects": [
                {"id": p["id"], "key": p["key"], "name": p["name"]} for p in projects.get("values", [])
            ],
            "confluenceSpaces": [
                {"id": s["id"], "key": s["key"], "name": s["name"]} for s in spaces.get("results", [])
            ],
        }
    )


def _atlassian_brief_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    project_key = args.get("projectKey", "ENG")
    space_key = args.get("spaceKey", "CLIENTS")
    return _prompt_message(
        f"Use searchJiraIssuesUsingJql with 'project = {project_key} ORDER BY updated DESC' and "
        f"searchConfluenceUsingCql with 'type = page AND space = {space_key}' to produce a unified status brief."
    )


ATLASSIAN_SPEC = McpServerSpec(
    provider="atlassian",
    server_name="atlassian-rovo-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="Atlassian Rovo MCP Server (Jira + Confluence)",
    official_notes=(
        "Matches the Atlassian Rovo MCP Server tool surface across Jira Software REST v3 "
        "and Confluence Cloud REST v2/v1."
    ),
    instructions="Use Jira and Confluence tools against the Halcyon Advisory Group Atlassian Cloud site.",
    tools=[
        McpTool(
            name="getVisibleJiraProjects",
            description="List Jira projects visible to the authenticated user.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "startAt": {"type": "integer"},
                    "maxResults": {"type": "integer"},
                },
            },
            handler=_atl_get_jira_projects,
        ),
        McpTool(
            name="searchJiraIssuesUsingJql",
            description="Search Jira issues using enhanced bounded JQL.",
            input_schema={
                "type": "object",
                "properties": {
                    "jql": {"type": "string", "description": "Bounded JQL query."},
                    "maxResults": {"type": "integer"},
                    "fields": {"type": "array", "items": {"type": "string"}},
                    "nextPageToken": {"type": "string"},
                },
                "required": ["jql"],
            },
            handler=_atl_search_jira_jql,
        ),
        McpTool(
            name="getJiraIssue",
            description="Retrieve full details of a Jira issue by key or ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "issueIdOrKey": {"type": "string"},
                    "fields": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["issueIdOrKey"],
            },
            handler=_atl_get_jira_issue,
        ),
        McpTool(
            name="createJiraIssue",
            description="Create a new Jira issue in a project.",
            input_schema={
                "type": "object",
                "properties": {
                    "projectKey": {"type": "string"},
                    "issueTypeName": {"type": "string", "description": "e.g. Task, Bug, Story, Epic."},
                    "summary": {"type": "string"},
                    "description": {"description": "Plain text or Atlassian Document Format object."},
                    "priority": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "assigneeAccountId": {"type": "string"},
                    "duedate": {"type": "string", "description": "yyyy-MM-dd"},
                },
                "required": ["projectKey", "summary"],
            },
            handler=_atl_create_jira_issue,
        ),
        McpTool(
            name="addCommentToJiraIssue",
            description="Add a comment to an existing Jira issue.",
            input_schema={
                "type": "object",
                "properties": {
                    "issueIdOrKey": {"type": "string"},
                    "body": {"description": "Plain text or Atlassian Document Format object."},
                    "visibility": {"type": "object"},
                },
                "required": ["issueIdOrKey", "body"],
            },
            handler=_atl_add_jira_comment,
        ),
        McpTool(
            name="getConfluenceSpaces",
            description="List Confluence spaces accessible to the user.",
            input_schema={
                "type": "object",
                "properties": {
                    "keys": {"type": "string"},
                    "type": {"type": "string"},
                    "status": {"type": "string"},
                    "limit": {"type": "integer"},
                    "cursor": {"type": "string"},
                },
            },
            handler=_atl_get_confluence_spaces,
        ),
        McpTool(
            name="searchConfluenceUsingCql",
            description="Search Confluence content using CQL.",
            input_schema={
                "type": "object",
                "properties": {
                    "cql": {"type": "string"},
                    "limit": {"type": "integer"},
                    "start": {"type": "integer"},
                    "cursor": {"type": "string"},
                    "excerpt": {"type": "string"},
                },
                "required": ["cql"],
            },
            handler=_atl_search_confluence_cql,
        ),
        McpTool(
            name="getConfluencePage",
            description="Retrieve a Confluence page by ID with its body content.",
            input_schema={
                "type": "object",
                "properties": {
                    "pageId": {"type": "string"},
                    "bodyFormat": {"type": "string", "description": "storage, atlas_doc_format, or view."},
                },
                "required": ["pageId"],
            },
            handler=_atl_get_confluence_page,
        ),
        McpTool(
            name="createConfluencePage",
            description="Create a new Confluence page in a space.",
            input_schema={
                "type": "object",
                "properties": {
                    "spaceId": {"type": "string"},
                    "title": {"type": "string"},
                    "body": {"description": "Storage XHTML string or Confluence body object."},
                    "parentId": {"type": "string"},
                    "status": {"type": "string"},
                },
                "required": ["spaceId", "title"],
            },
            handler=_atl_create_confluence_page,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://atlassian/site-overview",
            name="Atlassian site overview",
            description="Visible Jira projects and Confluence spaces for the current user.",
            mime_type="application/json",
            reader=_atlassian_overview_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="atlassian_engagement_brief",
            description="Compile a combined Jira + Confluence status brief.",
            arguments=[
                McpPromptArgument(name="projectKey", description="Jira project key", required=False),
                McpPromptArgument(name="spaceKey", description="Confluence space key", required=False),
            ],
            renderer=_atlassian_brief_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 4. Asana (official-matched)
# ---------------------------------------------------------------------------


async def _asana_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host="app.asana.com")
    else:
        tok = "asana-dev-p018"
    return {"Authorization": f"Bearer {tok}"}


async def _asana_list_workspaces(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/api/1.0/workspaces",
        host="app.asana.com",
        params={
            "limit": args.get("limit"),
            "offset": args.get("offset"),
            "opt_fields": args.get("opt_fields"),
        },
        headers=await _asana_headers(call),
    )


async def _asana_get_projects(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/api/1.0/projects",
        host="app.asana.com",
        params={
            "workspace": args.get("workspace"),
            "team": args.get("team"),
            "archived": args.get("archived"),
            "limit": args.get("limit"),
            "offset": args.get("offset"),
            "opt_fields": args.get("opt_fields"),
        },
        headers=await _asana_headers(call),
    )


async def _asana_get_project_tasks(call: McpCallContext, args: dict[str, Any]) -> Any:
    pid = quote(str(args["project_gid"]), safe="")
    return await call.api_json(
        "GET",
        f"/api/1.0/projects/{pid}/tasks",
        host="app.asana.com",
        params={
            "limit": args.get("limit"),
            "offset": args.get("offset"),
            "opt_fields": args.get("opt_fields", "name,completed,due_on,assignee.name,notes"),
        },
        headers=await _asana_headers(call),
    )


async def _asana_get_task(call: McpCallContext, args: dict[str, Any]) -> Any:
    tid = quote(str(args["task_gid"]), safe="")
    return await call.api_json(
        "GET",
        f"/api/1.0/tasks/{tid}",
        host="app.asana.com",
        params={"opt_fields": args.get("opt_fields")},
        headers=await _asana_headers(call),
    )


async def _asana_create_task(call: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _asana_headers(call)
    allowed = (
        "name",
        "notes",
        "html_notes",
        "completed",
        "assignee",
        "due_on",
        "due_at",
        "start_on",
        "start_at",
        "workspace",
        "parent",
        "projects",
        "followers",
        "tags",
        "resource_subtype",
    )
    data = {k: args[k] for k in allowed if k in args and args[k] is not None}
    if not data.get("workspace") and not data.get("projects") and not data.get("parent"):
        ws = _creds(call).get("workspace_gid")
        if not ws:
            workspaces = await call.api_json(
                "GET", "/api/1.0/workspaces", host="app.asana.com", headers=headers
            )
            ws = workspaces["data"][0]["gid"]
        data["workspace"] = ws
    return await call.api_json(
        "POST",
        "/api/1.0/tasks",
        host="app.asana.com",
        json_body={"data": data},
        headers=headers,
    )


async def _asana_update_task(call: McpCallContext, args: dict[str, Any]) -> Any:
    tid = quote(str(args["task_gid"]), safe="")
    allowed = (
        "name",
        "notes",
        "html_notes",
        "completed",
        "assignee",
        "due_on",
        "due_at",
        "start_on",
        "start_at",
        "approval_status",
        "liked",
    )
    data = {k: args[k] for k in allowed if k in args}
    return await call.api_json(
        "PUT",
        f"/api/1.0/tasks/{tid}",
        host="app.asana.com",
        json_body={"data": data},
        headers=await _asana_headers(call),
    )


async def _asana_create_task_story(call: McpCallContext, args: dict[str, Any]) -> Any:
    tid = quote(str(args["task_gid"]), safe="")
    data: dict[str, Any] = {"text": args["text"]}
    if "is_pinned" in args:
        data["is_pinned"] = bool(args["is_pinned"])
    return await call.api_json(
        "POST",
        f"/api/1.0/tasks/{tid}/stories",
        host="app.asana.com",
        json_body={"data": data},
        headers=await _asana_headers(call),
    )


async def _asana_search_tasks(call: McpCallContext, args: dict[str, Any]) -> Any:
    """Search visible Asana tasks via real REST endpoints (Asana emulator omits /tasks/search)."""
    headers = await _asana_headers(call)
    workspace = args.get("workspace_gid") or _creds(call).get("workspace_gid")
    if not workspace:
        workspaces = await call.api_json("GET", "/api/1.0/workspaces", host="app.asana.com", headers=headers)
        workspace = workspaces["data"][0]["gid"]
    opt_fields = "name,notes,completed,due_on,assignee.name,projects.name"
    seen: dict[str, dict[str, Any]] = {}

    if args.get("project_gid"):
        pid = quote(str(args["project_gid"]), safe="")
        resp = await call.api_json(
            "GET",
            f"/api/1.0/projects/{pid}/tasks",
            host="app.asana.com",
            params={"opt_fields": opt_fields, "limit": 100},
            headers=headers,
        )
        for item in resp.get("data", []):
            seen[item["gid"]] = item
    elif args.get("assignee"):
        resp = await call.api_json(
            "GET",
            "/api/1.0/tasks",
            host="app.asana.com",
            params={
                "assignee": args["assignee"],
                "workspace": workspace,
                "opt_fields": opt_fields,
                "limit": 100,
            },
            headers=headers,
        )
        for item in resp.get("data", []):
            seen[item["gid"]] = item
    else:
        projects = await call.api_json(
            "GET",
            "/api/1.0/projects",
            host="app.asana.com",
            params={"workspace": workspace, "limit": 100},
            headers=headers,
        )
        for proj in projects.get("data", []):
            pid = quote(str(proj["gid"]), safe="")
            resp = await call.api_json(
                "GET",
                f"/api/1.0/projects/{pid}/tasks",
                host="app.asana.com",
                params={"opt_fields": opt_fields, "limit": 100},
                headers=headers,
            )
            for item in resp.get("data", []):
                seen[item["gid"]] = item

    needle = str(args.get("text") or "").strip().casefold()
    completed_filter = args.get("completed")
    matches = []
    for task in seen.values():
        if completed_filter is not None and bool(task.get("completed")) != bool(completed_filter):
            continue
        if needle:
            haystack = f"{task.get('name', '')} {task.get('notes', '')}".casefold()
            if needle not in haystack:
                continue
        matches.append(task)
    limit = int(args.get("limit") or 50)
    return {"data": matches[:limit]}


async def _asana_get_user(call: McpCallContext, args: dict[str, Any]) -> Any:
    uid = quote(str(args.get("user_gid", "me")), safe="")
    return await call.api_json(
        "GET",
        f"/api/1.0/users/{uid}",
        host="app.asana.com",
        params={"opt_fields": args.get("opt_fields")},
        headers=await _asana_headers(call),
    )


async def _asana_projects_resource(call: McpCallContext) -> str:
    workspaces = await _asana_list_workspaces(call, {})
    projects = await _asana_get_projects(call, {"limit": 50})
    return _json_text({"workspaces": workspaces.get("data", []), "projects": projects.get("data", [])})


def _asana_status_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    project_gid = args.get("project_gid", "")
    return _prompt_message(
        f"Call asana_get_project_tasks for project_gid '{project_gid}', group tasks into "
        "Completed vs Open, highlight upcoming due dates, and identify next actions."
    )


ASANA_SPEC = McpServerSpec(
    provider="asana",
    server_name="asana-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://developers.asana.com/docs/mcp-server (Asana MCP)",
    official_notes=(
        "Matches the official Asana MCP server tool surface over the emulated Asana REST API v1.0."
    ),
    instructions="Use Asana tools to inspect Halcyon workspaces, engagement projects, tasks, and stories.",
    tools=[
        McpTool(
            name="asana_list_workspaces",
            description="List Asana workspaces accessible to the authenticated user.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer"},
                    "offset": {"type": "string"},
                    "opt_fields": {"type": "string"},
                },
            },
            handler=_asana_list_workspaces,
        ),
        McpTool(
            name="asana_get_projects",
            description="List visible Asana projects.",
            input_schema={
                "type": "object",
                "properties": {
                    "workspace": {"type": "string"},
                    "team": {"type": "string"},
                    "archived": {"type": "boolean"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "string"},
                    "opt_fields": {"type": "string"},
                },
            },
            handler=_asana_get_projects,
        ),
        McpTool(
            name="asana_get_project_tasks",
            description="List tasks belonging to a specific Asana project.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_gid": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "string"},
                    "opt_fields": {"type": "string"},
                },
                "required": ["project_gid"],
            },
            handler=_asana_get_project_tasks,
        ),
        McpTool(
            name="asana_get_task",
            description="Retrieve full details of an Asana task by GID.",
            input_schema={
                "type": "object",
                "properties": {
                    "task_gid": {"type": "string"},
                    "opt_fields": {"type": "string"},
                },
                "required": ["task_gid"],
            },
            handler=_asana_get_task,
        ),
        McpTool(
            name="asana_create_task",
            description="Create a new Asana task.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "notes": {"type": "string"},
                    "workspace": {"type": "string"},
                    "projects": {"type": "array", "items": {"type": "string"}},
                    "assignee": {"type": "string"},
                    "due_on": {"type": "string", "description": "YYYY-MM-DD"},
                    "completed": {"type": "boolean"},
                    "parent": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name"],
            },
            handler=_asana_create_task,
        ),
        McpTool(
            name="asana_update_task",
            description="Update fields on an existing Asana task.",
            input_schema={
                "type": "object",
                "properties": {
                    "task_gid": {"type": "string"},
                    "name": {"type": "string"},
                    "notes": {"type": "string"},
                    "completed": {"type": "boolean"},
                    "assignee": {"type": ["string", "null"]},
                    "due_on": {"type": ["string", "null"]},
                    "approval_status": {"type": "string"},
                },
                "required": ["task_gid"],
            },
            handler=_asana_update_task,
        ),
        McpTool(
            name="asana_create_task_story",
            description="Add a comment story to an Asana task.",
            input_schema={
                "type": "object",
                "properties": {
                    "task_gid": {"type": "string"},
                    "text": {"type": "string"},
                    "is_pinned": {"type": "boolean"},
                },
                "required": ["task_gid", "text"],
            },
            handler=_asana_create_task_story,
        ),
        McpTool(
            name="asana_search_tasks",
            description="Search visible Asana tasks by keyword, project, assignee, or completion status.",
            input_schema={
                "type": "object",
                "properties": {
                    "workspace_gid": {"type": "string"},
                    "text": {"type": "string"},
                    "project_gid": {"type": "string"},
                    "assignee": {"type": "string"},
                    "completed": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
            },
            handler=_asana_search_tasks,
        ),
        McpTool(
            name="asana_get_user",
            description="Retrieve an Asana user by GID or 'me'.",
            input_schema={
                "type": "object",
                "properties": {
                    "user_gid": {"type": "string", "description": "User GID or 'me'."},
                    "opt_fields": {"type": "string"},
                },
            },
            handler=_asana_get_user,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://asana/workspace-projects",
            name="Asana workspaces and projects",
            description="Accessible Asana workspaces and engagement projects.",
            mime_type="application/json",
            reader=_asana_projects_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="asana_project_status",
            description="Review task progress and deadlines for an Asana project.",
            arguments=[
                McpPromptArgument(name="project_gid", description="Asana project GID", required=True),
            ],
            renderer=_asana_status_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 5. Twilio (official-local-mirror)
# ---------------------------------------------------------------------------


def _twilio_auth(call: McpCallContext) -> tuple[str, tuple[str, str], str]:
    creds = _creds(call)
    account_sid = str(creds["account_sid"])
    auth_token = str(creds["auth_token"])
    from_number = str(creds.get("from_number", "+14165550188"))
    return account_sid, (account_sid, auth_token), from_number


async def _twilio_list_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, _ = _twilio_auth(call)
    sid = quote(str(args.get("AccountSid") or default_sid), safe="")
    return await call.api_json(
        "GET",
        f"/2010-04-01/Accounts/{sid}/Messages.json",
        host="api.twilio.com",
        params={
            "To": args.get("To"),
            "From": args.get("From"),
            "DateSent": args.get("DateSent"),
            "PageSize": args.get("PageSize", 50),
        },
        auth=auth,
    )


async def _twilio_create_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, from_number = _twilio_auth(call)
    sid = quote(str(args.get("AccountSid") or default_sid), safe="")
    form: dict[str, Any] = {"To": args["To"]}
    if args.get("From"):
        form["From"] = args["From"]
    elif args.get("MessagingServiceSid"):
        form["MessagingServiceSid"] = args["MessagingServiceSid"]
    else:
        form["From"] = from_number
    for key in ("Body", "MediaUrl", "StatusCallback"):
        if args.get(key) is not None:
            form[key] = args[key]
    return await call.api_json(
        "POST",
        f"/2010-04-01/Accounts/{sid}/Messages.json",
        host="api.twilio.com",
        data=form,
        auth=auth,
    )


async def _twilio_fetch_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, _ = _twilio_auth(call)
    account_sid = quote(str(args.get("AccountSid") or default_sid), safe="")
    msg_sid = quote(str(args["Sid"]), safe="")
    return await call.api_json(
        "GET",
        f"/2010-04-01/Accounts/{account_sid}/Messages/{msg_sid}.json",
        host="api.twilio.com",
        auth=auth,
    )


async def _twilio_list_call(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, _ = _twilio_auth(call)
    sid = quote(str(args.get("AccountSid") or default_sid), safe="")
    return await call.api_json(
        "GET",
        f"/2010-04-01/Accounts/{sid}/Calls.json",
        host="api.twilio.com",
        params={
            "To": args.get("To"),
            "From": args.get("From"),
            "Status": args.get("Status"),
            "PageSize": args.get("PageSize", 50),
        },
        auth=auth,
    )


async def _twilio_create_call(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, from_number = _twilio_auth(call)
    sid = quote(str(args.get("AccountSid") or default_sid), safe="")
    form: dict[str, Any] = {
        "To": args["To"],
        "From": args.get("From") or from_number,
    }
    if args.get("Url"):
        form["Url"] = args["Url"]
    elif args.get("Twiml"):
        form["Twiml"] = args["Twiml"]
    elif args.get("ApplicationSid"):
        form["ApplicationSid"] = args["ApplicationSid"]
    else:
        form["Twiml"] = "<Response><Say>Hello from Halcyon Advisory Group.</Say></Response>"
    for key in ("Record", "StatusCallback"):
        if args.get(key) is not None:
            form[key] = args[key]
    return await call.api_json(
        "POST",
        f"/2010-04-01/Accounts/{sid}/Calls.json",
        host="api.twilio.com",
        data=form,
        auth=auth,
    )


async def _twilio_list_incoming_phone_number(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, _ = _twilio_auth(call)
    sid = quote(str(args.get("AccountSid") or default_sid), safe="")
    return await call.api_json(
        "GET",
        f"/2010-04-01/Accounts/{sid}/IncomingPhoneNumbers.json",
        host="api.twilio.com",
        params={
            "PhoneNumber": args.get("PhoneNumber"),
            "FriendlyName": args.get("FriendlyName"),
            "PageSize": args.get("PageSize", 50),
        },
        auth=auth,
    )


async def _twilio_fetch_account(call: McpCallContext, args: dict[str, Any]) -> Any:
    default_sid, auth, _ = _twilio_auth(call)
    sid = quote(str(args.get("Sid") or default_sid), safe="")
    return await call.api_json(
        "GET",
        f"/2010-04-01/Accounts/{sid}.json",
        host="api.twilio.com",
        auth=auth,
    )


async def _twilio_account_resource(call: McpCallContext) -> str:
    account = await _twilio_fetch_account(call, {})
    numbers = await _twilio_list_incoming_phone_number(call, {})
    return _json_text(
        {
            "account": {
                "sid": account["sid"],
                "friendly_name": account.get("friendly_name"),
                "status": account.get("status"),
            },
            "incoming_phone_numbers": [
                {"sid": n["sid"], "phone_number": n["phone_number"], "friendly_name": n.get("friendly_name")}
                for n in numbers.get("incoming_phone_numbers", [])
            ],
        }
    )


def _twilio_outreach_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    to = args.get("to", "+14165550141")
    purpose = args.get("purpose", "engagement status follow-up")
    return _prompt_message(
        f"Check prior SMS history with TwilioApiV2010--ListMessage(To='{to}') and draft a concise "
        f"message for '{purpose}' before sending via TwilioApiV2010--CreateMessage."
    )


TWILIO_SPEC = McpServerSpec(
    provider="twilio",
    server_name="twilio-mcp",
    server_version="0.7.0",
    matches_official=True,
    official_status="official-local-mirror",
    official_reference="https://github.com/twilio-labs/mcp (@twilio-alpha/mcp@0.7.0)",
    official_notes=(
        "Local Python mirror of @twilio-alpha/mcp@0.7.0 (TwilioApiV2010 operations) "
        "calling the emulated Twilio 2010-04-01 REST API with HTTP Basic auth and form encoding."
    ),
    instructions="Use TwilioApiV2010--* tools to inspect and send SMS, voice calls, numbers, and account details.",
    tools=[
        McpTool(
            name="TwilioApiV2010--ListMessage",
            description="List SMS/MMS/WhatsApp messages for the Twilio account.",
            input_schema={
                "type": "object",
                "properties": {
                    "AccountSid": {"type": "string"},
                    "To": {"type": "string"},
                    "From": {"type": "string"},
                    "DateSent": {"type": "string"},
                    "PageSize": {"type": "integer"},
                },
            },
            handler=_twilio_list_message,
        ),
        McpTool(
            name="TwilioApiV2010--CreateMessage",
            description="Send an SMS, MMS, or WhatsApp message via Twilio.",
            input_schema={
                "type": "object",
                "properties": {
                    "AccountSid": {"type": "string"},
                    "To": {"type": "string"},
                    "From": {"type": "string"},
                    "MessagingServiceSid": {"type": "string"},
                    "Body": {"type": "string"},
                    "MediaUrl": {"type": "string"},
                    "StatusCallback": {"type": "string"},
                },
                "required": ["To"],
            },
            handler=_twilio_create_message,
        ),
        McpTool(
            name="TwilioApiV2010--FetchMessage",
            description="Fetch a single Twilio message by its SID.",
            input_schema={
                "type": "object",
                "properties": {
                    "AccountSid": {"type": "string"},
                    "Sid": {"type": "string"},
                },
                "required": ["Sid"],
            },
            handler=_twilio_fetch_message,
        ),
        McpTool(
            name="TwilioApiV2010--ListCall",
            description="List voice calls for the Twilio account.",
            input_schema={
                "type": "object",
                "properties": {
                    "AccountSid": {"type": "string"},
                    "To": {"type": "string"},
                    "From": {"type": "string"},
                    "Status": {"type": "string"},
                    "PageSize": {"type": "integer"},
                },
            },
            handler=_twilio_list_call,
        ),
        McpTool(
            name="TwilioApiV2010--CreateCall",
            description="Place an outbound voice call via Twilio.",
            input_schema={
                "type": "object",
                "properties": {
                    "AccountSid": {"type": "string"},
                    "To": {"type": "string"},
                    "From": {"type": "string"},
                    "Url": {"type": "string"},
                    "Twiml": {"type": "string"},
                    "ApplicationSid": {"type": "string"},
                    "Record": {"type": "boolean"},
                    "StatusCallback": {"type": "string"},
                },
                "required": ["To"],
            },
            handler=_twilio_create_call,
        ),
        McpTool(
            name="TwilioApiV2010--ListIncomingPhoneNumber",
            description="List incoming phone numbers owned by the Twilio account.",
            input_schema={
                "type": "object",
                "properties": {
                    "AccountSid": {"type": "string"},
                    "PhoneNumber": {"type": "string"},
                    "FriendlyName": {"type": "string"},
                    "PageSize": {"type": "integer"},
                },
            },
            handler=_twilio_list_incoming_phone_number,
        ),
        McpTool(
            name="TwilioApiV2010--FetchAccount",
            description="Fetch Twilio account metadata by SID.",
            input_schema={
                "type": "object",
                "properties": {
                    "Sid": {"type": "string"},
                },
            },
            handler=_twilio_fetch_account,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://twilio/account-summary",
            name="Twilio account summary",
            description="Active Twilio account metadata and owned phone numbers.",
            mime_type="application/json",
            reader=_twilio_account_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="twilio_client_outreach",
            description="Review recent messages and compose a client SMS outreach.",
            arguments=[
                McpPromptArgument(name="to", description="Recipient E.164 phone number", required=True),
                McpPromptArgument(name="purpose", description="Reason for outreach", required=False),
            ],
            renderer=_twilio_outreach_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 6. Trello (custom-full)
# ---------------------------------------------------------------------------


async def _trello_auth_params(call: McpCallContext) -> dict[str, str]:
    creds = _creds(call)
    key = str(creds["key"])
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host="api.trello.com")
    else:
        tok = str(creds["token"])
    return {"key": key, "token": tok}


async def _trello_list_boards(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {**(await _trello_auth_params(call)), "filter": args.get("filter", "open")}
    return await call.api_json("GET", "/1/members/me/boards", host="api.trello.com", params=params)


async def _trello_get_board_lists(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["board_id"]), safe="")
    params = {**(await _trello_auth_params(call)), "filter": args.get("filter", "open")}
    return await call.api_json("GET", f"/1/boards/{bid}/lists", host="api.trello.com", params=params)


async def _trello_list_board_cards(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["board_id"]), safe="")
    params = {**(await _trello_auth_params(call)), "filter": args.get("filter", "open")}
    return await call.api_json("GET", f"/1/boards/{bid}/cards", host="api.trello.com", params=params)


async def _trello_get_card(call: McpCallContext, args: dict[str, Any]) -> Any:
    cid = quote(str(args["card_id"]), safe="")
    params: dict[str, Any] = {
        **(await _trello_auth_params(call)),
        "actions": args.get("actions"),
        "checklists": args.get("checklists"),
    }
    return await call.api_json("GET", f"/1/cards/{cid}", host="api.trello.com", params=params)


async def _trello_create_card(call: McpCallContext, args: dict[str, Any]) -> Any:
    auth = await _trello_auth_params(call)
    body = {
        k: args[k]
        for k in ("idList", "name", "desc", "pos", "due", "start", "idMembers", "idLabels")
        if k in args and args[k] is not None
    }
    return await call.api_json("POST", "/1/cards", host="api.trello.com", params=auth, json_body=body)


async def _trello_update_card(call: McpCallContext, args: dict[str, Any]) -> Any:
    cid = quote(str(args["card_id"]), safe="")
    auth = await _trello_auth_params(call)
    body = {
        k: args[k]
        for k in ("name", "desc", "idList", "idBoard", "closed", "due", "dueComplete", "pos")
        if k in args
    }
    return await call.api_json("PUT", f"/1/cards/{cid}", host="api.trello.com", params=auth, json_body=body)


async def _trello_add_card_comment(call: McpCallContext, args: dict[str, Any]) -> Any:
    cid = quote(str(args["card_id"]), safe="")
    auth = await _trello_auth_params(call)
    return await call.api_json(
        "POST",
        f"/1/cards/{cid}/actions/comments",
        host="api.trello.com",
        params=auth,
        json_body={"text": args["text"]},
    )


async def _trello_search(call: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        **(await _trello_auth_params(call)),
        "query": args["query"],
        "modelTypes": args.get("modelTypes", "all"),
        "partial": "true" if args.get("partial", True) else "false",
        "cards_limit": args.get("cards_limit"),
        "boards_limit": args.get("boards_limit"),
    }
    return await call.api_json("GET", "/1/search", host="api.trello.com", params=params)


async def _trello_boards_resource(call: McpCallContext) -> str:
    boards = await _trello_list_boards(call, {})
    summary = [{"id": b["id"], "name": b["name"], "shortLink": b.get("shortLink")} for b in boards]
    return _json_text({"boards": summary})


def _trello_triage_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    board_id = args.get("board_id", "")
    return _prompt_message(
        f"Call get_board_lists and list_board_cards for board_id '{board_id}', group cards by list, "
        "and highlight cards that are overdue or need follow-up."
    )


TRELLO_SPEC = McpServerSpec(
    provider="trello",
    server_name="trello-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom full-featured MCP server for the Trello REST API v1.",
    instructions="Use Trello tools to browse Halcyon boards, lists, cards, comments, and search.",
    tools=[
        McpTool(
            name="list_boards",
            description="List Trello boards accessible to the authenticated member.",
            input_schema={
                "type": "object",
                "properties": {"filter": {"type": "string", "description": "open, closed, or all."}},
            },
            handler=_trello_list_boards,
        ),
        McpTool(
            name="get_board_lists",
            description="Get lists on a Trello board.",
            input_schema={
                "type": "object",
                "properties": {
                    "board_id": {"type": "string"},
                    "filter": {"type": "string"},
                },
                "required": ["board_id"],
            },
            handler=_trello_get_board_lists,
        ),
        McpTool(
            name="list_board_cards",
            description="List cards on a Trello board.",
            input_schema={
                "type": "object",
                "properties": {
                    "board_id": {"type": "string"},
                    "filter": {"type": "string"},
                },
                "required": ["board_id"],
            },
            handler=_trello_list_board_cards,
        ),
        McpTool(
            name="get_card",
            description="Retrieve details of a Trello card by ID or shortLink.",
            input_schema={
                "type": "object",
                "properties": {
                    "card_id": {"type": "string"},
                    "actions": {"type": "string"},
                    "checklists": {"type": "string"},
                },
                "required": ["card_id"],
            },
            handler=_trello_get_card,
        ),
        McpTool(
            name="create_card",
            description="Create a new Trello card in a list.",
            input_schema={
                "type": "object",
                "properties": {
                    "idList": {"type": "string"},
                    "name": {"type": "string"},
                    "desc": {"type": "string"},
                    "pos": {"type": ["string", "number"]},
                    "due": {"type": "string"},
                },
                "required": ["idList", "name"],
            },
            handler=_trello_create_card,
        ),
        McpTool(
            name="update_card",
            description="Update or move an existing Trello card.",
            input_schema={
                "type": "object",
                "properties": {
                    "card_id": {"type": "string"},
                    "name": {"type": "string"},
                    "desc": {"type": "string"},
                    "idList": {"type": "string"},
                    "closed": {"type": "boolean"},
                    "due": {"type": ["string", "null"]},
                    "dueComplete": {"type": "boolean"},
                },
                "required": ["card_id"],
            },
            handler=_trello_update_card,
        ),
        McpTool(
            name="add_card_comment",
            description="Add a comment action to a Trello card.",
            input_schema={
                "type": "object",
                "properties": {
                    "card_id": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["card_id", "text"],
            },
            handler=_trello_add_card_comment,
        ),
        McpTool(
            name="search_trello",
            description="Search Trello boards, cards, organizations, and members.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "modelTypes": {"type": "string"},
                    "partial": {"type": "boolean"},
                    "cards_limit": {"type": "integer"},
                    "boards_limit": {"type": "integer"},
                },
                "required": ["query"],
            },
            handler=_trello_search,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://trello/boards",
            name="Trello open boards",
            description="Summary of open Trello boards visible to the authenticated member.",
            mime_type="application/json",
            reader=_trello_boards_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="trello_board_triage",
            description="Triage workflow cards across lists on a Trello board.",
            arguments=[
                McpPromptArgument(name="board_id", description="Trello board ID or shortLink", required=True),
            ],
            renderer=_trello_triage_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 7. Airtable (custom-full)
# ---------------------------------------------------------------------------


async def _airtable_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host="api.airtable.com")
    else:
        tok = str(_creds(call).get("owner_token", "pat-airtable-owner"))
    return {"Authorization": f"Bearer {tok}"}


async def _airtable_list_bases(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/v0/meta/bases",
        host="api.airtable.com",
        headers=await _airtable_headers(call),
    )


async def _airtable_get_base_schema(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["base_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/v0/meta/bases/{bid}/tables",
        host="api.airtable.com",
        headers=await _airtable_headers(call),
    )


async def _airtable_list_records(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["base_id"]), safe="")
    tbl = quote(str(args["table_id_or_name"]), safe="")
    params: dict[str, Any] = {
        "filterByFormula": args.get("filterByFormula"),
        "view": args.get("view"),
        "maxRecords": args.get("maxRecords"),
        "pageSize": args.get("pageSize"),
        "offset": args.get("offset"),
    }
    if args.get("fields"):
        params["fields[]"] = args["fields"]
    return await call.api_json(
        "GET",
        f"/v0/{bid}/{tbl}",
        host="api.airtable.com",
        params=params,
        headers=await _airtable_headers(call),
    )


async def _airtable_get_record(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["base_id"]), safe="")
    tbl = quote(str(args["table_id_or_name"]), safe="")
    rid = quote(str(args["record_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/v0/{bid}/{tbl}/{rid}",
        host="api.airtable.com",
        headers=await _airtable_headers(call),
    )


async def _airtable_create_records(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["base_id"]), safe="")
    tbl = quote(str(args["table_id_or_name"]), safe="")
    body: dict[str, Any] = {"records": args["records"]}
    if "typecast" in args:
        body["typecast"] = bool(args["typecast"])
    return await call.api_json(
        "POST",
        f"/v0/{bid}/{tbl}",
        host="api.airtable.com",
        json_body=body,
        headers=await _airtable_headers(call),
    )


async def _airtable_update_records(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["base_id"]), safe="")
    tbl = quote(str(args["table_id_or_name"]), safe="")
    body: dict[str, Any] = {"records": args["records"]}
    if "typecast" in args:
        body["typecast"] = bool(args["typecast"])
    return await call.api_json(
        "PATCH",
        f"/v0/{bid}/{tbl}",
        host="api.airtable.com",
        json_body=body,
        headers=await _airtable_headers(call),
    )


async def _airtable_delete_records(call: McpCallContext, args: dict[str, Any]) -> Any:
    bid = quote(str(args["base_id"]), safe="")
    tbl = quote(str(args["table_id_or_name"]), safe="")
    record_ids = list(args["record_ids"])
    return await call.api_json(
        "DELETE",
        f"/v0/{bid}/{tbl}",
        host="api.airtable.com",
        params={"records[]": record_ids},
        headers=await _airtable_headers(call),
    )


async def _airtable_bases_resource(call: McpCallContext) -> str:
    bases = await _airtable_list_bases(call, {})
    return _json_text(bases)


def _airtable_audit_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    base_id = args.get("base_id", "")
    table_name = args.get("table_name", "Clients")
    return _prompt_message(
        f"Call get_base_schema(base_id='{base_id}') and list_records(base_id='{base_id}', "
        f"table_id_or_name='{table_name}'), then audit completeness and highlight key trends."
    )


AIRTABLE_SPEC = McpServerSpec(
    provider="airtable",
    server_name="airtable-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom full-featured MCP server for the Airtable Web API v0.",
    instructions="Use Airtable tools to inspect bases, table schemas, and read/write typed records.",
    tools=[
        McpTool(
            name="list_bases",
            description="List Airtable bases accessible to the caller.",
            input_schema={"type": "object", "properties": {}},
            handler=_airtable_list_bases,
        ),
        McpTool(
            name="get_base_schema",
            description="Retrieve tables, fields, and views for an Airtable base.",
            input_schema={
                "type": "object",
                "properties": {"base_id": {"type": "string"}},
                "required": ["base_id"],
            },
            handler=_airtable_get_base_schema,
        ),
        McpTool(
            name="list_records",
            description="List records from an Airtable table with optional formula filtering and pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "base_id": {"type": "string"},
                    "table_id_or_name": {"type": "string"},
                    "filterByFormula": {"type": "string"},
                    "view": {"type": "string"},
                    "maxRecords": {"type": "integer"},
                    "pageSize": {"type": "integer"},
                    "offset": {"type": "string"},
                    "fields": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["base_id", "table_id_or_name"],
            },
            handler=_airtable_list_records,
        ),
        McpTool(
            name="get_record",
            description="Retrieve a single record by ID from an Airtable table.",
            input_schema={
                "type": "object",
                "properties": {
                    "base_id": {"type": "string"},
                    "table_id_or_name": {"type": "string"},
                    "record_id": {"type": "string"},
                },
                "required": ["base_id", "table_id_or_name", "record_id"],
            },
            handler=_airtable_get_record,
        ),
        McpTool(
            name="create_records",
            description="Create up to 10 records in an Airtable table.",
            input_schema={
                "type": "object",
                "properties": {
                    "base_id": {"type": "string"},
                    "table_id_or_name": {"type": "string"},
                    "records": {
                        "type": "array",
                        "description": "Array of {'fields': {...}} objects.",
                    },
                    "typecast": {"type": "boolean"},
                },
                "required": ["base_id", "table_id_or_name", "records"],
            },
            handler=_airtable_create_records,
        ),
        McpTool(
            name="update_records",
            description="Patch up to 10 records in an Airtable table.",
            input_schema={
                "type": "object",
                "properties": {
                    "base_id": {"type": "string"},
                    "table_id_or_name": {"type": "string"},
                    "records": {
                        "type": "array",
                        "description": "Array of {'id': 'rec...', 'fields': {...}} objects.",
                    },
                    "typecast": {"type": "boolean"},
                },
                "required": ["base_id", "table_id_or_name", "records"],
            },
            handler=_airtable_update_records,
        ),
        McpTool(
            name="delete_records",
            description="Delete up to 10 records by ID from an Airtable table.",
            input_schema={
                "type": "object",
                "properties": {
                    "base_id": {"type": "string"},
                    "table_id_or_name": {"type": "string"},
                    "record_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["base_id", "table_id_or_name", "record_ids"],
            },
            handler=_airtable_delete_records,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://airtable/bases",
            name="Airtable bases",
            description="Accessible Airtable bases and effective permission levels.",
            mime_type="application/json",
            reader=_airtable_bases_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="airtable_table_audit",
            description="Audit schema and data quality for an Airtable table.",
            arguments=[
                McpPromptArgument(name="base_id", description="Airtable base ID", required=True),
                McpPromptArgument(name="table_name", description="Table name or ID", required=False),
            ],
            renderer=_airtable_audit_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 8. Zoom (custom-full)
# ---------------------------------------------------------------------------

ZOOM_API_HOST = "api.zoom.us"


async def _zoom_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    return await call.api_json(
        method,
        path,
        host=ZOOM_API_HOST,
        params=params,
        json_body=json_body,
        use_bearer=True,
        user=call.user,
        app_only=(call.user is None),
    )


async def _zoom_list_users(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await _zoom_call(
        call,
        "GET",
        "/v2/users",
        params={
            "status": args.get("status", "active"),
            "page_size": args.get("page_size", 30),
            "next_page_token": args.get("next_page_token"),
        },
    )


async def _zoom_list_meetings(call: McpCallContext, args: dict[str, Any]) -> Any:
    uid = quote(str(args.get("user_id", "me")), safe="")
    return await _zoom_call(
        call,
        "GET",
        f"/v2/users/{uid}/meetings",
        params={
            "type": args.get("type", "scheduled"),
            "page_size": args.get("page_size", 30),
            "next_page_token": args.get("next_page_token"),
        },
    )


async def _zoom_get_meeting(call: McpCallContext, args: dict[str, Any]) -> Any:
    mid = quote(str(args["meeting_id"]), safe="")
    return await _zoom_call(call, "GET", f"/v2/meetings/{mid}")


async def _zoom_create_meeting(call: McpCallContext, args: dict[str, Any]) -> Any:
    uid = quote(str(args.get("user_id", "me")), safe="")
    body: dict[str, Any] = {
        "topic": args["topic"],
        "type": int(args.get("type", 2)),
        "duration": int(args.get("duration", 30)),
    }
    for key in ("start_time", "timezone", "agenda", "password", "settings"):
        if args.get(key) is not None:
            body[key] = args[key]
    return await _zoom_call(call, "POST", f"/v2/users/{uid}/meetings", json_body=body)


async def _zoom_list_recordings(call: McpCallContext, args: dict[str, Any]) -> Any:
    from_date = args.get("from") or args.get("from_date")
    to_date = args.get("to") or args.get("to_date")
    if not from_date and not to_date:
        anchor_day = call.ctx.world.anchor.date()
        from_date = (anchor_day - timedelta(days=29)).isoformat()
        to_date = anchor_day.isoformat()
    params = {
        "from": from_date,
        "to": to_date,
        "page_size": args.get("page_size", 30),
        "next_page_token": args.get("next_page_token"),
    }
    if args.get("user_id"):
        uid = quote(str(args["user_id"]), safe="")
        return await _zoom_call(call, "GET", f"/v2/users/{uid}/recordings", params=params)
    return await _zoom_call(call, "GET", "/v2/accounts/me/recordings", params=params)


async def _zoom_get_meeting_recordings(call: McpCallContext, args: dict[str, Any]) -> Any:
    key = _zoom_path_key(str(args["meeting_id"]))
    return await _zoom_call(
        call,
        "GET",
        f"/v2/meetings/{key}/recordings",
        params={"include_fields": args.get("include_fields")},
    )


async def _zoom_get_meeting_participants(call: McpCallContext, args: dict[str, Any]) -> Any:
    key = _zoom_path_key(str(args["meeting_id"]))
    return await _zoom_call(
        call,
        "GET",
        f"/v2/past_meetings/{key}/participants",
        params={"page_size": args.get("page_size", 30), "next_page_token": args.get("next_page_token")},
    )


async def _zoom_overview_resource(call: McpCallContext) -> str:
    users = await _zoom_list_users(call, {"page_size": 10})
    recordings = await _zoom_list_recordings(call, {"page_size": 10})
    return _json_text(
        {
            "total_users": users.get("total_records"),
            "sample_users": [
                {"id": u["id"], "email": u.get("email"), "dept": u.get("dept")}
                for u in users.get("users", [])[:10]
            ],
            "recent_recordings": [
                {
                    "id": m["id"],
                    "uuid": m.get("uuid"),
                    "topic": m.get("topic"),
                    "start_time": m.get("start_time"),
                }
                for m in recordings.get("meetings", [])[:10]
            ],
        }
    )


def _zoom_recap_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    meeting_id = args.get("meeting_id", "")
    return _prompt_message(
        f"Call get_meeting_participants and get_meeting_recordings for meeting_id '{meeting_id}', "
        "then summarize attendance, duration, and available recording/transcript artifacts."
    )


ZOOM_SPEC = McpServerSpec(
    provider="zoom",
    server_name="zoom-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom full-featured MCP server for the Zoom REST API v2.",
    instructions="Use Zoom tools to inspect Halcyon users, meetings, cloud recordings, and past participants.",
    tools=[
        McpTool(
            name="list_users",
            description="List Zoom users in the Halcyon account.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string"},
                    "page_size": {"type": "integer"},
                    "next_page_token": {"type": "string"},
                },
            },
            handler=_zoom_list_users,
        ),
        McpTool(
            name="list_meetings",
            description="List Zoom meetings for a user (default 'me').",
            input_schema={
                "type": "object",
                "properties": {
                    "user_id": {"type": "string"},
                    "type": {"type": "string"},
                    "page_size": {"type": "integer"},
                    "next_page_token": {"type": "string"},
                },
            },
            handler=_zoom_list_meetings,
        ),
        McpTool(
            name="get_meeting",
            description="Retrieve details for a Zoom meeting by numeric meeting ID.",
            input_schema={
                "type": "object",
                "properties": {"meeting_id": {"type": ["string", "integer"]}},
                "required": ["meeting_id"],
            },
            handler=_zoom_get_meeting,
        ),
        McpTool(
            name="create_meeting",
            description="Schedule a new Zoom meeting for a host.",
            input_schema={
                "type": "object",
                "properties": {
                    "user_id": {"type": "string"},
                    "topic": {"type": "string"},
                    "type": {"type": "integer"},
                    "start_time": {"type": "string"},
                    "duration": {"type": "integer"},
                    "timezone": {"type": "string"},
                    "agenda": {"type": "string"},
                    "password": {"type": "string"},
                    "settings": {"type": "object"},
                },
                "required": ["topic"],
            },
            handler=_zoom_create_meeting,
        ),
        McpTool(
            name="list_recordings",
            description="List cloud recordings for the account or a specific user.",
            input_schema={
                "type": "object",
                "properties": {
                    "user_id": {"type": "string"},
                    "from": {"type": "string", "description": "YYYY-MM-DD"},
                    "to": {"type": "string", "description": "YYYY-MM-DD"},
                    "page_size": {"type": "integer"},
                    "next_page_token": {"type": "string"},
                },
            },
            handler=_zoom_list_recordings,
        ),
        McpTool(
            name="get_meeting_recordings",
            description="Retrieve cloud recording files for a Zoom meeting ID or UUID.",
            input_schema={
                "type": "object",
                "properties": {
                    "meeting_id": {"type": ["string", "integer"]},
                    "include_fields": {"type": "string"},
                },
                "required": ["meeting_id"],
            },
            handler=_zoom_get_meeting_recordings,
        ),
        McpTool(
            name="get_meeting_participants",
            description="Retrieve participants for a past Zoom meeting ID or UUID.",
            input_schema={
                "type": "object",
                "properties": {
                    "meeting_id": {"type": ["string", "integer"]},
                    "page_size": {"type": "integer"},
                    "next_page_token": {"type": "string"},
                },
                "required": ["meeting_id"],
            },
            handler=_zoom_get_meeting_participants,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://zoom/users-and-recordings",
            name="Zoom users and recordings",
            description="Account user summary and recent cloud recordings.",
            mime_type="application/json",
            reader=_zoom_overview_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="zoom_meeting_recap",
            description="Compile attendance and recording summary for a Zoom meeting.",
            arguments=[
                McpPromptArgument(name="meeting_id", description="Zoom meeting ID or UUID", required=True),
            ],
            renderer=_zoom_recap_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 9. Webex (custom-full)
# ---------------------------------------------------------------------------


async def _webex_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        tok = await call.bearer_token(user=call.user, app_only=False, host="webexapis.com")
    else:
        tok = str(_creds(call).get("admin_token", "webex-admin-token"))
    return {"Authorization": f"Bearer {tok}"}


async def _webex_get_me(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET", "/v1/people/me", host="webexapis.com", headers=await _webex_headers(call)
    )


async def _webex_list_people(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/v1/people",
        host="webexapis.com",
        params={
            "email": args.get("email"),
            "displayName": args.get("displayName"),
            "id": args.get("id"),
            "max": args.get("max", 50),
        },
        headers=await _webex_headers(call),
    )


async def _webex_list_rooms(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/v1/rooms",
        host="webexapis.com",
        params={
            "type": args.get("type"),
            "teamId": args.get("teamId"),
            "max": args.get("max", 50),
        },
        headers=await _webex_headers(call),
    )


async def _webex_create_room(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"title": args["title"]}
    if args.get("teamId"):
        body["teamId"] = args["teamId"]
    if "isLocked" in args:
        body["isLocked"] = bool(args["isLocked"])
    return await call.api_json(
        "POST",
        "/v1/rooms",
        host="webexapis.com",
        json_body=body,
        headers=await _webex_headers(call),
    )


async def _webex_list_messages(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/v1/messages",
        host="webexapis.com",
        params={
            "roomId": args["roomId"],
            "parentId": args.get("parentId"),
            "before": args.get("before"),
            "beforeMessage": args.get("beforeMessage"),
            "max": args.get("max", 50),
        },
        headers=await _webex_headers(call),
    )


async def _webex_create_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    body = {
        k: args[k]
        for k in ("roomId", "toPersonId", "toPersonEmail", "text", "markdown", "parentId")
        if args.get(k) is not None
    }
    return await call.api_json(
        "POST",
        "/v1/messages",
        host="webexapis.com",
        json_body=body,
        headers=await _webex_headers(call),
    )


async def _webex_list_meetings(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        "/v1/meetings",
        host="webexapis.com",
        params={
            "meetingType": args.get("meetingType"),
            "state": args.get("state"),
            "from": args.get("from") or args.get("from_date"),
            "to": args.get("to") or args.get("to_date"),
            "hostEmail": args.get("hostEmail"),
            "meetingSeriesId": args.get("meetingSeriesId"),
            "max": args.get("max", 50),
        },
        headers=await _webex_headers(call),
    )


async def _webex_create_meeting(call: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "title": args["title"],
        "start": args["start"],
        "end": args["end"],
    }
    for key in ("agenda", "timezone", "password", "enabledAutoRecordMeeting", "invitees", "hostEmail"):
        if args.get(key) is not None:
            body[key] = args[key]
    return await call.api_json(
        "POST",
        "/v1/meetings",
        host="webexapis.com",
        json_body=body,
        headers=await _webex_headers(call),
    )


async def _webex_rooms_resource(call: McpCallContext) -> str:
    rooms = await _webex_list_rooms(call, {})
    return _json_text(rooms)


def _webex_room_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    room_id = args.get("roomId", "")
    return _prompt_message(
        f"Call list_messages(roomId='{room_id}') and summarize recent discussions, decisions, and next steps."
    )


WEBEX_SPEC = McpServerSpec(
    provider="webex",
    server_name="webex-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom full-featured MCP server for the Webex REST API v1.",
    instructions="Use Webex tools to interact with Halcyon directory people, rooms, messages, and meetings.",
    tools=[
        McpTool(
            name="get_me",
            description="Retrieve the authenticated Webex person's profile.",
            input_schema={"type": "object", "properties": {}},
            handler=_webex_get_me,
        ),
        McpTool(
            name="list_people",
            description="List or search people in the Webex directory.",
            input_schema={
                "type": "object",
                "properties": {
                    "email": {"type": "string"},
                    "displayName": {"type": "string"},
                    "id": {"type": "string"},
                    "max": {"type": "integer"},
                },
            },
            handler=_webex_list_people,
        ),
        McpTool(
            name="list_rooms",
            description="List Webex rooms the authenticated user belongs to.",
            input_schema={
                "type": "object",
                "properties": {
                    "type": {"type": "string", "description": "group or direct."},
                    "teamId": {"type": "string"},
                    "max": {"type": "integer"},
                },
            },
            handler=_webex_list_rooms,
        ),
        McpTool(
            name="create_room",
            description="Create a new Webex group room.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "teamId": {"type": "string"},
                    "isLocked": {"type": "boolean"},
                },
                "required": ["title"],
            },
            handler=_webex_create_room,
        ),
        McpTool(
            name="list_messages",
            description="List messages in a Webex room.",
            input_schema={
                "type": "object",
                "properties": {
                    "roomId": {"type": "string"},
                    "parentId": {"type": "string"},
                    "before": {"type": "string"},
                    "beforeMessage": {"type": "string"},
                    "max": {"type": "integer"},
                },
                "required": ["roomId"],
            },
            handler=_webex_list_messages,
        ),
        McpTool(
            name="create_message",
            description="Send a message to a Webex room or directly to a person.",
            input_schema={
                "type": "object",
                "properties": {
                    "roomId": {"type": "string"},
                    "toPersonId": {"type": "string"},
                    "toPersonEmail": {"type": "string"},
                    "text": {"type": "string"},
                    "markdown": {"type": "string"},
                    "parentId": {"type": "string"},
                },
            },
            handler=_webex_create_message,
        ),
        McpTool(
            name="list_meetings",
            description="List Webex meetings, series, or ended instances.",
            input_schema={
                "type": "object",
                "properties": {
                    "meetingType": {"type": "string"},
                    "state": {"type": "string"},
                    "from": {"type": "string"},
                    "to": {"type": "string"},
                    "hostEmail": {"type": "string"},
                    "meetingSeriesId": {"type": "string"},
                    "max": {"type": "integer"},
                },
            },
            handler=_webex_list_meetings,
        ),
        McpTool(
            name="create_meeting",
            description="Schedule a new Webex meeting.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "start": {"type": "string", "description": "ISO 8601 UTC start time."},
                    "end": {"type": "string", "description": "ISO 8601 UTC end time."},
                    "agenda": {"type": "string"},
                    "timezone": {"type": "string"},
                    "password": {"type": "string"},
                    "enabledAutoRecordMeeting": {"type": "boolean"},
                    "invitees": {"type": "array"},
                },
                "required": ["title", "start", "end"],
            },
            handler=_webex_create_meeting,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://webex/rooms",
            name="Webex rooms",
            description="Webex rooms visible to the authenticated user.",
            mime_type="application/json",
            reader=_webex_rooms_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="webex_room_summary",
            description="Summarize recent discussions and action items from a Webex room.",
            arguments=[
                McpPromptArgument(name="roomId", description="Webex room ID", required=True),
            ],
            renderer=_webex_room_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# 10. Meta — WhatsApp Business Cloud API + Messenger Platform (custom-full)
# ---------------------------------------------------------------------------

META_GRAPH_VERSION = "v21.0"


def _meta_wa_headers(call: McpCallContext) -> dict[str, str]:
    tok = str(_creds(call)["system_user_token"])
    return {"Authorization": f"Bearer {tok}"}


def _meta_page_headers(call: McpCallContext) -> dict[str, str]:
    tok = str(_creds(call)["page_access_token"])
    return {"Authorization": f"Bearer {tok}"}


async def _meta_whatsapp_send_text(call: McpCallContext, args: dict[str, Any]) -> Any:
    phone_id = quote(str(args.get("phone_number_id") or _creds(call)["phone_number_id"]), safe="")
    payload = {
        "messaging_product": "whatsapp",
        "to": args["to"],
        "type": "text",
        "text": {
            "body": args["body"],
            "preview_url": bool(args.get("preview_url", False)),
        },
    }
    return await call.api_json(
        "POST",
        f"/{META_GRAPH_VERSION}/{phone_id}/messages",
        host="graph.facebook.com",
        json_body=payload,
        headers=_meta_wa_headers(call),
    )


async def _meta_whatsapp_list_templates(call: McpCallContext, args: dict[str, Any]) -> Any:
    waba_id = quote(str(args.get("waba_id") or _creds(call)["waba_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/{META_GRAPH_VERSION}/{waba_id}/message_templates",
        host="graph.facebook.com",
        params={"limit": args.get("limit", 25)},
        headers=_meta_wa_headers(call),
    )


async def _meta_whatsapp_get_phone_numbers(call: McpCallContext, args: dict[str, Any]) -> Any:
    waba_id = quote(str(args.get("waba_id") or _creds(call)["waba_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/{META_GRAPH_VERSION}/{waba_id}/phone_numbers",
        host="graph.facebook.com",
        headers=_meta_wa_headers(call),
    )


async def _meta_messenger_send_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "recipient": {"id": str(args["recipient_id"])},
        "message": {"text": args["text"]},
        "messaging_type": args.get("messaging_type", "RESPONSE"),
    }
    if args.get("tag"):
        payload["tag"] = args["tag"]
    return await call.api_json(
        "POST",
        f"/{META_GRAPH_VERSION}/me/messages",
        host="graph.facebook.com",
        json_body=payload,
        headers=_meta_page_headers(call),
    )


async def _meta_messenger_get_conversations(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        f"/{META_GRAPH_VERSION}/me/conversations",
        host="graph.facebook.com",
        params={
            "platform": "messenger",
            "fields": args.get(
                "fields", "id,updated_time,participants,messages.limit(5){id,message,from,created_time}"
            ),
            "limit": args.get("limit", 25),
        },
        headers=_meta_page_headers(call),
    )


async def _meta_get_business_profile(call: McpCallContext, args: dict[str, Any]) -> Any:
    phone_id = quote(str(args.get("phone_number_id") or _creds(call)["phone_number_id"]), safe="")
    return await call.api_json(
        "GET",
        f"/{META_GRAPH_VERSION}/{phone_id}/whatsapp_business_profile",
        host="graph.facebook.com",
        params={"fields": args.get("fields")},
        headers=_meta_wa_headers(call),
    )


async def _meta_assets_resource(call: McpCallContext) -> str:
    phones = await _meta_whatsapp_get_phone_numbers(call, {})
    profile = await _meta_get_business_profile(call, {})
    templates = await _meta_whatsapp_list_templates(call, {})
    conversations = await _meta_messenger_get_conversations(call, {"limit": 10})
    return _json_text(
        {
            "whatsapp_phone_numbers": phones.get("data", []),
            "whatsapp_business_profile": profile.get("data", []),
            "whatsapp_templates": [
                {"name": t["name"], "status": t.get("status"), "language": t.get("language")}
                for t in templates.get("data", [])
            ],
            "messenger_conversations": [
                {"id": c["id"], "updated_time": c.get("updated_time")} for c in conversations.get("data", [])
            ],
        }
    )


def _meta_reply_prompt(_call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    channel = args.get("channel", "whatsapp")
    recipient = args.get("recipient", "")
    topic = args.get("topic", "client inquiry")
    return _prompt_message(
        f"Draft a concise, policy-compliant {channel} response to '{recipient}' regarding '{topic}', "
        "respecting Meta's 24-hour customer service window and approved templates when outside the window."
    )


META_SPEC = McpServerSpec(
    provider="meta",
    server_name="meta-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom full-featured MCP server for Meta Graph API v21.0 (WhatsApp Cloud API + Messenger).",
    instructions="Use Meta tools to inspect WhatsApp business assets/templates and send WhatsApp or Messenger messages.",
    tools=[
        McpTool(
            name="whatsapp_send_text",
            description="Send a WhatsApp Cloud API text message to a recipient within an open 24-hour window.",
            input_schema={
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient phone number or wa_id."},
                    "body": {"type": "string", "description": "Text message body."},
                    "preview_url": {"type": "boolean"},
                    "phone_number_id": {"type": "string"},
                },
                "required": ["to", "body"],
            },
            handler=_meta_whatsapp_send_text,
        ),
        McpTool(
            name="whatsapp_list_templates",
            description="List WhatsApp Business message templates.",
            input_schema={
                "type": "object",
                "properties": {
                    "waba_id": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            },
            handler=_meta_whatsapp_list_templates,
        ),
        McpTool(
            name="whatsapp_get_phone_numbers",
            description="List phone numbers registered on the WhatsApp Business Account.",
            input_schema={
                "type": "object",
                "properties": {
                    "waba_id": {"type": "string"},
                },
            },
            handler=_meta_whatsapp_get_phone_numbers,
        ),
        McpTool(
            name="messenger_send_message",
            description="Send a text message to a Messenger user by PSID.",
            input_schema={
                "type": "object",
                "properties": {
                    "recipient_id": {"type": "string", "description": "Page-scoped user ID (PSID)."},
                    "text": {"type": "string"},
                    "messaging_type": {"type": "string", "description": "RESPONSE, UPDATE, or MESSAGE_TAG."},
                    "tag": {"type": "string", "description": "Optional message tag for MESSAGE_TAG sends."},
                },
                "required": ["recipient_id", "text"],
            },
            handler=_meta_messenger_send_message,
        ),
        McpTool(
            name="messenger_get_conversations",
            description="List Messenger conversations for the Halcyon Facebook Page.",
            input_schema={
                "type": "object",
                "properties": {
                    "fields": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            },
            handler=_meta_messenger_get_conversations,
        ),
        McpTool(
            name="get_business_profile",
            description="Retrieve the WhatsApp Business profile for the configured phone number.",
            input_schema={
                "type": "object",
                "properties": {
                    "phone_number_id": {"type": "string"},
                    "fields": {"type": "string"},
                },
            },
            handler=_meta_get_business_profile,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://meta/messaging-assets",
            name="Meta messaging assets",
            description="WhatsApp phone numbers, business profile, templates, and Messenger threads.",
            mime_type="application/json",
            reader=_meta_assets_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="meta_customer_reply",
            description="Draft a policy-compliant WhatsApp or Messenger customer response.",
            arguments=[
                McpPromptArgument(name="channel", description="whatsapp or messenger", required=True),
                McpPromptArgument(name="recipient", description="Contact wa_id or PSID", required=True),
                McpPromptArgument(name="topic", description="Conversation topic", required=False),
            ],
            renderer=_meta_reply_prompt,
        ),
    ],
)


# ---------------------------------------------------------------------------
# Auto-discovered SPECS export
# ---------------------------------------------------------------------------

SPECS: dict[str, McpServerSpec] = {
    "slack": SLACK_SPEC,
    "notion": NOTION_SPEC,
    "atlassian": ATLASSIAN_SPEC,
    "asana": ASANA_SPEC,
    "twilio": TWILIO_SPEC,
    "trello": TRELLO_SPEC,
    "airtable": AIRTABLE_SPEC,
    "zoom": ZOOM_SPEC,
    "webex": WEBEX_SPEC,
    "meta": META_SPEC,
}
