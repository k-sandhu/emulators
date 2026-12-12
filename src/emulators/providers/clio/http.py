"""Wire formats shared by Clio Manage v4 resources."""

from __future__ import annotations

import re
from email.utils import format_datetime
from typing import Any
from urllib.parse import urlencode

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.ids import b64url, b64url_decode
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record

ERRORS = {
    400: "BadRequestError",
    401: "UnauthorizedError",
    403: "ForbiddenError",
    404: "NotFoundError",
    412: "PreconditionFailedError",
    422: "ValidationError",
    429: "RateLimitError",
}


def error(status: int, message: str, kind: str | None = None) -> EmulatorError:
    return EmulatorError(status, {"error": {"type": kind or ERRORS[status], "message": message}})


RELATIONS = {
    "webhooks": {"user": "users"},
    "matters": {"client": "contacts", "responsible_attorney": "users"},
    "activities": {"matter": "matters", "user": "users"},
}
FIELDS = {
    "webhooks": "url fields model status events expires_at",
    "users": "name first_name last_name email enabled initials account_owner",
    "contacts": "name type first_name last_name primary_email_address primary_phone_number is_client",
    "matters": (
        "display_number number description status client_id client_reference "
        "billable open_date pending_date close_date"
    ),
    "activities": "type date quantity quantity_in_hours note price total billed on_bill",
}
DEFAULT = "id,etag"
FIELD = re.compile(r"(\w+)(?:\{([\w,]+)\})?(?:,|$)")


def fields(kind: str, spec: str) -> Record:
    """Validate the selection before running a write or scanning an empty list."""
    spec = spec.replace(" ", "")
    result: Record = {}
    allowed = {"id", "etag", "created_at", "updated_at", *FIELDS[kind].split()}
    offset = 0
    while offset < len(spec):
        match = FIELD.match(spec, offset)
        if not match:
            raise error(400, "Invalid fields parameter.")
        name, subset = match.groups()
        relation = RELATIONS.get(kind, {}).get(name)
        if relation:
            result[name] = fields(relation, subset or DEFAULT)
        elif name in allowed and not subset:
            result[name] = None
        else:
            raise error(400, f"Invalid field: {name}.")
        offset = match.end()
    if not result or spec.endswith(","):
        raise error(400, "Invalid fields parameter.")
    return result


def project(ctx: ProviderContext, kind: str, row: Record, selection: Record) -> Record:
    result: Record = {}
    for name, subset in selection.items():
        value = row.get(name)
        if subset and value:
            target = RELATIONS[kind][name]
            linked = ctx.store[target].get(str(value["id"]))
            value = project(ctx, target, linked, subset) if linked else None
        result[name] = value
    return result


def single(ctx: ProviderContext, request: Request, kind: str, row: Record, selection: Record) -> Response:
    stamp = format_datetime(parse_instant(row["updated_at"]), usegmt=True)
    headers = {"ETag": row["etag"], "Last-Modified": stamp}
    if request.method == "GET" and (
        request.headers.get("if-none-match") == row["etag"]
        or request.headers.get("if-modified-since") == stamp
    ):
        return Response(status_code=304, headers=headers)
    return JSONResponse(
        {"data": project(ctx, kind, row, selection)},
        status_code=201 if request.method == "POST" else 200,
        headers=headers,
    )


def listing(
    ctx: ProviderContext, request: Request, kind: str, rows: list[Record], selection: Record
) -> Record:
    q = request.query_params
    order = q.get("order", "id(asc)")
    cursor = order == "id(asc)" and "offset" not in q
    rows.sort(key=lambda r: r["id"], reverse=order == "id(desc)")
    try:
        size = int(q.get("limit", "200"))
        offset = int(q.get("offset", "0"))
        if "page_token" in q:
            if not cursor:
                raise ValueError
            after = int(b64url_decode(q["page_token"]))
            offset = next((i for i, row in enumerate(rows) if row["id"] > after), len(rows))
        if size < 1 or size > 200 or offset < 0 or (not cursor and offset >= 10000):
            raise ValueError
    except ValueError as exc:
        raise error(422, "Invalid pagination parameters.", "ArgumentError") from exc

    def link(**params: Any) -> str:
        path = request.url.path.removeprefix(request.scope.get("root_path", ""))
        merged = [(k, v) for k, v in q.multi_items() if k not in {"offset", "page_token"}]
        return external_base(request) + path + "?" + urlencode([*merged, *params.items()])

    batch = rows[offset : offset + size]
    paging = {}
    if offset and not cursor:
        paging["previous"] = link(offset=max(0, offset - size))
    if offset + size < len(rows):
        paging["next"] = (
            link(page_token=b64url(str(batch[-1]["id"]).encode())) if cursor else link(offset=offset + size)
        )
    return {"meta": {"paging": paging}, "data": [project(ctx, kind, row, selection) for row in batch]}


async def body(request: Request) -> Record:
    try:
        data = await request.json()
    except ValueError as exc:
        raise error(400, "Malformed JSON.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise error(400, "A data object is required.")
    return data["data"]
