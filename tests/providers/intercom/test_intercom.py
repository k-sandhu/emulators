"""Comprehensive contract tests for the Intercom REST API v2.11 emulator and MCP server."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.providers.intercom.common import (
    DEFAULT_TOKEN,
    TEAM_CLIENT_SUPPORT,
    TEAM_TECH_ESCALATIONS,
    TEAM_VIP_EXECUTIVE,
)
from emulators.testing.helpers import bearer, mint

API_BASE = "https://api.intercom.io"
APP_BASE = "https://app.intercom.com"
DEFAULT_HEADERS = {
    "Authorization": f"Bearer {DEFAULT_TOKEN}",
    "Intercom-Version": "2.11",
    "Accept": "application/json",
}


async def _mcp_rpc(
    client: httpx.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
    req_id: int = 1,
) -> dict[str, Any]:
    resp = await client.post(
        f"{API_BASE}/_emulator/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
    )
    assert resp.status_code == 200
    return resp.json()


@pytest.mark.anyio
async def test_auth_bearer_oauth_and_error_envelope(make_client: Any) -> None:
    async with make_client("intercom") as client:
        # Missing token -> Intercom error.list 401
        unauth = await client.get(f"{API_BASE}/me")
        assert unauth.status_code == 401
        err_body = unauth.json()
        assert err_body["type"] == "error.list"
        assert err_body["request_id"]
        assert err_body["errors"][0]["code"] == "unauthorized"
        assert unauth.headers["intercom-version"] == "2.11"

        # Invalid token -> 401
        bad = await client.get(f"{API_BASE}/me", headers=bearer("invalid-token"))
        assert bad.status_code == 401
        assert bad.json()["type"] == "error.list"

        # Default workspace Bearer token -> Arjun Mehta (p035, full admin)
        me = await client.get(f"{API_BASE}/me", headers=DEFAULT_HEADERS)
        assert me.status_code == 200
        me_data = me.json()
        assert me_data["type"] == "admin"
        assert me_data["email"] == "arjun.mehta@halcyonadvisory.example"
        assert me_data["is_admin"] is True
        assert me_data["has_inbox_seat"] is True
        assert me_data["app"]["name"] == "Halcyon Advisory Group"

        # Account picker HTML without login_hint on app.intercom.com
        picker = await client.get(
            f"{APP_BASE}/oauth",
            params={"client_id": "test-app", "redirect_uri": "https://app.example/cb"},
        )
        assert picker.status_code == 200
        assert "Sign in to Intercom" in picker.text

        # OAuth 2.0 authorize with login_hint -> 302 with code & state
        authz = await client.get(
            f"{APP_BASE}/oauth",
            params={
                "client_id": "intercom-local-client",
                "redirect_uri": "https://app.example/callback",
                "state": "xyz-123",
                "login_hint": "maya.chen@halcyonadvisory.example",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlsplit(authz.headers["location"]).query)
        assert qs["state"] == ["xyz-123"]
        code = qs["code"][0]

        # Exchange code at POST api.intercom.io/auth/eagle/token (form-encoded)
        tok_resp = await client.post(
            f"{API_BASE}/auth/eagle/token",
            data={
                "code": code,
                "client_id": "intercom-local-client",
                "client_secret": "intercom-local-secret",
                "redirect_uri": "https://app.example/callback",
            },
        )
        assert tok_resp.status_code == 200
        tok_data = tok_resp.json()
        assert tok_data["type"] == "token"
        assert tok_data["token"] == tok_data["access_token"]

        # Verify delegated OAuth token resolves to Maya Chen (p018)
        maya_me = await client.get(f"{API_BASE}/me", headers=bearer(tok_data["access_token"]))
        assert maya_me.status_code == 200
        assert maya_me.json()["email"] == "maya.chen@halcyonadvisory.example"
        assert maya_me.json()["is_admin"] is False
        assert maya_me.json()["team_ids"] == [int(TEAM_CLIENT_SUPPORT)]


@pytest.mark.anyio
async def test_admins_teams_and_team_inbox_acl_scoping(make_client: Any) -> None:
    async with make_client("intercom") as client:
        admins_resp = await client.get(f"{API_BASE}/admins", headers=DEFAULT_HEADERS)
        assert admins_resp.status_code == 200
        admins = admins_resp.json()
        assert admins["type"] == "admin.list"
        assert len(admins["admins"]) == 45

        single_admin = await client.get(
            f"{API_BASE}/admins/{admins['admins'][0]['id']}", headers=DEFAULT_HEADERS
        )
        assert single_admin.status_code == 200
        assert single_admin.json()["type"] == "admin"

        teams_resp = await client.get(f"{API_BASE}/teams", headers=DEFAULT_HEADERS)
        assert teams_resp.status_code == 200
        teams = teams_resp.json()["teams"]
        team_names = {t["id"]: t["name"] for t in teams}
        assert team_names == {
            TEAM_CLIENT_SUPPORT: "Client Support",
            TEAM_TECH_ESCALATIONS: "Technical Escalations",
            TEAM_VIP_EXECUTIVE: "VIP Executive Desk",
        }
        vip_team = await client.get(f"{API_BASE}/teams/{TEAM_VIP_EXECUTIVE}", headers=DEFAULT_HEADERS)
        assert vip_team.status_code == 200
        assert vip_team.json()["name"] == "VIP Executive Desk"

        # Workspace admin sees ALL 18 seeded conversations and ALL 10 seeded tickets
        all_convs = (
            await client.get(f"{API_BASE}/conversations?per_page=50", headers=DEFAULT_HEADERS)
        ).json()
        assert all_convs["type"] == "conversation.list"
        assert all_convs["total_count"] == 18

        all_tickets = (await client.get(f"{API_BASE}/tickets?per_page=50", headers=DEFAULT_HEADERS)).json()
        assert all_tickets["type"] == "ticket.list"
        assert all_tickets["total_count"] == 10

        # Delegated team-scoped admin p018 (Maya Chen, Client Support only)
        maya_tok = await mint(client, API_BASE, user="p018")
        maya_headers = bearer(maya_tok)

        # Sees only Client Support (8) + unassigned (3) = 11 conversations
        maya_convs = (await client.get(f"{API_BASE}/conversations?per_page=50", headers=maya_headers)).json()
        assert maya_convs["total_count"] == 11
        seen_teams = {c["team_assignee_id"] for c in maya_convs["conversations"]}
        assert seen_teams == {int(TEAM_CLIENT_SUPPORT), None}

        # Direct access to Client Support & unassigned conversations succeeds
        ok_support = await client.get(f"{API_BASE}/conversations/100001", headers=maya_headers)
        assert ok_support.status_code == 200
        ok_unassigned = await client.get(f"{API_BASE}/conversations/100009", headers=maya_headers)
        assert ok_unassigned.status_code == 200

        # Direct access and reply on VIP Executive Desk & Tech Escalations -> 403 error.list
        for restricted_id in ("100016", "100012"):
            denied = await client.get(f"{API_BASE}/conversations/{restricted_id}", headers=maya_headers)
            assert denied.status_code == 403
            assert denied.json()["type"] == "error.list"
            assert denied.json()["errors"][0]["code"] == "forbidden"

            denied_reply = await client.post(
                f"{API_BASE}/conversations/{restricted_id}/reply",
                headers=maya_headers,
                json={"message_type": "comment", "type": "admin", "body": "Trying to access"},
            )
            assert denied_reply.status_code == 403

        # Search also respects team ACL scoping
        vip_search = await client.post(
            f"{API_BASE}/conversations/search",
            headers=maya_headers,
            json={"query": {"field": "team_assignee_id", "operator": "=", "value": TEAM_VIP_EXECUTIVE}},
        )
        assert vip_search.status_code == 200
        assert vip_search.json()["total_count"] == 0

        # Tickets ACL scoping: Maya sees Client Support (5) + unassigned (2) = 7 tickets
        maya_tickets = (await client.get(f"{API_BASE}/tickets?per_page=50", headers=maya_headers)).json()
        assert maya_tickets["total_count"] == 7
        assert all(t["team_assignee_id"] in (TEAM_CLIENT_SUPPORT, None) for t in maya_tickets["tickets"])
        # Restricted VIP ticket 900009 -> 403 for Maya, 200 for full admin
        assert (await client.get(f"{API_BASE}/tickets/900009", headers=maya_headers)).status_code == 403
        assert (await client.get(f"{API_BASE}/tickets/900009", headers=DEFAULT_HEADERS)).status_code == 200


@pytest.mark.anyio
async def test_contacts_crud_search_and_pagination(make_client: Any) -> None:
    async with make_client("intercom") as client:
        # Cursor pagination over contacts
        page1 = (await client.get(f"{API_BASE}/contacts?per_page=5", headers=DEFAULT_HEADERS)).json()
        assert page1["type"] == "list"
        assert len(page1["data"]) == 5
        assert page1["total_count"] >= 86
        assert page1["pages"]["page"] == 1
        assert page1["pages"]["per_page"] == 5
        cursor = page1["pages"]["next"]["starting_after"]
        assert cursor

        page2 = (
            await client.get(
                f"{API_BASE}/contacts?per_page=5&starting_after={cursor}", headers=DEFAULT_HEADERS
            )
        ).json()
        assert page2["pages"]["page"] == 2
        assert len(page2["data"]) == 5
        assert {c["id"] for c in page1["data"]}.isdisjoint({c["id"] for c in page2["data"]})

        # Create contact
        created = await client.post(
            f"{API_BASE}/contacts",
            headers=DEFAULT_HEADERS,
            json={
                "role": "user",
                "external_id": "ext-intercom-99",
                "email": "claire.client@northwind.example",
                "name": "Claire Client",
                "custom_attributes": {"tier": "enterprise"},
            },
        )
        assert created.status_code == 200
        cid = created.json()["id"]
        assert created.json()["custom_attributes"]["tier"] == "enterprise"

        # Update contact
        updated = await client.put(
            f"{API_BASE}/contacts/{cid}",
            headers=DEFAULT_HEADERS,
            json={"name": "Claire Client Updated", "custom_attributes": {"region": "CA"}},
        )
        assert updated.status_code == 200
        assert updated.json()["name"] == "Claire Client Updated"
        assert updated.json()["custom_attributes"] == {"tier": "enterprise", "region": "CA"}

        # Search contacts
        found = await client.post(
            f"{API_BASE}/contacts/search",
            headers=DEFAULT_HEADERS,
            json={
                "query": {
                    "operator": "AND",
                    "value": [
                        {"field": "email", "operator": "=", "value": "claire.client@northwind.example"},
                        {"field": "role", "operator": "=", "value": "user"},
                    ],
                }
            },
        )
        assert found.status_code == 200
        assert found.json()["total_count"] == 1
        assert found.json()["data"][0]["id"] == cid


@pytest.mark.anyio
async def test_conversations_lifecycle_replies_notes_and_incremental_search(make_client: Any) -> None:
    async with make_client("intercom") as client:
        # Inspect seeded conversation detail + plaintext mode
        detail = (await client.get(f"{API_BASE}/conversations/100001", headers=DEFAULT_HEADERS)).json()
        parts = detail["conversation_parts"]["conversation_parts"]
        assert len(parts) >= 2
        assert any(p["part_type"] == "note" for p in parts)
        assert "<p>" in detail["source"]["body"]

        plain = (
            await client.get(f"{API_BASE}/conversations/100001?display_as=plaintext", headers=DEFAULT_HEADERS)
        ).json()
        assert "<p>" not in plain["source"]["body"]

        # Record watermark of max seeded updated_at
        all_convs = (
            await client.get(f"{API_BASE}/conversations?per_page=50", headers=DEFAULT_HEADERS)
        ).json()
        watermark = max(c["updated_at"] for c in all_convs["conversations"])

        # Compound AND/OR search with updated_at <, >=, state, team_assignee_id
        compound = await client.post(
            f"{API_BASE}/conversations/search",
            headers=DEFAULT_HEADERS,
            json={
                "query": {
                    "operator": "AND",
                    "value": [
                        {"field": "state", "operator": "=", "value": "open"},
                        {
                            "operator": "OR",
                            "value": [
                                {
                                    "field": "team_assignee_id",
                                    "operator": "=",
                                    "value": TEAM_CLIENT_SUPPORT,
                                },
                                {
                                    "field": "team_assignee_id",
                                    "operator": "=",
                                    "value": TEAM_VIP_EXECUTIVE,
                                },
                            ],
                        },
                        {"field": "updated_at", "operator": "<=", "value": watermark},
                    ],
                },
                "pagination": {"per_page": 3},
            },
        )
        assert compound.status_code == 200
        comp_data = compound.json()
        assert comp_data["total_count"] == 7  # 5 open Client Support + 2 open VIP
        assert len(comp_data["conversations"]) == 3
        assert comp_data["pages"]["next"]["starting_after"]

        # Reply with comment and internal note -> monotonically bumps updated_at
        replied = await client.post(
            f"{API_BASE}/conversations/100001/reply",
            headers=DEFAULT_HEADERS,
            json={
                "message_type": "comment",
                "type": "admin",
                "body": "We confirmed the trial balance upload succeeded.",
            },
        )
        assert replied.status_code == 200
        after_comment_ts = replied.json()["updated_at"]
        assert after_comment_ts > watermark

        noted = await client.post(
            f"{API_BASE}/conversations/100001/reply",
            headers=DEFAULT_HEADERS,
            json={
                "message_type": "note",
                "type": "admin",
                "body": "Internal follow-up: verify audit team received notification.",
            },
        )
        assert noted.status_code == 200
        assert noted.json()["updated_at"] > after_comment_ts
        last_part = noted.json()["conversation_parts"]["conversation_parts"][-1]
        assert last_part["part_type"] == "note"

        # Incremental sync query: updated_at > watermark returns only modified conversation
        inc = await client.post(
            f"{API_BASE}/conversations/search",
            headers=DEFAULT_HEADERS,
            json={"query": {"field": "updated_at", "operator": ">", "value": watermark}},
        )
        assert inc.status_code == 200
        assert [c["id"] for c in inc.json()["conversations"]] == ["100001"]

        # Create a brand new conversation
        first_contact = (await client.get(f"{API_BASE}/contacts?per_page=1", headers=DEFAULT_HEADERS)).json()[
            "data"
        ][0]
        created = await client.post(
            f"{API_BASE}/conversations",
            headers=DEFAULT_HEADERS,
            json={
                "from": {"type": "user", "id": first_contact["id"]},
                "subject": "New FY2027 engagement question",
                "body": "Could we schedule a scoping call next week?",
                "team_assignee_id": int(TEAM_CLIENT_SUPPORT),
            },
        )
        assert created.status_code == 200
        new_id = created.json()["id"]
        assert created.json()["conversation_id"] == new_id
        assert (
            await client.get(f"{API_BASE}/conversations/{new_id}", headers=DEFAULT_HEADERS)
        ).status_code == 200


@pytest.mark.anyio
async def test_help_center_collections_and_articles(make_client: Any) -> None:
    async with make_client("intercom") as client:
        colls = (await client.get(f"{API_BASE}/help_center/collections", headers=DEFAULT_HEADERS)).json()
        assert colls["total_count"] == 4
        first_col_id = colls["data"][0]["id"]
        one_col = await client.get(
            f"{API_BASE}/help_center/collections/{first_col_id}", headers=DEFAULT_HEADERS
        )
        assert one_col.status_code == 200
        assert one_col.json()["name"] == "Client Onboarding & Portal"

        # Create a collection
        new_col = await client.post(
            f"{API_BASE}/help_center/collections",
            headers=DEFAULT_HEADERS,
            json={"name": "API Integrations", "description": "Developer guides"},
        )
        assert new_col.status_code == 200
        new_col_id = new_col.json()["id"]

        # 12 seeded articles
        arts = (await client.get(f"{API_BASE}/articles", headers=DEFAULT_HEADERS)).json()
        assert arts["total_count"] == 12

        # Search published vs draft articles
        search_pub = (
            await client.get(
                f"{API_BASE}/articles/search?phrase=SSO&state=published", headers=DEFAULT_HEADERS
            )
        ).json()
        assert search_pub["total_count"] == 1
        assert "Single Sign-On" in search_pub["data"]["articles"][0]["title"]

        search_draft = (
            await client.get(f"{API_BASE}/articles/search?state=draft", headers=DEFAULT_HEADERS)
        ).json()
        assert search_draft["total_count"] == 1

        # Create, update, get, delete article
        created = await client.post(
            f"{API_BASE}/articles",
            headers=DEFAULT_HEADERS,
            json={
                "title": "Webhook Signature Verification",
                "description": "Verifying X-Hub-Signature headers",
                "body": "<p>Compute HMAC-SHA1 over raw request body bytes.</p>",
                "state": "published",
                "parent_id": int(new_col_id),
            },
        )
        assert created.status_code == 200
        art_id = created.json()["id"]

        updated = await client.put(
            f"{API_BASE}/articles/{art_id}",
            headers=DEFAULT_HEADERS,
            json={"title": "Webhook Signature Verification v2.11"},
        )
        assert updated.status_code == 200
        assert updated.json()["title"] == "Webhook Signature Verification v2.11"

        deleted = await client.delete(f"{API_BASE}/articles/{art_id}", headers=DEFAULT_HEADERS)
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert (await client.get(f"{API_BASE}/articles/{art_id}", headers=DEFAULT_HEADERS)).status_code == 404


@pytest.mark.anyio
async def test_tickets_crud_and_incremental_search(make_client: Any) -> None:
    async with make_client("intercom") as client:
        all_t = (await client.get(f"{API_BASE}/tickets?per_page=50", headers=DEFAULT_HEADERS)).json()
        assert all_t["total_count"] == 10
        watermark = max(t["updated_at"] for t in all_t["tickets"])

        first_contact = (await client.get(f"{API_BASE}/contacts?per_page=1", headers=DEFAULT_HEADERS)).json()[
            "data"
        ][0]
        created = await client.post(
            f"{API_BASE}/tickets",
            headers=DEFAULT_HEADERS,
            json={
                "ticket_type_id": "1",
                "contacts": [{"id": first_contact["id"]}],
                "ticket_attributes": {
                    "_default_title_": "Quarterly tax extension request",
                    "_default_description_": "Client requested Form 7004 filing extension.",
                },
                "assignment": {"team_id": TEAM_CLIENT_SUPPORT},
            },
        )
        assert created.status_code == 200
        tid = created.json()["id"]

        updated = await client.put(
            f"{API_BASE}/tickets/{tid}",
            headers=DEFAULT_HEADERS,
            json={"state": "resolved", "ticket_attributes": {"resolution": "Extension filed"}},
        )
        assert updated.status_code == 200
        assert updated.json()["open"] is False
        assert updated.json()["ticket_state"]["category"] == "resolved"
        assert updated.json()["updated_at"] > watermark

        # Incremental updated_at search
        inc = await client.post(
            f"{API_BASE}/tickets/search",
            headers=DEFAULT_HEADERS,
            json={
                "query": {
                    "operator": "AND",
                    "value": [
                        {"field": "updated_at", "operator": ">", "value": watermark},
                        {"field": "open", "operator": "=", "value": False},
                    ],
                }
            },
        )
        assert inc.status_code == 200
        assert [t["id"] for t in inc.json()["tickets"]] == [tid]


@pytest.mark.anyio
async def test_signed_webhooks_faults_and_reset(make_client: Any) -> None:
    received: list[tuple[dict[str, str], bytes]] = []

    def sink(request: httpx.Request) -> httpx.Response:
        received.append((dict(request.headers), request.content))
        return httpx.Response(200, json={"ok": True})

    async with make_client("intercom") as client:
        client.hub.webhook_transport = httpx.MockTransport(sink)
        secret = "whsec_intercom_hmac_test"

        sub = await client.post(
            f"{API_BASE}/_intercom/webhooks",
            headers=DEFAULT_HEADERS,
            json={
                "url": "https://hooks.consumer.example/intercom",
                "topics": ["conversation.admin.replied", "conversation.user.created"],
                "secret": secret,
            },
        )
        assert sub.status_code == 201
        sub_id = sub.json()["id"]

        subs = (await client.get(f"{API_BASE}/_intercom/webhooks", headers=DEFAULT_HEADERS)).json()
        assert subs["total_count"] == 1

        # Trigger reply webhook + inbound_conversation action webhook
        await client.post(
            f"{API_BASE}/conversations/100001/reply",
            headers=DEFAULT_HEADERS,
            json={"message_type": "comment", "type": "admin", "body": "Webhook test reply"},
        )
        await client.post(
            f"{API_BASE}/_emulator/actions/inbound_conversation",
            json={"subject": "Action test", "body": "Simulated customer message"},
        )
        assert len(received) == 2

        for headers, body_bytes in received:
            expected_sha1 = "sha1=" + hmac.new(secret.encode(), body_bytes, hashlib.sha1).hexdigest()
            expected_sha256 = "sha256=" + hmac.new(secret.encode(), body_bytes, hashlib.sha256).hexdigest()
            assert headers["x-hub-signature"] == expected_sha1
            assert headers["x-hub-signature-256"] == expected_sha256
            payload = json.loads(body_bytes.decode())
            assert payload["type"] == "notification_event"

        # Delete webhook
        del_sub = await client.delete(f"{API_BASE}/_intercom/webhooks/{sub_id}", headers=DEFAULT_HEADERS)
        assert del_sub.status_code == 200

        # Fault injection returns Intercom error.list envelope
        await client.post(
            f"{API_BASE}/_emulator/faults",
            json={"path": "/me", "status": 429, "times": 1},
        )
        faulted = await client.get(f"{API_BASE}/me", headers=DEFAULT_HEADERS)
        assert faulted.status_code == 429
        assert faulted.json()["type"] == "error.list"
        assert faulted.json()["errors"][0]["code"] == "rate_limit_exceeded"

        # Reset restores seeded state cleanly
        reset_resp = await client.post(f"{API_BASE}/_emulator/reset")
        assert reset_resp.status_code == 200
        convs_after = (
            await client.get(f"{API_BASE}/conversations?per_page=50", headers=DEFAULT_HEADERS)
        ).json()
        assert convs_after["total_count"] == 18


@pytest.mark.anyio
async def test_intercom_mcp_server_tools_resources_prompts_and_acl(make_client: Any) -> None:
    async with make_client("intercom") as client:
        info = (await client.get(f"{API_BASE}/_emulator/mcp")).json()
        assert info["available"] is True
        assert info["provider"] == "intercom"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert info["officialReference"] is None
        assert info["toolCount"] == 10
        assert info["resourceCount"] == 1
        assert info["promptCount"] == 1

        init = await _mcp_rpc(client, "initialize")
        assert init["result"]["serverInfo"]["provider"] == "intercom"

        tools_list = await _mcp_rpc(client, "tools/list")
        tool_names = [t["name"] for t in tools_list["result"]["tools"]]
        assert tool_names == [
            "get_me",
            "list_admins",
            "list_teams",
            "list_contacts",
            "list_conversations",
            "get_conversation",
            "search_conversations",
            "reply_conversation",
            "list_articles",
            "list_tickets",
        ]

        # Exercise all 10 tools
        def _parse_tool(resp: dict[str, Any]) -> Any:
            assert resp["result"]["isError"] is False
            return json.loads(resp["result"]["content"][0]["text"])

        me_res = _parse_tool(await _mcp_rpc(client, "tools/call", {"name": "get_me", "arguments": {}}))
        assert me_res["email"] == "arjun.mehta@halcyonadvisory.example"

        admins_res = _parse_tool(
            await _mcp_rpc(client, "tools/call", {"name": "list_admins", "arguments": {}})
        )
        assert len(admins_res["admins"]) == 45

        teams_res = _parse_tool(await _mcp_rpc(client, "tools/call", {"name": "list_teams", "arguments": {}}))
        assert len(teams_res["teams"]) == 3

        contacts_res = _parse_tool(
            await _mcp_rpc(client, "tools/call", {"name": "list_contacts", "arguments": {"per_page": 5}})
        )
        assert len(contacts_res["data"]) == 5

        convs_res = _parse_tool(
            await _mcp_rpc(
                client, "tools/call", {"name": "list_conversations", "arguments": {"per_page": 25}}
            )
        )
        assert convs_res["total_count"] == 18

        conv_res = _parse_tool(
            await _mcp_rpc(
                client,
                "tools/call",
                {
                    "name": "get_conversation",
                    "arguments": {"conversation_id": "100001", "display_as": "plaintext"},
                },
            )
        )
        assert conv_res["id"] == "100001"
        assert "<p>" not in conv_res["source"]["body"]

        search_res = _parse_tool(
            await _mcp_rpc(
                client,
                "tools/call",
                {
                    "name": "search_conversations",
                    "arguments": {"state": "open", "team_assignee_id": TEAM_CLIENT_SUPPORT},
                },
            )
        )
        assert search_res["total_count"] == 5

        reply_res = _parse_tool(
            await _mcp_rpc(
                client,
                "tools/call",
                {
                    "name": "reply_conversation",
                    "arguments": {
                        "conversation_id": "100001",
                        "message_type": "note",
                        "body": "MCP triage note added.",
                    },
                },
            )
        )
        assert reply_res["conversation_parts"]["conversation_parts"][-1]["part_type"] == "note"

        articles_res = _parse_tool(
            await _mcp_rpc(client, "tools/call", {"name": "list_articles", "arguments": {"phrase": "Audit"}})
        )
        assert articles_res["total_count"] >= 1

        tickets_res = _parse_tool(
            await _mcp_rpc(client, "tools/call", {"name": "list_tickets", "arguments": {"per_page": 20}})
        )
        assert tickets_res["total_count"] == 10

        # Resource read
        resources = await _mcp_rpc(client, "resources/list")
        uris = [r["uri"] for r in resources["result"]["resources"]]
        assert "emulators://intercom/inbox-summary" in uris
        summary = await _mcp_rpc(client, "resources/read", {"uri": "emulators://intercom/inbox-summary"})
        summary_data = json.loads(summary["result"]["contents"][0]["text"])
        assert summary_data["team_count"] == 3
        assert summary_data["visible_conversations"] == 18

        # Prompt get
        prompts = await _mcp_rpc(client, "prompts/list")
        assert [p["name"] for p in prompts["result"]["prompts"]] == ["intercom_conversation_triage"]
        prompt_out = await _mcp_rpc(
            client,
            "prompts/get",
            {"name": "intercom_conversation_triage", "arguments": {"conversation_id": "100001"}},
        )
        assert "100001" in prompt_out["result"]["messages"][0]["content"]["text"]

        # Delegated user via X-Emulator-User enforces team ACL through MCP too
        maya_convs = _parse_tool(
            await _mcp_rpc(
                client,
                "tools/call",
                {"name": "list_conversations", "arguments": {"per_page": 50}},
                headers={"X-Emulator-User": "p018"},
            )
        )
        assert maya_convs["total_count"] == 11

        denied_vip = await _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_conversation", "arguments": {"conversation_id": "100016"}},
            headers={"X-Emulator-User": "p018"},
        )
        assert denied_vip["result"]["isError"] is True
        assert "403" in denied_vip["result"]["content"][0]["text"]


def test_seed_is_fast_and_deterministic() -> None:
    t0 = time.perf_counter()
    hub_a = EmulatorHub(providers=["intercom"], anchor="2026-10-16")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.3

    hub_b = EmulatorHub(providers=["intercom"], anchor="2026-10-16")
    ids_a = [c["id"] for c in hub_a.context("intercom").store.collection("conversations").values()]
    ids_b = [c["id"] for c in hub_b.context("intercom").store.collection("conversations").values()]
    assert ids_a == ids_b
    assert len(ids_a) == 18
