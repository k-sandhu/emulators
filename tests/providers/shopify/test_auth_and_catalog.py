"""Tests for Shopify auth, OAuth 2.0, RBAC/scopes, shop, locations, products, inventory, and customers."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from emulators.core.hub import EmulatorHub
from emulators.core.webhooks import hmac_sha256_hex
from emulators.testing.helpers import bearer, mint

SHOP = "https://halcyonadvisory.myshopify.com"
ALT_SHOP = "https://acme-store.myshopify.com"
API = f"{SHOP}/admin/api/2024-10"
TOKEN_HDR = {"X-Shopify-Access-Token": "shpat_halcyon_local"}


def _parse_links(header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in re.finditer(r'<([^>]+)>;\s*rel="([^"]+)"', header):
        out[match.group(2)] = match.group(1)
    return out


@pytest.mark.asyncio
async def test_auth_headers_wildcard_host_and_error_envelope(make_client) -> None:
    async with make_client("shopify") as client:
        # Missing auth -> 401 Shopify error envelope
        r = await client.get(f"{API}/shop.json")
        assert r.status_code == 401
        assert "errors" in r.json()
        assert r.headers.get("X-Shopify-API-Version") == "2024-10"
        assert r.headers.get("X-Request-Id")

        # Invalid token -> 401
        r = await client.get(f"{API}/shop.json", headers={"X-Shopify-Access-Token": "shpat_wrong"})
        assert r.status_code == 401
        assert "errors" in r.json()

        # Valid static X-Shopify-Access-Token + rate limit header
        r = await client.get(f"{API}/shop.json", headers=TOKEN_HDR)
        assert r.status_code == 200
        assert r.headers.get("X-Shopify-Shop-Api-Call-Limit") == "3/40" or r.headers.get(
            "X-Shopify-Shop-Api-Call-Limit", ""
        ).endswith("/40")
        shop = r.json()["shop"]
        assert shop["name"] == "Halcyon Advisory Group"
        assert shop["currency"] == "USD"
        assert shop["myshopify_domain"] == "halcyonadvisory.myshopify.com"
        assert shop["primary_location_id"] == 61000001

        # Bearer header also works & wildcard *.myshopify.com routes to shopify
        r2 = await client.get(
            f"{ALT_SHOP}/admin/api/2024-10/shop.json",
            headers=bearer("shpat_halcyon_local"),
        )
        assert r2.status_code == 200
        assert r2.json()["shop"]["name"] == "Halcyon Advisory Group"

        # 404 uses Shopify error envelope
        r404 = await client.get(f"{API}/products/999999999.json", headers=TOKEN_HDR)
        assert r404.status_code == 404
        assert r404.json() == {"errors": "Not Found"}


@pytest.mark.asyncio
async def test_env_access_token_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_SHOPIFY_ACCESS_TOKEN", "shpat_custom_env_override")
    hub = EmulatorHub(providers=["shopify"], anchor="2026-10-16")
    import httpx

    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        r_old = await client.get(f"{API}/shop.json", headers=TOKEN_HDR)
        assert r_old.status_code == 401
        r_new = await client.get(
            f"{API}/shop.json",
            headers={"X-Shopify-Access-Token": "shpat_custom_env_override"},
        )
        assert r_new.status_code == 200
        assert r_new.headers["X-Shopify-Shop-Api-Call-Limit"] == "2/40"


@pytest.mark.asyncio
async def test_oauth_flow_offline_and_online_per_user(make_client) -> None:
    async with make_client("shopify") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{SHOP}/admin/oauth/authorize",
            params={
                "client_id": "shopify-test-client",
                "scope": "read_products,write_orders",
                "redirect_uri": "https://app.example/shopify/callback",
                "state": "nonce-1",
            },
        )
        assert picker.status_code == 200
        assert "Sign in to Shopify Admin" in picker.text

        # Headless offline OAuth with login_hint (admin employee)
        auth_r = await client.get(
            f"{SHOP}/admin/oauth/authorize",
            params={
                "client_id": "shopify-test-client",
                "scope": "read_products,write_orders",
                "redirect_uri": "https://app.example/shopify/callback",
                "state": "nonce-1",
                "login_hint": "arjun.mehta@halcyonadvisory.example",
            },
            follow_redirects=False,
        )
        assert auth_r.status_code == 302
        qs = parse_qs(urlsplit(auth_r.headers["location"]).query)
        assert qs["state"] == ["nonce-1"]
        assert qs["shop"] == ["halcyonadvisory.myshopify.com"]
        code = qs["code"][0]

        # Verify Shopify HMAC on authorize redirect params
        recv_hmac = qs["hmac"][0]
        unsigned = {k: v[0] for k, v in qs.items() if k != "hmac"}
        expected_hmac = hmac_sha256_hex("shopify-test-secret", urlencode(sorted(unsigned.items())))
        assert recv_hmac == expected_hmac

        # Exchange code via JSON body
        tok_r = await client.post(
            f"{SHOP}/admin/oauth/access_token",
            json={
                "client_id": "shopify-test-client",
                "client_secret": "shopify-test-secret",
                "code": code,
            },
        )
        assert tok_r.status_code == 200
        tok = tok_r.json()
        assert tok["access_token"].startswith("shpat_")
        assert tok["scope"] == "read_products,write_orders"

        # Code is single-use
        replay = await client.post(
            f"{SHOP}/admin/oauth/access_token",
            json={
                "client_id": "shopify-test-client",
                "client_secret": "shopify-test-secret",
                "code": code,
            },
        )
        assert replay.status_code == 400

        # Token works for read_products and read_orders (implied by write_orders), denied for write_products
        hdr = {"X-Shopify-Access-Token": tok["access_token"]}
        assert (await client.get(f"{API}/products.json", headers=hdr)).status_code == 200
        assert (await client.get(f"{API}/orders.json", headers=hdr)).status_code == 200
        denied = await client.post(
            f"{API}/products.json",
            headers=hdr,
            json={"product": {"title": "Unauthorized Product"}},
        )
        assert denied.status_code == 403
        assert "write_products" in denied.json()["errors"]

        # Online per-user OAuth via form-encoded body
        auth_online = await client.get(
            f"{SHOP}/admin/oauth/authorize",
            params={
                "client_id": "shopify-test-client",
                "scope": "read_customers",
                "redirect_uri": "https://app.example/cb",
                "grant_options[]": "per-user",
                "login_hint": "maya.chen@halcyonadvisory.example",
            },
            follow_redirects=False,
        )
        assert auth_online.status_code == 302
        online_code = parse_qs(urlsplit(auth_online.headers["location"]).query)["code"][0]
        online_r = await client.post(
            f"{SHOP}/admin/oauth/access_token",
            data={
                "client_id": "shopify-test-client",
                "client_secret": "shopify-test-secret",
                "code": online_code,
            },
        )
        assert online_r.status_code == 200
        online_tok = online_r.json()
        assert online_tok["access_token"].startswith("shpua_")
        assert online_tok["associated_user"]["email"] == "maya.chen@halcyonadvisory.example"
        assert online_tok["associated_user"]["account_owner"] is False


@pytest.mark.asyncio
async def test_rbac_and_scope_enforcement(make_client) -> None:
    async with make_client("shopify") as client:
        # Delegated non-admin employee without explicit scopes -> read-only
        emp_tok = await mint(client, SHOP, user="p018")
        emp_hdr = bearer(emp_tok)
        assert (await client.get(f"{API}/products.json", headers=emp_hdr)).status_code == 200
        assert (await client.get(f"{API}/orders.json", headers=emp_hdr)).status_code == 200
        assert (await client.get(f"{API}/locations.json", headers=emp_hdr)).status_code == 200

        # Writes rejected with 403
        w_prod = await client.post(
            f"{API}/products.json",
            headers=emp_hdr,
            json={"product": {"title": "Blocked"}},
        )
        assert w_prod.status_code == 403
        w_inv = await client.post(
            f"{API}/inventory_levels/adjust.json",
            headers=emp_hdr,
            json={"location_id": 61000001, "inventory_item_id": 42000001, "available_adjustment": 5},
        )
        assert w_inv.status_code == 403

        # Delegated employee with explicit write_products scope -> can create products, not orders
        emp_write_tok = await mint(client, SHOP, user="p018", scopes=["write_products"])
        emp_write_hdr = {"X-Shopify-Access-Token": emp_write_tok}
        ok_prod = await client.post(
            f"{API}/products.json",
            headers=emp_write_hdr,
            json={"product": {"title": "Employee Created Product"}},
        )
        assert ok_prod.status_code == 201
        denied_ord = await client.post(
            f"{API}/orders.json",
            headers=emp_write_hdr,
            json={"order": {"line_items": [{"title": "X", "price": "10.00", "quantity": 1}]}},
        )
        assert denied_ord.status_code == 403

        # Admin employee token without explicit scopes -> full access
        admin_tok = await mint(client, SHOP, user="p035")
        admin_hdr = bearer(admin_tok)
        ok_admin = await client.post(
            f"{API}/products.json",
            headers=admin_hdr,
            json={"product": {"title": "Admin Created Product"}},
        )
        assert ok_admin.status_code == 201


@pytest.mark.asyncio
async def test_locations_products_pagination_and_crud(make_client) -> None:
    async with make_client("shopify") as client:
        world = client.hub.world

        # Locations seeded 1-to-1 from ctx.world.warehouses
        locs_r = await client.get(f"{API}/locations.json", headers=TOKEN_HDR)
        assert locs_r.status_code == 200
        locs = locs_r.json()["locations"]
        assert len(locs) == len(world.warehouses)
        assert [loc["name"] for loc in locs] == [wh.name for wh in world.warehouses]

        loc1 = await client.get(f"{API}/locations/{locs[0]['id']}.json", headers=TOKEN_HDR)
        assert loc1.status_code == 200
        assert loc1.json()["location"]["city"] == world.warehouses[0].address.city

        # Products seeded 1-to-1 from ctx.world.inventory_skus
        count_r = await client.get(f"{API}/products/count.json", headers=TOKEN_HDR)
        assert count_r.status_code == 200
        assert count_r.json()["count"] == len(world.inventory_skus)

        all_r = await client.get(f"{API}/products.json", headers=TOKEN_HDR)
        assert all_r.status_code == 200
        products = all_r.json()["products"]
        assert len(products) == len(world.inventory_skus)

        # Verify 1-to-1 SKU, barcode, price, weight, inventory_item_id match
        first_sku = world.inventory_skus[0]
        first_var = products[0]["variants"][0]
        assert first_var["sku"] == first_sku.sku
        assert first_var["barcode"] == first_sku.barcode
        assert first_var["price"] == f"{first_sku.unit_price:.2f}"
        assert first_var["weight"] == first_sku.weight_oz
        assert first_var["inventory_item_id"] == 42000001

        # Cursor pagination via Link header
        collected_ids: list[int] = []
        next_url: str | None = f"{API}/products.json?limit=7&fields=id,title"
        pages = 0
        while next_url:
            pr = await client.get(next_url, headers=TOKEN_HDR)
            assert pr.status_code == 200
            chunk = pr.json()["products"]
            assert all(set(item.keys()) == {"id", "title"} for item in chunk)
            collected_ids.extend(item["id"] for item in chunk)
            links = _parse_links(pr.headers.get("Link", ""))
            if pages > 0:
                assert "previous" in links
            next_url = links.get("next")
            pages += 1
        assert pages == 4  # 7 + 7 + 7 + 3 = 24
        assert collected_ids == [p["id"] for p in products]

        # Product CRUD
        create_r = await client.post(
            f"{API}/products.json",
            headers=TOKEN_HDR,
            json={
                "product": {
                    "title": "Cryo Sample Vial Set",
                    "product_type": "Lab Supplies",
                    "vendor": "Halcyon Labs",
                    "variants": [
                        {
                            "sku": "HAG-NEW-901",
                            "price": "79.50",
                            "barcode": "BC9000000001",
                            "weight": 12.5,
                            "weight_unit": "oz",
                            "inventory_quantity": 30,
                        }
                    ],
                }
            },
        )
        assert create_r.status_code == 201
        created = create_r.json()["product"]
        pid = created["id"]
        assert created["variants"][0]["sku"] == "HAG-NEW-901"
        assert created["variants"][0]["inventory_quantity"] == 30

        upd_r = await client.put(
            f"{API}/products/{pid}.json",
            headers=TOKEN_HDR,
            json={"product": {"title": "Cryo Sample Vial Set (Pro)", "status": "draft"}},
        )
        assert upd_r.status_code == 200
        assert upd_r.json()["product"]["title"] == "Cryo Sample Vial Set (Pro)"
        assert upd_r.json()["product"]["status"] == "draft"

        del_r = await client.delete(f"{API}/products/{pid}.json", headers=TOKEN_HDR)
        assert del_r.status_code == 200
        assert del_r.json() == {}
        assert (await client.get(f"{API}/products/{pid}.json", headers=TOKEN_HDR)).status_code == 404


@pytest.mark.asyncio
async def test_inventory_levels_adjust_set_and_customers_search(make_client) -> None:
    async with make_client("shopify") as client:
        world = client.hub.world

        # Seeded inventory levels 1-to-1 with ctx.world.stock_positions (96 levels)
        inv_r = await client.get(f"{API}/inventory_levels.json?limit=250", headers=TOKEN_HDR)
        assert inv_r.status_code == 200
        levels = inv_r.json()["inventory_levels"]
        assert len(levels) == len(world.stock_positions)

        # Filter by location_ids & inventory_item_ids
        one_r = await client.get(
            f"{API}/inventory_levels.json",
            params={"location_ids": "61000001", "inventory_item_ids": "42000001"},
            headers=TOKEN_HDR,
        )
        assert one_r.status_code == 200
        one_levels = one_r.json()["inventory_levels"]
        assert len(one_levels) == 1
        start_avail = one_levels[0]["available"]
        expected_pos = next(
            sp for sp in world.stock_positions if sp.warehouse_id == "wh-01" and sp.sku_id == "sku-001"
        )
        assert start_avail == expected_pos.fulfillable

        # Adjust inventory (+15)
        adj_r = await client.post(
            f"{API}/inventory_levels/adjust.json",
            headers=TOKEN_HDR,
            json={"location_id": 61000001, "inventory_item_id": 42000001, "available_adjustment": 15},
        )
        assert adj_r.status_code == 200
        assert adj_r.json()["inventory_level"]["available"] == start_avail + 15

        # Set inventory (= 100)
        set_r = await client.post(
            f"{API}/inventory_levels/set.json",
            headers=TOKEN_HDR,
            json={"location_id": 61000001, "inventory_item_id": 42000001, "available": 100},
        )
        assert set_r.status_code == 200
        assert set_r.json()["inventory_level"]["available"] == 100

        # Customers seeded from ctx.world.clients & contacts
        custs_r = await client.get(f"{API}/customers.json", headers=TOKEN_HDR)
        assert custs_r.status_code == 200
        custs = custs_r.json()["customers"]
        assert len(custs) == len(world.clients)
        first_client = world.clients[0]
        first_contact = world.person(first_client.primary_contact_id)
        assert custs[0]["email"] == first_contact.email
        assert custs[0]["first_name"] == first_contact.first_name
        assert custs[0]["default_address"]["company"] == first_client.name

        # Search customers (plain substring & field:value syntax)
        s1 = await client.get(
            f"{API}/customers/search.json",
            params={"query": f"email:{first_contact.email}"},
            headers=TOKEN_HDR,
        )
        assert s1.status_code == 200
        assert len(s1.json()["customers"]) == 1
        assert s1.json()["customers"][0]["id"] == custs[0]["id"]

        s2 = await client.get(
            f"{API}/customers/search.json",
            params={"query": first_client.name.split()[0]},
            headers=TOKEN_HDR,
        )
        assert s2.status_code == 200
        assert any(c["id"] == custs[0]["id"] for c in s2.json()["customers"])

        # Customer create, duplicate email 422, update
        c_new = await client.post(
            f"{API}/customers.json",
            headers=TOKEN_HDR,
            json={
                "customer": {
                    "first_name": "Elena",
                    "last_name": "Vance",
                    "email": "elena.vance@customer.example",
                    "tags": "vip, b2b",
                }
            },
        )
        assert c_new.status_code == 201
        cid = c_new.json()["customer"]["id"]

        dup = await client.post(
            f"{API}/customers.json",
            headers=TOKEN_HDR,
            json={"customer": {"email": "elena.vance@customer.example"}},
        )
        assert dup.status_code == 422
        assert "email" in dup.json()["errors"]

        c_upd = await client.put(
            f"{API}/customers/{cid}.json",
            headers=TOKEN_HDR,
            json={"customer": {"note": "Priority account"}},
        )
        assert c_upd.status_code == 200
        assert c_upd.json()["customer"]["note"] == "Priority account"


@pytest.mark.asyncio
async def test_fault_injection_uses_shopify_error_envelope(make_client) -> None:
    async with make_client("shopify") as client:
        add = await client.post(
            f"{SHOP}/_emulator/faults",
            json={"path": "/admin/api/2024-10/products.json", "status": 429, "times": 1},
        )
        assert add.status_code == 200

        r = await client.get(f"{API}/products.json", headers=TOKEN_HDR)
        assert r.status_code == 429
        assert "errors" in r.json()
        assert r.headers.get("Retry-After") == "2"

        # Subsequent call succeeds
        ok = await client.get(f"{API}/products.json", headers=TOKEN_HDR)
        assert ok.status_code == 200


@pytest.mark.asyncio
async def test_prefix_mode_pagination_expired_token_and_seed_determinism(make_client) -> None:
    import time

    import httpx

    async with make_client("shopify") as client:
        # Prefix mode Link cursor pagination uses external_base(request)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway),  # type: ignore[arg-type]
        ) as gw:
            r = await gw.get(
                "http://localhost:44080/shopify/admin/api/2024-10/products.json?limit=5",
                headers=TOKEN_HDR,
            )
            assert r.status_code == 200
            links = _parse_links(r.headers["Link"])
            assert links["next"].startswith("http://localhost:44080/shopify/admin/api/2024-10/products.json?")
            r_next = await gw.get(links["next"], headers=TOKEN_HDR)
            assert r_next.status_code == 200
            assert len(r_next.json()["products"]) == 5

        # Expired token -> 401
        expired_tok = await mint(client, SHOP, user="p035", expires_in=0)
        r_exp = await client.get(f"{API}/shop.json", headers={"X-Shopify-Access-Token": expired_tok})
        assert r_exp.status_code == 401
        assert "errors" in r_exp.json()

        # Determinism & seed speed (< 0.3s)
        ctx = client.hub.contexts["shopify"]
        ctx.store.clear()
        t0 = time.perf_counter()
        ctx.provider.seed(ctx)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.3
        snap_a = ctx.store.snapshot()
        ctx.store.clear()
        ctx.provider.seed(ctx)
        assert ctx.store.snapshot() == snap_a
