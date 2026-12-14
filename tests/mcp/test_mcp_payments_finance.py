"""End-to-end MCP tests for all 11 Payments & Finance providers.

Exercises every provider via BOTH Streamable HTTP (``POST /_emulator/mcp``) and direct
``McpServer.handle_message`` dispatch, covering handshake metadata, tools/resources/prompts
discovery, real Halcyon reads, and state-persisting writes.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from emulators.mcp.registry import build_mcp_server, discover_mcp_specs

EXPECTED_PARITY: dict[str, tuple[bool, str, str | None, str, str]] = {
    # provider: (matches_official, official_status, official_reference, domain_resource_uri, prompt_name)
    "stripe": (
        True,
        "official-matched",
        "https://docs.stripe.com/mcp (@stripe/agent-toolkit)",
        "stripe://account/balance",
        "stripe_revenue_summary",
    ),
    "square": (
        True,
        "official-matched",
        "https://developer.squareup.com/docs/mcp (square-mcp-server)",
        "square://locations-and-catalog",
        "square_inventory_audit",
    ),
    "plaid": (
        True,
        "official-matched",
        "Plaid MCP (dashboard/sandbox link, accounts, balances, transactions, investments)",
        "plaid://sandbox/guide",
        "plaid_cashflow_review",
    ),
    "alpaca": (
        True,
        "official-matched",
        "https://github.com/alpacahq/alpaca-mcp-server",
        "alpaca://account/snapshot",
        "alpaca_portfolio_check",
    ),
    "alphavantage": (
        True,
        "official-matched",
        "https://mcp.alphavantage.co (Alpha Vantage MCP)",
        "alphavantage://market/listings",
        "alphavantage_market_brief",
    ),
    "xero": (
        True,
        "official-local-mirror",
        "https://github.com/XeroAPI/xero-mcp-server (@xeroapi/xero-mcp-server@0.0.17)",
        "xero://organisation/details",
        "xero_month_end_close",
    ),
    "quickbooks": (
        False,
        "custom-full",
        None,
        "quickbooks://company/info",
        "quickbooks_ar_ap_review",
    ),
    "wise": (
        False,
        "custom-full",
        None,
        "wise://profile/balances",
        "wise_cross_border_payout",
    ),
    "moderntreasury": (
        False,
        "custom-full",
        None,
        "moderntreasury://internal-accounts",
        "moderntreasury_payment_workflow",
    ),
    "questrade": (
        False,
        "custom-full",
        None,
        "questrade://accounts",
        "questrade_portfolio_summary",
    ),
    "root": (
        False,
        "custom-full",
        None,
        "root://policyholders/sample",
        "root_policy_issuing_workflow",
    ),
}


def _parse_tool_json(rpc_response: dict[str, Any]) -> Any:
    assert "error" not in rpc_response, f"Unexpected JSON-RPC error: {rpc_response}"
    result = rpc_response["result"]
    assert result["isError"] is False, f"Tool returned error: {result}"
    text = result["content"][0]["text"]
    return json.loads(text)


async def _http_rpc(
    client: Any, host: str, method: str, params: dict[str, Any] | None = None, req_id: int = 1
) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    resp = await client.post(f"https://{host}/_emulator/mcp", json=body)
    assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text}"
    return resp.json()


async def _http_call(client: Any, host: str, name: str, arguments: dict[str, Any] | None = None) -> Any:
    rpc = await _http_rpc(
        client,
        host,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
    )
    return _parse_tool_json(rpc)


async def _direct_call(server: Any, name: str, arguments: dict[str, Any] | None = None) -> Any:
    rpc = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert rpc is not None
    return _parse_tool_json(rpc)


def _primary_host(hub: Any, provider: str) -> str:
    for host in hub.contexts[provider].provider.hosts:
        if "*" not in host:
            return host
    raise AssertionError(f"No concrete host for {provider}")


def test_registry_discovers_all_eleven_payments_finance_specs() -> None:
    specs = discover_mcp_specs()
    for provider, (matches_official, status, reference, _, _) in EXPECTED_PARITY.items():
        assert provider in specs, f"Missing MCP spec for {provider}"
        spec = specs[provider]
        assert spec.provider == provider
        assert spec.matches_official is matches_official
        assert spec.official_status == status
        assert spec.official_reference == reference
        assert len(spec.tools) >= 6
        assert len(spec.resources) >= 1
        assert len(spec.prompts) >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", list(EXPECTED_PARITY.keys()))
async def test_protocol_handshake_resources_and_prompts_both_transports(
    make_client: Any,
    provider: str,
) -> None:
    matches_official, official_status, official_ref, domain_uri, prompt_name = EXPECTED_PARITY[provider]

    async with make_client(provider) as client:
        hub = client.hub
        ctx = hub.contexts[provider]
        host = _primary_host(hub, provider)

        # 1. GET /_emulator/mcp info endpoint
        info_resp = await client.get(f"https://{host}/_emulator/mcp")
        assert info_resp.status_code == 200
        info = info_resp.json()
        assert info["available"] is True
        assert info["provider"] == provider
        assert info["matchesOfficial"] is matches_official
        assert info["officialStatus"] == official_status

        # 2. Streamable HTTP POST /_emulator/mcp
        init_http = await _http_rpc(client, host, "initialize", {})
        s_info = init_http["result"]["serverInfo"]
        assert s_info["provider"] == provider
        assert s_info["matchesOfficial"] is matches_official
        assert s_info["officialStatus"] == official_status
        assert s_info["officialReference"] == official_ref

        tools_http = await _http_rpc(client, host, "tools/list", {})
        assert len(tools_http["result"]["tools"]) >= 6

        res_list_http = await _http_rpc(client, host, "resources/list", {})
        uris_http = {r["uri"] for r in res_list_http["result"]["resources"]}
        assert domain_uri in uris_http
        assert f"emulators://{provider}/info" in uris_http
        assert f"emulators://{provider}/mcp-compatibility" in uris_http

        res_read_http = await _http_rpc(client, host, "resources/read", {"uri": domain_uri})
        assert res_read_http["result"]["contents"][0]["uri"] == domain_uri
        assert json.loads(res_read_http["result"]["contents"][0]["text"])

        prompts_http = await _http_rpc(client, host, "prompts/list", {})
        prompt_names = {p["name"] for p in prompts_http["result"]["prompts"]}
        assert prompt_name in prompt_names

        prompt_get_http = await _http_rpc(client, host, "prompts/get", {"name": prompt_name})
        assert len(prompt_get_http["result"]["messages"]) >= 1

        # 3. Direct McpServer.handle_message
        server = build_mcp_server(provider, hub, ctx)
        try:
            init_direct = await server.handle_message({"jsonrpc": "2.0", "id": 10, "method": "initialize"})
            assert init_direct is not None
            d_info = init_direct["result"]["serverInfo"]
            assert d_info["provider"] == provider
            assert d_info["matchesOfficial"] is matches_official
            assert d_info["officialStatus"] == official_status

            tools_direct = await server.handle_message({"jsonrpc": "2.0", "id": 11, "method": "tools/list"})
            assert tools_direct is not None
            assert [t["name"] for t in tools_direct["result"]["tools"]] == [
                t["name"] for t in tools_http["result"]["tools"]
            ]

            res_direct = await server.handle_message(
                {"jsonrpc": "2.0", "id": 12, "method": "resources/read", "params": {"uri": domain_uri}}
            )
            assert res_direct is not None
            assert json.loads(res_direct["result"]["contents"][0]["text"])

            prompt_direct = await server.handle_message(
                {"jsonrpc": "2.0", "id": 13, "method": "prompts/get", "params": {"name": prompt_name}}
            )
            assert prompt_direct is not None
            assert prompt_direct["result"]["messages"] == prompt_get_http["result"]["messages"]
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_stripe_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("stripe") as client:
        hub = client.hub
        host = _primary_host(hub, "stripe")
        server = build_mcp_server("stripe", hub, hub.contexts["stripe"])
        try:
            balance = await _http_call(client, host, "retrieve_balance")
            assert balance["object"] == "balance"
            assert balance["available"][0]["currency"] == "usd"

            customers = await _http_call(client, host, "list_customers", {"limit": 5})
            assert len(customers["data"]) == 5

            created_cus = await _http_call(
                client,
                host,
                "create_customer",
                {"name": "Halcyon MCP Client", "email": "mcp.client@halcyonadvisory.example"},
            )
            assert created_cus["id"].startswith("cus_")

            # Verify persistence via direct McpServer
            found = await _direct_call(
                server, "list_customers", {"email": "mcp.client@halcyonadvisory.example"}
            )
            assert any(c["id"] == created_cus["id"] for c in found["data"])

            product = await _http_call(client, host, "create_product", {"name": "MCP Advisory Retainer"})
            assert product["id"].startswith("prod_")
            products = await _direct_call(server, "list_products", {"limit": 20})
            assert any(p["id"] == product["id"] for p in products["data"])

            price = await _http_call(
                client,
                host,
                "create_price",
                {
                    "product": product["id"],
                    "unit_amount": 25000,
                    "currency": "usd",
                    "recurring_interval": "month",
                },
            )
            assert price["id"].startswith("price_")
            prices = await _direct_call(server, "list_prices", {"product": product["id"]})
            assert any(p["id"] == price["id"] for p in prices["data"])

            invoice = await _http_call(
                client,
                host,
                "create_invoice",
                {"customer": created_cus["id"], "description": "MCP draft invoice"},
            )
            assert invoice["id"].startswith("in_")
            invoices = await _direct_call(server, "list_invoices", {"customer": created_cus["id"]})
            assert any(inv["id"] == invoice["id"] for inv in invoices["data"])

            pi = await _http_call(
                client,
                host,
                "create_payment_intent",
                {
                    "amount": 5000,
                    "currency": "usd",
                    "customer": created_cus["id"],
                    "payment_method": "pm_card_visa",
                    "confirm": True,
                },
            )
            assert pi["status"] == "succeeded"
            pis = await _direct_call(server, "list_payment_intents", {"customer": created_cus["id"]})
            assert any(item["id"] == pi["id"] for item in pis["data"])

            refund = await _http_call(
                client,
                host,
                "create_refund",
                {"payment_intent": pi["id"], "amount": 2000, "reason": "requested_by_customer"},
            )
            assert refund["status"] == "succeeded"
            assert refund["amount"] == 2000
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_square_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("square") as client:
        hub = client.hub
        host = _primary_host(hub, "square")
        server = build_mcp_server("square", hub, hub.contexts["square"])
        try:
            locs = await _http_call(client, host, "list_locations")
            assert len(locs["locations"]) >= 1
            loc_id = locs["locations"][0]["id"]

            cat = await _http_call(client, host, "list_catalog_objects", {"types": "ITEM"})
            assert len(cat["objects"]) >= 1

            searched = await _direct_call(server, "search_catalog_items", {"text_filter": "HAG-AUDIT"})
            assert len(searched["items"]) == 1
            item = searched["items"][0]
            var_id = item["item_data"]["variations"][0]["id"]

            detail = await _http_call(client, host, "get_catalog_object", {"object_id": item["id"]})
            assert detail["object"]["id"] == item["id"]

            obj_search = await _direct_call(
                server,
                "search_catalog_objects",
                {"object_types": ["ITEM"], "keywords": ["Audit"]},
            )
            assert len(obj_search["objects"]) >= 1

            before = await _http_call(
                client,
                host,
                "get_inventory_count",
                {"catalog_object_id": var_id, "location_ids": loc_id},
            )
            before_qty = int(before["counts"][0]["quantity"])

            adj = await _http_call(
                client,
                host,
                "batch_change_inventory",
                {
                    "catalog_object_id": var_id,
                    "location_id": loc_id,
                    "quantity": "2",
                    "change_type": "ADJUSTMENT",
                    "from_state": "IN_STOCK",
                    "to_state": "SOLD",
                },
            )
            assert adj["counts"]

            # Verify persisted decrement via direct McpServer
            after = await _direct_call(
                server,
                "batch_retrieve_inventory_counts",
                {"catalog_object_ids": [var_id], "location_ids": [loc_id], "states": ["IN_STOCK"]},
            )
            assert int(after["counts"][0]["quantity"]) == before_qty - 2
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_plaid_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("plaid") as client:
        hub = client.hub
        host = _primary_host(hub, "plaid")
        server = build_mcp_server("plaid", hub, hub.contexts["plaid"])
        try:
            pub = await _http_call(client, host, "create_sandbox_public_token")
            assert pub["public_token"].startswith("public-sandbox-")

            exchanged = await _http_call(
                client,
                host,
                "exchange_public_token",
                {"public_token": pub["public_token"]},
            )
            access_token = exchanged["access_token"]
            assert access_token.startswith("access-sandbox-")

            item = await _direct_call(server, "get_item", {"access_token": access_token})
            debug = await _direct_call(server, "plaid_debug_item", {"access_token": access_token})
            assert debug["item"]["item_id"] == item["item"]["item_id"]
            assert item["item"]["item_id"] == exchanged["item_id"]

            accounts = await _http_call(client, host, "get_accounts", {"access_token": access_token})
            assert len(accounts["accounts"]) >= 2

            balances = await _direct_call(server, "get_balances", {"access_token": access_token})
            assert len(balances["accounts"]) == len(accounts["accounts"])

            sync1 = await _http_call(
                client,
                host,
                "get_transactions",
                {"access_token": access_token, "count": 500},
            )
            assert len(sync1["added"]) >= 1
            cursor = sync1["next_cursor"]
            while sync1["has_more"]:
                sync1 = await _http_call(
                    client,
                    host,
                    "get_transactions",
                    {"access_token": access_token, "cursor": cursor, "count": 500},
                )
                cursor = sync1["next_cursor"]

            # Mutate by posting a custom sandbox transaction and verify delta in next sync
            await _http_call(
                client,
                host,
                "create_sandbox_transactions",
                {
                    "access_token": access_token,
                    "transactions": [
                        {
                            "description": "Halcyon MCP Cloud Hosting",
                            "amount": 149.99,
                            "date_transacted": "2026-10-15",
                            "date_posted": "2026-10-16",
                        }
                    ],
                },
            )
            sync2 = await _direct_call(
                server,
                "get_transactions",
                {"access_token": access_token, "cursor": cursor},
            )
            assert any(t["name"] == "Halcyon MCP Cloud Hosting" for t in sync2["added"])

            holdings = await _http_call(
                client, host, "get_investments_holdings", {"access_token": access_token}
            )
            assert len(holdings["holdings"]) >= 3
            assert any(s["ticker_symbol"] == "HAG001" for s in holdings["securities"])

            inv_txns = await _direct_call(
                server,
                "get_investments_transactions",
                {"access_token": access_token, "start_date": "2025-01-01", "end_date": "2026-12-31"},
            )
            assert inv_txns["total_investment_transactions"] >= 1
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_alpaca_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("alpaca") as client:
        hub = client.hub
        host = _primary_host(hub, "alpaca")
        server = build_mcp_server("alpaca", hub, hub.contexts["alpaca"])
        try:
            acct = await _http_call(client, host, "get_account_info")
            assert float(acct["equity"]) == pytest.approx(100000.0)

            positions = await _http_call(client, host, "get_all_positions")
            assert any(p["symbol"] == "AAPL" for p in positions)

            aapl = await _direct_call(server, "get_open_position", {"symbol_or_asset_id": "AAPL"})
            assert aapl["symbol"] == "AAPL"
            assert float(aapl["qty"]) == 10.0

            assets = await _http_call(client, host, "get_all_assets")
            assert any(a["symbol"] == "HAG" for a in assets)

            history = await _direct_call(server, "get_portfolio_history", {"period": "7D", "timeframe": "1D"})
            assert len(history["equity"]) >= 1

            quote_res = await _http_call(client, host, "get_stock_latest_quote", {"symbol": "AAPL"})
            assert quote_res["symbol"] == "AAPL"
            assert quote_res["quote"]["ap"] > 0

            bars = await _direct_call(server, "get_stock_bars", {"symbol": "AAPL", "timeframe": "1Day"})
            assert len(bars["bars"]) >= 1

            # Place a resting limit buy order, verify persistence in get_orders, then cancel it
            order = await _http_call(
                client,
                host,
                "place_stock_order",
                {
                    "symbol": "MSFT",
                    "qty": "2",
                    "side": "buy",
                    "type": "limit",
                    "limit_price": "300.00",
                    "time_in_force": "day",
                },
            )
            assert order["symbol"] == "MSFT"
            assert order["status"] in ("new", "accepted")

            open_orders = await _direct_call(server, "get_orders", {"status": "open"})
            assert any(o["id"] == order["id"] for o in open_orders)

            cancel_res = await _http_call(client, host, "cancel_order_by_id", {"order_id": order["id"]})
            assert cancel_res["ok"] is True

            open_after = await _direct_call(server, "get_orders", {"status": "open"})
            assert all(o["id"] != order["id"] for o in open_after)
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_alphavantage_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("alphavantage") as client:
        hub = client.hub
        host = _primary_host(hub, "alphavantage")
        server = build_mcp_server("alphavantage", hub, hub.contexts["alphavantage"])
        try:
            search = await _http_call(client, host, "symbol_search", {"keywords": "Northwind"})
            assert any(m["1. symbol"] == "HAG001" for m in search["bestMatches"])

            quote = await _http_call(client, host, "global_quote", {"symbol": "HAG001"})
            assert quote["Global Quote"]["01. symbol"] == "HAG001"
            assert quote["Global Quote"]["05. price"] == "102.5000"

            daily = await _direct_call(server, "time_series_daily", {"symbol": "HAG001"})
            assert len(daily["Time Series (Daily)"]) == 100

            adjusted = await _http_call(client, host, "time_series_daily_adjusted", {"symbol": "HAG001"})
            assert len(adjusted["Time Series (Daily)"]) == 100

            fx = await _direct_call(
                server,
                "currency_exchange_rate",
                {"from_currency": "USD", "to_currency": "CAD"},
            )
            assert fx["Realtime Currency Exchange Rate"]["5. Exchange Rate"] == "1.35000000"

            # Mutate price and confirm persistence across calls
            updated = await _http_call(
                client,
                host,
                "set_simulated_price",
                {"symbol": "HAG001", "price": "118.7500"},
            )
            assert updated["price"] == "118.7500"

            quote_after = await _direct_call(server, "global_quote", {"symbol": "HAG001"})
            assert quote_after["Global Quote"]["05. price"] == "118.7500"
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_xero_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("xero") as client:
        hub = client.hub
        host = _primary_host(hub, "xero")
        server = build_mcp_server("xero", hub, hub.contexts["xero"])
        try:
            org = await _http_call(client, host, "list-organisation-details")
            assert "Halcyon" in org["Organisations"][0]["Name"]

            accounts = await _http_call(client, host, "list-accounts")
            assert len(accounts["Accounts"]) >= 10
            rev_code = next(a["Code"] for a in accounts["Accounts"] if a["Type"] == "REVENUE")

            items = await _direct_call(server, "list-items", {"page": 1})
            assert len(items["Items"]) >= 5

            payments = await _http_call(client, host, "list-payments", {"page": 1})
            assert len(payments["Payments"]) >= 1

            pnl = await _direct_call(server, "list-profit-and-loss")
            assert pnl["Reports"][0]["ReportID"] == "ProfitAndLoss"

            quotes = await _http_call(client, host, "list-quotes", {"page": 1})
            assert len(quotes["Quotes"]) >= 1

            # Create contact + invoice and verify persistence across calls
            created_contact = await _http_call(
                client,
                host,
                "create-contact",
                {
                    "name": "Halcyon MCP Partner Co",
                    "email": "avery.stone@mcppartner.example",
                },
            )
            contact_id = created_contact["Contacts"][0]["ContactID"]

            found_contacts = await _direct_call(
                server, "list-contacts", {"searchTerm": "Halcyon MCP Partner Co"}
            )
            assert any(c["ContactID"] == contact_id for c in found_contacts["Contacts"])

            created_inv = await _http_call(
                client,
                host,
                "create-invoice",
                {
                    "contactId": contact_id,
                    "type": "ACCREC",
                    "reference": "MCP-INV-001",
                    "lineItems": [
                        {
                            "description": "Advisory Review",
                            "quantity": 2,
                            "unitAmount": 500.0,
                            "accountCode": rev_code,
                            "taxType": "NONE",
                        }
                    ],
                },
            )
            inv_id = created_inv["Invoices"][0]["InvoiceID"]

            found_invs = await _direct_call(server, "list-invoices", {"page": 1, "contactIds": [contact_id]})
            assert any(inv["InvoiceID"] == inv_id for inv in found_invs["Invoices"])
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_quickbooks_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("quickbooks") as client:
        hub = client.hub
        host = _primary_host(hub, "quickbooks")
        server = build_mcp_server("quickbooks", hub, hub.contexts["quickbooks"])
        try:
            company = await _http_call(client, host, "get_company_info")
            assert "Halcyon" in company["CompanyInfo"]["CompanyName"]

            q_res = await _direct_call(
                server, "query_entities", {"query": "SELECT * FROM Customer MAXRESULTS 5"}
            )
            assert len(q_res["QueryResponse"]["Customer"]) == 5

            accounts = await _http_call(client, host, "list_accounts", {"max_results": 10})
            assert len(accounts["QueryResponse"]["Account"]) >= 5

            vendors = await _direct_call(server, "list_vendors", {"max_results": 10})
            assert len(vendors["QueryResponse"]["Vendor"]) >= 5

            bills = await _http_call(client, host, "list_bills", {"max_results": 10})
            assert len(bills["QueryResponse"]["Bill"]) >= 1

            pnl = await _direct_call(server, "get_profit_and_loss")
            assert pnl["Header"]["ReportName"] == "ProfitAndLoss"

            # Create customer + invoice and verify persistence
            cus = await _http_call(
                client,
                host,
                "create_customer",
                {
                    "display_name": "MCP Test Client LLC",
                    "company_name": "MCP Test Client LLC",
                    "email": "billing@mcptestclient.example",
                },
            )
            cus_id = cus["Customer"]["Id"]

            listed_cus = await _direct_call(
                server,
                "list_customers",
                {"where": "DisplayName = 'MCP Test Client LLC'"},
            )
            assert any(c["Id"] == cus_id for c in listed_cus["QueryResponse"]["Customer"])

            inv = await _http_call(
                client,
                host,
                "create_invoice",
                {
                    "customer_id": cus_id,
                    "doc_number": "MCP-QBO-9001",
                    "line_items": [{"amount": 1250.0, "description": "Quarterly Retainer", "item_id": "1"}],
                },
            )
            inv_id = inv["Invoice"]["Id"]

            listed_inv = await _direct_call(
                server,
                "list_invoices",
                {"where": "DocNumber = 'MCP-QBO-9001'"},
            )
            assert any(i["Id"] == inv_id for i in listed_inv["QueryResponse"]["Invoice"])
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_wise_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("wise") as client:
        hub = client.hub
        host = _primary_host(hub, "wise")
        server = build_mcp_server("wise", hub, hub.contexts["wise"])
        try:
            profiles = await _http_call(client, host, "list_profiles")
            assert len(profiles) == 1
            pid = profiles[0]["id"]

            balances_before = await _http_call(client, host, "list_balances", {"profile_id": pid})
            usd_before = next(b["amount"]["value"] for b in balances_before if b["currency"] == "USD")

            fx = await _direct_call(
                server,
                "get_exchange_rate",
                {"source_currency": "USD", "target_currency": "CAD"},
            )
            assert fx["rate"] == pytest.approx(1.35)

            recipients = await _http_call(
                client,
                host,
                "list_recipients",
                {"profile_id": pid, "currency": "CAD"},
            )
            cad_recipient_id = recipients["content"][0]["id"]

            quote_res = await _http_call(
                client,
                host,
                "create_quote",
                {
                    "profile_id": pid,
                    "source_currency": "USD",
                    "target_currency": "CAD",
                    "source_amount": 101.00,
                    "target_account": cad_recipient_id,
                },
            )
            assert quote_res["id"]

            transfer = await _http_call(
                client,
                host,
                "create_transfer",
                {
                    "target_account": cad_recipient_id,
                    "quote_uuid": quote_res["id"],
                    "reference": "MCP CAD Payout",
                },
            )
            tid = transfer["id"]
            assert transfer["status"] == "incoming_payment_waiting"

            fetched = await _direct_call(server, "get_transfer", {"transfer_id": tid})
            assert fetched["id"] == tid

            funded = await _http_call(client, host, "fund_transfer", {"profile_id": pid, "transfer_id": tid})
            assert funded["status"] == "COMPLETED"

            balances_after_fund = await _direct_call(server, "list_balances", {"profile_id": pid})
            usd_after_fund = next(b["amount"]["value"] for b in balances_after_fund if b["currency"] == "USD")
            assert usd_after_fund == pytest.approx(usd_before - 101.00)

            cancelled = await _http_call(client, host, "cancel_transfer", {"transfer_id": tid})
            assert cancelled["status"] == "cancelled"
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_moderntreasury_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("moderntreasury") as client:
        hub = client.hub
        host = _primary_host(hub, "moderntreasury")
        server = build_mcp_server("moderntreasury", hub, hub.contexts["moderntreasury"])
        try:
            internals = await _http_call(client, host, "list_internal_accounts")
            assert len(internals) >= 2
            src_id, dst_id = internals[0]["id"], internals[1]["id"]
            src_before = await _direct_call(server, "get_internal_account", {"account_id": src_id})
            assert src_before["id"] == src_id

            cps = await _http_call(client, host, "list_counterparties", {"external_id": "c001"})
            assert len(cps) == 1
            ext_accts = await _direct_call(
                server,
                "list_external_accounts",
                {"counterparty_id": cps[0]["id"]},
            )
            assert len(ext_accts) >= 1

            # Create a book transfer, advance to completed, and verify posted transactions
            po = await _http_call(
                client,
                host,
                "create_payment_order",
                {
                    "type": "book",
                    "direction": "credit",
                    "amount": 2500,
                    "originating_account_id": src_id,
                    "receiving_account_id": dst_id,
                    "description": "MCP Treasury Rebalance",
                    "external_id": "mcp-po-001",
                },
            )
            assert po["status"] == "pending"

            listed = await _direct_call(server, "list_payment_orders", {"external_id": "mcp-po-001"})
            assert any(item["id"] == po["id"] for item in listed)

            for next_status in ("processing", "sent", "completed"):
                adv = await _http_call(
                    client,
                    host,
                    "advance_payment_order",
                    {"payment_order_id": po["id"], "status": next_status},
                )
                assert adv["status"] == next_status

            txns = await _direct_call(server, "list_transactions", {"internal_account_id": src_id})
            assert len(txns) >= 1

            # Also verify cancel_payment_order on a fresh pending order
            po2 = await _http_call(
                client,
                host,
                "create_payment_order",
                {
                    "type": "ach",
                    "direction": "credit",
                    "amount": 1000,
                    "originating_account_id": src_id,
                    "receiving_account_id": ext_accts[0]["id"],
                },
            )
            cancelled = await _http_call(
                client, host, "cancel_payment_order", {"payment_order_id": po2["id"]}
            )
            assert cancelled["status"] == "cancelled"
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_questrade_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("questrade") as client:
        hub = client.hub
        host = _primary_host(hub, "questrade")
        server = build_mcp_server("questrade", hub, hub.contexts["questrade"])
        try:
            srv_time = await _http_call(client, host, "get_server_time")
            assert "time" in srv_time

            accts = await _http_call(client, host, "list_accounts")
            assert len(accts["accounts"]) == 2
            acct_num = accts["accounts"][0]["number"]

            bal_before = await _http_call(client, host, "get_account_balances", {"account_number": acct_num})
            cad_before = next(b["cash"] for b in bal_before["perCurrencyBalances"] if b["currency"] == "CAD")

            positions = await _direct_call(server, "get_account_positions", {"account_number": acct_num})
            assert len(positions["positions"]) >= 1

            syms = await _http_call(client, host, "search_symbols", {"prefix": "HAG"})
            assert any(s["symbolId"] == 800001 for s in syms["symbols"])

            qt = await _direct_call(server, "get_quote", {"symbol_id": 800001})
            assert qt["quotes"][0]["symbol"] == "HAG.TO"

            # Mutate cash via simulate_deposit and confirm persistence in balances + activities
            dep = await _http_call(
                client,
                host,
                "simulate_deposit",
                {"account_number": acct_num, "amount": 250.5, "currency": "CAD"},
            )
            assert dep

            bal_after = await _direct_call(server, "get_account_balances", {"account_number": acct_num})
            cad_after = next(b["cash"] for b in bal_after["perCurrencyBalances"] if b["currency"] == "CAD")
            assert cad_after == pytest.approx(cad_before + 250.5)

            acts = await _http_call(client, host, "get_account_activities", {"account_number": acct_num})
            assert any(a["netAmount"] == pytest.approx(250.5) for a in acts["activities"])

            seeded_acts = await _direct_call(
                server,
                "get_account_activities",
                {
                    "account_number": acct_num,
                    "start_time": "2026-10-01T00:00:00Z",
                    "end_time": "2026-10-20T00:00:00Z",
                },
            )
            assert any(a["netAmount"] == pytest.approx(500.0) for a in seeded_acts["activities"])
        finally:
            await server.aclose()


@pytest.mark.asyncio
async def test_root_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("root") as client:
        hub = client.hub
        host = _primary_host(hub, "root")
        server = build_mcp_server("root", hub, hub.contexts["root"])
        try:
            seeded = await _http_call(client, host, "list_policyholders", {"id_number": "TESTP001"})
            assert len(seeded) == 1
            assert seeded[0]["first_name"] == "Eleanor"

            # Create a fresh policyholder, quote, application, evidence, underwriting approval, and policy
            holder = await _http_call(
                client,
                host,
                "create_policyholder",
                {
                    "first_name": "Jordan",
                    "last_name": "Mercer",
                    "id_number": "MCPPASS999",
                    "email": "jordan.mercer@halcyonadvisory.example",
                    "app_data": {"patient_id": "pat-mcp-999"},
                },
            )
            holder_id = holder["policyholder_id"]

            listed_holders = await _direct_call(server, "list_policyholders", {"id_number": "MCPPASS999"})
            assert len(listed_holders) == 1
            assert listed_holders[0]["policyholder_id"] == holder_id

            quotes = await _http_call(
                client,
                host,
                "create_quote",
                {"type": "halcyon_life", "sum_assured": 1000000},
            )
            quote_id = quotes[0]["quote_package_id"]

            application = await _http_call(
                client,
                host,
                "create_application",
                {"policyholder_id": holder_id, "quote_package_id": quote_id, "billing_day": 10},
            )
            app_id = application["application_id"]

            apps = await _direct_call(server, "list_applications", {"status": "pending"})
            assert any(a["application_id"] == app_id for a in apps)

            referred = await _http_call(
                client,
                host,
                "record_evidence",
                {
                    "application_id": app_id,
                    "consent": True,
                    "evidence": {
                        "id": "doc-mcp-999",
                        "resourceType": "DocumentReference",
                        "status": "current",
                        "subject": {"reference": "Patient/pat-mcp-999"},
                        "content": [{"attachment": {"url": "https://emr.example/Binary/doc-mcp-999"}}],
                    },
                },
            )
            assert referred["module"]["underwriting_status"] == "referred"

            approved = await _http_call(
                client,
                host,
                "underwrite_application",
                {"application_id": app_id, "decision": "approved"},
            )
            assert approved["module"]["underwriting_status"] == "approved"

            policy = await _http_call(
                client,
                host,
                "issue_policy",
                {"application_id": app_id, "idempotency_key": f"issue-{app_id}"},
            )
            policy_id = policy["policy_id"]
            assert policy["status"] == "active"

            policies = await _direct_call(server, "list_policies")
            assert any(p["policy_id"] == policy_id for p in policies)

            fetched_policy = await _http_call(client, host, "get_policy", {"policy_id": policy_id})
            assert fetched_policy["policy_id"] == policy_id
            assert fetched_policy["policyholder_id"] == holder_id
        finally:
            await server.aclose()
