"""Greenhouse Recruiting Harvest API v1, Public Job Board API, and Webhook routes."""

from __future__ import annotations

import base64
import mimetypes
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.greenhouse import auth as gh_auth
from emulators.providers.greenhouse import common as c
from emulators.providers.greenhouse.seed import build_default_stages
from emulators.world.documents import EXTENSION_TO_MIME


async def _json_body(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw.strip():
        if allow_empty:
            return {}
        raise c.gh_error(400, "Request body must be a JSON object.")
    try:
        data = await request.json()
    except ValueError as exc:
        raise c.gh_error(400, "Malformed JSON request body.") from exc
    if not isinstance(data, dict):
        raise c.gh_error(400, "Request body must be a JSON object.")
    return data


def _job_stages(ctx: ProviderContext, job_id: int) -> list[Record]:
    jid = int(job_id)
    stages = [s for s in ctx.store["job_stages"] if int(s["job_id"]) == jid]
    stages.sort(key=lambda s: (int(s.get("priority", 0)), int(s["id"])))
    return stages


def _get_job_or_404(ctx: ProviderContext, job_id: Any) -> Record:
    jid = c.parse_int_id(job_id, field="job_id")
    job = ctx.store["jobs"].get(str(jid))
    if job is None:
        raise c.gh_error(404, f"Job {jid} not found.", field="job_id")
    return job


def _get_candidate_or_404(ctx: ProviderContext, candidate_id: Any) -> Record:
    cid = c.parse_int_id(candidate_id, field="candidate_id")
    cand = ctx.store["candidates"].get(str(cid))
    if cand is None:
        raise c.gh_error(404, f"Candidate {cid} not found.", field="candidate_id")
    return cand


def _get_application_or_404(ctx: ProviderContext, application_id: Any) -> Record:
    aid = c.parse_int_id(application_id, field="application_id")
    app_rec = ctx.store["applications"].get(str(aid))
    if app_rec is None:
        raise c.gh_error(404, f"Application {aid} not found.", field="application_id")
    return app_rec


def _get_interview_or_404(ctx: ProviderContext, interview_id: Any) -> Record:
    iid = c.parse_int_id(interview_id, field="scheduled_interview_id")
    iv = ctx.store["scheduled_interviews"].get(str(iid))
    if iv is None:
        raise c.gh_error(404, f"Scheduled interview {iid} not found.", field="scheduled_interview_id")
    return iv


def _get_scorecard_or_404(ctx: ProviderContext, scorecard_id: Any) -> Record:
    sid = c.parse_int_id(scorecard_id, field="scorecard_id")
    sc = ctx.store["scorecards"].get(str(sid))
    if sc is None:
        raise c.gh_error(404, f"Scorecard {sid} not found.", field="scorecard_id")
    return sc


def _get_offer_or_404(ctx: ProviderContext, offer_id: Any) -> Record:
    oid = c.parse_int_id(offer_id, field="offer_id")
    offer = ctx.store["offers"].get(str(oid))
    if offer is None:
        raise c.gh_error(404, f"Offer {oid} not found.", field="offer_id")
    return offer


def _resolve_hiring_team(ctx: ProviderContext, raw: Any) -> dict[str, list[dict[str, Any]]]:
    team: dict[str, list[dict[str, Any]]] = {
        "hiring_managers": [],
        "recruiters": [],
        "coordinators": [],
        "sourcers": [],
    }
    if not isinstance(raw, dict):
        return team
    for role in ("hiring_managers", "recruiters", "coordinators", "sourcers"):
        entries = raw.get(role) or []
        if not isinstance(entries, list):
            continue
        for entry in entries:
            uid = entry.get("id") if isinstance(entry, dict) else entry
            user = c.resolve_user(ctx, uid)
            if user is None:
                raise c.gh_error(
                    400, f"Unknown user '{uid}' in hiring_team.{role}.", field=f"hiring_team.{role}"
                )
            resp_flag = (
                bool(entry.get("responsible", False))
                if isinstance(entry, dict) and role in ("recruiters", "coordinators")
                else None
            )
            team[role].append(c.user_summary(user, responsible=resp_flag))
    return team


def _normalize_dt_obj(raw: Any, field: str) -> dict[str, str]:
    val = raw.get("date_time") or raw.get("date") if isinstance(raw, dict) else raw
    if not val or not isinstance(val, str):
        raise c.gh_error(
            422, f"'{field}' must be an ISO-8601 timestamp or {{'date_time': ...}}.", field=field
        )
    try:
        dt = parse_instant(val)
    except ValueError as exc:
        raise c.gh_error(422, f"Invalid ISO-8601 timestamp for '{field}'.", field=field) from exc
    return {"date_time": isoformat_z(dt)}


# -- Shared domain mutations (reused by HTTP routes and control-plane actions) -


async def create_application_record(
    ctx: ProviderContext,
    *,
    candidate: Record,
    job: Record,
    actor: Record,
    source_id: Any = None,
    initial_stage_id: Any = None,
    credited_to_id: Any = None,
    answers: list[dict[str, Any]] | None = None,
    custom_fields: dict[str, Any] | None = None,
    request: Request | None = None,
) -> Record:
    now = isoformat_z(ctx.clock.now())
    stages = _job_stages(ctx, int(job["id"]))
    if initial_stage_id is not None:
        sid = c.parse_int_id(initial_stage_id, field="initial_stage_id")
        stage = next((s for s in stages if int(s["id"]) == sid), None)
        if stage is None:
            raise c.gh_error(
                422, f"Stage {sid} does not belong to job {job['id']}.", field="initial_stage_id"
            )
    else:
        stage = stages[0] if stages else None

    src_rec: Record | None = None
    if source_id is not None:
        src_rec = ctx.store["sources"].get(str(c.parse_int_id(source_id, field="source_id")))
        if src_rec is None:
            raise c.gh_error(422, f"Unknown source_id '{source_id}'.", field="source_id")
    else:
        sources = ctx.store["sources"].values()
        src_rec = sources[0] if sources else None

    cred_user = c.resolve_user(ctx, credited_to_id) if credited_to_id is not None else actor
    app_id = c.next_id(ctx, "application", start=40004001)
    addrs = candidate.get("addresses") or []
    loc_addr = addrs[0]["value"] if addrs and isinstance(addrs[0], dict) else ""

    app_rec: Record = {
        "id": app_id,
        "candidate_id": int(candidate["id"]),
        "prospect": False,
        "applied_at": now,
        "rejected_at": None,
        "last_activity_at": now,
        "location": {"address": loc_addr},
        "source": {"id": src_rec["id"], "public_name": src_rec["name"]} if src_rec else None,
        "credited_to": c.user_summary(cred_user) if cred_user else None,
        "rejection_reason": None,
        "rejection_details": None,
        "jobs": [{"id": int(job["id"]), "name": job["name"]}],
        "job_post_id": int(job["id"]),
        "status": "active",
        "current_stage": {"id": stage["id"], "name": stage["name"]} if stage else None,
        "answers": list(answers or []),
        "prospective_office": None,
        "prospective_department": None,
        "attachments": [],
        "custom_fields": dict(custom_fields or {}),
        "keyed_custom_fields": {},
    }
    ctx.store["applications"].put(app_rec)
    if app_id not in candidate.setdefault("application_ids", []):
        candidate["application_ids"].append(app_id)
    candidate["updated_at"] = now
    candidate["last_activity"] = now
    c.append_activity(
        ctx,
        int(candidate["id"]),
        "Application Created",
        f"Applied to {job['name']}.",
        actor,
        created_at=now,
    )
    wire = c.application_wire(request, ctx, app_rec)
    await c.dispatch_webhooks(ctx, "application_updated", {"application": wire})
    return app_rec


async def move_application_record(
    ctx: ProviderContext,
    app_rec: Record,
    *,
    from_stage_id: int | None,
    to_stage_id: int,
    actor: Record,
    request: Request | None = None,
) -> Record:
    if app_rec["status"] != "active":
        raise c.gh_error(
            422,
            f"Cannot move application {app_rec['id']} with status '{app_rec['status']}'.",
            field="status",
        )
    current = app_rec.get("current_stage")
    current_id = int(current["id"]) if isinstance(current, dict) and current.get("id") else None
    if from_stage_id is not None and current_id != int(from_stage_id):
        raise c.gh_error(
            422,
            f"Application is currently in stage {current_id}, not {from_stage_id}.",
            field="from_stage_id",
        )
    job_id = int(app_rec["jobs"][0]["id"]) if app_rec.get("jobs") else 0
    stages = _job_stages(ctx, job_id)
    target = next((s for s in stages if int(s["id"]) == int(to_stage_id)), None)
    if target is None:
        raise c.gh_error(
            422,
            f"Stage {to_stage_id} does not belong to job {job_id}.",
            field="to_stage_id",
        )

    now = isoformat_z(ctx.clock.now())
    prev_name = current["name"] if isinstance(current, dict) else "None"
    app_rec["current_stage"] = {"id": int(target["id"]), "name": target["name"]}
    app_rec["last_activity_at"] = now
    cand = ctx.store["candidates"].get(str(app_rec["candidate_id"]))
    if cand is not None:
        cand["updated_at"] = now
        cand["last_activity"] = now
    c.append_activity(
        ctx,
        int(app_rec["candidate_id"]),
        "Stage Change",
        f"Moved from {prev_name} to {target['name']}.",
        actor,
        created_at=now,
    )
    wire = c.application_wire(request, ctx, app_rec)
    await c.dispatch_webhooks(
        ctx,
        "candidate_stage_change",
        {
            "application": wire,
            "from_stage": current,
            "to_stage": app_rec["current_stage"],
        },
    )
    return app_rec


async def advance_application_record(
    ctx: ProviderContext,
    app_rec: Record,
    *,
    from_stage_id: int | None,
    actor: Record,
    request: Request | None = None,
) -> Record:
    if app_rec["status"] != "active":
        raise c.gh_error(
            422,
            f"Cannot advance application {app_rec['id']} with status '{app_rec['status']}'.",
            field="status",
        )
    current = app_rec.get("current_stage")
    current_id = int(current["id"]) if isinstance(current, dict) and current.get("id") else None
    if from_stage_id is not None and current_id != int(from_stage_id):
        raise c.gh_error(
            422,
            f"Application is currently in stage {current_id}, not {from_stage_id}.",
            field="from_stage_id",
        )
    job_id = int(app_rec["jobs"][0]["id"]) if app_rec.get("jobs") else 0
    stages = _job_stages(ctx, job_id)
    if not stages:
        raise c.gh_error(422, "Job has no configured stages.", field="current_stage")
    cur_idx = next((i for i, s in enumerate(stages) if int(s["id"]) == current_id), -1)
    if cur_idx < 0:
        next_stage = stages[0]
    elif cur_idx + 1 >= len(stages):
        raise c.gh_error(422, "Application is already at the final stage.", field="current_stage")
    else:
        next_stage = stages[cur_idx + 1]
    return await move_application_record(
        ctx,
        app_rec,
        from_stage_id=current_id,
        to_stage_id=int(next_stage["id"]),
        actor=actor,
        request=request,
    )


async def reject_application_record(
    ctx: ProviderContext,
    app_rec: Record,
    *,
    actor: Record,
    rejection_reason_id: Any = None,
    notes: str | None = None,
    request: Request | None = None,
) -> Record:
    if app_rec["status"] == "hired":
        raise c.gh_error(422, "Cannot reject a hired application.", field="status")
    rej_reason: Record | None = None
    if rejection_reason_id is not None:
        rid = c.parse_int_id(rejection_reason_id, field="rejection_reason_id")
        rej_reason = ctx.store["rejection_reasons"].get(str(rid))
        if rej_reason is None:
            raise c.gh_error(422, f"Unknown rejection_reason_id {rid}.", field="rejection_reason_id")

    now = isoformat_z(ctx.clock.now())
    app_rec["status"] = "rejected"
    app_rec["rejected_at"] = now
    app_rec["rejection_reason"] = rej_reason
    app_rec["last_activity_at"] = now

    # Deprecate any unresolved offers on this application
    for offer in ctx.store["offers"]:
        if int(offer["application_id"]) == int(app_rec["id"]) and offer["status"] == "unresolved":
            offer["status"] = "rejected"
            offer["resolved_at"] = now
            offer["updated_at"] = now

    cand = ctx.store["candidates"].get(str(app_rec["candidate_id"]))
    if cand is not None:
        cand["updated_at"] = now
        cand["last_activity"] = now
    reason_label = rej_reason["name"] if rej_reason else "No reason specified"
    c.append_activity(
        ctx,
        int(app_rec["candidate_id"]),
        "Application Rejected",
        f"Rejected application {app_rec['id']} ({reason_label}).",
        actor,
        created_at=now,
    )
    if notes:
        c.append_note(ctx, int(app_rec["candidate_id"]), notes, actor, visibility="public", created_at=now)

    wire = c.application_wire(request, ctx, app_rec)
    await c.dispatch_webhooks(ctx, "application_updated", {"application": wire})
    return app_rec


async def unreject_application_record(
    ctx: ProviderContext,
    app_rec: Record,
    *,
    actor: Record,
    request: Request | None = None,
) -> Record:
    if app_rec["status"] != "rejected":
        raise c.gh_error(422, "Only rejected applications can be unrejected.", field="status")
    now = isoformat_z(ctx.clock.now())
    app_rec["status"] = "active"
    app_rec["rejected_at"] = None
    app_rec["rejection_reason"] = None
    app_rec["rejection_details"] = None
    app_rec["last_activity_at"] = now
    cand = ctx.store["candidates"].get(str(app_rec["candidate_id"]))
    if cand is not None:
        cand["updated_at"] = now
        cand["last_activity"] = now
    c.append_activity(
        ctx,
        int(app_rec["candidate_id"]),
        "Application Unrejected",
        f"Restored application {app_rec['id']} to active status.",
        actor,
        created_at=now,
    )
    wire = c.application_wire(request, ctx, app_rec)
    await c.dispatch_webhooks(ctx, "application_updated", {"application": wire})
    return app_rec


async def hire_application_record(
    ctx: ProviderContext,
    app_rec: Record,
    *,
    actor: Record,
    start_date: str | None = None,
    opening_id: Any = None,
    close_reason_id: Any = None,
    request: Request | None = None,
) -> Record:
    if app_rec["status"] == "hired":
        raise c.gh_error(422, "Application is already hired.", field="status")
    if app_rec["status"] == "rejected":
        raise c.gh_error(422, "Cannot hire a rejected application; unreject first.", field="status")

    now = isoformat_z(ctx.clock.now())
    job_id = int(app_rec["jobs"][0]["id"]) if app_rec.get("jobs") else 0
    job = ctx.store["jobs"].get(str(job_id))

    close_reason: Record | None = None
    if close_reason_id is not None:
        crid = c.parse_int_id(close_reason_id, field="close_reason_id")
        close_reason = ctx.store["close_reasons"].get(str(crid))
        if close_reason is None:
            raise c.gh_error(422, f"Unknown close_reason_id {crid}.", field="close_reason_id")
    else:
        reasons = ctx.store["close_reasons"].values()
        close_reason = reasons[0] if reasons else None

    closed_opening: dict[str, Any] | None = None
    if job is not None:
        if opening_id is not None:
            oid = c.parse_int_id(opening_id, field="opening_id")
            target_opening = next((o for o in job["openings"] if int(o["id"]) == oid), None)
            if target_opening is None:
                raise c.gh_error(422, f"Opening {oid} not found on job {job['id']}.", field="opening_id")
            if target_opening["status"] != "open":
                raise c.gh_error(422, f"Opening {oid} is already closed.", field="opening_id")
        else:
            target_opening = next((o for o in job["openings"] if o["status"] == "open"), None)
        if target_opening is not None:
            target_opening["status"] = "closed"
            target_opening["closed_at"] = now
            target_opening["application_id"] = int(app_rec["id"])
            target_opening["close_reason"] = close_reason
            closed_opening = dict(target_opening)
            job["updated_at"] = now

    stages = _job_stages(ctx, job_id)
    if stages:
        offer_stage = next((s for s in stages if s["name"].lower() == "offer"), stages[-1])
        app_rec["current_stage"] = {"id": int(offer_stage["id"]), "name": offer_stage["name"]}

    app_rec["status"] = "hired"
    app_rec["last_activity_at"] = now

    # Mark any unresolved offer for this application as accepted
    accepted_offer: Record | None = None
    for offer in ctx.store["offers"]:
        if int(offer["application_id"]) == int(app_rec["id"]) and offer["status"] == "unresolved":
            offer["status"] = "accepted"
            offer["resolved_at"] = now
            offer["updated_at"] = now
            if start_date:
                offer["starts_at"] = start_date
            if closed_opening is not None:
                offer["opening"] = closed_opening
            accepted_offer = offer

    cand = ctx.store["candidates"].get(str(app_rec["candidate_id"]))
    if cand is not None:
        cand["updated_at"] = now
        cand["last_activity"] = now
    c.append_activity(
        ctx,
        int(app_rec["candidate_id"]),
        "Candidate Hired",
        f"Hired for {job['name'] if job else 'role'} (application {app_rec['id']}).",
        actor,
        created_at=now,
    )

    wire = c.application_wire(request, ctx, app_rec)
    payload: dict[str, Any] = {"application": wire}
    if accepted_offer is not None:
        payload["offer"] = c.strip_internal(accepted_offer)
    await c.dispatch_webhooks(ctx, "candidate_hired", payload)
    return app_rec


async def create_offer_record(
    ctx: ProviderContext,
    *,
    app_rec: Record,
    actor: Record,
    starts_at: str | None = None,
    sent_at: str | None = None,
    status: str = "unresolved",
    custom_fields: dict[str, Any] | None = None,
    opening_id: Any = None,
) -> Record:
    if status not in c.VALID_OFFER_STATUSES:
        raise c.gh_error(422, f"Invalid offer status '{status}'.", field="status")
    now = isoformat_z(ctx.clock.now())
    job_id = int(app_rec["jobs"][0]["id"]) if app_rec.get("jobs") else 0
    job = ctx.store["jobs"].get(str(job_id))

    existing = [o for o in ctx.store["offers"] if int(o["application_id"]) == int(app_rec["id"])]
    next_version = max((int(o["version"]) for o in existing), default=0) + 1
    for prev in existing:
        if prev["status"] == "unresolved":
            prev["status"] = "deprecated"
            prev["resolved_at"] = now
            prev["updated_at"] = now

    opening_obj: dict[str, Any] | None = None
    if job is not None:
        if opening_id is not None:
            oid = c.parse_int_id(opening_id, field="opening_id")
            found = next((o for o in job["openings"] if int(o["id"]) == oid), None)
            if found is None:
                raise c.gh_error(422, f"Opening {oid} not found on job {job_id}.", field="opening_id")
            opening_obj = dict(found)
        else:
            found = next((o for o in job["openings"] if o["status"] == "open"), None)
            opening_obj = dict(found) if found else None

    offer_id = c.next_id(ctx, "offer", start=40007001)
    offer_rec: Record = {
        "id": offer_id,
        "version": next_version,
        "application_id": int(app_rec["id"]),
        "job_id": job_id,
        "candidate_id": int(app_rec["candidate_id"]),
        "opening": opening_obj,
        "created_at": now,
        "updated_at": now,
        "sent_at": sent_at or ctx.clock.now().date().isoformat(),
        "resolved_at": now if status in ("accepted", "rejected", "deprecated") else None,
        "starts_at": starts_at,
        "status": status,
        "custom_fields": dict(custom_fields or {}),
        "keyed_custom_fields": {},
    }
    ctx.store["offers"].put(offer_rec)
    app_rec["last_activity_at"] = now
    c.append_activity(
        ctx,
        int(app_rec["candidate_id"]),
        "Offer Created",
        f"Created offer v{next_version} for application {app_rec['id']}.",
        actor,
        created_at=now,
    )
    await c.dispatch_webhooks(ctx, "offer_created", {"offer": c.strip_internal(offer_rec)})
    return offer_rec


def create_scorecard_record(
    ctx: ProviderContext,
    *,
    app_rec: Record,
    interviewer: Record,
    overall_recommendation: str,
    interview_name: str = "Technical / Case Interview",
    attributes: list[dict[str, Any]] | None = None,
    questions: list[dict[str, Any]] | None = None,
    scheduled_interview_id: int | None = None,
) -> Record:
    if overall_recommendation not in c.VALID_RECOMMENDATIONS:
        raise c.gh_error(
            422,
            f"overall_recommendation must be one of {', '.join(c.VALID_RECOMMENDATIONS)}.",
            field="overall_recommendation",
        )
    now = isoformat_z(ctx.clock.now())
    sc_id = c.next_id(ctx, "scorecard", start=40006001)
    attrs = list(attributes or [])
    ratings_map: dict[str, list[str]] = {
        "strong_yes": [],
        "yes": [],
        "no": [],
        "definitely_not": [],
        "mixed": [],
    }
    for attr in attrs:
        rating = str(attr.get("rating") or overall_recommendation)
        if rating in ratings_map and attr.get("name"):
            ratings_map[rating].append(str(attr["name"]))

    step_id = 0
    matched_iv: Record | None = None
    if scheduled_interview_id is not None:
        matched_iv = ctx.store["scheduled_interviews"].get(str(scheduled_interview_id))
    else:
        for iv in ctx.store["scheduled_interviews"]:
            if int(iv["application_id"]) == int(app_rec["id"]) and any(
                int(m["id"]) == int(interviewer["id"]) for m in (iv.get("interviewers") or ())
            ):
                matched_iv = iv
                break
    if matched_iv is not None:
        step_id = int((matched_iv.get("interview") or {}).get("id") or 0)
        interview_name = str((matched_iv.get("interview") or {}).get("name") or interview_name)
        for member in matched_iv.get("interviewers") or ():
            if int(member["id"]) == int(interviewer["id"]):
                member["scorecard_id"] = sc_id

    sc_rec: Record = {
        "id": sc_id,
        "updated_at": now,
        "created_at": now,
        "interview": interview_name,
        "interview_step": {"id": step_id, "name": interview_name},
        "candidate_id": int(app_rec["candidate_id"]),
        "application_id": int(app_rec["id"]),
        "interviewed_at": matched_iv["start"]["date_time"] if matched_iv else now,
        "submitted_by": c.user_summary(interviewer),
        "interviewer": c.user_summary(interviewer),
        "submitted_at": now,
        "overall_recommendation": overall_recommendation,
        "attributes": attrs,
        "ratings": ratings_map,
        "questions": list(questions or []),
    }
    ctx.store["scorecards"].put(sc_rec)
    app_rec["last_activity_at"] = now
    c.append_activity(
        ctx,
        int(app_rec["candidate_id"]),
        "Scorecard Submitted",
        f"{interviewer['name']} submitted a '{overall_recommendation}' scorecard for {interview_name}.",
        interviewer,
        created_at=now,
    )
    return sc_rec


# -- Route registration --------------------------------------------------------


def register_api_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register all Harvest API v1, Public Job Board API, and Webhook routes."""

    # ==========================================================================
    # Public Job Board API (UNAUTHENTICATED — boards-api.greenhouse.io)
    # ==========================================================================

    def _require_board_token(board_token: str) -> None:
        if board_token.strip().lower() != ctx.world.org.slug.lower():
            raise c.gh_error(404, f"Job board '{board_token}' not found.", field="board_token")

    def _public_open_jobs() -> list[Record]:
        return [j for j in ctx.store["jobs"] if j.get("status") == "open" and not j.get("confidential")]

    @app.get("/v1/boards/{board_token}/jobs")
    async def board_list_jobs(request: Request, board_token: str) -> dict[str, Any]:
        _require_board_token(board_token)
        include_content = request.query_params.get("content", "").lower() in ("true", "1")
        dept_filter = request.query_params.get("department_id")
        office_filter = request.query_params.get("office_id")

        jobs = _public_open_jobs()
        if dept_filter:
            did = c.parse_int_id(dept_filter, field="department_id")
            jobs = [j for j in jobs if did in (j.get("_department_ids") or ())]
        if office_filter:
            oid = c.parse_int_id(office_filter, field="office_id")
            jobs = [j for j in jobs if oid in (j.get("_office_ids") or ())]

        rendered = [c.board_job_wire(request, ctx, j, include_content=include_content) for j in jobs]
        return {"jobs": rendered, "meta": {"total": len(rendered)}}

    @app.get("/v1/boards/{board_token}/jobs/{job_id}")
    async def board_get_job(request: Request, board_token: str, job_id: str) -> dict[str, Any]:
        _require_board_token(board_token)
        jid = c.parse_int_id(job_id, field="job_id")
        job = ctx.store["jobs"].get(str(jid))
        if job is None or job.get("status") != "open" or job.get("confidential"):
            raise c.gh_error(404, f"Public job {jid} not found.", field="job_id")
        return c.board_job_wire(request, ctx, job, include_content=True)

    @app.get("/v1/boards/{board_token}/departments")
    async def board_list_departments(request: Request, board_token: str) -> dict[str, Any]:
        _require_board_token(board_token)
        public_jobs = _public_open_jobs()
        out: list[dict[str, Any]] = []
        for dept in ctx.store["departments"]:
            did = int(dept["id"])
            dept_jobs = [
                c.board_job_wire(request, ctx, j, include_content=False)
                for j in public_jobs
                if did in (j.get("_department_ids") or ())
            ]
            out.append(
                {
                    "id": did,
                    "name": dept["name"],
                    "parent_id": dept.get("parent_id"),
                    "child_ids": list(dept.get("child_ids") or ()),
                    "jobs": dept_jobs,
                }
            )
        return {"departments": out}

    @app.get("/v1/boards/{board_token}/offices")
    async def board_list_offices(request: Request, board_token: str) -> dict[str, Any]:
        _require_board_token(board_token)
        public_jobs = _public_open_jobs()
        out: list[dict[str, Any]] = []
        for office in ctx.store["offices"]:
            oid = int(office["id"])
            office_jobs = [j for j in public_jobs if oid in (j.get("_office_ids") or ())]
            depts_out: list[dict[str, Any]] = []
            for dept in ctx.store["departments"]:
                did = int(dept["id"])
                matching = [
                    c.board_job_wire(request, ctx, j, include_content=False)
                    for j in office_jobs
                    if did in (j.get("_department_ids") or ())
                ]
                if matching:
                    depts_out.append(
                        {
                            "id": did,
                            "name": dept["name"],
                            "parent_id": dept.get("parent_id"),
                            "child_ids": list(dept.get("child_ids") or ()),
                            "jobs": matching,
                        }
                    )
            out.append(
                {
                    "id": oid,
                    "name": office["name"],
                    "location": (office.get("location") or {}).get("name"),
                    "parent_id": office.get("parent_id"),
                    "child_ids": list(office.get("child_ids") or ()),
                    "departments": depts_out,
                }
            )
        return {"offices": out}

    # ==========================================================================
    # Harvest API v1 — Reference Data
    # ==========================================================================

    @app.get("/v1/departments")
    async def list_departments(request: Request, response: Response) -> list[dict[str, Any]]:
        gh_auth.authenticate(request, ctx)
        items = [c.strip_internal(d) for d in ctx.store["departments"]]
        ext_id = request.query_params.get("external_id")
        if ext_id:
            items = [d for d in items if d.get("external_id") == ext_id]
        return c.paginate(request, response, items)

    @app.get("/v1/offices")
    async def list_offices(request: Request, response: Response) -> list[dict[str, Any]]:
        gh_auth.authenticate(request, ctx)
        items = [c.strip_internal(o) for o in ctx.store["offices"]]
        ext_id = request.query_params.get("external_id")
        if ext_id:
            items = [o for o in items if o.get("external_id") == ext_id]
        return c.paginate(request, response, items)

    @app.get("/v1/users")
    async def list_users(request: Request, response: Response) -> list[dict[str, Any]]:
        gh_auth.authenticate(request, ctx)
        items = list(ctx.store["users"])
        email = request.query_params.get("email")
        if email:
            low = email.strip().lower()
            items = [
                u
                for u in items
                if str(u.get("primary_email_address") or "").lower() == low
                or any(str(e).lower() == low for e in (u.get("emails") or ()))
            ]
        emp_id = request.query_params.get("employee_id")
        if emp_id:
            items = [u for u in items if u.get("employee_id") == emp_id]
        items = c.filter_by_timestamps(items, request)
        return [c.user_wire(u) for u in c.paginate(request, response, items)]

    @app.get("/v1/users/{user_id}")
    async def get_user(request: Request, user_id: str) -> dict[str, Any]:
        gh_auth.authenticate(request, ctx)
        uid = c.parse_int_id(user_id, field="user_id")
        user = ctx.store["users"].get(str(uid))
        if user is None:
            raise c.gh_error(404, f"User {uid} not found.", field="user_id")
        return c.user_wire(user)

    @app.get("/v1/sources")
    async def list_sources(request: Request, response: Response) -> list[dict[str, Any]]:
        gh_auth.authenticate(request, ctx)
        items = [c.strip_internal(s) for s in ctx.store["sources"]]
        return c.paginate(request, response, items)

    @app.get("/v1/rejection_reasons")
    async def list_rejection_reasons(request: Request, response: Response) -> list[dict[str, Any]]:
        gh_auth.authenticate(request, ctx)
        items = [c.strip_internal(r) for r in ctx.store["rejection_reasons"]]
        return c.paginate(request, response, items)

    @app.get("/v1/close_reasons")
    async def list_close_reasons(request: Request, response: Response) -> list[dict[str, Any]]:
        gh_auth.authenticate(request, ctx)
        items = [c.strip_internal(r) for r in ctx.store["close_reasons"]]
        return c.paginate(request, response, items)

    # ==========================================================================
    # Harvest API v1 — Jobs
    # ==========================================================================

    @app.get("/v1/jobs")
    async def list_jobs(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        items = [j for j in ctx.store["jobs"] if c.can_read_job(ctx, auth, j)]
        q = request.query_params
        if status := q.get("status"):
            items = [j for j in items if j.get("status") == status]
        if req_id := q.get("requisition_id"):
            items = [j for j in items if j.get("requisition_id") == req_id]
        if dept_id := q.get("department_id"):
            did = c.parse_int_id(dept_id, field="department_id")
            items = [j for j in items if did in (j.get("_department_ids") or ())]
        if office_id := q.get("office_id"):
            oid = c.parse_int_id(office_id, field="office_id")
            items = [j for j in items if oid in (j.get("_office_ids") or ())]
        if conf := q.get("confidential"):
            want_conf = conf.lower() in ("true", "1")
            items = [j for j in items if bool(j.get("confidential")) is want_conf]
        items = c.filter_by_timestamps(items, request)
        return [c.job_wire(ctx, j) for j in c.paginate(request, response, items)]

    @app.post("/v1/jobs", status_code=201)
    async def create_job(request: Request) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        if not (auth.is_site_admin or c.is_hiring_manager_or_job_admin(ctx, auth.user)):
            raise c.gh_error(403, "Forbidden: insufficient permissions to create jobs.")

        body = await _json_body(request)
        name = str(body.get("name") or body.get("job_name") or "").strip()
        if not name:
            raise c.gh_error(422, "Job 'name' is required.", field="name")

        status = str(body.get("status") or "open")
        if status not in c.VALID_JOB_STATUSES:
            raise c.gh_error(422, f"Invalid job status '{status}'.", field="status")

        confidential = bool(body.get("confidential", False))
        if confidential and not auth.is_site_admin:
            raise c.gh_error(403, "Forbidden: only Site Admins may create confidential jobs.")

        dept_ids: list[int] = []
        raw_depts = body.get("department_ids")
        if raw_depts is None and body.get("department_id") is not None:
            raw_depts = [body["department_id"]]
        for raw_d in raw_depts or ():
            did = c.parse_int_id(raw_d, field="department_ids")
            if ctx.store["departments"].get(str(did)) is None:
                raise c.gh_error(422, f"Unknown department_id {did}.", field="department_ids")
            dept_ids.append(did)

        office_ids: list[int] = []
        raw_offices = body.get("office_ids")
        if raw_offices is None and body.get("office_id") is not None:
            raw_offices = [body["office_id"]]
        for raw_o in raw_offices or ():
            oid = c.parse_int_id(raw_o, field="office_ids")
            if ctx.store["offices"].get(str(oid)) is None:
                raise c.gh_error(422, f"Unknown office_id {oid}.", field="office_ids")
            office_ids.append(oid)

        num_openings = int(body.get("number_of_openings", 1))
        if num_openings < 0 or num_openings > 50:
            raise c.gh_error(422, "number_of_openings must be between 0 and 50.", field="number_of_openings")

        hiring_team = _resolve_hiring_team(ctx, body.get("hiring_team"))
        if not any(hiring_team.values()):
            hiring_team["hiring_managers"] = [c.user_summary(actor)]

        now = isoformat_z(ctx.clock.now())
        jid = c.next_id(ctx, "job", start=40002001)
        req_id = str(body.get("requisition_id") or f"REQ-{ctx.clock.now().year}-{jid % 1000:03d}")
        openings = [
            {
                "id": c.next_id(ctx, "opening", start=40002501),
                "opening_id": f"{req_id}-{k + 1}",
                "status": "open",
                "opened_at": now if status == "open" else None,
                "closed_at": None,
                "application_id": None,
                "close_reason": None,
            }
            for k in range(num_openings)
        ]
        notes = str(body.get("notes") or f"<p>{name}</p>")
        job_rec: Record = {
            "id": jid,
            "name": name,
            "requisition_id": req_id,
            "notes": notes,
            "confidential": confidential,
            "is_template": bool(body.get("is_template", False)),
            "copied_from_id": body.get("template_job_id"),
            "status": status,
            "created_at": now,
            "opened_at": now if status == "open" else None,
            "closed_at": now if status == "closed" else None,
            "updated_at": now,
            "departments": [],
            "offices": [],
            "hiring_team": hiring_team,
            "openings": openings,
            "custom_fields": dict(body.get("custom_fields") or {}),
            "keyed_custom_fields": {},
            "_department_ids": dept_ids,
            "_office_ids": office_ids,
            "_board_html": notes,
            "_created_by_id": actor["id"],
        }
        ctx.store["jobs"].put(job_rec)
        build_default_stages(ctx, jid, now)
        return JSONResponse(c.job_wire(ctx, job_rec), status_code=201)

    @app.get("/v1/jobs/{job_id}")
    async def get_job(request: Request, job_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        job = _get_job_or_404(ctx, job_id)
        if not c.can_read_job(ctx, auth, job):
            raise c.gh_error(403, "Forbidden: you do not have access to this job.", field="job_id")
        return c.job_wire(ctx, job)

    @app.patch("/v1/jobs/{job_id}")
    async def update_job(request: Request, job_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        job = _get_job_or_404(ctx, job_id)
        if not c.can_manage_job(ctx, auth, job):
            raise c.gh_error(403, "Forbidden: you do not have permission to edit this job.", field="job_id")

        body = await _json_body(request)
        now = isoformat_z(ctx.clock.now())
        if body.get("name"):
            job["name"] = str(body["name"]).strip()
        if "requisition_id" in body:
            job["requisition_id"] = body["requisition_id"]
        if "notes" in body:
            job["notes"] = str(body["notes"])
            job["_board_html"] = job["notes"]
        if "confidential" in body:
            if bool(body["confidential"]) and not auth.is_site_admin:
                raise c.gh_error(403, "Forbidden: only Site Admins may mark a job confidential.")
            job["confidential"] = bool(body["confidential"])
        if "status" in body:
            new_status = str(body["status"])
            if new_status not in c.VALID_JOB_STATUSES:
                raise c.gh_error(422, f"Invalid job status '{new_status}'.", field="status")
            job["status"] = new_status
            if new_status == "open" and not job.get("opened_at"):
                job["opened_at"] = now
            if new_status == "closed":
                job["closed_at"] = now
            elif new_status == "open":
                job["closed_at"] = None
        if "department_ids" in body and isinstance(body["department_ids"], list):
            dids = [c.parse_int_id(d, field="department_ids") for d in body["department_ids"]]
            job["_department_ids"] = dids
        if "office_ids" in body and isinstance(body["office_ids"], list):
            oids = [c.parse_int_id(o, field="office_ids") for o in body["office_ids"]]
            job["_office_ids"] = oids
        if "hiring_team" in body:
            job["hiring_team"] = _resolve_hiring_team(ctx, body["hiring_team"])
        if "custom_fields" in body and isinstance(body["custom_fields"], dict):
            job["custom_fields"].update(body["custom_fields"])
        job["updated_at"] = now
        return c.job_wire(ctx, job)

    @app.get("/v1/jobs/{job_id}/stages")
    async def list_job_stages(request: Request, response: Response, job_id: str) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        job = _get_job_or_404(ctx, job_id)
        if not c.can_read_job(ctx, auth, job):
            raise c.gh_error(403, "Forbidden: you do not have access to this job.", field="job_id")
        stages = [c.strip_internal(s) for s in _job_stages(ctx, int(job["id"]))]
        return c.paginate(request, response, stages)

    @app.get("/v1/jobs/{job_id}/openings")
    async def list_job_openings(request: Request, response: Response, job_id: str) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        job = _get_job_or_404(ctx, job_id)
        if not c.can_read_job(ctx, auth, job):
            raise c.gh_error(403, "Forbidden: you do not have access to this job.", field="job_id")
        openings = list(job.get("openings") or [])
        if status := request.query_params.get("status"):
            openings = [o for o in openings if o.get("status") == status]
        return c.paginate(request, response, openings)

    @app.get("/v1/jobs/{job_id}/hiring_team")
    async def get_job_hiring_team(request: Request, job_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        job = _get_job_or_404(ctx, job_id)
        if not c.can_read_job(ctx, auth, job):
            raise c.gh_error(403, "Forbidden: you do not have access to this job.", field="job_id")
        return dict(job.get("hiring_team") or {})

    # ==========================================================================
    # Harvest API v1 — Candidates, Activity Feed & Attachments
    # ==========================================================================

    @app.get("/v1/candidates")
    async def list_candidates(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        items = [cand for cand in ctx.store["candidates"] if c.can_read_candidate(ctx, auth, cand)]
        q = request.query_params
        if email := q.get("email"):
            low = email.strip().lower()
            items = [
                cand
                for cand in items
                if any(str(e.get("value") or "").lower() == low for e in (cand.get("email_addresses") or ()))
            ]
        if job_id := q.get("job_id"):
            jid = c.parse_int_id(job_id, field="job_id")
            job = ctx.store["jobs"].get(str(jid))
            if job is None or not c.can_read_job(ctx, auth, job):
                items = []
            else:
                matching_cids = {
                    int(a["candidate_id"])
                    for a in ctx.store["applications"]
                    if any(int(j["id"]) == jid for j in (a.get("jobs") or ()))
                }
                items = [cand for cand in items if int(cand["id"]) in matching_cids]
        if raw_cids := q.get("candidate_ids"):
            wanted = {
                c.parse_int_id(tok, field="candidate_ids") for tok in raw_cids.split(",") if tok.strip()
            }
            items = [cand for cand in items if int(cand["id"]) in wanted]
        items = c.filter_by_timestamps(items, request)
        page_items = c.paginate(request, response, items)
        return [c.candidate_wire(request, ctx, auth, cand) for cand in page_items]

    @app.post("/v1/candidates", status_code=201)
    async def create_candidate(request: Request) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        if not (auth.is_site_admin or c.is_hiring_manager_or_job_admin(ctx, auth.user)):
            raise c.gh_error(403, "Forbidden: insufficient permissions to create candidates.")

        body = await _json_body(request)
        first_name = str(body.get("first_name") or "").strip()
        last_name = str(body.get("last_name") or "").strip()
        if not first_name or not last_name:
            raise c.gh_error(422, "first_name and last_name are required.", field="first_name")

        # Validate any nested applications BEFORE mutating store
        app_inputs = body.get("applications") or []
        validated_apps: list[tuple[Record, dict[str, Any]]] = []
        if not isinstance(app_inputs, list):
            raise c.gh_error(422, "applications must be a list.", field="applications")
        for app_in in app_inputs:
            if not isinstance(app_in, dict) or app_in.get("job_id") is None:
                raise c.gh_error(422, "Each application must specify 'job_id'.", field="applications")
            job = _get_job_or_404(ctx, app_in["job_id"])
            if not c.can_manage_job(ctx, auth, job):
                raise c.gh_error(
                    403,
                    "Forbidden: you do not have permission to add candidates to this job.",
                    field="job_id",
                )
            validated_apps.append((job, app_in))

        now = isoformat_z(ctx.clock.now())
        cid = c.next_id(ctx, "candidate", start=40003001)
        recruiter_in = body.get("recruiter")
        rec_u = (
            c.resolve_user(ctx, recruiter_in.get("id") if isinstance(recruiter_in, dict) else recruiter_in)
            if recruiter_in is not None
            else actor
        )
        coord_in = body.get("coordinator")
        coord_u = (
            c.resolve_user(ctx, coord_in.get("id") if isinstance(coord_in, dict) else coord_in)
            if coord_in is not None
            else None
        )

        cand_rec: Record = {
            "id": cid,
            "first_name": first_name,
            "last_name": last_name,
            "company": body.get("company"),
            "title": body.get("title"),
            "created_at": now,
            "updated_at": now,
            "last_activity": now,
            "is_private": bool(body.get("is_private", False)),
            "photo_url": None,
            "attachments": [],
            "application_ids": [],
            "phone_numbers": list(body.get("phone_numbers") or []),
            "addresses": list(body.get("addresses") or []),
            "email_addresses": list(body.get("email_addresses") or []),
            "website_addresses": list(body.get("website_addresses") or []),
            "social_media_addresses": list(body.get("social_media_addresses") or []),
            "recruiter": c.user_summary(rec_u) if rec_u else None,
            "coordinator": c.user_summary(coord_u) if coord_u else None,
            "can_email": bool(body.get("can_email", True)),
            "tags": list(body.get("tags") or []),
            "applications": [],
            "educations": list(body.get("educations") or []),
            "employments": list(body.get("employments") or []),
            "custom_fields": dict(body.get("custom_fields") or {}),
            "keyed_custom_fields": {},
        }
        ctx.store["candidates"].put(cand_rec)
        c.ensure_activity_feed(ctx, cid)
        c.append_activity(
            ctx,
            cid,
            "Candidate Created",
            f"Candidate profile created for {first_name} {last_name}.",
            actor,
            created_at=now,
        )

        for job, app_in in validated_apps:
            await create_application_record(
                ctx,
                candidate=cand_rec,
                job=job,
                actor=actor,
                source_id=app_in.get("source_id"),
                initial_stage_id=app_in.get("initial_stage_id"),
                credited_to_id=app_in.get("credited_to_id"),
                answers=app_in.get("answers"),
                custom_fields=app_in.get("custom_fields"),
                request=request,
            )

        return JSONResponse(c.candidate_wire(request, ctx, auth, cand_rec), status_code=201)

    @app.get("/v1/candidates/{candidate_id}")
    async def get_candidate(request: Request, candidate_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        cand = _get_candidate_or_404(ctx, candidate_id)
        if not c.can_read_candidate(ctx, auth, cand):
            raise c.gh_error(
                403, "Forbidden: you do not have access to this candidate.", field="candidate_id"
            )
        return c.candidate_wire(request, ctx, auth, cand)

    @app.patch("/v1/candidates/{candidate_id}")
    async def update_candidate(request: Request, candidate_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        cand = _get_candidate_or_404(ctx, candidate_id)
        if not c.can_manage_candidate(ctx, auth, cand):
            raise c.gh_error(403, "Forbidden: you do not have permission to edit this candidate.")

        body = await _json_body(request)
        now = isoformat_z(ctx.clock.now())
        for fld in (
            "first_name",
            "last_name",
            "company",
            "title",
            "is_private",
            "can_email",
            "phone_numbers",
            "addresses",
            "email_addresses",
            "website_addresses",
            "social_media_addresses",
            "tags",
            "educations",
            "employments",
        ):
            if fld in body:
                cand[fld] = body[fld]
        if "custom_fields" in body and isinstance(body["custom_fields"], dict):
            cand["custom_fields"].update(body["custom_fields"])
        cand["updated_at"] = now
        cand["last_activity"] = now
        return c.candidate_wire(request, ctx, auth, cand)

    @app.get("/v1/candidates/{candidate_id}/activity_feed")
    async def get_candidate_activity_feed(request: Request, candidate_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        cand = _get_candidate_or_404(ctx, candidate_id)
        if not c.can_read_candidate(ctx, auth, cand):
            raise c.gh_error(403, "Forbidden: you do not have access to this candidate.")
        feed = c.ensure_activity_feed(ctx, int(cand["id"]))
        visible_notes = [n for n in feed["notes"] if c.can_read_note(ctx, auth, cand, n)]
        return {
            "notes": visible_notes,
            "emails": list(feed["emails"]),
            "activities": list(feed["activities"]),
        }

    @app.post("/v1/candidates/{candidate_id}/activity_feed/notes", status_code=201)
    async def add_candidate_note(request: Request, candidate_id: str) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        cand = _get_candidate_or_404(ctx, candidate_id)
        if not c.can_read_candidate(ctx, auth, cand):
            raise c.gh_error(403, "Forbidden: you do not have access to this candidate.")

        body = await _json_body(request)
        text = str(body.get("body") or body.get("message") or "").strip()
        if not text:
            raise c.gh_error(422, "Note 'body' (or 'message') is required.", field="body")

        visibility = str(body.get("visibility") or "public")
        private = body.get("private")
        if visibility == "admin_only" and not auth.is_site_admin:
            raise c.gh_error(403, "Forbidden: only Site Admins may create admin_only notes.")

        note_author = actor
        if body.get("user_id") is not None:
            resolved = c.resolve_user(ctx, body["user_id"])
            if not (auth.is_site_admin or auth.via_api_key):
                if resolved is None or int(resolved["id"]) != int(auth.user["id"]):
                    raise c.gh_error(
                        403,
                        "Forbidden: delegated users may only author notes as themselves.",
                        field="user_id",
                    )
                note_author = auth.user
            else:
                if resolved is None:
                    raise c.gh_error(422, f"Unknown user_id '{body['user_id']}'.", field="user_id")
                note_author = resolved

        note = c.append_note(
            ctx,
            int(cand["id"]),
            text,
            note_author,
            visibility=visibility,
            private=bool(private) if private is not None else None,
        )
        now = note["created_at"]
        cand["updated_at"] = now
        cand["last_activity"] = now
        return JSONResponse(note, status_code=201)

    @app.post("/v1/candidates/{candidate_id}/attachments", status_code=201)
    async def upload_candidate_attachment(request: Request, candidate_id: str) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        cand = _get_candidate_or_404(ctx, candidate_id)
        if not c.can_manage_candidate(ctx, auth, cand):
            raise c.gh_error(
                403, "Forbidden: you do not have permission to upload attachments for this candidate."
            )

        ctype_hdr = request.headers.get("content-type", "").lower()
        filename = ""
        att_type = "resume"
        content_type = "application/octet-stream"
        raw_bytes = b""

        if ctype_hdr.startswith("multipart/form-data"):
            form = await request.form()
            att_type = str(form.get("type") or "resume")
            upload = form.get("file") or form.get("content")
            if upload is None or not hasattr(upload, "read"):
                raise c.gh_error(422, "Multipart attachment requires a 'file' field.", field="file")
            raw_bytes = await upload.read()
            filename = str(form.get("filename") or getattr(upload, "filename", None) or "attachment.bin")
            content_type = getattr(upload, "content_type", None) or content_type
        else:
            body = await _json_body(request)
            filename = str(body.get("filename") or "").strip()
            if not filename:
                raise c.gh_error(422, "'filename' is required.", field="filename")
            att_type = str(body.get("type") or "resume")
            if body.get("content_type"):
                content_type = str(body["content_type"])
            if "content" in body and body["content"] is not None:
                try:
                    raw_bytes = base64.b64decode(str(body["content"]), validate=True)
                except ValueError as exc:
                    raise c.gh_error(422, "'content' must be valid base64.", field="content") from exc
            elif "content_text" in body and body["content_text"] is not None:
                raw_bytes = str(body["content_text"]).encode("utf-8")
            elif body.get("url"):
                raw_bytes = f"External attachment reference: {body['url']}\n".encode()
                content_type = "text/plain"
            else:
                raise c.gh_error(
                    422, "Attachment requires base64 'content', 'content_text', or 'url'.", field="content"
                )

        if content_type == "application/octet-stream":
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            content_type = (
                EXTENSION_TO_MIME.get(ext) or mimetypes.guess_type(filename)[0] or "application/octet-stream"
            )

        now = isoformat_z(ctx.clock.now())
        blob_key = ctx.store.blobs.put(raw_bytes)
        att_id = c.next_id(ctx, "attachment", start=40009001)
        att_rec: Record = {
            "id": att_id,
            "candidate_id": int(cand["id"]),
            "filename": filename,
            "type": att_type,
            "content_type": content_type,
            "size": len(raw_bytes),
            "blob_sha256": blob_key,
            "created_at": now,
        }
        ctx.store["attachments"].put(att_rec)
        cand["updated_at"] = now
        cand["last_activity"] = now
        c.append_activity(
            ctx,
            int(cand["id"]),
            "Attachment Uploaded",
            f"Uploaded {att_type} attachment '{filename}'.",
            actor,
            created_at=now,
        )
        return JSONResponse(c.attachment_wire(request, ctx, att_rec), status_code=201)

    @app.get("/v1/candidates/{candidate_id}/attachments/{attachment_id}")
    async def download_candidate_attachment(
        request: Request, candidate_id: str, attachment_id: str
    ) -> Response:
        auth = gh_auth.authenticate(request, ctx)
        cand = _get_candidate_or_404(ctx, candidate_id)
        if not c.can_read_candidate(ctx, auth, cand):
            raise c.gh_error(403, "Forbidden: you do not have access to this candidate.")
        aid = c.parse_int_id(attachment_id, field="attachment_id")
        att = ctx.store["attachments"].get(str(aid))
        if att is None or int(att["candidate_id"]) != int(cand["id"]):
            raise c.gh_error(
                404, f"Attachment {aid} not found for candidate {cand['id']}.", field="attachment_id"
            )
        blob_key = att.get("blob_sha256")
        if not blob_key or not ctx.store.blobs.has(blob_key):
            raise c.gh_error(404, "Attachment content not found.")
        data = ctx.store.blobs.get(blob_key)
        return Response(
            content=data,
            media_type=str(att.get("content_type") or "application/octet-stream"),
            headers={"Content-Disposition": f'inline; filename="{att["filename"]}"'},
        )

    # ==========================================================================
    # Harvest API v1 — Applications & Pipeline Transitions
    # ==========================================================================

    @app.get("/v1/applications")
    async def list_applications(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        items = [a for a in ctx.store["applications"] if c.can_read_application(ctx, auth, a)]
        q = request.query_params
        if job_id := q.get("job_id"):
            jid = c.parse_int_id(job_id, field="job_id")
            items = [a for a in items if any(int(j["id"]) == jid for j in (a.get("jobs") or ()))]
        if cand_id := q.get("candidate_id"):
            cid = c.parse_int_id(cand_id, field="candidate_id")
            items = [a for a in items if int(a["candidate_id"]) == cid]
        if status := q.get("status"):
            items = [a for a in items if a.get("status") == status]
        if stage_id := q.get("stage_id"):
            sid = c.parse_int_id(stage_id, field="stage_id")
            items = [
                a
                for a in items
                if isinstance(a.get("current_stage"), dict) and int(a["current_stage"]["id"]) == sid
            ]
        items = c.filter_by_timestamps(
            items, request, created_field="applied_at", updated_field="last_activity_at"
        )
        if last_act := q.get("last_activity_after"):
            try:
                cutoff = parse_instant(last_act)
            except ValueError as exc:
                raise c.gh_error(
                    400, "Invalid ISO-8601 timestamp for 'last_activity_after'.", field="last_activity_after"
                ) from exc
            items = [a for a in items if parse_instant(str(a["last_activity_at"])) >= cutoff]

        page_items = c.paginate(request, response, items)
        return [c.application_wire(request, ctx, a) for a in page_items]

    async def _handle_create_application(
        request: Request, candidate_id_override: str | None = None
    ) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        if not (auth.is_site_admin or c.is_hiring_manager_or_job_admin(ctx, auth.user)):
            raise c.gh_error(403, "Forbidden: insufficient permissions to create applications.")

        body = await _json_body(request)
        cid_raw = candidate_id_override if candidate_id_override is not None else body.get("candidate_id")
        if cid_raw is None:
            raise c.gh_error(422, "'candidate_id' is required.", field="candidate_id")
        if body.get("job_id") is None:
            raise c.gh_error(422, "'job_id' is required.", field="job_id")
        cand = _get_candidate_or_404(ctx, cid_raw)
        if not c.can_manage_candidate(ctx, auth, cand):
            raise c.gh_error(
                403,
                "Forbidden: you do not have permission to attach this candidate to a job.",
                field="candidate_id",
            )
        job = _get_job_or_404(ctx, body["job_id"])
        if not c.can_manage_job(ctx, auth, job):
            raise c.gh_error(
                403,
                "Forbidden: you do not have permission to create applications for this job.",
                field="job_id",
            )

        app_rec = await create_application_record(
            ctx,
            candidate=cand,
            job=job,
            actor=actor,
            source_id=body.get("source_id"),
            initial_stage_id=body.get("initial_stage_id"),
            credited_to_id=body.get("credited_to_id"),
            answers=body.get("answers"),
            custom_fields=body.get("custom_fields"),
            request=request,
        )
        return JSONResponse(c.application_wire(request, ctx, app_rec), status_code=201)

    @app.post("/v1/applications", status_code=201)
    async def create_application(request: Request) -> JSONResponse:
        return await _handle_create_application(request)

    @app.post("/v1/candidates/{candidate_id}/applications", status_code=201)
    async def create_candidate_application(request: Request, candidate_id: str) -> JSONResponse:
        return await _handle_create_application(request, candidate_id_override=candidate_id)

    @app.get("/v1/applications/{application_id}")
    async def get_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_read_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have access to this application.")
        return c.application_wire(request, ctx, app_rec)

    @app.patch("/v1/applications/{application_id}")
    async def update_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to edit this application.")

        body = await _json_body(request)
        now = isoformat_z(ctx.clock.now())
        if "source_id" in body and body["source_id"] is not None:
            sid = c.parse_int_id(body["source_id"], field="source_id")
            src = ctx.store["sources"].get(str(sid))
            if src is None:
                raise c.gh_error(422, f"Unknown source_id {sid}.", field="source_id")
            app_rec["source"] = {"id": src["id"], "public_name": src["name"]}
        if "credited_to_id" in body:
            if body["credited_to_id"] is None:
                app_rec["credited_to"] = None
            else:
                u = c.resolve_user(ctx, body["credited_to_id"])
                if u is None:
                    raise c.gh_error(422, "Unknown credited_to_id.", field="credited_to_id")
                app_rec["credited_to"] = c.user_summary(u)
        if "rejection_reason_id" in body and body["rejection_reason_id"] is not None:
            rid = c.parse_int_id(body["rejection_reason_id"], field="rejection_reason_id")
            rr = ctx.store["rejection_reasons"].get(str(rid))
            if rr is None:
                raise c.gh_error(422, f"Unknown rejection_reason_id {rid}.", field="rejection_reason_id")
            app_rec["rejection_reason"] = rr
        if "custom_fields" in body and isinstance(body["custom_fields"], dict):
            app_rec["custom_fields"].update(body["custom_fields"])
        app_rec["last_activity_at"] = now
        wire = c.application_wire(request, ctx, app_rec)
        await c.dispatch_webhooks(ctx, "application_updated", {"application": wire})
        return wire

    @app.post("/v1/applications/{application_id}/move")
    async def move_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to move this application.")
        body = await _json_body(request)
        if body.get("to_stage_id") is None:
            raise c.gh_error(422, "'to_stage_id' is required.", field="to_stage_id")
        from_sid = (
            c.parse_int_id(body["from_stage_id"], field="from_stage_id")
            if body.get("from_stage_id") is not None
            else None
        )
        to_sid = c.parse_int_id(body["to_stage_id"], field="to_stage_id")
        updated = await move_application_record(
            ctx, app_rec, from_stage_id=from_sid, to_stage_id=to_sid, actor=actor, request=request
        )
        return c.application_wire(request, ctx, updated)

    @app.post("/v1/applications/{application_id}/advance")
    async def advance_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to advance this application.")
        body = await _json_body(request, allow_empty=True)
        from_sid = (
            c.parse_int_id(body["from_stage_id"], field="from_stage_id")
            if body.get("from_stage_id") is not None
            else None
        )
        updated = await advance_application_record(
            ctx, app_rec, from_stage_id=from_sid, actor=actor, request=request
        )
        return c.application_wire(request, ctx, updated)

    @app.post("/v1/applications/{application_id}/reject")
    async def reject_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to reject this application.")
        body = await _json_body(request, allow_empty=True)
        updated = await reject_application_record(
            ctx,
            app_rec,
            actor=actor,
            rejection_reason_id=body.get("rejection_reason_id"),
            notes=body.get("notes"),
            request=request,
        )
        return c.application_wire(request, ctx, updated)

    @app.post("/v1/applications/{application_id}/unreject")
    async def unreject_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to unreject this application.")
        updated = await unreject_application_record(ctx, app_rec, actor=actor, request=request)
        return c.application_wire(request, ctx, updated)

    @app.post("/v1/applications/{application_id}/hire")
    async def hire_application(request: Request, application_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to hire this application.")
        body = await _json_body(request, allow_empty=True)
        updated = await hire_application_record(
            ctx,
            app_rec,
            actor=actor,
            start_date=body.get("start_date"),
            opening_id=body.get("opening_id"),
            close_reason_id=body.get("close_reason_id"),
            request=request,
        )
        return c.application_wire(request, ctx, updated)

    @app.get("/v1/applications/{application_id}/offers")
    async def list_application_offers(
        request: Request, response: Response, application_id: str
    ) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(
                403, "Forbidden: you do not have permission to view offers for this application."
            )
        offers = [
            c.strip_internal(o) for o in ctx.store["offers"] if int(o["application_id"]) == int(app_rec["id"])
        ]
        return c.paginate(request, response, offers)

    @app.get("/v1/applications/{application_id}/scorecards")
    async def list_application_scorecards(
        request: Request, response: Response, application_id: str
    ) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        app_rec = _get_application_or_404(ctx, application_id)
        if not c.can_read_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have access to this application.")
        cards = [
            c.strip_internal(sc)
            for sc in ctx.store["scorecards"]
            if int(sc["application_id"]) == int(app_rec["id"]) and c.can_read_scorecard(ctx, auth, sc)
        ]
        return c.paginate(request, response, cards)

    # ==========================================================================
    # Harvest API v1 — Scheduled Interviews, Scorecards & Offers
    # ==========================================================================

    @app.get("/v1/scheduled_interviews")
    async def list_scheduled_interviews(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        items = [iv for iv in ctx.store["scheduled_interviews"] if c.can_read_interview(ctx, auth, iv)]
        q = request.query_params
        if app_id := q.get("application_id"):
            aid = c.parse_int_id(app_id, field="application_id")
            items = [iv for iv in items if int(iv["application_id"]) == aid]
        if starts_after := q.get("starts_after"):
            try:
                sa = parse_instant(starts_after)
            except ValueError as exc:
                raise c.gh_error(
                    400, "Invalid ISO-8601 timestamp for 'starts_after'.", field="starts_after"
                ) from exc
            items = [iv for iv in items if parse_instant(iv["start"]["date_time"]) >= sa]
        if starts_before := q.get("starts_before"):
            try:
                sb = parse_instant(starts_before)
            except ValueError as exc:
                raise c.gh_error(
                    400, "Invalid ISO-8601 timestamp for 'starts_before'.", field="starts_before"
                ) from exc
            items = [iv for iv in items if parse_instant(iv["start"]["date_time"]) <= sb]
        items = c.filter_by_timestamps(items, request)
        return [c.strip_internal(iv) for iv in c.paginate(request, response, items)]

    @app.post("/v1/scheduled_interviews", status_code=201)
    async def create_scheduled_interview(request: Request) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        body = await _json_body(request)
        if body.get("application_id") is None:
            raise c.gh_error(422, "'application_id' is required.", field="application_id")
        app_rec = _get_application_or_404(ctx, body["application_id"])
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(
                403, "Forbidden: you do not have permission to schedule interviews for this job."
            )

        start_obj = _normalize_dt_obj(body.get("start"), "start")
        end_obj = _normalize_dt_obj(body.get("end"), "end")
        raw_interviewers = body.get("interviewers") or []
        if not isinstance(raw_interviewers, list) or not raw_interviewers:
            raise c.gh_error(422, "At least one interviewer is required.", field="interviewers")
        iv_members: list[dict[str, Any]] = []
        for entry in raw_interviewers:
            uid = entry.get("id") if isinstance(entry, dict) else entry
            u = c.resolve_user(ctx, uid)
            if u is None:
                raise c.gh_error(422, f"Unknown interviewer '{uid}'.", field="interviewers")
            iv_members.append(
                {
                    "id": u["id"],
                    "employee_id": u["employee_id"],
                    "name": u["name"],
                    "email": u["primary_email_address"],
                    "response_status": (
                        str(entry.get("response_status") or "needs_action")
                        if isinstance(entry, dict)
                        else "needs_action"
                    ),
                    "scorecard_id": None,
                }
            )

        now = isoformat_z(ctx.clock.now())
        iv_id = c.next_id(ctx, "scheduled_interview", start=40005001)
        interview_ref = body.get("interview")
        if isinstance(interview_ref, dict):
            iv_obj = {
                "id": int(interview_ref.get("id") or body.get("interview_id") or 40002203),
                "name": str(interview_ref.get("name") or "Interview"),
            }
        else:
            iv_obj = {
                "id": int(body.get("interview_id") or 40002203),
                "name": str(
                    body.get("interview_name")
                    or (app_rec.get("current_stage") or {}).get("name")
                    or "Interview"
                ),
            }

        iv_rec: Record = {
            "id": iv_id,
            "application_id": int(app_rec["id"]),
            "external_event_id": body.get("external_event_id") or f"cal-gh-{iv_id}",
            "start": start_obj,
            "end": end_obj,
            "location": str(body.get("location") or f"Zoom — https://zoom.us/j/9{iv_id}"),
            "video_conferencing_url": body.get("video_conferencing_url") or f"https://zoom.us/j/9{iv_id}",
            "status": str(body.get("status") or "scheduled"),
            "created_at": now,
            "updated_at": now,
            "interview": iv_obj,
            "organizer": c.user_summary(actor),
            "interviewers": iv_members,
        }
        ctx.store["scheduled_interviews"].put(iv_rec)
        app_rec["last_activity_at"] = now
        c.append_activity(
            ctx,
            int(app_rec["candidate_id"]),
            "Interview Scheduled",
            f"Scheduled {iv_obj['name']} for {start_obj['date_time']}.",
            actor,
            created_at=now,
        )
        return JSONResponse(c.strip_internal(iv_rec), status_code=201)

    @app.get("/v1/scheduled_interviews/{interview_id}")
    async def get_scheduled_interview(request: Request, interview_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        iv = _get_interview_or_404(ctx, interview_id)
        if not c.can_read_interview(ctx, auth, iv):
            raise c.gh_error(403, "Forbidden: you do not have access to this scheduled interview.")
        return c.strip_internal(iv)

    @app.patch("/v1/scheduled_interviews/{interview_id}")
    async def update_scheduled_interview(request: Request, interview_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        iv = _get_interview_or_404(ctx, interview_id)
        app_rec = _get_application_or_404(ctx, iv["application_id"])
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to edit this interview.")

        body = await _json_body(request)
        if "start" in body:
            iv["start"] = _normalize_dt_obj(body["start"], "start")
        if "end" in body:
            iv["end"] = _normalize_dt_obj(body["end"], "end")
        if "location" in body:
            iv["location"] = body["location"]
        if "video_conferencing_url" in body:
            iv["video_conferencing_url"] = body["video_conferencing_url"]
        if "status" in body:
            iv["status"] = str(body["status"])
        if "interviewers" in body and isinstance(body["interviewers"], list):
            updated_members: list[dict[str, Any]] = []
            for entry in body["interviewers"]:
                uid = entry.get("id") if isinstance(entry, dict) else entry
                u = c.resolve_user(ctx, uid)
                if u is None:
                    raise c.gh_error(422, f"Unknown interviewer '{uid}'.", field="interviewers")
                updated_members.append(
                    {
                        "id": u["id"],
                        "employee_id": u["employee_id"],
                        "name": u["name"],
                        "email": u["primary_email_address"],
                        "response_status": (
                            str(entry.get("response_status") or "needs_action")
                            if isinstance(entry, dict)
                            else "needs_action"
                        ),
                        "scorecard_id": entry.get("scorecard_id") if isinstance(entry, dict) else None,
                    }
                )
            iv["interviewers"] = updated_members
        iv["updated_at"] = isoformat_z(ctx.clock.now())
        return c.strip_internal(iv)

    @app.delete("/v1/scheduled_interviews/{interview_id}")
    async def delete_scheduled_interview(request: Request, interview_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        iv = _get_interview_or_404(ctx, interview_id)
        app_rec = _get_application_or_404(ctx, iv["application_id"])
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to delete this interview.")
        ctx.store["scheduled_interviews"].delete(str(iv["id"]))
        return {"message": "Scheduled interview successfully deleted."}

    @app.get("/v1/scorecards")
    async def list_scorecards(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        items = [sc for sc in ctx.store["scorecards"] if c.can_read_scorecard(ctx, auth, sc)]
        if app_id := request.query_params.get("application_id"):
            aid = c.parse_int_id(app_id, field="application_id")
            items = [sc for sc in items if int(sc["application_id"]) == aid]
        items = c.filter_by_timestamps(items, request)
        return [c.strip_internal(sc) for sc in c.paginate(request, response, items)]

    @app.get("/v1/scorecards/{scorecard_id}")
    async def get_scorecard(request: Request, scorecard_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        sc = _get_scorecard_or_404(ctx, scorecard_id)
        if not c.can_read_scorecard(ctx, auth, sc):
            raise c.gh_error(403, "Forbidden: you do not have access to this scorecard.")
        return c.strip_internal(sc)

    @app.get("/v1/offers")
    async def list_offers(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        if not (auth.is_site_admin or c.is_hiring_manager_or_job_admin(ctx, auth.user)):
            raise c.gh_error(403, "Forbidden: interviewers and basic users cannot view offers.")
        items = [o for o in ctx.store["offers"] if c.can_read_offer(ctx, auth, o)]
        q = request.query_params
        if app_id := q.get("application_id"):
            aid = c.parse_int_id(app_id, field="application_id")
            items = [o for o in items if int(o["application_id"]) == aid]
        if status := q.get("status"):
            items = [o for o in items if o.get("status") == status]
        items = c.filter_by_timestamps(items, request)
        return [c.strip_internal(o) for o in c.paginate(request, response, items)]

    @app.post("/v1/offers", status_code=201)
    async def create_offer(request: Request) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        actor = gh_auth.resolve_on_behalf_of(request, ctx, auth)
        body = await _json_body(request)
        if body.get("application_id") is None:
            raise c.gh_error(422, "'application_id' is required.", field="application_id")
        app_rec = _get_application_or_404(ctx, body["application_id"])
        if not c.can_manage_application(ctx, auth, app_rec):
            raise c.gh_error(403, "Forbidden: you do not have permission to create offers for this job.")

        offer = await create_offer_record(
            ctx,
            app_rec=app_rec,
            actor=actor,
            starts_at=body.get("starts_at"),
            sent_at=body.get("sent_at"),
            status=str(body.get("status") or "unresolved"),
            custom_fields=body.get("custom_fields"),
            opening_id=body.get("opening_id"),
        )
        return JSONResponse(c.strip_internal(offer), status_code=201)

    @app.get("/v1/offers/{offer_id}")
    async def get_offer(request: Request, offer_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        offer = _get_offer_or_404(ctx, offer_id)
        if not c.can_read_offer(ctx, auth, offer):
            raise c.gh_error(403, "Forbidden: you do not have access to this offer.")
        return c.strip_internal(offer)

    @app.patch("/v1/offers/{offer_id}")
    async def update_offer(request: Request, offer_id: str) -> dict[str, Any]:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        offer = _get_offer_or_404(ctx, offer_id)
        if not c.can_read_offer(ctx, auth, offer):
            raise c.gh_error(403, "Forbidden: you do not have permission to edit this offer.")

        body = await _json_body(request)
        now = isoformat_z(ctx.clock.now())
        if "starts_at" in body:
            offer["starts_at"] = body["starts_at"]
        if "sent_at" in body:
            offer["sent_at"] = body["sent_at"]
        if "status" in body:
            new_status = str(body["status"])
            if new_status not in c.VALID_OFFER_STATUSES:
                raise c.gh_error(422, f"Invalid offer status '{new_status}'.", field="status")
            offer["status"] = new_status
            if new_status in ("accepted", "rejected", "deprecated") and not offer.get("resolved_at"):
                offer["resolved_at"] = now
        if "custom_fields" in body and isinstance(body["custom_fields"], dict):
            offer["custom_fields"].update(body["custom_fields"])
        offer["updated_at"] = now
        return c.strip_internal(offer)

    # ==========================================================================
    # Harvest API v1 — Webhooks
    # ==========================================================================

    @app.get("/v1/webhooks")
    async def list_webhooks(request: Request, response: Response) -> list[dict[str, Any]]:
        auth = gh_auth.authenticate(request, ctx)
        if not auth.is_site_admin:
            raise c.gh_error(403, "Forbidden: only Site Admins may manage webhooks.")
        items = [c.strip_internal(w) for w in ctx.store["webhooks"]]
        return c.paginate(request, response, items)

    @app.post("/v1/webhooks", status_code=201)
    async def create_webhook(request: Request) -> JSONResponse:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        if not auth.is_site_admin:
            raise c.gh_error(403, "Forbidden: only Site Admins may create webhooks.")

        body = await _json_body(request)
        endpoint = str(body.get("endpoint") or body.get("url") or "").strip()
        if not endpoint:
            raise c.gh_error(422, "'endpoint' URL is required.", field="endpoint")
        secret_key = str(body.get("secret_key") or "").strip()
        if not secret_key:
            raise c.gh_error(422, "'secret_key' is required.", field="secret_key")

        raw_events = body.get("events")
        if isinstance(raw_events, list) and raw_events:
            events = [str(e) for e in raw_events]
            primary_event = events[0]
        else:
            primary_event = str(body.get("event") or "candidate_hired")
            events = [primary_event]

        valid_allowed = {*c.VALID_WEBHOOK_EVENTS, "*", "all"}
        for ev in events:
            if ev not in valid_allowed:
                raise c.gh_error(422, f"Unsupported webhook event '{ev}'.", field="event")

        now = isoformat_z(ctx.clock.now())
        wh_id = c.next_id(ctx, "webhook", start=40008001)
        hook: Record = {
            "id": wh_id,
            "name": str(body.get("name") or f"Webhook {wh_id}"),
            "endpoint": endpoint,
            "event": primary_event,
            "events": events,
            "disabled": bool(body.get("disabled", False)),
            "error_email": body.get("error_email"),
            "created_at": now,
            "updated_at": now,
            "_secret_key": secret_key,
        }
        ctx.store["webhooks"].put(hook)
        return JSONResponse(c.strip_internal(hook), status_code=201)

    @app.delete("/v1/webhooks/{webhook_id}", status_code=204)
    async def delete_webhook(request: Request, webhook_id: str) -> Response:
        auth = gh_auth.authenticate(request, ctx)
        gh_auth.resolve_on_behalf_of(request, ctx, auth)
        if not auth.is_site_admin:
            raise c.gh_error(403, "Forbidden: only Site Admins may delete webhooks.")
        wid = c.parse_int_id(webhook_id, field="webhook_id")
        if ctx.store["webhooks"].delete(str(wid)) is None:
            raise c.gh_error(404, f"Webhook {wid} not found.", field="webhook_id")
        return Response(status_code=204)
