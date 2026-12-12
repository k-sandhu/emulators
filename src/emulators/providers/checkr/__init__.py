"""Checkr's self-hosted flow for collecting motor vehicle records."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from starlette.datastructures import UploadFile

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext, external_base
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex


def _error(message: str, status: int = 400) -> EmulatorError:
    return EmulatorError(status, {"error": message})


def _object(kind: str, key: str, created_at: str) -> Record:
    return {"id": key, "object": kind, "uri": f"/v1/{kind}s/{key}", "created_at": created_at}


def _get(ctx: ProviderContext, kind: str, key: str) -> Record:
    item = ctx.store[kind].get(key)
    if not item:
        raise _error("Resource not found", 404)
    return item


def _page(request: Request, path: str, items: list[Record]) -> Record:
    query = request.query_params
    try:
        page, size = int(query.get("page", "1")), int(query.get("per_page", "25"))
    except ValueError as exc:
        raise _error("Invalid pagination") from exc
    if page < 1 or not 1 <= size <= 100:
        raise _error("Invalid pagination")
    base = f"{external_base(request)}/v1/{path}?"
    rows = items[(page - 1) * size : page * size]
    return {
        "object": "list",
        "count": len(rows),
        "next_href": base + urlencode({**query, "page": page + 1}) if page * size < len(items) else None,
        "previous_href": base + urlencode({**query, "page": page - 1}) if page > 1 else None,
        "data": rows,
    }


async def _body(request: Request) -> Record:
    if request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        result = dict(form)
        for key in ("consent_document_ids[]", "consent_document_ids"):
            if key in form:
                result["consent_document_ids"] = form.getlist(key)
        return result
    try:
        data = await request.json()
    except ValueError as exc:
        raise _error("Invalid JSON") from exc
    if not isinstance(data, dict):
        raise _error("Expected an object")
    return data


async def _event(ctx: ProviderContext, name: str, item: Record) -> None:
    for hook in ctx.store["webhooks"]:
        summary = {k: item[k] for k in ("id", "object", "uri")}
        event = {
            "id": ctx.ids.hex(24),
            "object": "event",
            "type": name,
            "created_at": isoformat_z(ctx.clock.now()),
            "account_id": hook["account_id"],
            "webhook_url": hook["webhook_url"],
            "data": {"object": item if hook["include_object"] else summary},
        }
        body = json.dumps(event, separators=(",", ":")).encode()
        await ctx.webhooks.deliver(
            hook["webhook_url"],
            body,
            event_type=name,
            headers={"X-Checkr-Signature": hmac_sha256_hex(ctx.provider.credentials["api_key"], body)},
        )


def _mvr(request: Request, item: Record) -> Record:
    if "application/vnd.checkr.multimvr+json" in request.headers.get("accept", ""):
        return item
    result = item.copy()
    licenses = result.pop("license_reports")
    if licenses:
        result.update(licenses[0])
    return result


class Checkr(Provider):
    name = "checkr"
    title = "Checkr"
    description = "Consent documents, background reports and motor vehicle screening evidence"
    hosts = ("api.checkr.com", "api.checkr-staging.com")
    default_port = 44134
    credentials = {"api_key": "checkr_test_key", "package": "motor_vehicle_report"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": message}

    def seed(self, ctx: ProviderContext) -> None:
        slug = self.credentials["package"]
        ctx.store["packages"].put(
            {
                **_object("package", stable_hash("checkr", slug, length=24), isoformat_z(ctx.world.anchor)),
                "slug": slug,
                "price": 2500,
                "name": "Motor Vehicle Report",
                "deleted_at": None,
                "screenings": [{"type": "motor_vehicle_report", "subtype": "standard"}],
            }
        )
        for person in ctx.world.active_employees:
            key = stable_hash("checkr", person.id, length=24)
            ctx.store["candidates"].put(
                {
                    **_object("candidate", key, isoformat_z(ctx.world.anchor)),
                    "first_name": person.first_name,
                    "last_name": person.last_name,
                    "email": person.email,
                    "custom_id": person.id,
                    "dob": person.birthday.isoformat() if person.birthday else None,
                    "driver_license_number": f"T9{int(person.id[1:]):06}",
                    "driver_license_state": "CA",
                    "report_ids": [],
                    "adjudication": None,
                    "copy_requested": False,
                }
            )
            ctx.store["_owners"].put_as(key, {"user": person.id})

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        async def authenticate(request: Request) -> None:
            request.state.user = None
            basic = basic_credentials(request)
            if basic == (self.credentials["api_key"], ""):
                return
            token = basic[0] if basic and not basic[1] else bearer_token(request)
            grant = ctx.tokens.resolve(token)
            if not grant:
                raise _error("Bad authentication error", 401)
            if not grant.app_only:
                user = grant.user_id or ""
                subject = next((p for p in ctx.world.active_employees if user in (p.id, p.email)), None)
                if not subject:
                    raise _error("Forbidden", 403)
                request.state.user = subject.id

        api = APIRouter(prefix="/v1", dependencies=[Depends(authenticate)])

        def visible(request: Request, key: str) -> bool:
            return request.state.user is None or ctx.store["_owners"].get(key) == {"user": request.state.user}

        def candidate(request: Request, key: str) -> Record:
            if not visible(request, key):
                raise _error("Candidate not found", 404)
            return _get(ctx, "candidates", key)

        def new(kind: str) -> Record:
            return _object(kind, ctx.ids.hex(24), isoformat_z(ctx.clock.now()))

        @api.get("/packages")
        async def packages(request: Request) -> Record:
            return _page(request, "packages", ctx.store["packages"].values())

        @api.get("/packages/{key}")
        async def package(key: str) -> Record:
            return _get(ctx, "packages", key)

        @api.post("/candidates", status_code=201)
        async def create_candidate(request: Request) -> Record:
            body = await _body(request)
            if not isinstance(body.get("email"), str) or "@" not in body["email"]:
                raise _error("Invalid email")
            fields = (
                "first_name",
                "middle_name",
                "last_name",
                "no_middle_name",
                "email",
                "custom_id",
                "dob",
                "driver_license_number",
                "driver_license_state",
                "phone",
                "zipcode",
                "copy_requested",
            )
            entry = {
                **new("candidate"),
                "report_ids": [],
                "adjudication": None,
                **{key: body[key] for key in fields if key in body},
            }
            ctx.store["candidates"].put(entry)
            ctx.store["_owners"].put_as(entry["id"], {"user": request.state.user})
            await _event(ctx, "candidate.created", entry)
            return entry

        @api.get("/candidates")
        async def candidates(request: Request) -> Record:
            query = request.query_params
            rows = [
                row
                for row in ctx.store["candidates"]
                if visible(request, row["id"])
                and all(row.get(k) == query[k] for k in ("email", "custom_id") if k in query)
            ]
            return _page(request, "candidates", rows)

        @api.get("/candidates/{key}")
        async def read_candidate(request: Request, key: str) -> Record:
            return candidate(request, key)

        def document(request: Request, key: str) -> Record:
            item = _get(ctx, "documents", key)
            source = _get(ctx, "_files", key)
            candidate(request, source["candidate_id"])
            return {**item, "download_uri": f"{external_base(request)}/v1/documents/{key}/download"}

        @api.post("/candidates/{key}/documents")
        async def upload(request: Request, key: str) -> Record:
            candidate(request, key)
            async with request.form() as data:
                file = data.get("file")
                if data.get("type") != "consent" or not isinstance(file, UploadFile):
                    raise _error("A consent file is required")
                raw = await file.read()
                if file.content_type != "application/pdf" or not raw.startswith(b"%PDF-"):
                    raise _error("Consent must be a PDF")
                item = {
                    "id": ctx.ids.hex(24),
                    "object": "document",
                    "type": "consent",
                    "created_at": isoformat_z(ctx.clock.now()),
                    "content_type": file.content_type,
                    "filename": file.filename,
                    "filesize": len(raw),
                    "locale": "en",
                }
            ctx.store["documents"].put(item)
            ctx.store["_files"].put_as(item["id"], {"candidate_id": key, "blob": ctx.store.blobs.put(raw)})
            return document(request, item["id"])

        @api.get("/documents/{key}")
        async def read_document(request: Request, key: str) -> Record:
            return document(request, key)

        @api.get("/candidates/{key}/documents")
        async def list_documents(request: Request, key: str) -> Record:
            candidate(request, key)
            rows = [
                document(request, k)
                for k in ctx.store["documents"].ids()
                if _get(ctx, "_files", k)["candidate_id"] == key
            ]
            return _page(request, f"candidates/{key}/documents", rows)

        @api.get("/documents/{key}/download")
        async def download(request: Request, key: str) -> Response:
            item = document(request, key)
            return Response(
                ctx.store.blobs.get(_get(ctx, "_files", key)["blob"]), media_type=item["content_type"]
            )

        @api.post("/reports")
        async def order(request: Request) -> Record:
            body = await _body(request)
            person = candidate(request, body.get("candidate_id", ""))
            if body.get("package") != self.credentials["package"]:
                raise _error("Package not found", 404)
            if not all(
                person.get(k)
                for k in ("driver_license_number", "driver_license_state", "first_name", "last_name", "dob")
            ):
                raise _error("Candidate details are incomplete")
            ids = body.get("consent_document_ids")
            if (
                not isinstance(ids, list)
                or not ids
                or not all(
                    isinstance(i, str)
                    and (ctx.store["_files"].get(i) or {}).get("candidate_id") == person["id"]
                    for i in ids
                )
            ):
                raise _error("Valid consent_document_ids are required for this candidate")
            pending = {"status": "pending", "result": None, "completed_at": None}
            mvr = ctx.store["motor_vehicle_reports"].put(
                {**new("motor_vehicle_report"), **pending, "license_reports": []}
            )
            report = ctx.store["reports"].put(
                {
                    **new("report"),
                    **pending,
                    "candidate_id": person["id"],
                    "package": body["package"],
                    "motor_vehicle_report_id": mvr["id"],
                    "adjudication": None,
                    "assessment": None,
                    "work_locations": body.get("work_locations", []),
                }
            )
            ctx.store["_consents"].put_as(report["id"], {"ids": ids})
            person["report_ids"].append(report["id"])
            await _event(ctx, "report.created", report)
            return report

        @api.get("/reports")
        async def reports(request: Request) -> Record:
            query = request.query_params
            rows = [
                row
                for row in ctx.store["reports"]
                if visible(request, row["candidate_id"])
                and all(
                    row[k] == query[k] for k in ("candidate_id", "status", "result", "package") if k in query
                )
            ]
            return _page(request, "reports", rows)

        @api.get("/reports/{key}")
        async def read_report(request: Request, key: str) -> Record:
            item = _get(ctx, "reports", key).copy()
            candidate(request, item["candidate_id"])
            include = request.query_params.get("include", "").split(",")
            if "motor_vehicle_report" in include:
                item["motor_vehicle_report"] = _mvr(
                    request, _get(ctx, "motor_vehicle_reports", item["motor_vehicle_report_id"])
                )
            if "documents" in include:
                item["documents"] = [document(request, i) for i in _get(ctx, "_consents", key)["ids"]]
            return item

        @api.get("/motor_vehicle_reports/{key}")
        async def read_mvr(request: Request, key: str) -> Record:
            report = ctx.store["reports"].first(motor_vehicle_report_id=key)
            if not report or not visible(request, report["candidate_id"]):
                raise _error("Motor vehicle report not found", 404)
            return _mvr(request, _get(ctx, "motor_vehicle_reports", key))

        @api.post("/webhooks", status_code=201)
        async def webhook(request: Request) -> Record:
            if request.state.user:
                raise _error("Forbidden", 403)
            data = await _body(request)
            url = data.get("webhook_url")
            try:
                parsed = urlsplit(url if isinstance(url, str) else "")
            except ValueError as exc:
                raise _error("Expected an HTTPS webhook_url") from exc
            if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
                raise _error("Expected an HTTPS webhook_url")
            if len(ctx.store["webhooks"]) >= 2:
                raise _error("Maximum of two webhooks")
            return ctx.store["webhooks"].put(
                {
                    **new("webhook"),
                    "application_id": None,
                    "deleted_at": None,
                    "webhook_url": url,
                    "include_object": data.get("include_object", False),
                    "account_id": stable_hash("checkr", ctx.world.seed, length=24),
                }
            )

        @api.get("/webhooks")
        async def webhooks(request: Request) -> Record:
            if request.state.user:
                raise _error("Forbidden", 403)
            return _page(request, "webhooks", ctx.store["webhooks"].values())

        @api.get("/webhooks/{key}")
        @api.delete("/webhooks/{key}")
        async def manage_hook(request: Request, key: str) -> Record:
            if request.state.user:
                raise _error("Forbidden", 403)
            hook = _get(ctx, "webhooks", key)
            if request.method == "DELETE":
                ctx.store["webhooks"].delete(key)
                hook["deleted_at"] = isoformat_z(ctx.clock.now())
            return hook

        app.include_router(api)


PROVIDER = Checkr()


@PROVIDER.action("complete_report")
async def complete(ctx: ProviderContext, payload: dict[str, Any]) -> Record:
    """Resolve a pending report with report_id and result (clear or consider)."""
    report = _get(ctx, "reports", payload.get("report_id", ""))
    result = payload.get("result", "clear")
    if result not in ("clear", "consider") or report["status"] != "pending":
        raise _error("Expected a pending report and a clear or consider result")
    person = _get(ctx, "candidates", report["candidate_id"])
    license_state = "valid" if result == "clear" else "expired"
    license_record = {
        "license_number": person["driver_license_number"],
        "license_state": person["driver_license_state"],
        "license_status": license_state,
        "license_class": "C",
        "license_type": "personal",
        "privilege_to_drive": "valid" if result == "clear" else "invalid",
        "violations": [],
        "accidents": [],
        "restrictions": [],
        "endorsements": [],
    }
    outcome = {"status": "complete", "result": result, "completed_at": isoformat_z(ctx.clock.now())}
    ctx.store["motor_vehicle_reports"].update(
        report["motor_vehicle_report_id"], **outcome, license_reports=[license_record]
    )
    report.update(outcome)
    await _event(ctx, "report.completed", report)
    return report
