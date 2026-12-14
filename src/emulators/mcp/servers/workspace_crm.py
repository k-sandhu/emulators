"""Native MCP servers for Workspace, CRM, Legal, EdTech, HR & Travel emulator providers.

Covers: ``microsoft``, ``google``, ``salesforce``, ``hubspot``, ``box``, ``dropbox``,
``clio``, ``canvas``, ``checkr``, and ``amadeus``.
"""

from __future__ import annotations

import base64
import json
from email.message import EmailMessage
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

SERVER_VERSION = "1.0.0"

_READ_ANNOTATIONS: dict[str, Any] = {"readOnlyHint": True, "idempotentHint": True}
_WRITE_ANNOTATIONS: dict[str, Any] = {"readOnlyHint": False, "destructiveHint": False}


def _json_text(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _schema(
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties or {}}
    if required:
        out["required"] = required
    return out


# ---------------------------------------------------------------------------
# 1. Microsoft (Microsoft Agent 365 / Microsoft Graph MCP — official-matched)
# ---------------------------------------------------------------------------

_MS_HOST = "graph.microsoft.com"
_MS_DEFAULT_USER = "p018"


def _ms_user(ctx: McpCallContext, args: dict[str, Any] | None = None) -> str:
    override = (args or {}).get("user")
    if isinstance(override, str) and override.strip():
        return override.strip()
    return ctx.user or _MS_DEFAULT_USER


async def _ms_get_me(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params = {"$select": args.get("select")}
    return await ctx.api_json(
        "GET",
        "/v1.0/me",
        host=_MS_HOST,
        params=params,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_list_users(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "$top": args.get("top"),
        "$filter": args.get("filter"),
        "$select": args.get("select"),
    }
    headers: dict[str, str] = {}
    if args.get("search"):
        params["$search"] = (
            f'"{args["search"]}"' if not str(args["search"]).startswith('"') else args["search"]
        )
        headers["ConsistencyLevel"] = "eventual"
    return await ctx.api_json(
        "GET",
        "/v1.0/users",
        host=_MS_HOST,
        params=params,
        headers=headers or None,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_list_mail_messages(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    folder = args.get("folder")
    path = f"/v1.0/me/mailFolders/{quote(str(folder), safe='')}/messages" if folder else "/v1.0/me/messages"
    params: dict[str, Any] = {
        "$top": args.get("top", 10),
        "$filter": args.get("filter"),
        "$select": args.get("select"),
    }
    if args.get("search"):
        q = str(args["search"])
        params["$search"] = q if q.startswith('"') else f'"{q}"'
    return await ctx.api_json(
        "GET",
        path,
        host=_MS_HOST,
        params=params,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_send_mail(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    to_list = args["to"] if isinstance(args["to"], list) else [args["to"]]
    message: dict[str, Any] = {
        "subject": args["subject"],
        "body": {
            "contentType": args.get("content_type", "Text"),
            "content": args["body"],
        },
        "toRecipients": [{"emailAddress": {"address": str(addr)}} for addr in to_list],
    }
    if args.get("cc"):
        cc_list = args["cc"] if isinstance(args["cc"], list) else [args["cc"]]
        message["ccRecipients"] = [{"emailAddress": {"address": str(addr)}} for addr in cc_list]
    if args.get("importance"):
        message["importance"] = args["importance"]
    payload = {
        "message": message,
        "saveToSentItems": bool(args.get("save_to_sent_items", True)),
    }
    result = await ctx.api_json(
        "POST",
        "/v1.0/me/sendMail",
        host=_MS_HOST,
        json_body=payload,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )
    return {
        "sent": True,
        "subject": args["subject"],
        "to": to_list,
        "response": result,
    }


async def _ms_list_calendar_events(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    start = args.get("start_date_time")
    end = args.get("end_date_time")
    if start and end:
        path = "/v1.0/me/calendarView"
        params: dict[str, Any] = {
            "startDateTime": start,
            "endDateTime": end,
            "$top": args.get("top", 25),
        }
    else:
        path = "/v1.0/me/events"
        params = {"$top": args.get("top", 25), "$filter": args.get("filter")}
    return await ctx.api_json(
        "GET",
        path,
        host=_MS_HOST,
        params=params,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_create_calendar_event(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    tz = args.get("time_zone", "UTC")
    body: dict[str, Any] = {
        "subject": args["subject"],
        "start": {"dateTime": args["start_date_time"], "timeZone": tz},
        "end": {"dateTime": args["end_date_time"], "timeZone": tz},
    }
    if args.get("body"):
        body["body"] = {"contentType": args.get("content_type", "Text"), "content": args["body"]}
    if args.get("location"):
        body["location"] = {"displayName": args["location"]}
    if args.get("attendees"):
        body["attendees"] = [
            {"emailAddress": {"address": str(addr)}, "type": "required"} for addr in args["attendees"]
        ]
    return await ctx.api_json(
        "POST",
        "/v1.0/me/events",
        host=_MS_HOST,
        json_body=body,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_list_drive_items(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    drive_id = args.get("drive_id")
    item_id = args.get("item_id")
    base = f"/v1.0/drives/{quote(str(drive_id), safe='')}" if drive_id else "/v1.0/me/drive"
    path = f"{base}/items/{quote(str(item_id), safe='')}/children" if item_id else f"{base}/root/children"
    return await ctx.api_json(
        "GET",
        path,
        host=_MS_HOST,
        params={"$top": args.get("top", 50)},
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_search_drive_items(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    drive_id = args.get("drive_id")
    base = f"/v1.0/drives/{quote(str(drive_id), safe='')}" if drive_id else "/v1.0/me/drive"
    escaped = str(args["query"]).replace("'", "''")
    path = f"{base}/root/search(q='{quote(escaped, safe='')}')"
    return await ctx.api_json(
        "GET",
        path,
        host=_MS_HOST,
        params={"$top": args.get("top", 25)},
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_list_teams(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/v1.0/me/joinedTeams",
        host=_MS_HOST,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_list_team_channels(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    team_id = quote(str(args["team_id"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/v1.0/teams/{team_id}/channels",
        host=_MS_HOST,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_send_channel_message(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    team_id = quote(str(args["team_id"]), safe="")
    channel_id = quote(str(args["channel_id"]), safe="")
    payload: dict[str, Any] = {
        "body": {
            "contentType": args.get("content_type", "text"),
            "content": args["content"],
        }
    }
    if args.get("subject"):
        payload["subject"] = args["subject"]
    return await ctx.api_json(
        "POST",
        f"/v1.0/teams/{team_id}/channels/{channel_id}/messages",
        host=_MS_HOST,
        json_body=payload,
        use_bearer=True,
        user=_ms_user(ctx, args),
        app_only=False,
    )


async def _ms_res_profile(ctx: McpCallContext) -> str:
    return _json_text(await _ms_get_me(ctx, {}))


async def _ms_res_org(ctx: McpCallContext) -> str:
    data = await ctx.api_json(
        "GET",
        "/v1.0/organization",
        host=_MS_HOST,
        use_bearer=True,
        user=_ms_user(ctx),
        app_only=False,
    )
    return _json_text(data)


def _ms_prompt_triage(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    focus = args.get("topic", "client deliverables and urgent meetings")
    return _prompt_message(
        f"Use get_me, list_mail_messages, and list_calendar_events to triage the mailbox and "
        f"upcoming schedule with focus on: {focus}. Summarize priority action items and draft "
        f"any follow-ups before calling send_mail or send_channel_message."
    )


MICROSOFT_SPEC = McpServerSpec(
    provider="microsoft",
    server_name="microsoft-graph-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference="Microsoft Agent 365 / Microsoft Graph MCP (Mail, Calendar, OneDrive, Teams, Directory)",
    official_notes=(
        "Matches Microsoft Graph MCP tool surface across Entra Directory, Outlook Mail & Calendar, "
        "OneDrive, and Microsoft Teams using delegated Graph v1.0 endpoints."
    ),
    instructions=(
        "Drive Microsoft Graph v1.0 for Halcyon Advisory Group. Defaults to delegated user p018 "
        "(Maya Chen) unless x-emulator-user header or per-tool user is supplied."
    ),
    tools=[
        McpTool(
            name="get_me",
            description="Get the signed-in Microsoft 365 user's profile from Microsoft Graph (/v1.0/me).",
            input_schema=_schema(
                {
                    "select": {"type": "string", "description": "Comma-separated OData $select properties."},
                    "user": {
                        "type": "string",
                        "description": "Optional delegated user override (id or UPN).",
                    },
                }
            ),
            handler=_ms_get_me,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_users",
            description="List Microsoft Entra ID directory users (/v1.0/users).",
            input_schema=_schema(
                {
                    "top": {"type": "integer", "description": "Maximum number of users to return."},
                    "filter": {"type": "string", "description": "OData $filter expression."},
                    "search": {
                        "type": "string",
                        "description": "OData $search query (sets ConsistencyLevel).",
                    },
                    "select": {"type": "string", "description": "Comma-separated OData $select fields."},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                }
            ),
            handler=_ms_list_users,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_mail_messages",
            description="List Outlook mail messages from the mailbox or a well-known folder.",
            input_schema=_schema(
                {
                    "folder": {
                        "type": "string",
                        "description": "Optional folder id or well-known name (e.g., Inbox, SentItems).",
                    },
                    "top": {"type": "integer", "description": "Max messages to return (default 10)."},
                    "search": {"type": "string", "description": "Optional KQL search string."},
                    "filter": {"type": "string", "description": "Optional OData $filter."},
                    "select": {"type": "string", "description": "Optional OData $select."},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                }
            ),
            handler=_ms_list_mail_messages,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="send_mail",
            description="Send an Outlook email via POST /v1.0/me/sendMail.",
            input_schema=_schema(
                {
                    "to": {
                        "description": "Recipient email address or list of recipient email addresses.",
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "subject": {"type": "string", "description": "Email subject line."},
                    "body": {"type": "string", "description": "Email body content."},
                    "content_type": {"type": "string", "enum": ["Text", "HTML"], "default": "Text"},
                    "cc": {
                        "description": "Optional CC email address or list of addresses.",
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "importance": {"type": "string", "enum": ["low", "normal", "high"]},
                    "save_to_sent_items": {"type": "boolean", "default": True},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                },
                required=["to", "subject", "body"],
            ),
            handler=_ms_send_mail,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_calendar_events",
            description="List Outlook calendar events or query calendarView over a date range.",
            input_schema=_schema(
                {
                    "start_date_time": {
                        "type": "string",
                        "description": "ISO-8601 start bound (uses /me/calendarView when paired with end).",
                    },
                    "end_date_time": {"type": "string", "description": "ISO-8601 end bound."},
                    "top": {"type": "integer", "description": "Maximum events to return (default 25)."},
                    "filter": {
                        "type": "string",
                        "description": "Optional OData $filter (when not calendarView).",
                    },
                    "user": {"type": "string", "description": "Optional delegated user override."},
                }
            ),
            handler=_ms_list_calendar_events,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_calendar_event",
            description="Create a new Outlook calendar event via POST /v1.0/me/events.",
            input_schema=_schema(
                {
                    "subject": {"type": "string", "description": "Event title."},
                    "start_date_time": {
                        "type": "string",
                        "description": "Start timestamp (e.g., 2026-10-20T14:00:00).",
                    },
                    "end_date_time": {
                        "type": "string",
                        "description": "End timestamp (e.g., 2026-10-20T15:00:00).",
                    },
                    "time_zone": {"type": "string", "default": "UTC"},
                    "body": {"type": "string", "description": "Optional description body."},
                    "location": {"type": "string", "description": "Optional location display name."},
                    "attendees": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional attendee email addresses.",
                    },
                    "user": {"type": "string", "description": "Optional delegated user override."},
                },
                required=["subject", "start_date_time", "end_date_time"],
            ),
            handler=_ms_create_calendar_event,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_drive_items",
            description="List children in OneDrive root or a specific folder/drive.",
            input_schema=_schema(
                {
                    "drive_id": {
                        "type": "string",
                        "description": "Optional drive ID; defaults to /me/drive.",
                    },
                    "item_id": {
                        "type": "string",
                        "description": "Optional folder item ID; defaults to root.",
                    },
                    "top": {"type": "integer", "description": "Maximum items to return (default 50)."},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                }
            ),
            handler=_ms_list_drive_items,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="search_drive_items",
            description="Search OneDrive or SharePoint drive items by name, description, or text.",
            input_schema=_schema(
                {
                    "query": {"type": "string", "description": "Search query text."},
                    "drive_id": {
                        "type": "string",
                        "description": "Optional drive ID; defaults to /me/drive.",
                    },
                    "top": {"type": "integer", "description": "Maximum items to return (default 25)."},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                },
                required=["query"],
            ),
            handler=_ms_search_drive_items,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_teams",
            description="List Microsoft Teams joined by the signed-in user (/v1.0/me/joinedTeams).",
            input_schema=_schema(
                {"user": {"type": "string", "description": "Optional delegated user override."}}
            ),
            handler=_ms_list_teams,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_team_channels",
            description="List channels in a Microsoft Team (/v1.0/teams/{team_id}/channels).",
            input_schema=_schema(
                {
                    "team_id": {"type": "string", "description": "Microsoft Team ID."},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                },
                required=["team_id"],
            ),
            handler=_ms_list_team_channels,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="send_channel_message",
            description="Post a message to a Microsoft Teams channel.",
            input_schema=_schema(
                {
                    "team_id": {"type": "string", "description": "Microsoft Team ID."},
                    "channel_id": {"type": "string", "description": "Channel ID inside the Team."},
                    "content": {"type": "string", "description": "Message body content."},
                    "subject": {"type": "string", "description": "Optional thread subject."},
                    "content_type": {"type": "string", "enum": ["text", "html"], "default": "text"},
                    "user": {"type": "string", "description": "Optional delegated user override."},
                },
                required=["team_id", "channel_id", "content"],
            ),
            handler=_ms_send_channel_message,
            annotations=_WRITE_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="microsoft://me/profile",
            name="Microsoft Graph current user profile",
            description="Profile of the active delegated Microsoft 365 user.",
            reader=_ms_res_profile,
        ),
        McpResource(
            uri="microsoft://directory/organization",
            name="Microsoft Entra organization metadata",
            description="Tenant and verified domain information for Halcyon Advisory Group.",
            reader=_ms_res_org,
        ),
    ],
    prompts=[
        McpPrompt(
            name="triage_inbox",
            description="Triage unread Outlook emails and upcoming calendar events for priority follow-ups.",
            arguments=[
                McpPromptArgument(
                    name="topic",
                    description="Optional focus area or client name.",
                    required=False,
                )
            ],
            renderer=_ms_prompt_triage,
        )
    ],
)


# ---------------------------------------------------------------------------
# 2. Google (Google Workspace MCP — official-matched)
# ---------------------------------------------------------------------------

_GOOGLE_DRIVE_HOST = "www.googleapis.com"
_GOOGLE_GMAIL_HOST = "gmail.googleapis.com"
_GOOGLE_ADMIN_HOST = "admin.googleapis.com"
_GOOGLE_DEFAULT_USER = "p018"


def _google_user(ctx: McpCallContext, args: dict[str, Any] | None = None) -> str:
    override = (args or {}).get("user")
    if isinstance(override, str) and override.strip():
        return override.strip()
    return ctx.user or _GOOGLE_DEFAULT_USER


async def _google_drive_list_files(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "pageSize": args.get("page_size", 25),
        "q": args.get("q"),
        "orderBy": args.get("order_by"),
        "fields": args.get("fields"),
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    return await ctx.api_json(
        "GET",
        "/drive/v3/files",
        host=_GOOGLE_DRIVE_HOST,
        params=params,
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_drive_search_files(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    raw = str(args["query"]).strip()
    if any(tok in raw for tok in (" contains ", " = ", " != ", " in parents", "trashed")):
        q = raw
    else:
        escaped = raw.replace("\\", "\\\\").replace("'", "\\'")
        q = f"(name contains '{escaped}' or fullText contains '{escaped}') and trashed = false"
    return await ctx.api_json(
        "GET",
        "/drive/v3/files",
        host=_GOOGLE_DRIVE_HOST,
        params={
            "q": q,
            "pageSize": args.get("page_size", 25),
            "pageToken": args.get("pageToken"),
            "orderBy": args.get("orderBy"),
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        },
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_drive_get_file_metadata(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    file_id = quote(str(args["file_id"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/drive/v3/files/{file_id}",
        host=_GOOGLE_DRIVE_HOST,
        params={"supportsAllDrives": "true", "fields": args.get("fields")},
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_gmail_list_messages(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    user_id = quote(str(args.get("user_id", "me")), safe="")
    params: dict[str, Any] = {
        "q": args.get("q"),
        "maxResults": args.get("max_results", 20),
        "includeSpamTrash": "true" if args.get("include_spam_trash") else None,
    }
    if args.get("label_ids"):
        params["labelIds"] = args["label_ids"]
    return await ctx.api_json(
        "GET",
        f"/gmail/v1/users/{user_id}/messages",
        host=_GOOGLE_GMAIL_HOST,
        params=params,
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_gmail_get_message(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    user_id = quote(str(args.get("user_id", "me")), safe="")
    message_id = quote(str(args["message_id"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/gmail/v1/users/{user_id}/messages/{message_id}",
        host=_GOOGLE_GMAIL_HOST,
        params={"format": args.get("format", "full")},
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_gmail_send_message(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    user_id = quote(str(args.get("user_id", "me")), safe="")
    raw_b64 = args.get("raw")
    if not raw_b64:
        msg = EmailMessage()
        to_val = ", ".join(args["to"]) if isinstance(args["to"], list) else str(args["to"])
        msg["To"] = to_val
        msg["Subject"] = str(args["subject"])
        if args.get("cc"):
            cc_val = ", ".join(args["cc"]) if isinstance(args["cc"], list) else str(args["cc"])
            msg["Cc"] = cc_val
        if args.get("in_reply_to"):
            msg["In-Reply-To"] = str(args["in_reply_to"])
        msg.set_content(str(args["body"]))
        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    payload: dict[str, Any] = {"raw": raw_b64}
    if args.get("thread_id"):
        payload["threadId"] = args["thread_id"]
    return await ctx.api_json(
        "POST",
        f"/gmail/v1/users/{user_id}/messages/send",
        host=_GOOGLE_GMAIL_HOST,
        json_body=payload,
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_calendar_list_events(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    cal_id = quote(str(args.get("calendar_id", "primary")), safe="")
    params: dict[str, Any] = {
        "timeMin": args.get("time_min"),
        "timeMax": args.get("time_max"),
        "q": args.get("q"),
        "maxResults": args.get("max_results", 25),
        "singleEvents": "true" if args.get("single_events") else None,
        "orderBy": args.get("order_by"),
    }
    return await ctx.api_json(
        "GET",
        f"/calendar/v3/calendars/{cal_id}/events",
        host=_GOOGLE_DRIVE_HOST,
        params=params,
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_calendar_create_event(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    cal_id = quote(str(args.get("calendar_id", "primary")), safe="")
    tz = args.get("time_zone", "UTC")
    body: dict[str, Any] = {
        "summary": args["summary"],
        "start": {"dateTime": args["start_date_time"], "timeZone": tz},
        "end": {"dateTime": args["end_date_time"], "timeZone": tz},
    }
    if args.get("description"):
        body["description"] = args["description"]
    if args.get("location"):
        body["location"] = args["location"]
    if args.get("attendees"):
        body["attendees"] = [{"email": str(addr)} for addr in args["attendees"]]
    return await ctx.api_json(
        "POST",
        f"/calendar/v3/calendars/{cal_id}/events",
        host=_GOOGLE_DRIVE_HOST,
        json_body=body,
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_directory_list_users(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "maxResults": args.get("max_results", 50),
        "query": args.get("query"),
        "viewType": args.get("view_type", "domain_public"),
    }
    if args.get("domain"):
        params["domain"] = args["domain"]
    else:
        params["customer"] = args.get("customer", "my_customer")
    return await ctx.api_json(
        "GET",
        "/admin/directory/v1/users",
        host=_GOOGLE_ADMIN_HOST,
        params=params,
        use_bearer=True,
        user=_google_user(ctx, args),
        app_only=False,
    )


async def _google_res_gmail_profile(ctx: McpCallContext) -> str:
    data = await ctx.api_json(
        "GET",
        "/gmail/v1/users/me/profile",
        host=_GOOGLE_GMAIL_HOST,
        use_bearer=True,
        user=_google_user(ctx),
        app_only=False,
    )
    return _json_text(data)


async def _google_res_drive_about(ctx: McpCallContext) -> str:
    data = await ctx.api_json(
        "GET",
        "/drive/v3/about",
        host=_GOOGLE_DRIVE_HOST,
        params={"fields": "user,storageQuota"},
        use_bearer=True,
        user=_google_user(ctx),
        app_only=False,
    )
    return _json_text(data)


def _google_prompt_briefing(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    client_name = args.get("client", "key accounts")
    return _prompt_message(
        f"Prepare a Google Workspace daily briefing for {client_name}. Call gmail_list_messages, "
        f"calendar_list_events, and drive_search_files to gather recent correspondence, upcoming "
        f"meetings, and related documents."
    )


GOOGLE_SPEC = McpServerSpec(
    provider="google",
    server_name="google-workspace-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference="Google Workspace MCP (Drive, Gmail, Calendar, Docs, Directory)",
    official_notes=(
        "Matches Google Workspace MCP tools across Drive v3, Gmail v1, Calendar v3, and Admin "
        "Directory v1 using delegated OAuth tokens."
    ),
    instructions=(
        "Drive Google Workspace APIs (Drive, Gmail, Calendar, Admin Directory). Defaults to user "
        "p018 (Maya Chen) unless x-emulator-user header or per-tool user is provided."
    ),
    tools=[
        McpTool(
            name="drive_list_files",
            description="List files in Google Drive (including shared drives).",
            input_schema=_schema(
                {
                    "q": {"type": "string", "description": "Optional Drive v3 query string."},
                    "page_size": {"type": "integer", "default": 25},
                    "order_by": {"type": "string"},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                }
            ),
            handler=_google_drive_list_files,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="drive_search_files",
            description="Search Google Drive files by keyword or Drive query syntax.",
            input_schema=_schema(
                {
                    "query": {"type": "string", "description": "Search keyword or Drive q expression."},
                    "page_size": {"type": "integer", "default": 25},
                    "user": {"type": "string"},
                },
                required=["query"],
            ),
            handler=_google_drive_search_files,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="drive_get_file_metadata",
            description="Retrieve metadata for a Google Drive file by ID.",
            input_schema=_schema(
                {
                    "file_id": {"type": "string", "description": "Google Drive file ID."},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                },
                required=["file_id"],
            ),
            handler=_google_drive_get_file_metadata,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="gmail_list_messages",
            description="List or search Gmail messages for the signed-in user.",
            input_schema=_schema(
                {
                    "q": {"type": "string", "description": "Gmail search query (e.g., from:, subject:)."},
                    "max_results": {"type": "integer", "default": 20},
                    "label_ids": {"type": "array", "items": {"type": "string"}},
                    "include_spam_trash": {"type": "boolean", "default": False},
                    "user_id": {"type": "string", "default": "me"},
                    "user": {"type": "string"},
                }
            ),
            handler=_google_gmail_list_messages,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="gmail_get_message",
            description="Fetch a single Gmail message by ID.",
            input_schema=_schema(
                {
                    "message_id": {"type": "string", "description": "Gmail message ID."},
                    "format": {
                        "type": "string",
                        "enum": ["full", "metadata", "minimal", "raw"],
                        "default": "full",
                    },
                    "user_id": {"type": "string", "default": "me"},
                    "user": {"type": "string"},
                },
                required=["message_id"],
            ),
            handler=_google_gmail_get_message,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="gmail_send_message",
            description="Send an email through Gmail (/gmail/v1/users/me/messages/send).",
            input_schema=_schema(
                {
                    "to": {
                        "description": "Recipient email or list of recipient emails.",
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "subject": {"type": "string", "description": "Email subject."},
                    "body": {"type": "string", "description": "Plain-text email body."},
                    "cc": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "thread_id": {"type": "string"},
                    "in_reply_to": {"type": "string"},
                    "raw": {"type": "string", "description": "Optional pre-encoded base64url RFC 2822 MIME."},
                    "user_id": {"type": "string", "default": "me"},
                    "user": {"type": "string"},
                },
                required=["to", "subject", "body"],
            ),
            handler=_google_gmail_send_message,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="calendar_list_events",
            description="List events from a Google Calendar (defaults to primary).",
            input_schema=_schema(
                {
                    "calendar_id": {"type": "string", "default": "primary"},
                    "time_min": {"type": "string", "description": "RFC3339 lower bound."},
                    "time_max": {"type": "string", "description": "RFC3339 upper bound."},
                    "q": {"type": "string", "description": "Free-text search term."},
                    "max_results": {"type": "integer", "default": 25},
                    "single_events": {"type": "boolean"},
                    "order_by": {"type": "string", "enum": ["startTime", "updated"]},
                    "user": {"type": "string"},
                }
            ),
            handler=_google_calendar_list_events,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="calendar_create_event",
            description="Create a new Google Calendar event.",
            input_schema=_schema(
                {
                    "summary": {"type": "string", "description": "Event title."},
                    "start_date_time": {"type": "string", "description": "RFC3339 start timestamp."},
                    "end_date_time": {"type": "string", "description": "RFC3339 end timestamp."},
                    "time_zone": {"type": "string", "default": "UTC"},
                    "description": {"type": "string"},
                    "location": {"type": "string"},
                    "attendees": {"type": "array", "items": {"type": "string"}},
                    "calendar_id": {"type": "string", "default": "primary"},
                    "user": {"type": "string"},
                },
                required=["summary", "start_date_time", "end_date_time"],
            ),
            handler=_google_calendar_create_event,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="directory_list_users",
            description="List Google Workspace Directory users (/admin/directory/v1/users).",
            input_schema=_schema(
                {
                    "query": {"type": "string", "description": "Directory search query (e.g., name:Maya)."},
                    "max_results": {"type": "integer", "default": 50},
                    "domain": {"type": "string"},
                    "customer": {"type": "string", "default": "my_customer"},
                    "view_type": {
                        "type": "string",
                        "enum": ["domain_public", "admin_view"],
                        "default": "domain_public",
                    },
                    "user": {"type": "string"},
                }
            ),
            handler=_google_directory_list_users,
            annotations=_READ_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="google://gmail/profile",
            name="Gmail mailbox profile",
            description="Email address, message/thread counts, and historyId for the active user.",
            reader=_google_res_gmail_profile,
        ),
        McpResource(
            uri="google://drive/about",
            name="Google Drive about metadata",
            description="Drive user identity and storage quota summary.",
            reader=_google_res_drive_about,
        ),
    ],
    prompts=[
        McpPrompt(
            name="workspace_daily_briefing",
            description="Compile a daily briefing from Gmail, Google Calendar, and Drive.",
            arguments=[
                McpPromptArgument(
                    name="client",
                    description="Client or engagement to emphasize.",
                    required=False,
                )
            ],
            renderer=_google_prompt_briefing,
        )
    ],
)


# ---------------------------------------------------------------------------
# 3. Salesforce (Salesforce Hosted MCP / CRM MCP — official-matched)
# ---------------------------------------------------------------------------

_SF_HOST = "halcyonadvisory.my.salesforce.com"
_SF_API_VERSION = "v62.0"


def _sf_ver(args: dict[str, Any]) -> str:
    raw = str(args.get("api_version") or _SF_API_VERSION).strip()
    return raw if raw.startswith("v") else f"v{raw}"


async def _sf_soql_query(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    endpoint = "queryAll" if args.get("include_deleted") else "query"
    return await ctx.api_json(
        "GET",
        f"/services/data/{_sf_ver(args)}/{endpoint}",
        host=_SF_HOST,
        params={"q": args["query"]},
        use_bearer=True,
    )


async def _sf_sosl_search(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        f"/services/data/{_sf_ver(args)}/search",
        host=_SF_HOST,
        params={"q": args["search"]},
        use_bearer=True,
    )


async def _sf_get_sobject(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    sobject = quote(str(args["sobject"]), safe="")
    rec_id = quote(str(args["record_id"]), safe="")
    fields = args.get("fields")
    fields_param = ",".join(fields) if isinstance(fields, list) else fields
    return await ctx.api_json(
        "GET",
        f"/services/data/{_sf_ver(args)}/sobjects/{sobject}/{rec_id}",
        host=_SF_HOST,
        params={"fields": fields_param},
        use_bearer=True,
    )


async def _sf_create_sobject(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    sobject = quote(str(args["sobject"]), safe="")
    return await ctx.api_json(
        "POST",
        f"/services/data/{_sf_ver(args)}/sobjects/{sobject}",
        host=_SF_HOST,
        json_body=args["fields"],
        use_bearer=True,
    )


async def _sf_update_sobject(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    sobject = quote(str(args["sobject"]), safe="")
    rec_id = quote(str(args["record_id"]), safe="")
    result = await ctx.api_json(
        "PATCH",
        f"/services/data/{_sf_ver(args)}/sobjects/{sobject}/{rec_id}",
        host=_SF_HOST,
        json_body=args["fields"],
        use_bearer=True,
    )
    return {"ok": True, "sobject": args["sobject"], "id": args["record_id"], "response": result}


async def _sf_describe_sobject(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    sobject = quote(str(args["sobject"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/services/data/{_sf_ver(args)}/sobjects/{sobject}/describe",
        host=_SF_HOST,
        use_bearer=True,
    )


async def _sf_list_sobjects(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        f"/services/data/{_sf_ver(args)}/sobjects",
        host=_SF_HOST,
        use_bearer=True,
    )


async def _sf_res_limits(ctx: McpCallContext) -> str:
    data = await ctx.api_json(
        "GET",
        f"/services/data/{_SF_API_VERSION}/limits",
        host=_SF_HOST,
        use_bearer=True,
    )
    return _json_text(data)


async def _sf_res_sobjects(ctx: McpCallContext) -> str:
    data = await _sf_list_sobjects(ctx, {})
    names = [s.get("name") for s in data.get("sobjects", [])]
    return _json_text({"count": len(names), "sobjects": names})


def _sf_prompt_pipeline(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    stage = args.get("stage", "all open stages")
    return _prompt_message(
        f"Run soql_query against Opportunity (stage filter: {stage}) and Account to review "
        f"pipeline health, expected revenue, and close dates. Use describe_sobject if you need "
        f"custom fields such as Engagement__c."
    )


SALESFORCE_SPEC = McpServerSpec(
    provider="salesforce",
    server_name="salesforce-crm-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference="Salesforce Hosted MCP / CRM MCP (SOQL, SOSL, SObjects)",
    official_notes=(
        "Matches Salesforce CRM MCP core capabilities (SOQL, SOSL, sObject CRUD, describe, and "
        "describeGlobal) over REST API v62.0 with full role-hierarchy sharing enforcement."
    ),
    instructions=(
        "Query and mutate Salesforce CRM records (Account, Contact, Opportunity, Lead, Case, "
        "Engagement__c, Task, Event). Defaults to integration user unless x-emulator-user is set."
    ),
    tools=[
        McpTool(
            name="soql_query",
            description="Execute a SOQL query against Salesforce REST API (/query or /queryAll).",
            input_schema=_schema(
                {
                    "query": {"type": "string", "description": "SOQL query string."},
                    "include_deleted": {"type": "boolean", "default": False},
                    "api_version": {"type": "string", "default": _SF_API_VERSION},
                },
                required=["query"],
            ),
            handler=_sf_soql_query,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="sosl_search",
            description="Execute a SOSL full-text search across Salesforce sObjects (/search).",
            input_schema=_schema(
                {
                    "search": {
                        "type": "string",
                        "description": "SOSL expression, e.g., FIND {Northwind} IN ALL FIELDS RETURNING Account(Id, Name).",
                    },
                    "api_version": {"type": "string", "default": _SF_API_VERSION},
                },
                required=["search"],
            ),
            handler=_sf_sosl_search,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="get_sobject",
            description="Retrieve a single Salesforce sObject record by type and ID.",
            input_schema=_schema(
                {
                    "sobject": {"type": "string", "description": "sObject API name (e.g., Account)."},
                    "record_id": {"type": "string", "description": "15- or 18-character Salesforce ID."},
                    "fields": {
                        "description": "Optional list or comma-separated string of fields to retrieve.",
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "api_version": {"type": "string", "default": _SF_API_VERSION},
                },
                required=["sobject", "record_id"],
            ),
            handler=_sf_get_sobject,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_sobject",
            description="Create a new Salesforce sObject record (POST /sobjects/{sobject}).",
            input_schema=_schema(
                {
                    "sobject": {"type": "string", "description": "sObject API name (e.g., Account, Case)."},
                    "fields": {"type": "object", "description": "Field values for the new record."},
                    "api_version": {"type": "string", "default": _SF_API_VERSION},
                },
                required=["sobject", "fields"],
            ),
            handler=_sf_create_sobject,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="update_sobject",
            description="Update fields on an existing Salesforce sObject record (PATCH /sobjects/{sobject}/{id}).",
            input_schema=_schema(
                {
                    "sobject": {"type": "string", "description": "sObject API name."},
                    "record_id": {"type": "string", "description": "Salesforce record ID."},
                    "fields": {"type": "object", "description": "Fields to update."},
                    "api_version": {"type": "string", "default": _SF_API_VERSION},
                },
                required=["sobject", "record_id", "fields"],
            ),
            handler=_sf_update_sobject,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="describe_sobject",
            description="Describe metadata and fields for a Salesforce sObject.",
            input_schema=_schema(
                {
                    "sobject": {"type": "string", "description": "sObject API name."},
                    "api_version": {"type": "string", "default": _SF_API_VERSION},
                },
                required=["sobject"],
            ),
            handler=_sf_describe_sobject,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_sobjects",
            description="List all available Salesforce sObjects (describeGlobal).",
            input_schema=_schema({"api_version": {"type": "string", "default": _SF_API_VERSION}}),
            handler=_sf_list_sobjects,
            annotations=_READ_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="salesforce://org/limits",
            name="Salesforce org API limits",
            description="DailyApiRequests and org limit telemetry for Halcyon's Salesforce org.",
            reader=_sf_res_limits,
        ),
        McpResource(
            uri="salesforce://org/sobjects",
            name="Salesforce sObject catalog",
            description="List of all standard and custom sObjects in the org.",
            reader=_sf_res_sobjects,
        ),
    ],
    prompts=[
        McpPrompt(
            name="pipeline_review",
            description="Review Salesforce opportunities and accounts via SOQL.",
            arguments=[
                McpPromptArgument(
                    name="stage",
                    description="Optional Opportunity StageName filter.",
                    required=False,
                )
            ],
            renderer=_sf_prompt_pipeline,
        )
    ],
)


# ---------------------------------------------------------------------------
# 4. HubSpot (HubSpot CRM MCP — official-matched)
# ---------------------------------------------------------------------------

_HS_HOST = "api.hubapi.com"


def _csv_param(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        return ",".join(str(v) for v in value)
    return str(value)


async def _hs_list_objects(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    obj_type = quote(str(args["object_type"]), safe="")
    params: dict[str, Any] = {
        "limit": args.get("limit", 20),
        "after": args.get("after"),
        "properties": _csv_param(args.get("properties")),
        "associations": _csv_param(args.get("associations")),
        "archived": "true" if args.get("archived") else None,
    }
    return await ctx.api_json(
        "GET",
        f"/crm/v3/objects/{obj_type}",
        host=_HS_HOST,
        params=params,
        use_bearer=True,
    )


async def _hs_search_objects(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    obj_type = quote(str(args["object_type"]), safe="")
    body: dict[str, Any] = {"limit": args.get("limit", 20)}
    for src, dst in (
        ("query", "query"),
        ("filter_groups", "filterGroups"),
        ("sorts", "sorts"),
        ("properties", "properties"),
        ("after", "after"),
    ):
        if args.get(src) is not None:
            body[dst] = args[src]
    return await ctx.api_json(
        "POST",
        f"/crm/v3/objects/{obj_type}/search",
        host=_HS_HOST,
        json_body=body,
        use_bearer=True,
    )


async def _hs_get_object(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    obj_type = quote(str(args["object_type"]), safe="")
    obj_id = quote(str(args["object_id"]), safe="")
    params: dict[str, Any] = {
        "properties": _csv_param(args.get("properties")),
        "associations": _csv_param(args.get("associations")),
        "idProperty": args.get("id_property"),
        "archived": "true" if args.get("archived") else None,
    }
    return await ctx.api_json(
        "GET",
        f"/crm/v3/objects/{obj_type}/{obj_id}",
        host=_HS_HOST,
        params=params,
        use_bearer=True,
    )


async def _hs_create_object(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    obj_type = quote(str(args["object_type"]), safe="")
    body: dict[str, Any] = {"properties": args["properties"]}
    if args.get("associations"):
        body["associations"] = args["associations"]
    return await ctx.api_json(
        "POST",
        f"/crm/v3/objects/{obj_type}",
        host=_HS_HOST,
        json_body=body,
        use_bearer=True,
    )


async def _hs_update_object(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    obj_type = quote(str(args["object_type"]), safe="")
    obj_id = quote(str(args["object_id"]), safe="")
    return await ctx.api_json(
        "PATCH",
        f"/crm/v3/objects/{obj_type}/{obj_id}",
        host=_HS_HOST,
        params={"idProperty": args.get("id_property")},
        json_body={"properties": args["properties"]},
        use_bearer=True,
    )


async def _hs_list_associations(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    from_type = quote(str(args["from_object_type"]), safe="")
    obj_id = quote(str(args["object_id"]), safe="")
    to_type = quote(str(args["to_object_type"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/crm/v4/objects/{from_type}/{obj_id}/associations/{to_type}",
        host=_HS_HOST,
        params={"limit": args.get("limit", 100), "after": args.get("after")},
        use_bearer=True,
    )


async def _hs_list_pipelines(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    obj_type = quote(str(args.get("object_type", "deals")), safe="")
    return await ctx.api_json(
        "GET",
        f"/crm/v3/pipelines/{obj_type}",
        host=_HS_HOST,
        use_bearer=True,
    )


async def _hs_list_owners(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "email": args.get("email"),
        "limit": args.get("limit", 100),
        "after": args.get("after"),
        "archived": "true" if args.get("archived") else None,
    }
    return await ctx.api_json(
        "GET",
        "/crm/v3/owners",
        host=_HS_HOST,
        params=params,
        use_bearer=True,
    )


async def _hs_res_account(ctx: McpCallContext) -> str:
    data = await ctx.api_json("GET", "/account-info/v3/details", host=_HS_HOST, use_bearer=True)
    return _json_text(data)


async def _hs_res_pipelines(ctx: McpCallContext) -> str:
    data = await _hs_list_pipelines(ctx, {"object_type": "deals"})
    return _json_text(data)


def _hs_prompt_deal(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    deal_name = args.get("deal_name", "the target deal")
    return _prompt_message(
        f"Search HubSpot deals for '{deal_name}' with hubspot_search_objects, inspect its "
        f"associated company and contacts with hubspot_list_associations, and cross-reference "
        f"stage probabilities from hubspot_list_pipelines."
    )


HUBSPOT_SPEC = McpServerSpec(
    provider="hubspot",
    server_name="hubspot-crm-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference="https://developers.hubspot.com/ai-tools/mcp (HubSpot CRM MCP)",
    official_notes=(
        "Matches HubSpot CRM MCP object CRUD, search, v4 associations, pipelines, and owners tools "
        "against CRM v3 / v4 endpoints."
    ),
    instructions=(
        "Interact with HubSpot CRM v3/v4 objects (contacts, companies, deals, tickets, notes, tasks, "
        "meetings, calls, emails, products, line_items), associations, pipelines, and owners."
    ),
    tools=[
        McpTool(
            name="hubspot_list_objects",
            description="List HubSpot CRM objects of a given type (/crm/v3/objects/{object_type}).",
            input_schema=_schema(
                {
                    "object_type": {
                        "type": "string",
                        "description": "CRM object type (contacts, companies, deals, tickets, etc.).",
                    },
                    "limit": {"type": "integer", "default": 20},
                    "after": {"type": "string"},
                    "properties": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                    },
                    "associations": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                    },
                    "archived": {"type": "boolean", "default": False},
                },
                required=["object_type"],
            ),
            handler=_hs_list_objects,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_search_objects",
            description="Search HubSpot CRM objects using query text and/or filterGroups.",
            input_schema=_schema(
                {
                    "object_type": {"type": "string"},
                    "query": {"type": "string", "description": "Full-text search string."},
                    "filter_groups": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "HubSpot OR-of-AND filterGroups.",
                    },
                    "sorts": {"type": "array", "items": {}},
                    "properties": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer", "default": 20},
                    "after": {"type": "string"},
                },
                required=["object_type"],
            ),
            handler=_hs_search_objects,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_get_object",
            description="Retrieve one HubSpot CRM object by ID or unique property.",
            input_schema=_schema(
                {
                    "object_type": {"type": "string"},
                    "object_id": {"type": "string"},
                    "properties": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                    },
                    "associations": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                    },
                    "id_property": {"type": "string"},
                    "archived": {"type": "boolean", "default": False},
                },
                required=["object_type", "object_id"],
            ),
            handler=_hs_get_object,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_create_object",
            description="Create a new HubSpot CRM object with properties and optional associations.",
            input_schema=_schema(
                {
                    "object_type": {"type": "string"},
                    "properties": {"type": "object", "description": "Property key/value map."},
                    "associations": {"type": "array", "items": {"type": "object"}},
                },
                required=["object_type", "properties"],
            ),
            handler=_hs_create_object,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_update_object",
            description="Update properties on an existing HubSpot CRM object.",
            input_schema=_schema(
                {
                    "object_type": {"type": "string"},
                    "object_id": {"type": "string"},
                    "properties": {"type": "object"},
                    "id_property": {"type": "string"},
                },
                required=["object_type", "object_id", "properties"],
            ),
            handler=_hs_update_object,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_list_associations",
            description="List v4 associations from one HubSpot object to another object type.",
            input_schema=_schema(
                {
                    "from_object_type": {"type": "string"},
                    "object_id": {"type": "string"},
                    "to_object_type": {"type": "string"},
                    "limit": {"type": "integer", "default": 100},
                    "after": {"type": "string"},
                },
                required=["from_object_type", "object_id", "to_object_type"],
            ),
            handler=_hs_list_associations,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_list_pipelines",
            description="List HubSpot CRM pipelines and stages for deals or tickets.",
            input_schema=_schema(
                {
                    "object_type": {
                        "type": "string",
                        "enum": ["deals", "tickets"],
                        "default": "deals",
                    }
                }
            ),
            handler=_hs_list_pipelines,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="hubspot_list_owners",
            description="List HubSpot CRM owners (/crm/v3/owners).",
            input_schema=_schema(
                {
                    "email": {"type": "string"},
                    "limit": {"type": "integer", "default": 100},
                    "after": {"type": "string"},
                    "archived": {"type": "boolean", "default": False},
                }
            ),
            handler=_hs_list_owners,
            annotations=_READ_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="hubspot://account/details",
            name="HubSpot portal account details",
            description="Portal ID, timezone, currency, and hosting details.",
            reader=_hs_res_account,
        ),
        McpResource(
            uri="hubspot://pipelines/deals",
            name="HubSpot deal pipelines",
            description="Sales and Advisory deal pipelines with stages and probabilities.",
            reader=_hs_res_pipelines,
        ),
    ],
    prompts=[
        McpPrompt(
            name="deal_qualification_brief",
            description="Summarize a HubSpot deal, its associated company/contacts, and stage status.",
            arguments=[
                McpPromptArgument(
                    name="deal_name",
                    description="Deal name or search keyword.",
                    required=False,
                )
            ],
            renderer=_hs_prompt_deal,
        )
    ],
)


# ---------------------------------------------------------------------------
# 5. Box (Box MCP — official-matched)
# ---------------------------------------------------------------------------

_BOX_HOST = "api.box.com"
_BOX_DEFAULT_USER = "p018"


def _box_user(ctx: McpCallContext, args: dict[str, Any] | None = None) -> str:
    override = (args or {}).get("user")
    if isinstance(override, str) and override.strip():
        return override.strip()
    return ctx.user or _BOX_DEFAULT_USER


async def _box_who_am_i(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/2.0/users/me",
        host=_BOX_HOST,
        params={"fields": _csv_param(args.get("fields"))},
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_list_folder_items(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    folder_id = quote(str(args.get("folder_id", "0")), safe="")
    params: dict[str, Any] = {
        "limit": args.get("limit", 100),
        "offset": args.get("offset"),
        "fields": _csv_param(args.get("fields")),
        "sort": args.get("sort"),
        "direction": args.get("direction"),
    }
    return await ctx.api_json(
        "GET",
        f"/2.0/folders/{folder_id}/items",
        host=_BOX_HOST,
        params=params,
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_search_content(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "query": args["query"],
        "type": args.get("type"),
        "ancestor_folder_ids": _csv_param(args.get("ancestor_folder_ids")),
        "file_extensions": _csv_param(args.get("file_extensions")),
        "limit": args.get("limit", 30),
        "offset": args.get("offset"),
        "scope": args.get("scope"),
    }
    return await ctx.api_json(
        "GET",
        "/2.0/search",
        host=_BOX_HOST,
        params=params,
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_get_file_info(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    file_id = quote(str(args["file_id"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/2.0/files/{file_id}",
        host=_BOX_HOST,
        params={"fields": _csv_param(args.get("fields"))},
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_create_folder(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    payload = {
        "name": args["name"],
        "parent": {"id": str(args.get("parent_id", "0"))},
    }
    return await ctx.api_json(
        "POST",
        "/2.0/folders",
        host=_BOX_HOST,
        json_body=payload,
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_list_file_comments(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    file_id = quote(str(args["file_id"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/2.0/files/{file_id}/comments",
        host=_BOX_HOST,
        params={
            "limit": args.get("limit", 100),
            "offset": args.get("offset"),
            "fields": _csv_param(args.get("fields")),
        },
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_add_comment(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    payload = {
        "item": {"type": args.get("item_type", "file"), "id": str(args["file_id"])},
        "message": args["message"],
    }
    return await ctx.api_json(
        "POST",
        "/2.0/comments",
        host=_BOX_HOST,
        json_body=payload,
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_list_collaborations(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    item_id = args.get("item_id")
    if item_id:
        kind = "files" if args.get("item_type") == "file" else "folders"
        path = f"/2.0/{kind}/{quote(str(item_id), safe='')}/collaborations"
        params = {"limit": args.get("limit", 100), "offset": args.get("offset")}
    else:
        path = "/2.0/collaborations"
        params = {"status": args.get("status", "pending"), "limit": args.get("limit", 100)}
    return await ctx.api_json(
        "GET",
        path,
        host=_BOX_HOST,
        params=params,
        use_bearer=True,
        user=_box_user(ctx, args),
        app_only=False,
    )


async def _box_res_me(ctx: McpCallContext) -> str:
    return _json_text(await _box_who_am_i(ctx, {}))


async def _box_res_root(ctx: McpCallContext) -> str:
    return _json_text(await _box_list_folder_items(ctx, {"folder_id": "0", "limit": 50}))


def _box_prompt_review(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    folder_id = args.get("folder_id", "0")
    return _prompt_message(
        f"Inspect Box folder {folder_id} with box_list_folder_items, check access permissions via "
        f"box_list_collaborations, and summarize any file review comments via box_list_file_comments."
    )


BOX_SPEC = McpServerSpec(
    provider="box",
    server_name="box-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference="https://developer.box.com/guides/box-mcp (Box MCP)",
    official_notes=(
        "Matches Box MCP core identity, folder browsing, search, file info, folder creation, "
        "comments, and collaboration inspection tools over Box Content API v2.0."
    ),
    instructions=(
        "Browse, search, and collaborate on Box Content Cloud folders and files. Defaults to user "
        "p018 (Maya Chen) unless x-emulator-user header or per-tool user is provided."
    ),
    tools=[
        McpTool(
            name="box_who_am_i",
            description="Get the current authenticated Box user (/2.0/users/me).",
            input_schema=_schema(
                {
                    "fields": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                    "user": {"type": "string"},
                }
            ),
            handler=_box_who_am_i,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="box_list_folder_items",
            description="List items inside a Box folder ('0' is All Files root).",
            input_schema=_schema(
                {
                    "folder_id": {"type": "string", "default": "0"},
                    "limit": {"type": "integer", "default": 100},
                    "offset": {"type": "integer"},
                    "fields": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                    "sort": {"type": "string", "enum": ["id", "name", "date", "size"]},
                    "direction": {"type": "string", "enum": ["ASC", "DESC"]},
                    "user": {"type": "string"},
                }
            ),
            handler=_box_list_folder_items,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="box_search_content",
            description="Search Box files and folders visible to the caller (/2.0/search).",
            input_schema=_schema(
                {
                    "query": {"type": "string"},
                    "type": {"type": "string", "enum": ["file", "folder", "web_link"]},
                    "ancestor_folder_ids": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                    },
                    "file_extensions": {
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                    },
                    "limit": {"type": "integer", "default": 30},
                    "offset": {"type": "integer"},
                    "scope": {"type": "string", "enum": ["user_content", "enterprise_content"]},
                    "user": {"type": "string"},
                },
                required=["query"],
            ),
            handler=_box_search_content,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="box_get_file_info",
            description="Get metadata for a Box file (/2.0/files/{file_id}).",
            input_schema=_schema(
                {
                    "file_id": {"type": "string"},
                    "fields": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                    "user": {"type": "string"},
                },
                required=["file_id"],
            ),
            handler=_box_get_file_info,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="box_create_folder",
            description="Create a new folder in Box (POST /2.0/folders).",
            input_schema=_schema(
                {
                    "name": {"type": "string"},
                    "parent_id": {"type": "string", "default": "0"},
                    "user": {"type": "string"},
                },
                required=["name"],
            ),
            handler=_box_create_folder,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="box_list_file_comments",
            description="List comments on a Box file (/2.0/files/{file_id}/comments).",
            input_schema=_schema(
                {
                    "file_id": {"type": "string"},
                    "limit": {"type": "integer", "default": 100},
                    "offset": {"type": "integer"},
                    "fields": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                    "user": {"type": "string"},
                },
                required=["file_id"],
            ),
            handler=_box_list_file_comments,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="box_add_comment",
            description="Add a comment to a Box file (POST /2.0/comments).",
            input_schema=_schema(
                {
                    "file_id": {"type": "string"},
                    "message": {"type": "string"},
                    "item_type": {"type": "string", "enum": ["file", "comment"], "default": "file"},
                    "user": {"type": "string"},
                },
                required=["file_id", "message"],
            ),
            handler=_box_add_comment,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="box_list_collaborations",
            description="List collaborations on a Box folder/file, or pending invitations when item_id is omitted.",
            input_schema=_schema(
                {
                    "item_id": {"type": "string", "description": "Folder or file ID."},
                    "item_type": {"type": "string", "enum": ["folder", "file"], "default": "folder"},
                    "status": {"type": "string", "default": "pending"},
                    "limit": {"type": "integer", "default": 100},
                    "offset": {"type": "integer"},
                    "user": {"type": "string"},
                }
            ),
            handler=_box_list_collaborations,
            annotations=_READ_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="box://user/me",
            name="Box current user",
            description="Authenticated Box user record.",
            reader=_box_res_me,
        ),
        McpResource(
            uri="box://folders/root",
            name="Box root folder items",
            description="Top-level folders and files visible in All Files (folder 0).",
            reader=_box_res_root,
        ),
    ],
    prompts=[
        McpPrompt(
            name="review_client_folder",
            description="Audit a Box folder's contents, collaborations, and file comments.",
            arguments=[
                McpPromptArgument(
                    name="folder_id",
                    description="Target Box folder ID (defaults to '0').",
                    required=False,
                )
            ],
            renderer=_box_prompt_review,
        )
    ],
)


# ---------------------------------------------------------------------------
# 6. Dropbox (custom-full)
# ---------------------------------------------------------------------------

_DBX_API_HOST = "api.dropboxapi.com"
_DBX_CONTENT_HOST = "content.dropboxapi.com"
_DBX_DEFAULT_USER = "p018"


def _dbx_user(ctx: McpCallContext, args: dict[str, Any] | None = None) -> str:
    override = (args or {}).get("user")
    if isinstance(override, str) and override.strip():
        return override.strip()
    return ctx.user or _DBX_DEFAULT_USER


async def _dbx_get_current_account(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "POST",
        "/2/users/get_current_account",
        host=_DBX_API_HOST,
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_list_folder(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "path": args.get("path", ""),
        "recursive": bool(args.get("recursive", False)),
    }
    if args.get("limit") is not None:
        payload["limit"] = int(args["limit"])
    return await ctx.api_json(
        "POST",
        "/2/files/list_folder",
        host=_DBX_API_HOST,
        json_body=payload,
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_search_files(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    options: dict[str, Any] = {}
    if args.get("path"):
        options["path"] = args["path"]
    if args.get("max_results") is not None:
        options["max_results"] = int(args["max_results"])
    if args.get("file_extensions"):
        options["file_extensions"] = args["file_extensions"]
    payload: dict[str, Any] = {"query": args["query"]}
    if options:
        payload["options"] = options
    return await ctx.api_json(
        "POST",
        "/2/files/search_v2",
        host=_DBX_API_HOST,
        json_body=payload,
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_get_metadata(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "POST",
        "/2/files/get_metadata",
        host=_DBX_API_HOST,
        json_body={
            "path": args["path"],
            "include_deleted": bool(args.get("include_deleted", False)),
        },
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_create_folder(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "POST",
        "/2/files/create_folder_v2",
        host=_DBX_API_HOST,
        json_body={
            "path": args["path"],
            "autorename": bool(args.get("autorename", False)),
        },
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_upload_text_file(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    mode = str(args.get("mode", "overwrite"))
    api_arg = {
        "path": args["path"],
        "mode": mode,
        "autorename": bool(args.get("autorename", False)),
        "mute": False,
    }
    return await ctx.api_json(
        "POST",
        "/2/files/upload",
        host=_DBX_CONTENT_HOST,
        content=str(args["content"]).encode("utf-8"),
        headers={
            "Dropbox-API-Arg": json.dumps(api_arg, ensure_ascii=True),
            "Content-Type": "application/octet-stream",
        },
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_download_text_file(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    resp = await ctx.request(
        "POST",
        "/2/files/download",
        host=_DBX_CONTENT_HOST,
        headers={"Dropbox-API-Arg": json.dumps({"path": args["path"]}, ensure_ascii=True)},
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} on POST /2/files/download: {resp.text[:600]}")
    meta_raw = resp.headers.get("dropbox-api-result", "{}")
    try:
        metadata = json.loads(meta_raw)
    except ValueError:
        metadata = {"raw": meta_raw}
    return {"metadata": metadata, "content": resp.content.decode("utf-8", errors="replace")}


async def _dbx_list_shared_links(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {}
    if args.get("path") is not None:
        payload["path"] = args["path"]
    if args.get("direct_only") is not None:
        payload["direct_only"] = bool(args["direct_only"])
    return await ctx.api_json(
        "POST",
        "/2/sharing/list_shared_links",
        host=_DBX_API_HOST,
        json_body=payload,
        use_bearer=True,
        user=_dbx_user(ctx, args),
        app_only=False,
    )


async def _dbx_res_account(ctx: McpCallContext) -> str:
    return _json_text(await _dbx_get_current_account(ctx, {}))


async def _dbx_res_space(ctx: McpCallContext) -> str:
    data = await ctx.api_json(
        "POST",
        "/2/users/get_space_usage",
        host=_DBX_API_HOST,
        use_bearer=True,
        user=_dbx_user(ctx),
        app_only=False,
    )
    return _json_text(data)


def _dbx_prompt_organize(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    path = args.get("path", "")
    return _prompt_message(
        f"Inspect Dropbox folder '{path or '/'}' using list_folder, check existing links via "
        f"list_shared_links, and propose a tidy folder hierarchy before creating folders or files."
    )


DROPBOX_SPEC = McpServerSpec(
    provider="dropbox",
    server_name="dropbox-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server driving Dropbox API v2 RPC and content upload/download "
        "endpoints with delegated user tokens."
    ),
    instructions=(
        "Manage Dropbox files, folders, uploads, downloads, search, and shared links. Defaults to "
        "user p018 (Maya Chen) unless x-emulator-user header or per-tool user is provided."
    ),
    tools=[
        McpTool(
            name="get_current_account",
            description="Get the current Dropbox account profile (/2/users/get_current_account).",
            input_schema=_schema({"user": {"type": "string"}}),
            handler=_dbx_get_current_account,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_folder",
            description="List entries in a Dropbox folder (use '' for the home root).",
            input_schema=_schema(
                {
                    "path": {"type": "string", "default": ""},
                    "recursive": {"type": "boolean", "default": False},
                    "limit": {"type": "integer"},
                    "user": {"type": "string"},
                }
            ),
            handler=_dbx_list_folder,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="search_files",
            description="Search Dropbox files and folders by name or indexed content (/2/files/search_v2).",
            input_schema=_schema(
                {
                    "query": {"type": "string"},
                    "path": {"type": "string"},
                    "max_results": {"type": "integer"},
                    "file_extensions": {"type": "array", "items": {"type": "string"}},
                    "user": {"type": "string"},
                },
                required=["query"],
            ),
            handler=_dbx_search_files,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="get_metadata",
            description="Get metadata for a Dropbox file or folder path (/2/files/get_metadata).",
            input_schema=_schema(
                {
                    "path": {"type": "string"},
                    "include_deleted": {"type": "boolean", "default": False},
                    "user": {"type": "string"},
                },
                required=["path"],
            ),
            handler=_dbx_get_metadata,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_folder",
            description="Create a folder at a given Dropbox path (/2/files/create_folder_v2).",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Destination path starting with '/'."},
                    "autorename": {"type": "boolean", "default": False},
                    "user": {"type": "string"},
                },
                required=["path"],
            ),
            handler=_dbx_create_folder,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="upload_text_file",
            description="Upload a UTF-8 text file to Dropbox (/2/files/upload).",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Destination path starting with '/'."},
                    "content": {"type": "string", "description": "UTF-8 file contents."},
                    "mode": {"type": "string", "enum": ["add", "overwrite"], "default": "overwrite"},
                    "autorename": {"type": "boolean", "default": False},
                    "user": {"type": "string"},
                },
                required=["path", "content"],
            ),
            handler=_dbx_upload_text_file,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="download_text_file",
            description="Download a text file and its metadata from Dropbox (/2/files/download).",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "File path or id: reference."},
                    "user": {"type": "string"},
                },
                required=["path"],
            ),
            handler=_dbx_download_text_file,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_shared_links",
            description="List Dropbox shared links visible to the caller (/2/sharing/list_shared_links).",
            input_schema=_schema(
                {
                    "path": {"type": "string"},
                    "direct_only": {"type": "boolean"},
                    "user": {"type": "string"},
                }
            ),
            handler=_dbx_list_shared_links,
            annotations=_READ_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="dropbox://account/current",
            name="Dropbox current account",
            description="FullAccount profile including team and namespace root_info.",
            reader=_dbx_res_account,
        ),
        McpResource(
            uri="dropbox://space/usage",
            name="Dropbox space usage",
            description="Storage allocation and usage metrics.",
            reader=_dbx_res_space,
        ),
    ],
    prompts=[
        McpPrompt(
            name="organize_workspace_files",
            description="Review a Dropbox folder and its shared links to recommend organization steps.",
            arguments=[
                McpPromptArgument(
                    name="path",
                    description="Folder path (empty string for root).",
                    required=False,
                )
            ],
            renderer=_dbx_prompt_organize,
        )
    ],
)


# ---------------------------------------------------------------------------
# 7. Clio (custom-full)
# ---------------------------------------------------------------------------

_CLIO_HOST = "app.clio.com"
_CLIO_DEFAULT_USER = "p001"
_CLIO_MATTER_FIELDS = (
    "id,etag,display_number,number,description,status,billable,open_date,pending_date,"
    "close_date,client{id,name},responsible_attorney{id,name}"
)
_CLIO_ACTIVITY_FIELDS = (
    "id,etag,type,date,quantity,quantity_in_hours,price,total,note,billed,on_bill,"
    "matter{id,display_number,description},user{id,name}"
)


def _clio_user(ctx: McpCallContext, args: dict[str, Any] | None = None) -> str:
    override = (args or {}).get("user")
    if isinstance(override, str) and override.strip():
        return override.strip()
    return ctx.user or _CLIO_DEFAULT_USER


async def _clio_who_am_i(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/api/v4/users/who_am_i.json",
        host=_CLIO_HOST,
        params={
            "fields": args.get("fields", "id,etag,name,first_name,last_name,email,enabled,account_owner")
        },
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_list_matters(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "fields": args.get("fields", _CLIO_MATTER_FIELDS),
        "status": args.get("status"),
        "client_id": args.get("client_id"),
        "responsible_attorney_id": args.get("responsible_attorney_id"),
        "query": args.get("query"),
        "limit": args.get("limit", 50),
    }
    if args.get("billable") is not None:
        params["billable"] = "true" if args["billable"] else "false"
    return await ctx.api_json(
        "GET",
        "/api/v4/matters.json",
        host=_CLIO_HOST,
        params=params,
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_get_matter(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    matter_id = int(args["matter_id"])
    return await ctx.api_json(
        "GET",
        f"/api/v4/matters/{matter_id}.json",
        host=_CLIO_HOST,
        params={"fields": args.get("fields", _CLIO_MATTER_FIELDS)},
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_create_matter(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    data: dict[str, Any] = {
        "client": {"id": int(args["client_id"])},
        "description": args["description"],
        "status": str(args.get("status", "open")).lower(),
        "billable": bool(args.get("billable", True)),
    }
    if args.get("responsible_attorney_id") is not None:
        data["responsible_attorney"] = {"id": int(args["responsible_attorney_id"])}
    if args.get("client_reference"):
        data["client_reference"] = str(args["client_reference"])
    return await ctx.api_json(
        "POST",
        "/api/v4/matters.json",
        host=_CLIO_HOST,
        params={"fields": args.get("fields", _CLIO_MATTER_FIELDS)},
        json_body={"data": data},
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_list_contacts(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/api/v4/contacts.json",
        host=_CLIO_HOST,
        params={
            "fields": args.get(
                "fields",
                "id,etag,name,type,is_client,primary_email_address,primary_phone_number",
            ),
            "query": args.get("query"),
            "type": args.get("type"),
            "limit": args.get("limit", 50),
        },
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_list_activities(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/api/v4/activities.json",
        host=_CLIO_HOST,
        params={
            "fields": args.get("fields", _CLIO_ACTIVITY_FIELDS),
            "matter_id": args.get("matter_id"),
            "user_id": args.get("user_id"),
            "type": args.get("type"),
            "limit": args.get("limit", 50),
        },
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_create_time_entry(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    quantity = args.get("quantity")
    if quantity is None and args.get("hours") is not None:
        quantity = float(args["hours"]) * 3600.0
    if quantity is None:
        quantity = 3600.0
    entry_date = args.get("date") or ctx.ctx.clock.now().date().isoformat()
    data: dict[str, Any] = {
        "type": "TimeEntry",
        "matter": {"id": int(args["matter_id"])},
        "quantity": float(quantity),
        "price": float(args["price"]),
        "date": str(entry_date),
    }
    if args.get("note"):
        data["note"] = str(args["note"])
    return await ctx.api_json(
        "POST",
        "/api/v4/activities.json",
        host=_CLIO_HOST,
        params={"fields": args.get("fields", _CLIO_ACTIVITY_FIELDS)},
        json_body={"data": data},
        use_bearer=True,
        user=_clio_user(ctx, args),
        app_only=False,
    )


async def _clio_list_bills(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    """Summarize billing totals per matter from authenticated /api/v4/activities entries."""
    activities = await _clio_list_activities(
        ctx,
        {
            "matter_id": args.get("matter_id"),
            "limit": args.get("limit", 200),
            "user": args.get("user"),
        },
    )
    by_matter: dict[int, dict[str, Any]] = {}
    for row in activities.get("data", []):
        matter = row.get("matter") or {}
        mid = int(matter.get("id", 0))
        bucket = by_matter.setdefault(
            mid,
            {
                "matter_id": mid,
                "matter_display_number": matter.get("display_number"),
                "matter_description": matter.get("description"),
                "state": "billed" if row.get("billed") else "unbilled",
                "activity_count": 0,
                "total_hours": 0.0,
                "total": 0.0,
            },
        )
        bucket["activity_count"] += 1
        bucket["total_hours"] = round(bucket["total_hours"] + float(row.get("quantity_in_hours") or 0.0), 4)
        bucket["total"] = round(bucket["total"] + float(row.get("total") or 0.0), 2)
    return {
        "data": list(by_matter.values()),
        "meta": {
            "count": len(by_matter),
            "source": "/api/v4/activities.json",
            "note": (
                "Clio emulator omits /api/v4/bills; summarized from visible /api/v4/activities "
                "billable time entries."
            ),
        },
    }


async def _clio_res_who_am_i(ctx: McpCallContext) -> str:
    return _json_text(await _clio_who_am_i(ctx, {}))


async def _clio_res_open_matters(ctx: McpCallContext) -> str:
    return _json_text(await _clio_list_matters(ctx, {"status": "open", "limit": 50}))


def _clio_prompt_billing(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    matter_id = args.get("matter_id", "active matters")
    return _prompt_message(
        f"Review Clio matter {matter_id} using get_matter (or list_matters), inspect logged time "
        f"with list_activities, and compile an unbilled summary with list_bills."
    )


CLIO_SPEC = McpServerSpec(
    provider="clio",
    server_name="clio-manage-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server over Clio Manage v4 REST endpoints (users, contacts, "
        "matters, activities/time entries, and matter billing summaries)."
    ),
    instructions=(
        "Manage legal matters, client contacts, and billable time entries in Clio Manage v4. "
        "Defaults to account owner p001 unless x-emulator-user header or per-tool user is set."
    ),
    tools=[
        McpTool(
            name="who_am_i",
            description="Return the authenticated Clio user (/api/v4/users/who_am_i).",
            input_schema=_schema({"fields": {"type": "string"}, "user": {"type": "string"}}),
            handler=_clio_who_am_i,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_matters",
            description="List visible legal matters in Clio (/api/v4/matters).",
            input_schema=_schema(
                {
                    "status": {"type": "string", "description": "Filter by open, pending, or closed."},
                    "client_id": {"type": "integer"},
                    "responsible_attorney_id": {"type": "integer"},
                    "billable": {"type": "boolean"},
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "default": 50},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                }
            ),
            handler=_clio_list_matters,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="get_matter",
            description="Fetch a single Clio matter by numeric ID (/api/v4/matters/{id}).",
            input_schema=_schema(
                {
                    "matter_id": {"type": "integer"},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                },
                required=["matter_id"],
            ),
            handler=_clio_get_matter,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_matter",
            description="Create a new Clio legal matter linked to a client contact.",
            input_schema=_schema(
                {
                    "client_id": {"type": "integer", "description": "Contact ID for the client."},
                    "description": {"type": "string", "description": "Matter description."},
                    "status": {"type": "string", "enum": ["open", "pending", "closed"], "default": "open"},
                    "billable": {"type": "boolean", "default": True},
                    "responsible_attorney_id": {"type": "integer"},
                    "client_reference": {"type": "string"},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                },
                required=["client_id", "description"],
            ),
            handler=_clio_create_matter,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_contacts",
            description="List company/client contacts in Clio (/api/v4/contacts).",
            input_schema=_schema(
                {
                    "query": {"type": "string"},
                    "type": {"type": "string", "enum": ["Company", "Person"]},
                    "limit": {"type": "integer", "default": 50},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                }
            ),
            handler=_clio_list_contacts,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_activities",
            description="List billable time entries / activities in Clio (/api/v4/activities).",
            input_schema=_schema(
                {
                    "matter_id": {"type": "integer"},
                    "user_id": {"type": "integer"},
                    "type": {"type": "string"},
                    "limit": {"type": "integer", "default": 50},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                }
            ),
            handler=_clio_list_activities,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_time_entry",
            description="Log a billable TimeEntry activity against a Clio matter.",
            input_schema=_schema(
                {
                    "matter_id": {"type": "integer", "description": "Target matter ID."},
                    "price": {"type": "number", "description": "Hourly billing rate."},
                    "quantity": {
                        "type": "number",
                        "description": "Duration in seconds (e.g., 5400 for 1.5h).",
                    },
                    "hours": {
                        "type": "number",
                        "description": "Optional duration in hours if quantity omitted.",
                    },
                    "date": {
                        "type": "string",
                        "description": "ISO date YYYY-MM-DD (defaults to emulator clock).",
                    },
                    "note": {"type": "string", "description": "Work description."},
                    "fields": {"type": "string"},
                    "user": {"type": "string"},
                },
                required=["matter_id", "price"],
            ),
            handler=_clio_create_time_entry,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_bills",
            description="Summarize billed and unbilled matter totals from Clio activities.",
            input_schema=_schema(
                {
                    "matter_id": {"type": "integer"},
                    "limit": {"type": "integer", "default": 200},
                    "user": {"type": "string"},
                }
            ),
            handler=_clio_list_bills,
            annotations=_READ_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="clio://user/who_am_i",
            name="Clio current user",
            description="Authenticated Clio Manage user record.",
            reader=_clio_res_who_am_i,
        ),
        McpResource(
            uri="clio://matters/open",
            name="Clio open matters",
            description="All open legal matters visible to the authenticated user.",
            reader=_clio_res_open_matters,
        ),
    ],
    prompts=[
        McpPrompt(
            name="matter_billing_summary",
            description="Review a legal matter and summarize its logged billable time.",
            arguments=[
                McpPromptArgument(
                    name="matter_id",
                    description="Optional Clio matter ID.",
                    required=False,
                )
            ],
            renderer=_clio_prompt_billing,
        )
    ],
)


# ---------------------------------------------------------------------------
# 8. Canvas LMS (custom-full)
# ---------------------------------------------------------------------------

_CANVAS_HOST = "canvas.instructure.com"
_CANVAS_DEFAULT_USER = "p001"


def _canvas_user(ctx: McpCallContext, args: dict[str, Any] | None = None) -> str:
    override = (args or {}).get("user")
    if isinstance(override, str) and override.strip():
        return override.strip()
    return ctx.user or _CANVAS_DEFAULT_USER


async def _canvas_list_courses(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/api/v1/courses",
        host=_CANVAS_HOST,
        params={
            "enrollment_type": args.get("enrollment_type"),
            "per_page": args.get("per_page", 50),
            "page": args.get("page"),
        },
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_get_course(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    return await ctx.api_json(
        "GET",
        f"/api/v1/courses/{course_id}",
        host=_CANVAS_HOST,
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_list_assignments(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    params: dict[str, Any] = {
        "search_term": args.get("search_term"),
        "per_page": args.get("per_page", 50),
        "page": args.get("page"),
    }
    if args.get("published") is not None:
        params["published"] = "true" if args["published"] else "false"
    return await ctx.api_json(
        "GET",
        f"/api/v1/courses/{course_id}/assignments",
        host=_CANVAS_HOST,
        params=params,
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_create_assignment(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    assignment: dict[str, Any] = {
        "name": args["name"],
        "points_possible": float(args.get("points_possible", 20)),
        "submission_types": args.get("submission_types", ["online_text_entry"]),
        "published": bool(args.get("published", True)),
    }
    if args.get("description") is not None:
        assignment["description"] = args["description"]
    if args.get("due_at"):
        assignment["due_at"] = args["due_at"]
    return await ctx.api_json(
        "POST",
        f"/api/v1/courses/{course_id}/assignments",
        host=_CANVAS_HOST,
        json_body={"assignment": assignment},
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_list_enrollments(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    params: dict[str, Any] = {"per_page": args.get("per_page", 50), "page": args.get("page")}
    if args.get("enrollment_type"):
        params["enrollment_type[]"] = args["enrollment_type"]
    resp = await ctx.request(
        "GET",
        f"/api/v1/courses/{course_id}/users",
        host=_CANVAS_HOST,
        params=params,
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )
    if resp.status_code == 401:
        # Student callers cannot inspect full roster; return their own enrollment on the course.
        course = await _canvas_get_course(ctx, args)
        return {"course_id": course_id, "enrollments": course.get("enrollments", [])}
    if resp.status_code >= 400:
        raise RuntimeError(
            f"HTTP {resp.status_code} on GET /api/v1/courses/{course_id}/users: {resp.text[:600]}"
        )
    return resp.json()


async def _canvas_list_submissions(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    assignment_id = int(args["assignment_id"])
    return await ctx.api_json(
        "GET",
        f"/api/v1/courses/{course_id}/assignments/{assignment_id}/submissions",
        host=_CANVAS_HOST,
        params={
            "workflow_state": args.get("workflow_state"),
            "per_page": args.get("per_page", 50),
            "page": args.get("page"),
        },
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_submit_assignment(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    assignment_id = int(args["assignment_id"])
    return await ctx.api_json(
        "POST",
        f"/api/v1/courses/{course_id}/assignments/{assignment_id}/submissions",
        host=_CANVAS_HOST,
        json_body={
            "submission": {
                "submission_type": args.get("submission_type", "online_text_entry"),
                "body": args["body"],
            }
        },
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_grade_submission(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    course_id = int(args["course_id"])
    assignment_id = int(args["assignment_id"])
    student_id = quote(str(args["user_id"]), safe="")
    return await ctx.api_json(
        "PUT",
        f"/api/v1/courses/{course_id}/assignments/{assignment_id}/submissions/{student_id}",
        host=_CANVAS_HOST,
        json_body={"submission": {"posted_grade": str(args["posted_grade"])}},
        use_bearer=True,
        user=_canvas_user(ctx, args),
        app_only=False,
    )


async def _canvas_res_self(ctx: McpCallContext) -> str:
    data = await ctx.api_json(
        "GET",
        "/api/v1/users/self",
        host=_CANVAS_HOST,
        use_bearer=True,
        user=_canvas_user(ctx),
        app_only=False,
    )
    return _json_text(data)


async def _canvas_res_courses(ctx: McpCallContext) -> str:
    return _json_text(await _canvas_list_courses(ctx, {"per_page": 50}))


def _canvas_prompt_gradebook(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    course_id = args.get("course_id", "101")
    return _prompt_message(
        f"Audit Canvas course {course_id}: call get_course, list_assignments, list_enrollments, "
        f"and list_submissions to find ungraded or submitted entries, then apply grades with "
        f"grade_submission."
    )


CANVAS_SPEC = McpServerSpec(
    provider="canvas",
    server_name="canvas-lms-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for Canvas LMS REST v1 courses, rosters/enrollments, "
        "assignments, student text submissions, and instructor grading."
    ),
    instructions=(
        "Manage Canvas LMS courses, rosters, assignments, submissions, and grading. Defaults to "
        "instructor p001 (Eleanor Whitfield, course 101) unless x-emulator-user or per-tool user is set."
    ),
    tools=[
        McpTool(
            name="list_courses",
            description="List Canvas courses for the signed-in user (/api/v1/courses).",
            input_schema=_schema(
                {
                    "enrollment_type": {"type": "string", "enum": ["teacher", "student"]},
                    "per_page": {"type": "integer", "default": 50},
                    "page": {"type": "integer"},
                    "user": {"type": "string"},
                }
            ),
            handler=_canvas_list_courses,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="get_course",
            description="Get metadata and enrollment summary for a Canvas course.",
            input_schema=_schema(
                {"course_id": {"type": "integer"}, "user": {"type": "string"}},
                required=["course_id"],
            ),
            handler=_canvas_get_course,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_assignments",
            description="List assignments in a Canvas course.",
            input_schema=_schema(
                {
                    "course_id": {"type": "integer"},
                    "search_term": {"type": "string"},
                    "published": {"type": "boolean"},
                    "per_page": {"type": "integer", "default": 50},
                    "page": {"type": "integer"},
                    "user": {"type": "string"},
                },
                required=["course_id"],
            ),
            handler=_canvas_list_assignments,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_assignment",
            description="Create a new Canvas course assignment (instructor only).",
            input_schema=_schema(
                {
                    "course_id": {"type": "integer"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "points_possible": {"type": "number", "default": 20},
                    "submission_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "default": ["online_text_entry"],
                    },
                    "published": {"type": "boolean", "default": True},
                    "due_at": {"type": "string", "description": "Optional ISO-8601 due date."},
                    "user": {"type": "string"},
                },
                required=["course_id", "name"],
            ),
            handler=_canvas_create_assignment,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_enrollments",
            description="List enrolled users in a Canvas course (instructor roster via /courses/{id}/users).",
            input_schema=_schema(
                {
                    "course_id": {"type": "integer"},
                    "enrollment_type": {"type": "string", "enum": ["teacher", "student"]},
                    "per_page": {"type": "integer", "default": 50},
                    "page": {"type": "integer"},
                    "user": {"type": "string"},
                },
                required=["course_id"],
            ),
            handler=_canvas_list_enrollments,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="list_submissions",
            description="List gradebook submissions for a Canvas assignment (instructor only).",
            input_schema=_schema(
                {
                    "course_id": {"type": "integer"},
                    "assignment_id": {"type": "integer"},
                    "workflow_state": {"type": "string", "enum": ["unsubmitted", "submitted", "graded"]},
                    "per_page": {"type": "integer", "default": 50},
                    "page": {"type": "integer"},
                    "user": {"type": "string"},
                },
                required=["course_id", "assignment_id"],
            ),
            handler=_canvas_list_submissions,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="grade_submission",
            description="Assign a numeric or percentage grade to a student's submission (instructor only).",
            input_schema=_schema(
                {
                    "course_id": {"type": "integer"},
                    "assignment_id": {"type": "integer"},
                    "user_id": {
                        "description": "Student Canvas user ID.",
                        "oneOf": [{"type": "integer"}, {"type": "string"}],
                    },
                    "posted_grade": {
                        "type": "string",
                        "description": "Points (e.g., '18') or percent (e.g., '90%').",
                    },
                    "user": {"type": "string"},
                },
                required=["course_id", "assignment_id", "user_id", "posted_grade"],
            ),
            handler=_canvas_grade_submission,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="submit_assignment",
            description="Submit an online_text_entry response as an enrolled student.",
            input_schema=_schema(
                {
                    "course_id": {"type": "integer"},
                    "assignment_id": {"type": "integer"},
                    "body": {"type": "string", "description": "Submission text body."},
                    "submission_type": {"type": "string", "default": "online_text_entry"},
                    "user": {"type": "string", "description": "Student user ID or email (e.g., p018)."},
                },
                required=["course_id", "assignment_id", "body"],
            ),
            handler=_canvas_submit_assignment,
            annotations=_WRITE_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="canvas://users/self",
            name="Canvas current user",
            description="Profile of the active Canvas user.",
            reader=_canvas_res_self,
        ),
        McpResource(
            uri="canvas://courses/list",
            name="Canvas enrolled courses",
            description="Courses in which the active user is enrolled as instructor or student.",
            reader=_canvas_res_courses,
        ),
    ],
    prompts=[
        McpPrompt(
            name="gradebook_review",
            description="Review course assignments, student roster, and submissions ready for grading.",
            arguments=[
                McpPromptArgument(
                    name="course_id",
                    description="Canvas course ID (e.g., 101).",
                    required=False,
                )
            ],
            renderer=_canvas_prompt_gradebook,
        )
    ],
)


# ---------------------------------------------------------------------------
# 9. Checkr (custom-full)
# ---------------------------------------------------------------------------

_CHECKR_HOST = "api.checkr.com"
_SYNTHETIC_CONSENT_PDF = (
    b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\n%%EOF\n"
)


async def _checkr_list_candidates(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/v1/candidates",
        host=_CHECKR_HOST,
        params={
            "email": args.get("email"),
            "custom_id": args.get("custom_id"),
            "page": args.get("page", 1),
            "per_page": args.get("per_page", 25),
        },
        use_bearer=True,
    )


async def _checkr_get_candidate(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    cid = quote(str(args["candidate_id"]), safe="")
    return await ctx.api_json("GET", f"/v1/candidates/{cid}", host=_CHECKR_HOST, use_bearer=True)


async def _checkr_create_candidate(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    payload = {
        k: args[k]
        for k in (
            "email",
            "first_name",
            "middle_name",
            "last_name",
            "no_middle_name",
            "custom_id",
            "dob",
            "driver_license_number",
            "driver_license_state",
            "phone",
            "zipcode",
            "copy_requested",
        )
        if args.get(k) is not None
    }
    return await ctx.api_json(
        "POST",
        "/v1/candidates",
        host=_CHECKR_HOST,
        json_body=payload,
        use_bearer=True,
    )


async def _checkr_list_packages(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/v1/packages",
        host=_CHECKR_HOST,
        params={"page": args.get("page", 1), "per_page": args.get("per_page", 25)},
        use_bearer=True,
    )


async def _checkr_create_invitation(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    """Initiate Checkr screening: uploads a synthetic consent PDF and orders /v1/reports."""
    cid = quote(str(args["candidate_id"]), safe="")
    package = str(args.get("package", "motor_vehicle_report"))
    token = await ctx.bearer_token(host=_CHECKR_HOST)
    cli = await ctx.client()
    doc_resp = await cli.post(
        ctx.url(f"/v1/candidates/{cid}/documents", host=_CHECKR_HOST),
        headers={"Authorization": f"Bearer {token}"},
        data={"type": "consent"},
        files={"file": ("consent.pdf", _SYNTHETIC_CONSENT_PDF, "application/pdf")},
    )
    if doc_resp.status_code >= 400:
        raise RuntimeError(
            f"HTTP {doc_resp.status_code} on POST /v1/candidates/{cid}/documents: {doc_resp.text[:600]}"
        )
    doc = doc_resp.json()
    report_body: dict[str, Any] = {
        "candidate_id": str(args["candidate_id"]),
        "package": package,
        "consent_document_ids": [doc["id"]],
    }
    if args.get("work_locations"):
        report_body["work_locations"] = args["work_locations"]
    report = await ctx.api_json(
        "POST",
        "/v1/reports",
        host=_CHECKR_HOST,
        json_body=report_body,
        use_bearer=True,
    )
    return {
        "object": "invitation",
        "status": "report_ordered",
        "candidate_id": str(args["candidate_id"]),
        "package": package,
        "consent_document": doc,
        "report": report,
        "note": (
            "Checkr emulator models direct self-hosted screening rather than hosted /v1/invitations; "
            "uploaded a synthetic consent PDF and ordered the report via POST /v1/reports."
        ),
    }


async def _checkr_list_reports(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "GET",
        "/v1/reports",
        host=_CHECKR_HOST,
        params={
            "candidate_id": args.get("candidate_id"),
            "status": args.get("status"),
            "result": args.get("result"),
            "package": args.get("package"),
            "page": args.get("page", 1),
            "per_page": args.get("per_page", 25),
        },
        use_bearer=True,
    )


async def _checkr_get_report(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    rid = quote(str(args["report_id"]), safe="")
    return await ctx.api_json(
        "GET",
        f"/v1/reports/{rid}",
        host=_CHECKR_HOST,
        params={"include": _csv_param(args.get("include"))},
        use_bearer=True,
    )


async def _checkr_complete_report(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "POST",
        "/_emulator/actions/complete_report",
        host=_CHECKR_HOST,
        json_body={
            "report_id": str(args["report_id"]),
            "result": str(args.get("result", "clear")),
        },
    )


async def _checkr_res_packages(ctx: McpCallContext) -> str:
    return _json_text(await _checkr_list_packages(ctx, {}))


async def _checkr_res_candidates(ctx: McpCallContext) -> str:
    return _json_text(await _checkr_list_candidates(ctx, {"per_page": 25}))


def _checkr_prompt_screening(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    email = args.get("candidate_email", "the applicant")
    return _prompt_message(
        f"Run an MVR background screening workflow for {email}: locate or create the candidate "
        f"(list_candidates / create_candidate), verify available packages (list_packages), "
        f"initiate screening via create_invitation, and inspect the outcome with get_report."
    )


CHECKR_SPEC = McpServerSpec(
    provider="checkr",
    server_name="checkr-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for Checkr v1 candidates, packages, consent + report "
        "ordering, report retrieval, and emulator completion actions."
    ),
    instructions=(
        "Manage Checkr candidates, screening packages, consent documents, and motor vehicle "
        "reports. Uses app-only access by default or delegated candidate visibility with x-emulator-user."
    ),
    tools=[
        McpTool(
            name="list_candidates",
            description="List Checkr candidates with optional email or custom_id filters.",
            input_schema=_schema(
                {
                    "email": {"type": "string"},
                    "custom_id": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                    "per_page": {"type": "integer", "default": 25},
                }
            ),
            handler=_checkr_list_candidates,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="get_candidate",
            description="Retrieve a single Checkr candidate by ID (/v1/candidates/{id}).",
            input_schema=_schema({"candidate_id": {"type": "string"}}, required=["candidate_id"]),
            handler=_checkr_get_candidate,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_candidate",
            description="Create a new Checkr candidate (POST /v1/candidates).",
            input_schema=_schema(
                {
                    "email": {"type": "string"},
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "dob": {"type": "string", "description": "YYYY-MM-DD date of birth."},
                    "driver_license_number": {"type": "string"},
                    "driver_license_state": {"type": "string", "description": "Two-letter US state code."},
                    "custom_id": {"type": "string"},
                    "phone": {"type": "string"},
                    "zipcode": {"type": "string"},
                },
                required=["email"],
            ),
            handler=_checkr_create_candidate,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_packages",
            description="List available Checkr screening packages (/v1/packages).",
            input_schema=_schema(
                {
                    "page": {"type": "integer", "default": 1},
                    "per_page": {"type": "integer", "default": 25},
                }
            ),
            handler=_checkr_list_packages,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_invitation",
            description=(
                "Initiate screening for a candidate by uploading consent evidence and ordering a "
                "Checkr report via /v1/candidates/{id}/documents and /v1/reports."
            ),
            input_schema=_schema(
                {
                    "candidate_id": {"type": "string"},
                    "package": {"type": "string", "default": "motor_vehicle_report"},
                    "work_locations": {"type": "array", "items": {"type": "object"}},
                },
                required=["candidate_id"],
            ),
            handler=_checkr_create_invitation,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="list_reports",
            description="List Checkr background reports with optional filters (/v1/reports).",
            input_schema=_schema(
                {
                    "candidate_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["pending", "complete"]},
                    "result": {"type": "string", "enum": ["clear", "consider"]},
                    "package": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                    "per_page": {"type": "integer", "default": 25},
                }
            ),
            handler=_checkr_list_reports,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="get_report",
            description="Get a Checkr report by ID with optional expanded motor_vehicle_report and documents.",
            input_schema=_schema(
                {
                    "report_id": {"type": "string"},
                    "include": {
                        "description": "Comma-separated or array of relations: motor_vehicle_report, documents.",
                        "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                },
                required=["report_id"],
            ),
            handler=_checkr_get_report,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="complete_report",
            description="Resolve a pending Checkr report to 'clear' or 'consider' via emulator action.",
            input_schema=_schema(
                {
                    "report_id": {"type": "string"},
                    "result": {"type": "string", "enum": ["clear", "consider"], "default": "clear"},
                },
                required=["report_id"],
            ),
            handler=_checkr_complete_report,
            annotations=_WRITE_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="checkr://packages/catalog",
            name="Checkr screening packages",
            description="Configured screening packages in the Checkr sandbox.",
            reader=_checkr_res_packages,
        ),
        McpResource(
            uri="checkr://candidates/summary",
            name="Checkr candidate roster",
            description="First page of Checkr candidate records.",
            reader=_checkr_res_candidates,
        ),
    ],
    prompts=[
        McpPrompt(
            name="mvr_screening_workflow",
            description="Guide an end-to-end Checkr motor vehicle background screening.",
            arguments=[
                McpPromptArgument(
                    name="candidate_email",
                    description="Candidate email address.",
                    required=False,
                )
            ],
            renderer=_checkr_prompt_screening,
        )
    ],
)


# ---------------------------------------------------------------------------
# 10. Amadeus (custom-full)
# ---------------------------------------------------------------------------

_AMADEUS_HOST = "test.api.amadeus.com"
_AMADEUS_CITY_MAP = {
    "YYZ": ("YTO", "Toronto"),
    "JFK": ("NYC", "New York"),
    "LHR": ("LON", "London"),
    "ORD": ("CHI", "Chicago"),
}


async def _amadeus_token(ctx: McpCallContext) -> str:
    """Acquire an Amadeus OAuth2 bearer token bound consistently to client_id='local'."""
    if ctx.user is not None:
        return await ctx.bearer_token(user=ctx.user, app_only=False, host=_AMADEUS_HOST)
    cached = ctx._cached_tokens.get("amadeus_cc")
    if cached:
        return cached
    resp = await ctx.request(
        "POST",
        "/v1/security/oauth2/token",
        host=_AMADEUS_HOST,
        data={
            "grant_type": "client_credentials",
            "client_id": "local",
            "client_secret": "local-secret",
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} on POST /v1/security/oauth2/token: {resp.text[:600]}")
    tok = str(resp.json().get("access_token", ""))
    if tok:
        ctx._cached_tokens["amadeus_cc"] = tok
    return tok


async def _amadeus_search_flight_offers(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    tok = await _amadeus_token(ctx)
    params: dict[str, Any] = {
        "originLocationCode": args["origin_location_code"],
        "destinationLocationCode": args["destination_location_code"],
        "departureDate": args["departure_date"],
        "adults": args.get("adults", 1),
        "returnDate": args.get("return_date"),
        "children": args.get("children"),
        "infants": args.get("infants"),
        "travelClass": args.get("travel_class"),
        "currencyCode": args.get("currency_code"),
        "includedAirlineCodes": args.get("included_airline_codes"),
        "excludedAirlineCodes": args.get("excluded_airline_codes"),
        "maxPrice": args.get("max_price"),
        "max": args.get("max"),
    }
    return await ctx.api_json(
        "GET",
        "/v2/shopping/flight-offers",
        host=_AMADEUS_HOST,
        params=params,
        headers={"Authorization": f"Bearer {tok}"},
    )


async def _amadeus_price_flight_offer(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    tok = await _amadeus_token(ctx)
    offers = args.get("flight_offers")
    if offers is None and args.get("flight_offer") is not None:
        offers = [args["flight_offer"]]
    if not isinstance(offers, list) or not offers:
        raise ValueError("Provide a non-empty 'flight_offers' array (or single 'flight_offer').")
    return await ctx.api_json(
        "POST",
        "/v1/shopping/flight-offers/pricing",
        host=_AMADEUS_HOST,
        headers={"Authorization": f"Bearer {tok}"},
        json_body={"data": {"type": "flight-offers-pricing", "flightOffers": offers}},
    )


async def _amadeus_create_flight_order(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    """Confirm pricing via /v1/shopping/flight-offers/pricing, decrement seat capacity, and record order."""
    offers = args.get("flight_offers")
    if offers is None and args.get("flight_offer") is not None:
        offers = [args["flight_offer"]]
    priced = await _amadeus_price_flight_offer(ctx, {"flight_offers": offers})
    confirmed_offers = priced["data"]["flightOffers"]

    # Decrement route availability through the emulator's real set_availability action.
    for offer in confirmed_offers:
        needed = sum(1 for t in offer.get("travelerPricings", []) if t.get("travelerType") != "HELD_INFANT")
        for leg in offer.get("itineraries", []):
            seg = leg["segments"][0]
            route_id = f"{seg['departure']['iataCode']}{seg['arrival']['iataCode']}"
            route = ctx.ctx.store["routes"].get(route_id)
            if route is not None:
                remaining = max(0, int(route["seats"]) - max(1, needed))
                await ctx.api_json(
                    "POST",
                    "/_emulator/actions/set_availability",
                    host=_AMADEUS_HOST,
                    json_body={"route": route_id, "seats": remaining},
                )

    order_num = ctx.ctx.ids.sequence("mcp_flight_order", 1)
    order_id = f"eJzTd9f3{order_num:06d}"
    pnr = f"HAL{order_num:03d}"
    travelers = args.get("travelers") or [{"id": "1", "name": {"firstName": "MAYA", "lastName": "CHEN"}}]
    order = {
        "type": "flight-order",
        "id": order_id,
        "queuingOfficeId": "YTOHAL001",
        "associatedRecords": [
            {
                "reference": pnr,
                "creationDate": ctx.ctx.clock.now().isoformat(),
                "originSystemCode": "GDS",
                "flightOfferId": confirmed_offers[0]["id"],
            }
        ],
        "flightOffers": confirmed_offers,
        "travelers": travelers,
    }
    ctx.ctx.store["_mcp_flight_orders"].put_as(order_id, order)
    return {
        "data": order,
        "meta": {
            "note": (
                "Confirmed via POST /v1/shopping/flight-offers/pricing and persisted in emulator "
                "store with seat availability updated via /_emulator/actions/set_availability."
            )
        },
    }


async def _amadeus_get_flight_order(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    await _amadeus_token(ctx)
    order_id = str(args["order_id"])
    order = ctx.ctx.store["_mcp_flight_orders"].get(order_id)
    if order is None:
        raise RuntimeError(f"Flight order '{order_id}' not found.")
    return {"data": order}


async def _amadeus_search_locations(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    await _amadeus_token(ctx)
    keyword = str(args.get("keyword", "")).strip().lower()
    sub_type = str(args.get("sub_type", "")).upper()
    results: list[dict[str, Any]] = []
    for airport in ctx.ctx.store["airports"]:
        iata = airport["id"]
        city_code, city_name = _AMADEUS_CITY_MAP.get(iata, (iata, iata))
        country = airport["country"]
        zone = airport["zone"]
        candidates = [
            {
                "type": "location",
                "subType": "AIRPORT",
                "name": f"{city_name} International Airport",
                "detailedName": f"{city_name}/{country}: {iata}",
                "id": f"A{iata}",
                "iataCode": iata,
                "timeZoneOffset": zone,
                "address": {"cityName": city_name.upper(), "cityCode": city_code, "countryCode": country},
            },
            {
                "type": "location",
                "subType": "CITY",
                "name": city_name,
                "detailedName": f"{city_name}/{country}",
                "id": f"C{city_code}",
                "iataCode": city_code,
                "timeZoneOffset": zone,
                "address": {"cityName": city_name.upper(), "cityCode": city_code, "countryCode": country},
            },
        ]
        for loc in candidates:
            if sub_type and loc["subType"] != sub_type:
                continue
            haystack = f"{loc['iataCode']} {loc['name']} {city_code} {city_name} {country}".lower()
            if not keyword or keyword in haystack:
                results.append(loc)
    return {
        "meta": {
            "count": len(results),
            "note": "Derived from Amadeus emulator seeded Halcyon office airports and city codes.",
        },
        "data": results,
    }


async def _amadeus_search_hotels(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    await _amadeus_token(ctx)
    city_in = str(args["city_code"]).strip().upper()
    matched_iata: str | None = None
    matched_city: tuple[str, str] | None = None
    for iata, (city_code, city_name) in _AMADEUS_CITY_MAP.items():
        if city_in in (iata, city_code):
            matched_iata = iata
            matched_city = (city_code, city_name)
            break
    if matched_iata is None or matched_city is None:
        return {
            "meta": {
                "count": 0,
                "supportedCityCodes": ["YTO", "NYC", "LON", "CHI", "YYZ", "JFK", "LHR", "ORD"],
            },
            "data": [],
        }
    airport = ctx.ctx.store["airports"].get(matched_iata)
    country = airport["country"] if airport else "US"
    city_code, city_name = matched_city
    hotels = [
        {
            "type": "hotel",
            "hotelId": f"HL{city_code}001",
            "chainCode": "HL",
            "name": f"Halcyon Partner Grand {city_name}",
            "iataCode": city_code,
            "address": {"countryCode": country, "cityName": city_name.upper()},
            "corporateRate": {"currency": args.get("currency", "USD"), "nightly": "240.00"},
        },
        {
            "type": "hotel",
            "hotelId": f"HL{city_code}002",
            "chainCode": "HL",
            "name": f"{city_name} Financial District Suites",
            "iataCode": city_code,
            "address": {"countryCode": country, "cityName": city_name.upper()},
            "corporateRate": {"currency": args.get("currency", "USD"), "nightly": "195.00"},
        },
    ]
    return {
        "meta": {
            "count": len(hotels),
            "note": "Corporate office-area partner hotels derived from Halcyon office cities in Amadeus emulator.",
        },
        "data": hotels,
    }


async def _amadeus_set_route_availability(ctx: McpCallContext, args: dict[str, Any]) -> Any:
    return await ctx.api_json(
        "POST",
        "/_emulator/actions/set_availability",
        host=_AMADEUS_HOST,
        json_body={"route": str(args["route"]).upper(), "seats": int(args["seats"])},
    )


async def _amadeus_res_routes(ctx: McpCallContext) -> str:
    routes = list(ctx.ctx.store["routes"])
    airports = list(ctx.ctx.store["airports"])
    return _json_text({"airports": airports, "routes": routes})


def _amadeus_prompt_trip(_ctx: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    origin = args.get("origin", "YYZ")
    dest = args.get("destination", "LHR")
    return _prompt_message(
        f"Plan a Halcyon office business trip from {origin} to {dest}: check airport/city codes "
        f"with search_locations, find flights via search_flight_offers, confirm fares via "
        f"price_flight_offer, check corporate hotels via search_hotels, and book with create_flight_order."
    )


AMADEUS_SPEC = McpServerSpec(
    provider="amadeus",
    server_name="amadeus-travel-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server over Amadeus Self-Service flight offers search & pricing, "
        "route availability management, plus Halcyon office location/hotel/order helpers."
    ),
    instructions=(
        "Search and price flights between Halcyon offices (YYZ/YTO, JFK/NYC, ORD/CHI, LHR/LON), "
        "manage seat availability, and create/retrieve flight orders."
    ),
    tools=[
        McpTool(
            name="search_flight_offers",
            description="Search nonstop flight offers between Halcyon office airports (/v2/shopping/flight-offers).",
            input_schema=_schema(
                {
                    "origin_location_code": {
                        "type": "string",
                        "description": "3-letter IATA airport/city code (e.g., YYZ).",
                    },
                    "destination_location_code": {
                        "type": "string",
                        "description": "3-letter IATA airport/city code (e.g., LHR).",
                    },
                    "departure_date": {"type": "string", "description": "ISO date YYYY-MM-DD."},
                    "adults": {"type": "integer", "default": 1},
                    "return_date": {"type": "string"},
                    "children": {"type": "integer"},
                    "infants": {"type": "integer"},
                    "travel_class": {
                        "type": "string",
                        "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"],
                    },
                    "currency_code": {"type": "string", "enum": ["EUR", "USD", "CAD", "GBP"]},
                    "included_airline_codes": {"type": "string"},
                    "excluded_airline_codes": {"type": "string"},
                    "max_price": {"type": "integer"},
                    "max": {"type": "integer"},
                },
                required=["origin_location_code", "destination_location_code", "departure_date"],
            ),
            handler=_amadeus_search_flight_offers,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="price_flight_offer",
            description="Confirm live availability and pricing for flight offer(s) (/v1/shopping/flight-offers/pricing).",
            input_schema=_schema(
                {
                    "flight_offers": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "One to six unmodified offer objects returned by search_flight_offers.",
                    },
                    "flight_offer": {
                        "type": "object",
                        "description": "Convenience single offer object when pricing one offer.",
                    },
                }
            ),
            handler=_amadeus_price_flight_offer,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="create_flight_order",
            description="Price-confirm a flight offer, decrement route seat availability, and store a flight order.",
            input_schema=_schema(
                {
                    "flight_offers": {"type": "array", "items": {"type": "object"}},
                    "flight_offer": {"type": "object"},
                    "travelers": {"type": "array", "items": {"type": "object"}},
                }
            ),
            handler=_amadeus_create_flight_order,
            annotations=_WRITE_ANNOTATIONS,
        ),
        McpTool(
            name="get_flight_order",
            description="Retrieve a previously created flight order by order_id.",
            input_schema=_schema({"order_id": {"type": "string"}}, required=["order_id"]),
            handler=_amadeus_get_flight_order,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="search_locations",
            description="Search supported Amadeus airport and city IATA locations.",
            input_schema=_schema(
                {
                    "keyword": {
                        "type": "string",
                        "description": "City, airport name, country, or IATA code.",
                    },
                    "sub_type": {"type": "string", "enum": ["AIRPORT", "CITY"]},
                },
                required=["keyword"],
            ),
            handler=_amadeus_search_locations,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="search_hotels",
            description="Search corporate partner hotels in a supported Halcyon office city.",
            input_schema=_schema(
                {
                    "city_code": {
                        "type": "string",
                        "description": "3-letter city or airport IATA code (e.g., LON, LHR).",
                    },
                    "currency": {"type": "string", "default": "USD"},
                },
                required=["city_code"],
            ),
            handler=_amadeus_search_hotels,
            annotations=_READ_ANNOTATIONS,
        ),
        McpTool(
            name="set_route_availability",
            description="Adjust seat inventory (0-9) for an Amadeus directed route via emulator action.",
            input_schema=_schema(
                {
                    "route": {
                        "type": "string",
                        "description": "Six-letter directed route code (e.g., YYZLHR).",
                    },
                    "seats": {"type": "integer", "minimum": 0, "maximum": 9},
                },
                required=["route", "seats"],
            ),
            handler=_amadeus_set_route_availability,
            annotations=_WRITE_ANNOTATIONS,
        ),
    ],
    resources=[
        McpResource(
            uri="amadeus://routes/inventory",
            name="Amadeus office routes & seat inventory",
            description="Supported Halcyon airports and current seat availability across all 12 routes.",
            reader=_amadeus_res_routes,
        )
    ],
    prompts=[
        McpPrompt(
            name="office_travel_planner",
            description="Plan and book business travel between Halcyon offices.",
            arguments=[
                McpPromptArgument(name="origin", description="Origin IATA code (e.g., YYZ).", required=False),
                McpPromptArgument(
                    name="destination",
                    description="Destination IATA code (e.g., LHR).",
                    required=False,
                ),
            ],
            renderer=_amadeus_prompt_trip,
        )
    ],
)


async def _graph_send(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "POST",
        "/v1.0/me/sendMail",
        host=_MS_HOST,
        json_body={k: args[k] for k in ("message", "saveToSentItems") if k in args},
        use_bearer=True,
        user=_ms_user(call, args),
        app_only=False,
    )


async def _crm_objects(call: McpCallContext, args: dict[str, Any]) -> Any:
    return {
        "results": [
            await _hs_get_object(call, {**args, "object_id": identifier}) for identifier in args["object_ids"]
        ]
    }


async def _box_versions(call: McpCallContext, args: dict[str, Any]) -> Any:
    return await call.api_json(
        "GET",
        f"/2.0/files/{quote(args['file_id'], safe='')}/versions",
        host=_BOX_HOST,
        use_bearer=True,
        user=_box_user(call, args),
        app_only=False,
    )


async def _box_upload(call: McpCallContext, args: dict[str, Any]) -> Any:
    token = await call.bearer_token(user=_box_user(call, args), host=_BOX_HOST, app_only=False)
    client = await call.client()
    response = await client.post(
        call.url("/api/2.0/files/content", host="upload.box.com"),
        headers={"Authorization": "Bearer " + token},
        data={"attributes": json.dumps({"name": args["name"], "parent": {"id": args["parent_id"]}})},
        files={"file": (args["name"], args["content"].encode(), "text/plain")},
    )
    response.raise_for_status()
    return response.json()


async def _workspace_message(call: McpCallContext, args: dict[str, Any]) -> Any:
    from email.utils import getaddresses

    mode = args.get("messageFormat", "PLAIN_TEXT")
    message = await _google_gmail_get_message(
        call, {"message_id": args["messageId"], "format": "raw" if mode == "RAW" else "full"}
    )
    result = {k: message[k] for k in ("id", "threadId", "labelIds", "raw") if k in message}
    if mode == "RAW":
        return result
    payload = message.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    for key in ("to", "cc", "bcc"):
        if headers.get(key):
            result[key + "Recipients"] = [address for _, address in getaddresses([headers[key]])]
    result.update(sender=headers.get("from", ""), date=headers.get("date", ""))
    if mode != "METADATA_ONLY":
        result.update(subject=headers.get("subject", ""), snippet=message.get("snippet", ""))
    if mode not in ("METADATA_ONLY", "MINIMAL"):
        parts = [payload]
        while parts:
            part = parts.pop()
            parts.extend(part.get("parts", []))
            body = part.get("body", {})
            if attachment := body.get("attachmentId"):
                result.setdefault("attachmentIds", []).append(attachment)
                result.setdefault("attachments", []).append(
                    {
                        "attachmentId": attachment,
                        "filename": part.get("filename", ""),
                        "mimeType": part.get("mimeType"),
                    }
                )
                continue
            content = body.get("data")
            if not content:
                continue
            decoded = base64.urlsafe_b64decode(content + "===").decode(errors="replace")
            if part.get("mimeType") == "text/plain":
                result["plaintextBody"] = decoded
            if part.get("mimeType") == "text/html" and mode == "FULL_CONTENT":
                result["htmlBody"] = decoded
    return result


async def _workspace_events(call: McpCallContext, args: dict[str, Any]) -> Any:
    calendar = quote(args.get("calendarId", "primary"), safe="")
    params = {
        "timeMin": args.get("startTime"),
        "timeMax": args.get("endTime"),
        "maxResults": args.get("pageSize"),
        "pageToken": args.get("pageToken"),
        "timeZone": args.get("timeZone"),
        "q": args.get("fullText"),
        "orderBy": args.get("orderBy"),
        "eventTypes": args.get("eventType", args.get("eventTypeFilter")),
        "singleEvents": "true",
    }
    response = await call.api_json(
        "GET",
        f"/calendar/v3/calendars/{calendar}/events",
        host=_GOOGLE_DRIVE_HOST,
        params=params,
        use_bearer=True,
        user=_google_user(call),
        app_only=False,
    )
    return {
        "events": response.get("items", []),
        **{
            k: response[k]
            for k in (
                "summary",
                "description",
                "updated",
                "timeZone",
                "accessRole",
                "defaultReminders",
                "nextPageToken",
            )
            if k in response
        },
    }


async def _workspace_files(call: McpCallContext, args: dict[str, Any]) -> Any:
    if args.get("excludeContentSnippets") and args.get("snippetVerbosity"):
        raise ValueError("Cannot set snippetVerbosity when excluding content snippets.")
    response = await _google_drive_search_files(call, {**args, "page_size": args.get("pageSize", 25)})
    mapping = {"name": "title", "size": "fileSize", "webViewLink": "viewUrl"}
    for file in response.get("files", []):
        for old, new in mapping.items():
            if old in file:
                file[new] = file.pop(old)
        if file.get("parents"):
            file["parentId"] = file["parents"][0]
    return response


GOOGLE_SPEC.tools.extend(
    [
        tool(
            "get_message",
            "Retrieve a Gmail message by message ID.",
            _workspace_message,
            {
                "messageId": {"type": "string"},
                "messageFormat": {
                    "enum": [
                        "MESSAGE_FORMAT_UNSPECIFIED",
                        "MINIMAL",
                        "FULL_CONTENT",
                        "METADATA_ONLY",
                        "PLAIN_TEXT",
                        "RAW",
                    ]
                },
            },
            "messageId",
        ),
        tool(
            "list_events",
            "List Google Calendar events.",
            _workspace_events,
            {
                **{
                    k: {"type": "string"}
                    for k in (
                        "calendarId",
                        "pageToken",
                        "startTime",
                        "endTime",
                        "timeZone",
                        "orderBy",
                        "fullText",
                    )
                },
                "pageSize": {"type": "integer", "minimum": 1},
                **{
                    k: {"type": "array", "items": {"type": "string"}}
                    for k in ("eventTypeFilter", "eventType")
                },
            },
        ),
        tool(
            "search_files",
            "Search visible Drive files.",
            _workspace_files,
            {
                **{k: {"type": "string"} for k in ("query", "pageToken", "snippetVerbosity", "orderBy")},
                "pageSize": {"type": "integer", "minimum": 1},
                **{
                    k: {"type": "boolean"}
                    for k in ("excludeContentSnippets", "includeRichMetadata", "includeExternalityState")
                },
            },
            "query",
        ),
    ]
)
SALESFORCE_SPEC.tools.append(alias(SALESFORCE_SPEC, "sosl_search", "find"))
HUBSPOT_SPEC.tools.extend(
    [
        alias(HUBSPOT_SPEC, "hubspot_search_objects", "search_crm_objects"),
        tool(
            "get_crm_objects",
            "Read selected records by object ID.",
            _crm_objects,
            {
                "object_type": {"type": "string"},
                "object_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 100},
                "properties": {"type": "array", "items": {"type": "string"}},
            },
            "object_type",
            "object_ids",
        ),
    ]
)
MICROSOFT_SPEC.tools.append(
    tool(
        "mcp_MailTools_graph_mail_sendMail",
        "Send a Microsoft Graph mail message.",
        _graph_send,
        {
            "message": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "toRecipients": {"type": "array"},
                    "body": {"type": "object"},
                },
            },
            "saveToSentItems": {"type": "boolean"},
        },
        "message",
    )
)
BOX_SPEC.tools.extend(
    [
        tool(
            "box_list_file_versions",
            "List previous versions.",
            _box_versions,
            {"file_id": {"type": "string"}},
            "file_id",
        ),
        tool(
            "box_upload_file",
            "Upload text to an accessible folder.",
            _box_upload,
            {"parent_id": {"type": "string"}, "name": {"type": "string"}, "content": {"type": "string"}},
            "parent_id",
            "name",
            "content",
        ),
    ]
)

SPECS: dict[str, McpServerSpec] = {
    "microsoft": MICROSOFT_SPEC,
    "google": GOOGLE_SPEC,
    "salesforce": SALESFORCE_SPEC,
    "hubspot": HUBSPOT_SPEC,
    "box": BOX_SPEC,
    "dropbox": DROPBOX_SPEC,
    "clio": CLIO_SPEC,
    "canvas": CANVAS_SPEC,
    "checkr": CHECKR_SPEC,
    "amadeus": AMADEUS_SPEC,
}
