"""CometD streaming of committed direct Salesforce REST changes."""

from __future__ import annotations

from typing import Any

from tests.providers.salesforce.conftest import BASE, Actor


async def test_change_events_and_replay(admin: Actor) -> None:
    url = f"{BASE}/cometd/62.0"

    async def send(message: dict[str, Any]) -> list[dict[str, Any]]:
        response = await admin.client.post(url, headers=admin.headers, json=[message])
        assert response.status_code == 200, response.text
        return response.json()

    handshake = (
        await send(
            {"channel": "/meta/handshake", "version": "1.0", "supportedConnectionTypes": ["long-polling"]}
        )
    )[0]
    cid = handshake["clientId"]
    subscription = "/data/AccountChangeEvent"
    assert (await send({"channel": "/meta/subscribe", "clientId": cid, "subscription": subscription}))[0][
        "successful"
    ]
    record_id = await admin.create("Account", {"Name": "Streaming Test", "Description": "Initial"})
    assert (
        await admin.patch(f"/sobjects/Account/{record_id}", {"Name": "Changed", "Description": None})
    ).status_code == 204
    events = await send({"channel": "/meta/connect", "clientId": cid, "connectionType": "long-polling"})
    payloads = [event["data"] for event in events if event["channel"] == subscription]
    assert [event["payload"]["ChangeEventHeader"]["changeType"] for event in payloads] == ["CREATE", "UPDATE"]
    assert payloads[1]["payload"]["Name"] == "Changed"
    assert "Name" in payloads[1]["payload"]["ChangeEventHeader"]["changedFields"]
    assert payloads[1]["payload"]["Description"] is None
    assert "Description" in payloads[1]["payload"]["ChangeEventHeader"]["changedFields"]
    assert "nulledFields" not in payloads[1]["payload"]["ChangeEventHeader"]
    assert (await admin.patch(f"/sobjects/Account/{record_id}", {"BadField": "bad"})).status_code == 400
    assert (
        len(await send({"channel": "/meta/connect", "clientId": cid, "connectionType": "long-polling"})) == 1
    )
    await send({"channel": "/meta/unsubscribe", "clientId": cid, "subscription": subscription})
    await send(
        {
            "channel": "/meta/subscribe",
            "clientId": cid,
            "subscription": subscription,
            "ext": {"replay": {subscription: payloads[0]["event"]["replayId"]}},
        }
    )
    replayed = await send({"channel": "/meta/connect", "clientId": cid, "connectionType": "long-polling"})
    assert [r["data"]["event"]["replayId"] for r in replayed if "data" in r] == [
        payloads[1]["event"]["replayId"]
    ]
    assert (await admin.delete(f"/sobjects/Account/{record_id}")).status_code == 204
    deleted = await send({"channel": "/meta/connect", "clientId": cid, "connectionType": "long-polling"})
    assert [r["data"]["payload"]["ChangeEventHeader"]["changeType"] for r in deleted if "data" in r] == [
        "DELETE"
    ]
    assert (await send({"channel": "/meta/disconnect", "clientId": cid}))[0]["successful"]
    assert not (await send({"channel": "/meta/connect", "clientId": cid}))[0]["successful"]


async def test_client_isolation_and_reset(admin: Actor, actor: Any, hub: Any) -> None:
    other = await actor("p011")
    url = f"{BASE}/cometd/62.0"
    message = {"channel": "/meta/handshake", "version": "1.0", "supportedConnectionTypes": ["long-polling"]}
    cid = (await admin.client.post(url, headers=admin.headers, json=[message])).json()[0]["clientId"]
    connect = {"channel": "/meta/connect", "clientId": cid, "connectionType": "long-polling"}
    assert not (await other.client.post(url, headers=other.headers, json=[connect])).json()[0]["successful"]
    hub.reset("salesforce")
    renewed = await actor("p035")
    assert not (await renewed.client.post(url, headers=renewed.headers, json=[connect])).json()[0][
        "successful"
    ]


async def test_ordinary_user_cannot_subscribe(actor: Any) -> None:
    other = await actor("p011")
    url = f"{BASE}/cometd/62.0"

    async def send(message: dict[str, Any]) -> list[dict[str, Any]]:
        return (await other.client.post(url, headers=other.headers, json=[message])).json()

    cid = (await send({"channel": "/meta/handshake"}))[0]["clientId"]
    subscription = "/data/LeadChangeEvent"
    assert not (await send({"channel": "/meta/subscribe", "clientId": cid, "subscription": subscription}))[0][
        "successful"
    ]
