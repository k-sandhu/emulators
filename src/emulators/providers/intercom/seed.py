"""Deterministic projection of Halcyon Advisory Group into Intercom REST API v2.11."""

from __future__ import annotations

from datetime import datetime, timedelta

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    TEAM_CLIENT_SUPPORT,
    TEAM_TECH_ESCALATIONS,
    TEAM_VIP_EXECUTIVE,
    WORKSPACE_ID,
)


def _ts(dt: datetime) -> int:
    return int(dt.timestamp())


def _admin_teams(world_id: str, department_id: str | None, is_workspace_admin: bool) -> list[int]:
    if is_workspace_admin:
        return [int(TEAM_CLIENT_SUPPORT), int(TEAM_TECH_ESCALATIONS), int(TEAM_VIP_EXECUTIVE)]
    if department_id == "exec":
        return [int(TEAM_VIP_EXECUTIVE)]
    if world_id == "p037":
        return [int(TEAM_TECH_ESCALATIONS), int(TEAM_VIP_EXECUTIVE)]
    if department_id == "it":
        return [int(TEAM_TECH_ESCALATIONS)]
    return [int(TEAM_CLIENT_SUPPORT)]


def _contact_id(world_id: str) -> str:
    return stable_hash("intercom-contact", world_id, length=24)


def _lead_id(lead_id: str) -> str:
    return stable_hash("intercom-lead", lead_id, length=24)


def _company_id(client_id: str) -> str:
    return stable_hash("intercom-company", client_id, length=24)


def _seed_admins_and_teams(ctx: ProviderContext) -> dict[str, Record]:
    world = ctx.world
    admins_coll = ctx.store.collection("admins")
    teams_coll = ctx.store.collection("teams")

    team_members: dict[str, list[int]] = {
        TEAM_CLIENT_SUPPORT: [],
        TEAM_TECH_ESCALATIONS: [],
        TEAM_VIP_EXECUTIVE: [],
    }
    by_world_id: dict[str, Record] = {}

    for idx, person in enumerate(world.active_employees, start=1):
        admin_id = str(500000 + idx)
        is_ws_admin = bool(person.is_admin or person.id == "p001")
        team_ids = _admin_teams(person.id, person.department_id, is_ws_admin)
        for tid in team_ids:
            team_members[str(tid)].append(int(admin_id))

        record: Record = {
            "type": "admin",
            "id": admin_id,
            "name": person.display_name,
            "email": person.email,
            "job_title": person.job_title,
            "away_mode_enabled": False,
            "away_mode_reassign": False,
            "has_inbox_seat": True,
            "team_ids": team_ids,
            "avatar": {
                "type": "avatar",
                "image_url": f"https://static.intercomassets.com/avatars/{admin_id}/square_128/avatar.png",
            },
            "team_priority_level": {
                "primary_team_ids": team_ids[:1],
                "secondary_team_ids": team_ids[1:],
            },
            "is_admin": is_ws_admin,
            "email_verified": True,
            "_world_id": person.id,
            "_department_id": person.department_id,
        }
        admins_coll.put(record)
        by_world_id[person.id] = record

    team_defs = [
        (TEAM_CLIENT_SUPPORT, "Client Support", False),
        (TEAM_TECH_ESCALATIONS, "Technical Escalations", False),
        (TEAM_VIP_EXECUTIVE, "VIP Executive Desk", True),
    ]
    for tid, name, restricted in team_defs:
        members = team_members[tid]
        teams_coll.put(
            {
                "type": "team",
                "id": tid,
                "name": name,
                "admin_ids": members,
                "admin_priority_level": {
                    "primary_admin_ids": members[:3],
                    "secondary_admin_ids": members[3:],
                },
                "_restricted": restricted,
            }
        )

    return by_world_id


def _seed_contacts(ctx: ProviderContext, admins_by_world: dict[str, Record]) -> dict[str, Record]:
    world = ctx.world
    contacts_coll = ctx.store.collection("contacts")
    clients_by_id = {c.id: c for c in world.clients}
    by_world_id: dict[str, Record] = {}

    for idx, person in enumerate(world.external_people, start=1):
        cid = _contact_id(person.id)
        client = clients_by_id.get(person.company_id or "")
        owner_admin = admins_by_world.get(client.owner_id) if client else None
        created = world.anchor - timedelta(days=90 - (idx % 60))
        updated = world.anchor - timedelta(days=max(1, idx % 20))
        company_entries = []
        if client is not None:
            comp_id = _company_id(client.id)
            company_entries.append({"id": comp_id, "type": "company", "url": f"/companies/{comp_id}"})

        record: Record = {
            "type": "contact",
            "id": cid,
            "workspace_id": WORKSPACE_ID,
            "external_id": person.id,
            "role": "user",
            "email": person.email,
            "phone": person.phone_business or person.phone_mobile,
            "name": person.display_name,
            "avatar": None,
            "owner_id": int(owner_admin["id"]) if owner_admin else None,
            "social_profiles": {"type": "list", "data": []},
            "has_hard_bounced": False,
            "marked_email_as_spam": False,
            "unsubscribed_from_emails": False,
            "created_at": _ts(created),
            "updated_at": _ts(updated),
            "signed_up_at": _ts(created),
            "last_seen_at": _ts(updated),
            "last_replied_at": None,
            "last_contacted_at": None,
            "last_email_opened_at": None,
            "last_email_clicked_at": None,
            "language_override": None,
            "browser": "chrome",
            "browser_version": "129.0",
            "browser_language": "en",
            "os": "macOS",
            "location": {
                "type": "location",
                "country": client.address.country if client else "United States",
                "region": client.address.state if client else "NY",
                "city": client.address.city if client else "New York",
            },
            "custom_attributes": {
                "client_id": client.id if client else None,
                "company_name": client.name if client else None,
                "industry": client.industry if client else None,
                "job_title": person.job_title,
            },
            "tags": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{cid}/tags",
                "total_count": 0,
                "has_more": False,
            },
            "notes": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{cid}/notes",
                "total_count": 0,
                "has_more": False,
            },
            "companies": {
                "type": "list",
                "data": company_entries,
                "url": f"/contacts/{cid}/companies",
                "total_count": len(company_entries),
                "has_more": False,
            },
            "_world_id": person.id,
        }
        contacts_coll.put(record)
        by_world_id[person.id] = record

    for lead in world.leads:
        lid = _lead_id(lead.id)
        owner_admin = admins_by_world.get(lead.owner_id)
        created_ts = _ts(lead.created)
        record = {
            "type": "contact",
            "id": lid,
            "workspace_id": WORKSPACE_ID,
            "external_id": lead.id,
            "role": "lead",
            "email": lead.email,
            "phone": lead.phone,
            "name": f"{lead.first_name} {lead.last_name}",
            "avatar": None,
            "owner_id": int(owner_admin["id"]) if owner_admin else None,
            "social_profiles": {"type": "list", "data": []},
            "has_hard_bounced": False,
            "marked_email_as_spam": False,
            "unsubscribed_from_emails": False,
            "created_at": created_ts,
            "updated_at": created_ts + 3600,
            "signed_up_at": None,
            "last_seen_at": created_ts + 3600,
            "last_replied_at": None,
            "last_contacted_at": None,
            "last_email_opened_at": None,
            "last_email_clicked_at": None,
            "language_override": None,
            "browser": "chrome",
            "browser_version": "129.0",
            "browser_language": "en",
            "os": "Windows",
            "location": {
                "type": "location",
                "country": lead.country,
                "region": lead.state,
                "city": lead.city,
            },
            "custom_attributes": {
                "company_name": lead.company,
                "industry": lead.industry,
                "job_title": lead.title,
                "lead_source": lead.source,
            },
            "tags": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{lid}/tags",
                "total_count": 0,
                "has_more": False,
            },
            "notes": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{lid}/notes",
                "total_count": 0,
                "has_more": False,
            },
            "companies": {
                "type": "list",
                "data": [],
                "url": f"/contacts/{lid}/companies",
                "total_count": 0,
                "has_more": False,
            },
            "_world_id": lead.id,
        }
        contacts_coll.put(record)
        by_world_id[lead.id] = record

    return by_world_id


_CONVERSATION_TEMPLATES: list[tuple[str, str, str, str, str | None, str | None, str, str]] = [
    # (subject, customer_msg, agent_reply, internal_note, team_id, admin_world_id, state, priority)
    (
        "Q3 audit workpaper upload permissions",
        "Hi team, our controller cannot upload the Q3 trial balance into the client portal folder.",
        "I have refreshed the upload permissions for your controller and verified access.",
        "Confirmed with Advisory engagement lead; folder ACL synced from SharePoint.",
        TEAM_CLIENT_SUPPORT,
        "p018",
        "open",
        "not_priority",
    ),
    (
        "FY2026 advisory kickoff agenda",
        "Could you share the kickoff agenda and pre-read checklist ahead of Thursday's session?",
        "Sent the updated agenda and data-room checklist to all attendees.",
        "Maya Chen wants to review ERP migration scope during the first 15 minutes.",
        TEAM_CLIENT_SUPPORT,
        "p018",
        "open",
        "not_priority",
    ),
    (
        "Invoice breakdown for September retainer",
        "Can we get an itemized hours breakdown for our September advisory invoice?",
        "Attached the time-entry summary by workstream and updated the billing contact.",
        "Reconciled invoice lines against QuickBooks before replying.",
        TEAM_CLIENT_SUPPORT,
        "p019",
        "closed",
        "not_priority",
    ),
    (
        "Adding a new subsidiary to tax compliance scope",
        "We just incorporated a Delaware subsidiary and need it added to our FY2026 filings.",
        "Thank you for letting us know! We are drafting an engagement addendum now.",
        "Looping in Rajesh Iyer's tax team for nexus review before issuing addendum.",
        TEAM_CLIENT_SUPPORT,
        "p020",
        "open",
        "not_priority",
    ),
    (
        "Quarterly board deck financial model questions",
        "We have two questions on the cash-flow sensitivity tab in the Q3 board model.",
        "Happy to walk through the assumptions — would tomorrow at 10am ET work?",
        "Double-checked working capital days assumption in tab 4; formula is accurate.",
        TEAM_CLIENT_SUPPORT,
        "p018",
        "snoozed",
        "not_priority",
    ),
    (
        "Transfer pricing documentation timeline",
        "When should we expect the draft transfer pricing study for our UK entity?",
        "Our draft is on track for delivery next Wednesday with executive summary notes.",
        "Claire Dubois confirmed benchmark comparables are finalized.",
        TEAM_CLIENT_SUPPORT,
        "p019",
        "open",
        "not_priority",
    ),
    (
        "PBC checklist status update",
        "We uploaded 14 of the 16 requested PBC items; two bank confirmations are pending.",
        "Thanks for the update! We marked the 14 items received and flagged the bank confirmations.",
        "Audit fieldwork team notified; remaining items due Friday.",
        TEAM_CLIENT_SUPPORT,
        "p020",
        "closed",
        "not_priority",
    ),
    (
        "Fractional CFO reporting cadence",
        "Can we shift our monthly close review from the 10th to the 8th business day?",
        "We can accommodate the 8th business day starting next month — calendar invites updated.",
        "Confirmed analyst capacity with Advisory resource manager.",
        TEAM_CLIENT_SUPPORT,
        "p018",
        "open",
        "not_priority",
    ),
    (
        "General inquiry: SOC 2 readiness assessment",
        "Hello, we are evaluating Halcyon for a SOC 2 Type II readiness assessment in Q1.",
        "Thanks for reaching out! A client advisor will review your timeline and follow up shortly.",
        "Unassigned inbound lead; route to Client Support or Growth team.",
        None,
        None,
        "open",
        "not_priority",
    ),
    (
        "Portal login link expired",
        "My onboarding magic link expired before I could finish setting up my account.",
        "A fresh sign-in link has been queued for your corporate email address.",
        "Unassigned triage queue — verify email delivery logs if client replies again.",
        None,
        None,
        "open",
        "not_priority",
    ),
    (
        "Document retention policy question",
        "How long are archived tax returns retained in the Halcyon client portal?",
        "Archived returns remain available for seven years per our standard retention policy.",
        "Unassigned inquiry; candidate for Help Center article cross-link.",
        None,
        None,
        "open",
        "not_priority",
    ),
    (
        "SAML SSO metadata certificate rotation",
        "Our IdP signing certificate rotates next Monday — where should we upload the new XML?",
        "Please share the updated metadata XML in this thread and we will stage the rollover.",
        "Internal tech note: schedule zero-downtime dual-cert window in Azure AD.",
        TEAM_TECH_ESCALATIONS,
        "p035",
        "open",
        "priority",
    ),
    (
        "API webhook signature verification mismatch",
        "Our integration worker is seeing occasional HMAC mismatches on UTF-8 payloads.",
        "We verified the raw body bytes must be hashed before JSON parsing; sample code sent.",
        "Reproduced with customer payload; UTF-8 non-ASCII dash was re-encoded by client.",
        TEAM_TECH_ESCALATIONS,
        "p038",
        "open",
        "not_priority",
    ),
    (
        "Automated SFTP nightly export stalled",
        "Last night's automated general ledger SFTP export did not arrive in our dropbox folder.",
        "We restarted the transfer job and confirmed the 02:00 UTC archive has now landed.",
        "Root cause was transient key rotation timeout; monitoring alert cleared.",
        TEAM_TECH_ESCALATIONS,
        "p039",
        "closed",
        "not_priority",
    ),
    (
        "IP allowlist update for EU office",
        "We added a new NAT gateway in Frankfurt and need its CIDR range allowlisted.",
        "The new Frankfurt CIDR block has been added to our production firewall policy.",
        "Verified CIDR ownership and applied across EU/US ingress gateways.",
        TEAM_TECH_ESCALATIONS,
        "p036",
        "open",
        "not_priority",
    ),
    (
        "Confidential M&A data room security audit",
        "Before sharing Project Meridian acquisition models, our counsel requires an NDA & security review.",
        "Our executive security desk has initiated the NDA countersignature and isolated room setup.",
        "RESTRICTED VIP/SECURITY: Project Meridian deal room restricted to Managing Partner & SecOps.",
        TEAM_VIP_EXECUTIVE,
        "p037",
        "open",
        "priority",
    ),
    (
        "Executive escalation: suspicious login alert",
        "Our CFO received an unexpected MFA prompt overnight — please audit recent portal sessions.",
        "We immediately revoked active sessions, verified no data exfiltration, and rotated credentials.",
        "RESTRICTED VIP/SECURITY: Incident logged by Kwame Asante; full forensic report for Eleanor.",
        TEAM_VIP_EXECUTIVE,
        "p035",
        "open",
        "priority",
    ),
    (
        "Board-level regulatory inquiry briefing",
        "Requesting Managing Partner review of the confidential regulatory correspondence attached.",
        "Eleanor Whitfield has reviewed the filing and prepared a privileged response memo.",
        "RESTRICTED VIP/SECURITY: Executive privilege applies; do not disclose outside VIP desk.",
        TEAM_VIP_EXECUTIVE,
        "p001",
        "closed",
        "priority",
    ),
]


def _seed_conversations(
    ctx: ProviderContext,
    admins_by_world: dict[str, Record],
    contacts_by_world: dict[str, Record],
) -> None:
    world = ctx.world
    convs_coll = ctx.store.collection("conversations")
    clients = world.clients

    for idx, tpl in enumerate(_CONVERSATION_TEMPLATES, start=1):
        subject, customer_msg, agent_reply, internal_note, team_id, admin_wid, state, priority = tpl
        client = clients[(idx - 1) % len(clients)]
        contact = contacts_by_world[client.primary_contact_id]
        admin = admins_by_world.get(admin_wid) if admin_wid else None
        fallback_admin = admins_by_world.get("p035") or next(iter(admins_by_world.values()))
        note_author = admin or fallback_admin

        created_dt = world.anchor - timedelta(days=19 - idx, hours=4)
        reply_dt = created_dt + timedelta(hours=1, minutes=15)
        note_dt = created_dt + timedelta(hours=2, minutes=30)
        created_ts = _ts(created_dt)
        reply_ts = _ts(reply_dt)
        note_ts = _ts(note_dt)

        conv_id = str(100000 + idx)
        parts: list[Record] = [
            {
                "type": "conversation_part",
                "id": f"{conv_id}01",
                "part_type": "comment",
                "body": f"<p>{agent_reply}</p>",
                "created_at": reply_ts,
                "updated_at": reply_ts,
                "notified_at": reply_ts,
                "assigned_to": None,
                "author": {
                    "id": note_author["id"],
                    "type": "admin",
                    "name": note_author["name"],
                    "email": note_author["email"],
                },
                "attachments": [],
                "external_id": None,
                "redacted": False,
            },
            {
                "type": "conversation_part",
                "id": f"{conv_id}02",
                "part_type": "note",
                "body": f"<p>{internal_note}</p>",
                "created_at": note_ts,
                "updated_at": note_ts,
                "notified_at": note_ts,
                "assigned_to": None,
                "author": {
                    "id": note_author["id"],
                    "type": "admin",
                    "name": note_author["name"],
                    "email": note_author["email"],
                },
                "attachments": [],
                "external_id": None,
                "redacted": False,
            },
        ]

        updated_ts = note_ts
        if state == "closed":
            close_ts = note_ts + 900
            parts.append(
                {
                    "type": "conversation_part",
                    "id": f"{conv_id}03",
                    "part_type": "close",
                    "body": None,
                    "created_at": close_ts,
                    "updated_at": close_ts,
                    "notified_at": close_ts,
                    "assigned_to": None,
                    "author": {
                        "id": note_author["id"],
                        "type": "admin",
                        "name": note_author["name"],
                        "email": note_author["email"],
                    },
                    "attachments": [],
                    "external_id": None,
                    "redacted": False,
                }
            )
            updated_ts = close_ts

        teammates = []
        if admin is not None:
            teammates.append({"type": "admin", "id": admin["id"]})

        record: Record = {
            "type": "conversation",
            "id": conv_id,
            "title": subject,
            "created_at": created_ts,
            "updated_at": updated_ts,
            "waiting_since": created_ts if state == "open" else None,
            "snoozed_until": (updated_ts + 86400) if state == "snoozed" else None,
            "open": state == "open",
            "state": state,
            "read": state == "closed",
            "priority": priority,
            "admin_assignee_id": int(admin["id"]) if admin is not None else None,
            "team_assignee_id": int(team_id) if team_id is not None else None,
            "tags": {"type": "tag.list", "tags": []},
            "conversation_rating": None,
            "source": {
                "type": "conversation",
                "id": f"src_{conv_id}",
                "delivered_as": "customer_initiated",
                "subject": subject,
                "body": f"<p>{customer_msg}</p>",
                "author": {
                    "type": "user",
                    "id": contact["id"],
                    "name": contact["name"],
                    "email": contact["email"],
                },
                "attachments": [],
                "url": f"https://portal.halcyonadvisory.example/clients/{client.id}",
                "redacted": False,
            },
            "contacts": {
                "type": "contact.list",
                "contacts": [
                    {
                        "type": "contact",
                        "id": contact["id"],
                        "external_id": contact["external_id"],
                    }
                ],
            },
            "topics": {"type": "topic.list", "topics": [], "total_count": 0},
            "teammates": {
                "type": "admin.list",
                "teammates": teammates,
            },
            "custom_attributes": {
                "client_id": client.id,
                "client_name": client.name,
            },
            "first_contact_reply": {
                "created_at": created_ts,
                "type": "conversation",
                "url": f"https://portal.halcyonadvisory.example/clients/{client.id}",
            },
            "sla_applied": None,
            "statistics": {
                "type": "conversation_statistics",
                "time_to_assignment": 900,
                "time_to_admin_reply": reply_ts - created_ts,
                "time_to_first_close": (updated_ts - created_ts) if state == "closed" else None,
                "time_to_last_close": (updated_ts - created_ts) if state == "closed" else None,
                "median_time_to_reply": reply_ts - created_ts,
                "first_contact_reply_at": created_ts,
                "first_assignment_at": created_ts + 900 if admin else None,
                "first_admin_reply_at": reply_ts,
                "first_close_at": updated_ts if state == "closed" else None,
                "last_assignment_at": created_ts + 900 if admin else None,
                "last_assignment_admin_reply_at": reply_ts,
                "last_contact_reply_at": created_ts,
                "last_admin_reply_at": reply_ts,
                "last_close_at": updated_ts if state == "closed" else None,
                "last_closed_by_id": int(note_author["id"]) if state == "closed" else None,
                "count_reopens": 0,
                "count_assignments": 1 if admin else 0,
                "count_conversation_parts": len(parts),
            },
            "conversation_parts": {
                "type": "conversation_part.list",
                "conversation_parts": parts,
                "total_count": len(parts),
            },
        }
        convs_coll.put(record)


_HELP_CENTER_DATA: list[tuple[str, str, str, list[tuple[str, str, str, str, str]]]] = [
    (
        "700001",
        "Client Onboarding & Portal",
        "Guides for setting up your Halcyon Advisory Group client portal and sharing documents.",
        [
            (
                "Getting Started with the Halcyon Client Portal",
                "Step-by-step onboarding checklist for new client contacts.",
                "<p>Sign in with your corporate email to access engagement folders, PBC lists, and messaging.</p>",
                "published",
                "p018",
            ),
            (
                "Uploading Audit & Tax Workpapers Securely",
                "Supported formats, size limits, and folder naming conventions.",
                "<p>Upload PDF, XLSX, DOCX, and CSV workpapers directly into your assigned FY folder.</p>",
                "published",
                "p018",
            ),
            (
                "Managing Authorized Portal Contacts",
                "How client administrators add or revoke team member access.",
                "<p>Contact your engagement partner or Client Support to add controllers and auditors.</p>",
                "published",
                "p035",
            ),
        ],
    ),
    (
        "700002",
        "Audit & Assurance Guides",
        "Preparing for financial statement audits, reviews, and internal control walkthroughs.",
        [
            (
                "FY2026 Financial Statement Audit Readiness Checklist",
                "Key reconciliations and schedules required before fieldwork begins.",
                "<p>Prepare trial balances, bank reconciliations, AR/AP aging, and fixed asset rollforwards.</p>",
                "published",
                "p004",
            ),
            (
                "Responding to PBC Document Requests",
                "Tracking Provided-By-Client deliverables and status updates.",
                "<p>Each PBC request includes an owner, due date, and target folder inside the portal.</p>",
                "published",
                "p005",
            ),
            (
                "Internal Controls Walkthrough Overview",
                "What to expect during ITGC and financial close walkthrough sessions.",
                "<p>Our Assurance team interviews process owners and inspects evidence samples.</p>",
                "published",
                "p004",
            ),
        ],
    ),
    (
        "700003",
        "Tax Compliance & Advisory",
        "Corporate tax filing timelines, multi-jurisdiction rules, and advisory resources.",
        [
            (
                "Corporate Tax Filing Deadlines and Extensions",
                "Federal, state, and provincial calendar milestones for FY2026.",
                "<p>Submit finalized trial balances at least 30 days prior to statutory filing deadlines.</p>",
                "published",
                "p012",
            ),
            (
                "Transfer Pricing Documentation Requirements",
                "Intercompany agreements and benchmark study documentation.",
                "<p>Maintain contemporaneous master and local files for cross-border related-party entities.</p>",
                "published",
                "p013",
            ),
            (
                "R&D Tax Credit Eligibility Guide",
                "Qualifying engineering activities and contemporaneous time tracking.",
                "<p>Document project hypotheses, experimentation logs, and qualified wage allocations.</p>",
                "published",
                "p012",
            ),
        ],
    ),
    (
        "700004",
        "Billing, Security & Support",
        "Invoices, payment options, SSO configuration, and security escalation procedures.",
        [
            (
                "Understanding Halcyon Invoices and Payment Methods",
                "How to pay via ACH, wire transfer, or credit card.",
                "<p>Invoices follow net-30 terms unless specified otherwise in your engagement letter.</p>",
                "published",
                "p025",
            ),
            (
                "Single Sign-On and Multi-Factor Authentication",
                "Configuring SAML 2.0 SSO with Okta, Entra ID, or Google Workspace.",
                "<p>Submit your IdP metadata XML to Technical Escalations to enable enterprise SAML SSO.</p>",
                "published",
                "p035",
            ),
            (
                "Escalating Urgent Security or VIP Requests",
                "Internal draft runbook for executive security escalations.",
                "<p>Urgent security alerts are routed directly to the VIP Executive Desk with 15-minute SLA.</p>",
                "draft",
                "p037",
            ),
        ],
    ),
]


def _seed_help_center(ctx: ProviderContext, admins_by_world: dict[str, Record]) -> None:
    world = ctx.world
    colls = ctx.store.collection("help_center_collections")
    articles = ctx.store.collection("articles")
    fallback_admin = admins_by_world.get("p035") or next(iter(admins_by_world.values()))

    article_seq = 0
    for col_idx, (col_id, col_name, col_desc, col_articles) in enumerate(_HELP_CENTER_DATA, start=1):
        created_ts = _ts(world.anchor - timedelta(days=60 - col_idx * 3))
        updated_ts = _ts(world.anchor - timedelta(days=10 - col_idx))
        colls.put(
            {
                "id": col_id,
                "workspace_id": WORKSPACE_ID,
                "name": col_name,
                "description": col_desc,
                "created_at": created_ts,
                "updated_at": updated_ts,
                "url": f"https://intercom.help/{world.org.slug}/en/collections/{col_id}",
                "icon": "book-bookmark",
                "order": col_idx,
                "default_locale": "en",
                "translated_content": {
                    "type": "group_translated_content",
                    "en": {
                        "type": "group_content",
                        "name": col_name,
                        "description": col_desc,
                    },
                },
                "parent_id": None,
                "help_center_id": 1,
            }
        )

        for title, desc, body, state, author_wid in col_articles:
            article_seq += 1
            art_id = str(800000 + article_seq)
            author = admins_by_world.get(author_wid) or fallback_admin
            art_created = created_ts + article_seq * 3600
            art_updated = updated_ts + article_seq * 600
            articles.put(
                {
                    "id": art_id,
                    "type": "article",
                    "workspace_id": WORKSPACE_ID,
                    "title": title,
                    "description": desc,
                    "body": body,
                    "author_id": int(author["id"]),
                    "state": state,
                    "created_at": art_created,
                    "updated_at": art_updated,
                    "url": f"https://intercom.help/{world.org.slug}/en/articles/{art_id}",
                    "parent_id": int(col_id),
                    "parent_ids": [int(col_id)],
                    "parent_type": "collection",
                    "default_locale": "en",
                    "translated_content": {
                        "type": "article_translated_content",
                        "en": {
                            "type": "article_content",
                            "title": title,
                            "description": desc,
                            "body": body,
                            "author_id": int(author["id"]),
                            "state": state,
                            "created_at": art_created,
                            "updated_at": art_updated,
                            "url": f"https://intercom.help/{world.org.slug}/en/articles/{art_id}",
                        },
                    },
                    "statistics": {
                        "type": "article_statistics",
                        "conversations": 0,
                        "views": 25 + article_seq * 11,
                        "conversions": 3 + article_seq,
                        "reactions": 5 + article_seq,
                        "happy_reaction_percentage": 92.0,
                        "neutral_reaction_percentage": 8.0,
                        "sad_reaction_percentage": 0.0,
                    },
                }
            )


_CASE_STATE_MAP: dict[str, tuple[str, str, str, bool]] = {
    "New": ("1", "submitted", "Submitted", True),
    "Working": ("2", "in_progress", "In Progress", True),
    "Escalated": ("3", "waiting_on_customer", "Escalated", True),
    "Closed": ("4", "resolved", "Resolved", False),
}


def _seed_tickets(
    ctx: ProviderContext,
    admins_by_world: dict[str, Record],
    contacts_by_world: dict[str, Record],
) -> None:
    world = ctx.world
    tickets_coll = ctx.store.collection("tickets")
    fallback_contact = next(iter(contacts_by_world.values()))
    fallback_admin = admins_by_world.get("p018") or next(iter(admins_by_world.values()))

    for idx, case in enumerate(world.cases, start=1):
        tid = str(900000 + idx)
        contact = contacts_by_world.get(case.contact_id) or fallback_contact
        state_id, category, label, is_open = _CASE_STATE_MAP.get(
            case.status, ("1", "submitted", "Submitted", True)
        )

        # Distribute teams deterministically across cases for realistic team ACL scoping:
        # 1..5 -> Client Support, 6..7 -> Unassigned, 8 -> Technical Escalations, 9..10 -> VIP Executive Desk
        if idx <= 5:
            team_assignee: str | None = TEAM_CLIENT_SUPPORT
            owner = admins_by_world.get(case.owner_id) or fallback_admin
            if str(TEAM_CLIENT_SUPPORT) not in {str(t) for t in owner.get("team_ids", [])}:
                owner = fallback_admin
            admin_assignee: str | None = str(owner["id"])
        elif idx <= 7:
            team_assignee = None
            admin_assignee = None
        elif idx == 8:
            team_assignee = TEAM_TECH_ESCALATIONS
            tech_admin = admins_by_world.get("p039") or admins_by_world.get("p035") or fallback_admin
            admin_assignee = str(tech_admin["id"])
        else:
            team_assignee = TEAM_VIP_EXECUTIVE
            vip_admin = admins_by_world.get("p037") or admins_by_world.get("p035") or fallback_admin
            admin_assignee = str(vip_admin["id"])

        created_ts = _ts(case.created)
        updated_ts = _ts(case.closed) if case.closed else created_ts + idx * 1800

        part_author = (
            admins_by_world.get("p018")
            if team_assignee == TEAM_CLIENT_SUPPORT
            else admins_by_world.get("p035")
        ) or fallback_admin

        record: Record = {
            "type": "ticket",
            "id": tid,
            "ticket_id": case.number,
            "category": "Customer",
            "ticket_attributes": {
                "_default_title_": case.subject,
                "_default_description_": case.description,
                "priority": case.priority,
                "origin": case.origin,
                "client_id": case.client_id,
            },
            "ticket_state": {
                "type": "ticket_state",
                "id": state_id,
                "category": category,
                "internal_label": label,
                "external_label": label,
            },
            "ticket_type": {
                "type": "ticket_type",
                "category": "Customer",
                "created_at": int(ctx.world.anchor.timestamp()),
                "ticket_type_attributes": {
                    "type": "ticket_type_attributes.list",
                    "ticket_type_attributes": [],
                },
                "id": "1",
                "name": "Client Support Request",
                "description": "General client inquiry or support case",
                "icon": "🎟️",
                "workspace_id": WORKSPACE_ID,
                "archived": False,
            },
            "contacts": {
                "type": "contact.list",
                "contacts": [
                    {
                        "type": "contact",
                        "id": contact["id"],
                        "external_id": contact["external_id"],
                    }
                ],
            },
            "admin_assignee_id": admin_assignee,
            "team_assignee_id": team_assignee,
            "created_at": created_ts,
            "updated_at": updated_ts,
            "open": is_open,
            "snoozed_until": None,
            "linked_objects": {"type": "list", "total_count": 0, "has_more": False, "data": []},
            "ticket_parts": {
                "type": "ticket_part.list",
                "ticket_parts": [
                    {
                        "type": "ticket_part",
                        "ticket_state": label,
                        "id": f"tp_{tid}_1",
                        "part_type": "note",
                        "body": f"<p>Linked to Halcyon case {case.number} ({case.priority} priority).</p>",
                        "created_at": updated_ts,
                        "updated_at": updated_ts,
                        "author": {
                            "id": part_author["id"],
                            "type": "admin",
                            "name": part_author["name"],
                            "email": part_author["email"],
                        },
                        "attachments": [],
                        "redacted": False,
                    }
                ],
                "total_count": 1,
            },
            "is_shared": True,
            "_world_case_id": case.id,
        }
        tickets_coll.put(record)


def seed(ctx: ProviderContext) -> None:
    """Seed Intercom workspace state deterministically from ``ctx.world``."""
    admins_by_world = _seed_admins_and_teams(ctx)
    contacts_by_world = _seed_contacts(ctx, admins_by_world)
    _seed_conversations(ctx, admins_by_world, contacts_by_world)
    _seed_help_center(ctx, admins_by_world)
    _seed_tickets(ctx, admins_by_world, contacts_by_world)

    # Seed sequence counters past seeded IDs so runtime creates never collide.
    ctx.store.meta["next_conversation_id"] = 100000 + len(ctx.store.collection("conversations")) + 1
    ctx.store.meta["next_collection_id"] = 700000 + len(ctx.store.collection("help_center_collections")) + 1
    ctx.store.meta["next_article_id"] = 800000 + len(ctx.store.collection("articles")) + 1
    ctx.store.meta["next_ticket_id"] = 900000 + len(ctx.store.collection("tickets")) + 1
    ctx.store.meta["workspace"] = {
        "type": "app",
        "id_code": WORKSPACE_ID,
        "name": ctx.world.org.name,
        "created_at": _ts(datetime(2017, 1, 1, tzinfo=ctx.world.anchor.tzinfo)),
        "secure": True,
        "identity_verification": True,
        "timezone": ctx.world.offices[0].timezone if ctx.world.offices else "America/Toronto",
        "region": "US",
    }
    ctx.tokens.register_client("intercom-local-client", "intercom-local-secret", name="Halcyon Intercom App")
