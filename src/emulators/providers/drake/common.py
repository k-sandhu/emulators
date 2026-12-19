"""Shared helpers, constants, validation, and fail-closed ACL for the Drake Tax emulator."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.world.model import Person

DEFAULT_TOKEN = "drake_halcyon_local"
DEFAULT_CLIENT_ID = "drake-desktop-shell"
MAX_MONEY = Decimal("999999999999.99")

FILING_STATUSES: dict[str, dict[str, str]] = {
    "single": {"code": "1", "label": "Single"},
    "mfj": {"code": "2", "label": "Married Filing Jointly"},
    "mfs": {"code": "3", "label": "Married Filing Separately"},
    "hoh": {"code": "4", "label": "Head of Household"},
    "qss": {"code": "5", "label": "Qualifying Surviving Spouse"},
}

FILING_STATUS_BY_CODE: dict[str, str] = {meta["code"]: key for key, meta in FILING_STATUSES.items()}

SCREEN_CATALOG: list[dict[str, Any]] = [
    {
        "code": "1",
        "aliases": ["DEMO", "01", "NAME"],
        "title": "Name & Address (Demographics)",
        "category": "General",
        "editable": True,
    },
    {
        "code": "2",
        "aliases": ["DEP", "02", "DEPENDENTS"],
        "title": "Dependents",
        "category": "General",
        "editable": True,
    },
    {
        "code": "W2",
        "aliases": ["10", "W-2", "WAGES"],
        "title": "Form W-2 Wage & Tax Statements",
        "category": "Income",
        "editable": True,
    },
    {
        "code": "12",
        "aliases": ["INT", "DIV", "1099"],
        "title": "Interest & Dividends (1099-INT / 1099-DIV)",
        "category": "Income",
        "editable": True,
    },
    {
        "code": "20",
        "aliases": ["DED", "SCHA", "ADJ"],
        "title": "Deductions & Adjustments",
        "category": "Deductions",
        "editable": True,
    },
    {
        "code": "90",
        "aliases": ["CALC", "1040", "VIEW"],
        "title": "Calculated Form 1040 Summary",
        "category": "Calculation",
        "editable": False,
    },
    {
        "code": "95",
        "aliases": ["DIAG", "EF", "MSG", "NOTES"],
        "title": "Diagnostics & EF Messages",
        "category": "Calculation",
        "editable": False,
    },
    {
        "code": "99",
        "aliases": ["REV", "REVIEW", "READY"],
        "title": "Review Ready & Sign-Off",
        "category": "Review",
        "editable": False,
    },
]

_SCREEN_ALIAS_MAP: dict[str, str] = {}
for _screen in SCREEN_CATALOG:
    _SCREEN_ALIAS_MAP[_screen["code"].upper()] = _screen["code"]
    for _alias in _screen["aliases"]:
        _SCREEN_ALIAS_MAP[_alias.upper()] = _screen["code"]

SSN_RE = re.compile(r"^\d{3}-\d{2}-\d{4}$")
EIN_RE = re.compile(r"^\d{2}-\d{7}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATE_RE = re.compile(r"^[A-Z]{2}$")
ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")


@dataclass(frozen=True, slots=True)
class Actor:
    """Resolved authenticated caller identity and Drake practice permissions."""

    user_id: str | None
    display_name: str
    email: str | None
    job_title: str
    department: str
    role: str  # "tax_admin" | "tax_preparer" | "unauthorized" | "disabled"
    app_only: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "tax_admin"

    @property
    def can_access_practice(self) -> bool:
        return self.role in ("tax_admin", "tax_preparer")

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "email": self.email,
            "job_title": self.job_title,
            "department": self.department,
            "role": self.role,
            "app_only": self.app_only,
            "can_access_practice": self.can_access_practice,
            "can_view_all": self.is_admin,
            "can_prepare": self.can_access_practice,
            "can_review": self.can_access_practice,
        }


def error_envelope(
    status: int,
    code: str,
    message: str,
    *,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "status": status,
        }
    }
    if details:
        body["error"]["details"] = details
    return body


def drake_error(
    status: int,
    code: str,
    message: str,
    *,
    details: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    resp_headers = dict(headers or {})
    if status == 401 and "WWW-Authenticate" not in resp_headers:
        resp_headers["WWW-Authenticate"] = "Bearer"
    return EmulatorError(
        status,
        error_envelope(status, code, message, details=details),
        headers=resp_headers,
    )


def canonical_screen_code(raw: str) -> str | None:
    return _SCREEN_ALIAS_MAP.get(raw.strip().upper())


def normalize_filing_status(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip().lower()
    if cleaned in FILING_STATUSES:
        return cleaned
    return FILING_STATUS_BY_CODE.get(cleaned)


def parse_money(value: Any, field_name: str, *, allow_negative: bool = False) -> Decimal:
    if value is None or value == "":
        return Decimal("0.00")
    if isinstance(value, bool):
        raise drake_error(422, "validation_error", f"Field '{field_name}' must be a numeric amount.")
    try:
        dec = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation as exc:
        raise drake_error(
            422, "validation_error", f"Field '{field_name}' must be a valid decimal amount."
        ) from exc
    if dec.is_nan() or dec.is_infinite():
        raise drake_error(422, "validation_error", f"Field '{field_name}' must be a finite number.")
    if not allow_negative and dec < Decimal("0"):
        raise drake_error(422, "validation_error", f"Field '{field_name}' cannot be negative.")
    try:
        quantized = dec.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise drake_error(
            422, "validation_error", f"Field '{field_name}' is out of range for a decimal amount."
        ) from exc
    if abs(quantized) > MAX_MONEY:
        raise drake_error(
            422,
            "validation_error",
            f"Field '{field_name}' exceeds the maximum allowed amount ({MAX_MONEY}).",
        )
    if quantized == Decimal("0"):
        return Decimal("0.00")
    return quantized


def money_str(value: Decimal | int | float | str) -> str:
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return f"{dec.quantize(Decimal('0.01')):.2f}"


def first_synthetic_employee(ctx: ProviderContext) -> Person | None:
    active = ctx.world.active_employees
    return active[0] if active else (ctx.world.employees[0] if ctx.world.employees else None)


def default_tax_year(ctx: ProviderContext) -> int:
    return ctx.world.anchor.year - 1


def resolve_world_person(ctx: ProviderContext, identifier: str) -> Person | None:
    needle = identifier.strip().lower()
    if not needle:
        return None
    for person in ctx.world.employees:
        if needle in (person.id.lower(), person.email.lower(), person.username.lower()):
            return person
    return None


def classify_person_role(ctx: ProviderContext, person: Person) -> str:
    if not person.active:
        return "disabled"
    first_emp = first_synthetic_employee(ctx)
    if person.is_admin or (first_emp is not None and person.id == first_emp.id):
        return "tax_admin"
    dept = (person.department_id or "").lower()
    title = person.job_title.lower()
    if dept == "tax":
        if person.is_partner or "manager" in title or "director" in title:
            return "tax_admin"
        return "tax_preparer"
    return "unauthorized"


def actor_for_person(ctx: ProviderContext, person: Person) -> Actor:
    dept_name = ""
    if person.department_id:
        try:
            dept_name = ctx.world.department(person.department_id).name
        except KeyError:
            dept_name = person.department_id
    return Actor(
        user_id=person.id,
        display_name=person.display_name,
        email=person.email,
        job_title=person.job_title,
        department=dept_name,
        role=classify_person_role(ctx, person),
        app_only=False,
    )


def authenticate(request: Request, ctx: ProviderContext) -> Actor:
    """Resolve and validate the Bearer token for a Drake API request."""
    token = bearer_token(request)
    if not token:
        raise drake_error(401, "unauthorized", "Missing or malformed Authorization Bearer token.")

    configured_default = ctx.setting("TOKEN", DEFAULT_TOKEN) or DEFAULT_TOKEN
    if token == configured_default:
        first_emp = first_synthetic_employee(ctx)
        if first_emp is not None:
            return actor_for_person(ctx, first_emp)
        return Actor(
            user_id=None,
            display_name="Drake Practice Admin",
            email=None,
            job_title="Practice Administrator",
            department="Tax",
            role="tax_admin",
            app_only=True,
        )

    grant = ctx.tokens.resolve(token)
    if grant is None:
        if ctx.tokens.is_expired(token):
            raise drake_error(401, "token_expired", "Access token has expired.")
        raise drake_error(401, "unauthorized", "Invalid or revoked Bearer access token.")

    if grant.app_only and grant.user_id is None:
        return Actor(
            user_id=None,
            display_name="Drake System Service",
            email=None,
            job_title="System",
            department="Tax",
            role="tax_admin",
            app_only=True,
        )

    if not grant.user_id:
        raise drake_error(401, "unauthorized", "Access token is not bound to a valid employee.")

    person = resolve_world_person(ctx, grant.user_id)
    if person is None:
        raise drake_error(401, "unauthorized", f"Unknown employee principal '{grant.user_id}'.")

    actor = actor_for_person(ctx, person)
    if actor.role == "disabled":
        raise drake_error(
            403,
            "account_disabled",
            f"Employee account '{person.id}' is inactive and cannot access Drake Tax.",
        )
    return actor


def require_practice_access(actor: Actor) -> None:
    if not actor.can_access_practice:
        raise drake_error(
            403,
            "forbidden",
            f"User '{actor.user_id}' ({actor.department or 'Non-Tax'}) is not authorized for Drake Tax practice access.",
        )


def can_access_return(actor: Actor, record: dict[str, Any]) -> bool:
    if actor.is_admin:
        return True
    if not actor.can_access_practice or actor.user_id is None:
        return False
    allowed = {
        record.get("assigned_preparer_id"),
        record.get("reviewer_id"),
        *(record.get("shared_with_ids") or []),
    }
    return actor.user_id in allowed


def require_return_access(actor: Actor, record: dict[str, Any]) -> None:
    require_practice_access(actor)
    if not can_access_return(actor, record):
        raise drake_error(
            403,
            "forbidden",
            f"Preparer '{actor.user_id}' does not have delegated access to return '{record['id']}'.",
        )


def list_preparer_directory(ctx: ProviderContext) -> list[dict[str, Any]]:
    """Return deterministic directory of Halcyon employees with their Drake access role."""
    stored = ctx.store.collection("preparers").values()
    if stored:
        return copy.deepcopy(stored)
    entries: list[dict[str, Any]] = []
    for emp in ctx.world.active_employees:
        actor = actor_for_person(ctx, emp)
        entries.append(
            {
                "id": emp.id,
                "display_name": emp.display_name,
                "email": emp.email,
                "job_title": emp.job_title,
                "department": actor.department,
                "role": actor.role,
            }
        )
    return entries


def append_audit(
    ctx: ProviderContext,
    record: dict[str, Any],
    actor: Actor,
    action: str,
    summary: str,
) -> None:
    log = record.setdefault("audit_log", [])
    log.append(
        {
            "timestamp": ctx.clock.now().isoformat(),
            "actor_id": actor.user_id or "system",
            "actor_name": actor.display_name,
            "action": action,
            "summary": summary,
        }
    )
    if len(log) > 50:
        del log[:-50]
