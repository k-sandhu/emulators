"""Shared helpers for Greenhouse Harvest API v1, Public Job Board API, RBAC, pagination, and webhooks."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, ctx_url_for_host, external_base, url_for_host
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

DEFAULT_API_KEY = "gh_harvest_halcyon_local"
DEFAULT_ADMIN_WORLD_ID = "p035"  # Arjun Mehta (Director of Technology, site_admin=True)

VALID_JOB_STATUSES = ("open", "closed", "draft")
VALID_APP_STATUSES = ("active", "rejected", "hired")
VALID_OFFER_STATUSES = ("unresolved", "accepted", "rejected", "deprecated")
VALID_RECOMMENDATIONS = ("strong_yes", "yes", "no", "definitely_not")
VALID_WEBHOOK_EVENTS = (
    "candidate_hired",
    "candidate_stage_change",
    "application_updated",
    "offer_created",
)
DEFAULT_STAGE_NAMES = (
    "Application Review",
    "Recruiter Screen",
    "Technical / Case Interview",
    "Partner Panel",
    "Offer",
)


@dataclass(slots=True)
class AuthContext:
    """Resolved principal for a Harvest API request."""

    user: Record
    is_site_admin: bool
    via_api_key: bool = False


def gh_error(
    status: int,
    message: str,
    *,
    field: str = "base",
    errors: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    """Raise a Greenhouse Harvest error envelope: ``{"message": ..., "errors": [{"message": ..., "field": ...}]}``."""
    err_list = errors if errors is not None else [{"message": message, "field": field}]
    return EmulatorError(status, {"message": message, "errors": err_list}, headers=headers)


def strip_internal(record: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of ``record`` without ``_``-prefixed internal bookkeeping keys."""
    return {k: copy.deepcopy(v) for k, v in record.items() if not k.startswith("_")}


def next_id(ctx: ProviderContext, kind: str, start: int = 40000001) -> int:
    """Allocate the next deterministic integer ID for ``kind`` (snapshot/reset-safe)."""
    with ctx.store.lock:
        counters = ctx.store.meta.setdefault("counters", {})
        current = int(counters.get(kind, start - 1)) + 1
        counters[kind] = current
        return current


def parse_int_id(raw: Any, field: str = "id") -> int:
    """Parse a positive integer Greenhouse resource ID or raise a 400 Harvest error."""
    if isinstance(raw, bool):
        raise gh_error(400, f"Invalid integer for '{field}'.", field=field)
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise gh_error(400, f"Invalid integer for '{field}'.", field=field) from exc
    if val <= 0:
        raise gh_error(400, f"'{field}' must be a positive integer.", field=field)
    return val


def relative_path(request: Request) -> str:
    """Path relative to the provider app root (strips gateway mount ``root_path`` if present)."""
    raw = str(request.scope.get("path", request.url.path))
    root = str(request.scope.get("root_path", "")).rstrip("/")
    if root and raw.startswith(root + "/"):
        return raw[len(root) :]
    if root and raw == root:
        return "/"
    return raw


def paginate(
    request: Request,
    response: Response,
    items: list[Any],
    *,
    default_per_page: int = 100,
    max_per_page: int = 500,
) -> list[Any]:
    """Slice ``items`` using ``page``/``per_page`` and emit RFC 5988 ``Link`` headers."""
    q = request.query_params
    try:
        per_page = int(q.get("per_page", str(default_per_page)))
        page = int(q.get("page", "1"))
    except ValueError as exc:
        raise gh_error(400, "Invalid pagination parameters.", field="per_page") from exc
    if page < 1:
        raise gh_error(400, "Query parameter 'page' must be >= 1.", field="page")
    if per_page < 1 or per_page > max_per_page:
        raise gh_error(
            400,
            f"Query parameter 'per_page' must be between 1 and {max_per_page}.",
            field="per_page",
        )

    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    start = (page - 1) * per_page
    sliced = items[start : start + per_page]

    if total_pages > 1:
        base = external_base(request) + relative_path(request)
        params = dict(q)
        params["per_page"] = str(per_page)

        def page_url(p: int) -> str:
            qp = dict(params)
            qp["page"] = str(p)
            return f"{base}?{urlencode(qp)}"

        links: list[str] = []
        if page < total_pages:
            links.append(f'<{page_url(page + 1)}>; rel="next"')
        if page > 1:
            links.append(f'<{page_url(page - 1)}>; rel="prev"')
        links.append(f'<{page_url(total_pages)}>; rel="last"')
        if page > 1:
            links.append(f'<{page_url(1)}>; rel="first"')
        response.headers["Link"] = ", ".join(links)

    return sliced


def filter_by_timestamps(
    items: list[Record],
    request: Request,
    *,
    created_field: str = "created_at",
    updated_field: str = "updated_at",
) -> list[Record]:
    """Apply Greenhouse Harvest ``created_after``, ``created_before``, and ``updated_after`` filters."""
    q = request.query_params
    created_after = q.get("created_after")
    created_before = q.get("created_before")
    updated_after = q.get("updated_after")

    def _parse(name: str, raw: str | None) -> Any:
        if not raw:
            return None
        try:
            return parse_instant(raw)
        except ValueError as exc:
            raise gh_error(400, f"Invalid ISO-8601 timestamp for '{name}'.", field=name) from exc

    ca = _parse("created_after", created_after)
    cb = _parse("created_before", created_before)
    ua = _parse("updated_after", updated_after)

    if ca is None and cb is None and ua is None:
        return items

    out: list[Record] = []
    for rec in items:
        c_val = rec.get(created_field)
        u_val = rec.get(updated_field) or c_val
        if ca is not None and (not c_val or parse_instant(str(c_val)) < ca):
            continue
        if cb is not None and (not c_val or parse_instant(str(c_val)) > cb):
            continue
        if ua is not None and (not u_val or parse_instant(str(u_val)) < ua):
            continue
        out.append(rec)
    return out


# -- Users ---------------------------------------------------------------------


def resolve_user(ctx: ProviderContext, identifier: Any) -> Record | None:
    """Resolve a Greenhouse user by numeric id, world person id, email, employee_id, or username."""
    if identifier is None:
        return None
    needle = str(identifier).strip()
    if not needle:
        return None
    lower = needle.lower()
    direct = ctx.store["users"].get(needle)
    if direct is not None:
        return direct
    for user in ctx.store["users"]:
        if (
            str(user["id"]) == needle
            or str(user.get("_world_id") or "") == needle
            or str(user.get("employee_id") or "").lower() == lower
            or str(user.get("primary_email_address") or "").lower() == lower
            or str(user.get("_username") or "").lower() == lower
            or any(str(e).lower() == lower for e in user.get("emails") or ())
        ):
            return user
    return None


def default_admin_user(ctx: ProviderContext) -> Record | None:
    """Return the default Site Admin user (``p035``, or first site_admin/user in store)."""
    user = resolve_user(ctx, DEFAULT_ADMIN_WORLD_ID)
    if user is not None:
        return user
    for candidate in ctx.store["users"]:
        if candidate.get("site_admin"):
            return candidate
    users = ctx.store["users"].values()
    return users[0] if users else None


def user_summary(user: Record, *, responsible: bool | None = None) -> dict[str, Any]:
    """Embedded Greenhouse user reference used in hiring teams, notes, and scorecards."""
    out: dict[str, Any] = {
        "id": user["id"],
        "first_name": user["first_name"],
        "last_name": user["last_name"],
        "name": user["name"],
        "employee_id": user.get("employee_id"),
    }
    if responsible is not None:
        out["responsible"] = responsible
    return out


def user_wire(user: Record) -> dict[str, Any]:
    return strip_internal(user)


# -- Fail-closed RBAC / ACLs ---------------------------------------------------


def job_hiring_team_ids(job: Record) -> set[int]:
    """Return all Greenhouse user IDs on a job's ``hiring_team``."""
    team = job.get("hiring_team") or {}
    ids: set[int] = set()
    for role in ("hiring_managers", "recruiters", "coordinators", "sourcers"):
        for member in team.get(role) or ():
            if isinstance(member, dict) and member.get("id") is not None:
                ids.add(int(member["id"]))
    return ids


def is_on_job_hiring_team(user: Record, job: Record) -> bool:
    return int(user["id"]) in job_hiring_team_ids(job)


def is_hiring_manager_or_job_admin(ctx: ProviderContext, user: Record) -> bool:
    """True when ``user`` belongs to at least one job's ``hiring_team``."""
    uid = int(user["id"])
    return any(uid in job_hiring_team_ids(job) for job in ctx.store["jobs"])


def _app_jobs(ctx: ProviderContext, app_rec: Record) -> list[Record]:
    jobs: list[Record] = []
    for jref in app_rec.get("jobs") or ():
        jid = jref["id"] if isinstance(jref, dict) else jref
        job = ctx.store["jobs"].get(str(jid))
        if job is not None:
            jobs.append(job)
    return jobs


def is_interviewer_for_application(ctx: ProviderContext, user: Record, application_id: int) -> bool:
    uid = int(user["id"])
    for iv in ctx.store["scheduled_interviews"]:
        if int(iv["application_id"]) != int(application_id):
            continue
        if (iv.get("organizer") or {}).get("id") == uid:
            return True
        for iv_user in iv.get("interviewers") or ():
            if int(iv_user["id"]) == uid:
                return True
    for sc in ctx.store["scorecards"]:
        if int(sc["application_id"]) != int(application_id):
            continue
        if (sc.get("interviewer") or {}).get("id") == uid or (sc.get("submitted_by") or {}).get("id") == uid:
            return True
    return False


def is_interviewer_for_job(ctx: ProviderContext, user: Record, job_id: int) -> bool:
    jid = int(job_id)
    for app_rec in ctx.store["applications"]:
        job_ids = {int(j["id"]) for j in (app_rec.get("jobs") or ()) if isinstance(j, dict) and "id" in j}
        if jid in job_ids and is_interviewer_for_application(ctx, user, int(app_rec["id"])):
            return True
    return False


def can_read_job(ctx: ProviderContext, auth: AuthContext, job: Record) -> bool:
    """Fail-closed read ACL for a job.

    * Site Admins: all jobs (including confidential).
    * Confidential jobs: ONLY Site Admins or users in ``job.hiring_team``.
    * Non-confidential jobs: Hiring Managers/Job Admins (on any hiring team), or interviewers for that job.
    """
    if auth.is_site_admin:
        return True
    if job.get("confidential"):
        return is_on_job_hiring_team(auth.user, job)
    if is_hiring_manager_or_job_admin(ctx, auth.user):
        return True
    return is_interviewer_for_job(ctx, auth.user, int(job["id"]))


def can_manage_job(ctx: ProviderContext, auth: AuthContext, job: Record) -> bool:
    """Fail-closed write/management ACL for a job (Site Admin or member of ``job.hiring_team``)."""
    del ctx
    if auth.is_site_admin:
        return True
    return is_on_job_hiring_team(auth.user, job)


def _candidate_jobs(ctx: ProviderContext, apps: list[Record]) -> list[Record]:
    """Return unique job records across all applications for a candidate."""
    jobs: list[Record] = []
    seen: set[int] = set()
    for app_rec in apps:
        for job in _app_jobs(ctx, app_rec):
            jid = int(job["id"])
            if jid not in seen:
                seen.add(jid)
                jobs.append(job)
    return jobs


def _can_access_confidential_jobs(auth: AuthContext, jobs: list[Record]) -> bool:
    """Fail-closed check: caller must be on the hiring team of every confidential job in ``jobs``."""
    if auth.is_site_admin:
        return True
    return all(is_on_job_hiring_team(auth.user, j) for j in jobs if j.get("confidential"))


def _can_access_candidate_confidential_jobs(
    ctx: ProviderContext, auth: AuthContext, candidate_id: int
) -> bool:
    """Fail-closed check across all of a candidate's applications for confidential jobs."""
    if auth.is_site_admin:
        return True
    jobs = _candidate_jobs(ctx, candidate_applications(ctx, candidate_id))
    return _can_access_confidential_jobs(auth, jobs)


def can_read_application(ctx: ProviderContext, auth: AuthContext, app_rec: Record) -> bool:
    """Fail-closed read ACL for an application."""
    if auth.is_site_admin:
        return True
    cid = int(app_rec["candidate_id"])
    if not _can_access_candidate_confidential_jobs(ctx, auth, cid):
        return False
    jobs = _app_jobs(ctx, app_rec)
    if not jobs:
        cand = ctx.store["candidates"].get(str(cid))
        if cand is not None and cand.get("is_private"):
            recruiter = cand.get("recruiter") or {}
            coordinator = cand.get("coordinator") or {}
            return int(auth.user["id"]) in {recruiter.get("id"), coordinator.get("id")}
        return is_hiring_manager_or_job_admin(ctx, auth.user)
    if any(j.get("confidential") for j in jobs):
        return _can_access_confidential_jobs(auth, jobs)
    cand = ctx.store["candidates"].get(str(cid))
    if cand is not None and cand.get("is_private"):
        recruiter = cand.get("recruiter") or {}
        coordinator = cand.get("coordinator") or {}
        if int(auth.user["id"]) in {recruiter.get("id"), coordinator.get("id")}:
            return True
        return any(is_on_job_hiring_team(auth.user, j) for j in jobs)
    if is_hiring_manager_or_job_admin(ctx, auth.user):
        return True
    return is_interviewer_for_application(ctx, auth.user, int(app_rec["id"])) or any(
        is_interviewer_for_job(ctx, auth.user, int(j["id"])) for j in jobs
    )


def can_manage_application(ctx: ProviderContext, auth: AuthContext, app_rec: Record) -> bool:
    """Fail-closed mutation ACL for pipeline transitions, hiring, rejection, and offers."""
    if auth.is_site_admin:
        return True
    if not _can_access_candidate_confidential_jobs(ctx, auth, int(app_rec["candidate_id"])):
        return False
    jobs = _app_jobs(ctx, app_rec)
    if not _can_access_confidential_jobs(auth, jobs):
        return False
    return any(is_on_job_hiring_team(auth.user, j) for j in jobs)


def candidate_applications(ctx: ProviderContext, candidate_id: int) -> list[Record]:
    cid = int(candidate_id)
    return [a for a in ctx.store["applications"] if int(a["candidate_id"]) == cid]


def can_read_candidate(ctx: ProviderContext, auth: AuthContext, cand: Record) -> bool:
    """Fail-closed read ACL for a candidate. Never leaks confidential or private candidates."""
    if auth.is_site_admin:
        return True
    apps = candidate_applications(ctx, int(cand["id"]))
    if apps:
        jobs = _candidate_jobs(ctx, apps)
        if any(j.get("confidential") for j in jobs):
            return _can_access_confidential_jobs(auth, jobs)
        if cand.get("is_private"):
            recruiter = cand.get("recruiter") or {}
            coordinator = cand.get("coordinator") or {}
            if int(auth.user["id"]) in {recruiter.get("id"), coordinator.get("id")}:
                return True
            return any(is_on_job_hiring_team(auth.user, j) for j in jobs)
        return any(can_read_application(ctx, auth, a) for a in apps)
    # Prospect with no applications yet:
    if cand.get("is_private"):
        recruiter = cand.get("recruiter") or {}
        coordinator = cand.get("coordinator") or {}
        return int(auth.user["id"]) in {recruiter.get("id"), coordinator.get("id")}
    return is_hiring_manager_or_job_admin(ctx, auth.user)


def can_manage_candidate(ctx: ProviderContext, auth: AuthContext, cand: Record) -> bool:
    """Fail-closed edit ACL for a candidate."""
    if auth.is_site_admin:
        return True
    apps = candidate_applications(ctx, int(cand["id"]))
    if apps:
        jobs = _candidate_jobs(ctx, apps)
        if not _can_access_confidential_jobs(auth, jobs):
            return False
        return any(can_manage_application(ctx, auth, a) for a in apps)
    if cand.get("is_private"):
        recruiter = cand.get("recruiter") or {}
        return int(auth.user["id"]) == recruiter.get("id")
    return is_hiring_manager_or_job_admin(ctx, auth.user)


def can_read_interview(ctx: ProviderContext, auth: AuthContext, iv: Record) -> bool:
    """Fail-closed read ACL for a scheduled interview."""
    if auth.is_site_admin:
        return True
    app_rec = ctx.store["applications"].get(str(iv["application_id"]))
    if app_rec is None:
        return False
    if not _can_access_candidate_confidential_jobs(ctx, auth, int(app_rec["candidate_id"])):
        return False
    jobs = _app_jobs(ctx, app_rec)
    if any(j.get("confidential") for j in jobs):
        return _can_access_confidential_jobs(auth, jobs)
    if any(is_on_job_hiring_team(auth.user, j) for j in jobs):
        return True
    uid = int(auth.user["id"])
    if (iv.get("organizer") or {}).get("id") == uid:
        return True
    return any(int(u["id"]) == uid for u in (iv.get("interviewers") or ()))


def can_read_scorecard(ctx: ProviderContext, auth: AuthContext, sc: Record) -> bool:
    """Fail-closed read ACL for a scorecard."""
    if auth.is_site_admin:
        return True
    app_rec = ctx.store["applications"].get(str(sc["application_id"]))
    if app_rec is None:
        return False
    if not _can_access_candidate_confidential_jobs(ctx, auth, int(app_rec["candidate_id"])):
        return False
    jobs = _app_jobs(ctx, app_rec)
    if any(j.get("confidential") for j in jobs):
        return _can_access_confidential_jobs(auth, jobs)
    if any(is_on_job_hiring_team(auth.user, j) for j in jobs):
        return True
    uid = int(auth.user["id"])
    return (sc.get("interviewer") or {}).get("id") == uid or (sc.get("submitted_by") or {}).get("id") == uid


def can_read_offer(ctx: ProviderContext, auth: AuthContext, offer: Record) -> bool:
    """Fail-closed read ACL for an offer: ONLY Site Admins or ``hiring_team`` of that offer's job."""
    if auth.is_site_admin:
        return True
    app_rec = ctx.store["applications"].get(str(offer["application_id"]))
    if app_rec is None:
        return False
    return can_manage_application(ctx, auth, app_rec)


def can_read_note(ctx: ProviderContext, auth: AuthContext, cand: Record, note: Record) -> bool:
    """Private notes are visible only to Site Admins, the note author, or hiring team across all jobs."""
    if auth.is_site_admin:
        return True
    if not can_read_candidate(ctx, auth, cand):
        return False
    is_priv = bool(note.get("private")) or note.get("visibility") in ("private", "admin_only")
    if not is_priv:
        return True
    if note.get("visibility") == "admin_only":
        return False
    author_id = (note.get("user") or {}).get("id")
    if author_id is not None and int(author_id) == int(auth.user["id"]):
        return True
    apps = candidate_applications(ctx, int(cand["id"]))
    if apps:
        return all(can_manage_application(ctx, auth, a) for a in apps)
    recruiter = cand.get("recruiter") or {}
    return recruiter.get("id") is not None and int(auth.user["id"]) == int(recruiter["id"])


# -- Wire projections ----------------------------------------------------------


def attachment_url(request: Request | None, ctx: ProviderContext, candidate_id: int, att_id: int) -> str:
    path = f"/v1/candidates/{candidate_id}/attachments/{att_id}"
    if request is not None:
        return url_for_host(request, ctx, "harvest.greenhouse.io", path)
    return ctx_url_for_host(ctx, "harvest.greenhouse.io", path)


def attachment_wire(request: Request | None, ctx: ProviderContext, att: Record) -> dict[str, Any]:
    return {
        "id": att["id"],
        "filename": att["filename"],
        "url": attachment_url(request, ctx, int(att["candidate_id"]), int(att["id"])),
        "type": att["type"],
        "created_at": att["created_at"],
    }


def candidate_attachments_wire(
    request: Request | None, ctx: ProviderContext, candidate_id: int
) -> list[dict[str, Any]]:
    cid = int(candidate_id)
    atts = [a for a in ctx.store["attachments"] if int(a["candidate_id"]) == cid]
    return [attachment_wire(request, ctx, a) for a in atts]


def job_wire(ctx: ProviderContext, job: Record) -> dict[str, Any]:
    """Render a job record in Greenhouse Harvest wire shape."""
    out = strip_internal(job)
    out["departments"] = [
        strip_internal(d)
        for did in (job.get("_department_ids") or ())
        if (d := ctx.store["departments"].get(str(did))) is not None
    ]
    out["offices"] = [
        strip_internal(o)
        for oid in (job.get("_office_ids") or ())
        if (o := ctx.store["offices"].get(str(oid))) is not None
    ]
    return out


def application_wire(request: Request | None, ctx: ProviderContext, app_rec: Record) -> dict[str, Any]:
    """Render an application record in Greenhouse Harvest wire shape."""
    out = strip_internal(app_rec)
    out["attachments"] = candidate_attachments_wire(request, ctx, int(app_rec["candidate_id"]))
    return out


def candidate_wire(
    request: Request | None,
    ctx: ProviderContext,
    auth: AuthContext,
    cand: Record,
) -> dict[str, Any]:
    """Render a candidate record in Greenhouse Harvest wire shape, filtered by caller ACL."""
    out = strip_internal(cand)
    apps = [a for a in candidate_applications(ctx, int(cand["id"])) if can_read_application(ctx, auth, a)]
    out["application_ids"] = [int(a["id"]) for a in apps]
    out["applications"] = [application_wire(request, ctx, a) for a in apps]
    out["attachments"] = candidate_attachments_wire(request, ctx, int(cand["id"]))
    return out


def board_job_wire(
    request: Request,
    ctx: ProviderContext,
    job: Record,
    *,
    include_content: bool = False,
) -> dict[str, Any]:
    """Render a public open non-confidential job in Greenhouse Job Board API wire shape."""
    slug = ctx.world.org.slug
    offices = [
        o for oid in (job.get("_office_ids") or ()) if (o := ctx.store["offices"].get(str(oid))) is not None
    ]
    departments = [
        d
        for did in (job.get("_department_ids") or ())
        if (d := ctx.store["departments"].get(str(did))) is not None
    ]
    loc_name = ", ".join(o["name"] for o in offices) if offices else "Remote"
    out: dict[str, Any] = {
        "absolute_url": url_for_host(request, ctx, "app.greenhouse.io", f"/{slug}/jobs/{job['id']}"),
        "data_compliance": [
            {
                "type": "gdpr",
                "requires_consent": False,
                "requires_processing_consent": False,
                "requires_retention_consent": False,
                "retention_period": None,
            }
        ],
        "internal_job_id": job["id"],
        "location": {"name": loc_name},
        "metadata": None,
        "id": job["id"],
        "updated_at": job["updated_at"],
        "requisition_id": job.get("requisition_id"),
        "title": job["name"],
        "company_name": ctx.world.org.name,
        "first_published": job.get("opened_at") or job["created_at"],
        "departments": [
            {
                "id": d["id"],
                "name": d["name"],
                "child_ids": list(d.get("child_ids") or ()),
                "parent_id": d.get("parent_id"),
            }
            for d in departments
        ],
        "offices": [
            {
                "id": o["id"],
                "name": o["name"],
                "location": (o.get("location") or {}).get("name"),
                "child_ids": list(o.get("child_ids") or ()),
                "parent_id": o.get("parent_id"),
            }
            for o in offices
        ],
    }
    if include_content:
        out["content"] = job.get("_board_html") or job.get("notes") or f"<p>{job['name']}</p>"
    return out


# -- Activity feeds & Webhooks -------------------------------------------------


def ensure_activity_feed(ctx: ProviderContext, candidate_id: int) -> Record:
    feed = ctx.store["activity_feeds"].get(str(candidate_id))
    if feed is None:
        feed = {
            "id": int(candidate_id),
            "candidate_id": int(candidate_id),
            "notes": [],
            "emails": [],
            "activities": [],
        }
        ctx.store["activity_feeds"].put(feed)
    return feed


def append_activity(
    ctx: ProviderContext,
    candidate_id: int,
    subject: str,
    body: str,
    actor: Record | None,
    *,
    created_at: str | None = None,
) -> Record:
    feed = ensure_activity_feed(ctx, candidate_id)
    entry: Record = {
        "id": next_id(ctx, "activity", start=40009601),
        "created_at": created_at or isoformat_z(ctx.clock.now()),
        "subject": subject,
        "body": body,
        "user": user_summary(actor) if actor is not None else None,
    }
    feed["activities"].append(entry)
    return entry


def append_note(
    ctx: ProviderContext,
    candidate_id: int,
    body: str,
    actor: Record,
    *,
    visibility: str = "public",
    private: bool | None = None,
    created_at: str | None = None,
) -> Record:
    feed = ensure_activity_feed(ctx, candidate_id)
    vis = visibility if visibility in ("public", "private", "admin_only") else "public"
    is_private = (vis != "public") if private is None else bool(private)
    if is_private and vis == "public":
        vis = "private"
    note: Record = {
        "id": next_id(ctx, "note", start=40009501),
        "created_at": created_at or isoformat_z(ctx.clock.now()),
        "user": user_summary(actor),
        "body": body,
        "visibility": vis,
        "private": is_private,
    }
    feed["notes"].append(note)
    return note


def _webhook_matches(hook: Record, action: str) -> bool:
    if hook.get("disabled"):
        return False
    events = hook.get("events")
    if isinstance(events, list) and events:
        return "*" in events or "all" in events or action in events
    ev = str(hook.get("event") or "")
    return ev in ("*", "all", action)


async def dispatch_webhooks(
    ctx: ProviderContext,
    action: str,
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    """Deliver a signed Greenhouse webhook envelope to every active matching subscription."""
    envelope = {"action": action, "payload": payload}
    body = json.dumps(envelope, separators=(",", ":"), sort_keys=False).encode("utf-8")
    deliveries: list[dict[str, Any]] = []
    for hook in ctx.store["webhooks"]:
        if not _webhook_matches(hook, action):
            continue
        secret = str(hook.get("_secret_key") or hook.get("secret_key") or "")

        def _sign(raw: bytes, _attempt: int, key: str = secret) -> dict[str, str]:
            return {"Signature": f"sha256 {hmac_sha256_hex(key, raw)}"}

        rec = await ctx.webhooks.deliver(
            str(hook["endpoint"]),
            body,
            event_type=action,
            sign=_sign,
            metadata={"webhook_id": hook["id"], "action": action},
        )
        deliveries.append(rec)
    return deliveries
