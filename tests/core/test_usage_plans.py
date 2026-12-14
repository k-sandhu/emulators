"""Use provider auth and a frozen clock to verify entitlement and throttling behavior."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.core.quotas import presets
from emulators.testing.helpers import bearer, mint


async def test_asana_premium_search_by_client_and_user() -> None:
    hub = EmulatorHub(
        providers=["asana"], settings={"asana": {"USAGE_PLAN": "free", "USAGE_CLIENTS": '{"premium":"paid"}'}}
    )
    base = "https://app.asana.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        free = bearer(await mint(client, base, user="p018"))
        paid = bearer(await mint(client, base, user="p018", client_id="premium"))
        workspaces = await client.get("/api/1.0/workspaces", headers=free)
        gid = workspaces.json()["data"][0]["gid"]
        path = f"/api/1.0/workspaces/{gid}/tasks/search?text=advisory"
        assert (await client.get(path)).status_code == 401
        blocked = await client.get(path, headers={**free, "X-Plan": "paid"})
        assert blocked.status_code == 402 and "premium" in blocked.json()["errors"][0]["message"]
        assert (await client.get(path, headers=paid)).status_code == 200
        hub.context("asana").tokens.revoke(paid["Authorization"].split()[1])
        assert (await client.get(path, headers=paid)).status_code == 401


async def test_concurrent_notion_calls_reserve_before_mutation_and_reset() -> None:
    hub = EmulatorHub(providers=["notion"], settings={"notion": {"USAGE_PLAN": "standard"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.notion.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        auth = {**bearer(await mint(client, base, user="p018")), "Notion-Version": "2026-03-11"}
        results = await asyncio.gather(*(client.get("/v1/users/me", headers=auth) for _ in range(8)))
        assert sorted(r.status_code for r in results) == [200] * 3 + [429] * 5
        rejected = next(r for r in results if r.status_code == 429)
        assert rejected.headers["Retry-After"] == "1"
        assert rejected.json()["code"] == "rate_limited"
        hub.clock.advance(timedelta(seconds=1))
        assert (await client.get("/v1/users/me", headers=auth)).status_code == 200


async def test_slack_unlisted_page_cap_and_method_limit() -> None:
    hub = EmulatorHub(providers=["slack"], settings={"slack": {"USAGE_PLAN": "unlisted"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://slack.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        info = (await client.get("/_emulator/info")).json()
        auth = bearer(info["credentials"]["tokens"]["bot"])
        response = await client.get("/api/conversations.list", headers=auth)
        channel = next(c for c in response.json()["channels"] if c["name"] == "general")["id"]
        for i in range(16):
            sent = await client.post(
                "/api/chat.postMessage", headers=auth, json={"channel": channel, "text": f"Item {i}"}
            )
            assert sent.json()["ok"]
        path = f"/api/conversations.history?channel={channel}&limit=100"
        first = await client.get(path, headers=auth)
        assert len(first.json()["messages"]) == 15
        assert first.json()["has_more"]
        rejected = await client.get(path, headers=auth)
        assert rejected.status_code == 429 and rejected.headers["Retry-After"] == "60"
        assert rejected.json()["error"] == "ratelimited"
        assert (await client.get("/api/conversations.list", headers=auth)).status_code == 200


async def test_airtable_base_cooldown() -> None:
    hub = EmulatorHub(providers=["airtable"], settings={"airtable": {"USAGE_PLAN": "standard"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.airtable.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        token = bearer(await mint(client, base, user="p018"))
        bases = (await client.get("/v0/meta/bases", headers=token)).json()["bases"]
        resource = bases[0]["id"]
        path = f"/v0/{resource}/missing"
        for _ in range(5):
            assert (await client.get(path, headers=token)).status_code != 429
        rejected = await client.get(path, headers=token)
        assert rejected.status_code == 429 and rejected.headers["Retry-After"] == "30"
        hub.clock.advance(timedelta(seconds=2))
        assert (await client.get(path, headers=token)).headers["Retry-After"] == "28"
        hub.clock.advance(timedelta(seconds=28))
        assert (await client.get(path, headers=token)).status_code != 429


async def test_user_counters_survive_rotation_and_block_writes() -> None:
    policy = {
        "plans": {
            "base": {
                "budgets": [
                    {"limit": 1, "seconds": 60, "by": "user", "methods": ["POST"], "paths": ["/v1/*"]}
                ]
            }
        },
        "default": "base",
    }
    hub = EmulatorHub(providers=["notion"], settings={"notion": {"USAGE_POLICY": json.dumps(policy)}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.notion.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        for user, status in [("p018", 200), ("p018", 429), ("p035", 200)]:
            auth = {**bearer(await mint(client, base, user=user)), "Notion-Version": "2026-03-11"}
            assert (await client.post("/v1/search", headers=auth, json={})).status_code == status


@pytest.mark.parametrize(("plan", "premium"), [("free", False), ("premium", True)])
async def test_alpha_vantage_premium_series(plan: str, premium: bool) -> None:
    hub = EmulatorHub(providers=["alphavantage"], settings={"alphavantage": {"USAGE_PLAN": plan}})
    base = "https://www.alphavantage.co"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        params = {"apikey": "demo", "function": "TIME_SERIES_DAILY_ADJUSTED", "symbol": "HAG001"}
        r = await client.get("/query", params=params)
        assert r.status_code == 200
        assert ("Information" in r.json()) is not premium
        assert ("Time Series (Daily)" in r.json()) is premium


@pytest.mark.parametrize(("plan", "status"), [("basic", 403), ("algo_trader_plus", 200)])
async def test_alpaca_feed(plan: str, status: int) -> None:
    hub = EmulatorHub(providers=["alpaca"], settings={"alpaca": {"USAGE_PLAN": plan}})
    base = "https://data.alpaca.markets"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        auth = bearer(await mint(client, base, user="p018"))
        path = "/v2/stocks/quotes/latest?symbols=HAG001"
        assert (await client.get(path + "&feed=sip", headers=auth)).status_code == status
        assert (await client.get(path + "&feed=iex", headers=auth)).status_code == 200


def test_unrecognized_policy_never_silently_uses_unlimited_access() -> None:
    with pytest.raises(ValueError, match="Unknown USAGE_PLAN"):
        EmulatorHub(providers=["asana"], settings={"asana": {"USAGE_PLAN": "padi"}})
    with pytest.raises(ValueError, match="Unknown usage plan"):
        EmulatorHub(
            providers=["asana"],
            settings={"asana": {"USAGE_PLAN": "free", "USAGE_CLIENTS": '{"test":"padi"}'}},
        )


def test_published_presets_are_well_formed() -> None:
    for name in (
        "airtable",
        "alpaca",
        "alphavantage",
        "asana",
        "box",
        "gitlab",
        "google",
        "hubspot",
        "intercom",
        "linear",
        "notion",
        "quickbooks",
        "slack",
        "stripe",
        "trello",
        "zendesk",
        "figma",
        "clio",
        "bitbucket",
        "benchling",
        "onfleet",
        "samsara",
        "cin7",
        "zoom",
        "wise",
        "questrade",
        "easypost",
        "microsoft",
        "moderntreasury",
        "plaid",
    ):
        assert presets(name)


async def test_figma_calendar_month_and_independent_api_tiers() -> None:
    hub = EmulatorHub(providers=["figma"], settings={"figma": {"USAGE_PLAN": "view"}}, anchor="2026-10-31")
    hub.clock.freeze(hub.world.anchor)
    base = "https://api.figma.com"
    key = next(iter(hub.context("figma").store["files"]))["key"]
    path = f"/v1/files/{key}"
    async with httpx.AsyncClient(
        transport=hub.async_transport(), base_url=base, headers={"X-Figma-Token": "figd_halcyon_local"}
    ) as client:
        for _ in range(20):
            assert (await client.get(path)).status_code == 200
        assert (await client.get(path)).status_code == 429
        assert (await client.get("/v1/me")).status_code == 200
        hub.clock.advance(timedelta(days=1))
        assert (await client.get(path)).status_code == 200


async def test_plaid_item_limits_are_separate_from_accounts_get() -> None:
    hub = EmulatorHub(providers=["plaid"], settings={"plaid": {"USAGE_PLAN": "production"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://sandbox.plaid.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        auth = bearer(await mint(client, base, user="p018"))
        for _ in range(5):
            assert (await client.post("/accounts/balance/get", headers=auth, json={})).status_code == 200
        rejected = await client.post("/accounts/balance/get", headers=auth, json={})
        assert rejected.status_code == 429
        assert rejected.json()["error_code"] == "BALANCE_LIMIT"
        assert rejected.json()["error_type"] == "RATE_LIMIT_EXCEEDED"
        assert (await client.post("/accounts/get", headers=auth, json={})).status_code == 200
        hub.clock.advance(timedelta(seconds=60))
        assert (await client.post("/accounts/balance/get", headers=auth, json={})).status_code == 200


async def test_questrade_remaining_headers_are_shared_across_account_endpoints() -> None:
    hub = EmulatorHub(providers=["questrade"], settings={"questrade": {"USAGE_PLAN": "standard"}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://api01.iq.questrade.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        auth = bearer(await mint(client, base, user="p018"))
        for i in range(30):
            r = await client.get("/v1/time" if i % 2 else "/v1/accounts", headers=auth)
            assert r.status_code == 200
            assert int(r.headers["X-RateLimit-Remaining"]) == 29 - i
        assert (await client.get("/v1/accounts", headers=auth)).status_code == 429
        markets = await client.get("/v1/markets", headers=auth)
        assert markets.status_code == 200
        assert {row["currency"] for row in markets.json()["markets"]} == {"USD", "CAD"}
        assert markets.headers["X-RateLimit-Remaining"] == "19"
        assert all("T09:30:" in row["startTime"] for row in markets.json()["markets"])
        hub.clock.advance(timedelta(seconds=1))
        assert (await client.get("/v1/accounts", headers=auth)).status_code == 200


async def test_quota_and_entitlement_denials_do_not_execute_writes() -> None:
    config = {
        "default": "paid",
        "users": {"p035": "blocked"},
        "plans": {
            "blocked": {"deny": [{"methods": ["POST"], "paths": ["/api/chat.postMessage"]}]},
            "paid": {
                "budgets": [
                    {"methods": ["POST"], "limit": 1, "seconds": 60, "paths": ["/api/chat.postMessage"]}
                ]
            },
        },
    }
    hub = EmulatorHub(providers=["slack"], settings={"slack": {"USAGE_POLICY": json.dumps(config)}})
    hub.clock.freeze(hub.world.anchor)
    base = "https://slack.com"
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=base) as client:
        auth = bearer(await mint(client, base, user="p018"))
        channels = (await client.get("/api/conversations.list", headers=auth)).json()["channels"]
        channel = next(c for c in channels if c["name"] == "general")["id"]
        for i, status in enumerate([200, 429, 403]):
            if i == 2:
                auth = bearer(hub.context("slack").tokens.issue_access(client_id="c", user_id="p035").token)
            result = await client.post(
                "/api/chat.postMessage", headers=auth, json={"channel": channel, "text": f"Test plan {i}"}
            )
            assert result.status_code == status
            if i == 0:
                assert result.json()["ok"]
        auth = bearer(await mint(client, base, user="p018"))
        messages = (
            await client.get("/api/conversations.history", headers=auth, params={"channel": channel})
        ).json()["messages"]
        assert [r["text"] for r in messages if r.get("text", "").startswith("Test plan ")] == ["Test plan 0"]


def test_usage_settings_are_validated_before_deferred_routes_and_apps_are_shared() -> None:
    from concurrent.futures import ThreadPoolExecutor

    with pytest.raises(ValueError, match="Unknown USAGE_PLAN"):
        EmulatorHub(providers=["gitlab"], settings={"gitlab": {"USAGE_PLAN": "missing"}})
    hub = EmulatorHub(providers=["gitlab", "benchling", "github"])
    assert len(hub.context("gitlab").store["users"]) == 45
    hub.reset()
    with ThreadPoolExecutor(max_workers=3) as pool:
        apps = list(pool.map(lambda _: hub.apps["github"], range(3)))
    assert all(app is apps[0] and app.state.ctx is hub.context("github") for app in apps)
    assert set(hub.apps) == set(hub.contexts)
