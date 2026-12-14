"""End-to-end tests for all 5 DevTools, Commerce & Support MCP servers."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from emulators.mcp.protocol import PROTOCOL_VERSION
from emulators.mcp.registry import discover_mcp_specs
from emulators.mcp.servers.devtools_support import SPECS


async def _rpc(
    client: httpx.AsyncClient,
    base_url: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = await client.post(
        f"{base_url}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, (method, resp.status_code, resp.text)
    body = resp.json()
    assert "error" not in body, (method, body)
    return body["result"]


async def _call_tool(
    client: httpx.AsyncClient,
    base_url: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> Any:
    result = await _rpc(
        client,
        base_url,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        headers=headers,
    )
    assert result.get("isError") is False, (name, result)
    text = result["content"][0]["text"]
    return json.loads(text)


async def _verify_mcp_handshake(
    client: httpx.AsyncClient,
    base_url: str,
    *,
    provider: str,
    expected_matches_official: bool,
    expected_status: str,
    expected_reference: str | None,
    expected_tools: list[str],
    domain_resource_uri: str,
    prompt_name: str,
    prompt_args: dict[str, str],
) -> None:
    info_resp = await client.get(f"{base_url}/_emulator/mcp")
    assert info_resp.status_code == 200
    info = info_resp.json()
    assert info["available"] is True
    assert info["provider"] == provider
    assert info["matchesOfficial"] is expected_matches_official
    assert info["officialStatus"] == expected_status
    assert info["officialReference"] == expected_reference

    init = await _rpc(client, base_url, "initialize")
    assert init["protocolVersion"] == PROTOCOL_VERSION
    assert init["serverInfo"]["provider"] == provider
    assert init["serverInfo"]["matchesOfficial"] is expected_matches_official
    assert init["serverInfo"]["officialStatus"] == expected_status
    assert init["serverInfo"]["officialReference"] == expected_reference

    tools_res = await _rpc(client, base_url, "tools/list")
    tool_names = [t["name"] for t in tools_res["tools"]]
    for expected in expected_tools:
        assert expected in tool_names, f"{provider} missing tool {expected}: {tool_names}"

    resources_res = await _rpc(client, base_url, "resources/list")
    resource_uris = {r["uri"] for r in resources_res["resources"]}
    assert f"emulators://{provider}/mcp-compatibility" in resource_uris
    assert domain_resource_uri in resource_uris

    compat = await _rpc(
        client, base_url, "resources/read", {"uri": f"emulators://{provider}/mcp-compatibility"}
    )
    compat_data = json.loads(compat["contents"][0]["text"])
    assert compat_data["provider"] == provider
    assert compat_data["matchesOfficial"] is expected_matches_official
    assert compat_data["officialStatus"] == expected_status
    assert compat_data["officialReference"] == expected_reference

    domain_res = await _rpc(client, base_url, "resources/read", {"uri": domain_resource_uri})
    assert json.loads(domain_res["contents"][0]["text"])

    prompts_res = await _rpc(client, base_url, "prompts/list")
    assert any(p["name"] == prompt_name for p in prompts_res["prompts"])

    prompt = await _rpc(client, base_url, "prompts/get", {"name": prompt_name, "arguments": prompt_args})
    assert prompt["messages"]
    assert prompt["messages"][0]["content"]["text"]


def test_specs_export_and_registry_discovery() -> None:
    expected = {"github", "linear", "shopify", "zendesk", "pagerduty"}
    assert set(SPECS) == expected
    discovered = discover_mcp_specs()
    assert expected.issubset(discovered.keys())


@pytest.mark.asyncio
async def test_github_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.github.com"
    owner = "halcyonadvisory"
    repo = "halcyon-platform"
    async with make_client("github") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="github",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="https://github.com/github/github-mcp-server (GitHub Official MCP Server)",
            expected_tools=[
                "get_me",
                "list_repositories",
                "get_file_contents",
                "create_or_update_file",
                "list_branches",
                "create_branch",
                "list_commits",
                "list_issues",
                "create_issue",
                "add_issue_comment",
                "list_pull_requests",
                "create_pull_request",
                "merge_pull_request",
                "search_repositories",
                "search_issues",
                "search_code",
            ],
            domain_resource_uri="emulators://github/repositories",
            prompt_name="github_pr_review",
            prompt_args={"owner": owner, "repo": repo, "pull_number": "4"},
        )

        me = await _call_tool(client, base, "get_me")
        assert me["login"] == "arjun-mehta"

        repos = await _call_tool(client, base, "list_repositories", {"org": owner})
        assert any(r["name"] == repo for r in repos)

        readme = await _call_tool(
            client, base, "get_file_contents", {"owner": owner, "repo": repo, "path": "README.md"}
        )
        assert readme["name"] == "README.md"
        assert "decoded_content" in readme
        assert readme["sha"]

        branches = await _call_tool(client, base, "list_branches", {"owner": owner, "repo": repo})
        branch_names = {b["name"] for b in branches}
        assert {"main", "develop"}.issubset(branch_names)

        created_branch = await _call_tool(
            client,
            base,
            "create_branch",
            {"owner": owner, "repo": repo, "branch": "feat/mcp-smoke", "from_branch": "main"},
        )
        assert created_branch["ref"] == "refs/heads/feat/mcp-smoke"

        created_file = await _call_tool(
            client,
            base,
            "create_or_update_file",
            {
                "owner": owner,
                "repo": repo,
                "path": "docs/mcp_smoke.md",
                "content": "# MCP Smoke\n\nInitial version\n",
                "message": "docs: add mcp smoke file",
                "branch": "feat/mcp-smoke",
            },
        )
        file_sha = created_file["content"]["sha"]
        assert created_file["content"]["path"] == "docs/mcp_smoke.md"

        updated_file = await _call_tool(
            client,
            base,
            "create_or_update_file",
            {
                "owner": owner,
                "repo": repo,
                "path": "docs/mcp_smoke.md",
                "content": "# MCP Smoke\n\nUpdated via GitHub MCP token_check_xyz\n",
                "message": "docs: update mcp smoke file",
                "branch": "feat/mcp-smoke",
                "sha": file_sha,
            },
        )
        assert updated_file["content"]["sha"] != file_sha

        commits = await _call_tool(
            client, base, "list_commits", {"owner": owner, "repo": repo, "sha": "feat/mcp-smoke"}
        )
        assert commits[0]["commit"]["message"] == "docs: update mcp smoke file"

        issue = await _call_tool(
            client,
            base,
            "create_issue",
            {
                "owner": owner,
                "repo": repo,
                "title": "MCP GitHub Issue Roundtrip",
                "body": "Opened from GitHub MCP server.",
                "labels": ["enhancement"],
            },
        )
        issue_number = issue["number"]
        assert issue["state"] == "open"

        issues = await _call_tool(
            client, base, "list_issues", {"owner": owner, "repo": repo, "state": "open"}
        )
        assert any(i["number"] == issue_number for i in issues)

        comment = await _call_tool(
            client,
            base,
            "add_issue_comment",
            {
                "owner": owner,
                "repo": repo,
                "issue_number": issue_number,
                "body": "Triaged via GitHub MCP comment.",
            },
        )
        assert comment["body"] == "Triaged via GitHub MCP comment."

        pr = await _call_tool(
            client,
            base,
            "create_pull_request",
            {
                "owner": owner,
                "repo": repo,
                "title": "Add MCP smoke doc",
                "head": "feat/mcp-smoke",
                "base": "main",
                "body": "Merges MCP smoke test doc.",
            },
        )
        pr_number = pr["number"]
        assert pr["state"] == "open"

        pulls = await _call_tool(
            client, base, "list_pull_requests", {"owner": owner, "repo": repo, "state": "open"}
        )
        assert any(p["number"] == pr_number for p in pulls)

        merged = await _call_tool(
            client,
            base,
            "merge_pull_request",
            {
                "owner": owner,
                "repo": repo,
                "pull_number": pr_number,
                "merge_method": "squash",
            },
        )
        assert merged["merged"] is True

        merged_file = await _call_tool(
            client,
            base,
            "get_file_contents",
            {"owner": owner, "repo": repo, "path": "docs/mcp_smoke.md", "ref": "main"},
        )
        assert "token_check_xyz" in merged_file["decoded_content"]

        repo_search = await _call_tool(
            client, base, "search_repositories", {"query": f"org:{owner} language:python"}
        )
        assert repo_search["total_count"] >= 1
        assert any(item["name"] == repo for item in repo_search["items"])

        issue_search = await _call_tool(
            client,
            base,
            "search_issues",
            {"query": f"repo:{owner}/{repo} is:issue MCP GitHub Issue Roundtrip"},
        )
        assert any(item["number"] == issue_number for item in issue_search["items"])

        code_search = await _call_tool(
            client,
            base,
            "search_code",
            {"query": f"repo:{owner}/{repo} token_check_xyz"},
        )
        assert code_search["total_count"] >= 1
        assert any(item["path"] == "docs/mcp_smoke.md" for item in code_search["items"])


@pytest.mark.asyncio
async def test_linear_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.linear.app"
    async with make_client("linear") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="linear",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="https://linear.app/docs/mcp (Linear Official MCP Server)",
            expected_tools=[
                "get_viewer",
                "list_teams",
                "get_team",
                "list_issues",
                "get_issue",
                "create_issue",
                "update_issue",
                "create_comment",
                "search_issues",
            ],
            domain_resource_uri="emulators://linear/workspace",
            prompt_name="linear_sprint_triage",
            prompt_args={"team": "HAL"},
        )

        viewer = await _call_tool(client, base, "get_viewer")
        assert viewer["email"].endswith("@halcyonadvisory.example")

        teams = await _call_tool(client, base, "list_teams")
        assert len(teams["nodes"]) >= 1
        team_key = teams["nodes"][0]["key"]
        team_id = teams["nodes"][0]["id"]

        team = await _call_tool(client, base, "get_team", {"key": team_key})
        assert team["id"] == team_id

        all_issues = await _call_tool(client, base, "list_issues", {"first": 20})
        assert len(all_issues["nodes"]) >= 1

        created = await _call_tool(
            client,
            base,
            "create_issue",
            {
                "title": "MCP Linear GraphQL Roundtrip",
                "teamId": team_key,
                "description": "Created via Linear MCP server over POST /graphql.",
                "priority": 2,
            },
        )
        assert created["success"] is True
        identifier = created["issue"]["identifier"]
        assert identifier.startswith(f"{team_key}-")

        fetched = await _call_tool(client, base, "get_issue", {"id": identifier})
        assert fetched["title"] == "MCP Linear GraphQL Roundtrip"

        updated = await _call_tool(
            client,
            base,
            "update_issue",
            {
                "id": identifier,
                "priority": 1,
                "title": "MCP Linear GraphQL Roundtrip (Escalated)",
            },
        )
        assert updated["success"] is True
        assert updated["issue"]["priority"] == 1

        comment = await _call_tool(
            client,
            base,
            "create_comment",
            {"issueId": identifier, "body": "Confirmed Linear MCP GraphQL comment."},
        )
        assert comment["success"] is True
        comment_id = comment["comment"]["id"]

        refetched = await _call_tool(client, base, "get_issue", {"id": identifier})
        assert any(c["id"] == comment_id for c in refetched["comments"])

        found = await _call_tool(client, base, "search_issues", {"query": "MCP Linear GraphQL Roundtrip"})
        assert any(i["identifier"] == identifier for i in found["nodes"])


@pytest.mark.asyncio
async def test_shopify_mcp_end_to_end(make_client: Any) -> None:
    base = "https://halcyonadvisory.myshopify.com"
    async with make_client("shopify") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="shopify",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="Shopify Admin MCP Server (products, inventory, orders, fulfillments, customers)",
            expected_tools=[
                "get_shop",
                "list_locations",
                "list_products",
                "create_product",
                "list_inventory_levels",
                "adjust_inventory_level",
                "list_customers",
                "search_customers",
                "list_orders",
                "create_order",
                "fulfill_order",
                "list_draft_orders",
            ],
            domain_resource_uri="emulators://shopify/store-overview",
            prompt_name="shopify_order_fulfillment",
            prompt_args={"order_id": "51000001"},
        )

        shop_data = await _call_tool(client, base, "get_shop")
        assert shop_data["shop"]["name"] == "Halcyon Advisory Group"
        primary_location_id = shop_data["shop"]["primary_location_id"]

        locations = await _call_tool(client, base, "list_locations")
        assert any(loc["id"] == primary_location_id for loc in locations["locations"])

        seeded_products = await _call_tool(client, base, "list_products", {"limit": 10})
        assert len(seeded_products["products"]) >= 1

        created_prod = await _call_tool(
            client,
            base,
            "create_product",
            {
                "title": "MCP Advisory Hardware Bundle",
                "product_type": "Kit",
                "tags": ["mcp", "hardware"],
                "variants": [{"price": "49.50", "sku": "MCP-KIT-001", "inventory_quantity": 25}],
            },
        )
        variant = created_prod["product"]["variants"][0]
        variant_id = variant["id"]
        inv_item_id = variant["inventory_item_id"]

        levels = await _call_tool(
            client,
            base,
            "list_inventory_levels",
            {"inventory_item_ids": [inv_item_id], "location_ids": [primary_location_id]},
        )
        assert levels["inventory_levels"][0]["available"] == 25

        adjusted = await _call_tool(
            client,
            base,
            "adjust_inventory_level",
            {
                "inventory_item_id": inv_item_id,
                "location_id": primary_location_id,
                "available_adjustment": 5,
            },
        )
        assert adjusted["inventory_level"]["available"] == 30

        customers = await _call_tool(client, base, "list_customers", {"limit": 10})
        assert len(customers["customers"]) >= 1

        found_customers = await _call_tool(client, base, "search_customers", {"query": "northwind"})
        assert any(
            c["email"] == "christopher.ingram@northwindlogistics.example"
            for c in found_customers["customers"]
        )
        cust_id = found_customers["customers"][0]["id"]

        created_order = await _call_tool(
            client,
            base,
            "create_order",
            {
                "customer": {"id": cust_id},
                "location_id": primary_location_id,
                "line_items": [{"variant_id": variant_id, "quantity": 2}],
                "note": "Created via Shopify MCP",
            },
        )
        order = created_order["order"]
        order_id = order["id"]
        assert order["total_price"] == "99.00"

        post_order_levels = await _call_tool(
            client,
            base,
            "list_inventory_levels",
            {"inventory_item_ids": [inv_item_id], "location_ids": [primary_location_id]},
        )
        assert post_order_levels["inventory_levels"][0]["available"] == 28

        fulfillment = await _call_tool(
            client,
            base,
            "fulfill_order",
            {
                "order_id": order_id,
                "location_id": primary_location_id,
                "tracking_company": "DHL",
                "tracking_number": "DHL-MCP-999",
            },
        )
        assert fulfillment["fulfillment"]["status"] == "success"
        assert fulfillment["fulfillment"]["tracking_number"] == "DHL-MCP-999"

        listed_orders = await _call_tool(client, base, "list_orders", {"ids": [order_id], "status": "any"})
        assert listed_orders["orders"][0]["fulfillment_status"] == "fulfilled"

        drafts = await _call_tool(client, base, "list_draft_orders")
        assert len(drafts["draft_orders"]) >= 2


@pytest.mark.asyncio
async def test_zendesk_mcp_end_to_end(make_client: Any) -> None:
    base = "https://halcyon.zendesk.com"
    async with make_client("zendesk") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="zendesk",
            expected_matches_official=False,
            expected_status="custom-full",
            expected_reference=None,
            expected_tools=[
                "list_organizations",
                "get_organization",
                "list_users",
                "get_user",
                "list_tickets",
                "get_ticket",
                "create_ticket",
                "update_ticket",
                "list_ticket_comments",
                "get_request",
                "list_request_comments",
                "export_tickets_incremental",
            ],
            domain_resource_uri="emulators://zendesk/queue-overview",
            prompt_name="zendesk_ticket_triage",
            prompt_args={"ticket_id": "1"},
        )

        orgs = await _call_tool(client, base, "list_organizations", {"page_size": 10})
        assert len(orgs["organizations"]) >= 1
        org = await _call_tool(
            client, base, "get_organization", {"organization_id": orgs["organizations"][0]["id"]}
        )
        assert org["organization"]["id"] == orgs["organizations"][0]["id"]

        users = await _call_tool(client, base, "list_users", {"page_size": 10})
        assert len(users["users"]) >= 1
        user = await _call_tool(client, base, "get_user", {"user_id": users["users"][0]["id"]})
        assert user["user"]["id"] == users["users"][0]["id"]

        seeded_tickets = await _call_tool(client, base, "list_tickets", {"page_size": 20})
        assert len(seeded_tickets["tickets"]) >= 5

        created = await _call_tool(
            client,
            base,
            "create_ticket",
            {
                "subject": "MCP Zendesk Support Escalation",
                "comment": "Customer observed 502 error during nightly export.",
                "priority": "high",
                "tags": ["mcp-test"],
            },
        )
        ticket_id = created["ticket"]["id"]
        assert created["ticket"]["priority"] == "high"

        fetched = await _call_tool(client, base, "get_ticket", {"ticket_id": ticket_id})
        assert fetched["ticket"]["subject"] == "MCP Zendesk Support Escalation"

        updated = await _call_tool(
            client,
            base,
            "update_ticket",
            {
                "ticket_id": ticket_id,
                "status": "open",
                "priority": "urgent",
                "tags": ["mcp-test", "tier2"],
                "comment": "Internal triage note added via Zendesk MCP.",
                "public": False,
            },
        )
        assert updated["ticket"]["priority"] == "urgent"
        assert "tier2" in updated["ticket"]["tags"]

        comments = await _call_tool(client, base, "list_ticket_comments", {"ticket_id": ticket_id})
        assert len(comments["comments"]) == 2
        assert any(c["public"] is False and "Internal triage note" in c["body"] for c in comments["comments"])

        req_view = await _call_tool(client, base, "get_request", {"request_id": ticket_id})
        assert req_view["request"]["id"] == ticket_id

        req_comments = await _call_tool(client, base, "list_request_comments", {"request_id": ticket_id})
        assert len(req_comments["comments"]) == 1
        assert all(c["public"] is True for c in req_comments["comments"])

        exported = await _call_tool(
            client, base, "export_tickets_incremental", {"start_time": 0, "per_page": 50}
        )
        assert any(t["id"] == ticket_id for t in exported["tickets"])


@pytest.mark.asyncio
async def test_pagerduty_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.pagerduty.com"
    async with make_client("pagerduty") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="pagerduty",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="https://github.com/PagerDuty/pagerduty-mcp-server (PagerDuty Official MCP Server)",
            expected_tools=[
                "list_services",
                "list_users",
                "list_teams",
                "list_escalation_policies",
                "list_schedules",
                "list_oncalls",
                "list_incidents",
                "get_incident",
                "create_incident",
                "manage_incidents",
                "create_incident_note",
                "enqueue_event",
            ],
            domain_resource_uri="emulators://pagerduty/oncall-status",
            prompt_name="pagerduty_incident_response",
            prompt_args={"incident_id": "Q0000000000001"},
        )

        services = await _call_tool(client, base, "list_services", {"total": True})
        assert services["total"] == 5
        core_svc = next(s for s in services["services"] if s["name"] == "Halcyon Core API")
        routing_key = core_svc["integrations"][0]["integration_key"]
        assert routing_key == "rk_halcyon_platform"

        users = await _call_tool(client, base, "list_users", {"query": "arjun"})
        assert any(u["email"] == "arjun.mehta@halcyonadvisory.example" for u in users["users"])

        teams = await _call_tool(client, base, "list_teams")
        assert len(teams["teams"]) >= 1

        policies = await _call_tool(client, base, "list_escalation_policies")
        assert len(policies["escalation_policies"]) == 4

        schedules = await _call_tool(client, base, "list_schedules")
        assert len(schedules["schedules"]) == 4

        oncalls = await _call_tool(client, base, "list_oncalls")
        assert len(oncalls["oncalls"]) >= 1

        open_incidents = await _call_tool(
            client, base, "list_incidents", {"statuses": ["triggered", "acknowledged"]}
        )
        assert len(open_incidents["incidents"]) >= 1

        created = await _call_tool(
            client,
            base,
            "create_incident",
            {
                "title": "MCP PagerDuty Synthetic Degradation",
                "service_id": core_svc["id"],
                "urgency": "high",
                "details": "Elevated 5xx error rate detected by MCP verification.",
                "from_email": "arjun.mehta@halcyonadvisory.example",
            },
        )
        inc_id = created["incident"]["id"]
        assert created["incident"]["status"] == "triggered"

        fetched = await _call_tool(client, base, "get_incident", {"incident_id": inc_id})
        assert fetched["incident"]["title"] == "MCP PagerDuty Synthetic Degradation"

        note = await _call_tool(
            client,
            base,
            "create_incident_note",
            {
                "incident_id": inc_id,
                "content": "Mitigation started via PagerDuty MCP.",
                "from_email": "arjun.mehta@halcyonadvisory.example",
            },
        )
        assert note["note"]["content"] == "Mitigation started via PagerDuty MCP."
        second = await _call_tool(
            client,
            base,
            "add_note_to_incident",
            {
                "incident_id": inc_id,
                "content": "Investigating",
                "from_email": "arjun.mehta@halcyonadvisory.example",
            },
        )
        assert second["note"]["content"] == "Investigating"
        filtered = await _call_tool(
            client, base, "list_incidents", {"query_model": {"statuses": ["triggered"]}}
        )
        assert all(i["status"] == "triggered" for i in filtered["incidents"])

        acked = await _call_tool(
            client,
            base,
            "manage_incidents",
            {
                "incidents": [{"id": inc_id, "status": "acknowledged"}],
                "from_email": "arjun.mehta@halcyonadvisory.example",
            },
        )
        assert acked["incidents"][0]["status"] == "acknowledged"

        resolved = await _call_tool(
            client,
            base,
            "manage_incidents",
            {
                "incidents": [{"id": inc_id, "status": "resolved", "resolution": "Traffic drained"}],
                "from_email": "arjun.mehta@halcyonadvisory.example",
            },
        )
        assert resolved["incidents"][0]["status"] == "resolved"

        # Events API v2 on events.pagerduty.com: trigger -> verify incident -> resolve
        dedup_key = "mcp-events-v2-dedup-001"
        triggered_ev = await _call_tool(
            client,
            base,
            "enqueue_event",
            {
                "routing_key": routing_key,
                "event_action": "trigger",
                "dedup_key": dedup_key,
                "summary": "MCP Events API v2 Outage",
                "source": "mcp-synthetic-monitor",
                "severity": "critical",
                "custom_details": {"region": "us-east-1"},
            },
        )
        assert triggered_ev["status"] == "success"
        assert triggered_ev["dedup_key"] == dedup_key

        by_key = await _call_tool(client, base, "list_incidents", {"incident_key": dedup_key})
        assert len(by_key["incidents"]) == 1
        ev_inc_id = by_key["incidents"][0]["id"]
        assert by_key["incidents"][0]["status"] == "triggered"

        resolved_ev = await _call_tool(
            client,
            base,
            "enqueue_event",
            {
                "routing_key": routing_key,
                "event_action": "resolve",
                "dedup_key": dedup_key,
            },
        )
        assert resolved_ev["status"] == "success"

        after_resolve = await _call_tool(client, base, "get_incident", {"incident_id": ev_inc_id})
        assert after_resolve["incident"]["status"] == "resolved"
