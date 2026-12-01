"""Version, permissions, atomic edits, and hierarchy invariants for MCP API additions."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from emulators.providers.notion.common import NEW
from emulators.providers.notion.seed import sid

from .conftest import delegated
from .test_workspace import KNOWLEDGE, create_page

VERSION = {"Notion-Version": "2026-03-11"}


async def test_template_pagination_and_query_exclusion(client: httpx.AsyncClient) -> None:
    client.headers.update(VERSION)
    source = sid("source", "clients")
    # Discover the source through the versioned database representation.
    db = (await client.get("/v1/databases/" + sid("database", "clients"))).json()
    source = db["data_sources"][0]["id"]
    first = (await client.get(f"/v1/data_sources/{source}/templates", params={"page_size": 1})).json()
    assert len(first["templates"]) == 1 and first["has_more"]
    second = (
        await client.get(
            f"/v1/data_sources/{source}/templates",
            params={"start_cursor": first["next_cursor"], "page_size": 1},
        )
    ).json()
    assert not second["has_more"] and second["next_cursor"] is None
    ids = {first["templates"][0]["id"], second["templates"][0]["id"]}
    assert len(ids) == 2 and first["templates"][0]["is_default"]
    rows = (await client.post(f"/v1/data_sources/{source}/query")).json()["results"]
    assert not ids.intersection(row["id"] for row in rows)
    bad = await client.get(f"/v1/data_sources/{source}/templates", params={"start_cursor": "invalid"})
    assert bad.status_code == 400


async def test_move_reparents_children_and_rejects_cycles(client: httpx.AsyncClient) -> None:
    client.headers.update(VERSION)
    parent = await create_page(client)
    child = await create_page(client, parent={"page_id": parent["id"]})
    invalid = await client.post(f"/v1/pages/{parent['id']}/move", json={"parent": {"page_id": child["id"]}})
    assert invalid.status_code == 400
    assert (await client.get("/v1/pages/" + parent["id"])).json()["parent"]["page_id"] == KNOWLEDGE
    moved = await client.post(f"/v1/pages/{child['id']}/move", json={"parent": {"page_id": KNOWLEDGE}})
    assert moved.json() == {"object": "page", "id": child["id"]}
    assert not (await client.get(f"/v1/blocks/{parent['id']}/children")).json()["results"]
    assert any(
        r["id"] == child["id"]
        for r in (await client.get(f"/v1/blocks/{KNOWLEDGE}/children")).json()["results"]
    )


async def test_markdown_round_trips_blocks_and_deprecated_edits(client: httpx.AsyncClient) -> None:
    client.headers.update(VERSION)
    page = await create_page(client)
    url = f"/v1/pages/{page['id']}/markdown"
    markdown = "# Notes\n\n**Bold** and [link](https://halcyonadvisory.example)\n\n- [x] Done\n\n```python\nx = 1\n```"
    response = await client.patch(
        url, json={"type": "replace_content", "replace_content": {"new_str": markdown}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["markdown"] == markdown
    children = (await client.get(f"/v1/blocks/{page['id']}/children")).json()["results"]
    assert children[1]["paragraph"]["rich_text"][0]["annotations"]["bold"]
    assert children[2]["to_do"]["checked"]
    insert = await client.patch(
        url,
        json={
            "type": "insert_content",
            "insert_content": {"content": "Intro", "position": {"type": "start"}},
        },
    )
    assert insert.json()["markdown"].startswith("Intro\n\n# Notes")
    replace = await client.patch(
        url,
        json={
            "type": "replace_content_range",
            "replace_content_range": {"content_range": "Intro...# Notes", "content": "# Revised"},
        },
    )
    assert replace.json()["markdown"].startswith("# Revised")
    old_version = await client.get(url, headers={"Notion-Version": NEW})
    assert old_version.status_code == 400
    denied = await delegated(client, "p001", scopes=["read_content"])
    forbidden = await client.patch(
        url, headers=denied, json={"type": "replace_content", "replace_content": {"new_str": "Denied"}}
    )
    assert forbidden.status_code in {403, 404}


@pytest.mark.parametrize(
    "edit",
    [
        {"type": "replace_content", "replace_content": {"new_str": None}},
        {
            "type": "update_content",
            "update_content": {"content_updates": [{"old_str": "absent", "new_str": "bad"}]},
        },
        {"type": "update_content", "update_content": {"content_updates": [False]}},
        {"type": "insert_content", "insert_content": {"content": "bad", "position": "start"}},
        {
            "type": "replace_content_range",
            "replace_content_range": {"content": "bad", "content_range": "absent...missing"},
        },
        {
            "type": "replace_content_range",
            "replace_content_range": {"content": "bad", "content_range": "Original...missing end marker"},
        },
    ],
)
async def test_invalid_markdown_edits_do_not_mutate_blocks(
    client: httpx.AsyncClient, edit: dict[str, Any]
) -> None:
    client.headers.update(VERSION)
    page = await create_page(
        client, children=[{"paragraph": {"rich_text": [{"text": {"content": "Original"}}]}}]
    )
    before = (await client.get(f"/v1/blocks/{page['id']}/children")).json()["results"]
    result = await client.patch(f"/v1/pages/{page['id']}/markdown", json=edit)
    assert result.status_code == 400, result.text
    assert (await client.get(f"/v1/blocks/{page['id']}/children")).json()["results"] == before


async def test_markdown_protects_nested_pages(client: httpx.AsyncClient) -> None:
    client.headers.update(VERSION)
    parent = await create_page(client)
    child = await create_page(client, parent={"page_id": parent["id"]})
    url = f"/v1/pages/{parent['id']}/markdown"
    denied = await client.patch(url, json={"type": "replace_content", "replace_content": {"new_str": ""}})
    assert denied.status_code == 400
    allowed = await client.patch(
        url,
        json={"type": "replace_content", "replace_content": {"new_str": "", "allow_deleting_content": True}},
    )
    assert allowed.status_code == 200
    assert (await client.get("/v1/pages/" + child["id"])).json()["archived"]


async def test_markdown_code_exceeding_one_rich_text_item(client: httpx.AsyncClient) -> None:
    client.headers.update(VERSION)
    page = await create_page(client)
    code = "x = 1\n" * 400
    markdown = "```python\n" + code.rstrip() + "\n```"
    response = await client.patch(
        f"/v1/pages/{page['id']}/markdown",
        json={"type": "replace_content", "replace_content": {"new_str": markdown}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["markdown"] == markdown
