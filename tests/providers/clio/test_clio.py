from __future__ import annotations

import hmac
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from emulators.testing.helpers import bearer, mint

BASE = "https://app.clio.com"
API = BASE + "/api/v4"
MATTERS = API + "/matters"
ACTIVITIES = API + "/activities"
WEBHOOKS = API + "/webhooks"
INTAKE = {"data": {"description": "Review engagement letter", "status": "pending", "client": {"id": 1}}}


async def test_matter_lifecycle_and_access(make_client: Any) -> None:
    async with make_client("clio") as client:
        attorney = bearer(await mint(client, BASE, user="p018"))
        outsider = bearer(await mint(client, BASE, user="p002"))
        created = await client.post(
            MATTERS + ".json?fields=id,status,client{id,name},responsible_attorney{email}",
            headers=attorney,
            json=INTAKE,
        )
        assert created.status_code == 201
        matter = created.json()["data"]
        assert matter["status"] == "Pending"
        assert matter["client"] == {"id": 1, "name": "Northwind Logistics"}
        assert matter["responsible_attorney"]["email"] == "maya.chen@halcyonadvisory.example"
        path = f"{MATTERS}/{matter['id']}.json"
        assert (await client.get(path, headers=outsider)).status_code == 404
        assert (await client.get(MATTERS + "?query=engagement%20letter", headers=outsider)).json()[
            "data"
        ] == []
        same = await client.get(path, headers={**attorney, "If-None-Match": created.headers["etag"]})
        assert same.status_code == 304 and not same.content
        condition = {**attorney, "If-Match": created.headers["etag"]}
        opened = await client.patch(
            path + "?fields=id,etag,status,open_date", headers=condition, json={"data": {"status": "open"}}
        )
        assert opened.json()["data"]["status"] == "Open" and opened.json()["data"]["open_date"]
        assert opened.headers["etag"] != created.headers["etag"]
        assert (await client.patch(path, headers=condition, json=INTAKE)).status_code == 412
        closed = await client.patch(
            path + "?fields=status,close_date",
            headers=attorney,
            json={"data": {"status": "closed", "close_date": "2026-10-16"}},
        )
        assert closed.json() == {"data": {"status": "Closed", "close_date": "2026-10-16"}}
        assert (await client.delete(path, headers=outsider)).status_code == 404
        assert (await client.delete(path, headers=attorney)).status_code == 204
        assert (await client.get(path, headers=attorney)).status_code == 404


async def test_time_entry_and_linked_permissions(make_client: Any) -> None:
    async with make_client("clio") as client:
        owner = bearer(await mint(client, BASE, user="p001"))
        outsider = bearer(await mint(client, BASE, user="p002"))
        matter = (await client.post(MATTERS, headers=owner, json=INTAKE)).json()["data"]
        entry = {
            "data": {
                "type": "TimeEntry",
                "matter": {"id": matter["id"]},
                "quantity": 5400,
                "price": 200,
                "date": "2026-10-12",
                "note": "Review scope",
            }
        }
        assert (await client.post(ACTIVITIES, headers=outsider, json=entry)).status_code == 404
        record = await client.post(
            ACTIVITIES + ".json?fields=id,total,quantity_in_hours,matter{client,description}",
            headers=owner,
            json=entry,
        )
        assert record.status_code == 201
        data = record.json()["data"]
        assert data["total"] == 300 and data["quantity_in_hours"] == 1.5
        assert data["matter"]["client"]["id"] == 1
        assert (await client.get(ACTIVITIES, headers=outsider)).json()["data"] == []
        assert (await client.get(f"{ACTIVITIES}/{data['id']}", headers=outsider)).status_code == 404
        assert (
            await client.get(ACTIVITIES + "?fields=matter{client{name}}", headers=owner)
        ).status_code == 400
        assert (await client.get(ACTIVITIES + "?matter_id=1001", headers=owner)).json()["data"] == []
        await client.post(BASE + "/_emulator/reset")
        fresh = bearer(await mint(client, BASE, user="p001"))
        assert (await client.get(ACTIVITIES, headers=fresh)).json()["data"] == []


@pytest.mark.parametrize("host", [BASE, "http://localhost:44080/clio"])
async def test_fields_and_pagination(make_hub: Any, host: str) -> None:
    hub = make_hub("clio")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.gateway)) as client:
        owner = bearer(await mint(client, host, user="p001"))
        path = host + "/api/v4/contacts.json"
        first = await client.get(path + "?order=id(asc)&limit=2&fields=id,name", headers=owner)
        assert first.json()["data"][0] == {"id": 1, "name": "Northwind Logistics"}
        url = first.json()["meta"]["paging"]["next"]
        assert url.startswith(path + "?") and "page_token=" in url
        second = await client.get(url, headers=owner)
        assert second.json()["data"][0]["id"] == 3
        assert "name" in second.json()["data"][0]
        offset = await client.get(path + "?offset=1&limit=1", headers=owner)
        assert set(offset.json()["data"][0]) == {"id", "etag"}
        assert set(offset.json()["meta"]["paging"]) == {"next", "previous"}
        assert (await client.get(path + "?offset=10000", headers=owner)).status_code == 422
        assert (await client.get(path + "?limit=0", headers=owner)).status_code == 422


async def test_validation_does_not_create_matters(make_client: Any) -> None:
    async with make_client("clio") as client:
        owner = bearer(await mint(client, BASE, user="p001"))
        before = (await client.get(MATTERS, headers=owner)).json()
        assert (await client.post(MATTERS, headers=owner, json={"data": {}})).status_code == 422
        assert (
            await client.post(MATTERS + "?fields=_members", headers=owner, json=INTAKE)
        ).status_code == 400
        assert (await client.post(MATTERS, headers=owner, json={"wrong": INTAKE})).status_code == 400
        assert before == (await client.get(MATTERS, headers=owner)).json()


async def test_regional_oauth_refresh_and_deauthorization(make_client: Any) -> None:
    async with make_client("clio") as client:
        who = API + "/users/who_am_i.json"
        for payload in ({"app_only": True}, {"user": "p999"}, {"user": "p001", "expires_in": -10}):
            token = await mint(client, BASE, **payload)
            response = await client.get(who, headers=bearer(token))
            assert response.status_code == 401 and "type" in response.json()["error"]
        args = {"client_id": "clio-test", "redirect_uri": "https://client.example/callback"}
        started = await client.get(
            BASE + "/oauth/authorize",
            params={**args, "login_hint": "p018", "response_type": "code", "state": "x"},
        )
        callback = parse_qs(urlsplit(started.headers["location"]).query)
        assert callback["state"] == ["x"]
        form = {
            **args,
            "client_secret": "clio-test-secret",
            "grant_type": "authorization_code",
            "code": callback["code"][0],
        }
        result = await client.post(BASE + "/oauth/token", data=form)
        assert result.json()["expires_in"] == 2592000
        assert (await client.post(BASE + "/oauth/token", data=form)).status_code == 400
        headers = bearer(result.json()["access_token"])
        assert (await client.get(who, headers=headers)).json()["data"]["name"] == "Maya Chen"
        assert (await client.get(who.replace("app.clio", "ca.app.clio"), headers=headers)).status_code == 401
        revoked = await client.post(
            BASE + "/oauth/deauthorize", headers=headers, data={"token": result.json()["access_token"]}
        )
        assert revoked.status_code == 200 and not revoked.content
        assert (await client.get(who, headers=headers)).status_code == 401
        fresh = await client.post(
            BASE + "/oauth/token",
            data={**form, "grant_type": "refresh_token", "refresh_token": result.json()["refresh_token"]},
        )
        assert "refresh_token" not in fresh.json()
        assert (await client.get(who, headers=bearer(fresh.json()["access_token"]))).status_code == 200


async def test_signed_matter_hook_obeys_access_and_subscription(make_client: Any) -> None:
    received = []
    secrets = []

    def consumer(req: httpx.Request) -> httpx.Response:
        if "x-hook-secret" in req.headers:
            secrets.append(req.headers["x-hook-secret"])
            return httpx.Response(200, headers={"X-Hook-Secret": secrets[-1]})
        received.append(req)
        return httpx.Response(204)

    async with make_client("clio") as client:
        client.hub.webhook_transport = httpx.MockTransport(consumer)
        headers = bearer(await mint(client, BASE, user="p018"))
        other = bearer(await mint(client, BASE, user="p002"))
        subscription = {
            "data": {
                "url": "https://listener.example/events",
                "model": "matter",
                "fields": "id,status",
                "events": ["matter_closed"],
            }
        }
        hook = await client.post(WEBHOOKS + ".json", headers=headers, json=subscription)
        assert hook.status_code == 201 and len(secrets) == 1
        hook_id = hook.json()["data"]["id"]
        assert (await client.get(WEBHOOKS, headers=other)).json()["data"] == []
        for who in (other, headers):
            matter = (await client.post(MATTERS, headers=who, json=INTAKE)).json()["data"]
            closed = await client.patch(
                f"{MATTERS}/{matter['id']}", headers=who, json={"data": {"status": "closed"}}
            )
            assert closed.status_code == 200
        assert len(received) == 1
        req = received[0]
        assert (
            req.headers["x-hook-signature"] == hmac.digest(secrets[0].encode(), req.content, "sha256").hex()
        )
        assert json.loads(req.content) == {
            "data": {"id": matter["id"], "status": "Closed"},
            "meta": {"event": "matter_closed", "webhook_id": hook_id},
        }
        assert (await client.delete(f"{WEBHOOKS}/{hook_id}", headers=headers)).status_code == 204
