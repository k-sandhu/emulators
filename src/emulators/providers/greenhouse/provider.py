"""Greenhouse Recruiting provider definition and control-plane simulation actions."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.clock import isoformat_z
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.greenhouse import auth as gh_auth
from emulators.providers.greenhouse import common as c
from emulators.providers.greenhouse.routes import (
    create_application_record,
    create_scorecard_record,
    hire_application_record,
    register_api_routes,
    reject_application_record,
)
from emulators.providers.greenhouse.seed import seed_greenhouse
from emulators.world.documents import MIME_PDF, make_pdf


class Greenhouse(Provider):
    """High-fidelity local emulator for Greenhouse Recruiting Harvest API v1 and Job Board API."""

    name = "greenhouse"
    title = "Greenhouse Recruiting (Harvest API v1)"
    default_port = 44168
    hosts = ("harvest.greenhouse.io", "boards-api.greenhouse.io", "app.greenhouse.io")
    description = (
        "Greenhouse Recruiting Harvest API v1 and Public Job Board API for jobs, stages, "
        "openings, candidates, resumes, applications, interviews, scorecards, offers, and signed webhooks."
    )
    credentials = {
        "harvest_api_key": c.DEFAULT_API_KEY,
        "auth_scheme": "HTTP Basic (<api_key>:)",
        "env_override": "EMULATORS_GREENHOUSE_API_KEY",
        "job_board_token": "halcyonadvisory",
    }

    def error_body(self, status: int, code: str, message: str) -> dict[str, Any]:
        del status
        return {
            "message": message,
            "errors": [{"message": message, "field": code}],
        }

    def seed(self, ctx: ProviderContext) -> None:
        seed_greenhouse(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_api_routes(app, ctx)


PROVIDER = Greenhouse()


@PROVIDER.action("mint_token")
def _mint_token_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Greenhouse Harvest Bearer token for a Halcyon user or app-only admin."""
    return gh_auth.mint_token(ctx, payload)


@PROVIDER.action("submit_application")
async def _submit_application_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate a candidate submitting an application through the public career site."""
    job_raw = payload.get("job_id")
    if job_raw is None:
        raise c.gh_error(400, "'job_id' is required.", field="job_id")
    jid = c.parse_int_id(job_raw, field="job_id")
    job = ctx.store["jobs"].get(str(jid))
    if job is None:
        raise c.gh_error(404, f"Job {jid} not found.", field="job_id")

    actor = c.resolve_user(ctx, payload.get("actor")) or c.default_admin_user(ctx)
    if actor is None:
        raise c.gh_error(500, "No users available in store.")

    now = isoformat_z(ctx.clock.now())
    cand: Record | None = None
    if payload.get("candidate_id") is not None:
        cid = c.parse_int_id(payload["candidate_id"], field="candidate_id")
        cand = ctx.store["candidates"].get(str(cid))
        if cand is None:
            raise c.gh_error(404, f"Candidate {cid} not found.", field="candidate_id")
    else:
        first_name = str(payload.get("first_name") or "Alex").strip()
        last_name = str(payload.get("last_name") or "Applicant").strip()
        email = str(payload.get("email") or f"{first_name.lower()}.{last_name.lower()}@candidates.example")
        phone = str(payload.get("phone") or "+14165550199")
        cid = c.next_id(ctx, "candidate", start=40003001)
        cand = {
            "id": cid,
            "first_name": first_name,
            "last_name": last_name,
            "company": payload.get("company"),
            "title": payload.get("title"),
            "created_at": now,
            "updated_at": now,
            "last_activity": now,
            "is_private": False,
            "photo_url": None,
            "attachments": [],
            "application_ids": [],
            "phone_numbers": [{"value": phone, "type": "mobile"}],
            "addresses": [{"value": str(payload.get("location") or "Toronto, ON, Canada"), "type": "home"}],
            "email_addresses": [{"value": email, "type": "personal"}],
            "website_addresses": [],
            "social_media_addresses": [],
            "recruiter": c.user_summary(actor),
            "coordinator": None,
            "can_email": True,
            "tags": list(payload.get("tags") or []),
            "applications": [],
            "educations": [],
            "employments": [],
            "custom_fields": {},
            "keyed_custom_fields": {},
        }
        ctx.store["candidates"].put(cand)
        c.ensure_activity_feed(ctx, cid)

        resume_text = str(
            payload.get("resume_text")
            or f"Resume for {first_name} {last_name} applying to {job['name']} at {ctx.world.org.name}."
        )
        pdf_bytes = make_pdf(
            f"{first_name} {last_name} - Resume",
            [resume_text],
            author=f"{first_name} {last_name}",
            created=ctx.clock.now(),
        )
        blob_key = ctx.store.blobs.put(pdf_bytes)
        att_id = c.next_id(ctx, "attachment", start=40009001)
        ctx.store["attachments"].put(
            {
                "id": att_id,
                "candidate_id": cid,
                "filename": f"{first_name}_{last_name}_Resume.pdf".replace(" ", "_"),
                "type": "resume",
                "content_type": MIME_PDF,
                "size": len(pdf_bytes),
                "blob_sha256": blob_key,
                "created_at": now,
            }
        )

    app_rec = await create_application_record(
        ctx,
        candidate=cand,
        job=job,
        actor=actor,
        source_id=payload.get("source_id"),
        initial_stage_id=payload.get("initial_stage_id"),
        answers=payload.get("answers"),
        custom_fields=payload.get("custom_fields"),
    )
    return {
        "candidate_id": cand["id"],
        "application": c.application_wire(None, ctx, app_rec),
    }


@PROVIDER.action("submit_scorecard")
def _submit_scorecard_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate an interviewer submitting a structured interview scorecard."""
    app_raw = payload.get("application_id")
    if app_raw is None:
        raise c.gh_error(400, "'application_id' is required.", field="application_id")
    aid = c.parse_int_id(app_raw, field="application_id")
    app_rec = ctx.store["applications"].get(str(aid))
    if app_rec is None:
        raise c.gh_error(404, f"Application {aid} not found.", field="application_id")

    iv_ident = payload.get("interviewer_id") or payload.get("user")
    interviewer = c.resolve_user(ctx, iv_ident) if iv_ident is not None else c.default_admin_user(ctx)
    if interviewer is None:
        raise c.gh_error(400, f"Unknown interviewer '{iv_ident}'.", field="interviewer_id")

    recommendation = str(payload.get("overall_recommendation") or "yes")
    sc = create_scorecard_record(
        ctx,
        app_rec=app_rec,
        interviewer=interviewer,
        overall_recommendation=recommendation,
        interview_name=str(payload.get("interview") or "Technical / Case Interview"),
        attributes=payload.get("attributes"),
        questions=payload.get("questions"),
        scheduled_interview_id=(
            c.parse_int_id(payload["scheduled_interview_id"], field="scheduled_interview_id")
            if payload.get("scheduled_interview_id") is not None
            else None
        ),
    )
    return c.strip_internal(sc)


@PROVIDER.action("accept_offer")
async def _accept_offer_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate a candidate accepting an unresolved offer (hires application & dispatches webhook)."""
    offer_raw = payload.get("offer_id")
    if offer_raw is None:
        raise c.gh_error(400, "'offer_id' is required.", field="offer_id")
    oid = c.parse_int_id(offer_raw, field="offer_id")
    offer = ctx.store["offers"].get(str(oid))
    if offer is None:
        raise c.gh_error(404, f"Offer {oid} not found.", field="offer_id")
    if offer["status"] != "unresolved":
        raise c.gh_error(
            422, f"Offer {oid} has status '{offer['status']}' and cannot be accepted.", field="status"
        )

    app_rec = ctx.store["applications"].get(str(offer["application_id"]))
    if app_rec is None:
        raise c.gh_error(404, f"Application {offer['application_id']} not found.")
    actor = c.resolve_user(ctx, payload.get("actor")) or c.default_admin_user(ctx)
    if actor is None:
        raise c.gh_error(500, "No users available in store.")

    updated_app = await hire_application_record(
        ctx,
        app_rec,
        actor=actor,
        start_date=payload.get("start_date") or offer.get("starts_at"),
    )
    return {
        "offer": c.strip_internal(offer),
        "application": c.application_wire(None, ctx, updated_app),
    }


@PROVIDER.action("reject_application")
async def _reject_application_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate rejecting an application via the control plane."""
    app_raw = payload.get("application_id")
    if app_raw is None:
        raise c.gh_error(400, "'application_id' is required.", field="application_id")
    aid = c.parse_int_id(app_raw, field="application_id")
    app_rec = ctx.store["applications"].get(str(aid))
    if app_rec is None:
        raise c.gh_error(404, f"Application {aid} not found.", field="application_id")
    actor = c.resolve_user(ctx, payload.get("actor")) or c.default_admin_user(ctx)
    if actor is None:
        raise c.gh_error(500, "No users available in store.")

    updated = await reject_application_record(
        ctx,
        app_rec,
        actor=actor,
        rejection_reason_id=payload.get("rejection_reason_id"),
        notes=payload.get("notes"),
    )
    return c.application_wire(None, ctx, updated)
