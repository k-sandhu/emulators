"""Deterministic ServiceNow seeding from the shared Halcyon Advisory Group world."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext

from .schema import sn_datetime


def _sid(kind: str, *parts: object) -> str:
    """32-char lowercase hex ServiceNow sys_id derived deterministically from world keys."""
    return stable_hash("servicenow", kind, *parts, length=32)


def _put(ctx: ProviderContext, table: str, record: dict[str, Any]) -> dict[str, Any]:
    return ctx.store[table].put(record, key="sys_id")


def seed(ctx: ProviderContext) -> None:
    """Populate all ServiceNow tables deterministically from ``ctx.world``."""
    world = ctx.world
    anchor = world.anchor
    base_ts = sn_datetime(anchor - timedelta(days=30))

    # ------------------------------------------------------------------
    # 1. Departments (cmn_department)
    # ------------------------------------------------------------------
    dept_ids: dict[str, str] = {}
    for dept in world.departments:
        dept_ids[dept.id] = _sid("cmn_department", dept.id)

    user_ids: dict[str, str] = {"admin": _sid("sys_user", "admin")}
    for person in world.employees:
        user_ids[person.id] = _sid("sys_user", person.id)

    for dept in world.departments:
        _put(
            ctx,
            "cmn_department",
            {
                "sys_id": dept_ids[dept.id],
                "id": dept.id,
                "name": dept.name,
                "description": dept.description,
                "cost_center": dept.cost_center,
                "dept_head": user_ids.get(dept.head_id, ""),
                "parent": dept_ids.get(dept.parent_id, "") if dept.parent_id else "",
                "sys_created_on": base_ts,
                "sys_updated_on": base_ts,
            },
        )

    # ------------------------------------------------------------------
    # 2. Users (sys_user) — built-in admin + all world employees
    # ------------------------------------------------------------------
    _put(
        ctx,
        "sys_user",
        {
            "sys_id": user_ids["admin"],
            "user_name": "admin",
            "email": f"admin@{world.org.domain}",
            "first_name": "System",
            "last_name": "Administrator",
            "name": "System Administrator",
            "title": "ServiceNow Administrator",
            "department": dept_ids.get("it", ""),
            "manager": "",
            "location": "toronto",
            "phone": world.org.phone,
            "mobile_phone": "",
            "employee_number": "EMP-0000",
            "active": "true",
            "roles": "admin,itil,knowledge_admin",
            "sys_created_on": base_ts,
            "sys_updated_on": base_ts,
            "_person_id": "admin",
            "_department_id": "it",
        },
    )

    for person in world.employees:
        if person.is_admin:
            roles = "admin,itil,knowledge_admin"
        elif person.department_id == "it":
            roles = "itil,knowledge"
        else:
            roles = "snc_internal"
        _put(
            ctx,
            "sys_user",
            {
                "sys_id": user_ids[person.id],
                "user_name": person.username,
                "email": person.email,
                "first_name": person.first_name,
                "last_name": person.last_name,
                "name": person.display_name,
                "title": person.job_title,
                "department": dept_ids.get(person.department_id or "", ""),
                "manager": user_ids.get(person.manager_id or "", ""),
                "location": person.office_id or "",
                "phone": person.phone_business or "",
                "mobile_phone": person.phone_mobile or "",
                "employee_number": person.employee_id or "",
                "active": "true" if person.active else "false",
                "roles": roles,
                "sys_created_on": base_ts,
                "sys_updated_on": base_ts,
                "_person_id": person.id,
                "_department_id": person.department_id or "",
            },
        )

    # ------------------------------------------------------------------
    # 3. Groups (sys_user_group) & Memberships (sys_user_grmember)
    # ------------------------------------------------------------------
    group_ids: dict[str, str] = {}
    group_members: dict[str, list[str]] = {}

    for dept in world.departments:
        gid = _sid("sys_user_group", f"dept:{dept.id}")
        group_ids[dept.id] = gid
        _put(
            ctx,
            "sys_user_group",
            {
                "sys_id": gid,
                "name": dept.name,
                "description": dept.description,
                "email": f"{dept.mail_nickname}@{world.org.domain}",
                "manager": user_ids.get(dept.head_id, ""),
                "active": "true",
                "type": "department",
                "sys_created_on": base_ts,
                "sys_updated_on": base_ts,
            },
        )
        members = [user_ids[p.id] for p in world.active_employees if p.department_id == dept.id]
        group_members[dept.id] = members

    it_staff = [p for p in world.active_employees if p.department_id == "it"]
    it_lead = next((p for p in it_staff if p.is_admin), it_staff[0])
    security_staff = [p for p in it_staff if p.is_admin or "security" in p.job_title.lower()]
    cab_person_ids = [pid for pid in ("p002", "p018", "p025", "p035", "p036") if pid in user_ids]

    ops_groups = [
        (
            "it_service_desk",
            "IT Service Desk",
            "Frontline IT support, endpoint provisioning, and incident triage.",
            f"servicedesk@{world.org.domain}",
            user_ids[it_lead.id],
            [user_ids["admin"], *(user_ids[p.id] for p in it_staff)],
        ),
        (
            "security_operations",
            "Security Operations",
            "SIEM triage, vulnerability response, IAM governance, and incident containment.",
            f"secops@{world.org.domain}",
            user_ids[it_lead.id],
            [user_ids["admin"], *(user_ids[p.id] for p in security_staff)],
        ),
        (
            "change_advisory_board",
            "Change Advisory Board",
            "Reviews, authorizes, and schedules normal and emergency production changes.",
            f"cab@{world.org.domain}",
            user_ids.get("p002", user_ids[it_lead.id]),
            [user_ids["admin"], *(user_ids[pid] for pid in cab_person_ids)],
        ),
    ]

    for key, name, desc, email, manager_sid, member_sids in ops_groups:
        gid = _sid("sys_user_group", key)
        group_ids[key] = gid
        _put(
            ctx,
            "sys_user_group",
            {
                "sys_id": gid,
                "name": name,
                "description": desc,
                "email": email,
                "manager": manager_sid,
                "active": "true",
                "type": "itil",
                "sys_created_on": base_ts,
                "sys_updated_on": base_ts,
            },
        )
        # Deduplicate while preserving deterministic order.
        group_members[key] = list(dict.fromkeys(member_sids))

    for gkey, member_sids in group_members.items():
        gid = group_ids[gkey]
        for uid in member_sids:
            _put(
                ctx,
                "sys_user_grmember",
                {
                    "sys_id": _sid("sys_user_grmember", gkey, uid),
                    "user": uid,
                    "group": gid,
                    "sys_created_on": base_ts,
                    "sys_updated_on": base_ts,
                },
            )

    # ------------------------------------------------------------------
    # 4. User Criteria (user_criteria)
    # ------------------------------------------------------------------
    uc_ids = {
        "all_employees": _sid("user_criteria", "all_employees"),
        "finance_advisory": _sid("user_criteria", "finance_advisory"),
        "security_ops": _sid("user_criteria", "security_ops"),
        "hr_confidential": _sid("user_criteria", "hr_confidential"),
    }

    criteria_rows = [
        {
            "sys_id": uc_ids["all_employees"],
            "name": "All Active Employees",
            "active": "true",
            "groups": "",
            "departments": "",
            "roles": "",
            "match_all": "false",
            "sys_created_on": base_ts,
            "sys_updated_on": base_ts,
        },
        {
            "sys_id": uc_ids["finance_advisory"],
            "name": "Finance, Audit & Advisory Staff",
            "active": "true",
            "groups": ",".join(group_ids[k] for k in ("finance", "audit", "advisory") if k in group_ids),
            "departments": ",".join(dept_ids[k] for k in ("finance", "audit", "advisory") if k in dept_ids),
            "roles": "admin,itil",
            "match_all": "false",
            "sys_created_on": base_ts,
            "sys_updated_on": base_ts,
        },
        {
            "sys_id": uc_ids["security_ops"],
            "name": "Security Operations & Administrators",
            "active": "true",
            "groups": group_ids["security_operations"],
            "departments": "",
            "roles": "admin,itil",
            "match_all": "false",
            "sys_created_on": base_ts,
            "sys_updated_on": base_ts,
        },
        {
            "sys_id": uc_ids["hr_confidential"],
            "name": "People & Culture Confidential",
            "active": "true",
            "groups": group_ids.get("people", ""),
            "departments": dept_ids.get("people", ""),
            "roles": "admin,itil",
            "match_all": "false",
            "sys_created_on": base_ts,
            "sys_updated_on": base_ts,
        },
    ]
    for row in criteria_rows:
        _put(ctx, "user_criteria", row)

    # ------------------------------------------------------------------
    # 5. Knowledge Bases (kb_knowledge_base) & Articles (kb_knowledge)
    # ------------------------------------------------------------------
    kb_ids = {
        "it": _sid("kb_knowledge_base", "it_kb"),
        "finance_audit": _sid("kb_knowledge_base", "finance_audit_kb"),
        "security": _sid("kb_knowledge_base", "security_restricted_kb"),
        "hr": _sid("kb_knowledge_base", "hr_confidential_kb"),
    }

    kb_bases = [
        (
            "it",
            "IT Knowledge Base",
            "Self-service IT guides, troubleshooting runbooks, and workplace tech standards for all staff.",
            user_ids.get("p035", user_ids["admin"]),
            uc_ids["all_employees"],
        ),
        (
            "finance_audit",
            "Finance & Audit KB",
            "Internal accounting close procedures, audit workpaper standards, and advisory billing policies.",
            user_ids.get("p025", user_ids["admin"]),
            uc_ids["finance_advisory"],
        ),
        (
            "security",
            "Security Restricted KB",
            "Confidential security operations playbooks, break-glass procedures, and vulnerability remediation SOPs.",
            user_ids.get("p037", user_ids["admin"]),
            uc_ids["security_ops"],
        ),
        (
            "hr",
            "HR Confidential KB",
            "Restricted People & Culture policies, compensation bands, and employee relations protocols.",
            user_ids.get("p031", user_ids["admin"]),
            uc_ids["hr_confidential"],
        ),
    ]
    for key, title, desc, owner, criteria_id in kb_bases:
        _put(
            ctx,
            "kb_knowledge_base",
            {
                "sys_id": kb_ids[key],
                "title": title,
                "description": desc,
                "owner": owner,
                "kb_managers": owner,
                "active": "true",
                "can_read_user_criteria": criteria_id,
                "sys_created_on": base_ts,
                "sys_updated_on": base_ts,
            },
        )

    # 18 KB articles across IT (8), Finance & Audit (4), Security Restricted (4), HR Confidential (2)
    kb_specs: list[tuple[str, str, str, str, str, str, str, int, int]] = [
        # (kb_key, criteria_key, category, author_pid, workflow_state, short_desc, text, days_ago, views)
        (
            "it",
            "all_employees",
            "Network & VPN",
            "p036",
            "published",
            "VPN & Zero Trust Client Setup Guide",
            "Install the Halcyon Zero Trust agent from Company Portal, authenticate with SSO + MFA, and select the nearest regional gateway (Toronto, New York, Chicago, or London).",
            18,
            245,
        ),
        (
            "it",
            "all_employees",
            "Identity & Access",
            "p036",
            "published",
            "MFA Enrollment and Hardware Security Keys",
            "All Halcyon employees must register at least two MFA methods (FIDO2 hardware key or authenticator app). Submit an IT Service Desk ticket to request a replacement YubiKey.",
            15,
            198,
        ),
        (
            "it",
            "all_employees",
            "Collaboration",
            "p039",
            "published",
            "Microsoft 365, Teams, and SharePoint Access Guide",
            "Client engagement folders live in SharePoint under the Client Engagements site. Request external guest sharing via your engagement partner before inviting client contacts.",
            12,
            176,
        ),
        (
            "it",
            "all_employees",
            "Endpoints",
            "p039",
            "published",
            "New Hire Laptop Provisioning Checklist",
            "Standard laptops ship pre-enrolled in Intune with FileVault/BitLocker encryption, Defender EDR, Office 365, and Zoom pre-installed.",
            10,
            134,
        ),
        (
            "it",
            "all_employees",
            "Workplace AV",
            "p039",
            "published",
            "Conference Room AV and Zoom Rooms Quickstart",
            "Tap the room tablet to join scheduled Zoom or Teams meetings. For HDMI presentation issues in Toronto Boardroom A, cycle the USB-C dock power.",
            7,
            112,
        ),
        (
            "it",
            "all_employees",
            "Identity & Access",
            "p036",
            "published",
            "Self-Service Password Reset and SSO Troubleshooting",
            "If SSO login loops occur in Chrome or Edge, clear cookies for login.microsoftonline.com and re-authenticate. Account lockouts auto-clear after 15 minutes.",
            5,
            221,
        ),
        (
            "it",
            "all_employees",
            "Data & Analytics",
            "p038",
            "published",
            "Power BI and Data Warehouse Access Request Process",
            "Advisory and Audit analysts can request read-only warehouse roles by specifying the engagement code and manager approval in the ServiceNow catalog.",
            3,
            89,
        ),
        (
            "it",
            "all_employees",
            "Endpoints",
            "p035",
            "draft",
            "macOS Sequoia Upgrade Readiness Notes (Draft)",
            "Draft compatibility testing notes for macOS Sequoia with CaseWare, VPN agent v4.2, and Defender EDR. Do not distribute broadly until CAB sign-off.",
            2,
            14,
        ),
        (
            "finance_audit",
            "finance_advisory",
            "Accounting Close",
            "p026",
            "published",
            "Month-End Close Reconciliation Runbook",
            "Close checklist covering QuickBooks Online bank feeds, WIP accrual validation, inter-office FX adjustments, and controller sign-off by business day 5.",
            14,
            95,
        ),
        (
            "finance_audit",
            "finance_advisory",
            "Billing & AR",
            "p025",
            "published",
            "Client Engagement Billing and Retainer Guidelines",
            "Fixed-fee and retainer invoices are generated on the 1st of each month. Partner approval is required for write-downs exceeding $5,000.",
            9,
            118,
        ),
        (
            "finance_audit",
            "finance_advisory",
            "Audit Standards",
            "p004",
            "published",
            "PCAOB & IFRS Audit Workpaper Retention Policy",
            "Final audit workpapers must be archived within 45 days of report release date and retained for 7 years in immutable SharePoint storage.",
            6,
            142,
        ),
        (
            "finance_audit",
            "finance_advisory",
            "Advisory Operations",
            "p018",
            "published",
            "Transaction Advisory Data Room Governance",
            "Virtual data rooms for M&A due diligence require watermarking, view-only permissions for third-party counsel, and weekly access audits.",
            4,
            87,
        ),
        (
            "security",
            "security_ops",
            "Incident Response",
            "p037",
            "published",
            "SIEM Alert Triage and Containment Playbook",
            "CONFIDENTIAL: Step-by-step containment workflow for impossible-travel alerts, token replay detection, and immediate Azure AD session revocation.",
            11,
            64,
        ),
        (
            "security",
            "security_ops",
            "Vulnerability Management",
            "p037",
            "published",
            "Zero-Day Emergency Patching SOP",
            "CONFIDENTIAL: Critical CVEs (CVSS >= 9.0) trigger an emergency CAB change within 4 hours and mandatory endpoint remediation within 24 hours.",
            8,
            52,
        ),
        (
            "security",
            "security_ops",
            "IAM Governance",
            "p035",
            "published",
            "Break-Glass Privileged Access Procedure",
            "CONFIDENTIAL: Emergency global administrator credentials are sealed in dual-custody HSM vaults. Every checkout triggers an automated P1 security incident.",
            5,
            41,
        ),
        (
            "security",
            "security_ops",
            "Compliance",
            "p037",
            "published",
            "SOC 2 Type II Penetration Test Findings Remediation",
            "CONFIDENTIAL: Internal tracking of Q3 external penetration test findings, WAF rule tuning, and API gateway rate-limit hardening.",
            2,
            37,
        ),
        (
            "hr",
            "hr_confidential",
            "Compensation",
            "p031",
            "published",
            "Executive Compensation and Partner Equity Bands",
            "HR CONFIDENTIAL: FY2026 salary bands, partner draw tiers, and discretionary bonus calibration guidelines restricted to People & Culture leadership.",
            13,
            29,
        ),
        (
            "hr",
            "hr_confidential",
            "Employee Relations",
            "p031",
            "published",
            "Confidential Employee Relations Investigation Protocol",
            "HR CONFIDENTIAL: Intake, witness interview documentation, legal privilege escalation, and retention rules for workplace investigations.",
            4,
            22,
        ),
    ]

    for idx, (kb_key, uc_key, category, author_pid, wf_state, short_desc, text, days_ago, views) in enumerate(
        kb_specs, start=1
    ):
        number = f"KB{10000 + idx:07d}"
        created = sn_datetime(anchor - timedelta(days=days_ago + 10))
        updated = sn_datetime(anchor - timedelta(days=days_ago, hours=idx % 6))
        author_sid = user_ids.get(author_pid, user_ids["admin"])
        author_uname = ctx.store["sys_user"].get(author_sid)["user_name"]
        _put(
            ctx,
            "kb_knowledge",
            {
                "sys_id": _sid("kb_knowledge", number),
                "number": number,
                "short_description": short_desc,
                "text": text,
                "workflow_state": wf_state,
                "kb_knowledge_base": kb_ids[kb_key],
                "kb_category": category,
                "author": author_sid,
                "active": "true",
                "can_read_user_criteria": uc_ids[uc_key],
                "valid_to": (anchor + timedelta(days=730)).strftime("%Y-%m-%d"),
                "sys_view_count": str(views),
                "sys_created_on": created,
                "sys_updated_on": updated,
                "sys_created_by": author_uname,
                "sys_updated_by": author_uname,
            },
        )

    # ------------------------------------------------------------------
    # 6. Incidents (incident) — 20 realistic IT ops incidents
    # ------------------------------------------------------------------
    # (caller_pid, assignee_pid, group_key, state, impact, urgency, priority, category, short_desc, desc, days_ago, work_note, comment)
    inc_specs: list[tuple[str, str, str, str, str, str, str, str, str, str, int, str, str]] = [
        (
            "p018",
            "p036",
            "it_service_desk",
            "2",
            "1",
            "2",
            "2",
            "network",
            "VPN tunnel drops intermittently for New York Advisory team",
            "Maya Chen reports WireGuard/Zero Trust VPN disconnects every 20 minutes while uploading large due diligence models.",
            2,
            "Investigating NY gateway MTU settings and session timeout logs.",
            "Hi Maya, we identified packet loss on the US-East gateway and are failing over traffic now.",
        ),
        (
            "p004",
            "p035",
            "it_service_desk",
            "1",
            "1",
            "1",
            "1",
            "software",
            "Production SharePoint Client Engagements site returning 503",
            "Audit team unable to sync FY2026 workpapers in Toronto office; intermittent HTTP 503 errors.",
            1,
            "Escalated to Microsoft Premier Support; reviewing Azure Front Door health probes.",
            "We are actively working this high-priority outage and will provide an update in 30 minutes.",
        ),
        (
            "p025",
            "p038",
            "it_service_desk",
            "2",
            "2",
            "1",
            "2",
            "database",
            "QuickBooks Online to Data Warehouse nightly sync delayed",
            "Finance close dashboard missing October 14 AR aging balances.",
            2,
            "Checked ETL pipeline job #4821; rate-limit retry exhausted on invoice endpoint.",
            "Re-running the incremental financial sync now; dashboard will refresh within 20 minutes.",
        ),
        (
            "p037",
            "p037",
            "security_operations",
            "2",
            "1",
            "1",
            "1",
            "security",
            "Impossible travel alert on external contractor SSO account",
            "SIEM detected authentication attempts from Toronto and Frankfurt within 12 minutes.",
            1,
            "Revoked active refresh tokens and placed conditional access block pending user verification.",
            "",
        ),
        (
            "p012",
            "p039",
            "it_service_desk",
            "2",
            "2",
            "2",
            "3",
            "hardware",
            "Docking station dual-monitor flicker in Chicago Tax suite",
            "Rajesh Iyer's external monitors blank out when joining Zoom screen shares.",
            4,
            "Ordered replacement Thunderbolt 4 dock firmware update package.",
            "Firmware update scheduled for 3pm CT today.",
        ),
        (
            "p031",
            "p036",
            "security_operations",
            "1",
            "2",
            "1",
            "2",
            "security",
            "HR payroll SFTP key rotation failed on staging",
            "Automated key rollover script exited with permission denied on partner SFTP endpoint.",
            3,
            "Comparing SSH key fingerprint against vendor allowlist.",
            "Coordinating with payroll vendor to whitelist the new ED25519 key.",
        ),
        (
            "p005",
            "p039",
            "it_service_desk",
            "3",
            "2",
            "3",
            "4",
            "software",
            "CaseWare Working Papers license activation prompt",
            "Sofia Alvarez prompted to reactivate license after Windows cumulative update.",
            5,
            "Waiting on vendor license portal reset confirmation.",
            "We requested a license reset from CaseWare support and will follow up once complete.",
        ),
        (
            "p018",
            "p039",
            "it_service_desk",
            "6",
            "3",
            "2",
            "4",
            "inquiry",
            "Request hardware FIDO2 backup key for international travel",
            "Maya Chen requested a backup YubiKey ahead of London client workshops.",
            8,
            "Issued YubiKey 5C NFC asset #YK-0194 and verified enrollment in Entra ID.",
            "Your backup security key has been enrolled and delivered to the New York reception desk.",
        ),
        (
            "p019",
            "p038",
            "it_service_desk",
            "2",
            "2",
            "2",
            "3",
            "software",
            "Power BI semantic model refresh timeout on Northwind deal",
            "Transaction Advisory model exceeding 30-minute gateway timeout during peak hours.",
            3,
            "Profiling DAX query plan and incremental partition policy.",
            "We are optimizing the refresh partitions so the model completes in under 5 minutes.",
        ),
        (
            "p026",
            "p036",
            "it_service_desk",
            "7",
            "2",
            "2",
            "3",
            "network",
            "Expense portal SSO SAML assertion clock skew",
            "Finance staff saw 'Invalid SAML Assertion' errors Monday morning.",
            12,
            "Corrected NTP drift on identity proxy node; verified SAML logins.",
            "SSO logins to the expense portal are restored.",
        ),
        (
            "p040",
            "p039",
            "it_service_desk",
            "1",
            "3",
            "2",
            "4",
            "software",
            "Salesforce Outlook add-in failing to log client emails",
            "Growth team reports side-panel hangs on 'Authenticating...' in Outlook Web.",
            4,
            "Checking OAuth connected app token policy for Outlook add-in.",
            "Investigating the Salesforce add-in authentication loop.",
        ),
        (
            "p022",
            "p039",
            "it_service_desk",
            "2",
            "2",
            "2",
            "3",
            "hardware",
            "London office conference room Zoom Room mic muted intermittently",
            "Nadia Petrova reported audio dropouts during client steering committee.",
            5,
            "DSP firmware diagnostic queued for London Level 22 Room B.",
            "Scheduling a quick audio controller reset outside UK business hours.",
        ),
        (
            "p001",
            "p035",
            "it_service_desk",
            "2",
            "1",
            "2",
            "2",
            "hardware",
            "Managing Partner laptop battery health degraded below 60%",
            "Eleanor Whitfield's ThinkPad X1 Carbon drains rapidly during board meetings.",
            2,
            "Preparing hot-swap replacement unit with full Intune profile migration.",
            "A replacement laptop is being staged and will be ready for handoff tomorrow morning.",
        ),
        (
            "p032",
            "p036",
            "it_service_desk",
            "7",
            "3",
            "3",
            "5",
            "inquiry",
            "Add new hire onboarding distribution list alias",
            "Ethan Morales requested onboarding@halcyonadvisory.example distribution alias.",
            14,
            "Created Exchange distribution list and assigned People & Culture owners.",
            "The onboarding distribution alias is live.",
        ),
        (
            "p013",
            "p039",
            "it_service_desk",
            "6",
            "2",
            "2",
            "3",
            "software",
            "Tax preparation VM sluggish during return batch export",
            "Claire Dubois reported high CPU on shared tax RDS host.",
            9,
            "Rebalanced RDS session host pool and scaled vCPU allocation.",
            "Performance has been restored on the tax virtual desktop pool.",
        ),
        (
            "p028",
            "p038",
            "it_service_desk",
            "1",
            "2",
            "1",
            "2",
            "database",
            "ACH payment batch export file missing vendor remittance column",
            "Thomas Reid flagged schema mismatch after recent billing template update.",
            1,
            "Diffing export template v2.4 against bank NACHA spec.",
            "We identified the missing column mapping and are preparing a hotfix.",
        ),
        (
            "p037",
            "p035",
            "security_operations",
            "1",
            "1",
            "2",
            "2",
            "security",
            "Unpatched OpenSSL package flagged on analytics staging VM",
            "Qualys scanner reported High severity CVE on internal staging host.",
            3,
            "Linked to emergency patching SOP; staging isolated from prod subnet.",
            "",
        ),
        (
            "p007",
            "p039",
            "it_service_desk",
            "7",
            "3",
            "3",
            "4",
            "hardware",
            "Replace frayed USB-C charger for New York audit associate",
            "Aisha Bello requested replacement 100W USB-C power adapter.",
            16,
            "Dispatched spare adapter from NY IT closet.",
            "Replacement charger delivered.",
        ),
        (
            "p041",
            "p036",
            "it_service_desk",
            "3",
            "3",
            "2",
            "4",
            "network",
            "Marketing webinar platform blocked by guest Wi-Fi firewall",
            "Gabriel Santos unable to stream rehearsal from Toronto guest SSID.",
            6,
            "Awaiting security sign-off to allow RTMP outbound on guest VLAN.",
            "Pending security review for temporary RTMP firewall exception.",
        ),
        (
            "p020",
            "p038",
            "it_service_desk",
            "6",
            "2",
            "3",
            "4",
            "software",
            "Python environment SSL certificate verification error on VPN",
            "Chloe Martin encountered Zscaler/Zero Trust root CA error in uv/pip.",
            11,
            "Published corporate root CA bundle instructions and configured SSL_CERT_FILE.",
            "Configured the trusted certificate bundle on your workstation.",
        ),
    ]

    journal_counter = 0
    for idx, spec in enumerate(inc_specs, start=1):
        (
            caller_pid,
            assignee_pid,
            group_key,
            state,
            impact,
            urgency,
            priority,
            category,
            short_desc,
            desc,
            days_ago,
            work_note,
            comment,
        ) = spec
        number = f"INC{10000 + idx:07d}"
        inc_sid = _sid("incident", number)
        opened_dt = anchor - timedelta(days=days_ago + 2, hours=(idx * 3) % 8)
        updated_dt = anchor - timedelta(days=days_ago, hours=idx % 5)
        opened_ts = sn_datetime(opened_dt)
        updated_ts = sn_datetime(updated_dt)
        caller_sid = user_ids.get(caller_pid, user_ids["admin"])
        assignee_sid = user_ids.get(assignee_pid, user_ids["admin"])
        caller_uname = ctx.store["sys_user"].get(caller_sid)["user_name"]
        assignee_uname = ctx.store["sys_user"].get(assignee_sid)["user_name"]
        active = "false" if state in ("7", "8") else "true"
        resolved_at = updated_ts if state in ("6", "7") else ""
        closed_at = updated_ts if state == "7" else ""
        close_code = "Solved (Permanently)" if state in ("6", "7") else ""
        close_notes = comment if state in ("6", "7") else ""

        _put(
            ctx,
            "incident",
            {
                "sys_id": inc_sid,
                "number": number,
                "short_description": short_desc,
                "description": desc,
                "state": state,
                "priority": priority,
                "impact": impact,
                "urgency": urgency,
                "category": category,
                "subcategory": "",
                "caller_id": caller_sid,
                "opened_by": caller_sid,
                "assigned_to": assignee_sid,
                "assignment_group": group_ids[group_key],
                "active": active,
                "work_notes": work_note,
                "comments": comment,
                "close_code": close_code,
                "close_notes": close_notes,
                "opened_at": opened_ts,
                "resolved_at": resolved_at,
                "closed_at": closed_at,
                "sys_created_on": opened_ts,
                "sys_updated_on": updated_ts,
                "sys_created_by": caller_uname,
                "sys_updated_by": assignee_uname,
            },
        )

        if work_note:
            journal_counter += 1
            _put(
                ctx,
                "sys_journal_field",
                {
                    "sys_id": _sid("sys_journal_field", f"inc-{idx}-wn"),
                    "name": "incident",
                    "element": "work_notes",
                    "element_id": inc_sid,
                    "value": work_note,
                    "sys_created_on": updated_ts,
                    "sys_updated_on": updated_ts,
                    "sys_created_by": assignee_uname,
                },
            )
        if comment:
            journal_counter += 1
            _put(
                ctx,
                "sys_journal_field",
                {
                    "sys_id": _sid("sys_journal_field", f"inc-{idx}-cm"),
                    "name": "incident",
                    "element": "comments",
                    "element_id": inc_sid,
                    "value": comment,
                    "sys_created_on": updated_ts,
                    "sys_updated_on": updated_ts,
                    "sys_created_by": assignee_uname,
                },
            )

    # ------------------------------------------------------------------
    # 7. Change Requests (change_request) — 10 realistic ITSM changes
    # ------------------------------------------------------------------
    chg_specs: list[tuple[str, str, str, str, str, str, str, str, str, int]] = [
        # (type, state, risk, impact, priority, group_key, req_pid, assign_pid, short_desc, days_ago)
        (
            "normal",
            "-2",
            "3",
            "2",
            "3",
            "change_advisory_board",
            "p035",
            "p036",
            "Upgrade US-East Zero Trust VPN gateways to firmware v4.2.3",
            1,
        ),
        (
            "emergency",
            "-1",
            "2",
            "1",
            "1",
            "security_operations",
            "p037",
            "p035",
            "Emergency OpenSSL CVE patch across analytics and staging VMs",
            1,
        ),
        (
            "standard",
            "3",
            "4",
            "3",
            "4",
            "it_service_desk",
            "p036",
            "p039",
            "Rotate TLS certificates on internal Halcyon intranet portals",
            9,
        ),
        (
            "normal",
            "-3",
            "2",
            "2",
            "2",
            "change_advisory_board",
            "p025",
            "p038",
            "Migrate QuickBooks Online nightly ETL connector to OAuth 2.0 PKCE",
            2,
        ),
        (
            "standard",
            "-2",
            "4",
            "3",
            "4",
            "it_service_desk",
            "p039",
            "p039",
            "Deploy Zoom Rooms audio DSP firmware to London and Toronto offices",
            4,
        ),
        (
            "normal",
            "-4",
            "3",
            "2",
            "3",
            "change_advisory_board",
            "p018",
            "p038",
            "Enable Power BI incremental refresh for Advisory client workspaces",
            3,
        ),
        (
            "emergency",
            "3",
            "2",
            "1",
            "1",
            "security_operations",
            "p037",
            "p036",
            "Enforce Conditional Access FIDO2 MFA for privileged admin accounts",
            11,
        ),
        (
            "standard",
            "0",
            "4",
            "3",
            "4",
            "it_service_desk",
            "p031",
            "p036",
            "Provision automated SCIM lifecycle sync for People & Culture HRIS",
            5,
        ),
        (
            "normal",
            "-5",
            "3",
            "2",
            "3",
            "change_advisory_board",
            "p004",
            "p035",
            "Configure immutable 7-year retention lock on Audit SharePoint library",
            2,
        ),
        (
            "standard",
            "3",
            "4",
            "3",
            "4",
            "it_service_desk",
            "p035",
            "p036",
            "Expand Chicago office secondary ISP BGP failover capacity",
            14,
        ),
    ]

    for idx, (ctype, state, risk, impact, prio, gkey, req_pid, assign_pid, short_desc, days_ago) in enumerate(
        chg_specs, start=1
    ):
        number = f"CHG{30000 + idx:07d}"
        chg_sid = _sid("change_request", number)
        created_dt = anchor - timedelta(days=days_ago + 3)
        updated_dt = anchor - timedelta(days=days_ago, hours=idx % 4)
        start_dt = anchor + timedelta(days=2 - (idx % 3))
        end_dt = start_dt + timedelta(hours=2)
        req_sid = user_ids.get(req_pid, user_ids["admin"])
        assign_sid = user_ids.get(assign_pid, user_ids["admin"])
        req_uname = ctx.store["sys_user"].get(req_sid)["user_name"]
        assign_uname = ctx.store["sys_user"].get(assign_sid)["user_name"]
        active = "false" if state in ("3", "4") else "true"
        work_note = f"CAB change ticket {number} tracked by {assign_uname}."

        _put(
            ctx,
            "change_request",
            {
                "sys_id": chg_sid,
                "number": number,
                "short_description": short_desc,
                "description": f"{short_desc}. Coordinated with Halcyon Advisory Group engineering and operations.",
                "type": ctype,
                "state": state,
                "risk": risk,
                "impact": impact,
                "priority": prio,
                "active": active,
                "assignment_group": group_ids[gkey],
                "assigned_to": assign_sid,
                "requested_by": req_sid,
                "opened_by": req_sid,
                "justification": "Maintain availability, compliance, and security posture across Halcyon offices.",
                "implementation_plan": "Execute staged rollout in non-prod, verify health checks, then roll to production.",
                "backout_plan": "Revert configuration snapshot and restore previous release artifact within 15 minutes.",
                "test_plan": "Validate SSO login, API health probes, and monitoring alerts post-change.",
                "start_date": sn_datetime(start_dt),
                "end_date": sn_datetime(end_dt),
                "work_notes": work_note,
                "comments": "",
                "sys_created_on": sn_datetime(created_dt),
                "sys_updated_on": sn_datetime(updated_dt),
                "sys_created_by": req_uname,
                "sys_updated_by": assign_uname,
            },
        )
        _put(
            ctx,
            "sys_journal_field",
            {
                "sys_id": _sid("sys_journal_field", f"chg-{idx}-wn"),
                "name": "change_request",
                "element": "work_notes",
                "element_id": chg_sid,
                "value": work_note,
                "sys_created_on": sn_datetime(updated_dt),
                "sys_updated_on": sn_datetime(updated_dt),
                "sys_created_by": assign_uname,
            },
        )

    # Seed sequence counters inside store.meta so reset restores them deterministically.
    ctx.store.meta["seq"] = {
        "incident": 10000 + len(inc_specs),
        "change_request": 30000 + len(chg_specs),
        "kb_knowledge": 10000 + len(kb_specs),
    }
    ctx.store.meta["kb_ids"] = kb_ids
    ctx.store.meta["group_ids"] = group_ids
    ctx.store.meta["uc_ids"] = uc_ids
    ctx.store.meta["dept_ids"] = dept_ids

    # Register default OAuth client (lenient mode accepts any client too).
    ctx.tokens.register_client(
        "servicenow-emulator-client",
        "servicenow-emulator-secret",
        name="Halcyon ServiceNow Integration",
    )
