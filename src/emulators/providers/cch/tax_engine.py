"""Worksheet schema, simulated tax computation engine, and diagnostic rules for CCH Axcess Tax.

All tax rates and formulas in this module are deterministic **simulated** statutory proxies
used strictly for local workflow testing. No real IRS or state filing calculations are made.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100.00")
MAX_FIELD_AMOUNT = Decimal("1000000000000000.00")

# Synthetic EIN/TIN format enforced by diagnostics: 00-000XXXX (fictional reserved prefix).
EIN_PATTERN = re.compile(r"^\d{2}-\d{7}$")
STATE_CODE_PATTERN = re.compile(r"^[A-Z]{2,3}$")
ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SIMULATED_FEDERAL_RATES: dict[str, Decimal] = {
    "1120": Decimal("0.21"),
    "1120-S": Decimal("0.00"),
    "1065": Decimal("0.00"),
    "1040": Decimal("0.24"),
}

SIMULATED_STATE_RATES: dict[str, Decimal] = {
    "AB": Decimal("0.08"),
    "BC": Decimal("0.12"),
    "CA": Decimal("0.0884"),
    "CO": Decimal("0.044"),
    "ENG": Decimal("0.25"),
    "FL": Decimal("0.055"),
    "IL": Decimal("0.095"),
    "MA": Decimal("0.08"),
    "NC": Decimal("0.025"),
    "NS": Decimal("0.14"),
    "NY": Decimal("0.065"),
    "OH": Decimal("0.00"),
    "ON": Decimal("0.115"),
    "OR": Decimal("0.066"),
    "QC": Decimal("0.115"),
    "TX": Decimal("0.00"),
    "WI": Decimal("0.079"),
}
DEFAULT_STATE_RATE = Decimal("0.05")

VALID_FORM_TYPES = ("1120", "1120-S", "1065", "1040")
VALID_ACCOUNTING_METHODS = ("Accrual", "Cash", "Hybrid")
VALID_STATUSES = ("In Progress", "In Review", "Ready for Filing")

INCOME_ADD_FIELDS = (
    "interest_income",
    "dividend_income",
    "capital_gains",
    "other_income",
)

DEDUCTION_FIELDS = (
    "officer_compensation",
    "salaries_wages",
    "repairs_maintenance",
    "bad_debts",
    "rents",
    "taxes_licenses",
    "interest_expense",
    "depreciation",
    "advertising",
    "pension_benefits",
    "other_deductions",
)

WORKSHEET_TREE: list[dict[str, Any]] = [
    {
        "id": "general.basic_info",
        "section": "General",
        "code": "GS-1",
        "title": "Basic Data",
        "description": "Entity identification, synthetic EIN/TIN, tax year, and filing profile.",
        "fields": [
            {"key": "legal_name", "line": "1", "label": "Entity Legal Name", "type": "text"},
            {"key": "ein", "line": "2", "label": "EIN / TIN (Synthetic 00-XXXXXXX)", "type": "text"},
            {
                "key": "form_type",
                "line": "3",
                "label": "Federal Form Type",
                "type": "select",
                "options": list(VALID_FORM_TYPES),
            },
            {"key": "fiscal_year_end", "line": "4", "label": "Fiscal Year End (YYYY-MM-DD)", "type": "text"},
            {
                "key": "accounting_method",
                "line": "5",
                "label": "Accounting Method",
                "type": "select",
                "options": list(VALID_ACCOUNTING_METHODS),
            },
            {"key": "street_address", "line": "6a", "label": "Street Address", "type": "text"},
            {"key": "city", "line": "6b", "label": "City", "type": "text"},
            {"key": "state_code", "line": "6c", "label": "State / Province Code", "type": "text"},
            {"key": "postal_code", "line": "6d", "label": "Postal Code", "type": "text"},
            {"key": "country_code", "line": "6e", "label": "Country Code", "type": "text"},
            {
                "key": "primary_contact_name",
                "line": "7",
                "label": "Primary Officer / Contact",
                "type": "text",
            },
            {"key": "naics_industry", "line": "8", "label": "Principal Business Activity", "type": "text"},
            {
                "key": "inactive_return",
                "line": "9",
                "label": "Inactive / Zero-Activity Return",
                "type": "boolean",
            },
        ],
    },
    {
        "id": "income.gross_receipts",
        "section": "Income",
        "code": "INC-1",
        "title": "Gross Receipts & Other Income",
        "description": "Simulated gross receipts, cost of goods sold, and non-operating income.",
        "fields": [
            {"key": "gross_receipts", "line": "1a", "label": "Gross Receipts or Sales", "type": "currency"},
            {
                "key": "returns_allowances",
                "line": "1b",
                "label": "Returns and Allowances",
                "type": "currency",
            },
            {
                "key": "cost_of_goods_sold",
                "line": "2",
                "label": "Cost of Goods Sold (Form 1125-A)",
                "type": "currency",
            },
            {"key": "interest_income", "line": "5", "label": "Interest Income", "type": "currency"},
            {"key": "dividend_income", "line": "4", "label": "Dividend Income", "type": "currency"},
            {"key": "capital_gains", "line": "8", "label": "Net Capital Gain / (Loss)", "type": "currency"},
            {"key": "other_income", "line": "10", "label": "Other Income", "type": "currency"},
        ],
        "computed": [
            {"key": "net_receipts", "line": "1c", "label": "Balance (Net Receipts)"},
            {"key": "gross_profit", "line": "3", "label": "Gross Profit"},
            {"key": "total_income", "line": "11", "label": "Total Income (Simulated)"},
        ],
    },
    {
        "id": "deductions.operating",
        "section": "Deductions",
        "code": "DED-1",
        "title": "Operating & Officer Deductions",
        "description": "Simulated deductible expenses reducing total income to taxable income.",
        "fields": [
            {
                "key": "officer_compensation",
                "line": "12",
                "label": "Compensation of Officers",
                "type": "currency",
            },
            {"key": "salaries_wages", "line": "13", "label": "Salaries and Wages", "type": "currency"},
            {
                "key": "repairs_maintenance",
                "line": "14",
                "label": "Repairs and Maintenance",
                "type": "currency",
            },
            {"key": "bad_debts", "line": "15", "label": "Bad Debts", "type": "currency"},
            {"key": "rents", "line": "16", "label": "Rents", "type": "currency"},
            {"key": "taxes_licenses", "line": "17", "label": "Taxes and Licenses", "type": "currency"},
            {"key": "interest_expense", "line": "18", "label": "Interest Expense", "type": "currency"},
            {
                "key": "depreciation",
                "line": "20",
                "label": "Depreciation (Sec. 179 / MACRS Sim.)",
                "type": "currency",
            },
            {"key": "advertising", "line": "22", "label": "Advertising", "type": "currency"},
            {
                "key": "pension_benefits",
                "line": "23",
                "label": "Pension & Employee Benefits",
                "type": "currency",
            },
            {"key": "other_deductions", "line": "26", "label": "Other Deductions", "type": "currency"},
        ],
        "computed": [
            {"key": "total_deductions", "line": "27", "label": "Total Deductions (Simulated)"},
            {"key": "net_income_before_floor", "line": "28", "label": "Income / (Loss) Before Tax"},
            {"key": "taxable_income", "line": "30", "label": "Federal Taxable Income (Simulated)"},
        ],
    },
    {
        "id": "credits.estimated",
        "section": "Credits & Payments",
        "code": "CR-1",
        "title": "Estimated Payments & Credits",
        "description": "Simulated federal credits, withholding, and quarterly estimated tax payments.",
        "fields": [
            {
                "key": "rd_credit",
                "line": "CR1",
                "label": "R&D / SR&ED Credit (Simulated)",
                "type": "currency",
            },
            {
                "key": "other_credits",
                "line": "CR2",
                "label": "Other General Business Credits",
                "type": "currency",
            },
            {
                "key": "estimated_payments",
                "line": "PM1",
                "label": "Current-Year Estimated Payments",
                "type": "currency",
            },
            {
                "key": "prior_year_overpayment",
                "line": "PM2",
                "label": "Prior-Year Overpayment Applied",
                "type": "currency",
            },
            {"key": "withholding", "line": "PM3", "label": "Backup / Other Withholding", "type": "currency"},
        ],
        "computed": [
            {"key": "federal_tax_before_credits", "line": "T1", "label": "Federal Tax Before Credits (Sim.)"},
            {"key": "total_credits", "line": "T2", "label": "Total Credits"},
            {"key": "federal_tax_after_credits", "line": "T3", "label": "Net Federal Tax (Simulated)"},
            {"key": "total_payments", "line": "T4", "label": "Total Payments & Withholding"},
            {"key": "federal_balance_due", "line": "T5", "label": "Federal Balance Due / (Overpayment)"},
        ],
    },
    {
        "id": "state.nexus",
        "section": "State",
        "code": "ST-1",
        "title": "State Nexus & Apportionment",
        "description": "Simulated state apportionment percentage, modifications, and proxy tax.",
        "fields": [
            {"key": "filing_state", "line": "S1", "label": "Primary Filing State / Province", "type": "text"},
            {
                "key": "apportionment_pct",
                "line": "S2",
                "label": "Apportionment Percentage (0-100)",
                "type": "percent",
            },
            {"key": "state_additions", "line": "S3", "label": "State Additions", "type": "currency"},
            {"key": "state_subtractions", "line": "S4", "label": "State Subtractions", "type": "currency"},
            {
                "key": "state_estimated_payments",
                "line": "S5",
                "label": "State Estimated Payments",
                "type": "currency",
            },
        ],
        "computed": [
            {"key": "state_rate_pct", "line": "S6", "label": "Simulated State Proxy Rate (%)"},
            {"key": "state_taxable_income", "line": "S7", "label": "State Taxable Income (Simulated)"},
            {"key": "state_tax", "line": "S8", "label": "State Income Tax (Simulated)"},
            {"key": "state_balance_due", "line": "S9", "label": "State Balance Due / (Overpayment)"},
        ],
    },
    {
        "id": "review.signoff",
        "section": "Review",
        "code": "RV-1",
        "title": "Preparer & Reviewer Sign-Off",
        "description": "Internal review documentation and checklist prior to simulated ready status.",
        "fields": [
            {"key": "preparer_notes", "line": "R1", "label": "Preparer Workpaper Notes", "type": "textarea"},
            {"key": "reviewer_notes", "line": "R2", "label": "Reviewer Sign-Off Notes", "type": "textarea"},
            {
                "key": "workpapers_reconciled",
                "line": "R3",
                "label": "Trial Balance Reconciled",
                "type": "boolean",
            },
            {
                "key": "client_organizer_received",
                "line": "R4",
                "label": "Client Organizer Received",
                "type": "boolean",
            },
            {
                "key": "disclosure_reviewed",
                "line": "R5",
                "label": "Simulated-Only Notice Acknowledged",
                "type": "boolean",
            },
        ],
    },
]

WORKSHEET_BY_ID: dict[str, dict[str, Any]] = {ws["id"]: ws for ws in WORKSHEET_TREE}


def to_decimal(value: Any, *, field: str = "value") -> Decimal:
    """Parse a finite numeric value into a two-decimal ``Decimal``."""
    if isinstance(value, bool):
        raise ValueError(f"Field '{field}' must be a number, not boolean.")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Field '{field}' must be a valid decimal number.") from exc
    if not dec.is_finite():
        raise ValueError(f"Field '{field}' must be a finite number.")
    try:
        quantized = dec.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError(f"Field '{field}' exceeds the supported numeric magnitude.") from exc
    return ZERO if quantized == ZERO else quantized


def q2(value: Decimal) -> float:
    quantized = value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    return 0.0 if quantized == ZERO else float(quantized)


def _is_valid_iso_date(value: str) -> bool:
    if not ISO_DATE_PATTERN.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate_worksheet_patch(worksheet_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and coerce incoming worksheet field updates against ``WORKSHEET_TREE``."""
    spec = WORKSHEET_BY_ID.get(worksheet_id)
    if spec is None:
        raise ValueError(f"Unknown worksheet '{worksheet_id}'.")
    field_specs = {f["key"]: f for f in spec["fields"]}
    cleaned: dict[str, Any] = {}
    for key, raw in patch.items():
        if key not in field_specs:
            raise ValueError(f"Unknown field '{key}' on worksheet '{worksheet_id}'.")
        fspec = field_specs[key]
        ftype = fspec["type"]
        if ftype in ("currency", "percent"):
            dec = to_decimal(raw, field=key)
            if abs(dec) > MAX_FIELD_AMOUNT:
                raise ValueError(
                    f"Field '{key}' exceeds the maximum supported magnitude ({MAX_FIELD_AMOUNT})."
                )
            cleaned[key] = q2(dec)
        elif ftype == "boolean":
            if not isinstance(raw, bool):
                raise ValueError(f"Field '{key}' must be a boolean.")
            cleaned[key] = raw
        elif ftype == "select":
            text = str(raw).strip()
            options = fspec.get("options", [])
            if text not in options:
                raise ValueError(f"Field '{key}' must be one of: {', '.join(options)}.")
            cleaned[key] = text
        else:
            if not isinstance(raw, str):
                raise ValueError(f"Field '{key}' must be a string.")
            max_len = 2000 if ftype == "textarea" else 200
            if len(raw) > max_len:
                raise ValueError(f"Field '{key}' exceeds maximum length of {max_len}.")
            cleaned[key] = raw.strip()
    return cleaned


def compute_summary(record: dict[str, Any]) -> dict[str, Any]:
    """Recompute simulated worksheet totals and federal/state tax summary."""
    ws = record["worksheets"]
    general = ws["general.basic_info"]
    income = ws["income.gross_receipts"]
    deductions = ws["deductions.operating"]
    credits = ws["credits.estimated"]
    state = ws["state.nexus"]

    gross_receipts = to_decimal(income.get("gross_receipts", 0), field="gross_receipts")
    returns_allowances = to_decimal(income.get("returns_allowances", 0), field="returns_allowances")
    cogs = to_decimal(income.get("cost_of_goods_sold", 0), field="cost_of_goods_sold")
    net_receipts = gross_receipts - returns_allowances
    gross_profit = net_receipts - cogs
    other_inc = sum((to_decimal(income.get(k, 0), field=k) for k in INCOME_ADD_FIELDS), ZERO)
    total_income = gross_profit + other_inc

    total_deductions = sum((to_decimal(deductions.get(k, 0), field=k) for k in DEDUCTION_FIELDS), ZERO)
    net_income_before_floor = total_income - total_deductions
    taxable_income = max(ZERO, net_income_before_floor)

    form_type = str(general.get("form_type") or record.get("form_type") or "1120")
    fed_rate = SIMULATED_FEDERAL_RATES.get(form_type, Decimal("0.21"))
    federal_tax_before_credits = (taxable_income * fed_rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    rd_credit = to_decimal(credits.get("rd_credit", 0), field="rd_credit")
    other_credits = to_decimal(credits.get("other_credits", 0), field="other_credits")
    total_credits = max(ZERO, rd_credit + other_credits)
    federal_tax_after_credits = max(ZERO, federal_tax_before_credits - total_credits)

    estimated_payments = to_decimal(credits.get("estimated_payments", 0), field="estimated_payments")
    prior_overpay = to_decimal(credits.get("prior_year_overpayment", 0), field="prior_year_overpayment")
    withholding = to_decimal(credits.get("withholding", 0), field="withholding")
    total_payments = estimated_payments + prior_overpay + withholding
    federal_balance_due = federal_tax_after_credits - total_payments

    filing_state = str(state.get("filing_state") or general.get("state_code") or "").upper()
    state_rate = SIMULATED_STATE_RATES.get(filing_state, DEFAULT_STATE_RATE)
    raw_pct = to_decimal(state.get("apportionment_pct", 100), field="apportionment_pct")
    clamped_pct = min(HUNDRED, max(ZERO, raw_pct))
    state_add = to_decimal(state.get("state_additions", 0), field="state_additions")
    state_sub = to_decimal(state.get("state_subtractions", 0), field="state_subtractions")
    state_est = to_decimal(state.get("state_estimated_payments", 0), field="state_estimated_payments")

    apportioned = (taxable_income * (clamped_pct / HUNDRED)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    state_taxable_income = max(ZERO, apportioned + state_add - state_sub)
    state_tax = (state_taxable_income * state_rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    state_balance_due = state_tax - state_est

    total_simulated_tax = federal_tax_after_credits + state_tax
    total_balance_due = federal_balance_due + state_balance_due

    return {
        "simulated": True,
        "filing_enabled": False,
        "calculation_basis": "simulated-flat-proxy",
        "currency": "USD",
        "form_type": form_type,
        "net_receipts": q2(net_receipts),
        "gross_profit": q2(gross_profit),
        "total_income": q2(total_income),
        "total_deductions": q2(total_deductions),
        "net_income_before_floor": q2(net_income_before_floor),
        "taxable_income": q2(taxable_income),
        "federal_rate_pct": q2(fed_rate * HUNDRED),
        "federal_tax_before_credits": q2(federal_tax_before_credits),
        "total_credits": q2(total_credits),
        "federal_tax_after_credits": q2(federal_tax_after_credits),
        "total_payments": q2(total_payments),
        "federal_balance_due": q2(federal_balance_due),
        "filing_state": filing_state,
        "state_rate_pct": q2(state_rate * HUNDRED),
        "apportionment_pct": q2(raw_pct),
        "state_taxable_income": q2(state_taxable_income),
        "state_tax": q2(state_tax),
        "state_balance_due": q2(state_balance_due),
        "total_simulated_tax": q2(total_simulated_tax),
        "total_balance_due": q2(total_balance_due),
    }


def evaluate_diagnostics(record: dict[str, Any], summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Run deterministic diagnostic checks across every worksheet in a return."""
    ws = record["worksheets"]
    general = ws["general.basic_info"]
    income = ws["income.gross_receipts"]
    deductions = ws["deductions.operating"]
    credits = ws["credits.estimated"]
    state = ws["state.nexus"]
    review = ws["review.signoff"]

    diags: list[dict[str, Any]] = []

    def add(
        code: str,
        severity: str,
        worksheet_id: str,
        field: str | None,
        message: str,
    ) -> None:
        diags.append(
            {
                "code": code,
                "severity": severity,
                "blocking": severity == "severe",
                "worksheet_id": worksheet_id,
                "field": field,
                "message": message,
            }
        )

    # Severe diagnostics (block Mark Ready)
    ein = str(general.get("ein") or "").strip()
    if not EIN_PATTERN.match(ein):
        add(
            "DIAG-101",
            "severe",
            "general.basic_info",
            "ein",
            "EIN / TIN is missing or invalid. Enter synthetic format 00-XXXXXXX (e.g. 00-0001001).",
        )

    if not str(general.get("legal_name") or "").strip():
        add(
            "DIAG-102",
            "severe",
            "general.basic_info",
            "legal_name",
            "Entity legal name is required before marking the return ready.",
        )

    fye = str(general.get("fiscal_year_end") or "").strip()
    if not _is_valid_iso_date(fye):
        add(
            "DIAG-103",
            "severe",
            "general.basic_info",
            "fiscal_year_end",
            "Fiscal year end must use ISO date format YYYY-MM-DD.",
        )

    state_code = str(general.get("state_code") or "").strip().upper()
    if not STATE_CODE_PATTERN.match(state_code):
        add(
            "DIAG-104",
            "severe",
            "general.basic_info",
            "state_code",
            "Entity state/province code is missing or invalid (expected 2-3 uppercase letters).",
        )

    if not str(general.get("primary_contact_name") or "").strip():
        add(
            "DIAG-105",
            "severe",
            "general.basic_info",
            "primary_contact_name",
            "Primary officer or client contact name is required.",
        )

    gross_receipts = to_decimal(income.get("gross_receipts", 0))
    returns_allow = to_decimal(income.get("returns_allowances", 0))
    cogs = to_decimal(income.get("cost_of_goods_sold", 0))
    if gross_receipts < ZERO:
        add(
            "DIAG-106",
            "severe",
            "income.gross_receipts",
            "gross_receipts",
            "Gross receipts cannot be negative.",
        )
    if returns_allow < ZERO:
        add(
            "DIAG-107",
            "severe",
            "income.gross_receipts",
            "returns_allowances",
            "Returns and allowances cannot be negative.",
        )
    elif returns_allow > gross_receipts and gross_receipts >= ZERO:
        add(
            "DIAG-108",
            "severe",
            "income.gross_receipts",
            "returns_allowances",
            "Returns and allowances exceed gross receipts.",
        )
    if cogs < ZERO:
        add(
            "DIAG-109",
            "severe",
            "income.gross_receipts",
            "cost_of_goods_sold",
            "Cost of goods sold cannot be negative.",
        )

    for key in DEDUCTION_FIELDS:
        if to_decimal(deductions.get(key, 0)) < ZERO:
            add(
                "DIAG-110",
                "severe",
                "deductions.operating",
                key,
                f"Deduction line '{key}' cannot be negative.",
            )

    for key in ("rd_credit", "other_credits", "estimated_payments", "prior_year_overpayment", "withholding"):
        if to_decimal(credits.get(key, 0)) < ZERO:
            add(
                "DIAG-111",
                "severe",
                "credits.estimated",
                key,
                f"Credit/payment line '{key}' cannot be negative.",
            )

    apportionment = to_decimal(state.get("apportionment_pct", 0))
    if apportionment < ZERO or apportionment > HUNDRED:
        add(
            "DIAG-112",
            "severe",
            "state.nexus",
            "apportionment_pct",
            f"State apportionment percentage ({apportionment}%) must be between 0.00% and 100.00%.",
        )

    filing_state = str(state.get("filing_state") or "").strip().upper()
    if not STATE_CODE_PATTERN.match(filing_state):
        add(
            "DIAG-113",
            "severe",
            "state.nexus",
            "filing_state",
            "Primary filing state/province code is required on worksheet ST-1.",
        )

    if gross_receipts == ZERO and not bool(general.get("inactive_return", False)):
        add(
            "DIAG-114",
            "severe",
            "income.gross_receipts",
            "gross_receipts",
            "Gross receipts are $0.00. Enter activity or flag the return as Inactive on GS-1.",
        )

    if not record.get("preparer_id"):
        add(
            "DIAG-115",
            "severe",
            "review.signoff",
            "preparer_notes",
            "An assigned preparer is required on the return.",
        )

    if not bool(review.get("workpapers_reconciled", False)):
        add(
            "DIAG-116",
            "severe",
            "review.signoff",
            "workpapers_reconciled",
            "Confirm Trial Balance Reconciled on worksheet RV-1 before marking ready.",
        )

    # Warning diagnostics (non-blocking)
    if to_decimal(summary["net_income_before_floor"]) < ZERO:
        add(
            "DIAG-201",
            "warning",
            "deductions.operating",
            "other_deductions",
            "Return shows a simulated net operating loss (NOL). Verify carryforward schedule.",
        )

    fed_after = to_decimal(summary["federal_tax_after_credits"])
    est_pay = to_decimal(summary["total_payments"])
    if fed_after > Decimal("10000.00") and est_pay == ZERO:
        add(
            "DIAG-202",
            "warning",
            "credits.estimated",
            "estimated_payments",
            "Simulated federal tax exceeds $10,000 with $0.00 estimated payments recorded.",
        )

    if not str(review.get("preparer_notes") or "").strip():
        add(
            "DIAG-203",
            "warning",
            "review.signoff",
            "preparer_notes",
            "Preparer workpaper notes are empty.",
        )

    if not bool(review.get("client_organizer_received", False)):
        add(
            "DIAG-204",
            "warning",
            "review.signoff",
            "client_organizer_received",
            "Client tax organizer is not marked received.",
        )

    # Informational diagnostic (always present)
    add(
        "DIAG-301",
        "info",
        "credits.estimated",
        None,
        "Simulated computation only: flat statutory proxy rates applied; no actual IRS or state filing.",
    )

    return diags


def diagnostic_counts(diagnostics: list[dict[str, Any]]) -> dict[str, int]:
    severe = sum(1 for d in diagnostics if d["severity"] == "severe")
    warning = sum(1 for d in diagnostics if d["severity"] == "warning")
    info = sum(1 for d in diagnostics if d["severity"] == "info")
    return {"severe": severe, "warning": warning, "info": info, "blocking": severe}


def recompute_return(record: dict[str, Any]) -> dict[str, Any]:
    """Update ``summary``, ``diagnostics``, and ``diagnostic_counts`` on ``record`` in place."""
    summary = compute_summary(record)
    diagnostics = evaluate_diagnostics(record, summary)
    record["form_type"] = summary["form_type"]
    record["summary"] = summary
    record["diagnostics"] = diagnostics
    record["diagnostic_counts"] = diagnostic_counts(diagnostics)
    record["simulated"] = True
    record["filing_enabled"] = False
    return record
