"""Shared constants, Shopify wire helpers, cursor pagination, and error formatting."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlencode

from fastapi import Request, Response

from emulators.core.errors import EmulatorError
from emulators.core.ids import b64url, b64url_decode
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record

API_VERSION = "2024-10"
API_PREFIX = f"/admin/api/{API_VERSION}"
SHOP_DOMAIN = "halcyonadvisory.myshopify.com"
DEFAULT_ACCESS_TOKEN = "shpat_halcyon_local"
DEFAULT_CLIENT_ID = "shopify-test-client"
DEFAULT_CLIENT_SECRET = "shopify-test-secret"
DEFAULT_WEBHOOK_SECRET = "shpss_halcyon_webhook_secret"
BUCKET_LIMIT = 40
BUCKET_LEAK_PER_SEC = 2.0

READ_SCOPES: tuple[str, ...] = (
    "read_products",
    "read_inventory",
    "read_locations",
    "read_customers",
    "read_orders",
    "read_draft_orders",
    "read_fulfillments",
    "read_webhooks",
)

WRITE_SCOPES: tuple[str, ...] = (
    "write_products",
    "write_inventory",
    "write_customers",
    "write_orders",
    "write_draft_orders",
    "write_fulfillments",
    "write_webhooks",
)

ALL_SCOPES: tuple[str, ...] = (*READ_SCOPES, *WRITE_SCOPES)

WEBHOOK_TOPICS: tuple[str, ...] = (
    "orders/create",
    "orders/updated",
    "orders/cancelled",
    "orders/fulfilled",
    "products/create",
    "products/update",
    "products/delete",
    "inventory_levels/update",
    "customers/create",
    "customers/update",
    "draft_orders/create",
    "draft_orders/update",
    "refunds/create",
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """Convert a product title into a Shopify-style URL handle."""
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    return slug or "item"


def fmt_money(value: float | int | str) -> str:
    """Format a monetary amount as a Shopify two-decimal string (e.g. ``"29.00"``)."""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "0.00"


def error_body(status: int, code: str, message: str, errors: Any = None) -> Record:
    """Shopify Admin REST API error envelope: ``{"errors": ...}``."""
    if errors is not None:
        return {"errors": errors}
    if status == 404:
        return {"errors": "Not Found"}
    return {"errors": message or code}


def fail(status: int, message: str = "", *, errors: Any = None) -> EmulatorError:
    """Raise a Shopify-shaped :class:`EmulatorError`."""
    return EmulatorError(status, error_body(status, "", message, errors=errors))


def next_int_id(ctx: ProviderContext, name: str, start: int = 1) -> int:
    """Monotonic integer ID persisted in ``ctx.store.meta`` so reset/snapshots restore it."""
    with ctx.store.lock:
        counters: dict[str, int] = ctx.store.meta.setdefault("_counters", {})
        current = counters.get(name, start - 1) + 1
        counters[name] = current
        return current


def public(record: Record) -> Record:
    """Return a shallow copy of ``record`` with internal ``_``-prefixed fields stripped."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


def public_list(records: list[Record]) -> list[Record]:
    return [public(r) for r in records]


def project_fields(record: Record, fields_param: str | None) -> Record:
    """Apply Shopify's ``?fields=id,title,...`` projection when requested."""
    clean = public(record)
    if not fields_param:
        return clean
    wanted = {f.strip() for f in fields_param.split(",") if f.strip()}
    if not wanted:
        return clean
    return {k: v for k, v in clean.items() if k in wanted}


def require_body_dict(body: Any, label: str = "Request body") -> Record:
    if not isinstance(body, dict):
        raise fail(400, f"{label} must be a JSON object.")
    return body


def unwrap_resource(body: Any, key: str) -> Record:
    """Unwrap Shopify's standard ``{"<resource>": {...}}`` request envelope."""
    data = require_body_dict(body)
    inner = data.get(key)
    if not isinstance(inner, dict):
        raise fail(400, f"Required parameter missing or invalid: {key}")
    return inner


def parse_csv_ints(value: str | None, param_name: str) -> set[int] | None:
    if not value:
        return None
    result: set[int] = set()
    for part in value.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            result.add(int(text))
        except ValueError as exc:
            raise fail(400, f"Invalid integer in {param_name}: {text!r}") from exc
    return result or None


def _encode_cursor(offset: int) -> str:
    raw = json.dumps({"o": offset}, separators=(",", ":")).encode("utf-8")
    return b64url(raw)


def _decode_cursor(token: str) -> int:
    try:
        data = json.loads(b64url_decode(token).decode("utf-8"))
        offset = int(data["o"])
    except (ValueError, KeyError, TypeError) as exc:
        raise fail(400, "Invalid page_info cursor.") from exc
    if offset < 0:
        raise fail(400, "Invalid page_info cursor.")
    return offset


def paginate_cursor(
    request: Request,
    response: Response,
    items: list[Record],
    *,
    default_limit: int = 50,
    max_limit: int = 250,
) -> list[Record]:
    """Slice ``items`` using Shopify cursor pagination (``limit`` & ``page_info``) and set ``Link`` header."""
    qp = request.query_params
    raw_limit = qp.get("limit")
    try:
        limit = int(raw_limit) if raw_limit is not None else default_limit
    except ValueError as exc:
        raise fail(400, "limit must be an integer.") from exc
    if limit < 1 or limit > max_limit:
        raise fail(400, f"limit must be between 1 and {max_limit}.")

    page_info = qp.get("page_info")
    offset = _decode_cursor(page_info) if page_info else 0

    total = len(items)
    chunk = items[offset : offset + limit]

    path = request.url.path.removeprefix(request.scope.get("root_path", ""))
    base_url = external_base(request) + path

    # Preserve non-pagination query params (e.g. fields, status) in cursor links for client convenience.
    preserved: list[tuple[str, str]] = [
        (k, v) for k, v in qp.multi_items() if k not in ("page_info", "limit")
    ]

    links: list[str] = []
    if offset > 0:
        prev_offset = max(0, offset - limit)
        prev_params = [*preserved, ("limit", str(limit)), ("page_info", _encode_cursor(prev_offset))]
        links.append(f'<{base_url}?{urlencode(prev_params)}>; rel="previous"')
    if offset + limit < total:
        next_offset = offset + limit
        next_params = [*preserved, ("limit", str(limit)), ("page_info", _encode_cursor(next_offset))]
        links.append(f'<{base_url}?{urlencode(next_params)}>; rel="next"')
    if links:
        response.headers["Link"] = ", ".join(links)

    return chunk


def filter_by_time(
    records: list[Record],
    field: str,
    min_val: str | None,
    max_val: str | None,
) -> list[Record]:
    """Filter records by ISO-8601 min/max bounds on ``field``."""
    if not min_val and not max_val:
        return records
    out = records
    if min_val:
        out = [r for r in out if (r.get(field) or "") >= min_val]
    if max_val:
        out = [r for r in out if (r.get(field) or "") <= max_val]
    return out


def shopify_address(
    addr: object, *, first_name: str = "", last_name: str = "", company: str = "", phone: str = ""
) -> Record:
    """Project a world :class:`Address` into Shopify's address object shape."""
    street = getattr(addr, "street", "")
    city = getattr(addr, "city", "")
    state = getattr(addr, "state", "")
    postal = getattr(addr, "postal_code", "")
    country = getattr(addr, "country", "")
    country_code = getattr(addr, "country_code", "")
    name = f"{first_name} {last_name}".strip() or company
    return {
        "first_name": first_name,
        "last_name": last_name,
        "name": name,
        "company": company or None,
        "address1": street,
        "address2": "",
        "city": city,
        "province": state,
        "province_code": state,
        "zip": postal,
        "country": country,
        "country_code": country_code,
        "country_name": country,
        "phone": phone or None,
    }
