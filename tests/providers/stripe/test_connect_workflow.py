from __future__ import annotations

import httpx
import pytest


@pytest.mark.asyncio
async def test_connect_account_transfer_scoping_and_idempotency(client: httpx.AsyncClient) -> None:
    account = (await client.post("/v1/accounts", data={"type": "custom", "country": "US"})).json()
    assert account["object"] == "account" and not account["details_submitted"]
    bad = await client.post(
        "/v1/transfers", data={"amount": 1, "currency": "usd", "destination": account["id"]}
    )
    assert bad.status_code == 400
    assert (
        await client.post("/_emulator/actions/activate_connected_account", json={"account": account["id"]})
    ).status_code == 200
    before = (await client.get("/v1/balance")).json()["available"][0]["amount"]
    assert before > 100
    params = {"amount": 100, "currency": "usd", "destination": account["id"], "transfer_group": "ORDER_1"}
    headers = {"Idempotency-Key": "transfer-one"}
    response = await client.post("/v1/transfers", data=params, headers=headers)
    assert response.status_code == 200, response.text
    transfer = response.json()
    assert transfer["object"] == "transfer" and transfer["amount"] == 100
    replay = await client.post("/v1/transfers", data=params, headers=headers)
    assert replay.json()["id"] == transfer["id"] and replay.headers["idempotent-replayed"] == "true"
    assert (await client.get("/v1/balance")).json()["available"][0]["amount"] == before - 100
    connected = {"Stripe-Account": account["id"]}
    assert (await client.get("/v1/balance", headers=connected)).json()["available"][0]["amount"] == 100
    assert not (await client.get("/v1/transfers", headers=connected)).json()["data"]
    assert (await client.get("/v1/transfers/" + transfer["id"], headers=connected)).status_code == 404
    assert (await client.post("/v1/transfers", data={**params, "amount": -1})).status_code == 400
    assert (
        await client.post("/v1/transfers", data={**params, "destination": "acct_missing"})
    ).status_code == 404
    assert (await client.delete("/v1/accounts/" + account["id"])).json()["deleted"]
