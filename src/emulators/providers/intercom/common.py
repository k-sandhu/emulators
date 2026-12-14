"""Shared Intercom REST API v2.11 primitives: errors, auth scoping, pagination, search, webhooks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
from typing import Any
from uuid import uuid4

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.clock import parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

DEFAULT_TOKEN = "dG9rOmhhbGN5b246bG9jYWw="
API_VERSION = "2.11"
WORKSPACE_ID = "halcyon01"

TEAM_CLIENT_SUPPORT = "501001"
TEAM_TECH_ESCALATIONS = "501002"
TEAM_VIP_EXECUTIVE = "501003"
RESTRICTED_TEAM_IDS = frozenset({TEAM_VIP_EXECUTIVE})

_HTML_TAG_RE = re.compile(r"<[^>]+>")

_STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "parameter_invalid",
    429: "rate_limit_exceeded",
    500: "server_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}


def intercom_error_body(status: int, code: str, message: str) -> Record:
    """Build Intercom's standard ``error.list`` envelope."""
    normalized = code if code and code.islower() and "_" in code else _STATUS_CODES.get(status, code.lower())
    if not normalized:
        normalized = _STATUS_CODES.get(status, "server_error")
    return {
        "type": "error.list",
        "request_id": f"0006{uuid4().hex[:16]}",
        "errors": [{"code": normalized, "message": message}],
    }


def error(status: int, code: str, message: str) -> EmulatorError:
    return EmulatorError(status, intercom_error_body(status, code, message))


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    return _HTML_TAG_RE.sub("", text).strip()


def public_record(record: Record) -> Record:
    """Return a shallow copy without internal ``_``-prefixed fields."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


def resolve_admin_by_ref(ctx: ProviderContext, ref: str | None) -> Record | None:
    """Resolve an Intercom admin by admin id, world person id, or email."""
    if not ref:
        return None
    needle = str(ref).strip()
    if not needle:
        return None
    admins = ctx.store.collection("admins")
    direct = admins.get(needle)
    if direct is not None:
        return direct
    lower = needle.lower()
    for admin in admins:
        if str(admin.get("_world_id", "")).lower() == lower or str(admin.get("email", "")).lower() == lower:
            return admin
    return None


def primary_admin(ctx: ProviderContext) -> Record:
    """Return the default workspace admin (Arjun Mehta, p035)."""
    admin = resolve_admin_by_ref(ctx, "p035")
    if admin is not None:
        return admin
    all_admins = ctx.store.collection("admins").values()
    if not all_admins:
        raise error(500, "server_error", "No admins seeded in workspace.")
    return all_admins[0]


def authenticate(request: Request, ctx: ProviderContext) -> Record:
    """Validate Bearer token (default workspace token, OAuth token, or ``/_emulator/tokens``)."""
    token = bearer_token(request)
    if not token:
        raise error(401, "unauthorized", "Access Token Invalid")
    expected = ctx.setting("TOKEN", DEFAULT_TOKEN)
    if expected and token == expected:
        admin = primary_admin(ctx)
        return {**admin, "_full_access": True}
    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise error(401, "unauthorized", "Access Token Invalid")
    if grant.app_only and not grant.user_id:
        admin = primary_admin(ctx)
        return {**admin, "_full_access": True}
    admin = resolve_admin_by_ref(ctx, grant.user_id)
    if admin is None:
        raise error(403, "forbidden", "Authenticated principal is not a workspace admin.")
    return {**admin, "_full_access": bool(admin.get("is_admin"))}


def is_full_workspace_admin(actor: Record) -> bool:
    return bool(actor.get("_full_access") or actor.get("is_admin"))


def can_access_team_scoped(actor: Record, item: Record) -> bool:
    """Enforce Intercom team inbox ACL scoping on conversations and tickets.

    Full workspace admins see every conversation and ticket. Delegated team-scoped
    admins only see unassigned records, records assigned to one of their teams, or
    records directly assigned to them.
    """
    if is_full_workspace_admin(actor):
        return True
    team_assignee = item.get("team_assignee_id")
    admin_assignee = item.get("admin_assignee_id")
    actor_id = str(actor.get("id", ""))
    if admin_assignee is not None and str(admin_assignee) == actor_id:
        return True
    if team_assignee is None or str(team_assignee) in ("", "0"):
        return True
    actor_teams = {str(tid) for tid in actor.get("team_ids", [])}
    return str(team_assignee) in actor_teams


def require_visible(actor: Record, item: Record | None, resource_name: str) -> Record:
    if item is None:
        raise error(404, "not_found", f"{resource_name} Not Found")
    if not can_access_team_scoped(actor, item):
        raise error(
            403,
            "forbidden",
            f"Admin does not have permission to access this {resource_name.lower()}.",
        )
    return item


# -- Cursor pagination -------------------------------------------------------------


def encode_cursor(offset: int) -> str:
    raw = json.dumps({"offset": offset}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        offset = int(payload["offset"])
        if offset < 0:
            raise ValueError
        return offset
    except (ValueError, KeyError, TypeError) as exc:
        raise error(400, "parameter_invalid", "Invalid starting_after cursor.") from exc


def paginate(
    items: list[Record],
    *,
    per_page: int = 20,
    starting_after: str | None = None,
    page_num: int | None = None,
    list_type: str = "list",
    data_key: str = "data",
    max_per_page: int = 150,
) -> Record:
    if per_page < 1 or per_page > max_per_page:
        raise error(400, "parameter_invalid", f"per_page must be between 1 and {max_per_page}.")
    total_count = len(items)
    if starting_after:
        offset = decode_cursor(starting_after)
    elif page_num is not None:
        if page_num < 1:
            raise error(400, "parameter_invalid", "page must be >= 1.")
        offset = (page_num - 1) * per_page
    else:
        offset = 0

    slice_items = items[offset : offset + per_page]
    current_page = (offset // per_page) + 1
    total_pages = math.ceil(total_count / per_page) if total_count > 0 else 0
    next_offset = offset + per_page
    next_cursor: Record | None = None
    if next_offset < total_count:
        next_cursor = {
            "page": current_page + 1,
            "starting_after": encode_cursor(next_offset),
            "per_page": per_page,
        }

    return {
        "type": list_type,
        data_key: slice_items,
        "total_count": total_count,
        "pages": {
            "type": "pages",
            "page": current_page,
            "per_page": per_page,
            "total_pages": total_pages,
            "next": next_cursor,
        },
    }


# -- Search Query AST --------------------------------------------------------------


def _extract_field_values(record: Record, field: str) -> list[Any]:
    """Resolve dot-path fields including Intercom nested lists (contacts.id, tags.id)."""
    if field == "contacts.id":
        contacts = (record.get("contacts") or {}).get("contacts") or []
        return [c.get("id") for c in contacts if isinstance(c, dict)]
    if field in ("tag_ids", "tags.id"):
        tags = (record.get("tags") or {}).get("tags") or []
        return [t.get("id") for t in tags if isinstance(t, dict)]
    if field == "ticket_state":
        ts = record.get("ticket_state")
        if isinstance(ts, dict):
            return [ts.get("category"), ts.get("internal_label"), ts.get("id")]
        return [ts]
    if field == "ticket_type_id":
        tt = record.get("ticket_type")
        if isinstance(tt, dict):
            return [tt.get("id")]
        return [record.get("ticket_type_id")]

    cur: Any = record
    for part in field.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list):
            collected = []
            for elem in cur:
                if isinstance(elem, dict) and part in elem:
                    collected.append(elem.get(part))
            return collected
        else:
            return [None]
    return [cur]


def _to_number(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            try:
                return float(parse_instant(text).timestamp())
            except ValueError:
                return None
    return None


def _values_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        if isinstance(left, bool) and isinstance(right, bool):
            return left == right
        return str(left).lower() == str(right).lower()
    return str(left).lower() == str(right).lower()


def _match_leaf(record: Record, field: str, operator: str, target: Any) -> bool:
    values = _extract_field_values(record, field)
    op = operator.upper()

    if op == "=":
        return any(_values_equal(v, target) for v in values)
    if op == "!=":
        return all(not _values_equal(v, target) for v in values)
    if op == "IN":
        candidates = target if isinstance(target, list) else [target]
        return any(any(_values_equal(v, c) for c in candidates) for v in values)
    if op == "NIN":
        candidates = target if isinstance(target, list) else [target]
        return all(all(not _values_equal(v, c) for c in candidates) for v in values)
    if op == "~":
        needle = str(target or "").lower()
        return any(v is not None and needle in str(v).lower() for v in values)
    if op == "!~":
        needle = str(target or "").lower()
        return all(v is None or needle not in str(v).lower() for v in values)
    if op in (">", ">=", "<", "<="):
        rhs = _to_number(target)
        if rhs is None:
            return False
        for v in values:
            lhs = _to_number(v)
            if lhs is None:
                continue
            if op == ">" and lhs > rhs:
                return True
            if op == ">=" and lhs >= rhs:
                return True
            if op == "<" and lhs < rhs:
                return True
            if op == "<=" and lhs <= rhs:
                return True
        return False
    raise error(400, "parameter_invalid", f"Unsupported search operator '{operator}'.")


def matches_query(record: Record, query: dict[str, Any] | None) -> bool:
    """Evaluate an Intercom Search API query AST against one record."""
    if not query:
        return True
    op = str(query.get("operator") or "").upper()
    if op in ("AND", "OR"):
        children = query.get("value")
        if not isinstance(children, list):
            raise error(400, "parameter_invalid", f"Compound operator '{op}' requires a list 'value'.")
        if op == "AND":
            return all(matches_query(record, child) for child in children if isinstance(child, dict))
        return any(matches_query(record, child) for child in children if isinstance(child, dict))
    field = query.get("field")
    if not isinstance(field, str) or not field:
        raise error(400, "parameter_invalid", "Search query requires a 'field' and 'operator'.")
    return _match_leaf(record, field, op or "=", query.get("value"))


def sort_records(items: list[Record], sort_spec: dict[str, Any] | None) -> list[Record]:
    field = "updated_at"
    reverse = True
    if isinstance(sort_spec, dict):
        if isinstance(sort_spec.get("field"), str) and sort_spec["field"]:
            field = sort_spec["field"]
        order = str(sort_spec.get("order") or "descending").lower()
        reverse = order not in ("asc", "ascending")

    def sort_key(rec: Record) -> tuple[int, Any]:
        vals = _extract_field_values(rec, field)
        val = vals[0] if vals else None
        if val is None:
            return (1, "")
        num = _to_number(val)
        if num is not None:
            return (0, num)
        return (0, str(val).lower())

    return sorted(items, key=sort_key, reverse=reverse)


# -- Webhooks ----------------------------------------------------------------------


def hmac_sha1_hex(secret: str | bytes, message: str | bytes) -> str:
    key = secret.encode() if isinstance(secret, str) else secret
    msg = message.encode() if isinstance(message, str) else message
    return hmac.new(key, msg, hashlib.sha1).hexdigest()


async def dispatch_webhook(ctx: ProviderContext, topic: str, item: Record) -> None:
    """Deliver an Intercom notification webhook with X-Hub-Signature (sha1) and sha256 HMAC."""
    subs = ctx.store.collection("webhook_subscriptions").values()
    if not subs:
        return
    now = ctx.clock.timestamp()
    payload = {
        "type": "notification_event",
        "app_id": WORKSPACE_ID,
        "data": {
            "type": "notification_event_data",
            "item": public_record(item),
        },
        "links": {},
        "id": f"notif_{ctx.ids.hex(16)}",
        "topic": topic,
        "delivery_status": "pending",
        "delivery_attempts": 1,
        "delivered_at": 0,
        "first_sent_at": now,
        "created_at": now,
        "self": None,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    for sub in subs:
        topics = sub.get("topics") or ["*"]
        if "*" not in topics and topic not in topics:
            continue
        secret = str(sub.get("secret") or "intercom_client_secret")
        headers = {
            "X-Hub-Signature": "sha1=" + hmac_sha1_hex(secret, raw),
            "X-Hub-Signature-256": "sha256=" + hmac_sha256_hex(secret, raw),
            "X-Intercom-Topic": topic,
        }
        await ctx.webhooks.deliver(sub["url"], raw, headers=headers, event_type=topic)
