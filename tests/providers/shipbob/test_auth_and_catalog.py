"""Tests for ShipBob auth (PAT, OAuth 2.0/PKCE, scopes, channels), catalog, pagination, and faults."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

from emulators.testing.helpers import bearer, mint

API = "https://api.shipbob.com"
SANDBOX = "https://sandbox-api.shipbob.com"
AUTH = "https://auth.shipbob.com"
PAT = bearer("sb_pat_local")


@pytest.mark.asyncio
async def test_pat_sandbox_and_headers(make_client) -> None:
    async with make_client("shipbob") as client:
        # Missing auth -> 401 with ShipBob error envelope
        r = await client.get(f"{API}/1.0/channel")
        assert r.status_code == 401
        body = r.json()
        assert "message" in body and "errors" in body
        assert r.headers.get("X-Request-Id")

        # Invalid token -> 401
        r = await client.get(f"{API}/1.0/channel", headers=bearer("invalid-token"))
        assert r.status_code == 401

        # Valid PAT on api.shipbob.com & sandbox-api.shipbob.com
        r = await client.get(f"{API}/1.0/channel", headers=PAT)
        assert r.status_code == 200
        assert r.headers.get("X-Request-Id")
        assert r.headers.get("X-Rate-Limit-Limit") == "150"
        assert int(r.headers["X-Rate-Limit-Remaining"]) < 150
        channels = r.json()
        assert len(channels) == 3
        assert {c["id"] for c in channels} == {1001, 1002, 1003}
        by_id = {c["id"]: c for c in channels}
        assert by_id[1001]["write_enabled"] is True
        assert by_id[1002]["write_enabled"] is True
        assert by_id[1003]["write_enabled"] is False

        # v2.0 channel endpoint on sandbox host
        r2 = await client.get(f"{SANDBOX}/2.0/channel", headers=PAT)
        assert r2.status_code == 200
        assert len(r2.json()) == 3


@pytest.mark.asyncio
async def test_oauth_pkce_oidc_refresh_client_credentials_and_revocation(make_client) -> None:
    async with make_client("shipbob") as client:
        # OIDC discovery + JWKS
        disc = await client.get(f"{AUTH}/.well-known/openid-configuration")
        assert disc.status_code == 200
        meta = disc.json()
        assert meta["authorization_endpoint"] == f"{AUTH}/connect/authorize"
        assert meta["token_endpoint"] == f"{AUTH}/connect/token"
        assert meta["revocation_endpoint"] == f"{AUTH}/connect/revocation"
        assert meta["jwks_uri"] == f"{AUTH}/.well-known/jwks.json"

        jwks_r = await client.get(meta["jwks_uri"])
        assert jwks_r.status_code == 200
        jwks = jwks_r.json()
        assert len(jwks["keys"]) == 1
        assert jwks["keys"][0]["alg"] == "RS256"

        # Account picker when login_hint omitted
        picker = await client.get(
            f"{AUTH}/connect/authorize",
            params={
                "client_id": "shipbob-test-client",
                "redirect_uri": "https://app.example/cb",
                "response_type": "code",
                "scope": "openid channels_read orders_read",
            },
        )
        assert picker.status_code == 200
        assert "Sign in to ShipBob" in picker.text

        # PKCE S256 with login_hint auto-consent
        verifier = "shipbob-pkce-verifier-0123456789abcdef0123456789abcdef"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        auth_r = await client.get(
            f"{AUTH}/connect/authorize",
            params={
                "client_id": "shipbob-test-client",
                "redirect_uri": "https://app.example/cb",
                "response_type": "code",
                "scope": "openid channels_read orders_read",
                "state": "xyz123",
                "nonce": "nonce99",
                "login_hint": "arjun.mehta@halcyonadvisory.example",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert auth_r.status_code == 302
        qs = parse_qs(urlsplit(auth_r.headers["location"]).query)
        assert qs["state"] == ["xyz123"]
        code = qs["code"][0]

        # Bad PKCE verifier fails
        bad_tok = await client.post(
            f"{AUTH}/connect/token",
            data={
                "grant_type": "authorization_code",
                "client_id": "shipbob-test-client",
                "redirect_uri": "https://app.example/cb",
                "code": code,
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_tok.status_code == 400
        assert bad_tok.json()["error"] == "invalid_grant"

        # Valid PKCE exchange (public client, no secret needed)
        tok_r = await client.post(
            f"{AUTH}/connect/token",
            data={
                "grant_type": "authorization_code",
                "client_id": "shipbob-test-client",
                "redirect_uri": "https://app.example/cb",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert tok_r.status_code == 200
        tok = tok_r.json()
        assert tok["token_type"] == "Bearer"
        assert "refresh_token" in tok
        assert "id_token" in tok

        # Verify JWT signature against JWKS public key
        pub_key = jwt.algorithms.RSAAlgorithm.from_jwk(jwks["keys"][0])
        claims = jwt.decode(tok["access_token"], pub_key, algorithms=["RS256"], audience=API)
        assert claims["sub"] == "p035"

        # Token works for granted scope, blocked for ungranted scope
        ok_r = await client.get(f"{API}/1.0/channel", headers=bearer(tok["access_token"]))
        assert ok_r.status_code == 200
        denied_r = await client.get(f"{API}/1.0/inventory", headers=bearer(tok["access_token"]))
        assert denied_r.status_code == 403

        # Refresh token rotation
        ref_r = await client.post(
            f"{AUTH}/connect/token",
            data={
                "grant_type": "refresh_token",
                "client_id": "shipbob-test-client",
                "refresh_token": tok["refresh_token"],
            },
        )
        assert ref_r.status_code == 200
        ref_tok = ref_r.json()
        assert ref_tok["access_token"] != tok["access_token"]

        # Revocation invalidates access token
        rev_r = await client.post(
            f"{AUTH}/connect/revocation",
            data={"client_id": "shipbob-test-client", "token": ref_tok["access_token"]},
        )
        assert rev_r.status_code == 200
        after_rev = await client.get(f"{API}/1.0/channel", headers=bearer(ref_tok["access_token"]))
        assert after_rev.status_code == 401

        # Client credentials grant (app-only)
        cc_r = await client.post(
            f"{AUTH}/connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "shipbob-test-client",
                "client_secret": "shipbob-test-secret",
                "scope": "inventory_read products_read",
            },
        )
        assert cc_r.status_code == 200
        cc_tok = cc_r.json()["access_token"]
        assert (await client.get(f"{API}/2.0/inventory-level", headers=bearer(cc_tok))).status_code == 200
        assert (await client.get(f"{API}/1.0/order", headers=bearer(cc_tok))).status_code == 403


@pytest.mark.asyncio
async def test_delegated_user_isolation_admin_and_channel_headers(make_client) -> None:
    async with make_client("shipbob") as client:
        # Non-admin delegated user p018
        u_tok = await mint(client, API, user="p018")
        # Admin user p035
        a_tok = await mint(client, API, user="p035")
        # Explicit inventory_write user token
        u_inv_tok = await mint(client, API, user="p018", scopes=["inventory_read", "inventory_write"])

        # p018 only sees their own user-scoped channel, not merchant 1001..1003
        u_chans = (await client.get(f"{API}/1.0/channel", headers=bearer(u_tok))).json()
        assert len(u_chans) == 1
        assert u_chans[0]["id"] == 2018

        # p018 cannot target channel 1001 via shipbob_channel_id header
        r = await client.get(f"{API}/1.0/order", headers={**bearer(u_tok), "shipbob_channel_id": "1001"})
        assert r.status_code == 403

        # p018 cannot cancel seeded merchant order 20001 or WRO 3001
        assert (await client.post(f"{API}/1.0/order/20001/cancel", headers=bearer(u_tok))).status_code == 403
        assert (
            await client.post(f"{API}/1.0/receiving/3001/cancel", headers=bearer(u_tok))
        ).status_code == 403

        # p018 without explicit inventory_write cannot perform admin inventory adjustments
        adj_payload = {"fulfillment_center_id": 1, "action": "add", "quantity": 5, "bin_code": "A-01-01"}
        r_denied = await client.post(
            f"{API}/2.0/inventory-level/50001/adjust", json=adj_payload, headers=bearer(u_tok)
        )
        assert r_denied.status_code == 403

        # p018 WITH explicit inventory_write CAN adjust inventory
        r_ok = await client.post(
            f"{API}/2.0/inventory-level/50001/adjust", json=adj_payload, headers=bearer(u_inv_tok)
        )
        assert r_ok.status_code == 200

        # p018 can create & read orders inside their own isolated channel (2018)
        u_order = await client.post(
            f"{API}/1.0/order",
            headers=bearer(u_tok),
            json={
                "reference_id": "USER-P018-ORD-1",
                "recipient": {
                    "name": "Maya Recipient",
                    "address": {
                        "address1": "350 Fifth Ave",
                        "city": "New York",
                        "state": "NY",
                        "zip_code": "10118",
                        "country": "US",
                    },
                },
                "products": [{"id": 10001, "quantity": 1}],
            },
        )
        assert u_order.status_code == 201
        assert u_order.json()["channel"]["id"] == 2018

        # Admin p035 has full merchant access across channels 1001..1003
        a_chans = (await client.get(f"{API}/1.0/channel", headers=bearer(a_tok))).json()
        assert {c["id"] for c in a_chans} == {1001, 1002, 1003}
        assert (
            await client.post(
                f"{API}/2.0/inventory-level/50001/adjust", json=adj_payload, headers=bearer(a_tok)
            )
        ).status_code == 200

        # Read-only marketplace channel 1003 rejects writes with 403
        ro_create = await client.post(
            f"{API}/1.0/product",
            headers={**PAT, "shipbob_channel_id": "1003"},
            json={"name": "Blocked Product", "sku": "BLK-001", "reference_id": "BLK-001"},
        )
        assert ro_create.status_code == 403

        # Unknown channel -> 404, non-int channel -> 400
        assert (
            await client.get(f"{API}/1.0/product", headers={**PAT, "shipbob_channel_id": "9999"})
        ).status_code == 404
        assert (
            await client.get(f"{API}/1.0/product", headers={**PAT, "shipbob_channel_id": "not-an-int"})
        ).status_code == 400


@pytest.mark.asyncio
async def test_fulfillment_centers_products_batch_pagination_and_faults(make_client) -> None:
    async with make_client("shipbob") as client:
        # Fulfillment centers / locations seeded from ctx.world.offices
        fcs_v1 = (await client.get(f"{API}/1.0/fulfillment-center", headers=PAT)).json()
        locs_v2 = (await client.get(f"{API}/2.0/location", headers=PAT)).json()
        assert len(fcs_v1) == 4
        assert len(locs_v2) == 4
        cities = {fc["address"]["city"] for fc in fcs_v1}
        assert {"Toronto", "New York", "Chicago", "London"} == cities
        assert "A-01-01" in fcs_v1[0]["bins"]
        assert "B-02-04" in fcs_v1[0]["bins"]

        # Seeded 24 products + pagination with Next-Page header
        p1 = await client.get(f"{API}/1.0/product", params={"Page": 1, "Limit": 10}, headers=PAT)
        assert p1.status_code == 200
        assert len(p1.json()) == 10
        assert p1.headers["Total-Count"] == "24"
        next_url = p1.headers.get("Next-Page")
        assert next_url and next_url.startswith(f"{API}/1.0/product?")

        p2 = await client.get(next_url, headers=PAT)
        assert p2.status_code == 200
        assert len(p2.json()) == 10
        p3 = await client.get(p2.headers["Next-Page"], headers=PAT)
        assert p3.status_code == 200
        assert len(p3.json()) == 4
        assert "Next-Page" not in p3.headers

        # Create product + update + duplicate validation
        created = await client.post(
            f"{API}/2.0/product",
            headers={**PAT, "shipbob_channel_id": "1002"},
            json={
                "name": "Custom Thermal Sensor",
                "sku": "HAL-CUST-901",
                "reference_id": "REF-CUST-901",
                "unit_price": 89.5,
                "is_lot": True,
                "weight": 12.5,
            },
        )
        assert created.status_code == 201
        prod = created.json()
        assert prod["channel"]["id"] == 1002
        assert prod["is_lot"] is True
        assert len(prod["fulfillable_inventory_items"]) == 1

        # Duplicate reference_id on same channel -> 422
        dup = await client.post(
            f"{API}/1.0/product",
            headers={**PAT, "shipbob_channel_id": "1002"},
            json={"name": "Dup", "sku": "HAL-CUST-902", "reference_id": "REF-CUST-901"},
        )
        assert dup.status_code == 422

        # Update product
        upd = await client.put(
            f"{API}/1.0/product/{prod['id']}",
            headers=PAT,
            json={"name": "Custom Thermal Sensor v2", "unit_price": 94.0},
        )
        assert upd.status_code == 200
        assert upd.json()["name"] == "Custom Thermal Sensor v2"
        assert upd.json()["unit_price"] == 94.0

        # Batch create
        batch = await client.post(
            f"{API}/1.0/product/batch",
            headers=PAT,
            json=[
                {"name": "Batch Widget A", "sku": "BATCH-A", "reference_id": "BATCH-A"},
                {"name": "Batch Widget B", "sku": "BATCH-B", "reference_id": "BATCH-B"},
            ],
        )
        assert batch.status_code == 201
        assert len(batch.json()) == 2

        # Fault injection renders ShipBob error envelope + reset restores exact seed count
        f_r = await client.post(
            f"{API}/_emulator/faults",
            json={"path": "/1.0/product*", "status": 429, "times": 1},
        )
        assert f_r.status_code == 200
        faulted = await client.get(f"{API}/1.0/product", headers=PAT)
        assert faulted.status_code == 429
        assert "message" in faulted.json()
        assert faulted.headers.get("Retry-After")

        # Reset restores 24 seeded products cleanly
        assert (await client.post(f"{API}/_emulator/reset")).status_code == 200
        after_reset = await client.get(f"{API}/1.0/product", headers=PAT)
        assert len(after_reset.json()) == 24


@pytest.mark.asyncio
async def test_seed_determinism_speed_bundle_orders_and_prefix_mode() -> None:
    import time

    import httpx

    from emulators.core.hub import EmulatorHub

    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["shipbob"], anchor="2026-10-16", webhook_mode="sync")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5

    hub2 = EmulatorHub(providers=["shipbob"], anchor="2026-10-16", webhook_mode="sync")
    assert hub1.context("shipbob").store.dump() == hub2.context("shipbob").store.dump()

    # Custom API key override via settings & prefix-mode Next-Page header
    hub_custom = EmulatorHub(
        providers=["shipbob"],
        anchor="2026-10-16",
        settings={"shipbob": {"API_KEY": "sb_custom_key_99"}},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_custom.gateway), base_url="http://localhost:44080"
    ) as client:
        assert (
            await client.get("http://localhost:44080/shipbob/1.0/channel", headers=PAT)
        ).status_code == 401
        r = await client.get(
            "http://localhost:44080/shipbob/1.0/product",
            params={"Page": 1, "Limit": 5},
            headers=bearer("sb_custom_key_99"),
        )
        assert r.status_code == 200
        assert r.headers["Next-Page"].startswith("http://localhost:44080/shipbob/1.0/product?")

        # Ordering a bundle product (10022) allocates BOTH component inventory items (50001 & 50002)
        c1_before = (
            await client.get(
                "http://localhost:44080/shipbob/1.0/inventory/50001",
                headers=bearer("sb_custom_key_99"),
            )
        ).json()["total_committed_quantity"]
        c2_before = (
            await client.get(
                "http://localhost:44080/shipbob/1.0/inventory/50002",
                headers=bearer("sb_custom_key_99"),
            )
        ).json()["total_committed_quantity"]

        bo = await client.post(
            "http://localhost:44080/shipbob/1.0/order",
            headers=bearer("sb_custom_key_99"),
            json={
                "reference_id": "BUNDLE-ORD-1",
                "recipient": {
                    "name": "Bundle Buyer",
                    "address": {
                        "address1": "200 Bay St",
                        "city": "Toronto",
                        "state": "ON",
                        "zip_code": "M5J 2J2",
                        "country": "CA",
                    },
                },
                "products": [{"id": 10022, "quantity": 2}],
            },
        )
        assert bo.status_code == 201
        assert bo.json()["status"] == "Processing"

        c1_after = (
            await client.get(
                "http://localhost:44080/shipbob/1.0/inventory/50001",
                headers=bearer("sb_custom_key_99"),
            )
        ).json()["total_committed_quantity"]
        c2_after = (
            await client.get(
                "http://localhost:44080/shipbob/1.0/inventory/50002",
                headers=bearer("sb_custom_key_99"),
            )
        ).json()["total_committed_quantity"]
        assert c1_after == c1_before + 2
        assert c2_after == c2_before + 2
