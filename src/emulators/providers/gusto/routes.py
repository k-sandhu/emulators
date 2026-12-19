"""Gusto Payroll & HR API v1 route handlers."""

from __future__ import annotations

import hmac
import json
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.gusto import common as c
from emulators.providers.gusto.payroll import calculate_payroll, submit_payroll


def _authenticate_with_scope(request: Request, ctx: ProviderContext, required_scope: str) -> c.Actor:
    """Authenticate the request and enforce that the token carries ``required_scope``."""
    actor = c.authenticate(request, ctx)
    if required_scope not in actor.scopes:
        raise c.gusto_error(403, f"Access token is missing required scope '{required_scope}'.")
    return actor


def _normalize_email(raw: Any, field_name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise c.gusto_error(422, f"{field_name} must be a string.", error_key="invalid_attribute_value")
    cleaned = raw.strip()
    return cleaned or None


def _canonical_email(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().casefold()
    return cleaned or None


def _validate_unique_employee_emails(
    ctx: ProviderContext,
    *,
    email: str | None = None,
    work_email: str | None = None,
    exclude_employee_uuid: str | None = None,
) -> None:
    """Reject duplicate employee ``email`` or ``work_email`` values (case-insensitive)."""
    candidates: list[tuple[str, str, str]] = []
    if email is not None:
        canon = _canonical_email(email)
        if canon is not None:
            candidates.append(("email", email, canon))
    if work_email is not None:
        canon = _canonical_email(work_email)
        if canon is not None:
            candidates.append(("work_email", work_email, canon))
    if not candidates:
        return

    existing_emails: set[str] = set()
    for existing in ctx.store["employees"]:
        if exclude_employee_uuid and existing["uuid"] == exclude_employee_uuid:
            continue
        for field in ("email", "work_email"):
            canon = _canonical_email(existing.get(field))
            if canon is not None:
                existing_emails.add(canon)

    for field_name, raw_val, canon in candidates:
        if canon in existing_emails:
            raise c.gusto_error(
                422,
                f"Employee {field_name} '{raw_val}' is already in use.",
                error_key="duplicate_email",
                category="invalid_attribute_value",
                entity_type="Employee",
                entity_uuid=exclude_employee_uuid,
            )


def _require_str(body: dict[str, Any], key: str, *, label: str | None = None) -> str:
    val = body.get(key)
    if not isinstance(val, str) or not val.strip():
        raise c.gusto_error(
            422,
            f"{label or key} is required and must be a non-empty string.",
            error_key="missing_attribute",
        )
    return val.strip()


def _parse_iso_date(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise c.gusto_error(422, f"{field_name} is required (YYYY-MM-DD).", error_key="missing_attribute")
    text = raw.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise c.gusto_error(
            422, f"{field_name} must be a valid ISO date (YYYY-MM-DD).", error_key="invalid_attribute_value"
        ) from exc
    return parsed.isoformat()


def _validate_url(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise c.gusto_error(422, "url is required.", error_key="missing_attribute")
    cleaned = raw.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise c.gusto_error(
            422, "url must be a valid http or https URL.", error_key="invalid_attribute_value"
        )
    return cleaned


def _validate_subscription_types(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise c.gusto_error(
            422,
            "subscription_types must be a non-empty list of Gusto entity types.",
            error_key="invalid_attribute_value",
        )
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in c.VALID_SUBSCRIPTION_TYPES:
            raise c.gusto_error(
                422,
                f"Unsupported subscription type '{item}'.",
                error_key="invalid_attribute_value",
            )
        if item not in cleaned:
            cleaned.append(item)
    return cleaned


def _sync_department_membership(
    ctx: ProviderContext,
    company_uuid: str,
    dept_uuid: str,
    dept_title: str,
    employee_refs: list[dict[str, Any]],
) -> None:
    wanted_uuids: set[str] = set()
    for ref in employee_refs:
        if isinstance(ref, dict) and isinstance(ref.get("uuid"), str):
            emp = ctx.store["employees"].get(ref["uuid"])
            if emp is None or emp["company_uuid"] != company_uuid:
                raise c.gusto_error(
                    422,
                    f"Employee '{ref['uuid']}' does not belong to this company.",
                    error_key="invalid_attribute_value",
                )
            wanted_uuids.add(emp["uuid"])

    for emp in ctx.store["employees"].where(company_uuid=company_uuid):
        if emp["uuid"] in wanted_uuids:
            emp["_department_uuid"] = dept_uuid
            emp["department"] = dept_title
        elif emp.get("_department_uuid") == dept_uuid:
            emp["_department_uuid"] = None
            emp["department"] = None


def _employee_paid_on_processed_payroll(ctx: ProviderContext, employee_uuid: str) -> bool:
    for payroll in ctx.store["payrolls"]:
        if not payroll.get("processed"):
            continue
        for item in payroll.get("employee_compensations") or []:
            if item.get("employee_uuid") == employee_uuid and not item.get("excluded"):
                return True
    return False


def _merge_fixed_comps(
    existing: list[dict[str, Any]], updates: list[Any], default_job_uuid: str | None
) -> list[dict[str, Any]]:
    result = [dict(x) for x in existing]
    for raw in updates:
        if not isinstance(raw, dict):
            raise c.gusto_error(422, "fixed_compensations items must be objects.")
        name = _require_str(raw, "name", label="fixed_compensations[].name")
        amount = c.money(c.to_decimal(raw.get("amount", "0"), field_name="amount"))
        job_uuid = raw.get("job_uuid") or default_job_uuid
        matched = False
        for entry in result:
            if entry["name"].lower() == name.lower() and (
                not job_uuid or not entry.get("job_uuid") or entry.get("job_uuid") == job_uuid
            ):
                entry["amount"] = amount
                if job_uuid:
                    entry["job_uuid"] = job_uuid
                matched = True
                break
        if not matched:
            result.append({"name": name, "amount": amount, "job_uuid": job_uuid})
    return result


def _merge_hourly_comps(
    existing: list[dict[str, Any]], updates: list[Any], default_job_uuid: str | None
) -> list[dict[str, Any]]:
    result = [dict(x) for x in existing]
    for raw in updates:
        if not isinstance(raw, dict):
            raise c.gusto_error(422, "hourly_compensations items must be objects.")
        name = _require_str(raw, "name", label="hourly_compensations[].name")
        hrs = c.hours_str(c.to_decimal(raw.get("hours", "0"), field_name="hours"))
        job_uuid = raw.get("job_uuid") or default_job_uuid
        default_mult = (
            1.5
            if "overtime" in name.lower() and "double" not in name.lower()
            else (2.0 if "double" in name.lower() else 1.0)
        )
        mult = float(
            c.to_decimal(
                raw.get("compensation_multiplier", default_mult), field_name="compensation_multiplier"
            )
        )
        matched = False
        for entry in result:
            if entry["name"].lower() == name.lower() and (
                not job_uuid or not entry.get("job_uuid") or entry.get("job_uuid") == job_uuid
            ):
                entry["hours"] = hrs
                entry["compensation_multiplier"] = mult
                if job_uuid:
                    entry["job_uuid"] = job_uuid
                matched = True
                break
        if not matched:
            result.append(
                {
                    "name": name,
                    "hours": hrs,
                    "job_uuid": job_uuid,
                    "compensation_multiplier": mult,
                }
            )
    return result


def _merge_pto(existing: list[dict[str, Any]], updates: list[Any]) -> list[dict[str, Any]]:
    result = [dict(x) for x in existing]
    for raw in updates:
        if not isinstance(raw, dict):
            raise c.gusto_error(422, "paid_time_off items must be objects.")
        name = _require_str(raw, "name", label="paid_time_off[].name")
        hrs = c.hours_str(c.to_decimal(raw.get("hours", "0"), field_name="hours"))
        matched = False
        for entry in result:
            if entry["name"].lower() == name.lower():
                entry["hours"] = hrs
                matched = True
                break
        if not matched:
            result.append({"name": name, "hours": hrs})
    return result


async def _send_verification_handshake(ctx: ProviderContext, sub: Record) -> None:
    """Send Gusto's initial verification_token POST handshake via ``ctx.webhooks.request``."""
    payload = json.dumps({"verification_token": sub["_verification_token"]}, separators=(",", ":")).encode()
    try:
        await ctx.webhooks.request(
            "POST",
            sub["url"],
            headers={"Content-Type": "application/json"},
            content=payload,
        )
    except httpx.HTTPError:
        # Real Gusto keeps the subscription in "pending" even if the receiver isn't reachable yet;
        # callers can retry via GET /v1/webhook_subscriptions/{uuid}/request_verification_token.
        pass


def register_api_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register all Gusto Payroll & HR API v1 routes."""

    # -----------------------------------------------------------------------
    # Companies, Locations & Departments
    # -----------------------------------------------------------------------

    @app.get("/v1/companies/{company_id}")
    async def get_company(request: Request, company_id: str) -> dict[str, Any]:
        _authenticate_with_scope(request, ctx, "companies:read")
        comp = c.require_company(ctx, company_id)
        return c.serialize_company(ctx, comp)

    @app.get("/v1/companies/{company_id}/locations")
    async def list_locations(request: Request, company_id: str, page: int = 1, per: int = 25) -> JSONResponse:
        _authenticate_with_scope(request, ctx, "locations:read")
        c.require_company(ctx, company_id)
        locs = [c.serialize_location(loc) for loc in ctx.store["locations"].where(company_uuid=company_id)]
        sliced, headers = c.paginate(locs, page, per)
        return JSONResponse(sliced, headers=headers)

    @app.post("/v1/companies/{company_id}/locations", status_code=201)
    async def create_location(
        request: Request, company_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "locations:write")
        c.require_admin(actor)
        c.require_company(ctx, company_id)

        phone_number = _require_str(body, "phone_number")
        street_1 = _require_str(body, "street_1")
        city = _require_str(body, "city")
        state = _require_str(body, "state")
        zip_code = _require_str(body, "zip")
        country = str(body.get("country") or "USA").strip()
        now_iso = isoformat_z(ctx.clock.now())
        loc_uuid = ctx.ids.guid()

        with ctx.store.lock:
            mailing = bool(body.get("mailing_address", False))
            filing = bool(body.get("filing_address", False))
            if mailing:
                for existing in ctx.store["locations"].where(company_uuid=company_id):
                    existing["mailing_address"] = False
            if filing:
                for existing in ctx.store["locations"].where(company_uuid=company_id):
                    existing["filing_address"] = False

            loc = ctx.store["locations"].put(
                {
                    "id": loc_uuid,
                    "uuid": loc_uuid,
                    "version": c.bump_version(ctx),
                    "company_uuid": company_id,
                    "phone_number": phone_number,
                    "street_1": street_1,
                    "street_2": body.get("street_2"),
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "country": country,
                    "active": True,
                    "mailing_address": mailing,
                    "filing_address": filing,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
            )
        await c.emit_webhook_event(
            ctx,
            event_type="location.created",
            entity_type="Location",
            entity_uuid=loc_uuid,
            resource_uuid=company_id,
        )
        return JSONResponse(c.serialize_location(loc), status_code=201)

    @app.get("/v1/companies/{company_id}/departments")
    async def list_departments(request: Request, company_id: str) -> list[dict[str, Any]]:
        _authenticate_with_scope(request, ctx, "departments:read")
        c.require_company(ctx, company_id)
        return [
            c.serialize_department(ctx, dept)
            for dept in ctx.store["departments"].where(company_uuid=company_id)
        ]

    @app.post("/v1/companies/{company_id}/departments", status_code=201)
    async def create_department(
        request: Request, company_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "departments:write")
        c.require_admin(actor)
        c.require_company(ctx, company_id)
        title = _require_str(body, "title")

        for existing in ctx.store["departments"].where(company_uuid=company_id):
            if existing["title"].lower() == title.lower():
                raise c.gusto_error(
                    422,
                    f"Department '{title}' already exists.",
                    error_key="duplicate_department",
                )

        dept_uuid = ctx.ids.guid()
        emp_refs = body.get("employees") or []
        contractor_refs = body.get("contractors") or []
        if not isinstance(emp_refs, list) or not isinstance(contractor_refs, list):
            raise c.gusto_error(422, "employees and contractors must be arrays.")

        with ctx.store.lock:
            dept = ctx.store["departments"].put(
                {
                    "id": dept_uuid,
                    "uuid": dept_uuid,
                    "version": c.bump_version(ctx),
                    "company_uuid": company_id,
                    "title": title,
                    "contractors": list(contractor_refs),
                }
            )
            if emp_refs:
                _sync_department_membership(ctx, company_id, dept_uuid, title, emp_refs)

        return JSONResponse(c.serialize_department(ctx, dept), status_code=201)

    @app.get("/v1/departments/{department_uuid}")
    async def get_department(request: Request, department_uuid: str) -> dict[str, Any]:
        _authenticate_with_scope(request, ctx, "departments:read")
        dept = ctx.store["departments"].get(department_uuid)
        if dept is None:
            raise c.gusto_error(
                404,
                f"Department '{department_uuid}' not found.",
                entity_type="Department",
                entity_uuid=department_uuid,
            )
        return c.serialize_department(ctx, dept)

    @app.put("/v1/departments/{department_uuid}")
    async def update_department(
        request: Request, department_uuid: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "departments:write")
        c.require_admin(actor)
        dept = ctx.store["departments"].get(department_uuid)
        if dept is None:
            raise c.gusto_error(
                404,
                f"Department '{department_uuid}' not found.",
                entity_type="Department",
                entity_uuid=department_uuid,
            )
        c.require_version(
            body.get("version"), dept["version"], entity_type="Department", entity_uuid=department_uuid
        )

        with ctx.store.lock:
            if "title" in body:
                new_title = _require_str(body, "title")
                for other in ctx.store["departments"].where(company_uuid=dept["company_uuid"]):
                    if other["uuid"] != department_uuid and other["title"].lower() == new_title.lower():
                        raise c.gusto_error(422, f"Department '{new_title}' already exists.")
                dept["title"] = new_title
                for emp in ctx.store["employees"].where(company_uuid=dept["company_uuid"]):
                    if emp.get("_department_uuid") == department_uuid:
                        emp["department"] = new_title
            if "employees" in body:
                emp_refs = body["employees"]
                if not isinstance(emp_refs, list):
                    raise c.gusto_error(422, "employees must be an array.")
                _sync_department_membership(
                    ctx, dept["company_uuid"], department_uuid, dept["title"], emp_refs
                )
            if "contractors" in body:
                if not isinstance(body["contractors"], list):
                    raise c.gusto_error(422, "contractors must be an array.")
                dept["contractors"] = list(body["contractors"])
            dept["version"] = c.bump_version(ctx, dept["version"])

        return c.serialize_department(ctx, dept)

    @app.delete("/v1/departments/{department_uuid}", status_code=204)
    async def delete_department(request: Request, department_uuid: str) -> Response:
        actor = _authenticate_with_scope(request, ctx, "departments:write")
        c.require_admin(actor)
        dept = ctx.store["departments"].get(department_uuid)
        if dept is None:
            raise c.gusto_error(
                404,
                f"Department '{department_uuid}' not found.",
                entity_type="Department",
                entity_uuid=department_uuid,
            )
        with ctx.store.lock:
            for emp in ctx.store["employees"].where(company_uuid=dept["company_uuid"]):
                if emp.get("_department_uuid") == department_uuid:
                    emp["_department_uuid"] = None
                    emp["department"] = None
            ctx.store["departments"].delete(department_uuid)
        return Response(status_code=204)

    # -----------------------------------------------------------------------
    # Employees, Jobs, Compensations, Onboarding & Terminations
    # -----------------------------------------------------------------------

    @app.get("/v1/companies/{company_id}/employees")
    async def list_employees(
        request: Request,
        company_id: str,
        page: int = 1,
        per: int = 25,
        terminated: str | None = None,
        search_term: str | None = None,
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "employees:read")
        c.require_admin(actor, "Listing company employees requires Payroll Admin privileges.")
        c.require_company(ctx, company_id)

        term_filter = c.parse_bool_param(terminated, "terminated")
        includes = c.parse_includes(request)
        include_all_comps = "all_compensations" in includes
        needle = (search_term or "").strip().lower()

        rows = []
        for emp in ctx.store["employees"].where(company_uuid=company_id):
            if term_filter is not None and bool(emp.get("terminated")) != term_filter:
                continue
            if needle:
                haystack = f"{emp['first_name']} {emp['last_name']} {emp.get('email') or ''}".lower()
                if needle not in haystack:
                    continue
            rows.append(c.serialize_employee(ctx, emp, include_all_compensations=include_all_comps))

        sliced, headers = c.paginate(rows, page, per)
        return JSONResponse(sliced, headers=headers)

    @app.post("/v1/companies/{company_id}/employees", status_code=201)
    async def create_employee(
        request: Request, company_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "employees:write")
        c.require_admin(actor, "Creating employees requires Payroll Admin privileges.")
        c.require_company(ctx, company_id)

        first_name = _require_str(body, "first_name")
        last_name = _require_str(body, "last_name")
        email = _normalize_email(body.get("email"), "email")
        work_email = _normalize_email(body.get("work_email"), "work_email") or email
        dob = _parse_iso_date(body["date_of_birth"], "date_of_birth") if body.get("date_of_birth") else None
        self_onboarding = bool(body.get("self_onboarding", False))
        onboarding_status = (
            "self_onboarding_pending_invite" if self_onboarding else "admin_onboarding_incomplete"
        )

        emp_uuid = ctx.ids.guid()
        emp_rec: dict[str, Any] = {
            "id": emp_uuid,
            "uuid": emp_uuid,
            "version": c.bump_version(ctx),
            "company_uuid": company_id,
            "manager_uuid": body.get("manager_uuid"),
            "first_name": first_name,
            "middle_initial": body.get("middle_initial"),
            "last_name": last_name,
            "preferred_first_name": body.get("preferred_first_name") or first_name,
            "email": email,
            "work_email": work_email,
            "phone": body.get("phone"),
            "date_of_birth": dob,
            "has_ssn": bool(body.get("ssn")),
            "department": None,
            "terminated": False,
            "two_percent_shareholder": bool(body.get("two_percent_shareholder", False)),
            "onboarded": False,
            "onboarding_status": onboarding_status,
            "payment_method": str(body.get("payment_method") or "Check"),
            "current_employment_status": "full_time",
            "eligible_paid_time_off": [],
            "garnishments": [],
            "custom_fields": [],
            "_world_id": None,
            "_username": email.split("@")[0] if email and "@" in email else None,
            "_is_admin": False,
            "_department_id": None,
            "_department_uuid": None,
        }
        with ctx.store.lock:
            _validate_unique_employee_emails(ctx, email=email, work_email=work_email)
            ctx.store["employees"].put(emp_rec)

        await c.emit_webhook_event(
            ctx,
            event_type="employee.created",
            entity_type="Employee",
            entity_uuid=emp_uuid,
            resource_uuid=company_id,
        )
        return JSONResponse(c.serialize_employee(ctx, emp_rec), status_code=201)

    @app.get("/v1/employees/{employee_id}")
    async def get_employee(request: Request, employee_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "employees:read")
        c.require_self_or_admin(actor, employee_id)
        emp = c.require_employee(ctx, employee_id)
        includes = c.parse_includes(request)
        return c.serialize_employee(ctx, emp, include_all_compensations="all_compensations" in includes)

    @app.put("/v1/employees/{employee_id}")
    async def update_employee(
        request: Request, employee_id: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "employees:write")
        c.require_self_or_admin(actor, employee_id)
        emp = c.require_employee(ctx, employee_id)
        c.require_version(
            body.get("version"), emp["version"], entity_type="Employee", entity_uuid=employee_id
        )

        admin_only_fields = {"first_name", "last_name", "date_of_birth", "ssn", "two_percent_shareholder"}
        if not actor.is_admin and any(k in body for k in admin_only_fields):
            raise c.gusto_error(403, "Only Payroll Admins can modify restricted employee fields.")

        has_email = "email" in body
        has_work_email = "work_email" in body
        new_email = _normalize_email(body["email"], "email") if has_email else None
        new_work_email = _normalize_email(body["work_email"], "work_email") if has_work_email else None
        new_dob = (
            _parse_iso_date(body["date_of_birth"], "date_of_birth")
            if "date_of_birth" in body and body["date_of_birth"] is not None
            else None
        )

        with ctx.store.lock:
            _validate_unique_employee_emails(
                ctx,
                email=new_email if has_email else None,
                work_email=new_work_email if has_work_email else None,
                exclude_employee_uuid=employee_id,
            )
            for field in (
                "first_name",
                "middle_initial",
                "last_name",
                "preferred_first_name",
                "phone",
                "payment_method",
            ):
                if field in body:
                    emp[field] = body[field]
            if has_email:
                emp["email"] = new_email
            if has_work_email:
                emp["work_email"] = new_work_email
            if new_dob is not None:
                emp["date_of_birth"] = new_dob
            if body.get("ssn"):
                emp["has_ssn"] = True
            if "two_percent_shareholder" in body:
                emp["two_percent_shareholder"] = bool(body["two_percent_shareholder"])
            emp["version"] = c.bump_version(ctx, emp["version"])

        await c.emit_webhook_event(
            ctx,
            event_type="employee.updated",
            entity_type="Employee",
            entity_uuid=employee_id,
            resource_uuid=emp["company_uuid"],
        )
        return c.serialize_employee(ctx, emp)

    @app.delete("/v1/employees/{employee_id}", status_code=204)
    async def delete_employee(request: Request, employee_id: str) -> Response:
        actor = _authenticate_with_scope(request, ctx, "employees:write")
        c.require_admin(actor, "Deleting employees requires Payroll Admin privileges.")
        emp = c.require_employee(ctx, employee_id)

        if _employee_paid_on_processed_payroll(ctx, employee_id):
            raise c.gusto_error(
                422,
                "Cannot delete an employee who has already been paid on a processed payroll; terminate instead.",
                error_key="employee_has_processed_payrolls",
                category="invalid_operation",
                entity_type="Employee",
                entity_uuid=employee_id,
            )

        company_uuid = emp["company_uuid"]
        with ctx.store.lock:
            for job in ctx.store["jobs"].where(employee_uuid=employee_id):
                for comp in ctx.store["compensations"].where(job_uuid=job["uuid"]):
                    ctx.store["compensations"].delete(comp["uuid"])
                ctx.store["jobs"].delete(job["uuid"])
            for term in ctx.store["terminations"].where(employee_uuid=employee_id):
                ctx.store["terminations"].delete(term["uuid"])
            ctx.store["employees"].delete(employee_id)
            c.revoke_employee_grants(ctx, emp)

        await c.emit_webhook_event(
            ctx,
            event_type="employee.deleted",
            entity_type="Employee",
            entity_uuid=employee_id,
            resource_uuid=company_uuid,
        )
        return Response(status_code=204)

    # -- Jobs ----------------------------------------------------------------

    @app.get("/v1/employees/{employee_id}/jobs")
    async def list_employee_jobs(request: Request, employee_id: str) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "jobs:read")
        c.require_self_or_admin(actor, employee_id)
        c.require_employee(ctx, employee_id)
        includes = c.parse_includes(request)
        include_all = "all_compensations" in includes
        return [
            c.serialize_job(ctx, job, include_all_compensations=include_all)
            for job in ctx.store["jobs"].where(employee_uuid=employee_id)
        ]

    @app.post("/v1/employees/{employee_id}/jobs", status_code=201)
    async def create_job(
        request: Request, employee_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "jobs:write")
        c.require_admin(actor)
        c.require_employee(ctx, employee_id)

        title = _require_str(body, "title")
        hire_date = _parse_iso_date(body.get("hire_date"), "hire_date")
        existing_jobs = ctx.store["jobs"].where(employee_uuid=employee_id)
        job_uuid = ctx.ids.guid()

        job_rec: dict[str, Any] = {
            "id": job_uuid,
            "uuid": job_uuid,
            "version": c.bump_version(ctx),
            "employee_uuid": employee_id,
            "hire_date": hire_date,
            "title": title,
            "primary": len(existing_jobs) == 0,
            "rate": None,
            "payment_unit": None,
            "current_compensation_uuid": None,
            "two_percent_shareholder": bool(body.get("two_percent_shareholder", False)),
            "state_wc_covered": bool(body.get("state_wc_covered", True)),
            "state_wc_class_code": body.get("state_wc_class_code"),
        }
        ctx.store["jobs"].put(job_rec)
        return JSONResponse(c.serialize_job(ctx, job_rec), status_code=201)

    @app.get("/v1/jobs/{job_id}")
    async def get_job(request: Request, job_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "jobs:read")
        job = c.require_job(ctx, job_id)
        c.require_self_or_admin(actor, job["employee_uuid"])
        includes = c.parse_includes(request)
        return c.serialize_job(ctx, job, include_all_compensations="all_compensations" in includes)

    @app.put("/v1/jobs/{job_id}")
    async def update_job(request: Request, job_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "jobs:write")
        c.require_admin(actor)
        job = c.require_job(ctx, job_id)
        c.require_version(body.get("version"), job["version"], entity_type="Job", entity_uuid=job_id)

        with ctx.store.lock:
            if "title" in body:
                job["title"] = _require_str(body, "title")
            if "hire_date" in body:
                job["hire_date"] = _parse_iso_date(body["hire_date"], "hire_date")
            if "two_percent_shareholder" in body:
                job["two_percent_shareholder"] = bool(body["two_percent_shareholder"])
            if "state_wc_covered" in body:
                job["state_wc_covered"] = bool(body["state_wc_covered"])
            if "state_wc_class_code" in body:
                job["state_wc_class_code"] = body["state_wc_class_code"]
            job["version"] = c.bump_version(ctx, job["version"])

        return c.serialize_job(ctx, job)

    @app.delete("/v1/jobs/{job_id}", status_code=204)
    async def delete_job(request: Request, job_id: str) -> Response:
        actor = _authenticate_with_scope(request, ctx, "jobs:write")
        c.require_admin(actor)
        c.require_job(ctx, job_id)
        with ctx.store.lock:
            for comp in ctx.store["compensations"].where(job_uuid=job_id):
                ctx.store["compensations"].delete(comp["uuid"])
            ctx.store["jobs"].delete(job_id)
        return Response(status_code=204)

    # -- Compensations -------------------------------------------------------

    @app.get("/v1/jobs/{job_id}/compensations")
    async def list_job_compensations(
        request: Request, job_id: str, page: int = 1, per: int = 25
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "compensations:read")
        job = c.require_job(ctx, job_id)
        c.require_self_or_admin(actor, job["employee_uuid"])
        rows = [c.serialize_compensation(comp) for comp in ctx.store["compensations"].where(job_uuid=job_id)]
        sliced, headers = c.paginate(rows, page, per)
        return JSONResponse(sliced, headers=headers)

    @app.post("/v1/jobs/{job_id}/compensations", status_code=201)
    async def create_compensation(
        request: Request, job_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "compensations:write")
        c.require_admin(actor)
        job = c.require_job(ctx, job_id)
        emp = c.require_employee(ctx, job["employee_uuid"])

        if "rate" not in body:
            raise c.gusto_error(422, "rate is required.", error_key="missing_attribute")
        rate_dec = c.to_decimal(body["rate"], field_name="rate")
        if rate_dec < Decimal("0"):
            raise c.gusto_error(422, "rate must be >= 0.", error_key="invalid_attribute_value")

        payment_unit = _require_str(body, "payment_unit")
        if payment_unit not in c.VALID_PAYMENT_UNITS:
            raise c.gusto_error(422, f"Invalid payment_unit '{payment_unit}'.")

        flsa_status = _require_str(body, "flsa_status")
        if flsa_status not in c.VALID_FLSA_STATUSES:
            raise c.gusto_error(422, f"Invalid flsa_status '{flsa_status}'.")

        eff_date = (
            _parse_iso_date(body["effective_date"], "effective_date")
            if body.get("effective_date")
            else ctx.clock.now().date().isoformat()
        )
        comp_uuid = ctx.ids.guid()
        formatted_rate = c.money(rate_dec)

        with ctx.store.lock:
            comp_rec = ctx.store["compensations"].put(
                {
                    "id": comp_uuid,
                    "uuid": comp_uuid,
                    "version": c.bump_version(ctx),
                    "job_uuid": job_id,
                    "employee_uuid": job["employee_uuid"],
                    "rate": formatted_rate,
                    "payment_unit": payment_unit,
                    "flsa_status": flsa_status,
                    "effective_date": eff_date,
                    "adjust_for_minimum_wage": bool(body.get("adjust_for_minimum_wage", False)),
                    "minimum_wages": list(body.get("minimum_wages") or []),
                }
            )
            job["current_compensation_uuid"] = comp_uuid
            job["rate"] = formatted_rate
            job["payment_unit"] = payment_unit
            job["version"] = c.bump_version(ctx, job["version"])

        await c.emit_webhook_event(
            ctx,
            event_type="employee_job_compensation.created",
            entity_type="EmployeeJobCompensation",
            entity_uuid=comp_uuid,
            resource_uuid=emp["company_uuid"],
        )
        return JSONResponse(c.serialize_compensation(comp_rec), status_code=201)

    @app.get("/v1/compensations/{compensation_id}")
    async def get_compensation(request: Request, compensation_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "compensations:read")
        comp = c.require_compensation(ctx, compensation_id)
        c.require_self_or_admin(actor, comp["employee_uuid"])
        return c.serialize_compensation(comp)

    @app.put("/v1/compensations/{compensation_id}")
    async def update_compensation(
        request: Request, compensation_id: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "compensations:write")
        c.require_admin(actor)
        comp = c.require_compensation(ctx, compensation_id)
        c.require_version(
            body.get("version"), comp["version"], entity_type="Compensation", entity_uuid=compensation_id
        )

        with ctx.store.lock:
            if "rate" in body:
                rate_dec = c.to_decimal(body["rate"], field_name="rate")
                if rate_dec < Decimal("0"):
                    raise c.gusto_error(422, "rate must be >= 0.")
                comp["rate"] = c.money(rate_dec)
            if "payment_unit" in body:
                unit = _require_str(body, "payment_unit")
                if unit not in c.VALID_PAYMENT_UNITS:
                    raise c.gusto_error(422, f"Invalid payment_unit '{unit}'.")
                comp["payment_unit"] = unit
            if "flsa_status" in body:
                flsa = _require_str(body, "flsa_status")
                if flsa not in c.VALID_FLSA_STATUSES:
                    raise c.gusto_error(422, f"Invalid flsa_status '{flsa}'.")
                comp["flsa_status"] = flsa
            if "effective_date" in body and body["effective_date"] is not None:
                comp["effective_date"] = _parse_iso_date(body["effective_date"], "effective_date")
            if "adjust_for_minimum_wage" in body:
                comp["adjust_for_minimum_wage"] = bool(body["adjust_for_minimum_wage"])
            comp["version"] = c.bump_version(ctx, comp["version"])

            job = ctx.store["jobs"].get(comp["job_uuid"])
            if job is not None and job.get("current_compensation_uuid") == compensation_id:
                job["rate"] = comp["rate"]
                job["payment_unit"] = comp["payment_unit"]
                job["version"] = c.bump_version(ctx, job["version"])

        emp = ctx.store["employees"].get(comp["employee_uuid"])
        await c.emit_webhook_event(
            ctx,
            event_type="employee_job_compensation.updated",
            entity_type="EmployeeJobCompensation",
            entity_uuid=compensation_id,
            resource_uuid=emp["company_uuid"] if emp else None,
        )
        return c.serialize_compensation(comp)

    # -- Onboarding Status & Terminations ------------------------------------

    @app.get("/v1/employees/{employee_id}/onboarding_status")
    async def get_onboarding_status(request: Request, employee_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "employee_onboarding:read")
        c.require_self_or_admin(actor, employee_id)
        emp = c.require_employee(ctx, employee_id)
        return c.serialize_onboarding_status(ctx, emp)

    @app.put("/v1/employees/{employee_id}/onboarding_status")
    async def update_onboarding_status(
        request: Request, employee_id: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "employee_onboarding:write")
        c.require_admin(actor)
        emp = c.require_employee(ctx, employee_id)

        status = _require_str(body, "onboarding_status")
        if status not in c.VALID_ONBOARDING_STATUSES:
            raise c.gusto_error(422, f"Invalid onboarding_status '{status}'.")

        with ctx.store.lock:
            emp["onboarding_status"] = status
            emp["onboarded"] = status == "onboarding_completed"
            emp["version"] = c.bump_version(ctx, emp["version"])

        await c.emit_webhook_event(
            ctx,
            event_type="employee.updated",
            entity_type="Employee",
            entity_uuid=employee_id,
            resource_uuid=emp["company_uuid"],
        )
        return c.serialize_onboarding_status(ctx, emp)

    @app.get("/v1/employees/{employee_id}/terminations")
    async def list_terminations(request: Request, employee_id: str) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "terminations:read")
        c.require_self_or_admin(actor, employee_id)
        c.require_employee(ctx, employee_id)
        return [
            c.serialize_termination(t) for t in ctx.store["terminations"].where(employee_uuid=employee_id)
        ]

    @app.post("/v1/employees/{employee_id}/terminations", status_code=201)
    async def create_termination(
        request: Request, employee_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "terminations:write")
        c.require_admin(actor)
        emp = c.require_employee(ctx, employee_id)

        eff_date = _parse_iso_date(body.get("effective_date"), "effective_date")
        run_term_payroll = bool(body.get("run_termination_payroll", False))
        term_uuid = ctx.ids.guid()

        with ctx.store.lock:
            emp["terminated"] = True
            emp["current_employment_status"] = None
            emp["version"] = c.bump_version(ctx, emp["version"])
            term_rec = ctx.store["terminations"].put(
                {
                    "id": term_uuid,
                    "uuid": term_uuid,
                    "version": c.bump_version(ctx),
                    "employee_uuid": employee_id,
                    "active": True,
                    "cancelable": True,
                    "effective_date": eff_date,
                    "run_termination_payroll": run_term_payroll,
                }
            )
            c.revoke_employee_grants(ctx, emp)

        await c.emit_webhook_event(
            ctx,
            event_type="employee.terminated",
            entity_type="Employee",
            entity_uuid=employee_id,
            resource_uuid=emp["company_uuid"],
        )
        return JSONResponse(c.serialize_termination(term_rec), status_code=201)

    # -----------------------------------------------------------------------
    # Pay Schedules & Payrolls
    # -----------------------------------------------------------------------

    @app.get("/v1/companies/{company_id}/pay_schedules")
    async def list_pay_schedules(request: Request, company_id: str) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "pay_schedules:read")
        c.require_admin(actor, "Viewing pay schedules requires Payroll Admin privileges.")
        c.require_company(ctx, company_id)
        return [
            c.serialize_pay_schedule(s) for s in ctx.store["pay_schedules"].where(company_uuid=company_id)
        ]

    @app.get("/v1/companies/{company_id}/payrolls")
    async def list_payrolls(
        request: Request,
        company_id: str,
        processed: str | None = None,
        processing_statuses: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        date_filter_by: str = "pay_period",
    ) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "payrolls:read")
        c.require_admin(actor, "Listing company payrolls requires Payroll Admin privileges.")
        c.require_company(ctx, company_id)

        processed_filter = c.parse_bool_param(processed, "processed")
        if processed_filter is None and processing_statuses:
            statuses = {s.strip().lower() for s in processing_statuses.split(",") if s.strip()}
            if statuses == {"processed"}:
                processed_filter = True
            elif statuses == {"unprocessed"}:
                processed_filter = False

        parsed_start = _parse_iso_date(start_date, "start_date") if start_date else None
        parsed_end = _parse_iso_date(end_date, "end_date") if end_date else None
        # Ensure `include=totals` is parsed/accepted (totals are always hydrated in serialized output).
        c.parse_includes(request)

        payrolls = sorted(
            ctx.store["payrolls"].where(company_uuid=company_id),
            key=lambda p: (p["pay_period"]["start_date"], p["payroll_uuid"]),
        )
        out: list[dict[str, Any]] = []
        for p in payrolls:
            if processed_filter is not None and bool(p.get("processed")) != processed_filter:
                continue
            cmp_start = p["check_date"] if date_filter_by == "check_date" else p["pay_period"]["start_date"]
            cmp_end = p["check_date"] if date_filter_by == "check_date" else p["pay_period"]["end_date"]
            if parsed_start and cmp_start < parsed_start:
                continue
            if parsed_end and cmp_end > parsed_end:
                continue
            out.append(c.serialize_payroll(p))
        return out

    def _require_company_payroll(company_id: str, payroll_id: str) -> Record:
        c.require_company(ctx, company_id)
        payroll = ctx.store["payrolls"].get(payroll_id)
        if payroll is None or payroll.get("company_uuid") != company_id:
            raise c.gusto_error(
                404,
                f"Payroll '{payroll_id}' not found.",
                entity_type="Payroll",
                entity_uuid=payroll_id,
            )
        return payroll

    @app.get("/v1/companies/{company_id}/payrolls/{payroll_id}")
    async def get_payroll(request: Request, company_id: str, payroll_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "payrolls:read")
        c.require_admin(actor, "Viewing payroll details requires Payroll Admin privileges.")
        payroll = _require_company_payroll(company_id, payroll_id)
        return c.serialize_payroll(payroll)

    @app.put("/v1/companies/{company_id}/payrolls/{payroll_id}")
    async def update_payroll(
        request: Request, company_id: str, payroll_id: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "payrolls:write")
        c.require_admin(actor, "Updating payroll requires Payroll Admin privileges.")
        payroll = _require_company_payroll(company_id, payroll_id)

        if payroll.get("processed"):
            raise c.gusto_error(
                422,
                "Processed payrolls cannot be modified.",
                error_key="payroll_already_processed",
                category="invalid_operation",
                entity_type="Payroll",
                entity_uuid=payroll_id,
            )

        c.check_optional_version(
            body.get("version"), payroll["version"], entity_type="Payroll", entity_uuid=payroll_id
        )

        updates = body.get("employee_compensations")
        if not isinstance(updates, list):
            raise c.gusto_error(422, "employee_compensations must be a list.", error_key="missing_attribute")

        with ctx.store.lock:
            by_emp = {item["employee_uuid"]: item for item in payroll["employee_compensations"]}
            for upd in updates:
                if not isinstance(upd, dict) or not isinstance(upd.get("employee_uuid"), str):
                    raise c.gusto_error(422, "Each employee_compensations entry requires employee_uuid.")
                emp_uuid = upd["employee_uuid"]
                target = by_emp.get(emp_uuid)
                if target is None:
                    emp = ctx.store["employees"].get(emp_uuid)
                    if emp is None or emp["company_uuid"] != company_id:
                        raise c.gusto_error(422, f"Unknown employee_uuid '{emp_uuid}' for this company.")
                    target = {
                        "employee_uuid": emp_uuid,
                        "excluded": False,
                        "gross_pay": "0.00",
                        "net_pay": "0.00",
                        "check_amount": "0.00",
                        "payment_method": emp.get("payment_method", "Direct Deposit"),
                        "memo": None,
                        "fixed_compensations": [],
                        "hourly_compensations": [],
                        "paid_time_off": [],
                        "taxes": [],
                        "benefits": [],
                        "deductions": [],
                        "version": c.bump_version(ctx),
                    }
                    payroll["employee_compensations"].append(target)
                    by_emp[emp_uuid] = target
                else:
                    c.check_optional_version(
                        upd.get("version"),
                        target["version"],
                        entity_type="EmployeeCompensation",
                        entity_uuid=emp_uuid,
                    )

                default_job_uuid = None
                jobs = ctx.store["jobs"].where(employee_uuid=emp_uuid)
                if jobs:
                    primary = next((j for j in jobs if j.get("primary")), jobs[0])
                    default_job_uuid = primary["uuid"]

                if "excluded" in upd:
                    target["excluded"] = bool(upd["excluded"])
                if "memo" in upd:
                    target["memo"] = upd["memo"]
                if upd.get("payment_method"):
                    target["payment_method"] = str(upd["payment_method"])
                if "fixed_compensations" in upd:
                    if not isinstance(upd["fixed_compensations"], list):
                        raise c.gusto_error(422, "fixed_compensations must be a list.")
                    target["fixed_compensations"] = _merge_fixed_comps(
                        target.get("fixed_compensations") or [],
                        upd["fixed_compensations"],
                        default_job_uuid,
                    )
                if "hourly_compensations" in upd:
                    if not isinstance(upd["hourly_compensations"], list):
                        raise c.gusto_error(422, "hourly_compensations must be a list.")
                    target["hourly_compensations"] = _merge_hourly_comps(
                        target.get("hourly_compensations") or [],
                        upd["hourly_compensations"],
                        default_job_uuid,
                    )
                if "paid_time_off" in upd:
                    if not isinstance(upd["paid_time_off"], list):
                        raise c.gusto_error(422, "paid_time_off must be a list.")
                    target["paid_time_off"] = _merge_pto(
                        target.get("paid_time_off") or [], upd["paid_time_off"]
                    )
                target["version"] = c.bump_version(ctx, target["version"])

            payroll["version"] = c.bump_version(ctx, payroll["version"])
            payroll["_needs_recalculate"] = True

        return c.serialize_payroll(payroll)

    @app.put("/v1/companies/{company_id}/payrolls/{payroll_id}/calculate")
    async def calculate_payroll_route(request: Request, company_id: str, payroll_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "payrolls:write")
        c.require_admin(actor, "Calculating payroll requires Payroll Admin privileges.")
        payroll = _require_company_payroll(company_id, payroll_id)

        if payroll.get("processed"):
            raise c.gusto_error(
                422,
                "Processed payrolls cannot be recalculated.",
                error_key="payroll_already_processed",
                category="invalid_operation",
                entity_type="Payroll",
                entity_uuid=payroll_id,
            )

        with ctx.store.lock:
            calculate_payroll(ctx, payroll, update_timestamp=True)
        return c.serialize_payroll(payroll)

    @app.put("/v1/companies/{company_id}/payrolls/{payroll_id}/submit")
    async def submit_payroll_route(request: Request, company_id: str, payroll_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "payrolls:run")
        c.require_admin(actor, "Submitting payroll requires Payroll Admin privileges.")
        payroll = _require_company_payroll(company_id, payroll_id)
        await submit_payroll(ctx, payroll)
        return c.serialize_payroll(payroll)

    # -----------------------------------------------------------------------
    # Contractors, Company Benefits & Time-Off Policies
    # -----------------------------------------------------------------------

    @app.get("/v1/companies/{company_id}/contractors")
    async def list_contractors(
        request: Request,
        company_id: str,
        page: int = 1,
        per: int = 25,
        is_active: str | None = None,
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "contractors:read")
        c.require_admin(actor, "Viewing contractors requires Payroll Admin privileges.")
        c.require_company(ctx, company_id)

        active_filter = c.parse_bool_param(is_active, "is_active")
        rows = [
            c.serialize_contractor(con)
            for con in ctx.store["contractors"].where(company_uuid=company_id)
            if active_filter is None or bool(con.get("is_active")) == active_filter
        ]
        sliced, headers = c.paginate(rows, page, per)
        return JSONResponse(sliced, headers=headers)

    @app.post("/v1/companies/{company_id}/contractors", status_code=201)
    async def create_contractor(
        request: Request, company_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "contractors:write")
        c.require_admin(actor)
        c.require_company(ctx, company_id)

        ctype = _require_str(body, "type")
        if ctype not in ("Individual", "Business"):
            raise c.gusto_error(422, "type must be 'Individual' or 'Business'.")

        wage_type = _require_str(body, "wage_type")
        if wage_type not in ("Fixed", "Hourly"):
            raise c.gusto_error(422, "wage_type must be 'Fixed' or 'Hourly'.")

        start_date = _parse_iso_date(body.get("start_date"), "start_date")

        first_name = body.get("first_name")
        last_name = body.get("last_name")
        business_name = body.get("business_name")
        if ctype == "Individual":
            first_name = _require_str(body, "first_name")
            last_name = _require_str(body, "last_name")
        else:
            business_name = _require_str(body, "business_name")

        hourly_rate: str | None = None
        if wage_type == "Hourly":
            if "hourly_rate" not in body or body["hourly_rate"] is None:
                raise c.gusto_error(422, "hourly_rate is required for Hourly contractors.")
            hourly_rate = c.money(c.to_decimal(body["hourly_rate"], field_name="hourly_rate"))
        elif body.get("hourly_rate") is not None:
            hourly_rate = c.money(c.to_decimal(body["hourly_rate"], field_name="hourly_rate"))

        contractor_uuid = ctx.ids.guid()
        self_onboarding = bool(body.get("self_onboarding", False))
        rec = ctx.store["contractors"].put(
            {
                "id": contractor_uuid,
                "uuid": contractor_uuid,
                "version": c.bump_version(ctx),
                "company_uuid": company_id,
                "type": ctype,
                "wage_type": wage_type,
                "is_active": True,
                "first_name": first_name,
                "middle_initial": body.get("middle_initial"),
                "last_name": last_name,
                "business_name": business_name,
                "ein": body.get("ein"),
                "has_ein": bool(body.get("ein")),
                "email": body.get("email"),
                "start_date": start_date,
                "hourly_rate": hourly_rate,
                "file_new_hire_report": bool(body.get("file_new_hire_report", False)),
                "work_state": body.get("work_state"),
                "onboarded": not self_onboarding,
                "onboarding_status": (
                    "self_onboarding_invited" if self_onboarding else "onboarding_completed"
                ),
                "payment_method": str(body.get("payment_method") or "Direct Deposit"),
                "address": body.get("address"),
            }
        )
        await c.emit_webhook_event(
            ctx,
            event_type="contractor.created",
            entity_type="Contractor",
            entity_uuid=contractor_uuid,
            resource_uuid=company_id,
        )
        return JSONResponse(c.serialize_contractor(rec), status_code=201)

    @app.get("/v1/contractors/{contractor_id}")
    async def get_contractor(request: Request, contractor_id: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "contractors:read")
        c.require_admin(actor)
        con = ctx.store["contractors"].get(contractor_id)
        if con is None:
            raise c.gusto_error(
                404,
                f"Contractor '{contractor_id}' not found.",
                entity_type="Contractor",
                entity_uuid=contractor_id,
            )
        return c.serialize_contractor(con)

    @app.put("/v1/contractors/{contractor_id}")
    async def update_contractor(
        request: Request, contractor_id: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "contractors:write")
        c.require_admin(actor)
        con = ctx.store["contractors"].get(contractor_id)
        if con is None:
            raise c.gusto_error(
                404,
                f"Contractor '{contractor_id}' not found.",
                entity_type="Contractor",
                entity_uuid=contractor_id,
            )
        c.require_version(
            body.get("version"), con["version"], entity_type="Contractor", entity_uuid=contractor_id
        )

        with ctx.store.lock:
            if "type" in body:
                if body["type"] not in ("Individual", "Business"):
                    raise c.gusto_error(422, "type must be 'Individual' or 'Business'.")
                con["type"] = body["type"]
            if "wage_type" in body:
                if body["wage_type"] not in ("Fixed", "Hourly"):
                    raise c.gusto_error(422, "wage_type must be 'Fixed' or 'Hourly'.")
                con["wage_type"] = body["wage_type"]
            if "start_date" in body and body["start_date"] is not None:
                con["start_date"] = _parse_iso_date(body["start_date"], "start_date")
            if "hourly_rate" in body:
                con["hourly_rate"] = (
                    c.money(c.to_decimal(body["hourly_rate"], field_name="hourly_rate"))
                    if body["hourly_rate"] is not None
                    else None
                )
            for field in (
                "first_name",
                "middle_initial",
                "last_name",
                "business_name",
                "email",
                "work_state",
                "payment_method",
                "address",
            ):
                if field in body:
                    con[field] = body[field]
            if "ein" in body:
                con["ein"] = body["ein"]
                con["has_ein"] = bool(body["ein"])
            if "is_active" in body:
                con["is_active"] = bool(body["is_active"])
            if "file_new_hire_report" in body:
                con["file_new_hire_report"] = bool(body["file_new_hire_report"])
            con["version"] = c.bump_version(ctx, con["version"])

        await c.emit_webhook_event(
            ctx,
            event_type="contractor.updated",
            entity_type="Contractor",
            entity_uuid=contractor_id,
            resource_uuid=con["company_uuid"],
        )
        return c.serialize_contractor(con)

    @app.get("/v1/companies/{company_id}/company_benefits")
    async def list_company_benefits(
        request: Request, company_id: str, active: str | None = None
    ) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "company_benefits:read")
        c.require_admin(actor)
        c.require_company(ctx, company_id)
        active_filter = c.parse_bool_param(active, "active")
        return [
            c.serialize_company_benefit(b)
            for b in ctx.store["company_benefits"].where(company_uuid=company_id)
            if active_filter is None or bool(b.get("active")) == active_filter
        ]

    @app.post("/v1/companies/{company_id}/company_benefits", status_code=201)
    async def create_company_benefit(
        request: Request, company_id: str, body: dict[str, Any] = Body(...)
    ) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "company_benefits:write")
        c.require_admin(actor)
        c.require_company(ctx, company_id)

        raw_type = body.get("benefit_type")
        if isinstance(raw_type, bool) or not isinstance(raw_type, int):
            raise c.gusto_error(422, "benefit_type must be an integer.", error_key="invalid_attribute_value")
        description = _require_str(body, "description")
        b_uuid = ctx.ids.guid()

        rec = ctx.store["company_benefits"].put(
            {
                "id": b_uuid,
                "uuid": b_uuid,
                "version": c.bump_version(ctx),
                "company_uuid": company_id,
                "benefit_type": raw_type,
                "active": bool(body.get("active", True)),
                "description": description,
                "responsible_for_employer_taxes": bool(body.get("responsible_for_employer_taxes", False)),
                "responsible_for_employee_w2": bool(body.get("responsible_for_employee_w2", False)),
                "deletable": True,
                "supports_percentage_amounts": bool(body.get("supports_percentage_amounts", raw_type == 5)),
            }
        )
        await c.emit_webhook_event(
            ctx,
            event_type="company_benefit.created",
            entity_type="CompanyBenefit",
            entity_uuid=b_uuid,
            resource_uuid=company_id,
        )
        return JSONResponse(c.serialize_company_benefit(rec), status_code=201)

    @app.get("/v1/companies/{company_id}/time_off_policies")
    async def list_time_off_policies(request: Request, company_id: str) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "time_off_policies:read")
        c.require_admin(actor)
        c.require_company(ctx, company_id)
        return [
            c.serialize_time_off_policy(p)
            for p in ctx.store["time_off_policies"].where(company_uuid=company_id)
        ]

    # -----------------------------------------------------------------------
    # Webhook Subscriptions & Verification Handshake
    # -----------------------------------------------------------------------

    @app.get("/v1/webhook_subscriptions")
    async def list_webhook_subscriptions(request: Request) -> list[dict[str, Any]]:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:read")
        c.require_admin(actor)
        return [c.serialize_webhook_subscription(s) for s in ctx.store["webhook_subscriptions"]]

    @app.post("/v1/webhook_subscriptions", status_code=201)
    async def create_webhook_subscription(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:write")
        c.require_admin(actor)

        url = _validate_url(body.get("url"))
        sub_types = _validate_subscription_types(body.get("subscription_types"))
        sub_uuid = ctx.ids.guid()
        token = ctx.ids.hex(32)

        sub = ctx.store["webhook_subscriptions"].put(
            {
                "id": sub_uuid,
                "uuid": sub_uuid,
                "url": url,
                "status": "pending",
                "subscription_types": sub_types,
                "_verification_token": token,
            }
        )
        await _send_verification_handshake(ctx, sub)
        return JSONResponse(c.serialize_webhook_subscription(sub), status_code=201)

    @app.get("/v1/webhook_subscriptions/{subscription_uuid}")
    async def get_webhook_subscription(request: Request, subscription_uuid: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:read")
        c.require_admin(actor)
        sub = ctx.store["webhook_subscriptions"].get(subscription_uuid)
        if sub is None:
            raise c.gusto_error(
                404,
                f"Webhook subscription '{subscription_uuid}' not found.",
                entity_type="WebhookSubscription",
                entity_uuid=subscription_uuid,
            )
        return c.serialize_webhook_subscription(sub)

    @app.put("/v1/webhook_subscriptions/{subscription_uuid}")
    async def update_webhook_subscription(
        request: Request, subscription_uuid: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:write")
        c.require_admin(actor)
        sub = ctx.store["webhook_subscriptions"].get(subscription_uuid)
        if sub is None:
            raise c.gusto_error(
                404,
                f"Webhook subscription '{subscription_uuid}' not found.",
                entity_type="WebhookSubscription",
                entity_uuid=subscription_uuid,
            )
        sub_types = _validate_subscription_types(body.get("subscription_types"))
        sub["subscription_types"] = sub_types
        return c.serialize_webhook_subscription(sub)

    @app.delete("/v1/webhook_subscriptions/{subscription_uuid}", status_code=204)
    async def delete_webhook_subscription(request: Request, subscription_uuid: str) -> Response:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:write")
        c.require_admin(actor)
        sub = ctx.store["webhook_subscriptions"].get(subscription_uuid)
        if sub is None:
            raise c.gusto_error(
                404,
                f"Webhook subscription '{subscription_uuid}' not found.",
                entity_type="WebhookSubscription",
                entity_uuid=subscription_uuid,
            )
        ctx.store["webhook_subscriptions"].delete(subscription_uuid)
        return Response(status_code=204)

    @app.put("/v1/webhook_subscriptions/{subscription_uuid}/verify")
    async def verify_webhook_subscription(
        request: Request, subscription_uuid: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:write")
        c.require_admin(actor)
        sub = ctx.store["webhook_subscriptions"].get(subscription_uuid)
        if sub is None:
            raise c.gusto_error(
                404,
                f"Webhook subscription '{subscription_uuid}' not found.",
                entity_type="WebhookSubscription",
                entity_uuid=subscription_uuid,
            )
        provided = body.get("verification_token")
        expected = str(sub.get("_verification_token") or "")
        if not isinstance(provided, str) or not provided or not hmac.compare_digest(provided, expected):
            raise c.gusto_error(
                422,
                "Verification token is invalid.",
                error_key="invalid_verification_token",
                category="invalid_attribute_value",
                entity_type="WebhookSubscription",
                entity_uuid=subscription_uuid,
            )
        sub["status"] = "verified"
        return c.serialize_webhook_subscription(sub)

    @app.get("/v1/webhook_subscriptions/{subscription_uuid}/request_verification_token")
    async def request_verification_token(request: Request, subscription_uuid: str) -> dict[str, Any]:
        actor = _authenticate_with_scope(request, ctx, "webhook_subscriptions:read")
        c.require_admin(actor)
        sub = ctx.store["webhook_subscriptions"].get(subscription_uuid)
        if sub is None:
            raise c.gusto_error(
                404,
                f"Webhook subscription '{subscription_uuid}' not found.",
                entity_type="WebhookSubscription",
                entity_uuid=subscription_uuid,
            )
        await _send_verification_handshake(ctx, sub)
        return {}
