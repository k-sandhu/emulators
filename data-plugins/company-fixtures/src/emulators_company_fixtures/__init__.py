"""Five company profiles using the same linked-world generator."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from emulators.world.model import World

from .generator import CompanyProfile, build_company

ADVISORY = CompanyProfile(
    key="birchline-advisory",
    name="Birchline Advisory Partners",
    industry="Professional services",
    employees=65,
    clients=44,
    department_weights=("advisory", "advisory", "audit", "tax"),
    client_suffixes=("Industries", "Consulting", "Group"),
    activities=("Controls walkthrough", "Advisory review", "Governance workshop"),
    document_kinds=("docx", "pdf", "md", "csv"),
    invoices_per_client=2,
    case_frequency=4,
    meeting_platform="teams",
)

FREIGHT = CompanyProfile(
    key="harbor-freight-regional",
    name="Harbor Route Freight",
    industry="Freight brokerage",
    employees=160,
    clients=110,
    department_weights=("finance", "finance", "advisory", "it"),
    client_suffixes=("Distribution", "Cold Chain", "Wholesale"),
    activities=("Lane capacity planning", "Delivery exception review", "Proof-of-delivery audit"),
    document_kinds=("pdf", "csv"),
    invoices_per_client=3,
    case_frequency=1,
    meeting_platform="zoom",
    team_size=8,
    distributed_offices=True,
)

SOFTWARE = CompanyProfile(
    key="meridian-software-enterprise",
    name="Meridian Workflow Software",
    industry="B2B software",
    employees=320,
    clients=220,
    department_weights=("it", "it", "growth", "advisory"),
    client_suffixes=("Systems", "Digital", "Technologies"),
    activities=("Customer onboarding", "Renewal planning", "Application integration review"),
    document_kinds=("md", "docx", "csv"),
    invoices_per_client=2,
    case_frequency=2,
    meeting_platform="meet",
    team_size=10,
    distributed_offices=True,
)


def advisory(seed: str, anchor: datetime) -> World:
    return build_company(ADVISORY, seed, anchor)


def freight_small(seed: str, anchor: datetime) -> World:
    return build_company(replace(FREIGHT, key="harbor-freight-small", employees=60, clients=40), seed, anchor)


def freight_regional(seed: str, anchor: datetime) -> World:
    return build_company(FREIGHT, seed, anchor)


def software_growth(seed: str, anchor: datetime) -> World:
    return build_company(
        replace(SOFTWARE, key="meridian-software-growth", employees=140, clients=85), seed, anchor
    )


def software_enterprise(seed: str, anchor: datetime) -> World:
    return build_company(SOFTWARE, seed, anchor)
