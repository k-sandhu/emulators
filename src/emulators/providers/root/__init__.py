"""Root Platform policy issuing with two synthetic underwriting product modules."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_guid
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

PRODUCTS = {"halcyon_motor": "motor_vehicle_report", "halcyon_life": "DocumentReference"}
ERRORS = {
    400: "validation_error",
    401: "authentication_error",
    403: "authorization_error",
    404: "not_found_error",
    409: "conflict_error",
    429: "rate_limit_error",
}


def _error(message: str, status: int = 400) -> EmulatorError:
    return EmulatorError(status, PROVIDER.error_body(status, "", message))


def _get(ctx: ProviderContext, kind: str, key: str) -> Record:
    item = ctx.store[kind].get(key)
    if not item:
        raise _error("Resource not found", 404)
    return item


def _now(ctx: ProviderContext) -> str:
    return isoformat_z(ctx.clock.now(), timespec="milliseconds")


def _page(request: Request, items: list[Record]) -> list[Record]:
    query = request.query_params
    try:
        page, size = int(query.get("page", "1")), int(query.get("page_size", "30"))
    except ValueError as exc:
        raise _error("Invalid pagination") from exc
    if page < 1 or not 1 <= size <= 100:
        raise _error("Invalid pagination")
    return items[(page - 1) * size : page * size]


def _integer(value: Any, field: str, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise _error(f"{field} must be an integer between 1 and {maximum}")
    return value


async def _notify(ctx: ProviderContext, policy: Record) -> None:
    url = ctx.setting("WEBHOOK_URL")
    if url:
        payload = {
            "webhook_id": stable_guid("root", url),
            "environment": "sandbox",
            "event": {
                **policy,
                "type": "policy_issued",
                "requested_by": {"type": "system"},
            },
            "policy": policy,
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        secret = ctx.setting("WEBHOOK_SECRET") or PROVIDER.credentials["webhook_secret"]
        await ctx.webhooks.deliver(
            url,
            body,
            event_type="policy_issued",
            headers={"X-Hook-Signature-256": hmac_sha256_hex(secret, body)},
        )


class Root(Provider):
    name = "root"
    title = "Root Platform"
    description = "Insurance quotes, policyholders, applications, evidence review and policy issue"
    hosts = (
        "sandbox.uk.rootplatform.com",
        "api.uk.rootplatform.com",
        "sandbox.rootplatform.com",
        "api.rootplatform.com",
    )
    default_port = 44133
    credentials = {"api_key": "root_test_key", "webhook_secret": "root_test_webhook"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {
            "error": {
                "type": ERRORS.get(status, "api_error"),
                "message": message,
                "more_info": "https://docs.rootplatform.com/reference/errors",
            }
        }

    def seed(self, ctx: ProviderContext) -> None:
        stamp = isoformat_z(ctx.world.anchor, timespec="milliseconds")
        for person in ctx.world.active_employees:
            key = stable_guid("root", person.id)
            ctx.store["policyholders"].put(
                {
                    "policyholder_id": key,
                    "type": "individual",
                    "first_name": person.first_name,
                    "last_name": person.last_name,
                    "email": person.email,
                    "cellphone": person.phone_mobile,
                    "id": {"type": "passport", "number": f"TEST{person.id.upper()}", "country": "CA"},
                    "date_of_birth": person.birthday.strftime("%Y%m%d") if person.birthday else None,
                    "app_data": {"employee_id": person.id, "patient_id": stable_guid("patient", person.id)},
                    "policy_ids": [],
                    "created_at": stamp,
                    "updated_at": stamp,
                },
                key="policyholder_id",
            )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        async def authenticate(request: Request) -> None:
            request.state.holder = None
            basic = basic_credentials(request)
            if basic == (self.credentials["api_key"], ""):
                return
            grant = ctx.tokens.resolve(basic[0] if basic and not basic[1] else bearer_token(request))
            if not grant:
                raise _error("Invalid API key", 401)
            if not grant.app_only:
                user = next((p for p in ctx.world.active_employees if grant.user_id in (p.id, p.email)), None)
                if not user or request.method != "GET":
                    raise _error("Permission denied", 403)
                request.state.holder = stable_guid("root", user.id)

        api = APIRouter(prefix="/v1/insurance", dependencies=[Depends(authenticate)])

        def visible(request: Request, row: Record) -> bool:
            return not request.state.holder or row["policyholder_id"] == request.state.holder

        def render(request: Request, row: Record) -> Record:
            if not visible(request, row):
                raise _error("Resource not found", 404)
            item = row.copy()
            if request.state.holder:
                item.pop("restricted_data", None)
            include = request.query_params.get("include", "").split(";")
            if "policies" in include and "policy_ids" in item:
                item["policies"] = [_get(ctx, "policies", key) for key in item["policy_ids"]]
            if "application_id" in item and "policyholder" in include:
                item["policyholder"] = _get(ctx, "policyholders", item["policyholder_id"])
            if "quote_package" in include and "quote_package_id" in item:
                item["quote_package"] = _get(ctx, "quotes", item["quote_package_id"])
            if "policy" in include and "application_id" in item and item["status"] == "issued":
                item["policy"] = ctx.store["policies"].first(application_id=item["application_id"])
            return item

        @api.get("/policyholders")
        async def holders(request: Request) -> list[Record]:
            number = request.query_params.get("id_number")
            rows = [
                r
                for r in ctx.store["policyholders"]
                if visible(request, r) and (not number or r["id"]["number"] == number)
            ]
            return [render(request, r) for r in _page(request, rows)]

        @api.get("/policyholders/{key}")
        async def holder(request: Request, key: str) -> Record:
            return render(request, _get(ctx, "policyholders", key))

        @api.post("/policyholders")
        async def create_holder(body: dict[str, Any]) -> Record:
            identity = body.get("id")
            if (
                body.get("type", "individual") != "individual"
                or not isinstance(identity, dict)
                or not all(
                    isinstance(identity.get(k), str) and identity[k] for k in ("number", "type", "country")
                )
            ):
                raise _error("Individual identification required")
            if not all(isinstance(body.get(k), str) and body[k] for k in ("first_name", "last_name")):
                raise _error("First name and last name are required")
            if ctx.store["policyholders"].first(id=identity):
                raise _error("Policyholder already exists", 409)
            fields = (
                "first_name",
                "last_name",
                "id",
                "email",
                "date_of_birth",
                "cellphone",
                "app_data",
                "address",
            )
            stamp = _now(ctx)
            return ctx.store["policyholders"].put(
                {
                    "policyholder_id": ctx.ids.guid(),
                    "type": "individual",
                    "policy_ids": [],
                    "created_at": stamp,
                    "updated_at": stamp,
                    **{k: body[k] for k in fields if k in body},
                },
                key="policyholder_id",
            )

        @api.post("/quotes")
        async def quote(body: dict[str, Any]) -> list[Record]:
            product = body.get("type")
            if not isinstance(product, str) or product not in PRODUCTS:
                raise _error("Unknown product module")
            amount = _integer(body.get("sum_assured"), "sum_assured", 1_000_000_000)
            premium = max(100, (amount + 999) // 1000)
            return [
                ctx.store["quotes"].put(
                    {
                        "quote_package_id": ctx.ids.guid(),
                        "package_name": product.replace("_", " ").title(),
                        "sum_assured": amount,
                        "base_premium": premium,
                        "suggested_premium": premium,
                        "module": {"type": product},
                        "currency": "GBP",
                        "billing_frequency": "monthly",
                        "created_at": _now(ctx),
                        "product_module_definition_id": stable_guid("root", product),
                    },
                    key="quote_package_id",
                )
            ]

        @api.post("/applications")
        async def apply(body: dict[str, Any]) -> Record:
            quote = _get(ctx, "quotes", body.get("quote_package_id", ""))
            person = _get(ctx, "policyholders", body.get("policyholder_id", ""))
            day = _integer(body.get("billing_day"), "billing_day", 31)
            if ctx.clock.now() >= parse_instant(quote["created_at"]) + timedelta(weeks=1):
                raise _error("Quote package expired")
            if body.get("type", "new_policy") != "new_policy":
                raise _error("Only new_policy applications supported")
            premium = body.get("monthly_premium")
            if premium is not None and premium != quote["suggested_premium"]:
                raise _error("This product requires the quoted monthly premium")
            product = quote["module"]["type"]
            return ctx.store["applications"].put(
                {
                    **{k: v for k, v in quote.items() if k != "suggested_premium"},
                    "module": {
                        "type": product,
                        "underwriting_status": "awaiting_evidence",
                        "evidence_required": PRODUCTS[product],
                    },
                    "application_id": ctx.ids.guid(),
                    "application_number": ctx.ids.base62(10).upper(),
                    "created_at": _now(ctx),
                    "type": "new_policy",
                    "policyholder_id": person["policyholder_id"],
                    "monthly_premium": quote["suggested_premium"],
                    "billing_day": day,
                    "status": "pending",
                    "payment_method_id": None,
                    "beneficiaries": [],
                },
                key="application_id",
            )

        @api.get("/applications")
        async def applications(request: Request) -> list[Record]:
            query = request.query_params
            rows = [
                r
                for r in ctx.store["applications"]
                if visible(request, r)
                and all(r[k] in query[k].split(",") for k in ("status", "application_number") if k in query)
            ]
            return [render(request, r) for r in _page(request, rows)]

        @api.get("/applications/{key}")
        async def application(request: Request, key: str) -> Record:
            return render(request, _get(ctx, "applications", key))

        @api.post("/policies")
        async def issue(body: dict[str, Any], idempotency_key: str | None = None) -> Record:
            application = _get(ctx, "applications", body.get("application_id", ""))
            if idempotency_key:
                if len(idempotency_key) > 255:
                    raise _error("idempotency_key too long")
                previous = ctx.store["_idempotency"].get(idempotency_key)
                if previous:
                    if previous["body"] != body:
                        raise _error("Idempotency key reused with different request", 409)
                    return _get(ctx, "policies", previous["policy_id"])
            if application["status"] != "pending":
                raise _error("Application is no longer pending", 409)
            if application["module"]["underwriting_status"] != "approved":
                raise _error("Underwriting approval required")
            person = _get(ctx, "policyholders", application["policyholder_id"])
            stamp = _now(ctx)
            fields = (
                "application_id",
                "policyholder_id",
                "package_name",
                "sum_assured",
                "base_premium",
                "monthly_premium",
                "currency",
                "billing_frequency",
                "product_module_definition_id",
            )
            policy = ctx.store["policies"].put(
                {
                    **{k: application[k] for k in fields},
                    "module": application["module"].copy(),
                    "beneficiaries": application["beneficiaries"],
                    "billing_amount": application["monthly_premium"],
                    "policy_id": ctx.ids.guid(),
                    "policy_number": ctx.ids.base62(10).upper(),
                    "billing_day": _integer(
                        body.get("billing_day")
                        if body.get("billing_day") is not None
                        else application["billing_day"],
                        "billing_day",
                        31,
                    ),
                    "app_data": body.get("app_data"),
                    "status": "active",
                    "created_at": stamp,
                    "start_date": stamp,
                    "end_date": None,
                    "status_updated_at": stamp,
                },
                key="policy_id",
            )
            application["status"] = "issued"
            person["policy_ids"].append(policy["policy_id"])
            person["updated_at"] = stamp
            if idempotency_key:
                ctx.store["_idempotency"].put_as(
                    idempotency_key, {"body": body, "policy_id": policy["policy_id"]}
                )
            await _notify(ctx, policy)
            return policy

        @api.get("/policies/{key}")
        async def policy(request: Request, key: str) -> Record:
            return render(request, _get(ctx, "policies", key))

        @api.get("/policies")
        @api.get("/policyholders/{policyholder_id}/policies")
        async def policies(request: Request, policyholder_id: str | None = None) -> list[Record]:
            if policyholder_id:
                await holder(request, policyholder_id)
            rows = [
                r
                for r in ctx.store["policies"]
                if visible(request, r) and (not policyholder_id or r["policyholder_id"] == policyholder_id)
            ]
            return [render(request, r) for r in _page(request, rows)]

        app.include_router(api)


PROVIDER = Root()


@PROVIDER.action("record_evidence")
def record_evidence(ctx: ProviderContext, payload: dict[str, Any]) -> Record:
    """Record a consented FHIR DocumentReference or completed Checkr report and candidate for review."""
    app = _get(ctx, "applications", payload.get("application_id", ""))
    holder = _get(ctx, "policyholders", app["policyholder_id"])
    if app["module"]["underwriting_status"] != "awaiting_evidence":
        raise _error("Application is no longer awaiting evidence", 409)
    if payload.get("consent") is not True:
        raise _error("Consent required")
    item = payload.get("evidence")
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
        raise _error("Expected evidence with an ID")
    metadata = holder.get("app_data")
    metadata = metadata if isinstance(metadata, dict) else {}
    kind = app["module"]["evidence_required"]
    reference = {"id": item["id"], "type": kind, "received_at": _now(ctx)}
    if kind == "DocumentReference":
        subject = item.get("subject")
        patient = metadata.get("patient_id")
        content = item.get("content")
        if (
            item.get("resourceType") != kind
            or item.get("status") != "current"
            or not patient
            or not isinstance(subject, dict)
            or subject.get("reference") != f"Patient/{patient}"
            or not isinstance(content, list)
            or not any(
                isinstance(entry, dict)
                and isinstance(entry.get("attachment"), dict)
                and (entry["attachment"].get("url") or entry["attachment"].get("data"))
                for entry in content
            )
        ):
            raise _error("Expected a current clinical document for this policyholder")
    else:
        candidate = payload.get("candidate")
        if (
            not isinstance(candidate, dict)
            or candidate.get("object") != "candidate"
            or not holder.get("email")
            or candidate.get("email") != holder["email"]
            or (metadata.get("employee_id") and candidate.get("custom_id") != metadata["employee_id"])
            or not candidate.get("id")
            or candidate["id"] != item.get("candidate_id")
            or not isinstance(candidate.get("report_ids"), list)
            or item["id"] not in candidate["report_ids"]
            or item.get("object") != "report"
            or item.get("status") != "complete"
            or not item.get("motor_vehicle_report_id")
            or item.get("result") not in ("clear", "consider")
        ):
            raise _error("Expected a completed motor report for this policyholder")
        reference.update(result=item["result"], motor_vehicle_report_id=item["motor_vehicle_report_id"])
    app["restricted_data"] = {"evidence": reference}
    app["module"]["underwriting_status"] = "referred"
    return app


@PROVIDER.action("underwrite")
def decide(ctx: ProviderContext, payload: dict[str, Any]) -> Record:
    """Simulate manual review using application_id and decision (approved or declined)."""
    app = _get(ctx, "applications", payload.get("application_id", ""))
    decision = payload.get("decision")
    if app["module"]["underwriting_status"] != "referred":
        raise _error("Application is not ready for review", 409)
    if decision not in ("approved", "declined"):
        raise _error("Invalid decision")
    app["module"]["underwriting_status"] = decision
    app["restricted_data"]["reviewed_at"] = _now(ctx)
    if decision == "declined":
        app["status"] = "cancelled"
    return app
