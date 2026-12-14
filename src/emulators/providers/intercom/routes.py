"""Intercom REST API v2.11 routes: admins, teams, contacts, conversations, help center, tickets, webhooks."""

from __future__ import annotations

import copy
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request

from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    WORKSPACE_ID,
    authenticate,
    can_access_team_scoped,
    dispatch_webhook,
    error,
    matches_query,
    paginate,
    public_record,
    require_visible,
    resolve_admin_by_ref,
    sort_records,
    strip_html,
)

_TICKET_STATES: dict[str, tuple[str, str, str, bool]] = {
    "1": ("1", "submitted", "Submitted", True),
    "submitted": ("1", "submitted", "Submitted", True),
    "2": ("2", "in_progress", "In Progress", True),
    "in_progress": ("2", "in_progress", "In Progress", True),
    "3": ("3", "waiting_on_customer", "Waiting on customer", True),
    "waiting_on_customer": ("3", "waiting_on_customer", "Waiting on customer", True),
    "4": ("4", "resolved", "Resolved", False),
    "resolved": ("4", "resolved", "Resolved", False),
}


def _next_id(ctx: ProviderContext, meta_key: str) -> str:
    with ctx.store.lock:
        nxt = int(ctx.store.meta.get(meta_key, 1000000))
        ctx.store.meta[meta_key] = nxt + 1
        return str(nxt)


def _bump_ts(ctx: ProviderContext, current_ts: int) -> int:
    return max(ctx.clock.timestamp(), int(current_ts) + 1)


def _conversation_summary(conv: Record) -> Record:
    out = public_record(conv)
    out.pop("conversation_parts", None)
    return out


def _conversation_detail(conv: Record, *, plaintext: bool = False) -> Record:
    out = copy.deepcopy(public_record(conv))
    if plaintext:
        source = out.get("source")
        if isinstance(source, dict) and isinstance(source.get("body"), str):
            source["body"] = strip_html(source["body"])
        parts_obj = out.get("conversation_parts")
        if isinstance(parts_obj, dict):
            for part in parts_obj.get("conversation_parts", []):
                if isinstance(part, dict) and isinstance(part.get("body"), str):
                    part["body"] = strip_html(part["body"])
    return out


def _resolve_contact(ctx: ProviderContext, ref: dict[str, Any]) -> Record | None:
    contacts = ctx.store.collection("contacts")
    cid = ref.get("id") or ref.get("intercom_user_id")
    if cid:
        found = contacts.get(str(cid))
        if found is not None:
            return found
    ext_id = ref.get("external_id") or ref.get("user_id")
    if ext_id:
        found = contacts.first(external_id=str(ext_id))
        if found is not None:
            return found
    email = ref.get("email")
    if isinstance(email, str) and email.strip():
        needle = email.strip().lower()
        for c in contacts:
            if str(c.get("email") or "").lower() == needle:
                return c
    return None


def _parse_int_or_none(value: Any, field: str) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError) as exc:
        raise error(400, "parameter_invalid", f"Invalid integer value for '{field}'.") from exc


def _create_conversation_record(
    ctx: ProviderContext,
    contact: Record,
    body_text: str,
    *,
    subject: str = "",
    team_assignee_id: int | None = None,
    admin_assignee_id: int | None = None,
    priority: str = "not_priority",
) -> Record:
    now = ctx.clock.timestamp()
    conv_id = _next_id(ctx, "next_conversation_id")
    html_body = body_text if body_text.lstrip().startswith("<") else f"<p>{body_text}</p>"
    title = subject.strip() or strip_html(html_body)[:80]
    teammates = [{"type": "admin", "id": str(admin_assignee_id)}] if admin_assignee_id is not None else []
    conv: Record = {
        "type": "conversation",
        "id": conv_id,
        "conversation_id": conv_id,
        "title": title,
        "created_at": now,
        "updated_at": now,
        "waiting_since": now,
        "snoozed_until": None,
        "open": True,
        "state": "open",
        "read": False,
        "priority": priority,
        "admin_assignee_id": admin_assignee_id,
        "team_assignee_id": team_assignee_id,
        "tags": {"type": "tag.list", "tags": []},
        "conversation_rating": None,
        "source": {
            "type": "conversation",
            "id": f"src_{conv_id}",
            "delivered_as": "customer_initiated",
            "subject": title,
            "body": html_body,
            "author": {
                "type": contact.get("role", "user"),
                "id": contact["id"],
                "name": contact.get("name"),
                "email": contact.get("email"),
            },
            "attachments": [],
            "url": None,
            "redacted": False,
        },
        "contacts": {
            "type": "contact.list",
            "contacts": [
                {
                    "type": "contact",
                    "id": contact["id"],
                    "external_id": contact.get("external_id"),
                }
            ],
        },
        "topics": {"type": "topic.list", "topics": [], "total_count": 0},
        "teammates": {"type": "admin.list", "teammates": teammates},
        "custom_attributes": {},
        "first_contact_reply": {"created_at": now, "type": "conversation", "url": None},
        "sla_applied": None,
        "statistics": {
            "type": "conversation_statistics",
            "time_to_assignment": None,
            "time_to_admin_reply": None,
            "time_to_first_close": None,
            "time_to_last_close": None,
            "median_time_to_reply": None,
            "first_contact_reply_at": now,
            "first_assignment_at": now if admin_assignee_id else None,
            "first_admin_reply_at": None,
            "first_close_at": None,
            "last_assignment_at": now if admin_assignee_id else None,
            "last_assignment_admin_reply_at": None,
            "last_contact_reply_at": now,
            "last_admin_reply_at": None,
            "last_close_at": None,
            "last_closed_by_id": None,
            "count_reopens": 0,
            "count_assignments": 1 if admin_assignee_id else 0,
            "count_conversation_parts": 0,
        },
        "conversation_parts": {
            "type": "conversation_part.list",
            "conversation_parts": [],
            "total_count": 0,
        },
    }
    ctx.store.collection("conversations").put(conv)
    return conv


def register_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # ------------------------------------------------------------------
    # Admins & Teams
    # ------------------------------------------------------------------
    @app.get("/admins")
    async def list_admins(request: Request) -> Record:
        authenticate(request, ctx)
        return {
            "type": "admin.list",
            "admins": [public_record(a) for a in ctx.store.collection("admins").values()],
        }

    @app.get("/admins/{admin_id}")
    async def get_admin(request: Request, admin_id: str) -> Record:
        authenticate(request, ctx)
        admin = ctx.store.collection("admins").get(admin_id)
        if admin is None:
            raise error(404, "not_found", "Admin Not Found")
        return public_record(admin)

    @app.get("/teams")
    async def list_teams(request: Request) -> Record:
        authenticate(request, ctx)
        return {
            "type": "team.list",
            "teams": [public_record(t) for t in ctx.store.collection("teams").values()],
        }

    @app.get("/teams/{team_id}")
    async def get_team(request: Request, team_id: str) -> Record:
        authenticate(request, ctx)
        team = ctx.store.collection("teams").get(team_id)
        if team is None:
            raise error(404, "not_found", "Team Not Found")
        return public_record(team)

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------
    @app.post("/contacts/search")
    async def search_contacts(request: Request, body: Record = Body(default={})) -> Record:
        authenticate(request, ctx)
        query = body.get("query")
        if query is not None and not isinstance(query, dict):
            raise error(400, "parameter_invalid", "'query' must be an object.")
        pagination = body.get("pagination") or {}
        per_page = int(pagination.get("per_page", 50))
        starting_after = pagination.get("starting_after")

        rows = [
            public_record(c) for c in ctx.store.collection("contacts").values() if matches_query(c, query)
        ]
        rows = sort_records(rows, body.get("sort"))
        return paginate(
            rows, per_page=per_page, starting_after=starting_after, list_type="list", data_key="data"
        )

    @app.get("/contacts")
    async def list_contacts(
        request: Request,
        per_page: int = 50,
        starting_after: str | None = None,
        page: int | None = None,
    ) -> Record:
        authenticate(request, ctx)
        rows = [public_record(c) for c in ctx.store.collection("contacts").values()]
        return paginate(
            rows,
            per_page=per_page,
            starting_after=starting_after,
            page_num=page,
            list_type="list",
            data_key="data",
        )

    @app.post("/contacts")
    async def create_contact(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        role = str(body.get("role") or ("user" if body.get("external_id") else "lead")).lower()
        if role not in ("user", "lead"):
            raise error(400, "parameter_invalid", "Contact role must be 'user' or 'lead'.")
        email = body.get("email")
        external_id = body.get("external_id")
        if not email and not external_id and not body.get("phone"):
            raise error(400, "parameter_invalid", "One of 'email', 'external_id', or 'phone' is required.")

        contacts = ctx.store.collection("contacts")
        if external_id and contacts.first(external_id=str(external_id)) is not None:
            raise error(409, "conflict", f"A contact with external_id '{external_id}' already exists.")

        now = ctx.clock.timestamp()
        cid = ctx.ids.hex(24)
        record: Record = {
            "type": "contact",
            "id": cid,
            "workspace_id": WORKSPACE_ID,
            "external_id": str(external_id) if external_id is not None else None,
            "role": role,
            "email": email,
            "phone": body.get("phone"),
            "name": body.get("name"),
            "avatar": body.get("avatar"),
            "owner_id": _parse_int_or_none(body.get("owner_id"), "owner_id"),
            "social_profiles": {"type": "list", "data": []},
            "has_hard_bounced": False,
            "marked_email_as_spam": False,
            "unsubscribed_from_emails": bool(body.get("unsubscribed_from_emails", False)),
            "created_at": now,
            "updated_at": now,
            "signed_up_at": body.get("signed_up_at") or (now if role == "user" else None),
            "last_seen_at": body.get("last_seen_at"),
            "last_replied_at": None,
            "last_contacted_at": None,
            "last_email_opened_at": None,
            "last_email_clicked_at": None,
            "language_override": body.get("language_override"),
            "browser": None,
            "browser_version": None,
            "browser_language": None,
            "os": None,
            "location": {"type": "location", "country": None, "region": None, "city": None},
            "custom_attributes": dict(body.get("custom_attributes") or {}),
            "tags": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{cid}/tags",
                "total_count": 0,
                "has_more": False,
            },
            "notes": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{cid}/notes",
                "total_count": 0,
                "has_more": False,
            },
            "companies": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{cid}/companies",
                "total_count": 0,
                "has_more": False,
            },
        }
        contacts.put(record)
        await dispatch_webhook(ctx, "contact.created", record)
        return public_record(record)

    @app.get("/contacts/{contact_id}")
    async def get_contact(request: Request, contact_id: str) -> Record:
        authenticate(request, ctx)
        contact = ctx.store.collection("contacts").get(contact_id)
        if contact is None:
            raise error(404, "not_found", "Contact Not Found")
        return public_record(contact)

    @app.put("/contacts/{contact_id}")
    async def update_contact(request: Request, contact_id: str, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        contact = ctx.store.collection("contacts").get(contact_id)
        if contact is None:
            raise error(404, "not_found", "Contact Not Found")

        if "role" in body:
            role = str(body["role"]).lower()
            if role not in ("user", "lead"):
                raise error(400, "parameter_invalid", "Contact role must be 'user' or 'lead'.")
            contact["role"] = role
        for key in (
            "external_id",
            "email",
            "phone",
            "name",
            "avatar",
            "unsubscribed_from_emails",
            "language_override",
            "signed_up_at",
            "last_seen_at",
        ):
            if key in body:
                contact[key] = body[key]
        if "owner_id" in body:
            contact["owner_id"] = _parse_int_or_none(body["owner_id"], "owner_id")
        if isinstance(body.get("custom_attributes"), dict):
            contact["custom_attributes"] = {
                **(contact.get("custom_attributes") or {}),
                **body["custom_attributes"],
            }
        contact["updated_at"] = _bump_ts(ctx, int(contact["updated_at"]))
        return public_record(contact)

    @app.delete("/contacts/{contact_id}")
    async def delete_contact(request: Request, contact_id: str) -> Record:
        authenticate(request, ctx)
        deleted = ctx.store.collection("contacts").delete(contact_id)
        if deleted is None:
            raise error(404, "not_found", "Contact Not Found")
        return {"id": contact_id, "object": "contact", "deleted": True}

    # ------------------------------------------------------------------
    # Conversations & Parts/Notes
    # ------------------------------------------------------------------
    @app.post("/conversations/search")
    async def search_conversations(request: Request, body: Record = Body(default={})) -> Record:
        actor = authenticate(request, ctx)
        query = body.get("query")
        if query is not None and not isinstance(query, dict):
            raise error(400, "parameter_invalid", "'query' must be an object.")
        pagination = body.get("pagination") or {}
        per_page = int(pagination.get("per_page", 20))
        starting_after = pagination.get("starting_after")

        visible = [
            c
            for c in ctx.store.collection("conversations").values()
            if can_access_team_scoped(actor, c) and matches_query(c, query)
        ]
        ordered = sort_records(visible, body.get("sort"))
        summaries = [_conversation_summary(c) for c in ordered]
        return paginate(
            summaries,
            per_page=per_page,
            starting_after=starting_after,
            list_type="conversation.list",
            data_key="conversations",
        )

    @app.get("/conversations")
    async def list_conversations(
        request: Request,
        per_page: int = 20,
        starting_after: str | None = None,
        page: int | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Record:
        actor = authenticate(request, ctx)
        visible = [
            c for c in ctx.store.collection("conversations").values() if can_access_team_scoped(actor, c)
        ]
        sort_spec = {"field": sort or "updated_at", "order": order or "descending"}
        ordered = sort_records(visible, sort_spec)
        summaries = [_conversation_summary(c) for c in ordered]
        return paginate(
            summaries,
            per_page=per_page,
            starting_after=starting_after,
            page_num=page,
            list_type="conversation.list",
            data_key="conversations",
        )

    @app.post("/conversations")
    async def create_conversation(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        from_obj = body.get("from")
        if not isinstance(from_obj, dict):
            raise error(400, "parameter_invalid", "'from' object is required.")
        contact = _resolve_contact(ctx, from_obj)
        if contact is None:
            raise error(404, "not_found", "Contact Not Found")
        msg_body = body.get("body")
        if not isinstance(msg_body, str) or not msg_body.strip():
            raise error(400, "parameter_invalid", "Conversation 'body' is required.")

        team_assignee_id = _parse_int_or_none(body.get("team_assignee_id"), "team_assignee_id")
        admin_assignee_id = _parse_int_or_none(body.get("admin_assignee_id"), "admin_assignee_id")
        conv = _create_conversation_record(
            ctx,
            contact,
            msg_body.strip(),
            subject=str(body.get("subject") or ""),
            team_assignee_id=team_assignee_id,
            admin_assignee_id=admin_assignee_id,
            priority=str(body.get("priority") or "not_priority"),
        )
        await dispatch_webhook(ctx, "conversation.user.created", conv)
        return {
            "type": "user_message",
            "id": conv["id"],
            "conversation_id": conv["id"],
            "created_at": conv["created_at"],
            "message_type": "inapp",
            "subject": conv["source"]["subject"],
            "body": conv["source"]["body"],
        }

    @app.get("/conversations/{conversation_id}")
    async def get_conversation(
        request: Request,
        conversation_id: str,
        display_as: str | None = None,
    ) -> Record:
        actor = authenticate(request, ctx)
        conv = require_visible(
            actor,
            ctx.store.collection("conversations").get(conversation_id),
            "Conversation",
        )
        return _conversation_detail(conv, plaintext=(display_as == "plaintext"))

    @app.put("/conversations/{conversation_id}")
    async def update_conversation(
        request: Request,
        conversation_id: str,
        body: Record = Body(...),
    ) -> Record:
        actor = authenticate(request, ctx)
        conv = require_visible(
            actor,
            ctx.store.collection("conversations").get(conversation_id),
            "Conversation",
        )
        if "read" in body:
            conv["read"] = bool(body["read"])
        if "title" in body:
            conv["title"] = str(body["title"])
        if "priority" in body:
            conv["priority"] = str(body["priority"])
        if "state" in body:
            state = str(body["state"]).lower()
            if state not in ("open", "closed", "snoozed"):
                raise error(400, "parameter_invalid", "Invalid conversation state.")
            conv["state"] = state
            conv["open"] = state == "open"
        if "admin_assignee_id" in body:
            conv["admin_assignee_id"] = _parse_int_or_none(body["admin_assignee_id"], "admin_assignee_id")
        if "team_assignee_id" in body:
            conv["team_assignee_id"] = _parse_int_or_none(body["team_assignee_id"], "team_assignee_id")
        if isinstance(body.get("custom_attributes"), dict):
            conv["custom_attributes"] = {
                **(conv.get("custom_attributes") or {}),
                **body["custom_attributes"],
            }
        conv["updated_at"] = _bump_ts(ctx, int(conv["updated_at"]))
        return _conversation_detail(conv)

    @app.post("/conversations/{conversation_id}/reply")
    async def reply_conversation(
        request: Request,
        conversation_id: str,
        body: Record = Body(...),
    ) -> Record:
        actor = authenticate(request, ctx)
        conv = require_visible(
            actor,
            ctx.store.collection("conversations").get(conversation_id),
            "Conversation",
        )

        message_type = str(body.get("message_type") or "comment").lower()
        if message_type not in ("comment", "note", "close", "open", "assignment", "snoozed"):
            raise error(400, "parameter_invalid", f"Unsupported message_type '{message_type}'.")

        sender_type = str(body.get("type") or "admin").lower()
        raw_body = body.get("body")
        if message_type in ("comment", "note") and (not isinstance(raw_body, str) or not raw_body.strip()):
            raise error(400, "parameter_invalid", f"Reply body is required for '{message_type}'.")

        if sender_type == "admin":
            admin_ref = body.get("admin_id")
            sender = resolve_admin_by_ref(ctx, str(admin_ref)) if admin_ref else actor
            if sender is None:
                raise error(404, "not_found", "Admin Not Found")
            author = {
                "id": sender["id"],
                "type": "admin",
                "name": sender["name"],
                "email": sender["email"],
            }
        elif sender_type in ("user", "contact", "lead"):
            if message_type == "note":
                raise error(400, "parameter_invalid", "Only admins can add internal notes.")
            contact = _resolve_contact(ctx, body)
            if contact is None:
                # Default to conversation's first contact if caller did not pass contact reference
                first_contacts = (conv.get("contacts") or {}).get("contacts") or []
                contact = (
                    ctx.store.collection("contacts").get(first_contacts[0]["id"]) if first_contacts else None
                )
            if contact is None:
                raise error(404, "not_found", "Contact Not Found")
            author = {
                "id": contact["id"],
                "type": contact.get("role", "user"),
                "name": contact.get("name"),
                "email": contact.get("email"),
            }
        else:
            raise error(400, "parameter_invalid", f"Unsupported reply author type '{sender_type}'.")

        now = _bump_ts(ctx, int(conv["updated_at"]))
        parts_list = conv["conversation_parts"]["conversation_parts"]
        part_id = f"{conv['id']}{len(parts_list) + 1:02d}"
        html_body: str | None = None
        if isinstance(raw_body, str) and raw_body.strip():
            text = raw_body.strip()
            html_body = text if text.lstrip().startswith("<") else f"<p>{text}</p>"

        assigned_to = None
        if "assignee_id" in body and body["assignee_id"] is not None:
            assignee_int = _parse_int_or_none(body["assignee_id"], "assignee_id")
            conv["admin_assignee_id"] = assignee_int
            assigned_to = {"type": "admin", "id": str(assignee_int)}
        if "team_assignee_id" in body:
            conv["team_assignee_id"] = _parse_int_or_none(body["team_assignee_id"], "team_assignee_id")

        if message_type == "close":
            conv["state"] = "closed"
            conv["open"] = False
            conv["waiting_since"] = None
        elif message_type == "open":
            conv["state"] = "open"
            conv["open"] = True
            conv["snoozed_until"] = None
        elif message_type == "snoozed":
            conv["state"] = "snoozed"
            conv["open"] = False
            conv["snoozed_until"] = _parse_int_or_none(body.get("snoozed_until"), "snoozed_until") or (
                now + 3600
            )

        part: Record = {
            "type": "conversation_part",
            "id": part_id,
            "part_type": message_type,
            "body": html_body,
            "created_at": now,
            "updated_at": now,
            "notified_at": now,
            "assigned_to": assigned_to,
            "author": author,
            "attachments": list(body.get("attachment_urls") or []),
            "external_id": None,
            "redacted": False,
        }
        parts_list.append(part)
        conv["conversation_parts"]["total_count"] = len(parts_list)
        conv["updated_at"] = now
        stats = conv.get("statistics")
        if isinstance(stats, dict):
            stats["count_conversation_parts"] = len(parts_list)
            if sender_type == "admin" and message_type == "comment":
                stats["last_admin_reply_at"] = now
            elif sender_type != "admin":
                stats["last_contact_reply_at"] = now

        topic_map = {
            ("admin", "comment"): "conversation.admin.replied",
            ("admin", "note"): "conversation.admin.noted",
            ("admin", "close"): "conversation.admin.closed",
            ("admin", "open"): "conversation.admin.opened",
            ("admin", "assignment"): "conversation.admin.assigned",
            ("admin", "snoozed"): "conversation.admin.snoozed",
        }
        topic = (
            topic_map.get((sender_type, message_type), "conversation.admin.replied")
            if sender_type == "admin"
            else "conversation.user.replied"
        )
        await dispatch_webhook(ctx, topic, conv)
        return _conversation_detail(conv)

    # ------------------------------------------------------------------
    # Help Center Collections & Articles
    # ------------------------------------------------------------------
    @app.get("/help_center/collections")
    async def list_collections(
        request: Request,
        per_page: int = 50,
        starting_after: str | None = None,
        page: int | None = None,
    ) -> Record:
        authenticate(request, ctx)
        rows = [public_record(c) for c in ctx.store.collection("help_center_collections").values()]
        return paginate(
            rows,
            per_page=per_page,
            starting_after=starting_after,
            page_num=page,
            list_type="list",
            data_key="data",
        )

    @app.post("/help_center/collections")
    async def create_collection(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise error(400, "parameter_invalid", "Collection 'name' is required.")
        now = ctx.clock.timestamp()
        cid = _next_id(ctx, "next_collection_id")
        desc = str(body.get("description") or "")
        colls = ctx.store.collection("help_center_collections")
        record: Record = {
            "id": cid,
            "workspace_id": WORKSPACE_ID,
            "name": name.strip(),
            "description": desc,
            "created_at": now,
            "updated_at": now,
            "url": f"https://intercom.help/{ctx.world.org.slug}/en/collections/{cid}",
            "icon": body.get("icon") or "book-bookmark",
            "order": len(colls) + 1,
            "default_locale": str(body.get("default_locale") or "en"),
            "translated_content": body.get("translated_content")
            or {
                "type": "group_translated_content",
                "en": {"type": "group_content", "name": name.strip(), "description": desc},
            },
            "parent_id": body.get("parent_id"),
            "help_center_id": int(body.get("help_center_id") or 1),
        }
        colls.put(record)
        return public_record(record)

    @app.get("/help_center/collections/{collection_id}")
    async def get_collection(request: Request, collection_id: str) -> Record:
        authenticate(request, ctx)
        coll = ctx.store.collection("help_center_collections").get(collection_id)
        if coll is None:
            raise error(404, "not_found", "Collection Not Found")
        return public_record(coll)

    @app.put("/help_center/collections/{collection_id}")
    async def update_collection(request: Request, collection_id: str, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        coll = ctx.store.collection("help_center_collections").get(collection_id)
        if coll is None:
            raise error(404, "not_found", "Collection Not Found")
        for key in ("name", "description", "icon", "parent_id", "default_locale"):
            if key in body:
                coll[key] = body[key]
        coll["updated_at"] = _bump_ts(ctx, int(coll["updated_at"]))
        return public_record(coll)

    @app.delete("/help_center/collections/{collection_id}")
    async def delete_collection(request: Request, collection_id: str) -> Record:
        authenticate(request, ctx)
        deleted = ctx.store.collection("help_center_collections").delete(collection_id)
        if deleted is None:
            raise error(404, "not_found", "Collection Not Found")
        return {"id": collection_id, "object": "collection", "deleted": True}

    @app.get("/articles/search")
    async def search_articles(
        request: Request,
        phrase: str | None = None,
        state: str | None = None,
        help_center_id: int | None = None,
        per_page: int = 50,
        starting_after: str | None = None,
        page: int | None = None,
    ) -> Record:
        authenticate(request, ctx)
        needle = (phrase or "").strip().lower()
        state_filter = (state or "").strip().lower()
        colls_by_id = {c["id"]: c for c in ctx.store.collection("help_center_collections").values()}

        matched: list[Record] = []
        for art in ctx.store.collection("articles").values():
            if state_filter and state_filter != "all" and str(art.get("state", "")).lower() != state_filter:
                continue
            if help_center_id is not None:
                parent_coll = colls_by_id.get(str(art.get("parent_id")))
                if parent_coll is None or int(parent_coll.get("help_center_id", 1)) != help_center_id:
                    continue
            if needle:
                haystack = " ".join(
                    [
                        str(art.get("title") or ""),
                        str(art.get("description") or ""),
                        strip_html(str(art.get("body") or "")),
                    ]
                ).lower()
                if needle not in haystack:
                    continue
            matched.append(public_record(art))

        paged = paginate(
            matched,
            per_page=per_page,
            starting_after=starting_after,
            page_num=page,
            list_type="list",
            data_key="articles",
        )
        articles_page = paged.pop("articles")
        highlights = [
            {
                "article_id": a["id"],
                "highlighted_title": [{"type": "highlight", "text": a["title"]}],
                "highlighted_summary": [{"type": "plain", "text": a.get("description") or ""}],
            }
            for a in articles_page
        ]
        return {
            "type": "list",
            "total_count": paged["total_count"],
            "data": {"articles": articles_page, "highlights": highlights},
            "pages": paged["pages"],
        }

    @app.get("/articles")
    async def list_articles(
        request: Request,
        per_page: int = 50,
        starting_after: str | None = None,
        page: int | None = None,
    ) -> Record:
        authenticate(request, ctx)
        rows = [public_record(a) for a in ctx.store.collection("articles").values()]
        return paginate(
            rows,
            per_page=per_page,
            starting_after=starting_after,
            page_num=page,
            list_type="list",
            data_key="data",
        )

    @app.post("/articles")
    async def create_article(request: Request, body: Record = Body(...)) -> Record:
        actor = authenticate(request, ctx)
        title = body.get("title")
        if not isinstance(title, str) or not title.strip():
            raise error(400, "parameter_invalid", "Article 'title' is required.")
        state = str(body.get("state") or "draft").lower()
        if state not in ("published", "draft"):
            raise error(400, "parameter_invalid", "Article state must be 'published' or 'draft'.")

        author_id = _parse_int_or_none(body.get("author_id"), "author_id") or int(actor["id"])
        parent_id = _parse_int_or_none(body.get("parent_id"), "parent_id")
        now = ctx.clock.timestamp()
        art_id = _next_id(ctx, "next_article_id")
        desc = str(body.get("description") or "")
        art_body = str(body.get("body") or "")
        url = f"https://intercom.help/{ctx.world.org.slug}/en/articles/{art_id}"
        record: Record = {
            "id": art_id,
            "type": "article",
            "workspace_id": WORKSPACE_ID,
            "title": title.strip(),
            "description": desc,
            "body": art_body,
            "author_id": author_id,
            "state": state,
            "created_at": now,
            "updated_at": now,
            "url": url,
            "parent_id": parent_id,
            "parent_ids": [parent_id] if parent_id is not None else [],
            "parent_type": body.get("parent_type") or ("collection" if parent_id is not None else None),
            "default_locale": "en",
            "translated_content": {
                "type": "article_translated_content",
                "en": {
                    "type": "article_content",
                    "title": title.strip(),
                    "description": desc,
                    "body": art_body,
                    "author_id": author_id,
                    "state": state,
                    "created_at": now,
                    "updated_at": now,
                    "url": url,
                },
            },
            "statistics": {
                "type": "article_statistics",
                "conversations": 0,
                "views": 0,
                "conversions": 0,
                "reactions": 0,
                "happy_reaction_percentage": 0.0,
                "neutral_reaction_percentage": 0.0,
                "sad_reaction_percentage": 0.0,
            },
        }
        ctx.store.collection("articles").put(record)
        return public_record(record)

    @app.get("/articles/{article_id}")
    async def get_article(request: Request, article_id: str) -> Record:
        authenticate(request, ctx)
        art = ctx.store.collection("articles").get(article_id)
        if art is None:
            raise error(404, "not_found", "Article Not Found")
        return public_record(art)

    @app.put("/articles/{article_id}")
    async def update_article(request: Request, article_id: str, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        art = ctx.store.collection("articles").get(article_id)
        if art is None:
            raise error(404, "not_found", "Article Not Found")
        if "state" in body:
            state = str(body["state"]).lower()
            if state not in ("published", "draft"):
                raise error(400, "parameter_invalid", "Article state must be 'published' or 'draft'.")
            art["state"] = state
        for key in ("title", "description", "body", "parent_type"):
            if key in body:
                art[key] = body[key]
        if "author_id" in body:
            art["author_id"] = _parse_int_or_none(body["author_id"], "author_id")
        if "parent_id" in body:
            pid = _parse_int_or_none(body["parent_id"], "parent_id")
            art["parent_id"] = pid
            art["parent_ids"] = [pid] if pid is not None else []
        art["updated_at"] = _bump_ts(ctx, int(art["updated_at"]))
        return public_record(art)

    @app.delete("/articles/{article_id}")
    async def delete_article(request: Request, article_id: str) -> Record:
        authenticate(request, ctx)
        deleted = ctx.store.collection("articles").delete(article_id)
        if deleted is None:
            raise error(404, "not_found", "Article Not Found")
        return {"id": article_id, "object": "article", "deleted": True}

    # ------------------------------------------------------------------
    # Tickets
    # ------------------------------------------------------------------
    @app.post("/tickets/search")
    async def search_tickets(request: Request, body: Record = Body(default={})) -> Record:
        actor = authenticate(request, ctx)
        query = body.get("query")
        if query is not None and not isinstance(query, dict):
            raise error(400, "parameter_invalid", "'query' must be an object.")
        pagination = body.get("pagination") or {}
        per_page = int(pagination.get("per_page", 20))
        starting_after = pagination.get("starting_after")

        visible = [
            public_record(t)
            for t in ctx.store.collection("tickets").values()
            if can_access_team_scoped(actor, t) and matches_query(t, query)
        ]
        ordered = sort_records(visible, body.get("sort"))
        return paginate(
            ordered,
            per_page=per_page,
            starting_after=starting_after,
            list_type="ticket.list",
            data_key="tickets",
        )

    @app.get("/tickets")
    async def list_tickets(
        request: Request,
        per_page: int = 20,
        starting_after: str | None = None,
        page: int | None = None,
    ) -> Record:
        actor = authenticate(request, ctx)
        visible = [
            public_record(t)
            for t in ctx.store.collection("tickets").values()
            if can_access_team_scoped(actor, t)
        ]
        ordered = sort_records(visible, {"field": "updated_at", "order": "descending"})
        return paginate(
            ordered,
            per_page=per_page,
            starting_after=starting_after,
            page_num=page,
            list_type="ticket.list",
            data_key="tickets",
        )

    @app.post("/tickets")
    async def create_ticket(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        attrs = body.get("ticket_attributes")
        if not isinstance(attrs, dict) or not attrs.get("_default_title_"):
            raise error(400, "parameter_invalid", "'ticket_attributes._default_title_' is required.")

        raw_contacts = body.get("contacts") or []
        resolved_contacts: list[Record] = []
        if isinstance(raw_contacts, list):
            for entry in raw_contacts:
                if not isinstance(entry, dict):
                    continue
                contact = _resolve_contact(ctx, entry)
                if contact is not None:
                    resolved_contacts.append(
                        {
                            "type": "contact",
                            "id": contact["id"],
                            "external_id": contact.get("external_id"),
                        }
                    )

        assignment = body.get("assignment") if isinstance(body.get("assignment"), dict) else {}
        admin_assignee = body.get("admin_assignee_id", assignment.get("admin_id"))
        team_assignee = body.get("team_assignee_id", assignment.get("team_id"))
        now = ctx.clock.timestamp()
        tid = _next_id(ctx, "next_ticket_id")
        ticket_type_id = str(body.get("ticket_type_id") or "1")
        state_key = str(body.get("ticket_state_id") or body.get("state") or "submitted").lower()
        sid, cat, label, is_open = _TICKET_STATES.get(state_key, ("1", "submitted", "Submitted", True))

        record: Record = {
            "type": "ticket",
            "id": tid,
            "ticket_id": f"TKT-{tid}",
            "category": str(body.get("category") or "Customer"),
            "ticket_attributes": dict(attrs),
            "ticket_state": {
                "type": "ticket_state",
                "id": sid,
                "category": cat,
                "internal_label": label,
                "external_label": label,
            },
            "ticket_type": {
                "type": "ticket_type",
                "category": "Customer",
                "created_at": int(ctx.world.anchor.timestamp()),
                "ticket_type_attributes": {
                    "type": "ticket_type_attributes.list",
                    "ticket_type_attributes": [],
                },
                "id": ticket_type_id,
                "name": "Client Support Request",
                "description": "General client inquiry or support case",
                "icon": "🎟️",
                "workspace_id": WORKSPACE_ID,
                "archived": False,
            },
            "contacts": {"type": "contact.list", "contacts": resolved_contacts},
            "admin_assignee_id": str(admin_assignee) if admin_assignee is not None else None,
            "team_assignee_id": str(team_assignee) if team_assignee is not None else None,
            "created_at": now,
            "updated_at": now,
            "open": is_open,
            "snoozed_until": None,
            "linked_objects": {"type": "list", "total_count": 0, "has_more": False, "data": []},
            "ticket_parts": {"type": "ticket_part.list", "ticket_parts": [], "total_count": 0},
            "is_shared": bool(body.get("is_shared", True)),
        }
        ctx.store.collection("tickets").put(record)
        await dispatch_webhook(ctx, "ticket.created", record)
        return public_record(record)

    @app.get("/tickets/{ticket_id}")
    async def get_ticket(request: Request, ticket_id: str) -> Record:
        actor = authenticate(request, ctx)
        ticket = require_visible(actor, ctx.store.collection("tickets").get(ticket_id), "Ticket")
        return public_record(ticket)

    @app.put("/tickets/{ticket_id}")
    async def update_ticket(request: Request, ticket_id: str, body: Record = Body(...)) -> Record:
        actor = authenticate(request, ctx)
        ticket = require_visible(actor, ctx.store.collection("tickets").get(ticket_id), "Ticket")

        if isinstance(body.get("ticket_attributes"), dict):
            ticket["ticket_attributes"] = {
                **(ticket.get("ticket_attributes") or {}),
                **body["ticket_attributes"],
            }
        state_in = body.get("ticket_state_id") or body.get("state")
        if state_in is not None:
            key = str(state_in).lower()
            if key not in _TICKET_STATES:
                raise error(400, "parameter_invalid", f"Invalid ticket state '{state_in}'.")
            sid, cat, label, is_open = _TICKET_STATES[key]
            ticket["ticket_state"] = {
                "type": "ticket_state",
                "id": sid,
                "category": cat,
                "internal_label": label,
                "external_label": label,
            }
            ticket["open"] = is_open
        if "open" in body:
            ticket["open"] = bool(body["open"])
        if "is_shared" in body:
            ticket["is_shared"] = bool(body["is_shared"])
        if "snoozed_until" in body:
            ticket["snoozed_until"] = _parse_int_or_none(body["snoozed_until"], "snoozed_until")

        assignment = body.get("assignment") if isinstance(body.get("assignment"), dict) else {}
        if "admin_id" in assignment or "admin_assignee_id" in body:
            val = body.get("admin_assignee_id", assignment.get("admin_id"))
            ticket["admin_assignee_id"] = str(val) if val is not None else None
        if "team_id" in assignment or "team_assignee_id" in body:
            val = body.get("team_assignee_id", assignment.get("team_id"))
            ticket["team_assignee_id"] = str(val) if val is not None else None

        ticket["updated_at"] = _bump_ts(ctx, int(ticket["updated_at"]))
        await dispatch_webhook(ctx, "ticket.state.updated", ticket)
        return public_record(ticket)

    # ------------------------------------------------------------------
    # Webhooks (/_intercom/webhooks and /subscriptions alias)
    # ------------------------------------------------------------------
    async def _list_webhooks(request: Request) -> Record:
        authenticate(request, ctx)
        items = [public_record(s) for s in ctx.store.collection("webhook_subscriptions").values()]
        return {"type": "list", "data": items, "total_count": len(items)}

    async def _create_webhook(request: Request, body: Record = Body(...)) -> Record:
        authenticate(request, ctx)
        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            raise error(400, "parameter_invalid", "Webhook 'url' is required.")
        parsed = urlsplit(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise error(400, "parameter_invalid", "Webhook 'url' must be a valid http(s) URL.")
        topics = body.get("topics")
        if topics is None:
            topics = ["*"]
        if not isinstance(topics, list) or not all(isinstance(t, str) for t in topics):
            raise error(400, "parameter_invalid", "Webhook 'topics' must be a list of strings.")
        sub_id = f"sub_{ctx.ids.hex(16)}"
        secret = str(body.get("secret") or "intercom_client_secret")
        record: Record = {
            "type": "notification_subscription",
            "id": sub_id,
            "url": url.strip(),
            "topics": topics or ["*"],
            "secret": secret,
            "active": True,
            "created_at": ctx.clock.timestamp(),
        }
        ctx.store.collection("webhook_subscriptions").put(record)
        return public_record(record)

    async def _delete_webhook(request: Request, sub_id: str) -> Record:
        authenticate(request, ctx)
        deleted = ctx.store.collection("webhook_subscriptions").delete(sub_id)
        if deleted is None:
            raise error(404, "not_found", "Webhook Subscription Not Found")
        return {"id": sub_id, "object": "notification_subscription", "deleted": True}

    app.get("/_intercom/webhooks")(_list_webhooks)
    app.post("/_intercom/webhooks", status_code=201)(_create_webhook)
    app.delete("/_intercom/webhooks/{sub_id}")(_delete_webhook)

    app.get("/subscriptions")(_list_webhooks)
    app.post("/subscriptions", status_code=201)(_create_webhook)
    app.delete("/subscriptions/{sub_id}")(_delete_webhook)


def create_inbound_conversation(ctx: ProviderContext, payload: Record) -> Record:
    """Create a conversation record from a control-plane action payload."""
    contact = _resolve_contact(ctx, payload)
    if contact is None:
        all_contacts = ctx.store.collection("contacts").values()
        if not all_contacts:
            raise error(404, "not_found", "No contacts seeded.")
        contact = all_contacts[0]
    body_text = str(payload.get("body") or "Hello, we have a quick question about our engagement.")
    subject = str(payload.get("subject") or "Inbound client message")
    team_id = _parse_int_or_none(payload.get("team_assignee_id"), "team_assignee_id")
    admin_id = _parse_int_or_none(payload.get("admin_assignee_id"), "admin_assignee_id")
    return _create_conversation_record(
        ctx,
        contact,
        body_text,
        subject=subject,
        team_assignee_id=team_id,
        admin_assignee_id=admin_id,
    )
