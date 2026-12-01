"""Payroll NZ 2.0 resources consumed by the pinned official Xero MCP server."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any, NoReturn

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext

from .common import access, guid, main_tenant, public, utc_text

BASE = "/payroll.xro/2.0"


def error(message: str, status: int = 400) -> NoReturn:
    raise EmulatorError(
        status,
        {
            "type": f"https://httpstatuses.com/{status}",
            "title": "Validation failed" if status == 400 else "Not Found",
            "status": str(status),
            "detail": message,
        },
    )


def day(value: Any) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        error("A date in YYYY-MM-DD format is required.")


def seed(ctx: ProviderContext) -> None:
    timestamp = ctx.world.anchor.isoformat().replace("+00:00", "Z")
    tenant = main_tenant(ctx)
    calendar = guid("payroll-calendar", tenant)
    rate = guid("earnings-rate", tenant)
    leave = guid("leave-type", tenant)
    start = ctx.world.anchor.date() - timedelta(days=ctx.world.anchor.weekday())
    ctx.store.collection("payroll_calendars").put_as(
        calendar,
        {
            "payrollCalendarID": calendar,
            "name": "Weekly",
            "calendarType": "Weekly",
            "startDate": start.isoformat(),
            "paymentDate": (start + timedelta(days=6)).isoformat(),
            "_tenant": tenant,
        },
    )
    ctx.store.collection("payroll_earnings").put_as(
        rate,
        {
            "earningsRateID": rate,
            "name": "Ordinary time",
            "earningsType": "RegularEarnings",
            "_tenant": tenant,
        },
    )
    ctx.store.collection("payroll_leave_types").put_as(
        leave,
        {
            "leaveTypeID": leave,
            "name": "Annual Leave",
            "isPaidLeave": True,
            "showOnPayslip": True,
            "isActive": True,
            "typeOfUnits": "Hours",
            "typeOfUnitsToAccrue": "Hours",
            "updatedDateUTC": timestamp,
            "_tenant": tenant,
        },
    )
    for person in ctx.world.active_employees:
        identifier = guid("payroll-employee", person.id)
        period = {
            "periodStartDate": start.isoformat(),
            "periodEndDate": (start + timedelta(days=6)).isoformat(),
            "numberOfUnits": 8.0,
            "numberOfUnitsTaken": 0.0,
            "typeOfUnits": "Hours",
            "typeOfUnitsTaken": "Hours",
            "periodStatus": "Approved",
        }
        record = {
            "employeeID": identifier,
            "firstName": person.first_name,
            "lastName": person.last_name,
            "email": person.email,
            "phoneNumber": person.phone_business,
            "jobTitle": person.job_title,
            "startDate": person.hire_date.isoformat() if person.hire_date else start.isoformat(),
            "payrollCalendarID": calendar,
            "engagementType": "Permanent",
            "updatedDateUTC": timestamp,
            "createdDateUTC": timestamp,
            "_tenant": tenant,
            "_leave": [
                {
                    "leaveID": guid("leave", person.id),
                    "leaveTypeID": leave,
                    "description": "Annual leave",
                    "startDate": start.isoformat(),
                    "endDate": start.isoformat(),
                    "periods": [period],
                    "updatedDateUTC": timestamp,
                }
            ],
            "_leave_types": [
                {
                    "leaveTypeID": leave,
                    "scheduleOfAccrual": "OnAnniversaryDate",
                    "unitsAccruedAnnually": 160.0,
                    "openingBalance": 80.0,
                    "openingBalanceTypeOfUnits": "Hours",
                    "typeOfUnitsToAccrue": "Hours",
                }
            ],
            "_balances": [
                {"leaveTypeID": leave, "name": "Annual Leave", "balance": 80.0, "typeOfUnits": "Hours"}
            ],
        }
        ctx.store.collection("payroll_employees").put_as(identifier, record)
    # A seeded timesheet exposes calendar and earnings-rate IDs to ordinary API clients.
    employee = next(iter(ctx.store.collection("payroll_employees")))
    identifier = guid("timesheet", employee["employeeID"])
    ctx.store.collection("payroll_timesheets").put_as(
        identifier,
        {
            "timesheetID": identifier,
            "employeeID": employee["employeeID"],
            "payrollCalendarID": calendar,
            "startDate": start.isoformat(),
            "endDate": (start + timedelta(days=6)).isoformat(),
            "status": "Draft",
            "totalHours": 8.0,
            "updatedDateUTC": timestamp,
            "_tenant": tenant,
            "timesheetLines": [
                {
                    "timesheetLineID": guid("timesheet-line", identifier),
                    "date": start.isoformat(),
                    "earningsRateID": rate,
                    "numberOfUnits": 8.0,
                }
            ],
        },
    )


def find(ctx: ProviderContext, collection: str, tenant: str, identifier: str) -> dict[str, Any]:
    record = ctx.store.collection("payroll_" + collection).get(identifier)
    if record is None or record["_tenant"] != tenant:
        error("The requested resource was not found.", 404)
    return record


def listing(request: Request, key: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        page = int(request.query_params.get("page", "1"))
        size = int(request.query_params.get("pageSize", "100"))
        if page < 1 or not 1 <= size <= 100:
            raise ValueError
    except ValueError:
        error("Invalid page or pageSize.")
    return {
        key: public(records[(page - 1) * size : page * size]),
        "pagination": {
            "page": page,
            "pageSize": size,
            "pageCount": math.ceil(len(records) / size),
            "itemCount": len(records),
        },
    }


async def payload(request: Request) -> dict[str, Any]:
    try:
        value = await request.json()
    except ValueError:
        error("Invalid JSON body.")
    if not isinstance(value, dict):
        error("An object body is required.")
    return value


def line(
    ctx: ProviderContext, tenant: str, sheet: dict[str, Any], value: Any, identifier: str | None = None
) -> dict[str, Any]:
    if not isinstance(value, dict):
        error("A timesheet line must be an object.")
    workday = day(value.get("date"))
    if not day(sheet["startDate"]) <= workday <= day(sheet["endDate"]):
        error("The line date must fall within the timesheet period.")
    find(ctx, "earnings", tenant, value.get("earningsRateID", ""))
    units = value.get("numberOfUnits")
    if (
        isinstance(units, bool)
        or not isinstance(units, (int, float))
        or not math.isfinite(units)
        or units <= 0
    ):
        error("numberOfUnits must be a positive number.")
    return {
        "timesheetLineID": identifier or ctx.ids.guid(),
        "date": workday.isoformat(),
        "earningsRateID": value["earningsRateID"],
        "numberOfUnits": units,
        **({"trackingItemID": value["trackingItemID"]} if "trackingItemID" in value else {}),
    }


def stamp(ctx: ProviderContext, sheet: dict[str, Any]) -> None:
    sheet["totalHours"] = sum(v["numberOfUnits"] for v in sheet["timesheetLines"])
    sheet["updatedDateUTC"] = utc_text(ctx)


def build(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get(BASE + "/Employees/{employee_id}/{resource}")
    async def employee_data(employee_id: str, resource: str, request: Request) -> dict[str, Any]:
        _, tenant = access(ctx, request, "payroll.employees")
        employee = find(ctx, "employees", tenant, employee_id)
        mapping = {
            "Leave": ("leave", "_leave"),
            "LeaveTypes": ("leaveTypes", "_leave_types"),
            "LeaveBalances": ("leaveBalances", "_balances"),
        }
        if resource == "LeavePeriods":
            records = [p for leave in employee["_leave"] for p in leave["periods"]]
            start = (
                day(request.query_params["startDate"]) if "startDate" in request.query_params else date.min
            )
            end = day(request.query_params["endDate"]) if "endDate" in request.query_params else date.max
            if end < start:
                error("endDate must not precede startDate.")
            return listing(
                request,
                "periods",
                [p for p in records if day(p["periodEndDate"]) >= start and day(p["periodStartDate"]) <= end],
            )
        if resource not in mapping:
            error("The requested resource was not found.", 404)
        key, field = mapping[resource]
        return listing(request, key, employee[field])

    @app.get(BASE + "/{resource}")
    async def resources(resource: str, request: Request) -> dict[str, Any]:
        mapping = {
            "Employees": ("employees", "employees", "employees"),
            "Timesheets": ("timesheets", "timesheets", "timesheets"),
            "LeaveTypes": ("leaveTypes", "leave_types", "settings"),
            "PayRunCalendars": ("payrollCalendars", "calendars", "settings"),
            "EarningsRates": ("earningsRates", "earnings", "settings"),
        }
        if resource not in mapping:
            error("The requested resource was not found.", 404)
        key, collection, scope = mapping[resource]
        _, tenant = access(ctx, request, "payroll." + scope)
        records = ctx.store.collection("payroll_" + collection).where(_tenant=tenant)
        if resource == "Timesheets" and "employeeID" in request.query_params:
            records = [r for r in records if r["employeeID"] == request.query_params["employeeID"]]
        return listing(request, key, records)

    @app.post(BASE + "/Timesheets")
    async def create(request: Request) -> Response:
        _, tenant = access(ctx, request, "payroll.timesheets", write=True)
        value = await payload(request)
        employee = find(ctx, "employees", tenant, value.get("employeeID", ""))
        calendar = find(ctx, "calendars", tenant, value.get("payrollCalendarID", ""))
        start, end = day(value.get("startDate")), day(value.get("endDate"))
        if start > end or employee["payrollCalendarID"] != calendar["payrollCalendarID"]:
            error("Invalid timesheet period or payroll calendar.")
        if any(
            r["employeeID"] == employee["employeeID"]
            and day(r["startDate"]) <= end
            and day(r["endDate"]) >= start
            for r in ctx.store.collection("payroll_timesheets").where(_tenant=tenant)
        ):
            error("A timesheet already exists for this employee and period.")
        record = {
            "timesheetID": ctx.ids.guid(),
            "employeeID": employee["employeeID"],
            "payrollCalendarID": calendar["payrollCalendarID"],
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "status": "Draft",
            "_tenant": tenant,
        }
        values = value.get("timesheetLines", [])
        if not isinstance(values, list):
            error("timesheetLines must be an array.")
        record["timesheetLines"] = [line(ctx, tenant, record, v) for v in values]
        stamp(ctx, record)
        ctx.store.collection("payroll_timesheets").put_as(record["timesheetID"], record)
        return JSONResponse({"timesheet": public(record)}, status_code=201)

    @app.api_route(BASE + "/Timesheets/{identifier}", methods=["GET", "DELETE"])
    async def individual(identifier: str, request: Request) -> Response:
        _, tenant = access(ctx, request, "payroll.timesheets", write=request.method == "DELETE")
        sheet = find(ctx, "timesheets", tenant, identifier)
        if request.method == "GET":
            return JSONResponse({"timesheet": public(sheet)})
        if sheet["status"] != "Draft":
            error("Only draft timesheets can be deleted.")
        ctx.store.collection("payroll_timesheets").delete(identifier)
        return Response(status_code=204)

    @app.post(BASE + "/Timesheets/{identifier}/{operation}")
    async def mutate(identifier: str, operation: str, request: Request) -> Response:
        _, tenant = access(ctx, request, "payroll.timesheets", write=True)
        sheet = find(ctx, "timesheets", tenant, identifier)
        if operation == "Lines":
            if sheet["status"] != "Draft":
                error("Only draft timesheets can be edited.")
            entry = line(ctx, tenant, sheet, await payload(request))
            sheet["timesheetLines"].append(entry)
            stamp(ctx, sheet)
            return JSONResponse({"timesheetLine": public(entry)}, status_code=201)
        if operation not in {"Approve", "RevertToDraft"}:
            error("The requested resource was not found.", 404)
        if operation == "Approve":
            if sheet["status"] not in {"Draft", "Requested"} or not sheet["timesheetLines"]:
                error("Only a draft or requested timesheet containing lines can be approved.")
            sheet["status"] = "Approved"
        else:
            if sheet["status"] != "Approved":
                error("Only an approved timesheet can be reverted to draft.")
            sheet["status"] = "Draft"
        stamp(ctx, sheet)
        return JSONResponse({"timesheet": public(sheet)})

    @app.put(BASE + "/Timesheets/{identifier}/Lines/{line_id}")
    async def update_line(identifier: str, line_id: str, request: Request) -> dict[str, Any]:
        _, tenant = access(ctx, request, "payroll.timesheets", write=True)
        sheet = find(ctx, "timesheets", tenant, identifier)
        if sheet["status"] != "Draft":
            error("Only draft timesheets can be edited.")
        previous = next((r for r in sheet["timesheetLines"] if r["timesheetLineID"] == line_id), None)
        if previous is None:
            error("The requested resource was not found.", 404)
        updated = line(ctx, tenant, sheet, await payload(request), line_id)
        previous.update(updated)
        stamp(ctx, sheet)
        return {"timesheetLine": public(previous)}
