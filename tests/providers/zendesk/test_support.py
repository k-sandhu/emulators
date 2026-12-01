from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.anyio
async def test_ticket_cursor_comments_visibility_and_reset(make_client: Any) -> None:
    base = "https://halcyon.zendesk.com/api/v2"
    async with make_client("zendesk") as client:
        token = (
            await client.post("https://halcyon.zendesk.com/_emulator/tokens", json={"user": "p001"})
        ).json()["access_token"]
        response = await client.get(
            base + "/tickets.json?page[size]=2", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        page = response.json()
        assert len(page["tickets"]) == 2
        assert page["meta"]["has_more"]
        next_page = await client.get(
            base + "/tickets.json?page[size]=2&page[after]=" + page["meta"]["after_cursor"],
            headers={"Authorization": f"Bearer {token}"},
        )
        assert next_page.status_code == 200
        user_rows = (await client.get("https://halcyon.zendesk.com/_emulator/state/users")).json()["records"]
        requester_id = next(row["id"] for row in user_rows if row["_world"] == "c001-1")
        ticket_rows = (await client.get("https://halcyon.zendesk.com/_emulator/state/tickets")).json()[
            "records"
        ]
        ticket = next(row for row in ticket_rows if row["requester_id"] == requester_id)
        comments = await client.get(
            f"{base}/tickets/{ticket['id']}/comments.json", headers={"Authorization": f"Bearer {token}"}
        )
        assert comments.status_code == 200
        assert any(not comment["public"] for comment in comments.json()["comments"])

        external = (
            await client.post("https://halcyon.zendesk.com/_emulator/tokens", json={"user": "c001-1"})
        ).json()["access_token"]
        hidden = await client.get(
            f"{base}/tickets/{ticket['id']}/comments.json", headers={"Authorization": f"Bearer {external}"}
        )
        assert hidden.status_code == 403
        request_response = await client.get(
            f"{base}/requests/{ticket['id']}.json", headers={"Authorization": f"Bearer {external}"}
        )
        assert request_response.status_code == 200
        assert "assignee_id" not in request_response.json()["request"]
        request_comments = await client.get(
            f"{base}/requests/{ticket['id']}/comments.json", headers={"Authorization": f"Bearer {external}"}
        )
        assert request_comments.status_code == 200
        assert all(comment["public"] for comment in request_comments.json()["comments"])
        other_user = (
            await client.post("https://halcyon.zendesk.com/_emulator/tokens", json={"user": "c004-1"})
        ).json()["access_token"]
        denied = await client.get(
            f"{base}/requests/{ticket['id']}.json", headers={"Authorization": f"Bearer {other_user}"}
        )
        assert denied.status_code == 404
        agent_comments = await client.get(
            f"{base}/tickets/{ticket['id']}/comments.json", headers={"Authorization": f"Bearer {token}"}
        )
        assert any(not comment["public"] for comment in agent_comments.json()["comments"])
        reset = await client.post("https://halcyon.zendesk.com/_emulator/reset")
        assert reset.status_code == 200


@pytest.mark.anyio
async def test_ticket_create_update_and_incremental_export(make_client: Any) -> None:
    base = "https://halcyon.zendesk.com/api/v2"
    async with make_client("zendesk") as client:
        auth = ("eleanor.whitfield@halcyonadvisory.example/token", "zendesk-dev-token")
        created = await client.post(
            base + "/tickets.json",
            auth=auth,
            json={
                "ticket": {"subject": "API contract", "comment": {"body": "Public detail", "public": True}}
            },
        )
        assert created.status_code == 201
        ticket_id = created.json()["ticket"]["id"]
        updated = await client.put(
            f"{base}/tickets/{ticket_id}.json",
            auth=auth,
            json={"ticket": {"status": "pending", "comment": {"body": "Internal note", "public": False}}},
        )
        assert updated.status_code == 200
        export = await client.get(
            base.replace("/api/v2", "/api/v2/incremental/tickets/cursor.json")
            + "?per_page=1&start_time=1792000000",
            auth=auth,
        )
        assert export.status_code == 200
        assert "end_of_stream" in export.json()
        if export.json()["after_cursor"]:
            next_export = await client.get(
                base.replace("/api/v2", "/api/v2/incremental/tickets/cursor.json")
                + "?per_page=1&cursor="
                + export.json()["after_cursor"],
                auth=auth,
            )
            assert next_export.status_code == 200


@pytest.mark.anyio
async def test_end_user_cannot_use_tickets_endpoint(make_client: Any) -> None:
    async with make_client("zendesk") as client:
        token = (
            await client.post("https://halcyon.zendesk.com/_emulator/tokens", json={"user": "c001-1"})
        ).json()["access_token"]
        response = await client.get(
            "https://halcyon.zendesk.com/api/v2/tickets.json",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 403
