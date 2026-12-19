"""Drake Tax Individual 1040 desktop emulator provider, API routes, and actions."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from emulators.core.provider import Provider, ProviderContext, external_base
from emulators.providers.drake import calculator as calc
from emulators.providers.drake import common as c
from emulators.providers.drake.seed import seed_drake

_UI_PATH = Path(__file__).with_name("ui.html")
_BOOTSTRAP_MARKER = "__DRAKE_BOOTSTRAP_JSON__"


def _serialize_summary(record: dict[str, Any], base_url: str) -> dict[str, Any]:
    demo = (record.get("screens") or {}).get("1") or {}
    calculation = record.get("calculation") or {}
    lines = calculation.get("lines") or {}
    diags = record.get("diagnostics") or []
    error_count = sum(1 for d in diags if d.get("severity") == "error")
    warning_count = sum(1 for d in diags if d.get("severity") == "warning")
    ssn = str(demo.get("ssn") or "")
    ssn_last4 = ssn[-4:] if len(ssn) >= 4 else ""
    filing_status = c.normalize_filing_status(demo.get("filing_status")) or "single"
    return {
        "id": record["id"],
        "tax_year": record["tax_year"],
        "return_type": record["return_type"],
        "taxpayer_name": f"{demo.get('first_name', '')} {demo.get('last_name', '')}".strip(),
        "ssn_last4": ssn_last4,
        "filing_status": filing_status,
        "filing_status_code": c.FILING_STATUSES[filing_status]["code"],
        "filing_status_label": c.FILING_STATUSES[filing_status]["label"],
        "assigned_preparer_id": record.get("assigned_preparer_id"),
        "assigned_preparer_name": record.get("assigned_preparer_name"),
        "reviewer_id": record.get("reviewer_id"),
        "reviewer_name": record.get("reviewer_name"),
        "status": record["status"],
        "dirty": bool(record.get("dirty")),
        "version": record["version"],
        "w2_count": len((record.get("screens") or {}).get("W2") or []),
        "agi": lines.get("line_11_agi", "0.00"),
        "total_tax": lines.get("line_24_total_tax", "0.00"),
        "refund": lines.get("line_34_refund", "0.00"),
        "amount_owed": lines.get("line_37_amount_owed", "0.00"),
        "error_count": error_count,
        "warning_count": warning_count,
        "review_ready": bool((record.get("review") or {}).get("ready")),
        "updated_at": record.get("updated_at"),
        "calculated_at": record.get("calculated_at"),
        "self_url": f"{base_url}/api/v1/returns/{record['id']}",
    }


def _serialize_detail(record: dict[str, Any], base_url: str) -> dict[str, Any]:
    out = copy.deepcopy(record)
    rid = record["id"]
    out["summary"] = _serialize_summary(record, base_url)
    out["diagnostics_summary"] = calc.diagnostics_summary(record)
    out["links"] = {
        "self": f"{base_url}/api/v1/returns/{rid}",
        "calculate": f"{base_url}/api/v1/returns/{rid}/calculate",
        "diagnostics": f"{base_url}/api/v1/returns/{rid}/diagnostics",
        "review_ready": f"{base_url}/api/v1/returns/{rid}/review-ready",
        "reopen": f"{base_url}/api/v1/returns/{rid}/reopen",
        "w2": f"{base_url}/api/v1/returns/{rid}/w2",
    }
    return out


def _get_return_or_404(ctx: ProviderContext, return_id: str) -> dict[str, Any]:
    record = ctx.store.collection("returns").get(return_id)
    if record is None:
        raise c.drake_error(404, "not_found", f"Return '{return_id}' was not found.")
    return record


def _check_not_locked(record: dict[str, Any]) -> None:
    if record.get("status") == "review_ready":
        raise c.drake_error(
            409,
            "return_locked",
            f"Return '{record['id']}' is marked Review Ready. Reopen it before editing.",
        )


def _check_version(record: dict[str, Any], payload: Any, request: Request) -> None:
    current = str(record["version"])
    if isinstance(payload, dict) and payload.get("expected_version") is not None:
        expected_body = payload.get("expected_version")
        if str(expected_body) != current:
            raise c.drake_error(
                409,
                "version_conflict",
                f"Return '{record['id']}' is at version {record['version']}, not {expected_body}.",
            )
    if "if-match" in request.headers:
        raw = request.headers["if-match"].strip()
        if raw.startswith("W/"):
            raw = raw[2:].strip()
        expected_hdr = raw.strip('"')
        if expected_hdr != current:
            raise c.drake_error(
                409,
                "version_conflict",
                f"Return '{record['id']}' is at version {record['version']}, not {expected_hdr}.",
            )


async def _optional_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise c.drake_error(422, "validation_error", "Request body must be valid JSON.") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise c.drake_error(422, "validation_error", "Request body must be a JSON object.")
    return data


def _next_return_id(ctx: ProviderContext, tax_year: int) -> str:
    """Allocate a monotonic return ID per tax year without reusing deleted IDs."""
    seqs = ctx.store.meta.setdefault("return_seq_by_year", {})
    key = str(tax_year)
    prefix = f"DRK-{tax_year}-"
    current = int(seqs.get(key, 0))
    returns_coll = ctx.store.collection("returns")
    for existing_id in returns_coll.ids():
        if existing_id.startswith(prefix):
            suffix = existing_id[len(prefix) :]
            if suffix.isdigit():
                current = max(current, int(suffix))
    seq = current + 1
    while f"{prefix}{seq:03d}" in returns_coll:
        seq += 1
    seqs[key] = seq
    return f"{prefix}{seq:03d}"


def _parse_item_id(payload: dict[str, Any], field_label: str) -> str | None:
    if "id" not in payload or payload["id"] is None:
        return None
    raw = payload["id"]
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        raise c.drake_error(422, "validation_error", f"{field_label} id must be a string.")
    cleaned = str(raw).strip()
    return cleaned or None


def _fresh_prefixed_id(ctx: ProviderContext, prefix: str, taken: set[str]) -> str:
    candidate = ctx.ids.prefixed(prefix, 8)
    while candidate in taken:
        candidate = ctx.ids.prefixed(prefix, 8)
    return candidate


def _clean_state(raw: Any, field_name: str) -> str:
    val = str(raw or "").strip().upper()
    if val and not c.STATE_RE.match(val):
        raise c.drake_error(
            422, "validation_error", f"Field '{field_name}' must be a 2-letter US state code."
        )
    return val


def _clean_date(raw: Any, field_name: str) -> str:
    val = str(raw or "").strip()
    if val and not c.DATE_RE.match(val):
        raise c.drake_error(422, "validation_error", f"Field '{field_name}' must use YYYY-MM-DD format.")
    return val


def _validate_screen_1(existing: dict[str, Any], payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise c.drake_error(422, "validation_error", "Screen 1 payload must be a JSON object.")
    merged = copy.deepcopy(existing)
    str_fields = (
        "first_name",
        "middle_initial",
        "last_name",
        "ssn",
        "occupation",
        "spouse_first_name",
        "spouse_last_name",
        "spouse_ssn",
        "street",
        "city",
        "zip_code",
        "email",
        "phone",
        "notes",
    )
    for key in str_fields:
        if key in payload:
            val = payload[key]
            if val is None:
                merged[key] = ""
            elif isinstance(val, (str, int, float)) and not isinstance(val, bool):
                merged[key] = str(val).strip()
            else:
                raise c.drake_error(422, "validation_error", f"Field '{key}' must be a string.")
    if "date_of_birth" in payload:
        merged["date_of_birth"] = _clean_date(payload["date_of_birth"], "date_of_birth")
    if "state" in payload:
        merged["state"] = _clean_state(payload["state"], "state")
    if "filing_status" in payload:
        fs = c.normalize_filing_status(payload["filing_status"])
        if fs is None:
            raise c.drake_error(
                422,
                "validation_error",
                "Invalid filing_status. Use single(1), mfj(2), mfs(3), hoh(4), or qss(5).",
            )
        merged["filing_status"] = fs
    return merged


def _validate_screen_2(ctx: ProviderContext, payload: Any) -> list[dict[str, Any]]:
    raw_items = payload.get("dependents") if isinstance(payload, dict) else payload
    if not isinstance(raw_items, list):
        raise c.drake_error(
            422,
            "validation_error",
            "Screen 2 payload must be a list or an object containing 'dependents'.",
        )
    explicit_ids: list[str | None] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise c.drake_error(422, "validation_error", f"Dependent #{idx} must be an object.")
        dep_id = _parse_item_id(item, f"Dependent #{idx}")
        if dep_id is not None:
            if dep_id in seen_ids:
                raise c.drake_error(
                    409,
                    "duplicate_id",
                    f"Duplicate dependent id '{dep_id}' on Screen 2.",
                )
            seen_ids.add(dep_id)
        explicit_ids.append(dep_id)

    cleaned: list[dict[str, Any]] = []
    for idx, (item, explicit_id) in enumerate(zip(raw_items, explicit_ids, strict=True), start=1):
        raw_months = item.get("months_in_home", 12)
        if isinstance(raw_months, bool):
            raise c.drake_error(422, "validation_error", f"Dependent #{idx} months_in_home must be 0-12.")
        try:
            months = int(raw_months)
        except (TypeError, ValueError) as exc:
            raise c.drake_error(
                422, "validation_error", f"Dependent #{idx} months_in_home must be an integer."
            ) from exc
        if months < 0 or months > 12:
            raise c.drake_error(422, "validation_error", f"Dependent #{idx} months_in_home must be 0-12.")
        dep_id = explicit_id if explicit_id is not None else _fresh_prefixed_id(ctx, "dep", seen_ids)
        seen_ids.add(dep_id)
        dob_field = f"dependents[{idx - 1}].date_of_birth"
        cleaned.append(
            {
                "id": dep_id,
                "first_name": str(item.get("first_name") or "").strip(),
                "last_name": str(item.get("last_name") or "").strip(),
                "ssn": str(item.get("ssn") or "").strip(),
                "relationship": str(item.get("relationship") or "").strip(),
                "date_of_birth": _clean_date(item.get("date_of_birth"), dob_field),
                "months_in_home": months,
                "child_tax_credit_eligible": bool(item.get("child_tax_credit_eligible", True)),
            }
        )
    return cleaned


def _empty_w2(w2_id: str) -> dict[str, Any]:
    return {
        "id": w2_id,
        "employer_ein": "",
        "employer_name": "",
        "employer_street": "",
        "employer_city": "",
        "employer_state": "",
        "employer_zip": "",
        "box1_wages": "0.00",
        "box2_federal_withheld": "0.00",
        "box3_ss_wages": "0.00",
        "box4_ss_tax": "0.00",
        "box5_medicare_wages": "0.00",
        "box6_medicare_tax": "0.00",
        "box12_code": "",
        "box12_amount": "0.00",
        "box15_state": "",
        "box16_state_wages": "0.00",
        "box17_state_tax": "0.00",
    }


def _validate_single_w2(
    ctx: ProviderContext,
    payload: Any,
    *,
    existing: dict[str, Any] | None = None,
    existing_ids: set[str] | None = None,
    resolved_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise c.drake_error(422, "validation_error", "W-2 record must be a JSON object.")
    if existing is not None:
        base = copy.deepcopy(existing)
    else:
        if resolved_id is not None:
            w2_id = resolved_id
        else:
            explicit_id = _parse_item_id(payload, "W-2")
            taken = existing_ids or set()
            if explicit_id is not None and explicit_id in taken:
                raise c.drake_error(409, "duplicate_id", f"Duplicate W-2 id '{explicit_id}'.")
            w2_id = explicit_id if explicit_id is not None else _fresh_prefixed_id(ctx, "w2", taken)
        base = _empty_w2(w2_id)
    for key in (
        "employer_ein",
        "employer_name",
        "employer_street",
        "employer_city",
        "employer_zip",
        "box12_code",
    ):
        if key in payload:
            base[key] = str(payload[key] or "").strip()
    if "employer_state" in payload:
        base["employer_state"] = _clean_state(payload["employer_state"], "employer_state")
    if "box15_state" in payload:
        base["box15_state"] = _clean_state(payload["box15_state"], "box15_state")
    money_fields = (
        "box1_wages",
        "box2_federal_withheld",
        "box3_ss_wages",
        "box4_ss_tax",
        "box5_medicare_wages",
        "box6_medicare_tax",
        "box12_amount",
        "box16_state_wages",
        "box17_state_tax",
    )
    for mkey in money_fields:
        if mkey in payload:
            base[mkey] = c.money_str(c.parse_money(payload[mkey], mkey, allow_negative=False))
    return base


def _validate_screen_w2(ctx: ProviderContext, payload: Any) -> list[dict[str, Any]]:
    raw_items = payload.get("w2s") if isinstance(payload, dict) else payload
    if not isinstance(raw_items, list):
        raise c.drake_error(
            422,
            "validation_error",
            "Screen W2 payload must be a list or an object containing 'w2s'.",
        )
    explicit_ids: list[str | None] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise c.drake_error(422, "validation_error", f"W-2 #{idx} must be a JSON object.")
        w2_id = _parse_item_id(item, f"W-2 #{idx}")
        if w2_id is not None:
            if w2_id in seen_ids:
                raise c.drake_error(409, "duplicate_id", f"Duplicate W-2 id '{w2_id}' on Screen W2.")
            seen_ids.add(w2_id)
        explicit_ids.append(w2_id)

    cleaned: list[dict[str, Any]] = []
    for item, explicit_id in zip(raw_items, explicit_ids, strict=True):
        w2_id = explicit_id if explicit_id is not None else _fresh_prefixed_id(ctx, "w2", seen_ids)
        seen_ids.add(w2_id)
        cleaned.append(_validate_single_w2(ctx, item, resolved_id=w2_id))
    return cleaned


def _validate_screen_12(existing: dict[str, Any], payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise c.drake_error(422, "validation_error", "Screen 12 payload must be a JSON object.")
    merged = copy.deepcopy(existing)
    for key in (
        "taxable_interest",
        "ordinary_dividends",
        "qualified_dividends",
        "federal_tax_withheld",
    ):
        if key in payload:
            merged[key] = c.money_str(c.parse_money(payload[key], key, allow_negative=False))
    return merged


def _validate_screen_20(existing: dict[str, Any], payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise c.drake_error(422, "validation_error", "Screen 20 payload must be a JSON object.")
    merged = copy.deepcopy(existing)
    if "deduction_method" in payload:
        method = str(payload["deduction_method"] or "").strip().lower()
        if method not in ("auto", "standard", "itemized"):
            raise c.drake_error(
                422,
                "validation_error",
                "Field 'deduction_method' must be 'auto', 'standard', or 'itemized'.",
            )
        merged["deduction_method"] = method
    for key in (
        "ira_deduction",
        "hsa_deduction",
        "educator_expenses",
        "state_local_taxes",
        "mortgage_interest",
        "charitable_contributions",
        "medical_deductible",
        "estimated_tax_payments",
    ):
        if key in payload:
            merged[key] = c.money_str(c.parse_money(payload[key], key, allow_negative=False))
    return merged


def _mark_modified(
    ctx: ProviderContext,
    record: dict[str, Any],
    actor: c.Actor,
    action: str,
    summary: str,
) -> None:
    record["dirty"] = True
    record["status"] = "in_progress"
    record["review"]["ready"] = False
    record["version"] = int(record["version"]) + 1
    record["updated_at"] = ctx.clock.now().isoformat()
    # Keep diagnostics live on edits while flagging calculation as stale until recalculated.
    record["diagnostics"] = calc.evaluate_diagnostics(record)
    c.append_audit(ctx, record, actor, action, summary)


def _run_calculate(ctx: ProviderContext, record: dict[str, Any], actor: c.Actor) -> None:
    now_iso = ctx.clock.now().isoformat()
    calculation = calc.compute_calculation(record)
    diagnostics = calc.evaluate_diagnostics(record, calculation)
    record["calculation"] = calculation
    record["diagnostics"] = diagnostics
    record["dirty"] = False
    record["calculated_at"] = now_iso
    record["updated_at"] = now_iso
    if record["status"] != "review_ready":
        record["status"] = "calculated"
    record["version"] = int(record["version"]) + 1
    c.append_audit(
        ctx,
        record,
        actor,
        "return.calculated",
        (
            f"Simulated 1040 calculated: AGI ${calculation['lines']['line_11_agi']}, "
            f"Total Tax ${calculation['lines']['line_24_total_tax']}."
        ),
    )


def mint_drake_token(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Control-plane ``POST /_emulator/tokens`` handler for Drake Tax Bearer tokens."""
    raw_user = payload.get("user")
    app_only = bool(payload.get("app_only", raw_user is None))
    expires_in = int(payload.get("expires_in", 3600))
    scopes = list(payload.get("scopes") or ["drake.read", "drake.write"])
    client_id = str(payload.get("client_id") or c.DEFAULT_CLIENT_ID)

    if app_only and raw_user is None:
        grant = ctx.tokens.issue_access(
            client_id=client_id,
            user_id=None,
            scopes=scopes,
            ttl=timedelta(seconds=expires_in),
            app_only=True,
            prefix="drake_at_",
        )
        return {
            "access_token": grant.token,
            "token_type": "Bearer",
            "expires_in": expires_in,
            "app_only": True,
            "role": "tax_admin",
        }

    person = c.resolve_world_person(ctx, str(raw_user))
    if person is None:
        raise c.drake_error(400, "unknown_user", f"Unknown Halcyon employee '{raw_user}'.")

    actor = c.actor_for_person(ctx, person)
    grant = ctx.tokens.issue_access(
        client_id=client_id,
        user_id=person.id,
        scopes=scopes,
        ttl=timedelta(seconds=expires_in),
        app_only=False,
        prefix="drake_at_",
    )
    return {
        "access_token": grant.token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "user_id": person.id,
        "display_name": person.display_name,
        "email": person.email,
        "role": actor.role,
    }


def _render_ui_html(ctx: ProviderContext) -> str:
    template = _UI_PATH.read_text(encoding="utf-8")
    first_emp = c.first_synthetic_employee(ctx)
    bootstrap = {
        "defaultUser": first_emp.id if first_emp else "",
        "taxYear": c.default_tax_year(ctx),
        "provider": "drake",
    }
    safe_json = json.dumps(bootstrap).replace("</", "<\\/")
    return template.replace(_BOOTSTRAP_MARKER, safe_json, 1)


class Drake(Provider):
    """Local desktop & REST emulator for Drake Tax Individual Form 1040 workflows."""

    name = "drake"
    title = "Drake Tax (Individual 1040)"
    default_port = 44170
    hosts = ("drake.emulators.local",)
    description = (
        "Local Drake Tax style Individual 1040 desktop UI (/ui) and REST API emulator "
        "with numbered screen codes, demographics and Form W-2 entry, deterministic "
        "simulated tax calculation, EF diagnostics, review-ready workflow, and fail-closed "
        "delegated preparer ACLs. Simulated local testing only — no actual filing or tax advice."
    )
    credentials = {
        "bearer_token": c.DEFAULT_TOKEN,
        "header": f"Authorization: Bearer {c.DEFAULT_TOKEN}",
        "env_override": "EMULATORS_DRAKE_TOKEN",
        "ui_path": "/ui",
        "default_auto_open_user": "p001 (first active synthetic employee)",
    }

    def error_body(self, status: int, code: str, message: str) -> dict[str, Any]:
        return c.error_envelope(status, code.lower(), message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        del scope
        if status == 401:
            return {"WWW-Authenticate": "Bearer"}
        return {}

    def seed(self, ctx: ProviderContext) -> None:
        seed_drake(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get("/ui", response_class=HTMLResponse)
        async def ui_shell() -> HTMLResponse:
            return HTMLResponse(
                _render_ui_html(ctx),
                headers={"Cache-Control": "no-store"},
            )

        @app.get("/ui/")
        async def ui_shell_trailing_slash() -> RedirectResponse:
            return RedirectResponse(url="../ui", status_code=307)

        @app.get("/api/v1/session")
        async def get_session(request: Request) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            return {
                "actor": actor.to_dict(),
                "tax_year": c.default_tax_year(ctx),
                "organization": ctx.world.org.name,
                "disclaimer": (
                    "Simulated local Drake Tax emulator — for testing only. "
                    "No actual IRS e-filing or tax advice."
                ),
                "screen_catalog": c.SCREEN_CATALOG,
                "filing_statuses": c.FILING_STATUSES,
                "preparers": c.list_preparer_directory(ctx),
                "base_url": external_base(request),
            }

        @app.get("/api/v1/screens")
        async def list_screens(request: Request) -> dict[str, Any]:
            c.authenticate(request, ctx)
            return {"screens": c.SCREEN_CATALOG}

        @app.get("/api/v1/returns")
        async def list_returns(
            request: Request,
            q: str | None = None,
            status: str | None = None,
            filing_status: str | None = None,
            tax_year: int | None = None,
        ) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            c.require_practice_access(actor)
            base_url = external_base(request)
            needle = (q or "").strip().lower()
            fs_filter = c.normalize_filing_status(filing_status) if filing_status else None

            items: list[dict[str, Any]] = []
            with ctx.store.lock:
                for record in ctx.store.collection("returns"):
                    if not c.can_access_return(actor, record):
                        continue
                    if status and record.get("status") != status:
                        continue
                    if tax_year is not None and int(record.get("tax_year", 0)) != tax_year:
                        continue
                    summary = _serialize_summary(record, base_url)
                    if fs_filter and summary["filing_status"] != fs_filter:
                        continue
                    if needle:
                        haystack = " ".join(
                            [
                                summary["id"],
                                summary["taxpayer_name"],
                                summary["ssn_last4"],
                                summary["status"],
                                str(summary["assigned_preparer_name"] or ""),
                            ]
                        ).lower()
                        if needle not in haystack:
                            continue
                    items.append(summary)

            return {
                "count": len(items),
                "actor": actor.to_dict(),
                "returns": items,
            }

        @app.post("/api/v1/returns", status_code=201)
        async def create_return(
            request: Request,
            payload: dict[str, Any] = Body(...),
        ) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            c.require_practice_access(actor)
            if not isinstance(payload, dict):
                raise c.drake_error(422, "validation_error", "Request body must be a JSON object.")

            raw_year = payload.get("tax_year", c.default_tax_year(ctx))
            try:
                tax_year = int(raw_year)
            except (TypeError, ValueError) as exc:
                raise c.drake_error(422, "validation_error", "tax_year must be an integer.") from exc
            if tax_year < 2000 or tax_year > 2035:
                raise c.drake_error(422, "validation_error", "tax_year must be between 2000 and 2035.")

            first_name = str(payload.get("first_name") or "").strip()
            last_name = str(payload.get("last_name") or "").strip()
            if not first_name or not last_name:
                raise c.drake_error(
                    422,
                    "validation_error",
                    "Both 'first_name' and 'last_name' are required to create a 1040 return.",
                )

            fs = c.normalize_filing_status(payload.get("filing_status", "single"))
            if fs is None:
                raise c.drake_error(
                    422,
                    "validation_error",
                    "Invalid filing_status. Use single(1), mfj(2), mfs(3), hoh(4), or qss(5).",
                )

            ssn = str(payload.get("ssn") or "").strip()
            if not ssn:
                p2 = ctx.ids.digits(2, leading_nonzero=False)
                p4 = ctx.ids.digits(4, leading_nonzero=False)
                ssn = f"900-{p2}-{p4}"

            dob = _clean_date(payload.get("date_of_birth", ""), "date_of_birth")
            state = _clean_state(payload.get("state", "IL"), "state")

            assigned_id = actor.user_id
            assigned_name = actor.display_name
            if actor.is_admin and payload.get("assigned_preparer_id"):
                target = c.resolve_world_person(ctx, str(payload["assigned_preparer_id"]))
                if target is None:
                    raise c.drake_error(
                        422,
                        "validation_error",
                        f"Unknown assigned_preparer_id '{payload['assigned_preparer_id']}'.",
                    )
                assigned_id = target.id
                assigned_name = target.display_name

            with ctx.store.lock:
                return_id = _next_return_id(ctx, tax_year)

                now_iso = ctx.clock.now().isoformat()
                record: dict[str, Any] = {
                    "id": return_id,
                    "tax_year": tax_year,
                    "return_type": "1040",
                    "world_person_id": None,
                    "world_client_id": None,
                    "assigned_preparer_id": assigned_id,
                    "assigned_preparer_name": assigned_name,
                    "reviewer_id": assigned_id,
                    "reviewer_name": assigned_name,
                    "shared_with_ids": [],
                    "status": "in_progress",
                    "dirty": True,
                    "version": 1,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                    "calculated_at": None,
                    "screens": {
                        "1": {
                            "first_name": first_name,
                            "middle_initial": str(payload.get("middle_initial") or "").strip(),
                            "last_name": last_name,
                            "ssn": ssn,
                            "date_of_birth": dob,
                            "occupation": str(payload.get("occupation") or "").strip(),
                            "filing_status": fs,
                            "spouse_first_name": str(payload.get("spouse_first_name") or "").strip(),
                            "spouse_last_name": str(payload.get("spouse_last_name") or "").strip(),
                            "spouse_ssn": str(payload.get("spouse_ssn") or "").strip(),
                            "street": str(payload.get("street") or "").strip(),
                            "city": str(payload.get("city") or "").strip(),
                            "state": state,
                            "zip_code": str(payload.get("zip_code") or "").strip(),
                            "email": str(payload.get("email") or "").strip(),
                            "phone": str(payload.get("phone") or "").strip(),
                            "notes": str(payload.get("notes") or "").strip(),
                        },
                        "2": [],
                        "W2": [],
                        "12": {
                            "taxable_interest": "0.00",
                            "ordinary_dividends": "0.00",
                            "qualified_dividends": "0.00",
                            "federal_tax_withheld": "0.00",
                        },
                        "20": {
                            "deduction_method": "auto",
                            "ira_deduction": "0.00",
                            "hsa_deduction": "0.00",
                            "educator_expenses": "0.00",
                            "state_local_taxes": "0.00",
                            "mortgage_interest": "0.00",
                            "charitable_contributions": "0.00",
                            "medical_deductible": "0.00",
                            "estimated_tax_payments": "0.00",
                        },
                    },
                    "calculation": None,
                    "diagnostics": [],
                    "review": {
                        "ready": False,
                        "marked_by_id": None,
                        "marked_by_name": None,
                        "marked_at": None,
                        "notes": "",
                    },
                    "audit_log": [],
                }
                record["calculation"] = calc.compute_calculation(record)
                record["diagnostics"] = calc.evaluate_diagnostics(record, record["calculation"])
                c.append_audit(
                    ctx,
                    record,
                    actor,
                    "return.created",
                    f"Created simulated {tax_year} Form 1040 for {first_name} {last_name}.",
                )
                ctx.store.collection("returns").put(record)
                detail = _serialize_detail(record, external_base(request))

            return detail

        @app.get("/api/v1/returns/{return_id}")
        async def get_return(request: Request, return_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                return _serialize_detail(record, external_base(request))

        @app.delete("/api/v1/returns/{return_id}", status_code=204)
        async def delete_return(request: Request, return_id: str) -> Response:
            actor = c.authenticate(request, ctx)
            payload = await _optional_json_body(request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                _check_not_locked(record)
                ctx.store.collection("returns").delete(return_id)
            return Response(status_code=204)

        @app.get("/api/v1/returns/{return_id}/screens/{screen_code}")
        async def get_screen(request: Request, return_id: str, screen_code: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            canonical = c.canonical_screen_code(screen_code)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                if canonical is None:
                    raise c.drake_error(404, "unknown_screen", f"Unknown Drake screen code '{screen_code}'.")
                if canonical == "90":
                    data: Any = copy.deepcopy(record.get("calculation"))
                elif canonical == "95":
                    data = calc.diagnostics_summary(record)
                elif canonical == "99":
                    data = {
                        "status": record["status"],
                        "dirty": bool(record["dirty"]),
                        "review": copy.deepcopy(record["review"]),
                        "diagnostics_summary": calc.diagnostics_summary(record),
                        "transmission_enabled": False,
                        "transmission_notice": "Local emulator only — IRS e-file transmission is disabled.",
                    }
                else:
                    data = copy.deepcopy(record["screens"][canonical])
                return {
                    "return_id": record["id"],
                    "screen_code": canonical,
                    "version": record["version"],
                    "status": record["status"],
                    "dirty": bool(record["dirty"]),
                    "data": data,
                }

        @app.put("/api/v1/returns/{return_id}/screens/{screen_code}")
        async def update_screen(
            request: Request,
            return_id: str,
            screen_code: str,
            payload: Any = Body(...),
        ) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            canonical = c.canonical_screen_code(screen_code)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                if canonical is None:
                    raise c.drake_error(404, "unknown_screen", f"Unknown Drake screen code '{screen_code}'.")
                if canonical in ("90", "95", "99"):
                    raise c.drake_error(
                        400,
                        "screen_read_only",
                        f"Screen '{canonical}' is computed/read-only. Use /calculate or /review-ready.",
                    )
                _check_version(record, payload, request)
                _check_not_locked(record)
                if canonical == "1":
                    record["screens"]["1"] = _validate_screen_1(record["screens"]["1"], payload)
                elif canonical == "2":
                    record["screens"]["2"] = _validate_screen_2(ctx, payload)
                elif canonical == "W2":
                    record["screens"]["W2"] = _validate_screen_w2(ctx, payload)
                elif canonical == "12":
                    record["screens"]["12"] = _validate_screen_12(record["screens"]["12"], payload)
                elif canonical == "20":
                    record["screens"]["20"] = _validate_screen_20(record["screens"]["20"], payload)

                _mark_modified(
                    ctx,
                    record,
                    actor,
                    f"screen.{canonical}.saved",
                    f"Saved Screen {canonical} data entry changes.",
                )
                detail = _serialize_detail(record, external_base(request))

            return detail

        @app.get("/api/v1/returns/{return_id}/w2")
        async def list_w2(request: Request, return_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                w2s = copy.deepcopy(record["screens"]["W2"])
                return {"return_id": record["id"], "count": len(w2s), "w2s": w2s}

        @app.post("/api/v1/returns/{return_id}/w2", status_code=201)
        async def add_w2(
            request: Request,
            return_id: str,
            payload: dict[str, Any] = Body(...),
        ) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                _check_not_locked(record)
                existing_ids = {item["id"] for item in record["screens"]["W2"]}
                w2 = _validate_single_w2(ctx, payload, existing_ids=existing_ids)
                record["screens"]["W2"].append(w2)
                _mark_modified(
                    ctx,
                    record,
                    actor,
                    "w2.added",
                    f"Added Form W-2 ({w2['employer_name'] or w2['id']}).",
                )
                w2_out = copy.deepcopy(w2)
                detail = _serialize_detail(record, external_base(request))
            return {"w2": w2_out, "return": detail}

        @app.put("/api/v1/returns/{return_id}/w2/{w2_id}")
        async def update_w2(
            request: Request,
            return_id: str,
            w2_id: str,
            payload: dict[str, Any] = Body(...),
        ) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                _check_not_locked(record)
                w2s = record["screens"]["W2"]
                idx = next((i for i, item in enumerate(w2s) if item["id"] == w2_id), None)
                if idx is None:
                    raise c.drake_error(
                        404, "not_found", f"Form W-2 '{w2_id}' not found on return '{return_id}'."
                    )
                updated = _validate_single_w2(ctx, payload, existing=w2s[idx])
                updated["id"] = w2_id
                w2s[idx] = updated
                _mark_modified(
                    ctx,
                    record,
                    actor,
                    "w2.updated",
                    f"Updated Form W-2 '{w2_id}' ({updated['employer_name']}).",
                )
                w2_out = copy.deepcopy(updated)
                detail = _serialize_detail(record, external_base(request))
            return {"w2": w2_out, "return": detail}

        @app.delete("/api/v1/returns/{return_id}/w2/{w2_id}")
        async def delete_w2(request: Request, return_id: str, w2_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            payload = await _optional_json_body(request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                _check_not_locked(record)
                w2s = record["screens"]["W2"]
                idx = next((i for i, item in enumerate(w2s) if item["id"] == w2_id), None)
                if idx is None:
                    raise c.drake_error(
                        404, "not_found", f"Form W-2 '{w2_id}' not found on return '{return_id}'."
                    )
                removed = w2s.pop(idx)
                _mark_modified(
                    ctx,
                    record,
                    actor,
                    "w2.deleted",
                    f"Removed Form W-2 '{w2_id}' ({removed.get('employer_name', '')}).",
                )
                detail = _serialize_detail(record, external_base(request))
            return {"deleted": w2_id, "return": detail}

        @app.post("/api/v1/returns/{return_id}/calculate")
        async def calculate_return(request: Request, return_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            payload = await _optional_json_body(request)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                _check_not_locked(record)
                _run_calculate(ctx, record, actor)
                detail = _serialize_detail(record, external_base(request))
            return detail

        @app.get("/api/v1/returns/{return_id}/diagnostics")
        async def get_diagnostics(request: Request, return_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                return copy.deepcopy(calc.diagnostics_summary(record))

        @app.post("/api/v1/returns/{return_id}/review-ready")
        async def mark_review_ready(request: Request, return_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            payload = await _optional_json_body(request)
            notes = str(payload.get("notes") or payload.get("reviewer_notes") or "").strip()

            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                if record.get("status") == "review_ready":
                    raise c.drake_error(
                        409,
                        "already_review_ready",
                        f"Return '{record['id']}' is already marked Review Ready.",
                    )
                if record.get("dirty"):
                    raise c.drake_error(
                        422,
                        "calculation_stale",
                        "Return has unsaved or uncalculated edits. Run Calculate before marking Review Ready.",
                    )
                blocking = [d for d in record.get("diagnostics") or [] if d.get("blocking")]
                if blocking:
                    raise c.drake_error(
                        422,
                        "blocking_diagnostics",
                        f"Cannot mark Review Ready: {len(blocking)} blocking diagnostic error(s) remain.",
                        details=blocking,
                    )
                now_iso = ctx.clock.now().isoformat()
                record["status"] = "review_ready"
                record["review"] = {
                    "ready": True,
                    "marked_by_id": actor.user_id or "system",
                    "marked_by_name": actor.display_name,
                    "marked_at": now_iso,
                    "notes": notes,
                }
                record["updated_at"] = now_iso
                record["version"] = int(record["version"]) + 1
                c.append_audit(
                    ctx,
                    record,
                    actor,
                    "return.review_ready",
                    "Marked simulated Form 1040 as Review Ready (local workflow only; no filing).",
                )
                detail = _serialize_detail(record, external_base(request))
            return detail

        @app.post("/api/v1/returns/{return_id}/reopen")
        async def reopen_return(request: Request, return_id: str) -> dict[str, Any]:
            actor = c.authenticate(request, ctx)
            payload = await _optional_json_body(request)
            reason = str(payload.get("reason") or "Reopened for preparer edits.").strip()
            with ctx.store.lock:
                record = _get_return_or_404(ctx, return_id)
                c.require_return_access(actor, record)
                _check_version(record, payload, request)
                if record.get("status") == "in_progress":
                    raise c.drake_error(
                        409,
                        "already_in_progress",
                        f"Return '{record['id']}' is already in progress.",
                    )
                now_iso = ctx.clock.now().isoformat()
                record["status"] = "in_progress"
                record["review"]["ready"] = False
                record["updated_at"] = now_iso
                record["version"] = int(record["version"]) + 1
                c.append_audit(ctx, record, actor, "return.reopened", reason)
                detail = _serialize_detail(record, external_base(request))
            return detail


PROVIDER = Drake()


@PROVIDER.action("mint_token")
def _mint_token_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Drake Tax Bearer access token for a synthetic employee or app-only admin."""
    return mint_drake_token(ctx, payload)


@PROVIDER.action("calculate_return")
def _calculate_return_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Run the simulated Form 1040 calculation and diagnostics for a return."""
    return_id = str(payload.get("return_id") or "")
    if not return_id:
        raise c.drake_error(422, "validation_error", "return_id is required.")
    actor = c.Actor(
        user_id=None,
        display_name="Emulator Control Plane",
        email=None,
        job_title="System",
        department="Tax",
        role="tax_admin",
        app_only=True,
    )
    with ctx.store.lock:
        record = _get_return_or_404(ctx, return_id)
        _check_not_locked(record)
        _run_calculate(ctx, record, actor)
        return copy.deepcopy(record)


@PROVIDER.action("mark_review_ready")
def _mark_review_ready_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Calculate and mark a clean return Review Ready via the control plane."""
    return_id = str(payload.get("return_id") or "")
    if not return_id:
        raise c.drake_error(422, "validation_error", "return_id is required.")
    actor = c.Actor(
        user_id=None,
        display_name="Emulator Control Plane",
        email=None,
        job_title="System",
        department="Tax",
        role="tax_admin",
        app_only=True,
    )
    with ctx.store.lock:
        record = _get_return_or_404(ctx, return_id)
        if record.get("status") == "review_ready":
            raise c.drake_error(
                409,
                "already_review_ready",
                f"Return '{record['id']}' is already marked Review Ready.",
            )
        _run_calculate(ctx, record, actor)
        blocking = [d for d in record.get("diagnostics") or [] if d.get("blocking")]
        if blocking:
            raise c.drake_error(
                422,
                "blocking_diagnostics",
                f"Cannot mark Review Ready: {len(blocking)} blocking diagnostic error(s) remain.",
                details=blocking,
            )
        now_iso = ctx.clock.now().isoformat()
        record["status"] = "review_ready"
        record["review"] = {
            "ready": True,
            "marked_by_id": "system",
            "marked_by_name": "Emulator Control Plane",
            "marked_at": now_iso,
            "notes": str(payload.get("notes") or "Marked review ready via control-plane action."),
        }
        record["updated_at"] = now_iso
        record["version"] = int(record["version"]) + 1
        c.append_audit(ctx, record, actor, "return.review_ready", "Marked Review Ready via action.")
        return copy.deepcopy(record)
