"""Clinical Laboratory Information System (LIS) emulator provider."""

from __future__ import annotations

from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import HTMLResponse

from emulators.core.clock import isoformat_z
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from .auth import (
    DEFAULT_API_KEY,
    FHIR_JSON,
    authenticate,
    fhir_outcome,
    lis_error,
    mount_oauth,
    require_lab_access,
)
from .catalog import VALID_WEBHOOK_EVENTS, resolve_panel, resolve_test
from .engine import (
    acknowledge_critical_alert,
    amend_order,
    cancel_order,
    create_aliquot,
    create_order,
    enter_results,
    paginate,
    receive_specimen,
    reject_specimen,
    render_order_pdf,
    run_qc,
    verify_order,
)
from .fhir import mount_fhir
from .hl7 import generate_oru_r01, ingest_hl7
from .seed import seed_lis


def _is_fhir_scope(scope: dict[str, Any] | None) -> bool:
    path = (scope or {}).get("path", "")
    return isinstance(path, str) and (path.startswith("/fhir/") or path == "/fhir")


def _paged_response(items: list[Record], request: Request) -> Record:
    q = request.query_params
    page, next_cursor, has_more = paginate(
        items,
        limit_raw=q.get("limit"),
        cursor=q.get("cursor"),
    )
    return {
        "data": page,
        "next_cursor": next_cursor,
        "has_more": has_more,
        "total": len(items),
    }


def _resolve_specimen_id(ctx: ProviderContext, payload: Record) -> str:
    if sid := payload.get("specimen_id"):
        return str(sid)
    if oid := payload.get("order_id"):
        order = ctx.store["orders"].get(str(oid))
        if order and order.get("specimen_id"):
            return str(order["specimen_id"])
    raise lis_error(400, "SPECIMEN_REQUIRED", "Provide 'specimen_id' or 'order_id'.")


class ClinicalLIS(Provider):
    name = "lis"
    title = "Clinical LIS (Laboratory Information System)"
    default_port = 44147
    hosts = (
        "api.lis.halcyonadvisory.example",
        "lis.halcyonadvisory.example",
        "fhir.lis.halcyonadvisory.example",
    )
    description = (
        "Clinical Laboratory Information System with LOINC compendium, orders, specimen accessioning, "
        "verification & amendments, critical alerts, Westgard QC, HL7v2/MLLP, PDF reports, and FHIR R4."
    )
    credentials = {
        "api_key": DEFAULT_API_KEY,
        "api_key_header": "X-API-Key",
        "oauth_client_id": "lis-emulator-client",
        "admin_user": "arjun.mehta@halcyonadvisory.example",
        "delegated_user": "maya.chen@halcyonadvisory.example",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed_lis(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": {"code": code, "message": message}}

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Record:
        if _is_fhir_scope(scope):
            return fhir_outcome(status, message)
        return self.error_body(status, code, message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        if _is_fhir_scope(scope):
            return {"content-type": FHIR_JSON}
        return {}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        mount_oauth(app, ctx)
        mount_fhir(app, ctx)

        @app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
        def terminal() -> HTMLResponse:
            return HTMLResponse(files(__package__).joinpath("terminal.html").read_bytes())

        # -- Compendium / Test Catalog --------------------------------------------------
        @app.get("/v1/catalog/panels")
        async def list_panels(request: Request) -> Record:
            authenticate(request, ctx)
            items = ctx.store["panels"].values()
            if dept := request.query_params.get("department"):
                items = [p for p in items if p["department"].lower() == dept.lower()]
            if spec_type := request.query_params.get("specimen_type"):
                items = [p for p in items if p["specimen_type"].lower() == spec_type.lower()]
            return _paged_response(items, request)

        @app.get("/v1/catalog/panels/{panel_ref}")
        async def get_panel(request: Request, panel_ref: str) -> Record:
            authenticate(request, ctx)
            panel = resolve_panel(panel_ref)
            if panel is None:
                raise lis_error(404, "PANEL_NOT_FOUND", f"Catalog panel '{panel_ref}' not found.")
            return ctx.store["panels"].get(panel["id"]) or panel

        @app.get("/v1/catalog/tests")
        async def list_tests(request: Request) -> Record:
            authenticate(request, ctx)
            items = ctx.store["tests"].values()
            if panel_id := request.query_params.get("panel_id"):
                items = [t for t in items if t["panel_id"].upper() == panel_id.upper()]
            if code := request.query_params.get("code"):
                items = [t for t in items if t["code"] == code]
            return _paged_response(items, request)

        @app.get("/v1/catalog/tests/{test_ref}")
        async def get_test(request: Request, test_ref: str) -> Record:
            authenticate(request, ctx)
            test = resolve_test(test_ref)
            if test is None:
                raise lis_error(404, "TEST_NOT_FOUND", f"Catalog test '{test_ref}' not found.")
            return ctx.store["tests"].get(test["code"]) or test

        # -- Facilities & Referring Accounts --------------------------------------------
        @app.get("/v1/facilities")
        async def list_facilities(request: Request) -> Record:
            authenticate(request, ctx)
            return _paged_response(ctx.store["facilities"].values(), request)

        @app.get("/v1/facilities/{facility_id}")
        async def get_facility(request: Request, facility_id: str) -> Record:
            authenticate(request, ctx)
            fac = ctx.store["facilities"].get(facility_id)
            if fac is None:
                raise lis_error(404, "FACILITY_NOT_FOUND", f"Facility '{facility_id}' not found.")
            return fac

        @app.get("/v1/accounts")
        async def list_accounts(request: Request) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "list referring accounts")
            return _paged_response(ctx.store["accounts"].values(), request)

        @app.get("/v1/accounts/{account_id}")
        async def get_account(request: Request, account_id: str) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "read referring accounts")
            acct = ctx.store["accounts"].get(account_id)
            if acct is None:
                raise lis_error(404, "ACCOUNT_NOT_FOUND", f"Referring account '{account_id}' not found.")
            return acct

        # -- Patients -------------------------------------------------------------------
        @app.get("/v1/patients")
        async def list_patients(request: Request) -> Record:
            principal = authenticate(request, ctx)
            items = [p for p in ctx.store["patients"].values() if principal.can_read_patient(p["mrn"])]
            if q_str := request.query_params.get("q"):
                needle = q_str.lower()
                items = [
                    p
                    for p in items
                    if needle in p["display_name"].lower()
                    or needle in p["mrn"].lower()
                    or needle in p["email"].lower()
                ]
            return _paged_response(items, request)

        @app.get("/v1/patients/{mrn}")
        async def get_patient(request: Request, mrn: str) -> Record:
            principal = authenticate(request, ctx)
            if not principal.can_read_patient(mrn):
                raise lis_error(403, "FORBIDDEN", "Not authorized to read another patient's record.")
            patient = ctx.store["patients"].get(mrn)
            if patient is None:
                raise lis_error(404, "PATIENT_NOT_FOUND", f"Patient MRN '{mrn}' not found.")
            return patient

        # -- Orders / Requisitions ------------------------------------------------------
        @app.get("/v1/orders")
        async def list_orders(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [o for o in ctx.store["orders"].values() if principal.can_access_order(o)]
            if mrn := q.get("patient_mrn"):
                items = [o for o in items if o["patient_mrn"] == mrn]
            if status := q.get("status"):
                items = [o for o in items if o["status"] == status]
            if priority := q.get("priority"):
                items = [o for o in items if o["priority"] == priority.lower()]
            if panel := q.get("panel"):
                resolved = resolve_panel(panel)
                pid = resolved["id"] if resolved else panel.upper()
                items = [o for o in items if pid in o["panels"]]
            return _paged_response(items, request)

        @app.post("/v1/orders", status_code=201)
        async def post_order(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            mrn = str(body.get("patient_mrn") or "").strip()
            if not mrn:
                raise lis_error(400, "MISSING_PATIENT_MRN", "patient_mrn is required.")
            if not principal.can_create_order_for(mrn):
                raise lis_error(403, "FORBIDDEN", "Not authorized to create orders for this patient.")

            panels = body.get("panels")
            if isinstance(panels, str):
                panels = [panels]
            if not isinstance(panels, list):
                raise lis_error(400, "INVALID_PANELS", "panels must be a non-empty list of panel codes/IDs.")

            order, specimen = await create_order(
                ctx,
                patient_mrn=mrn,
                panel_refs=[str(p) for p in panels],
                ordering_provider_id=body.get("ordering_provider_id") or principal.person_id,
                priority=str(body.get("priority", "routine")),
                icd10_codes=body.get("icd10_codes"),
                facility_id=body.get("facility_id"),
                account_id=body.get("account_id"),
                placer_order_number=body.get("placer_order_number"),
                clinical_notes=str(body.get("clinical_notes", "")),
                actor=principal.actor_id,
            )
            return {**order, "specimen": specimen}

        @app.get("/v1/orders/{order_id}")
        async def get_order(request: Request, order_id: str) -> Record:
            principal = authenticate(request, ctx)
            order = ctx.store["orders"].get(order_id)
            if order is None:
                raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
            if not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to access this order.")
            return order

        @app.post("/v1/orders/{order_id}/cancel")
        @app.delete("/v1/orders/{order_id}")
        async def cancel_order_route(
            request: Request, order_id: str, body: Record = Body(default={})
        ) -> Record:
            principal = authenticate(request, ctx)
            order = ctx.store["orders"].get(order_id)
            if order is None:
                raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
            if not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to cancel this order.")
            reason = str((body or {}).get("reason", "Cancelled by user"))
            return await cancel_order(ctx, order_id, reason=reason, actor=principal.actor_id)

        # -- Specimens & Accessioning ---------------------------------------------------
        @app.get("/v1/specimens")
        async def list_specimens(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items: list[Record] = []
            for spec in ctx.store["specimens"].values():
                order = ctx.store["orders"].get(spec["order_id"])
                if order and principal.can_access_order(order):
                    items.append(spec)
            if mrn := q.get("patient_mrn"):
                items = [s for s in items if s["patient_mrn"] == mrn]
            if oid := q.get("order_id"):
                items = [s for s in items if s["order_id"] == oid]
            if acc := q.get("accession_number"):
                items = [s for s in items if s["accession_number"] == acc]
            if status := q.get("status"):
                items = [s for s in items if s["status"] == status]
            return _paged_response(items, request)

        @app.get("/v1/specimens/{specimen_id}")
        async def get_specimen(request: Request, specimen_id: str) -> Record:
            principal = authenticate(request, ctx)
            spec = ctx.store["specimens"].get(specimen_id)
            if spec is None:
                raise lis_error(404, "SPECIMEN_NOT_FOUND", f"Specimen '{specimen_id}' not found.")
            order = ctx.store["orders"].get(spec["order_id"])
            if order is None or not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to access this specimen.")
            return spec

        @app.get("/v1/specimens/{specimen_id}/custody")
        async def get_specimen_custody(request: Request, specimen_id: str) -> Record:
            principal = authenticate(request, ctx)
            spec = ctx.store["specimens"].get(specimen_id)
            if spec is None:
                raise lis_error(404, "SPECIMEN_NOT_FOUND", f"Specimen '{specimen_id}' not found.")
            order = ctx.store["orders"].get(spec["order_id"])
            if order is None or not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to access this specimen's custody log.")
            return {
                "specimen_id": spec["id"],
                "accession_number": spec["accession_number"],
                "custody_log": spec["custody_log"],
            }

        @app.post("/v1/specimens/{specimen_id}/receive")
        async def post_specimen_receive(
            request: Request, specimen_id: str, body: Record = Body(default={})
        ) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "receive/accession specimens")
            return await receive_specimen(
                ctx,
                specimen_id,
                condition=str(body.get("condition", "acceptable")),
                volume_ml=body.get("volume_ml"),
                storage_location=body.get("storage_location"),
                collected_at=body.get("collected_at"),
                actor=principal.actor_id,
                notes=str(body.get("notes", "")),
            )

        @app.post("/v1/specimens/{specimen_id}/reject")
        async def post_specimen_reject(
            request: Request, specimen_id: str, body: Record = Body(...)
        ) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "reject specimens")
            return await reject_specimen(
                ctx,
                specimen_id,
                condition=str(body.get("condition", "hemolyzed")),
                reason=str(body.get("reason", "Specimen rejected by lab")),
                actor=principal.actor_id,
            )

        @app.post("/v1/specimens/{specimen_id}/aliquots", status_code=201)
        async def post_specimen_aliquot(
            request: Request, specimen_id: str, body: Record = Body(...)
        ) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "aliquot specimens")
            if "volume_ml" not in body:
                raise lis_error(400, "MISSING_VOLUME", "volume_ml is required to create an aliquot.")
            return create_aliquot(
                ctx,
                specimen_id,
                volume_ml=float(body["volume_ml"]),
                container=body.get("container"),
                storage_location=body.get("storage_location"),
                actor=principal.actor_id,
                notes=str(body.get("notes", "")),
            )

        # -- Results, Verification, Amendments & PDF Report -----------------------------
        @app.get("/v1/results")
        async def list_results(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items: list[Record] = []
            for res in ctx.store["results"].values():
                order = ctx.store["orders"].get(res["order_id"])
                if order and principal.can_access_order(order):
                    items.append(res)
            if mrn := q.get("patient_mrn"):
                items = [r for r in items if r["patient_mrn"] == mrn]
            if oid := q.get("order_id"):
                items = [r for r in items if r["order_id"] == oid]
            if code := q.get("test_code"):
                items = [r for r in items if r["test_code"] == code]
            if flag := q.get("abnormal_flag"):
                items = [r for r in items if r["abnormal_flag"] == flag]
            if status := q.get("status"):
                items = [r for r in items if r["status"] == status]
            return _paged_response(items, request)

        @app.get("/v1/results/{result_id}")
        async def get_result(request: Request, result_id: str) -> Record:
            principal = authenticate(request, ctx)
            res = ctx.store["results"].get(result_id)
            if res is None:
                raise lis_error(404, "RESULT_NOT_FOUND", f"Result '{result_id}' not found.")
            order = ctx.store["orders"].get(res["order_id"])
            if order is None or not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to read this result.")
            return res

        @app.get("/v1/orders/{order_id}/results")
        async def get_order_results(request: Request, order_id: str) -> Record:
            principal = authenticate(request, ctx)
            order = ctx.store["orders"].get(order_id)
            if order is None:
                raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
            if not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to read results for this order.")
            results = ctx.store["results"].where(order_id=order_id)
            return {"order_id": order_id, "status": order["status"], "results": results}

        @app.post("/v1/orders/{order_id}/results", status_code=201)
        async def post_order_results(request: Request, order_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "enter laboratory results")
            if isinstance(body.get("results"), list):
                items = body["results"]
            elif "test_code" in body or "code" in body or "analyte" in body:
                items = [body]
            else:
                raise lis_error(400, "INVALID_RESULTS", "Provide 'results' list or a single result entry.")
            saved, alerts = await enter_results(
                ctx,
                order_id,
                items,
                actor=principal.actor_id,
                instrument_id=body.get("instrument_id"),
            )
            order = ctx.store["orders"].get(order_id)
            return {
                "order_id": order_id,
                "status": order["status"] if order else "preliminary",
                "results": saved,
                "critical_alerts": alerts,
            }

        @app.post("/v1/orders/{order_id}/verify")
        async def post_order_verify(
            request: Request, order_id: str, body: Record = Body(default={})
        ) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "verify and release final results")
            verifier = str(body.get("verified_by") or principal.actor_id)
            comments = str(body.get("comments", ""))
            order, results = await verify_order(ctx, order_id, verifier_id=verifier, comments=comments)
            return {"order": order, "results": results}

        @app.post("/v1/orders/{order_id}/amend")
        async def post_order_amend(request: Request, order_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "amend verified results")
            updates = body.get("results") or body.get("updates")
            if not isinstance(updates, list):
                raise lis_error(400, "INVALID_AMENDMENT", "Provide 'results' list of analyte updates.")
            reason = str(body.get("reason", ""))
            order, results, alerts = await amend_order(
                ctx,
                order_id,
                updates=updates,
                reason=reason,
                actor=principal.actor_id,
            )
            return {"order": order, "results": results, "critical_alerts": alerts}

        @app.get("/v1/orders/{order_id}/report.pdf")
        async def get_order_report_pdf(request: Request, order_id: str) -> Response:
            principal = authenticate(request, ctx)
            order = ctx.store["orders"].get(order_id)
            if order is None:
                raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
            if not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to download this lab report.")
            pdf_bytes = render_order_pdf(ctx, order)
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={
                    "Content-Disposition": f'inline; filename="{order["accession_number"]}.pdf"',
                },
            )

        # -- Critical Value Alerts ------------------------------------------------------
        @app.get("/v1/critical-alerts")
        async def list_critical_alerts(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [
                a
                for a in ctx.store["critical_alerts"].values()
                if principal.full_access or principal.person_id == a.get("ordering_provider_id")
            ]
            if status := q.get("status"):
                items = [a for a in items if a["status"] == status]
            if mrn := q.get("patient_mrn"):
                items = [a for a in items if a["patient_mrn"] == mrn]
            return _paged_response(items, request)

        @app.get("/v1/critical-alerts/{alert_id}")
        async def get_critical_alert(request: Request, alert_id: str) -> Record:
            principal = authenticate(request, ctx)
            alert = ctx.store["critical_alerts"].get(alert_id)
            if alert is None:
                raise lis_error(404, "ALERT_NOT_FOUND", f"Critical alert '{alert_id}' not found.")
            if not (principal.full_access or principal.person_id == alert.get("ordering_provider_id")):
                raise lis_error(403, "FORBIDDEN", "Not authorized to view this critical value alert.")
            return alert

        @app.post("/v1/critical-alerts/{alert_id}/acknowledge")
        async def post_acknowledge_alert(request: Request, alert_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            alert = ctx.store["critical_alerts"].get(alert_id)
            if alert is None:
                raise lis_error(404, "ALERT_NOT_FOUND", f"Critical alert '{alert_id}' not found.")
            if not (principal.full_access or principal.person_id == alert.get("ordering_provider_id")):
                raise lis_error(403, "FORBIDDEN", "Not authorized to acknowledge this critical alert.")
            return await acknowledge_critical_alert(
                ctx,
                alert_id,
                read_back_by=str(body.get("read_back_by", "")),
                notes=str(body.get("notes", "")),
                actor=principal.actor_id,
            )

        # -- Instruments & Quality Control (QC) -----------------------------------------
        @app.get("/v1/instruments")
        async def list_instruments(request: Request) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "view lab instruments")
            return _paged_response(ctx.store["instruments"].values(), request)

        @app.get("/v1/instruments/{instrument_id}")
        async def get_instrument(request: Request, instrument_id: str) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "view lab instruments")
            inst = ctx.store["instruments"].get(instrument_id)
            if inst is None:
                raise lis_error(404, "INSTRUMENT_NOT_FOUND", f"Instrument '{instrument_id}' not found.")
            return inst

        @app.get("/v1/qc-runs")
        async def list_qc_runs(request: Request) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "view QC runs")
            q = request.query_params
            items = ctx.store["qc_runs"].values()
            if inst := q.get("instrument_id"):
                items = [r for r in items if r["instrument_id"] == inst]
            if code := q.get("test_code"):
                items = [r for r in items if r["test_code"] == code]
            if status := q.get("qc_status"):
                items = [r for r in items if r["qc_status"] == status]
            return _paged_response(items, request)

        @app.post("/v1/qc-runs", status_code=201)
        async def post_qc_run(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "record QC runs")
            if "instrument_id" not in body or "test_code" not in body or "measured_value" not in body:
                raise lis_error(
                    400,
                    "INVALID_QC_RUN",
                    "instrument_id, test_code, and measured_value are required.",
                )
            return run_qc(
                ctx,
                instrument_id=str(body["instrument_id"]),
                test_code=str(body["test_code"]),
                measured_value=float(body["measured_value"]),
                level=str(body.get("level", "L1")),
                lot_number=str(body.get("lot_number", "QC-2026-A")),
                operator_id=str(body.get("operator_id") or principal.actor_id),
                target_mean=body.get("target_mean"),
                target_sd=body.get("target_sd"),
            )

        # -- HL7v2 Integration ----------------------------------------------------------
        @app.post("/v1/hl7/inbound", response_model=None)
        async def post_hl7_inbound(request: Request) -> Response | Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "ingest HL7v2 messages")
            ct = request.headers.get("content-type", "").lower()
            raw_bytes = await request.body()
            if "application/json" in ct:
                try:
                    data = await request.json()
                except Exception as exc:
                    raise lis_error(400, "INVALID_JSON", "Malformed JSON body.") from exc
                raw_msg = data.get("message") if isinstance(data, dict) else None
                if not isinstance(raw_msg, str) or not raw_msg.strip():
                    raise lis_error(400, "MISSING_MESSAGE", "JSON payload requires a 'message' string.")
            else:
                raw_msg = raw_bytes.decode("utf-8", errors="replace")
                if not raw_msg.strip():
                    raise lis_error(400, "MISSING_MESSAGE", "Empty HL7v2 message body.")

            record = await ingest_hl7(ctx, raw_msg, actor=principal.actor_id)
            accept = request.headers.get("accept", "").lower()
            if "text/plain" in accept or "application/hl7-v2" in accept:
                return Response(content=record["ack"] or "", media_type="text/plain; charset=utf-8")
            return {
                "id": record["id"],
                "message_type": record["message_type"],
                "control_id": record["control_id"],
                "order_id": record["order_id"],
                "ack_code": record["ack_code"],
                "ack": record["ack"],
                "hl7_ack": record["ack"],
            }

        @app.get("/v1/orders/{order_id}/hl7/oru")
        async def get_order_hl7_oru(request: Request, order_id: str) -> Response:
            principal = authenticate(request, ctx)
            order = ctx.store["orders"].get(order_id)
            if order is None:
                raise lis_error(404, "ORDER_NOT_FOUND", f"Order '{order_id}' not found.")
            if not principal.can_access_order(order):
                raise lis_error(403, "FORBIDDEN", "Not authorized to export HL7 ORU for this order.")
            oru = generate_oru_r01(ctx, order)
            return Response(content=oru, media_type="text/plain; charset=utf-8")

        @app.get("/v1/hl7/messages")
        async def list_hl7_messages(request: Request) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "view HL7v2 message audit log")
            q = request.query_params
            items = ctx.store["hl7_messages"].values()
            if direction := q.get("direction"):
                items = [m for m in items if m["direction"] == direction]
            if oid := q.get("order_id"):
                items = [m for m in items if m["order_id"] == oid]
            if mtype := q.get("message_type"):
                items = [m for m in items if mtype in m["message_type"]]
            return _paged_response(items, request)

        # -- Webhooks -------------------------------------------------------------------
        @app.get("/v1/webhooks")
        async def list_webhooks(request: Request) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "manage webhooks")
            return _paged_response(ctx.store["webhooks"].values(), request)

        @app.post("/v1/webhooks", status_code=201)
        async def create_webhook(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "manage webhooks")
            url = body.get("url")
            if not isinstance(url, str):
                raise lis_error(400, "INVALID_URL", "A valid http(s) webhook URL is required.")
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise lis_error(400, "INVALID_URL", "Webhook URL must use http or https with a hostname.")

            events = body.get("events") or list(VALID_WEBHOOK_EVENTS)
            if not isinstance(events, list) or not events:
                raise lis_error(400, "INVALID_EVENTS", "events must be a non-empty list.")
            invalid = [e for e in events if e != "*" and e not in VALID_WEBHOOK_EVENTS]
            if invalid:
                raise lis_error(
                    400,
                    "INVALID_EVENTS",
                    f"Unsupported webhook event(s): {', '.join(str(e) for e in invalid)}.",
                )

            secret = str(body.get("secret") or ctx.ids.prefixed("whsec", 24))
            sub: Record = {
                "id": ctx.ids.prefixed("wh", 16),
                "url": url,
                "events": list(events),
                "secret": secret,
                "active": bool(body.get("active", True)),
                "created_at": isoformat_z(ctx.clock.now()),
            }
            return ctx.store["webhooks"].put(sub)

        @app.delete("/v1/webhooks/{webhook_id}", status_code=204)
        async def delete_webhook(request: Request, webhook_id: str) -> Response:
            principal = authenticate(request, ctx)
            require_lab_access(principal, "manage webhooks")
            if ctx.store["webhooks"].delete(webhook_id) is None:
                raise lis_error(404, "WEBHOOK_NOT_FOUND", f"Webhook '{webhook_id}' not found.")
            return Response(status_code=204)


PROVIDER = ClinicalLIS()


# -- Control-plane actions (/_emulator/actions/<name>) ---------------------------------


@PROVIDER.action("receive_specimen")
async def action_receive_specimen(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate accessioning / receiving a specimen in the laboratory."""
    sid = _resolve_specimen_id(ctx, payload)
    return await receive_specimen(
        ctx,
        sid,
        condition=str(payload.get("condition", "acceptable")),
        volume_ml=payload.get("volume_ml"),
        storage_location=payload.get("storage_location"),
        collected_at=payload.get("collected_at"),
        actor=str(payload.get("actor", "lab-accessioner")),
        notes=str(payload.get("notes", "")),
    )


@PROVIDER.action("reject_specimen")
async def action_reject_specimen(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate rejecting a specimen (hemolyzed, lipemic, qns, clotted)."""
    sid = _resolve_specimen_id(ctx, payload)
    return await reject_specimen(
        ctx,
        sid,
        condition=str(payload.get("condition", "hemolyzed")),
        reason=str(payload.get("reason", "Specimen rejected during accessioning")),
        actor=str(payload.get("actor", "lab-accessioner")),
    )


@PROVIDER.action("post_instrument_result")
async def action_post_instrument_result(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate an analyzer posting preliminary analyte results for an order."""
    order_id = str(payload.get("order_id") or "")
    if not order_id:
        raise lis_error(400, "ORDER_REQUIRED", "order_id is required.")
    items = payload.get("results")
    if not isinstance(items, list):
        if "test_code" in payload and "value" in payload:
            items = [{"test_code": payload["test_code"], "value": payload["value"]}]
        else:
            raise lis_error(400, "RESULTS_REQUIRED", "Provide 'results' list or 'test_code' and 'value'.")
    saved, alerts = await enter_results(
        ctx,
        order_id,
        items,
        actor=str(payload.get("actor", "analyzer")),
        instrument_id=payload.get("instrument_id"),
    )
    return {"order_id": order_id, "results": saved, "critical_alerts": alerts}


@PROVIDER.action("verify_results")
async def action_verify_results(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate pathologist/technologist verification and final release of order results."""
    order_id = str(payload.get("order_id") or "")
    if not order_id:
        raise lis_error(400, "ORDER_REQUIRED", "order_id is required.")
    order, results = await verify_order(
        ctx,
        order_id,
        verifier_id=str(payload.get("verifier_id", "p035")),
        comments=str(payload.get("comments", "")),
    )
    return {"order": order, "results": results}


@PROVIDER.action("trigger_critical_value")
async def action_trigger_critical_value(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate a panic/critical analyte result crossing critical thresholds and emitting an alert."""
    order_id = str(payload.get("order_id") or "")
    if not order_id:
        raise lis_error(400, "ORDER_REQUIRED", "order_id is required.")
    test_ref = str(payload.get("test_code", "2823-3"))
    test_def = resolve_test(test_ref)
    if test_def is None:
        raise lis_error(400, "UNKNOWN_TEST", f"Unknown test '{test_ref}'.")

    if "value" in payload and payload["value"] is not None:
        val: Any = payload["value"]
    elif test_def.get("crit_high") is not None:
        val = round(float(test_def["crit_high"]) * 1.15, 3)
    elif test_def.get("crit_low") is not None:
        val = round(float(test_def["crit_low"]) * 0.85, 3)
    else:
        val = "Positive - Staphylococcus aureus"

    saved, alerts = await enter_results(
        ctx,
        order_id,
        [{"test_code": test_def["code"], "value": val}],
        actor=str(payload.get("actor", "analyzer")),
        instrument_id=payload.get("instrument_id"),
    )
    return {"order_id": order_id, "results": saved, "critical_alerts": alerts}
