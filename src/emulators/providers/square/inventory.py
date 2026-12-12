"""Replay stock events by occurrence time to reconcile offline counts and sales."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import body, error, page, require, strings

STATES = {"IN_STOCK", "WASTE"}
UNTRACKED = {"NONE", "SOLD", "UNLINKED_RETURN"}


def instant(raw: object) -> datetime:
    try:
        if not isinstance(raw, str) or "T" not in raw or not datetime.fromisoformat(raw).tzinfo:
            raise ValueError
        return parse_instant(raw)
    except (ValueError, OverflowError) as exc:
        raise error("Expected an RFC 3339 timestamp.") from exc


def validate(ctx: ProviderContext, change: Record, now: datetime) -> tuple[str, Record]:
    if not isinstance(change, dict) or change.get("type") not in ("PHYSICAL_COUNT", "ADJUSTMENT"):
        raise error("Expected ADJUSTMENT or PHYSICAL_COUNT.")
    kind = change["type"].lower()
    if not isinstance(change.get(kind), dict):
        raise error(f"Missing {kind}.")
    event = dict(change[kind])
    var = event.get("catalog_object_id")
    loc = event.get("location_id") or event.get("from_location_id") or event.get("to_location_id")
    if (
        not isinstance(var, str)
        or not isinstance(loc, str)
        or not ctx.store["variations"].get(var)
        or not ctx.store["locations"].get(loc)
    ):
        raise error("Unknown variation or location.", "NOT_FOUND", 404)
    if any(event.get(k, loc) != loc for k in ("from_location_id", "to_location_id")):
        raise error("Cross-location transfers are unsupported.")
    q = event.get("quantity")
    if not isinstance(q, str) or not re.fullmatch(r"\d{1,20}(?:\.\d{1,5})?", q):
        raise error("Quantity must be a non-negative decimal string.")
    when = instant(event.get("occurred_at"))
    if not now - timedelta(days=1) <= when <= now:
        raise error("occurred_at must be within the past 24 hours.")
    if kind == "physical_count":
        if event.get("state") not in tuple(STATES):
            raise error("Invalid count state.")
    else:
        src, dst = event.get("from_state"), event.get("to_state")
        if (
            src == dst
            or "IN_STOCK" not in (src, dst)
            or any(s not in tuple(STATES | UNTRACKED) for s in (src, dst))
        ):
            raise error("Invalid inventory transition.")
    event.update(id=ctx.ids.guid(), created_at=isoformat_z(now), catalog_object_type="ITEM_VARIATION")
    if "from_location_id" not in event and "to_location_id" not in event:
        event["location_id"] = loc
    return f"{var}:{loc}", {"type": change["type"], kind: event}


def recompute(ctx: ProviderContext, key: str, now: datetime, ignore: bool) -> list[Record]:
    stack = ctx.store["_history"].get(key)
    var, loc = key.split(":")
    quantities = {"IN_STOCK": Decimal(stack["opening"])}
    for event in sorted(stack["events"], key=lambda e: instant(e["occurred_at"])):
        value = Decimal(event["quantity"])
        if "state" in event:
            quantities[event["state"]] = value
        else:
            for state, delta in ((event["from_state"], -value), (event["to_state"], value)):
                if state in STATES:
                    quantities[state] = quantities.get(state, Decimal(0)) + delta
    rows = []
    for state, amount in quantities.items():
        index = f"{key}:{state}"
        old = ctx.store["counts"].get(index)
        if ignore and old and Decimal(old["quantity"]) == amount:
            rows.append(old)
            continue
        rows.append(
            ctx.store["counts"].put_as(
                index,
                {
                    "catalog_object_id": var,
                    "location_id": loc,
                    "state": state,
                    "catalog_object_type": "ITEM_VARIATION",
                    "quantity": format(amount.normalize(), "f"),
                    "calculated_at": isoformat_z(now, timespec="milliseconds"),
                },
            )
        )
    return rows


def apply(ctx: ProviderContext, data: Record) -> Record:
    replay = ctx.store["_idempotency"]
    key = data.get("idempotency_key")
    if not isinstance(key, str) or not 1 <= len(key) <= 128:
        raise error("An idempotency_key is required.", "MISSING_REQUIRED_PARAMETER")
    digest = stable_hash(json.dumps(data, sort_keys=True))
    old = replay.get(key)
    if old:
        if old["hash"] != digest:
            raise error("The key has already been used.", "IDEMPOTENCY_KEY_REUSED")
        return old["response"]
    changes = data.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 100:
        raise error("Expected 1 to 100 changes.")
    now = ctx.clock.now()
    pending = [validate(ctx, c, now) for c in changes]
    for index, change in pending:
        event = change[change["type"].lower()]
        # A caller-supplied extraneous field cannot change how this event is replayed.
        if change["type"] == "ADJUSTMENT":
            event.pop("state", None)
        ctx.store["_history"].get(index)["events"].append(event)
    counts = []
    for index in dict.fromkeys(k for k, _ in pending):
        counts.extend(recompute(ctx, index, now, data.get("ignore_unchanged_counts", True)))
    result = {"counts": counts, "changes": [change for _, change in pending]}
    replay.put_as(key, {"hash": digest, "response": result})
    return result


def install(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/v2/inventory/{catalog_object_id}")
    async def current(request: Request, catalog_object_id: str) -> Record:
        require(ctx, request, "INVENTORY_READ")
        ids = request.query_params.get("location_ids", "").split(",")
        rows = ctx.store["counts"].where(catalog_object_id=catalog_object_id)
        return page(
            dict(request.query_params),
            "counts",
            [r for r in rows if not ids[0] or r["location_id"] in ids],
            1000,
        )

    @app.post("/v2/inventory/counts/batch-retrieve")
    async def counts(request: Request) -> Record:
        require(ctx, request, "INVENTORY_READ")
        data = await body(request)
        ids = strings(data, "catalog_object_ids")
        locations = strings(data, "location_ids")
        states = strings(data, "states")
        after = instant(data.get("updated_after", "1970-01-01T00:00:00Z"))
        rows = [
            r
            for r in ctx.store["counts"]
            if (not ids or r["catalog_object_id"] in ids)
            and (not locations or r["location_id"] in locations)
            and (not states or r["state"] in states)
            and instant(r["calculated_at"]) > after
        ]
        return page(data, "counts", rows, 1000)

    @app.post("/v2/inventory/changes/batch-create")
    async def batch(request: Request) -> Record:
        require(ctx, request, "INVENTORY_WRITE")
        data = await body(request)
        with ctx.store.lock:
            return apply(ctx, data)
