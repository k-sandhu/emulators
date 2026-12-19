"""Deterministic simulated Form 1040 calculation and Drake-style diagnostics engine.

This module implements a simplified, deterministic federal individual 1040 simulation for
local testing and workflow emulation only. It is NOT official IRS tax calculation logic,
does not constitute tax advice, and never transmits or files returns.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from emulators.providers.drake import common as c

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
SALT_CAP = Decimal("10000.00")
SS_WAGE_CAP = Decimal("176100.00")
SS_RATE = Decimal("0.062")
CTC_PER_CHILD = Decimal("2000.00")

# Simplified 2025-style simulated standard deductions.
STANDARD_DEDUCTION: dict[str, Decimal] = {
    "single": Decimal("15000.00"),
    "mfs": Decimal("15000.00"),
    "hoh": Decimal("22500.00"),
    "mfj": Decimal("30000.00"),
    "qss": Decimal("30000.00"),
}

# Simplified 2025-style simulated progressive ordinary income brackets: (upper_bound | None, rate).
TAX_BRACKETS: dict[str, list[tuple[Decimal | None, Decimal]]] = {
    "single": [
        (Decimal("11925"), Decimal("0.10")),
        (Decimal("48475"), Decimal("0.12")),
        (Decimal("103350"), Decimal("0.22")),
        (Decimal("197300"), Decimal("0.24")),
        (Decimal("250525"), Decimal("0.32")),
        (Decimal("626350"), Decimal("0.35")),
        (None, Decimal("0.37")),
    ],
    "mfs": [
        (Decimal("11925"), Decimal("0.10")),
        (Decimal("48475"), Decimal("0.12")),
        (Decimal("103350"), Decimal("0.22")),
        (Decimal("197300"), Decimal("0.24")),
        (Decimal("250525"), Decimal("0.32")),
        (Decimal("375800"), Decimal("0.35")),
        (None, Decimal("0.37")),
    ],
    "hoh": [
        (Decimal("17000"), Decimal("0.10")),
        (Decimal("64850"), Decimal("0.12")),
        (Decimal("103350"), Decimal("0.22")),
        (Decimal("197300"), Decimal("0.24")),
        (Decimal("250500"), Decimal("0.32")),
        (Decimal("626350"), Decimal("0.35")),
        (None, Decimal("0.37")),
    ],
    "mfj": [
        (Decimal("23850"), Decimal("0.10")),
        (Decimal("96950"), Decimal("0.12")),
        (Decimal("206700"), Decimal("0.22")),
        (Decimal("394600"), Decimal("0.24")),
        (Decimal("501050"), Decimal("0.32")),
        (Decimal("751600"), Decimal("0.35")),
        (None, Decimal("0.37")),
    ],
    "qss": [
        (Decimal("23850"), Decimal("0.10")),
        (Decimal("96950"), Decimal("0.12")),
        (Decimal("206700"), Decimal("0.22")),
        (Decimal("394600"), Decimal("0.24")),
        (Decimal("501050"), Decimal("0.32")),
        (Decimal("751600"), Decimal("0.35")),
        (None, Decimal("0.37")),
    ],
}


def _d(value: Any) -> Decimal:
    if value is None or value == "":
        return ZERO
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def _compute_progressive_tax(taxable_income: Decimal, filing_status: str) -> tuple[Decimal, Decimal]:
    if taxable_income <= ZERO:
        return ZERO, Decimal("10.0")
    brackets = TAX_BRACKETS.get(filing_status, TAX_BRACKETS["single"])
    lower = ZERO
    total_tax = ZERO
    marginal = Decimal("0.10")
    for upper, rate in brackets:
        marginal = rate
        if upper is None or taxable_income <= upper:
            chunk = taxable_income - lower
            if chunk > ZERO:
                total_tax += chunk * rate
            break
        chunk = upper - lower
        if chunk > ZERO:
            total_tax += chunk * rate
        lower = upper
    tax_rounded = total_tax.quantize(CENT, rounding=ROUND_HALF_UP)
    marginal_pct = (marginal * Decimal("100")).quantize(Decimal("0.1"))
    return tax_rounded, marginal_pct


def compute_calculation(record: dict[str, Any]) -> dict[str, Any]:
    """Compute simulated Form 1040 totals from return screens."""
    screens = record.get("screens") or {}
    demo = screens.get("1") or {}
    dependents = screens.get("2") or []
    w2_list = screens.get("W2") or []
    int_div = screens.get("12") or {}
    ded = screens.get("20") or {}

    filing_status = c.normalize_filing_status(demo.get("filing_status")) or "single"

    wages = sum((_d(w.get("box1_wages")) for w in w2_list), ZERO)
    w2_fed_withheld = sum((_d(w.get("box2_federal_withheld")) for w in w2_list), ZERO)
    ss_wages = sum((_d(w.get("box3_ss_wages")) for w in w2_list), ZERO)
    ss_tax = sum((_d(w.get("box4_ss_tax")) for w in w2_list), ZERO)
    medicare_wages = sum((_d(w.get("box5_medicare_wages")) for w in w2_list), ZERO)
    medicare_tax = sum((_d(w.get("box6_medicare_tax")) for w in w2_list), ZERO)
    state_withheld = sum((_d(w.get("box17_state_tax")) for w in w2_list), ZERO)

    taxable_interest = _d(int_div.get("taxable_interest"))
    qualified_dividends = _d(int_div.get("qualified_dividends"))
    ordinary_dividends = _d(int_div.get("ordinary_dividends"))
    other_fed_withheld = _d(int_div.get("federal_tax_withheld"))

    total_income = (wages + taxable_interest + ordinary_dividends).quantize(CENT)

    ira_ded = _d(ded.get("ira_deduction"))
    hsa_ded = _d(ded.get("hsa_deduction"))
    educator_ded = _d(ded.get("educator_expenses"))
    adjustments = (ira_ded + hsa_ded + educator_ded).quantize(CENT)

    agi = max(ZERO, total_income - adjustments).quantize(CENT)

    std_ded = STANDARD_DEDUCTION.get(filing_status, STANDARD_DEDUCTION["single"])
    salt_raw = _d(ded.get("state_local_taxes"))
    salt_capped = min(salt_raw, SALT_CAP)
    mortgage_interest = _d(ded.get("mortgage_interest"))
    charitable = _d(ded.get("charitable_contributions"))
    medical_ded = _d(ded.get("medical_deductible"))
    itemized_total = (salt_capped + mortgage_interest + charitable + medical_ded).quantize(CENT)

    election = str(ded.get("deduction_method") or "auto").lower()
    if election == "standard":
        deduction_used = "standard"
        line_12 = std_ded
    elif election == "itemized" or itemized_total > std_ded:
        deduction_used = "itemized"
        line_12 = itemized_total
    else:
        deduction_used = "standard"
        line_12 = std_ded

    taxable_income = max(ZERO, agi - line_12).quantize(CENT)
    gross_tax, marginal_rate = _compute_progressive_tax(taxable_income, filing_status)

    eligible_children = sum(1 for dep in dependents if dep.get("child_tax_credit_eligible"))
    ctc_raw = CTC_PER_CHILD * Decimal(eligible_children)
    phaseout_threshold = Decimal("400000.00") if filing_status == "mfj" else Decimal("200000.00")
    if agi > phaseout_threshold and ctc_raw > ZERO:
        excess_thousands = int(((agi - phaseout_threshold) + Decimal("999.99")) // Decimal("1000"))
        ctc_after_phaseout = max(ZERO, ctc_raw - Decimal(excess_thousands * 50))
    else:
        ctc_after_phaseout = ctc_raw
    child_tax_credit = min(gross_tax, ctc_after_phaseout).quantize(CENT)

    total_tax = max(ZERO, gross_tax - child_tax_credit).quantize(CENT)
    total_withholding = (w2_fed_withheld + other_fed_withheld).quantize(CENT)
    estimated_payments = _d(ded.get("estimated_tax_payments"))
    total_payments = (total_withholding + estimated_payments).quantize(CENT)

    if total_payments >= total_tax:
        refund = (total_payments - total_tax).quantize(CENT)
        amount_owed = ZERO
        outcome = "refund" if refund > ZERO else "even"
    else:
        refund = ZERO
        amount_owed = (total_tax - total_payments).quantize(CENT)
        outcome = "balance_due"

    rate_pct = (total_tax / agi) * Decimal("100") if agi > ZERO else ZERO
    effective_rate = rate_pct.quantize(CENT, rounding=ROUND_HALF_UP)

    return {
        "simulated": True,
        "disclaimer": "Simulated local 1040 calculation for testing only. Not tax advice or official IRS filing.",
        "tax_year": record.get("tax_year"),
        "filing_status": filing_status,
        "filing_status_label": c.FILING_STATUSES[filing_status]["label"],
        "w2_count": len(w2_list),
        "dependent_count": len(dependents),
        "eligible_child_count": eligible_children,
        "deduction_method_requested": election,
        "deduction_method_used": deduction_used,
        "standard_deduction": c.money_str(std_ded),
        "itemized_deduction": c.money_str(itemized_total),
        "salt_capped": c.money_str(salt_capped),
        "lines": {
            "line_1a_wages": c.money_str(wages),
            "line_2b_taxable_interest": c.money_str(taxable_interest),
            "line_3a_qualified_dividends": c.money_str(qualified_dividends),
            "line_3b_ordinary_dividends": c.money_str(ordinary_dividends),
            "line_9_total_income": c.money_str(total_income),
            "line_10_adjustments": c.money_str(adjustments),
            "line_11_agi": c.money_str(agi),
            "line_12_deduction": c.money_str(line_12),
            "line_15_taxable_income": c.money_str(taxable_income),
            "line_16_tax": c.money_str(gross_tax),
            "line_19_child_tax_credit": c.money_str(child_tax_credit),
            "line_24_total_tax": c.money_str(total_tax),
            "line_25a_w2_withholding": c.money_str(w2_fed_withheld),
            "line_25b_other_withholding": c.money_str(other_fed_withheld),
            "line_25d_total_withholding": c.money_str(total_withholding),
            "line_26_estimated_payments": c.money_str(estimated_payments),
            "line_33_total_payments": c.money_str(total_payments),
            "line_34_refund": c.money_str(refund),
            "line_37_amount_owed": c.money_str(amount_owed),
        },
        "payroll_summary": {
            "ss_wages": c.money_str(ss_wages),
            "ss_tax": c.money_str(ss_tax),
            "medicare_wages": c.money_str(medicare_wages),
            "medicare_tax": c.money_str(medicare_tax),
            "state_withheld": c.money_str(state_withheld),
        },
        "rates": {
            "effective_tax_rate_pct": f"{effective_rate:.2f}",
            "marginal_bracket_pct": f"{marginal_rate:.1f}",
        },
        "outcome": outcome,
    }


def _diag(
    code: str,
    severity: str,
    screen: str,
    message: str,
    *,
    field: str | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "screen": screen,
        "field": field,
        "message": message,
        "blocking": severity == "error",
    }


def evaluate_diagnostics(
    record: dict[str, Any],
    calculation: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Produce Drake-style EF diagnostics, warnings, and informational notes."""
    screens = record.get("screens") or {}
    demo = screens.get("1") or {}
    dependents = screens.get("2") or []
    w2_list = screens.get("W2") or []
    int_div = screens.get("12") or {}
    ded = screens.get("20") or {}

    calc = calculation or compute_calculation(record)
    items: list[dict[str, Any]] = []

    # Screen 1 — Demographics checks
    if not str(demo.get("first_name") or "").strip() or not str(demo.get("last_name") or "").strip():
        items.append(
            _diag(
                "EF-0101",
                "error",
                "1",
                "Taxpayer legal first name and last name are required on Screen 1.",
                field="first_name",
            )
        )

    ssn = str(demo.get("ssn") or "").strip()
    if not c.SSN_RE.match(ssn):
        items.append(
            _diag(
                "EF-0102",
                "error",
                "1",
                "Taxpayer synthetic SSN must use XXX-XX-XXXX format on Screen 1.",
                field="ssn",
            )
        )

    dob = str(demo.get("date_of_birth") or "").strip()
    if not c.DATE_RE.match(dob):
        items.append(
            _diag(
                "EF-0103",
                "error",
                "1",
                "Taxpayer date of birth (YYYY-MM-DD) is required on Screen 1.",
                field="date_of_birth",
            )
        )

    street = str(demo.get("street") or "").strip()
    city = str(demo.get("city") or "").strip()
    state = str(demo.get("state") or "").strip().upper()
    zip_code = str(demo.get("zip_code") or "").strip()
    if not (street and city and c.STATE_RE.match(state) and c.ZIP_RE.match(zip_code)):
        items.append(
            _diag(
                "EF-0104",
                "error",
                "1",
                "Complete US mailing address (street, city, 2-letter state, 5-digit ZIP) is required on Screen 1.",
                field="street",
            )
        )

    filing_status = c.normalize_filing_status(demo.get("filing_status"))
    if filing_status is None:
        items.append(
            _diag(
                "EF-0107",
                "error",
                "1",
                "Valid filing status code (1-5) is required on Screen 1.",
                field="filing_status",
            )
        )
    elif filing_status in ("mfj", "mfs"):
        sp_first = str(demo.get("spouse_first_name") or "").strip()
        sp_last = str(demo.get("spouse_last_name") or "").strip()
        sp_ssn = str(demo.get("spouse_ssn") or "").strip()
        if not (sp_first and sp_last and c.SSN_RE.match(sp_ssn)):
            items.append(
                _diag(
                    "EF-0105",
                    "error",
                    "1",
                    "Filing status is Married; spouse name and synthetic SSN (XXX-XX-XXXX) are required on Screen 1.",
                    field="spouse_ssn",
                )
            )
    elif filing_status == "hoh" and len(dependents) == 0:
        items.append(
            _diag(
                "EF-0106",
                "error",
                "2",
                "Head of Household filing status requires at least one qualifying dependent on Screen 2.",
                field="dependents",
            )
        )

    # Screen 2 — Dependents checks
    for idx, dep in enumerate(dependents, start=1):
        d_first = str(dep.get("first_name") or "").strip()
        d_last = str(dep.get("last_name") or "").strip()
        d_rel = str(dep.get("relationship") or "").strip()
        d_ssn = str(dep.get("ssn") or "").strip()
        if not (d_first and d_last and d_rel and c.SSN_RE.match(d_ssn)):
            items.append(
                _diag(
                    "EF-0201",
                    "error",
                    "2",
                    f"Dependent #{idx} requires first name, last name, relationship, and synthetic SSN.",
                    field=f"dependents[{idx - 1}]",
                )
            )

    # Screen W2 — Form W-2 checks
    if not w2_list:
        items.append(
            _diag(
                "WRN-1001",
                "warning",
                "W2",
                "No Form W-2 statements entered. Verify taxpayer had zero wage income for the tax year.",
                field="W2",
            )
        )
    for idx, w2 in enumerate(w2_list, start=1):
        emp_name = str(w2.get("employer_name") or "").strip()
        emp_ein = str(w2.get("employer_ein") or "").strip()
        if not emp_name or not c.EIN_RE.match(emp_ein):
            items.append(
                _diag(
                    "EF-1001",
                    "error",
                    "W2",
                    f"W-2 #{idx} requires Employer Name and valid EIN (XX-XXXXXXX).",
                    field=f"W2[{idx - 1}].employer_ein",
                )
            )
        box1 = _d(w2.get("box1_wages"))
        box2 = _d(w2.get("box2_federal_withheld"))
        box3 = _d(w2.get("box3_ss_wages"))
        box4 = _d(w2.get("box4_ss_tax"))
        if box1 < ZERO or box2 < ZERO:
            items.append(
                _diag(
                    "EF-1002",
                    "error",
                    "W2",
                    f"W-2 #{idx} Box 1 wages and Box 2 federal withholding cannot be negative.",
                    field=f"W2[{idx - 1}].box1_wages",
                )
            )
        elif box2 > box1:
            items.append(
                _diag(
                    "EF-1003",
                    "error",
                    "W2",
                    f"W-2 #{idx} Box 2 federal withholding (${c.money_str(box2)}) exceeds Box 1 wages (${c.money_str(box1)}).",
                    field=f"W2[{idx - 1}].box2_federal_withheld",
                )
            )
        if box1 > Decimal("15000.00") and box2 == ZERO:
            items.append(
                _diag(
                    "WRN-1002",
                    "warning",
                    "W2",
                    f"W-2 #{idx} reports Box 1 wages of ${c.money_str(box1)} with $0.00 federal tax withheld.",
                    field=f"W2[{idx - 1}].box2_federal_withheld",
                )
            )
        if box3 > ZERO:
            expected_ss = (min(box3, SS_WAGE_CAP) * SS_RATE).quantize(CENT, rounding=ROUND_HALF_UP)
            if abs(box4 - expected_ss) > Decimal("25.00"):
                items.append(
                    _diag(
                        "WRN-1003",
                        "warning",
                        "W2",
                        f"W-2 #{idx} Box 4 Social Security tax (${c.money_str(box4)}) differs from expected 6.2% (${c.money_str(expected_ss)}).",
                        field=f"W2[{idx - 1}].box4_ss_tax",
                    )
                )

    # Screen 12 — Interest & Dividends checks
    qual_div = _d(int_div.get("qualified_dividends"))
    ord_div = _d(int_div.get("ordinary_dividends"))
    if qual_div > ord_div:
        items.append(
            _diag(
                "EF-1201",
                "error",
                "12",
                "Qualified dividends (Line 3a) cannot exceed ordinary dividends (Line 3b) on Screen 12.",
                field="qualified_dividends",
            )
        )

    # Screen 20 — Deductions advisory
    if _d(ded.get("state_local_taxes")) > SALT_CAP:
        items.append(
            _diag(
                "WRN-2001",
                "warning",
                "20",
                "State and local taxes (SALT) exceed the $10,000.00 simulated cap and have been limited.",
                field="state_local_taxes",
            )
        )

    # Calculation warnings & informational notes
    amount_owed = _d(calc["lines"]["line_37_amount_owed"])
    if amount_owed >= Decimal("1000.00"):
        items.append(
            _diag(
                "WRN-9001",
                "warning",
                "90",
                f"Simulated balance due is ${c.money_str(amount_owed)} (>= $1,000.00). Review withholding or estimated payments.",
                field="line_37_amount_owed",
            )
        )

    items.append(
        _diag(
            "INF-9001",
            "info",
            "90",
            (
                f"Using {calc['deduction_method_used']} deduction of ${calc['lines']['line_12_deduction']} "
                f"(standard ${calc['standard_deduction']} vs itemized ${calc['itemized_deduction']})."
            ),
        )
    )
    items.append(
        _diag(
            "INF-9901",
            "info",
            "99",
            "Local Drake Tax simulator only — no actual IRS e-filing transmission or tax advice.",
        )
    )
    return items


def diagnostics_summary(record: dict[str, Any]) -> dict[str, Any]:
    diags = record.get("diagnostics") or []
    errors = [d for d in diags if d.get("severity") == "error"]
    warnings = [d for d in diags if d.get("severity") == "warning"]
    infos = [d for d in diags if d.get("severity") == "info"]
    dirty = bool(record.get("dirty"))
    return {
        "return_id": record["id"],
        "dirty": dirty,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "info_count": len(infos),
        "blocking_errors": len(errors),
        "can_mark_review_ready": (not dirty) and len(errors) == 0,
        "diagnostics": diags,
    }
