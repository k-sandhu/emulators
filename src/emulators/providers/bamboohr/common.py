"""Shared helpers for BambooHR auth, fail-closed RBAC, XML/JSON rendering, and webhooks."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

DEFAULT_API_KEY = "bhr_halcyon_admin_local"
DEFAULT_MANAGER_API_KEY = "bhr_halcyon_manager_local"
DEFAULT_EMPLOYEE_API_KEY = "bhr_halcyon_employee_local"

DEFAULT_ADMIN_WORLD_ID = "p031"  # Olivia Grant (Head of People & Culture)
DEFAULT_MANAGER_WORLD_ID = "p005"  # Sofia Alvarez (Senior Audit Manager)
DEFAULT_EMPLOYEE_WORLD_ID = "p007"  # Aisha Bello (Senior Audit Associate)

HR_ADMIN_DEPARTMENTS = frozenset({"people", "exec"})

# Public company directory fields visible to all authenticated active employees.
PUBLIC_DIRECTORY_FIELDS: tuple[str, ...] = (
    "id",
    "displayName",
    "firstName",
    "lastName",
    "preferredName",
    "fullName1",
    "fullName2",
    "jobTitle",
    "workPhone",
    "mobilePhone",
    "workEmail",
    "department",
    "location",
    "division",
    "pronouns",
    "workPhoneExtension",
    "supervisor",
    "supervisorId",
    "supervisorEId",
    "supervisorEmail",
    "photoUploaded",
    "photoUrl",
    "employeeNumber",
    "status",
    "hireDate",
)
PUBLIC_DIRECTORY_FIELD_SET = frozenset(PUBLIC_DIRECTORY_FIELDS)

# Fields strictly restricted to HR Admin and the employee themselves (denied even to direct managers).
STRICT_PRIVATE_FIELDS = frozenset(
    {
        "ssn",
        "sin",
        "dateOfBirth",
        "homeEmail",
        "address1",
        "city",
        "state",
        "zipCode",
        "country",
        "bankAccount",
        "routingNumber",
    }
)

# Compensation & sensitive fields restricted in custom reports and on unrelated employees.
SENSITIVE_FIELDS = frozenset(
    {
        "payRate",
        "payType",
        "payPer",
        "payPeriod",
        "payChangeReason",
        "payGroup",
        "payGroupId",
        "flsaCode",
        "currency",
        "compensation",
        "terminationDate",
        "employmentHistoryStatus",
        *STRICT_PRIVATE_FIELDS,
    }
)

# Fields an employee is allowed to edit on their own profile via POST /employees/{id}.
SELF_SERVICE_FIELDS = frozenset(
    {
        "preferredName",
        "mobilePhone",
        "workPhone",
        "workPhoneExtension",
        "homeEmail",
        "address1",
        "city",
        "state",
        "zipCode",
        "country",
        "pronouns",
    }
)

# Table name (BambooHR wire name) -> store collection name.
TABLE_COLLECTIONS: dict[str, str] = {
    "jobInfo": "job_info",
    "compensation": "compensations",
    "employmentStatus": "employment_status",
    "emergencyContacts": "emergency_contacts",
}

# Canonical BambooHR metadata fields returned by GET /meta/fields and /webhooks/monitor_fields.
META_FIELDS: tuple[dict[str, Any], ...] = (
    {"id": 1, "type": "text", "name": "First Name", "alias": "firstName"},
    {"id": 2, "type": "text", "name": "Last Name", "alias": "lastName"},
    {"id": 3, "type": "text", "name": "Display Name", "alias": "displayName"},
    {"id": 4, "type": "text", "name": "Preferred Name", "alias": "preferredName"},
    {"id": 5, "type": "email", "name": "Work Email", "alias": "workEmail"},
    {"id": 6, "type": "email", "name": "Home Email", "alias": "homeEmail"},
    {"id": 7, "type": "list", "name": "Job Title", "alias": "jobTitle"},
    {"id": 8, "type": "list", "name": "Department", "alias": "department"},
    {"id": 9, "type": "list", "name": "Division", "alias": "division"},
    {"id": 10, "type": "list", "name": "Location", "alias": "location"},
    {"id": 11, "type": "employee", "name": "Reporting To", "alias": "supervisor"},
    {"id": 12, "type": "employee", "name": "Supervisor ID", "alias": "supervisorId"},
    {"id": 13, "type": "phone", "name": "Work Phone", "alias": "workPhone"},
    {"id": 14, "type": "phone", "name": "Mobile Phone", "alias": "mobilePhone"},
    {"id": 15, "type": "text", "name": "Work Ext.", "alias": "workPhoneExtension"},
    {"id": 16, "type": "date", "name": "Hire Date", "alias": "hireDate"},
    {"id": 17, "type": "date", "name": "Termination Date", "alias": "terminationDate"},
    {"id": 18, "type": "status", "name": "Status", "alias": "status"},
    {"id": 19, "type": "list", "name": "Employment Status", "alias": "employmentHistoryStatus"},
    {"id": 20, "type": "text", "name": "Employee #", "alias": "employeeNumber"},
    {"id": 21, "type": "text", "name": "Pronouns", "alias": "pronouns"},
    {"id": 22, "type": "date", "name": "Birth Date", "alias": "dateOfBirth"},
    {"id": 23, "type": "ssn", "name": "SSN", "alias": "ssn"},
    {"id": 24, "type": "text", "name": "Street 1", "alias": "address1"},
    {"id": 25, "type": "text", "name": "City", "alias": "city"},
    {"id": 26, "type": "state", "name": "State", "alias": "state"},
    {"id": 27, "type": "text", "name": "ZIP Code", "alias": "zipCode"},
    {"id": 28, "type": "country", "name": "Country", "alias": "country"},
    {"id": 29, "type": "currency", "name": "Pay rate", "alias": "payRate"},
    {"id": 30, "type": "list", "name": "Pay type", "alias": "payType"},
    {"id": 31, "type": "list", "name": "Pay per", "alias": "payPer"},
    {"id": 32, "type": "list", "name": "Pay schedule", "alias": "payPeriod"},
    {"id": 33, "type": "list", "name": "FLSA Code", "alias": "flsaCode"},
    {"id": 34, "type": "list", "name": "Currency", "alias": "currency"},
    {"id": 35, "type": "time_off", "name": "Time Off", "alias": "timeOff"},
)
META_FIELD_BY_ALIAS: dict[str, dict[str, Any]] = {f["alias"]: f for f in META_FIELDS}

DIRECTORY_FIELD_SPEC: tuple[dict[str, str], ...] = (
    {"id": "displayName", "type": "text", "name": "Display Name"},
    {"id": "firstName", "type": "text", "name": "First Name"},
    {"id": "lastName", "type": "text", "name": "Last Name"},
    {"id": "preferredName", "type": "text", "name": "Preferred Name"},
    {"id": "jobTitle", "type": "list", "name": "Job Title"},
    {"id": "workPhone", "type": "phone", "name": "Work Phone"},
    {"id": "mobilePhone", "type": "phone", "name": "Mobile Phone"},
    {"id": "workEmail", "type": "email", "name": "Work Email"},
    {"id": "department", "type": "list", "name": "Department"},
    {"id": "location", "type": "list", "name": "Location"},
    {"id": "division", "type": "list", "name": "Division"},
    {"id": "pronouns", "type": "text", "name": "Pronouns"},
    {"id": "workPhoneExtension", "type": "text", "name": "Work Ext."},
    {"id": "supervisor", "type": "employee", "name": "Reporting To"},
    {"id": "supervisorId", "type": "employee", "name": "Supervisor ID"},
    {"id": "photoUploaded", "type": "bool", "name": "Photo Uploaded"},
    {"id": "photoUrl", "type": "url", "name": "Photo URL"},
)

STATUS_MESSAGES: dict[int, str] = {
    400: "Bad Request",
    401: "Unauthorized: Invalid or missing API key or access token.",
    403: "Forbidden: You do not have permission to access this resource.",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


def wants_xml(request: Request | None) -> bool:
    """Return True only when the client explicitly asks for XML instead of JSON."""
    if request is None:
        return False
    accept = request.headers.get("accept", "").lower()
    if not accept or "*/*" in accept or "application/json" in accept:
        return False
    return "application/xml" in accept or "text/xml" in accept


def _xml_tag(name: str) -> str:
    clean = "".join(ch if (ch.isalnum() or ch in ("_", "-", ".")) else "_" for ch in str(name))
    if not clean or clean[0].isdigit():
        clean = f"item_{clean}"
    return clean


def dict_to_xml(tag: str, value: Any) -> str:
    """Serialize simple nested dicts/lists/scalars into deterministic UTF-8 XML."""
    safe_tag = _xml_tag(tag)
    if value is None:
        return f"<{safe_tag}/>"
    if isinstance(value, bool):
        return f"<{safe_tag}>{'true' if value else 'false'}</{safe_tag}>"
    if isinstance(value, (int, float)):
        return f"<{safe_tag}>{value}</{safe_tag}>"
    if isinstance(value, str):
        return f"<{safe_tag}>{escape(value)}</{safe_tag}>"
    if isinstance(value, dict):
        inner = "".join(dict_to_xml(k, v) for k, v in value.items())
        return f"<{safe_tag}>{inner}</{safe_tag}>"
    if isinstance(value, list):
        item_tag = safe_tag[:-1] if safe_tag.endswith("s") and len(safe_tag) > 1 else "item"
        inner = "".join(dict_to_xml(item_tag, item) for item in value)
        return f"<{safe_tag}>{inner}</{safe_tag}>"
    return f"<{safe_tag}>{escape(str(value))}</{safe_tag}>"


def xml_document(root_body: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + root_body


def bamboohr_error(
    status: int,
    message: str,
    *,
    request: Request | None = None,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    """Build a BambooHR-shaped error with ``X-BambooHR-Error-Message`` and JSON/XML body."""
    resp_headers = {"X-BambooHR-Error-Message": message, **(headers or {})}
    if status == 401 and not any(k.lower() == "www-authenticate" for k in resp_headers):
        resp_headers["WWW-Authenticate"] = 'Basic realm="BambooHR", Bearer'
    if wants_xml(request):
        body = xml_document(f"<error><status>{status}</status><message>{escape(message)}</message></error>")
        return EmulatorError(status, body, headers=resp_headers, media_type="application/xml")
    return EmulatorError(
        status,
        {"status": status, "message": message, "errors": [{"error": message}]},
        headers=resp_headers,
    )


def render_response(
    request: Request,
    payload: Any,
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    xml_root: str = "response",
    xml_body: str | None = None,
) -> Response:
    """Render JSON by default or XML when explicitly negotiated via ``Accept``."""
    if wants_xml(request):
        body = xml_document(xml_body if xml_body is not None else dict_to_xml(xml_root, payload))
        return Response(content=body, status_code=status_code, headers=headers, media_type="application/xml")
    return JSONResponse(content=payload, status_code=status_code, headers=headers)


def valid_company_slugs(ctx: ProviderContext) -> set[str]:
    slugs = {ctx.world.org.slug.lower()}
    domain_head = ctx.world.org.domain.split(".", 1)[0].lower()
    if domain_head:
        slugs.add(domain_head)
    return slugs


def validate_company(request: Request, ctx: ProviderContext, company: str) -> str:
    """Validate that ``company`` matches the seeded Halcyon organization slug."""
    normalized = company.strip().lower()
    if normalized not in valid_company_slugs(ctx):
        raise bamboohr_error(404, f"Company domain '{company}' not found.", request=request)
    return ctx.world.org.slug


def resolve_employee(ctx: ProviderContext, identifier: str | None) -> Record | None:
    """Resolve an employee by BambooHR numeric id, world person id, email, employeeNumber, or username."""
    if not identifier:
        return None
    needle = str(identifier).strip()
    if not needle:
        return None
    direct = ctx.store["employees"].get(needle)
    if direct is not None:
        return direct
    lower = needle.lower()
    for emp in ctx.store["employees"]:
        if (
            str(emp.get("_world_id", "")).lower() == lower
            or str(emp.get("workEmail", "")).lower() == lower
            or str(emp.get("employeeNumber", "")).lower() == lower
            or str(emp.get("_username", "")).lower() == lower
        ):
            return emp
    return None


def default_admin_employee(ctx: ProviderContext) -> Record | None:
    """Resolve the default HR Admin employee (Olivia Grant ``p031`` or first active HR/admin)."""
    emp = resolve_employee(ctx, DEFAULT_ADMIN_WORLD_ID)
    if emp is not None and emp.get("status") == "Active":
        return emp
    for rec in ctx.store["employees"]:
        if rec.get("status") == "Active" and (
            rec.get("_is_admin") or rec.get("_department_id") in HR_ADMIN_DEPARTMENTS
        ):
            return rec
    for rec in ctx.store["employees"]:
        if rec.get("status") == "Active":
            return rec
    return None


def is_hr_admin(emp: Record | None, *, force_admin: bool = False) -> bool:
    """Return True when the authenticated actor has HR Admin privileges."""
    if force_admin:
        return True
    if emp is None:
        return False
    return bool(emp.get("_is_admin")) or emp.get("_department_id") in HR_ADMIN_DEPARTMENTS


def is_direct_manager(ctx: ProviderContext, actor: Record | None, target: Record | None) -> bool:
    """Return True if ``actor`` is the direct supervisor of ``target``."""
    del ctx
    if actor is None or target is None:
        return False
    return target.get("supervisorId") == actor["id"] and target["id"] != actor["id"]


def has_direct_reports(ctx: ProviderContext, actor: Record | None) -> bool:
    if actor is None:
        return False
    actor_id = actor["id"]
    return any(e.get("supervisorId") == actor_id and e["id"] != actor_id for e in ctx.store["employees"])


def actor_role(ctx: ProviderContext, emp: Record | None, *, force_admin: bool = False) -> str:
    if is_hr_admin(emp, force_admin=force_admin):
        return "admin"
    if has_direct_reports(ctx, emp):
        return "manager"
    return "employee"


class AuthPrincipal:
    """Authenticated BambooHR caller carrying employee record and resolved RBAC role."""

    __slots__ = ("auth_method", "employee", "force_admin", "role", "scopes")

    def __init__(
        self,
        *,
        employee: Record | None,
        role: str,
        auth_method: str,
        force_admin: bool = False,
        scopes: list[str] | None = None,
    ) -> None:
        self.employee = employee
        self.role = role
        self.auth_method = auth_method
        self.force_admin = force_admin
        self.scopes = list(scopes or [])

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def employee_id(self) -> str | None:
        return self.employee["id"] if self.employee is not None else None


def authenticate(request: Request, ctx: ProviderContext) -> AuthPrincipal:
    """Authenticate via HTTP Basic (``<api_key>:x``) or OAuth 2.0 Bearer token.

    Missing, invalid, revoked, expired, or inactive-employee credentials always fail
    closed with HTTP 401 and ``X-BambooHR-Error-Message``.
    """
    basic = basic_credentials(request)
    if basic is not None:
        api_key = basic[0].strip()
        if not api_key:
            raise bamboohr_error(401, "Missing API key in Basic authentication.", request=request)

        admin_key = ctx.setting("API_KEY", DEFAULT_API_KEY)
        if admin_key and api_key == admin_key:
            emp = default_admin_employee(ctx)
            return AuthPrincipal(employee=emp, role="admin", auth_method="basic_api_key", force_admin=True)

        manager_key = ctx.setting("MANAGER_API_KEY", DEFAULT_MANAGER_API_KEY)
        if manager_key and api_key == manager_key:
            emp = resolve_employee(ctx, DEFAULT_MANAGER_WORLD_ID)
            if emp is None or emp.get("status") != "Active":
                raise bamboohr_error(401, "Authenticated employee account is inactive.", request=request)
            return AuthPrincipal(
                employee=emp,
                role=actor_role(ctx, emp),
                auth_method="basic_api_key",
            )

        employee_key = ctx.setting("EMPLOYEE_API_KEY", DEFAULT_EMPLOYEE_API_KEY)
        if employee_key and api_key == employee_key:
            emp = resolve_employee(ctx, DEFAULT_EMPLOYEE_WORLD_ID)
            if emp is None or emp.get("status") != "Active":
                raise bamboohr_error(401, "Authenticated employee account is inactive.", request=request)
            return AuthPrincipal(
                employee=emp,
                role=actor_role(ctx, emp),
                auth_method="basic_api_key",
            )

        # Allow using a minted access token as the Basic username too (common BambooHR client pattern).
        grant = ctx.tokens.resolve(api_key)
        if grant is not None:
            return _principal_from_grant(request, ctx, grant, auth_method="basic_token")

        if ctx.tokens.is_expired(api_key):
            raise bamboohr_error(401, "API token has expired.", request=request)
        raise bamboohr_error(401, "Invalid BambooHR API key.", request=request)

    token = bearer_token(request)
    if token:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            msg = "Access token has expired." if ctx.tokens.is_expired(token) else "Invalid access token."
            raise bamboohr_error(401, msg, request=request)
        return _principal_from_grant(request, ctx, grant, auth_method="bearer")

    raise bamboohr_error(
        401,
        "Authentication required. Supply HTTP Basic (<api_key>:x) or OAuth Bearer credentials.",
        request=request,
    )


def _principal_from_grant(
    request: Request, ctx: ProviderContext, grant: Any, *, auth_method: str
) -> AuthPrincipal:
    if grant.app_only and not grant.user_id:
        emp = default_admin_employee(ctx)
        return AuthPrincipal(
            employee=emp,
            role="admin",
            auth_method=auth_method,
            force_admin=True,
            scopes=grant.scopes,
        )
    emp = resolve_employee(ctx, grant.user_id)
    if emp is None:
        raise bamboohr_error(401, "Token principal no longer exists.", request=request)
    if emp.get("status") != "Active":
        raise bamboohr_error(401, "Employee account is inactive.", request=request)
    return AuthPrincipal(
        employee=emp,
        role=actor_role(ctx, emp, force_admin=bool(grant.app_only)),
        auth_method=auth_method,
        force_admin=bool(grant.app_only),
        scopes=grant.scopes,
    )


def require_admin(request: Request, principal: AuthPrincipal, detail: str | None = None) -> None:
    if not principal.is_admin:
        raise bamboohr_error(
            403,
            detail or "HR Administrator permissions are required for this operation.",
            request=request,
        )


def resolve_target_employee(
    request: Request, ctx: ProviderContext, principal: AuthPrincipal, raw_id: str
) -> Record:
    """Resolve ``employee_id`` (handling BambooHR's ``0`` alias for current authenticated user)."""
    if raw_id == "0":
        if principal.employee is None:
            raise bamboohr_error(404, "Current user is not bound to an employee record.", request=request)
        return principal.employee
    emp = ctx.store["employees"].get(raw_id)
    if emp is None:
        raise bamboohr_error(404, f"Employee '{raw_id}' not found.", request=request)
    return emp


def can_view_employee_field(
    ctx: ProviderContext, principal: AuthPrincipal, target: Record, field_name: str
) -> bool:
    """Fail-closed field-level read ACL."""
    if principal.is_admin:
        return True
    if principal.employee is not None and principal.employee["id"] == target["id"]:
        return True
    if target.get("status") != "Active":
        return False
    if is_direct_manager(ctx, principal.employee, target):
        return field_name not in STRICT_PRIVATE_FIELDS
    return field_name in PUBLIC_DIRECTORY_FIELD_SET


def can_view_table(ctx: ProviderContext, principal: AuthPrincipal, target: Record, table: str) -> bool:
    """Fail-closed table-level read ACL."""
    if principal.is_admin:
        return True
    if principal.employee is not None and principal.employee["id"] == target["id"]:
        return True
    if target.get("status") != "Active":
        return False
    if is_direct_manager(ctx, principal.employee, target):
        return table in ("jobInfo", "employmentStatus", "compensation")
    return False


def can_view_time_off(ctx: ProviderContext, principal: AuthPrincipal, target: Record) -> bool:
    """Fail-closed time-off read ACL: HR Admin, or self/direct manager for active employees."""
    if principal.is_admin:
        return True
    if target.get("status") != "Active":
        return False
    if principal.employee is not None and principal.employee["id"] == target["id"]:
        return True
    return is_direct_manager(ctx, principal.employee, target)


def can_approve_time_off(ctx: ProviderContext, principal: AuthPrincipal, target: Record) -> bool:
    """Fail-closed time-off approval ACL: HR Admin, or direct manager of an active employee."""
    if principal.is_admin:
        return True
    if target.get("status") != "Active":
        return False
    return is_direct_manager(ctx, principal.employee, target)


def next_numeric_id(ctx: ProviderContext, collection_name: str, *, start: int) -> str:
    """Return the next monotonic numeric string ID for ``collection_name``."""
    existing = [int(k) for k in ctx.store[collection_name].ids() if k.isdigit()]
    seq_key = f"seq_{collection_name}"
    floor = max([start - 1, *existing, int(ctx.store.meta.get(seq_key, 0))])
    nxt = floor + 1
    ctx.store.meta[seq_key] = nxt
    return str(nxt)


def business_days_map(start_str: str, end_str: str) -> dict[str, str]:
    """Compute a BambooHR ``dates`` map of business days (Mon-Fri) between ``start`` and ``end``."""
    start_d = date.fromisoformat(start_str)
    end_d = date.fromisoformat(end_str)
    if end_d < start_d:
        raise ValueError("end date must be on or after start date")
    out: dict[str, str] = {}
    cur = start_d
    while cur <= end_d:
        if cur.weekday() < 5:
            out[cur.isoformat()] = "1"
        cur += timedelta(days=1)
    if not out:
        out[start_d.isoformat()] = "1"
    return out


def validate_webhook_url(request: Request, url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        raise bamboohr_error(400, "Webhook 'url' is required.", request=request)
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise bamboohr_error(400, "Webhook 'url' must be a valid http or https URL.", request=request)
    return url.strip()


def format_webhook(hook: Record, *, include_private_key: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": hook["id"],
        "name": hook["name"],
        "created": hook["created"],
        "lastSent": hook.get("lastSent"),
        "monitorFields": list(hook.get("monitorFields") or []),
        "postFields": dict(hook.get("postFields") or {}),
        "url": hook["url"],
        "format": hook.get("format", "json"),
        "includeCompanyDomain": bool(hook.get("includeCompanyDomain", True)),
        "active": bool(hook.get("active", True)),
    }
    if hook.get("limit"):
        out["limit"] = dict(hook["limit"])
    if include_private_key and hook.get("privateKey"):
        out["privateKey"] = hook["privateKey"]
    return out


async def dispatch_webhooks(
    ctx: ProviderContext,
    *,
    event_type: str,
    employee: Record,
    action: str,
    changed_fields: list[str],
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Deliver matching BambooHR webhooks signed with ``X-BambooHR-Signature``.

    Signature matches BambooHR's real scheme: HMAC-SHA256 hex of ``payload + timestamp``
    keyed by the webhook's ``privateKey``, paired with ``X-BambooHR-Timestamp``.
    """
    deliveries: list[dict[str, Any]] = []
    changed_set = set(changed_fields)
    now_iso = isoformat_z(ctx.clock.now())

    for hook in ctx.store["webhooks"]:
        if not hook.get("active", True):
            continue
        monitor = list(hook.get("monitorFields") or [])
        if monitor and "*" not in monitor and not (changed_set & set(monitor)):
            continue

        post_fields = hook.get("postFields") or {}
        projected: dict[str, Any] = {}
        if isinstance(post_fields, dict):
            for field_alias, label in post_fields.items():
                projected[str(label)] = {"value": employee.get(field_alias)}
        elif isinstance(post_fields, list):
            for field_alias in post_fields:
                projected[str(field_alias)] = {"value": employee.get(str(field_alias))}

        emp_entry: dict[str, Any] = {
            "id": employee["id"],
            "action": action,
            "timestamp": now_iso,
            "changedFields": sorted(changed_set),
            "fields": projected,
        }
        payload: dict[str, Any] = {
            "event": event_type,
            "employees": [emp_entry],
            "timestamp": now_iso,
        }
        if hook.get("includeCompanyDomain", True):
            payload["companyDomain"] = ctx.world.org.slug
        if extra:
            payload.update(extra)

        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        private_key = str(hook.get("privateKey") or "")

        def _sign(
            raw_body: bytes,
            _attempt: int,
            *,
            key: str = private_key,
            ts: str = now_iso,
        ) -> dict[str, str]:
            sig = hmac_sha256_hex(key, raw_body + ts.encode("utf-8"))
            return {
                "X-BambooHR-Timestamp": ts,
                "X-BambooHR-Signature": sig,
            }

        delivery = await ctx.webhooks.deliver(
            hook["url"],
            body,
            event_type=event_type,
            content_type="application/json",
            metadata={"webhook_id": hook["id"], "employee_id": employee["id"]},
            sign=_sign,
        )
        hook["lastSent"] = now_iso
        deliveries.append(delivery)

    return deliveries
