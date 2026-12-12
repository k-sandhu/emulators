"""Core LIS domain engine: orders, specimens, results, delta/critical checks, QC, PDF, webhooks."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.ids import b64url, b64url_decode
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex
from emulators.world.documents import make_pdf

from .auth import lis_error
from .catalog import (
    VALID_PRIORITIES,
    VALID_SPECIMEN_CONDITIONS,
    compute_abnormal_flag,
    reference_range_text,
    resolve_panel,
    resolve_test,
)


def paginate(
    items: list[Record],
    *,
    limit_raw: str | None = None,
    cursor: str | None = None,
    default_limit: int = 25,
    max_limit: int = 100,
    fhir: bool = False,
) -> tuple[list[Record], str | None, bool]:
    """Slice ``items`` with opaque cursor pagination."""
    try:
        limit = int(limit_raw) if limit_raw is not None else default_limit
        if not 1 <= limit <= max_limit:
            raise ValueError
    except ValueError as exc:
        raise lis_error(
            400,
            "INVALID_LIMIT",
            f"limit must be an integer between 1 and {max_limit}.",
            fhir=fhir,
        ) from exc

    offset = 0
    if cursor:
        try:
            decoded = b64url_decode(cursor).decode("utf-8")
            if not decoded.startswith("off:"):
                raise ValueError
            offset = int(decoded[4:])
            if offset < 0:
                raise ValueError
        except (ValueError, UnicodeDecodeError) as exc:
            raise lis_error(400, "INVALID_CURSOR", "Malformed pagination cursor.", fhir=fhir) from exc

    page = items[offset : offset + limit]
    next_offset = offset + limit
    has_more = next_offset < len(items)
    next_cursor = b64url(f"off:{next_offset}".encode()) if has_more else None
    return page, next_cursor, has_more


async def emit_webhook(ctx: ProviderContext, event_type: str, data: Record) -> None:
    """Deliver signed webhook notifications for ``event_type`` to subscribed endpoints."""
    subs = [
        sub
        for sub in ctx.store["webhooks"].values()
        if sub.get("active", True) and ("*" in sub.get("events", []) or event_type in sub.get("events", []))
    ]
    if not subs:
        return
    event = {
        "id": ctx.ids.prefixed("evt", 20),
        "type": event_type,
        "created_at": isoformat_z(ctx.clock.now()),
        "data": data,
    }
    raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
    for sub in subs:
        secret = sub.get("secret", "")

        def _sign(
            body: bytes, _attempt: int, _secret: str = secret, _evt: str = event_type
        ) -> dict[str, str]:
            ts = ctx.clock.timestamp()
            payload_to_sign = f"{ts}.".encode() + body
            sig = hmac_sha256_hex(_secret, payload_to_sign)
            return {
                "X-LIS-Signature": f"t={ts},v1={sig}",
                "X-LIS-Event": _evt,
            }

        await ctx.webhooks.deliver(
            sub["url"],
            raw_body,
            event_type=event_type,
            sign=_sign,
            metadata={"webhook_id": sub["id"]},
        )


def _next_accession_number(ctx: ProviderContext, now: datetime) -> str:
    seq = int(ctx.store.meta.get("accession_seq", 0)) + 1
    ctx.store.meta["accession_seq"] = seq
    return f"ACC-{now.year}-{seq:06d}"


def _next_barcode(ctx: ProviderContext, now: datetime) -> str:
    seq = int(ctx.store.meta.get("barcode_seq", 0)) + 1
    ctx.store.meta["barcode_seq"] = seq
    return f"BC-{now.year}-{seq:06d}"


def _next_storage_location(ctx: ProviderContext) -> dict[str, str]:
    idx = int(ctx.store.meta.get("slot_seq", 0))
    ctx.store.meta["slot_seq"] = idx + 1
    rack = f"R-{(idx // 48) + 1:02d}"
    box = f"B-{((idx % 48) // 16) + 1:02d}"
    row = chr(ord("A") + ((idx % 16) // 4))
    col = (idx % 4) + 1
    return {"rack": rack, "box": box, "slot": f"{row}{col}"}


def _custody_event(action: str, actor: str, at: str, location: str, notes: str = "") -> Record:
    return {
        "action": action,
        "actor": actor,
        "timestamp": at,
        "location": location,
        "notes": notes,
    }


async def create_order(
    ctx: ProviderContext,
    *,
    patient_mrn: str,
    panel_refs: list[str],
    ordering_provider_id: str | None = None,
    priority: str = "routine",
    icd10_codes: list[str] | None = None,
    facility_id: str | None = None,
    account_id: str | None = None,
    placer_order_number: str | None = None,
    clinical_notes: str = "",
    actor: str = "system",
    fhir: bool = False,
    emit: bool = True,
) -> tuple[Record, Record]:
    """Create a lab order requisition and its initial primary specimen."""
    patient = ctx.store["patients"].get(patient_mrn)
    if patient is None:
        raise lis_error(404, "PATIENT_NOT_FOUND", f"Patient MRN '{patient_mrn}' not found.", fhir=fhir)

    if not panel_refs:
        raise lis_error(400, "INVALID_PANELS", "At least one panel code or ID is required.", fhir=fhir)

    resolved_panels: list[Record] = []
    seen_ids: set[str] = set()
    for ref in panel_refs:
        panel = resolve_panel(ref)
        if panel is None:
            raise lis_error(400, "UNKNOWN_PANEL", f"Unknown catalog panel '{ref}'.", fhir=fhir)
        if panel["id"] not in seen_ids:
            seen_ids.add(panel["id"])
            resolved_panels.append(panel)

    prio = priority.lower()
    if prio not in VALID_PRIORITIES:
        raise lis_error(
            400,
            "INVALID_PRIORITY",
            f"Priority must be one of {', '.join(VALID_PRIORITIES)}.",
            fhir=fhir,
        )

    now = ctx.clock.now()
    now_iso = isoformat_z(now)
    order_id = ctx.ids.prefixed("ord", 16)
    specimen_id = ctx.ids.prefixed("spec", 16)
    accession_number = _next_accession_number(ctx, now)
    barcode = _next_barcode(ctx, now)

    primary_panel = resolved_panels[0]
    provider_id = ordering_provider_id or ctx.world.active_employees[0].id
    fac_id = facility_id or patient.get("facility_id") or ctx.world.offices[0].id
    acct_id = account_id or ctx.world.clients[0].id

    specimen: Record = {
        "id": specimen_id,
        "order_id": order_id,
        "patient_mrn": patient_mrn,
        "accession_number": accession_number,
        "barcode": barcode,
        "specimen_type": primary_panel["specimen_type"],
        "container": primary_panel["container"],
        "status": "ordered",
        "condition": "acceptable",
        "volume_ml": float(primary_panel.get("min_volume_ml", 3.0)) + 1.5,
        "collected_at": None,
        "received_at": None,
        "storage_location": None,
        "parent_specimen_id": None,
        "aliquot_ids": [],
        "rejection_reason": None,
        "custody_log": [
            _custody_event("created", actor, now_iso, fac_id, f"Requisition {order_id} created"),
        ],
    }

    order: Record = {
        "id": order_id,
        "accession_number": accession_number,
        "placer_order_number": placer_order_number or f"PLC-{order_id[-8:].upper()}",
        "patient_mrn": patient_mrn,
        "ordering_provider_id": provider_id,
        "facility_id": fac_id,
        "account_id": acct_id,
        "priority": prio,
        "status": "ordered",
        "panels": [p["id"] for p in resolved_panels],
        "panel_codes": [p["code"] for p in resolved_panels],
        "icd10_codes": list(icd10_codes or ["Z00.00"]),
        "specimen_id": specimen_id,
        "specimen_status": "ordered",
        "clinical_notes": clinical_notes,
        "ordered_at": now_iso,
        "collected_at": None,
        "received_at": None,
        "verified_at": None,
        "verified_by": None,
        "amended_at": None,
        "amendment_history": [],
        "cancellation_reason": None,
        "updated_at": now_iso,
    }

    with ctx.store.lock:
        ctx.store["specimens"].put(specimen)
        ctx.store["orders"].put(order)

    if emit:
        await emit_webhook(ctx, "order.created", {"order": order, "specimen": specimen})
    return order, specimen


async def cancel_order(
    ctx: ProviderContext,
    order_id: str,
    *,
    reason: str = "Cancelled by requester",
    actor: str = "system",
    fhir: bool = False,
) -> Record:
    order = ctx.store["orders"].get(order_id)
    if order is None:
        raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.", fhir=fhir)
    if order["status"] in ("final", "amended"):
        raise lis_error(
            409,
            "ORDER_ALREADY_FINAL",
            "Cannot cancel an order whose results have already been verified.",
            fhir=fhir,
        )
    now_iso = isoformat_z(ctx.clock.now())
    order["status"] = "cancelled"
    order["cancellation_reason"] = reason
    order["updated_at"] = now_iso
    specimen = ctx.store["specimens"].get(order.get("specimen_id"))
    if specimen is not None:
        specimen["status"] = "cancelled"
        specimen["custody_log"].append(_custody_event("cancelled", actor, now_iso, "lab", reason))
    await emit_webhook(ctx, "order.cancelled", {"order": order, "reason": reason})
    return order


async def receive_specimen(
    ctx: ProviderContext,
    specimen_id: str,
    *,
    condition: str = "acceptable",
    volume_ml: float | None = None,
    storage_location: dict[str, str] | None = None,
    collected_at: str | None = None,
    actor: str = "system",
    notes: str = "",
) -> Record:
    specimen = ctx.store["specimens"].get(specimen_id)
    if specimen is None:
        raise lis_error(404, "SPECIMEN_NOT_FOUND", f"Specimen '{specimen_id}' not found.")
    if condition not in VALID_SPECIMEN_CONDITIONS:
        raise lis_error(
            400,
            "INVALID_CONDITION",
            f"Condition must be one of {', '.join(VALID_SPECIMEN_CONDITIONS)}.",
        )
    now_iso = isoformat_z(ctx.clock.now())
    specimen["status"] = "received"
    specimen["condition"] = condition
    if volume_ml is not None:
        specimen["volume_ml"] = float(volume_ml)
    if collected_at:
        specimen["collected_at"] = collected_at
    elif not specimen.get("collected_at"):
        specimen["collected_at"] = now_iso
    specimen["received_at"] = now_iso
    specimen["storage_location"] = storage_location or _next_storage_location(ctx)
    loc = specimen["storage_location"]
    loc_str = f"{loc['rack']}/{loc['box']}/{loc['slot']}"
    specimen["custody_log"].append(
        _custody_event("received", actor, now_iso, loc_str, notes or f"Accessioned ({condition})")
    )

    order = ctx.store["orders"].get(specimen["order_id"])
    if order is not None:
        order["collected_at"] = order.get("collected_at") or specimen["collected_at"]
        order["received_at"] = now_iso
        order["specimen_status"] = "received"
        if order["status"] in ("ordered", "collected"):
            order["status"] = "in_lab"
        order["updated_at"] = now_iso

    await emit_webhook(ctx, "specimen.received", {"specimen": specimen, "order_id": specimen["order_id"]})
    return specimen


async def reject_specimen(
    ctx: ProviderContext,
    specimen_id: str,
    *,
    condition: str = "hemolyzed",
    reason: str = "Specimen unacceptable for testing",
    actor: str = "system",
) -> Record:
    specimen = ctx.store["specimens"].get(specimen_id)
    if specimen is None:
        raise lis_error(404, "SPECIMEN_NOT_FOUND", f"Specimen '{specimen_id}' not found.")
    if condition not in VALID_SPECIMEN_CONDITIONS or condition == "acceptable":
        raise lis_error(
            400,
            "INVALID_REJECTION_CONDITION",
            "Rejection condition must be one of hemolyzed, lipemic, qns, clotted.",
        )
    now_iso = isoformat_z(ctx.clock.now())
    specimen["status"] = "rejected"
    specimen["condition"] = condition
    specimen["rejection_reason"] = reason
    specimen["custody_log"].append(
        _custody_event("rejected", actor, now_iso, "accessioning", f"{condition}: {reason}")
    )

    order = ctx.store["orders"].get(specimen["order_id"])
    if order is not None:
        order["specimen_status"] = "rejected"
        order["updated_at"] = now_iso

    await emit_webhook(
        ctx,
        "specimen.rejected",
        {"specimen": specimen, "order_id": specimen["order_id"], "condition": condition, "reason": reason},
    )
    return specimen


def create_aliquot(
    ctx: ProviderContext,
    specimen_id: str,
    *,
    volume_ml: float,
    container: str | None = None,
    storage_location: dict[str, str] | None = None,
    actor: str = "system",
    notes: str = "",
) -> Record:
    parent = ctx.store["specimens"].get(specimen_id)
    if parent is None:
        raise lis_error(404, "SPECIMEN_NOT_FOUND", f"Specimen '{specimen_id}' not found.")
    if volume_ml <= 0:
        raise lis_error(400, "INVALID_VOLUME", "Aliquot volume_ml must be positive.")
    if float(parent.get("volume_ml", 0.0)) < volume_ml:
        raise lis_error(
            400,
            "INSUFFICIENT_VOLUME",
            f"Requested aliquot {volume_ml} mL exceeds available {parent.get('volume_ml', 0.0)} mL.",
        )

    now = ctx.clock.now()
    now_iso = isoformat_z(now)
    aliquot_id = ctx.ids.prefixed("spec", 16)
    loc = storage_location or _next_storage_location(ctx)
    loc_str = f"{loc['rack']}/{loc['box']}/{loc['slot']}"

    aliquot: Record = {
        "id": aliquot_id,
        "order_id": parent["order_id"],
        "patient_mrn": parent["patient_mrn"],
        "accession_number": parent["accession_number"],
        "barcode": _next_barcode(ctx, now),
        "specimen_type": parent["specimen_type"],
        "container": container or "aliquot_tube",
        "status": "received",
        "condition": parent["condition"],
        "volume_ml": round(float(volume_ml), 2),
        "collected_at": parent.get("collected_at"),
        "received_at": now_iso,
        "storage_location": loc,
        "parent_specimen_id": parent["id"],
        "aliquot_ids": [],
        "rejection_reason": None,
        "custody_log": [
            _custody_event(
                "aliquoted",
                actor,
                now_iso,
                loc_str,
                notes or f"Aliquoted {volume_ml} mL from {parent['id']}",
            ),
        ],
    }

    with ctx.store.lock:
        parent["volume_ml"] = round(float(parent["volume_ml"]) - float(volume_ml), 2)
        parent["aliquot_ids"].append(aliquot_id)
        parent["custody_log"].append(
            _custody_event(
                "aliquot_drawn", actor, now_iso, loc_str, f"Created aliquot {aliquot_id} ({volume_ml} mL)"
            )
        )
        ctx.store["specimens"].put(aliquot)
    return aliquot


def _find_prior_result(
    ctx: ProviderContext,
    *,
    patient_mrn: str,
    test_code: str,
    exclude_order_id: str,
) -> Record | None:
    """Return the most recent numeric result for this patient & analyte from another order."""
    candidates: list[Record] = []
    for res in ctx.store["results"].values():
        if res["patient_mrn"] != patient_mrn:
            continue
        if res["test_code"] != test_code:
            continue
        if res["order_id"] == exclude_order_id:
            continue
        if res.get("status") == "cancelled":
            continue
        if isinstance(res.get("value"), (int, float)):
            candidates.append(res)
    if not candidates:
        return None
    candidates.sort(key=lambda r: parse_instant(r["observed_at"]), reverse=True)
    return candidates[0]


def _compute_delta(
    test_def: Record,
    value: float | str,
    prior: Record | None,
) -> tuple[bool, float | None, float | None, str | None]:
    if prior is None or not isinstance(value, (int, float)):
        return False, None, None, None
    threshold = test_def.get("delta_percent")
    prior_val = prior.get("value")
    if threshold is None or not isinstance(prior_val, (int, float)) or prior_val == 0:
        return False, None, None, None
    pct = round(abs(float(value) - float(prior_val)) / abs(float(prior_val)) * 100.0, 1)
    return pct >= float(threshold), pct, float(prior_val), str(prior["id"])


async def enter_results(
    ctx: ProviderContext,
    order_id: str,
    items: list[dict[str, Any]],
    *,
    actor: str = "system",
    instrument_id: str | None = None,
    emit: bool = True,
) -> tuple[list[Record], list[Record]]:
    """Enter or update analyte results for ``order_id``, computing flags, deltas, and critical alerts."""
    order = ctx.store["orders"].get(order_id)
    if order is None:
        raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
    if order["status"] == "cancelled":
        raise lis_error(409, "ORDER_CANCELLED", "Cannot enter results on a cancelled order.")
    if not items:
        raise lis_error(400, "EMPTY_RESULTS", "At least one analyte result is required.")

    now_iso = isoformat_z(ctx.clock.now())
    saved: list[Record] = []
    alerts: list[Record] = []

    for item in items:
        code_ref = item.get("test_code") or item.get("code") or item.get("analyte")
        if not isinstance(code_ref, str) or not code_ref.strip():
            raise lis_error(
                400, "INVALID_RESULT", "Each result requires a 'test_code' (LOINC or short name)."
            )
        test_def = resolve_test(code_ref)
        if test_def is None:
            raise lis_error(400, "UNKNOWN_TEST", f"Unknown test/analyte '{code_ref}'.")
        if "value" not in item or item["value"] is None:
            raise lis_error(400, "MISSING_VALUE", f"Missing value for test '{code_ref}'.")

        raw_val = item["value"]
        value: float | str
        if test_def["value_type"] == "numeric":
            try:
                value = float(raw_val)
            except (TypeError, ValueError) as exc:
                raise lis_error(
                    400,
                    "INVALID_NUMERIC_VALUE",
                    f"Test '{test_def['short_name']}' expects a numeric value.",
                ) from exc
        else:
            value = str(raw_val)

        flag, is_critical = compute_abnormal_flag(test_def, value)
        prior = _find_prior_result(
            ctx,
            patient_mrn=order["patient_mrn"],
            test_code=test_def["code"],
            exclude_order_id=order_id,
        )
        delta_flag, delta_pct, prior_val, prior_id = _compute_delta(test_def, value, prior)

        existing = next(
            (r for r in ctx.store["results"].where(order_id=order_id) if r["test_code"] == test_def["code"]),
            None,
        )
        res_id = existing["id"] if existing else ctx.ids.prefixed("res", 16)
        inst = (
            instrument_id or item.get("instrument_id") or resolve_panel(test_def["panel_id"])["instrument_id"]
        )  # type: ignore[index]

        record: Record = {
            "id": res_id,
            "order_id": order_id,
            "specimen_id": order["specimen_id"],
            "patient_mrn": order["patient_mrn"],
            "panel_id": test_def["panel_id"],
            "test_code": test_def["code"],
            "short_name": test_def["short_name"],
            "test_name": test_def["name"],
            "value": value,
            "units": item.get("units") or test_def["units"],
            "ref_low": test_def["ref_low"],
            "ref_high": test_def["ref_high"],
            "crit_low": test_def["crit_low"],
            "crit_high": test_def["crit_high"],
            "reference_range": reference_range_text(test_def),
            "abnormal_flag": flag,
            "is_critical": is_critical,
            "delta_flag": delta_flag,
            "delta_percent": delta_pct,
            "prior_value": prior_val,
            "prior_result_id": prior_id,
            "status": "preliminary",
            "instrument_id": inst,
            "performed_by": actor,
            "observed_at": item.get("observed_at") or now_iso,
            "verified_at": None,
            "verified_by": None,
            "notes": item.get("notes", ""),
            "amendment_history": existing.get("amendment_history", []) if existing else [],
        }
        ctx.store["results"].put(record)
        saved.append(record)

        if is_critical:
            alert: Record = {
                "id": ctx.ids.prefixed("crit", 16),
                "order_id": order_id,
                "result_id": res_id,
                "patient_mrn": order["patient_mrn"],
                "ordering_provider_id": order["ordering_provider_id"],
                "test_code": test_def["code"],
                "test_name": test_def["name"],
                "value": value,
                "units": record["units"],
                "abnormal_flag": flag,
                "status": "open",
                "detected_at": now_iso,
                "acknowledged_at": None,
                "read_back_by": None,
                "acknowledged_by": None,
                "notes": "",
            }
            ctx.store["critical_alerts"].put(alert)
            alerts.append(alert)

    if order["status"] in ("ordered", "collected", "in_lab", "preliminary"):
        order["status"] = "preliminary"
    order["updated_at"] = now_iso

    if emit:
        await emit_webhook(ctx, "result.preliminary", {"order_id": order_id, "results": saved})
        for alert in alerts:
            await emit_webhook(ctx, "critical_value.detected", {"alert": alert})
    return saved, alerts


async def verify_order(
    ctx: ProviderContext,
    order_id: str,
    *,
    verifier_id: str,
    comments: str = "",
    emit: bool = True,
) -> tuple[Record, list[Record]]:
    order = ctx.store["orders"].get(order_id)
    if order is None:
        raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
    if order["status"] == "cancelled":
        raise lis_error(409, "ORDER_CANCELLED", "Cannot verify a cancelled order.")
    results = ctx.store["results"].where(order_id=order_id)
    if not results:
        raise lis_error(409, "NO_RESULTS", "Order has no results to verify.")

    now_iso = isoformat_z(ctx.clock.now())
    for res in results:
        res["status"] = "final"
        res["verified_at"] = now_iso
        res["verified_by"] = verifier_id
        if comments and not res.get("notes"):
            res["notes"] = comments

    order["status"] = "final"
    order["verified_at"] = now_iso
    order["verified_by"] = verifier_id
    if comments:
        order["verification_comments"] = comments
    order["updated_at"] = now_iso

    if emit:
        await emit_webhook(ctx, "result.final", {"order": order, "results": results})
    return order, results


async def amend_order(
    ctx: ProviderContext,
    order_id: str,
    *,
    updates: list[dict[str, Any]],
    reason: str,
    actor: str,
    emit: bool = True,
) -> tuple[Record, list[Record], list[Record]]:
    order = ctx.store["orders"].get(order_id)
    if order is None:
        raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
    if order["status"] not in ("final", "amended"):
        raise lis_error(409, "ORDER_NOT_FINAL", "Only verified (final/amended) orders can be amended.")
    if not reason or not reason.strip():
        raise lis_error(400, "REASON_REQUIRED", "An amendment reason is required.")
    if not updates:
        raise lis_error(400, "EMPTY_AMENDMENT", "At least one analyte update is required.")

    now_iso = isoformat_z(ctx.clock.now())
    order_results = {r["test_code"]: r for r in ctx.store["results"].where(order_id=order_id)}
    amended_results: list[Record] = []
    new_alerts: list[Record] = []
    audit_changes: list[Record] = []

    for upd in updates:
        code_ref = upd.get("test_code") or upd.get("code") or upd.get("analyte")
        test_def = resolve_test(str(code_ref or ""))
        if test_def is None:
            raise lis_error(400, "UNKNOWN_TEST", f"Unknown test/analyte '{code_ref}'.")
        res = order_results.get(test_def["code"])
        if res is None:
            raise lis_error(
                404,
                "RESULT_NOT_FOUND",
                f"Order '{order_id}' does not have an existing result for '{test_def['code']}'.",
            )
        raw_val = upd.get("value")
        if raw_val is None:
            raise lis_error(400, "MISSING_VALUE", f"Missing amended value for '{test_def['code']}'.")
        new_val: float | str = float(raw_val) if test_def["value_type"] == "numeric" else str(raw_val)

        prev_entry = {
            "previous_value": res["value"],
            "previous_flag": res["abnormal_flag"],
            "new_value": new_val,
            "reason": reason,
            "amended_by": actor,
            "amended_at": now_iso,
        }
        flag, is_critical = compute_abnormal_flag(test_def, new_val)
        prior = _find_prior_result(
            ctx,
            patient_mrn=order["patient_mrn"],
            test_code=test_def["code"],
            exclude_order_id=order_id,
        )
        delta_flag, delta_pct, prior_val, prior_id = _compute_delta(test_def, new_val, prior)

        res["amendment_history"].append(prev_entry)
        res["value"] = new_val
        res["abnormal_flag"] = flag
        res["is_critical"] = is_critical
        res["delta_flag"] = delta_flag
        res["delta_percent"] = delta_pct
        res["prior_value"] = prior_val
        res["prior_result_id"] = prior_id
        res["status"] = "amended"
        res["verified_at"] = now_iso
        res["verified_by"] = actor
        amended_results.append(res)
        audit_changes.append({"test_code": test_def["code"], **prev_entry})

        if is_critical:
            alert: Record = {
                "id": ctx.ids.prefixed("crit", 16),
                "order_id": order_id,
                "result_id": res["id"],
                "patient_mrn": order["patient_mrn"],
                "ordering_provider_id": order["ordering_provider_id"],
                "test_code": test_def["code"],
                "test_name": test_def["name"],
                "value": new_val,
                "units": res["units"],
                "abnormal_flag": flag,
                "status": "open",
                "detected_at": now_iso,
                "acknowledged_at": None,
                "read_back_by": None,
                "acknowledged_by": None,
                "notes": f"Triggered on amendment: {reason}",
            }
            ctx.store["critical_alerts"].put(alert)
            new_alerts.append(alert)

    order["status"] = "amended"
    order["amended_at"] = now_iso
    order["updated_at"] = now_iso
    order["amendment_history"].append(
        {
            "amended_at": now_iso,
            "amended_by": actor,
            "reason": reason,
            "changes": audit_changes,
        }
    )

    if emit:
        await emit_webhook(
            ctx,
            "result.amended",
            {"order": order, "results": amended_results, "reason": reason},
        )
        for alert in new_alerts:
            await emit_webhook(ctx, "critical_value.detected", {"alert": alert})
    return order, amended_results, new_alerts


async def acknowledge_critical_alert(
    ctx: ProviderContext,
    alert_id: str,
    *,
    read_back_by: str,
    notes: str = "",
    actor: str = "system",
) -> Record:
    alert = ctx.store["critical_alerts"].get(alert_id)
    if alert is None:
        raise lis_error(404, "ALERT_NOT_FOUND", f"Critical alert '{alert_id}' not found.")
    if not read_back_by or not read_back_by.strip():
        raise lis_error(400, "READ_BACK_REQUIRED", "read_back_by clinician is required.")
    now_iso = isoformat_z(ctx.clock.now())
    alert["status"] = "acknowledged"
    alert["read_back_by"] = read_back_by.strip()
    alert["acknowledged_by"] = actor
    alert["acknowledged_at"] = now_iso
    alert["notes"] = notes
    await emit_webhook(ctx, "critical_value.acknowledged", {"alert": alert})
    return alert


def run_qc(
    ctx: ProviderContext,
    *,
    instrument_id: str,
    test_code: str,
    measured_value: float,
    level: str = "L1",
    lot_number: str = "QC-2026-A",
    operator_id: str = "system",
    target_mean: float | None = None,
    target_sd: float | None = None,
) -> Record:
    """Record a QC run and evaluate Westgard multirules (1-2s, 1-3s, 2-2s)."""
    instrument = ctx.store["instruments"].get(instrument_id)
    if instrument is None:
        raise lis_error(404, "INSTRUMENT_NOT_FOUND", f"Instrument '{instrument_id}' not found.")

    test_def = resolve_test(test_code)
    code = test_def["code"] if test_def else test_code
    targets = instrument.get("qc_targets", {}).get(code)
    if target_mean is not None and target_sd is not None:
        mean, sd = float(target_mean), float(target_sd)
    elif targets is not None:
        lvl = targets.get(level) or targets.get("L1") or targets
        mean, sd = float(lvl["mean"]), float(lvl["sd"])
    else:
        raise lis_error(
            400,
            "MISSING_QC_TARGET",
            f"No QC target configured for test '{code}' on instrument '{instrument_id}'.",
        )
    if sd <= 0:
        raise lis_error(400, "INVALID_SD", "Target SD must be positive.")

    val = float(measured_value)
    z_score = round((val - mean) / sd, 3)

    prior_runs = [
        r
        for r in ctx.store["qc_runs"].values()
        if r["instrument_id"] == instrument_id and r["test_code"] == code and r["level"] == level
    ]
    prior_runs.sort(key=lambda r: parse_instant(r["run_at"]))
    prev_run = prior_runs[-1] if prior_runs else None

    rules: list[str] = []
    if abs(z_score) >= 3.0:
        rules.append("1-3s")
    if abs(z_score) >= 2.0 and prev_run is not None:
        prev_z = float(prev_run["z_score"])
        if abs(prev_z) >= 2.0 and (z_score * prev_z) > 0:
            rules.append("2-2s")
    if not rules and abs(z_score) >= 2.0:
        rules.append("1-2s")

    if "1-3s" in rules or "2-2s" in rules:
        qc_status = "fail"
    elif "1-2s" in rules:
        qc_status = "warning"
    else:
        qc_status = "pass"

    now_iso = isoformat_z(ctx.clock.now())
    run: Record = {
        "id": ctx.ids.prefixed("qc", 16),
        "instrument_id": instrument_id,
        "test_code": code,
        "test_name": test_def["name"] if test_def else code,
        "level": level,
        "lot_number": lot_number,
        "measured_value": val,
        "target_mean": mean,
        "target_sd": sd,
        "z_score": z_score,
        "westgard_rules": rules,
        "qc_status": qc_status,
        "operator_id": operator_id,
        "run_at": now_iso,
    }
    ctx.store["qc_runs"].put(run)
    instrument["last_qc_status"] = qc_status
    instrument["last_qc_at"] = now_iso
    return run


def render_order_pdf(ctx: ProviderContext, order: Record) -> bytes:
    """Render a valid PDF lab report for ``order`` via ``emulators.world.documents.make_pdf``."""
    patient = ctx.store["patients"].get(order["patient_mrn"]) or {}
    specimen = ctx.store["specimens"].get(order.get("specimen_id")) or {}
    facility = ctx.store["facilities"].get(order.get("facility_id")) or {}
    results = ctx.store["results"].where(order_id=order["id"])
    alerts = ctx.store["critical_alerts"].where(order_id=order["id"])

    paragraphs: list[str] = [
        (
            f"Patient: {patient.get('display_name', order['patient_mrn'])} | "
            f"MRN: {order['patient_mrn']} | DOB: {patient.get('date_of_birth', 'N/A')} | "
            f"Sex: {patient.get('sex', 'U')}"
        ),
        (
            f"Order ID: {order['id']} | Accession: {order['accession_number']} | "
            f"Priority: {order['priority'].upper()} | Status: {order['status'].upper()}"
        ),
        (
            f"Panels: {', '.join(order['panels'])} | ICD-10: {', '.join(order.get('icd10_codes', []))} | "
            f"Ordering Provider: {order['ordering_provider_id']}"
        ),
        (
            f"Facility: {facility.get('name', order.get('facility_id', 'Halcyon Lab'))} | "
            f"CLIA: {facility.get('clia_number', 'N/A')} | "
            f"Specimen: {specimen.get('specimen_type', 'N/A')} ({specimen.get('container', 'N/A')})"
        ),
        (
            f"Ordered: {order['ordered_at']} | Collected: {order.get('collected_at') or 'Pending'} | "
            f"Received: {order.get('received_at') or 'Pending'} | Verified: {order.get('verified_at') or 'Pending'}"
        ),
        "RESULTS:",
    ]

    if results:
        for res in results:
            delta_txt = f" [DELTA {res['delta_percent']}%]" if res.get("delta_flag") else ""
            crit_txt = " *CRITICAL*" if res.get("is_critical") else ""
            paragraphs.append(
                f"  {res['short_name']} ({res['test_code']}): {res['value']} {res['units']} "
                f"[Ref: {res['reference_range']}] Flag: {res['abnormal_flag']}{crit_txt}{delta_txt}"
            )
    else:
        paragraphs.append("  No analyte results reported yet.")

    if alerts:
        paragraphs.append("CRITICAL VALUE ALERTS:")
        for al in alerts:
            ack_info = (
                f"Acknowledged by {al['read_back_by']} at {al['acknowledged_at']}"
                if al["status"] == "acknowledged"
                else "OPEN - Pending clinician read-back"
            )
            paragraphs.append(
                f"  {al['test_name']} ({al['test_code']}): {al['value']} {al['units']} ({al['abnormal_flag']}) - {ack_info}"
            )

    if order.get("amendment_history"):
        paragraphs.append("AMENDMENT HISTORY:")
        for amend in order["amendment_history"]:
            paragraphs.append(
                f"  Amended at {amend['amended_at']} by {amend['amended_by']}: {amend['reason']}"
            )

    if order.get("verified_by"):
        paragraphs.append(f"Electronically verified by: {order['verified_by']} at {order['verified_at']}")

    created_dt = parse_instant(order.get("verified_at") or order["updated_at"])
    pdf_bytes = make_pdf(
        f"Halcyon Clinical Laboratory Report - {order['accession_number']}",
        paragraphs,
        author=order.get("verified_by") or "Halcyon Clinical LIS",
        created=created_dt,
    )
    ctx.store.blobs.put(pdf_bytes)
    return pdf_bytes
