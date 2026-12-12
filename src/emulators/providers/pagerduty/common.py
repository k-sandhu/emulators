"""Shared constants, ID helpers, auth/RBAC, on-call engine, pagination, and webhooks for PagerDuty."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import string
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z, parse_instant, utc
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext, ctx_url_for_host, url_for_host
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

API_HOST = "api.pagerduty.com"
EVENTS_HOST = "events.pagerduty.com"
HTML_BASE = "https://halcyonadvisory.pagerduty.com"
DEFAULT_API_KEY = "pd_test_token_local"

DEFAULT_LIMIT = 25
MAX_LIMIT = 100

VALID_INCIDENT_STATUSES = ("triggered", "acknowledged", "resolved")
VALID_URGENCIES = ("high", "low")
VALID_EVENT_ACTIONS = ("trigger", "acknowledge", "resolve")
VALID_EVENT_SEVERITIES = ("critical", "error", "warning", "info")

SUPPORTED_WEBHOOK_EVENTS: tuple[str, ...] = (
    "incident.triggered",
    "incident.acknowledged",
    "incident.resolved",
    "incident.escalated",
    "incident.annotated",
    "incident.reassigned",
    "incident.merged",
    "incident.priority_updated",
    "incident.reopened",
)

USER_COLORS: tuple[str, ...] = (
    "dark-slate-blue",
    "purple",
    "teal",
    "indigo",
    "green",
    "dark-cyan",
    "steel-blue",
    "orange",
    "brown",
    "crimson",
)

_BASE36_UPPER = string.digits + string.ascii_uppercase


# -- Deterministic & runtime IDs ----------------------------------------------


def _encode_base36(num: int, length: int) -> str:
    chars: list[str] = []
    val = num
    for _ in range(length):
        val, rem = divmod(val, 36)
        chars.append(_BASE36_UPPER[rem])
    return "".join(reversed(chars))


def pd_id(prefix: str, *parts: object, length: int = 7) -> str:
    """Deterministic PagerDuty-style uppercase alphanumeric ID (e.g. ``P7A3K9Q``)."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).digest()
    num = int.from_bytes(digest[:10], "big")
    body_len = max(1, length - len(prefix))
    return prefix + _encode_base36(num, body_len)


def new_pd_id(ctx: ProviderContext, prefix: str = "P", length: int = 7) -> str:
    """Runtime PagerDuty-style uppercase alphanumeric ID."""
    body_len = max(1, length - len(prefix))
    raw = ctx.ids.hex(16)
    return prefix + _encode_base36(int(raw, 16), body_len)


# -- Error envelopes ----------------------------------------------------------


_STATUS_TO_PD_CODE: dict[int, int] = {
    400: 2001,
    401: 2006,
    403: 2010,
    404: 2100,
    405: 2005,
    409: 2012,
    422: 2001,
    429: 2015,
    500: 2000,
    502: 2000,
    503: 2000,
    504: 2000,
}


def pd_error_body(
    status: int,
    message: str,
    *,
    code: int | None = None,
    errors: list[str] | None = None,
) -> Record:
    """Real PagerDuty REST API v2 error envelope."""
    return {
        "error": {
            "message": message,
            "code": code if code is not None else _STATUS_TO_PD_CODE.get(status, 2000),
            "errors": list(errors) if errors is not None else [message],
        }
    }


def events_error_body(
    message: str,
    *,
    status_text: str = "invalid event",
    errors: list[str] | None = None,
) -> Record:
    """Real PagerDuty Events API v2 error envelope."""
    return {
        "status": status_text,
        "message": message,
        "errors": list(errors) if errors is not None else [message],
    }


def raise_pd_error(
    status: int,
    message: str,
    *,
    code: int | None = None,
    errors: list[str] | None = None,
) -> EmulatorError:
    return EmulatorError(status, pd_error_body(status, message, code=code, errors=errors))


def raise_events_error(
    status: int,
    message: str,
    *,
    status_text: str = "invalid event",
    errors: list[str] | None = None,
) -> EmulatorError:
    return EmulatorError(status, events_error_body(message, status_text=status_text, errors=errors))


# -- URL & reference helpers --------------------------------------------------


def api_self_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    """Build an absolute API URL honoring host-routing, prefix-routing, and port-routing."""
    if request is not None:
        return url_for_host(request, ctx, API_HOST, path)
    return ctx_url_for_host(ctx, API_HOST, path)


def html_url(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    return f"{HTML_BASE}{path}"


def strip_internal(obj: Any) -> Any:
    """Recursively remove internal ``_*`` bookkeeping keys from wire responses."""
    if isinstance(obj, dict):
        return {k: strip_internal(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [strip_internal(item) for item in obj]
    return obj


def render_wire(obj: Any, request: Request | None, ctx: ProviderContext) -> Any:
    """Strip internal keys and rewrite ``https://api.pagerduty.com/...`` ``self`` links
    to match the client's transport mode (host, prefix, or per-port)."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k.startswith("_"):
                continue
            if k == "self" and isinstance(v, str) and v.startswith(f"https://{API_HOST}/"):
                path = urlsplit(v).path
                out[k] = api_self_url(request, ctx, path)
            else:
                out[k] = render_wire(v, request, ctx)
        return out
    if isinstance(obj, list):
        return [render_wire(item, request, ctx) for item in obj]
    return obj


def make_ref(
    record: Record,
    ref_type: str,
    path_prefix: str,
    *,
    summary_key: str = "summary",
) -> Record:
    """Build a compact PagerDuty ``*_reference`` object."""
    rid = record["id"]
    summary = record.get(summary_key) or record.get("name") or record.get("title") or rid
    return {
        "id": rid,
        "type": ref_type,
        "summary": summary,
        "self": f"https://{API_HOST}/{path_prefix}/{rid}",
        "html_url": record.get("html_url") or html_url(f"/{path_prefix}/{rid}"),
    }


def user_ref(user: Record) -> Record:
    return make_ref(user, "user_reference", "users", summary_key="name")


def team_ref(team: Record) -> Record:
    return make_ref(team, "team_reference", "teams", summary_key="name")


def service_ref(service: Record) -> Record:
    return make_ref(service, "service_reference", "services", summary_key="name")


def escalation_policy_ref(policy: Record) -> Record:
    return make_ref(policy, "escalation_policy_reference", "escalation_policies", summary_key="name")


def schedule_ref(schedule: Record) -> Record:
    return make_ref(schedule, "schedule_reference", "schedules", summary_key="name")


def incident_ref(incident: Record) -> Record:
    return make_ref(incident, "incident_reference", "incidents", summary_key="summary")


def alert_ref(alert: Record) -> Record:
    inc_id = alert["incident"]["id"]
    aid = alert["id"]
    return {
        "id": aid,
        "type": "alert_reference",
        "summary": alert.get("summary") or aid,
        "self": f"https://{API_HOST}/incidents/{inc_id}/alerts/{aid}",
        "html_url": alert.get("html_url") or html_url(f"/alerts/{aid}"),
    }


def log_entry_ref(entry: Record) -> Record:
    eid = entry["id"]
    return {
        "id": eid,
        "type": entry.get("type", "log_entry_reference"),
        "summary": entry.get("summary") or eid,
        "self": f"https://{API_HOST}/log_entries/{eid}",
        "html_url": entry.get("html_url") or html_url(f"/log_entries/{eid}"),
    }


# -- Auth, RBAC, and From header resolution -----------------------------------


@dataclass(frozen=True)
class AuthContext:
    is_admin: bool
    read_only: bool
    app_only: bool
    user: Record | None  # Bound PagerDuty user for delegated tokens; None for global/app-only
    scopes: tuple[str, ...]


def configured_api_key(ctx: ProviderContext) -> str:
    return ctx.setting("API_KEY", DEFAULT_API_KEY) or DEFAULT_API_KEY


def extract_pd_token(request: Request) -> tuple[str | None, str | None]:
    """Parse ``Authorization`` header for ``Token token=<val>`` or ``Bearer <val>``.

    Returns ``(scheme, token)`` where scheme is ``"token"`` or ``"bearer"``, or ``(None, None)``.
    """
    header = request.headers.get("authorization", "").strip()
    if not header:
        return None, None
    scheme, _, rest = header.partition(" ")
    scheme_lower = scheme.lower()
    rest = rest.strip()
    if scheme_lower == "token":
        if rest.lower().startswith("token="):
            tok = rest[6:].strip()
            return ("token", tok) if tok else (None, None)
        return ("token", rest) if rest else (None, None)
    if scheme_lower in ("bearer", "oauth"):
        tok = bearer_token(request)
        return ("bearer", tok) if tok else (None, None)
    return None, None


def find_user_by_identifier(ctx: ProviderContext, ident: str | None) -> Record | None:
    """Resolve a PagerDuty user by PD ID, world person ID (``p035``), or email."""
    if not ident:
        return None
    key = ident.strip()
    direct = ctx.store["users"].get(key)
    if direct is not None:
        return direct
    key_lower = key.lower()
    for u in ctx.store["users"]:
        if u.get("_world_person_id") == key or str(u.get("email", "")).lower() == key_lower:
            return u
    return None


def default_admin_user(ctx: ProviderContext) -> Record:
    """Primary admin user (``p035`` Arjun Mehta) used as fallback actor for account-level keys."""
    admin_id = ctx.store.meta.get("default_admin_user_id")
    if admin_id:
        user = ctx.store["users"].get(admin_id)
        if user is not None:
            return user
    for u in ctx.store["users"]:
        if u.get("role") in ("admin", "owner"):
            return u
    return ctx.store["users"].values()[0]


def require_auth(request: Request, ctx: ProviderContext) -> AuthContext:
    """Authenticate a REST API v2 request via ``Token token=...`` or ``Bearer ...``."""
    _scheme, token = extract_pd_token(request)
    if not token:
        raise raise_pd_error(
            401,
            "You are not authorized to access this resource.",
            code=2006,
            errors=["Missing or invalid Authorization header. Expected 'Token token=...' or 'Bearer ...'."],
        )

    api_key = configured_api_key(ctx)
    if token == api_key:
        return AuthContext(is_admin=True, read_only=False, app_only=True, user=None, scopes=("*",))

    grant = ctx.tokens.resolve(token)
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise raise_pd_error(
                401,
                "Your access token has expired.",
                code=2006,
                errors=["Access token expired."],
            )
        raise raise_pd_error(
            401,
            "Your account does not have the abilities to perform the action.",
            code=2006,
            errors=["Invalid API token."],
        )

    scopes = tuple(grant.scopes)
    read_only = bool(scopes) and all(
        s.lower() in ("read", "read_only", "incidents.read", "services.read", "users.read") for s in scopes
    )
    if grant.app_only or not grant.user_id:
        return AuthContext(
            is_admin=not read_only,
            read_only=read_only,
            app_only=True,
            user=None,
            scopes=scopes,
        )

    user = find_user_by_identifier(ctx, grant.user_id)
    if user is None:
        raise raise_pd_error(
            401,
            "Invalid user bound to access token.",
            code=2006,
            errors=[f"User '{grant.user_id}' not found."],
        )
    role = str(user.get("role", "user"))
    is_admin = role in ("admin", "owner") and not read_only
    if role in ("read_only_user", "read_only_limited_user"):
        read_only = True
    return AuthContext(
        is_admin=is_admin,
        read_only=read_only,
        app_only=False,
        user=user,
        scopes=scopes,
    )


def require_write(auth: AuthContext) -> None:
    if auth.read_only:
        raise raise_pd_error(
            403,
            "Access Denied",
            code=2010,
            errors=["Token has read-only permissions and cannot perform write operations."],
        )


def require_admin(auth: AuthContext) -> None:
    require_write(auth)
    if not auth.is_admin:
        raise raise_pd_error(
            403,
            "Access Denied",
            code=2010,
            errors=["Admin or account-level privileges are required for this action."],
        )


def resolve_actor(request: Request, ctx: ProviderContext, auth: AuthContext) -> Record:
    """Resolve the acting PagerDuty user from the ``From`` email header, falling back to the
    authenticated delegated user or default account admin."""
    from_header = request.headers.get("from", "").strip()
    if from_header:
        user = find_user_by_identifier(ctx, from_header)
        if user is None:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                code=2001,
                errors=[f"From header email '{from_header}' does not match any PagerDuty user."],
            )
        return user
    if auth.user is not None:
        return auth.user
    return default_admin_user(ctx)


# -- Query & pagination helpers -----------------------------------------------


def get_list_param(request: Request, name: str) -> list[str]:
    """Read both ``foo[]=a&foo[]=b`` (PagerDuty convention) and ``foo=a&foo=b``."""
    raw = list(request.query_params.getlist(f"{name}[]")) + list(request.query_params.getlist(name))
    out: list[str] = []
    for item in raw:
        for part in item.split(","):
            val = part.strip()
            if val:
                out.append(val)
    return out


def parse_pagination(request: Request) -> tuple[int, int, bool]:
    """Parse ``limit`` (1..100, default 25), ``offset`` (>=0, default 0), ``total`` (bool)."""
    raw_limit = request.query_params.get("limit")
    if raw_limit is None or raw_limit == "":
        limit = DEFAULT_LIMIT
    else:
        try:
            limit = int(raw_limit)
        except ValueError as exc:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'limit' must be an integer."]
            ) from exc
        if limit < 1:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'limit' must be greater than or equal to 1."]
            )
        limit = min(limit, MAX_LIMIT)

    raw_offset = request.query_params.get("offset")
    if raw_offset is None or raw_offset == "":
        offset = 0
    else:
        try:
            offset = int(raw_offset)
        except ValueError as exc:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'offset' must be an integer."]
            ) from exc
        if offset < 0:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'offset' must be greater than or equal to 0."]
            )

    raw_total = (request.query_params.get("total") or "").strip().lower()
    include_total = raw_total in ("true", "1", "yes")
    return limit, offset, include_total


def paginate_envelope(
    key: str,
    items: list[Record],
    *,
    limit: int,
    offset: int,
    include_total: bool,
    request: Request | None,
    ctx: ProviderContext,
) -> Record:
    """Slice ``items`` into a standard PagerDuty REST API v2 paginated envelope."""
    total_count = len(items)
    page = items[offset : offset + limit]
    more = (offset + len(page)) < total_count
    return {
        key: render_wire(page, request, ctx),
        "limit": limit,
        "offset": offset,
        "more": more,
        "total": total_count if include_total else None,
    }


def parse_optional_instant(value: str | None, param_name: str) -> datetime | None:
    if not value:
        return None
    try:
        return parse_instant(value)
    except ValueError as exc:
        raise raise_pd_error(
            400,
            "Invalid Input Provided",
            errors=[f"Invalid ISO-8601 timestamp for '{param_name}': '{value}'."],
        ) from exc


# -- Deterministic On-Call Computation Engine ---------------------------------


def render_layer_entries(
    layer: Record,
    window_start: datetime,
    window_end: datetime,
) -> list[Record]:
    """Deterministically compute schedule shift entries overlapping ``[window_start, window_end]``."""
    users = [u["user"] for u in layer.get("users") or [] if isinstance(u, dict) and u.get("user")]
    if not users:
        return []

    turn_len = max(60, int(layer.get("rotation_turn_length_seconds") or 604800))
    virtual_start = parse_instant(layer["rotation_virtual_start"])
    layer_start = parse_instant(layer["start"])
    layer_end = parse_instant(layer["end"]) if layer.get("end") else None

    effective_start = max(window_start, layer_start)
    effective_end = min(window_end, layer_end) if layer_end is not None else window_end
    if effective_end < effective_start:
        return []

    # Find the shift index containing effective_start.
    delta_start = (effective_start - virtual_start).total_seconds()
    first_idx = math.floor(delta_start / turn_len)

    entries: list[Record] = []
    idx = first_idx
    # Guard against runaway queries (cap at 500 turns).
    for _ in range(500):
        shift_start = virtual_start + timedelta(seconds=idx * turn_len)
        shift_end = shift_start + timedelta(seconds=turn_len)
        if shift_start > effective_end and idx > first_idx:
            break
        if shift_end > effective_start or (
            effective_start == effective_end and shift_start <= effective_start < shift_end
        ):
            # Clamp only if layer bounds restrict it, preserving full shift timestamps otherwise.
            entry_start = max(shift_start, layer_start)
            entry_end = min(shift_end, layer_end) if layer_end is not None else shift_end
            user_obj = users[idx % len(users)]
            entries.append(
                {
                    "user": copy.deepcopy(user_obj),
                    "start": isoformat_z(entry_start),
                    "end": isoformat_z(entry_end),
                    "id": pd_id("Q", layer["id"], idx, length=10),
                }
            )
        if shift_end >= effective_end:
            break
        idx += 1

    return entries


def hydrate_schedule(
    schedule: Record,
    *,
    since: datetime,
    until: datetime,
) -> Record:
    """Return a copy of ``schedule`` with ``rendered_schedule_entries`` computed for ``[since, until]``."""
    out = copy.deepcopy(schedule)
    final_entries: list[Record] = []
    for layer in out.get("schedule_layers") or []:
        layer_entries = render_layer_entries(layer, since, until)
        layer["rendered_schedule_entries"] = layer_entries
        layer["rendered_coverage_percentage"] = 100.0 if layer_entries else 0.0
        final_entries = layer_entries  # Last layer takes precedence in PagerDuty.
    out["final_schedule"] = {
        "name": "Final Schedule",
        "rendered_schedule_entries": final_entries,
        "rendered_coverage_percentage": 100.0 if final_entries else 0.0,
    }
    return out


def compute_oncalls(
    ctx: ProviderContext,
    *,
    since: datetime,
    until: datetime,
    schedule_ids: list[str] | None = None,
    escalation_policy_ids: list[str] | None = None,
    user_ids: list[str] | None = None,
    earliest: bool = False,
) -> list[Record]:
    """Compute active/scheduled on-call records across escalation policies for ``[since, until]``."""
    sched_filter = set(schedule_ids) if schedule_ids else None
    ep_filter = set(escalation_policy_ids) if escalation_policy_ids else None
    user_filter = set(user_ids) if user_ids else None

    results: list[Record] = []
    seen_earliest: set[tuple[str, int, str]] = set()

    for policy in ctx.store["escalation_policies"]:
        if ep_filter is not None and policy["id"] not in ep_filter:
            continue
        ep_ref = escalation_policy_ref(policy)
        for level_idx, rule in enumerate(policy.get("escalation_rules") or [], start=1):
            for target in rule.get("targets") or []:
                t_type = target.get("type")
                t_id = target.get("id")
                if t_type == "schedule_reference":
                    if sched_filter is not None and t_id not in sched_filter:
                        continue
                    sched = ctx.store["schedules"].get(t_id)
                    if sched is None:
                        continue
                    hydrated = hydrate_schedule(sched, since=since, until=until)
                    s_ref = schedule_ref(sched)
                    for entry in hydrated["final_schedule"]["rendered_schedule_entries"]:
                        u_obj = entry["user"]
                        if user_filter is not None and u_obj["id"] not in user_filter:
                            continue
                        key = (policy["id"], level_idx, u_obj["id"])
                        if earliest and key in seen_earliest:
                            continue
                        seen_earliest.add(key)
                        results.append(
                            {
                                "escalation_policy": copy.deepcopy(ep_ref),
                                "escalation_level": level_idx,
                                "schedule": copy.deepcopy(s_ref),
                                "user": copy.deepcopy(u_obj),
                                "start": entry["start"],
                                "end": entry["end"],
                            }
                        )
                elif t_type == "user_reference":
                    if sched_filter is not None:
                        continue
                    user = ctx.store["users"].get(t_id)
                    if user is None:
                        continue
                    if user_filter is not None and user["id"] not in user_filter:
                        continue
                    key = (policy["id"], level_idx, user["id"])
                    if earliest and key in seen_earliest:
                        continue
                    seen_earliest.add(key)
                    results.append(
                        {
                            "escalation_policy": copy.deepcopy(ep_ref),
                            "escalation_level": level_idx,
                            "schedule": None,
                            "user": user_ref(user),
                            "start": None,
                            "end": None,
                        }
                    )

    results.sort(key=lambda r: (r["escalation_level"], r.get("start") or "", r["escalation_policy"]["id"]))
    return results


def resolve_policy_assignees(
    ctx: ProviderContext,
    policy_id: str,
    level: int = 1,
    *,
    at: datetime | None = None,
) -> list[Record]:
    """Return PagerDuty user references currently on-call at ``level`` for ``policy_id``."""
    now = utc(at) if at is not None else ctx.clock.now()
    oncalls = compute_oncalls(
        ctx,
        since=now,
        until=now,
        escalation_policy_ids=[policy_id],
        earliest=True,
    )
    users: list[Record] = []
    seen: set[str] = set()
    for oc in oncalls:
        if oc["escalation_level"] == level:
            uid = oc["user"]["id"]
            if uid not in seen:
                seen.add(uid)
                users.append(copy.deepcopy(oc["user"]))
    if not users:
        fallback = default_admin_user(ctx)
        users.append(user_ref(fallback))
    return users


# -- Webhooks v3 delivery & HMAC-SHA256 signing -------------------------------


def _subscription_matches(sub: Record, event_type: str, incident: Record) -> bool:
    if not sub.get("active", True):
        return False
    events = sub.get("events") or []
    if event_type not in events:
        return False
    filt = sub.get("filter") or {}
    f_type = filt.get("type", "account_reference")
    f_id = filt.get("id")
    if f_type == "service_reference" and f_id:
        svc = incident.get("service") or {}
        return svc.get("id") == f_id
    if f_type == "team_reference" and f_id:
        teams = incident.get("teams") or []
        return any(t.get("id") == f_id for t in teams)
    return True


async def emit_webhook_v3(
    ctx: ProviderContext,
    event_type: str,
    *,
    incident: Record,
    data: Record | None = None,
    agent: Record | None = None,
    resource_type: str = "incident",
    request: Request | None = None,
) -> list[dict[str, Any]]:
    """Deliver a PagerDuty Webhooks v3 event to all matching active subscriptions.

    Signs each delivery with ``X-PagerDuty-Signature: v1=<hmac_sha256_hex>``.
    """
    subs = [s for s in ctx.store["webhook_subscriptions"] if _subscription_matches(s, event_type, incident)]
    if not subs:
        return []

    now_iso = isoformat_z(ctx.clock.now())
    payload_data = render_wire(data if data is not None else incident, request, ctx)
    agent_wire = render_wire(agent, request, ctx) if agent is not None else None

    deliveries: list[dict[str, Any]] = []
    for sub in subs:
        dm = sub.get("delivery_method") or {}
        url = dm.get("url")
        if not url:
            continue
        event_id = ctx.ids.guid()
        envelope = {
            "event": {
                "id": event_id,
                "event_type": event_type,
                "resource_type": resource_type,
                "occurred_at": now_iso,
                "agent": agent_wire,
                "client": None,
                "data": payload_data,
            }
        }
        body_bytes = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")
        secret = str(sub.get("_secret") or dm.get("secret") or "")

        custom_headers: dict[str, str] = {}
        for ch in dm.get("custom_headers") or []:
            if isinstance(ch, dict) and ch.get("name"):
                custom_headers[str(ch["name"])] = str(ch.get("value", ""))

        def _make_signer(sec: str, eid: str) -> Any:
            def _sign(raw_body: bytes, _attempt: int) -> dict[str, str]:
                sig = hmac_sha256_hex(sec, raw_body)
                return {
                    "X-PagerDuty-Signature": f"v1={sig}",
                    "X-Webhook-Id": eid,
                }

            return _sign

        delivery = await ctx.webhooks.deliver(
            url,
            body_bytes,
            headers=custom_headers,
            event_type=event_type,
            metadata={"subscription_id": sub["id"], "event_id": event_id, "incident_id": incident["id"]},
            sign=_make_signer(secret, event_id),
        )
        deliveries.append(delivery)
    return deliveries


def stable_webhook_secret(*parts: object) -> str:
    return "pdsec_" + stable_hash("pd-wh-secret", *parts, length=32)
