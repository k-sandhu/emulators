"""Shared helpers for the Cin7 Core (DEAR Inventory) API v2 emulator."""

from __future__ import annotations

import json
from dataclasses import dataclass

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

DEFAULT_ACCOUNT_ID = "halcyon-cin7-acct"
DEFAULT_APP_KEY = "cin7_app_key_local"

WEBHOOK_TOPICS: frozenset[str] = frozenset(
    {
        "Sale/OrderAuthorised",
        "Sale/ShipmentAuthorised",
        "Purchase/StockReceived",
        "Stock/AvailableStockLevelChanged",
        "StockTransfer/Completed",
    }
)


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Resolved caller identity and RBAC role."""

    actor: str
    is_admin: bool
    user_id: str | None = None
    via: str = "headers"


def error_body(status: int, code: str, message: str) -> list[Record]:
    """Cin7 Core / DEAR returns errors as a JSON array of ``{ErrorCode, Exception}``."""
    _ = code
    return [{"ErrorCode": status, "Exception": message}]


def fail(status: int, message: str, *, error_code: int | None = None) -> EmulatorError:
    return EmulatorError(
        status,
        [{"ErrorCode": status if error_code is None else error_code, "Exception": message}],
    )


def authenticate(request: Request, ctx: ProviderContext) -> AuthContext:
    """Validate DEAR API key headers or a control-plane Bearer token."""
    acct_hdr = request.headers.get("api-auth-accountid")
    key_hdr = request.headers.get("api-auth-applicationkey")
    if acct_hdr is not None or key_hdr is not None:
        expected_acct = ctx.setting("ACCOUNT_ID", DEFAULT_ACCOUNT_ID)
        expected_key = ctx.setting("APP_KEY", DEFAULT_APP_KEY)
        if acct_hdr == expected_acct and key_hdr == expected_key and expected_acct and expected_key:
            return AuthContext(actor=expected_acct, is_admin=True, via="headers")
        raise fail(401, "Invalid api-auth-accountid or api-auth-applicationkey.")

    token = bearer_token(request)
    if not token:
        raise fail(401, "Missing authentication credentials.")

    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise fail(401, "Invalid or expired bearer token.")

    if grant.app_only:
        return AuthContext(actor=grant.client_id or "app", is_admin=True, via="bearer")

    uid = (grant.user_id or "").strip()
    for person in ctx.world.active_employees:
        if uid == person.id or uid.lower() == person.email.lower():
            return AuthContext(
                actor=person.email,
                is_admin=person.is_admin,
                user_id=person.id,
                via="bearer",
            )
    raise fail(401, "Unknown or inactive user in token.")


def require_admin(auth: AuthContext, action_desc: str = "this operation") -> None:
    """Enforce admin-only operations for delegated non-admin tokens."""
    if not auth.is_admin:
        raise fail(403, f"Insufficient permissions for {action_desc}.")


def qparam(request: Request, *names: str) -> str | None:
    """Case-insensitive query parameter lookup supporting PascalCase and lowercase names."""
    wanted = {n.lower() for n in names}
    for key, value in request.query_params.multi_items():
        if key.lower() in wanted:
            return value
    return None


def parse_pagination(request: Request) -> tuple[int, int]:
    """Parse DEAR 1-based ``Page`` and ``Limit`` (1..1000, default 100)."""
    raw_page = qparam(request, "Page")
    raw_limit = qparam(request, "Limit")
    try:
        page = int(raw_page) if raw_page is not None else 1
        limit = int(raw_limit) if raw_limit is not None else 100
    except ValueError as exc:
        raise fail(400, "Page and Limit must be integers.") from exc
    if page < 1:
        raise fail(400, "Page must be >= 1.")
    if limit < 1 or limit > 1000:
        raise fail(400, "Limit must be between 1 and 1000.")
    return page, limit


def paginate(items: list[Record], page: int, limit: int, key: str) -> Record:
    """Slice ``items`` into a DEAR v2 paginated envelope."""
    start = (page - 1) * limit
    return {
        "Total": len(items),
        "Page": page,
        key: items[start : start + limit],
    }


def next_seq(ctx: ProviderContext, name: str, start: int = 1) -> int:
    """Store-backed monotonic sequence so ``POST /_emulator/reset`` resets counters cleanly."""
    with ctx.store.lock:
        seqs = ctx.store.meta.setdefault("sequences", {})
        val = int(seqs.get(name, start - 1)) + 1
        seqs[name] = val
        return val


async def read_json_object(request: Request) -> Record:
    """Parse a JSON object request body, raising a DEAR 400 error on invalid input."""
    try:
        body = await request.json()
    except Exception as exc:
        raise fail(400, "Request body must be valid JSON.") from exc
    if not isinstance(body, dict):
        raise fail(400, "Request body must be a JSON object.")
    return body


def resolve_location(ctx: ProviderContext, ref: str | None) -> Record:
    """Find a location by exact ID, Name (case-insensitive), or Code."""
    if not ref or not isinstance(ref, str):
        raise fail(400, "Location is required.")
    target = ref.strip()
    lower = target.lower()
    for loc in ctx.store["locations"]:
        if (
            loc["ID"].lower() == lower
            or loc["Name"].lower() == lower
            or str(loc.get("Code", "")).lower() == lower
        ):
            return loc
    raise fail(404, f"Location '{target}' not found.")


def ensure_bin_on_location(loc: Record, bin_name: str | None) -> None:
    """Ensure a bin exists in ``loc['Bins']`` when stock is placed into a new bin."""
    if not bin_name:
        return
    lower = bin_name.lower()
    for b in loc.setdefault("Bins", []):
        if str(b.get("Name", "")).lower() == lower:
            return
    loc["Bins"].append(
        {
            "ID": stable_guid("cin7", "bin", loc["ID"], bin_name),
            "Name": bin_name,
            "IsDeprecated": False,
            "IsStaging": False,
        }
    )


def resolve_product(
    ctx: ProviderContext,
    *,
    product_id: str | None = None,
    sku: str | None = None,
) -> Record:
    """Find a product by ProductID or SKU (case-insensitive)."""
    if product_id:
        prod = ctx.store["products"].get(product_id)
        if prod is not None:
            return prod
    if sku:
        lower = sku.strip().lower()
        for prod in ctx.store["products"]:
            if prod["SKU"].lower() == lower:
                return prod
    label = sku or product_id or "(missing)"
    raise fail(404, f"Product '{label}' not found.")


def availability_key(product_id: str, location_name: str, bin_name: str | None, batch: str | None) -> str:
    return "|".join(
        [
            product_id.lower(),
            location_name.strip().lower(),
            (bin_name or "").strip().lower(),
            (batch or "").strip().lower(),
        ]
    )


def recompute_available(row: Record) -> Record:
    """Keep ``StockOnHand == OnHand`` and ``Available == max(0.0, OnHand - Allocated)``."""
    on_hand = round(float(row.get("OnHand", 0.0)), 4)
    allocated = round(max(0.0, float(row.get("Allocated", 0.0))), 4)
    on_order = round(max(0.0, float(row.get("OnOrder", 0.0))), 4)
    in_transit = round(max(0.0, float(row.get("InTransit", 0.0))), 4)
    row["OnHand"] = on_hand
    row["StockOnHand"] = on_hand
    row["Allocated"] = allocated
    row["Available"] = round(max(0.0, on_hand - allocated), 4)
    row["OnOrder"] = on_order
    row["InTransit"] = in_transit
    return row


def find_availability_rows(
    ctx: ProviderContext,
    *,
    product_id: str | None = None,
    sku: str | None = None,
    location: str | None = None,
    bin_name: str | None = None,
    batch: str | None = None,
) -> list[Record]:
    """Return matching availability records in deterministic insertion order."""
    out: list[Record] = []
    pid_l = product_id.lower() if product_id else None
    sku_l = sku.lower() if sku else None
    loc_l = location.lower() if location else None
    bin_l = bin_name.lower() if bin_name is not None else None
    batch_l = batch.lower() if batch is not None else None
    for row in ctx.store["availability"]:
        if pid_l and row["ID"].lower() != pid_l:
            continue
        if sku_l and row["SKU"].lower() != sku_l:
            continue
        if loc_l and row["Location"].lower() != loc_l:
            continue
        if bin_l is not None and (row.get("Bin") or "").lower() != bin_l:
            continue
        if batch_l is not None and (row.get("Batch") or "").lower() != batch_l:
            continue
        out.append(row)
    return out


def find_or_create_availability(
    ctx: ProviderContext,
    product: Record,
    location: Record,
    *,
    bin_name: str | None = None,
    batch: str | None = None,
    expiry_date: str | None = None,
) -> Record:
    """Locate an availability bucket for ``(product, location, bin, batch)`` or create it."""
    target_bin = bin_name
    target_batch = batch
    # If caller omitted bin/batch, try to match the primary existing row at that location first.
    if target_bin is None and target_batch is None:
        existing_rows = find_availability_rows(ctx, product_id=product["ID"], location=location["Name"])
        if existing_rows:
            return existing_rows[0]
    elif target_batch is None:
        existing_rows = find_availability_rows(
            ctx,
            product_id=product["ID"],
            location=location["Name"],
            bin_name=target_bin,
        )
        if existing_rows:
            return existing_rows[0]
    elif target_bin is None:
        existing_rows = find_availability_rows(
            ctx,
            product_id=product["ID"],
            location=location["Name"],
            batch=target_batch,
        )
        if existing_rows:
            return existing_rows[0]

    key = availability_key(product["ID"], location["Name"], target_bin, target_batch)
    existing = ctx.store["availability"].get(key)
    if existing is not None:
        if expiry_date and not existing.get("ExpiryDate"):
            existing["ExpiryDate"] = expiry_date
        return existing

    if target_bin:
        ensure_bin_on_location(location, target_bin)

    row: Record = {
        "ID": product["ID"],
        "SKU": product["SKU"],
        "Name": product["Name"],
        "Barcode": product.get("Barcode", ""),
        "Location": location["Name"],
        "Bin": target_bin or "",
        "Batch": target_batch,
        "ExpiryDate": expiry_date,
        "OnHand": 0.0,
        "Allocated": 0.0,
        "Available": 0.0,
        "OnOrder": 0.0,
        "StockOnHand": 0.0,
        "InTransit": 0.0,
        "NextDeliveryDate": None,
    }
    return ctx.store["availability"].put_as(key, row)


def record_stock_transaction(
    ctx: ProviderContext,
    *,
    kind: str,
    task_id: str,
    reference: str,
    row: Record,
    quantity_delta: float,
    unit_cost: float,
    before_on_hand: float,
    after_on_hand: float,
) -> Record:
    """Append an immutable stock movement audit record."""
    txn_id = ctx.ids.guid()
    entry: Record = {
        "TransactionID": txn_id,
        "Type": kind,
        "TaskID": task_id,
        "Reference": reference,
        "EffectiveDate": isoformat_z(ctx.clock.now()),
        "ProductID": row["ID"],
        "SKU": row["SKU"],
        "Location": row["Location"],
        "Bin": row.get("Bin", ""),
        "BatchSN": row.get("Batch"),
        "QuantityDelta": round(quantity_delta, 4),
        "UnitCost": round(unit_cost, 4),
        "TotalCost": round(quantity_delta * unit_cost, 2),
        "BeforeOnHand": round(before_on_hand, 4),
        "AfterOnHand": round(after_on_hand, 4),
    }
    ctx.store["stock_transactions"].put_as(txn_id, entry)
    return entry


def public_webhook(record: Record) -> Record:
    """Strip internal secret fields before returning webhook metadata."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


async def emit_webhook(ctx: ProviderContext, topic: str, payload: Record) -> None:
    """Deliver a Cin7 Core / DEAR signed webhook to all active subscribers for ``topic``."""
    subscribers = [
        hook for hook in ctx.store["webhooks"] if hook.get("IsActive", True) and hook.get("Type") == topic
    ]
    if not subscribers:
        return

    envelope: Record = {
        "EventID": ctx.ids.guid(),
        "EventType": topic,
        "Timestamp": isoformat_z(ctx.clock.now()),
        **payload,
    }
    raw = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
    default_secret = ctx.setting("WEBHOOK_SECRET") or ctx.setting("APP_KEY", DEFAULT_APP_KEY) or ""

    for hook in subscribers:
        secret_rec = ctx.store["_webhook_secrets"].get(hook["ID"])
        secret = (secret_rec.get("secret") if secret_rec else None) or default_secret
        headers: dict[str, str] = {
            "X-DEAR-Event": topic,
            "X-DEAR-Signature": hmac_sha256_hex(secret, raw),
        }
        bearer = hook.get("ExternalBearerToken")
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        for custom in hook.get("ExternalHeaders") or []:
            k = custom.get("Key")
            v = custom.get("Value")
            if k and v is not None:
                headers[str(k)] = str(v)
        await ctx.webhooks.deliver(
            hook["ExternalURL"],
            raw,
            headers=headers,
            event_type=topic,
            metadata={"webhook_id": hook["ID"]},
        )


def stock_change_payload(row: Record) -> Record:
    """Build payload for ``Stock/AvailableStockLevelChanged``."""
    return {
        "ID": row["ID"],
        "SKU": row["SKU"],
        "Name": row["Name"],
        "Location": row["Location"],
        "Bin": row.get("Bin", ""),
        "Batch": row.get("Batch"),
        "OnHand": row["OnHand"],
        "Allocated": row["Allocated"],
        "Available": row["Available"],
        "OnOrder": row["OnOrder"],
        "InTransit": row["InTransit"],
    }
