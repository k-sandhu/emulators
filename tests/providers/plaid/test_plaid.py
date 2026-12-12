from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import jwt

from emulators.testing.helpers import bearer, mint

BASE = "https://sandbox.plaid.com"
AUTH = {"PLAID-CLIENT-ID": "plaid-test-client", "PLAID-SECRET": "plaid-test-secret"}
LINK = {
    "products": ["transactions"],
    "user": {"client_user_id": "p001"},
    "country_codes": ["US"],
    "client_name": "Halcyon",
    "language": "en",
}


async def _link(client: httpx.AsyncClient, webhook: str = "") -> dict[str, Any]:
    public = (
        await client.post(
            "/sandbox/public_token/create",
            json={
                "institution_id": "ins_109508",
                "initial_products": ["transactions", "investments"],
                "options": {"webhook": webhook},
            },
        )
    ).json()
    response = await client.post("/item/public_token/exchange", json={"public_token": public["public_token"]})
    response.raise_for_status()
    return response.json()


async def test_consent_login_recovery_and_removal(make_client: Any) -> None:
    async with make_client("plaid", base_url=BASE) as client:
        missing = await client.post("/link/token/create", json=LINK)
        assert missing.status_code == 400 and missing.json()["error_code"] == "INVALID_API_KEYS"
        access = bearer(await mint(client, BASE, user="p001", scopes=["transactions"]))
        assert len((await client.post("/accounts/get", headers=access, json={})).json()["accounts"]) == 1
        client.headers.update(AUTH)
        link = (await client.post("/link/token/create", json=LINK)).json()
        action = "/_emulator/actions/complete_link"
        denied = await client.post(action, json={"link_token": link["link_token"], "consent": False})
        assert "public_token" not in denied.json()
        assert (
            await client.post(action, json={"link_token": link["link_token"], "consent": True})
        ).status_code == 400
        link = (await client.post("/link/token/create", json=LINK)).json()
        public = (await client.post(action, json={"link_token": link["link_token"], "consent": True})).json()
        tokens = (await client.post("/item/public_token/exchange", json=public)).json()
        assert (await client.post("/item/public_token/exchange", json=public)).status_code == 400
        payload = {"access_token": tokens["access_token"]}
        bad = (await client.post("/investments/holdings/get", json=payload)).json()
        assert bad["error_code"] == "ADDITIONAL_CONSENT_REQUIRED"
        assert (await client.post("/sandbox/item/reset_login", json=payload)).json()["reset_login"]
        assert (await client.post("/accounts/get", json=payload)).json()[
            "error_code"
        ] == "ITEM_LOGIN_REQUIRED"
        assert (await client.post("/item/get", json=payload)).json()["item"]["error"][
            "error_type"
        ] == "ITEM_ERROR"
        update = (await client.post("/link/token/create", json={**LINK, **payload})).json()
        assert (
            await client.post(action, json={"link_token": update["link_token"], "consent": True})
        ).status_code == 200
        assert (await client.post("/accounts/get", json=payload)).status_code == 200
        assert (await client.post("/item/remove", json=payload)).status_code == 200
        assert (await client.post("/accounts/get", json=payload)).json()[
            "error_code"
        ] == "INVALID_ACCESS_TOKEN"
        link = (await client.post("/link/token/create", json=LINK)).json()
        client.hub.clock.advance(timedelta(hours=4))
        assert (
            await client.post(action, json={"link_token": link["link_token"], "consent": True})
        ).status_code == 400


async def test_transactions_sync_deltas_cursor_isolation_and_signed_webhook(make_client: Any) -> None:
    events: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        events.append(request)
        return httpx.Response(200)

    async with make_client("plaid", headers=AUTH, base_url=BASE) as client:
        client.hub.webhook_transport = httpx.MockTransport(receive)
        item = await _link(client, "https://receiver.example/plaid")
        ref = {"access_token": item["access_token"]}
        sync = "/transactions/sync"
        first = (await client.post(sync, json={**ref, "count": 2})).json()
        assert first["has_more"] and len(first["added"]) == 2
        partial = first["next_cursor"]
        second = (await client.post(sync, json={**ref, "cursor": partial})).json()
        assert second["added"][0]["transaction_id"] != first["added"][0]["transaction_id"]
        now = (await client.post(sync, json={**ref, "cursor": "now"})).json()
        initial = now["accounts"][0]["balances"]["current"]
        cursor = now["next_cursor"]
        other = await _link(client)
        assert (
            await client.post(sync, json={"access_token": other["access_token"], "cursor": cursor})
        ).status_code == 400
        entry = {
            "description": "Test deposit",
            "amount": -123.45,
            "date_transacted": "2026-10-11",
            "date_posted": "2026-10-12",
        }
        add = "/sandbox/transactions/create"
        assert (await client.post(add, json={**ref, "transactions": [entry, {}]})).status_code == 400
        assert (await client.post(add, json={**ref, "transactions": [entry]})).status_code == 200
        stale = (await client.post(sync, json={**ref, "cursor": partial})).json()
        assert stale["error_code"] == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
        delta = (await client.post(sync, json={**ref, "cursor": cursor})).json()
        assert len(delta["added"]) == 1 and not delta["has_more"]
        assert Decimal(str(delta["accounts"][0]["balances"]["current"])) == Decimal(str(initial)) + Decimal(
            "123.45"
        )
        update = {"transaction_id": delta["added"][0]["transaction_id"], "item_id": item["item_id"]}
        action = "/_emulator/actions/change_transaction"
        await client.post(action, json={**update, "amount": 10})
        edited = (await client.post(sync, json={**ref, "cursor": delta["next_cursor"]})).json()
        assert edited["modified"][0]["amount"] == 10
        await client.post(action, json={**update, "remove": True})
        final = (await client.post(sync, json={**ref, "cursor": edited["next_cursor"]})).json()
        assert final["removed"][0]["transaction_id"] == update["transaction_id"]
        assert final["accounts"][0]["balances"]["current"] == initial
        assert len(events) == 3
        signature = events[0].headers["Plaid-Verification"]
        kid = jwt.get_unverified_header(signature)["kid"]
        jwk = (await client.post("/webhook_verification_key/get", json={"key_id": kid})).json()["key"]
        claims = jwt.decode(signature, jwt.PyJWK.from_dict(jwk).key, algorithms=["ES256"])
        assert claims["request_body_sha256"] == hashlib.sha256(events[0].content).hexdigest()
        assert json.loads(events[0].content)["webhook_code"] == "SYNC_UPDATES_AVAILABLE"


async def test_portfolio_cost_basis_cash_and_filters(make_client: Any) -> None:
    async with make_client("plaid", headers=AUTH, base_url=BASE) as client:
        client.hub.clock.freeze(client.hub.world.anchor)
        item = await _link(client)
        ref = {"access_token": item["access_token"]}
        endpoint = "/investments/holdings/get"
        before = (await client.post(endpoint, json=ref)).json()
        balances = before["accounts"][0]["balances"]
        position = before["holdings"][0]
        action = "/_emulator/actions/investment_trade"
        order = {
            "item_id": item["item_id"],
            "security_id": position["security_id"],
            "quantity": -10,
            "price": 43.21,
            "fees": 1.55,
        }
        sale = (await client.post(action, json=order)).json()
        assert sale["type"] == "sell" and sale["amount"] == -430.55
        assert (await client.post(action, json={**order, "quantity": -11})).status_code == 400
        after = (await client.post(endpoint, json=ref)).json()
        remainder = next(h for h in after["holdings"] if h["security_id"] == order["security_id"])
        assert remainder["quantity"] == 10 and remainder["cost_basis"] == position["cost_basis"] / 2
        cash = after["accounts"][0]["balances"]["available"]
        assert round(cash - balances["available"], 2) == 430.55
        assets = after["accounts"][0]["balances"]["current"]
        assert assets == round(sum(h["institution_value"] for h in after["holdings"]) + cash, 2)
        trades = "/investments/transactions/get"
        history = {**ref, "start_date": "2026-01-01", "end_date": "2026-10-16", "options": {"count": 1}}
        page = (await client.post(trades, json=history)).json()
        assert page["total_investment_transactions"] == 4 and page["investment_transactions"] == [sale]
        history["options"]["offset"] = 1
        second = (await client.post(trades, json=history)).json()
        assert second["investment_transactions"][0]["quantity"] > 0
        assert (
            await client.post(endpoint, json={**ref, "options": {"account_ids": ["missing"]}})
        ).status_code == 400
        await client.post("/_emulator/reset")
        assert (await client.post(endpoint, json=ref)).status_code == 400
