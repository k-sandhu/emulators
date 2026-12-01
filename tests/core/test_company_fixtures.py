"""Verify sized company fixtures without requiring the optional wheel in the base install."""

from __future__ import annotations

import tomllib
from collections import defaultdict
from datetime import UTC, datetime
from importlib import import_module, metadata
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from emulators.core import data_plugins
from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint
from emulators.world.generator import build_world

ANCHOR = datetime(2026, 10, 16, tzinfo=UTC)
PACKAGE_PATH = Path(__file__).parents[2] / "data-plugins" / "company-fixtures" / "src"


@pytest.fixture
def company_fixtures(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(PACKAGE_PATH))
    return import_module("emulators_company_fixtures")


@pytest.mark.parametrize(
    ("factory", "headcount", "customers"),
    [
        ("advisory", 65, 44),
        ("freight_small", 60, 40),
        ("freight_regional", 160, 110),
        ("software_growth", 140, 85),
        ("software_enterprise", 320, 220),
        ("retail", 245, 185),
        ("manufacturing", 480, 260),
        ("health_network", 210, 120),
        ("education", 115, 72),
        ("nonprofit", 50, 35),
    ],
)
def test_each_size_preserves_operational_links(
    company_fixtures: ModuleType, factory: str, headcount: int, customers: int
) -> None:
    world = getattr(company_fixtures, factory)("fixture-test", ANCHOR)
    people = {person.id: person for person in world.people}
    clients = {client.id: client for client in world.clients}
    engagements = {engagement.id: engagement for engagement in world.engagements}
    spaces = {space.id for space in world.spaces}
    items = {item.id for item in world.items}
    assert len(world.active_employees) == headcount
    assert len(clients) == customers
    assert len(people) == len(world.people)
    assert len({person.email for person in world.people}) == len(people)
    additions = [person for person in world.active_employees if int(person.id[1:]) > 47]
    assert len({person.display_name for person in additions}) == len(additions)
    assert all(person.email.endswith(".example") for person in world.people)
    assert all(employee.email.endswith(f"@{world.org.domain}") for employee in world.active_employees)
    assert all(person.manager_id is None or person.manager_id in people for person in world.people)
    for group in world.groups:
        assert all(member in people for member in group.member_ids)
    for client in world.clients:
        assert people[client.primary_contact_id].company_id == client.id
    industries = {client.industry for client in world.clients}
    assert len(industries) == len({industry.casefold() for industry in industries})
    for doc in world.documents:
        if doc.id.startswith("d-company-"):
            assert doc.space_id in spaces
            assert doc.owner_id in people
            assert engagements[doc.engagement_id].client_id == doc.client_id
    for meeting in world.meetings:
        if meeting.id.startswith("m-company-"):
            assert engagements[meeting.engagement_id].client_id == meeting.client_id
            assert all(attendee in people for attendee in meeting.all_attendee_ids())
    amounts: dict[str, float] = defaultdict(float)
    for payment in world.payments:
        amounts[payment.invoice_id] += payment.amount
    invoices = [invoice for invoice in world.invoices if invoice.id.startswith("inv-company-")]
    assert invoices
    assert len({invoice.number for invoice in invoices}) == len(invoices)
    for invoice in invoices:
        assert invoice.issue_date <= invoice.due_date
        assert engagements[invoice.engagement_id].client_id == invoice.client_id
        assert all(item.item_id in items for item in invoice.lines)
        assert invoice.paid_amount == pytest.approx(amounts[invoice.id])


def test_output_is_deterministic_and_worlds_are_isolated(company_fixtures: ModuleType) -> None:
    first = company_fixtures.freight_small("same", ANCHOR)
    replay = company_fixtures.freight_small("same", ANCHOR)
    regional = company_fixtures.freight_regional("same", ANCHOR)
    software = company_fixtures.software_growth("same", ANCHOR)
    assert first == replay
    assert len(first.documents) < len(regional.documents)
    assert len(first.invoices) < len(regional.invoices)
    assert first.org.microsoft_tenant_id != regional.org.microsoft_tenant_id
    assert software.org.industry != regional.org.industry
    regional_additions = [person for person in regional.active_employees if int(person.id[1:]) > 47]
    assert len({person.office_id for person in regional_additions}) > 1
    assert {person.id for person in regional_additions}.intersection(
        person.manager_id for person in regional_additions
    )
    baseline = build_world(first.seed, ANCHOR)
    assert baseline.org.name == "Halcyon Advisory Group"
    assert len(baseline.active_employees) == 45


def test_catalog_and_distribution_agree(company_fixtures: ModuleType) -> None:
    with (PACKAGE_PATH.parent / "pyproject.toml").open("rb") as stream:
        entries = tomllib.load(stream)["project"]["entry-points"][data_plugins.GROUP]
    assert set(entries) == set(company_fixtures.PROFILES)
    for key, value in entries.items():
        factory = metadata.EntryPoint(name=key, value=value, group=data_plugins.GROUP).load()
        assert factory.args == (company_fixtures.PROFILES[key],)


def test_config_changes_shape_without_new_generator_code(company_fixtures: ModuleType) -> None:
    source = (PACKAGE_PATH / "emulators_company_fixtures" / "profiles.toml").read_text(encoding="utf-8")
    custom = source.replace("[foundry-manufacturing]", "[custom-foundry]").replace(
        "invoices_per_client = 6", "invoices_per_client = 0"
    )
    profiles = company_fixtures.parse_profiles(custom)
    assert profiles["custom-foundry"].invoices_per_client == 0
    world = company_fixtures.build_company(profiles["custom-foundry"], "fixture-test", ANCHOR)
    assert len(world.active_employees) == 480
    assert len(world.clients) == 260
    assert all(not invoice.id.startswith("inv-company-") for invoice in world.invoices)
    manufacturing = [meeting for meeting in world.meetings if meeting.id.startswith("m-company-")]
    assert all(meeting.platform == "teams" for meeting in manufacturing)
    assert min(meeting.start for meeting in manufacturing).year == 2025
    with pytest.raises(ValueError, match="employees must be an integer"):
        company_fixtures.parse_profiles(custom.replace("employees = 480", 'employees = "large"'))


async def test_freight_profile_seeds_real_provider_reads(
    company_fixtures: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = metadata.EntryPoint(
        name="harbor-freight-regional",
        value=f"{company_fixtures.__name__}:freight_regional",
        group="emulators.data_plugins",
    )
    monkeypatch.setattr(data_plugins.metadata, "entry_points", lambda *, group: [entry])
    hub = EmulatorHub(
        providers=["google", "quickbooks", "hubspot"],
        seed="fixture-test",
        anchor=ANCHOR.date().isoformat(),
        data_plugin=entry.name,
    )
    google_host = "https://admin.googleapis.com"
    qbo_host = "https://sandbox-quickbooks.api.intuit.com"
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        google_auth = bearer(await mint(client, google_host, user="p035"))
        directory = await client.get(
            f"{google_host}/admin/directory/v1/users",
            params={"domain": hub.world.org.domain, "maxResults": 200},
            headers=google_auth,
        )
        directory.raise_for_status()
        assert len(directory.json()["users"]) == len(hub.world.employees)
        assert any(
            user["primaryEmail"].endswith("@harbor-freight-regional.example")
            for user in directory.json()["users"]
        )
        qbo_auth = {**bearer(await mint(client, qbo_host, app_only=True)), "Accept": "application/json"}
        realm = hub.world.org.quickbooks_realm_id
        company = await client.get(f"{qbo_host}/v3/company/{realm}/companyinfo/{realm}", headers=qbo_auth)
        company.raise_for_status()
        assert company.json()["CompanyInfo"]["CompanyName"] == "Harbor Route Freight"
        count = await client.get(
            f"{qbo_host}/v3/company/{realm}/query",
            params={"query": "SELECT COUNT(*) FROM Invoice"},
            headers=qbo_auth,
        )
        count.raise_for_status()
        assert count.json()["QueryResponse"]["totalCount"] == len(hub.world.invoices)
