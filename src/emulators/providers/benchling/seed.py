"""Deterministic seeding of Benchling LIMS from ``ctx.world.lab_*`` and ``ctx.world.offices``."""

from __future__ import annotations

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.world.model import Person

from .auth import user_summary
from .engine import (
    make_field,
    normalize_box_position,
    record_event,
    sync_box_counts,
    validate_and_analyze_dna,
)

LAB_CATEGORIES: tuple[str, ...] = ("Hematology", "Chemistry", "Immunoassay")

ORDER_TO_TASK_STATE: dict[str, str] = {
    "ordered": "TODO",
    "collected": "TODO",
    "in_lab": "IN_PROGRESS",
    "preliminary": "IN_PROGRESS",
    "final": "COMPLETED",
    "amended": "COMPLETED",
    "cancelled": "FAILED",
}

SEED_DNA_SEQUENCES: tuple[tuple[str, str, str, str, bool], ...] = (
    (
        "dna-qc-hbb",
        "HBB-Exon1-Control",
        "DNA0001",
        "ATGGTGCATCTGACTCCTGAGGAGAAGTCTGCCGTTACTGCCCTGTGGGGCAAGGTGAACGTGGATGAAGTTGGTGGTGAGGCCCTGGGCAG",
        False,
    ),
    (
        "dna-qc-tp53",
        "TP53-Amplicon-QC",
        "DNA0002",
        "ATGGAGGAGCCGCAGTCAGATCCTAGCGTCGAGCCCCCTCTGAGTCAGGAAACATTTTCAGACCTATGGAAACTACTTCCTGAAAACAACGT",
        False,
    ),
    (
        "dna-qc-plasmid",
        "pHAL-Internal-Control-v1",
        "DNA0003",
        "GCTAGCGATCGATCGAATTCGGATCCCTGCAGAAGCTTGTCGACGATATCGCTAGCATGCATGCTAGCTAGCGATCGATCGATCGATCGATC",
        True,
    ),
)


def _person_summary(ctx: ProviderContext, person_id: str | None, fallback: Person) -> Record:
    if person_id:
        for p in ctx.world.employees:
            if p.id == person_id:
                return user_summary(p)
    return user_summary(fallback)


def seed_benchling(ctx: ProviderContext) -> None:
    """Project Halcyon Advisory Group's clinical lab world into Benchling LIMS v2 collections."""
    world = ctx.world
    anchor_iso = isoformat_z(world.anchor)
    active = world.active_employees
    admins = [p for p in active if p.is_admin] or active[:1]
    admin_ids = [p.id for p in admins]
    primary_admin = admins[0]
    tenant_host = f"https://{world.org.slug}.benchling.com"

    # ------------------------------------------------------------------
    # 1. Projects & Folders (from world.offices + lab categories + Admin QC)
    # ------------------------------------------------------------------
    project_by_office: dict[str, str] = {}
    folder_by_office_cat: dict[tuple[str, str], str] = {}
    dna_folder_by_office: dict[str, str] = {}

    for office in world.offices:
        pid = f"src_{stable_hash('benchling', 'project', office.id, length=10)}"
        project_by_office[office.id] = pid
        office_staff = [p for p in active if p.office_id == office.id]
        owner = next((p for p in office_staff if p.is_partner or p.is_admin), primary_admin)
        member_ids = sorted({*(p.id for p in office_staff), *admin_ids})

        ctx.store["projects"].put(
            {
                "id": pid,
                "name": f"{office.name} Clinical Lab",
                "owner": user_summary(owner),
                "officeId": office.id,
                "archiveRecord": None,
                "createdAt": anchor_iso,
                "modifiedAt": anchor_iso,
                "webURL": f"{tenant_host}/projects/{pid}",
            }
        )
        ctx.store["_acls"].put(
            {
                "id": pid,
                "visibility": "shared",
                "owner_id": owner.id,
                "member_ids": member_ids,
            }
        )

        # Category folders (Hematology, Chemistry, Immunoassay) + Molecular & DNA
        for cat in (*LAB_CATEGORIES, "Molecular & DNA"):
            fid = f"lib_{stable_hash('benchling', 'folder', office.id, cat, length=10)}"
            ctx.store["folders"].put(
                {
                    "id": fid,
                    "name": cat,
                    "projectId": pid,
                    "parentFolderId": None,
                    "archiveRecord": None,
                    "createdAt": anchor_iso,
                    "modifiedAt": anchor_iso,
                    "creator": user_summary(owner),
                }
            )
            if cat == "Molecular & DNA":
                dna_folder_by_office[office.id] = fid
            else:
                folder_by_office_cat[(office.id, cat)] = fid

    # Restricted admin project (only admins can read or write)
    admin_project_id = f"src_{stable_hash('benchling', 'project', 'admin_qc', length=10)}"
    ctx.store["projects"].put(
        {
            "id": admin_project_id,
            "name": "Admin QC & Regulatory",
            "owner": user_summary(primary_admin),
            "officeId": primary_admin.office_id,
            "archiveRecord": None,
            "createdAt": anchor_iso,
            "modifiedAt": anchor_iso,
            "webURL": f"{tenant_host}/projects/{admin_project_id}",
        }
    )
    ctx.store["_acls"].put(
        {
            "id": admin_project_id,
            "visibility": "restricted",
            "owner_id": primary_admin.id,
            "member_ids": list(admin_ids),
        }
    )
    admin_folder_id = f"lib_{stable_hash('benchling', 'folder', 'admin_qc', 'restricted', length=10)}"
    ctx.store["folders"].put(
        {
            "id": admin_folder_id,
            "name": "Restricted QC Specimens",
            "projectId": admin_project_id,
            "parentFolderId": None,
            "archiveRecord": None,
            "createdAt": anchor_iso,
            "modifiedAt": anchor_iso,
            "creator": user_summary(primary_admin),
        }
    )

    # ------------------------------------------------------------------
    # 2. Schemas derived from ctx.world.lab_panels
    # ------------------------------------------------------------------
    entity_schema_by_cat: dict[str, Record] = {}
    panel_categories = list(dict.fromkeys([p.category for p in world.lab_panels] or list(LAB_CATEGORIES)))
    for cat in panel_categories:
        es_id = f"ts_{stable_hash('benchling', 'entity_schema', cat, length=10)}"
        cat_panels = [p for p in world.lab_panels if p.category == cat]
        schema_rec: Record = {
            "id": es_id,
            "name": f"{cat} Specimen",
            "type": "custom_entity",
            "prefix": cat[:3].upper(),
            "category": cat,
            "panelCodes": [p.code for p in cat_panels],
            "archiveRecord": None,
            "fieldDefinitions": [
                {
                    "id": f"sf_{stable_hash(es_id, fname, length=8)}",
                    "name": fname,
                    "type": ftype,
                    "isRequired": req,
                    "isMulti": multi,
                }
                for fname, ftype, req, multi in (
                    ("accession_number", "text", True, False),
                    ("patient_mrn", "text", True, False),
                    ("order_id", "text", True, False),
                    ("specimen_type", "text", True, False),
                    ("panel_codes", "text", False, True),
                    ("priority", "text", False, False),
                    ("status", "text", False, False),
                    ("icd10_code", "text", False, False),
                    ("condition", "text", False, False),
                    ("ordering_provider_id", "text", False, False),
                    ("facility_office_id", "text", False, False),
                )
            ],
        }
        ctx.store["entity_schemas"].put(schema_rec)
        entity_schema_by_cat[cat] = schema_rec

    assay_schema_by_panel: dict[str, Record] = {}
    panel_by_code = {p.code: p for p in world.lab_panels}
    for panel in world.lab_panels:
        as_id = f"assaysch_{stable_hash('benchling', 'assay_schema', panel.code, length=10)}"
        schema_rec = {
            "id": as_id,
            "name": panel.name,
            "type": "assay_result",
            "panelCode": panel.code,
            "category": panel.category,
            "specimenType": panel.specimen_type,
            "slaMinutes": panel.sla_minutes,
            "archiveRecord": None,
            "fieldDefinitions": [
                {
                    "id": f"sf_{stable_hash(as_id, fname, length=8)}",
                    "name": fname,
                    "type": ftype,
                    "isRequired": req,
                    "isMulti": False,
                }
                for fname, ftype, req in (
                    ("accession_number", "text", True),
                    ("order_id", "text", True),
                    ("patient_mrn", "text", True),
                    ("analyte_code", "text", True),
                    ("analyte_name", "text", True),
                    ("value", "float", True),
                    ("unit", "text", True),
                    ("flag", "text", False),
                    ("ref_low", "float", False),
                    ("ref_high", "float", False),
                    ("status", "text", False),
                    ("instrument_id", "text", False),
                    ("instrument_name", "text", False),
                )
            ],
            "analytes": [
                {
                    "code": a.code,
                    "name": a.name,
                    "unit": a.unit,
                    "refLow": a.ref_low,
                    "refHigh": a.ref_high,
                }
                for a in panel.analytes
            ],
        }
        ctx.store["assay_result_schemas"].put(schema_rec)
        assay_schema_by_panel[panel.code] = schema_rec

    container_schema_by_name: dict[str, Record] = {}
    container_types = list(dict.fromkeys([p.container for p in world.lab_panels] + ["Cryo Aliquot Tube 2mL"]))
    for cname in container_types:
        cs_id = f"conTS_{stable_hash('benchling', 'container_schema', cname, length=10)}"
        schema_rec = {
            "id": cs_id,
            "name": cname,
            "type": "container",
            "prefix": "CON",
            "archiveRecord": None,
            "fieldDefinitions": [
                {
                    "id": f"sf_{stable_hash(cs_id, fname, length=8)}",
                    "name": fname,
                    "type": "text",
                    "isRequired": False,
                    "isMulti": False,
                }
                for fname in (
                    "accession_number",
                    "order_id",
                    "patient_mrn",
                    "specimen_type",
                    "storage_rack",
                    "storage_box",
                    "storage_slot",
                    "condition",
                )
            ],
        }
        ctx.store["container_schemas"].put(schema_rec)
        container_schema_by_name[cname] = schema_rec

    # ------------------------------------------------------------------
    # 3. Custom Entities, Boxes, Containers & Workflow Tasks from lab_orders
    # ------------------------------------------------------------------
    inst_by_id = {inst.id: inst for inst in world.lab_instruments}
    inst_by_dept = {inst.department: inst for inst in world.lab_instruments}
    default_office_id = world.offices[0].id
    entity_by_order: dict[str, Record] = {}
    container_by_order: dict[str, Record] = {}
    order_by_id = {o.id: o for o in world.lab_orders}

    for idx, order in enumerate(world.lab_orders, start=1):
        office_id = (
            order.facility_office_id if order.facility_office_id in project_by_office else default_office_id
        )
        project_id = project_by_office[office_id]
        primary_panel = panel_by_code.get(order.panel_codes[0]) if order.panel_codes else None
        category = primary_panel.category if primary_panel else LAB_CATEGORIES[0]
        folder_id = folder_by_office_cat[(office_id, category)]
        e_schema = entity_schema_by_cat[category]
        creator = _person_summary(ctx, order.ordering_provider_id, primary_admin)
        created_iso = isoformat_z(order.ordered_at)
        modified_dt = order.verified_at or order.received_at or order.collected_at or order.ordered_at
        modified_iso = isoformat_z(modified_dt)

        # Custom Entity (specimen/sample linked to patient MRN & accession number)
        eid = f"bfi_{stable_hash('benchling', 'entity', order.id, length=12)}"
        entity: Record = {
            "id": eid,
            "name": f"{order.accession_number} - {order.specimen_type}",
            "entityRegistryId": order.accession_number,
            "folderId": folder_id,
            "projectId": project_id,
            "schema": {"id": e_schema["id"], "name": e_schema["name"]},
            "aliases": [order.id, order.accession_number],
            "fields": {
                "accession_number": make_field(order.accession_number),
                "patient_mrn": make_field(order.patient_id),
                "order_id": make_field(order.id),
                "specimen_type": make_field(order.specimen_type),
                "panel_codes": make_field(list(order.panel_codes)),
                "priority": make_field(order.priority),
                "status": make_field(order.status),
                "icd10_code": make_field(order.icd10_code),
                "condition": make_field(order.condition),
                "ordering_provider_id": make_field(order.ordering_provider_id),
                "facility_office_id": make_field(office_id),
            },
            "customFields": {},
            "archiveRecord": {"reason": "Cancelled"} if order.status == "cancelled" else None,
            "creator": creator,
            "authorIds": [creator["id"]],
            "createdAt": created_iso,
            "modifiedAt": modified_iso,
            "webURL": f"{tenant_host}/entities/{eid}",
        }
        ctx.store["custom_entities"].put(entity)
        entity_by_order[order.id] = entity

        # Storage Box (8x12 = 96 positions A1..H12)
        box_key = f"{order.storage_rack}-{order.storage_box}"
        box_id = f"box_{stable_hash('benchling', 'box', box_key, length=10)}"
        box = ctx.store["boxes"].get(box_id)
        if box is None:
            box = {
                "id": box_id,
                "name": f"Rack {order.storage_rack} Box {order.storage_box}",
                "barcode": box_key,
                "projectId": project_id,
                "parentStorageId": None,
                "rows": 8,
                "columns": 12,
                "size": {"rows": 8, "columns": 12},
                "emptyPositions": 96,
                "filledPositions": 0,
                "positions": {},
                "fields": {
                    "storage_rack": make_field(order.storage_rack),
                    "storage_box": make_field(order.storage_box),
                    "facility_office_id": make_field(office_id),
                },
                "archiveRecord": None,
                "creator": user_summary(primary_admin),
                "createdAt": anchor_iso,
                "modifiedAt": anchor_iso,
            }
            ctx.store["boxes"].put(box)

        # Container placed in box position
        pos = normalize_box_position(box, order.storage_slot)
        cid = f"con_{stable_hash('benchling', 'container', order.id, length=12)}"
        c_schema = container_schema_by_name.get(order.container) or next(
            iter(container_schema_by_name.values())
        )
        container: Record = {
            "id": cid,
            "name": f"{order.accession_number} ({order.container})",
            "barcode": f"BC-{order.accession_number}",
            "schema": {"id": c_schema["id"], "name": c_schema["name"]},
            "parentStorageId": box_id,
            "position": pos,
            "projectId": project_id,
            "volume": {"value": float(order.volume_ml), "units": "mL"},
            "contents": [
                {
                    "entityId": eid,
                    "concentration": {"value": 1.0, "units": "x"},
                }
            ],
            "fields": {
                "accession_number": make_field(order.accession_number),
                "order_id": make_field(order.id),
                "patient_mrn": make_field(order.patient_id),
                "specimen_type": make_field(order.specimen_type),
                "storage_rack": make_field(order.storage_rack),
                "storage_box": make_field(order.storage_box),
                "storage_slot": make_field(order.storage_slot),
                "condition": make_field(order.condition),
            },
            "checkoutRecord": None,
            "expired": False,
            "expiresAt": None,
            "archiveRecord": {"reason": "Cancelled"} if order.status == "cancelled" else None,
            "creator": creator,
            "createdAt": created_iso,
            "modifiedAt": modified_iso,
        }
        ctx.store["containers"].put(container)
        box["positions"][pos] = cid
        sync_box_counts(box)
        container_by_order[order.id] = container

        # Workflow Task for the lab order
        wt_id = f"wft_{stable_hash('benchling', 'workflow_task', order.id, length=12)}"
        state = ORDER_TO_TASK_STATE.get(order.status, "TODO")
        ctx.store["workflow_tasks"].put(
            {
                "id": wt_id,
                "displayId": f"WF-{idx:04d}",
                "name": f"{category} Analysis — {order.accession_number}",
                "status": state,
                "projectId": project_id,
                "folderId": folder_id,
                "assignee": creator,
                "scheduledOn": order.ordered_at.date().isoformat(),
                "completedAt": isoformat_z(order.verified_at) if order.verified_at else None,
                "fields": {
                    "order_id": make_field(order.id),
                    "accession_number": make_field(order.accession_number),
                    "patient_mrn": make_field(order.patient_id),
                    "entity_id": make_field(eid),
                    "container_id": make_field(cid),
                    "priority": make_field(order.priority),
                },
                "outputs": [],
                "archiveRecord": None,
                "creator": creator,
                "createdAt": created_iso,
                "modifiedAt": modified_iso,
            }
        )

        # Notebook Entry for the first 10 orders (covers p018, p035, p001 + every instrument)
        if idx <= 10:
            inst = inst_by_dept.get(category)
            ent_id = f"etr_{stable_hash('benchling', 'entry', order.id, length=12)}"
            note_text = (
                f"Accession {order.accession_number} ({order.specimen_type}, {order.volume_ml} mL) "
                f"logged for patient {order.patient_id} on "
                f"{inst.name if inst else category} (box {box_key} slot {pos})."
            )
            ctx.store["entries"].put(
                {
                    "id": ent_id,
                    "displayId": f"EXP{world.anchor.year % 100:02d}{idx:05d}",
                    "name": f"Lab Run — {order.accession_number} ({category})",
                    "folderId": folder_id,
                    "projectId": project_id,
                    "authors": [creator],
                    "days": [
                        {
                            "date": order.ordered_at.date().isoformat(),
                            "notes": [
                                {
                                    "id": f"nt_{stable_hash('benchling', 'note', order.id, length=10)}",
                                    "type": "text",
                                    "text": note_text,
                                }
                            ],
                        }
                    ],
                    "fields": {
                        "order_id": make_field(order.id),
                        "accession_number": make_field(order.accession_number),
                        "patient_mrn": make_field(order.patient_id),
                        "entity_id": make_field(eid),
                        "instrument_id": make_field(inst.id if inst else ""),
                        "instrument_name": make_field(inst.name if inst else ""),
                    },
                    "reviewRecord": {
                        "status": "ACCEPTED" if order.status in ("final", "amended") else "IN_PROGRESS"
                    },
                    "archiveRecord": None,
                    "creator": creator,
                    "createdAt": created_iso,
                    "modifiedAt": modified_iso,
                    "webURL": f"{tenant_host}/entries/{ent_id}",
                }
            )

    # Seed restricted entity & entry inside Admin QC & Regulatory project for RBAC tests
    admin_entity_id = f"bfi_{stable_hash('benchling', 'entity', 'admin_qc_01', length=12)}"
    default_es = next(iter(entity_schema_by_cat.values()))
    ctx.store["custom_entities"].put(
        {
            "id": admin_entity_id,
            "name": "ADMIN-QC-REFERENCE-001",
            "entityRegistryId": "QC-ADMIN-0001",
            "folderId": admin_folder_id,
            "projectId": admin_project_id,
            "schema": {"id": default_es["id"], "name": default_es["name"]},
            "aliases": ["QC-ADMIN-0001"],
            "fields": {
                "accession_number": make_field("QC-ADMIN-0001"),
                "patient_mrn": make_field(primary_admin.id),
                "specimen_type": make_field("QC Calibration Standard"),
            },
            "customFields": {},
            "archiveRecord": None,
            "creator": user_summary(primary_admin),
            "authorIds": [primary_admin.id],
            "createdAt": anchor_iso,
            "modifiedAt": anchor_iso,
            "webURL": f"{tenant_host}/entities/{admin_entity_id}",
        }
    )
    admin_entry_id = f"etr_{stable_hash('benchling', 'entry', 'admin_qc_01', length=12)}"
    ctx.store["entries"].put(
        {
            "id": admin_entry_id,
            "displayId": f"EXP{world.anchor.year % 100:02d}99001",
            "name": "Restricted Regulatory QC Audit Log",
            "folderId": admin_folder_id,
            "projectId": admin_project_id,
            "authors": [user_summary(primary_admin)],
            "days": [
                {
                    "date": world.anchor.date().isoformat(),
                    "notes": [
                        {
                            "id": f"nt_{stable_hash('benchling', 'note', 'admin_qc_01', length=10)}",
                            "type": "text",
                            "text": "Restricted CAP/CLIA quality control audit record.",
                        }
                    ],
                }
            ],
            "fields": {"accession_number": make_field("QC-ADMIN-0001")},
            "reviewRecord": {"status": "ACCEPTED"},
            "archiveRecord": None,
            "creator": user_summary(primary_admin),
            "createdAt": anchor_iso,
            "modifiedAt": anchor_iso,
            "webURL": f"{tenant_host}/entries/{admin_entry_id}",
        }
    )

    # ------------------------------------------------------------------
    # 4. DNA Sequences (seeded in Toronto & New York Molecular folders)
    # ------------------------------------------------------------------
    office_ids = list(project_by_office.keys())
    for seq_idx, (seed_key, name, reg_id, bases_raw, is_circular) in enumerate(SEED_DNA_SEQUENCES):
        office_id = office_ids[seq_idx % len(office_ids)]
        folder_id = dna_folder_by_office[office_id]
        project_id = project_by_office[office_id]
        bases, length, gc_pct, annotations = validate_and_analyze_dna(bases_raw)
        seq_id = f"seq_{stable_hash('benchling', 'dna', seed_key, length=12)}"
        ctx.store["dna_sequences"].put(
            {
                "id": seq_id,
                "name": name,
                "bases": bases,
                "length": length,
                "gcContent": gc_pct,
                "isCircular": is_circular,
                "entityRegistryId": reg_id,
                "folderId": folder_id,
                "projectId": project_id,
                "schema": None,
                "annotations": annotations,
                "aliases": [reg_id],
                "fields": {},
                "customFields": {},
                "archiveRecord": None,
                "creator": user_summary(primary_admin),
                "authorIds": [primary_admin.id],
                "createdAt": anchor_iso,
                "modifiedAt": anchor_iso,
                "webURL": f"{tenant_host}/dna-sequences/{seq_id}",
            }
        )

    # ------------------------------------------------------------------
    # 5. Assay Results (seeded 1-to-1 from ctx.world.lab_results)
    # ------------------------------------------------------------------
    for res in world.lab_results:
        order = order_by_id.get(res.order_id)
        entity = entity_by_order.get(res.order_id)
        office_id = (
            order.facility_office_id
            if order and order.facility_office_id in project_by_office
            else default_office_id
        )
        project_id = project_by_office[office_id]
        a_schema = assay_schema_by_panel.get(res.panel_code) or next(iter(assay_schema_by_panel.values()))
        inst = inst_by_id.get(res.instrument_id)
        creator = _person_summary(
            ctx,
            res.verified_by_id or (order.ordering_provider_id if order else None),
            primary_admin,
        )
        arid = f"asr_{stable_hash('benchling', 'assay_result', res.id, length=12)}"
        ctx.store["assay_results"].put(
            {
                "id": arid,
                "schema": {"id": a_schema["id"], "name": a_schema["name"]},
                "projectId": project_id,
                "entityId": entity["id"] if entity else None,
                "fields": {
                    "lab_result_id": make_field(res.id),
                    "order_id": make_field(res.order_id),
                    "accession_number": make_field(order.accession_number if order else ""),
                    "patient_mrn": make_field(res.patient_id),
                    "panel_code": make_field(res.panel_code),
                    "analyte_code": make_field(res.analyte_code),
                    "analyte_name": make_field(res.analyte_name),
                    "value": make_field(res.value, field_type="float"),
                    "unit": make_field(res.unit),
                    "ref_low": make_field(res.ref_low, field_type="float"),
                    "ref_high": make_field(res.ref_high, field_type="float"),
                    "flag": make_field(res.flag),
                    "status": make_field(res.status),
                    "instrument_id": make_field(res.instrument_id),
                    "instrument_name": make_field(inst.name if inst else res.instrument_id),
                },
                "archiveRecord": None,
                "creator": creator,
                "createdAt": isoformat_z(res.measured_at),
                "modifiedAt": isoformat_z(res.verified_at or res.measured_at),
            }
        )

    # ------------------------------------------------------------------
    # 6. Initial Benchling Event API feed records
    # ------------------------------------------------------------------
    for order in world.lab_orders[:5]:
        entity = entity_by_order[order.id]
        record_event(
            ctx,
            "v2.customEntity.created",
            {
                "customEntityId": entity["id"],
                "accessionNumber": order.accession_number,
                "patientMrn": order.patient_id,
                "projectId": entity["projectId"],
            },
            created_at=isoformat_z(order.ordered_at),
        )
