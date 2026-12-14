"""REST API v2 incident lifecycle routes and Events API v2 (``POST /v2/enqueue``)."""

from __future__ import annotations

import copy
from datetime import timedelta

from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.pagerduty.common import (
    API_HOST,
    VALID_EVENT_ACTIONS,
    VALID_EVENT_SEVERITIES,
    VALID_INCIDENT_STATUSES,
    VALID_URGENCIES,
    emit_webhook_v3,
    escalation_policy_ref,
    get_list_param,
    html_url,
    incident_ref,
    log_entry_ref,
    new_pd_id,
    paginate_envelope,
    parse_optional_instant,
    parse_pagination,
    raise_events_error,
    raise_pd_error,
    render_wire,
    require_auth,
    require_write,
    resolve_actor,
    resolve_policy_assignees,
    service_ref,
    user_ref,
)
from emulators.providers.pagerduty.seed import refresh_service_status


def _next_incident_number(ctx: ProviderContext) -> int:
    num = int(ctx.store.meta.get("next_incident_number", 1))
    ctx.store.meta["next_incident_number"] = num + 1
    return num


def _recompute_alert_counts(ctx: ProviderContext, incident: Record) -> None:
    inc_id = incident["id"]
    alerts = [a for a in ctx.store["alerts"] if a.get("_incident_id") == inc_id]
    triggered = sum(1 for a in alerts if a.get("status") != "resolved")
    resolved = sum(1 for a in alerts if a.get("status") == "resolved")
    incident["alert_counts"] = {
        "all": len(alerts),
        "triggered": triggered,
        "resolved": resolved,
    }


def _append_log_entry(
    ctx: ProviderContext,
    incident: Record,
    *,
    entry_type: str,
    summary: str,
    agent: Record,
    channel: Record | None = None,
    created_at: str | None = None,
    extra: Record | None = None,
) -> Record:
    now_iso = created_at or isoformat_z(ctx.clock.now())
    le_id = new_pd_id(ctx, "R", 14)
    inc_id = incident["id"]
    entry: Record = {
        "id": le_id,
        "type": entry_type,
        "summary": summary,
        "self": f"https://{API_HOST}/log_entries/{le_id}",
        "html_url": html_url(f"/incidents/{inc_id}/log_entries/{le_id}"),
        "created_at": now_iso,
        "agent": copy.deepcopy(agent),
        "channel": channel or {"type": "api"},
        "service": copy.deepcopy(incident["service"]),
        "incident": incident_ref(incident),
        "teams": copy.deepcopy(incident.get("teams") or []),
        "_incident_id": inc_id,
    }
    if extra:
        entry.update(extra)
    ctx.store["log_entries"].put(entry)
    return entry


def check_snooze_expiry(ctx: ProviderContext, incident: Record) -> None:
    """If a snoozed incident's snooze timer has elapsed on ``ctx.clock``, re-trigger it."""
    if incident.get("status") != "acknowledged":
        return
    snoozed_until = incident.get("_snoozed_until")
    if not snoozed_until:
        return
    if ctx.clock.now() >= parse_instant(str(snoozed_until)):
        now_iso = isoformat_z(ctx.clock.now())
        incident["status"] = "triggered"
        incident["acknowledgements"] = []
        incident["_snoozed_until"] = None
        incident["last_status_change_at"] = now_iso
        incident["updated_at"] = now_iso
        _append_log_entry(
            ctx,
            incident,
            entry_type="unacknowledge_log_entry",
            summary="Snooze expired; incident re-triggered",
            agent=copy.deepcopy(incident["service"]),
            channel={"type": "timeout"},
            created_at=now_iso,
        )


def find_service_by_routing_key(ctx: ProviderContext, routing_key: str) -> tuple[Record, Record] | None:
    """Locate ``(service, integration)`` matching an Events API v2 ``routing_key``."""
    for svc in ctx.store["services"]:
        for integ in svc.get("integrations") or []:
            if integ.get("integration_key") == routing_key:
                return svc, integ
    return None


def find_open_incident_by_dedup(ctx: ProviderContext, service_id: str, dedup_key: str) -> Record | None:
    for inc in ctx.store["incidents"]:
        if (
            (inc.get("service") or {}).get("id") == service_id
            and inc.get("incident_key") == dedup_key
            and inc.get("status") in ("triggered", "acknowledged")
        ):
            return inc
    # Also check alerts merged into an open incident
    for alert in ctx.store["alerts"]:
        if (
            alert.get("_service_id") == service_id
            and alert.get("alert_key") == dedup_key
            and alert.get("status") != "resolved"
        ):
            inc = ctx.store["incidents"].get(alert.get("_incident_id"))
            if inc is not None and inc.get("status") in ("triggered", "acknowledged"):
                return inc
    return None


async def create_incident_record(
    ctx: ProviderContext,
    *,
    service: Record,
    title: str,
    urgency: str = "high",
    details: str = "",
    dedup_key: str | None = None,
    escalation_policy: Record | None = None,
    explicit_assignments: list[Record] | None = None,
    actor_ref: Record | None = None,
    channel: Record | None = None,
    alert_payload: Record | None = None,
    alert_severity: str = "error",
    request: Request | None = None,
) -> tuple[Record, Record | None]:
    """Create a new incident (plus optional alert, trigger log entry, and ``incident.triggered`` webhook)."""
    now = ctx.clock.now()
    now_iso = isoformat_z(now)
    inc_num = _next_incident_number(ctx)
    inc_id = new_pd_id(ctx, "Q", 14)

    ep_rec = escalation_policy or ctx.store["escalation_policies"].get(service["escalation_policy"]["id"])
    ep_ref = (
        escalation_policy_ref(ep_rec) if ep_rec is not None else copy.deepcopy(service["escalation_policy"])
    )

    if explicit_assignments:
        assignments = [{"at": now_iso, "assignee": copy.deepcopy(u)} for u in explicit_assignments]
        assigned_via = "direct_assignment"
    else:
        assignees = resolve_policy_assignees(ctx, ep_ref["id"], level=1, at=now)
        assignments = [{"at": now_iso, "assignee": u} for u in assignees]
        assigned_via = "escalation_policy"

    agent = actor_ref or service_ref(service)
    summary = f"[#{inc_num}] {title}"
    inc_key = dedup_key or ctx.ids.hex(32)

    inc_rec: Record = {
        "id": inc_id,
        "type": "incident",
        "incident_number": inc_num,
        "title": title,
        "summary": summary,
        "description": title,
        "created_at": now_iso,
        "updated_at": now_iso,
        "status": "triggered",
        "incident_key": inc_key,
        "urgency": urgency,
        "service": service_ref(service),
        "escalation_policy": ep_ref,
        "teams": copy.deepcopy(service.get("teams") or []),
        "assignments": assignments,
        "assigned_via": assigned_via,
        "last_status_change_at": now_iso,
        "last_status_change_by": copy.deepcopy(agent),
        "first_trigger_log_entry": None,
        "alert_counts": {"all": 0, "triggered": 0, "resolved": 0},
        "is_mergeable": True,
        "priority": None,
        "body": {"type": "incident_body", "details": details},
        "acknowledgements": [],
        "resolved_at": None,
        "resolve_reason": None,
        "self": f"https://{API_HOST}/incidents/{inc_id}",
        "html_url": html_url(f"/incidents/{inc_id}"),
        "_escalation_level": 1,
        "_snoozed_until": None,
    }
    ctx.store["incidents"].put(inc_rec)

    trig_le = _append_log_entry(
        ctx,
        inc_rec,
        entry_type="trigger_log_entry",
        summary=f"Triggered on {service['name']}: {title}",
        agent=agent,
        channel=channel or {"type": "api", "summary": title},
        created_at=now_iso,
    )
    inc_rec["first_trigger_log_entry"] = log_entry_ref(trig_le)

    alert_rec: Record | None = None
    if alert_payload is not None:
        alert_id = new_pd_id(ctx, "R", 14)
        alert_rec = {
            "id": alert_id,
            "type": "alert",
            "summary": title,
            "self": f"https://{API_HOST}/incidents/{inc_id}/alerts/{alert_id}",
            "html_url": html_url(f"/alerts/{alert_id}"),
            "created_at": now_iso,
            "status": "triggered",
            "alert_key": inc_key,
            "service": service_ref(service),
            "incident": incident_ref(inc_rec),
            "severity": alert_severity,
            "suppressed": False,
            "body": {
                "type": "alert_body",
                "contexts": alert_payload.get("_contexts", []),
                "details": {k: v for k, v in alert_payload.items() if not k.startswith("_")},
            },
            "_incident_id": inc_id,
            "_service_id": service["id"],
        }
        ctx.store["alerts"].put(alert_rec)
        _recompute_alert_counts(ctx, inc_rec)

    refresh_service_status(ctx, service["id"])
    await emit_webhook_v3(
        ctx,
        "incident.triggered",
        incident=inc_rec,
        agent=agent,
        request=request,
    )
    return inc_rec, alert_rec


async def escalate_incident_record(
    ctx: ProviderContext,
    incident: Record,
    *,
    target_level: int | None = None,
    agent: Record | None = None,
    request: Request | None = None,
) -> Record:
    """Escalate an open incident to ``target_level`` (or next level) on its escalation policy."""
    check_snooze_expiry(ctx, incident)
    if incident.get("status") == "resolved":
        raise raise_pd_error(
            400,
            "Invalid Input Provided",
            errors=["Cannot escalate a resolved incident."],
        )

    ep_id = (incident.get("escalation_policy") or {}).get("id")
    policy = ctx.store["escalation_policies"].get(ep_id)
    if policy is None:
        raise raise_pd_error(
            404,
            "Escalation Policy Not Found",
            code=2100,
            errors=[f"Escalation policy '{ep_id}' not found."],
        )

    rules = policy.get("escalation_rules") or []
    current_level = int(incident.get("_escalation_level") or 1)
    next_level = int(target_level) if target_level is not None else current_level + 1
    if next_level < 1 or next_level > len(rules):
        raise raise_pd_error(
            400,
            "Invalid Input Provided",
            errors=[
                f"Escalation level {next_level} is out of range for policy '{policy['name']}' "
                f"(valid: 1..{len(rules)})."
            ],
        )

    now = ctx.clock.now()
    now_iso = isoformat_z(now)
    assignees = resolve_policy_assignees(ctx, policy["id"], level=next_level, at=now)
    incident["_escalation_level"] = next_level
    incident["status"] = "triggered"
    incident["acknowledgements"] = []
    incident["_snoozed_until"] = None
    incident["assignments"] = [{"at": now_iso, "assignee": u} for u in assignees]
    incident["assigned_via"] = "escalation_policy"
    incident["last_status_change_at"] = now_iso
    incident["updated_at"] = now_iso
    actor = agent or escalation_policy_ref(policy)
    incident["last_status_change_by"] = copy.deepcopy(actor)

    _append_log_entry(
        ctx,
        incident,
        entry_type="escalate_log_entry",
        summary=f"Escalated to level {next_level} ({', '.join(u['summary'] for u in assignees)})",
        agent=actor,
        channel={"type": "timeout" if agent is None else "api"},
        created_at=now_iso,
        extra={"assignees": copy.deepcopy(assignees)},
    )
    refresh_service_status(ctx, incident["service"]["id"])
    await emit_webhook_v3(
        ctx,
        "incident.escalated",
        incident=incident,
        agent=actor,
        request=request,
    )
    return incident


async def apply_incident_update(
    ctx: ProviderContext,
    incident: Record,
    changes: Record,
    *,
    actor_ref: Record,
    request: Request | None = None,
) -> Record:
    """Apply a single incident update payload (used by ``PUT /incidents/{id}`` and ``PUT /incidents``)."""
    check_snooze_expiry(ctx, incident)
    now_iso = isoformat_z(ctx.clock.now())
    old_status = incident["status"]

    if changes.get("title"):
        new_title = str(changes["title"]).strip()
        incident["title"] = new_title
        incident["description"] = new_title
        incident["summary"] = f"[#{incident['incident_number']}] {new_title}"
        incident["updated_at"] = now_iso

    if "urgency" in changes and changes["urgency"] is not None:
        urg = str(changes["urgency"])
        if urg not in VALID_URGENCIES:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=[f"Invalid urgency '{urg}'. Must be 'high' or 'low'."]
            )
        incident["urgency"] = urg
        incident["updated_at"] = now_iso

    if "escalation_policy" in changes and isinstance(changes["escalation_policy"], dict):
        ep_id = str(changes["escalation_policy"].get("id") or "")
        ep = ctx.store["escalation_policies"].get(ep_id)
        if ep is None:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=[f"Escalation policy '{ep_id}' not found."]
            )
        incident["escalation_policy"] = escalation_policy_ref(ep)
        incident["updated_at"] = now_iso

    if "escalation_level" in changes and changes["escalation_level"] is not None:
        await escalate_incident_record(
            ctx,
            incident,
            target_level=int(changes["escalation_level"]),
            agent=actor_ref,
            request=request,
        )

    if "assignments" in changes and isinstance(changes["assignments"], list):
        if incident["status"] == "resolved":
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["Cannot reassign a resolved incident."]
            )
        new_assignments: list[Record] = []
        for item in changes["assignments"]:
            assignee = item.get("assignee") if isinstance(item, dict) else None
            if not isinstance(assignee, dict) or not assignee.get("id"):
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=["Each assignment must include 'assignee.id'."]
                )
            u = ctx.store["users"].get(str(assignee["id"]))
            if u is None:
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=[f"Assignee user '{assignee['id']}' not found."]
                )
            new_assignments.append({"at": now_iso, "assignee": user_ref(u)})
        incident["assignments"] = new_assignments
        incident["assigned_via"] = "direct_assignment"
        incident["updated_at"] = now_iso
        _append_log_entry(
            ctx,
            incident,
            entry_type="assign_log_entry",
            summary=f"Assigned to {', '.join(a['assignee']['summary'] for a in new_assignments)}",
            agent=actor_ref,
            channel={"type": "api"},
            created_at=now_iso,
            extra={"assignees": [copy.deepcopy(a["assignee"]) for a in new_assignments]},
        )

    if "status" in changes and changes["status"] is not None:
        new_status = str(changes["status"])
        if new_status not in VALID_INCIDENT_STATUSES:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=[
                    f"Invalid incident status '{new_status}'. Expected triggered, acknowledged, or resolved."
                ],
            )
        if old_status == "resolved" and new_status != "resolved":
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=["Incident is already resolved and cannot be reopened."],
            )

        if new_status == "acknowledged" and incident["status"] != "acknowledged":
            incident["status"] = "acknowledged"
            incident["acknowledgements"].append({"at": now_iso, "acknowledger": copy.deepcopy(actor_ref)})
            incident["last_status_change_at"] = now_iso
            incident["last_status_change_by"] = copy.deepcopy(actor_ref)
            incident["updated_at"] = now_iso
            _append_log_entry(
                ctx,
                incident,
                entry_type="acknowledge_log_entry",
                summary=f"Acknowledged by {actor_ref.get('summary', actor_ref['id'])}",
                agent=actor_ref,
                channel={"type": "api"},
                created_at=now_iso,
            )
            await emit_webhook_v3(
                ctx,
                "incident.acknowledged",
                incident=incident,
                agent=actor_ref,
                request=request,
            )

        elif new_status == "resolved" and incident["status"] != "resolved":
            incident["status"] = "resolved"
            incident["resolved_at"] = now_iso
            incident["assignments"] = []
            incident["acknowledgements"] = []
            incident["_snoozed_until"] = None
            incident["last_status_change_at"] = now_iso
            incident["last_status_change_by"] = copy.deepcopy(actor_ref)
            incident["updated_at"] = now_iso
            resolution_note = str(changes.get("resolution") or "").strip()
            for alert in ctx.store["alerts"]:
                if alert.get("_incident_id") == incident["id"]:
                    alert["status"] = "resolved"
            _recompute_alert_counts(ctx, incident)
            summary_txt = f"Resolved by {actor_ref.get('summary', actor_ref['id'])}"
            if resolution_note:
                summary_txt += f": {resolution_note}"
            _append_log_entry(
                ctx,
                incident,
                entry_type="resolve_log_entry",
                summary=summary_txt,
                agent=actor_ref,
                channel={"type": "api", "summary": resolution_note} if resolution_note else {"type": "api"},
                created_at=now_iso,
            )
            refresh_service_status(ctx, incident["service"]["id"])
            await emit_webhook_v3(
                ctx,
                "incident.resolved",
                incident=incident,
                agent=actor_ref,
                request=request,
            )

        elif new_status == "triggered" and incident["status"] == "acknowledged":
            incident["status"] = "triggered"
            incident["acknowledgements"] = []
            incident["_snoozed_until"] = None
            incident["last_status_change_at"] = now_iso
            incident["last_status_change_by"] = copy.deepcopy(actor_ref)
            incident["updated_at"] = now_iso
            _append_log_entry(
                ctx,
                incident,
                entry_type="unacknowledge_log_entry",
                summary=f"Unacknowledged by {actor_ref.get('summary', actor_ref['id'])}",
                agent=actor_ref,
                channel={"type": "api"},
                created_at=now_iso,
            )

    refresh_service_status(ctx, incident["service"]["id"])
    return incident


async def process_events_v2(
    ctx: ProviderContext,
    payload: Record,
    *,
    request: Request | None = None,
) -> tuple[Record, Record | None, Record | None]:
    """Execute Events API v2 enqueue logic. Returns ``(response_body, incident, alert)``."""
    routing_key = str(payload.get("routing_key") or "").strip()
    if not routing_key:
        raise raise_events_error(400, "Event object is invalid", errors=["'routing_key' is required."])

    found = find_service_by_routing_key(ctx, routing_key)
    if found is None:
        raise raise_events_error(
            400,
            "Event object is invalid",
            errors=[f"Invalid routing_key '{routing_key}'."],
        )
    svc, integ = found

    event_action = str(payload.get("event_action") or "").strip().lower()
    if event_action not in VALID_EVENT_ACTIONS:
        raise raise_events_error(
            400,
            "Event object is invalid",
            errors=[f"'event_action' must be one of: {', '.join(VALID_EVENT_ACTIONS)}."],
        )

    dedup_key = str(payload.get("dedup_key") or "").strip()
    now_iso = isoformat_z(ctx.clock.now())
    svc_actor = service_ref(svc)

    if event_action == "trigger":
        ev_payload = payload.get("payload")
        if not isinstance(ev_payload, dict):
            raise raise_events_error(
                400,
                "Event object is invalid",
                errors=["'payload' object is required for trigger events."],
            )
        summary = str(ev_payload.get("summary") or "").strip()
        source = str(ev_payload.get("source") or "").strip()
        severity = str(ev_payload.get("severity") or "").strip().lower()
        errs: list[str] = []
        if not summary:
            errs.append("'payload.summary' is required.")
        if not source:
            errs.append("'payload.source' is required.")
        if severity not in VALID_EVENT_SEVERITIES:
            errs.append(f"'payload.severity' must be one of: {', '.join(VALID_EVENT_SEVERITIES)}.")
        if errs:
            raise raise_events_error(400, "Event object is invalid", errors=errs)

        if not dedup_key:
            dedup_key = ctx.ids.hex(32)

        contexts: list[Record] = []
        for link in payload.get("links") or []:
            if isinstance(link, dict) and link.get("href"):
                contexts.append(
                    {"type": "link", "href": link["href"], "text": link.get("text", link["href"])}
                )
        for img in payload.get("images") or []:
            if isinstance(img, dict) and img.get("src"):
                contexts.append({"type": "image", "src": img["src"], "alt": img.get("alt", "")})

        alert_details: Record = {
            "summary": summary,
            "source": source,
            "severity": severity,
            "timestamp": ev_payload.get("timestamp") or now_iso,
            "_contexts": contexts,
        }
        for opt in ("component", "group", "class", "custom_details"):
            if opt in ev_payload and ev_payload[opt] is not None:
                alert_details[opt] = copy.deepcopy(ev_payload[opt])
        if payload.get("client"):
            alert_details["client"] = payload["client"]
        if payload.get("client_url"):
            alert_details["client_url"] = payload["client_url"]

        existing = find_open_incident_by_dedup(ctx, svc["id"], dedup_key)
        if existing is not None:
            check_snooze_expiry(ctx, existing)
            existing["updated_at"] = now_iso
            existing_alert = next(
                (
                    a
                    for a in ctx.store["alerts"]
                    if a.get("_incident_id") == existing["id"] and a.get("alert_key") == dedup_key
                ),
                None,
            )
            if existing_alert is not None:
                existing_alert["summary"] = summary
                existing_alert["severity"] = severity
                existing_alert["body"]["details"] = {
                    k: v for k, v in alert_details.items() if not k.startswith("_")
                }
                if contexts:
                    existing_alert["body"]["contexts"] = contexts
            resp = {
                "status": "success",
                "message": "Event processed",
                "dedup_key": dedup_key,
            }
            return resp, existing, existing_alert

        urgency = "high" if severity in ("critical", "error") else "low"
        custom_details = ev_payload.get("custom_details")
        details_text = f"Source: {source} | Severity: {severity}" + (
            f" | Details: {custom_details}" if custom_details else ""
        )
        inc, alert = await create_incident_record(
            ctx,
            service=svc,
            title=summary,
            urgency=urgency,
            details=details_text,
            dedup_key=dedup_key,
            actor_ref=svc_actor,
            channel={
                "type": "api",
                "summary": summary,
                "service": svc["name"],
                "integration": integ["name"],
            },
            alert_payload=alert_details,
            alert_severity=severity,
            request=request,
        )
        resp = {
            "status": "success",
            "message": "Event processed",
            "dedup_key": dedup_key,
        }
        return resp, inc, alert

    # acknowledge or resolve
    if not dedup_key:
        raise raise_events_error(
            400,
            "Event object is invalid",
            errors=[f"'dedup_key' is required for '{event_action}' events."],
        )

    existing = find_open_incident_by_dedup(ctx, svc["id"], dedup_key)
    if existing is not None:
        target_status = "acknowledged" if event_action == "acknowledge" else "resolved"
        await apply_incident_update(
            ctx,
            existing,
            {"status": target_status},
            actor_ref=svc_actor,
            request=request,
        )

    resp = {
        "status": "success",
        "message": "Event processed",
        "dedup_key": dedup_key,
    }
    return resp, existing, None


def register_incident_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Incidents CRUD & Bulk Update -----------------------------------------

    @app.get("/incidents")
    async def list_incidents(
        request: Request,
        incident_key: str | None = None,
        since: str | None = None,
        until: str | None = None,
        sort_by: str | None = None,
    ) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)

        statuses = set(get_list_param(request, "statuses"))
        service_ids = set(get_list_param(request, "service_ids"))
        team_ids = set(get_list_param(request, "team_ids"))
        user_ids = set(get_list_param(request, "user_ids"))
        urgencies = set(get_list_param(request, "urgencies"))

        since_dt = parse_optional_instant(since, "since")
        until_dt = parse_optional_instant(until, "until")

        incidents = list(ctx.store["incidents"].values())
        for inc in incidents:
            check_snooze_expiry(ctx, inc)

        if statuses:
            incidents = [i for i in incidents if i.get("status") in statuses]
        if service_ids:
            incidents = [i for i in incidents if (i.get("service") or {}).get("id") in service_ids]
        if team_ids:
            incidents = [i for i in incidents if any(t.get("id") in team_ids for t in i.get("teams") or [])]
        if user_ids:
            incidents = [
                i
                for i in incidents
                if any((a.get("assignee") or {}).get("id") in user_ids for a in i.get("assignments") or [])
            ]
        if urgencies:
            incidents = [i for i in incidents if i.get("urgency") in urgencies]
        if incident_key:
            incidents = [i for i in incidents if i.get("incident_key") == incident_key]
        if since_dt is not None:
            incidents = [i for i in incidents if parse_instant(i["created_at"]) >= since_dt]
        if until_dt is not None:
            incidents = [i for i in incidents if parse_instant(i["created_at"]) <= until_dt]

        sort_spec = (sort_by or "created_at:desc").lower()
        field, _, direction = sort_spec.partition(":")
        reverse = direction == "desc"
        if field == "incident_number":
            incidents.sort(key=lambda i: int(i.get("incident_number") or 0), reverse=reverse)
        elif field == "urgency":
            incidents.sort(key=lambda i: 0 if i.get("urgency") == "high" else 1, reverse=reverse)
        else:
            incidents.sort(key=lambda i: str(i.get("created_at") or ""), reverse=reverse)

        return paginate_envelope(
            "incidents",
            incidents,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.post("/incidents")
    async def create_incident(request: Request, payload: Record = Body(...)) -> JSONResponse:
        auth = require_auth(request, ctx)
        require_write(auth)
        actor = resolve_actor(request, ctx, auth)
        body = payload.get("incident") if isinstance(payload.get("incident"), dict) else payload

        title = str(body.get("title") or "").strip()
        if not title:
            raise raise_pd_error(400, "Invalid Input Provided", errors=["'incident.title' is required."])

        svc_input = body.get("service")
        if not isinstance(svc_input, dict) or not svc_input.get("id"):
            raise raise_pd_error(400, "Invalid Input Provided", errors=["'incident.service.id' is required."])
        svc = ctx.store["services"].get(str(svc_input["id"]))
        if svc is None:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=[f"Service '{svc_input['id']}' not found."]
            )

        urgency = str(body.get("urgency") or "high")
        if urgency not in VALID_URGENCIES:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=[f"Invalid urgency '{urgency}'. Must be 'high' or 'low'."],
            )

        ep_rec: Record | None = None
        if isinstance(body.get("escalation_policy"), dict) and body["escalation_policy"].get("id"):
            ep_id = str(body["escalation_policy"]["id"])
            ep_rec = ctx.store["escalation_policies"].get(ep_id)
            if ep_rec is None:
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=[f"Escalation policy '{ep_id}' not found."]
                )

        explicit_assignees: list[Record] | None = None
        if isinstance(body.get("assignments"), list) and body["assignments"]:
            explicit_assignees = []
            for item in body["assignments"]:
                assignee = item.get("assignee") if isinstance(item, dict) else None
                if not isinstance(assignee, dict) or not assignee.get("id"):
                    raise raise_pd_error(
                        400, "Invalid Input Provided", errors=["Each assignment needs 'assignee.id'."]
                    )
                u = ctx.store["users"].get(str(assignee["id"]))
                if u is None:
                    raise raise_pd_error(
                        400, "Invalid Input Provided", errors=[f"Assignee '{assignee['id']}' not found."]
                    )
                explicit_assignees.append(user_ref(u))

        inc_body = body.get("body")
        details = str(inc_body.get("details") or "") if isinstance(inc_body, dict) else ""

        inc_rec, _ = await create_incident_record(
            ctx,
            service=svc,
            title=title,
            urgency=urgency,
            details=details,
            dedup_key=str(body["incident_key"]) if body.get("incident_key") else None,
            escalation_policy=ep_rec,
            explicit_assignments=explicit_assignees,
            actor_ref=user_ref(actor),
            channel={"type": "api", "summary": title},
            request=request,
        )
        return JSONResponse({"incident": render_wire(inc_rec, request, ctx)}, status_code=201)

    @app.put("/incidents")
    async def bulk_update_incidents(request: Request, payload: Record = Body(...)) -> Record:
        auth = require_auth(request, ctx)
        require_write(auth)
        actor = resolve_actor(request, ctx, auth)
        items = payload.get("incidents")
        if not isinstance(items, list) or not items:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'incidents' must be a non-empty list."]
            )

        updated: list[Record] = []
        actor_ref = user_ref(actor)
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=["Each item in 'incidents' must include 'id'."]
                )
            inc = ctx.store["incidents"].get(str(item["id"]))
            if inc is None:
                raise raise_pd_error(
                    404, "Incident Not Found", code=2100, errors=[f"Incident '{item['id']}' not found."]
                )
            updated.append(await apply_incident_update(ctx, inc, item, actor_ref=actor_ref, request=request))

        return {"incidents": render_wire(updated, request, ctx)}

    @app.get("/incidents/{incident_id}")
    async def get_incident(incident_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        check_snooze_expiry(ctx, inc)
        return {"incident": render_wire(inc, request, ctx)}

    @app.put("/incidents/{incident_id}")
    async def update_incident(incident_id: str, request: Request, payload: Record = Body(...)) -> Record:
        auth = require_auth(request, ctx)
        require_write(auth)
        actor = resolve_actor(request, ctx, auth)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        body = payload.get("incident") if isinstance(payload.get("incident"), dict) else payload
        updated = await apply_incident_update(ctx, inc, body, actor_ref=user_ref(actor), request=request)
        return {"incident": render_wire(updated, request, ctx)}

    # -- Notes ----------------------------------------------------------------

    @app.get("/incidents/{incident_id}/notes")
    async def list_incident_notes(incident_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        notes = [n for n in ctx.store["notes"] if n.get("_incident_id") == incident_id]
        notes.sort(key=lambda n: str(n.get("created_at") or ""))
        return {"notes": render_wire(notes, request, ctx)}

    @app.post("/incidents/{incident_id}/notes")
    async def create_incident_note(
        incident_id: str, request: Request, payload: Record = Body(...)
    ) -> JSONResponse:
        auth = require_auth(request, ctx)
        require_write(auth)
        actor = resolve_actor(request, ctx, auth)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        body = payload.get("note") if isinstance(payload.get("note"), dict) else payload
        content = str(body.get("content") or "").strip()
        if not content:
            raise raise_pd_error(400, "Invalid Input Provided", errors=["'note.content' is required."])

        now_iso = isoformat_z(ctx.clock.now())
        note_id = new_pd_id(ctx, "P", 7)
        actor_ref = user_ref(actor)
        note_rec: Record = {
            "id": note_id,
            "user": actor_ref,
            "content": content,
            "created_at": now_iso,
            "channel": {"summary": "The PagerDuty API"},
            "_incident_id": incident_id,
        }
        ctx.store["notes"].put(note_rec)
        inc["updated_at"] = now_iso

        _append_log_entry(
            ctx,
            inc,
            entry_type="annotate_log_entry",
            summary=f"{actor['name']} added a note: {content}",
            agent=actor_ref,
            channel={"type": "note", "content": content},
            created_at=now_iso,
        )
        await emit_webhook_v3(
            ctx,
            "incident.annotated",
            incident=inc,
            data={
                "id": note_id,
                "content": content,
                "incident": incident_ref(inc),
                "type": "incident_note",
            },
            agent=actor_ref,
            resource_type="incident_note",
            request=request,
        )
        return JSONResponse({"note": render_wire(note_rec, request, ctx)})

    # -- Alerts & Log Entries -------------------------------------------------

    @app.get("/incidents/{incident_id}/alerts")
    async def list_incident_alerts(incident_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        statuses = set(get_list_param(request, "statuses"))
        alerts = [a for a in ctx.store["alerts"] if a.get("_incident_id") == incident_id]
        if statuses:
            alerts = [a for a in alerts if a.get("status") in statuses]
        alerts.sort(key=lambda a: str(a.get("created_at") or ""))
        return paginate_envelope(
            "alerts",
            alerts,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.get("/incidents/{incident_id}/log_entries")
    async def list_incident_log_entries(
        incident_id: str,
        request: Request,
        is_overview: bool = False,
        since: str | None = None,
        until: str | None = None,
    ) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        since_dt = parse_optional_instant(since, "since")
        until_dt = parse_optional_instant(until, "until")

        entries = [e for e in ctx.store["log_entries"] if e.get("_incident_id") == incident_id]
        if is_overview:
            overview_types = {
                "trigger_log_entry",
                "acknowledge_log_entry",
                "resolve_log_entry",
                "escalate_log_entry",
                "annotate_log_entry",
            }
            entries = [e for e in entries if e.get("type") in overview_types]
        if since_dt is not None:
            entries = [e for e in entries if parse_instant(e["created_at"]) >= since_dt]
        if until_dt is not None:
            entries = [e for e in entries if parse_instant(e["created_at"]) <= until_dt]
        entries.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
        return paginate_envelope(
            "log_entries",
            entries,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    # -- Snooze & Merge -------------------------------------------------------

    @app.post("/incidents/{incident_id}/snooze", status_code=201)
    async def snooze_incident(incident_id: str, request: Request, payload: Record = Body(...)) -> Record:
        auth = require_auth(request, ctx)
        require_write(auth)
        actor = resolve_actor(request, ctx, auth)
        inc = ctx.store["incidents"].get(incident_id)
        if inc is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        check_snooze_expiry(ctx, inc)
        if inc["status"] == "resolved":
            raise raise_pd_error(400, "Invalid Input Provided", errors=["Cannot snooze a resolved incident."])
        try:
            duration = int(payload.get("duration") or 0)
        except (TypeError, ValueError) as exc:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'duration' must be a positive integer (seconds)."]
            ) from exc
        if duration <= 0:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'duration' must be greater than 0 seconds."]
            )

        now = ctx.clock.now()
        now_iso = isoformat_z(now)
        actor_ref = user_ref(actor)
        was_triggered = inc["status"] == "triggered"
        inc["status"] = "acknowledged"
        if was_triggered or not inc["acknowledgements"]:
            inc["acknowledgements"].append({"at": now_iso, "acknowledger": copy.deepcopy(actor_ref)})
        inc["_snoozed_until"] = isoformat_z(now + timedelta(seconds=duration))
        inc["last_status_change_at"] = now_iso
        inc["last_status_change_by"] = copy.deepcopy(actor_ref)
        inc["updated_at"] = now_iso

        _append_log_entry(
            ctx,
            inc,
            entry_type="snooze_log_entry",
            summary=f"Snoozed for {duration} seconds by {actor['name']}",
            agent=actor_ref,
            channel={"type": "api", "summary": f"Snoozed for {duration} seconds"},
            created_at=now_iso,
        )
        if was_triggered:
            await emit_webhook_v3(
                ctx,
                "incident.acknowledged",
                incident=inc,
                agent=actor_ref,
                request=request,
            )
        return {"incident": render_wire(inc, request, ctx)}

    @app.put("/incidents/{incident_id}/merge")
    async def merge_incidents(incident_id: str, request: Request, payload: Record = Body(...)) -> Record:
        auth = require_auth(request, ctx)
        require_write(auth)
        actor = resolve_actor(request, ctx, auth)
        target = ctx.store["incidents"].get(incident_id)
        if target is None:
            raise raise_pd_error(
                404, "Incident Not Found", code=2100, errors=[f"Incident '{incident_id}' not found."]
            )
        check_snooze_expiry(ctx, target)
        if target["status"] == "resolved":
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["Cannot merge into a resolved incident."]
            )

        raw_sources = payload.get("source_incidents")
        if not isinstance(raw_sources, list) or not raw_sources:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=["'source_incidents' must be a non-empty list of incident references."],
            )

        sources: list[Record] = []
        for item in raw_sources:
            if not isinstance(item, dict) or not item.get("id"):
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=["Each source incident must include 'id'."]
                )
            sid = str(item["id"])
            if sid == incident_id:
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=["Cannot merge an incident into itself."]
                )
            src = ctx.store["incidents"].get(sid)
            if src is None:
                raise raise_pd_error(
                    404, "Incident Not Found", code=2100, errors=[f"Source incident '{sid}' not found."]
                )
            if src["status"] == "resolved":
                raise raise_pd_error(
                    400,
                    "Invalid Input Provided",
                    errors=[f"Source incident '{sid}' is already resolved and cannot be merged."],
                )
            sources.append(src)

        now_iso = isoformat_z(ctx.clock.now())
        actor_ref = user_ref(actor)
        target_ref = incident_ref(target)

        for src in sources:
            src_id = src["id"]
            for alert in ctx.store["alerts"]:
                if alert.get("_incident_id") == src_id:
                    alert["_incident_id"] = incident_id
                    alert["incident"] = copy.deepcopy(target_ref)
                    alert["self"] = f"https://{API_HOST}/incidents/{incident_id}/alerts/{alert['id']}"

            src["status"] = "resolved"
            src["resolved_at"] = now_iso
            src["assignments"] = []
            src["acknowledgements"] = []
            src["_snoozed_until"] = None
            src["last_status_change_at"] = now_iso
            src["last_status_change_by"] = copy.deepcopy(actor_ref)
            src["updated_at"] = now_iso
            src["resolve_reason"] = {
                "type": "merge_resolve_reason",
                "incident": copy.deepcopy(target_ref),
            }
            _recompute_alert_counts(ctx, src)
            _append_log_entry(
                ctx,
                src,
                entry_type="resolve_log_entry",
                summary=f"Resolved via merge into {target['summary']} by {actor['name']}",
                agent=actor_ref,
                channel={"type": "api"},
                created_at=now_iso,
            )
            refresh_service_status(ctx, src["service"]["id"])
            await emit_webhook_v3(
                ctx,
                "incident.resolved",
                incident=src,
                agent=actor_ref,
                request=request,
            )

        _recompute_alert_counts(ctx, target)
        target["updated_at"] = now_iso
        _append_log_entry(
            ctx,
            target,
            entry_type="annotate_log_entry",
            summary=f"Merged {len(sources)} incident(s) into {target['summary']} by {actor['name']}",
            agent=actor_ref,
            channel={"type": "api"},
            created_at=now_iso,
        )
        refresh_service_status(ctx, target["service"]["id"])
        return {"incident": render_wire(target, request, ctx)}

    # -- Events API v2 --------------------------------------------------------

    @app.post("/v2/enqueue")
    async def events_v2_enqueue(request: Request, payload: Record = Body(...)) -> JSONResponse:
        resp, _, _ = await process_events_v2(ctx, payload, request=request)
        return JSONResponse(resp, status_code=202)
