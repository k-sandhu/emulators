"""Deterministic seeding and state helpers for the CCH Axcess Tax emulator."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.providers.cch.auth import Actor
from emulators.providers.cch.tax_engine import (
    TWO_PLACES,
    WORKSHEET_BY_ID,
    q2,
    recompute_return,
)
from emulators.world.model import Client

RETURNS_COLL = "returns"
CLIENTS_COLL = "clients"
AUDIT_COLL = "audit_events"
NOTES_COLL = "review_notes"


def _form_type_for_client(client: Client) -> str:
    legal = client.legal_name.strip()
    if legal.endswith(("PC", "SC")):
        return "1120-S"
    if legal.endswith(("LLC", "LP", "LLP", "Co-op")):
        return "1065"
    return "1120"


def _tax_staff_pools(ctx: ProviderContext) -> tuple[list[str], list[str]]:
    preparers: list[str] = []
    reviewers: list[str] = []
    for person in ctx.world.active_employees:
        if person.department_id != "tax":
            continue
        if person.is_partner or "manager" in person.job_title.lower():
            reviewers.append(person.id)
        else:
            preparers.append(person.id)
    if not preparers:
        preparers = [p.id for p in ctx.world.active_employees[:1]]
    if not reviewers:
        reviewers = [p.id for p in ctx.world.active_employees[:1]]
    return preparers, reviewers


def _pct_of(amount: Decimal, pct: str) -> float:
    return q2((amount * Decimal(pct)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _person_label(ctx: ProviderContext, person_id: str | None) -> str:
    if not person_id:
        return ""
    if person_id.startswith("service:"):
        return "CCH Automation Service"
    for person in ctx.world.people:
        if person.id == person_id:
            return person.display_name
    return person_id


def _build_worksheets(
    ctx: ProviderContext,
    client: Client,
    tax_year: int,
    form_type: str,
    *,
    scale: Decimal,
    ein_override: str | None = None,
    apportionment_override: float | None = None,
    zero_estimates: bool = False,
    nol_scenario: bool = False,
    organizer_missing: bool = False,
    reconciled: bool = True,
    preparer_notes: str = "",
    reviewer_notes: str = "",
) -> dict[str, dict[str, Any]]:
    primary_contact = ctx.world.person(client.primary_contact_id)
    revenue = (Decimal(client.annual_revenue) * scale).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    seed_int = int(stable_hash(ctx.world.seed, client.id, tax_year, length=4), 16)
    jitter = Decimal("0.92") + (Decimal(seed_int % 16) / Decimal("100"))
    gross = (revenue * jitter).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    returns_allow = _pct_of(gross, "0.015")
    cogs = _pct_of(gross, "0.34")
    interest_inc = _pct_of(gross, "0.004")
    dividend_inc = _pct_of(gross, "0.002") if form_type == "1120" else 0.0
    cap_gains = _pct_of(gross, "0.003") if (seed_int % 3 == 0) else 0.0
    other_inc = _pct_of(gross, "0.005")

    officer_comp = _pct_of(gross, "0.08")
    salaries = _pct_of(gross, "0.24")
    repairs = _pct_of(gross, "0.02")
    bad_debts = _pct_of(gross, "0.005")
    rents = _pct_of(gross, "0.05")
    taxes_lic = _pct_of(gross, "0.03")
    interest_exp = _pct_of(gross, "0.018")
    depreciation = _pct_of(gross, "0.035")
    advertising = _pct_of(gross, "0.022")
    pension = _pct_of(gross, "0.025")
    other_ded = _pct_of(gross, "0.22" if nol_scenario else "0.04")

    approx_taxable = max(Decimal("0"), Decimal(str(gross)) * Decimal("0.10"))
    fed_rate = Decimal("0.21") if form_type == "1120" else Decimal("0.00")
    est_fed = 0.0 if zero_estimates else q2(approx_taxable * fed_rate * Decimal("0.85"))
    rd_credit = (
        _pct_of(gross, "0.004")
        if client.industry
        in (
            "Industrial Automation",
            "Software / SaaS",
            "Aerospace Manufacturing",
        )
        else 0.0
    )

    state_code = client.address.state.upper()
    est_state = 0.0 if zero_estimates else _pct_of(approx_taxable, "0.045")
    ein_digits = int(client.id[1:]) if client.id[1:].isdigit() else (seed_int % 900 + 100)
    ein = f"00-000{1000 + ein_digits}" if ein_override is None else ein_override

    return {
        "general.basic_info": {
            "legal_name": client.legal_name,
            "ein": ein,
            "form_type": form_type,
            "fiscal_year_end": f"{tax_year}-12-31",
            "accounting_method": "Accrual" if client.annual_revenue >= 20_000_000 else "Cash",
            "street_address": client.address.street,
            "city": client.address.city,
            "state_code": state_code,
            "postal_code": client.address.postal_code,
            "country_code": client.address.country_code,
            "primary_contact_name": primary_contact.display_name,
            "naics_industry": client.industry,
            "inactive_return": False,
        },
        "income.gross_receipts": {
            "gross_receipts": q2(gross),
            "returns_allowances": returns_allow,
            "cost_of_goods_sold": cogs,
            "interest_income": interest_inc,
            "dividend_income": dividend_inc,
            "capital_gains": cap_gains,
            "other_income": other_inc,
        },
        "deductions.operating": {
            "officer_compensation": officer_comp,
            "salaries_wages": salaries,
            "repairs_maintenance": repairs,
            "bad_debts": bad_debts,
            "rents": rents,
            "taxes_licenses": taxes_lic,
            "interest_expense": interest_exp,
            "depreciation": depreciation,
            "advertising": advertising,
            "pension_benefits": pension,
            "other_deductions": other_ded,
        },
        "credits.estimated": {
            "rd_credit": rd_credit,
            "other_credits": 0.0,
            "estimated_payments": est_fed,
            "prior_year_overpayment": 0.0,
            "withholding": 0.0,
        },
        "state.nexus": {
            "filing_state": state_code,
            "apportionment_pct": 100.0 if apportionment_override is None else apportionment_override,
            "state_additions": 0.0,
            "state_subtractions": 0.0,
            "state_estimated_payments": est_state,
        },
        "review.signoff": {
            "preparer_notes": preparer_notes,
            "reviewer_notes": reviewer_notes,
            "workpapers_reconciled": reconciled,
            "client_organizer_received": not organizer_missing,
            "disclosure_reviewed": True,
        },
    }


def append_audit(
    ctx: ProviderContext,
    return_id: str,
    actor_id: str,
    actor_name: str,
    action: str,
    detail: str,
    *,
    worksheet_id: str | None = None,
) -> dict[str, Any]:
    with ctx.store.lock:
        seq = ctx.ids.sequence("audit_seq", start=1)
        event = {
            "id": f"AUD-{seq:05d}",
            "return_id": return_id,
            "timestamp": ctx.clock.now().isoformat(),
            "actor_id": actor_id,
            "actor_name": actor_name,
            "action": action,
            "worksheet_id": worksheet_id,
            "detail": detail,
        }
        ctx.store.collection(AUDIT_COLL).put(event)
    return event


def seed_world(ctx: ProviderContext) -> None:
    """Project Halcyon Advisory Group clients and tax staff into CCH Axcess Tax returns."""
    preparers, reviewers = _tax_staff_pools(ctx)
    now_iso = ctx.clock.now().isoformat()

    for idx, client in enumerate(ctx.world.clients):
        form_type = _form_type_for_client(client)
        primary_contact = ctx.world.person(client.primary_contact_id)
        ein_digits = int(client.id[1:]) if client.id[1:].isdigit() else (idx + 1)
        client_rec = {
            "id": client.id,
            "name": client.name,
            "legal_name": client.legal_name,
            "ein": f"00-000{1000 + ein_digits}",
            "industry": client.industry,
            "entity_form": form_type,
            "status": client.status,
            "city": client.address.city,
            "state_code": client.address.state.upper(),
            "country_code": client.address.country_code,
            "primary_contact_name": primary_contact.display_name,
            "primary_contact_email": primary_contact.email,
            "annual_revenue": client.annual_revenue,
            "simulated": True,
        }
        ctx.store.collection(CLIENTS_COLL).put(client_rec)

        preparer_id = preparers[idx % len(preparers)]
        reviewer_id = reviewers[idx % len(reviewers)]
        assigned = list(dict.fromkeys([preparer_id, reviewer_id]))

        # Deterministic scenario assignment for rich initial Return Manager & diagnostics.
        if idx == 0:
            status = "In Review"
            ein_override = None
            appt_override = None
            zero_est = False
            nol = False
            org_missing = False
            reconciled = True
            prep_note = "Tie-out completed against simulated client trial balance."
            rev_note = ""
        elif idx == 1:
            status = "In Progress"
            ein_override = None
            appt_override = None
            zero_est = False
            nol = False
            org_missing = False
            reconciled = True
            prep_note = "Initial income & operating expense schedules populated."
            rev_note = ""
        elif idx == 2:
            status = "In Progress"
            ein_override = ""  # triggers severe DIAG-101
            appt_override = None
            zero_est = False
            nol = False
            org_missing = False
            reconciled = True
            prep_note = "Awaiting synthetic EIN confirmation from client controller."
            rev_note = ""
        elif idx == 3:
            status = "In Progress"
            ein_override = None
            appt_override = 108.5  # triggers severe DIAG-112
            zero_est = False
            nol = False
            org_missing = True  # triggers warning DIAG-204
            reconciled = True
            prep_note = "Multi-state nexus percentages under review."
            rev_note = ""
        elif idx == 4:
            status = "Ready for Filing"
            ein_override = None
            appt_override = None
            zero_est = False
            nol = False
            org_missing = False
            reconciled = True
            prep_note = "Workpapers reconciled and reviewed."
            rev_note = "Approved for simulated ready status; no actual filing performed."
        else:
            cycle = idx % 5
            status = "In Review" if cycle == 1 else ("Ready for Filing" if cycle == 4 else "In Progress")
            ein_override = None
            appt_override = None
            zero_est = idx in (6, 11)
            nol = idx in (9, 14)
            org_missing = idx in (8, 17)
            reconciled = status != "In Progress" or idx % 2 == 0
            prep_note = (
                "Simulated workpapers tied to synthetic ledger."
                if status != "In Progress" or idx % 3 != 0
                else ""
            )
            rev_note = (
                "Approved for simulated ready status; no actual filing performed."
                if status == "Ready for Filing"
                else ""
            )

        worksheets = _build_worksheets(
            ctx,
            client,
            2025,
            form_type,
            scale=Decimal("1.00"),
            ein_override=ein_override,
            apportionment_override=appt_override,
            zero_estimates=zero_est,
            nol_scenario=nol,
            organizer_missing=org_missing,
            reconciled=reconciled,
            preparer_notes=prep_note,
            reviewer_notes=rev_note,
        )

        return_id = f"RET-2025-{client.id.upper()}"
        record: dict[str, Any] = {
            "id": return_id,
            "return_id": return_id,
            "client_id": client.id,
            "client_name": client.name,
            "legal_name": client.legal_name,
            "tax_year": 2025,
            "form_type": form_type,
            "status": status,
            "version": 1,
            "preparer_id": preparer_id,
            "preparer_name": _person_label(ctx, preparer_id),
            "reviewer_id": reviewer_id,
            "reviewer_name": _person_label(ctx, reviewer_id),
            "assigned_user_ids": assigned,
            "submitted_for_review_by": preparer_id if status in ("In Review", "Ready for Filing") else None,
            "submitted_for_review_at": now_iso if status in ("In Review", "Ready for Filing") else None,
            "reviewed_by": reviewer_id if status == "Ready for Filing" else None,
            "reviewed_at": now_iso if status == "Ready for Filing" else None,
            "marked_ready_by": reviewer_id if status == "Ready for Filing" else None,
            "marked_ready_at": now_iso if status == "Ready for Filing" else None,
            "filing_mode": "simulated_only",
            "actual_filing_performed": False,
            "simulated": True,
            "filing_enabled": False,
            "created_at": now_iso,
            "updated_at": now_iso,
            "updated_by": preparer_id,
            "worksheets": worksheets,
        }
        recompute_return(record)
        ctx.store.collection(RETURNS_COLL).put(record)

        append_audit(
            ctx,
            return_id,
            preparer_id,
            record["preparer_name"],
            "seeded",
            f"Seeded simulated TY2025 {form_type} return ({status}).",
        )

        # Seed prior-year TY2024 Ready reference returns for the first 4 clients.
        if idx < 4:
            py_id = f"RET-2024-{client.id.upper()}"
            py_ws = _build_worksheets(
                ctx,
                client,
                2024,
                form_type,
                scale=Decimal("0.91"),
                preparer_notes="Prior-year simulated reference return.",
                reviewer_notes="Marked ready (simulated only; no actual filing).",
            )
            py_rec: dict[str, Any] = {
                "id": py_id,
                "return_id": py_id,
                "client_id": client.id,
                "client_name": client.name,
                "legal_name": client.legal_name,
                "tax_year": 2024,
                "form_type": form_type,
                "status": "Ready for Filing",
                "version": 1,
                "preparer_id": preparer_id,
                "preparer_name": _person_label(ctx, preparer_id),
                "reviewer_id": reviewer_id,
                "reviewer_name": _person_label(ctx, reviewer_id),
                "assigned_user_ids": assigned,
                "submitted_for_review_by": preparer_id,
                "submitted_for_review_at": now_iso,
                "reviewed_by": reviewer_id,
                "reviewed_at": now_iso,
                "marked_ready_by": reviewer_id,
                "marked_ready_at": now_iso,
                "filing_mode": "simulated_only",
                "actual_filing_performed": False,
                "simulated": True,
                "filing_enabled": False,
                "created_at": now_iso,
                "updated_at": now_iso,
                "updated_by": reviewer_id,
                "worksheets": py_ws,
            }
            recompute_return(py_rec)
            ctx.store.collection(RETURNS_COLL).put(py_rec)

    # Seed a couple of initial review notes on RET-2025-C001 and RET-2025-C003
    seed_notes = [
        (
            "RET-2025-C001",
            reviewers[0],
            "Open review: confirm simulated R&D/state apportionment lines before Mark Ready.",
            "state.nexus",
        ),
        (
            "RET-2025-C003",
            preparers[2 % len(preparers)],
            "Waiting on synthetic EIN (00-XXXXXXX) to clear DIAG-101.",
            "general.basic_info",
        ),
    ]
    for ret_id, author_id, text, ws_id in seed_notes:
        seq = ctx.ids.sequence("note_seq", start=1)
        ctx.store.collection(NOTES_COLL).put(
            {
                "id": f"NOTE-{seq:04d}",
                "return_id": ret_id,
                "author_id": author_id,
                "author_name": _person_label(ctx, author_id),
                "worksheet_id": ws_id,
                "text": text,
                "created_at": now_iso,
            }
        )


def return_list_item(record: dict[str, Any]) -> dict[str, Any]:
    """Compact row projection for the Return Manager grid and list endpoints."""
    summary = record["summary"]
    counts = record["diagnostic_counts"]
    return {
        "id": record["id"],
        "return_id": record["return_id"],
        "client_id": record["client_id"],
        "client_name": record["client_name"],
        "legal_name": record["legal_name"],
        "tax_year": record["tax_year"],
        "form_type": record["form_type"],
        "status": record["status"],
        "version": record["version"],
        "preparer_id": record["preparer_id"],
        "preparer_name": record["preparer_name"],
        "reviewer_id": record["reviewer_id"],
        "reviewer_name": record["reviewer_name"],
        "assigned_user_ids": list(record["assigned_user_ids"]),
        "gross_receipts": record["worksheets"]["income.gross_receipts"]["gross_receipts"],
        "total_income": summary["total_income"],
        "total_deductions": summary["total_deductions"],
        "taxable_income": summary["taxable_income"],
        "federal_tax_after_credits": summary["federal_tax_after_credits"],
        "state_tax": summary["state_tax"],
        "total_simulated_tax": summary["total_simulated_tax"],
        "total_balance_due": summary["total_balance_due"],
        "diagnostic_counts": counts,
        "filing_mode": "simulated_only",
        "actual_filing_performed": False,
        "simulated": True,
        "filing_enabled": False,
        "updated_at": record["updated_at"],
    }


def create_return_record(
    ctx: ProviderContext,
    actor: Actor,
    client_id: str,
    tax_year: int,
    form_type: str | None = None,
) -> dict[str, Any]:
    """Create a new blank/draft simulated tax return for an existing client."""
    client = ctx.world.client(client_id)
    effective_form = form_type or _form_type_for_client(client)
    return_id = f"RET-{tax_year}-{client.id.upper()}"
    if ctx.store.collection(RETURNS_COLL).get(return_id) is not None:
        raise ValueError(f"Return '{return_id}' already exists.")
    preparers, reviewers = _tax_staff_pools(ctx)
    preparer_id = actor.id if actor.role == "preparer" else preparers[0]
    reviewer_id = next((r for r in reviewers if r != preparer_id), reviewers[0])
    now_iso = ctx.clock.now().isoformat()
    worksheets = _build_worksheets(
        ctx,
        client,
        tax_year,
        effective_form,
        scale=Decimal("1.00"),
        reconciled=False,
        preparer_notes="Draft return created.",
        reviewer_notes="",
    )
    record: dict[str, Any] = {
        "id": return_id,
        "return_id": return_id,
        "client_id": client.id,
        "client_name": client.name,
        "legal_name": client.legal_name,
        "tax_year": tax_year,
        "form_type": effective_form,
        "status": "In Progress",
        "version": 1,
        "preparer_id": preparer_id,
        "preparer_name": _person_label(ctx, preparer_id),
        "reviewer_id": reviewer_id,
        "reviewer_name": _person_label(ctx, reviewer_id),
        "assigned_user_ids": list(dict.fromkeys([preparer_id, reviewer_id])),
        "submitted_for_review_by": None,
        "submitted_for_review_at": None,
        "reviewed_by": None,
        "reviewed_at": None,
        "marked_ready_by": None,
        "marked_ready_at": None,
        "filing_mode": "simulated_only",
        "actual_filing_performed": False,
        "simulated": True,
        "filing_enabled": False,
        "created_at": now_iso,
        "updated_at": now_iso,
        "updated_by": actor.id,
        "worksheets": worksheets,
    }
    recompute_return(record)
    ctx.store.collection(RETURNS_COLL).put(record)
    append_audit(
        ctx,
        return_id,
        actor.id,
        actor.display_name,
        "created",
        f"Created simulated TY{tax_year} {effective_form} return.",
    )
    return record


def add_note(
    ctx: ProviderContext,
    return_id: str,
    actor: Actor,
    text: str,
    worksheet_id: str | None = None,
) -> dict[str, Any]:
    if worksheet_id and worksheet_id not in WORKSHEET_BY_ID:
        raise ValueError(f"Unknown worksheet '{worksheet_id}'.")
    clean = text.strip()
    if not clean:
        raise ValueError("Note text is required.")
    if len(clean) > 2000:
        raise ValueError("Note text exceeds maximum length of 2000.")
    with ctx.store.lock:
        seq = ctx.ids.sequence("note_seq", start=1)
        note = {
            "id": f"NOTE-{seq:04d}",
            "return_id": return_id,
            "author_id": actor.id,
            "author_name": actor.display_name,
            "worksheet_id": worksheet_id,
            "text": clean,
            "created_at": ctx.clock.now().isoformat(),
        }
        ctx.store.collection(NOTES_COLL).put(note)
        append_audit(
            ctx,
            return_id,
            actor.id,
            actor.display_name,
            "note_added",
            f"Added review note on {worksheet_id or 'return'}.",
            worksheet_id=worksheet_id,
        )
    return note
