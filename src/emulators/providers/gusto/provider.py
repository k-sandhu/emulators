"""Gusto Payroll & HR API v1 provider definition, version middleware, and actions."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.providers.gusto import common as c
from emulators.providers.gusto.auth import mint_token, register_auth_routes
from emulators.providers.gusto.payroll import submit_payroll
from emulators.providers.gusto.routes import register_api_routes
from emulators.providers.gusto.seed import seed_gusto


class GustoVersionMiddleware:
    """Pure ASGI middleware that echoes ``X-Gusto-API-Version`` on every HTTP response."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        version = c.api_version_from_scope(scope)

        async def _send_with_version(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(k.lower() == b"x-gusto-api-version" for k, _ in headers):
                    headers.append((b"x-gusto-api-version", version.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send_with_version)


class Gusto(Provider):
    """High-fidelity local emulator for the Gusto Payroll & HR API v1."""

    name = "gusto"
    title = "Gusto Payroll & HR API v1"
    default_port = 44169
    hosts = ("api.gusto.com", "api.gusto-demo.com")
    description = (
        "Gusto Payroll & HR API v1 for companies, offices, departments, employees, jobs, "
        "compensations, onboarding, terminations, pay schedules, payroll calculation and "
        "submission, contractors, benefits, time-off policies, OAuth 2.0, and signed webhooks."
    )
    credentials = {
        "bearer_token": c.DEFAULT_TOKEN,
        "header": "Authorization: Bearer gusto_halcyon_local",
        "env_override": "EMULATORS_GUSTO_TOKEN",
        "oauth_client_id": c.DEFAULT_CLIENT_ID,
        "oauth_client_secret": c.DEFAULT_CLIENT_SECRET,
        "primary_payroll_admin": "victoria.hale@halcyonadvisory.example (p025)",
    }

    def error_body(self, status: int, code: str, message: str) -> dict[str, Any]:
        del code
        return c.error_envelope(status, message)

    def error_body_for(
        self, scope: dict[str, Any] | None, status: int, code: str, message: str
    ) -> dict[str, Any]:
        path = (scope or {}).get("path", "")
        if path.rstrip("/").endswith("/oauth/token"):
            return {"error": code.lower(), "error_description": message}
        return self.error_body(status, code, message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        headers = {"X-Gusto-API-Version": c.api_version_from_scope(scope)}
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return headers

    def seed(self, ctx: ProviderContext) -> None:
        seed_gusto(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        app.add_middleware(GustoVersionMiddleware)
        register_auth_routes(app, ctx)
        register_api_routes(app, ctx)

    def info(self, ctx: ProviderContext) -> dict[str, Any]:
        base = super().info(ctx)
        comp = c.default_company(ctx)
        if comp is not None:
            base["credentials"] = {**base["credentials"], "company_uuid": comp["uuid"]}
        return base


PROVIDER = Gusto()


@PROVIDER.action("mint_token")
def _mint_token_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Gusto Bearer access token for a Halcyon employee or app-only admin."""
    return mint_token(ctx, payload)


@PROVIDER.action("run_payroll")
async def _run_payroll_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Calculate and submit an unprocessed payroll run and emit ``payroll.processed``."""
    payroll_uuid = payload.get("payroll_uuid") or payload.get("payroll_id")
    if payroll_uuid:
        payroll = ctx.store["payrolls"].get(str(payroll_uuid))
        if payroll is None:
            raise c.gusto_error(404, f"Payroll '{payroll_uuid}' not found.")
    else:
        unprocessed = [p for p in ctx.store["payrolls"] if not p.get("processed")]
        if not unprocessed:
            raise c.gusto_error(422, "No unprocessed payrolls available to run.")
        payroll = unprocessed[0]
    await submit_payroll(ctx, payroll)
    return c.serialize_payroll(payroll)


@PROVIDER.action("complete_onboarding")
async def _complete_onboarding_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mark a Halcyon employee as ``onboarding_completed`` and emit ``employee.updated``."""
    target = payload.get("employee_uuid") or payload.get("employee") or payload.get("user")
    if not target:
        raise c.gusto_error(422, "employee_uuid (or employee/user) is required.")
    emp = c.resolve_employee(ctx, str(target))
    if emp is None:
        raise c.gusto_error(404, f"Employee '{target}' not found.")

    with ctx.store.lock:
        emp["onboarding_status"] = "onboarding_completed"
        emp["onboarded"] = True
        emp["version"] = c.bump_version(ctx, emp["version"])

    await c.emit_webhook_event(
        ctx,
        event_type="employee.updated",
        entity_type="Employee",
        entity_uuid=emp["uuid"],
        resource_uuid=emp["company_uuid"],
    )
    return c.serialize_onboarding_status(ctx, emp)


@PROVIDER.action("terminate_employee")
async def _terminate_employee_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Terminate an employee, revoke their grants, create a termination record, and emit webhook."""
    target = payload.get("employee_uuid") or payload.get("employee") or payload.get("user")
    if not target:
        raise c.gusto_error(422, "employee_uuid (or employee/user) is required.")
    emp = c.resolve_employee(ctx, str(target))
    if emp is None:
        raise c.gusto_error(404, f"Employee '{target}' not found.")

    eff_date = str(payload.get("effective_date") or ctx.clock.now().date().isoformat())
    run_term_payroll = bool(payload.get("run_termination_payroll", False))
    term_uuid = ctx.ids.guid()

    with ctx.store.lock:
        emp["terminated"] = True
        emp["current_employment_status"] = None
        emp["version"] = c.bump_version(ctx, emp["version"])
        c.revoke_employee_grants(ctx, emp)
        term_rec = ctx.store["terminations"].put(
            {
                "id": term_uuid,
                "uuid": term_uuid,
                "version": c.bump_version(ctx),
                "employee_uuid": emp["uuid"],
                "active": True,
                "cancelable": True,
                "effective_date": eff_date,
                "run_termination_payroll": run_term_payroll,
            }
        )

    await c.emit_webhook_event(
        ctx,
        event_type="employee.terminated",
        entity_type="Employee",
        entity_uuid=emp["uuid"],
        resource_uuid=emp["company_uuid"],
    )
    return c.serialize_termination(term_rec)
