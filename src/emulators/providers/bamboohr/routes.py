"""BambooHR REST API v1 route handlers and shared mutation helpers."""

from __future__ import annotations

import base64
from datetime import date, timedelta
from typing import Any
from xml.sax.saxutils import escape

from fastapi import APIRouter, Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext, external_base
from emulators.core.store import Record
from emulators.providers.bamboohr import common as c
from emulators.world.documents import make_csv

# Valid 1x1 transparent PNG returned by /employees/{id}/photo/{size}.
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

_DEFAULT_EMPLOYEE_FIELDS: tuple[str, ...] = (
    "firstName",
    "lastName",
    "displayName",
    "preferredName",
    "jobTitle",
    "department",
    "division",
    "location",
    "workEmail",
    "workPhone",
    "mobilePhone",
    "supervisorId",
    "supervisor",
    "hireDate",
    "status",
    "employeeNumber",
)


def _employee_photo_url(request: Request, prefix: str, employee_id: str) -> str:
    return f"{external_base(request)}{prefix}/employees/{employee_id}/photo/small"


def _project_directory_employee(request: Request, prefix: str, emp: Record) -> dict[str, Any]:
    return {
        "id": emp["id"],
        "displayName": emp.get("displayName"),
        "firstName": emp.get("firstName"),
        "lastName": emp.get("lastName"),
        "preferredName": emp.get("preferredName"),
        "jobTitle": emp.get("jobTitle"),
        "workPhone": emp.get("workPhone"),
        "mobilePhone": emp.get("mobilePhone"),
        "workEmail": emp.get("workEmail"),
        "department": emp.get("department"),
        "location": emp.get("location"),
        "division": emp.get("division"),
        "pronouns": emp.get("pronouns"),
        "workPhoneExtension": emp.get("workPhoneExtension"),
        "supervisor": emp.get("supervisor"),
        "supervisorId": emp.get("supervisorId"),
        "photoUploaded": bool(emp.get("photoUploaded", True)),
        "photoUrl": _employee_photo_url(request, prefix, emp["id"]),
    }


def _directory_xml(fields: list[dict[str, str]], employees: list[dict[str, Any]]) -> str:
    f_xml = "".join(
        f'<field id="{escape(f["id"])}" type="{escape(f["type"])}">{escape(f["name"])}</field>'
        for f in fields
    )
    e_parts: list[str] = []
    for emp in employees:
        inner = "".join(
            f'<field id="{escape(k)}">{escape("" if v is None else str(v))}</field>'
            for k, v in emp.items()
            if k != "id"
        )
        e_parts.append(f'<employee id="{escape(str(emp["id"]))}">{inner}</employee>')
    return f"<directory><fieldset>{f_xml}</fieldset><employees>{''.join(e_parts)}</employees></directory>"


def _employee_xml(emp_id: str, data: dict[str, Any]) -> str:
    inner = "".join(
        f'<field id="{escape(k)}">{escape("" if v is None else str(v))}</field>'
        for k, v in data.items()
        if k != "id"
    )
    return f'<employee id="{escape(emp_id)}">{inner}</employee>'


def _table_xml(table_name: str, rows: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for row in rows:
        rid = escape(str(row.get("id", "")))
        eid = escape(str(row.get("employeeId", "")))
        fields_xml = []
        for k, v in row.items():
            if k in ("id", "employeeId"):
                continue
            if isinstance(v, dict):
                val = v.get("value", "")
                cur = v.get("currency", "")
                attr = f' currency="{escape(str(cur))}"' if cur else ""
                fields_xml.append(f'<field id="{escape(k)}"{attr}>{escape(str(val))}</field>')
            else:
                fields_xml.append(f'<field id="{escape(k)}">{escape("" if v is None else str(v))}</field>')
        parts.append(f'<row id="{rid}" employeeId="{eid}">{"".join(fields_xml)}</row>')
    return f'<table alias="{escape(table_name)}">{"".join(parts)}</table>'


def _format_time_off_request(
    ctx: ProviderContext,
    principal: c.AuthPrincipal,
    rec: Record,
) -> dict[str, Any]:
    target_emp = ctx.store["employees"].get(rec["employeeId"])
    t_rec = ctx.store["time_off_types"].get(rec["typeId"]) or {
        "id": rec["typeId"],
        "name": rec.get("typeName", "Time Off"),
        "icon": "calendar",
    }
    is_self = principal.employee is not None and principal.employee["id"] == rec["employeeId"]
    can_approve = target_emp is not None and c.can_approve_time_off(ctx, principal, target_emp)
    is_pending = rec["status"] == "requested"
    can_cancel = rec["status"] in ("requested", "approved") and (is_self or can_approve)

    return {
        "id": rec["id"],
        "employeeId": rec["employeeId"],
        "name": rec.get("name") or (target_emp["displayName"] if target_emp else ""),
        "status": {
            "lastChanged": rec.get("statusLastChanged"),
            "lastChangedByUserId": rec.get("statusLastChangedByUserId"),
            "status": rec["status"],
        },
        "start": rec["start"],
        "end": rec["end"],
        "created": rec["created"],
        "type": {
            "id": str(t_rec["id"]),
            "name": t_rec["name"],
            "icon": t_rec.get("icon", "calendar"),
        },
        "amount": {
            "unit": rec.get("unit", "days"),
            "amount": str(rec.get("amount", 0)),
        },
        "actions": {
            "view": True,
            "edit": bool(principal.is_admin or (is_self and is_pending)),
            "cancel": bool(can_cancel),
            "approve": bool(can_approve and is_pending),
            "deny": bool(can_approve and is_pending),
            "bypass": bool(principal.is_admin and is_pending),
        },
        "dates": dict(rec.get("dates") or {}),
        "notes": dict(rec.get("notes") or {}),
    }


def _sync_supervisor_fields(ctx: ProviderContext, emp: Record) -> None:
    sup_id = emp.get("supervisorId")
    if sup_id:
        sup = ctx.store["employees"].get(str(sup_id))
        if sup is not None:
            emp["supervisorId"] = sup["id"]
            emp["supervisorEId"] = sup["id"]
            emp["supervisor"] = sup["displayName"]
            emp["supervisorEmail"] = sup["workEmail"]
            return
    emp["supervisorId"] = None
    emp["supervisorEId"] = None
    emp["supervisor"] = None
    emp["supervisorEmail"] = None


def _resolve_department_id(ctx: ProviderContext, department: Any) -> str | None:
    if department is None:
        return None
    dept_name = str(department).strip()
    if not dept_name:
        return None
    dept_lower = dept_name.lower()
    return next(
        (d.id for d in ctx.world.departments if d.name.lower() == dept_lower or d.id.lower() == dept_lower),
        None,
    )


def _normalize_comp_rate(raw_rate: Any, default_currency: str = "USD") -> dict[str, str]:
    if isinstance(raw_rate, dict):
        val = raw_rate.get("value", "0.00")
        cur = str(raw_rate.get("currency") or default_currency)
        try:
            formatted = f"{float(val):.2f}"
        except (TypeError, ValueError):
            formatted = str(val)
        return {"value": formatted, "currency": cur}
    try:
        formatted = f"{float(raw_rate):.2f}"
    except (TypeError, ValueError):
        formatted = str(raw_rate or "0.00")
    return {"value": formatted, "currency": default_currency}


async def create_employee_record(
    ctx: ProviderContext,
    payload: dict[str, Any],
    *,
    request: Request | None = None,
) -> Record:
    """Create a new employee plus initial tabular history rows and emit webhooks."""
    first = str(payload.get("firstName") or "").strip()
    last = str(payload.get("lastName") or "").strip()
    if not first or not last:
        raise c.bamboohr_error(400, "firstName and lastName are required.", request=request)

    new_id = c.next_numeric_id(ctx, "employees", start=101)
    now_iso = isoformat_z(ctx.clock.now())
    today_iso = ctx.clock.now().date().isoformat()
    username = f"{first.lower().replace(' ', '')}.{last.lower().replace(' ', '')}"
    email = str(payload.get("workEmail") or f"{username}@{ctx.world.org.domain}").strip()
    hire_date = str(payload.get("hireDate") or today_iso)
    dept_name = str(payload.get("department") or "Advisory")
    division = str(payload.get("division") or "Client Services")
    location = str(payload.get("location") or "Toronto (HQ)")
    job_title = str(payload.get("jobTitle") or "Associate")
    currency = str(payload.get("currency") or ctx.world.org.currency)
    pay_rate_raw = payload.get("payRate", "95000.00")
    try:
        pay_rate_str = f"{float(pay_rate_raw):.2f}"
    except (TypeError, ValueError):
        pay_rate_str = str(pay_rate_raw)
    pay_type = str(payload.get("payType") or "Salary")
    pay_per = str(payload.get("payPer") or "Year")
    pay_period = str(payload.get("payPeriod") or "Semi-Monthly")
    status = str(payload.get("status") or "Active")

    dept_id = _resolve_department_id(ctx, dept_name)
    office_id = next(
        (o.id for o in ctx.world.offices if o.name.lower() == location.lower() or o.id == location.lower()),
        "toronto",
    )

    emp: Record = {
        "id": new_id,
        "employeeNumber": str(payload.get("employeeNumber") or f"HAG-{1000 + int(new_id)}"),
        "firstName": first,
        "lastName": last,
        "preferredName": str(payload.get("preferredName") or first),
        "displayName": str(payload.get("displayName") or f"{first} {last}"),
        "fullName1": f"{first} {last}",
        "fullName2": f"{last}, {first}",
        "workEmail": email,
        "homeEmail": str(payload.get("homeEmail") or f"{username}@personal.example"),
        "jobTitle": job_title,
        "department": dept_name,
        "division": division,
        "location": location,
        "supervisorId": str(payload["supervisorId"]) if payload.get("supervisorId") else None,
        "supervisorEId": str(payload["supervisorId"]) if payload.get("supervisorId") else None,
        "supervisor": None,
        "supervisorEmail": None,
        "workPhone": payload.get("workPhone"),
        "mobilePhone": payload.get("mobilePhone"),
        "workPhoneExtension": str(payload.get("workPhoneExtension") or str(2000 + int(new_id))),
        "hireDate": hire_date,
        "terminationDate": payload.get("terminationDate"),
        "status": status,
        "employmentHistoryStatus": str(payload.get("employmentHistoryStatus") or "Full-Time"),
        "pronouns": payload.get("pronouns"),
        "dateOfBirth": str(payload.get("dateOfBirth") or "1992-04-10"),
        "ssn": str(payload.get("ssn") or f"900-00-{int(new_id):04d}"),
        "address1": str(payload.get("address1") or "100 King Street West"),
        "city": str(payload.get("city") or "Toronto"),
        "state": str(payload.get("state") or "ON"),
        "zipCode": str(payload.get("zipCode") or "M5X 1A9"),
        "country": str(payload.get("country") or "Canada"),
        "payRate": pay_rate_str,
        "payType": pay_type,
        "payPer": pay_per,
        "payPeriod": pay_period,
        "currency": currency,
        "flsaCode": str(payload.get("flsaCode") or "Exempt"),
        "photoUploaded": True,
        "lastChanged": now_iso,
        "changeAction": "Inserted",
        "_world_id": None,
        "_department_id": dept_id,
        "_office_id": office_id,
        "_is_admin": False,
        "_is_partner": False,
        "_username": username,
        "_timezone": "America/Toronto",
        "_locale": "en-US",
    }
    _sync_supervisor_fields(ctx, emp)
    ctx.store["employees"].put(emp)

    # Initial tabular records so tables immediately reflect the new hire.
    ji_id = c.next_numeric_id(ctx, "job_info", start=2001)
    ctx.store["job_info"].put(
        {
            "id": ji_id,
            "employeeId": new_id,
            "date": hire_date,
            "location": location,
            "division": division,
            "department": dept_name,
            "jobTitle": job_title,
            "reportsTo": emp.get("supervisor") or "",
        }
    )
    comp_id = c.next_numeric_id(ctx, "compensations", start=3001)
    ctx.store["compensations"].put(
        {
            "id": comp_id,
            "employeeId": new_id,
            "startDate": hire_date,
            "rate": {"value": pay_rate_str, "currency": currency},
            "type": pay_type,
            "exempt": emp["flsaCode"],
            "reason": "Hire",
            "comment": "Initial hire compensation",
            "paidPer": pay_per,
            "paySchedule": pay_period,
        }
    )
    es_id = c.next_numeric_id(ctx, "employment_status", start=4001)
    ctx.store["employment_status"].put(
        {
            "id": es_id,
            "employeeId": new_id,
            "date": hire_date,
            "employmentStatus": emp["employmentHistoryStatus"],
            "comment": "Initial hire",
            "terminationReasonId": None,
            "terminationTypeId": None,
            "terminationRehireId": None,
        }
    )

    changed_fields = sorted(k for k in payload if not str(k).startswith("_")) or [
        "firstName",
        "lastName",
        "status",
    ]
    await c.dispatch_webhooks(
        ctx,
        event_type="employee.created",
        employee=emp,
        action="Inserted",
        changed_fields=changed_fields,
    )
    return emp


async def terminate_employee_record(
    ctx: ProviderContext,
    employee_identifier: str,
    *,
    termination_date: str | None = None,
    reason: str = "Voluntary resignation",
    termination_type: str = "Voluntary",
    eligible_for_rehire: str = "Yes",
    request: Request | None = None,
) -> Record:
    """Terminate an employee, append an employment_status row, revoke tokens, and emit webhooks."""
    emp = c.resolve_employee(ctx, employee_identifier)
    if emp is None:
        raise c.bamboohr_error(404, f"Employee '{employee_identifier}' not found.", request=request)

    term_date = termination_date or ctx.clock.now().date().isoformat()
    now_iso = isoformat_z(ctx.clock.now())
    emp["status"] = "Inactive"
    emp["employmentHistoryStatus"] = "Terminated"
    emp["terminationDate"] = term_date
    emp["lastChanged"] = now_iso
    emp["changeAction"] = "Deleted"

    es_id = c.next_numeric_id(ctx, "employment_status", start=4001)
    ctx.store["employment_status"].put(
        {
            "id": es_id,
            "employeeId": emp["id"],
            "date": term_date,
            "employmentStatus": "Terminated",
            "comment": reason,
            "terminationReasonId": reason,
            "terminationTypeId": termination_type,
            "terminationRehireId": eligible_for_rehire,
        }
    )

    # Revoke active OAuth/Bearer tokens for the departed employee.
    ctx.tokens.revoke_user(emp["id"])
    if emp.get("_world_id"):
        ctx.tokens.revoke_user(str(emp["_world_id"]))

    await c.dispatch_webhooks(
        ctx,
        event_type="employee.terminated",
        employee=emp,
        action="Deleted",
        changed_fields=["status", "employmentHistoryStatus", "terminationDate"],
    )
    return emp


async def create_time_off_request_record(
    ctx: ProviderContext,
    emp: Record,
    payload: dict[str, Any],
    *,
    actor: Record | None,
    allow_preapproved: bool,
    request: Request | None = None,
) -> Record:
    """Validate and insert a time-off request into ``ctx.store['time_off_requests']``."""
    start_str = str(payload.get("start") or "").strip()
    end_str = str(payload.get("end") or "").strip()
    if not start_str or not end_str:
        raise c.bamboohr_error(400, "start and end dates (YYYY-MM-DD) are required.", request=request)
    try:
        dates_map = c.business_days_map(start_str, end_str)
    except ValueError as exc:
        raise c.bamboohr_error(400, f"Invalid start/end date range: {exc}", request=request) from exc

    raw_type = payload.get("timeOffTypeId") or payload.get("typeId") or payload.get("type")
    if raw_type is None or str(raw_type).strip() == "":
        raise c.bamboohr_error(400, "timeOffTypeId is required.", request=request)
    type_needle = str(raw_type).strip()
    t_rec = ctx.store["time_off_types"].get(type_needle)
    if t_rec is None:
        t_rec = next(
            (t for t in ctx.store["time_off_types"] if t["name"].lower() == type_needle.lower()),
            None,
        )
    if t_rec is None:
        raise c.bamboohr_error(400, f"Unknown timeOffTypeId '{raw_type}'.", request=request)

    requested_status = str(payload.get("status") or "requested").strip().lower()
    if requested_status not in ("requested", "approved"):
        raise c.bamboohr_error(400, "Initial status must be 'requested' or 'approved'.", request=request)
    if requested_status == "approved" and not allow_preapproved:
        raise c.bamboohr_error(
            403,
            "Only HR Administrators can submit pre-approved time off requests.",
            request=request,
        )

    raw_dates = payload.get("dates")
    if isinstance(raw_dates, dict) and raw_dates:
        dates_map = {str(k): str(v) for k, v in raw_dates.items()}
    elif isinstance(raw_dates, list) and raw_dates:
        parsed_dates: dict[str, str] = {}
        for item in raw_dates:
            if isinstance(item, dict) and item.get("ymd"):
                parsed_dates[str(item["ymd"])] = str(item.get("amount", 1))
        if parsed_dates:
            dates_map = parsed_dates

    amount_raw = payload.get("amount")
    if amount_raw is not None and str(amount_raw).strip() != "":
        try:
            amount_num: int | float = float(amount_raw)
            if amount_num.is_integer():
                amount_num = int(amount_num)
        except (TypeError, ValueError) as exc:
            raise c.bamboohr_error(400, "amount must be numeric.", request=request) from exc
    else:
        amount_num = len(dates_map)

    notes_dict: dict[str, str] = {}
    raw_notes = payload.get("notes")
    if isinstance(raw_notes, list):
        for entry in raw_notes:
            if isinstance(entry, dict) and entry.get("note"):
                sender = str(entry.get("from") or "employee")
                notes_dict[sender] = str(entry["note"])
    elif isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            if v:
                notes_dict[str(k)] = str(v)
    elif isinstance(raw_notes, str) and raw_notes.strip():
        notes_dict["employee"] = raw_notes.strip()
    if payload.get("note") and "employee" not in notes_dict:
        notes_dict["employee"] = str(payload["note"])

    req_id = c.next_numeric_id(ctx, "time_off_requests", start=1001)
    today_iso = ctx.clock.now().date().isoformat()
    rec: Record = {
        "id": req_id,
        "employeeId": emp["id"],
        "name": emp["displayName"],
        "status": requested_status,
        "statusLastChanged": today_iso,
        "statusLastChangedByUserId": (actor["id"] if actor is not None else emp["id"]),
        "typeId": str(t_rec["id"]),
        "typeName": t_rec["name"],
        "start": start_str,
        "end": end_str,
        "created": today_iso,
        "amount": amount_num,
        "unit": t_rec.get("units", "days"),
        "dates": dates_map,
        "notes": notes_dict,
    }
    ctx.store["time_off_requests"].put(rec)
    return rec


async def update_time_off_status_record(
    ctx: ProviderContext,
    req_rec: Record,
    *,
    new_status: str,
    actor: Record | None,
    note: str | None = None,
    is_self_cancel: bool = False,
) -> Record:
    """Apply a status transition on a time-off request and deliver webhooks."""
    today_iso = ctx.clock.now().date().isoformat()
    req_rec["status"] = new_status
    req_rec["statusLastChanged"] = today_iso
    if actor is not None:
        req_rec["statusLastChangedByUserId"] = actor["id"]
    if note:
        notes = dict(req_rec.get("notes") or {})
        notes["employee" if is_self_cancel else "manager"] = note
        req_rec["notes"] = notes

    emp = ctx.store["employees"].get(req_rec["employeeId"])
    if emp is not None:
        await c.dispatch_webhooks(
            ctx,
            event_type="time_off.status_updated",
            employee=emp,
            action="Updated",
            changed_fields=["timeOff", "timeOffRequest", "timeOffStatus", "status"],
            extra={
                "timeOffRequest": {
                    "id": req_rec["id"],
                    "employeeId": req_rec["employeeId"],
                    "status": req_rec["status"],
                    "start": req_rec["start"],
                    "end": req_rec["end"],
                    "type": req_rec["typeName"],
                    "note": note or "",
                }
            },
        )
    return req_rec


def _build_v1_router(ctx: ProviderContext, *, has_company_param: bool) -> APIRouter:
    router = APIRouter()

    def _resolve_company_and_prefix(request: Request, company: str | None) -> tuple[str, str]:
        if has_company_param:
            slug = c.validate_company(request, ctx, company or "")
            return slug, f"/api/gateway.php/{company}/v1"
        return ctx.world.org.slug, "/v1"

    # ------------------------------------------------------------------
    # Employees
    # ------------------------------------------------------------------

    @router.get("/employees/directory")
    async def get_directory(request: Request, company: str | None = None) -> Response:
        _, prefix = _resolve_company_and_prefix(request, company)
        c.authenticate(request, ctx)
        fields = [dict(f) for f in c.DIRECTORY_FIELD_SPEC]
        employees = [
            _project_directory_employee(request, prefix, emp)
            for emp in ctx.store["employees"]
            if emp.get("status") == "Active"
        ]
        return c.render_response(
            request,
            {"fields": fields, "employees": employees},
            xml_body=_directory_xml(fields, employees),
        )

    @router.get("/employees/changed")
    async def get_changed_employees(
        request: Request,
        since: str | None = None,
        type: str | None = None,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)

        since_dt = None
        if since:
            try:
                since_dt = parse_instant(since)
            except ValueError as exc:
                raise c.bamboohr_error(400, f"Invalid 'since' timestamp '{since}'.", request=request) from exc

        action_filter: str | None = None
        if type:
            norm_type = type.strip().lower()
            if norm_type not in ("inserted", "updated", "deleted"):
                raise c.bamboohr_error(
                    400,
                    "Parameter 'type' must be one of: inserted, updated, deleted.",
                    request=request,
                )
            action_filter = norm_type.capitalize()

        changed: dict[str, dict[str, Any]] = {}
        latest_ts: str | None = None
        for emp in ctx.store["employees"]:
            if not principal.is_admin and emp.get("status") != "Active":
                continue
            last_changed_str = emp.get("lastChanged") or isoformat_z(ctx.world.anchor)
            emp_action = emp.get("changeAction") or "Updated"
            if since_dt is not None:
                try:
                    emp_dt = parse_instant(last_changed_str)
                except ValueError:
                    emp_dt = ctx.world.anchor
                if emp_dt < since_dt:
                    continue
            if action_filter is not None and emp_action != action_filter:
                continue
            changed[emp["id"]] = {
                "id": emp["id"],
                "action": emp_action,
                "lastChanged": last_changed_str,
            }
            if latest_ts is None or last_changed_str > latest_ts:
                latest_ts = last_changed_str

        payload = {
            "latest": latest_ts or isoformat_z(ctx.clock.now()),
            "employees": changed,
        }
        return c.render_response(request, payload, xml_root="changeList")

    async def _create_employee(
        request: Request,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _, prefix = _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        c.require_admin(request, principal, "Only HR Administrators may create employees.")
        emp = await create_employee_record(ctx, payload, request=request)
        location_url = f"{external_base(request)}{prefix}/employees/{emp['id']}"
        body = {k: v for k, v in emp.items() if not k.startswith("_")}
        body["photoUrl"] = _employee_photo_url(request, prefix, emp["id"])
        return c.render_response(
            request,
            body,
            status_code=201,
            headers={"Location": location_url},
            xml_body=_employee_xml(emp["id"], body),
        )

    router.add_api_route("/employees/", _create_employee, methods=["POST"])
    router.add_api_route("/employees", _create_employee, methods=["POST"], include_in_schema=False)

    @router.get("/employees/{employee_id}/photo/{size}")
    async def get_employee_photo(
        request: Request,
        employee_id: str,
        size: str,
        company: str | None = None,
    ) -> Response:
        del size
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)
        if target.get("status") != "Active" and not principal.is_admin:
            raise c.bamboohr_error(
                403, "You do not have permission to view inactive employees.", request=request
            )
        return Response(content=_TINY_PNG, media_type="image/png")

    @router.get("/employees/{employee_id}")
    async def get_employee(
        request: Request,
        employee_id: str,
        fields: str | None = None,
        company: str | None = None,
    ) -> Response:
        _, prefix = _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)

        if target.get("status") != "Active" and not principal.is_admin:
            raise c.bamboohr_error(
                403, "You do not have permission to view inactive employees.", request=request
            )

        requested = (
            [f.strip() for f in fields.split(",") if f.strip()] if fields else list(_DEFAULT_EMPLOYEE_FIELDS)
        )
        forbidden = [f for f in requested if not c.can_view_employee_field(ctx, principal, target, f)]
        if forbidden:
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to read restricted employee field(s): {', '.join(forbidden)}.",
                request=request,
            )

        out: dict[str, Any] = {"id": target["id"]}
        for field_name in requested:
            if field_name == "id":
                continue
            if field_name == "photoUrl":
                out["photoUrl"] = _employee_photo_url(request, prefix, target["id"])
            elif field_name.startswith("_"):
                out[field_name] = None
            else:
                out[field_name] = target.get(field_name)

        return c.render_response(request, out, xml_body=_employee_xml(target["id"], out))

    @router.post("/employees/{employee_id}")
    async def update_employee(
        request: Request,
        employee_id: str,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)

        is_self = principal.employee is not None and principal.employee["id"] == target["id"]
        if not principal.is_admin:
            if not is_self:
                raise c.bamboohr_error(
                    403,
                    "You do not have permission to update another employee's record.",
                    request=request,
                )
            disallowed = [k for k in payload if k not in c.SELF_SERVICE_FIELDS]
            if disallowed:
                raise c.bamboohr_error(
                    403,
                    f"Insufficient permissions to update restricted field(s): {', '.join(sorted(disallowed))}.",
                    request=request,
                )

        if not isinstance(payload, dict) or not payload:
            raise c.bamboohr_error(400, "Update payload must be a non-empty JSON object.", request=request)

        changed_fields: list[str] = []
        job_changed = False
        comp_changed = False
        status_changed = False
        now_iso = isoformat_z(ctx.clock.now())
        today_iso = ctx.clock.now().date().isoformat()

        for k, v in payload.items():
            if k in ("id",) or str(k).startswith("_"):
                continue
            if k == "payRate" and v is not None:
                try:
                    v = f"{float(v):.2f}"
                except (TypeError, ValueError):
                    v = str(v)
            if target.get(k) != v:
                changed_fields.append(k)
            target[k] = v
            if k in ("jobTitle", "department", "division", "location", "supervisorId"):
                job_changed = True
            if k in ("payRate", "payType", "payPer", "payPeriod", "currency"):
                comp_changed = True
            if k in ("status", "employmentHistoryStatus", "terminationDate"):
                status_changed = True

        if "firstName" in payload or "lastName" in payload:
            first = str(target.get("firstName") or "")
            last = str(target.get("lastName") or "")
            if "displayName" not in payload:
                target["displayName"] = f"{first} {last}".strip()
            target["fullName1"] = f"{first} {last}".strip()
            target["fullName2"] = f"{last}, {first}".strip(", ")

        if "supervisorId" in payload:
            _sync_supervisor_fields(ctx, target)
        if "department" in payload:
            target["_department_id"] = _resolve_department_id(ctx, target.get("department"))

        target["lastChanged"] = now_iso
        if target.get("status") == "Inactive":
            target["changeAction"] = "Deleted"
            if not target.get("terminationDate"):
                target["terminationDate"] = today_iso
            target["employmentHistoryStatus"] = "Terminated"
            ctx.tokens.revoke_user(target["id"])
            if target.get("_world_id"):
                ctx.tokens.revoke_user(str(target["_world_id"]))
        else:
            target["changeAction"] = "Updated"

        if job_changed:
            ji_id = c.next_numeric_id(ctx, "job_info", start=2001)
            ctx.store["job_info"].put(
                {
                    "id": ji_id,
                    "employeeId": target["id"],
                    "date": today_iso,
                    "location": target.get("location"),
                    "division": target.get("division"),
                    "department": target.get("department"),
                    "jobTitle": target.get("jobTitle"),
                    "reportsTo": target.get("supervisor") or "",
                }
            )
        if comp_changed:
            comp_id = c.next_numeric_id(ctx, "compensations", start=3001)
            ctx.store["compensations"].put(
                {
                    "id": comp_id,
                    "employeeId": target["id"],
                    "startDate": today_iso,
                    "rate": {
                        "value": str(target.get("payRate") or "0.00"),
                        "currency": str(target.get("currency") or "USD"),
                    },
                    "type": target.get("payType") or "Salary",
                    "exempt": target.get("flsaCode") or "Exempt",
                    "reason": "Profile Update",
                    "comment": "Updated via employee endpoint",
                    "paidPer": target.get("payPer") or "Year",
                    "paySchedule": target.get("payPeriod") or "Semi-Monthly",
                }
            )
        if status_changed:
            es_id = c.next_numeric_id(ctx, "employment_status", start=4001)
            ctx.store["employment_status"].put(
                {
                    "id": es_id,
                    "employeeId": target["id"],
                    "date": target.get("terminationDate") or today_iso,
                    "employmentStatus": target.get("employmentHistoryStatus") or "Full-Time",
                    "comment": "Status updated",
                    "terminationReasonId": None,
                    "terminationTypeId": None,
                    "terminationRehireId": None,
                }
            )

        await c.dispatch_webhooks(
            ctx,
            event_type="employee.updated",
            employee=target,
            action=target["changeAction"],
            changed_fields=changed_fields or list(payload.keys()),
        )

        out = {"id": target["id"], **{k: target.get(k) for k in payload if not str(k).startswith("_")}}
        return c.render_response(request, out, xml_body=_employee_xml(target["id"], out))

    # ------------------------------------------------------------------
    # Tabular employee sub-records
    # ------------------------------------------------------------------

    @router.get("/employees/{employee_id}/tables/{table}")
    async def get_employee_table(
        request: Request,
        employee_id: str,
        table: str,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        coll_name = c.TABLE_COLLECTIONS.get(table)
        if coll_name is None:
            raise c.bamboohr_error(404, f"Unknown employee table '{table}'.", request=request)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)
        if not c.can_view_table(ctx, principal, target, table):
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to read '{table}' table for employee '{target['id']}'.",
                request=request,
            )
        rows = ctx.store[coll_name].where(employeeId=target["id"])
        rows.sort(
            key=lambda r: (
                str(r.get("date") or r.get("startDate") or ""),
                int(r["id"]) if str(r["id"]).isdigit() else 0,
            )
        )
        return c.render_response(request, rows, xml_body=_table_xml(table, rows))

    @router.post("/employees/{employee_id}/tables/{table}")
    async def add_employee_table_row(
        request: Request,
        employee_id: str,
        table: str,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _, prefix = _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        coll_name = c.TABLE_COLLECTIONS.get(table)
        if coll_name is None:
            raise c.bamboohr_error(404, f"Unknown employee table '{table}'.", request=request)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)

        is_self = principal.employee is not None and principal.employee["id"] == target["id"]
        if not principal.is_admin and not (is_self and table == "emergencyContacts"):
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to add rows to '{table}' for employee '{target['id']}'.",
                request=request,
            )

        starts = {
            "job_info": 2001,
            "compensations": 3001,
            "employment_status": 4001,
            "emergency_contacts": 5001,
        }
        row_id = c.next_numeric_id(ctx, coll_name, start=starts[coll_name])
        today_iso = ctx.clock.now().date().isoformat()
        now_iso = isoformat_z(ctx.clock.now())
        changed_fields: list[str] = []

        if table == "jobInfo":
            row: Record = {
                "id": row_id,
                "employeeId": target["id"],
                "date": str(payload.get("date") or today_iso),
                "location": str(payload.get("location") or target.get("location") or ""),
                "division": str(payload.get("division") or target.get("division") or ""),
                "department": str(payload.get("department") or target.get("department") or ""),
                "jobTitle": str(payload.get("jobTitle") or target.get("jobTitle") or ""),
                "reportsTo": str(payload.get("reportsTo") or target.get("supervisor") or ""),
            }
            for k in ("location", "division", "department", "jobTitle"):
                if payload.get(k):
                    target[k] = row[k]
                    changed_fields.append(k)
            if payload.get("department"):
                target["_department_id"] = _resolve_department_id(ctx, target.get("department"))
        elif table == "compensation":
            rate_obj = _normalize_comp_rate(
                payload.get("rate", payload.get("payRate")),
                str(target.get("currency") or "USD"),
            )
            row = {
                "id": row_id,
                "employeeId": target["id"],
                "startDate": str(payload.get("startDate") or payload.get("date") or today_iso),
                "rate": rate_obj,
                "type": str(payload.get("type") or target.get("payType") or "Salary"),
                "exempt": str(payload.get("exempt") or target.get("flsaCode") or "Exempt"),
                "reason": str(payload.get("reason") or "Compensation Change"),
                "comment": str(payload.get("comment") or ""),
                "paidPer": str(payload.get("paidPer") or target.get("payPer") or "Year"),
                "paySchedule": str(payload.get("paySchedule") or target.get("payPeriod") or "Semi-Monthly"),
            }
            target["payRate"] = rate_obj["value"]
            target["currency"] = rate_obj["currency"]
            target["payType"] = row["type"]
            target["payPer"] = row["paidPer"]
            target["payPeriod"] = row["paySchedule"]
            changed_fields.extend(["payRate", "payType", "payPer"])
        elif table == "employmentStatus":
            emp_status_val = str(payload.get("employmentStatus") or "Full-Time")
            row = {
                "id": row_id,
                "employeeId": target["id"],
                "date": str(payload.get("date") or today_iso),
                "employmentStatus": emp_status_val,
                "comment": str(payload.get("comment") or ""),
                "terminationReasonId": payload.get("terminationReasonId"),
                "terminationTypeId": payload.get("terminationTypeId"),
                "terminationRehireId": payload.get("terminationRehireId"),
            }
            target["employmentHistoryStatus"] = emp_status_val
            if emp_status_val.lower() == "terminated":
                target["status"] = "Inactive"
                target["terminationDate"] = row["date"]
                target["changeAction"] = "Deleted"
                ctx.tokens.revoke_user(target["id"])
                if target.get("_world_id"):
                    ctx.tokens.revoke_user(str(target["_world_id"]))
            changed_fields.extend(["employmentHistoryStatus", "status"])
        else:  # emergencyContacts
            name = str(payload.get("name") or "").strip()
            if not name:
                raise c.bamboohr_error(400, "Emergency contact 'name' is required.", request=request)
            row = {
                "id": row_id,
                "employeeId": target["id"],
                "name": name,
                "relationship": str(payload.get("relationship") or "Contact"),
                "mobilePhone": payload.get("mobilePhone") or payload.get("homePhone"),
                "email": payload.get("email"),
                "primaryContact": str(payload.get("primaryContact") or "no"),
            }
            changed_fields.append("emergencyContacts")

        ctx.store[coll_name].put(row)
        target["lastChanged"] = now_iso
        if target.get("status") != "Inactive":
            target["changeAction"] = "Updated"

        await c.dispatch_webhooks(
            ctx,
            event_type=f"employee.{table}.created",
            employee=target,
            action=target["changeAction"],
            changed_fields=changed_fields or [table],
        )

        location_url = f"{external_base(request)}{prefix}/employees/{target['id']}/tables/{table}/{row_id}"
        return c.render_response(
            request,
            row,
            status_code=201,
            headers={"Location": location_url},
            xml_body=_table_xml(table, [row]),
        )

    # ------------------------------------------------------------------
    # Time Off
    # ------------------------------------------------------------------

    @router.get("/meta/time_off/types")
    async def list_time_off_types(
        request: Request,
        mode: str | None = None,
        company: str | None = None,
    ) -> Response:
        del mode
        _resolve_company_and_prefix(request, company)
        c.authenticate(request, ctx)
        types = [
            {
                "id": str(t["id"]),
                "name": t["name"],
                "units": t["units"],
                "color": t["color"],
                "icon": t["icon"],
            }
            for t in ctx.store["time_off_types"]
        ]
        return c.render_response(
            request,
            {"timeOffTypes": types, "defaultHours": []},
            xml_root="timeOffTypes",
        )

    @router.get("/time_off/requests")
    async def list_time_off_requests(
        request: Request,
        start: str | None = None,
        end: str | None = None,
        employeeId: str | None = None,
        status: str | None = None,
        type: str | None = None,
        action: str | None = None,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)

        allowed_emp_ids: set[str] | None = None
        if employeeId:
            requested_ids = [part.strip() for part in employeeId.split(",") if part.strip()]
            resolved_ids: set[str] = set()
            for raw_eid in requested_ids:
                target = c.resolve_target_employee(request, ctx, principal, raw_eid)
                if not c.can_view_time_off(ctx, principal, target):
                    raise c.bamboohr_error(
                        403,
                        f"Insufficient permissions to view time off requests for employee '{target['id']}'.",
                        request=request,
                    )
                resolved_ids.add(target["id"])
            allowed_emp_ids = resolved_ids

        status_filter = {s.strip().lower() for s in status.split(",") if s.strip()} if status else None
        type_filter = {t.strip().lower() for t in type.split(",") if t.strip()} if type else None

        results: list[dict[str, Any]] = []
        for rec in ctx.store["time_off_requests"]:
            emp = ctx.store["employees"].get(rec["employeeId"])
            if emp is None:
                continue
            if allowed_emp_ids is not None:
                if rec["employeeId"] not in allowed_emp_ids:
                    continue
            elif not c.can_view_time_off(ctx, principal, emp):
                continue

            if start and rec["end"] < start:
                continue
            if end and rec["start"] > end:
                continue
            if status_filter and rec["status"].lower() not in status_filter:
                continue
            if type_filter and (
                str(rec["typeId"]).lower() not in type_filter
                and str(rec.get("typeName", "")).lower() not in type_filter
            ):
                continue
            if (
                action
                and action.lower() == "approve"
                and not (rec["status"] == "requested" and c.can_approve_time_off(ctx, principal, emp))
            ):
                continue

            results.append(_format_time_off_request(ctx, principal, rec))

        results.sort(key=lambda r: (r["start"], int(r["id"]) if str(r["id"]).isdigit() else 0))
        return c.render_response(request, results, xml_root="requests")

    @router.put("/employees/{employee_id}/time_off/request")
    async def submit_time_off_request(
        request: Request,
        employee_id: str,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _, prefix = _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)

        is_self = principal.employee is not None and principal.employee["id"] == target["id"]
        if not principal.is_admin and not is_self:
            raise c.bamboohr_error(
                403,
                "You may only submit time off requests for yourself unless you are an HR Administrator.",
                request=request,
            )
        if target.get("status") != "Active":
            raise c.bamboohr_error(400, "Cannot submit time off for an inactive employee.", request=request)

        rec = await create_time_off_request_record(
            ctx,
            target,
            payload,
            actor=principal.employee,
            allow_preapproved=principal.is_admin,
            request=request,
        )
        wire = _format_time_off_request(ctx, principal, rec)
        location_url = f"{external_base(request)}{prefix}/time_off/requests/{rec['id']}"
        return c.render_response(
            request,
            wire,
            status_code=201,
            headers={"Location": location_url},
            xml_root="request",
        )

    @router.put("/time_off/requests/{request_id}/status")
    async def change_time_off_status(
        request: Request,
        request_id: str,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        rec = ctx.store["time_off_requests"].get(request_id)
        if rec is None:
            raise c.bamboohr_error(404, f"Time off request '{request_id}' not found.", request=request)

        new_status = str(payload.get("status") or "").strip().lower()
        if new_status not in ("approved", "denied", "canceled"):
            raise c.bamboohr_error(
                400,
                "status must be one of: approved, denied, canceled.",
                request=request,
            )

        target = ctx.store["employees"].get(rec["employeeId"])
        if target is None:
            raise c.bamboohr_error(404, f"Employee '{rec['employeeId']}' not found.", request=request)

        is_self = principal.employee is not None and principal.employee["id"] == target["id"]
        can_approve = c.can_approve_time_off(ctx, principal, target)

        if new_status in ("approved", "denied"):
            if not can_approve:
                raise c.bamboohr_error(
                    403,
                    "Only the employee's direct manager or an HR Administrator may approve or deny this request.",
                    request=request,
                )
        elif not (can_approve or is_self):
            raise c.bamboohr_error(
                403,
                "Insufficient permissions to cancel this time off request.",
                request=request,
            )

        note = str(payload.get("note") or "").strip() or None
        updated = await update_time_off_status_record(
            ctx,
            rec,
            new_status=new_status,
            actor=principal.employee,
            note=note,
            is_self_cancel=(new_status == "canceled" and is_self and not can_approve),
        )
        return c.render_response(
            request,
            _format_time_off_request(ctx, principal, updated),
            xml_root="request",
        )

    @router.get("/time_off/whos_out")
    async def get_whos_out(
        request: Request,
        start: str | None = None,
        end: str | None = None,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        c.authenticate(request, ctx)

        today = ctx.clock.now().date()
        start_str = start or today.isoformat()
        try:
            start_d = date.fromisoformat(start_str)
            end_d = date.fromisoformat(end) if end else (start_d + timedelta(days=14))
        except ValueError as exc:
            raise c.bamboohr_error(400, f"Invalid date parameter: {exc}", request=request) from exc
        end_str = end_d.isoformat()

        entries: list[dict[str, Any]] = []
        for rec in ctx.store["time_off_requests"]:
            if rec["status"] != "approved":
                continue
            if rec["end"] < start_str or rec["start"] > end_str:
                continue
            entries.append(
                {
                    "id": rec["id"],
                    "type": "timeOff",
                    "employeeId": rec["employeeId"],
                    "name": rec["name"],
                    "start": rec["start"],
                    "end": rec["end"],
                }
            )
        entries.sort(key=lambda item: (item["start"], item["name"]))
        return c.render_response(request, entries, xml_root="calendar")

    @router.post("/employees/{employee_id}/time_off/calculator")
    async def estimate_time_off_balance(
        request: Request,
        employee_id: str,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)
        if not c.can_view_time_off(ctx, principal, target):
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to calculate time off balance for employee '{target['id']}'.",
                request=request,
            )

        end_str = str(payload.get("end") or "").strip()
        if not end_str:
            raise c.bamboohr_error(400, "Body field 'end' (YYYY-MM-DD) is required.", request=request)
        try:
            end_d = date.fromisoformat(end_str)
        except ValueError as exc:
            raise c.bamboohr_error(400, f"Invalid 'end' date '{end_str}'.", request=request) from exc

        year_start = date(end_d.year, 1, 1)
        year_days = (date(end_d.year, 12, 31) - year_start).days + 1
        elapsed_ratio = min(1.0, max(0.0, ((end_d - year_start).days + 1) / year_days))

        out: list[dict[str, Any]] = []
        for t_rec in ctx.store["time_off_types"]:
            tid = str(t_rec["id"])
            allowance = float(t_rec.get("defaultAllowance", 15.0))
            policy = str(t_rec.get("policyType", "accruing"))
            accrued = allowance * elapsed_ratio if policy == "accruing" else allowance
            used = sum(
                float(r.get("amount", 0))
                for r in ctx.store["time_off_requests"]
                if r["employeeId"] == target["id"]
                and str(r["typeId"]) == tid
                and r["status"] == "approved"
                and r["start"] >= year_start.isoformat()
                and r["start"] <= end_str
            )
            balance = max(0.0, round(accrued - used, 2))
            out.append(
                {
                    "timeOffType": tid,
                    "name": t_rec["name"],
                    "units": t_rec["units"],
                    "balance": f"{balance:.1f}",
                    "end": end_str,
                    "policyType": policy,
                    "usedYearToDate": f"{used:.1f}",
                }
            )
        return c.render_response(request, out, xml_root="estimates")

    # ------------------------------------------------------------------
    # Employee Files
    # ------------------------------------------------------------------

    @router.get("/employees/{employee_id}/files/view")
    async def list_employee_files(
        request: Request,
        employee_id: str,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)

        is_self = principal.employee is not None and principal.employee["id"] == target["id"]
        if not principal.is_admin and not is_self:
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to view files for employee '{target['id']}'.",
                request=request,
            )

        categories_meta = ctx.store.meta.get("file_categories") or []
        by_cat: dict[str, dict[str, Any]] = {
            str(cat["id"]): {
                "id": str(cat["id"]),
                "name": cat["name"],
                "canUploadFiles": cat.get("canUploadFiles", "no"),
                "files": [],
            }
            for cat in categories_meta
        }

        for frec in ctx.store["employee_files"].where(employeeId=target["id"]):
            if not principal.is_admin and frec.get("shareWithEmployee") != "yes":
                continue
            cat_id = str(frec.get("categoryId") or "1")
            cat_bucket = by_cat.setdefault(
                cat_id,
                {
                    "id": cat_id,
                    "name": frec.get("categoryName") or "Documents",
                    "canUploadFiles": "no",
                    "files": [],
                },
            )
            cat_bucket["files"].append(
                {
                    "id": frec["id"],
                    "name": frec["name"],
                    "originalFileName": frec["originalFileName"],
                    "size": frec["size"],
                    "dateCreated": frec["dateCreated"],
                    "createdBy": frec["createdBy"],
                    "shareWithEmployee": frec.get("shareWithEmployee", "yes"),
                }
            )

        categories = [cat for cat in by_cat.values() if cat["files"]]
        payload = {"employee": {"id": target["id"]}, "categories": categories}
        return c.render_response(request, payload, xml_root="employee")

    @router.get("/employees/{employee_id}/files/{file_id}")
    async def download_employee_file(
        request: Request,
        employee_id: str,
        file_id: str,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        target = c.resolve_target_employee(request, ctx, principal, employee_id)

        is_self = principal.employee is not None and principal.employee["id"] == target["id"]
        if not principal.is_admin and not is_self:
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to download files for employee '{target['id']}'.",
                request=request,
            )

        frec = ctx.store["employee_files"].get(file_id)
        if frec is None or frec.get("employeeId") != target["id"]:
            raise c.bamboohr_error(
                404, f"File '{file_id}' not found for employee '{target['id']}'.", request=request
            )
        if not principal.is_admin and frec.get("shareWithEmployee") != "yes":
            raise c.bamboohr_error(
                403, "This HR file is confidential and not shared with the employee.", request=request
            )

        blob_sha = frec.get("blob_sha256")
        if not blob_sha or not ctx.store.blobs.has(blob_sha):
            raise c.bamboohr_error(404, f"Binary content for file '{file_id}' is missing.", request=request)

        raw_bytes = ctx.store.blobs.get(blob_sha)
        return Response(
            content=raw_bytes,
            media_type=str(frec.get("contentType") or "application/octet-stream"),
            headers={"Content-Disposition": f'attachment; filename="{frec["originalFileName"]}"'},
        )

    # ------------------------------------------------------------------
    # Metadata & Custom Reports
    # ------------------------------------------------------------------

    @router.get("/meta/fields")
    async def list_meta_fields(request: Request, company: str | None = None) -> Response:
        _resolve_company_and_prefix(request, company)
        c.authenticate(request, ctx)
        fields = [dict(f) for f in c.META_FIELDS if f["alias"] != "timeOff"]
        return c.render_response(request, fields, xml_root="fields")

    @router.get("/meta/lists")
    async def list_meta_lists(request: Request, company: str | None = None) -> Response:
        _resolve_company_and_prefix(request, company)
        c.authenticate(request, ctx)

        def _options_for(field_alias: str, extra: tuple[str, ...] = ()) -> list[dict[str, str]]:
            seen: dict[str, None] = {}
            for emp in ctx.store["employees"]:
                val = emp.get(field_alias)
                if val:
                    seen.setdefault(str(val), None)
            for item in extra:
                seen.setdefault(item, None)
            return [
                {"id": str(i), "archived": "no", "name": val} for i, val in enumerate(sorted(seen), start=1)
            ]

        lists_payload = [
            {
                "fieldId": 7,
                "manageable": "yes",
                "multiple": "no",
                "name": "Job Title",
                "alias": "jobTitle",
                "options": _options_for("jobTitle"),
            },
            {
                "fieldId": 8,
                "manageable": "yes",
                "multiple": "no",
                "name": "Department",
                "alias": "department",
                "options": _options_for("department"),
            },
            {
                "fieldId": 9,
                "manageable": "yes",
                "multiple": "no",
                "name": "Division",
                "alias": "division",
                "options": _options_for("division"),
            },
            {
                "fieldId": 10,
                "manageable": "yes",
                "multiple": "no",
                "name": "Location",
                "alias": "location",
                "options": _options_for("location"),
            },
            {
                "fieldId": 19,
                "manageable": "yes",
                "multiple": "no",
                "name": "Employment Status",
                "alias": "employmentHistoryStatus",
                "options": _options_for("employmentHistoryStatus", ("Full-Time", "Part-Time", "Terminated")),
            },
            {
                "fieldId": 30,
                "manageable": "no",
                "multiple": "no",
                "name": "Pay type",
                "alias": "payType",
                "options": _options_for("payType", ("Salary", "Hourly")),
            },
        ]
        return c.render_response(request, lists_payload, xml_root="lists")

    @router.post("/reports/custom")
    async def run_custom_report(
        request: Request,
        payload: dict[str, Any] = Body(...),
        format: str | None = None,
        onlyCurrent: str | None = None,
        company: str | None = None,
    ) -> Response:
        del onlyCurrent
        _, prefix = _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)

        raw_fields = payload.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            raise c.bamboohr_error(400, "Custom report requires a non-empty 'fields' list.", request=request)
        requested_fields = [str(f).strip() for f in raw_fields if str(f).strip()]
        if not requested_fields:
            raise c.bamboohr_error(400, "Custom report requires a non-empty 'fields' list.", request=request)

        # Fail-closed RBAC on restricted fields in org-wide reports.
        restricted = [f for f in requested_fields if f not in c.PUBLIC_DIRECTORY_FIELD_SET]
        if restricted and not principal.is_admin:
            raise c.bamboohr_error(
                403,
                f"Insufficient permissions to run custom report with restricted field(s): {', '.join(restricted)}.",
                request=request,
            )

        title = str(payload.get("title") or "Custom Report")
        filters = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
        last_changed_filter = (
            filters.get("lastChanged") if isinstance(filters.get("lastChanged"), dict) else None
        )
        since_dt = None
        if last_changed_filter and last_changed_filter.get("value"):
            try:
                since_dt = parse_instant(str(last_changed_filter["value"]))
            except ValueError as exc:
                raise c.bamboohr_error(
                    400, "Invalid filters.lastChanged.value timestamp.", request=request
                ) from exc

        dept_filter = filters.get("department")
        status_filter = filters.get("status")

        field_defs: list[dict[str, str]] = []
        for f in requested_fields:
            meta = c.META_FIELD_BY_ALIAS.get(f)
            field_defs.append(
                {
                    "id": f,
                    "type": str(meta["type"]) if meta else "text",
                    "name": str(meta["name"]) if meta else f,
                }
            )

        rows: list[dict[str, Any]] = []
        for emp in ctx.store["employees"]:
            if not principal.is_admin and emp.get("status") != "Active":
                continue
            if status_filter and str(emp.get("status", "")).lower() != str(status_filter).lower():
                continue
            if dept_filter and str(emp.get("department", "")).lower() != str(dept_filter).lower():
                continue
            if since_dt is not None:
                emp_ts = parse_instant(str(emp.get("lastChanged") or isoformat_z(ctx.world.anchor)))
                if emp_ts < since_dt:
                    continue

            row: dict[str, Any] = {"id": emp["id"]}
            for f in requested_fields:
                if f == "id":
                    continue
                if f == "photoUrl":
                    row["photoUrl"] = _employee_photo_url(request, prefix, emp["id"])
                elif f.startswith("_"):
                    row[f] = None
                else:
                    row[f] = emp.get(f)
            rows.append(row)

        out_format = (format or ("xml" if c.wants_xml(request) else "json")).strip().lower()
        if out_format == "csv":
            csv_rows: list[list[object]] = [["id", *[f for f in requested_fields if f != "id"]]]
            for r in rows:
                csv_rows.append([r["id"], *[r.get(f) for f in requested_fields if f != "id"]])
            return Response(content=make_csv(csv_rows), media_type="text/csv; charset=utf-8")

        report_obj = {"title": title, "fields": field_defs, "employees": rows}
        if out_format == "xml":
            return Response(
                content=c.xml_document(c.dict_to_xml("report", report_obj)),
                media_type="application/xml",
            )
        return c.render_response(request, report_obj, xml_root="report")

    # ------------------------------------------------------------------
    # Webhooks
    # ------------------------------------------------------------------

    @router.get("/webhooks/monitor_fields")
    async def list_monitor_fields(request: Request, company: str | None = None) -> Response:
        _resolve_company_and_prefix(request, company)
        c.authenticate(request, ctx)
        fields = [{"id": f["id"], "name": f["name"], "alias": f["alias"]} for f in c.META_FIELDS]
        return c.render_response(request, {"fields": fields}, xml_root="monitorFields")

    @router.get("/webhooks")
    async def list_webhooks(request: Request, company: str | None = None) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        c.require_admin(request, principal, "Only HR Administrators may manage BambooHR webhooks.")
        hooks = [c.format_webhook(h, include_private_key=False) for h in ctx.store["webhooks"]]
        return c.render_response(request, {"webhooks": hooks}, xml_root="webhooks")

    @router.post("/webhooks")
    async def create_webhook(
        request: Request,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _, prefix = _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        c.require_admin(request, principal, "Only HR Administrators may create BambooHR webhooks.")

        name = str(payload.get("name") or "").strip()
        if not name:
            raise c.bamboohr_error(400, "Webhook 'name' is required.", request=request)
        url = c.validate_webhook_url(request, payload.get("url"))

        monitor_fields = payload.get("monitorFields")
        if monitor_fields is None:
            monitor_fields = []
        if not isinstance(monitor_fields, list):
            raise c.bamboohr_error(400, "monitorFields must be a list of field names.", request=request)

        post_fields = payload.get("postFields") or {}
        if isinstance(post_fields, list):
            post_fields = {str(f): str(f) for f in post_fields}
        elif not isinstance(post_fields, dict):
            raise c.bamboohr_error(400, "postFields must be an object or list of fields.", request=request)

        hook_id = c.next_numeric_id(ctx, "webhooks", start=1)
        private_key = str(payload.get("privateKey") or ctx.ids.hex(64))
        hook: Record = {
            "id": hook_id,
            "name": name,
            "created": ctx.clock.now().strftime("%Y-%m-%d %H:%M:%S"),
            "lastSent": None,
            "monitorFields": [str(f) for f in monitor_fields],
            "postFields": {str(k): str(v) for k, v in post_fields.items()},
            "url": url,
            "format": str(payload.get("format") or "json"),
            "includeCompanyDomain": bool(payload.get("includeCompanyDomain", True)),
            "privateKey": private_key,
            "active": bool(payload.get("active", True)),
        }
        if isinstance(payload.get("limit"), dict):
            hook["limit"] = dict(payload["limit"])
        ctx.store["webhooks"].put(hook)

        location_url = f"{external_base(request)}{prefix}/webhooks/{hook_id}"
        return c.render_response(
            request,
            c.format_webhook(hook, include_private_key=True),
            status_code=201,
            headers={"Location": location_url},
            xml_root="webhook",
        )

    @router.get("/webhooks/{webhook_id}")
    async def get_webhook(
        request: Request,
        webhook_id: str,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        c.require_admin(request, principal, "Only HR Administrators may view BambooHR webhooks.")
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise c.bamboohr_error(404, f"Webhook '{webhook_id}' not found.", request=request)
        return c.render_response(
            request, c.format_webhook(hook, include_private_key=False), xml_root="webhook"
        )

    @router.put("/webhooks/{webhook_id}")
    async def update_webhook(
        request: Request,
        webhook_id: str,
        payload: dict[str, Any] = Body(...),
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        c.require_admin(request, principal, "Only HR Administrators may update BambooHR webhooks.")
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise c.bamboohr_error(404, f"Webhook '{webhook_id}' not found.", request=request)

        if "name" in payload:
            hook["name"] = str(payload["name"]).strip()
        if "url" in payload:
            hook["url"] = c.validate_webhook_url(request, payload["url"])
        if "monitorFields" in payload:
            if not isinstance(payload["monitorFields"], list):
                raise c.bamboohr_error(400, "monitorFields must be a list.", request=request)
            hook["monitorFields"] = [str(f) for f in payload["monitorFields"]]
        if "postFields" in payload:
            pf = payload["postFields"]
            hook["postFields"] = (
                {str(f): str(f) for f in pf}
                if isinstance(pf, list)
                else {str(k): str(v) for k, v in pf.items()}
            )
        if "format" in payload:
            hook["format"] = str(payload["format"])
        if "includeCompanyDomain" in payload:
            hook["includeCompanyDomain"] = bool(payload["includeCompanyDomain"])
        if "active" in payload:
            hook["active"] = bool(payload["active"])
        if payload.get("privateKey"):
            hook["privateKey"] = str(payload["privateKey"])
        if "limit" in payload and isinstance(payload["limit"], dict):
            hook["limit"] = dict(payload["limit"])

        return c.render_response(
            request, c.format_webhook(hook, include_private_key=False), xml_root="webhook"
        )

    @router.delete("/webhooks/{webhook_id}")
    async def delete_webhook(
        request: Request,
        webhook_id: str,
        company: str | None = None,
    ) -> Response:
        _resolve_company_and_prefix(request, company)
        principal = c.authenticate(request, ctx)
        c.require_admin(request, principal, "Only HR Administrators may delete BambooHR webhooks.")
        removed = ctx.store["webhooks"].delete(webhook_id)
        if removed is None:
            raise c.bamboohr_error(404, f"Webhook '{webhook_id}' not found.", request=request)
        return c.render_response(request, {"deleted": True, "id": webhook_id}, xml_root="result")

    return router


def register_api_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Mount BambooHR v1 API routes on both the real gateway path and the ``/v1`` alias."""
    gateway_router = _build_v1_router(ctx, has_company_param=True)
    alias_router = _build_v1_router(ctx, has_company_param=False)
    app.include_router(gateway_router, prefix="/api/gateway.php/{company}/v1")
    app.include_router(alias_router, prefix="/v1", include_in_schema=False)
