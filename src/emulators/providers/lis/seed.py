"""Deterministic seeding of the Clinical LIS from ``ctx.world``."""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .catalog import (
    PANEL_BY_ID,
    PANELS,
    TEST_BY_CODE,
    TESTS,
    compute_abnormal_flag,
    reference_range_text,
)

# Normal baseline values per LOINC code used to generate deterministic synthetic results.
_BASELINE_VALUES: dict[str, float | str] = {
    "6690-2": 6.8,  # WBC
    "789-8": 4.8,  # RBC
    "718-7": 14.2,  # HGB
    "4544-3": 42.5,  # HCT
    "777-3": 245.0,  # PLT
    "2951-2": 140.0,  # Na
    "2823-3": 4.2,  # K
    "2075-0": 102.0,  # Cl
    "2028-9": 25.0,  # CO2
    "3094-0": 14.0,  # BUN
    "2160-0": 0.9,  # Cr
    "2345-7": 88.0,  # Glucose
    "17861-6": 9.4,  # Ca
    "1920-8": 24.0,  # AST
    "1742-6": 26.0,  # ALT
    "6768-6": 78.0,  # ALP
    "1975-2": 0.6,  # Bilirubin
    "2093-3": 178.0,  # Total Chol
    "2085-9": 56.0,  # HDL
    "13457-7": 94.0,  # LDL
    "2571-8": 112.0,  # Triglycerides
    "4548-4": 5.3,  # HbA1c
    "3016-3": 1.85,  # TSH
    "10839-9": 0.01,  # Troponin I
    "5902-2": 12.1,  # PT
    "6301-6": 1.0,  # INR
    "2965-2": 1.018,  # Urine SG
    "2756-5": 6.0,  # Urine pH
    "2888-6": 4.0,  # Urine Protein
    "600-7": "No growth at 5 days",  # Blood Culture
}

_INSTRUMENTS: tuple[dict[str, Any], ...] = (
    {
        "id": "inst-sysmex-xn1000",
        "name": "Sysmex XN-1000",
        "manufacturer": "Sysmex",
        "model": "XN-1000",
        "serial_number": "SXN-2026-0412",
        "department": "Hematology",
        "status": "online",
        "supported_panels": ["CBC"],
        "qc_targets": {
            "6690-2": {"L1": {"mean": 7.0, "sd": 0.35}, "L2": {"mean": 18.0, "sd": 0.8}},
            "718-7": {"L1": {"mean": 13.5, "sd": 0.3}, "L2": {"mean": 17.0, "sd": 0.4}},
            "777-3": {"L1": {"mean": 240.0, "sd": 12.0}, "L2": {"mean": 75.0, "sd": 5.0}},
        },
    },
    {
        "id": "inst-roche-c503",
        "name": "Roche cobas c503",
        "manufacturer": "Roche Diagnostics",
        "model": "cobas c503",
        "serial_number": "RCB-2026-1187",
        "department": "Chemistry",
        "status": "online",
        "supported_panels": ["CMP", "LIPID", "HBA1C"],
        "qc_targets": {
            "2345-7": {"L1": {"mean": 90.0, "sd": 2.5}, "L2": {"mean": 250.0, "sd": 6.0}},
            "2823-3": {"L1": {"mean": 4.0, "sd": 0.1}, "L2": {"mean": 6.0, "sd": 0.15}},
            "2951-2": {"L1": {"mean": 140.0, "sd": 1.5}, "L2": {"mean": 122.0, "sd": 1.5}},
            "2160-0": {"L1": {"mean": 1.0, "sd": 0.05}, "L2": {"mean": 4.5, "sd": 0.18}},
            "2093-3": {"L1": {"mean": 180.0, "sd": 5.0}, "L2": {"mean": 265.0, "sd": 7.0}},
            "4548-4": {"L1": {"mean": 5.2, "sd": 0.15}, "L2": {"mean": 9.8, "sd": 0.25}},
        },
    },
    {
        "id": "inst-siemens-atellica",
        "name": "Siemens Atellica IM",
        "manufacturer": "Siemens Healthineers",
        "model": "Atellica IM 1600",
        "serial_number": "SAT-2026-0891",
        "department": "Immunoassay",
        "status": "online",
        "supported_panels": ["TSH", "TROP_I", "PT_INR", "UA", "BLDCX"],
        "qc_targets": {
            "3016-3": {"L1": {"mean": 1.5, "sd": 0.08}, "L2": {"mean": 15.0, "sd": 0.6}},
            "10839-9": {"L1": {"mean": 0.02, "sd": 0.004}, "L2": {"mean": 0.50, "sd": 0.03}},
            "6301-6": {"L1": {"mean": 1.05, "sd": 0.04}, "L2": {"mean": 2.8, "sd": 0.1}},
        },
    },
)

# 30 deterministic order specs: (patient_idx_or_id, provider_id, status, priority, panels, icd10, overrides)
_ORDER_SPECS: tuple[tuple[str, str, str, str, list[str], list[str], dict[str, Any]], ...] = (
    # Final orders (9) — including p018 historical CBC & CMP for delta checks
    ("p018", "p035", "final", "routine", ["CBC"], ["Z00.00"], {"days_ago": 14}),
    ("p018", "p035", "final", "routine", ["CMP"], ["Z00.00"], {"days_ago": 10}),
    ("p001", "p035", "final", "routine", ["LIPID"], ["E78.5"], {"days_ago": 9, "vals": {"13457-7": 142.0}}),
    ("p002", "p035", "final", "routine", ["HBA1C"], ["E11.9"], {"days_ago": 8, "vals": {"4548-4": 6.4}}),
    ("p003", "p036", "final", "routine", ["TSH"], ["E03.9"], {"days_ago": 7, "vals": {"3016-3": 5.8}}),
    (
        "p004",
        "p035",
        "final",
        "stat",
        ["TROP_I"],
        ["R07.9"],
        {"days_ago": 6, "vals": {"10839-9": 0.85}, "ack_crit": True},
    ),
    (
        "p005",
        "p036",
        "final",
        "routine",
        ["PT_INR"],
        ["Z79.01"],
        {"days_ago": 5, "vals": {"6301-6": 2.4, "5902-2": 22.0}},
    ),
    ("p006", "p035", "final", "routine", ["UA"], ["N39.0"], {"days_ago": 5}),
    ("p007", "p036", "final", "asap", ["BLDCX"], ["R50.9"], {"days_ago": 4}),
    # Amended orders (2)
    (
        "p008",
        "p035",
        "amended",
        "routine",
        ["CMP"],
        ["I10"],
        {
            "days_ago": 4,
            "amend_code": "2345-7",
            "orig_val": 112.0,
            "new_val": 96.0,
            "reason": "Re-assayed on diluted serum aliquot",
        },
    ),
    (
        "p009",
        "p036",
        "amended",
        "asap",
        ["CBC"],
        ["D64.9"],
        {
            "days_ago": 3,
            "amend_code": "718-7",
            "orig_val": 10.4,
            "new_val": 11.2,
            "reason": "Corrected after manual hematocrit verification",
        },
    ),
    # Preliminary orders (4) — including an open critical value alert (K=6.6 HH)
    ("p010", "p035", "preliminary", "stat", ["CMP"], ["N18.9"], {"days_ago": 1, "vals": {"2823-3": 6.6}}),
    ("p011", "p036", "preliminary", "routine", ["CBC"], ["D64.9"], {"days_ago": 1, "vals": {"718-7": 10.8}}),
    ("p012", "p035", "preliminary", "routine", ["LIPID"], ["E78.5"], {"days_ago": 1}),
    ("p018", "p036", "preliminary", "routine", ["TSH"], ["E03.9"], {"days_ago": 1}),
    # In-lab orders (5)
    ("p018", "p035", "in_lab", "routine", ["CBC", "CMP"], ["Z00.00"], {"hours_ago": 6}),
    ("p013", "p035", "in_lab", "stat", ["TROP_I"], ["R07.9"], {"hours_ago": 5}),
    ("p014", "p036", "in_lab", "asap", ["PT_INR"], ["Z79.01"], {"hours_ago": 4}),
    ("p015", "p035", "in_lab", "routine", ["HBA1C"], ["E11.9"], {"hours_ago": 4}),
    ("p016", "p036", "in_lab", "routine", ["UA"], ["N39.0"], {"hours_ago": 3}),
    # Collected orders (4)
    ("p017", "p035", "collected", "routine", ["CBC"], ["Z00.00"], {"hours_ago": 3}),
    ("p019", "p036", "collected", "routine", ["CMP"], ["I10"], {"hours_ago": 3}),
    ("p020", "p035", "collected", "asap", ["LIPID"], ["E78.5"], {"hours_ago": 2}),
    ("p021", "p018", "collected", "routine", ["TSH"], ["E03.9"], {"hours_ago": 2}),
    # Ordered (4)
    ("p022", "p035", "ordered", "routine", ["CBC"], ["Z00.00"], {"hours_ago": 2}),
    ("p023", "p036", "ordered", "stat", ["TROP_I"], ["R07.9"], {"hours_ago": 1}),
    ("p024", "p035", "ordered", "routine", ["HBA1C"], ["E11.9"], {"hours_ago": 1}),
    ("p025", "p018", "ordered", "asap", ["BLDCX"], ["R50.9"], {"hours_ago": 1}),
    # Cancelled (2) — one with hemolyzed rejected specimen
    (
        "p026",
        "p035",
        "cancelled",
        "routine",
        ["CMP"],
        ["I10"],
        {"days_ago": 2, "rejected": "hemolyzed", "cancel_reason": "Specimen severely hemolyzed on arrival"},
    ),
    (
        "p027",
        "p036",
        "cancelled",
        "routine",
        ["LIPID"],
        ["E78.5"],
        {"days_ago": 2, "cancel_reason": "Duplicate order cancelled by provider"},
    ),
)


def seed_lis(ctx: ProviderContext) -> None:
    """Populate the LIS store deterministically from ``ctx.world``."""
    anchor = ctx.world.anchor
    year = anchor.year

    # 1. Compendium: panels & tests
    for panel in PANELS:
        ctx.store["panels"].put(copy.deepcopy(panel))
    for test in TESTS:
        ctx.store["tests"].put(copy.deepcopy(test))

    # 2. Facilities from world offices
    for office in ctx.world.offices:
        clia_digits = str(int(stable_hash("clia", office.id, length=8), 16) % 10_000_000).zfill(7)
        ctx.store["facilities"].put(
            {
                "id": office.id,
                "name": f"Halcyon Clinical Lab - {office.name}",
                "office_name": office.name,
                "clia_number": f"33D{clia_digits}",
                "address": office.address.one_line(),
                "city": office.address.city,
                "state": office.address.state,
                "country_code": office.address.country_code,
                "phone": office.phone,
                "timezone": office.timezone,
            }
        )

    # 3. Referring accounts from world clients
    for idx, client in enumerate(ctx.world.clients, start=1):
        ctx.store["accounts"].put(
            {
                "id": client.id,
                "account_number": f"ACCT-{idx:04d}",
                "name": client.name,
                "legal_name": client.legal_name,
                "status": client.status.lower(),
                "address": client.address.one_line(),
                "phone": client.phone,
                "primary_contact_id": client.primary_contact_id,
                "owner_id": client.owner_id,
            }
        )

    # 4. Patients from active employees (MRN == person.id)
    for idx, person in enumerate(ctx.world.active_employees):
        dob = (
            person.birthday.isoformat()
            if person.birthday
            else f"{1970 + (idx % 30):04d}-{(idx % 12) + 1:02d}-{(idx % 28) + 1:02d}"
        )
        sex = "F" if int(stable_hash("sex", person.id, length=2), 16) % 2 == 0 else "M"
        ctx.store["patients"].put(
            {
                "id": person.id,
                "mrn": person.id,
                "first_name": person.first_name,
                "last_name": person.last_name,
                "display_name": person.display_name,
                "email": person.email,
                "date_of_birth": dob,
                "sex": sex,
                "phone": person.phone_mobile or person.phone_business or "+1-555-0100",
                "facility_id": person.office_id or ctx.world.offices[0].id,
                "active": person.active,
            }
        )

    # 5. Instruments & baseline passing QC runs
    qc_seq = 0
    for inst_raw in _INSTRUMENTS:
        inst = copy.deepcopy(inst_raw)
        last_qc_at = isoformat_z(anchor - timedelta(hours=2))
        inst["last_qc_status"] = "pass"
        inst["last_qc_at"] = last_qc_at
        ctx.store["instruments"].put(inst)

        # Seed 2 baseline passing QC runs per instrument (L1 on first two target tests)
        for test_code, levels in list(inst["qc_targets"].items())[:2]:
            qc_seq += 1
            lvl_cfg = levels["L1"]
            mean, sd = float(lvl_cfg["mean"]), float(lvl_cfg["sd"])
            measured = round(mean + 0.3 * sd, 4)
            z_score = round((measured - mean) / sd, 3)
            test_def = TEST_BY_CODE[test_code]
            ctx.store["qc_runs"].put(
                {
                    "id": f"qc-{stable_hash('qc', inst['id'], test_code, qc_seq, length=12)}",
                    "instrument_id": inst["id"],
                    "test_code": test_code,
                    "test_name": test_def["name"],
                    "level": "L1",
                    "lot_number": f"QC-{year}-01",
                    "measured_value": measured,
                    "target_mean": mean,
                    "target_sd": sd,
                    "z_score": z_score,
                    "westgard_rules": [],
                    "qc_status": "pass",
                    "operator_id": "p035",
                    "run_at": isoformat_z(anchor - timedelta(hours=3, minutes=qc_seq * 5)),
                }
            )

    # 6. Seed 30 realistic orders, specimens, results, and critical alerts
    offices = ctx.world.offices
    clients = ctx.world.clients
    for seq, (mrn, provider_id, status, priority, panel_ids, icd10s, extra) in enumerate(
        _ORDER_SPECS, start=1
    ):
        order_id = f"ord-{stable_hash('order', seq, mrn, length=12)}"
        specimen_id = f"spec-{stable_hash('specimen', seq, mrn, length=12)}"
        accession = f"ACC-{year}-{seq:06d}"
        barcode = f"BC-{year}-{seq:06d}"

        if "days_ago" in extra:
            ordered_dt = anchor - timedelta(days=int(extra["days_ago"]), hours=2)
        else:
            ordered_dt = anchor - timedelta(hours=int(extra.get("hours_ago", 2)))

        collected_dt = ordered_dt + timedelta(minutes=20) if status != "ordered" else None
        received_dt = (
            ordered_dt + timedelta(minutes=55)
            if status in ("in_lab", "preliminary", "final", "amended")
            else None
        )
        verified_dt = ordered_dt + timedelta(hours=2) if status in ("final", "amended") else None
        amended_dt = ordered_dt + timedelta(hours=4) if status == "amended" else None

        patient = ctx.store["patients"].get(mrn)
        facility_id = patient["facility_id"] if patient else offices[seq % len(offices)].id
        account_id = clients[(seq - 1) % len(clients)].id
        primary_panel = PANEL_BY_ID[panel_ids[0]]

        rack = f"R-{((seq - 1) // 48) + 1:02d}"
        box = f"B-{(((seq - 1) % 48) // 16) + 1:02d}"
        row_ch = chr(ord("A") + (((seq - 1) % 16) // 4))
        col_num = ((seq - 1) % 4) + 1
        loc = {"rack": rack, "box": box, "slot": f"{row_ch}{col_num}"}
        loc_str = f"{rack}/{box}/{row_ch}{col_num}"

        rejected_cond = extra.get("rejected")
        spec_status = (
            "rejected"
            if rejected_cond
            else "cancelled"
            if status == "cancelled"
            else "received"
            if received_dt
            else "collected"
            if collected_dt
            else "ordered"
        )
        custody: list[Record] = [
            {
                "action": "created",
                "actor": provider_id,
                "timestamp": isoformat_z(ordered_dt),
                "location": facility_id,
                "notes": f"Requisition {order_id} created",
            }
        ]
        if collected_dt:
            custody.append(
                {
                    "action": "collected",
                    "actor": "p036",
                    "timestamp": isoformat_z(collected_dt),
                    "location": facility_id,
                    "notes": f"Collected in {primary_panel['container']}",
                }
            )
        if received_dt:
            custody.append(
                {
                    "action": "received",
                    "actor": "p035",
                    "timestamp": isoformat_z(received_dt),
                    "location": loc_str,
                    "notes": "Accessioned (acceptable)",
                }
            )
        if rejected_cond:
            custody.append(
                {
                    "action": "rejected",
                    "actor": "p035",
                    "timestamp": isoformat_z(ordered_dt + timedelta(minutes=50)),
                    "location": "accessioning",
                    "notes": f"{rejected_cond}: {extra.get('cancel_reason', 'Rejected')}",
                }
            )

        specimen: Record = {
            "id": specimen_id,
            "order_id": order_id,
            "patient_mrn": mrn,
            "accession_number": accession,
            "barcode": barcode,
            "specimen_type": primary_panel["specimen_type"],
            "container": primary_panel["container"],
            "status": spec_status,
            "condition": rejected_cond or "acceptable",
            "volume_ml": float(primary_panel["min_volume_ml"]) + 2.0,
            "collected_at": isoformat_z(collected_dt) if collected_dt else None,
            "received_at": isoformat_z(received_dt) if received_dt else None,
            "storage_location": loc if received_dt else None,
            "parent_specimen_id": None,
            "aliquot_ids": [],
            "rejection_reason": extra.get("cancel_reason") if rejected_cond else None,
            "custody_log": custody,
        }
        ctx.store["specimens"].put(specimen)

        amendment_history: list[Record] = []
        order: Record = {
            "id": order_id,
            "accession_number": accession,
            "placer_order_number": f"PLC-{year}-{seq:05d}",
            "patient_mrn": mrn,
            "ordering_provider_id": provider_id,
            "facility_id": facility_id,
            "account_id": account_id,
            "priority": priority,
            "status": status,
            "panels": list(panel_ids),
            "panel_codes": [PANEL_BY_ID[pid]["code"] for pid in panel_ids],
            "icd10_codes": list(icd10s),
            "specimen_id": specimen_id,
            "specimen_status": spec_status,
            "clinical_notes": "",
            "ordered_at": isoformat_z(ordered_dt),
            "collected_at": isoformat_z(collected_dt) if collected_dt else None,
            "received_at": isoformat_z(received_dt) if received_dt else None,
            "verified_at": isoformat_z(verified_dt) if verified_dt else None,
            "verified_by": "p035" if verified_dt else None,
            "amended_at": isoformat_z(amended_dt) if amended_dt else None,
            "amendment_history": amendment_history,
            "cancellation_reason": extra.get("cancel_reason") if status == "cancelled" else None,
            "updated_at": isoformat_z(amended_dt or verified_dt or received_dt or collected_dt or ordered_dt),
        }
        ctx.store["orders"].put(order)

        # Populate results for preliminary, final, and amended orders
        if status in ("preliminary", "final", "amended"):
            overrides: dict[str, Any] = extra.get("vals", {})
            amend_code = extra.get("amend_code")
            observed_dt = (received_dt or ordered_dt) + timedelta(minutes=30)

            for pid in panel_ids:
                panel = PANEL_BY_ID[pid]
                for tcode in panel["tests"]:
                    test_def = TEST_BY_CODE[tcode]
                    base_val = _BASELINE_VALUES[tcode]
                    if tcode == amend_code:
                        val: float | str = extra["new_val"]
                    elif tcode in overrides:
                        val = overrides[tcode]
                    elif isinstance(base_val, (int, float)):
                        # Small deterministic jitter so patients have realistic distinct normal values
                        jitter = ((int(stable_hash("val", seq, tcode, length=4), 16) % 11) - 5) * 0.01
                        val = round(float(base_val) * (1.0 + jitter), 3)
                    else:
                        val = base_val

                    flag, is_crit = compute_abnormal_flag(test_def, val)
                    res_id = f"res-{stable_hash('result', order_id, tcode, length=12)}"
                    res_amend_hist: list[Record] = []
                    if tcode == amend_code and amended_dt:
                        orig_flag, _ = compute_abnormal_flag(test_def, extra["orig_val"])
                        entry = {
                            "previous_value": extra["orig_val"],
                            "previous_flag": orig_flag,
                            "new_value": val,
                            "reason": extra["reason"],
                            "amended_by": "p035",
                            "amended_at": isoformat_z(amended_dt),
                        }
                        res_amend_hist.append(entry)
                        amendment_history.append(
                            {
                                "amended_at": isoformat_z(amended_dt),
                                "amended_by": "p035",
                                "reason": extra["reason"],
                                "changes": [{"test_code": tcode, **entry}],
                            }
                        )

                    res_status = (
                        "amended"
                        if tcode == amend_code
                        else ("final" if status in ("final", "amended") else "preliminary")
                    )
                    result_rec: Record = {
                        "id": res_id,
                        "order_id": order_id,
                        "specimen_id": specimen_id,
                        "patient_mrn": mrn,
                        "panel_id": pid,
                        "test_code": tcode,
                        "short_name": test_def["short_name"],
                        "test_name": test_def["name"],
                        "value": val,
                        "units": test_def["units"],
                        "ref_low": test_def["ref_low"],
                        "ref_high": test_def["ref_high"],
                        "crit_low": test_def["crit_low"],
                        "crit_high": test_def["crit_high"],
                        "reference_range": reference_range_text(test_def),
                        "abnormal_flag": flag,
                        "is_critical": is_crit,
                        "delta_flag": False,
                        "delta_percent": None,
                        "prior_value": None,
                        "prior_result_id": None,
                        "status": res_status,
                        "instrument_id": panel["instrument_id"],
                        "performed_by": "p035",
                        "observed_at": isoformat_z(observed_dt),
                        "verified_at": isoformat_z(verified_dt) if verified_dt else None,
                        "verified_by": "p035" if verified_dt else None,
                        "notes": "",
                        "amendment_history": res_amend_hist,
                    }
                    ctx.store["results"].put(result_rec)

                    if is_crit:
                        acked = bool(extra.get("ack_crit"))
                        alert_id = f"crit-{stable_hash('crit', res_id, length=12)}"
                        ctx.store["critical_alerts"].put(
                            {
                                "id": alert_id,
                                "order_id": order_id,
                                "result_id": res_id,
                                "patient_mrn": mrn,
                                "ordering_provider_id": provider_id,
                                "test_code": tcode,
                                "test_name": test_def["name"],
                                "value": val,
                                "units": test_def["units"],
                                "abnormal_flag": flag,
                                "status": "acknowledged" if acked else "open",
                                "detected_at": isoformat_z(observed_dt),
                                "acknowledged_at": isoformat_z(observed_dt + timedelta(minutes=12))
                                if acked
                                else None,
                                "read_back_by": provider_id if acked else None,
                                "acknowledged_by": "p035" if acked else None,
                                "notes": "Critical Troponin I called and read back to ordering clinician."
                                if acked
                                else "",
                            }
                        )

    ctx.store.meta["accession_seq"] = len(_ORDER_SPECS)
    ctx.store.meta["barcode_seq"] = len(_ORDER_SPECS)
    ctx.store.meta["slot_seq"] = len(_ORDER_SPECS)

    # 7. Seed one historical HL7v2 audit record for observability
    first_order = ctx.store["orders"].values()[0]
    stamp = (anchor - timedelta(days=14)).strftime("%Y%m%d%H%M%S")
    seed_orm = (
        f"MSH|^~\\&|EMR|TOR|LIS|HALCYON|{stamp}||ORM^O01|SEED-ORM-001|P|2.5.1\r"
        f"PID|1||{first_order['patient_mrn']}^^^HALCYON^MRN||Chen^Maya\r"
        f"ORC|NW|{first_order['placer_order_number']}|{first_order['id']}|||||||||{first_order['ordering_provider_id']}\r"
        f"OBR|1|{first_order['placer_order_number']}|{first_order['id']}|58410-2^Complete Blood Count (CBC)^LN|R\r"
    )
    seed_ack = (
        f"MSH|^~\\&|LIS|HALCYON|EMR|TOR|{stamp}||ACK^O01|SEED-ACK-001|P|2.5.1\r"
        f"MSA|AA|SEED-ORM-001|Order accepted\r"
    )
    ctx.store["hl7_messages"].put(
        {
            "id": f"hl7-{stable_hash('hl7', 'seed-1', length=12)}",
            "direction": "inbound",
            "message_type": "ORM^O01",
            "control_id": "SEED-ORM-001",
            "order_id": first_order["id"],
            "ack_code": "AA",
            "raw": seed_orm,
            "ack": seed_ack,
            "timestamp": first_order["ordered_at"],
        }
    )
