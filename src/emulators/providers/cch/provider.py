"""CCH Axcess Tax FastAPI provider and REST routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import Body, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from emulators.core.provider import Provider, ProviderContext
from emulators.providers.cch.auth import (
    Actor,
    can_view_client,
    can_view_return,
    cch_error,
    require_actor,
    require_can_edit,
    require_can_review,
    require_can_view,
    resolve_world_person,
)
from emulators.providers.cch.data import (
    AUDIT_COLL,
    CLIENTS_COLL,
    NOTES_COLL,
    RETURNS_COLL,
    add_note,
    append_audit,
    create_return_record,
    return_list_item,
    seed_world,
)
from emulators.providers.cch.tax_engine import (
    VALID_FORM_TYPES,
    WORKSHEET_BY_ID,
    WORKSHEET_TREE,
    compute_summary,
    evaluate_diagnostics,
    recompute_return,
    validate_worksheet_patch,
)
from emulators.providers.cch.ui import render_desktop_ui

HOSTS = ("cch.emulators.local",)

CSP_HEADERS = {
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; "
        "style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; "
        "connect-src 'self'; "
        "img-src 'self' data:; "
        "base-uri 'self'; "
        "form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
}


def _get_return_or_404(ctx: ProviderContext, return_id: str) -> dict[str, Any]:
    record = ctx.store.collection(RETURNS_COLL).get(return_id)
    if record is None:
        raise cch_error(404, "NotFound", f"Tax return '{return_id}' was not found.")
    return record


def _check_version(record: dict[str, Any], expected: Any) -> None:
    if expected is None:
        return
    if not isinstance(expected, int) or isinstance(expected, bool) or expected != record["version"]:
        raise cch_error(
            409,
            "Conflict",
            f"Version mismatch for return '{record['id']}'. Expected {record['version']}, got {expected!r}.",
        )


def _parse_if_match(request: Request) -> int | str | None:
    raw = request.headers.get("if-match")
    if raw is None:
        return None
    cleaned = raw.strip()
    if cleaned == "*":
        return None
    if not cleaned:
        return raw
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:].strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1].strip()
    try:
        return int(cleaned)
    except ValueError:
        return raw


def _check_request_version(
    request: Request,
    record: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> None:
    if payload is not None and "version" in payload:
        _check_version(record, payload.get("version"))
    if_match = _parse_if_match(request)
    if if_match is not None:
        _check_version(record, if_match)


def _require_editable_status(record: dict[str, Any]) -> None:
    if record["status"] == "Ready for Filing":
        raise cch_error(
            409,
            "ReturnLocked",
            f"Return '{record['id']}' is marked Ready for Filing (simulated) and locked. Reopen before editing.",
        )


def _check_sod(actor: Actor, record: dict[str, Any]) -> None:
    if not actor.is_service and actor.id == record.get("preparer_id"):
        raise cch_error(
            422,
            "SegregationOfDutiesViolation",
            "Preparer cannot independently approve or mark ready their own return.",
        )


class CchProvider(Provider):
    name = "cch"
    title = "CCH Axcess Tax"
    hosts = HOSTS
    default_port = 44171
    description = (
        "Simulated CCH Axcess Tax return manager and worksheet tree editor for client entities, "
        "income/deductions entry, live diagnostics, review, and ready validation. No actual filing."
    )
    credentials = {
        "admin_user": "p001",
        "partner_user": "p012",
        "manager_user": "p013",
        "preparer_user": "p014",
        "unauthorized_user": "p007",
        "token_endpoint": "/_emulator/tokens",
    }

    def __init__(self) -> None:
        super().__init__()
        self.action("mint_token")(mint_token)
        self.action("recalculate_all")(recalculate_all)

    def seed(self, ctx: ProviderContext) -> None:
        seed_world(ctx)

    def error_body(self, status: int, code: str, message: str) -> Any:
        return {"error": {"code": code, "message": message}}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        # -- Offline dense desktop workbench ------------------------------------------
        @app.get("/ui", include_in_schema=False)
        async def ui_index() -> Response:
            return HTMLResponse(render_desktop_ui(), headers=CSP_HEADERS)

        @app.get("/ui/", include_in_schema=False)
        async def ui_slash() -> Response:
            # Keep browser address at .../ui so relative fetch('./...') always targets provider root.
            return RedirectResponse(url="../ui", status_code=307)

        # -- Identity & schema --------------------------------------------------------
        @app.get("/api/v1/me")
        async def get_me(request: Request) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            return {
                "user": actor.to_wire(),
                "simulated": True,
                "filing_enabled": False,
                "product": "CCH Axcess Tax (Simulated)",
            }

        @app.get("/api/v1/schema/worksheets")
        async def get_worksheet_schema(request: Request) -> dict[str, Any]:
            require_actor(ctx, request)
            return {
                "worksheets": WORKSHEET_TREE,
                "form_types": list(VALID_FORM_TYPES),
                "simulated": True,
                "filing_enabled": False,
            }

        # -- Clients ------------------------------------------------------------------
        @app.get("/api/v1/clients")
        async def list_clients(request: Request) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                all_returns = ctx.store.collection(RETURNS_COLL).values()
                items = [
                    c
                    for c in ctx.store.collection(CLIENTS_COLL).values()
                    if can_view_client(actor, c["id"], all_returns)
                ]
            return {"items": items, "count": len(items), "simulated": True}

        @app.get("/api/v1/clients/{client_id}")
        async def get_client(request: Request, client_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                client = ctx.store.collection(CLIENTS_COLL).get(client_id)
                if client is None:
                    raise cch_error(404, "NotFound", f"Client '{client_id}' was not found.")
                all_returns = ctx.store.collection(RETURNS_COLL).values()
                if not can_view_client(actor, client_id, all_returns):
                    raise cch_error(
                        403, "Forbidden", f"User '{actor.id}' cannot access client '{client_id}'."
                    )
            return client

        # -- Returns CRUD & listing ---------------------------------------------------
        @app.get("/api/v1/returns")
        async def list_returns(
            request: Request,
            tax_year: int | None = None,
            form_type: str | None = None,
            status: str | None = None,
            client_id: str | None = None,
            search: str | None = None,
            only_errors: bool = False,
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            needle = (search or "").strip().lower()
            rows: list[dict[str, Any]] = []
            with ctx.store.lock:
                for rec in ctx.store.collection(RETURNS_COLL).values():
                    if not can_view_return(actor, rec):
                        continue
                    if tax_year is not None and rec["tax_year"] != tax_year:
                        continue
                    if form_type and rec["form_type"] != form_type:
                        continue
                    if status and rec["status"] != status:
                        continue
                    if client_id and rec["client_id"] != client_id:
                        continue
                    if only_errors and rec["diagnostic_counts"]["severe"] == 0:
                        continue
                    if needle:
                        hay = " ".join(
                            (
                                rec["id"],
                                rec["client_name"],
                                rec["legal_name"],
                                rec["form_type"],
                                rec["preparer_name"],
                                rec["reviewer_name"],
                            )
                        ).lower()
                        if needle not in hay:
                            continue
                    rows.append(return_list_item(rec))
            rows.sort(key=lambda r: (-r["tax_year"], r["client_id"]))
            return {
                "items": rows,
                "count": len(rows),
                "simulated": True,
                "filing_enabled": False,
            }

        @app.post("/api/v1/returns", status_code=201)
        async def create_return(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            if not actor.can_create_return:
                raise cch_error(403, "Forbidden", f"Role '{actor.role}' cannot create tax returns.")
            client_id = str(payload.get("client_id") or "").strip()
            if not client_id:
                raise cch_error(400, "BadRequest", f"Unknown client_id '{client_id}'.")
            raw_year = payload.get("tax_year", 2026)
            if isinstance(raw_year, bool) or not isinstance(raw_year, int) or not (2000 <= raw_year <= 2035):
                raise cch_error(400, "BadRequest", "tax_year must be an integer between 2000 and 2035.")
            form_type = payload.get("form_type")
            if form_type is not None and form_type not in VALID_FORM_TYPES:
                raise cch_error(
                    400,
                    "BadRequest",
                    f"form_type must be one of: {', '.join(VALID_FORM_TYPES)}.",
                )
            with ctx.store.lock:
                all_returns = ctx.store.collection(RETURNS_COLL).values()
                if not can_view_client(actor, client_id, all_returns):
                    raise cch_error(
                        403,
                        "Forbidden",
                        f"User '{actor.id}' cannot create returns for client '{client_id}'.",
                    )
                if ctx.store.collection(CLIENTS_COLL).get(client_id) is None:
                    raise cch_error(400, "BadRequest", f"Unknown client_id '{client_id}'.")
                try:
                    record = create_return_record(ctx, actor, client_id, raw_year, form_type)
                except ValueError as exc:
                    raise cch_error(409, "Conflict", str(exc)) from exc
            return {**record, "worksheet_schema": WORKSHEET_TREE}

        @app.get("/api/v1/returns/{return_id}")
        async def get_return(request: Request, return_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_view(actor, record)
                return {**record, "worksheet_schema": WORKSHEET_TREE}

        # -- Worksheet tree updates ---------------------------------------------------
        @app.get("/api/v1/returns/{return_id}/worksheets/{worksheet_id}")
        async def get_worksheet(request: Request, return_id: str, worksheet_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_view(actor, record)
                spec = WORKSHEET_BY_ID.get(worksheet_id)
                if spec is None:
                    raise cch_error(404, "NotFound", f"Worksheet '{worksheet_id}' was not found.")
                return {
                    "return_id": return_id,
                    "worksheet": spec,
                    "values": record["worksheets"].get(worksheet_id, {}),
                    "summary": record["summary"],
                    "version": record["version"],
                    "status": record["status"],
                    "simulated": True,
                }

        @app.put("/api/v1/returns/{return_id}/worksheets/{worksheet_id}")
        @app.patch("/api/v1/returns/{return_id}/worksheets/{worksheet_id}")
        async def update_worksheet(
            request: Request,
            return_id: str,
            worksheet_id: str,
            payload: dict[str, Any] = Body(...),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_edit(actor, record)
                if worksheet_id not in WORKSHEET_BY_ID:
                    raise cch_error(404, "NotFound", f"Worksheet '{worksheet_id}' was not found.")
                _require_editable_status(record)
                _check_request_version(request, record, payload)
                if "values" in payload and not isinstance(payload["values"], dict):
                    raise cch_error(400, "BadRequest", "Request body 'values' must be an object.")
                raw_fields = payload.get("values", payload)
                patch_input = {k: v for k, v in raw_fields.items() if k != "version"}
                if not patch_input:
                    raise cch_error(400, "BadRequest", "At least one worksheet field must be provided.")
                try:
                    cleaned = validate_worksheet_patch(worksheet_id, patch_input)
                except ValueError as exc:
                    raise cch_error(422, "ValidationError", str(exc)) from exc
                ws = record["worksheets"].setdefault(worksheet_id, {})
                changed_keys = sorted(k for k, v in cleaned.items() if ws.get(k) != v)
                ws.update(cleaned)
                if worksheet_id == "general.basic_info":
                    if cleaned.get("legal_name"):
                        record["legal_name"] = cleaned["legal_name"]
                    if "form_type" in cleaned:
                        record["form_type"] = cleaned["form_type"]
                record["version"] += 1
                record["updated_at"] = ctx.clock.now().isoformat()
                record["updated_by"] = actor.id
                recompute_return(record)
                append_audit(
                    ctx,
                    return_id,
                    actor.id,
                    actor.display_name,
                    "worksheet_updated",
                    f"Updated {worksheet_id} ({', '.join(changed_keys) or 'no value change'}).",
                    worksheet_id=worksheet_id,
                )
                return {
                    "return_id": return_id,
                    "worksheet_id": worksheet_id,
                    "values": record["worksheets"][worksheet_id],
                    "version": record["version"],
                    "status": record["status"],
                    "form_type": record["form_type"],
                    "summary": record["summary"],
                    "diagnostics": record["diagnostics"],
                    "diagnostic_counts": record["diagnostic_counts"],
                    "updated_at": record["updated_at"],
                    "simulated": True,
                    "filing_enabled": False,
                }

        # -- Calculation & diagnostics ------------------------------------------------
        @app.post("/api/v1/returns/{return_id}/calculate")
        async def calculate_return(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(default={}),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_edit(actor, record)
                _require_editable_status(record)
                _check_request_version(request, record, payload)
                recompute_return(record)
                append_audit(
                    ctx,
                    return_id,
                    actor.id,
                    actor.display_name,
                    "calculated",
                    (
                        f"Recalculated simulated tax (${record['summary']['total_simulated_tax']:,.2f}); "
                        f"{record['diagnostic_counts']['severe']} severe, "
                        f"{record['diagnostic_counts']['warning']} warning."
                    ),
                )
                return {
                    "return_id": return_id,
                    "version": record["version"],
                    "status": record["status"],
                    "summary": record["summary"],
                    "diagnostics": record["diagnostics"],
                    "diagnostic_counts": record["diagnostic_counts"],
                    "simulated": True,
                    "filing_enabled": False,
                }

        @app.get("/api/v1/returns/{return_id}/diagnostics")
        async def get_diagnostics(request: Request, return_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_view(actor, record)
                return {
                    "return_id": return_id,
                    "version": record["version"],
                    "status": record["status"],
                    "diagnostics": record["diagnostics"],
                    "diagnostic_counts": record["diagnostic_counts"],
                    "ready_eligible": record["diagnostic_counts"]["severe"] == 0,
                    "simulated": True,
                    "filing_enabled": False,
                }

        # -- Workflow: submit review, review, mark ready, reopen ----------------------
        @app.post("/api/v1/returns/{return_id}/submit-review")
        async def submit_for_review(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(default={}),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_edit(actor, record)
                _require_editable_status(record)
                _check_request_version(request, record, payload)
                recompute_return(record)
                now_iso = ctx.clock.now().isoformat()
                record["status"] = "In Review"
                record["submitted_for_review_by"] = actor.id
                record["submitted_for_review_at"] = now_iso
                record["version"] += 1
                record["updated_at"] = now_iso
                record["updated_by"] = actor.id
                note = str(payload.get("notes") or "").strip()
                if note:
                    record["worksheets"]["review.signoff"]["preparer_notes"] = note[:2000]
                    recompute_return(record)
                append_audit(
                    ctx,
                    return_id,
                    actor.id,
                    actor.display_name,
                    "submitted_for_review",
                    "Submitted return for manager/partner review.",
                )
            return record

        @app.post("/api/v1/returns/{return_id}/review")
        async def review_return(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(...),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            decision = str(payload.get("decision") or "").strip().lower()
            notes = str(payload.get("notes") or "").strip()[:2000]
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_review(actor, record)
                if decision not in ("approve", "request_changes"):
                    raise cch_error(
                        400,
                        "BadRequest",
                        "decision must be 'approve' or 'request_changes'.",
                    )
                _check_request_version(request, record, payload)
                if record["status"] == "Ready for Filing":
                    raise cch_error(
                        409,
                        "ReturnLocked",
                        "Return is already marked Ready for Filing. Reopen before reviewing again.",
                    )
                if decision == "approve":
                    _check_sod(actor, record)
                    summary = compute_summary(record)
                    diagnostics = evaluate_diagnostics(record, summary)
                    severe = [d for d in diagnostics if d["severity"] == "severe"]
                    if severe:
                        raise cch_error(
                            422,
                            "SevereDiagnosticsBlocking",
                            f"Cannot approve return: {len(severe)} severe diagnostic(s) must be resolved.",
                            details=severe,
                        )
                now_iso = ctx.clock.now().isoformat()
                if notes:
                    record["worksheets"]["review.signoff"]["reviewer_notes"] = notes
                record["reviewed_by"] = actor.id
                record["reviewed_at"] = now_iso
                record["status"] = "In Review" if decision == "approve" else "In Progress"
                record["version"] += 1
                record["updated_at"] = now_iso
                record["updated_by"] = actor.id
                recompute_return(record)
                append_audit(
                    ctx,
                    return_id,
                    actor.id,
                    actor.display_name,
                    f"review_{decision}",
                    notes or f"Reviewer recorded decision: {decision}.",
                    worksheet_id="review.signoff",
                )
            return record

        @app.post("/api/v1/returns/{return_id}/mark-ready")
        async def mark_ready(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(default={}),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_review(actor, record)
                _check_request_version(request, record, payload)
                if record["status"] == "Ready for Filing":
                    raise cch_error(
                        409,
                        "AlreadyReady",
                        f"Return '{return_id}' is already marked Ready for Filing (simulated).",
                    )
                _check_sod(actor, record)
                summary = compute_summary(record)
                diagnostics = evaluate_diagnostics(record, summary)
                severe = [d for d in diagnostics if d["severity"] == "severe"]
                if severe:
                    raise cch_error(
                        422,
                        "SevereDiagnosticsBlocking",
                        f"Cannot mark return ready: {len(severe)} severe diagnostic(s) must be resolved.",
                        details=severe,
                    )
                notes = str(payload.get("notes") or "").strip()[:2000]
                if notes:
                    record["worksheets"]["review.signoff"]["reviewer_notes"] = notes
                now_iso = ctx.clock.now().isoformat()
                record["status"] = "Ready for Filing"
                record["reviewed_by"] = actor.id
                record["reviewed_at"] = now_iso
                record["marked_ready_by"] = actor.id
                record["marked_ready_at"] = now_iso
                record["filing_mode"] = "simulated_only"
                record["actual_filing_performed"] = False
                record["version"] += 1
                record["updated_at"] = now_iso
                record["updated_by"] = actor.id
                recompute_return(record)
                append_audit(
                    ctx,
                    return_id,
                    actor.id,
                    actor.display_name,
                    "marked_ready",
                    "Marked Ready for Filing (simulated only; no actual e-file submitted).",
                )
            return record

        @app.post("/api/v1/returns/{return_id}/reopen")
        async def reopen_return(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(default={}),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_review(actor, record)
                _check_request_version(request, record, payload)
                if record["status"] == "In Progress":
                    raise cch_error(409, "AlreadyOpen", f"Return '{return_id}' is already In Progress.")
                now_iso = ctx.clock.now().isoformat()
                record["status"] = "In Progress"
                record["marked_ready_by"] = None
                record["marked_ready_at"] = None
                record["version"] += 1
                record["updated_at"] = now_iso
                record["updated_by"] = actor.id
                reason = str(payload.get("reason") or "Reopened for further edits.").strip()[:500]
                append_audit(
                    ctx,
                    return_id,
                    actor.id,
                    actor.display_name,
                    "reopened",
                    reason,
                )
            return record

        @app.post("/api/v1/returns/{return_id}/efile")
        async def block_efile(request: Request, return_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_view(actor, record)
            raise cch_error(
                422,
                "SimulationOnly",
                "Actual e-filing is disabled in this emulator. Mark Ready only validates simulated readiness.",
            )

        # -- Notes & audit trail ------------------------------------------------------
        @app.get("/api/v1/returns/{return_id}/notes")
        async def list_notes(request: Request, return_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_view(actor, record)
                items = [n for n in ctx.store.collection(NOTES_COLL).values() if n["return_id"] == return_id]
            items.sort(key=lambda n: n["created_at"], reverse=True)
            return {"items": items, "count": len(items)}

        @app.post("/api/v1/returns/{return_id}/notes", status_code=201)
        async def create_note(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(...),
        ) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_edit(actor, record)
                _check_request_version(request, record, payload)
                try:
                    note = add_note(
                        ctx,
                        return_id,
                        actor,
                        str(payload.get("text") or ""),
                        str(payload["worksheet_id"]) if payload.get("worksheet_id") else None,
                    )
                except ValueError as exc:
                    raise cch_error(422, "ValidationError", str(exc)) from exc
            return note

        @app.get("/api/v1/returns/{return_id}/audit")
        async def list_audit(request: Request, return_id: str) -> dict[str, Any]:
            actor = require_actor(ctx, request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                require_can_view(actor, record)
                items = [e for e in ctx.store.collection(AUDIT_COLL).values() if e["return_id"] == return_id]
            items.sort(key=lambda e: e["id"], reverse=True)
            return {"items": items, "count": len(items)}


def mint_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Bearer token for a Halcyon employee id/email or an app-only service principal."""
    raw_expires = payload.get("expires_in", 3600)
    if isinstance(raw_expires, bool) or not isinstance(raw_expires, int) or raw_expires <= 0:
        raise cch_error(400, "BadRequest", "expires_in must be a positive integer.")
    if payload.get("app_only") and not payload.get("user"):
        grant = ctx.tokens.issue_access(
            client_id=str(payload.get("client_id") or "cch-desktop-ui"),
            user_id=None,
            scopes=list(payload.get("scopes") or ["tax.read", "tax.write", "tax.review"]),
            ttl=timedelta(seconds=raw_expires),
            app_only=True,
            prefix="cch_svc_",
        )
        return {
            "access_token": grant.token,
            "token_type": "Bearer",
            "expires_in": raw_expires,
            "role": "service",
        }
    user_ref = str(payload.get("user") or "").strip()
    if not user_ref:
        raise cch_error(400, "BadRequest", "Provide 'user' (employee id or email) or 'app_only': true.")
    person = resolve_world_person(ctx, user_ref)
    if person is None or not person.active:
        raise cch_error(400, "InvalidUser", f"Unknown or inactive employee '{user_ref}'.")
    grant = ctx.tokens.issue_access(
        client_id=str(payload.get("client_id") or "cch-desktop-ui"),
        user_id=person.id,
        scopes=list(payload.get("scopes") or ["tax.read", "tax.write"]),
        ttl=timedelta(seconds=raw_expires),
        app_only=False,
        prefix="cch_at_",
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": raw_expires,
        "user": {"id": person.id, "email": person.email, "display_name": person.display_name},
    }


def recalculate_all(ctx: ProviderContext, _payload: dict[str, Any]) -> dict[str, Any]:
    """Recompute simulated totals and diagnostics for every return in the store."""
    count = 0
    with ctx.store.lock:
        for record in ctx.store.collection(RETURNS_COLL).values():
            recompute_return(record)
            count += 1
    return {"recalculated": count, "simulated": True, "filing_enabled": False}


PROVIDER = CchProvider()

__all__ = ["PROVIDER", "CchProvider"]
