"""Deterministic operational organizational data for lab, warehouse, fleet, and storage emulators.

Why this exists: Halcyon Advisory Group's base :class:`~emulators.world.model.World` covers
people, offices, clients, vendors, documents, meetings, mail, accounting, CRM, and messaging.
This module extends the shared world with canonical operational records using independent
``random.Random(f"{seed}/ops_*")`` streams so existing world data never shifts by a byte, while
multiple emulators in each domain (e.g. ``lis`` + ``benchling``, ``shipbob`` + ``cin7``,
``onfleet`` + ``samsara`` + ``project44``, ``filesystem`` + ``sftp`` + ``s3``) project the exact
same underlying entities and can be cross-reconciled in end-to-end tests.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from emulators.core.ids import stable_hash
from emulators.world.model import Address

if TYPE_CHECKING:
    from emulators.world.model import Client, Office, Person, Vendor


# ---------------------------------------------------------------------------
# 1. Clinical & Laboratory Operations (LIS / Benchling / EHR reconciliation)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LabAnalyteSpec:
    code: str  # LOINC code
    name: str
    unit: str
    ref_low: float
    ref_high: float
    crit_low: float | None
    crit_high: float | None
    decimals: int = 1


@dataclass(frozen=True, slots=True)
class LabPanelSpec:
    code: str  # LOINC panel code
    name: str
    category: str
    specimen_type: str
    container: str
    sla_minutes: int
    analytes: tuple[LabAnalyteSpec, ...]


@dataclass(frozen=True, slots=True)
class LabInstrument:
    id: str
    name: str
    model: str
    manufacturer: str
    department: str
    office_id: str
    serial_number: str
    status: Literal["online", "maintenance", "offline"]


@dataclass(frozen=True, slots=True)
class LabOrder:
    id: str
    accession_number: str
    patient_id: str  # matches Person.id (MRN in epic/cerner/healthcare)
    ordering_provider_id: str
    facility_office_id: str
    referring_client_id: str
    panel_codes: tuple[str, ...]
    priority: Literal["routine", "asap", "stat"]
    status: Literal["ordered", "collected", "in_lab", "preliminary", "final", "amended", "cancelled"]
    icd10_code: str
    fasting: bool
    ordered_at: datetime
    collected_at: datetime | None
    received_at: datetime | None
    verified_at: datetime | None
    specimen_type: str
    container: str
    volume_ml: float
    condition: Literal["acceptable", "hemolyzed", "lipemic", "qns", "clotted"]
    storage_rack: str
    storage_box: str
    storage_slot: str


@dataclass(frozen=True, slots=True)
class LabResult:
    id: str
    order_id: str
    patient_id: str
    panel_code: str
    analyte_code: str
    analyte_name: str
    value: float
    unit: str
    ref_low: float
    ref_high: float
    crit_low: float | None
    crit_high: float | None
    flag: Literal["N", "L", "H", "LL", "HH"]
    status: Literal["entered", "preliminary", "final", "amended"]
    instrument_id: str
    measured_at: datetime
    verified_at: datetime | None
    verified_by_id: str | None


# ---------------------------------------------------------------------------
# 2. Warehouse & Inventory Operations (ShipBob / Cin7 / WMS reconciliation)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Warehouse:
    id: str
    code: str
    name: str
    office_id: str
    address: Address
    timezone: str
    latitude: float
    longitude: float
    zones: tuple[str, ...]
    active: bool = True


@dataclass(frozen=True, slots=True)
class InventorySku:
    id: str
    sku: str
    name: str
    category: str
    barcode: str
    upc: str
    unit_cost: float
    unit_price: float
    weight_oz: float
    length_in: float
    width_in: float
    height_in: float
    track_lots: bool
    track_expiry: bool
    vendor_id: str
    reorder_point: int


@dataclass(frozen=True, slots=True)
class StockPosition:
    id: str
    warehouse_id: str
    sku_id: str
    sku: str
    bin_code: str
    lot_number: str | None
    expiration_date: date | None
    on_hand: int
    committed: int
    awaiting: int
    in_transfer: int

    @property
    def fulfillable(self) -> int:
        return max(0, self.on_hand - self.committed)


@dataclass(frozen=True, slots=True)
class WarehouseReceiptLine:
    sku_id: str
    sku: str
    expected_qty: int
    received_qty: int
    lot_number: str | None
    expiration_date: date | None


@dataclass(frozen=True, slots=True)
class WarehouseReceipt:
    id: str
    po_number: str
    warehouse_id: str
    vendor_id: str
    status: Literal["Awaiting", "Arrived", "Processing", "Completed", "Cancelled"]
    expected_arrival: datetime
    arrived_at: datetime | None
    completed_at: datetime | None
    lines: tuple[WarehouseReceiptLine, ...]


@dataclass(frozen=True, slots=True)
class FulfillmentOrderLine:
    sku_id: str
    sku: str
    quantity: int
    unit_price: float


@dataclass(frozen=True, slots=True)
class FulfillmentOrder:
    id: str
    reference_id: str
    order_number: str
    client_id: str
    contact_id: str
    warehouse_id: str
    status: Literal["Processing", "Completed", "Cancelled", "Exception", "OnHold"]
    shipping_method: Literal["Standard", "Expedited", "Overnight", "FreightLTL"]
    carrier: str
    tracking_number: str
    created_at: datetime
    shipped_at: datetime | None
    delivered_at: datetime | None
    destination: Address
    lines: tuple[FulfillmentOrderLine, ...]


# ---------------------------------------------------------------------------
# 3. Logistics, Fleet & Dispatch Operations (Onfleet / Samsara / Project44)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FleetDepot:
    id: str
    name: str
    office_id: str
    warehouse_id: str
    address: Address
    latitude: float
    longitude: float
    timezone: str


@dataclass(frozen=True, slots=True)
class FleetVehicle:
    id: str
    vin: str
    license_plate: str
    name: str
    make: str
    model: str
    year: int
    vehicle_type: Literal["CAR", "TRUCK", "VAN", "MOTORCYCLE", "BICYCLE"]
    depot_id: str
    capacity_units: int
    fuel_level_pct: int
    odometer_km: int
    status: Literal["active", "idle", "maintenance"]


@dataclass(frozen=True, slots=True)
class FleetDriver:
    id: str
    person_id: str
    depot_id: str
    vehicle_id: str
    license_number: str
    on_duty: bool
    latitude: float
    longitude: float
    hos_driving_remaining_min: int
    hos_shift_remaining_min: int


@dataclass(frozen=True, slots=True)
class DispatchStop:
    id: str
    job_number: str
    fulfillment_order_id: str | None
    client_id: str
    recipient_id: str
    depot_id: str
    driver_id: str | None
    vehicle_id: str | None
    stop_type: Literal["pickup", "dropoff"]
    state: Literal["unassigned", "assigned", "active", "completed"]
    priority: Literal["standard", "rush", "scheduled"]
    address: Address
    latitude: float
    longitude: float
    window_start: datetime
    window_end: datetime
    quantity: int
    service_minutes: int
    tracking_code: str
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class RoutePlanRecord:
    id: str
    name: str
    depot_id: str
    driver_id: str
    vehicle_id: str
    state: Literal["pending", "in_progress", "completed"]
    start_time: datetime
    end_time: datetime
    stop_ids: tuple[str, ...]
    total_distance_km: float
    total_duration_min: int


# ---------------------------------------------------------------------------
# 4. Storage Mounts, SFTP Partners & Object Buckets (Filesystem / SFTP / S3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StorageMountSpec:
    id: str
    target: str
    source: str
    fstype: Literal["memfs", "tmpfs", "worldfs", "bind", "overlay"]
    readonly: bool
    quota_bytes: int | None
    quota_inodes: int | None
    description: str


@dataclass(frozen=True, slots=True)
class SftpPartnerAccount:
    id: str
    username: str
    display_name: str
    client_id: str | None
    person_id: str | None
    home_dir: str
    permissions: tuple[str, ...]
    readonly: bool
    virtual_folders: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ObjectBucketSpec:
    id: str
    name: str
    region: str
    versioned: bool
    owner_id: str
    purpose: str


# ---------------------------------------------------------------------------
# Static catalogs & deterministic generator
# ---------------------------------------------------------------------------

OFFICE_COORDS: dict[str, tuple[float, float]] = {
    # (latitude, longitude)
    "toronto": (43.6532, -79.3832),
    "new_york": (40.7128, -74.0060),
    "chicago": (41.8781, -87.6298),
    "london": (51.5074, -0.1278),
}

LAB_PANELS: tuple[LabPanelSpec, ...] = (
    LabPanelSpec(
        code="58410-2",
        name="Complete Blood Count (CBC)",
        category="Hematology",
        specimen_type="Whole Blood",
        container="EDTA Lavender Top",
        sla_minutes=60,
        analytes=(
            LabAnalyteSpec("6690-2", "WBC", "10^3/uL", 4.5, 11.0, 2.0, 30.0, 1),
            LabAnalyteSpec("789-8", "RBC", "10^6/uL", 4.2, 5.9, 2.5, 7.5, 2),
            LabAnalyteSpec("718-7", "Hemoglobin", "g/dL", 12.5, 17.0, 7.0, 20.0, 1),
            LabAnalyteSpec("4544-3", "Hematocrit", "%", 36.0, 50.0, 21.0, 60.0, 1),
            LabAnalyteSpec("777-3", "Platelets", "10^3/uL", 150.0, 400.0, 50.0, 900.0, 0),
        ),
    ),
    LabPanelSpec(
        code="24323-8",
        name="Comprehensive Metabolic Panel (CMP)",
        category="Chemistry",
        specimen_type="Serum",
        container="SST Gold Top",
        sla_minutes=90,
        analytes=(
            LabAnalyteSpec("2951-2", "Sodium", "mmol/L", 136.0, 145.0, 120.0, 160.0, 0),
            LabAnalyteSpec("2823-3", "Potassium", "mmol/L", 3.5, 5.1, 2.8, 6.2, 1),
            LabAnalyteSpec("2345-7", "Glucose", "mg/dL", 70.0, 99.0, 45.0, 450.0, 0),
            LabAnalyteSpec("2160-0", "Creatinine", "mg/dL", 0.6, 1.3, 0.2, 6.0, 2),
            LabAnalyteSpec("1742-6", "ALT", "U/L", 7.0, 56.0, None, 500.0, 0),
            LabAnalyteSpec("1920-8", "AST", "U/L", 10.0, 40.0, None, 500.0, 0),
        ),
    ),
    LabPanelSpec(
        code="57698-3",
        name="Lipid Panel",
        category="Chemistry",
        specimen_type="Serum",
        container="SST Gold Top",
        sla_minutes=120,
        analytes=(
            LabAnalyteSpec("2093-3", "Total Cholesterol", "mg/dL", 125.0, 200.0, None, 400.0, 0),
            LabAnalyteSpec("2085-9", "HDL Cholesterol", "mg/dL", 40.0, 90.0, None, None, 0),
            LabAnalyteSpec("13457-7", "LDL Cholesterol", "mg/dL", 50.0, 100.0, None, 250.0, 0),
            LabAnalyteSpec("2571-8", "Triglycerides", "mg/dL", 40.0, 150.0, None, 1000.0, 0),
        ),
    ),
    LabPanelSpec(
        code="4548-4",
        name="Hemoglobin A1c",
        category="Chemistry",
        specimen_type="Whole Blood",
        container="EDTA Lavender Top",
        sla_minutes=120,
        analytes=(LabAnalyteSpec("4548-4", "HbA1c", "%", 4.0, 5.6, None, 14.0, 1),),
    ),
    LabPanelSpec(
        code="3016-3",
        name="Thyroid Stimulating Hormone (TSH)",
        category="Immunoassay",
        specimen_type="Serum",
        container="SST Gold Top",
        sla_minutes=120,
        analytes=(LabAnalyteSpec("3016-3", "TSH", "mIU/L", 0.4, 4.0, 0.05, 50.0, 2),),
    ),
    LabPanelSpec(
        code="10839-9",
        name="Troponin I High Sensitivity",
        category="Immunoassay",
        specimen_type="Plasma",
        container="Lithium Heparin Green Top",
        sla_minutes=30,
        analytes=(LabAnalyteSpec("10839-9", "Troponin I", "ng/L", 0.0, 19.0, None, 100.0, 1),),
    ),
)

SKU_CATALOG: tuple[tuple[str, str, str, float, float, float, float, float, float, bool, bool], ...] = (
    # sku, name, category, cost, price, wt_oz, L, W, H, track_lots, track_expiry
    (
        "HAG-KIT-001",
        "Diagnostic Specimen Collection Kit",
        "Lab Supplies",
        12.50,
        29.00,
        14.0,
        8.0,
        6.0,
        3.0,
        True,
        True,
    ),
    (
        "HAG-KIT-002",
        "Cold-Chain Insulated Bio-Mailer",
        "Packaging",
        18.00,
        42.00,
        32.0,
        14.0,
        12.0,
        10.0,
        True,
        False,
    ),
    (
        "HAG-TUB-003",
        "EDTA Vacutainer Tube Pack (100ct)",
        "Lab Supplies",
        24.00,
        55.00,
        28.0,
        10.0,
        6.0,
        5.0,
        True,
        True,
    ),
    (
        "HAG-TUB-004",
        "SST Gold-Top Serum Tube Pack (100ct)",
        "Lab Supplies",
        26.00,
        59.00,
        30.0,
        10.0,
        6.0,
        5.0,
        True,
        True,
    ),
    (
        "HAG-REG-005",
        "Chemistry Analyzer Reagent Cartridge",
        "Reagents",
        95.00,
        210.00,
        48.0,
        9.0,
        7.0,
        6.0,
        True,
        True,
    ),
    (
        "HAG-REG-006",
        "Hematology Diluent 20L Cubitainer",
        "Reagents",
        42.00,
        98.00,
        320.0,
        12.0,
        12.0,
        15.0,
        True,
        True,
    ),
    (
        "HAG-CAL-007",
        "Multi-Analyte QC Control Serum Set",
        "Quality Control",
        65.00,
        145.00,
        12.0,
        6.0,
        4.0,
        3.0,
        True,
        True,
    ),
    (
        "HAG-PPE-008",
        "Nitrile Exam Gloves Box (Case/10)",
        "PPE",
        58.00,
        125.00,
        110.0,
        16.0,
        11.0,
        10.0,
        True,
        False,
    ),
    (
        "HAG-LBL-009",
        "Cryo Barcode Thermal Labels (Roll/2000)",
        "Consumables",
        19.00,
        44.00,
        16.0,
        5.0,
        5.0,
        4.0,
        False,
        False,
    ),
    (
        "HAG-SCN-010",
        "Rugged 2D Barcode Hand Scanner",
        "Hardware",
        145.00,
        320.00,
        24.0,
        9.0,
        5.0,
        4.0,
        False,
        False,
    ),
    (
        "HAG-LOG-011",
        "Bluetooth Cold-Chain Temp Logger",
        "Hardware",
        38.00,
        89.00,
        6.0,
        4.0,
        3.0,
        1.5,
        False,
        False,
    ),
    (
        "HAG-PLT-012",
        "48x40 Heat-Treated Export Pallet",
        "Packaging",
        22.00,
        48.00,
        640.0,
        48.0,
        40.0,
        6.0,
        False,
        False,
    ),
    (
        "HAG-BOX-013",
        "Corrugated Shipping Carton 18x14x12 (25ct)",
        "Packaging",
        34.00,
        74.00,
        240.0,
        32.0,
        24.0,
        6.0,
        False,
        False,
    ),
    (
        "HAG-ICE-014",
        "Phase-Change 2-8C Gel Pack (Case/24)",
        "Packaging",
        28.00,
        64.00,
        288.0,
        15.0,
        12.0,
        9.0,
        True,
        False,
    ),
    (
        "HAG-PIP-015",
        "Filtered Pipette Tips 200uL (10 Racks)",
        "Lab Supplies",
        44.00,
        99.00,
        36.0,
        11.0,
        8.0,
        6.0,
        True,
        True,
    ),
    (
        "HAG-VLT-016",
        "RFID Asset Tracking Tag Pack (500ct)",
        "Hardware",
        72.00,
        165.00,
        18.0,
        7.0,
        5.0,
        3.0,
        False,
        False,
    ),
    (
        "HAG-PRT-017",
        "Industrial Thermal Label Printer",
        "Hardware",
        310.00,
        695.00,
        192.0,
        15.0,
        12.0,
        11.0,
        False,
        False,
    ),
    (
        "HAG-DOC-018",
        "Tamper-Evident Security Pouch (100ct)",
        "Packaging",
        16.00,
        39.00,
        22.0,
        12.0,
        9.0,
        2.0,
        False,
        False,
    ),
    (
        "HAG-SWB-019",
        "Sterile Transport Swab Kit (250ct)",
        "Lab Supplies",
        39.00,
        88.00,
        40.0,
        12.0,
        8.0,
        6.0,
        True,
        True,
    ),
    (
        "HAG-SLD-020",
        "Frosted Microscope Slides (10 Boxes)",
        "Lab Supplies",
        21.00,
        49.00,
        52.0,
        9.0,
        7.0,
        4.0,
        False,
        False,
    ),
    (
        "HAG-RACK-021",
        "96-Well Cryo Storage Rack (Aluminum)",
        "Lab Supplies",
        54.00,
        118.00,
        44.0,
        10.0,
        6.0,
        6.0,
        False,
        False,
    ),
    (
        "HAG-BTL-022",
        "Sterile Urine Collection Cup (100ct)",
        "Lab Supplies",
        29.00,
        65.00,
        46.0,
        14.0,
        11.0,
        9.0,
        True,
        True,
    ),
    (
        "HAG-SNS-023",
        "Cellular GPS Trailer Beacon",
        "Hardware",
        84.00,
        189.00,
        14.0,
        6.0,
        4.0,
        2.0,
        False,
        False,
    ),
    (
        "HAG-KIT-024",
        "Enterprise Audit Fieldwork Kit",
        "Services",
        45.00,
        110.00,
        42.0,
        14.0,
        10.0,
        4.0,
        False,
        False,
    ),
)

VEHICLE_MODELS: tuple[tuple[str, str, Literal["CAR", "TRUCK", "VAN", "MOTORCYCLE", "BICYCLE"], int], ...] = (
    ("Ford", "E-Transit Cargo", "VAN", 40),
    ("Mercedes-Benz", "Sprinter 2500", "VAN", 50),
    ("Freightliner", "M2 106 Box Truck", "TRUCK", 120),
    ("Toyota", "Prius Courier", "CAR", 15),
    ("Rivian", "EDV 700", "VAN", 55),
    ("Volvo", "VNR Electric", "TRUCK", 150),
)


def _flag_for(val: float, spec: LabAnalyteSpec) -> Literal["N", "L", "H", "LL", "HH"]:
    if spec.crit_low is not None and val <= spec.crit_low:
        return "LL"
    if spec.crit_high is not None and val >= spec.crit_high:
        return "HH"
    if val < spec.ref_low:
        return "L"
    if val > spec.ref_high:
        return "H"
    return "N"


def build_operations(
    *,
    seed: str,
    anchor: datetime,
    offices: list[Office],
    employees: list[Person],
    clients: list[Client],
    vendors: list[Vendor],
) -> dict[str, list[object]]:
    """Generate deterministic operational data across lab, warehouse, fleet, and storage domains."""
    active_employees = [p for p in employees if p.active]
    active_clients = [c for c in clients if c.status == "Active"] or clients

    # --- 1. Lab Instruments, Orders & Results ------------------------------------
    lab_rng = random.Random(f"{seed}/ops_lab")
    instruments = [
        LabInstrument(
            id="inst-hem-01",
            name="Sysmex XN-1000 Hematology",
            model="XN-1000",
            manufacturer="Sysmex",
            department="Hematology",
            office_id=offices[0].id,
            serial_number="SN-XN1000-4401",
            status="online",
        ),
        LabInstrument(
            id="inst-chem-01",
            name="Roche cobas c503 Chemistry",
            model="cobas c503",
            manufacturer="Roche Diagnostics",
            department="Chemistry",
            office_id=offices[min(1, len(offices) - 1)].id,
            serial_number="SN-COBAS-8821",
            status="online",
        ),
        LabInstrument(
            id="inst-imm-01",
            name="Siemens Atellica IM 1300",
            model="Atellica IM 1300",
            manufacturer="Siemens Healthineers",
            department="Immunoassay",
            office_id=offices[min(2, len(offices) - 1)].id,
            serial_number="SN-ATEL-3190",
            status="online",
        ),
    ]
    inst_by_cat = {
        "Hematology": instruments[0].id,
        "Chemistry": instruments[1].id,
        "Immunoassay": instruments[2].id,
    }
    panel_by_code = {p.code: p for p in LAB_PANELS}
    ordering_docs = [p for p in active_employees if p.is_partner or p.is_admin] or active_employees[:5]
    verifiers = [p for p in active_employees if p.is_admin] or active_employees[:2]
    icd10_codes = ("Z00.00", "E11.9", "E78.5", "I10", "E03.9", "R07.9", "D64.9")
    statuses: tuple[
        Literal["ordered", "collected", "in_lab", "preliminary", "final", "amended", "cancelled"], ...
    ] = (
        "final",
        "final",
        "final",
        "preliminary",
        "in_lab",
        "collected",
        "ordered",
        "amended",
        "cancelled",
    )

    lab_orders: list[LabOrder] = []
    lab_results: list[LabResult] = []
    # Guarantee Maya Chen (p018) and Arjun Mehta (p035) appear early in seeded orders.
    priority_patients = [p for p in active_employees if p.id in ("p018", "p035", "p001")]
    other_patients = [p for p in active_employees if p.id not in {"p018", "p035", "p001"}]
    patient_pool = [*priority_patients, *other_patients[:25]]

    for idx, patient in enumerate(patient_pool, start=1):
        oid = f"lo-{idx:04d}"
        accession = f"ACC-{anchor.year}-{idx:06d}"
        status = "final" if idx <= 3 else statuses[idx % len(statuses)]
        panel = LAB_PANELS[(idx - 1) % len(LAB_PANELS)]
        second_panel = LAB_PANELS[idx % len(LAB_PANELS)] if idx % 3 == 0 else None
        panel_codes = (panel.code, second_panel.code) if second_panel else (panel.code,)
        priority: Literal["routine", "asap", "stat"] = (
            "stat" if panel.code == "10839-9" or idx in (4, 14) else ("asap" if idx % 5 == 0 else "routine")
        )
        ordered_at = anchor - timedelta(days=idx % 14 + 1, hours=lab_rng.randint(1, 10))
        collected_at = None if status in ("ordered", "cancelled") else ordered_at + timedelta(minutes=25)
        received_at = (
            None
            if status in ("ordered", "collected", "cancelled")
            else (collected_at or ordered_at) + timedelta(minutes=40)
        )
        verified_at = (
            None
            if status not in ("final", "amended")
            else (received_at or ordered_at) + timedelta(minutes=panel.sla_minutes)
        )
        office_id = patient.office_id or offices[0].id
        lab_orders.append(
            LabOrder(
                id=oid,
                accession_number=accession,
                patient_id=patient.id,
                ordering_provider_id=ordering_docs[(idx - 1) % len(ordering_docs)].id,
                facility_office_id=office_id,
                referring_client_id=active_clients[(idx - 1) % len(active_clients)].id,
                panel_codes=panel_codes,
                priority=priority,
                status=status,
                icd10_code=icd10_codes[(idx - 1) % len(icd10_codes)],
                fasting=panel.code in ("57698-3", "24323-8"),
                ordered_at=ordered_at,
                collected_at=collected_at,
                received_at=received_at,
                verified_at=verified_at,
                specimen_type=panel.specimen_type,
                container=panel.container,
                volume_ml=round(lab_rng.uniform(2.5, 6.0), 1),
                condition="acceptable",
                storage_rack=f"R{(idx - 1) // 10 + 1:02d}",
                storage_box=f"B{((idx - 1) % 5) + 1:02d}",
                storage_slot=f"{chr(65 + (idx - 1) % 8)}{((idx - 1) % 12) + 1:02d}",
            )
        )
        if status in ("preliminary", "final", "amended"):
            r_status: Literal["entered", "preliminary", "final", "amended"] = status  # type: ignore[assignment]
            for pcode in panel_codes:
                pspec = panel_by_code[pcode]
                for a_idx, analyte in enumerate(pspec.analytes, start=1):
                    # Inject deterministic abnormal & 2 critical values so tests always have rich flags.
                    if idx == 4 and a_idx == 1 and analyte.crit_high is not None:
                        val = round(analyte.crit_high * 1.15, analyte.decimals)
                    elif idx == 12 and a_idx == 2 and analyte.crit_low is not None:
                        val = round(analyte.crit_low * 0.85, analyte.decimals)
                    elif idx % 4 == 0 and a_idx == 1:
                        val = round(analyte.ref_high * 1.18, analyte.decimals)
                    else:
                        span = analyte.ref_high - analyte.ref_low
                        val = round(analyte.ref_low + span * lab_rng.uniform(0.18, 0.82), analyte.decimals)
                    measured_at = (received_at or ordered_at) + timedelta(minutes=20 + a_idx * 3)
                    lab_results.append(
                        LabResult(
                            id=f"lr-{idx:04d}-{pcode}-{a_idx:02d}",
                            order_id=oid,
                            patient_id=patient.id,
                            panel_code=pcode,
                            analyte_code=analyte.code,
                            analyte_name=analyte.name,
                            value=val,
                            unit=analyte.unit,
                            ref_low=analyte.ref_low,
                            ref_high=analyte.ref_high,
                            crit_low=analyte.crit_low,
                            crit_high=analyte.crit_high,
                            flag=_flag_for(val, analyte),
                            status=r_status,
                            instrument_id=inst_by_cat[pspec.category],
                            measured_at=measured_at,
                            verified_at=verified_at,
                            verified_by_id=verifiers[0].id if verified_at else None,
                        )
                    )

    # --- 2. Warehouses, SKUs, Stock, Receipts & Fulfillment Orders ---------------
    wh_rng = random.Random(f"{seed}/ops_warehouse")
    warehouses: list[Warehouse] = []
    for idx, office in enumerate(offices, start=1):
        lat, lng = OFFICE_COORDS.get(office.id, (43.6532, -79.3832))
        warehouses.append(
            Warehouse(
                id=f"wh-{idx:02d}",
                code=f"FC-{office.id[:3].upper()}",
                name=f"{office.name} Fulfillment Center",
                office_id=office.id,
                address=office.address,
                timezone=office.timezone,
                latitude=lat,
                longitude=lng,
                zones=("AMBIENT-A", "COLD-CHAIN-B", "BULK-C", "RECEIVING-D"),
            )
        )

    skus: list[InventorySku] = []
    for idx, row in enumerate(SKU_CATALOG, start=1):
        sku_code, name, cat, cost, price, wt, length, width, height, lots, exp = row
        vendor = vendors[(idx - 1) % len(vendors)]
        skus.append(
            InventorySku(
                id=f"sku-{idx:03d}",
                sku=sku_code,
                name=name,
                category=cat,
                barcode=f"BC{idx:010d}",
                upc=f"049000{idx:06d}",
                unit_cost=cost,
                unit_price=price,
                weight_oz=wt,
                length_in=length,
                width_in=width,
                height_in=height,
                track_lots=lots,
                track_expiry=exp,
                vendor_id=vendor.id,
                reorder_point=25,
            )
        )

    stock_positions: list[StockPosition] = []
    for wh_idx, wh in enumerate(warehouses, start=1):
        for s_idx, sku in enumerate(skus, start=1):
            on_hand = wh_rng.randint(40, 260)
            committed = wh_rng.randint(0, min(20, on_hand // 4))
            awaiting = 50 if (s_idx + wh_idx) % 6 == 0 else 0
            zone = "B" if sku.track_expiry else "A"
            bin_code = f"{zone}-{wh_idx:02d}-{s_idx:02d}"
            lot = f"LOT-{anchor.year}-{wh_idx}{s_idx:03d}" if sku.track_lots else None
            exp_date = (anchor.date() + timedelta(days=180 + s_idx * 12)) if sku.track_expiry else None
            stock_positions.append(
                StockPosition(
                    id=f"stk-{wh.id}-{sku.id}",
                    warehouse_id=wh.id,
                    sku_id=sku.id,
                    sku=sku.sku,
                    bin_code=bin_code,
                    lot_number=lot,
                    expiration_date=exp_date,
                    on_hand=on_hand,
                    committed=committed,
                    awaiting=awaiting,
                    in_transfer=0,
                )
            )

    wro_statuses: tuple[Literal["Awaiting", "Arrived", "Processing", "Completed", "Cancelled"], ...] = (
        "Awaiting",
        "Arrived",
        "Processing",
        "Completed",
        "Completed",
        "Awaiting",
        "Processing",
        "Cancelled",
    )
    warehouse_receipts: list[WarehouseReceipt] = []
    for idx in range(1, 9):
        wh = warehouses[(idx - 1) % len(warehouses)]
        vendor = vendors[(idx - 1) % len(vendors)]
        st = wro_statuses[idx - 1]
        expected = anchor + timedelta(days=idx - 4)
        arrived = expected if st in ("Arrived", "Processing", "Completed") else None
        completed = (expected + timedelta(hours=6)) if st == "Completed" else None
        line_skus = (skus[(idx * 2 - 2) % len(skus)], skus[(idx * 2 - 1) % len(skus)])
        lines = tuple(
            WarehouseReceiptLine(
                sku_id=s.id,
                sku=s.sku,
                expected_qty=50,
                received_qty=50 if st == "Completed" else (25 if st == "Processing" else 0),
                lot_number=f"LOT-WRO-{idx:03d}" if s.track_lots else None,
                expiration_date=(anchor.date() + timedelta(days=270)) if s.track_expiry else None,
            )
            for s in line_skus
        )
        warehouse_receipts.append(
            WarehouseReceipt(
                id=f"wro-{idx:04d}",
                po_number=f"PO-{anchor.year}-{idx:04d}",
                warehouse_id=wh.id,
                vendor_id=vendor.id,
                status=st,
                expected_arrival=expected,
                arrived_at=arrived,
                completed_at=completed,
                lines=lines,
            )
        )

    fo_statuses: tuple[Literal["Processing", "Completed", "Cancelled", "Exception", "OnHold"], ...] = (
        "Processing",
        "Completed",
        "Completed",
        "Processing",
        "Exception",
        "OnHold",
    )
    methods: tuple[Literal["Standard", "Expedited", "Overnight", "FreightLTL"], ...] = (
        "Standard",
        "Expedited",
        "Overnight",
        "FreightLTL",
    )
    carriers = ("UPS", "FedEx", "DHL", "Halcyon Fleet")
    fulfillment_orders: list[FulfillmentOrder] = []
    for idx in range(1, 21):
        client = active_clients[(idx - 1) % len(active_clients)]
        wh = warehouses[(idx - 1) % len(warehouses)]
        st = fo_statuses[(idx - 1) % len(fo_statuses)]
        created = anchor - timedelta(days=idx % 12 + 1, hours=wh_rng.randint(1, 8))
        shipped = (created + timedelta(hours=5)) if st == "Completed" else None
        delivered = (created + timedelta(days=2)) if st == "Completed" and idx % 2 == 0 else None
        s1 = skus[(idx - 1) % len(skus)]
        s2 = skus[(idx + 4) % len(skus)]
        fulfillment_orders.append(
            FulfillmentOrder(
                id=f"fo-{idx:04d}",
                reference_id=f"ORD-{client.id.upper()}-{idx:04d}",
                order_number=f"HAG-{anchor.year}-{1000 + idx}",
                client_id=client.id,
                contact_id=client.primary_contact_id,
                warehouse_id=wh.id,
                status=st,
                shipping_method=methods[(idx - 1) % len(methods)],
                carrier=carriers[(idx - 1) % len(carriers)],
                tracking_number=f"1Z999AA1{idx:010d}",
                created_at=created,
                shipped_at=shipped,
                delivered_at=delivered,
                destination=client.address,
                lines=(
                    FulfillmentOrderLine(s1.id, s1.sku, (idx % 4) + 1, s1.unit_price),
                    FulfillmentOrderLine(s2.id, s2.sku, (idx % 3) + 1, s2.unit_price),
                ),
            )
        )

    # --- 3. Fleet Depots, Vehicles, Drivers, Dispatch Stops & Route Plans --------
    fl_rng = random.Random(f"{seed}/ops_fleet")
    depots = [
        FleetDepot(
            id=f"dep-{idx:02d}",
            name=f"{wh.name.replace(' Fulfillment Center', '')} Dispatch Hub",
            office_id=wh.office_id,
            warehouse_id=wh.id,
            address=wh.address,
            latitude=wh.latitude,
            longitude=wh.longitude,
            timezone=wh.timezone,
        )
        for idx, wh in enumerate(warehouses, start=1)
    ]

    vehicles: list[FleetVehicle] = []
    drivers: list[FleetDriver] = []
    driver_candidates = [p for p in active_employees if not p.is_admin][:12]
    for idx in range(1, 13):
        depot = depots[(idx - 1) % len(depots)]
        make, model, vtype, cap = VEHICLE_MODELS[(idx - 1) % len(VEHICLE_MODELS)]
        vid = f"veh-{idx:03d}"
        vin = f"1HAG{stable_hash('vin', seed, idx, length=13).upper()}"
        vehicles.append(
            FleetVehicle(
                id=vid,
                vin=vin,
                license_plate=f"HAG-{100 + idx}",
                name=f"{depot.office_id[:3].upper()}-{vtype[:3]}-{idx:02d}",
                make=make,
                model=model,
                year=2023 + (idx % 4),
                vehicle_type=vtype,
                depot_id=depot.id,
                capacity_units=cap,
                fuel_level_pct=fl_rng.randint(45, 98),
                odometer_km=fl_rng.randint(12_000, 94_000),
                status="maintenance" if idx == 12 else ("active" if idx <= 9 else "idle"),
            )
        )
        person = driver_candidates[(idx - 1) % len(driver_candidates)]
        drivers.append(
            FleetDriver(
                id=f"drv-{idx:03d}",
                person_id=person.id,
                depot_id=depot.id,
                vehicle_id=vid,
                license_number=f"CDL-{depot.office_id[:2].upper()}-{50000 + idx}",
                on_duty=idx <= 9,
                latitude=round(depot.latitude + fl_rng.uniform(-0.08, 0.08), 6),
                longitude=round(depot.longitude + fl_rng.uniform(-0.08, 0.08), 6),
                hos_driving_remaining_min=fl_rng.randint(180, 620),
                hos_shift_remaining_min=fl_rng.randint(300, 780),
            )
        )

    stop_states: tuple[Literal["unassigned", "assigned", "active", "completed"], ...] = (
        "completed",
        "active",
        "assigned",
        "unassigned",
    )
    dispatch_stops: list[DispatchStop] = []
    for idx in range(1, 25):
        client = active_clients[(idx - 1) % len(active_clients)]
        depot = depots[(idx - 1) % len(depots)]
        state = stop_states[(idx - 1) % len(stop_states)]
        drv = drivers[(idx - 1) % len(drivers)] if state != "unassigned" else None
        fo = fulfillment_orders[idx - 1] if idx <= len(fulfillment_orders) else None
        w_start = anchor + timedelta(hours=8 + (idx % 6))
        w_end = w_start + timedelta(hours=2)
        created = anchor - timedelta(hours=12 - (idx % 8))
        completed = (anchor + timedelta(hours=1 + (idx % 4))) if state == "completed" else None
        dispatch_stops.append(
            DispatchStop(
                id=f"stp-{idx:04d}",
                job_number=f"DSP-{anchor.year}-{idx:04d}",
                fulfillment_order_id=fo.id if fo else None,
                client_id=client.id,
                recipient_id=client.primary_contact_id,
                depot_id=depot.id,
                driver_id=drv.id if drv else None,
                vehicle_id=drv.vehicle_id if drv else None,
                stop_type="pickup" if idx % 6 == 0 else "dropoff",
                state=state,
                priority="rush" if idx % 5 == 0 else "standard",
                address=client.address,
                latitude=round(depot.latitude + fl_rng.uniform(-0.15, 0.15), 6),
                longitude=round(depot.longitude + fl_rng.uniform(-0.15, 0.15), 6),
                window_start=w_start,
                window_end=w_end,
                quantity=(idx % 8) + 1,
                service_minutes=10 + (idx % 3) * 5,
                tracking_code=f"TRK-{stable_hash('dispatch', seed, idx, length=10).upper()}",
                created_at=created,
                completed_at=completed,
            )
        )

    route_plans: list[RoutePlanRecord] = []
    for idx, depot in enumerate(depots, start=1):
        drv = drivers[idx - 1]
        depot_stops = [s.id for s in dispatch_stops if s.depot_id == depot.id and s.state != "unassigned"][:4]
        route_plans.append(
            RoutePlanRecord(
                id=f"rp-{idx:03d}",
                name=f"{depot.name} Morning Run #{idx}",
                depot_id=depot.id,
                driver_id=drv.id,
                vehicle_id=drv.vehicle_id,
                state="in_progress" if idx <= 2 else "pending",
                start_time=anchor + timedelta(hours=8),
                end_time=anchor + timedelta(hours=14),
                stop_ids=tuple(depot_stops),
                total_distance_km=round(18.5 + idx * 7.4, 1),
                total_duration_min=95 + idx * 25,
            )
        )

    # --- 4. Storage Mounts, SFTP Partners & Object Buckets -----------------------
    storage_mounts = [
        StorageMountSpec("mnt-root", "/", "root", "memfs", False, None, None, "Root POSIX filesystem"),
        StorageMountSpec(
            "mnt-tmp",
            "/tmp",
            "tmpfs",
            "tmpfs",
            False,
            10 * 1024 * 1024,
            500,
            "Ephemeral sticky scratch space",
        ),
        StorageMountSpec(
            "mnt-world", "/mnt/world", "world", "worldfs", False, None, None, "Halcyon team spaces"
        ),
        StorageMountSpec(
            "mnt-archive",
            "/mnt/archive",
            "/mnt/world",
            "bind",
            True,
            None,
            None,
            "Read-only compliance archive",
        ),
        StorageMountSpec(
            "mnt-workspace",
            "/mnt/workspace",
            "overlay(workspace-upper:world)",
            "overlay",
            False,
            None,
            None,
            "Copy-on-write working overlay over /mnt/world",
        ),
    ]

    sftp_partners: list[SftpPartnerAccount] = [
        SftpPartnerAccount(
            id="sftp-partner-ro",
            username="partner-ro",
            display_name=f"{active_clients[0].name} Read-Only EDI",
            client_id=active_clients[0].id,
            person_id=active_clients[0].primary_contact_id,
            home_dir="/sftp/partners/partner-ro",
            permissions=("list", "download"),
            readonly=True,
            virtual_folders=("/archive",),
        ),
        SftpPartnerAccount(
            id="sftp-partner-edi",
            username="edi-northwind",
            display_name=f"{active_clients[0].name} EDI Exchange",
            client_id=active_clients[0].id,
            person_id=active_clients[0].primary_contact_id,
            home_dir="/sftp/partners/edi-northwind",
            permissions=("list", "download", "upload", "create_dirs"),
            readonly=False,
            virtual_folders=("/dropzone", "/archive"),
        ),
        SftpPartnerAccount(
            id="sftp-lab-feed",
            username="lab-hl7-feed",
            display_name="Clinical Lab HL7 Drop",
            client_id=active_clients[min(1, len(active_clients) - 1)].id,
            person_id=None,
            home_dir="/sftp/partners/lab-hl7-feed",
            permissions=("list", "download", "upload", "overwrite", "create_dirs"),
            readonly=False,
            virtual_folders=("/shared", "/dropzone"),
        ),
    ]

    object_buckets = [
        ObjectBucketSpec(
            "bkt-docs", "halcyon-documents", "us-east-1", True, "p035", "Enterprise document mirror"
        ),
        ObjectBucketSpec(
            "bkt-lab", "halcyon-lab-reports", "us-east-1", True, "p035", "LIS PDF & HL7 archives"
        ),
        ObjectBucketSpec(
            "bkt-edi", "halcyon-edi-drops", "us-east-1", False, "p035", "WMS & SFTP EDI manifests"
        ),
        ObjectBucketSpec(
            "bkt-pod", "halcyon-logistics-pod", "us-east-1", False, "p035", "Dispatch POD & telemetry"
        ),
        ObjectBucketSpec(
            "bkt-arch", "halcyon-archive", "us-east-1", True, "p001", "Immutable compliance archive"
        ),
    ]

    return {
        "lab_panels": list(LAB_PANELS),
        "lab_instruments": instruments,
        "lab_orders": lab_orders,
        "lab_results": lab_results,
        "warehouses": warehouses,
        "inventory_skus": skus,
        "stock_positions": stock_positions,
        "warehouse_receipts": warehouse_receipts,
        "fulfillment_orders": fulfillment_orders,
        "fleet_depots": depots,
        "fleet_vehicles": vehicles,
        "fleet_drivers": drivers,
        "dispatch_stops": dispatch_stops,
        "route_plans": route_plans,
        "storage_mounts": storage_mounts,
        "sftp_partners": sftp_partners,
        "object_buckets": object_buckets,
    }
