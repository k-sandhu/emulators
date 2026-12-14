"""Client tool names must reach a real local API, including writes and subsequent reads."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest


async def rpc(client: httpx.AsyncClient, provider: str, name: str, /, **arguments: Any) -> Any:
    response = await client.post(
        f"https://mcp.{provider}.emulators.local/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    result = response.json()
    assert "result" in result, result
    assert not result["result"]["isError"], result
    text = result["result"]["content"][0]["text"]
    try:
        return json.loads(text)
    except ValueError:
        return text


@pytest.mark.parametrize(
    ("provider", "name", "args"),
    [
        ("alpaca", "get_account_config", {}),
        ("alphavantage", "GLOBAL_QUOTE", {"symbol": "HAG001"}),
        ("alphavantage", "TIME_SERIES_DAILY", {"symbol": "HAG001"}),
        ("alphavantage", "TIME_SERIES_DAILY_ADJUSTED", {"symbol": "HAG001"}),
        ("alphavantage", "SYMBOL_SEARCH", {"keywords": "Northwind"}),
        ("alphavantage", "CURRENCY_EXCHANGE_RATE", {"from_currency": "USD", "to_currency": "CAD"}),
        ("filesystem", "read_text_file", {"path": "/home/maya.chen/README.txt", "head": 1}),
        ("s3", "aws___call_aws", {"cli_command": "aws s3api list-buckets"}),
        ("square", "make_api_request", {"method": "GET", "path": "/v2/locations"}),
        ("salesforce", "find", {"search": "FIND {Northwind} IN ALL FIELDS RETURNING Account(Id, Name)"}),
        ("google", "list_events", {}),
        ("google", "search_files", {"query": "Northwind"}),
        (
            "microsoft",
            "mcp_MailTools_graph_mail_sendMail",
            {
                "message": {
                    "subject": "Review",
                    "body": {"contentType": "Text", "content": "Agenda"},
                    "toRecipients": [
                        {"emailAddress": {"address": "eleanor.whitfield@halcyonadvisory.example"}}
                    ],
                }
            },
        ),
    ],
)
async def test_client_tools(provider: str, name: str, args: dict[str, Any], make_client: Any) -> None:
    async with make_client(provider) as client:
        assert await rpc(client, provider, name, **args)


async def test_stripe_routes(make_client: Any) -> None:
    async with make_client("stripe") as client:
        assert await rpc(client, "stripe", "stripe_api_search", query="customer")
        created = await rpc(
            client,
            "stripe",
            "stripe_api_write",
            method="POST",
            path="/v1/customers",
            body={"name": "Halcyon"},
        )
        customer = await rpc(client, "stripe", "stripe_api_read", path="/v1/customers/" + created["id"])
        assert customer["name"] == "Halcyon"
        for path in ("https://outside.example", "/v1/../_emulator/reset", "/v1/%2e%2e/tokens"):
            response = await client.post(
                "https://mcp.stripe.emulators.local/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "stripe_api_read", "arguments": {"path": path}},
                },
            )
            assert response.json()["result"]["isError"]


async def test_box_versions(make_client: Any) -> None:
    async with make_client("box") as client:
        upload = await rpc(
            client, "box", "box_upload_file", parent_id="0", name="Parity.txt", content="hello"
        )
        versions = await rpc(client, "box", "box_list_file_versions", file_id=upload["entries"][0]["id"])
        assert "entries" in versions


async def test_slack_upload(make_client: Any) -> None:
    async with make_client("slack") as client:
        channels = await rpc(client, "slack", "slack_list_channels")
        channel = next(c["id"] for c in channels["channels"] if c["name"] == "general")
        assert (await rpc(client, "slack", "slack_send_message", channel=channel, text="Local upload"))["ok"]
        pending = await rpc(client, "slack", "slack_get_file_upload_url", filename="test.txt", length=4)
        response = await client.post(pending["upload_url"], content=b"test")
        assert response.is_success
        finished = await rpc(
            client,
            "slack",
            "slack_complete_file_upload",
            files=[{"id": pending["file_id"]}],
            channel_id=channel,
        )
        assert finished["files"][0]["id"] == pending["file_id"]


async def test_github_issue_methods(make_client: Any) -> None:
    async with make_client("github") as client:
        repo = {"owner": "halcyonadvisory", "repo": "halcyon-platform"}
        created = await rpc(client, "github", "issue_write", **repo, method="create", title="Follow up")
        reference = {**repo, "issue_number": created["number"]}
        await rpc(client, "github", "issue_write", **reference, method="update", state="closed")
        assert (await rpc(client, "github", "issue_read", **reference, method="get"))["state"] == "closed"


async def test_linear_date_filter(make_client: Any) -> None:
    async with make_client("linear") as client:
        assert not (await rpc(client, "linear", "list_issues", completedAt="2100-01-01T00:00:00Z"))["nodes"]
        old = await rpc(client, "linear", "list_issues", completedAt={"gte": "2000-01-01T00:00:00Z"})
        assert old["nodes"] and all(n["completedAt"] for n in old["nodes"])


async def test_asana_task_roundtrip(make_client: Any) -> None:
    async with make_client("asana") as client:
        ws = (await rpc(client, "asana", "asana_list_workspaces"))["data"][0]["gid"]
        project = (await rpc(client, "asana", "asana_get_projects", workspace=ws))["data"][0]["gid"]
        task = await rpc(client, "asana", "create_task", projects=[project], name="Client checklist")
        gid = task["data"]["gid"]
        await rpc(client, "asana", "update_task", task_gid=gid, completed=True)
        assert (await rpc(client, "asana", "get_task", task_gid=gid))["data"]["completed"]
        assert (await rpc(client, "asana", "get_tasks", project_gid=project))["data"]
        assert (await rpc(client, "asana", "search_objects", query="Client checklist", project_gid=project))[
            "data"
        ]


async def test_workspace_clients(make_client: Any) -> None:
    async with make_client("hubspot") as client:
        matches = await rpc(
            client, "hubspot", "search_crm_objects", object_type="companies", query="Northwind"
        )
        ids = [matches["results"][0]["id"]]
        records = await rpc(client, "hubspot", "get_crm_objects", object_type="companies", object_ids=ids)
        assert records["results"][0]["id"] == ids[0]
    async with make_client("google") as client:
        messages = await rpc(client, "google", "gmail_list_messages")
        message_id = messages["messages"][0]["id"]
        assert (await rpc(client, "google", "get_message", messageId=message_id))["id"] == message_id
