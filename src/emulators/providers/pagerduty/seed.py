"""Deterministic seeding of PagerDuty entities from ``ctx.world``."""

from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timedelta
from typing import Any

from emulators.core.clock import isoformat_z, utc
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.pagerduty.common import (
    API_HOST,
    USER_COLORS,
    compute_oncalls,
    escalation_policy_ref,
    html_url,
    incident_ref,
    log_entry_ref,
    pd_id,
    schedule_ref,
    service_ref,
    team_ref,
    user_ref,
)

SERVICE_SPECS: tuple[dict[str, str], ...] = (
    {
        "slug": "halcyon-core-api",
        "name": "Halcyon Core API",
        "description": "Primary client portal, GraphQL gateway, and core API tier.",
        "routing_key": "rk_halcyon_platform",
        "policy_slug": "ep-platform",
        "team_dept": "it",
    },
    {
        "slug": "clinical-lis-gateway",
        "name": "Clinical LIS Gateway",
        "description": "HL7 v2 / FHIR laboratory order intake and diagnostic result ingestion gateway.",
        "routing_key": "rk_clinical_lis",
        "policy_slug": "ep-clinical-lis",
        "team_dept": "it",
    },
    {
        "slug": "wms-inventory-engine",
        "name": "WMS Inventory Engine",
        "description": "Warehouse stock allocation, wave picking, and receiving reconciliation service.",
        "routing_key": "rk_wms_fulfillment",
        "policy_slug": "ep-wms-fulfillment",
        "team_dept": "finance",
    },
    {
        "slug": "logistics-dispatch-router",
        "name": "Logistics Dispatch Router",
        "description": "Last-mile fleet dispatch routing, geofence telemetry, and carrier webhook broker.",
        "routing_key": "rk_dispatch_ops",
        "policy_slug": "ep-logistics-storage",
        "team_dept": "it",
    },
    {
        "slug": "sftp-storage-cluster",
        "name": "SFTP & Storage Cluster",
        "description": "Managed SFTP partner ingress, object storage replication, and encrypted archival.",
        "routing_key": "rk_sftp_storage",
        "policy_slug": "ep-logistics-storage",
        "team_dept": "it",
    },
)


def _gravatar_url(email: str) -> str:
    digest = hashlib.md5(email.lower().encode()).hexdigest()
    return f"https://secure.gravatar.com/avatar/{digest}?d=mm&r=PG"


def _resolve_world_users(
    user_by_world_id: dict[str, Record],
    preferred_ids: tuple[str, ...],
    fallback_pool: list[Record],
) -> list[Record]:
    out: list[Record] = []
    seen: set[str] = set()
    for wid in preferred_ids:
        u = user_by_world_id.get(wid)
        if u is not None and u["id"] not in seen:
            seen.add(u["id"])
            out.append(u)
    if not out and fallback_pool:
        out.append(fallback_pool[0])
    return out


def refresh_service_status(ctx: ProviderContext, service_id: str) -> None:
    """Recompute a service's operational ``status`` from its open incidents unless disabled/maintenance."""
    svc = ctx.store["services"].get(service_id)
    if svc is None or svc.get("status") in ("disabled", "maintenance"):
        return
    open_incidents = [
        inc
        for inc in ctx.store["incidents"]
        if (inc.get("service") or {}).get("id") == service_id
        and inc.get("status") in ("triggered", "acknowledged")
    ]
    if any(inc.get("urgency") == "high" for inc in open_incidents):
        svc["status"] = "critical"
    elif open_incidents:
        svc["status"] = "warning"
    else:
        svc["status"] = "active"


def seed_pagerduty(ctx: ProviderContext) -> None:
    """Seed PagerDuty users, teams, schedules, escalation policies, services, and incidents."""
    world = ctx.world
    anchor: datetime = utc(world.anchor)
    anchor_midnight = anchor.replace(hour=0, minute=0, second=0, microsecond=0)

    # 1. Teams from ctx.world.departments
    team_by_dept_id: dict[str, Record] = {}
    for dept in world.departments:
        tid = pd_id("P", "team", dept.id)
        team_rec: Record = {
            "id": tid,
            "type": "team",
            "summary": dept.name,
            "self": f"https://{API_HOST}/teams/{tid}",
            "html_url": html_url(f"/teams/{tid}"),
            "name": dept.name,
            "description": dept.description,
            "default_role": "manager",
            "parent": None,
            "_department_id": dept.id,
            "_member_ids": [],
        }
        ctx.store["teams"].put(team_rec)
        team_by_dept_id[dept.id] = team_rec

    # Populate parent team references (departments have parent_id -> exec)
    for dept in world.departments:
        if dept.parent_id and dept.parent_id in team_by_dept_id:
            team_by_dept_id[dept.id]["parent"] = team_ref(team_by_dept_id[dept.parent_id])

    # 2. Users from ctx.world.active_employees
    dept_heads = {d.head_id for d in world.departments}
    user_by_world_id: dict[str, Record] = {}
    all_users: list[Record] = []

    for idx, emp in enumerate(world.active_employees):
        uid = pd_id("P", "user", emp.id)
        if emp.id == "p001":
            role = "owner"
        elif emp.is_admin:
            role = "admin"
        elif emp.is_partner or emp.id in dept_heads:
            role = "manager"
        else:
            role = "user"

        teams_list: list[Record] = []
        if emp.department_id and emp.department_id in team_by_dept_id:
            t_rec = team_by_dept_id[emp.department_id]
            teams_list.append(team_ref(t_rec))
            t_rec["_member_ids"].append(uid)

        email_cm_id = pd_id("P", "cm-email", emp.id)
        contact_methods: list[Record] = [
            {
                "id": email_cm_id,
                "type": "email_contact_method_reference",
                "summary": "Default",
                "self": f"https://{API_HOST}/users/{uid}/contact_methods/{email_cm_id}",
                "html_url": None,
                "address": emp.email,
                "label": "Default",
            }
        ]
        if emp.phone_mobile or emp.phone_business:
            phone_cm_id = pd_id("P", "cm-phone", emp.id)
            contact_methods.append(
                {
                    "id": phone_cm_id,
                    "type": "phone_contact_method_reference",
                    "summary": "Work",
                    "self": f"https://{API_HOST}/users/{uid}/contact_methods/{phone_cm_id}",
                    "html_url": None,
                    "address": emp.phone_mobile or emp.phone_business,
                    "label": "Work",
                }
            )

        nr_id = pd_id("P", "nr-high", emp.id)
        notification_rules: list[Record] = [
            {
                "id": nr_id,
                "type": "assignment_notification_rule_reference",
                "summary": "0 minutes: channel Default",
                "self": f"https://{API_HOST}/users/{uid}/notification_rules/{nr_id}",
                "html_url": None,
                "start_delay_in_minutes": 0,
                "urgency": "high",
            }
        ]

        user_rec: Record = {
            "id": uid,
            "type": "user",
            "summary": emp.display_name,
            "self": f"https://{API_HOST}/users/{uid}",
            "html_url": html_url(f"/users/{uid}"),
            "name": emp.display_name,
            "email": emp.email,
            "time_zone": emp.timezone,
            "color": USER_COLORS[idx % len(USER_COLORS)],
            "avatar_url": _gravatar_url(emp.email),
            "billed": True,
            "role": role,
            "description": emp.job_title,
            "invitation_sent": False,
            "job_title": emp.job_title,
            "teams": teams_list,
            "contact_methods": contact_methods,
            "notification_rules": notification_rules,
            "_world_person_id": emp.id,
        }
        ctx.store["users"].put(user_rec)
        user_by_world_id[emp.id] = user_rec
        all_users.append(user_rec)

    default_admin = user_by_world_id.get("p035") or next(
        (u for u in all_users if u["role"] in ("admin", "owner")),
        all_users[0],
    )
    ctx.store.meta["default_admin_user_id"] = default_admin["id"]

    # 3. Schedules (4 deterministic on-call schedules)
    schedule_specs: tuple[dict[str, Any], ...] = (
        {
            "slug": "sched-sre-primary",
            "name": "Platform & Core SRE Primary",
            "description": "Primary 24x7 weekly rotation for Halcyon platform infrastructure and APIs.",
            "team_dept": "it",
            "user_ids": ("p035", "p036", "p037", "p038", "p039"),
            "start_offset_days": -28,
            "turn_seconds": 604800,
        },
        {
            "slug": "sched-clinical-lis",
            "name": "Clinical & Data Systems On-Call",
            "description": "On-call rotation for Clinical LIS Gateway and HL7/FHIR pipelines.",
            "team_dept": "it",
            "user_ids": ("p038", "p024", "p036", "p037"),
            "start_offset_days": -21,
            "turn_seconds": 604800,
        },
        {
            "slug": "sched-ops-fulfillment",
            "name": "Operations & Fulfillment On-Call",
            "description": "Operational on-call rotation for WMS Inventory and Dispatch systems.",
            "team_dept": "finance",
            "user_ids": ("p002", "p026", "p029", "p039"),
            "start_offset_days": -14,
            "turn_seconds": 604800,
        },
        {
            "slug": "sched-exec-command",
            "name": "Executive & Incident Command",
            "description": "Secondary escalation and incident command rotation.",
            "team_dept": "exec",
            "user_ids": ("p035", "p002", "p018", "p001"),
            "start_offset_days": -28,
            "turn_seconds": 604800,
        },
    )

    schedule_by_slug: dict[str, Record] = {}
    for spec in schedule_specs:
        sid = pd_id("P", "schedule", spec["slug"])
        layer_id = pd_id("P", "layer", spec["slug"])
        rot_users = _resolve_world_users(user_by_world_id, spec["user_ids"], all_users)
        start_dt = anchor_midnight + timedelta(days=int(spec["start_offset_days"]))
        start_iso = isoformat_z(start_dt)
        teams_refs = (
            [team_ref(team_by_dept_id[spec["team_dept"]])] if spec["team_dept"] in team_by_dept_id else []
        )

        sched_rec: Record = {
            "id": sid,
            "type": "schedule",
            "summary": spec["name"],
            "self": f"https://{API_HOST}/schedules/{sid}",
            "html_url": html_url(f"/schedules/{sid}"),
            "name": spec["name"],
            "time_zone": "UTC",
            "description": spec["description"],
            "escalation_policies": [],
            "users": [user_ref(u) for u in rot_users],
            "teams": teams_refs,
            "schedule_layers": [
                {
                    "id": layer_id,
                    "name": "Primary Rotation",
                    "start": start_iso,
                    "end": None,
                    "rotation_virtual_start": start_iso,
                    "rotation_turn_length_seconds": int(spec["turn_seconds"]),
                    "users": [{"user": user_ref(u)} for u in rot_users],
                    "restrictions": [],
                    "rendered_schedule_entries": [],
                    "rendered_coverage_percentage": 100.0,
                }
            ],
            "final_schedule": {
                "name": "Final Schedule",
                "rendered_schedule_entries": [],
                "rendered_coverage_percentage": 100.0,
            },
            "_slug": spec["slug"],
        }
        ctx.store["schedules"].put(sched_rec)
        schedule_by_slug[spec["slug"]] = sched_rec

    # 4. Escalation Policies (4 policies with L1 and L2 rules)
    arjun = user_by_world_id.get("p035", default_admin)
    marcus = user_by_world_id.get("p002", default_admin)

    policy_specs: tuple[dict[str, Any], ...] = (
        {
            "slug": "ep-platform",
            "name": "Platform & Core Infrastructure",
            "description": "L1 SRE primary schedule escalating to Director of Technology & Incident Command.",
            "team_dept": "it",
            "rules": [
                (15, [schedule_ref(schedule_by_slug["sched-sre-primary"])]),
                (30, [user_ref(arjun), schedule_ref(schedule_by_slug["sched-exec-command"])]),
            ],
        },
        {
            "slug": "ep-clinical-lis",
            "name": "Clinical LIS Escalation",
            "description": "L1 Clinical & Data Systems on-call escalating to Director of Technology.",
            "team_dept": "it",
            "rules": [
                (10, [schedule_ref(schedule_by_slug["sched-clinical-lis"])]),
                (20, [user_ref(arjun)]),
            ],
        },
        {
            "slug": "ep-wms-fulfillment",
            "name": "Warehouse & Fulfillment Escalation",
            "description": "L1 Operations & Fulfillment on-call escalating to COO.",
            "team_dept": "finance",
            "rules": [
                (15, [schedule_ref(schedule_by_slug["sched-ops-fulfillment"])]),
                (30, [user_ref(marcus)]),
            ],
        },
        {
            "slug": "ep-logistics-storage",
            "name": "Logistics & Storage Escalation",
            "description": "L1 SRE primary schedule escalating to Operations & Fulfillment on-call.",
            "team_dept": "it",
            "rules": [
                (15, [schedule_ref(schedule_by_slug["sched-sre-primary"])]),
                (30, [schedule_ref(schedule_by_slug["sched-ops-fulfillment"])]),
            ],
        },
    )

    policy_by_slug: dict[str, Record] = {}
    for pspec in policy_specs:
        epid = pd_id("P", "escalation-policy", pspec["slug"])
        rules_wire: list[Record] = []
        for idx, (delay, targets) in enumerate(pspec["rules"], start=1):
            rules_wire.append(
                {
                    "id": pd_id("P", "ep-rule", pspec["slug"], idx),
                    "escalation_delay_in_minutes": delay,
                    "targets": targets,
                }
            )
        teams_refs = (
            [team_ref(team_by_dept_id[pspec["team_dept"]])] if pspec["team_dept"] in team_by_dept_id else []
        )
        ep_rec: Record = {
            "id": epid,
            "type": "escalation_policy",
            "summary": pspec["name"],
            "self": f"https://{API_HOST}/escalation_policies/{epid}",
            "html_url": html_url(f"/escalation_policies/{epid}"),
            "name": pspec["name"],
            "description": pspec["description"],
            "num_loops": 2,
            "on_call_handoff_notifications": "if_has_services",
            "escalation_rules": rules_wire,
            "services": [],
            "teams": teams_refs,
            "_slug": pspec["slug"],
        }
        ctx.store["escalation_policies"].put(ep_rec)
        policy_by_slug[pspec["slug"]] = ep_rec

        # Back-link escalation policy onto referenced schedules.
        ep_ref = escalation_policy_ref(ep_rec)
        for rule in rules_wire:
            for target in rule["targets"]:
                if target["type"] == "schedule_reference":
                    sched = ctx.store["schedules"].get(target["id"])
                    if sched is not None and not any(p["id"] == epid for p in sched["escalation_policies"]):
                        sched["escalation_policies"].append(copy.deepcopy(ep_ref))

    # 5. Services (5 operational services with Events API v2 routing keys)
    service_by_slug: dict[str, Record] = {}
    created_base = anchor - timedelta(days=90)
    for idx, sspec in enumerate(SERVICE_SPECS):
        svc_id = pd_id("P", "service", sspec["slug"])
        int_id = pd_id("P", "integration", sspec["slug"])
        ep_rec = policy_by_slug[sspec["policy_slug"]]
        t_dept = sspec["team_dept"]
        teams_refs = [team_ref(team_by_dept_id[t_dept])] if t_dept in team_by_dept_id else []
        created_iso = isoformat_z(created_base + timedelta(hours=idx * 2))

        integration_rec: Record = {
            "id": int_id,
            "type": "events_api_v2_inbound_integration",
            "summary": "Events API v2",
            "self": f"https://{API_HOST}/services/{svc_id}/integrations/{int_id}",
            "html_url": html_url(f"/services/{svc_id}/integrations/{int_id}"),
            "name": "Events API v2",
            "integration_key": sspec["routing_key"],
            "vendor": None,
        }

        svc_rec: Record = {
            "id": svc_id,
            "type": "service",
            "summary": sspec["name"],
            "self": f"https://{API_HOST}/services/{svc_id}",
            "html_url": html_url(f"/services/{svc_id}"),
            "name": sspec["name"],
            "description": sspec["description"],
            "status": "active",
            "auto_resolve_timeout": 14400,
            "acknowledgement_timeout": 1800,
            "created_at": created_iso,
            "updated_at": created_iso,
            "alert_creation": "create_alerts_and_incidents",
            "escalation_policy": escalation_policy_ref(ep_rec),
            "teams": teams_refs,
            "integrations": [integration_rec],
            "_slug": sspec["slug"],
        }
        ctx.store["services"].put(svc_rec)
        service_by_slug[sspec["slug"]] = svc_rec
        ep_rec["services"].append(service_ref(svc_rec))

    # 6. Seeded Incidents, Alerts, Notes, and Log Entries
    sarah = user_by_world_id.get("p036", default_admin)
    kwame = user_by_world_id.get("p037", default_admin)
    isabella = user_by_world_id.get("p038", default_admin)

    seeded_incident_specs: tuple[dict[str, Any], ...] = (
        {
            "num": 1,
            "service_slug": "halcyon-core-api",
            "title": "High 5xx error rate on Halcyon Core API gateway",
            "details": "Upstream 502/503 responses exceeded 4.2% over 5 minutes on api-edge-02.",
            "status": "triggered",
            "urgency": "high",
            "severity": "critical",
            "dedup_key": "halcyon-api-5xx-spike",
            "source": "api-edge-02.halcyon.internal",
            "hours_ago": 3,
            "note": ("Investigating connection pool exhaustion on upstream auth workers.", arjun),
        },
        {
            "num": 2,
            "service_slug": "clinical-lis-gateway",
            "title": "HL7 ACK latency spike on Clinical LIS Gateway",
            "details": "ORU^R01 acknowledgement p99 crossed 8.5s for analyzer feed LAB-CHEM-01.",
            "status": "triggered",
            "urgency": "high",
            "severity": "error",
            "dedup_key": "lis-hl7-ack-latency",
            "source": "lis-gw-01.halcyon.internal",
            "hours_ago": 2,
            "note": None,
        },
        {
            "num": 3,
            "service_slug": "wms-inventory-engine",
            "title": "WMS Inventory Engine pick-wave lock contention",
            "details": "Deadlock retries elevated on warehouse bin reservation table.",
            "status": "acknowledged",
            "urgency": "high",
            "severity": "critical",
            "dedup_key": "wms-pickwave-lock",
            "source": "wms-core-01.halcyon.internal",
            "hours_ago": 5,
            "actor": sarah,
            "note": ("Acknowledged; throttling batch wave release while inspecting PG locks.", sarah),
        },
        {
            "num": 4,
            "service_slug": "logistics-dispatch-router",
            "title": "Logistics Dispatch Router webhook queue depth elevated",
            "details": "Outbound carrier webhook retry queue depth reached 420 messages.",
            "status": "acknowledged",
            "urgency": "low",
            "severity": "warning",
            "dedup_key": "dispatch-webhook-depth",
            "source": "dispatch-router-01.halcyon.internal",
            "hours_ago": 8,
            "actor": kwame,
            "note": None,
        },
        {
            "num": 5,
            "service_slug": "sftp-storage-cluster",
            "title": "SFTP & Storage Cluster replication lag recovered",
            "details": "Cross-region object replication lag peaked at 180s and returned to baseline.",
            "status": "resolved",
            "urgency": "high",
            "severity": "error",
            "dedup_key": "sftp-replication-lag",
            "source": "sftp-node-02.halcyon.internal",
            "hours_ago": 24,
            "actor": isabella,
            "note": ("Failover replica caught up after bandwidth cap adjustment.", isabella),
        },
        {
            "num": 6,
            "service_slug": "halcyon-core-api",
            "title": "Halcyon Core API TLS certificate renewal check",
            "details": "Automated ACME renewal succeeded with 29 days remaining.",
            "status": "resolved",
            "urgency": "low",
            "severity": "info",
            "dedup_key": "halcyon-tls-cert-check",
            "source": "cert-monitor.halcyon.internal",
            "hours_ago": 36,
            "actor": arjun,
            "note": None,
        },
    )

    for ispec in seeded_incident_specs:
        inc_num = int(ispec["num"])
        inc_id = pd_id("Q", "incident", inc_num, length=14)
        svc = service_by_slug[ispec["service_slug"]]
        ep_id = svc["escalation_policy"]["id"]
        ep_rec = ctx.store["escalation_policies"].get(ep_id)
        created_dt = anchor - timedelta(hours=int(ispec["hours_ago"]))
        created_iso = isoformat_z(created_dt)

        oncalls = compute_oncalls(
            ctx,
            since=created_dt,
            until=created_dt,
            escalation_policy_ids=[ep_id],
            earliest=True,
        )
        l1_users = [oc["user"] for oc in oncalls if oc["escalation_level"] == 1]
        assignee_ref = copy.deepcopy(l1_users[0]) if l1_users else user_ref(default_admin)

        status = ispec["status"]
        actor = ispec.get("actor", default_admin)
        actor_ref = user_ref(actor)

        trig_le_id = pd_id("R", "log-trig", inc_num, length=14)
        alert_id = pd_id("R", "alert", inc_num, length=14)
        summary = f"[#{inc_num}] {ispec['title']}"

        assignments: list[Record] = (
            [{"at": created_iso, "assignee": assignee_ref}] if status != "resolved" else []
        )
        acknowledgements: list[Record] = []
        last_change_at = created_iso
        last_change_by = service_ref(svc)
        resolved_at: str | None = None

        inc_rec: Record = {
            "id": inc_id,
            "type": "incident",
            "incident_number": inc_num,
            "title": ispec["title"],
            "summary": summary,
            "description": ispec["title"],
            "created_at": created_iso,
            "updated_at": created_iso,
            "status": status,
            "incident_key": ispec["dedup_key"],
            "urgency": ispec["urgency"],
            "service": service_ref(svc),
            "escalation_policy": escalation_policy_ref(ep_rec)
            if ep_rec
            else copy.deepcopy(svc["escalation_policy"]),
            "teams": copy.deepcopy(svc["teams"]),
            "assignments": assignments,
            "assigned_via": "escalation_policy",
            "last_status_change_at": last_change_at,
            "last_status_change_by": last_change_by,
            "first_trigger_log_entry": None,
            "alert_counts": {
                "all": 1,
                "triggered": 0 if status == "resolved" else 1,
                "resolved": 1 if status == "resolved" else 0,
            },
            "is_mergeable": True,
            "priority": None,
            "body": {"type": "incident_body", "details": ispec["details"]},
            "acknowledgements": acknowledgements,
            "resolved_at": resolved_at,
            "resolve_reason": None,
            "self": f"https://{API_HOST}/incidents/{inc_id}",
            "html_url": html_url(f"/incidents/{inc_id}"),
            "_escalation_level": 1,
            "_snoozed_until": None,
        }

        trig_le: Record = {
            "id": trig_le_id,
            "type": "trigger_log_entry",
            "summary": f"Triggered through the Events API v2 on {svc['name']}",
            "self": f"https://{API_HOST}/log_entries/{trig_le_id}",
            "html_url": html_url(f"/incidents/{inc_id}/log_entries/{trig_le_id}"),
            "created_at": created_iso,
            "agent": service_ref(svc),
            "channel": {"type": "api", "summary": ispec["title"]},
            "service": service_ref(svc),
            "incident": incident_ref(inc_rec),
            "teams": copy.deepcopy(svc["teams"]),
            "_incident_id": inc_id,
        }
        inc_rec["first_trigger_log_entry"] = log_entry_ref(trig_le)
        ctx.store["log_entries"].put(trig_le)

        if status in ("acknowledged", "resolved"):
            ack_dt = created_dt + timedelta(minutes=6)
            ack_iso = isoformat_z(ack_dt)
            if status == "acknowledged":
                inc_rec["acknowledgements"] = [{"at": ack_iso, "acknowledger": actor_ref}]
                inc_rec["last_status_change_at"] = ack_iso
                inc_rec["last_status_change_by"] = actor_ref
                inc_rec["updated_at"] = ack_iso
            ack_le_id = pd_id("R", "log-ack", inc_num, length=14)
            ctx.store["log_entries"].put(
                {
                    "id": ack_le_id,
                    "type": "acknowledge_log_entry",
                    "summary": f"Acknowledged by {actor['name']}",
                    "self": f"https://{API_HOST}/log_entries/{ack_le_id}",
                    "html_url": html_url(f"/incidents/{inc_id}/log_entries/{ack_le_id}"),
                    "created_at": ack_iso,
                    "agent": actor_ref,
                    "channel": {"type": "web_trigger"},
                    "service": service_ref(svc),
                    "incident": incident_ref(inc_rec),
                    "teams": copy.deepcopy(svc["teams"]),
                    "_incident_id": inc_id,
                }
            )

        if status == "resolved":
            res_dt = created_dt + timedelta(minutes=42)
            res_iso = isoformat_z(res_dt)
            inc_rec["resolved_at"] = res_iso
            inc_rec["last_status_change_at"] = res_iso
            inc_rec["last_status_change_by"] = actor_ref
            inc_rec["updated_at"] = res_iso
            res_le_id = pd_id("R", "log-res", inc_num, length=14)
            ctx.store["log_entries"].put(
                {
                    "id": res_le_id,
                    "type": "resolve_log_entry",
                    "summary": f"Resolved by {actor['name']}",
                    "self": f"https://{API_HOST}/log_entries/{res_le_id}",
                    "html_url": html_url(f"/incidents/{inc_id}/log_entries/{res_le_id}"),
                    "created_at": res_iso,
                    "agent": actor_ref,
                    "channel": {"type": "web_trigger"},
                    "service": service_ref(svc),
                    "incident": incident_ref(inc_rec),
                    "teams": copy.deepcopy(svc["teams"]),
                    "_incident_id": inc_id,
                }
            )

        alert_rec: Record = {
            "id": alert_id,
            "type": "alert",
            "summary": ispec["title"],
            "self": f"https://{API_HOST}/incidents/{inc_id}/alerts/{alert_id}",
            "html_url": html_url(f"/alerts/{alert_id}"),
            "created_at": created_iso,
            "status": "resolved" if status == "resolved" else "triggered",
            "alert_key": ispec["dedup_key"],
            "service": service_ref(svc),
            "incident": incident_ref(inc_rec),
            "severity": ispec["severity"],
            "suppressed": False,
            "body": {
                "type": "alert_body",
                "contexts": [],
                "details": {
                    "summary": ispec["title"],
                    "source": ispec["source"],
                    "severity": ispec["severity"],
                    "description": ispec["details"],
                },
            },
            "_incident_id": inc_id,
            "_service_id": svc["id"],
        }
        ctx.store["alerts"].put(alert_rec)

        note_spec = ispec.get("note")
        if note_spec is not None:
            note_text, note_author = note_spec
            note_dt = created_dt + timedelta(minutes=12)
            note_iso = isoformat_z(note_dt)
            note_id = pd_id("P", "note", inc_num)
            ctx.store["notes"].put(
                {
                    "id": note_id,
                    "user": user_ref(note_author),
                    "content": note_text,
                    "created_at": note_iso,
                    "channel": {"summary": "The PagerDuty website"},
                    "_incident_id": inc_id,
                }
            )
            ann_le_id = pd_id("R", "log-note", inc_num, length=14)
            ctx.store["log_entries"].put(
                {
                    "id": ann_le_id,
                    "type": "annotate_log_entry",
                    "summary": f"{note_author['name']} added a note: {note_text}",
                    "self": f"https://{API_HOST}/log_entries/{ann_le_id}",
                    "html_url": html_url(f"/incidents/{inc_id}/log_entries/{ann_le_id}"),
                    "created_at": note_iso,
                    "agent": user_ref(note_author),
                    "channel": {"type": "note", "content": note_text},
                    "service": service_ref(svc),
                    "incident": incident_ref(inc_rec),
                    "teams": copy.deepcopy(svc["teams"]),
                    "_incident_id": inc_id,
                }
            )

        ctx.store["incidents"].put(inc_rec)

    ctx.store.meta["next_incident_number"] = len(seeded_incident_specs) + 1

    # Sync initial service statuses with seeded open incidents.
    for svc in ctx.store["services"]:
        refresh_service_status(ctx, svc["id"])
