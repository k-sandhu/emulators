from __future__ import annotations

import hmac
import json
from typing import Any

import httpx

from emulators.testing.helpers import bearer, mint

HOST = "https://app.moderntreasury.com"
API = HOST + "/api"
AUTH = ("org-local", "mt_test_local")
ORDERS = API + "/payment_orders"
ADVANCE = HOST + "/_emulator/actions/advance_payment"


async def test_pagination_and_grants(make_client: Any) -> None:
    async with make_client("moderntreasury") as c:
        path = API + "/counterparties"
        assert (await c.get(path)).status_code == 401
        assert (await c.get(path, headers=bearer(await mint(c, HOST, user="p001")))).status_code == 403
        c.headers.update(bearer(await mint(c, HOST)))
        first = await c.get(path, params={"per_page": 10})
        assert len(first.json()) == 10
        rest = await c.get(path, params={"after_cursor": first.headers["X-After-Cursor"]})
        assert "X-After-Cursor" not in rest.headers and len(rest.json()) == 14
        assert (await c.get(path, params={"per_page": 101})).status_code == 400
        assert (await c.get(API + "/_grants")).status_code == 404


async def test_book_reconciliation_and_webhooks(make_client: Any) -> None:
    seen = []

    def receive(req: httpx.Request) -> httpx.Response:
        assert req.headers["X-Signature"] == hmac.digest(b"mt_webhook_local", req.content, "sha256").hex()
        seen.append(json.loads(req.content)["event"])
        return httpx.Response(200)

    async with make_client("moderntreasury", auth=AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(receive)
        c.hub.context("moderntreasury").settings["WEBHOOK_URL"] = "https://pay.example/events"
        accounts = API + "/internal_accounts"
        origin, dest = (await c.get(accounts)).json()
        body = {
            "amount": 1234,
            "type": "book",
            "direction": "credit",
            "originating_account_id": origin["id"],
            "receiving_account_id": dest["id"],
            "external_id": "local-payout",
        }
        headers = {"Idempotency-Key": "batch-1"}
        row = (await c.post(ORDERS, json=body, headers=headers)).json()
        key = row["id"]
        assert (await c.post(ORDERS, json=body)).status_code == 422
        assert (await c.post(ADVANCE, json={"id": key, "status": "completed"})).status_code == 422
        for status in ("processing", "sent", "completed"):
            current = (await c.post(ADVANCE, json={"id": key, "status": status})).json()
            assert current["status"] == status
        assert (await c.post(ORDERS, json=body, headers=headers)).json() == row
        assert seen == ["begin_processing", "finish_processing", "completed"]
        assert (await c.post(ADVANCE, json={"id": key, "status": "completed"})).status_code == 422
        posted = (await c.get(ORDERS + "/" + key)).json()
        transactions = (await c.get(API + "/transactions")).json()
        assert set(posted["transaction_ids"]) == {t["id"] for t in transactions}
        assert {t["direction"] for t in transactions} == {"debit", "credit"}
        assert [a["latest_balances"][0]["amount"] for a in (await c.get(accounts)).json()] == [
            9998766,
            10001234,
        ]
        await c.post(HOST + "/_emulator/reset")
        assert (await c.get(accounts)).json() == [origin, dest]
        assert (await c.get(ORDERS)).json() == []


async def test_ach_cancellation_and_shortfall(make_client: Any) -> None:
    async with make_client("moderntreasury", auth=AUTH) as c:
        origin = (await c.get(API + "/internal_accounts")).json()[0]
        target = (await c.get(API + "/external_accounts")).json()[0]
        body = {
            "amount": 10000001,
            "type": "ach",
            "direction": "credit",
            "originating_account_id": origin["id"],
            "receiving_account_id": target["id"],
        }
        assert (await c.post(ORDERS, json={**body, "amount": 1.5})).status_code == 422
        row = (await c.post(ORDERS, json=body)).json()
        assert (await c.patch(ORDERS + "/" + row["id"], json={"status": "cancelled"})).json()[
            "status"
        ] == "cancelled"
        key = (await c.post(ORDERS, json=body)).json()["id"]
        for status in ("processing", "sent", "completed"):
            response = await c.post(ADVANCE, json={"id": key, "status": status})
        assert response.json()["status"] == "failed"
        assert (await c.get(API + "/transactions")).json() == []
