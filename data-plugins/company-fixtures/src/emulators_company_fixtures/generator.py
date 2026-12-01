"""Expand the reference world while preserving the providers' seeded relationships."""

from __future__ import annotations

import random
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import product
from re import fullmatch

from emulators.world.documents import EXTENSION_TO_MIME
from emulators.world.generator import build_world
from emulators.world.model import (
    Client,
    Deal,
    Document,
    Engagement,
    Invoice,
    InvoiceLine,
    Meeting,
    Participation,
    Payment,
    Person,
    Platform,
    Share,
    Space,
    SupportCase,
    TranscriptTurn,
    World,
)

FIRST_NAMES = (
    "Robin",
    "Amari",
    "Teagan",
    "Hayden",
    "Casey",
    "Ari",
    "Morgan",
    "Ellis",
    "Samira",
    "Luis",
    "Nadia",
    "Hugo",
    "Noor",
    "Emery",
    "Cameron",
    "Sana",
    "Mina",
    "Leandro",
    "Jun",
    "Priya",
    "Alma",
    "Dara",
    "Idris",
    "Suri",
)
LAST_NAMES = (
    "Hale",
    "Marsh",
    "Lennox",
    "Yuen",
    "Reyes",
    "Okafor",
    "Ocean",
    "Bennett",
    "Woods",
    "Shah",
    "Pereira",
    "Lin",
    "Desai",
    "Laurent",
    "Rao",
    "Duarte",
    "Khan",
    "Park",
    "Ortega",
    "Riley",
)
CLIENT_NAMES = ("Coastline", "Eastwood", "Hawthorn", "Skybridge", "Northmere", "Cinderbay", "Oak Harbor")


@dataclass(frozen=True, slots=True)
class CompanyProfile:
    key: str
    name: str
    industry: str
    employees: int
    clients: int
    department_weights: tuple[str, ...]
    client_suffixes: tuple[str, ...]
    activities: tuple[str, ...]
    document_kinds: tuple[str, ...]
    invoices_per_client: int
    case_frequency: int
    meeting_platform: Platform
    team_size: int = 0
    distributed_offices: bool = False
    history_days: int = 105

    def __post_init__(self) -> None:
        if not fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.key) or len(self.key) > 48:
            raise ValueError("Company profile keys must be short, lowercase DNS labels.")
        if not all(isinstance(value, str) and value.strip() for value in (self.name, self.industry)):
            raise ValueError("A company profile requires a name and an industry.")
        if not all((self.department_weights, self.client_suffixes, self.activities)):
            raise ValueError("A company profile requires departments, client names, and activities.")
        for field, minimum in (
            ("employees", 1),
            ("clients", 1),
            ("invoices_per_client", 0),
            ("case_frequency", 1),
            ("team_size", 0),
            ("history_days", 2),
        ):
            value = getattr(self, field)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{field} must be an integer of at least {minimum}.")
        if not isinstance(self.distributed_offices, bool):
            raise ValueError("distributed_offices must be a boolean.")
        if self.meeting_platform not in ("teams", "zoom", "meet"):
            raise ValueError("Unknown meeting platform.")
        if len(set(self.document_kinds)) != len(self.document_kinds) or any(
            kind not in EXTENSION_TO_MIME for kind in self.document_kinds
        ):
            raise ValueError("Document kinds must be distinct supported extensions.")


def build_company(profile: CompanyProfile, seed: str, anchor: datetime) -> World:
    """Grow a coherent world without changing Halcyon's stable baseline IDs."""
    world = deepcopy(build_world(f"{seed}/company/{profile.key}", anchor))
    if profile.employees < len(world.active_employees) or profile.clients < len(world.clients):
        raise ValueError("Company size cannot omit records required by the base providers.")
    available_departments = {department.id for department in world.departments}
    if invalid := set(profile.department_weights) - available_departments:
        raise ValueError(f"Unknown departments in {profile.key}: {sorted(invalid)}")
    industry = next(
        (
            client.industry
            for client in world.clients
            if client.industry.casefold() == profile.industry.casefold()
        ),
        profile.industry,
    )
    profile = replace(profile, industry=industry)
    rng = random.Random(world.seed)
    old_domain = world.org.domain
    domain = f"{profile.key}.example"
    world.org = replace(
        world.org,
        name=profile.name,
        legal_name=f"{profile.name} Ltd.",
        slug=profile.key.replace("-", ""),
        domain=domain,
        website=f"https://{domain}",
        industry=profile.industry,
    )
    world.people = [
        replace(person, email=f"{person.username}@{domain}")
        if person.email.endswith(f"@{old_domain}")
        else person
        for person in world.people
    ]
    world.groups = [
        replace(group, email=group.email.replace(f"@{old_domain}", f"@{domain}")) for group in world.groups
    ]
    world._index.clear()
    staff = _add_staff(world, profile, rng)
    owners = [person for person in world.active_employees if person.is_partner] or world.active_employees
    client_templates = tuple(world.clients)
    for ordinal in range(len(world.clients) + 1, profile.clients + 1):
        owner = rng.choice(owners)
        client, contact = _make_client(world, profile, rng, ordinal, owner, rng.choice(client_templates))
        world.clients.append(client)
        world.people.append(contact)
        _add_activity(world, profile, rng, ordinal, owner, client, contact, staff)
    world._index.clear()
    return world


def _add_staff(world: World, profile: CompanyProfile, rng: random.Random) -> list[Person]:
    heads = {department.id: world.person(department.head_id) for department in world.departments}
    staff: list[Person] = []
    teams: dict[tuple[str, str | None], tuple[str, int]] = {}
    total = profile.employees - len(world.active_employees)
    start = len(world.employees) + 1
    names = list(product(FIRST_NAMES, LAST_NAMES))
    rng.shuffle(names)
    for ordinal in range(start, start + total):
        department = rng.choice(profile.department_weights)
        head = heads[department]
        office = rng.choice(world.offices) if profile.distributed_offices else None
        office_id = office.id if office else head.office_id
        team_key = (department, office_id)
        team = teams.get(team_key)
        starts_team = bool(profile.team_size and (team is None or team[1] >= profile.team_size))
        person_id = f"p{ordinal:03d}"
        manager_id = team[0] if team and not starts_team else head.id
        role = "Team Lead" if starts_team else "Specialist"
        first, last = names[(ordinal - start) % len(names)]
        username = f"{first.lower()}.{last.lower()}.{ordinal}"
        staff.append(
            Person(
                id=person_id,
                first_name=first,
                last_name=last,
                display_name=f"{first} {last}",
                email=f"{username}@{world.org.domain}",
                username=username,
                job_title=f"{world.department(department).name} {role}",
                department_id=department,
                office_id=office_id,
                manager_id=manager_id,
                timezone=office.timezone if office else head.timezone,
                phone_business=None,
                phone_mobile=None,
                employee_id=f"EMP-{ordinal:04d}",
                hire_date=world.anchor.date() - timedelta(days=rng.randint(60, 1500)),
            )
        )
        if starts_team:
            teams[team_key] = (person_id, 1)
        elif team:
            teams[team_key] = (team[0], team[1] + 1)
    for person in staff:
        world.spaces.append(
            Space(
                id=f"personal-{person.id}",
                name=f"{person.display_name}'s files",
                description="Personal working files",
                kind="personal",
                owner_id=person.id,
                members=((person.id, "owner"),),
                slug=f"personal-{person.id}",
            )
        )
    world.people = [*world.employees, *staff, *world.external_people]
    world.groups = [
        replace(
            group,
            member_ids=(
                *group.member_ids,
                *(
                    person.id
                    for person in staff
                    if group.kind == "all_staff" or person.department_id == group.department_id
                ),
            ),
        )
        if group.kind in {"all_staff", "department"}
        else group
        for group in world.groups
    ]
    world._index.clear()
    return staff or world.active_employees


def _make_client(
    world: World, profile: CompanyProfile, rng: random.Random, ordinal: int, owner: Person, sample: Client
) -> tuple[Client, Person]:
    first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
    name = f"{rng.choice(CLIENT_NAMES)} {rng.choice(profile.client_suffixes)} {ordinal:03d}"
    id_ = f"c{ordinal:03d}"
    domain = f"{profile.key}-client-{ordinal}.example"
    username = f"{first.lower()}.{last.lower()}"
    contact = Person(
        id=f"{id_}-1",
        first_name=first,
        last_name=last,
        display_name=f"{first} {last}",
        email=f"{username}@{domain}",
        username=username,
        job_title="Operations Manager",
        department_id=None,
        office_id=None,
        manager_id=None,
        timezone=owner.timezone,
        phone_business=None,
        phone_mobile=None,
        employee_id=None,
        hire_date=None,
        is_external=True,
        company_id=id_,
    )
    client = replace(
        sample,
        id=id_,
        name=name,
        legal_name=f"{name} Ltd.",
        website=f"https://{domain}",
        domain=domain,
        industry=profile.industry,
        employees=rng.randint(18, 1400),
        annual_revenue=rng.randint(30, 8200) * 10000,
        owner_id=owner.id,
        contact_ids=(contact.id,),
        primary_contact_id=contact.id,
        status="Prospect" if ordinal % 7 == 0 else "Active",
        client_since=world.anchor.date() - timedelta(days=rng.randint(120, 980)),
        payment_terms_days=rng.choice((15, 30, 45)),
        pays_by_card=False,
        preferred_platform=profile.meeting_platform,
        tax_id=f"TEST-{ordinal:06d}",
        description=f"{name} is a fictional {profile.industry.lower()} account.",
    )
    return client, contact


def _add_activity(
    world: World,
    profile: CompanyProfile,
    rng: random.Random,
    ordinal: int,
    owner: Person,
    client: Client,
    contact: Person,
    staff: list[Person],
) -> None:
    activity = rng.choice(profile.activities)
    staffer = rng.choice(staff)
    when = world.anchor + timedelta(days=-rng.randint(2, profile.history_days), hours=14)
    engagement = Engagement(
        id=f"e-company-{ordinal}",
        client_id=client.id,
        name=f"{activity} · {client.name}",
        service=activity,
        service_item=world.engagements[0].service_item,
        lead_id=owner.id,
        team_ids=(owner.id, staffer.id) if owner.id != staffer.id else (owner.id,),
        start=when.date() - timedelta(days=4),
        end=when.date() + timedelta(days=45),
        status="Planned" if client.status == "Prospect" else "In Progress",
        budget_hours=rng.randint(12, 90),
        hourly_rate=150.0,
        fixed_fee=None,
        billing="Hourly",
    )
    world.engagements.append(engagement)
    world.deals.append(
        Deal(
            id=f"deal-company-{ordinal}",
            client_id=client.id,
            name=engagement.name,
            stage="Prospecting" if client.status == "Prospect" else "Qualification",
            amount=engagement.budget_hours * engagement.hourly_rate,
            probability=10 if client.status == "Prospect" else 30,
            close_date=engagement.end,
            owner_id=owner.id,
            created=when,
            lead_source="Referral",
            type="New Business" if client.status == "Prospect" else "Existing Business",
            next_step="Confirm the stakeholder list and the next milestone.",
            engagement_id=engagement.id,
        )
    )
    end = when + timedelta(minutes=25)
    recorded = ordinal % 5 == 0
    world.meetings.append(
        Meeting(
            id=f"m-company-{ordinal}",
            title=engagement.name,
            description=f"Review the status of {activity.lower()} with {client.name}.",
            organizer_id=owner.id,
            attendee_ids=(contact.id,),
            optional_ids=(),
            start=when,
            end=end,
            timezone=owner.timezone,
            platform=profile.meeting_platform,
            kind="client",
            series_id=None,
            recurrence=None,
            client_id=client.id,
            engagement_id=engagement.id,
            location=None,
            cancelled=False,
            happened=True,
            recorded=recorded,
            transcribed=recorded,
            participations=(
                Participation(owner.id, when, end, "organizer"),
                Participation(contact.id, when + timedelta(minutes=1), end),
            ),
            transcript=(TranscriptTurn(owner.id, 2, 6, f"Let's confirm the next milestone for {activity}."),)
            if recorded
            else (),
            chat=(),
            responses=((contact.id, "accepted"),),
        )
    )
    for index, kind in enumerate(profile.document_kinds, start=1):
        restricted = ordinal % 6 == 0 and index == 1
        world.documents.append(
            Document(
                id=f"d-company-{ordinal}-{index}",
                space_id="clients",
                folder=f"Clients/{client.name}/{activity}",
                name=f"{activity}.{kind}",
                kind=kind,
                title=engagement.name,
                paragraphs=(
                    f"Prepared for {client.name} on {when:%Y-%m-%d}.",
                    f"{staffer.display_name} will coordinate {activity.lower()} with {contact.display_name}.",
                ),
                table=(
                    ("Activity", "Account", "Coordinator", "Review date"),
                    (activity, client.name, staffer.display_name, f"{when:%Y-%m-%d}"),
                ),
                owner_id=owner.id,
                created=when,
                modified=when + timedelta(minutes=5),
                modified_by_id=owner.id,
                shares=(Share(contact.id, contact.email, "viewer", created=when),) if not restricted else (),
                client_id=client.id,
                engagement_id=engagement.id,
                restricted=restricted,
            )
        )
    if ordinal % profile.case_frequency == 0:
        world.cases.append(
            SupportCase(
                id=f"case-company-{ordinal}",
                number=f"C-{ordinal + 5000:06d}",
                client_id=client.id,
                contact_id=contact.id,
                subject=f"Follow-up on {activity}",
                description="The client requested confirmation of the next milestone.",
                status="Escalated" if ordinal % 8 == 0 else "Working",
                priority="High" if ordinal % 8 == 0 else "Medium",
                origin="Email",
                owner_id=staffer.id,
                created=when,
                closed=None,
            )
        )
    if client.status == "Active":
        _add_billing(world, profile, rng, ordinal, owner, client, engagement)


def _add_billing(
    world: World,
    profile: CompanyProfile,
    rng: random.Random,
    ordinal: int,
    owner: Person,
    client: Client,
    engagement: Engagement,
) -> None:
    active_days = (world.anchor.date() - engagement.start).days
    for number in range(1, profile.invoices_per_client + 1):
        issue = engagement.start + timedelta(days=rng.randint(1, active_days - 1))
        due = issue + timedelta(days=client.payment_terms_days)
        stage = (ordinal + number) % 5
        invoice = Invoice(
            id=f"inv-company-{ordinal}-{number}",
            number=f"INV-{ordinal:04d}{number:04d}",
            client_id=client.id,
            engagement_id=engagement.id,
            issue_date=issue,
            due_date=due,
            lines=(
                InvoiceLine(world.invoices[0].lines[0].item_id, engagement.service, rng.randint(3, 30), 150),
            ),
            tax_rate=0.0,
            status="Open" if due >= world.anchor.date() else "Overdue",
            memo=f"Billing for {engagement.service}",
            paid_amount=0,
            created_by_id=owner.id,
        )
        if stage in (0, 1):
            amount = invoice.total if stage == 0 else round(invoice.total / 2, 2)
            invoice = replace(invoice, status="Paid" if stage == 0 else "Partial", paid_amount=amount)
            world.payments.append(
                Payment(
                    id=f"pay-company-{ordinal}-{number}",
                    invoice_id=invoice.id,
                    client_id=client.id,
                    date=min(world.anchor.date(), issue + timedelta(days=8)),
                    amount=amount,
                    method="ACH",
                    reference=f"ACH-COMPANY-{ordinal}-{number}",
                    deposit_account_id=world.payments[0].deposit_account_id,
                )
            )
        world.invoices.append(invoice)
