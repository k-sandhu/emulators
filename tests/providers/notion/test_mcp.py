"""Exercise all 24 tools through the unmodified Notion MCP npm package."""

from __future__ import annotations

import json

import pytest

from tests.mcp_tools import MCP
from tests.mcp_tools import mcp_gateway as mcp_gateway
from tests.mcp_tools import official_mcp as official_mcp


@pytest.mark.sdk
@pytest.mark.parametrize("official_mcp", ["notion"], indirect=True)
def test_all_notion_tools(official_mcp: MCP) -> None:
    m = official_mcp
    users = m.call("get-users")["results"]
    assert m.call("get-user", user_id=users[0]["id"])["id"] == users[0]["id"]
    assert m.call("get-self")["type"] == "bot"
    parent = m.call("post-search", filter={"value": "page", "property": "object"})["results"][0]
    source = m.call("post-search", filter={"value": "data_source", "property": "object"})["results"][0]
    source = m.call("retrieve-a-data-source", data_source_id=source["id"])
    database = m.call("retrieve-a-database", database_id=source["parent"]["database_id"])
    created = m.call(
        "create-a-data-source",
        parent=json.dumps({"database_id": database["id"]}),
        properties={"Name": {"title": {}}},
        title=[{"text": {"content": "MCP tasks"}}],
    )
    updated = m.call(
        "update-a-data-source",
        data_source_id=created["id"],
        properties={"State": {"select": {"options": [{"name": "Ready"}]}}},
    )
    assert "State" in updated["properties"]
    assert "templates" in m.call("list-data-source-templates", data_source_id=created["id"])
    assert m.call("query-data-source", data_source_id=created["id"])["results"] == []
    page = m.call(
        "post-page",
        parent={"page_id": parent["id"]},
        properties={"title": {"title": [{"text": {"content": "MCP lifecycle"}}]}},
    )
    page_id = page["id"]
    m.call("patch-page", page_id=page_id, icon={"type": "emoji", "emoji": "📎"})
    assert m.call("retrieve-a-page", page_id=page_id)["icon"]["emoji"] == "📎"
    prop = m.call("retrieve-a-page-property", page_id=page_id, property_id="title")
    assert prop["results"][0]["title"]["plain_text"] == "MCP lifecycle"
    blocks = m.call(
        "patch-block-children",
        block_id=page_id,
        children=[{"type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": "Before"}}]}}],
    )
    block_id = blocks["results"][0]["id"]
    assert m.call("retrieve-a-block", block_id=block_id)["parent"]["page_id"] == page_id
    m.call("update-a-block", block_id=block_id, paragraph={"rich_text": [{"text": {"content": "After"}}]})
    assert (
        m.call("get-block-children", block_id=page_id)["results"][0]["paragraph"]["rich_text"][0][
            "plain_text"
        ]
        == "After"
    )
    comment = m.call(
        "create-a-comment",
        parent={"page_id": page_id},
        rich_text=[{"text": {"content": "Reviewed"}}],
        **{"Notion-Version": "2025-09-03"},
    )
    assert m.call("retrieve-a-comment", block_id=page_id)["results"][0]["id"] == comment["id"]
    assert m.call("delete-a-block", block_id=block_id)["archived"]
    m.call("move-page", page_id=page_id, parent={"type": "page_id", "page_id": parent["id"]})
    assert m.call("retrieve-a-page", page_id=page_id)["parent"]["page_id"] == parent["id"]
    version = {"Notion-Version": "2026-03-11"}
    m.call(
        "update-page-markdown",
        page_id=page_id,
        type="replace_content",
        replace_content={"new_str": "# MCP notes\n\nFirst draft"},
        **version,
    )
    updated = m.call(
        "update-page-markdown",
        page_id=page_id,
        type="update_content",
        update_content={"content_updates": [{"old_str": "First draft", "new_str": "Reviewed draft"}]},
        **version,
    )
    assert "Reviewed draft" in updated["markdown"]
    assert m.call("retrieve-page-markdown", page_id=page_id, **version)["markdown"] == updated["markdown"]
    children = m.call("get-block-children", block_id=page_id)["results"]
    assert children[0]["type"] == "heading_1"
    assert children[1]["paragraph"]["rich_text"][0]["plain_text"] == "Reviewed draft"
    m.complete()
