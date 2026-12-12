from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.sdk
def test_official_tracker_client(emulator_intercept: Any) -> None:
    easypost = pytest.importorskip("easypost")
    client = easypost.EasyPostClient(api_key="EZTK_local")
    tracker = client.tracker.create(tracking_code="EZ4000000004", carrier="USPS")
    assert client.tracker.retrieve(tracker.id).status == "delivered"
    first = client.tracker.all(page_size=1)
    assert first["trackers"][0].id == tracker.id
    assert client.tracker.get_next_page(first, page_size=1)["trackers"][0].id != tracker.id
    client.tracker.delete(tracker.id)
