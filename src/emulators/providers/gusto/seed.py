"""Deterministic Gusto seeding projected from the shared Halcyon Advisory world."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_guid, stable_hash
from emulators.core.provider import ProviderContext
from emulators.providers.gusto import common as c
from emulators.providers.gusto.payroll import calculate_payroll
from emulators.world.model import Person

_HOURLY_KEYWORDS = (
    "coordinator",
    "assistant",
    "support specialist",
    "office manager",
)
_INCOMPLETE_ONBOARDING_IDS = frozenset({"p044", "p045"})
_SERVICE_CONTRACTOR_CATEGORIES = frozenset(
    {"IT Services", "Training", "Facilities", "Shipping", "Printing", "Meals", "Travel"}
)
_HOURLY_CONTRACTOR_CATEGORIES = frozenset({"IT Services", "Facilities"})


def _compensation_for_person(person: Person) -> tuple[str, str, str]:
    """Return deterministic ``(rate, payment_unit, flsa_status)`` for a Halcyon employee."""
    title_low = person.job_title.lower()
    jitter = int(stable_hash("gusto-pay-band", person.id, length=8), 16) % 10

    if any(kw in title_low for kw in _HOURLY_KEYWORDS):
        hourly = Decimal("34.00") + Decimal(jitter * 150) / Decimal("100")
        return c.money(hourly), "Hour", "Nonexempt"

    if person.is_partner or "chief " in title_low or "ceo" in title_low or "cfo" in title_low:
        annual = Decimal("245000") + Decimal(jitter * 12000)
        return c.money(annual), "Year", "Owner" if person.is_partner else "Exempt"

    if "director" in title_low or "head of" in title_low or "controller" in title_low:
        annual = Decimal("178000") + Decimal(jitter * 4000)
        return c.money(annual), "Year", "Exempt"

    if "senior" in title_low and "manager" in title_low:
        annual = Decimal("152000") + Decimal(jitter * 2500)
        return c.money(annual), "Year", "Exempt"

    if "manager" in title_low:
        annual = Decimal("136000") + Decimal(jitter * 2500)
        return c.money(annual), "Year", "Exempt"

    if "senior" in title_low or "engineer" in title_low or "analyst" in title_low:
        annual = Decimal("104000") + Decimal(jitter * 2500)
        return c.money(annual), "Year", "Exempt"

    annual = Decimal("78000") + Decimal(jitter * 2000)
    return c.money(annual), "Year", "Exempt"


def _ver(seed: str, *parts: object) -> str:
    return stable_hash(seed, "gusto-seed-ver", *parts, length=32)


def seed_gusto(ctx: ProviderContext) -> None:
    """Populate Halcyon company, offices, departments, employees, payrolls, contractors, and benefits."""
    world = ctx.world
    seed = world.seed
    anchor: datetime = world.anchor
    anchor_date: date = anchor.date()
    anchor_iso = isoformat_z(anchor)

    # 1. Company (Halcyon Advisory Group, EIN 00-0000042)
    company_uuid = stable_guid(seed, "gusto-company", world.org.slug)
    ctx.store.meta["company_uuid"] = company_uuid

    # Resolve primary signatory (CEO p001) and primary payroll admin (CFO p025)
    active_emps = world.active_employees
    ceo = next((p for p in active_emps if p.id == "p001"), active_emps[0] if active_emps else None)
    payroll_admin = next(
        (p for p in active_emps if p.id == c.DEFAULT_ADMIN_WORLD_ID),
        next((p for p in active_emps if p.department_id == "finance"), ceo),
    )
    ctx.store.meta["primary_admin_world_id"] = payroll_admin.id if payroll_admin else c.DEFAULT_ADMIN_WORLD_ID

    hq_addr = world.org.address
    company_rec: dict[str, Any] = {
        "id": company_uuid,
        "uuid": company_uuid,
        "ein": "00-0000042",
        "entity_type": "LLP",
        "tier": "complete",
        "is_suspended": False,
        "company_status": "Approved",
        "name": world.org.name,
        "trade_name": world.org.legal_name,
        "is_partner_managed": False,
        "pay_schedule_type": "by_employee",
        "join_date": world.org.founded.isoformat(),
        "funding_type": "ach",
        "primary_signatory": (
            {
                "first_name": ceo.first_name,
                "middle_initial": None,
                "last_name": ceo.last_name,
                "phone": ceo.phone_business or world.org.phone,
                "email": ceo.email,
                "home_address": {
                    "street_1": hq_addr.street,
                    "street_2": None,
                    "city": hq_addr.city,
                    "state": hq_addr.state,
                    "zip": hq_addr.postal_code,
                    "country": hq_addr.country_code,
                },
            }
            if ceo
            else None
        ),
        "primary_payroll_admin": (
            {
                "first_name": payroll_admin.first_name,
                "last_name": payroll_admin.last_name,
                "phone": payroll_admin.phone_business or world.org.phone,
                "email": payroll_admin.email,
            }
            if payroll_admin
            else None
        ),
    }
    ctx.store["companies"].put(company_rec)

    # 2. Locations (from world.offices)
    has_ny = any(o.id == "new_york" for o in world.offices)
    for idx, office in enumerate(world.offices):
        loc_uuid = stable_guid(seed, "gusto-location", office.id)
        ctx.store["locations"].put(
            {
                "id": loc_uuid,
                "uuid": loc_uuid,
                "version": _ver(seed, "location", office.id),
                "company_uuid": company_uuid,
                "phone_number": office.phone,
                "street_1": office.address.street,
                "street_2": None,
                "city": office.address.city,
                "state": office.address.state,
                "zip": office.address.postal_code,
                "country": office.address.country_code,
                "active": True,
                "mailing_address": idx == 0,
                "filing_address": (office.id == "new_york") if has_ny else (idx == 0),
                "created_at": anchor_iso,
                "updated_at": anchor_iso,
                "_office_id": office.id,
            }
        )

    # 3. Departments (from world.departments)
    dept_uuid_by_id: dict[str, str] = {}
    dept_title_by_id: dict[str, str] = {}
    for dept in world.departments:
        dept_uuid = stable_guid(seed, "gusto-department", dept.id)
        dept_uuid_by_id[dept.id] = dept_uuid
        dept_title_by_id[dept.id] = dept.name
        ctx.store["departments"].put(
            {
                "id": dept_uuid,
                "uuid": dept_uuid,
                "version": _ver(seed, "department", dept.id),
                "company_uuid": company_uuid,
                "title": dept.name,
                "contractors": [],
                "_world_dept_id": dept.id,
            }
        )

    # 4. Pay Schedules (Bi-weekly salaried + Semi-monthly advisory)
    biweekly_uuid = stable_guid(seed, "gusto-pay-schedule", "biweekly")
    semimonthly_uuid = stable_guid(seed, "gusto-pay-schedule", "semimonthly-advisory")
    pay_schedules = [
        {
            "id": biweekly_uuid,
            "uuid": biweekly_uuid,
            "version": _ver(seed, "pay-schedule", "biweekly"),
            "company_uuid": company_uuid,
            "frequency": "Every other week",
            "anchor_pay_date": (anchor_date + timedelta(days=5)).isoformat(),
            "anchor_end_of_pay_period": anchor_date.isoformat(),
            "day_1": None,
            "day_2": None,
            "name": "Bi-weekly Salaried",
            "custom_name": "Bi-weekly Salaried",
            "auto_pilot": False,
            "active": True,
        },
        {
            "id": semimonthly_uuid,
            "uuid": semimonthly_uuid,
            "version": _ver(seed, "pay-schedule", "semimonthly-advisory"),
            "company_uuid": company_uuid,
            "frequency": "Twice per month",
            "anchor_pay_date": anchor_date.replace(day=15).isoformat(),
            "anchor_end_of_pay_period": anchor_date.replace(day=15).isoformat(),
            "day_1": 15,
            "day_2": 31,
            "name": "Semi-monthly Advisory",
            "custom_name": "Semi-monthly Advisory",
            "auto_pilot": False,
            "active": True,
        },
    ]
    for sched in pay_schedules:
        ctx.store["pay_schedules"].put(sched)

    # 5. Employees (ALL 47 world.employees: 45 active, 2 terminated), Jobs, Compensations, Terminations
    emp_uuid_by_world_id = {p.id: stable_guid(seed, "gusto-employee", p.id) for p in world.employees}
    primary_job_by_emp_uuid: dict[str, dict[str, Any]] = {}
    terminated_idx = 0

    for person in world.employees:
        emp_uuid = emp_uuid_by_world_id[person.id]
        terminated = not person.active
        incomplete = (not terminated) and (person.id in _INCOMPLETE_ONBOARDING_IDS)
        onboarding_status = "admin_onboarding_incomplete" if incomplete else "onboarding_completed"
        onboarded = not incomplete
        dept_uuid = dept_uuid_by_id.get(person.department_id or "")
        dept_title = dept_title_by_id.get(person.department_id or "")
        sched_uuid = semimonthly_uuid if person.department_id == "advisory" else biweekly_uuid

        emp_rec: dict[str, Any] = {
            "id": emp_uuid,
            "uuid": emp_uuid,
            "version": _ver(seed, "employee", person.id),
            "company_uuid": company_uuid,
            "manager_uuid": emp_uuid_by_world_id.get(person.manager_id or ""),
            "first_name": person.first_name,
            "middle_initial": None,
            "last_name": person.last_name,
            "preferred_first_name": person.first_name,
            "email": person.email,
            "work_email": person.email,
            "phone": person.phone_business or person.phone_mobile,
            "date_of_birth": person.birthday.isoformat() if person.birthday else "1988-05-15",
            "has_ssn": True,
            "department": dept_title,
            "terminated": terminated,
            "two_percent_shareholder": person.is_partner,
            "onboarded": onboarded,
            "onboarding_status": onboarding_status,
            "payment_method": "Direct Deposit",
            "current_employment_status": None if terminated else "full_time",
            "eligible_paid_time_off": (
                [
                    {
                        "name": "Paid Time Off",
                        "policy_name": "Paid Time Off",
                        "policy_uuid": stable_guid(seed, "gusto-top", "pto"),
                        "accrual_unit": "Hour",
                        "accrual_rate": "6.15",
                        "accrual_balance": "80.000",
                    },
                    {
                        "name": "Sick Leave",
                        "policy_name": "Sick Leave",
                        "policy_uuid": stable_guid(seed, "gusto-top", "sick"),
                        "accrual_unit": "Hour",
                        "accrual_rate": "64.00",
                        "accrual_balance": "40.000",
                    },
                ]
                if not terminated
                else []
            ),
            "garnishments": [],
            "custom_fields": [],
            "_world_id": person.id,
            "_username": person.username,
            "_is_admin": person.is_admin,
            "_department_id": person.department_id,
            "_department_uuid": dept_uuid,
            "_office_id": person.office_id,
            "_pay_schedule_uuid": sched_uuid,
        }
        ctx.store["employees"].put(emp_rec)

        hire_date = person.hire_date.isoformat() if person.hire_date else "2022-01-10"
        rate, payment_unit, flsa_status = _compensation_for_person(person)
        job_uuid = stable_guid(seed, "gusto-job", person.id, "primary")
        comp_uuid = stable_guid(seed, "gusto-comp", person.id, "primary")

        job_rec: dict[str, Any] = {
            "id": job_uuid,
            "uuid": job_uuid,
            "version": _ver(seed, "job", person.id),
            "employee_uuid": emp_uuid,
            "hire_date": hire_date,
            "title": person.job_title,
            "primary": True,
            "rate": rate,
            "payment_unit": payment_unit,
            "current_compensation_uuid": comp_uuid,
            "two_percent_shareholder": person.is_partner,
            "state_wc_covered": True,
            "state_wc_class_code": "8810",
        }
        ctx.store["jobs"].put(job_rec)
        primary_job_by_emp_uuid[emp_uuid] = job_rec

        comp_rec: dict[str, Any] = {
            "id": comp_uuid,
            "uuid": comp_uuid,
            "version": _ver(seed, "comp", person.id),
            "job_uuid": job_uuid,
            "employee_uuid": emp_uuid,
            "rate": rate,
            "payment_unit": payment_unit,
            "flsa_status": flsa_status,
            "effective_date": hire_date,
            "adjust_for_minimum_wage": False,
            "minimum_wages": [],
        }
        ctx.store["compensations"].put(comp_rec)

        if terminated:
            terminated_idx += 1
            term_uuid = stable_guid(seed, "gusto-termination", person.id)
            eff_date = (anchor_date - timedelta(days=45 * terminated_idx)).isoformat()
            ctx.store["terminations"].put(
                {
                    "id": term_uuid,
                    "uuid": term_uuid,
                    "version": _ver(seed, "termination", person.id),
                    "employee_uuid": emp_uuid,
                    "active": True,
                    "cancelable": False,
                    "effective_date": eff_date,
                    "run_termination_payroll": True,
                }
            )

    # 6. Payrolls (4 historical processed: true + 1 current processed: false anchored to world.anchor)
    payroll_eligible = [emp for emp in ctx.store["employees"] if not emp["terminated"] and emp["onboarded"]]

    for periods_ago in (4, 3, 2, 1, 0):
        end_date = anchor_date - timedelta(days=14 * periods_ago)
        start_date = end_date - timedelta(days=13)
        check_date = end_date + timedelta(days=5)
        processed = periods_ago > 0
        processed_date = (end_date + timedelta(days=2)).isoformat() if processed else None
        deadline_dt = datetime.combine(end_date + timedelta(days=2), time(23, 0), tzinfo=UTC)
        payroll_uuid = stable_guid(seed, "gusto-payroll", f"period-{periods_ago}")

        emp_comps: list[dict[str, Any]] = []
        for emp in payroll_eligible:
            job = primary_job_by_emp_uuid[emp["uuid"]]
            emp_comps.append(
                {
                    "employee_uuid": emp["uuid"],
                    "excluded": False,
                    "gross_pay": "0.00",
                    "net_pay": "0.00",
                    "check_amount": "0.00",
                    "payment_method": emp["payment_method"],
                    "memo": None,
                    "fixed_compensations": [
                        {"name": "Bonus", "amount": "0.00", "job_uuid": job["uuid"]},
                        {"name": "Commission", "amount": "0.00", "job_uuid": job["uuid"]},
                        {"name": "Reimbursement", "amount": "0.00", "job_uuid": job["uuid"]},
                    ],
                    "hourly_compensations": [
                        {
                            "name": "Regular Hours",
                            "hours": "80.000",
                            "job_uuid": job["uuid"],
                            "compensation_multiplier": 1.0,
                        }
                    ],
                    "paid_time_off": [{"name": "Paid Time Off", "hours": "0.000"}],
                    "taxes": [],
                    "benefits": [],
                    "deductions": [],
                    "version": _ver(seed, "payroll-emp-comp", periods_ago, emp["_world_id"]),
                }
            )

        payroll_rec: dict[str, Any] = {
            "id": payroll_uuid,
            "payroll_uuid": payroll_uuid,
            "company_uuid": company_uuid,
            "processed": processed,
            "processed_date": processed_date,
            "check_date": check_date.isoformat(),
            "calculated_at": (
                isoformat_z(datetime.combine(end_date + timedelta(days=1), time(18, 0), tzinfo=UTC))
                if processed
                else anchor_iso
            ),
            "payroll_deadline": isoformat_z(deadline_dt),
            "off_cycle": False,
            "off_cycle_reason": None,
            "external": False,
            "final_termination_payroll": False,
            "withholding_pay_period": "Every other week",
            "skip_regular_deductions": False,
            "fixed_withholding_rate": False,
            "pay_period": {
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "pay_schedule_uuid": biweekly_uuid,
            },
            "payroll_status_meta": {
                "cancellable": False,
                "expected_check_date": check_date.isoformat(),
                "initial_check_date": check_date.isoformat(),
                "expected_debit_time": isoformat_z(deadline_dt),
                "payroll_late": False,
                "initial_debit_cutoff_time": isoformat_z(deadline_dt),
            },
            "totals": {},
            "employee_compensations": emp_comps,
            "version": _ver(seed, "payroll", periods_ago),
            "_needs_recalculate": False,
        }
        calculate_payroll(ctx, payroll_rec, update_timestamp=False)
        ctx.store["payrolls"].put(payroll_rec)

    # 7. Contractors (derived from service world.vendors)
    service_vendors = [v for v in world.vendors if v.category in _SERVICE_CONTRACTOR_CATEGORIES]
    if not service_vendors:
        service_vendors = list(world.vendors[:5])

    for idx, vendor in enumerate(service_vendors):
        contractor_uuid = stable_guid(seed, "gusto-contractor", vendor.id)
        is_hourly = vendor.category in _HOURLY_CONTRACTOR_CATEGORIES
        hourly_rate = c.money(Decimal("95.00") + Decimal(idx * 15)) if is_hourly else None
        ctx.store["contractors"].put(
            {
                "id": contractor_uuid,
                "uuid": contractor_uuid,
                "version": _ver(seed, "contractor", vendor.id),
                "company_uuid": company_uuid,
                "type": "Business",
                "wage_type": "Hourly" if is_hourly else "Fixed",
                "is_active": True,
                "first_name": None,
                "middle_initial": None,
                "last_name": None,
                "business_name": vendor.name,
                "ein": vendor.tax_id,
                "has_ein": True,
                "email": vendor.email,
                "start_date": (anchor_date - timedelta(days=180 + idx * 15)).isoformat(),
                "hourly_rate": hourly_rate,
                "file_new_hire_report": False,
                "work_state": vendor.address.state,
                "onboarded": True,
                "onboarding_status": "onboarding_completed",
                "payment_method": "Direct Deposit",
                "address": {
                    "street_1": vendor.address.street,
                    "street_2": None,
                    "city": vendor.address.city,
                    "state": vendor.address.state,
                    "zip": vendor.address.postal_code,
                    "country": vendor.address.country_code,
                },
                "_vendor_id": vendor.id,
            }
        )

    # 8. Company Benefits (401k, Medical, Dental, Vision)
    benefits_spec = [
        ("medical", 1, "Medical Insurance - Halcyon BlueCross PPO", False),
        ("dental", 2, "Dental Insurance - Delta Dental Premier", False),
        ("vision", 3, "Vision Insurance - VSP Choice Plan", False),
        ("401k", 5, "401(k) - Halcyon Retirement Savings Plan (4% Match)", True),
    ]
    for slug, benefit_type, desc, supports_pct in benefits_spec:
        b_uuid = stable_guid(seed, "gusto-benefit", slug)
        ctx.store["company_benefits"].put(
            {
                "id": b_uuid,
                "uuid": b_uuid,
                "version": _ver(seed, "benefit", slug),
                "company_uuid": company_uuid,
                "benefit_type": benefit_type,
                "active": True,
                "description": desc,
                "responsible_for_employer_taxes": False,
                "responsible_for_employee_w2": False,
                "deletable": True,
                "supports_percentage_amounts": supports_pct,
            }
        )

    # 9. Time-Off Policies (PTO, Sick Leave)
    active_emp_refs = [{"uuid": emp["uuid"]} for emp in ctx.store["employees"] if not emp["terminated"]]
    pto_uuid = stable_guid(seed, "gusto-top", "pto")
    sick_uuid = stable_guid(seed, "gusto-top", "sick")
    policies = [
        {
            "id": pto_uuid,
            "uuid": pto_uuid,
            "version": _ver(seed, "top", "pto"),
            "company_uuid": company_uuid,
            "name": "Paid Time Off",
            "policy_type": "vacation",
            "accrual_method": "per_pay_period",
            "accrual_rate": "6.15",
            "accrual_rate_unit": "hours",
            "paid_out_on_termination": True,
            "accrual_waiting_period_days": 90,
            "carryover_limit_hours": "40.00",
            "max_accrual_hours_per_year": "160.00",
            "max_hours": "200.00",
            "is_active": True,
            "employees": active_emp_refs,
        },
        {
            "id": sick_uuid,
            "uuid": sick_uuid,
            "version": _ver(seed, "top", "sick"),
            "company_uuid": company_uuid,
            "name": "Sick Leave",
            "policy_type": "sick",
            "accrual_method": "per_year",
            "accrual_rate": "64.00",
            "accrual_rate_unit": "hours",
            "paid_out_on_termination": False,
            "accrual_waiting_period_days": 0,
            "carryover_limit_hours": "40.00",
            "max_accrual_hours_per_year": "64.00",
            "max_hours": "80.00",
            "is_active": True,
            "employees": active_emp_refs,
        },
    ]
    for policy in policies:
        ctx.store["time_off_policies"].put(policy)

    # 10. Webhook Subscriptions (1 seeded pending subscription; never fires until verified)
    sub_uuid = stable_guid(seed, "gusto-webhook-sub", "default")
    ctx.store["webhook_subscriptions"].put(
        {
            "id": sub_uuid,
            "uuid": sub_uuid,
            "url": f"https://hooks.{world.org.domain}/gusto/events",
            "status": "pending",
            "subscription_types": ["Payroll", "Employee", "Contractor"],
            "_verification_token": stable_hash(seed, "gusto-wh-secret", "default", length=32),
        }
    )

    # 11. OAuth client & default sandbox Bearer token
    ctx.tokens.register_client(
        c.DEFAULT_CLIENT_ID,
        c.DEFAULT_CLIENT_SECRET,
        name=f"{world.org.name} Payroll Integration",
    )
    default_tok = ctx.setting("TOKEN", c.DEFAULT_TOKEN) or c.DEFAULT_TOKEN
    ctx.tokens.issue_access(
        client_id=c.DEFAULT_CLIENT_ID,
        user_id=ctx.store.meta["primary_admin_world_id"],
        scopes=list(c.DEFAULT_SCOPES),
        ttl=None,
        token=default_tok,
        app_only=False,
        extra={"default_token": True},
    )
