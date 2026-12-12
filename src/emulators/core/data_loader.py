"""Optional seed modes (``full`` | ``minimal`` | ``empty``) and user data-pack import/export.

Allows consumers to:
1. Run with the rich shipping Halcyon synthetic world (``seed_mode="full"``, default).
2. Run with a trimmed lightweight dataset (``seed_mode="minimal"``).
3. Start completely empty (``seed_mode="empty"``) so tests control every record.
4. Load custom JSON fixture overlays at hub startup (``data_files=[...]``) or at runtime via
   ``POST /_emulator/seed/import`` and export state via ``GET /_emulator/seed/export``.
5. Load built-in optional domain data packs (``data_packs=["clinical-plus", ...]``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from emulators.core.hub import EmulatorHub
    from emulators.core.provider import ProviderContext

SeedMode = Literal["full", "minimal", "empty"]

# Built-in optional overlay packs that users can enable with ``--data-pack <name>`` or
# ``EmulatorHub(..., data_packs=[...])``.
BUILTIN_DATA_PACKS: dict[str, dict[str, Any]] = {
    "clinical-stat-surge": {
        "description": "Extra STAT cardiac & critical-potassium clinical lab fixtures for LIS testing.",
        "providers": {
            "lis": {
                "collections": {
                    "orders": [
                        {
                            "id": "ord-pack-stat-001",
                            "accession_number": "ACC-PACK-900001",
                            "placer_order_number": "PLC-PACK-90001",
                            "patient_mrn": "p018",
                            "ordering_provider_id": "p035",
                            "facility_id": "new_york",
                            "account_id": "c001",
                            "priority": "stat",
                            "status": "in_lab",
                            "panels": ["TROP_I", "CMP"],
                            "panel_codes": ["10839-9", "24323-8"],
                            "icd10_codes": ["R07.9"],
                            "specimen_id": "spec-pack-stat-001",
                            "specimen_status": "received",
                            "clinical_notes": "Chest pain ED STAT workup (data pack)",
                            "ordered_at": "2026-10-16T08:00:00Z",
                            "collected_at": "2026-10-16T08:05:00Z",
                            "received_at": "2026-10-16T08:15:00Z",
                            "verified_at": None,
                            "verified_by": None,
                            "amended_at": None,
                            "amendment_history": [],
                            "cancellation_reason": None,
                            "updated_at": "2026-10-16T08:15:00Z",
                        }
                    ],
                    "specimens": [
                        {
                            "id": "spec-pack-stat-001",
                            "order_id": "ord-pack-stat-001",
                            "patient_mrn": "p018",
                            "accession_number": "ACC-PACK-900001",
                            "barcode": "BC-PACK-900001",
                            "specimen_type": "Plasma",
                            "container": "Lithium Heparin Green Top",
                            "status": "received",
                            "condition": "acceptable",
                            "volume_ml": 4.0,
                            "collected_at": "2026-10-16T08:05:00Z",
                            "received_at": "2026-10-16T08:15:00Z",
                            "storage_location": {"rack": "R-99", "box": "B-01", "slot": "A1"},
                            "parent_specimen_id": None,
                            "aliquot_ids": [],
                            "rejection_reason": None,
                            "custody_log": [
                                {
                                    "action": "received",
                                    "actor": "p035",
                                    "timestamp": "2026-10-16T08:15:00Z",
                                    "location": "R-99/B-01/A1",
                                    "notes": "Loaded from clinical-stat-surge data pack",
                                }
                            ],
                        }
                    ],
                }
            }
        },
    },
    "warehouse-peak-season": {
        "description": "Peak-season promotional SKUs and bulk freight fixtures for WMS/TMS testing.",
        "providers": {
            "shipbob": {
                "collections": {
                    "products": [
                        {
                            "id": 19901,
                            "reference_id": "REF-PEAK-001",
                            "sku": "HAG-PEAK-BUNDLE-01",
                            "name": "Q4 Cold-Chain Peak Dispatch Kit",
                            "barcode": "840000019901",
                            "gtin": "00840000019901",
                            "upc": "840000019901",
                            "unit_price": 149.0,
                            "created_date": "2026-10-15T00:00:00Z",
                            "channel": {"id": 1001, "name": "Halcyon Direct Storefront"},
                            "is_bundle": False,
                            "is_digital": False,
                            "is_lot": True,
                            "length": 14.0,
                            "width": 12.0,
                            "height": 10.0,
                            "weight": 48.0,
                            "dimensions": {"length": 14.0, "width": 12.0, "height": 10.0, "weight": 48.0},
                            "fulfillable_inventory_items": [
                                {"id": 59901, "name": "Q4 Cold-Chain Peak Dispatch Kit", "quantity": 1}
                            ],
                            "bundle_root_information": None,
                            "taxonomy": {"id": 1, "name": "Peak Fulfillment"},
                        }
                    ]
                }
            }
        },
    },
    "devops-incident-drill": {
        "description": "High-severity incident & escalation drill fixture for PagerDuty/GitHub/Linear/Slack.",
        "providers": {
            "pagerduty": {
                "collections": {},
            }
        },
    },
}


def import_provider_data(
    ctx: ProviderContext,
    payload: dict[str, Any],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Load collections/meta into a single provider's store from a JSON dict."""
    collections = payload.get("collections", payload)
    if not isinstance(collections, dict):
        raise ValueError("Seed import payload must be a JSON object mapping collection names to records.")
    meta = payload.get("meta") if "collections" in payload else None
    counts: dict[str, int] = {}
    with ctx.store.lock:
        if replace:
            ctx.store.clear()
        for coll_name, records in collections.items():
            if not isinstance(records, list):
                continue
            coll = ctx.store.collection(str(coll_name))
            loaded = 0
            for idx, rec in enumerate(records):
                if not isinstance(rec, dict):
                    continue
                key = str(rec.get("id") or rec.get("name") or rec.get("username") or f"imported-{idx + 1}")
                coll.put_as(key, dict(rec))
                loaded += 1
            counts[str(coll_name)] = loaded
        if isinstance(meta, dict):
            ctx.store.meta.update(meta)
    return {"provider": ctx.name, "replace": replace, "imported": counts}


def export_provider_data(ctx: ProviderContext, *, include_internal: bool = False) -> dict[str, Any]:
    """Export a provider's mutable collections and metadata as a portable JSON data pack."""
    with ctx.store.lock:
        collections = {
            name: ctx.store.collection(name).values()
            for name in ctx.store.names()
            if include_internal or not name.startswith("_")
        }
        return {
            "schema_version": 1,
            "provider": ctx.name,
            "seed": ctx.hub.seed,
            "anchor": ctx.world.anchor.isoformat(),
            "collections": collections,
            "meta": dict(ctx.store.meta),
        }


def apply_data_pack(hub: EmulatorHub, pack: dict[str, Any], *, replace: bool = False) -> dict[str, Any]:
    """Apply a multi-provider data pack dict onto loaded providers in ``hub``."""
    providers_map = pack.get("providers")
    if isinstance(providers_map, dict):
        summary: dict[str, Any] = {}
        for pname, pdata in providers_map.items():
            if pname in hub.contexts and isinstance(pdata, dict):
                summary[pname] = import_provider_data(hub.contexts[pname], pdata, replace=replace)
        return summary
    if isinstance(pack.get("provider"), str) and pack["provider"] in hub.contexts:
        pname = pack["provider"]
        return {pname: import_provider_data(hub.contexts[pname], pack, replace=replace)}
    raise ValueError("Data pack must have a top-level 'providers' object or a single 'provider' key.")


def load_data_file(hub: EmulatorHub, path: str | Path, *, replace: bool = False) -> dict[str, Any]:
    """Read a JSON data-pack file from disk and apply it to ``hub``."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Data pack file {path} must contain a JSON object.")
    return apply_data_pack(hub, raw, replace=replace)


def trim_minimal_store(ctx: ProviderContext, *, max_per_collection: int = 5) -> None:
    """Trim non-internal collections to at most ``max_per_collection`` records for fast minimal mode."""
    with ctx.store.lock:
        for name in ctx.store.names():
            if name.startswith("_") or name.startswith("vfs_"):
                continue
            coll = ctx.store.collection(name)
            ids = coll.ids()
            if len(ids) > max_per_collection:
                for extra_id in ids[max_per_collection:]:
                    coll.delete(extra_id)
