"""ServiceNow REST Table API (``/api/now/table/{table}``), Stats API, and OAuth routes."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.provider import ProviderContext, external_base

from .auth import (
    AuthContext,
    authenticate,
    can_create_record,
    can_delete_record,
    can_read_record,
    can_update_record,
    find_user,
    handle_oauth_authorize,
    handle_oauth_token,
)
from .query import (
    display_value_for,
    matches_query,
    parse_encoded_query,
    serialize_record,
    sort_records,
)
from .schema import (
    KNOWN_TABLES,
    NUMBER_PREFIXES,
    REFERENCE_FIELDS,
    normalize_bool_str,
    sn_datetime,
    sn_error,
)

DEFAULT_LIMIT = 10_000
MAX_LIMIT = 10_000


def _ensure_table(table: str) -> str:
    if table not in KNOWN_TABLES:
        raise sn_error(400, f"Invalid table {table}", f"Table '{table}' does not exist.")
    return table


def _parse_fields(raw: str | None) -> list[str] | None:
    if not raw or not raw.strip():
        return None
    parts = [f.strip() for f in raw.split(",") if f.strip()]
    return parts or None


def _parse_int_param(raw: str | None, *, default: int, minimum: int = 0, maximum: int | None = None) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise sn_error(400, "Invalid query parameter", f"Expected integer, got '{raw}'.") from exc
    if value < minimum:
        raise sn_error(400, "Invalid query parameter", f"Parameter must be >= {minimum}.")
    if maximum is not None and value > maximum:
        value = maximum
    return value


def _next_number(ctx: ProviderContext, table: str) -> str:
    prefix, width = NUMBER_PREFIXES[table]
    with ctx.store.lock:
        seq = ctx.store.meta.setdefault("seq", {})
        nxt = int(seq.get(table, 10000)) + 1
        seq[table] = nxt
    return f"{prefix}{nxt:0{width}d}"


def _resolve_ref_input(ctx: ProviderContext, target_table: str, raw: Any) -> str:
    """Accept a raw sys_id, ``{"value": sys_id}``, or human lookup (username/email/group name/KB title)."""
    if raw is None:
        return ""
    if isinstance(raw, dict):
        raw = raw.get("value", "")
    text = str(raw).strip()
    if not text:
        return ""
    if ctx.store[target_table].get(text) is not None:
        return text
    if target_table == "sys_user":
        user = find_user(ctx, text)
        return str(user["sys_id"]) if user else text
    lowered = text.lower()
    for rec in ctx.store[target_table]:
        for key in ("name", "title", "number", "id"):
            if str(rec.get(key, "")).lower() == lowered:
                return str(rec["sys_id"])
    return text


def _normalize_incoming_fields(
    ctx: ProviderContext,
    table: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    refs = REFERENCE_FIELDS.get(table, {})
    cleaned: dict[str, Any] = {}
    for key, val in payload.items():
        if key.startswith("_"):
            continue
        if key in refs:
            cleaned[key] = _resolve_ref_input(ctx, refs[key], val)
        elif key == "active":
            cleaned[key] = normalize_bool_str(val)
        elif val is None:
            cleaned[key] = ""
        else:
            cleaned[key] = str(val)
    return cleaned


def _record_journal_entries(
    ctx: ProviderContext,
    table: str,
    record: dict[str, Any],
    incoming: dict[str, Any],
    *,
    author_username: str,
    now_str: str,
) -> None:
    """Append ``sys_journal_field`` entries when comments or work_notes are written."""
    if table not in ("incident", "change_request"):
        return
    for element in ("work_notes", "comments"):
        note = str(incoming.get(element, "")).strip()
        if note:
            ctx.store["sys_journal_field"].put(
                {
                    "sys_id": ctx.ids.hex(32),
                    "name": table,
                    "element": element,
                    "element_id": record["sys_id"],
                    "value": note,
                    "sys_created_on": now_str,
                    "sys_updated_on": now_str,
                    "sys_created_by": author_username,
                },
                key="sys_id",
            )


def _apply_table_defaults(
    ctx: ProviderContext,
    table: str,
    auth: AuthContext,
    incoming: dict[str, Any],
    now_str: str,
) -> dict[str, Any]:
    """Populate realistic ServiceNow defaults for newly inserted records."""
    record: dict[str, Any] = {
        "sys_id": ctx.ids.hex(32),
        "sys_created_on": now_str,
        "sys_updated_on": now_str,
        "sys_created_by": auth.user_name,
        "sys_updated_by": auth.user_name,
    }
    if table in NUMBER_PREFIXES and not incoming.get("number"):
        record["number"] = _next_number(ctx, table)

    if table == "incident":
        impact = incoming.get("impact") or "3"
        urgency = incoming.get("urgency") or "3"
        if incoming.get("priority"):
            priority = incoming["priority"]
        else:
            try:
                computed = max(1, min(5, int(impact) + int(urgency) - 1))
                priority = str(computed)
            except ValueError:
                priority = "4"
        state = incoming.get("state") or "1"
        active = incoming.get("active") or ("false" if state in ("7", "8") else "true")
        caller = incoming.get("caller_id") or auth.user_sys_id
        if not auth.is_privileged:
            caller = auth.user_sys_id
        defaults: dict[str, Any] = {
            "short_description": "",
            "description": "",
            "state": state,
            "priority": priority,
            "impact": impact,
            "urgency": urgency,
            "category": "inquiry",
            "subcategory": "",
            "caller_id": caller,
            "opened_by": auth.user_sys_id,
            "assigned_to": "",
            "assignment_group": ctx.store.meta.get("group_ids", {}).get("it_service_desk", ""),
            "active": active,
            "work_notes": "",
            "comments": "",
            "close_code": "",
            "close_notes": "",
            "opened_at": now_str,
            "resolved_at": now_str if state in ("6", "7") else "",
            "closed_at": now_str if state == "7" else "",
        }
        record.update(defaults)
        record.update(incoming)
        if not auth.is_privileged:
            record["caller_id"] = auth.user_sys_id
            record["opened_by"] = auth.user_sys_id
        return record

    if table == "change_request":
        state = incoming.get("state") or "-5"
        active = incoming.get("active") or ("false" if state in ("3", "4") else "true")
        defaults = {
            "short_description": "",
            "description": "",
            "type": "normal",
            "state": state,
            "risk": "3",
            "impact": "2",
            "priority": "3",
            "active": active,
            "assignment_group": ctx.store.meta.get("group_ids", {}).get("change_advisory_board", ""),
            "assigned_to": "",
            "requested_by": auth.user_sys_id,
            "opened_by": auth.user_sys_id,
            "justification": "",
            "implementation_plan": "",
            "backout_plan": "",
            "test_plan": "",
            "start_date": "",
            "end_date": "",
            "work_notes": "",
            "comments": "",
        }
        record.update(defaults)
        record.update(incoming)
        return record

    if table == "kb_knowledge":
        kb_id = incoming.get("kb_knowledge_base") or ctx.store.meta.get("kb_ids", {}).get("it", "")
        kb = ctx.store["kb_knowledge_base"].get(kb_id) if kb_id else None
        default_uc = kb.get("can_read_user_criteria", "") if kb else ""
        defaults = {
            "short_description": "",
            "text": "",
            "workflow_state": "published",
            "kb_knowledge_base": kb_id,
            "kb_category": "General",
            "author": auth.user_sys_id,
            "active": "true",
            "can_read_user_criteria": default_uc,
            "valid_to": "",
            "sys_view_count": "0",
        }
        record.update(defaults)
        record.update(incoming)
        if not record.get("can_read_user_criteria") and default_uc:
            record["can_read_user_criteria"] = default_uc
        return record

    if table == "sys_journal_field":
        if not auth.is_privileged:
            element = incoming.get("element") or "comments"
            if element != "comments":
                raise sn_error(403, "User Not Authorized", "Standard users cannot write internal work_notes.")
            parent_table = incoming.get("name", "")
            parent_id = incoming.get("element_id", "")
            parent = (
                ctx.store[parent_table].get(parent_id)
                if parent_table in ("incident", "change_request")
                else None
            )
            if parent is None or not can_read_record(ctx, auth, parent_table, parent):
                raise sn_error(403, "User Not Authorized", "Cannot comment on inaccessible record.")
        defaults = {"name": "", "element": "comments", "element_id": "", "value": ""}
        record.update(defaults)
        record.update(incoming)
        return record

    record.update(incoming)
    return record


def _build_link_header(
    request: Request,
    table: str,
    *,
    total: int,
    limit: int,
    offset: int,
) -> str:
    """Build RFC 5988 ServiceNow pagination ``Link`` header using ``external_base(request)``."""
    base_params = {
        k: v for k, v in request.query_params.items() if k not in ("sysparm_offset", "sysparm_limit")
    }
    base_url = f"{external_base(request)}/api/now/table/{table}"

    def _link(rel: str, target_offset: int) -> str:
        qp = {**base_params, "sysparm_limit": str(limit), "sysparm_offset": str(target_offset)}
        return f'<{base_url}?{urlencode(qp)}>;rel="{rel}"'

    links: list[str] = [_link("first", 0)]
    if offset > 0:
        links.append(_link("prev", max(0, offset - limit)))
    if offset + limit < total:
        links.append(_link("next", offset + limit))
    if total > 0:
        last_offset = ((total - 1) // limit) * limit
        links.append(_link("last", last_offset))
    return ", ".join(links)


def _filter_visible_records(
    ctx: ProviderContext,
    auth: AuthContext,
    table: str,
    request: Request,
) -> list[dict[str, Any]]:
    """Apply fail-closed ACLs, ``sysparm_query``, direct field filters, and ORDERBY."""
    visible = [rec for rec in ctx.store[table] if can_read_record(ctx, auth, table, rec)]

    # Support direct equality query parameters alongside sysparm_query (real ServiceNow behavior).
    direct_clauses = [
        f"{k}={v}"
        for k, v in request.query_params.items()
        if not k.startswith("sysparm_") and k not in ("", "sysparm")
    ]
    raw_query = request.query_params.get("sysparm_query", "")
    combined = "^".join(p for p in [raw_query, *direct_clauses] if p)
    parsed = parse_encoded_query(combined)

    matched = [rec for rec in visible if matches_query(ctx, table, rec, parsed)]
    return sort_records(ctx, table, matched, parsed.order_by)


def _compute_stats(rows: list[dict[str, Any]], request: Request) -> dict[str, Any]:
    qp = request.query_params
    stats: dict[str, Any] = {}
    want_count = qp.get("sysparm_count", "true").lower() != "false"
    if want_count:
        stats["count"] = str(len(rows))

    for agg_name, param_name in (
        ("avg", "sysparm_avg_fields"),
        ("min", "sysparm_min_fields"),
        ("max", "sysparm_max_fields"),
        ("sum", "sysparm_sum_fields"),
    ):
        fields = _parse_fields(qp.get(param_name))
        if not fields:
            continue
        bucket: dict[str, str] = {}
        for field in fields:
            nums: list[float] = []
            for row in rows:
                try:
                    nums.append(float(row.get(field, "")))
                except (TypeError, ValueError):
                    continue
            if not nums:
                bucket[field] = "0"
            elif agg_name == "avg":
                bucket[field] = f"{sum(nums) / len(nums):.2f}"
            elif agg_name == "min":
                bucket[field] = str(min(nums))
            elif agg_name == "max":
                bucket[field] = str(max(nums))
            elif agg_name == "sum":
                bucket[field] = str(sum(nums))
        stats[agg_name] = bucket
    return stats


def register(app: FastAPI, ctx: ProviderContext) -> None:
    """Register ServiceNow OAuth, REST Table API, and Stats API routes."""

    @app.get("/oauth_auth.do")
    async def oauth_authorize(request: Request) -> Response:
        return await handle_oauth_authorize(request, ctx)

    @app.post("/oauth_token.do")
    async def oauth_token(request: Request) -> JSONResponse:
        return await handle_oauth_token(request, ctx)

    @app.get("/api/now/table/{table}")
    async def list_records(request: Request, table: str) -> JSONResponse:
        _ensure_table(table)
        auth = authenticate(request, ctx)
        qp = request.query_params

        matched = _filter_visible_records(ctx, auth, table, request)
        total = len(matched)

        limit = _parse_int_param(qp.get("sysparm_limit"), default=DEFAULT_LIMIT, minimum=1, maximum=MAX_LIMIT)
        offset = _parse_int_param(qp.get("sysparm_offset"), default=0, minimum=0)
        page = matched[offset : offset + limit]

        fields = _parse_fields(qp.get("sysparm_fields"))
        dv = qp.get("sysparm_display_value", "false")
        exclude_link = qp.get("sysparm_exclude_reference_link", "false").lower() == "true"
        base_url = external_base(request)

        serialized = [
            serialize_record(
                ctx,
                table,
                rec,
                base_url=base_url,
                display_value=dv,
                exclude_reference_link=exclude_link,
                fields=fields,
            )
            for rec in page
        ]

        headers: dict[str, str] = {"X-Total-Count": str(total)}
        if qp.get("sysparm_suppress_pagination_header", "false").lower() != "true":
            headers["Link"] = _build_link_header(request, table, total=total, limit=limit, offset=offset)

        return JSONResponse({"result": serialized}, status_code=200, headers=headers)

    @app.post("/api/now/table/{table}", status_code=201)
    async def create_record(request: Request, table: str) -> JSONResponse:
        _ensure_table(table)
        auth = authenticate(request, ctx)
        if not can_create_record(auth, table):
            raise sn_error(
                403,
                "User Not Authorized",
                f"Failed to pass create ACL check on table '{table}'.",
            )
        try:
            body = await request.json()
        except ValueError as exc:
            raise sn_error(400, "Invalid JSON payload", "Request body must be a JSON object.") from exc
        if not isinstance(body, dict):
            raise sn_error(400, "Invalid JSON payload", "Request body must be a JSON object.")

        now_str = sn_datetime(ctx.clock.now())
        incoming = _normalize_incoming_fields(ctx, table, body)
        record = _apply_table_defaults(ctx, table, auth, incoming, now_str)
        ctx.store[table].put(record, key="sys_id")
        _record_journal_entries(
            ctx,
            table,
            record,
            incoming,
            author_username=auth.user_name,
            now_str=now_str,
        )

        qp = request.query_params
        base_url = external_base(request)
        serialized = serialize_record(
            ctx,
            table,
            record,
            base_url=base_url,
            display_value=qp.get("sysparm_display_value", "false"),
            exclude_reference_link=qp.get("sysparm_exclude_reference_link", "false").lower() == "true",
            fields=_parse_fields(qp.get("sysparm_fields")),
        )
        return JSONResponse(
            {"result": serialized},
            status_code=201,
            headers={"Location": f"{base_url}/api/now/table/{table}/{record['sys_id']}"},
        )

    @app.get("/api/now/table/{table}/{sys_id}")
    async def get_record(request: Request, table: str, sys_id: str) -> JSONResponse:
        _ensure_table(table)
        auth = authenticate(request, ctx)
        record = ctx.store[table].get(sys_id)
        if record is None:
            raise sn_error(404, "No Record found", f"Record '{sys_id}' not found in table '{table}'.")
        if not can_read_record(ctx, auth, table, record):
            raise sn_error(
                403,
                "User Not Authorized",
                f"Failed to pass read ACL check on table '{table}' for record '{sys_id}'.",
            )
        qp = request.query_params
        serialized = serialize_record(
            ctx,
            table,
            record,
            base_url=external_base(request),
            display_value=qp.get("sysparm_display_value", "false"),
            exclude_reference_link=qp.get("sysparm_exclude_reference_link", "false").lower() == "true",
            fields=_parse_fields(qp.get("sysparm_fields")),
        )
        return JSONResponse({"result": serialized}, status_code=200)

    async def _update_record(request: Request, table: str, sys_id: str) -> JSONResponse:
        _ensure_table(table)
        auth = authenticate(request, ctx)
        record = ctx.store[table].get(sys_id)
        if record is None:
            raise sn_error(404, "No Record found", f"Record '{sys_id}' not found in table '{table}'.")
        if not can_update_record(ctx, auth, table, record):
            raise sn_error(
                403,
                "User Not Authorized",
                f"Failed to pass write ACL check on table '{table}' for record '{sys_id}'.",
            )
        try:
            body = await request.json()
        except ValueError as exc:
            raise sn_error(400, "Invalid JSON payload", "Request body must be a JSON object.") from exc
        if not isinstance(body, dict):
            raise sn_error(400, "Invalid JSON payload", "Request body must be a JSON object.")

        incoming = _normalize_incoming_fields(ctx, table, body)
        incoming.pop("sys_id", None)
        if not auth.is_privileged and "work_notes" in incoming:
            raise sn_error(403, "User Not Authorized", "Standard users cannot modify internal work_notes.")

        now_str = sn_datetime(ctx.clock.now())
        record.update(incoming)
        record["sys_updated_on"] = now_str
        record["sys_updated_by"] = auth.user_name

        if table == "incident":
            state = record.get("state")
            if state in ("7", "8") and "active" not in incoming:
                record["active"] = "false"
            if state == "6" and not record.get("resolved_at"):
                record["resolved_at"] = now_str
            if state == "7" and not record.get("closed_at"):
                record["closed_at"] = now_str
        elif table == "change_request":
            if record.get("state") in ("3", "4") and "active" not in incoming:
                record["active"] = "false"

        _record_journal_entries(
            ctx,
            table,
            record,
            incoming,
            author_username=auth.user_name,
            now_str=now_str,
        )

        qp = request.query_params
        serialized = serialize_record(
            ctx,
            table,
            record,
            base_url=external_base(request),
            display_value=qp.get("sysparm_display_value", "false"),
            exclude_reference_link=qp.get("sysparm_exclude_reference_link", "false").lower() == "true",
            fields=_parse_fields(qp.get("sysparm_fields")),
        )
        return JSONResponse({"result": serialized}, status_code=200)

    @app.patch("/api/now/table/{table}/{sys_id}")
    async def patch_record(request: Request, table: str, sys_id: str) -> JSONResponse:
        return await _update_record(request, table, sys_id)

    @app.put("/api/now/table/{table}/{sys_id}")
    async def put_record(request: Request, table: str, sys_id: str) -> JSONResponse:
        return await _update_record(request, table, sys_id)

    @app.delete("/api/now/table/{table}/{sys_id}", status_code=204)
    async def delete_record(request: Request, table: str, sys_id: str) -> Response:
        _ensure_table(table)
        auth = authenticate(request, ctx)
        record = ctx.store[table].get(sys_id)
        if record is None:
            raise sn_error(404, "No Record found", f"Record '{sys_id}' not found in table '{table}'.")
        if not can_delete_record(auth, table):
            raise sn_error(
                403,
                "User Not Authorized",
                f"Failed to pass delete ACL check on table '{table}' for record '{sys_id}'.",
            )
        ctx.store[table].delete(sys_id)
        return Response(status_code=204)

    @app.get("/api/now/stats/{table}")
    async def aggregate_stats(request: Request, table: str) -> JSONResponse:
        _ensure_table(table)
        auth = authenticate(request, ctx)
        matched = _filter_visible_records(ctx, auth, table, request)
        group_fields = _parse_fields(request.query_params.get("sysparm_group_by"))

        if not group_fields:
            return JSONResponse({"result": {"stats": _compute_stats(matched, request)}}, status_code=200)

        buckets: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for row in matched:
            key = tuple(str(row.get(f, "")) for f in group_fields)
            buckets.setdefault(key, []).append(row)

        grouped_result: list[dict[str, Any]] = []
        for key, rows in buckets.items():
            grouped_result.append(
                {
                    "stats": _compute_stats(rows, request),
                    "groupby_fields": [
                        {
                            "field": field,
                            "value": val,
                            "display_value": display_value_for(ctx, table, field, val),
                        }
                        for field, val in zip(group_fields, key, strict=True)
                    ],
                }
            )
        return JSONResponse({"result": grouped_result}, status_code=200)
