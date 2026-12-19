"""Deterministic seeding of Greenhouse Recruiting state from the shared Halcyon World."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from emulators.core.clock import isoformat_z, utc
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.greenhouse import common as c
from emulators.world.documents import MIME_PDF, MIME_TEXT, make_pdf, make_text

SOURCES: tuple[tuple[str, int, str], ...] = (
    ("Careers Page", 1, "Marketing"),
    ("LinkedIn", 2, "Job Boards"),
    ("Employee Referral", 3, "Referrals"),
    ("Executive Search Agency", 4, "Agencies"),
    ("Direct Sourcing", 5, "Prospecting"),
    ("Campus Recruiting", 6, "Events"),
)

REJECTION_REASONS: tuple[tuple[str, int, str], ...] = (
    ("Lacking Required Experience", 1, "We rejected them"),
    ("Role Filled", 1, "We rejected them"),
    ("Compensation Mismatch", 1, "We rejected them"),
    ("Technical Assessment", 1, "We rejected them"),
    ("Withdrew Application", 2, "They rejected us"),
    ("Accepted Another Offer", 2, "They rejected us"),
)

CLOSE_REASONS: tuple[str, ...] = (
    "Position Filled",
    "Budget Frozen",
    "Role Reprioritized",
    "Merged with Another Requisition",
)

# (name, req_id, dept_ext, office_ext, status, confidential, hm_ids, rec_ids, coord_ids,
#  openings_count, salary_min, salary_max, currency, summary_html)
JOB_SPECS: tuple[tuple[Any, ...], ...] = (
    (
        "Senior Audit Associate",
        "REQ-2026-001",
        "audit",
        "toronto",
        "open",
        False,
        ("p006",),
        ("p033",),
        ("p032",),
        2,
        76000,
        96000,
        "CAD",
        (
            "<div class='job-description'>"
            "<p>Lead financial statement audit fieldwork for mid-market commercial and logistics clients "
            "under IFRS and US GAAP, supervise junior associates, and partner directly with Halcyon "
            "Assurance managers and partners.</p>"
            "<h3>Responsibilities</h3>"
            "<ul><li>Execute risk-based audit procedures across revenue, inventory, and internal controls.</li>"
            "<li>Draft clear audit workpapers in CaseWare and mentor first-year staff accountants.</li>"
            "<li>Present fieldwork findings to client controllers and CFOs.</li></ul>"
            "<h3>Qualifications</h3>"
            "<ul><li>CPA designation (or final CFE/exam stage) with 3+ years of public accounting audit.</li>"
            "<li>Strong working knowledge of IFRS, ASPE, and US GAAP.</li></ul>"
            "</div>"
        ),
    ),
    (
        "Tax Manager",
        "REQ-2026-002",
        "tax",
        "chicago",
        "open",
        False,
        ("p012",),
        ("p033",),
        ("p032",),
        1,
        105000,
        132000,
        "USD",
        (
            "<div class='job-description'>"
            "<p>Manage corporate and cross-border US/Canada tax compliance, R&amp;D credit studies, and "
            "proactive tax planning engagements for Halcyon Advisory Group's growing Midwest client base.</p>"
            "<h3>Responsibilities</h3>"
            "<ul><li>Review federal, multi-state, and cross-border corporate tax returns.</li>"
            "<li>Lead ASC 740 tax provision reviews and transfer pricing documentation.</li>"
            "<li>Advise founders and CFOs on M&amp;A tax structuring.</li></ul>"
            "<h3>Qualifications</h3>"
            "<ul><li>CPA or JD/MST with 5+ years of corporate tax experience in public accounting.</li></ul>"
            "</div>"
        ),
    ),
    (
        "Data Analyst, Advisory",
        "REQ-2026-003",
        "advisory",
        "new_york",
        "open",
        False,
        ("p019",),
        ("p033",),
        ("p032",),
        2,
        82000,
        104000,
        "USD",
        (
            "<div class='job-description'>"
            "<p>Build financial models, Quality of Earnings analytics, and Power BI dashboards supporting "
            "Transaction Advisory and fractional CFO client engagements out of our New York office.</p>"
            "<h3>Responsibilities</h3>"
            "<ul><li>Transform client ERP and ledger extracts into clean SQL/Python analytical models.</li>"
            "<li>Design executive KPI packs and working-capital bridges for buy-side and sell-side deals.</li></ul>"
            "<h3>Qualifications</h3>"
            "<ul><li>2+ years in financial analytics, transaction advisory, or BI engineering.</li>"
            "<li>Fluency in SQL, Python, Excel financial modeling, and Power BI.</li></ul>"
            "</div>"
        ),
    ),
    (
        "Senior Data Platform Engineer",
        "REQ-2026-004",
        "it",
        "toronto",
        "open",
        False,
        ("p035",),
        ("p033",),
        ("p032",),
        2,
        125000,
        155000,
        "CAD",
        (
            "<div class='job-description'>"
            "<p>Architect and harden Halcyon's internal data platform, automated client ingestion pipelines, "
            "and Zero Trust analytics workspace.</p>"
            "<h3>Responsibilities</h3>"
            "<ul><li>Design Python/SQL data pipelines and governed lakehouse datasets.</li>"
            "<li>Enforce RBAC, audit logging, and encryption across Microsoft 365 and cloud workloads.</li></ul>"
            "<h3>Qualifications</h3>"
            "<ul><li>5+ years in data engineering or backend platform engineering with Python and Postgres.</li></ul>"
            "</div>"
        ),
    ),
    (
        "Transaction Advisory Manager",
        "REQ-2026-005",
        "advisory",
        "london",
        "open",
        False,
        ("p018",),
        ("p033",),
        ("p032",),
        1,
        92000,
        118000,
        "GBP",
        (
            "<div class='job-description'>"
            "<p>Lead financial due diligence, valuation reviews, and post-merger integration workstreams "
            "for UK and transatlantic mid-market clients.</p>"
            "<h3>Responsibilities</h3>"
            "<ul><li>Own Quality of Earnings reports, net debt analysis, and management Q&amp;A sessions.</li>"
            "<li>Collaborate with New York and Toronto Advisory partners on cross-border deals.</li></ul>"
            "<h3>Qualifications</h3>"
            "<ul><li>ACA/ACCA/CFA with 5+ years in transaction services or corporate finance.</li></ul>"
            "</div>"
        ),
    ),
    (
        "VP of Operations (Confidential Search)",
        "REQ-2026-006",
        "finance",
        "toronto",
        "open",
        True,
        ("p001", "p002"),
        ("p031",),
        (),
        1,
        195000,
        235000,
        "CAD",
        (
            "<div class='job-description'>"
            "<p>Confidential executive search reporting to the Managing Partner &amp; CEO and COO to scale "
            "firmwide practice operations, multi-office delivery capacity, and operational governance.</p>"
            "</div>"
        ),
    ),
    (
        "Revenue Operations Specialist",
        "REQ-2026-007",
        "finance",
        "toronto",
        "closed",
        False,
        ("p025",),
        ("p033",),
        ("p032",),
        1,
        74000,
        88000,
        "CAD",
        (
            "<div class='job-description'>"
            "<p>Streamline engagement billing, QuickBooks Online reconciliation, and WIP forecasting "
            "across Halcyon's practice areas.</p>"
            "</div>"
        ),
    ),
    (
        "Content Strategy Lead",
        "REQ-2026-008",
        "growth",
        "new_york",
        "draft",
        False,
        ("p040",),
        ("p033",),
        ("p032",),
        1,
        95000,
        115000,
        "USD",
        (
            "<div class='job-description'>"
            "<p>Own Halcyon Advisory Group's thought-leadership calendar, CFO briefing series, and "
            "practice-area proposal narratives.</p>"
            "</div>"
        ),
    ),
)

# (first, last, company, title, email_local, phone, location, tags, school, degree, discipline, summary)
CANDIDATE_SPECS: tuple[tuple[Any, ...], ...] = (
    (
        "Elena",
        "Vance",
        "Borealis Assurance LLP",
        "Audit Associate",
        "elena.vance",
        "+14165550141",
        "Toronto, ON, Canada",
        ["CPA", "IFRS", "CaseWare", "Public Accounting"],
        "University of Toronto",
        "Bachelor of Commerce",
        "Accounting",
        "CPA with 4 years of external audit fieldwork across logistics, manufacturing, and SaaS entities.",
    ),
    (
        "Marcus",
        "Delgado",
        "Lakeshore Accounting Partners",
        "Senior Staff Accountant",
        "marcus.delgado",
        "+14165550142",
        "Toronto, ON, Canada",
        ["US GAAP", "Internal Controls", "PCAOB"],
        "York University",
        "BBA",
        "Accounting & Finance",
        "Focused on PCAOB internal control walkthroughs, inventory observation, and revenue testing.",
    ),
    (
        "Nadia",
        "Al-Mansoor",
        "Sterling Chartered Accountants",
        "Senior Audit Associate",
        "nadia.almansoor",
        "+14165550143",
        "Toronto, ON, Canada",
        ["CPA", "IFRS", "Audit Lead"],
        "University of Waterloo",
        "Master of Accounting",
        "Accounting",
        "Experienced audit senior leading teams of 4 associates on multi-entity consolidations.",
    ),
    (
        "Connor",
        "Gallagher",
        "Midwest Tax Advisory",
        "Tax Supervisor",
        "connor.gallagher",
        "+13125550144",
        "Chicago, IL, United States",
        ["CPA", "Corporate Tax", "ASC 740", "Transfer Pricing"],
        "University of Illinois Urbana-Champaign",
        "MS",
        "Taxation",
        "6 years in federal and multi-state corporate compliance, ASC 740 provisions, and R&D credits.",
    ),
    (
        "Priyanka",
        "Deshmukh",
        "Meridian Capital Analytics",
        "Senior Financial Data Analyst",
        "priyanka.deshmukh",
        "+12125550145",
        "New York, NY, United States",
        ["Python", "SQL", "Power BI", "Financial Modeling"],
        "New York University",
        "MS",
        "Business Analytics",
        "Builds automated Quality of Earnings workbooks, SQL pipelines, and executive Power BI suites.",
    ),
    (
        "Devon",
        "Brooks",
        "Hudson Valuation Group",
        "Advisory Analyst",
        "devon.brooks",
        "+12125550146",
        "New York, NY, United States",
        ["Excel", "Power BI", "Due Diligence"],
        "Baruch College",
        "BBA",
        "Finance",
        "Financial analyst supporting buy-side working capital models and SaaS cohort retention analyses.",
    ),
    (
        "Sora",
        "Takahashi",
        "Cobalt Data Systems",
        "Senior Data Engineer",
        "sora.takahashi",
        "+14165550147",
        "Toronto, ON, Canada",
        ["Python", "PostgreSQL", "dbt", "Zero Trust"],
        "University of British Columbia",
        "BSc",
        "Computer Science",
        "7 years architecting Python ETL platforms, governed Postgres warehouses, and RBAC pipelines.",
    ),
    (
        "Liam",
        "O'Connor",
        "Northstar Cloud Ltd",
        "Platform Data Engineer",
        "liam.oconnor",
        "+14165550148",
        "Toronto, ON, Canada",
        ["Python", "Spark", "Azure", "Terraform"],
        "McMaster University",
        "BEng",
        "Software Engineering",
        "Builds resilient cloud ingestion services and automated CI/CD observability stacks.",
    ),
    (
        "Amara",
        "Mensah",
        "Thames Corporate Finance",
        "Transaction Services Assistant Manager",
        "amara.mensah",
        "+442079460149",
        "London, ENG, United Kingdom",
        ["ACA", "Due Diligence", "QoE", "Valuation"],
        "London School of Economics",
        "BSc",
        "Accounting & Finance",
        "ACA-qualified transaction advisor across 18 mid-market European private equity acquisitions.",
    ),
    (
        "Oliver",
        "Pemberton",
        "Bishopsgate Advisory LLP",
        "Senior Deal Analyst",
        "oliver.pemberton",
        "+442079460150",
        "London, ENG, United Kingdom",
        ["CFA", "Financial Modeling", "M&A"],
        "University of Warwick",
        "BSc",
        "Economics",
        "Specializes in sell-side vendor due diligence and post-merger finance integration.",
    ),
    (
        "Camila",
        "Rojas",
        "Great Lakes Tax Group",
        "Senior Tax Associate",
        "camila.rojas",
        "+13125550151",
        "Chicago, IL, United States",
        ["Corporate Tax", "R&D Credits", "Sales Tax"],
        "DePaul University",
        "BS",
        "Accounting",
        "Handles multi-state corporate returns and state nexus studies for SaaS and retail clients.",
    ),
    (
        "Toby",
        "Keller",
        "Oakridge Consulting",
        "Junior BI Analyst",
        "toby.keller",
        "+12125550152",
        "New York, NY, United States",
        ["SQL", "Tableau", "Excel"],
        "Rutgers University",
        "BS",
        "Economics",
        "1.5 years building operational dashboards and ad-hoc revenue queries.",
    ),
    (
        "Hannah",
        "Lindqvist",
        "Mapleleaf Billing Solutions",
        "Billing Operations Analyst",
        "hannah.lindqvist",
        "+14165550153",
        "Toronto, ON, Canada",
        ["QuickBooks Online", "RevOps", "AR/AP", "Forecasting"],
        "Queen's University",
        "BCom",
        "Commerce",
        "Automated monthly WIP-to-invoice reconciliation reducing DSO by 11 days.",
    ),
    (
        "Mateo",
        "Silveira",
        "Beacon B2B Media",
        "Senior Content Strategist",
        "mateo.silveira",
        "+12125550154",
        "New York, NY, United States",
        ["B2B Content", "Thought Leadership", "Editorial"],
        "Columbia University",
        "BA",
        "English",
        "Leads executive research reports and demand-generation content for advisory firms.",
    ),
    # Confidential-search-only candidates (ONLY apply to REQ-2026-006 VP of Operations!)
    (
        "Catherine",
        "Beaumont",
        "Vanguard Professional Services",
        "SVP, Practice Operations",
        "catherine.beaumont",
        "+14165550155",
        "Toronto, ON, Canada",
        ["Executive", "Practice Operations", "Multi-Office Scaling", "P&L"],
        "Rotman School of Management",
        "MBA",
        "Strategy & Operations",
        "14 years scaling multi-office advisory and assurance practices from 80 to 450 staff.",
    ),
    (
        "Richard",
        "Vaughn",
        "Keystone Advisory Worldwide",
        "VP, Operations & Delivery",
        "richard.vaughn",
        "+14165550156",
        "Toronto, ON, Canada",
        ["Executive", "Utilization", "Operational Excellence"],
        "Ivey Business School",
        "HBA",
        "Business Administration",
        "Led firmwide resource management, ERP transformation, and North American delivery governance.",
    ),
)


def _stage_interviews(
    stage_idx: int, stage_name: str, interview_id: int, kit_id: int
) -> list[dict[str, Any]]:
    meta = {
        0: (
            "Resume & Credential Screen",
            False,
            15,
            ["Does candidate meet core credentials & experience bar?"],
        ),
        1: (
            "Recruiter Phone Screen",
            True,
            30,
            ["Motivation for Halcyon Advisory Group", "Compensation & location alignment"],
        ),
        2: (
            "Technical / Case Interview",
            True,
            60,
            ["Depth on domain technical case study", "Structured problem-solving under ambiguity"],
        ),
        3: (
            "Partner Panel",
            True,
            60,
            ["Client presence and advisory judgment", "Long-term leadership trajectory"],
        ),
        4: (
            "Offer Review & Alignment",
            False,
            30,
            ["Compensation package alignment", "Target start date and onboarding plan"],
        ),
    }
    iv_name, schedulable, minutes, qs = meta.get(stage_idx, (stage_name, True, 45, ["Overall evaluation"]))
    return [
        {
            "id": interview_id,
            "name": iv_name,
            "schedulable": schedulable,
            "estimated_minutes": minutes,
            "default_interviewer_users": [],
            "interview_kit": {
                "id": kit_id,
                "content": f"Structured evaluation guide for {iv_name}.",
                "questions": [{"id": idx + 1, "question": q} for idx, q in enumerate(qs)],
            },
        }
    ]


def build_default_stages(
    ctx: ProviderContext,
    job_id: int,
    created_at: str,
) -> list[Record]:
    """Create the 5 canonical Halcyon recruiting stages for a job and persist them in ``job_stages``."""
    stages: list[Record] = []
    for priority, name in enumerate(c.DEFAULT_STAGE_NAMES):
        stage_id = c.next_id(ctx, "job_stage", start=40002101)
        iv_def_id = c.next_id(ctx, "interview_def", start=40002201)
        kit_id = c.next_id(ctx, "interview_kit", start=40002301)
        rec: Record = {
            "id": stage_id,
            "name": name,
            "created_at": created_at,
            "updated_at": created_at,
            "job_id": job_id,
            "priority": priority,
            "interviews": _stage_interviews(priority, name, iv_def_id, kit_id),
        }
        ctx.store["job_stages"].put(rec)
        stages.append(rec)
    return stages


def seed_greenhouse(ctx: ProviderContext) -> None:
    """Populate Greenhouse Harvest & Job Board collections deterministically from ``ctx.world``."""
    world = ctx.world
    anchor = utc(world.anchor)

    def ts(days_ago: int = 0, hours_offset: int = 0) -> str:
        dt: datetime = anchor - timedelta(days=days_ago) + timedelta(hours=hours_offset)
        return isoformat_z(dt)

    # Touch all collections so snapshots & state endpoints know them even when empty.
    for cname in (
        "departments",
        "offices",
        "users",
        "sources",
        "rejection_reasons",
        "close_reasons",
        "jobs",
        "job_stages",
        "candidates",
        "applications",
        "scheduled_interviews",
        "scorecards",
        "offers",
        "activity_feeds",
        "attachments",
        "webhooks",
    ):
        ctx.store.collection(cname)

    # 1. Users from world.active_employees
    world_to_user: dict[str, Record] = {}
    for idx, emp in enumerate(world.active_employees):
        uid = c.next_id(ctx, "user", start=40001001)
        created = (
            isoformat_z(datetime(emp.hire_date.year, emp.hire_date.month, emp.hire_date.day, 9, 0))
            if emp.hire_date
            else ts(365 - idx)
        )
        user_rec: Record = {
            "id": uid,
            "name": emp.display_name,
            "first_name": emp.first_name,
            "last_name": emp.last_name,
            "primary_email_address": emp.email,
            "updated_at": ts(2),
            "created_at": created,
            "disabled": False,
            "site_admin": bool(emp.is_admin),
            "emails": [emp.email],
            "employee_id": emp.employee_id or f"EMP-{idx + 1:04d}",
            "linked_candidate_ids": [],
            "_world_id": emp.id,
            "_username": emp.username,
            "_department_ext": emp.department_id,
            "_office_ext": emp.office_id,
        }
        ctx.store["users"].put(user_rec)
        world_to_user[emp.id] = user_rec

    all_users = ctx.store["users"].values()

    def pick_user(world_id: str, fallback_idx: int = 0) -> Record | None:
        if world_id in world_to_user:
            return world_to_user[world_id]
        if all_users:
            return all_users[fallback_idx % len(all_users)]
        return None

    # 2. Departments from world.departments
    dept_ext_to_id: dict[str, int] = {}
    for dept in world.departments:
        dept_ext_to_id[dept.id] = c.next_id(ctx, "department", start=40000101)

    children_by_dept: dict[str, list[str]] = {}
    for dept in world.departments:
        if dept.parent_id:
            children_by_dept.setdefault(dept.parent_id, []).append(dept.id)

    for dept in world.departments:
        did = dept_ext_to_id[dept.id]
        child_exts = children_by_dept.get(dept.id, [])
        ctx.store["departments"].put(
            {
                "id": did,
                "name": dept.name,
                "parent_id": dept_ext_to_id.get(dept.parent_id) if dept.parent_id else None,
                "parent_department_external_id": dept.parent_id,
                "child_ids": [dept_ext_to_id[ce] for ce in child_exts if ce in dept_ext_to_id],
                "child_department_external_ids": child_exts,
                "external_id": dept.id,
            }
        )

    # 3. Offices from world.offices
    office_ext_to_id: dict[str, int] = {}
    primary_contact = pick_user("p001", 0)
    for office in world.offices:
        oid = c.next_id(ctx, "office", start=40000201)
        office_ext_to_id[office.id] = oid
        loc_text = f"{office.address.city}, {office.address.state}, {office.address.country}"
        ctx.store["offices"].put(
            {
                "id": oid,
                "name": office.name,
                "location": {"name": loc_text},
                "primary_contact_user_id": primary_contact["id"] if primary_contact else None,
                "parent_id": None,
                "parent_office_external_id": None,
                "child_ids": [],
                "child_office_external_ids": [],
                "external_id": office.id,
            }
        )

    # 4. Reference tables: sources, rejection_reasons, close_reasons
    source_records: list[Record] = []
    for name, tid, tname in SOURCES:
        sid = c.next_id(ctx, "source", start=40000301)
        rec = {"id": sid, "name": name, "type": {"id": tid, "name": tname}}
        ctx.store["sources"].put(rec)
        source_records.append(rec)

    rejection_records: list[Record] = []
    for name, tid, tname in REJECTION_REASONS:
        rid = c.next_id(ctx, "rejection_reason", start=40000401)
        rec = {"id": rid, "name": name, "type": {"id": tid, "name": tname}}
        ctx.store["rejection_reasons"].put(rec)
        rejection_records.append(rec)

    close_records: list[Record] = []
    for name in CLOSE_REASONS:
        cid = c.next_id(ctx, "close_reason", start=40000501)
        rec = {"id": cid, "name": name}
        ctx.store["close_reasons"].put(rec)
        close_records.append(rec)

    # 5. Jobs + Stages + Openings
    jobs_list: list[Record] = []
    stages_by_job: dict[int, list[Record]] = {}
    default_dept_id = next(iter(dept_ext_to_id.values()), None)
    default_office_id = next(iter(office_ext_to_id.values()), None)

    for jidx, spec in enumerate(JOB_SPECS):
        (
            jname,
            req_id,
            dept_ext,
            office_ext,
            status,
            confidential,
            hm_wids,
            rec_wids,
            coord_wids,
            openings_n,
            sal_min,
            sal_max,
            currency,
            html_desc,
        ) = spec
        jid = c.next_id(ctx, "job", start=40002001)
        created_at = ts(45 - jidx * 3)
        opened_at = ts(44 - jidx * 3) if status in ("open", "closed") else None
        closed_at = ts(5) if status == "closed" else None
        updated_at = ts(3 - (jidx % 3))

        dept_id = dept_ext_to_id.get(dept_ext, default_dept_id)
        office_id = office_ext_to_id.get(office_ext, default_office_id)
        dept_ids = [dept_id] if dept_id is not None else []
        office_ids = [office_id] if office_id is not None else []

        hms = [c.user_summary(u) for wid in hm_wids if (u := pick_user(wid)) is not None]
        recs = [
            c.user_summary(u, responsible=(i == 0))
            for i, wid in enumerate(rec_wids)
            if (u := pick_user(wid)) is not None
        ]
        coords = [
            c.user_summary(u, responsible=(i == 0))
            for i, wid in enumerate(coord_wids)
            if (u := pick_user(wid)) is not None
        ]

        openings: list[dict[str, Any]] = []
        for k in range(openings_n):
            oid = c.next_id(ctx, "opening", start=40002501)
            openings.append(
                {
                    "id": oid,
                    "opening_id": f"{req_id}-{k + 1}",
                    "status": "open",
                    "opened_at": opened_at or created_at,
                    "closed_at": None,
                    "application_id": None,
                    "close_reason": None,
                }
            )

        job_rec: Record = {
            "id": jid,
            "name": jname,
            "requisition_id": req_id,
            "notes": html_desc,
            "confidential": confidential,
            "is_template": False,
            "copied_from_id": None,
            "status": status,
            "created_at": created_at,
            "opened_at": opened_at,
            "closed_at": closed_at,
            "updated_at": updated_at,
            "departments": [
                ctx.store["departments"].get(str(d)) for d in dept_ids if ctx.store["departments"].get(str(d))
            ],
            "offices": [
                ctx.store["offices"].get(str(o)) for o in office_ids if ctx.store["offices"].get(str(o))
            ],
            "hiring_team": {
                "hiring_managers": hms,
                "recruiters": recs,
                "coordinators": coords,
                "sourcers": [],
            },
            "openings": openings,
            "custom_fields": {
                "employment_type": "Full-time",
                "salary_range": {"min_value": sal_min, "max_value": sal_max, "unit": currency},
            },
            "keyed_custom_fields": {},
            "_department_ids": dept_ids,
            "_office_ids": office_ids,
            "_board_html": html_desc,
        }
        ctx.store["jobs"].put(job_rec)
        jobs_list.append(job_rec)
        stages_by_job[jid] = build_default_stages(ctx, jid, created_at)

    # 6. Candidates + real PDF/text resume blobs
    recruiter_default = pick_user("p033", 0)
    recruiter_exec = pick_user("p031", 0)
    coordinator_default = pick_user("p032", 0)
    candidates_list: list[Record] = []

    for cidx, cspec in enumerate(CANDIDATE_SPECS):
        (
            first,
            last,
            company,
            title,
            email_local,
            phone,
            location,
            tags,
            school,
            degree,
            discipline,
            summary,
        ) = cspec
        cid = c.next_id(ctx, "candidate", start=40003001)
        created_at = ts(30 - cidx)
        updated_at = ts(max(1, 14 - (cidx % 12)))
        is_exec_cand = cidx >= 14
        rec_u = recruiter_exec if is_exec_cand else recruiter_default
        coord_u = None if is_exec_cand else coordinator_default

        cand_rec: Record = {
            "id": cid,
            "first_name": first,
            "last_name": last,
            "company": company,
            "title": title,
            "created_at": created_at,
            "updated_at": updated_at,
            "last_activity": updated_at,
            "is_private": is_exec_cand,
            "photo_url": None,
            "attachments": [],
            "application_ids": [],
            "phone_numbers": [{"value": phone, "type": "mobile"}],
            "addresses": [{"value": location, "type": "home"}],
            "email_addresses": [{"value": f"{email_local}@candidates.example", "type": "personal"}],
            "website_addresses": [],
            "social_media_addresses": [
                {"value": f"https://linkedin.example/in/{email_local.replace('.', '-')}"}
            ],
            "recruiter": c.user_summary(rec_u) if rec_u else None,
            "coordinator": c.user_summary(coord_u) if coord_u else None,
            "can_email": True,
            "tags": list(tags),
            "applications": [],
            "educations": [
                {
                    "id": c.next_id(ctx, "education", start=40003501),
                    "school_name": school,
                    "degree": degree,
                    "discipline": discipline,
                    "start_date": "2016-09-01",
                    "end_date": "2020-05-01",
                }
            ],
            "employments": [
                {
                    "id": c.next_id(ctx, "employment", start=40003601),
                    "company_name": company,
                    "title": title,
                    "start_date": "2022-06-01",
                    "end_date": None,
                }
            ],
            "custom_fields": {},
            "keyed_custom_fields": {},
        }
        ctx.store["candidates"].put(cand_rec)
        candidates_list.append(cand_rec)
        c.ensure_activity_feed(ctx, cid)

        # Render real parser-valid PDF resume and store in ctx.store.blobs
        pdf_bytes = make_pdf(
            f"{first} {last} - Resume",
            [
                f"{title} at {company} | {location}",
                f"Contact: {email_local}@candidates.example | {phone}",
                f"Profile: {summary}",
                f"Core Skills: {', '.join(tags)}",
                f"Education: {degree} in {discipline}, {school}",
            ],
            author=f"{first} {last}",
            created=anchor - timedelta(days=30 - cidx),
        )
        blob_key = ctx.store.blobs.put(pdf_bytes)
        att_id = c.next_id(ctx, "attachment", start=40009001)
        filename = f"{first}_{last}_Resume.pdf".replace(" ", "_")
        ctx.store["attachments"].put(
            {
                "id": att_id,
                "candidate_id": cid,
                "filename": filename,
                "type": "resume",
                "content_type": MIME_PDF,
                "size": len(pdf_bytes),
                "blob_sha256": blob_key,
                "created_at": created_at,
            }
        )
        # Add a plain-text cover letter for the first 3 candidates
        if cidx < 3:
            txt_bytes = make_text(
                f"Cover Letter - {first} {last}",
                [
                    "Dear Halcyon Advisory Group Hiring Team,",
                    f"I am excited to apply for an opportunity with Halcyon Advisory Group. {summary}",
                    f"Best regards,\n{first} {last}",
                ],
            )
            txt_key = ctx.store.blobs.put(txt_bytes)
            txt_att_id = c.next_id(ctx, "attachment", start=40009001)
            ctx.store["attachments"].put(
                {
                    "id": txt_att_id,
                    "candidate_id": cid,
                    "filename": f"{first}_{last}_Cover_Letter.txt".replace(" ", "_"),
                    "type": "cover_letter",
                    "content_type": MIME_TEXT,
                    "size": len(txt_bytes),
                    "blob_sha256": txt_key,
                    "created_at": created_at,
                }
            )

    # 7. Applications (21 applications across all 8 jobs, 5 stages, and active/rejected/hired!)
    # (cand_idx, job_idx, stage_idx, status, source_idx, rej_reason_idx_or_none, days_ago)
    app_specs: tuple[tuple[int, int, int, str, int, int | None, int], ...] = (
        # Job 0: Senior Audit Associate (open)
        (0, 0, 2, "active", 1, None, 22),  # Elena Vance - Technical / Case Interview
        (1, 0, 1, "active", 0, None, 19),  # Marcus Delgado - Recruiter Screen
        (2, 0, 4, "hired", 2, None, 28),  # Nadia Al-Mansoor - Hired (closes opening 2)
        (10, 0, 0, "rejected", 1, 0, 24),  # Camila Rojas - Rejected on Audit
        # Job 1: Tax Manager (open)
        (3, 1, 3, "active", 1, None, 20),  # Connor Gallagher - Partner Panel
        (10, 1, 2, "active", 0, None, 15),  # Camila Rojas - Technical / Case Interview
        (1, 1, 0, "active", 4, None, 8),  # Marcus Delgado - Application Review
        # Job 2: Data Analyst, Advisory (open)
        (4, 2, 4, "active", 2, None, 21),  # Priyanka Deshmukh - Offer stage (unresolved v2 offer!)
        (5, 2, 2, "active", 1, None, 14),  # Devon Brooks - Technical / Case Interview
        (11, 2, 1, "rejected", 0, 3, 18),  # Toby Keller - Rejected (Technical Assessment)
        # Job 3: Senior Data Platform Engineer (open)
        (6, 3, 3, "active", 4, None, 17),  # Sora Takahashi - Partner Panel
        (7, 3, 2, "active", 1, None, 12),  # Liam O'Connor - Technical / Case Interview
        (4, 3, 0, "active", 2, None, 9),  # Priyanka Deshmukh - cross-application (Application Review)
        # Job 4: Transaction Advisory Manager (open)
        (8, 4, 3, "active", 3, None, 16),  # Amara Mensah - Partner Panel
        (9, 4, 1, "active", 1, None, 11),  # Oliver Pemberton - Recruiter Screen
        (5, 4, 0, "rejected", 0, 0, 13),  # Devon Brooks - Rejected (Lacking Required Experience)
        # Job 6: Revenue Operations Specialist (closed)
        (12, 6, 4, "hired", 0, None, 35),  # Hannah Lindqvist - Hired (closes opening)
        (11, 6, 1, "rejected", 0, 1, 32),  # Toby Keller - Rejected (Role Filled)
        # Job 5: VP of Operations (Confidential Search!) — candidates 14 & 15 ONLY!
        (14, 5, 4, "active", 3, None, 18),  # Catherine Beaumont - Offer stage (confidential!)
        (15, 5, 3, "active", 3, None, 15),  # Richard Vaughn - Partner Panel (confidential!)
        # Job 7: Content Strategy Lead (draft)
        (13, 7, 0, "active", 4, None, 6),  # Mateo Silveira - Application Review (sourced prospect)
    )

    applications_list: list[Record] = []
    for aidx, (cidx, jidx, stage_idx, status, src_idx, rej_idx, days_ago) in enumerate(app_specs):
        cand = candidates_list[cidx]
        job = jobs_list[jidx]
        stages = stages_by_job[job["id"]]
        stage = stages[min(stage_idx, len(stages) - 1)]
        src = source_records[src_idx % len(source_records)]
        rej = rejection_records[rej_idx] if rej_idx is not None else None
        is_conf = bool(job["confidential"])
        cred_user = recruiter_exec if is_conf else recruiter_default

        app_id = c.next_id(ctx, "application", start=40004001)
        applied_at = ts(days_ago)
        last_activity_at = ts(max(1, days_ago - 6))
        rejected_at = ts(max(1, days_ago - 4)) if status == "rejected" else None

        app_rec: Record = {
            "id": app_id,
            "candidate_id": cand["id"],
            "prospect": False,
            "applied_at": applied_at,
            "rejected_at": rejected_at,
            "last_activity_at": last_activity_at,
            "location": {"address": cand["addresses"][0]["value"] if cand["addresses"] else ""},
            "source": {"id": src["id"], "public_name": src["name"]},
            "credited_to": c.user_summary(cred_user) if cred_user else None,
            "rejection_reason": rej,
            "rejection_details": None,
            "jobs": [{"id": job["id"], "name": job["name"]}],
            "job_post_id": job["id"],
            "status": status,
            "current_stage": {"id": stage["id"], "name": stage["name"]},
            "answers": [
                {
                    "question": "Are you legally authorized to work in the office location?",
                    "answer": "Yes",
                }
            ],
            "prospective_office": None,
            "prospective_department": None,
            "attachments": [],
            "custom_fields": {},
            "keyed_custom_fields": {},
        }
        ctx.store["applications"].put(app_rec)
        applications_list.append(app_rec)
        cand["application_ids"].append(app_id)

        # If hired, close an opening on that job
        if status == "hired":
            target_opening = next((o for o in reversed(job["openings"]) if o["status"] == "open"), None)
            if target_opening is not None:
                target_opening["status"] = "closed"
                target_opening["closed_at"] = last_activity_at
                target_opening["application_id"] = app_id
                target_opening["close_reason"] = close_records[0]

        # Seed initial activity & sample notes
        actor = cred_user or all_users[0]
        c.append_activity(
            ctx,
            cand["id"],
            "Application Received",
            f"Applied to {job['name']} via {src['name']}.",
            actor,
            created_at=applied_at,
        )
        if stage_idx > 0:
            c.append_activity(
                ctx,
                cand["id"],
                "Stage Change",
                f"Moved to {stage['name']} for {job['name']}.",
                actor,
                created_at=last_activity_at,
            )
        if aidx in (0, 4, 7, 10, 13, 18):
            c.append_note(
                ctx,
                cand["id"],
                f"Strong background aligned with {job['name']}; progressing smoothly through {stage['name']}.",
                actor,
                visibility="public",
                created_at=last_activity_at,
            )
        if aidx in (0, 7, 18):
            # Private note (used to verify fail-closed private note ACLs!)
            admin_u = c.default_admin_user(ctx) or actor
            c.append_note(
                ctx,
                cand["id"],
                f"Confidential compensation expectation discussed for {job['name']}; within approved band.",
                admin_u,
                visibility="private",
                private=True,
                created_at=last_activity_at,
            )

    # 8. Scheduled Interviews (incorporate any world.meetings of kind=="interview" + rich Halcyon interviews)
    interview_meetings = [m for m in world.meetings if m.kind == "interview"]
    scheduled_list: list[Record] = []

    for m_idx, mtg in enumerate(interview_meetings):
        app_rec = applications_list[m_idx % len(applications_list)]
        job_id = app_rec["jobs"][0]["id"]
        stage = stages_by_job[job_id][2]
        iv_def = stage["interviews"][0]
        org_u = world_to_user.get(mtg.organizer_id) or coordinator_default or all_users[0]
        iv_users = [
            world_to_user[pid] for pid in (*mtg.attendee_ids, *mtg.optional_ids) if pid in world_to_user
        ]
        if not iv_users:
            iv_users = [org_u]
        iv_id = c.next_id(ctx, "scheduled_interview", start=40005001)
        iv_rec: Record = {
            "id": iv_id,
            "application_id": app_rec["id"],
            "external_event_id": mtg.id,
            "start": {"date_time": isoformat_z(mtg.start)},
            "end": {"date_time": isoformat_z(mtg.end)},
            "location": mtg.location or f"{mtg.platform.title()} Meeting",
            "video_conferencing_url": f"https://meet.halcyonadvisory.example/interview/{iv_id}",
            "status": "complete" if mtg.happened else ("cancelled" if mtg.cancelled else "scheduled"),
            "created_at": isoformat_z(mtg.start - timedelta(days=3)),
            "updated_at": isoformat_z(mtg.start - timedelta(days=1)),
            "interview": {"id": iv_def["id"], "name": mtg.title or iv_def["name"]},
            "organizer": c.user_summary(org_u),
            "interviewers": [
                {
                    "id": u["id"],
                    "employee_id": u["employee_id"],
                    "name": u["name"],
                    "email": u["primary_email_address"],
                    "response_status": "accepted",
                    "scorecard_id": None,
                }
                for u in iv_users
            ],
        }
        ctx.store["scheduled_interviews"].put(iv_rec)
        scheduled_list.append(iv_rec)

    # Curated realistic Halcyon interviews across jobs & interviewers
    # (app_idx, stage_idx, organizer_wid, interviewer_wids, day_offset_from_anchor, status)
    iv_specs: tuple[tuple[int, int, str, tuple[str, ...], int, str], ...] = (
        (0, 2, "p032", ("p007", "p008"), -2, "complete"),  # Elena Vance - Audit Tech (Aisha, Ryan)
        (0, 3, "p032", ("p004", "p006"), 2, "scheduled"),  # Elena Vance - Partner Panel (Daniel, James)
        (1, 1, "p032", ("p033",), 1, "scheduled"),  # Marcus Delgado - Recruiter Screen (Leila)
        (2, 2, "p032", ("p005", "p007"), -18, "complete"),  # Nadia Al-Mansoor - Hired Audit Tech
        (4, 2, "p032", ("p013", "p014"), -4, "complete"),  # Connor Gallagher - Tax Tech (Claire, Omar)
        (4, 3, "p032", ("p012",), 3, "scheduled"),  # Connor Gallagher - Tax Partner Panel (Rajesh)
        (5, 2, "p032", ("p014",), 2, "scheduled"),  # Camila Rojas - Tax Tech (Omar)
        (7, 2, "p032", ("p020", "p024"), -5, "complete"),  # Priyanka Deshmukh - Advisory Tech (Chloe, Emily)
        (8, 2, "p032", ("p020",), 4, "scheduled"),  # Devon Brooks - Advisory Tech (Chloe)
        (10, 2, "p032", ("p037", "p038"), -3, "complete"),  # Sora Takahashi - Data Platform (Kwame, Isabella)
        (11, 2, "p032", ("p038",), 2, "scheduled"),  # Liam O'Connor - Data Platform (Isabella)
        (13, 3, "p032", ("p018", "p021"), -1, "complete"),  # Amara Mensah - London Advisory Panel
        (18, 3, "p031", ("p001", "p002"), -4, "complete"),  # Catherine Beaumont - Confidential VP Ops
        (19, 3, "p031", ("p002",), 3, "scheduled"),  # Richard Vaughn - Confidential VP Ops
    )

    curated_interviews: list[Record] = []
    for idx, (aidx, stage_idx, org_wid, iv_wids, day_offset, status) in enumerate(iv_specs):
        app_rec = applications_list[aidx]
        job_id = app_rec["jobs"][0]["id"]
        stage = stages_by_job[job_id][stage_idx]
        iv_def = stage["interviews"][0]
        org_u = pick_user(org_wid, 0) or all_users[0]
        iv_users = [u for wid in iv_wids if (u := pick_user(wid)) is not None]
        start_dt = anchor + timedelta(days=day_offset, hours=14 + (idx % 3))
        end_dt = start_dt + timedelta(minutes=int(iv_def["estimated_minutes"]))
        iv_id = c.next_id(ctx, "scheduled_interview", start=40005001)
        iv_rec = {
            "id": iv_id,
            "application_id": app_rec["id"],
            "external_event_id": f"cal-gh-{iv_id}",
            "start": {"date_time": isoformat_z(start_dt)},
            "end": {"date_time": isoformat_z(end_dt)},
            "location": f"Zoom — https://zoom.us/j/9{iv_id}",
            "video_conferencing_url": f"https://zoom.us/j/9{iv_id}",
            "status": status,
            "created_at": isoformat_z(start_dt - timedelta(days=3)),
            "updated_at": isoformat_z(start_dt - timedelta(days=1)),
            "interview": {"id": iv_def["id"], "name": stage["name"]},
            "organizer": c.user_summary(org_u),
            "interviewers": [
                {
                    "id": u["id"],
                    "employee_id": u["employee_id"],
                    "name": u["name"],
                    "email": u["primary_email_address"],
                    "response_status": "accepted",
                    "scorecard_id": None,
                }
                for u in iv_users
            ],
        }
        ctx.store["scheduled_interviews"].put(iv_rec)
        curated_interviews.append(iv_rec)
        scheduled_list.append(iv_rec)

    # 9. Scorecards (covering strong_yes, yes, no, definitely_not)
    # (curated_iv_idx, interviewer_wid, recommendation, skill_name, takeaway)
    sc_specs: tuple[tuple[int, str, str, str, str], ...] = (
        (
            0,
            "p007",
            "strong_yes",
            "IFRS & Audit Risk",
            "Exceptional walkthrough of revenue cut-off testing and CaseWare workpaper standards.",
        ),
        (
            0,
            "p008",
            "yes",
            "Team Collaboration",
            "Clear communication and solid experience coaching junior audit staff.",
        ),
        (
            3,
            "p005",
            "strong_yes",
            "Audit Execution",
            "Immediate senior-level readiness; recommended fast-track to Partner Panel.",
        ),
        (
            4,
            "p013",
            "yes",
            "Cross-Border Tax Compliance",
            "Strong ASC 740 command and practical multi-state compliance background.",
        ),
        (
            4,
            "p014",
            "yes",
            "Technical Tax Research",
            "Structured approach to transfer pricing and R&D credit documentation.",
        ),
        (
            7,
            "p020",
            "strong_yes",
            "SQL & Financial Modeling",
            "Built a clean QoE bridge live and spotted working-capital anomalies immediately.",
        ),
        (
            7,
            "p024",
            "yes",
            "Power BI & Analytics",
            "Clean DAX modeling and executive-ready visualization instincts.",
        ),
        (
            9,
            "p038",
            "strong_yes",
            "Python & Data Architecture",
            "Deep Postgres and dbt expertise; strong security and observability mindset.",
        ),
        (
            9,
            "p037",
            "no",
            "Zero Trust Governance",
            "Solid engineering fundamentals but limited hands-on cloud IAM policy auditing.",
        ),
        (
            11,
            "p018",
            "strong_yes",
            "Client Advisory Presence",
            "Polished transatlantic M&A diligence lead; strong culture fit for London practice.",
        ),
        (
            12,
            "p002",
            "strong_yes",
            "Executive Operations Leadership",
            "Proven multi-office scaling track record; ready to own firmwide delivery metrics.",
        ),
    )

    for iv_idx, iv_wid, rec_rating, attr_name, takeaway in sc_specs:
        iv = curated_interviews[iv_idx]
        app_rec = ctx.store["applications"].get(str(iv["application_id"]))
        iv_user = pick_user(iv_wid)
        if app_rec is None or iv_user is None:
            continue
        sc_id = c.next_id(ctx, "scorecard", start=40006001)
        interviewed_at = iv["start"]["date_time"]
        submitted_at = isoformat_z(
            utc(datetime.fromisoformat(interviewed_at.replace("Z", "+00:00"))) + timedelta(hours=2)
        )
        ratings_map: dict[str, list[str]] = {
            "strong_yes": [],
            "yes": [],
            "no": [],
            "definitely_not": [],
            "mixed": [],
        }
        ratings_map[rec_rating].append(attr_name)
        sc_rec: Record = {
            "id": sc_id,
            "updated_at": submitted_at,
            "created_at": submitted_at,
            "interview": iv["interview"]["name"],
            "interview_step": {"id": iv["interview"]["id"], "name": iv["interview"]["name"]},
            "candidate_id": app_rec["candidate_id"],
            "application_id": app_rec["id"],
            "interviewed_at": interviewed_at,
            "submitted_by": c.user_summary(iv_user),
            "interviewer": c.user_summary(iv_user),
            "submitted_at": submitted_at,
            "overall_recommendation": rec_rating,
            "attributes": [
                {"name": attr_name, "type": "Skills", "note": takeaway, "rating": rec_rating},
            ],
            "ratings": ratings_map,
            "questions": [{"id": 1, "question": "Key Takeaways", "answer": takeaway}],
        }
        ctx.store["scorecards"].put(sc_rec)
        for member in iv["interviewers"]:
            if member["id"] == iv_user["id"]:
                member["scorecard_id"] = sc_id

    # Add one `definitely_not` scorecard on rejected Toby Keller (app 9) so all 4 ratings exist
    rej_app = applications_list[9]
    chloe = pick_user("p020")
    if chloe is not None:
        sc_id = c.next_id(ctx, "scorecard", start=40006001)
        sc_time = ts(16)
        ctx.store["scorecards"].put(
            {
                "id": sc_id,
                "updated_at": sc_time,
                "created_at": sc_time,
                "interview": "Technical / Case Interview",
                "interview_step": {
                    "id": stages_by_job[rej_app["jobs"][0]["id"]][2]["interviews"][0]["id"],
                    "name": "Technical / Case Interview",
                },
                "candidate_id": rej_app["candidate_id"],
                "application_id": rej_app["id"],
                "interviewed_at": sc_time,
                "submitted_by": c.user_summary(chloe),
                "interviewer": c.user_summary(chloe),
                "submitted_at": sc_time,
                "overall_recommendation": "definitely_not",
                "attributes": [
                    {
                        "name": "SQL & Financial Modeling",
                        "type": "Skills",
                        "note": "Unable to complete core aggregation or balance-sheet tie-out.",
                        "rating": "definitely_not",
                    }
                ],
                "ratings": {
                    "strong_yes": [],
                    "yes": [],
                    "no": [],
                    "definitely_not": ["SQL & Financial Modeling"],
                    "mixed": [],
                },
                "questions": [
                    {
                        "id": 1,
                        "question": "Key Takeaways",
                        "answer": "Not ready for client-facing advisory data modeling.",
                    }
                ],
            }
        )

    # 10. Offers (unresolved, accepted, deprecated)
    # (app_idx, version, status, salary, bonus, currency, sent_days_ago, resolved_days_ago_or_none, starts_in_days)
    offer_specs: tuple[tuple[int, int, str, int, int, str, int, int | None, int], ...] = (
        (7, 1, "deprecated", 88000, 5000, "USD", 6, 4, 21),  # Priyanka v1 (deprecated)
        (7, 2, "unresolved", 96000, 8000, "USD", 2, None, 21),  # Priyanka v2 (unresolved, Data Analyst)
        (2, 1, "accepted", 86000, 6000, "CAD", 14, 11, 7),  # Nadia (accepted, Senior Audit Associate)
        (16, 1, "accepted", 82000, 4000, "CAD", 20, 17, -2),  # Hannah (accepted, RevOps)
        (
            18,
            1,
            "unresolved",
            220000,
            35000,
            "CAD",
            1,
            None,
            35,
        ),  # Catherine (unresolved, Confidential VP Ops)
    )

    for aidx, version, status, salary, bonus, currency, sent_ago, res_ago, starts_in in offer_specs:
        app_rec = applications_list[aidx]
        job = ctx.store["jobs"].get(str(app_rec["jobs"][0]["id"]))
        if job is None:
            continue
        opening = (
            next((o for o in job["openings"] if o.get("application_id") == app_rec["id"]), None)
            or next((o for o in job["openings"] if o["status"] == "open"), None)
            or (job["openings"][0] if job["openings"] else None)
        )
        oid = c.next_id(ctx, "offer", start=40007001)
        created_at = ts(sent_ago)
        updated_at = ts(res_ago if res_ago is not None else sent_ago)
        sent_date = (anchor - timedelta(days=sent_ago)).date().isoformat()
        resolved_at = ts(res_ago) if res_ago is not None else None
        starts_at = (anchor + timedelta(days=starts_in)).date().isoformat()
        ctx.store["offers"].put(
            {
                "id": oid,
                "version": version,
                "application_id": app_rec["id"],
                "job_id": job["id"],
                "candidate_id": app_rec["candidate_id"],
                "opening": dict(opening) if opening else None,
                "created_at": created_at,
                "updated_at": updated_at,
                "sent_at": sent_date,
                "resolved_at": resolved_at,
                "starts_at": starts_at,
                "status": status,
                "custom_fields": {
                    "salary": {"value": salary, "unit": currency},
                    "bonus": {"value": bonus, "unit": currency},
                    "employment_type": "Full-time",
                },
                "keyed_custom_fields": {},
            }
        )

    # 11. Sample seeded webhook (disabled by default so offline tests never try external DNS)
    wh_id = c.next_id(ctx, "webhook", start=40008001)
    ctx.store["webhooks"].put(
        {
            "id": wh_id,
            "name": "Halcyon HRIS Hire Sync",
            "endpoint": "https://hooks.halcyonadvisory.example/greenhouse/hire",
            "event": "candidate_hired",
            "events": ["candidate_hired"],
            "disabled": True,
            "error_email": "it@halcyonadvisory.example",
            "created_at": ts(40),
            "updated_at": ts(40),
            "_secret_key": "gh_whsec_halcyon_seed_disabled",
        }
    )
