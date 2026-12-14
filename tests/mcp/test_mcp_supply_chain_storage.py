"""End-to-end MCP 2025-03-26 JSON-RPC 2.0 tests for all 9 Supply Chain, Logistics & Storage providers."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from emulators.mcp.protocol import PROTOCOL_VERSION
from emulators.mcp.registry import discover_mcp_specs

PROVIDER_HOSTS: dict[str, str] = {
    "filesystem": "https://fs.halcyonadvisory.example",
    "s3": "https://s3.amazonaws.com",
    "sftp": "https://api.sftp.halcyonadvisory.example",
    "shipbob": "https://api.shipbob.com",
    "cin7": "https://inventory.dearsystems.com",
    "onfleet": "https://onfleet.com",
    "samsara": "https://api.samsara.com",
    "project44": "https://na12.api.project44.com",
    "easypost": "https://api.easypost.com",
}

EXPECTED_PARITY: dict[str, tuple[bool, str, bool]] = {
    # provider: (matchesOfficial, officialStatus, hasReference)
    "filesystem": (True, "official-matched", True),
    "s3": (True, "official-matched", True),
    "sftp": (False, "custom-full", False),
    "shipbob": (False, "custom-full", False),
    "cin7": (False, "custom-full", False),
    "onfleet": (False, "custom-full", False),
    "samsara": (False, "custom-full", False),
    "project44": (False, "custom-full", False),
    "easypost": (False, "custom-full", False),
}

EXPECTED_TOOLS: dict[str, set[str]] = {
    "filesystem": {
        "read_file",
        "read_text_file",
        "read_multiple_files",
        "write_file",
        "edit_file",
        "create_directory",
        "list_directory",
        "directory_tree",
        "move_file",
        "search_files",
        "get_file_info",
        "list_allowed_directories",
        "list_mounts",
        "mount_volume",
        "unmount_volume",
        "disk_usage",
    },
    "s3": {
        "list_buckets",
        "aws___call_aws",
        "create_bucket",
        "list_objects",
        "get_object",
        "put_object",
        "delete_object",
        "copy_object",
        "head_object",
        "list_object_versions",
        "presign_url",
    },
    "sftp": {
        "get_server_status",
        "list_host_keys",
        "list_users",
        "create_user",
        "list_folders",
        "create_folder",
        "list_user_files",
        "upload_user_file",
        "download_user_file",
        "list_events",
    },
    "shipbob": {
        "list_channels",
        "list_fulfillment_centers",
        "list_products",
        "list_inventory",
        "adjust_inventory",
        "list_receiving_orders",
        "create_receiving_order",
        "list_orders",
        "create_order",
        "estimate_order_shipping",
    },
    "cin7": {
        "list_locations",
        "list_products",
        "get_product_availability",
        "create_stock_adjustment",
        "list_stock_transfers",
        "create_stock_transfer",
        "list_purchases",
        "list_sales",
    },
    "onfleet": {
        "test_auth",
        "list_hubs",
        "list_teams",
        "list_workers",
        "find_workers_by_location",
        "list_tasks",
        "create_task",
        "auto_dispatch_team",
        "optimize_route",
        "list_route_plans",
    },
    "samsara": {
        "list_vehicles",
        "get_vehicle_locations",
        "get_vehicle_stats",
        "list_drivers",
        "get_hos_clocks",
        "list_addresses",
        "list_routes",
        "create_route",
    },
    "project44": {
        "list_shipments",
        "get_shipment_tracking",
        "get_shipment_eta",
        "post_tracking_event",
        "query_ltl_rates",
        "list_appointments",
        "create_appointment",
    },
    "easypost": {
        "list_trackers",
        "create_tracker",
        "get_tracker",
        "delete_tracker",
        "list_webhooks",
    },
}


async def _rpc(
    client: httpx.AsyncClient,
    base_url: str,
    method: str,
    params: dict[str, Any] | None = None,
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = await client.post(
        f"{base_url}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text}"
    body = resp.json()
    assert "error" not in body, f"JSON-RPC error on {method}: {body}"
    return body["result"]


async def _call_tool_text(
    client: httpx.AsyncClient,
    base_url: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    res = await _rpc(
        client,
        base_url,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        headers=headers,
    )
    assert res["isError"] is False, f"Tool '{name}' returned error: {res}"
    assert res["content"] and res["content"][0]["type"] == "text"
    return str(res["content"][0]["text"])


async def _call_tool_json(
    client: httpx.AsyncClient,
    base_url: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    text = await _call_tool_text(client, base_url, name, arguments, headers=headers)
    return json.loads(text)


async def _assert_standard_mcp_handshake(
    client: httpx.AsyncClient,
    provider: str,
    *,
    custom_resource_uri: str,
    prompt_name: str,
    prompt_args: dict[str, str],
) -> None:
    base = PROVIDER_HOSTS[provider]
    matches_official, official_status, has_ref = EXPECTED_PARITY[provider]

    # GET /_emulator/mcp descriptor
    info_resp = await client.get(f"{base}/_emulator/mcp")
    assert info_resp.status_code == 200
    info = info_resp.json()
    assert info["available"] is True
    assert info["provider"] == provider
    assert info["matchesOfficial"] is matches_official
    assert info["officialStatus"] == official_status
    if has_ref:
        assert isinstance(info["officialReference"], str) and info["officialReference"]
    else:
        assert info["officialReference"] is None

    # initialize
    init = await _rpc(client, base, "initialize", {"protocolVersion": PROTOCOL_VERSION})
    assert init["protocolVersion"] == PROTOCOL_VERSION
    si = init["serverInfo"]
    assert si["provider"] == provider
    assert si["matchesOfficial"] is matches_official
    assert si["officialStatus"] == official_status
    if has_ref:
        assert si["officialReference"]
    else:
        assert si["officialReference"] is None

    # tools/list
    tools_res = await _rpc(client, base, "tools/list")
    tool_names = {t["name"] for t in tools_res["tools"]}
    assert tool_names == EXPECTED_TOOLS[provider]

    # resources/list + resources/read (compatibility + custom live resource)
    res_list = await _rpc(client, base, "resources/list")
    uris = {r["uri"] for r in res_list["resources"]}
    compat_uri = f"emulators://{provider}/mcp-compatibility"
    assert compat_uri in uris
    assert custom_resource_uri in uris

    compat_read = await _rpc(client, base, "resources/read", {"uri": compat_uri})
    compat_data = json.loads(compat_read["contents"][0]["text"])
    assert compat_data["provider"] == provider
    assert compat_data["matchesOfficial"] is matches_official
    assert compat_data["officialStatus"] == official_status
    assert compat_data["toolCount"] == len(EXPECTED_TOOLS[provider])

    custom_read = await _rpc(client, base, "resources/read", {"uri": custom_resource_uri})
    assert custom_read["contents"][0]["uri"] == custom_resource_uri
    assert json.loads(custom_read["contents"][0]["text"])

    # prompts/list + prompts/get
    prompts_res = await _rpc(client, base, "prompts/list")
    prompt_names = {p["name"] for p in prompts_res["prompts"]}
    assert prompt_name in prompt_names

    prompt_get = await _rpc(client, base, "prompts/get", {"name": prompt_name, "arguments": prompt_args})
    assert prompt_get["messages"]
    assert prompt_get["messages"][0]["content"]["text"]


def test_discovery_includes_all_nine_supply_chain_storage_specs() -> None:
    specs = discover_mcp_specs()
    for provider in PROVIDER_HOSTS:
        assert provider in specs
        assert {t.name for t in specs[provider].tools} == EXPECTED_TOOLS[provider]


@pytest.mark.asyncio
async def test_mcp_filesystem_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["filesystem"]
    async with make_client("filesystem") as client:
        await _assert_standard_mcp_handshake(
            client,
            "filesystem",
            custom_resource_uri="filesystem://mounts",
            prompt_name="inspect_directory",
            prompt_args={"path": "/home/maya.chen"},
        )

        allowed = await _call_tool_json(client, base, "list_allowed_directories")
        assert "/" in allowed["allowedDirectories"]
        assert "/mnt/world" in allowed["allowedDirectories"]

        listing = await _call_tool_text(client, base, "list_directory", {"path": "/home/maya.chen"})
        assert "[FILE] README.txt" in listing

        readme = await _call_tool_text(client, base, "read_file", {"path": "/home/maya.chen/README.txt"})
        assert len(readme) > 0

        multi = await _call_tool_text(
            client,
            base,
            "read_multiple_files",
            {"paths": ["/etc/hostname", "/home/maya.chen/README.txt"]},
        )
        assert "halcyonadvisory-fs" in multi
        assert "/home/maya.chen/README.txt:" in multi

        tree = await _call_tool_json(client, base, "directory_tree", {"path": "/etc", "depth": 2})
        assert tree["type"] == "directory"
        assert any(c["name"] == "hostname" for c in tree.get("children", []))

        # Write, edit (dryRun + real), stat, search, move
        await _call_tool_json(client, base, "create_directory", {"path": "/tmp/mcp-demo/sub"})
        written = await _call_tool_json(
            client,
            base,
            "write_file",
            {"path": "/tmp/mcp-demo/sub/notes.txt", "content": "line one\nstatus: draft\n"},
        )
        assert written["path"] == "/tmp/mcp-demo/sub/notes.txt"

        dry_diff = await _call_tool_text(
            client,
            base,
            "edit_file",
            {
                "path": "/tmp/mcp-demo/sub/notes.txt",
                "edits": [{"oldText": "status: draft", "newText": "status: final"}],
                "dryRun": True,
            },
        )
        assert "-status: draft" in dry_diff and "+status: final" in dry_diff
        assert "status: draft" in await _call_tool_text(
            client, base, "read_file", {"path": "/tmp/mcp-demo/sub/notes.txt"}
        )

        await _call_tool_text(
            client,
            base,
            "edit_file",
            {
                "path": "/tmp/mcp-demo/sub/notes.txt",
                "edits": [{"oldText": "status: draft", "newText": "status: final"}],
            },
        )
        assert "status: final" in await _call_tool_text(
            client, base, "read_file", {"path": "/tmp/mcp-demo/sub/notes.txt", "tail": 1}
        )

        info = await _call_tool_json(client, base, "get_file_info", {"path": "/tmp/mcp-demo/sub/notes.txt"})
        assert info["isFile"] is True
        assert info["size"] > 0

        found = await _call_tool_json(
            client, base, "search_files", {"path": "/tmp/mcp-demo", "pattern": "*.txt"}
        )
        assert "/tmp/mcp-demo/sub/notes.txt" in found

        moved = await _call_tool_json(
            client,
            base,
            "move_file",
            {"source": "/tmp/mcp-demo/sub/notes.txt", "destination": "/tmp/mcp-demo/final.txt"},
        )
        assert moved["path"] == "/tmp/mcp-demo/final.txt"

        # Mount extensions
        mounts = await _call_tool_json(client, base, "list_mounts")
        assert any(m["target"] == "/tmp" for m in mounts["mounts"])

        mounted = await _call_tool_json(
            client,
            base,
            "mount_volume",
            {"target": "/mnt/mcp-scratch", "fstype": "tmpfs", "quota_bytes": 1048576},
        )
        assert mounted["target"] == "/mnt/mcp-scratch"

        df = await _call_tool_json(client, base, "disk_usage", {"path": "/mnt/mcp-scratch"})
        assert df["target"] == "/mnt/mcp-scratch"

        unmounted = await _call_tool_json(client, base, "unmount_volume", {"mount_id": mounted["id"]})
        assert unmounted["unmounted"]["target"] == "/mnt/mcp-scratch"


@pytest.mark.asyncio
async def test_mcp_s3_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["s3"]
    async with make_client("s3") as client:
        await _assert_standard_mcp_handshake(
            client,
            "s3",
            custom_resource_uri="s3://buckets",
            prompt_name="audit_bucket_objects",
            prompt_args={"bucket": "halcyon-documents"},
        )

        buckets = await _call_tool_json(client, base, "list_buckets")
        names = {b["name"] for b in buckets["buckets"]}
        assert {"halcyon-documents", "halcyon-edi-drops", "halcyon-archive"}.issubset(names)

        created = await _call_tool_json(client, base, "create_bucket", {"bucket": "halcyon-mcp-test"})
        assert created["bucket"] == "halcyon-mcp-test"

        put_res = await _call_tool_json(
            client,
            base,
            "put_object",
            {
                "bucket": "halcyon-mcp-test",
                "key": "inbound/order-42.json",
                "content": '{"order": 42}',
                "content_type": "application/json",
                "metadata": {"source": "mcp"},
                "tags": {"env": "test"},
            },
        )
        assert put_res["etag"]
        assert put_res["size"] == len('{"order": 42}')

        head = await _call_tool_json(
            client, base, "head_object", {"bucket": "halcyon-mcp-test", "key": "inbound/order-42.json"}
        )
        assert head["metadata"]["source"] == "mcp"
        assert head["tagging_count"] == 1

        got = await _call_tool_json(
            client, base, "get_object", {"bucket": "halcyon-mcp-test", "key": "inbound/order-42.json"}
        )
        assert got["content"] == '{"order": 42}'

        listed = await _call_tool_json(
            client, base, "list_objects", {"bucket": "halcyon-mcp-test", "prefix": "inbound/"}
        )
        assert any(o["key"] == "inbound/order-42.json" for o in listed["contents"])

        copied = await _call_tool_json(
            client,
            base,
            "copy_object",
            {
                "source_bucket": "halcyon-mcp-test",
                "source_key": "inbound/order-42.json",
                "destination_bucket": "halcyon-mcp-test",
                "destination_key": "archive/order-42.json",
            },
        )
        assert copied["etag"]

        versions = await _call_tool_json(
            client, base, "list_object_versions", {"bucket": "halcyon-archive", "prefix": "compliance/"}
        )
        assert len(versions["versions"]) >= 1

        presigned = await _call_tool_json(
            client,
            base,
            "presign_url",
            {"bucket": "halcyon-mcp-test", "key": "archive/order-42.json", "method": "GET", "expires": 300},
        )
        assert "X-Amz-Signature=" in presigned["url"]
        dl = await client.get(presigned["url"])
        assert dl.status_code == 200
        assert dl.text == '{"order": 42}'

        deleted = await _call_tool_json(
            client, base, "delete_object", {"bucket": "halcyon-mcp-test", "key": "archive/order-42.json"}
        )
        assert deleted["deleted"] is True


@pytest.mark.asyncio
async def test_mcp_sftp_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["sftp"]
    async with make_client("sftp") as client:
        await _assert_standard_mcp_handshake(
            client,
            "sftp",
            custom_resource_uri="sftp://status",
            prompt_name="provision_sftp_partner",
            prompt_args={"partner_name": "acme-freight"},
        )

        status = await _call_tool_json(client, base, "get_server_status")
        assert status["status"] == "ok"
        assert status["users_count"] >= 45

        keys = await _call_tool_json(client, base, "list_host_keys")
        assert len(keys["keys"]) >= 2

        users = await _call_tool_json(client, base, "list_users", {"username": "maya"})
        assert any(u["username"] == "maya.chen" for u in users)

        new_user = await _call_tool_json(
            client,
            base,
            "create_user",
            {"username": "mcp.partner", "password": "secret-pw", "description": "MCP test partner"},
        )
        assert new_user["username"] == "mcp.partner"

        folders = await _call_tool_json(client, base, "list_folders")
        assert any(f["name"] == "dropzone" for f in folders)

        new_folder = await _call_tool_json(
            client,
            base,
            "create_folder",
            {"name": "mcp-edi", "mapped_path": "/sftp/mcp-edi", "description": "MCP EDI drop"},
        )
        assert new_folder["name"] == "mcp-edi"

        uploaded = await _call_tool_json(
            client,
            base,
            "upload_user_file",
            {"username": "maya.chen", "path": "/mcp-upload.csv", "content": "sku,qty\nHAG-01,5\n"},
        )
        assert uploaded["path"] == "/mcp-upload.csv"

        user_files = await _call_tool_json(
            client, base, "list_user_files", {"username": "maya.chen", "path": "/"}
        )
        assert any(f["name"] == "mcp-upload.csv" for f in user_files)

        downloaded = await _call_tool_json(
            client, base, "download_user_file", {"username": "maya.chen", "path": "/mcp-upload.csv"}
        )
        assert "HAG-01,5" in downloaded["content"]

        events = await _call_tool_json(client, base, "list_events", {"username": "maya.chen", "limit": 20})
        assert any(e["action"] == "upload" for e in events)


@pytest.mark.asyncio
async def test_mcp_shipbob_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["shipbob"]
    async with make_client("shipbob") as client:
        await _assert_standard_mcp_handshake(
            client,
            "shipbob",
            custom_resource_uri="shipbob://fulfillment-centers",
            prompt_name="fulfillment_health_check",
            prompt_args={"fulfillment_center_id": "1"},
        )

        channels = await _call_tool_json(client, base, "list_channels")
        assert any(c["id"] == 1001 for c in channels)

        fcs = await _call_tool_json(client, base, "list_fulfillment_centers")
        assert len(fcs) == 4

        products = await _call_tool_json(client, base, "list_products", {"limit": 10})
        assert len(products) >= 1

        inventory = await _call_tool_json(client, base, "list_inventory", {"limit": 5})
        inv_id = inventory[0]["id"]
        before_onhand = inventory[0]["total_onhand_quantity"]

        adjusted = await _call_tool_json(
            client,
            base,
            "adjust_inventory",
            {
                "inventory_id": inv_id,
                "fulfillment_center_id": 1,
                "action": "add",
                "quantity": 10,
                "reason": "MCP cycle restock",
            },
        )
        assert adjusted["total_onhand_quantity"] == before_onhand + 10

        wros = await _call_tool_json(client, base, "list_receiving_orders")
        assert len(wros) >= 4

        new_wro = await _call_tool_json(
            client,
            base,
            "create_receiving_order",
            {
                "fulfillment_center_id": 1,
                "purchase_order_number": "PO-MCP-9001",
                "inventory_quantities": [{"inventory_id": inv_id, "expected_quantity": 25}],
            },
        )
        assert new_wro["purchase_order_number"] == "PO-MCP-9001"
        assert new_wro["status"] == "Awaiting"

        orders = await _call_tool_json(client, base, "list_orders", {"limit": 5})
        assert len(orders) >= 1

        estimate = await _call_tool_json(
            client,
            base,
            "estimate_order_shipping",
            {
                "products": [{"id": products[0]["id"], "quantity": 2}],
                "recipient": {"address": {"country": "US", "state": "NY", "zip_code": "10001"}},
            },
        )
        assert len(estimate["estimates"]) == 3

        created_order = await _call_tool_json(
            client,
            base,
            "create_order",
            {
                "reference_id": "MCP-ORD-1001",
                "recipient": {
                    "name": "Northwind Receiving",
                    "address": {
                        "address1": "100 Main St",
                        "city": "New York",
                        "state": "NY",
                        "zip_code": "10001",
                        "country": "US",
                    },
                },
                "products": [{"id": products[0]["id"], "quantity": 1}],
            },
        )
        assert created_order["reference_id"] == "MCP-ORD-1001"


@pytest.mark.asyncio
async def test_mcp_cin7_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["cin7"]
    async with make_client("cin7") as client:
        await _assert_standard_mcp_handshake(
            client,
            "cin7",
            custom_resource_uri="cin7://locations",
            prompt_name="reconcile_warehouse_stock",
            prompt_args={"location": "Toronto (HQ) Fulfillment Center"},
        )

        locs = await _call_tool_json(client, base, "list_locations")
        assert locs["Total"] == 4
        from_loc = locs["LocationList"][0]["Name"]
        to_loc = locs["LocationList"][1]["Name"]

        products = await _call_tool_json(client, base, "list_products", {"limit": 5})
        sku = products["Products"][0]["SKU"]

        avail = await _call_tool_json(
            client, base, "get_product_availability", {"sku": sku, "location": from_loc}
        )
        assert avail["Total"] >= 1
        before_on_hand = avail["ProductAvailabilityList"][0]["OnHand"]

        adj = await _call_tool_json(
            client,
            base,
            "create_stock_adjustment",
            {
                "status": "COMPLETED",
                "location": from_loc,
                "reference": "MCP-ADJ-01",
                "lines": [{"SKU": sku, "Adjustment": 5, "Comment": "MCP test"}],
            },
        )
        assert adj["Status"] == "COMPLETED"

        avail_after = await _call_tool_json(
            client, base, "get_product_availability", {"sku": sku, "location": from_loc}
        )
        assert avail_after["ProductAvailabilityList"][0]["OnHand"] == before_on_hand + 5

        transfers = await _call_tool_json(client, base, "list_stock_transfers")
        assert transfers["Total"] >= 1

        new_transfer = await _call_tool_json(
            client,
            base,
            "create_stock_transfer",
            {
                "from_location": from_loc,
                "to_location": to_loc,
                "status": "DRAFT",
                "reference": "MCP-TR-01",
                "lines": [{"SKU": sku, "TransferQuantity": 2}],
            },
        )
        assert new_transfer["Status"] == "DRAFT"
        assert new_transfer["Reference"] == "MCP-TR-01"

        purchases = await _call_tool_json(client, base, "list_purchases", {"limit": 5})
        assert purchases["Total"] >= 8

        sales = await _call_tool_json(client, base, "list_sales", {"limit": 5})
        assert sales["Total"] >= 20


@pytest.mark.asyncio
async def test_mcp_onfleet_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["onfleet"]
    async with make_client("onfleet") as client:
        await _assert_standard_mcp_handshake(
            client,
            "onfleet",
            custom_resource_uri="onfleet://teams",
            prompt_name="plan_regional_dispatch",
            prompt_args={"team_name": "Toronto Metro Fleet"},
        )

        auth_res = await _call_tool_json(client, base, "test_auth")
        assert "Halcyon Advisory Group" in str(auth_res)

        hubs = await _call_tool_json(client, base, "list_hubs")
        assert len(hubs) == 4
        tor_hub = hubs[0]

        teams = await _call_tool_json(client, base, "list_teams")
        assert len(teams) == 4
        team_id = teams[0]["id"]

        workers = await _call_tool_json(client, base, "list_workers", {"teams": [team_id]})
        assert len(workers) >= 1

        nearby = await _call_tool_json(
            client,
            base,
            "find_workers_by_location",
            {
                "longitude": tor_hub["location"][0],
                "latitude": tor_hub["location"][1],
                "radius": 50000,
            },
        )
        assert len(nearby["workers"]) >= 1

        tasks = await _call_tool_json(client, base, "list_tasks", {"from_ms": 0})
        assert len(tasks["tasks"]) >= 24

        created_task = await _call_tool_json(
            client,
            base,
            "create_task",
            {
                "destination": {
                    "address": {
                        "number": "200",
                        "street": "King St W",
                        "city": "Toronto",
                        "state": "ON",
                        "postalCode": "M5H 3T4",
                        "country": "Canada",
                    },
                    "location": [-79.386, 43.647],
                },
                "recipients": [{"name": "MCP Recipient", "phone": "+14165550199"}],
                "notes": "MCP dispatch test",
                "container": {"type": "TEAM", "team": team_id},
            },
        )
        assert created_task["id"]
        assert created_task["state"] == 0

        opt = await _call_tool_json(
            client,
            base,
            "optimize_route",
            {"tasks": [created_task["id"]], "team": team_id},
        )
        assert "route" in opt or "orderedTasks" in opt or "stops" in opt

        dispatched = await _call_tool_json(
            client,
            base,
            "auto_dispatch_team",
            {"team_id": team_id, "tasks": [created_task["id"]]},
        )
        assert dispatched

        plans = await _call_tool_json(client, base, "list_route_plans")
        assert len(plans) >= 2


@pytest.mark.asyncio
async def test_mcp_samsara_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["samsara"]
    async with make_client("samsara") as client:
        await _assert_standard_mcp_handshake(
            client,
            "samsara",
            custom_resource_uri="samsara://vehicles",
            prompt_name="fleet_compliance_briefing",
            prompt_args={},
        )

        vehicles = await _call_tool_json(client, base, "list_vehicles")
        assert len(vehicles["data"]) == 12
        veh_id = vehicles["data"][0]["id"]

        locs = await _call_tool_json(client, base, "get_vehicle_locations", {"vehicle_ids": [veh_id]})
        assert len(locs["data"]) == 1
        assert "location" in locs["data"][0]

        stats = await _call_tool_json(
            client,
            base,
            "get_vehicle_stats",
            {"types": ["gps", "fuelPercents", "engineStates"], "vehicle_ids": [veh_id]},
        )
        assert len(stats["data"]) == 1
        assert "gps" in stats["data"][0]

        drivers = await _call_tool_json(client, base, "list_drivers")
        assert len(drivers["data"]) == 12
        driver_id = drivers["data"][0]["id"]

        hos = await _call_tool_json(client, base, "get_hos_clocks", {"driver_ids": [driver_id]})
        assert len(hos["data"]) == 1
        assert "clocks" in hos["data"][0]

        addrs = await _call_tool_json(client, base, "list_addresses")
        assert len(addrs["data"]) >= 28
        addr_id = addrs["data"][0]["id"]

        routes = await _call_tool_json(client, base, "list_routes")
        assert len(routes["data"]) >= 4

        created_route = await _call_tool_json(
            client,
            base,
            "create_route",
            {
                "name": "MCP Express Route",
                "vehicle_id": veh_id,
                "driver_id": driver_id,
                "stops": [{"addressId": addr_id, "name": "Depot Pickup"}],
            },
        )
        assert created_route["data"]["name"] == "MCP Express Route"


@pytest.mark.asyncio
async def test_mcp_project44_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["project44"]
    async with make_client("project44") as client:
        await _assert_standard_mcp_handshake(
            client,
            "project44",
            custom_resource_uri="project44://shipments",
            prompt_name="shipment_exception_triage",
            prompt_args={"mode": "LTL"},
        )

        shipments = await _call_tool_json(client, base, "list_shipments", {"size": 10})
        assert shipments["totalCount"] == 20
        sid = shipments["results"][0]["id"]

        tracking = await _call_tool_json(client, base, "get_shipment_tracking", {"shipment_id": sid})
        assert tracking["shipmentId"] == sid
        assert "events" in tracking

        eta = await _call_tool_json(client, base, "get_shipment_eta", {"shipment_id": sid})
        assert eta["shipmentId"] == sid
        assert "delayRisk" in eta

        posted = await _call_tool_json(
            client,
            base,
            "post_tracking_event",
            {
                "shipment_id": sid,
                "event_type": "IN_TRANSIT",
                "latitude": 43.25,
                "longitude": -79.87,
                "description": "MCP checkpoint telemetry",
            },
        )
        assert posted["eventType"] == "IN_TRANSIT"

        rates = await _call_tool_json(
            client,
            base,
            "query_ltl_rates",
            {
                "origin_address": {
                    "city": "Toronto",
                    "state": "ON",
                    "postalCode": "M5V 2T6",
                    "country": "CA",
                },
                "destination_address": {
                    "city": "New York",
                    "state": "NY",
                    "postalCode": "10001",
                    "country": "US",
                },
                "line_items": [{"totalWeight": 1200, "freightClass": "70", "packagingType": "PALLET"}],
            },
        )
        assert len(rates["rateQuotes"]) >= 4

        appts = await _call_tool_json(client, base, "list_appointments")
        assert appts["totalCount"] >= 8

        created_appt = await _call_tool_json(
            client,
            base,
            "create_appointment",
            {
                "warehouse_id": "wh-01",
                "dock_door": "DOCK-06",
                "start_date_time": "2026-10-20T14:00:00Z",
                "end_date_time": "2026-10-20T15:00:00Z",
                "appointment_type": "OUTBOUND",
                "shipment_id": sid,
                "carrier_scac": "ODFL",
                "notes": "MCP scheduled dock slot",
            },
        )
        assert created_appt["dockDoor"] == "DOCK-06"
        assert created_appt["status"] == "SCHEDULED"


@pytest.mark.asyncio
async def test_mcp_easypost_end_to_end(make_client) -> None:
    base = PROVIDER_HOSTS["easypost"]
    async with make_client("easypost") as client:
        await _assert_standard_mcp_handshake(
            client,
            "easypost",
            custom_resource_uri="easypost://trackers",
            prompt_name="track_parcel_exceptions",
            prompt_args={"carrier": "USPS"},
        )

        trackers = await _call_tool_json(client, base, "list_trackers", {"page_size": 10})
        assert len(trackers["trackers"]) == 10
        assert trackers["has_more"] is True

        created = await _call_tool_json(
            client,
            base,
            "create_tracker",
            {"tracking_code": "EZ2000000002", "carrier": "USPS"},
        )
        assert created["id"].startswith("trk_")
        assert created["status"] == "in_transit"

        fetched = await _call_tool_json(client, base, "get_tracker", {"tracker_id": created["id"]})
        assert fetched["id"] == created["id"]

        deleted = await _call_tool_json(client, base, "delete_tracker", {"tracker_id": created["id"]})
        assert deleted["success"] is True

        hooks = await _call_tool_json(client, base, "list_webhooks")
        assert "webhooks" in hooks
