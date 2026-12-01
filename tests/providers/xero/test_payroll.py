"""Payroll tenant, permission, pagination, and lifecycle invariants."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

BASE = "/payroll.xro/2.0"


async def create_sheet(client: httpx.AsyncClient) -> dict[str, Any]:
    employee = (await client.get(BASE + "/Employees")).json()["employees"][0]
    rate = (await client.get(BASE + "/EarningsRates")).json()["earningsRates"][0]
    response = await client.post(
        BASE + "/Timesheets",
        json={
            "employeeID": employee["employeeID"],
            "payrollCalendarID": employee["payrollCalendarID"],
            "startDate": "2026-10-19",
            "endDate": "2026-10-25",
            "timesheetLines": [
                {"earningsRateID": rate["earningsRateID"], "date": "2026-10-19", "numberOfUnits": 8}
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["timesheet"]


async def test_payroll_pagination_and_employee_children(client: httpx.AsyncClient) -> None:
    first = (await client.get(BASE + "/Employees", params={"pageSize": 10})).json()
    assert len(first["employees"]) == 10
    assert first["pagination"] == {"page": 1, "pageSize": 10, "pageCount": 5, "itemCount": 45}
    second = (await client.get(BASE + "/Employees", params={"pageSize": 10, "page": 2})).json()
    assert not {r["employeeID"] for r in first["employees"]}.intersection(
        r["employeeID"] for r in second["employees"]
    )
    employee = first["employees"][0]
    for resource, key in [
        ("Leave", "leave"),
        ("LeaveTypes", "leaveTypes"),
        ("LeaveBalances", "leaveBalances"),
        ("LeavePeriods", "periods"),
    ]:
        response = await client.get(f"{BASE}/Employees/{employee['employeeID']}/{resource}")
        assert response.status_code == 200 and len(response.json()[key]) == 1
        absent = await client.get(f"{BASE}/Employees/00000000-0000-0000-0000-000000000000/{resource}")
        assert absent.status_code == 404
    outside = await client.get(
        f"{BASE}/Employees/{employee['employeeID']}/LeavePeriods", params={"startDate": "2030-01-01"}
    )
    assert outside.json()["periods"] == []


async def test_timesheet_lifecycle_is_atomic_and_updates_totals(client: httpx.AsyncClient) -> None:
    sheet = await create_sheet(client)
    url = BASE + "/Timesheets/" + sheet["timesheetID"]
    line = sheet["timesheetLines"][0]
    bad = await client.put(url + "/Lines/" + line["timesheetLineID"], json={**line, "numberOfUnits": -1})
    assert bad.status_code == 400
    assert (await client.get(url)).json()["timesheet"] == sheet
    assert (await client.post(url + "/Approve")).status_code == 200
    for response in [
        await client.post(url + "/Lines", json=line),
        await client.put(url + "/Lines/" + line["timesheetLineID"], json=line),
        await client.delete(url),
    ]:
        assert response.status_code == 400
    assert (await client.post(url + "/RevertToDraft")).status_code == 200
    updated = await client.put(url + "/Lines/" + line["timesheetLineID"], json={**line, "numberOfUnits": 6})
    assert updated.status_code == 200
    assert (await client.get(url)).json()["timesheet"]["totalHours"] == 6
    assert (await client.delete(url)).status_code == 204
    assert (await client.get(url)).status_code == 404


async def test_payroll_checks_scopes_connections_and_tenant_ownership(client: httpx.AsyncClient) -> None:
    sheet = await create_sheet(client)
    url = BASE + "/Timesheets/" + sheet["timesheetID"]
    readonly = (
        await client.post("/_emulator/tokens", json={"user": "p001", "scopes": ["payroll.timesheets.read"]})
    ).json()["access_token"]
    headers = {"Authorization": "Bearer " + readonly}
    assert (await client.get(url, headers=headers)).status_code == 200
    assert (await client.delete(url, headers=headers)).status_code == 401
    assert (await client.get(BASE + "/Employees", headers=headers)).status_code == 401
    connections = (await client.get("/connections")).json()
    other = next(c["tenantId"] for c in connections if c["tenantId"] != client.headers["xero-tenant-id"])
    assert (await client.get(url, headers={"xero-tenant-id": other})).status_code == 404
    assert (await client.get(BASE + "/Employees", headers={"xero-tenant-id": other})).json()[
        "employees"
    ] == []
    assert (await client.get(url, headers={"Authorization": "Bearer invalid"})).status_code == 401


@pytest.mark.parametrize(
    "changes",
    [
        {"employeeID": "missing"},
        {"payrollCalendarID": "missing"},
        {"startDate": "bad"},
        {"endDate": "2026-10-18"},
        {"timesheetLines": [False]},
        {"timesheetLines": [{"date": "2026-10-30", "earningsRateID": "missing", "numberOfUnits": 8}]},
    ],
)
async def test_invalid_timesheets_do_not_create_partial_records(
    client: httpx.AsyncClient, changes: dict[str, Any]
) -> None:
    sheet = await create_sheet(client)
    before = (await client.get(BASE + "/Timesheets")).json()["timesheets"]
    response = await client.post(
        BASE + "/Timesheets",
        json={
            **sheet,
            "startDate": "2026-10-26",
            "endDate": "2026-11-01",
            "timesheetLines": [{**sheet["timesheetLines"][0], "date": "2026-10-26"}],
            **changes,
        },
    )
    assert response.status_code in {400, 404}
    assert (await client.get(BASE + "/Timesheets")).json()["timesheets"] == before
