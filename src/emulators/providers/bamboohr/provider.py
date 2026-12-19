"""BambooHR HRIS provider definition and control-plane actions."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.providers.bamboohr import common as c
from emulators.providers.bamboohr.auth import mint_token, register_auth_routes
from emulators.providers.bamboohr.routes import (
    create_employee_record,
    create_time_off_request_record,
    register_api_routes,
    terminate_employee_record,
    update_time_off_status_record,
)
from emulators.providers.bamboohr.seed import seed_bamboohr


class BambooHR(Provider):
    """High-fidelity local emulator for the BambooHR HRIS REST API v1."""

    name = "bamboohr"
    title = "BambooHR"
    default_port = 44167
    hosts = ("api.bamboohr.com", "halcyonadvisory.bamboohr.com", "*.bamboohr.com")
    description = (
        "BambooHR HRIS REST API v1 for employee directory, org chart, tabular job/compensation/"
        "employment history, time off workflows, employee files, custom reports, OAuth 2.0, "
        "and HMAC-SHA256 signed webhooks with fail-closed HR/Manager/Employee RBAC."
    )
    credentials = {
        "api_key": c.DEFAULT_API_KEY,
        "auth_type": "HTTP Basic (<api_key>:x) or OAuth 2.0 Bearer",
        "company_domain": "halcyonadvisory",
        "env_override": "EMULATORS_BAMBOOHR_API_KEY",
        "role_api_keys": {
            "admin": c.DEFAULT_API_KEY,
            "manager": c.DEFAULT_MANAGER_API_KEY,
            "employee": c.DEFAULT_EMPLOYEE_API_KEY,
        },
        "oauth_client_id": "bamboohr-halcyon-app",
        "oauth_client_secret": "bamboohr-halcyon-secret",
    }

    def error_body(self, status: int, code: str, message: str) -> dict[str, Any]:
        del code
        return {"status": status, "message": message, "errors": [{"error": message}]}

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        del scope
        return {"X-BambooHR-Error-Message": c.STATUS_MESSAGES.get(status, "BambooHR API Error")}

    def seed(self, ctx: ProviderContext) -> None:
        seed_bamboohr(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_auth_routes(app, ctx)
        register_api_routes(app, ctx)


PROVIDER = BambooHR()


@PROVIDER.action("mint_token")
def _mint_token_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a BambooHR OAuth Bearer token for an employee (world ID, email, or employee ID) or app-only admin."""
    return mint_token(ctx, payload)


@PROVIDER.action("hire_employee")
async def _hire_employee_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate hiring a new employee with initial job_info, compensation, and employment_status rows."""
    emp = await create_employee_record(ctx, payload)
    return {k: v for k, v in emp.items() if not k.startswith("_")}


@PROVIDER.action("terminate_employee")
async def _terminate_employee_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate terminating an employee (marks Inactive, appends termination status row, revokes tokens)."""
    employee_id = payload.get("employeeId") or payload.get("employee_id") or payload.get("user")
    if not employee_id:
        raise c.bamboohr_error(400, "employeeId is required.")
    emp = await terminate_employee_record(
        ctx,
        str(employee_id),
        termination_date=payload.get("terminationDate") or payload.get("termination_date"),
        reason=str(payload.get("reason") or "Voluntary resignation"),
        termination_type=str(payload.get("terminationType") or "Voluntary"),
        eligible_for_rehire=str(payload.get("eligibleForRehire") or "Yes"),
    )
    return {k: v for k, v in emp.items() if not k.startswith("_")}


@PROVIDER.action("submit_time_off")
async def _submit_time_off_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate an employee submitting a new time-off request."""
    employee_id = payload.get("employeeId") or payload.get("employee_id") or payload.get("user")
    if not employee_id:
        raise c.bamboohr_error(400, "employeeId is required.")
    emp = c.resolve_employee(ctx, str(employee_id))
    if emp is None:
        raise c.bamboohr_error(404, f"Employee '{employee_id}' not found.")
    req_payload = dict(payload)
    req_payload.setdefault("timeOffTypeId", "1")
    rec = await create_time_off_request_record(
        ctx,
        emp,
        req_payload,
        actor=emp,
        allow_preapproved=True,
    )
    return dict(rec)


@PROVIDER.action("approve_time_off")
async def _approve_time_off_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate approving, denying, or canceling a time-off request and delivering webhooks."""
    request_id = payload.get("requestId") or payload.get("request_id") or payload.get("id")
    if not request_id:
        raise c.bamboohr_error(400, "requestId is required.")
    rec = ctx.store["time_off_requests"].get(str(request_id))
    if rec is None:
        raise c.bamboohr_error(404, f"Time off request '{request_id}' not found.")

    status = str(payload.get("status") or "approved").strip().lower()
    if status not in ("approved", "denied", "canceled"):
        raise c.bamboohr_error(400, "status must be one of: approved, denied, canceled.")

    approver_raw = payload.get("approverId") or payload.get("approver_id")
    approver = c.resolve_employee(ctx, str(approver_raw)) if approver_raw else c.default_admin_employee(ctx)
    note = str(payload.get("note") or "").strip() or None
    updated = await update_time_off_status_record(
        ctx,
        rec,
        new_status=status,
        actor=approver,
        note=note,
    )
    return dict(updated)
