"""End-to-end tests for all 10 Productivity, Collaboration & Messaging MCP servers."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from emulators.core.clock import isoformat_z
from emulators.mcp.protocol import PROTOCOL_VERSION
from emulators.mcp.servers.productivity_collab import SPECS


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
    assert compat_data["officialStatus"] == expected_status

    domain_res = await _rpc(client, base_url, "resources/read", {"uri": domain_resource_uri})
    assert json.loads(domain_res["contents"][0]["text"])

    prompts_res = await _rpc(client, base_url, "prompts/list")
    assert any(p["name"] == prompt_name for p in prompts_res["prompts"])

    prompt = await _rpc(client, base_url, "prompts/get", {"name": prompt_name, "arguments": prompt_args})
    assert prompt["messages"]
    assert prompt["messages"][0]["content"]["text"]


def test_specs_export_contains_all_ten_providers() -> None:
    expected = {
        "slack",
        "notion",
        "atlassian",
        "asana",
        "twilio",
        "trello",
        "airtable",
        "zoom",
        "webex",
        "meta",
    }
    assert set(SPECS) == expected


@pytest.mark.asyncio
async def test_slack_mcp_end_to_end(make_client: Any) -> None:
    base = "https://slack.com"
    async with make_client("slack") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="slack",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="https://docs.slack.dev/ai/slack-mcp-server/ (Slack MCP)",
            expected_tools=[
                "slack_list_channels",
                "slack_post_message",
                "slack_reply_to_thread",
                "slack_add_reaction",
                "slack_get_channel_history",
                "slack_get_thread_replies",
                "slack_get_users",
                "slack_get_user_profile",
                "slack_search_messages",
            ],
            domain_resource_uri="emulators://slack/channels",
            prompt_name="slack_channel_digest",
            prompt_args={"channel": "general", "limit": "10"},
        )

        channels = await _call_tool(client, base, "slack_list_channels")
        general = next(c for c in channels["channels"] if c["name"] == "general")
        channel_id = general["id"]

        posted = await _call_tool(
            client,
            base,
            "slack_post_message",
            {"channel": channel_id, "text": "MCP Slack alpha update"},
        )
        parent_ts = posted["ts"]
        assert posted["ok"] is True

        reply = await _call_tool(
            client,
            base,
            "slack_reply_to_thread",
            {"channel": channel_id, "thread_ts": parent_ts, "text": "MCP Slack thread follow-up"},
        )
        assert reply["ok"] is True

        reaction = await _call_tool(
            client,
            base,
            "slack_add_reaction",
            {"channel": channel_id, "timestamp": parent_ts, "name": "thumbsup"},
        )
        assert reaction["ok"] is True

        history = await _call_tool(
            client, base, "slack_get_channel_history", {"channel": channel_id, "limit": 10}
        )
        assert any(
            m["ts"] == parent_ts and "MCP Slack alpha update" in m["text"] for m in history["messages"]
        )

        replies = await _call_tool(
            client, base, "slack_get_thread_replies", {"channel": channel_id, "ts": parent_ts}
        )
        assert any("MCP Slack thread follow-up" in m["text"] for m in replies["messages"])

        users = await _call_tool(client, base, "slack_get_users", {"limit": 20})
        member = next(u for u in users["members"] if not u.get("is_bot") and not u.get("deleted"))
        profile = await _call_tool(client, base, "slack_get_user_profile", {"user": member["id"]})
        assert profile["profile"]["real_name"]

        search = await _call_tool(client, base, "slack_search_messages", {"query": "MCP Slack alpha update"})
        assert search["messages"]["total"] >= 1
        assert any("MCP Slack alpha update" in m["text"] for m in search["messages"]["matches"])


@pytest.mark.asyncio
async def test_notion_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.notion.com"
    async with make_client("notion") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="notion",
            expected_matches_official=True,
            expected_status="official-local-mirror",
            expected_reference="https://github.com/makenotion/notion-mcp-server (@notionhq/notion-mcp-server@2.5.2)",
            expected_tools=[
                "API-get-self",
                "API-post-search",
                "API-retrieve-a-page",
                "API-patch-page",
                "API-post-page",
                "API-get-block-children",
                "API-patch-block-children",
                "API-retrieve-a-database",
                "API-query-data-source",
                "API-create-a-comment",
            ],
            domain_resource_uri="emulators://notion/workspace",
            prompt_name="notion_page_summary",
            prompt_args={"page_id": "4a49903e-83ec-40da-b73a-d0e014586e93"},
        )

        me = await _call_tool(client, base, "API-get-self")
        assert me["object"] == "user"
        assert me["type"] == "bot"

        pages = await _call_tool(
            client,
            base,
            "API-post-search",
            {"filter": {"value": "page", "property": "object"}, "page_size": 5},
        )
        parent_page = pages["results"][0]

        sources = await _call_tool(
            client,
            base,
            "API-post-search",
            {"filter": {"value": "data_source", "property": "object"}, "page_size": 5},
        )
        database_id = sources["results"][0]["parent"]["database_id"]

        db = await _call_tool(client, base, "API-retrieve-a-database", {"database_id": database_id})
        assert db["id"] == database_id
        assert db["data_sources"]

        rows = await _call_tool(
            client,
            base,
            "API-query-data-source",
            {"data_source_id": db["data_sources"][0]["id"], "page_size": 5},
        )
        assert rows["object"] == "list"
        assert len(rows["results"]) >= 1

        created = await _call_tool(
            client,
            base,
            "API-post-page",
            {
                "parent": {"page_id": parent_page["id"]},
                "properties": {"title": {"title": [{"text": {"content": "MCP Notion Memo"}}]}},
            },
        )
        page_id = created["id"]

        patched = await _call_tool(
            client,
            base,
            "API-patch-page",
            {"page_id": page_id, "icon": {"emoji": "📝"}},
        )
        assert patched["icon"]["emoji"] == "📝"

        fetched = await _call_tool(client, base, "API-retrieve-a-page", {"page_id": page_id})
        assert fetched["icon"]["emoji"] == "📝"

        appended = await _call_tool(
            client,
            base,
            "API-patch-block-children",
            {
                "block_id": page_id,
                "children": [
                    {
                        "type": "paragraph",
                        "paragraph": {"rich_text": [{"text": {"content": "Written via Notion MCP"}}]},
                    }
                ],
            },
        )
        assert len(appended["results"]) == 1

        children = await _call_tool(client, base, "API-get-block-children", {"block_id": page_id})
        assert children["results"][0]["paragraph"]["rich_text"][0]["plain_text"] == "Written via Notion MCP"

        comment = await _call_tool(
            client,
            base,
            "API-create-a-comment",
            {"parent": {"page_id": page_id}, "rich_text": [{"text": {"content": "Comment via Notion MCP"}}]},
        )
        assert comment["object"] == "comment"
        assert comment["rich_text"][0]["plain_text"] == "Comment via Notion MCP"


@pytest.mark.asyncio
async def test_atlassian_mcp_end_to_end(make_client: Any) -> None:
    base = "https://halcyonadvisory.atlassian.net"
    async with make_client("atlassian") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="atlassian",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="Atlassian Rovo MCP Server (Jira + Confluence)",
            expected_tools=[
                "getVisibleJiraProjects",
                "searchJiraIssuesUsingJql",
                "getJiraIssue",
                "createJiraIssue",
                "addCommentToJiraIssue",
                "getConfluenceSpaces",
                "searchConfluenceUsingCql",
                "getConfluencePage",
                "createConfluencePage",
            ],
            domain_resource_uri="emulators://atlassian/site-overview",
            prompt_name="atlassian_engagement_brief",
            prompt_args={"projectKey": "ENG", "spaceKey": "KB"},
        )

        projects = await _call_tool(client, base, "getVisibleJiraProjects")
        keys = {p["key"] for p in projects["values"]}
        assert "ENG" in keys

        created_issue = await _call_tool(
            client,
            base,
            "createJiraIssue",
            {
                "projectKey": "ENG",
                "issueTypeName": "Task",
                "summary": "MCP Jira audit task",
                "description": "Created through Atlassian Rovo MCP server.",
                "labels": ["mcp-test"],
            },
        )
        issue_key = created_issue["key"]
        assert issue_key.startswith("ENG-")

        clouds = await _call_tool(client, base, "getAccessibleAtlassianResources")
        issue = await _call_tool(
            client, base, "getJiraIssue", {"cloudId": clouds[0]["id"], "issueIdOrKey": issue_key}
        )
        assert issue["fields"]["summary"] == "MCP Jira audit task"

        comment = await _call_tool(
            client,
            base,
            "addCommentToJiraIssue",
            {"issueIdOrKey": issue_key, "body": "Verified via MCP comment."},
        )
        assert comment["id"]

        jql_res = await _call_tool(
            client,
            base,
            "searchJiraIssuesUsingJql",
            {"jql": 'project = ENG AND summary ~ "MCP Jira audit task"'},
        )
        assert any(i["key"] == issue_key for i in jql_res["issues"])

        spaces = await _call_tool(client, base, "getConfluenceSpaces", {"keys": "KB"})
        kb_space_id = spaces["results"][0]["id"]

        created_page = await _call_tool(
            client,
            base,
            "createConfluencePage",
            {
                "spaceId": kb_space_id,
                "title": "MCP Confluence Runbook",
                "body": "<p>Confluence MCP page body</p>",
            },
        )
        page_id = created_page["id"]

        fetched_page = await _call_tool(client, base, "getConfluencePage", {"pageId": page_id})
        assert fetched_page["title"] == "MCP Confluence Runbook"
        assert "Confluence MCP page body" in fetched_page["body"]["storage"]["value"]

        cql_res = await _call_tool(
            client,
            base,
            "searchConfluenceUsingCql",
            {"cql": 'type = page AND space = KB AND title ~ "MCP Confluence Runbook"'},
        )
        assert any(r["content"]["id"] == page_id for r in cql_res["results"])


@pytest.mark.asyncio
async def test_asana_mcp_end_to_end(make_client: Any) -> None:
    base = "https://app.asana.com"
    async with make_client("asana") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="asana",
            expected_matches_official=True,
            expected_status="official-matched",
            expected_reference="https://developers.asana.com/docs/mcp-server (Asana MCP)",
            expected_tools=[
                "asana_list_workspaces",
                "asana_get_projects",
                "asana_get_project_tasks",
                "asana_get_task",
                "asana_create_task",
                "asana_update_task",
                "asana_create_task_story",
                "asana_search_tasks",
                "asana_get_user",
            ],
            domain_resource_uri="emulators://asana/workspace-projects",
            prompt_name="asana_project_status",
            prompt_args={"project_gid": "1"},
        )

        me = await _call_tool(client, base, "asana_get_user", {"user_gid": "me"})
        assert me["data"]["email"] == "maya.chen@halcyonadvisory.example"

        workspaces = await _call_tool(client, base, "asana_list_workspaces")
        ws_gid = workspaces["data"][0]["gid"]

        projects = await _call_tool(client, base, "asana_get_projects", {"workspace": ws_gid, "limit": 10})
        project_gid = projects["data"][0]["gid"]

        initial_tasks = await _call_tool(
            client, base, "asana_get_project_tasks", {"project_gid": project_gid}
        )
        assert isinstance(initial_tasks["data"], list)

        created = await _call_tool(
            client,
            base,
            "asana_create_task",
            {
                "name": "MCP Asana deliverable",
                "notes": "Draft deliverables checklist",
                "projects": [project_gid],
            },
        )
        task_gid = created["data"]["gid"]

        fetched = await _call_tool(client, base, "asana_get_task", {"task_gid": task_gid})
        assert fetched["data"]["name"] == "MCP Asana deliverable"

        updated = await _call_tool(
            client,
            base,
            "asana_update_task",
            {"task_gid": task_gid, "completed": True, "notes": "Completed via MCP"},
        )
        assert updated["data"]["completed"] is True

        story = await _call_tool(
            client,
            base,
            "asana_create_task_story",
            {"task_gid": task_gid, "text": "Approved via Asana MCP"},
        )
        assert story["data"]["text"] == "Approved via Asana MCP"

        found = await _call_tool(
            client,
            base,
            "asana_search_tasks",
            {"workspace_gid": ws_gid, "project_gid": project_gid, "text": "MCP Asana deliverable"},
        )
        assert any(t["gid"] == task_gid for t in found["data"])


@pytest.mark.asyncio
async def test_twilio_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.twilio.com"
    async with make_client("twilio") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="twilio",
            expected_matches_official=True,
            expected_status="official-local-mirror",
            expected_reference="https://github.com/twilio-labs/mcp (@twilio-alpha/mcp@0.7.0)",
            expected_tools=[
                "TwilioApiV2010--ListMessage",
                "TwilioApiV2010--CreateMessage",
                "TwilioApiV2010--FetchMessage",
                "TwilioApiV2010--ListCall",
                "TwilioApiV2010--CreateCall",
                "TwilioApiV2010--ListIncomingPhoneNumber",
                "TwilioApiV2010--FetchAccount",
            ],
            domain_resource_uri="emulators://twilio/account-summary",
            prompt_name="twilio_client_outreach",
            prompt_args={"to": "+14165550141", "purpose": "tax filing reminder"},
        )

        sid = (await client.get(base + "/_emulator/info")).json()["credentials"]["account_sid"]
        account = await _call_tool(client, base, "TwilioApiV2010--FetchAccount", {"Sid": sid})
        assert account["status"] == "active"

        numbers = await _call_tool(
            client, base, "TwilioApiV2010--ListIncomingPhoneNumber", {"AccountSid": sid}
        )
        assert any(n["phone_number"] == "+14165550188" for n in numbers["incoming_phone_numbers"])

        messages = await _call_tool(
            client, base, "TwilioApiV2010--ListMessage", {"AccountSid": sid, "PageSize": 5}
        )
        assert len(messages["messages"]) >= 1

        sent = await _call_tool(
            client,
            base,
            "TwilioApiV2010--CreateMessage",
            {"AccountSid": sid, "From": "+14165550188", "To": "+14165550141", "Body": "MCP Twilio test SMS"},
        )
        msg_sid = sent["sid"]
        assert msg_sid.startswith("SM")

        fetched = await _call_tool(
            client, base, "TwilioApiV2010--FetchMessage", {"AccountSid": sid, "Sid": msg_sid}
        )
        assert fetched["body"] == "MCP Twilio test SMS"

        calls = await _call_tool(client, base, "TwilioApiV2010--ListCall", {"AccountSid": sid, "PageSize": 5})
        assert len(calls["calls"]) >= 1

        new_call = await _call_tool(
            client,
            base,
            "TwilioApiV2010--CreateCall",
            {
                "AccountSid": sid,
                "From": "+14165550188",
                "To": "+14165550141",
                "Twiml": "<Response><Say>Hello</Say></Response>",
            },
        )
        assert new_call["sid"].startswith("CA")


@pytest.mark.asyncio
async def test_trello_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.trello.com"
    async with make_client("trello") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="trello",
            expected_matches_official=False,
            expected_status="custom-full",
            expected_reference=None,
            expected_tools=[
                "list_boards",
                "get_board_lists",
                "list_board_cards",
                "get_card",
                "create_card",
                "update_card",
                "add_card_comment",
                "search_trello",
            ],
            domain_resource_uri="emulators://trello/boards",
            prompt_name="trello_board_triage",
            prompt_args={"board_id": "ops"},
        )

        boards = await _call_tool(client, base, "list_boards")
        assert len(boards) >= 1
        board_id = boards[0]["id"]

        lists = await _call_tool(client, base, "get_board_lists", {"board_id": board_id})
        assert len(lists) >= 1
        list_id = lists[0]["id"]

        created = await _call_tool(
            client,
            base,
            "create_card",
            {"idList": list_id, "name": "MCP Trello Review Card", "desc": "Initial draft"},
        )
        card_id = created["id"]

        updated = await _call_tool(
            client,
            base,
            "update_card",
            {"card_id": card_id, "desc": "Updated via Trello MCP"},
        )
        assert updated["desc"] == "Updated via Trello MCP"

        fetched = await _call_tool(client, base, "get_card", {"card_id": card_id})
        assert fetched["name"] == "MCP Trello Review Card"

        cards = await _call_tool(client, base, "list_board_cards", {"board_id": board_id})
        assert any(c["id"] == card_id for c in cards)

        comment = await _call_tool(
            client,
            base,
            "add_card_comment",
            {"card_id": card_id, "text": "Comment added via Trello MCP"},
        )
        assert comment["type"] == "commentCard"

        search = await _call_tool(client, base, "search_trello", {"query": "MCP Trello Review Card"})
        assert any(c["id"] == card_id for c in search["cards"])


@pytest.mark.asyncio
async def test_airtable_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.airtable.com"
    async with make_client("airtable") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="airtable",
            expected_matches_official=False,
            expected_status="custom-full",
            expected_reference=None,
            expected_tools=[
                "list_bases",
                "get_base_schema",
                "list_records",
                "get_record",
                "create_records",
                "update_records",
                "delete_records",
            ],
            domain_resource_uri="emulators://airtable/bases",
            prompt_name="airtable_table_audit",
            prompt_args={"base_id": "app4a9903997412f2", "table_name": "Clients"},
        )

        bases = await _call_tool(client, base, "list_bases")
        ops_base = next(b for b in bases["bases"] if "Client Operations" in b["name"])
        base_id = ops_base["id"]

        schema = await _call_tool(client, base, "get_base_schema", {"base_id": base_id})
        assert any(t["name"] == "Clients" for t in schema["tables"])

        listed = await _call_tool(
            client,
            base,
            "list_records",
            {"base_id": base_id, "table_id_or_name": "Clients", "maxRecords": 5},
        )
        assert len(listed["records"]) >= 1

        created = await _call_tool(
            client,
            base,
            "create_records",
            {
                "base_id": base_id,
                "table_id_or_name": "Clients",
                "records": [{"fields": {"Name": "MCP Synthetic Client"}}],
            },
        )
        record_id = created["records"][0]["id"]

        fetched = await _call_tool(
            client,
            base,
            "get_record",
            {"base_id": base_id, "table_id_or_name": "Clients", "record_id": record_id},
        )
        assert fetched["fields"]["Name"] == "MCP Synthetic Client"

        updated = await _call_tool(
            client,
            base,
            "update_records",
            {
                "base_id": base_id,
                "table_id_or_name": "Clients",
                "records": [{"id": record_id, "fields": {"Name": "MCP Updated Client"}}],
            },
        )
        assert updated["records"][0]["fields"]["Name"] == "MCP Updated Client"

        deleted = await _call_tool(
            client,
            base,
            "delete_records",
            {"base_id": base_id, "table_id_or_name": "Clients", "record_ids": [record_id]},
        )
        assert deleted["records"] == [{"id": record_id, "deleted": True}]


@pytest.mark.asyncio
async def test_zoom_mcp_end_to_end(make_client: Any) -> None:
    base = "https://api.zoom.us"
    async with make_client("zoom") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="zoom",
            expected_matches_official=False,
            expected_status="custom-full",
            expected_reference=None,
            expected_tools=[
                "list_users",
                "list_meetings",
                "get_meeting",
                "create_meeting",
                "list_recordings",
                "get_meeting_recordings",
                "get_meeting_participants",
            ],
            domain_resource_uri="emulators://zoom/users-and-recordings",
            prompt_name="zoom_meeting_recap",
            prompt_args={"meeting_id": "3507027577"},
        )

        users = await _call_tool(client, base, "list_users", {"page_size": 10})
        assert len(users["users"]) >= 1

        created = await _call_tool(
            client,
            base,
            "create_meeting",
            {"topic": "MCP Zoom Kickoff", "duration": 45, "agenda": "Review MCP integration"},
        )
        meeting_id = created["id"]

        fetched = await _call_tool(client, base, "get_meeting", {"meeting_id": meeting_id})
        assert fetched["topic"] == "MCP Zoom Kickoff"

        meetings = await _call_tool(client, base, "list_meetings", {"user_id": "me"})
        assert any(m["id"] == meeting_id for m in meetings["meetings"])

        recordings = await _call_tool(client, base, "list_recordings", {"page_size": 10})
        assert len(recordings["meetings"]) >= 1
        rec_meeting = recordings["meetings"][0]

        rec_detail = await _call_tool(
            client, base, "get_meeting_recordings", {"meeting_id": rec_meeting["uuid"]}
        )
        assert len(rec_detail["recording_files"]) >= 1

        participants = await _call_tool(
            client,
            base,
            "get_meeting_participants",
            {"meeting_id": rec_meeting["uuid"]},
        )
        assert len(participants["participants"]) >= 1


@pytest.mark.asyncio
async def test_webex_mcp_end_to_end(make_client: Any) -> None:
    base = "https://webexapis.com"
    async with make_client("webex") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="webex",
            expected_matches_official=False,
            expected_status="custom-full",
            expected_reference=None,
            expected_tools=[
                "get_me",
                "list_people",
                "list_rooms",
                "create_room",
                "list_messages",
                "create_message",
                "list_meetings",
                "create_meeting",
            ],
            domain_resource_uri="emulators://webex/rooms",
            prompt_name="webex_room_summary",
            prompt_args={"roomId": "room-1"},
        )

        me = await _call_tool(client, base, "get_me")
        assert me["emails"][0] == "arjun.mehta@halcyonadvisory.example"

        people = await _call_tool(client, base, "list_people", {"max": 10})
        assert len(people["items"]) >= 1

        rooms = await _call_tool(client, base, "list_rooms", {"max": 10})
        assert len(rooms["items"]) >= 1

        created_room = await _call_tool(client, base, "create_room", {"title": "MCP Webex Working Group"})
        room_id = created_room["id"]

        msg = await _call_tool(
            client,
            base,
            "create_message",
            {"roomId": room_id, "text": "Hello from Webex MCP"},
        )
        assert msg["text"] == "Hello from Webex MCP"

        msgs = await _call_tool(client, base, "list_messages", {"roomId": room_id})
        assert any(m["text"] == "Hello from Webex MCP" for m in msgs["items"])

        start_dt = client.hub.clock.now() + timedelta(hours=2)
        end_dt = start_dt + timedelta(minutes=30)
        created_meeting = await _call_tool(
            client,
            base,
            "create_meeting",
            {
                "title": "MCP Webex Client Check-in",
                "start": isoformat_z(start_dt),
                "end": isoformat_z(end_dt),
            },
        )
        assert created_meeting["title"] == "MCP Webex Client Check-in"

        listed_meetings = await _call_tool(
            client,
            base,
            "list_meetings",
            {
                "meetingType": "scheduledMeeting",
                "from": isoformat_z(start_dt - timedelta(hours=1)),
                "to": isoformat_z(end_dt + timedelta(hours=1)),
            },
        )
        assert any(m["title"] == "MCP Webex Client Check-in" for m in listed_meetings["items"])


@pytest.mark.asyncio
async def test_meta_mcp_end_to_end(make_client: Any) -> None:
    base = "https://graph.facebook.com"
    async with make_client("meta") as client:
        await _verify_mcp_handshake(
            client,
            base,
            provider="meta",
            expected_matches_official=False,
            expected_status="custom-full",
            expected_reference=None,
            expected_tools=[
                "whatsapp_send_text",
                "whatsapp_list_templates",
                "whatsapp_get_phone_numbers",
                "messenger_send_message",
                "messenger_get_conversations",
                "get_business_profile",
            ],
            domain_resource_uri="emulators://meta/messaging-assets",
            prompt_name="meta_customer_reply",
            prompt_args={"channel": "whatsapp", "recipient": "13055550174", "topic": "document checklist"},
        )

        phones = await _call_tool(client, base, "whatsapp_get_phone_numbers")
        assert len(phones["data"]) >= 1

        profile = await _call_tool(client, base, "get_business_profile")
        assert profile["data"][0]["messaging_product"] == "whatsapp"

        templates = await _call_tool(client, base, "whatsapp_list_templates")
        assert any(t["name"] == "hello_world" for t in templates["data"])

        # Paula Iwasaki (13055550174) has an open 24h WhatsApp window on the frozen anchor day.
        wa_sent = await _call_tool(
            client,
            base,
            "whatsapp_send_text",
            {"to": "13055550174", "body": "Hello Paula from Meta MCP!"},
        )
        assert wa_sent["messaging_product"] == "whatsapp"
        assert wa_sent["messages"][0]["id"].startswith("wamid")

        conversations = await _call_tool(client, base, "messenger_get_conversations", {"limit": 10})
        assert len(conversations["data"]) >= 1

        # Alice Kaur (9413472744959863) has an open 24h Messenger window on the frozen anchor day.
        ms_sent = await _call_tool(
            client,
            base,
            "messenger_send_message",
            {"recipient_id": "9413472744959863", "text": "Hello Alice from Meta MCP!"},
        )
        assert ms_sent["recipient_id"] == "9413472744959863"
        assert ms_sent["message_id"]
