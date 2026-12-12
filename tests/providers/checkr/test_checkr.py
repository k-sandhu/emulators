from __future__ import annotations

import hmac
import json
from typing import Any

import httpx

from emulators.testing.helpers import bearer, mint
from emulators.world.documents import make_pdf

HOST = "https://api.checkr-staging.com"
API = HOST + "/v1"
KEY = ("checkr_test_key", "")


async def test_auth_pagination_and_reset(make_client: Any) -> None:
    async with make_client("checkr") as client:
        url = API + "/candidates"
        bad = await client.get(url, auth=("bad", ""))
        assert bad.status_code == 401 and bad.json() == {"error": "Bad authentication error"}
        first = (await client.get(url, auth=KEY)).json()
        assert first["count"] == len(first["data"]) == 25
        assert first["previous_href"] is None and first["next_href"].startswith(url)
        second = (await client.get(first["next_href"], auth=KEY)).json()
        assert second["next_href"] is None
        assert (await client.get(second["previous_href"], auth=KEY)).json()["data"] == first["data"]
        owner = bearer(await mint(client, HOST, user="p001"))
        record = first["data"][0]
        assert (await client.get(url, headers=owner)).json()["data"] == [record]
        other = first["data"][1]["id"]
        assert (await client.get(url + "/" + other, headers=owner)).status_code == 404
        assert (await client.post(API + "/webhooks", json={}, headers=owner)).status_code == 403
        expiry = bearer(await mint(client, HOST, expires_in=-1))
        assert (await client.get(url, headers=expiry)).status_code == 401
        new = await client.post(url, auth=KEY, data={"email": record["email"], "custom_id": "test-copy"})
        assert new.status_code == 201
        assert (await client.get(url + "?custom_id=test-copy", auth=KEY)).json()["data"] == [new.json()]
        await client.post(HOST + "/_emulator/reset")
        assert (await client.get(HOST + new.json()["uri"], auth=KEY)).status_code == 404


async def test_consent_is_candidate_specific_and_signed_completion(make_client: Any) -> None:
    received: list[httpx.Request] = []

    def accept(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(204)

    async with make_client("checkr", auth=KEY) as client:
        client.hub.webhook_transport = httpx.MockTransport(accept)
        hook = await client.post(
            API + "/webhooks", json={"webhook_url": "https://events.example/checkr", "include_object": True}
        )
        assert hook.status_code == 201
        assert (await client.get(API + "/webhooks")).json()["data"] == [hook.json()]
        package = (await client.get(API + "/packages")).json()["data"][0]
        assert (await client.get(HOST + package["uri"])).json() == package
        alice, bob = (await client.get(API + "/candidates?per_page=2")).json()["data"]
        docs = HOST + alice["uri"] + "/documents"
        bad = await client.post(
            docs, data={"type": "consent"}, files={"file": ("bad.pdf", b"invalid", "application/pdf")}
        )
        assert bad.status_code == 400
        pdf = make_pdf("Test consent", [alice["email"]])
        doc = (
            await client.post(
                docs, data={"type": "consent"}, files={"file": ("test.pdf", pdf, "application/pdf")}
            )
        ).json()
        assert (await client.get(doc["download_uri"])).content == pdf
        assert (await client.get(docs)).json()["data"] == [doc]
        other = bearer(await mint(client, HOST, user=bob["custom_id"]))
        assert (await client.get(doc["download_uri"], headers=other, auth=None)).status_code == 404
        order = {"package": package["slug"], "candidate_id": alice["id"]}
        assert (await client.post(API + "/reports", json=order)).status_code == 400
        order["consent_document_ids"] = [doc["id"]]
        assert (
            await client.post(API + "/reports", json={**order, "candidate_id": bob["id"]})
        ).status_code == 400
        report = (await client.post(API + "/reports", json=order)).json()
        assert report["status"] == "pending"
        assert (await client.get(HOST + report["uri"], headers=other, auth=None)).status_code == 404
        complete = HOST + "/_emulator/actions/complete_report"
        payload = {"report_id": report["id"], "result": "consider"}
        assert (await client.post(complete, json=payload)).json()["status"] == "complete"
        assert (await client.post(complete, json=payload)).status_code == 400
        result = (await client.get(HOST + report["uri"] + "?include=motor_vehicle_report,documents")).json()
        assert result["documents"] == [doc]
        assert result["motor_vehicle_report"]["license_status"] == "expired"
        mvr = API + "/motor_vehicle_reports/" + report["motor_vehicle_report_id"]
        multi = (await client.get(mvr, headers={"accept": "application/vnd.checkr.multimvr+json"})).json()
        assert multi["license_reports"][0]["privilege_to_drive"] == "invalid"
        assert (await client.get(mvr, headers=other, auth=None)).status_code == 404
        assert [json.loads(r.content)["type"] for r in received] == ["report.created", "report.completed"]
        for request in received:
            assert (
                request.headers["X-Checkr-Signature"]
                == hmac.digest(KEY[0].encode(), request.content, "sha256").hex()
            )
        assert json.loads(received[-1].content)["data"]["object"]["result"] == "consider"
        assert (await client.delete(HOST + hook.json()["uri"])).json()["deleted_at"]
        assert (await client.get(API + "/webhooks")).json()["data"] == []
