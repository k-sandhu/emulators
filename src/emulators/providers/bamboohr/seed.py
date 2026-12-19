"""Deterministic BambooHR seeding projected from the shared Halcyon Advisory world."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.world.documents import render
from emulators.world.model import Person

_DIVISION_BY_DEPT: dict[str, str] = {
    "exec": "Leadership & Strategy",
    "audit": "Client Services",
    "tax": "Client Services",
    "advisory": "Client Services",
    "finance": "Corporate Operations",
    "people": "Corporate Operations",
    "it": "Corporate Operations",
    "growth": "Leadership & Strategy",
}

_CURRENCY_BY_OFFICE: dict[str, str] = {
    "toronto": "CAD",
    "new_york": "USD",
    "chicago": "USD",
    "london": "GBP",
}

_EMERGENCY_NAMES: tuple[str, ...] = (
    "Arthur Whitfield",
    "Chidi Okafor",
    "Vikram Raman",
    "Helena Kowalski",
    "Mateo Alvarez",
    "Claire Thornton",
    "Tunde Bello",
    "Siobhan Murphy",
    "Wei Zhang",
    "Beatriz Ferreira",
    "Lukas Schmidt",
    "Meera Iyer",
    "Henri Dubois",
    "Layla Haddad",
    "Min-Jun Kim",
    "Morgan Brooks",
    "Zainab Noor",
    "David Chen",
    "Rachel Adler",
    "Julien Martin",
    "Elena Ramirez",
    "Alexei Petrov",
    "Ama Osei",
    "Linh Nguyen",
    "Graham Hale",
    "Fiona O'Brien",
    "Miguel Sousa",
    "Charlotte Reid",
    "Rohan Patel",
    "Taylor Williams",
    "Nolan Grant",
    "Camila Morales",
    "Darius Farahani",
    "Casey Lee",
    "Priya Mehta",
    "Erik Johansson",
    "Abena Asante",
    "Marco Rossi",
    "Niamh Fitzgerald",
    "Hanna Cho",
    "Rafael Santos",
    "Owen Anderson",
    "Tariq Al-Sayed",
    "Aaron Stein",
    "Carlos Garcia",
    "Diane Henderson",
    "Kenji Tanaka",
)

_RELATIONSHIPS: tuple[str, ...] = ("Spouse", "Partner", "Sibling", "Parent")

FILE_CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "1", "name": "Offer Letters & Agreements", "canUploadFiles": "no"},
    {"id": "2", "name": "Onboarding & Policies", "canUploadFiles": "yes"},
    {"id": "3", "name": "Performance Reviews", "canUploadFiles": "no"},
    {"id": "4", "name": "HR Confidential", "canUploadFiles": "no"},
)


def _estimate_salary(person: Person, idx: int) -> int:
    title = person.job_title.lower()
    if "ceo" in title or "managing partner" in title:
        base = 340_000
    elif "chief" in title:
        base = 285_000
    elif "partner" in title and "talent" not in title:
        base = 255_000
    elif "director" in title or "head of" in title or "controller" in title:
        base = 188_000
    elif "senior" in title and "manager" in title:
        base = 154_000
    elif "manager" in title:
        base = 132_000
    elif "senior" in title:
        base = 108_000
    elif "engineer" in title or "analyst" in title or "consultant" in title:
        base = 96_000
    elif "generalist" in title or "partner" in title:
        base = 88_000
    else:
        base = 76_000
    # Small deterministic variance derived from stable_hash so each record is realistic.
    jitter = (int(stable_hash("bhr-comp", person.id, length=4), 16) % 9) * 1_500
    return base + jitter + ((idx % 3) * 500)


def _business_days(start: date, end: date) -> dict[str, str]:
    out: dict[str, str] = {}
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            out[cur.isoformat()] = "1"
        cur += timedelta(days=1)
    if not out:
        out[start.isoformat()] = "1"
    return out


def _next_weekday(d: date) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _add_business_days(start: date, count: int) -> date:
    cur = _next_weekday(start)
    remaining = max(0, count - 1)
    while remaining > 0:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            remaining -= 1
    return cur


def _seed_time_off_types(ctx: ProviderContext) -> dict[str, dict[str, Any]]:
    types_spec = [
        {
            "id": "1",
            "name": "Vacation",
            "units": "days",
            "color": "#2E8B57",
            "icon": "palm-trees",
            "defaultAllowance": 20.0,
            "policyType": "accruing",
        },
        {
            "id": "2",
            "name": "Sick",
            "units": "days",
            "color": "#D9534F",
            "icon": "stethoscope",
            "defaultAllowance": 10.0,
            "policyType": "accruing",
        },
        {
            "id": "3",
            "name": "Personal",
            "units": "days",
            "color": "#4A90D9",
            "icon": "calendar",
            "defaultAllowance": 5.0,
            "policyType": "discretionary",
        },
        {
            "id": "4",
            "name": "Parental",
            "units": "days",
            "color": "#8E44AD",
            "icon": "baby",
            "defaultAllowance": 60.0,
            "policyType": "discretionary",
        },
    ]
    coll = ctx.store["time_off_types"]
    out: dict[str, dict[str, Any]] = {}
    for rec in types_spec:
        coll.put(rec)
        out[rec["id"]] = rec
    return out


def _seed_time_off_requests(
    ctx: ProviderContext,
    emp_by_world_id: dict[str, dict[str, Any]],
    type_by_id: dict[str, dict[str, Any]],
) -> None:
    anchor = ctx.world.anchor.date()
    # Curated realistic mix of approved (past, current/overlapping anchor, future),
    # requested (pending approval by managers/HR), denied, and canceled.
    plan: list[tuple[str, str, int, int, str, str, str]] = [
        # (world_id, type_id, start_offset_days, biz_days, status, emp_note, mgr_note)
        # Currently out overlapping anchor so GET /time_off/whos_out is immediately populated:
        ("p008", "1", -1, 4, "approved", "Autumn cottage week in Muskoka", "Approved - coverage confirmed"),
        ("p021", "1", 0, 3, "approved", "Family visit in Austin", "Approved, enjoy your time off!"),
        ("p037", "2", 0, 2, "approved", "Recovering from seasonal flu", "Feel better soon."),
        ("p044", "3", -1, 2, "approved", "Moving apartments", "Approved."),
        # Past approved requests (used YTD balance):
        ("p005", "1", -45, 5, "approved", "Summer vacation in Portugal", "Approved."),
        ("p007", "1", -35, 3, "approved", "Long weekend family trip", "Approved by Sofia."),
        ("p007", "2", -20, 1, "approved", "Dental appointment recovery", "Approved."),
        ("p018", "1", -52, 5, "approved", "Late summer break", "Approved."),
        ("p031", "1", -40, 4, "approved", "Vancouver family reunion", "Approved."),
        ("p035", "1", -28, 3, "approved", "Lake Huron camping trip", "Approved."),
        ("p013", "1", -60, 5, "approved", "Quebec summer road trip", "Approved."),
        ("p026", "3", -15, 2, "approved", "Personal errands", "Approved."),
        # Upcoming approved requests:
        ("p004", "1", 10, 4, "approved", "Post-Q3 audit downtime", "Approved."),
        ("p022", "4", 14, 15, "approved", "Parental leave block 1", "Congratulations! Approved."),
        # Pending ("requested") requests — ready for manager/HR approval flows:
        ("p007", "1", 12, 3, "requested", "Thanksgiving travel plans", ""),
        ("p010", "3", 8, 2, "requested", "Personal family commitment", ""),
        ("p020", "1", 18, 4, "requested", "European autumn break", ""),
        ("p032", "1", 21, 3, "requested", "Visiting family in Denver", ""),
        ("p038", "2", 5, 1, "requested", "Scheduled outpatient procedure", ""),
        # Denied requests:
        (
            "p009",
            "1",
            6,
            5,
            "denied",
            "Week off during Northwind fieldwork",
            "Please reschedule after fieldwork closes.",
        ),
        (
            "p016",
            "1",
            -10,
            4,
            "denied",
            "Mid-quarter tax deadline week",
            "Cannot approve during Oct 15 filing week.",
        ),
        # Canceled requests:
        ("p014", "3", 15, 1, "canceled", "Appointment rescheduled", "Canceled by employee."),
        ("p042", "1", 25, 3, "canceled", "Conference dates shifted", "Canceled prior to review."),
    ]

    coll = ctx.store["time_off_requests"]
    req_seq = 1000
    for world_id, type_id, offset_days, biz_days, status, emp_note, mgr_note in plan:
        emp = emp_by_world_id.get(world_id)
        if emp is None:
            continue
        req_seq += 1
        start_d = _next_weekday(anchor + timedelta(days=offset_days))
        end_d = _add_business_days(start_d, biz_days)
        dates_map = _business_days(start_d, end_d)
        created_d = start_d - timedelta(days=14)
        changed_d = created_d + timedelta(days=2) if status != "requested" else created_d
        t_rec = type_by_id[type_id]
        approver_id = emp.get("supervisorId") or emp["id"]
        if status == "canceled":
            approver_id = emp["id"]
        notes: dict[str, str] = {}
        if emp_note:
            notes["employee"] = emp_note
        if mgr_note:
            notes["manager"] = mgr_note
        coll.put(
            {
                "id": str(req_seq),
                "employeeId": emp["id"],
                "name": emp["displayName"],
                "status": status,
                "statusLastChanged": changed_d.isoformat(),
                "statusLastChangedByUserId": approver_id,
                "typeId": type_id,
                "typeName": t_rec["name"],
                "start": start_d.isoformat(),
                "end": end_d.isoformat(),
                "created": created_d.isoformat(),
                "amount": len(dates_map),
                "unit": t_rec["units"],
                "dates": dates_map,
                "notes": notes,
            }
        )
    ctx.store.meta["seq_time_off_requests"] = req_seq


def _seed_goals(ctx: ProviderContext, emp_by_world_id: dict[str, dict[str, Any]]) -> None:
    year = ctx.world.anchor.year
    goal_specs: list[tuple[str, str, str, int, str, str]] = [
        (
            "p001",
            f"FY{year} Firm Growth & Partner Succession Plan",
            "Expand mid-market advisory revenue by 18% while finalizing FY2027 partner promotions.",
            78,
            "in_progress",
            f"{year}-12-31",
        ),
        (
            "p004",
            f"PCAOB & CPAB FY{year} Audit Quality Review",
            "Achieve zero material inspection findings across all public and mid-market assurance engagements.",
            85,
            "in_progress",
            f"{year}-11-30",
        ),
        (
            "p005",
            "Standardize Northwind & Bluefin Workpaper Templates",
            "Roll out automated sampling and PBC tracking checklists across New York audit teams.",
            70,
            "in_progress",
            f"{year}-11-15",
        ),
        (
            "p007",
            "Complete CPA Senior Assurance Accreditation",
            "Lead two end-to-end revenue recognition fieldwork modules and pass final peer review.",
            90,
            "in_progress",
            f"{year}-12-15",
        ),
        (
            "p012",
            "Cross-Border US/Canada Transfer Pricing Practice",
            "Publish firm guidance memo and onboard 5 new multi-jurisdictional corporate tax clients.",
            100,
            "completed",
            f"{year}-09-30",
        ),
        (
            "p018",
            "Scale Transaction Advisory & Fractional CFO Playbook",
            "Deliver 6 Series B/C readiness engagements with >92% client NPS.",
            80,
            "in_progress",
            f"{year}-12-31",
        ),
        (
            "p019",
            "Automate Financial Due Diligence Data Room Ingestion",
            "Cut initial QoE workbook build time by 35% across Advisory engagements.",
            65,
            "in_progress",
            f"{year}-12-01",
        ),
        (
            "p025",
            "Close Monthly Financials in Under 5 Business Days",
            "Streamline inter-office billing reconciliations across Toronto, NY, Chicago, and London.",
            100,
            "completed",
            f"{year}-08-31",
        ),
        (
            "p031",
            "Launch Halcyon Onboarding & Performance Calibration v2",
            "Unify 30/60/90 onboarding milestones and bi-annual compensation bands in BambooHR.",
            88,
            "in_progress",
            f"{year}-12-15",
        ),
        (
            "p032",
            "Roll Out Multi-Office Benefits Open Enrollment",
            "Achieve 100% employee enrollment completion across US, Canada, and UK offices.",
            60,
            "in_progress",
            f"{year}-11-20",
        ),
        (
            "p035",
            "Zero-Trust SSO & Hardware MFA Rollout",
            "Enforce phishing-resistant MFA and automated HRIS-to-IdP provisioning for all 45 active staff.",
            95,
            "in_progress",
            f"{year}-11-01",
        ),
        (
            "p040",
            f"FY{year} Enterprise Pipeline & Thought Leadership",
            "Generate $4.2M qualified advisory pipeline via quarterly CFO roundtables.",
            72,
            "in_progress",
            f"{year}-12-31",
        ),
    ]
    coll = ctx.store["goals"]
    goal_seq = 6000
    for world_id, title, desc, pct, status, due in goal_specs:
        emp = emp_by_world_id.get(world_id)
        if emp is None:
            continue
        goal_seq += 1
        shared = [emp["supervisorId"]] if emp.get("supervisorId") else []
        coll.put(
            {
                "id": str(goal_seq),
                "employeeId": emp["id"],
                "title": title,
                "description": desc,
                "percentComplete": pct,
                "status": status,
                "dueDate": due,
                "sharedWithEmployeeIds": shared,
            }
        )
    ctx.store.meta["seq_goals"] = goal_seq


def _seed_employee_files(ctx: ProviderContext, emp_by_world_id: dict[str, dict[str, Any]]) -> None:
    """Seed lightweight real PDF and TXT files stored in ``ctx.store.blobs``."""
    anchor = ctx.world.anchor
    created_iso = isoformat_z(anchor)
    coll = ctx.store["employee_files"]
    file_seq = 7000

    # Key employees across all roles (exec, HR, managers, ICs, IT admins, departed) receive real PDFs + TXTs.
    featured_ids = [
        "p001",
        "p002",
        "p004",
        "p005",
        "p006",
        "p007",
        "p010",
        "p012",
        "p018",
        "p019",
        "p025",
        "p031",
        "p032",
        "p035",
        "p036",
        "p040",
        "p046",
        "p047",
    ]
    confidential_ids = {"p005", "p007", "p018", "p031", "p035"}

    for world_id in featured_ids:
        emp = emp_by_world_id.get(world_id)
        if emp is None:
            continue

        # 1. Signed Offer Letter PDF (shared with employee)
        pdf_bytes, pdf_mime = render(
            "pdf",
            f"Offer of Employment - {emp['displayName']}",
            [
                f"Organization: {ctx.world.org.legal_name}",
                f"Employee: {emp['displayName']} ({emp['employeeNumber']})",
                f"Role: {emp['jobTitle']} - {emp['department']} ({emp['location']})",
                f"Start Date: {emp['hireDate']}",
                "This offer letter confirms full-time employment under Halcyon Advisory Group policies.",
            ],
            author="Olivia Grant",
            created=anchor,
        )
        pdf_sha = ctx.store.blobs.put(pdf_bytes)
        file_seq += 1
        slug = emp["_username"].replace(".", "_")
        coll.put(
            {
                "id": str(file_seq),
                "employeeId": emp["id"],
                "categoryId": "1",
                "categoryName": "Offer Letters & Agreements",
                "name": f"Offer Letter - {emp['displayName']}.pdf",
                "originalFileName": f"offer_letter_{slug}.pdf",
                "contentType": pdf_mime,
                "size": len(pdf_bytes),
                "blob_sha256": pdf_sha,
                "shareWithEmployee": "yes",
                "dateCreated": created_iso,
                "createdBy": "Olivia Grant",
            }
        )

        # 2. Onboarding Checklist TXT (shared with employee)
        txt_bytes, txt_mime = render(
            "txt",
            f"Onboarding Checklist - {emp['displayName']}",
            [
                f"Employee ID: {emp['id']} ({emp['employeeNumber']})",
                f"Department: {emp['department']} | Office: {emp['location']}",
                "[x] Signed Offer Letter & NDA",
                "[x] Provisioned Halcyon SSO & Email",
                "[x] Completed Security Awareness & Ethics Training",
            ],
        )
        txt_sha = ctx.store.blobs.put(txt_bytes)
        file_seq += 1
        coll.put(
            {
                "id": str(file_seq),
                "employeeId": emp["id"],
                "categoryId": "2",
                "categoryName": "Onboarding & Policies",
                "name": f"Onboarding Checklist - {emp['displayName']}.txt",
                "originalFileName": f"onboarding_checklist_{slug}.txt",
                "contentType": txt_mime,
                "size": len(txt_bytes),
                "blob_sha256": txt_sha,
                "shareWithEmployee": "yes",
                "dateCreated": created_iso,
                "createdBy": "Ethan Morales",
            }
        )

        # 3. HR Confidential Compensation Calibration Memo PDF (NOT shared with employee -> HR Admin only)
        if world_id in confidential_ids:
            conf_bytes, conf_mime = render(
                "pdf",
                f"HR Confidential Compensation Memo - {emp['displayName']}",
                [
                    f"CONFIDENTIAL - People & Culture Internal Record ({ctx.world.org.name})",
                    f"Employee: {emp['displayName']} ({emp['employeeNumber']})",
                    f"Current Annual Base: {emp['currency']} {emp['payRate']} ({emp['payType']})",
                    "Distribution restricted to HR Administrators only.",
                ],
                author="Olivia Grant",
                created=anchor,
            )
            conf_sha = ctx.store.blobs.put(conf_bytes)
            file_seq += 1
            coll.put(
                {
                    "id": str(file_seq),
                    "employeeId": emp["id"],
                    "categoryId": "4",
                    "categoryName": "HR Confidential",
                    "name": f"HR Compensation Memo - {emp['displayName']}.pdf",
                    "originalFileName": f"hr_comp_memo_{slug}.pdf",
                    "contentType": conf_mime,
                    "size": len(conf_bytes),
                    "blob_sha256": conf_sha,
                    "shareWithEmployee": "no",
                    "dateCreated": created_iso,
                    "createdBy": "Olivia Grant",
                }
            )

    ctx.store.meta["seq_employee_files"] = file_seq


def _seed_webhooks(ctx: ProviderContext) -> None:
    """Seed one realistic paused payroll sync webhook so the collection is structured and safe."""
    anchor_str = ctx.world.anchor.strftime("%Y-%m-%d %H:%M:%S")
    coll = ctx.store["webhooks"]
    coll.put(
        {
            "id": "1",
            "name": "Halcyon Payroll & IdP Sync",
            "created": anchor_str,
            "lastSent": None,
            "monitorFields": ["jobTitle", "department", "location", "status", "payRate"],
            "postFields": {
                "firstName": "First Name",
                "lastName": "Last Name",
                "workEmail": "Work Email",
                "jobTitle": "Job Title",
                "department": "Department",
                "status": "Status",
            },
            "url": f"https://payroll.{ctx.world.org.domain}/webhooks/bamboohr",
            "format": "json",
            "includeCompanyDomain": True,
            "privateKey": stable_hash("bamboohr-webhook-key", ctx.world.seed, "1", length=64),
            "active": False,
        }
    )
    ctx.store.meta["seq_webhooks"] = 1


def seed_bamboohr(ctx: ProviderContext) -> None:
    """Populate BambooHR collections deterministically from ``ctx.world``."""
    world = ctx.world
    anchor_dt = world.anchor
    anchor_date = anchor_dt.date()
    anchor_iso = isoformat_z(anchor_dt)

    # Pre-register default OAuth 2.0 client.
    ctx.tokens.register_client(
        "bamboohr-halcyon-app",
        "bamboohr-halcyon-secret",
        name="Halcyon HRIS Integration",
    )

    depts = {d.id: d for d in world.departments}
    offices = {o.id: o for o in world.offices}

    # Assign stable 3-digit numeric string IDs ("101", "102", ..., "147") so every employee ID
    # is a realistic BambooHR numeric ID AND self-referential supervisorId edges pass FK analysis.
    world_to_bhr_id: dict[str, str] = {}
    for idx, person in enumerate(world.employees, start=1):
        world_to_bhr_id[person.id] = str(100 + idx)

    emp_by_world_id: dict[str, dict[str, Any]] = {}
    employees_coll = ctx.store["employees"]
    job_info_coll = ctx.store["job_info"]
    comp_coll = ctx.store["compensations"]
    status_coll = ctx.store["employment_status"]
    emerg_coll = ctx.store["emergency_contacts"]

    job_seq = 2000
    comp_seq = 3000
    status_seq = 4000
    emerg_seq = 5000
    departed_offset = 0

    for idx, person in enumerate(world.employees, start=1):
        bhr_id = world_to_bhr_id[person.id]
        dept = depts.get(person.department_id or "")
        office = offices.get(person.office_id or "")
        dept_name = dept.name if dept else "General"
        division = _DIVISION_BY_DEPT.get(person.department_id or "", "Corporate Operations")
        location = office.name if office else "Toronto (HQ)"
        currency = _CURRENCY_BY_OFFICE.get(person.office_id or "", world.org.currency)

        sup_bhr_id = world_to_bhr_id.get(person.manager_id) if person.manager_id else None
        sup_person = world.person(person.manager_id) if person.manager_id else None

        hire_d = person.hire_date or date(2022, 1, 10)
        is_active = bool(person.active)
        term_d: date | None = None
        if not is_active:
            departed_offset += 1
            term_d = anchor_date - timedelta(days=30 * departed_offset + 15)

        salary = _estimate_salary(person, idx)
        street_num = 100 + idx * 7
        city = office.address.city if office else "Toronto"
        state = office.address.state if office else "ON"
        zip_code = office.address.postal_code if office else "M5J 2J2"
        country = office.address.country if office else "Canada"

        emp_record: dict[str, Any] = {
            "id": bhr_id,
            "employeeNumber": person.employee_id or f"HAG-{1000 + idx}",
            "firstName": person.first_name,
            "lastName": person.last_name,
            "preferredName": person.first_name,
            "displayName": person.display_name,
            "fullName1": f"{person.first_name} {person.last_name}",
            "fullName2": f"{person.last_name}, {person.first_name}",
            "workEmail": person.email,
            "homeEmail": f"{person.username}@personal.example",
            "jobTitle": person.job_title,
            "department": dept_name,
            "division": division,
            "location": location,
            "supervisorId": sup_bhr_id,
            "supervisorEId": sup_bhr_id,
            "supervisor": sup_person.display_name if sup_person else None,
            "supervisorEmail": sup_person.email if sup_person else None,
            "workPhone": person.phone_business,
            "mobilePhone": person.phone_mobile,
            "workPhoneExtension": str(2000 + idx),
            "hireDate": hire_d.isoformat(),
            "terminationDate": term_d.isoformat() if term_d else None,
            "status": "Active" if is_active else "Inactive",
            "employmentHistoryStatus": "Full-Time" if is_active else "Terminated",
            "pronouns": person.pronouns,
            "dateOfBirth": person.birthday.isoformat() if person.birthday else "1990-05-15",
            # 900-xx-xxxx is officially reserved/unissued by SSA (fictional test data only).
            "ssn": f"900-00-{100 + idx:04d}",
            "address1": f"{street_num} Maple Crescent",
            "city": city,
            "state": state,
            "zipCode": zip_code,
            "country": country,
            "payRate": f"{salary:.2f}",
            "payType": "Salary",
            "payPer": "Year",
            "payPeriod": "Semi-Monthly",
            "currency": currency,
            "flsaCode": "Exempt",
            "photoUploaded": True,
            "lastChanged": anchor_iso,
            "changeAction": "Inserted" if is_active else "Deleted",
            # Internal cross-world metadata (prefixed with "_" so wire projections and UI hide them).
            "_world_id": person.id,
            "_department_id": person.department_id,
            "_office_id": person.office_id,
            "_is_admin": person.is_admin,
            "_is_partner": person.is_partner,
            "_username": person.username,
            "_timezone": person.timezone,
            "_locale": person.locale,
        }
        employees_coll.put(emp_record)
        emp_by_world_id[person.id] = emp_record

        # Tabular: job_info (hire row + current role row if hired > 2 years before anchor)
        job_seq += 1
        job_info_coll.put(
            {
                "id": str(job_seq),
                "employeeId": bhr_id,
                "date": hire_d.isoformat(),
                "location": location,
                "division": division,
                "department": dept_name,
                "jobTitle": person.job_title,
                "reportsTo": sup_person.display_name if sup_person else "",
            }
        )

        # Tabular: compensations (initial + current merit cycle for senior/long-tenured staff)
        initial_salary = int(round(salary * 0.90 / 500.0) * 500)
        comp_seq += 1
        comp_coll.put(
            {
                "id": str(comp_seq),
                "employeeId": bhr_id,
                "startDate": hire_d.isoformat(),
                "rate": {"value": f"{initial_salary:.2f}", "currency": currency},
                "type": "Salary",
                "exempt": "Exempt",
                "reason": "Hire",
                "comment": "Initial offer package",
                "paidPer": "Year",
                "paySchedule": "Semi-Monthly",
            }
        )
        merit_date = date(anchor_date.year, 1, 1)
        if hire_d < merit_date:
            comp_seq += 1
            comp_coll.put(
                {
                    "id": str(comp_seq),
                    "employeeId": bhr_id,
                    "startDate": merit_date.isoformat(),
                    "rate": {"value": f"{salary:.2f}", "currency": currency},
                    "type": "Salary",
                    "exempt": "Exempt",
                    "reason": "Annual Merit Increase",
                    "comment": f"FY{anchor_date.year} compensation calibration",
                    "paidPer": "Year",
                    "paySchedule": "Semi-Monthly",
                }
            )

        # Tabular: employment_status (initial hire + termination row for departed employees)
        status_seq += 1
        status_coll.put(
            {
                "id": str(status_seq),
                "employeeId": bhr_id,
                "date": hire_d.isoformat(),
                "employmentStatus": "Full-Time",
                "comment": "Initial hire",
                "terminationReasonId": None,
                "terminationTypeId": None,
                "terminationRehireId": None,
            }
        )
        if term_d is not None:
            status_seq += 1
            status_coll.put(
                {
                    "id": str(status_seq),
                    "employeeId": bhr_id,
                    "date": term_d.isoformat(),
                    "employmentStatus": "Terminated",
                    "comment": "Voluntary resignation",
                    "terminationReasonId": "Voluntary - New Opportunity",
                    "terminationTypeId": "Voluntary",
                    "terminationRehireId": "Yes",
                }
            )

        # Tabular: emergency_contacts (fictional NANP 555-01XX / UK 07700 900XXX numbers)
        emerg_seq += 1
        emerg_name = _EMERGENCY_NAMES[(idx - 1) % len(_EMERGENCY_NAMES)]
        emerg_phone = (
            f"+447700900{200 + idx:03d}"
            if person.office_id == "london"
            else f"+141655501{(30 + idx) % 100:02d}"
        )
        emerg_coll.put(
            {
                "id": str(emerg_seq),
                "employeeId": bhr_id,
                "name": emerg_name,
                "relationship": _RELATIONSHIPS[(idx - 1) % len(_RELATIONSHIPS)],
                "mobilePhone": emerg_phone,
                "email": f"emergency.{person.username}@personal.example",
                "primaryContact": "yes",
            }
        )

    ctx.store.meta["seq_employees"] = 100 + len(world.employees)
    ctx.store.meta["seq_job_info"] = job_seq
    ctx.store.meta["seq_compensations"] = comp_seq
    ctx.store.meta["seq_employment_status"] = status_seq
    ctx.store.meta["seq_emergency_contacts"] = emerg_seq
    ctx.store.meta["file_categories"] = [dict(cat) for cat in FILE_CATEGORIES]

    type_by_id = _seed_time_off_types(ctx)
    _seed_time_off_requests(ctx, emp_by_world_id, type_by_id)
    _seed_goals(ctx, emp_by_world_id)
    _seed_employee_files(ctx, emp_by_world_id)
    _seed_webhooks(ctx)
