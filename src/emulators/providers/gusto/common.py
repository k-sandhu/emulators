"""Shared helpers for Gusto auth, RBAC, versioning, envelopes, pagination, and webhooks."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from fastapi import Request

from emulators.core.auth import Grant, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

DEFAULT_API_VERSION = "2025-06-15"
DEFAULT_TOKEN = "gusto_halcyon_local"
DEFAULT_CLIENT_ID = "gusto-halcyon-app"
DEFAULT_CLIENT_SECRET = "gusto-halcyon-secret"
DEFAULT_ADMIN_WORLD_ID = "p025"  # Victoria Hale (CFO, Finance & Operations)
ADMIN_DEPARTMENTS = frozenset({"finance", "exec"})

DEFAULT_SCOPES = [
    "companies:read",
    "companies:write",
    "locations:read",
    "locations:write",
    "departments:read",
    "departments:write",
    "employees:read",
    "employees:write",
    "jobs:read",
    "jobs:write",
    "compensations:read",
    "compensations:write",
    "employee_onboarding:read",
    "employee_onboarding:write",
    "terminations:read",
    "terminations:write",
    "pay_schedules:read",
    "payrolls:read",
    "payrolls:write",
    "payrolls:run",
    "contractors:read",
    "contractors:write",
    "company_benefits:read",
    "company_benefits:write",
    "time_off_policies:read",
    "webhook_subscriptions:read",
    "webhook_subscriptions:write",
]

VALID_PAYMENT_UNITS = frozenset({"Hour", "Week", "Month", "Year", "Paycheck"})
VALID_FLSA_STATUSES = frozenset(
    {
        "Exempt",
        "Salaried Nonexempt",
        "Nonexempt",
        "Owner",
        "Commission Only Exempt",
        "Commission Only Nonexempt",
    }
)
VALID_ONBOARDING_STATUSES = frozenset(
    {
        "onboarding_completed",
        "admin_onboarding_incomplete",
        "self_onboarding_pending_invite",
        "self_onboarding_invited",
        "self_onboarding_invited_started",
        "self_onboarding_invited_overdue",
        "self_onboarding_completed_by_employee",
        "self_onboarding_awaiting_admin_review",
    }
)
VALID_SUBSCRIPTION_TYPES = frozenset(
    {
        "BankAccount",
        "Company",
        "CompanyBenefit",
        "Contractor",
        "ContractorPayment",
        "Employee",
        "EmployeeBenefit",
        "EmployeeJobCompensation",
        "ExternalPayroll",
        "Form",
        "Location",
        "Notification",
        "Payroll",
        "PaySchedule",
        "Signatory",
    }
)

_STATUS_ERROR_MAP: dict[int, tuple[str, str]] = {
    400: ("bad_request", "invalid_request"),
    401: ("unauthorized", "authentication_error"),
    403: ("forbidden", "authorization_error"),
    404: ("not_found", "resource_not_found"),
    405: ("method_not_allowed", "invalid_request"),
    409: ("stale_version", "invalid_attribute_value"),
    422: ("unprocessable_entity", "invalid_attribute_value"),
    429: ("rate_limit_exceeded", "rate_limit"),
}

CENT = Decimal("0.01")
MILLI = Decimal("0.001")


def money(value: Decimal | int | float | str) -> str:
    """Format a numeric value as a 2-decimal Gusto currency string (e.g. ``'1250.00'``)."""
    return f"{to_decimal(value).quantize(CENT, rounding=ROUND_HALF_UP):.2f}"


def hours_str(value: Decimal | int | float | str) -> str:
    """Format hours as a 3-decimal Gusto string (e.g. ``'80.000'``)."""
    return f"{to_decimal(value).quantize(MILLI, rounding=ROUND_HALF_UP):.3f}"


def to_decimal(value: Any, *, field_name: str = "amount") -> Decimal:
    """Parse a numeric value into a ``Decimal``, raising Gusto 422 on invalid input."""
    if isinstance(value, bool):
        raise gusto_error(422, f"{field_name} must be a valid number.", error_key="invalid_attribute_value")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise gusto_error(
            422, f"{field_name} must be a valid decimal number.", error_key="invalid_attribute_value"
        ) from exc
    if not dec.is_finite():
        raise gusto_error(422, f"{field_name} must be finite.", error_key="invalid_attribute_value")
    return dec


def api_version_from_scope(scope: dict[str, Any] | None) -> str:
    """Extract ``X-Gusto-API-Version`` from an ASGI scope, falling back to ``DEFAULT_API_VERSION``."""
    if not scope:
        return DEFAULT_API_VERSION
    for key, raw_val in scope.get("headers") or ():
        if key.lower() == b"x-gusto-api-version":
            val = raw_val.decode("latin-1").strip()
            if val:
                return val
    return DEFAULT_API_VERSION


def api_version_from_request(request: Request) -> str:
    val = (request.headers.get("x-gusto-api-version") or "").strip()
    return val or DEFAULT_API_VERSION


def error_envelope(
    status: int,
    message: str,
    *,
    error_key: str | None = None,
    category: str | None = None,
    entity_type: str | None = None,
    entity_uuid: str | None = None,
) -> dict[str, Any]:
    """Build a Gusto API v1 ``{"errors": [...]}`` error envelope."""
    default_key, default_cat = _STATUS_ERROR_MAP.get(status, ("internal_server_error", "server_error"))
    item: dict[str, Any] = {
        "error_key": error_key or default_key,
        "category": category or default_cat,
        "message": message,
    }
    if entity_type:
        item["entity_type"] = entity_type
    if entity_uuid:
        item["entity_uuid"] = entity_uuid
    return {"errors": [item]}


def gusto_error(
    status: int,
    message: str,
    *,
    error_key: str | None = None,
    category: str | None = None,
    entity_type: str | None = None,
    entity_uuid: str | None = None,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    """Raise an :class:`EmulatorError` formatted with Gusto's wire error envelope."""
    err_headers = dict(headers or {})
    if status == 401 and "WWW-Authenticate" not in err_headers:
        err_headers["WWW-Authenticate"] = "Bearer"
    return EmulatorError(
        status,
        error_envelope(
            status,
            message,
            error_key=error_key,
            category=category,
            entity_type=entity_type,
            entity_uuid=entity_uuid,
        ),
        headers=err_headers,
    )


def bump_version(ctx: ProviderContext, current: str | None = None) -> str:
    """Generate a new deterministic 32-char hex optimistic-concurrency version token."""
    seq = ctx.ids.sequence("gusto_version", start=1)
    return stable_hash("gusto-ver", current or "", seq, ctx.clock.timestamp(), length=32)


def require_version(
    provided: Any,
    expected: str,
    *,
    entity_type: str,
    entity_uuid: str,
) -> None:
    """Enforce Gusto optimistic concurrency via the ``version`` field."""
    if not isinstance(provided, str) or not provided.strip():
        raise gusto_error(
            422,
            "version is required for optimistic concurrency.",
            error_key="missing_attribute",
            category="invalid_attribute_value",
            entity_type=entity_type,
            entity_uuid=entity_uuid,
        )
    if provided.strip() != expected:
        raise gusto_error(
            409,
            "The provided version does not match the current resource version.",
            error_key="stale_version",
            category="invalid_attribute_value",
            entity_type=entity_type,
            entity_uuid=entity_uuid,
        )


def check_optional_version(
    provided: Any,
    expected: str,
    *,
    entity_type: str,
    entity_uuid: str,
) -> None:
    """Validate ``version`` if supplied by the caller; raise 409 on mismatch."""
    if provided is None:
        return
    if not isinstance(provided, str) or provided.strip() != expected:
        raise gusto_error(
            409,
            "The provided version does not match the current resource version.",
            error_key="stale_version",
            category="invalid_attribute_value",
            entity_type=entity_type,
            entity_uuid=entity_uuid,
        )


def parse_bool_param(raw: str | None, name: str) -> bool | None:
    """Parse an optional boolean query parameter (``true``/``false``)."""
    if raw is None or raw == "":
        return None
    lower = raw.strip().lower()
    if lower in ("true", "1", "yes"):
        return True
    if lower in ("false", "0", "no"):
        return False
    raise gusto_error(400, f"Invalid boolean value for '{name}': '{raw}'.")


def parse_includes(request: Request) -> set[str]:
    """Parse Gusto ``include`` query parameters (comma-separated or repeated)."""
    result: set[str] = set()
    for val in request.query_params.getlist("include"):
        for part in val.split(","):
            cleaned = part.strip().lower()
            if cleaned:
                result.add(cleaned)
    for val in request.query_params.getlist("include[]"):
        for part in val.split(","):
            cleaned = part.strip().lower()
            if cleaned:
                result.add(cleaned)
    return result


def paginate(items: list[Any], page: int = 1, per: int = 25) -> tuple[list[Any], dict[str, str]]:
    """Apply Gusto 1-indexed ``page`` / ``per`` pagination and return slice + headers."""
    if page < 1:
        raise gusto_error(400, "page must be >= 1.")
    if per < 1 or per > 100:
        raise gusto_error(400, "per must be between 1 and 100.")
    total = len(items)
    total_pages = max(1, (total + per - 1) // per)
    start = (page - 1) * per
    headers = {
        "X-Page": str(page),
        "X-Per-Page": str(per),
        "X-Total-Count": str(total),
        "X-Total-Pages": str(total_pages),
    }
    return items[start : start + per], headers


# ---------------------------------------------------------------------------
# Identity & Fail-Closed RBAC
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Actor:
    """Authenticated Gusto API principal resolved from a Bearer token."""

    token: str
    client_id: str
    scopes: tuple[str, ...]
    is_admin: bool
    app_only: bool
    is_default_token: bool
    employee: Record | None
    company_uuid: str | None

    @property
    def employee_uuid(self) -> str | None:
        return self.employee["uuid"] if self.employee is not None else None


def default_company(ctx: ProviderContext) -> Record | None:
    """Return the primary seeded Halcyon company record if present."""
    cid = ctx.store.meta.get("company_uuid")
    if cid:
        comp = ctx.store["companies"].get(str(cid))
        if comp is not None:
            return comp
    companies = ctx.store["companies"].values()
    return companies[0] if companies else None


def resolve_employee(ctx: ProviderContext, identifier: str | None) -> Record | None:
    """Resolve an employee by Gusto UUID, world person id, email, or username."""
    if not identifier:
        return None
    needle = str(identifier).strip()
    if not needle:
        return None
    lower = needle.lower()
    for emp in ctx.store["employees"]:
        email = (emp.get("email") or "").strip().lower()
        username = (emp.get("_username") or "").strip().lower()
        if (
            emp["uuid"] == needle
            or emp.get("_world_id") == needle
            or (email and email == lower)
            or (username and username == lower)
        ):
            return emp
    return None


def revoke_employee_grants(ctx: ProviderContext, emp: Record) -> int:
    """Use the same canonical principal as the authorization and token endpoints."""
    return ctx.tokens.revoke_user(emp.get("_world_id") or emp["uuid"])


def is_employee_payroll_admin(emp: Record | None) -> bool:
    """Determine whether an employee holds Payroll Admin privileges."""
    if emp is None or emp.get("terminated"):
        return False
    if emp.get("_is_admin"):
        return True
    dept_id = (emp.get("_department_id") or "").lower()
    return dept_id in ADMIN_DEPARTMENTS


def authenticate(request: Request, ctx: ProviderContext) -> Actor:
    """Validate Bearer authentication and return a fail-closed :class:`Actor`."""
    token = bearer_token(request)
    if not token:
        raise gusto_error(401, "Missing or invalid access token.")

    company = default_company(ctx)
    company_uuid = company["uuid"] if company else None

    expected_default = ctx.setting("TOKEN", DEFAULT_TOKEN)
    grant: Grant | None = ctx.tokens.resolve(token)

    if grant is None:
        # Handle seed_mode="empty" or runtime TOKEN override when grant was not pre-seeded,
        # while still honoring explicit revocation if a grant record exists.
        existing = ctx.tokens.get(token)
        if existing is None and expected_default and token == expected_default:
            primary_emp = resolve_employee(
                ctx, ctx.store.meta.get("primary_admin_world_id") or DEFAULT_ADMIN_WORLD_ID
            )
            if primary_emp is not None and primary_emp.get("terminated"):
                raise gusto_error(401, "Token principal is terminated.")
            if primary_emp is None and len(ctx.store["employees"]) > 0:
                raise gusto_error(401, "Token principal no longer exists.")
            return Actor(
                token=token,
                client_id=DEFAULT_CLIENT_ID,
                scopes=tuple(DEFAULT_SCOPES),
                is_admin=True,
                app_only=False,
                is_default_token=True,
                employee=primary_emp,
                company_uuid=company_uuid,
            )
        if ctx.tokens.is_expired(token):
            raise gusto_error(401, "Access token has expired.")
        raise gusto_error(401, "Invalid or revoked access token.")

    is_default = bool(grant.extra.get("default_token"))
    scopes = tuple(grant.scopes)
    if grant.app_only and not grant.user_id:
        return Actor(
            token=token,
            client_id=grant.client_id,
            scopes=scopes,
            is_admin=True,
            app_only=True,
            is_default_token=is_default,
            employee=None,
            company_uuid=company_uuid,
        )

    emp = resolve_employee(ctx, grant.user_id)
    if emp is None:
        raise gusto_error(401, "Token principal no longer exists.")
    if emp.get("terminated"):
        raise gusto_error(401, "Token principal is terminated.")

    is_admin = is_default or grant.app_only or is_employee_payroll_admin(emp)
    return Actor(
        token=token,
        client_id=grant.client_id,
        scopes=scopes,
        is_admin=is_admin,
        app_only=grant.app_only and not is_default,
        is_default_token=is_default,
        employee=emp,
        company_uuid=company_uuid,
    )


def require_admin(actor: Actor, message: str = "Payroll Admin privileges are required.") -> None:
    """Fail-closed guard requiring Payroll Admin access."""
    if not actor.is_admin:
        raise gusto_error(403, message)


def require_self_or_admin(actor: Actor, employee_uuid: str) -> None:
    """Fail-closed guard allowing Payroll Admins or the employee themselves."""
    if actor.is_admin:
        return
    if actor.employee_uuid != employee_uuid:
        raise gusto_error(403, "You do not have permission to access another employee's records.")


def require_company(ctx: ProviderContext, company_id: str) -> Record:
    comp = ctx.store["companies"].get(company_id)
    if comp is None:
        raise gusto_error(
            404, f"Company '{company_id}' not found.", entity_type="Company", entity_uuid=company_id
        )
    return comp


def require_employee(ctx: ProviderContext, employee_id: str) -> Record:
    emp = ctx.store["employees"].get(employee_id)
    if emp is None:
        raise gusto_error(
            404, f"Employee '{employee_id}' not found.", entity_type="Employee", entity_uuid=employee_id
        )
    return emp


def require_job(ctx: ProviderContext, job_id: str) -> Record:
    job = ctx.store["jobs"].get(job_id)
    if job is None:
        raise gusto_error(404, f"Job '{job_id}' not found.", entity_type="Job", entity_uuid=job_id)
    return job


def require_compensation(ctx: ProviderContext, compensation_id: str) -> Record:
    comp = ctx.store["compensations"].get(compensation_id)
    if comp is None:
        raise gusto_error(
            404,
            f"Compensation '{compensation_id}' not found.",
            entity_type="Compensation",
            entity_uuid=compensation_id,
        )
    return comp


# ---------------------------------------------------------------------------
# Wire Serializers (strip internal fields and hydrate nested collections)
# ---------------------------------------------------------------------------


def _public_copy(rec: Record) -> dict[str, Any]:
    return {k: copy.deepcopy(v) for k, v in rec.items() if k != "id" and not k.startswith("_")}


def serialize_location(loc: Record) -> dict[str, Any]:
    return _public_copy(loc)


def serialize_company(ctx: ProviderContext, comp: Record) -> dict[str, Any]:
    data = _public_copy(comp)
    data["locations"] = [
        serialize_location(loc) for loc in ctx.store["locations"].where(company_uuid=comp["uuid"])
    ]
    return data


def serialize_department(ctx: ProviderContext, dept: Record) -> dict[str, Any]:
    data = _public_copy(dept)
    emps = [
        {"uuid": e["uuid"]}
        for e in ctx.store["employees"].where(company_uuid=dept["company_uuid"])
        if e.get("_department_uuid") == dept["uuid"]
    ]
    data["employees"] = emps
    data["contractors"] = list(dept.get("contractors") or [])
    return data


def serialize_compensation(comp: Record) -> dict[str, Any]:
    return _public_copy(comp)


def serialize_job(
    ctx: ProviderContext, job: Record, *, include_all_compensations: bool = False
) -> dict[str, Any]:
    data = _public_copy(job)
    all_comps = [
        serialize_compensation(c_rec) for c_rec in ctx.store["compensations"].where(job_uuid=job["uuid"])
    ]
    if include_all_compensations:
        data["compensations"] = all_comps
    else:
        cur_uuid = job.get("current_compensation_uuid")
        current = [c_rec for c_rec in all_comps if c_rec["uuid"] == cur_uuid]
        data["compensations"] = current or (all_comps[-1:] if all_comps else [])
    return data


def serialize_termination(term: Record) -> dict[str, Any]:
    return _public_copy(term)


def serialize_employee(
    ctx: ProviderContext, emp: Record, *, include_all_compensations: bool = False
) -> dict[str, Any]:
    data = _public_copy(emp)
    jobs = [
        serialize_job(ctx, j, include_all_compensations=include_all_compensations)
        for j in ctx.store["jobs"].where(employee_uuid=emp["uuid"])
    ]
    terms = [serialize_termination(t) for t in ctx.store["terminations"].where(employee_uuid=emp["uuid"])]
    data["jobs"] = jobs
    data["terminations"] = terms
    return data


def serialize_onboarding_status(ctx: ProviderContext, emp: Record) -> dict[str, Any]:
    status = emp["onboarding_status"]
    completed = status == "onboarding_completed"
    has_job = bool(ctx.store["jobs"].where(employee_uuid=emp["uuid"]))
    has_comp = bool(ctx.store["compensations"].where(employee_uuid=emp["uuid"]))
    return {
        "uuid": emp["uuid"],
        "onboarding_status": status,
        "onboarding_steps": [
            {
                "title": "Add employee's basic information",
                "id": "add_employee",
                "required": True,
                "completed": True,
                "requirements": [],
            },
            {
                "title": "Add employee's job and compensation",
                "id": "compensation_details",
                "required": True,
                "completed": completed or (has_job and has_comp),
                "requirements": ["add_employee"],
            },
            {
                "title": "Add employee's payment method",
                "id": "payment_method",
                "required": True,
                "completed": completed,
                "requirements": ["add_employee"],
            },
            {
                "title": "Add employee's federal taxes",
                "id": "federal_taxes",
                "required": True,
                "completed": completed,
                "requirements": ["add_employee"],
            },
        ],
    }


def serialize_pay_schedule(sched: Record) -> dict[str, Any]:
    return _public_copy(sched)


def serialize_payroll(payroll: Record) -> dict[str, Any]:
    return _public_copy(payroll)


def serialize_contractor(contractor: Record) -> dict[str, Any]:
    return _public_copy(contractor)


def serialize_company_benefit(benefit: Record) -> dict[str, Any]:
    return _public_copy(benefit)


def serialize_time_off_policy(policy: Record) -> dict[str, Any]:
    return _public_copy(policy)


def serialize_webhook_subscription(sub: Record) -> dict[str, Any]:
    return {
        "uuid": sub["uuid"],
        "url": sub["url"],
        "status": sub["status"],
        "subscription_types": list(sub["subscription_types"]),
    }


# ---------------------------------------------------------------------------
# Signed Webhook Dispatch (X-Gusto-Webhook-Signature: HMAC-SHA256 hex)
# ---------------------------------------------------------------------------


async def emit_webhook_event(
    ctx: ProviderContext,
    *,
    event_type: str,
    entity_type: str,
    entity_uuid: str,
    resource_uuid: str | None = None,
    resource_type: str = "Company",
) -> list[dict[str, Any]]:
    """Deliver a signed Gusto webhook event to all verified matching subscriptions."""
    if resource_uuid is None:
        comp = default_company(ctx)
        resource_uuid = comp["uuid"] if comp else ""

    payload = {
        "event_type": event_type,
        "resource_type": resource_type,
        "resource_uuid": resource_uuid,
        "entity_type": entity_type,
        "entity_uuid": entity_uuid,
        "timestamp": ctx.clock.timestamp(),
    }
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    deliveries: list[dict[str, Any]] = []
    for sub in ctx.store["webhook_subscriptions"]:
        if sub.get("status") != "verified":
            continue
        if entity_type not in (sub.get("subscription_types") or []):
            continue
        secret = str(sub.get("_verification_token") or "")

        def _sign(raw: bytes, _attempt: int, key: str = secret) -> dict[str, str]:
            return {"X-Gusto-Webhook-Signature": hmac_sha256_hex(key, raw)}

        delivery = await ctx.webhooks.deliver(
            sub["url"],
            body,
            event_type=event_type,
            sign=_sign,
            metadata={"subscription_uuid": sub["uuid"], "entity_type": entity_type},
        )
        deliveries.append(delivery)
    return deliveries
