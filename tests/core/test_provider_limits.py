"""Verify actual consumption, not just injected 429 responses."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint


async def test_github_budget_follows_user_across_tokens_and_separates_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMULATORS_GITHUB_ENTERPRISE_CLIENTS", "enterprise-test")
    hub = EmulatorHub(providers=["github"])
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.github.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        a = bearer(await mint(client, base, user="p018"))
        b = bearer(await mint(client, base, user="p035", client_id="enterprise-test"))
        a2 = bearer(await mint(client, base, user="p018"))
        for auth, limit, used in [(a, "5000", "1"), (b, "15000", "1"), (a2, "5000", "2")]:
            r = await client.get("/user", headers=auth)
            assert r.status_code == 200
            assert r.headers["X-RateLimit-Limit"] == limit
            assert r.headers["X-RateLimit-Used"] == used
        for _ in range(30):
            r = await client.get("/search/issues?q=parity", headers=a)
            assert r.status_code == 200
        assert r.headers["X-RateLimit-Remaining"] == "0"
        assert (await client.get("/search/issues?q=parity", headers=a2)).status_code == 403
        assert (await client.get("/user", headers=a)).status_code == 200
        assert (await client.get("/search/issues?q=parity", headers=b)).status_code == 200
        hub.clock.advance(timedelta(seconds=60))
        assert (await client.get("/search/issues?q=parity", headers=a)).status_code == 200


@pytest.mark.parametrize(("plan", "limit", "delay"), [("basic", 40, 0.5), ("shopify_plus", 400, 0.05)])
async def test_shopify_plan_and_app_limits(
    monkeypatch: pytest.MonkeyPatch, plan: str, limit: int, delay: float
) -> None:
    monkeypatch.setenv("EMULATORS_SHOPIFY_PLAN", plan)
    hub = EmulatorHub(providers=["shopify"])
    hub.clock.freeze(hub.world.anchor)
    base = "https://halcyonadvisory.myshopify.com"
    url = "/admin/api/2024-10/shop.json"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        a = bearer(await mint(client, base, client_id="one"))
        b = bearer(await mint(client, base, client_id="two"))
        for _ in range(limit):
            r = await client.get(url, headers=a)
            assert r.status_code == 200
        assert r.json()["shop"]["plan_name"] == plan
        assert r.headers["X-Shopify-Shop-Api-Call-Limit"] == f"{limit}/{limit}"
        rejected = await client.get(url, headers=a)
        assert rejected.status_code == 429
        assert float(rejected.headers["Retry-After"]) == delay
        assert (await client.get(url, headers=b)).status_code == 200
        hub.clock.advance(timedelta(seconds=delay / 2))
        assert (await client.get(url, headers=a)).status_code == 429
        hub.clock.advance(timedelta(seconds=delay / 2))
        assert (await client.get(url, headers=a)).status_code == 200


async def test_shopify_mcp_and_rest_share_the_calling_app_budget() -> None:
    hub = EmulatorHub(providers=["shopify"], settings={"shopify": {"PLAN": "basic"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://halcyonadvisory.myshopify.com"
    url = "/admin/api/2024-10/shop.json"
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_shop"}}
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        first = bearer(await mint(client, base, client_id="first"))
        second = bearer(await mint(client, base, client_id="second"))
        for _ in range(39):
            assert (await client.get(url, headers=first)).status_code == 200
        for auth, rejected in [(first, False), (first, True), (second, False)]:
            reply = await client.post("/_emulator/mcp", headers=auth, json=payload)
            assert reply.json()["result"]["isError"] is rejected
        assert (await client.get(url, headers=first)).status_code == 429
        assert (await client.get(url, headers=second)).headers["X-Shopify-Shop-Api-Call-Limit"] == "2/40"


async def test_shipbob_user_application_sliding_window() -> None:
    hub = EmulatorHub(providers=["shipbob"])
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.shipbob.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        headers = [
            bearer(await mint(client, base, user=user, client_id=app))
            for user, app in [("p018", "one"), ("p035", "one"), ("p018", "two"), ("p018", "one")]
        ]
        for i in range(150):
            if i == 1:
                hub.clock.advance(timedelta(seconds=30))
            r = await client.get("/1.0/channel", headers=headers[0])
            assert r.status_code == 200
        assert r.headers["X-Rate-Limit-Remaining"] == "0"
        for idx, status in [(3, 429), (1, 200), (2, 200)]:
            assert (await client.get("/1.0/channel", headers=headers[idx])).status_code == status
        hub.clock.advance(timedelta(seconds=30))
        assert (await client.get("/1.0/channel", headers=headers[0])).status_code == 200
        assert (await client.get("/1.0/channel", headers=headers[0])).status_code == 429


async def test_xero_daily_tiers_are_per_application_and_tenant() -> None:
    hub = EmulatorHub(providers=["xero"], settings={"xero": {"STARTER_CLIENTS": "starter"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.xero.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        for app, remaining, minute in [("starter", 999, 59), ("core", 4999, 59), ("starter", 998, 58)]:
            auth = bearer(await mint(client, base, client_id=app))
            result = await client.get("/api.xro/2.0/Organisation", headers=auth)
            assert result.status_code == 200
            assert int(result.headers["X-DayLimit-Remaining"]) == remaining
            assert int(result.headers["X-MinLimit-Remaining"]) == minute
