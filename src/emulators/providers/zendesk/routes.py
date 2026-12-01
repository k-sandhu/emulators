"""Zendesk Support JSON routes with tenant-aware visibility and immutable cursors."""

from __future__ import annotations

import base64
import copy
import json
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, url_for_host

HOST = "halcyon.zendesk.com"


def _error(status: int, message: str, code: str = "InvalidInput") -> EmulatorError:
    if status == 401:
        return EmulatorError(
            status,
            {"error": "Couldn't authenticate you", "description": message},
            headers={"WWW-Authenticate": 'Basic realm="Zendesk API"'},
        )
    if status == 404:
        return EmulatorError(status, {"error": "RecordNotFound", "description": message})
    return EmulatorError(status, {"error": code, "description": message})


def _decode(value: str) -> dict[str, Any] | None:
    try:
        raw = base64.urlsafe_b64decode(value.encode() + b"=" * (-len(value) % 4))
        result = json.loads(raw)
        return result if isinstance(result, dict) else None
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _actor(request: Request, ctx: ProviderContext) -> tuple[dict[str, Any], bool]:
    token = bearer_token(request)
    user_id: str | None = None
    if token:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            raise _error(401, "Invalid or expired token")
        user_id = grant.user_id
    else:
        basic = basic_credentials(request)
        if basic is None or not basic[0] or basic[1] != "zendesk-dev-token":
            raise _error(401, "Invalid credentials")
        email = basic[0].removesuffix("/token")
        user_id = (ctx.world.person_by_email(email) or None).id if ctx.world.person_by_email(email) else None
        if user_id is None:
            raise _error(401, "Invalid credentials")
    row = next((u for u in ctx.store["users"] if user_id in (u["id"], u.get("_world"))), None)
    if row is None:
        raise _error(401, "User is not in this tenant")
    return row, row["role"] in ("agent", "admin")


def _public_user(row: dict[str, Any]) -> dict[str, Any]:
    return {k: copy.deepcopy(v) for k, v in row.items() if not k.startswith("_")}


def _public_ticket(ctx: ProviderContext, ticket: dict[str, Any], agent: bool) -> dict[str, Any]:
    result = {k: copy.deepcopy(v) for k, v in ticket.items() if not k.startswith("_")}
    if not agent:
        result["assignee_id"] = None
    comments = [c for c in ctx.store["comments"] if c["ticket_id"] == ticket["id"] and (agent or c["public"])]
    result["comment_count"] = len(comments)
    return result


def _visible(ctx: ProviderContext, actor: dict[str, Any], agent: bool, ticket: dict[str, Any]) -> bool:
    return (
        agent
        or ticket["requester_id"] == actor["id"]
        or ticket["organization_id"] == actor.get("organization_id")
    )


def _cursor(binding: str, offset: int) -> str:
    raw = json.dumps({"b": binding, "o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _offset(cursor: str, binding: str) -> int:
    data = _decode(cursor)
    if not data or data.get("b") != binding or not isinstance(data.get("o"), int) or data["o"] < 0:
        raise _error(400, "Invalid cursor", "InvalidCursor")
    return data["o"]


def _page(
    request: Request, ctx: ProviderContext, rows: list[dict[str, Any]], key: str
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str]]:
    raw_size = request.query_params.get("page[size]", request.query_params.get("per_page", "100"))
    try:
        size = max(1, min(100, int(raw_size)))
    except ValueError as err:
        raise _error(400, "page[size] must be an integer") from err
    binding = key + "|" + request.url.query.split("&page[after]=")[0].split("&page[before]=")[0]
    if request.query_params.get("page[after]"):
        offset = _offset(request.query_params["page[after]"], binding)
    elif request.query_params.get("page[before]"):
        offset = max(0, _offset(request.query_params["page[before]"], binding) - size)
    else:
        offset = 0
    selected = rows[offset : offset + size]
    after = _cursor(binding, offset + size) if offset + size < len(rows) else None
    before = _cursor(binding, max(0, offset - size)) if offset > 0 else None
    params = [
        (k, v) for k, v in request.query_params.multi_items() if k not in ("page[after]", "page[before]")
    ]
    links = {}
    if after:
        links["next"] = (
            str(request.url).split("?", 1)[0]
            + "?"
            + "&".join(f"{quote(k)}={quote(v)}" for k, v in [*params, ("page[after]", after)])
        )
    if before:
        links["prev"] = (
            str(request.url).split("?", 1)[0]
            + "?"
            + "&".join(f"{quote(k)}={quote(v)}" for k, v in [*params, ("page[before]", before)])
        )
    return selected, {"has_more": bool(after), "after_cursor": after, "before_cursor": before}, links


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError) as err:
        raise _error(400, "Invalid JSON body") from err
    if not isinstance(body, dict):
        raise _error(400, "Request body must be an object")
    return body


def _ticket(ctx: ProviderContext, value: str) -> dict[str, Any]:
    try:
        row = ctx.store["tickets"].get(value)
    except (TypeError, ValueError):
        row = None
    if row is None:
        raise _error(404, "Ticket not found")
    return row


def _request_view(ticket: dict[str, Any]) -> dict[str, Any]:
    """Return the Requests API allowlist, which intentionally omits agent fields."""
    return {
        "id": ticket["id"],
        "url": ticket["url"].replace("/tickets/", "/requests/"),
        "subject": ticket["subject"],
        "status": ticket["status"],
        "priority": ticket["priority"],
        "type": ticket["type"],
        "description": ticket["description"],
        "requester_id": ticket["requester_id"],
        "organization_id": ticket["organization_id"],
        "created_at": ticket["created_at"],
        "updated_at": ticket["updated_at"],
        "via": ticket["via"],
        "is_public": ticket["is_public"],
        "collaborator_ids": ticket["collaborator_ids"],
        "custom_fields": ticket["custom_fields"],
        "can_comment": True,
    }


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/api/v2/tickets.json")
    async def list_tickets(request: Request) -> Any:
        actor, agent = _actor(request, ctx)
        if not agent:
            raise _error(403, "Agents only", "Forbidden")
        rows = [t for t in ctx.store["tickets"] if _visible(ctx, actor, agent, t)]
        sort = request.query_params.get("sort", "id")
        reverse = sort.startswith("-")
        sort = sort.removeprefix("-")
        if sort not in {"id", "updated_at", "status"}:
            raise _error(400, "Invalid sort field")
        rows.sort(key=lambda t: (t.get(sort), t["id"]), reverse=reverse)
        page, meta, links = _page(request, ctx, rows, "tickets:" + str(actor["id"]) + ":" + str(agent))
        return {"tickets": [_public_ticket(ctx, t, agent) for t in page], "meta": meta, "links": links}

    @app.post("/api/v2/tickets.json", status_code=201)
    async def create_ticket(request: Request) -> Any:
        actor, agent = _actor(request, ctx)
        if not agent:
            raise _error(403, "Agents only", "Forbidden")
        body = await _json(request)
        data = body.get("ticket")
        if not isinstance(data, dict) or not isinstance(data.get("subject"), str) or not data["subject"]:
            raise _error(422, "Ticket subject is required", "ValidationFailed")
        if not agent:
            requester_id = actor["id"]
            assignee_id = None
        else:
            requester = data.get("requester_id", actor["id"])
            requester_id = int(requester) if str(requester).isdigit() else actor["id"]
            assignee_id = data.get("assignee_id")
        sequence = len(ctx.store["tickets"].ids()) + 1
        ticket_id = 900_000_000 + sequence
        stamp = ctx.clock.now().isoformat().replace("+00:00", "Z")
        ticket = {
            "id": ticket_id,
            "url": url_for_host(request, ctx, HOST, f"/api/v2/tickets/{ticket_id}.json"),
            "external_id": None,
            "via": {"channel": "api"},
            "created_at": stamp,
            "updated_at": stamp,
            "generated_timestamp": int(ctx.clock.now().timestamp()),
            "type": data.get("type", "incident"),
            "subject": data["subject"],
            "raw_subject": data["subject"],
            "description": data.get("description", ""),
            "priority": data.get("priority"),
            "status": data.get("status", "new"),
            "requester_id": requester_id,
            "submitter_id": actor["id"],
            "assignee_id": assignee_id,
            "group_id": None,
            "organization_id": actor.get("organization_id"),
            "collaborator_ids": [],
            "follower_ids": [],
            "tags": data.get("tags", []),
            "custom_fields": data.get("custom_fields", []),
            "satisfaction_rating": None,
            "sharing_agreement_ids": [],
            "problem_id": None,
            "has_incidents": False,
            "is_public": True,
            "_world": None,
        }
        ctx.store["tickets"].put(ticket)
        comment = data.get("comment")
        if isinstance(comment, dict) and isinstance(comment.get("body"), str):
            ctx.store["comments"].put(
                {
                    "id": 900_000_000 + sequence,
                    "ticket_id": ticket_id,
                    "author_id": actor["id"],
                    "body": comment["body"],
                    "html_body": f"<p>{comment['body']}</p>",
                    "plain_body": comment["body"],
                    "public": comment.get("public", True) is not False,
                    "created_at": stamp,
                    "_world": None,
                }
            )
        return {"ticket": _public_ticket(ctx, ticket, agent)}

    @app.get("/api/v2/tickets/{ticket_id}.json")
    async def get_ticket(ticket_id: str, request: Request) -> Any:
        actor, agent = _actor(request, ctx)
        if not agent:
            raise _error(403, "Agents only", "Forbidden")
        ticket = _ticket(ctx, ticket_id)
        if not _visible(ctx, actor, agent, ticket):
            raise _error(404, "Ticket not found")
        return {"ticket": _public_ticket(ctx, ticket, agent)}

    @app.put("/api/v2/tickets/{ticket_id}.json")
    async def update_ticket(ticket_id: str, request: Request) -> Any:
        actor, agent = _actor(request, ctx)
        if not agent:
            raise _error(403, "Agents only", "Forbidden")
        ticket = _ticket(ctx, ticket_id)
        if not agent or not _visible(ctx, actor, agent, ticket):
            raise _error(404 if not _visible(ctx, actor, agent, ticket) else 403, "Ticket cannot be updated")
        body = await _json(request)
        data = body.get("ticket")
        if not isinstance(data, dict):
            raise _error(422, "ticket must be an object", "ValidationFailed")
        for field in (
            "subject",
            "description",
            "priority",
            "status",
            "type",
            "tags",
            "assignee_id",
            "requester_id",
        ):
            if field in data:
                ticket[field] = data[field]
        ticket["updated_at"] = ctx.clock.now().isoformat().replace("+00:00", "Z")
        comment = data.get("comment")
        if isinstance(comment, dict) and isinstance(comment.get("body"), str):
            ctx.store["comments"].put(
                {
                    "id": 900_100_000 + len(ctx.store["comments"].ids()),
                    "ticket_id": ticket["id"],
                    "author_id": actor["id"],
                    "body": comment["body"],
                    "html_body": f"<p>{comment['body']}</p>",
                    "plain_body": comment["body"],
                    "public": comment.get("public", True) is not False,
                    "created_at": ticket["updated_at"],
                    "_world": None,
                }
            )
        return {"ticket": _public_ticket(ctx, ticket, agent)}

    @app.get("/api/v2/tickets/{ticket_id}/comments.json")
    async def comments(ticket_id: str, request: Request) -> Any:
        actor, agent = _actor(request, ctx)
        if not agent:
            raise _error(403, "Agents only", "Forbidden")
        ticket = _ticket(ctx, ticket_id)
        if not _visible(ctx, actor, agent, ticket):
            raise _error(404, "Ticket not found")
        rows = [c for c in ctx.store["comments"] if c["ticket_id"] == ticket["id"] and (agent or c["public"])]
        return {
            "comments": [{k: copy.deepcopy(v) for k, v in c.items() if not k.startswith("_")} for c in rows],
            "count": len(rows),
            "next_page": None,
            "previous_page": None,
        }

    @app.get("/api/v2/requests/{request_id}.json")
    async def get_request(request_id: str, request: Request) -> Any:
        actor, _ = _actor(request, ctx)
        ticket = _ticket(ctx, request_id)
        if ticket["requester_id"] != actor["id"]:
            raise _error(404, "Request not found")
        return {"request": _request_view(ticket)}

    @app.get("/api/v2/requests/{request_id}/comments.json")
    async def request_comments(request_id: str, request: Request) -> Any:
        actor, _ = _actor(request, ctx)
        ticket = _ticket(ctx, request_id)
        if ticket["requester_id"] != actor["id"]:
            raise _error(404, "Request not found")
        rows = [c for c in ctx.store["comments"] if c["ticket_id"] == ticket["id"] and c["public"]]
        return {
            "comments": [{k: copy.deepcopy(v) for k, v in c.items() if not k.startswith("_")} for c in rows],
            "count": len(rows),
            "next_page": None,
            "previous_page": None,
        }

    @app.get("/api/v2/users.json")
    async def list_users(request: Request) -> Any:
        _actor(request, ctx)
        rows = list(ctx.store["users"])
        page, meta, links = _page(request, ctx, rows, "users")
        return {"users": [_public_user(u) for u in page], "meta": meta, "links": links}

    @app.get("/api/v2/users/{user_id}.json")
    async def get_user(user_id: str, request: Request) -> Any:
        _actor(request, ctx)
        row = ctx.store["users"].get(user_id)
        if row is None:
            raise _error(404, "User not found")
        return {"user": _public_user(row)}

    @app.get("/api/v2/organizations.json")
    async def list_organizations(request: Request) -> Any:
        _actor(request, ctx)
        rows = list(ctx.store["organizations"])
        page, meta, links = _page(request, ctx, rows, "organizations")
        return {
            "organizations": [
                {k: copy.deepcopy(v) for k, v in o.items() if not k.startswith("_")} for o in page
            ],
            "meta": meta,
            "links": links,
        }

    @app.get("/api/v2/organizations/{org_id}.json")
    async def get_organization(org_id: str, request: Request) -> Any:
        _actor(request, ctx)
        row = ctx.store["organizations"].get(org_id)
        if row is None:
            raise _error(404, "Organization not found")
        return {"organization": {k: copy.deepcopy(v) for k, v in row.items() if not k.startswith("_")}}

    @app.get("/api/v2/incremental/tickets/cursor.json")
    async def incremental(request: Request) -> Any:
        actor, agent = _actor(request, ctx)
        rows = [t for t in ctx.store["tickets"] if _visible(ctx, actor, agent, t)]
        rows.sort(key=lambda t: (t["updated_at"], t["id"]))
        cursor = request.query_params.get("cursor")
        if not cursor:
            start_time = request.query_params.get("start_time")
            if start_time is None:
                raise _error(400, "start_time is required", "ValidationFailed")
            try:
                int(start_time)
            except ValueError as err:
                raise _error(400, "start_time must be a Unix timestamp", "ValidationFailed") from err
        offset = _offset(cursor, "incremental:" + str(actor["id"]) + ":" + str(agent)) if cursor else 0
        try:
            size = max(1, min(1000, int(request.query_params.get("per_page", "1000"))))
        except ValueError as err:
            raise _error(400, "per_page must be an integer") from err
        page = rows[offset : offset + size]
        after = (
            _cursor("incremental:" + str(actor["id"]) + ":" + str(agent), offset + size)
            if offset + size < len(rows)
            else None
        )
        return {
            "tickets": [_public_ticket(ctx, t, agent) for t in page],
            "end_of_stream": after is None,
            "after_cursor": after,
            "after_url": str(request.url).split("?", 1)[0] + (f"?cursor={after}" if after else ""),
            "before_cursor": None,
            "before_url": None,
        }
