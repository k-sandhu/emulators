"""GraphQL must share product state, scopes and app identity with the local Shopify admin API."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

BASE = "https://halcyonadvisory.myshopify.com"
API = "/admin/api/2026-10/graphql.json"


async def test_shopify_graphql_product_workflow(make_client: Any) -> None:
    async with make_client("shopify") as client:
        token = await mint(client, BASE, client_id="graph")
        auth = {"X-Shopify-Access-Token": token}
        query = """
        query FirstPage($cursor: String) {
            shop { name plan { shopifyPlus } }
            products(first: 2, after: $cursor) {
                nodes { ...Fields } edges { cursor node { id } } pageInfo { endCursor hasNextPage }
            }
        }
        fragment Fields on Product { id title }
        """
        assert (await client.post(BASE + API, json={"query": query})).status_code == 401
        r = await client.post(BASE + API, json={"query": query}, headers=auth)
        assert r.status_code == 200
        assert "X-Shopify-Shop-Api-Call-Limit" not in r.headers
        body = r.json()
        assert body["data"]["shop"]["plan"]["shopifyPlus"] is True
        assert body["extensions"]["cost"]["throttleStatus"]["restoreRate"] == 1000
        first = body["data"]["products"]
        assert first["pageInfo"]["hasNextPage"] and len(first["nodes"]) == 2
        cursor = first["pageInfo"]["endCursor"]
        next_page = await client.post(
            BASE + API, json={"query": query, "variables": {"cursor": cursor}}, headers=auth
        )
        assert first["nodes"][0] not in next_page.json()["data"]["products"]["nodes"]
        create = """mutation Create($product: ProductCreateInput!) {
            productCreate(product:$product) { product { id title } userErrors { field message } }
        }"""
        args = {"query": create, "variables": {"product": {"title": "Test product"}}}
        read_only = bearer(await mint(client, BASE, user="p035", scopes=["read_products"]))
        denied = await client.post(BASE + API, headers=read_only, json=args)
        assert denied.json()["errors"][0]["extensions"]["code"] == "ACCESS_DENIED"
        rpc = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": "admin_graphql", "arguments": args},
        }
        created = await client.post(BASE + "/_emulator/mcp", headers=bearer(token), json=rpc)
        result = json.loads(created.json()["result"]["content"][0]["text"])["data"]["productCreate"]
        assert result["userErrors"] == []
        gid = result["product"]["id"]
        update = """mutation Update($product: ProductUpdateInput!) {
            productUpdate(product:$product) { product { id title } userErrors { field message } }
        }"""
        changed = await client.post(
            BASE + API,
            headers=auth,
            json={"query": update, "variables": {"product": {"id": gid, "title": "Updated"}}},
        )
        assert changed.json()["data"]["productUpdate"]["product"]["title"] == "Updated"
        rest = await client.get(
            BASE + "/admin/api/2024-10/products/" + gid.split("/")[-1] + ".json", headers=auth
        )
        assert rest.json()["product"]["title"] == "Updated"
        bad = await client.post(BASE + API, headers=auth, json={"query": "query { shop { noSuchField } }"})
        assert "errors" in bad.json()


@pytest.mark.parametrize(
    ("plan", "rate"), [("basic", 100), ("advanced", 200), ("shopify_plus", 1000), ("enterprise", 2000)]
)
async def test_graphql_costs_are_separate_from_rest(plan: str, rate: int) -> None:
    hub = EmulatorHub(providers=["shopify"], settings={"shopify": {"PLAN": plan}})
    hub.clock.freeze(hub.world.anchor)
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=BASE) as client:
        auth = bearer(await mint(client, BASE, client_id="a"))
        body = {"query": "{ products(first:250) { nodes { title } } }"}
        r = await client.post(API, json=body, headers=auth)
        cost = r.json()["extensions"]["cost"]
        assert cost["throttleStatus"]["maximumAvailable"] == 20 * rate
        assert cost["actualQueryCost"] <= cost["requestedQueryCost"]
        too_large = {
            "query": "{" + " ".join(f"p{i}: products(first:250) {{ nodes {{ id }} }}" for i in range(4)) + "}"
        }
        rejected = await client.post(API, headers=auth, json=too_large)
        assert rejected.json()["errors"][0]["extensions"]["code"] == "MAX_COST_EXCEEDED"
        if plan == "basic":
            for _ in range(100):
                result = (await client.post(API, json=body, headers=auth)).json()
                if "errors" in result:
                    break
            assert result["errors"][0]["extensions"]["code"] == "THROTTLED"
            second = bearer(await mint(client, BASE, client_id="b"))
            assert "data" in (await client.post(API, headers=second, json=body)).json()
            hub.clock.advance(timedelta(seconds=3))
            assert "data" in (await client.post(API, headers=auth, json=body)).json()
