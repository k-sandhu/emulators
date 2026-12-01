"""Every generated stage must map to a defined HubSpot pipeline stage."""

from __future__ import annotations

from emulators.core.hub import EmulatorHub
from emulators.providers.hubspot.definitions import STAGES


def test_prospecting_seed_initializes_hubspot() -> None:
    hub = EmulatorHub(providers=["hubspot"], seed="golden", anchor="2026-10-16", data_plugin="halcyon")
    assert any(deal.stage == "Prospecting" for deal in hub.world.deals)
    deals = list(hub.context("hubspot").store.collection("deals"))
    assert deals
    assert {d["properties"]["dealstage"] for d in deals} <= {stage[0] for stage in STAGES}
    assert "appointmentscheduled" in {d["properties"]["dealstage"] for d in deals}
