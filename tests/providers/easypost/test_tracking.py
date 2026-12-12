from __future__ import annotations

import hmac
import json
from typing import Any

import httpx

from emulators.testing.helpers import bearer, mint

BASE = "https://api.easypost.com"
URL = BASE + "/v2/trackers"
AUTH = ("EZTK_local", "")
BODY = {"tracker": {"tracking_code": "EZ2000000002", "carrier": "USPS"}}


async def test_track_and_receive_events(make_client: Any) -> None:
    received = []

    def receive(request: httpx.Request) -> httpx.Response:
        expected = hmac.digest(b"local", request.content, "sha256").hex()
        assert request.headers["X-Hmac-Signature"] == "hmac-sha256-hex=" + expected
        received.append(json.loads(request.content))
        return httpx.Response(200)

    async with make_client("easypost", auth=AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(receive)
        hook = (
            await c.post(
                BASE + "/v2/webhooks",
                json={"webhook": {"url": "https://shipping.example/events", "webhook_secret": "local"}},
            )
        ).json()
        assert "webhook_secret" not in hook
        row = (await c.post(URL, json=BODY)).json()
        assert row["status"] == "in_transit"
        assert (await c.post(URL, json=BODY)).json() == row
        scan = await c.post(BASE + "/_emulator/actions/scan", json={"id": row["id"], "status": "delivered"})
        assert len(scan.json()["tracking_details"]) == 2
        assert [e["description"] for e in received] == ["tracker.created", "tracker.updated"]
        assert received[1]["previous_attributes"]["status"] == "in_transit"
        assert received[1]["result"] == (await c.get(URL + "/" + row["id"])).json()
        assert (await c.delete(BASE + "/v2/webhooks/" + hook["id"])).status_code == 204
        variant = {**BODY["tracker"], "options": {"is_return": True}}
        assert (await c.post(URL, json={"tracker": variant})).json()["id"] != row["id"]
        assert len(received) == 2


async def test_account_boundaries_and_paging(make_client: Any) -> None:
    async with make_client("easypost") as c:
        assert (await c.get(URL)).status_code == 401
        expired = await mint(c, BASE, expires_in=0)
        assert (await c.get(URL, headers=bearer(expired))).status_code == 401
        page = (await c.get(URL, auth=AUTH)).json()
        assert len(page["trackers"]) == 20 and page["has_more"]
        tid = page["trackers"][-1]["id"]
        more = (await c.get(URL, auth=AUTH, params={"before_id": tid})).json()
        assert not more["has_more"] and len(more["trackers"]) == 4
        c.headers.update(bearer(await mint(c, BASE, user="p018")))
        assert (await c.get(URL)).json()["trackers"] == []
        assert (await c.delete(URL + "/" + tid)).status_code == 404
        assert (await c.get(URL, params={"page_size": -1})).status_code == 422
        assert (await c.post(URL, json={"tracker": {}})).status_code == 422
        created = (await c.post(URL, json=BODY)).json()
        assert (await c.delete(URL + "/" + created["id"])).json() == {"success": True}
        assert (await c.get(URL + "/" + created["id"])).status_code == 404
