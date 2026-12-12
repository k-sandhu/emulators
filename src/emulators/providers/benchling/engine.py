"""Core domain helpers for Benchling LIMS: pagination, fields, DNA, boxes, transfers, events."""

from __future__ import annotations

import copy
import fnmatch
import json
import re
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.ids import b64url, b64url_decode
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

from .auth import benchling_error

IUPAC_DNA_BASES = frozenset("ATGCNRYKMSWBDHV")
WORKFLOW_TASK_STATES = frozenset({"TODO", "IN_PROGRESS", "COMPLETED", "FAILED"})

_COORD_RE = re.compile(r"^([A-Za-z])(\d+)$")

_UNIT_TO_UL: dict[str, float] = {
    "nl": 1e-3,
    "ul": 1.0,
    "µl": 1.0,
    "μl": 1.0,
    "ml": 1e3,
    "l": 1e6,
}

_CANONICAL_UNIT: dict[str, str] = {
    "nl": "nL",
    "ul": "uL",
    "µl": "uL",
    "μl": "uL",
    "ml": "mL",
    "l": "L",
}


# ---------------------------------------------------------------------------
# Pagination (Benchling pageSize 1..100, default 50 + opaque nextToken)
# ---------------------------------------------------------------------------


def paginate(
    items: list[Record],
    *,
    page_size_raw: str | None = None,
    next_token: str | None = None,
) -> tuple[list[Record], str]:
    """Slice ``items`` using Benchling's ``pageSize`` / ``nextToken`` cursor contract."""
    if page_size_raw is None or page_size_raw == "":
        page_size = 50
    else:
        try:
            page_size = int(page_size_raw)
        except ValueError as exc:
            raise benchling_error(400, "invalid_request_error", "pageSize must be an integer.") from exc
        if page_size < 1 or page_size > 100:
            raise benchling_error(400, "invalid_request_error", "pageSize must be between 1 and 100.")

    offset = 0
    if next_token:
        try:
            decoded = json.loads(b64url_decode(next_token).decode("utf-8"))
            offset = int(decoded["o"])
            if offset < 0:
                raise ValueError
        except Exception as exc:
            raise benchling_error(400, "invalid_request_error", "Invalid nextToken cursor.") from exc

    page = items[offset : offset + page_size]
    next_offset = offset + page_size
    token = (
        b64url(json.dumps({"o": next_offset}, separators=(",", ":")).encode("utf-8"))
        if next_offset < len(items)
        else ""
    )
    return page, token


# ---------------------------------------------------------------------------
# Benchling schema fields helpers
# ---------------------------------------------------------------------------


def _infer_field_type(val: Any) -> str:
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "float"
    if isinstance(val, list):
        return _infer_field_type(val[0]) if val else "text"
    return "text"


def _display_value(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, list):
        return ", ".join(str(v) for v in val)
    return str(val)


def make_field(val: Any, *, field_type: str | None = None) -> Record:
    """Wrap a value in Benchling's field object shape ``{value, isMulti, type, displayValue}``."""
    return {
        "value": val,
        "isMulti": isinstance(val, list),
        "type": field_type or _infer_field_type(val),
        "displayValue": _display_value(val),
    }


def normalize_fields(raw_fields: Any) -> Record:
    """Normalize either Benchling ``{name: {value: ...}}`` or plain ``{name: val}`` dicts."""
    if raw_fields is None:
        return {}
    if not isinstance(raw_fields, dict):
        raise benchling_error(400, "invalid_request_error", "'fields' must be an object.")
    normalized: Record = {}
    for key, raw_val in raw_fields.items():
        if isinstance(raw_val, dict) and "value" in raw_val:
            val = raw_val["value"]
            normalized[str(key)] = {
                "value": val,
                "isMulti": bool(raw_val.get("isMulti", isinstance(val, list))),
                "type": str(raw_val.get("type") or _infer_field_type(val)),
                "displayValue": raw_val.get("displayValue", _display_value(val)),
            }
        else:
            normalized[str(key)] = make_field(raw_val)
    return normalized


def merge_fields(existing: Record, incoming: Any) -> Record:
    merged = copy.deepcopy(existing)
    merged.update(normalize_fields(incoming))
    return merged


def field_value(record: Record, field_name: str) -> Any:
    """Extract the unwrapped scalar/list value of a Benchling field from ``record['fields']``."""
    fields = record.get("fields")
    if not isinstance(fields, dict):
        return None
    entry = fields.get(field_name)
    if isinstance(entry, dict) and "value" in entry:
        return entry["value"]
    return entry


def matches_archive_reason(record: Record, archive_reason: str | None) -> bool:
    """Implement Benchling's ``archiveReason`` query parameter semantics."""
    if not archive_reason:
        return True
    archived = record.get("archiveRecord")
    upper = archive_reason.upper()
    if upper == "NOT_ARCHIVED":
        return archived is None
    if upper == "ARCHIVED":
        return archived is not None
    if archived is None:
        return False
    return str(archived.get("reason", "")).lower() == archive_reason.lower()


# ---------------------------------------------------------------------------
# DNA Sequence validation & GC content computation
# ---------------------------------------------------------------------------


def validate_and_analyze_dna(
    bases_raw: Any,
    annotations_raw: Any = None,
) -> tuple[str, int, float, list[Record]]:
    """Validate IUPAC DNA bases, compute length & GC %, and maintain GC content annotation."""
    if not isinstance(bases_raw, str) or not bases_raw:
        raise benchling_error(
            400,
            "invalid_request_error",
            "DNA sequence 'bases' must be a non-empty IUPAC nucleotide string.",
        )
    bases = bases_raw.upper()
    invalid = sorted({ch for ch in bases if ch not in IUPAC_DNA_BASES})
    if invalid:
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Invalid IUPAC DNA base character(s): {', '.join(repr(c) for c in invalid)}. "
            "Allowed bases: ATGCNRYKMSWBDHV.",
        )
    length = len(bases)
    gc_count = sum(1 for ch in bases if ch in ("G", "C"))
    gc_pct = round(100.0 * gc_count / length, 2)

    annotations: list[Record] = []
    if annotations_raw is not None:
        if not isinstance(annotations_raw, list):
            raise benchling_error(400, "invalid_request_error", "'annotations' must be a list.")
        for item in annotations_raw:
            if not isinstance(item, dict):
                raise benchling_error(400, "invalid_request_error", "Each annotation must be an object.")
            if item.get("type") == "gc_content":
                continue
            start = item.get("start")
            end = item.get("end")
            if (
                not isinstance(start, int)
                or not isinstance(end, int)
                or start < 0
                or end > length
                or start > end
            ):
                raise benchling_error(
                    400,
                    "invalid_request_error",
                    f"Annotation coordinates ({start}, {end}) out of bounds for sequence length {length}.",
                )
            strand = item.get("strand", 1)
            if strand not in (-1, 0, 1):
                raise benchling_error(
                    400,
                    "invalid_request_error",
                    "Annotation 'strand' must be -1, 0, or 1.",
                )
            annotations.append(
                {
                    "name": str(item.get("name") or "Feature"),
                    "type": str(item.get("type") or "misc_feature"),
                    "start": start,
                    "end": end,
                    "strand": strand,
                    "color": str(item.get("color") or "#85c1e9"),
                    "notes": str(item.get("notes") or ""),
                }
            )

    annotations.append(
        {
            "name": f"GC Content ({gc_pct:.1f}%)",
            "type": "gc_content",
            "start": 1,
            "end": length,
            "strand": 1,
            "color": "#4f86f7",
            "notes": f"GC={gc_pct:.2f}% ({gc_count}/{length} bp)",
        }
    )
    return bases, length, gc_pct, annotations


# ---------------------------------------------------------------------------
# Box grid coordinate parsing, bounds checking & collision management
# ---------------------------------------------------------------------------


def sync_box_counts(box: Record) -> None:
    positions = box.setdefault("positions", {})
    total = int(box["rows"]) * int(box["columns"])
    box["filledPositions"] = len(positions)
    box["emptyPositions"] = max(0, total - len(positions))


def normalize_box_position(box: Record, raw_pos: Any) -> str:
    """Validate and canonicalize a box grid position (e.g. ``A01`` -> ``A1``)."""
    if not isinstance(raw_pos, str) or not raw_pos.strip():
        raise benchling_error(400, "invalid_request_error", "Grid position must be a non-empty string.")
    match = _COORD_RE.match(raw_pos.strip())
    if not match:
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Invalid grid position '{raw_pos}'. Expected format like 'A1' or 'H12'.",
        )
    row_letter = match.group(1).upper()
    col_num = int(match.group(2))
    row_num = ord(row_letter) - ord("A") + 1
    max_rows = int(box["rows"])
    max_cols = int(box["columns"])
    if row_num < 1 or row_num > max_rows or col_num < 1 or col_num > max_cols:
        max_row_letter = chr(ord("A") + max_rows - 1)
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Position '{raw_pos}' is out of bounds for {max_rows}x{max_cols} box "
            f"(valid rows A-{max_row_letter}, columns 1-{max_cols}).",
        )
    return f"{row_letter}{col_num}"


def check_box_slot_available(
    ctx: ProviderContext,
    box_id: str,
    raw_pos: Any,
    *,
    ignore_container_id: str | None = None,
) -> tuple[Record, str]:
    box = ctx.store["boxes"].get(box_id)
    if box is None:
        raise benchling_error(404, "not_found", f"Box '{box_id}' not found.")
    pos = normalize_box_position(box, raw_pos)
    occupant = box["positions"].get(pos)
    if occupant is not None and occupant != ignore_container_id:
        raise benchling_error(
            409,
            "conflict",
            f"Box '{box_id}' position '{pos}' is already occupied by container '{occupant}'.",
        )
    return box, pos


def remove_container_from_box(ctx: ProviderContext, container: Record) -> None:
    old_box_id = container.get("parentStorageId")
    old_pos = container.get("position")
    if not old_box_id:
        return
    box = ctx.store["boxes"].get(str(old_box_id))
    if box is None:
        return
    positions = box.setdefault("positions", {})
    if old_pos and positions.get(old_pos) == container["id"]:
        del positions[old_pos]
    else:
        for k, v in list(positions.items()):
            if v == container["id"]:
                del positions[k]
    sync_box_counts(box)


def place_container_in_box(
    ctx: ProviderContext,
    container: Record,
    box_id: str,
    raw_pos: Any,
) -> str:
    box, pos = check_box_slot_available(ctx, box_id, raw_pos, ignore_container_id=container["id"])
    remove_container_from_box(ctx, container)
    box["positions"][pos] = container["id"]
    sync_box_counts(box)
    container["parentStorageId"] = box["id"]
    container["position"] = pos
    if not container.get("projectId") and box.get("projectId"):
        container["projectId"] = box["projectId"]
    return pos


# ---------------------------------------------------------------------------
# Container volumes & transfers
# ---------------------------------------------------------------------------


def parse_volume(raw: Any, *, required: bool = True, allow_zero: bool = True) -> Record | None:
    if raw is None:
        if required:
            raise benchling_error(400, "invalid_request_error", "Volume object '{value, units}' is required.")
        return None
    if not isinstance(raw, dict) or "value" not in raw or "units" not in raw:
        raise benchling_error(
            400,
            "invalid_request_error",
            "Volume must be an object with 'value' and 'units' (e.g. {'value': 2.0, 'units': 'mL'}).",
        )
    try:
        value = float(raw["value"])
    except (TypeError, ValueError) as exc:
        raise benchling_error(400, "invalid_request_error", "Volume 'value' must be a number.") from exc
    if value < 0 or (not allow_zero and value <= 0):
        raise benchling_error(
            400,
            "invalid_request_error",
            "Volume 'value' must be positive." if not allow_zero else "Volume 'value' cannot be negative.",
        )
    raw_unit = str(raw["units"]).strip()
    key = raw_unit.lower()
    if key not in _UNIT_TO_UL:
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Unsupported volume unit '{raw_unit}'. Supported units: nL, uL, mL, L.",
        )
    return {"value": round(value, 6), "units": _CANONICAL_UNIT[key]}


def _to_ul(vol: Record) -> float:
    return float(vol["value"]) * _UNIT_TO_UL[str(vol["units"]).lower()]


def _from_ul(amount_ul: float, units: str) -> float:
    return round(amount_ul / _UNIT_TO_UL[units.lower()], 6)


def normalize_contents(raw: Any) -> list[Record]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise benchling_error(400, "invalid_request_error", "'contents' must be a list.")
    result: list[Record] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("entityId"):
            raise benchling_error(
                400,
                "invalid_request_error",
                "Each content item requires an 'entityId'.",
            )
        conc = item.get("concentration")
        if conc is not None and (not isinstance(conc, dict) or "value" not in conc or "units" not in conc):
            raise benchling_error(
                400,
                "invalid_request_error",
                "Content 'concentration' must be '{value, units}'.",
            )
        result.append(
            {
                "entityId": str(item["entityId"]),
                "concentration": (
                    {"value": float(conc["value"]), "units": str(conc["units"])} if conc is not None else None
                ),
            }
        )
    return result


def execute_transfer(
    ctx: ProviderContext,
    *,
    source: Record,
    destination: Record,
    transfer_volume: Record,
    source_entity_id: str | None = None,
    final_concentration: Record | None = None,
) -> Record:
    """Transfer liquid volume and entity contents from ``source`` to ``destination``."""
    if source["id"] == destination["id"]:
        raise benchling_error(
            400,
            "invalid_request_error",
            "Source and destination containers must be different.",
        )
    if source.get("archiveRecord") is not None or source.get("expired"):
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Source container '{source['id']}' is archived or expired.",
        )
    if destination.get("archiveRecord") is not None or destination.get("expired"):
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Destination container '{destination['id']}' is archived or expired.",
        )

    src_vol = source.get("volume")
    if not isinstance(src_vol, dict) or "value" not in src_vol or "units" not in src_vol:
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Source container '{source['id']}' has no available volume.",
        )

    src_ul = _to_ul(src_vol)
    xfer_ul = _to_ul(transfer_volume)
    if xfer_ul > src_ul + 1e-9:
        raise benchling_error(
            400,
            "invalid_request_error",
            f"Insufficient volume in source container '{source['id']}': "
            f"requested {transfer_volume['value']} {transfer_volume['units']}, "
            f"available {src_vol['value']} {src_vol['units']}.",
        )

    new_src_ul = max(0.0, src_ul - xfer_ul)
    source["volume"] = {
        "value": _from_ul(new_src_ul, src_vol["units"]),
        "units": src_vol["units"],
    }

    dst_vol = destination.get("volume")
    if isinstance(dst_vol, dict) and dst_vol.get("units"):
        dst_units = str(dst_vol["units"])
        new_dst_ul = _to_ul(dst_vol) + xfer_ul
        destination["volume"] = {"value": _from_ul(new_dst_ul, dst_units), "units": dst_units}
    else:
        destination["volume"] = {
            "value": float(transfer_volume["value"]),
            "units": transfer_volume["units"],
        }

    # Propagate contents & concentrations.
    src_contents: list[Record] = list(source.get("contents") or [])
    dst_contents: list[Record] = list(destination.get("contents") or [])
    dst_by_entity = {c["entityId"]: c for c in dst_contents}

    if source_entity_id:
        matching = [c for c in src_contents if c["entityId"] == source_entity_id]
        to_copy = matching or [{"entityId": source_entity_id, "concentration": final_concentration}]
    else:
        to_copy = src_contents

    for item in to_copy:
        eid = item["entityId"]
        conc = (
            copy.deepcopy(final_concentration)
            if final_concentration is not None
            else copy.deepcopy(item.get("concentration"))
        )
        if eid in dst_by_entity:
            if conc is not None:
                dst_by_entity[eid]["concentration"] = conc
        else:
            entry = {"entityId": eid, "concentration": conc}
            dst_contents.append(entry)
            dst_by_entity[eid] = entry

    destination["contents"] = dst_contents
    now_iso = isoformat_z(ctx.clock.now())
    source["modifiedAt"] = now_iso
    destination["modifiedAt"] = now_iso

    return {
        "sourceContainerId": source["id"],
        "destinationContainerId": destination["id"],
        "transferVolume": transfer_volume,
        "sourceRemainingVolume": copy.deepcopy(source["volume"]),
        "destinationNewVolume": copy.deepcopy(destination["volume"]),
        "transferredAt": now_iso,
    }


# ---------------------------------------------------------------------------
# Event feed & HMAC-SHA256 webhook delivery
# ---------------------------------------------------------------------------


def _matches_event_filter(event_type: str, patterns: list[str]) -> bool:
    return any(p == "*" or p == event_type or fnmatch.fnmatch(event_type, p) for p in patterns)


def record_event(
    ctx: ProviderContext, event_type: str, message: Record, *, created_at: str | None = None
) -> Record:
    """Append an event to the Benchling Event API feed without webhook delivery (used in seeding)."""
    event: Record = {
        "id": ctx.ids.prefixed("evt", 16),
        "eventType": event_type,
        "createdAt": created_at or isoformat_z(ctx.clock.now()),
        "tenantId": ctx.world.org.slug,
        "message": copy.deepcopy(message),
    }
    return ctx.store["events"].put(event)


async def emit_event(ctx: ProviderContext, event_type: str, message: Record) -> Record:
    """Record an event in the Event API feed and deliver signed HMAC-SHA256 webhooks."""
    event = record_event(ctx, event_type, message)
    payload = json.dumps(event, separators=(",", ":")).encode("utf-8")

    for hook in ctx.store["webhooks"].values():
        if not hook.get("active", True):
            continue
        if not _matches_event_filter(event_type, list(hook.get("eventTypes") or ["*"])):
            continue
        headers: dict[str, str] = {
            "X-Benchling-Event-Type": event_type,
            "X-Benchling-Event-Id": event["id"],
        }
        secret_rec = ctx.store["_webhook_secrets"].get(hook["id"])
        secret = secret_rec.get("secret") if secret_rec else None
        if secret:
            headers["X-Benchling-Signature"] = hmac_sha256_hex(secret, payload)
        await ctx.webhooks.deliver(
            hook["url"],
            payload,
            headers=headers,
            event_type=event_type,
            metadata={"webhook_id": hook["id"], "event_id": event["id"]},
        )
    return event
