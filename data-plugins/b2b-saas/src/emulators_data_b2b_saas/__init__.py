"""A fictional subscription software services organisation."""

from __future__ import annotations

from datetime import datetime

from emulators.world.model import World
from emulators_data_b2b_saas.adapter import adapt

CONFIG = {
    "key": "b2b-saas",
    "name": "Orbit Workflow Cloud",
    "legal_name": "Orbit Workflow Cloud Ltd.",
    "slug": "orbitworkflow",
    "domain": "orbitworkflow.example",
    "industry": "Business software",
    "client_industry": "Business software customer",
    "service": "Software onboarding and adoption",
    "engagement": "Workspace onboarding and adoption",
    "document": "Subscription onboarding, adoption and renewal plan",
    "meeting": "Customer adoption review",
    "meeting_description": "Review workspace adoption, support requests and renewal milestones.",
    "clients": [
        "Cobalt Finance",
        "Beacon Health Systems",
        "Juniper Commerce",
        "Meridian Operations",
        "Tandem Manufacturing",
        "Aster Analytics",
        "Sable Creative",
        "Northwind Research",
        "Vela Energy",
        "Brightfield Services",
        "Pioneer Education",
        "Keystone Media",
        "Alpine Hospitality",
        "Atlas Field Services",
        "Clearpath Consulting",
        "Harborview Insurance",
        "Cascade Engineering",
        "Crescent Retail",
        "Oakwell Labs",
        "Summit Property Group",
        "Willow Ventures",
        "Evergreen Technologies",
        "Seabrook Industries",
        "Copperline Systems",
    ],
}


def build(seed: str, anchor: datetime) -> World:
    return adapt(seed, anchor, CONFIG)
