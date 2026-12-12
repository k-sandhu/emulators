"""Native Python MCP 2025-03-26 server spec for Intercom REST API v2.11."""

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

_INTERCOM_HOST = "api.intercom.io"
_DEFAULT_TOKEN = "dG9rOmhhbGN5b246bG9jYWw="


def _json_text(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


async def _intercom_headers(call: McpCallContext) -> dict[str, str]:
    if call.user:
        token = await call.bearer_token(user=call.user, app_only=False, host=_INTERCOM_HOST)
    else:
        token = call.ctx.setting("TOKEN", _DEFAULT_TOKEN) or _DEFAULT_TOKEN
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Intercom-Version": "2.11",
    }


async def _intercom_call(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    headers = await _intercom_headers(call)
    return await call.api_json(
        method,
        path,
        host=_INTERCOM_HOST,
        params=params,
        json_body=json_body,
        headers=headers,
    )


async def _get_me(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _intercom_call(call, "GET", "/me")


async def _list_admins(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _intercom_call(call, "GET", "/admins")


async def _list_teams(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await _intercom_call(call, "GET", "/teams")


async def _list_contacts(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "per_page": args.get("per_page"),
        "starting_after": args.get("starting_after"),
    }
    return await _intercom_call(call, "GET", "/contacts", params=params)


async def _list_conversations(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "per_page": args.get("per_page"),
        "starting_after": args.get("starting_after"),
        "sort": args.get("sort"),
        "order": args.get("order"),
    }
    return await _intercom_call(call, "GET", "/conversations", params=params)


async def _get_conversation(call: McpCallContext, args: dict[str, Any]) -> Any:
    cid = quote(str(args["conversation_id"]), safe="")
    params = {"display_as": args.get("display_as")}
    return await _intercom_call(call, "GET", f"/conversations/{cid}", params=params)


async def _search_conversations(call: McpCallContext, args: dict[str, Any]) -> Any:
    query = args.get("query")
    if query is None:
        clauses: list[dict[str, Any]] = []
        if args.get("state"):
            clauses.append({"field": "state", "operator": "=", "value": str(args["state"])})
        if args.get("team_assignee_id") is not None:
            clauses.append(
                {"field": "team_assignee_id", "operator": "=", "value": str(args["team_assignee_id"])}
            )
        if args.get("updated_after") is not None:
            clauses.append({"field": "updated_at", "operator": ">", "value": int(args["updated_after"])})
        if len(clauses) == 1:
            query = clauses[0]
        elif len(clauses) > 1:
            query = {"operator": "AND", "value": clauses}

    payload: dict[str, Any] = {}
    if query is not None:
        payload["query"] = query
    pagination: dict[str, Any] = {}
    if args.get("per_page") is not None:
        pagination["per_page"] = int(args["per_page"])
    if args.get("starting_after"):
        pagination["starting_after"] = str(args["starting_after"])
    if pagination:
        payload["pagination"] = pagination
    if isinstance(args.get("sort"), dict):
        payload["sort"] = args["sort"]
    return await _intercom_call(call, "POST", "/conversations/search", json_body=payload)


async def _reply_conversation(call: McpCallContext, args: dict[str, Any]) -> Any:
    cid = quote(str(args["conversation_id"]), safe="")
    payload: dict[str, Any] = {
        "message_type": str(args.get("message_type") or "comment"),
        "type": str(args.get("type") or "admin"),
    }
    if args.get("body") is not None:
        payload["body"] = str(args["body"])
    if args.get("admin_id") is not None:
        payload["admin_id"] = str(args["admin_id"])
    if args.get("assignee_id") is not None:
        payload["assignee_id"] = args["assignee_id"]
    if args.get("team_assignee_id") is not None:
        payload["team_assignee_id"] = args["team_assignee_id"]
    return await _intercom_call(call, "POST", f"/conversations/{cid}/reply", json_body=payload)


async def _list_articles(call: McpCallContext, args: dict[str, Any]) -> Any:
    if args.get("phrase") or args.get("state"):
        params = {
            "phrase": args.get("phrase"),
            "state": args.get("state"),
            "per_page": args.get("per_page"),
            "starting_after": args.get("starting_after"),
        }
        return await _intercom_call(call, "GET", "/articles/search", params=params)
    params = {
        "per_page": args.get("per_page"),
        "starting_after": args.get("starting_after"),
    }
    return await _intercom_call(call, "GET", "/articles", params=params)


async def _list_tickets(call: McpCallContext, args: dict[str, Any]) -> Any:
    if args.get("query") or args.get("updated_after") is not None:
        query = args.get("query") or {
            "field": "updated_at",
            "operator": ">",
            "value": int(args["updated_after"]),
        }
        payload: dict[str, Any] = {"query": query}
        pagination: dict[str, Any] = {}
        if args.get("per_page") is not None:
            pagination["per_page"] = int(args["per_page"])
        if args.get("starting_after"):
            pagination["starting_after"] = str(args["starting_after"])
        if pagination:
            payload["pagination"] = pagination
        return await _intercom_call(call, "POST", "/tickets/search", json_body=payload)
    params = {
        "per_page": args.get("per_page"),
        "starting_after": args.get("starting_after"),
    }
    return await _intercom_call(call, "GET", "/tickets", params=params)


async def _inbox_summary_resource(call: McpCallContext) -> str:
    me = await _intercom_call(call, "GET", "/me")
    teams = await _intercom_call(call, "GET", "/teams")
    convs = await _intercom_call(call, "GET", "/conversations", params={"per_page": 50})
    tickets = await _intercom_call(call, "GET", "/tickets", params={"per_page": 50})
    articles = await _intercom_call(call, "GET", "/articles", params={"per_page": 50})
    open_convs = [c for c in convs.get("conversations", []) if c.get("state") == "open"]
    open_tickets = [t for t in tickets.get("tickets", []) if t.get("open")]
    published_articles = [a for a in articles.get("data", []) if a.get("state") == "published"]
    return _json_text(
        {
            "admin": {"id": me.get("id"), "name": me.get("name"), "email": me.get("email")},
            "team_count": len(teams.get("teams", [])),
            "teams": [{"id": t["id"], "name": t["name"]} for t in teams.get("teams", [])],
            "visible_conversations": convs.get("total_count", 0),
            "open_conversations": len(open_convs),
            "visible_tickets": tickets.get("total_count", 0),
            "open_tickets": len(open_tickets),
            "published_articles": len(published_articles),
        }
    )


async def _triage_prompt(call: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    cid = args.get("conversation_id", "")
    conv = await _get_conversation(call, {"conversation_id": cid, "display_as": "plaintext"})
    articles = await _intercom_call(call, "GET", "/articles", params={"per_page": 10})
    article_titles = [a.get("title") for a in articles.get("data", []) if a.get("state") == "published"]
    return _prompt_message(
        f"Triage Intercom conversation {cid} ('{conv.get('title')}').\n"
        f"State: {conv.get('state')}, Priority: {conv.get('priority')}, "
        f"Team Assignee: {conv.get('team_assignee_id')}.\n"
        f"Customer message: {(conv.get('source') or {}).get('body')}\n"
        f"Available Help Center articles: {', '.join(str(t) for t in article_titles[:6])}.\n"
        "Recommend an internal note for the team and a customer-facing reply."
    )


INTERCOM_SPEC = McpServerSpec(
    provider="intercom",
    server_name="intercom-emulator",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes="Custom full-coverage MCP server driving the emulated Intercom REST API v2.11.",
    instructions=(
        "Intercom Customer Messaging & Help Center MCP server. Uses Intercom REST API v2.11 "
        "with team inbox ACL scoping."
    ),
    tools=[
        McpTool(
            name="get_me",
            description="Return the authenticated Intercom admin profile and workspace metadata.",
            input_schema={"type": "object", "properties": {}},
            handler=_get_me,
        ),
        McpTool(
            name="list_admins",
            description="List Intercom workspace admins and team inbox agents.",
            input_schema={"type": "object", "properties": {}},
            handler=_list_admins,
        ),
        McpTool(
            name="list_teams",
            description="List Intercom inbox teams and their member admin IDs.",
            input_schema={"type": "object", "properties": {}},
            handler=_list_teams,
        ),
        McpTool(
            name="list_contacts",
            description="List Intercom contacts (users and leads) with cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "per_page": {"type": "integer", "description": "Page size (1-150)."},
                    "starting_after": {"type": "string", "description": "Pagination cursor."},
                },
            },
            handler=_list_contacts,
        ),
        McpTool(
            name="list_conversations",
            description="List Intercom conversations visible to the authenticated admin.",
            input_schema={
                "type": "object",
                "properties": {
                    "per_page": {"type": "integer", "description": "Page size (1-150)."},
                    "starting_after": {"type": "string", "description": "Pagination cursor."},
                    "sort": {"type": "string", "description": "Sort field (default updated_at)."},
                    "order": {"type": "string", "enum": ["ascending", "descending"]},
                },
            },
            handler=_list_conversations,
        ),
        McpTool(
            name="get_conversation",
            description="Fetch a single Intercom conversation including conversation parts and notes.",
            input_schema={
                "type": "object",
                "properties": {
                    "conversation_id": {"type": "string", "description": "Intercom conversation ID."},
                    "display_as": {
                        "type": "string",
                        "enum": ["plaintext"],
                        "description": "Optional display format ('plaintext' strips HTML).",
                    },
                },
                "required": ["conversation_id"],
            },
            handler=_get_conversation,
        ),
        McpTool(
            name="search_conversations",
            description=(
                "Search Intercom conversations using Intercom's query AST or convenience filters "
                "(state, team_assignee_id, updated_after)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "object", "description": "Intercom search query AST."},
                    "state": {"type": "string", "enum": ["open", "closed", "snoozed"]},
                    "team_assignee_id": {"type": "string", "description": "Filter by team ID."},
                    "updated_after": {
                        "type": "integer",
                        "description": "Unix epoch seconds lower bound for incremental updated_at sync.",
                    },
                    "per_page": {"type": "integer"},
                    "starting_after": {"type": "string"},
                    "sort": {"type": "object"},
                },
            },
            handler=_search_conversations,
        ),
        McpTool(
            name="reply_conversation",
            description="Reply to an Intercom conversation with a public comment, internal note, or state change.",
            input_schema={
                "type": "object",
                "properties": {
                    "conversation_id": {"type": "string", "description": "Intercom conversation ID."},
                    "body": {"type": "string", "description": "Message body (plain text or HTML)."},
                    "message_type": {
                        "type": "string",
                        "enum": ["comment", "note", "close", "open", "assignment", "snoozed"],
                        "description": "Reply type (default 'comment').",
                    },
                    "type": {"type": "string", "enum": ["admin", "user", "contact"]},
                    "admin_id": {"type": "string", "description": "Optional acting admin ID."},
                    "assignee_id": {"type": "string", "description": "Optional new admin assignee ID."},
                    "team_assignee_id": {"type": "string", "description": "Optional new team assignee ID."},
                },
                "required": ["conversation_id"],
            },
            handler=_reply_conversation,
        ),
        McpTool(
            name="list_articles",
            description="List or search Intercom Help Center articles.",
            input_schema={
                "type": "object",
                "properties": {
                    "phrase": {"type": "string", "description": "Optional search phrase."},
                    "state": {"type": "string", "enum": ["published", "draft", "all"]},
                    "per_page": {"type": "integer"},
                    "starting_after": {"type": "string"},
                },
            },
            handler=_list_articles,
        ),
        McpTool(
            name="list_tickets",
            description="List or search Intercom tickets visible to the authenticated admin.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "object", "description": "Optional Intercom ticket search query AST."},
                    "updated_after": {
                        "type": "integer",
                        "description": "Unix epoch seconds lower bound for incremental updated_at sync.",
                    },
                    "per_page": {"type": "integer"},
                    "starting_after": {"type": "string"},
                },
            },
            handler=_list_tickets,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://intercom/inbox-summary",
            name="Intercom workspace inbox summary",
            description="Summary of teams, visible open conversations, tickets, and published articles.",
            mime_type="application/json",
            reader=_inbox_summary_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="intercom_conversation_triage",
            description="Triage an Intercom conversation using customer context and Help Center articles.",
            arguments=[
                McpPromptArgument(
                    name="conversation_id",
                    description="Intercom conversation ID to triage",
                    required=True,
                ),
            ],
            renderer=_triage_prompt,
        ),
    ],
)

SPECS: dict[str, McpServerSpec] = {
    "intercom": INTERCOM_SPEC,
}
