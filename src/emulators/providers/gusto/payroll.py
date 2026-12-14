"""Deterministic Gusto payroll calculation and submission engine."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.gusto import common as c

# Deterministic payroll tax rates (percentage of taxable gross pay).
EMP_FEDERAL_TAX_RATE = Decimal("0.15")
EMP_STATE_TAX_RATE = Decimal("0.05")
EMP_SOCIAL_SECURITY_RATE = Decimal("0.062")
EMP_MEDICARE_RATE = Decimal("0.0145")

ER_SOCIAL_SECURITY_RATE = Decimal("0.062")
ER_MEDICARE_RATE = Decimal("0.0145")
ER_FUTA_RATE = Decimal("0.006")
ER_SUTA_RATE = Decimal("0.012")

BIWEEKLY_PERIODS = Decimal("26")
SEMIMONTHLY_PERIODS = Decimal("24")
STANDARD_BIWEEKLY_HOURS = Decimal("80")
ANNUAL_HOURS = Decimal("2080")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(c.CENT, rounding=ROUND_HALF_UP)


def _lookup_job_comp(
    ctx: ProviderContext, employee_uuid: str, job_uuid: str | None = None
) -> tuple[Record | None, Record | None]:
    job: Record | None = None
    if job_uuid:
        job = ctx.store["jobs"].get(job_uuid)
    if job is None:
        jobs = ctx.store["jobs"].where(employee_uuid=employee_uuid)
        job = next((j for j in jobs if j.get("primary")), jobs[0] if jobs else None)
    if job is None:
        return None, None
    comp = ctx.store["compensations"].get(job.get("current_compensation_uuid"))
    if comp is None:
        comps = ctx.store["compensations"].where(job_uuid=job["uuid"])
        comp = comps[-1] if comps else None
    return job, comp


def _period_divisor(ctx: ProviderContext, payroll: Record) -> Decimal:
    sched_uuid = (payroll.get("pay_period") or {}).get("pay_schedule_uuid")
    if sched_uuid:
        sched = ctx.store["pay_schedules"].get(sched_uuid)
        if sched and sched.get("frequency") == "Twice per month":
            return SEMIMONTHLY_PERIODS
    return BIWEEKLY_PERIODS


def _compute_employee_item(
    ctx: ProviderContext,
    payroll: Record,
    item: dict[str, Any],
    divisor: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Recalculate one ``employee_compensations`` line item in-place.

    Returns ``(gross_pay, net_pay, employee_taxes, employer_taxes, reimbursements)``.
    """
    if item.get("excluded"):
        item["gross_pay"] = "0.00"
        item["net_pay"] = "0.00"
        item["check_amount"] = "0.00"
        item["taxes"] = []
        zero = Decimal("0.00")
        return zero, zero, zero, zero, zero

    emp_uuid = item["employee_uuid"]
    hourly_items = item.get("hourly_compensations") or []
    fixed_items = item.get("fixed_compensations") or []
    pto_items = item.get("paid_time_off") or []

    primary_job_uuid = None
    if hourly_items and hourly_items[0].get("job_uuid"):
        primary_job_uuid = hourly_items[0]["job_uuid"]
    elif fixed_items and fixed_items[0].get("job_uuid"):
        primary_job_uuid = fixed_items[0]["job_uuid"]

    _job, comp = _lookup_job_comp(ctx, emp_uuid, primary_job_uuid)
    rate = c.to_decimal(comp["rate"]) if comp else Decimal("0.00")
    payment_unit = comp["payment_unit"] if comp else "Year"

    wage_pay = Decimal("0.00")
    if payment_unit == "Hour":
        for hc in hourly_items:
            hrs = c.to_decimal(hc.get("hours", "0"), field_name="hours")
            mult = c.to_decimal(
                hc.get("compensation_multiplier", "1.0"), field_name="compensation_multiplier"
            )
            wage_pay += hrs * rate * mult
        for pto in pto_items:
            hrs = c.to_decimal(pto.get("hours", "0"), field_name="hours")
            wage_pay += hrs * rate
    else:
        if payment_unit == "Year":
            period_base = rate / divisor
            hourly_equiv = rate / ANNUAL_HOURS
        elif payment_unit == "Month":
            period_base = (rate * Decimal("12")) / divisor
            hourly_equiv = (rate * Decimal("12")) / ANNUAL_HOURS
        elif payment_unit == "Week":
            period_base = rate * Decimal("2")
            hourly_equiv = rate / Decimal("40")
        else:  # Paycheck
            period_base = rate
            hourly_equiv = rate / STANDARD_BIWEEKLY_HOURS

        reg_hours: Decimal | None = None
        extra_pay = Decimal("0.00")
        for hc in hourly_items:
            name_low = str(hc.get("name") or "").strip().lower()
            hrs = c.to_decimal(hc.get("hours", "0"), field_name="hours")
            mult = c.to_decimal(
                hc.get("compensation_multiplier", "1.0"), field_name="compensation_multiplier"
            )
            if name_low == "regular hours":
                reg_hours = hrs
            else:
                extra_pay += hrs * hourly_equiv * mult

        if reg_hours is None or reg_hours == STANDARD_BIWEEKLY_HOURS:
            wage_pay = period_base + extra_pay
        else:
            wage_pay = (period_base * (reg_hours / STANDARD_BIWEEKLY_HOURS)) + extra_pay

    bonus_and_fixed = Decimal("0.00")
    reimbursements = Decimal("0.00")
    for fc in fixed_items:
        amt = c.to_decimal(fc.get("amount", "0"), field_name="amount")
        name_low = str(fc.get("name") or "").strip().lower()
        if name_low == "reimbursement":
            reimbursements += amt
        else:
            bonus_and_fixed += amt

    gross_pay = _q2(wage_pay + bonus_and_fixed)
    reimbursements = _q2(reimbursements)

    fed_tax = _q2(gross_pay * EMP_FEDERAL_TAX_RATE)
    state_tax = _q2(gross_pay * EMP_STATE_TAX_RATE)
    emp_ss = _q2(gross_pay * EMP_SOCIAL_SECURITY_RATE)
    emp_med = _q2(gross_pay * EMP_MEDICARE_RATE)
    employee_taxes = _q2(fed_tax + state_tax + emp_ss + emp_med)

    er_ss = _q2(gross_pay * ER_SOCIAL_SECURITY_RATE)
    er_med = _q2(gross_pay * ER_MEDICARE_RATE)
    er_futa = _q2(gross_pay * ER_FUTA_RATE)
    er_suta = _q2(gross_pay * ER_SUTA_RATE)
    employer_taxes = _q2(er_ss + er_med + er_futa + er_suta)

    net_pay = _q2(gross_pay - employee_taxes + reimbursements)

    item["gross_pay"] = c.money(gross_pay)
    item["net_pay"] = c.money(net_pay)
    item["check_amount"] = c.money(net_pay)
    item["taxes"] = [
        {"name": "Federal Income Tax", "employer": False, "amount": c.money(fed_tax)},
        {"name": "State Income Tax", "employer": False, "amount": c.money(state_tax)},
        {"name": "Social Security", "employer": False, "amount": c.money(emp_ss)},
        {"name": "Medicare", "employer": False, "amount": c.money(emp_med)},
        {"name": "Social Security", "employer": True, "amount": c.money(er_ss)},
        {"name": "Medicare", "employer": True, "amount": c.money(er_med)},
        {"name": "FUTA", "employer": True, "amount": c.money(er_futa)},
        {"name": "SUTA", "employer": True, "amount": c.money(er_suta)},
    ]
    return gross_pay, net_pay, employee_taxes, employer_taxes, reimbursements


def calculate_payroll(ctx: ProviderContext, payroll: Record, *, update_timestamp: bool = True) -> Record:
    """Deterministically recompute every employee line item and payroll ``totals``."""
    divisor = _period_divisor(ctx, payroll)
    total_gross = Decimal("0.00")
    total_net = Decimal("0.00")
    total_emp_tax = Decimal("0.00")
    total_er_tax = Decimal("0.00")
    total_reimb = Decimal("0.00")

    for item in payroll.get("employee_compensations") or []:
        g, n, emp_t, er_t, reimb = _compute_employee_item(ctx, payroll, item, divisor)
        total_gross += g
        total_net += n
        total_emp_tax += emp_t
        total_er_tax += er_t
        total_reimb += reimb

    tax_debit = _q2(total_emp_tax + total_er_tax)
    company_debit = _q2(total_net + tax_debit)

    payroll["totals"] = {
        "company_debit": c.money(company_debit),
        "net_pay_debit": c.money(total_net),
        "tax_debit": c.money(tax_debit),
        "reimbursement_debit": c.money(total_reimb),
        "child_support_debit": "0.00",
        "reimbursements": c.money(total_reimb),
        "net_pay": c.money(total_net),
        "gross_pay": c.money(total_gross),
        "employer_taxes": c.money(total_er_tax),
        "employee_taxes": c.money(total_emp_tax),
        "employee_benefits_deductions": "0.00",
        "owners_draw": "0.00",
        "check_amount": c.money(total_net),
    }
    if update_timestamp:
        payroll["calculated_at"] = isoformat_z(ctx.clock.now())
        payroll["version"] = c.bump_version(ctx, payroll.get("version"))
    payroll["_needs_recalculate"] = False
    return payroll


async def submit_payroll(ctx: ProviderContext, payroll: Record) -> Record:
    """Finalize an unprocessed payroll, mark it processed, and emit ``payroll.processed``."""
    if payroll.get("processed"):
        raise c.gusto_error(
            422,
            "Payroll has already been processed.",
            error_key="payroll_already_processed",
            category="invalid_operation",
            entity_type="Payroll",
            entity_uuid=payroll["payroll_uuid"],
        )

    if payroll.get("_needs_recalculate") or not payroll.get("totals"):
        calculate_payroll(ctx, payroll, update_timestamp=True)

    payroll["processed"] = True
    payroll["processed_date"] = ctx.clock.now().date().isoformat()
    status_meta = dict(payroll.get("payroll_status_meta") or {})
    status_meta["cancellable"] = True
    payroll["payroll_status_meta"] = status_meta
    payroll["version"] = c.bump_version(ctx, payroll.get("version"))

    await c.emit_webhook_event(
        ctx,
        event_type="payroll.processed",
        entity_type="Payroll",
        entity_uuid=payroll["payroll_uuid"],
        resource_uuid=payroll["company_uuid"],
    )
    return payroll
