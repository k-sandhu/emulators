"""Shared constants, wire helpers, pagination, and error formatting for ShipBob."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import Request, Response

from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record

ALL_SCOPES: tuple[str, ...] = (
    "channels_read",
    "orders_read",
    "orders_write",
    "products_read",
    "products_write",
    "inventory_read",
    "inventory_write",
    "receiving_read",
    "receiving_write",
    "fulfillments_read",
    "returns_read",
    "returns_write",
    "webhooks_read",
    "webhooks_write",
)

OIDC_SCOPES: tuple[str, ...] = ("openid", "offline_access", *ALL_SCOPES)

WEBHOOK_TOPICS: tuple[str, ...] = (
    "order_shipped",
    "order_shipment_delivered",
    "order_shipment_cancelled",
    "order_shipment_on_hold",
    "order_shipment_exception",
    "shipment_packed",
    "wro_completed",
    "inventory_level_updated",
    "return_completed",
)

DEFAULT_CHANNEL_ID = 1001
MERCHANT_CHANNEL_IDS = frozenset({1001, 1002, 1003})
RATE_LIMIT_PER_MINUTE = 150


def error_body(status: int, code: str, message: str, errors: dict[str, list[str]] | None = None) -> Record:
    """ShipBob-shaped error envelope."""
    detail = errors if errors is not None else {code: [message]}
    return {"message": message, "code": code, "errors": detail}


def fail(
    status: int,
    message: str,
    *,
    code: str | None = None,
    errors: dict[str, list[str]] | None = None,
) -> EmulatorError:
    default_codes = {
        400: "BadRequest",
        401: "Unauthorized",
        403: "Forbidden",
        404: "NotFound",
        409: "Conflict",
        422: "UnprocessableEntity",
        429: "TooManyRequests",
    }
    err_code = code or default_codes.get(status, "Error")
    return EmulatorError(status, error_body(status, err_code, message, errors))


def next_int_id(ctx: ProviderContext, name: str, start: int = 1) -> int:
    """Monotonic integer ID stored in ``ctx.store.meta`` so snapshots/resets restore it cleanly."""
    with ctx.store.lock:
        counters: dict[str, int] = ctx.store.meta.setdefault("_counters", {})
        current = counters.get(name, start - 1) + 1
        counters[name] = current
        return current


def public(record: Record) -> Record:
    """Return a shallow copy of ``record`` without private ``_``-prefixed fields."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


def public_list(records: list[Record]) -> list[Record]:
    return [public(r) for r in records]


def qget(request: Request, *names: str) -> str | None:
    """Case-tolerant query parameter lookup (ShipBob uses PascalCase like ``Page``, ``Limit``)."""
    qp = request.query_params
    for name in names:
        if name in qp:
            return qp[name]
    lower_map = {k.lower(): v for k, v in qp.items()}
    for name in names:
        val = lower_map.get(name.lower())
        if val is not None:
            return val
    return None


def parse_bool(value: str | None) -> bool | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    raise fail(400, f"Invalid boolean query parameter: {value!r}.")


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
            raise fail(400, f"Invalid integer in {param_name}: {text!r}.") from exc
    return result


def parse_csv_strs(value: str | None) -> set[str] | None:
    if not value:
        return None
    items = {part.strip() for part in value.split(",") if part.strip()}
    return items or None


def paginate(
    request: Request,
    response: Response,
    items: list[Record],
    *,
    default_limit: int = 50,
    max_limit: int = 250,
) -> list[Record]:
    """Slice ``items`` by 1-based ``Page`` and ``Limit`` and set ``Next-Page`` header when more exist."""
    raw_page = qget(request, "Page", "page")
    raw_limit = qget(request, "Limit", "limit")
    try:
        page = int(raw_page) if raw_page is not None else 1
        limit = int(raw_limit) if raw_limit is not None else default_limit
    except ValueError as exc:
        raise fail(400, "Page and Limit must be integers.") from exc
    if page < 1:
        raise fail(400, "Page must be >= 1.")
    if limit < 1 or limit > max_limit:
        raise fail(400, f"Limit must be between 1 and {max_limit}.")

    total = len(items)
    start = (page - 1) * limit
    chunk = items[start : start + limit]
    response.headers["Total-Count"] = str(total)
    if start + limit < total:
        # Preserve all existing query parameters except Page/Limit
        preserved: list[tuple[str, str]] = [
            (k, v) for k, v in request.query_params.multi_items() if k.lower() not in ("page", "limit")
        ]
        preserved.append(("Page", str(page + 1)))
        preserved.append(("Limit", str(limit)))
        path = request.url.path.removeprefix(request.scope.get("root_path", ""))
        base = external_base(request) + path
        response.headers["Next-Page"] = f"{base}?{urlencode(preserved)}"
    return chunk


def require_body_dict(body: Any, label: str = "Request body") -> Record:
    if not isinstance(body, dict):
        raise fail(400, f"{label} must be a JSON object.")
    return body
