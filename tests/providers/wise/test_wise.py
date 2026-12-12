from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest

from emulators.testing.helpers import bearer, mint

BASE = "https://api.wise-sandbox.com"
API = BASE + "/2026Q4"
TX = "64ed4512-8967-4620-b1d8-9ab03c1ed2e8"
QUOTE = {"sourceCurrency": "USD", "targetCurrency": "CAD", "sourceAmount": 101.10}


async def usd(client: httpx.AsyncClient, route: str) -> float:
    balances = (await client.get(route + "?types=STANDARD")).json()
    return next(b["amount"]["value"] for b in balances if b["currency"] == "USD")


@pytest.mark.parametrize("quarterly", [True, False])
async def test_send_and_refund(make_client: Any, quarterly: bool) -> None:
    async with make_client("wise") as client:
        client.headers.update(bearer(await mint(client, BASE, user="p001")))
        profiles = (API if quarterly else BASE + "/v2") + "/profiles"
        pid = (await client.get(profiles)).json()[0]["id"]
        accounts = (API if quarterly else BASE + "/v1") + "/accounts"
        recipients = (await client.get(accounts, params={"profile": pid, "currency": "CAD"})).json()
        rid = (recipients["content"] if quarterly else recipients)[0]["id"]
        profile = (API if quarterly else BASE + "/v3") + f"/profiles/{pid}"
        balances = (API if quarterly else BASE + "/v4") + f"/profiles/{pid}/balances"
        transfers = (API if quarterly else BASE + "/v1") + "/transfers"
        price = (await client.post(profile + "/quotes", json={**QUOTE, "targetAccount": rid})).json()
        assert price["targetAmount"] == 135.14 and price["paymentOptions"][0]["fee"]["total"] == 1
        payload = {
            "customerTransactionId": TX,
            "quoteUuid": price["id"],
            "targetAccount": rid,
            "details": {"reference": "Review"},
        }
        row = (await client.post(transfers, json=payload)).json()
        assert row["status"] == "incoming_payment_waiting" and row["sourceValue"] == 101.1
        assert (await client.post(transfers, json=payload)).json()["id"] == row["id"]
        pay = profile + f"/transfers/{row['id']}/payments"
        funded = await client.post(pay, json={"type": "BALANCE"})
        assert funded.status_code == 201 and funded.json()["status"] == "COMPLETED"
        assert (await client.post(pay, json={"type": "BALANCE"})).status_code == 409
        assert await usd(client, balances) == 9898.9
        route = transfers + f"/{row['id']}"
        assert (await client.get(route)).json()["status"] == "processing"
        simulation = BASE + f"/v1/simulation/transfers/{row['id']}/"
        assert (await client.get(simulation + "outgoing_payment_sent")).status_code == 409
        for state in ("funds_converted", "outgoing_payment_sent", "bounced_back", "funds_refunded"):
            assert (await client.get(simulation + state)).status_code == 200
            assert (await client.get(route)).json()["status"] == state
        assert await usd(client, balances) == 10000
        assert (await client.put(route + "/cancel")).status_code == 409
        assert (await client.get(simulation + "funds_refunded")).status_code == 409
        assert await usd(client, balances) == 10000


async def test_isolation_and_expiry(make_client: Any) -> None:
    async with make_client("wise") as client:
        assert (await client.get(API + "/profiles")).status_code == 401
        owner = bearer(await mint(client, BASE, user="p001"))
        outsider = bearer(await mint(client, BASE, user="p018"))
        client.headers.update(owner)
        first = (await client.get(API + "/accounts?size=1")).json()
        next_page = await client.get(
            API + "/accounts", params={"size": 1, "seekPosition": first["seekPositionForNext"]}
        )
        recipient = next_page.json()["content"][0]
        assert recipient["currency"] == "CAD"
        assert (await client.get(API + f"/accounts/{recipient['id']}", headers=outsider)).status_code == 404
        path = API + "/profiles/30000001/quotes"
        assert (await client.post(path, headers=outsider, json=QUOTE)).status_code == 404
        assert (await client.post(path, json={**QUOTE, "targetAmount": 10})).status_code == 422
        assert (await client.post(path, json={**QUOTE, "sourceAmount": 10.123})).status_code == 422
        q = (await client.post(path, json=QUOTE)).json()
        patch = await client.patch(path + "/" + q["id"], json={"targetAccount": recipient["id"]})
        assert patch.json()["targetAccount"] == recipient["id"]
        args = {"customerTransactionId": TX, "quoteUuid": q["id"], "targetAccount": recipient["id"]}
        assert (await client.post(API + "/transfers", json=args, headers=outsider)).status_code == 404
        client.hub.clock.advance(timedelta(minutes=31))
        assert (await client.post(API + "/transfers", json=args)).json()["errors"][0][
            "code"
        ] == "quote.expired"


async def test_insufficient_balance_and_cancel(make_client: Any) -> None:
    async with make_client("wise") as client:
        client.headers.update(bearer(await mint(client, BASE, user="p001")))
        path = API + "/profiles/30000001"
        quote = await client.post(
            path + "/quotes", json={"sourceCurrency": "USD", "targetCurrency": "CAD", "targetAmount": 27000}
        )
        assert quote.json()["sourceAmount"] == 20001
        payload = {"targetAccount": 40000002, "quoteUuid": quote.json()["id"], "customerTransactionId": TX}
        row = (await client.post(API + "/transfers", json=payload)).json()
        transfer = f"/transfers/{row['id']}"
        pay = await client.post(path + transfer + "/payments", json={"type": "BALANCE"})
        assert pay.status_code == 422
        assert (await client.put(API + transfer + "/cancel")).json()["status"] == "cancelled"
        assert await usd(client, path + "/balances") == 10000


async def test_oauth_preview_only(make_client: Any) -> None:
    async with make_client("wise") as client:
        issued = await client.post(
            API + "/oauth/token", auth=("wise-local", "wise-test"), data={"grant_type": "client_credentials"}
        )
        client.headers.update(bearer(issued.json()["access_token"]))
        preview = await client.post(API + "/quotes", json=QUOTE)
        assert preview.status_code == 200 and "id" not in preview.json()
        assert (await client.get(API + "/profiles")).status_code == 403
