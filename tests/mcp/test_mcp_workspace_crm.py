"""End-to-end MCP tests for all 10 Workspace, CRM, Legal, EdTech, HR & Travel providers."""

from __future__ import annotations

import json
from typing import Any

import httpx

from emulators.mcp.protocol import PROTOCOL_VERSION
from emulators.mcp.registry import discover_mcp_specs

PROVIDER_HOSTS: dict[str, str] = {
    "microsoft": "https://graph.microsoft.com",
    "google": "https://www.googleapis.com",
    "salesforce": "https://halcyonadvisory.my.salesforce.com",
    "hubspot": "https://api.hubapi.com",
    "box": "https://api.box.com",
    "dropbox": "https://api.dropboxapi.com",
    "clio": "https://app.clio.com",
    "canvas": "https://canvas.instructure.com",
    "checkr": "https://api.checkr.com",
    "amadeus": "https://test.api.amadeus.com",
}

EXPECTED_PARITY: dict[str, tuple[bool, str, str | None]] = {
    "microsoft": (
        True,
        "official-matched",
        "Microsoft Agent 365 / Microsoft Graph MCP (Mail, Calendar, OneDrive, Teams, Directory)",
    ),
    "google": (
        True,
        "official-matched",
        "Google Workspace MCP (Drive, Gmail, Calendar, Docs, Directory)",
    ),
    "salesforce": (
        True,
        "official-matched",
        "Salesforce Hosted MCP / CRM MCP (SOQL, SOSL, SObjects)",
    ),
    "hubspot": (
        True,
        "official-matched",
        "https://developers.hubspot.com/ai-tools/mcp (HubSpot CRM MCP)",
    ),
    "box": (
        True,
        "official-matched",
        "https://developer.box.com/guides/box-mcp (Box MCP)",
    ),
    "dropbox": (False, "custom-full", None),
    "clio": (False, "custom-full", None),
    "canvas": (False, "custom-full", None),
    "checkr": (False, "custom-full", None),
    "amadeus": (False, "custom-full", None),
}

EXPECTED_REQUIRED_TOOLS: dict[str, set[str]] = {
    "microsoft": {
        "get_me",
        "list_users",
        "list_mail_messages",
        "send_mail",
        "list_calendar_events",
        "create_calendar_event",
        "list_drive_items",
        "search_drive_items",
        "list_teams",
        "list_team_channels",
        "send_channel_message",
    },
    "google": {
        "drive_list_files",
        "drive_search_files",
        "drive_get_file_metadata",
        "gmail_list_messages",
        "gmail_get_message",
        "gmail_send_message",
        "calendar_list_events",
        "calendar_create_event",
        "directory_list_users",
    },
    "salesforce": {
        "soql_query",
        "sosl_search",
        "get_sobject",
        "create_sobject",
        "update_sobject",
        "describe_sobject",
        "list_sobjects",
    },
    "hubspot": {
        "hubspot_list_objects",
        "hubspot_search_objects",
        "hubspot_get_object",
        "hubspot_create_object",
        "hubspot_update_object",
        "hubspot_list_associations",
        "hubspot_list_pipelines",
        "hubspot_list_owners",
    },
    "box": {
        "box_who_am_i",
        "box_list_folder_items",
        "box_search_content",
        "box_get_file_info",
        "box_create_folder",
        "box_list_file_comments",
        "box_add_comment",
        "box_list_collaborations",
    },
    "dropbox": {
        "get_current_account",
        "list_folder",
        "search_files",
        "get_metadata",
        "create_folder",
        "upload_text_file",
        "download_text_file",
        "list_shared_links",
    },
    "clio": {
        "who_am_i",
        "list_matters",
        "get_matter",
        "create_matter",
        "list_contacts",
        "list_activities",
        "create_time_entry",
        "list_bills",
    },
    "canvas": {
        "list_courses",
        "get_course",
        "list_assignments",
        "create_assignment",
        "list_enrollments",
        "list_submissions",
        "grade_submission",
    },
    "checkr": {
        "list_candidates",
        "create_candidate",
        "list_packages",
        "create_invitation",
        "list_reports",
        "get_report",
    },
    "amadeus": {
        "search_flight_offers",
        "price_flight_offer",
        "create_flight_order",
        "get_flight_order",
        "search_locations",
        "search_hotels",
    },
}


async def rpc(
    client: httpx.AsyncClient,
    provider: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    user: str | None = None,
    req_id: int = 1,
) -> dict[str, Any]:
    headers = {"x-emulator-user": user} if user else {}
    resp = await client.post(
        f"{PROVIDER_HOSTS[provider]}/_emulator/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
    )
    assert resp.status_code == 200, f"{provider} {method}: HTTP {resp.status_code} {resp.text}"
    body = resp.json()
    assert "error" not in body, f"{provider} {method} JSON-RPC error: {body}"
    return body["result"]


async def call_tool(
    client: httpx.AsyncClient,
    provider: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    user: str | None = None,
) -> Any:
    result = await rpc(
        client,
        provider,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        user=user,
    )
    assert result.get("isError") is False, f"{provider}.{name} failed: {result}"
    text = result["content"][0]["text"]
    return json.loads(text)


async def assert_mcp_handshake(
    client: httpx.AsyncClient,
    provider: str,
    domain_resource_uri: str,
    prompt_name: str,
    prompt_args: dict[str, str],
) -> None:
    matches_official, official_status, official_ref = EXPECTED_PARITY[provider]

    info_resp = await client.get(f"{PROVIDER_HOSTS[provider]}/_emulator/mcp")
    assert info_resp.status_code == 200
    info = info_resp.json()
    assert info["available"] is True
    assert info["provider"] == provider
    assert info["matchesOfficial"] is matches_official
    assert info["officialStatus"] == official_status
    assert info["officialReference"] == official_ref

    init = await rpc(client, provider, "initialize")
    assert init["protocolVersion"] == PROTOCOL_VERSION
    srv = init["serverInfo"]
    assert srv["provider"] == provider
    assert srv["matchesOfficial"] is matches_official
    assert srv["officialStatus"] == official_status
    assert srv["officialReference"] == official_ref

    tools_res = await rpc(client, provider, "tools/list")
    tool_names = {t["name"] for t in tools_res["tools"]}
    assert EXPECTED_REQUIRED_TOOLS[provider].issubset(tool_names)
    for tool in tools_res["tools"]:
        assert tool["inputSchema"]["type"] == "object"

    res_list = await rpc(client, provider, "resources/list")
    uris = {r["uri"] for r in res_list["resources"]}
    assert f"emulators://{provider}/mcp-compatibility" in uris
    assert domain_resource_uri in uris

    compat_read = await rpc(
        client, provider, "resources/read", {"uri": f"emulators://{provider}/mcp-compatibility"}
    )
    compat = json.loads(compat_read["contents"][0]["text"])
    assert compat["matchesOfficial"] is matches_official
    assert compat["officialStatus"] == official_status

    domain_read = await rpc(client, provider, "resources/read", {"uri": domain_resource_uri})
    assert domain_read["contents"][0]["uri"] == domain_resource_uri
    assert json.loads(domain_read["contents"][0]["text"]) is not None

    prompts_res = await rpc(client, provider, "prompts/list")
    prompt_names = {p["name"] for p in prompts_res["prompts"]}
    assert prompt_name in prompt_names

    prompt_got = await rpc(client, provider, "prompts/get", {"name": prompt_name, "arguments": prompt_args})
    assert prompt_got["messages"]
    assert prompt_got["messages"][0]["content"]["type"] == "text"


def test_registry_discovers_all_ten_workspace_crm_specs() -> None:
    specs = discover_mcp_specs()
    for provider, (matches, status, ref) in EXPECTED_PARITY.items():
        assert provider in specs
        spec = specs[provider]
        assert spec.matches_official is matches
        assert spec.official_status == status
        assert spec.official_reference == ref
        assert EXPECTED_REQUIRED_TOOLS[provider].issubset({t.name for t in spec.tools})
        assert len(spec.resources) >= 1
        assert len(spec.prompts) >= 1


async def test_microsoft_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("microsoft") as client:
        await assert_mcp_handshake(
            client,
            "microsoft",
            "microsoft://me/profile",
            "triage_inbox",
            {"topic": "Northwind"},
        )

        me = await call_tool(client, "microsoft", "get_me")
        assert me["mail"] == "maya.chen@halcyonadvisory.example"

        users = await call_tool(client, "microsoft", "list_users", {"top": 5})
        assert len(users["value"]) == 5

        msgs = await call_tool(client, "microsoft", "list_mail_messages", {"folder": "Inbox", "top": 5})
        assert "value" in msgs

        sent = await call_tool(
            client,
            "microsoft",
            "send_mail",
            {
                "to": "eleanor.whitfield@halcyonadvisory.example",
                "subject": "MCP Quarterly Sync",
                "body": "Confirmed agenda for the Northwind review.",
            },
        )
        assert sent["sent"] is True
        sent_box = await call_tool(
            client, "microsoft", "list_mail_messages", {"folder": "SentItems", "top": 5}
        )
        assert any(m["subject"] == "MCP Quarterly Sync" for m in sent_box["value"])

        events = await call_tool(client, "microsoft", "list_calendar_events", {"top": 5})
        assert "value" in events
        created_evt = await call_tool(
            client,
            "microsoft",
            "create_calendar_event",
            {
                "subject": "MCP Architecture Check-in",
                "start_date_time": "2026-10-20T14:00:00",
                "end_date_time": "2026-10-20T15:00:00",
                "location": "Boardroom A",
            },
        )
        assert created_evt["subject"] == "MCP Architecture Check-in"
        events_after = await call_tool(client, "microsoft", "list_calendar_events", {"top": 50})
        assert any(e["id"] == created_evt["id"] for e in events_after["value"])

        drive_items = await call_tool(client, "microsoft", "list_drive_items")
        assert "value" in drive_items
        drive_hits = await call_tool(client, "microsoft", "search_drive_items", {"query": "Notes"})
        assert "value" in drive_hits

        teams = await call_tool(client, "microsoft", "list_teams")
        assert len(teams["value"]) >= 1
        team_id = teams["value"][0]["id"]
        channels = await call_tool(client, "microsoft", "list_team_channels", {"team_id": team_id})
        assert len(channels["value"]) >= 1
        channel_id = channels["value"][0]["id"]

        posted = await call_tool(
            client,
            "microsoft",
            "send_channel_message",
            {
                "team_id": team_id,
                "channel_id": channel_id,
                "subject": "MCP Status",
                "content": "All deliverables verified via Graph MCP.",
            },
        )
        assert posted["id"]
        assert "deliverables verified" in posted["body"]["content"]


async def test_google_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("google") as client:
        await assert_mcp_handshake(
            client,
            "google",
            "google://gmail/profile",
            "workspace_daily_briefing",
            {"client": "Northwind"},
        )

        files = await call_tool(client, "google", "drive_list_files", {"page_size": 10})
        assert len(files["files"]) >= 1
        search_hits = await call_tool(client, "google", "drive_search_files", {"query": "Northwind"})
        assert len(search_hits["files"]) >= 1
        first_file_id = search_hits["files"][0]["id"]
        meta = await call_tool(client, "google", "drive_get_file_metadata", {"file_id": first_file_id})
        assert meta["id"] == first_file_id

        gmail_list = await call_tool(client, "google", "gmail_list_messages", {"max_results": 5})
        assert len(gmail_list["messages"]) >= 1
        msg_detail = await call_tool(
            client, "google", "gmail_get_message", {"message_id": gmail_list["messages"][0]["id"]}
        )
        assert msg_detail["id"] == gmail_list["messages"][0]["id"]

        sent = await call_tool(
            client,
            "google",
            "gmail_send_message",
            {
                "to": "eleanor.whitfield@halcyonadvisory.example",
                "subject": "Google MCP Dispatch",
                "body": "Sending update over Gmail MCP tool.",
            },
        )
        assert sent["id"]
        fetched_sent = await call_tool(client, "google", "gmail_get_message", {"message_id": sent["id"]})
        assert fetched_sent["id"] == sent["id"]

        cal_before = await call_tool(client, "google", "calendar_list_events", {"max_results": 10})
        assert "items" in cal_before
        created = await call_tool(
            client,
            "google",
            "calendar_create_event",
            {
                "summary": "Google MCP Planning",
                "start_date_time": "2026-10-21T10:00:00Z",
                "end_date_time": "2026-10-21T11:00:00Z",
                "description": "Created through MCP.",
            },
        )
        assert created["summary"] == "Google MCP Planning"
        cal_after = await call_tool(client, "google", "calendar_list_events", {"q": "Google MCP Planning"})
        assert any(e["id"] == created["id"] for e in cal_after["items"])

        dir_users = await call_tool(client, "google", "directory_list_users", {"max_results": 10})
        assert len(dir_users["users"]) == 10


async def test_salesforce_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("salesforce") as client:
        await assert_mcp_handshake(
            client,
            "salesforce",
            "salesforce://org/limits",
            "pipeline_review",
            {"stage": "Proposal/Price Quote"},
        )

        sobjects = await call_tool(client, "salesforce", "list_sobjects")
        assert any(s["name"] == "Account" for s in sobjects["sobjects"])

        desc = await call_tool(client, "salesforce", "describe_sobject", {"sobject": "Account"})
        assert desc["name"] == "Account"
        assert any(f["name"] == "Industry" for f in desc["fields"])

        q = await call_tool(
            client,
            "salesforce",
            "soql_query",
            {"query": "SELECT Id, Name FROM Account LIMIT 5"},
        )
        assert q["totalSize"] >= 1

        sosl = await call_tool(
            client,
            "salesforce",
            "sosl_search",
            {"search": "FIND {Northwind} IN ALL FIELDS RETURNING Account(Id, Name)"},
        )
        assert len(sosl["searchRecords"]) >= 1

        created = await call_tool(
            client,
            "salesforce",
            "create_sobject",
            {"sobject": "Account", "fields": {"Name": "MCP Horizon Corp", "Industry": "Consulting"}},
        )
        assert created["success"] is True
        acct_id = created["id"]

        fetched = await call_tool(
            client,
            "salesforce",
            "get_sobject",
            {"sobject": "Account", "record_id": acct_id, "fields": ["Id", "Name", "Industry"]},
        )
        assert fetched["Name"] == "MCP Horizon Corp"

        updated = await call_tool(
            client,
            "salesforce",
            "update_sobject",
            {"sobject": "Account", "record_id": acct_id, "fields": {"Industry": "Technology"}},
        )
        assert updated["ok"] is True
        fetched_after = await call_tool(
            client, "salesforce", "get_sobject", {"sobject": "Account", "record_id": acct_id}
        )
        assert fetched_after["Industry"] == "Technology"


async def test_hubspot_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("hubspot") as client:
        await assert_mcp_handshake(
            client,
            "hubspot",
            "hubspot://account/details",
            "deal_qualification_brief",
            {"deal_name": "Northwind"},
        )

        companies = await call_tool(
            client, "hubspot", "hubspot_list_objects", {"object_type": "companies", "limit": 5}
        )
        assert len(companies["results"]) == 5

        search = await call_tool(
            client,
            "hubspot",
            "hubspot_search_objects",
            {"object_type": "companies", "query": "Northwind"},
        )
        assert len(search["results"]) >= 1
        nw_id = search["results"][0]["id"]

        assocs = await call_tool(
            client,
            "hubspot",
            "hubspot_list_associations",
            {"from_object_type": "companies", "object_id": nw_id, "to_object_type": "contacts"},
        )
        assert len(assocs["results"]) >= 1

        pipelines = await call_tool(client, "hubspot", "hubspot_list_pipelines", {"object_type": "deals"})
        assert len(pipelines["results"]) >= 1

        owners = await call_tool(client, "hubspot", "hubspot_list_owners")
        assert len(owners["results"]) >= 1

        created = await call_tool(
            client,
            "hubspot",
            "hubspot_create_object",
            {
                "object_type": "contacts",
                "properties": {
                    "email": "mcp.tester@northwindlogistics.example",
                    "firstname": "Morgan",
                    "lastname": "Patel",
                },
            },
        )
        cid = created["id"]
        fetched = await call_tool(
            client,
            "hubspot",
            "hubspot_get_object",
            {"object_type": "contacts", "object_id": cid, "properties": ["email", "firstname", "jobtitle"]},
        )
        assert fetched["properties"]["email"] == "mcp.tester@northwindlogistics.example"

        updated = await call_tool(
            client,
            "hubspot",
            "hubspot_update_object",
            {
                "object_type": "contacts",
                "object_id": cid,
                "properties": {"jobtitle": "VP Operations"},
            },
        )
        assert updated["properties"]["jobtitle"] == "VP Operations"


async def test_box_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("box") as client:
        await assert_mcp_handshake(
            client,
            "box",
            "box://user/me",
            "review_client_folder",
            {"folder_id": "0"},
        )

        me = await call_tool(client, "box", "box_who_am_i")
        assert me["login"] == "maya.chen@halcyonadvisory.example"

        root = await call_tool(client, "box", "box_list_folder_items", {"folder_id": "0"})
        assert root["total_count"] >= 1
        folders = [e for e in root["entries"] if e["type"] == "folder"]
        assert folders

        search = await call_tool(client, "box", "box_search_content", {"query": "Northwind", "type": "file"})
        assert len(search["entries"]) >= 1
        file_id = search["entries"][0]["id"]

        info = await call_tool(client, "box", "box_get_file_info", {"file_id": file_id})
        assert info["id"] == file_id

        created_folder = await call_tool(
            client, "box", "box_create_folder", {"name": "MCP Audit Folder", "parent_id": "0"}
        )
        assert created_folder["name"] == "MCP Audit Folder"

        comment = await call_tool(
            client,
            "box",
            "box_add_comment",
            {"file_id": file_id, "message": "Verified via Box MCP server."},
        )
        assert comment["message"] == "Verified via Box MCP server."
        comments = await call_tool(client, "box", "box_list_file_comments", {"file_id": file_id})
        assert any(c["id"] == comment["id"] for c in comments["entries"])

        collabs = await call_tool(
            client, "box", "box_list_collaborations", {"item_id": folders[0]["id"], "item_type": "folder"}
        )
        assert "entries" in collabs


async def test_dropbox_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("dropbox") as client:
        await assert_mcp_handshake(
            client,
            "dropbox",
            "dropbox://account/current",
            "organize_workspace_files",
            {"path": ""},
        )

        acct = await call_tool(client, "dropbox", "get_current_account")
        assert acct["email"] == "maya.chen@halcyonadvisory.example"

        root = await call_tool(client, "dropbox", "list_folder", {"path": ""})
        assert "entries" in root

        folder = await call_tool(client, "dropbox", "create_folder", {"path": "/MCP_Exports"})
        assert folder["metadata"]["name"] == "MCP_Exports"

        uploaded = await call_tool(
            client,
            "dropbox",
            "upload_text_file",
            {"path": "/MCP_Exports/summary.txt", "content": "Halcyon MCP round-trip content."},
        )
        assert uploaded["name"] == "summary.txt"

        downloaded = await call_tool(
            client, "dropbox", "download_text_file", {"path": "/MCP_Exports/summary.txt"}
        )
        assert downloaded["content"] == "Halcyon MCP round-trip content."
        assert downloaded["metadata"]["name"] == "summary.txt"

        meta = await call_tool(client, "dropbox", "get_metadata", {"path": "/MCP_Exports/summary.txt"})
        assert meta[".tag"] == "file"

        hits = await call_tool(client, "dropbox", "search_files", {"query": "summary"})
        assert len(hits["matches"]) >= 1

        links = await call_tool(client, "dropbox", "list_shared_links")
        assert "links" in links


async def test_clio_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("clio") as client:
        await assert_mcp_handshake(
            client,
            "clio",
            "clio://user/who_am_i",
            "matter_billing_summary",
            {"matter_id": "1001"},
        )

        who = await call_tool(client, "clio", "who_am_i")
        assert who["data"]["email"] == "eleanor.whitfield@halcyonadvisory.example"

        contacts = await call_tool(client, "clio", "list_contacts", {"query": "Northwind"})
        assert len(contacts["data"]) >= 1
        client_id = contacts["data"][0]["id"]

        matters = await call_tool(client, "clio", "list_matters", {"limit": 10})
        assert len(matters["data"]) >= 1

        created = await call_tool(
            client,
            "clio",
            "create_matter",
            {
                "client_id": client_id,
                "description": "MCP Regulatory Advisory Matter",
                "status": "open",
            },
        )
        matter_id = created["data"]["id"]
        fetched = await call_tool(client, "clio", "get_matter", {"matter_id": matter_id})
        assert fetched["data"]["description"] == "MCP Regulatory Advisory Matter"

        entry = await call_tool(
            client,
            "clio",
            "create_time_entry",
            {
                "matter_id": matter_id,
                "quantity": 5400,
                "price": 300,
                "date": "2026-10-16",
                "note": "Initial regulatory review via MCP",
            },
        )
        assert entry["data"]["total"] == 450.0

        activities = await call_tool(client, "clio", "list_activities", {"matter_id": matter_id})
        assert len(activities["data"]) == 1

        bills = await call_tool(client, "clio", "list_bills", {"matter_id": matter_id})
        assert bills["data"][0]["matter_id"] == matter_id
        assert bills["data"][0]["total"] == 450.0


async def test_canvas_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("canvas") as client:
        await assert_mcp_handshake(
            client,
            "canvas",
            "canvas://users/self",
            "gradebook_review",
            {"course_id": "101"},
        )

        courses = await call_tool(client, "canvas", "list_courses")
        assert any(c["id"] == 101 for c in courses)

        course = await call_tool(client, "canvas", "get_course", {"course_id": 101})
        assert course["id"] == 101

        enrollments = await call_tool(client, "canvas", "list_enrollments", {"course_id": 101})
        assert len(enrollments) >= 10

        assignments = await call_tool(client, "canvas", "list_assignments", {"course_id": 101})
        assert len(assignments) >= 2

        created_asgn = await call_tool(
            client,
            "canvas",
            "create_assignment",
            {
                "course_id": 101,
                "name": "MCP Ethics Case Study",
                "points_possible": 25,
                "published": True,
            },
        )
        aid = created_asgn["id"]
        assert created_asgn["name"] == "MCP Ethics Case Study"

        submitted = await call_tool(
            client,
            "canvas",
            "submit_assignment",
            {"course_id": 101, "assignment_id": aid, "body": "Completed case study response."},
            user="p018",
        )
        assert submitted["workflow_state"] == "submitted"

        subs = await call_tool(
            client,
            "canvas",
            "list_submissions",
            {"course_id": 101, "assignment_id": aid, "workflow_state": "submitted"},
        )
        assert any(s["user_id"] == 18 for s in subs)

        graded = await call_tool(
            client,
            "canvas",
            "grade_submission",
            {"course_id": 101, "assignment_id": aid, "user_id": 18, "posted_grade": "23"},
        )
        assert graded["workflow_state"] == "graded"
        assert graded["score"] == 23.0


async def test_checkr_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("checkr") as client:
        await assert_mcp_handshake(
            client,
            "checkr",
            "checkr://packages/catalog",
            "mvr_screening_workflow",
            {"candidate_email": "eleanor.whitfield@halcyonadvisory.example"},
        )

        packages = await call_tool(client, "checkr", "list_packages")
        assert packages["data"][0]["slug"] == "motor_vehicle_report"

        seeded = await call_tool(client, "checkr", "list_candidates", {"custom_id": "p001"})
        assert seeded["count"] == 1

        created = await call_tool(
            client,
            "checkr",
            "create_candidate",
            {
                "email": "alex.driver@halcyonadvisory.example",
                "first_name": "Alex",
                "last_name": "Driver",
                "dob": "1990-05-12",
                "driver_license_number": "T9990001",
                "driver_license_state": "CA",
            },
        )
        cid = created["id"]
        fetched_cand = await call_tool(client, "checkr", "get_candidate", {"candidate_id": cid})
        assert fetched_cand["email"] == "alex.driver@halcyonadvisory.example"

        invitation = await call_tool(
            client,
            "checkr",
            "create_invitation",
            {"candidate_id": cid, "package": "motor_vehicle_report"},
        )
        report_id = invitation["report"]["id"]
        assert invitation["report"]["status"] == "pending"

        reports = await call_tool(client, "checkr", "list_reports", {"candidate_id": cid})
        assert reports["count"] == 1

        completed = await call_tool(
            client, "checkr", "complete_report", {"report_id": report_id, "result": "clear"}
        )
        assert completed["status"] == "complete"
        assert completed["result"] == "clear"

        detail = await call_tool(
            client,
            "checkr",
            "get_report",
            {"report_id": report_id, "include": ["motor_vehicle_report", "documents"]},
        )
        assert detail["status"] == "complete"
        assert detail["motor_vehicle_report"]["license_status"] == "valid"
        assert len(detail["documents"]) == 1


async def test_amadeus_mcp_end_to_end(make_client: Any) -> None:
    async with make_client("amadeus") as client:
        await assert_mcp_handshake(
            client,
            "amadeus",
            "amadeus://routes/inventory",
            "office_travel_planner",
            {"origin": "YYZ", "destination": "LHR"},
        )

        locs = await call_tool(client, "amadeus", "search_locations", {"keyword": "London"})
        assert any(loc["iataCode"] == "LHR" for loc in locs["data"])

        hotels = await call_tool(client, "amadeus", "search_hotels", {"city_code": "LON"})
        assert len(hotels["data"]) >= 1

        offers = await call_tool(
            client,
            "amadeus",
            "search_flight_offers",
            {
                "origin_location_code": "YYZ",
                "destination_location_code": "LHR",
                "departure_date": "2090-05-10",
                "adults": 1,
                "currency_code": "USD",
            },
        )
        assert len(offers["data"]) >= 1
        first_offer = offers["data"][0]

        priced = await call_tool(
            client,
            "amadeus",
            "price_flight_offer",
            {"flight_offers": [first_offer]},
        )
        assert len(priced["data"]["flightOffers"]) == 1

        order = await call_tool(
            client,
            "amadeus",
            "create_flight_order",
            {
                "flight_offer": first_offer,
                "travelers": [{"id": "1", "name": {"firstName": "MAYA", "lastName": "CHEN"}}],
            },
        )
        order_id = order["data"]["id"]
        assert order["data"]["type"] == "flight-order"

        fetched = await call_tool(client, "amadeus", "get_flight_order", {"order_id": order_id})
        assert fetched["data"]["id"] == order_id

        avail = await call_tool(client, "amadeus", "set_route_availability", {"route": "YYZLHR", "seats": 5})
        assert avail == {"route": "YYZLHR", "seats": 5}
