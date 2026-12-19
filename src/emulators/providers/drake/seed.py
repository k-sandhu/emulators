"""Deterministic seeding for the Drake Tax emulator from ``ctx.world``."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.providers.drake import calculator as calc
from emulators.providers.drake import common as c
from emulators.world.model import Client, Person

_US_FALLBACK_ADDR = ("100 Main Street", "Chicago", "IL", "60606")

_SEED_PROFILES: list[dict[str, Any]] = [
    {
        "filing_status": "single",
        "dob": "1986-04-14",
        "wages": Decimal("118500.00"),
        "withheld_rate": Decimal("0.18"),
        "interest": Decimal("420.00"),
        "ord_div": Decimal("0.00"),
        "qual_div": Decimal("0.00"),
        "dependents": [],
        "itemized": None,
        "status": "calculated",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "mfj",
        "dob": "1981-09-22",
        "spouse_first": "Jordan",
        "wages": Decimal("164000.00"),
        "wages_2": Decimal("82500.00"),
        "withheld_rate": Decimal("0.19"),
        "interest": Decimal("1850.00"),
        "ord_div": Decimal("2400.00"),
        "qual_div": Decimal("1900.00"),
        "dependents": [
            ("Maya", "Child", "2014-06-11", True),
            ("Liam", "Child", "2017-03-04", True),
        ],
        "itemized": {
            "state_local_taxes": "14200.00",
            "mortgage_interest": "18400.00",
            "charitable_contributions": "5600.00",
            "medical_deductible": "0.00",
        },
        "status": "review_ready",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "hoh",
        "dob": "",  # Deliberate blocking diagnostic (EF-0103) for workflow testing
        "wages": Decimal("94200.00"),
        "withheld_rate": Decimal("0.15"),
        "interest": Decimal("310.00"),
        "ord_div": Decimal("450.00"),
        "qual_div": Decimal("300.00"),
        "dependents": [("Chloe", "Child", "2016-11-19", True)],
        "itemized": None,
        "status": "in_progress",
        "dirty": False,
        "missing_dob": True,
    },
    {
        "filing_status": "single",
        "dob": "1990-02-08",
        "wages": Decimal("87400.00"),
        "withheld_rate": Decimal("0.16"),
        "interest": Decimal("960.00"),
        "ord_div": Decimal("1150.00"),
        "qual_div": Decimal("900.00"),
        "dependents": [],
        "itemized": None,
        "status": "calculated",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "mfj",
        "dob": "1978-07-30",
        "spouse_first": "Morgan",
        "wages": Decimal("142000.00"),
        "wages_2": Decimal("68000.00"),
        "withheld_rate": Decimal("0.14"),
        "interest": Decimal("1240.00"),
        "ord_div": Decimal("880.00"),
        "qual_div": Decimal("620.00"),
        "dependents": [("Noah", "Child", "2013-08-25", True)],
        "itemized": None,
        "status": "in_progress",
        "dirty": True,  # Needs recalculation
        "missing_dob": False,
    },
    {
        "filing_status": "single",
        "dob": "1993-12-03",
        "wages": Decimal("72600.00"),
        "withheld_rate": Decimal("0.17"),
        "interest": Decimal("195.00"),
        "ord_div": Decimal("0.00"),
        "qual_div": Decimal("0.00"),
        "dependents": [],
        "itemized": None,
        "status": "calculated",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "mfs",
        "dob": "1984-05-17",
        "spouse_first": "Alex",
        "wages": Decimal("108900.00"),
        "withheld_rate": Decimal("0.19"),
        "interest": Decimal("510.00"),
        "ord_div": Decimal("0.00"),
        "qual_div": Decimal("0.00"),
        "dependents": [],
        "itemized": None,
        "status": "in_progress",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "mfj",
        "dob": "1975-10-12",
        "spouse_first": "Taylor",
        "wages": Decimal("198500.00"),
        "wages_2": Decimal("54000.00"),
        "withheld_rate": Decimal("0.20"),
        "interest": Decimal("2400.00"),
        "ord_div": Decimal("3800.00"),
        "qual_div": Decimal("3100.00"),
        "dependents": [("Ava", "Child", "2015-01-29", True)],
        "itemized": {
            "state_local_taxes": "12500.00",
            "mortgage_interest": "19200.00",
            "charitable_contributions": "4800.00",
            "medical_deductible": "0.00",
        },
        "status": "review_ready",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "hoh",
        "dob": "1988-08-19",
        "wages": Decimal("112000.00"),
        "withheld_rate": Decimal("0.17"),
        "interest": Decimal("640.00"),
        "ord_div": Decimal("720.00"),
        "qual_div": Decimal("500.00"),
        "dependents": [("Ethan", "Child", "2018-04-07", True)],
        "itemized": None,
        "status": "calculated",
        "dirty": False,
        "missing_dob": False,
    },
    {
        "filing_status": "single",
        "dob": "1982-01-27",
        "wages": Decimal("156000.00"),
        "withheld_rate": Decimal("0.15"),
        "interest": Decimal("3100.00"),
        "ord_div": Decimal("4200.00"),
        "qual_div": Decimal("3500.00"),
        "dependents": [],
        "itemized": None,
        "status": "in_progress",
        "dirty": False,
        "missing_dob": False,
    },
]


def _synthetic_ssn(seed_key: str) -> str:
    """Generate a deterministic fictional SSN in the 900-XX-XXXX test range."""
    digits = str(int(stable_hash("drake-ssn", seed_key, length=10), 16)).zfill(10)
    return f"900-{digits[0:2]}-{digits[2:6]}"


def _synthetic_ein(seed_key: str) -> str:
    """Generate a deterministic fictional EIN in the 00-XXXXXXX test range."""
    digits = str(int(stable_hash("drake-ein", seed_key, length=10), 16)).zfill(10)
    return f"00-{digits[0:7]}"


def _make_w2(
    w2_id: str,
    employer_name: str,
    employer_ein: str,
    street: str,
    city: str,
    state: str,
    zip_code: str,
    wages: Decimal,
    withheld_rate: Decimal,
) -> dict[str, Any]:
    fed_withheld = (wages * withheld_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ss_wages = min(wages, calc.SS_WAGE_CAP).quantize(Decimal("0.01"))
    ss_tax = (ss_wages * calc.SS_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    med_tax = (wages * Decimal("0.0145")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    state_tax = (wages * Decimal("0.045")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "id": w2_id,
        "employer_ein": employer_ein,
        "employer_name": employer_name,
        "employer_street": street,
        "employer_city": city,
        "employer_state": state,
        "employer_zip": zip_code,
        "box1_wages": c.money_str(wages),
        "box2_federal_withheld": c.money_str(fed_withheld),
        "box3_ss_wages": c.money_str(ss_wages),
        "box4_ss_tax": c.money_str(ss_tax),
        "box5_medicare_wages": c.money_str(wages),
        "box6_medicare_tax": c.money_str(med_tax),
        "box12_code": "D",
        "box12_amount": "6500.00",
        "box15_state": state,
        "box16_state_wages": c.money_str(wages),
        "box17_state_tax": c.money_str(state_tax),
    }


def _select_taxpayers(ctx: ProviderContext, count: int) -> list[tuple[Person, Client | None]]:
    """Select deterministic synthetic US client contacts (with fallback for custom worlds)."""
    chosen: list[tuple[Person, Client | None]] = []
    us_clients = [cl for cl in ctx.world.clients if cl.address.country_code == "US" and cl.status == "Active"]
    other_clients = [cl for cl in ctx.world.clients if cl not in us_clients]
    for client in [*us_clients, *other_clients]:
        if len(chosen) >= count:
            break
        try:
            contact = ctx.world.person(client.primary_contact_id)
        except KeyError:
            continue
        chosen.append((contact, client))
    if len(chosen) < count:
        for person in ctx.world.external_people:
            if len(chosen) >= count:
                break
            if all(p.id != person.id for p, _ in chosen):
                chosen.append((person, None))
    return chosen


def seed_drake(ctx: ProviderContext) -> None:
    """Seed preparer directory and deterministic Individual 1040 returns from ``ctx.world``."""
    tax_year = c.default_tax_year(ctx)
    now_iso = ctx.world.anchor.isoformat()

    # 1. Seed preparers directory (all active employees with Drake role metadata)
    preparers_coll = ctx.store.collection("preparers")
    tax_associates: list[Person] = []
    tax_managers: list[Person] = []

    for emp in ctx.world.active_employees:
        actor = c.actor_for_person(ctx, emp)
        ptin = f"P{str(int(stable_hash('drake-ptin', emp.id, length=8), 16)).zfill(8)[:8]}"
        preparers_coll.put(
            {
                "id": emp.id,
                "display_name": emp.display_name,
                "email": emp.email,
                "username": emp.username,
                "job_title": emp.job_title,
                "department": actor.department,
                "role": actor.role,
                "ptin": ptin if actor.can_access_practice else None,
            }
        )
        if actor.role == "tax_preparer":
            tax_associates.append(emp)
        elif actor.role == "tax_admin" and (emp.department_id or "").lower() == "tax":
            tax_managers.append(emp)

    first_emp = c.first_synthetic_employee(ctx)
    reviewer = tax_managers[0] if tax_managers else first_emp
    reviewer_id = reviewer.id if reviewer else "p001"
    reviewer_name = reviewer.display_name if reviewer else "Practice Reviewer"

    # Assignment pool: distribute across tax associates + tax manager so delegated ACL is rich
    assignment_pool: list[Person] = [*tax_associates, *tax_managers]
    if not assignment_pool and first_emp is not None:
        assignment_pool = [first_emp]

    # 2. Seed Individual 1040 returns
    returns_coll = ctx.store.collection("returns")
    taxpayers = _select_taxpayers(ctx, len(_SEED_PROFILES))

    for idx, (person, client) in enumerate(taxpayers, start=1):
        profile = _SEED_PROFILES[(idx - 1) % len(_SEED_PROFILES)]
        return_id = f"DRK-{tax_year}-{idx:03d}"

        if idx <= 3 and len(tax_associates) >= 1:
            preparer = tax_associates[0]
        elif idx <= 5 and len(tax_associates) >= 2:
            preparer = tax_associates[1]
        elif idx <= 7 and len(tax_associates) >= 3:
            preparer = tax_associates[2]
        elif idx <= 9 and len(tax_associates) >= 4:
            preparer = tax_associates[3]
        else:
            preparer = assignment_pool[(idx - 1) % len(assignment_pool)] if assignment_pool else None

        preparer_id = preparer.id if preparer else reviewer_id
        preparer_name = preparer.display_name if preparer else reviewer_name

        if client and client.address.country_code == "US":
            street = client.address.street
            city = client.address.city
            state = client.address.state
            zip_code = client.address.postal_code
            emp_name = client.legal_name
        else:
            street, city, state, zip_code = _US_FALLBACK_ADDR
            emp_name = client.legal_name if client else f"{ctx.world.org.name} Client Payroll"

        filing_status = profile["filing_status"]
        spouse_first = profile.get("spouse_first", "")
        spouse_last = person.last_name if spouse_first else ""
        spouse_ssn = _synthetic_ssn(f"{person.id}-spouse") if spouse_first else ""

        screen_1 = {
            "first_name": person.first_name,
            "middle_initial": "",
            "last_name": person.last_name,
            "ssn": _synthetic_ssn(person.id),
            "date_of_birth": "" if profile["missing_dob"] else profile["dob"],
            "occupation": person.job_title or "Executive",
            "filing_status": filing_status,
            "spouse_first_name": spouse_first,
            "spouse_last_name": spouse_last,
            "spouse_ssn": spouse_ssn,
            "street": street,
            "city": city,
            "state": state,
            "zip_code": zip_code,
            "email": person.email,
            "phone": person.phone_business or "555-0140",
            "notes": f"Seeded from {client.name if client else ctx.world.org.name} engagement.",
        }

        screen_2: list[dict[str, Any]] = []
        for dep_idx, (d_first, d_rel, d_dob, ctc) in enumerate(profile["dependents"], start=1):
            screen_2.append(
                {
                    "id": f"dep-{idx:03d}-{dep_idx}",
                    "first_name": d_first,
                    "last_name": person.last_name,
                    "ssn": _synthetic_ssn(f"{person.id}-dep-{dep_idx}"),
                    "relationship": d_rel,
                    "date_of_birth": d_dob,
                    "months_in_home": 12,
                    "child_tax_credit_eligible": ctc,
                }
            )

        w2_list = [
            _make_w2(
                w2_id=f"w2-{idx:03d}-1",
                employer_name=emp_name,
                employer_ein=_synthetic_ein(client.id if client else person.id),
                street=street,
                city=city,
                state=state,
                zip_code=zip_code,
                wages=profile["wages"],
                withheld_rate=profile["withheld_rate"],
            )
        ]
        if "wages_2" in profile:
            w2_list.append(
                _make_w2(
                    w2_id=f"w2-{idx:03d}-2",
                    employer_name="Halcyon Regional Partners LLC",
                    employer_ein=_synthetic_ein(f"{person.id}-emp2"),
                    street="233 South Wacker Drive",
                    city="Chicago",
                    state="IL",
                    zip_code="60606",
                    wages=profile["wages_2"],
                    withheld_rate=Decimal("0.16"),
                )
            )

        screen_12 = {
            "taxable_interest": c.money_str(profile["interest"]),
            "ordinary_dividends": c.money_str(profile["ord_div"]),
            "qualified_dividends": c.money_str(profile["qual_div"]),
            "federal_tax_withheld": "0.00",
        }

        itemized = profile["itemized"] or {}
        screen_20 = {
            "deduction_method": "auto",
            "ira_deduction": "0.00",
            "hsa_deduction": "0.00",
            "educator_expenses": "0.00",
            "state_local_taxes": itemized.get("state_local_taxes", "0.00"),
            "mortgage_interest": itemized.get("mortgage_interest", "0.00"),
            "charitable_contributions": itemized.get("charitable_contributions", "0.00"),
            "medical_deductible": itemized.get("medical_deductible", "0.00"),
            "estimated_tax_payments": "0.00",
        }

        record: dict[str, Any] = {
            "id": return_id,
            "tax_year": tax_year,
            "return_type": "1040",
            "world_person_id": person.id,
            "world_client_id": client.id if client else None,
            "assigned_preparer_id": preparer_id,
            "assigned_preparer_name": preparer_name,
            "reviewer_id": reviewer_id,
            "reviewer_name": reviewer_name,
            "shared_with_ids": [],
            "status": profile["status"],
            "dirty": profile["dirty"],
            "version": 1,
            "created_at": now_iso,
            "updated_at": now_iso,
            "calculated_at": None if profile["dirty"] else now_iso,
            "screens": {
                "1": screen_1,
                "2": screen_2,
                "W2": w2_list,
                "12": screen_12,
                "20": screen_20,
            },
            "calculation": None,
            "diagnostics": [],
            "review": {
                "ready": profile["status"] == "review_ready",
                "marked_by_id": reviewer_id if profile["status"] == "review_ready" else None,
                "marked_by_name": reviewer_name if profile["status"] == "review_ready" else None,
                "marked_at": now_iso if profile["status"] == "review_ready" else None,
                "notes": (
                    "Verified W-2 totals and diagnostics in local simulation."
                    if profile["status"] == "review_ready"
                    else ""
                ),
            },
            "audit_log": [
                {
                    "timestamp": now_iso,
                    "actor_id": preparer_id,
                    "actor_name": preparer_name,
                    "action": "return.seeded",
                    "summary": f"Initialized simulated {tax_year} Form 1040 for {person.display_name}.",
                }
            ],
        }

        calculation = calc.compute_calculation(record)
        record["calculation"] = calculation
        record["diagnostics"] = calc.evaluate_diagnostics(record, calculation)
        returns_coll.put(record)

    seqs = ctx.store.meta.setdefault("return_seq_by_year", {})
    seqs[str(tax_year)] = max(int(seqs.get(str(tax_year), 0)), len(taxpayers))
