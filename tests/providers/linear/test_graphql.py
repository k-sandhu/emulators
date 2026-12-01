from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.anyio
async def test_graphql_aliases_connections_and_visibility(make_client: Any) -> None:
    endpoint = "https://api.linear.app/graphql"
    async with make_client("linear") as client:
        minted = await client.post("https://api.linear.app/_emulator/tokens", json={"user": "p001"})
        headers = {"Authorization": f"Bearer {minted.json()['access_token']}"}
        query = "query Viewer($first: Int) { me: viewer { id name email } teams(first: $first) { nodes { id key name } pageInfo { hasNextPage endCursor } } }"
        response = await client.post(
            endpoint, headers=headers, json={"query": query, "variables": {"first": 2}}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["data"]["me"]["email"].endswith("@halcyonadvisory.example")
        assert len(body["data"]["teams"]["nodes"]) <= 2
        raw = await client.post(
            endpoint, headers={"Authorization": "lin_api_p001"}, json={"query": "{ viewer { id } }"}
        )
        assert raw.status_code == 200
        assert raw.json()["data"]["viewer"]["id"]
        for authorization in ("lin_api_unknown", "Bearer lin_api_unknown"):
            invalid = await client.post(
                endpoint, headers={"Authorization": authorization}, json={"query": "{ viewer { id } }"}
            )
            assert invalid.status_code == 401

        issues = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "query { issues(first: 1) { nodes { id identifier title team { key } } pageInfo { hasNextPage endCursor } } }"
            },
        )
        assert issues.status_code == 200
        assert issues.json()["data"]["issues"]["nodes"]
        page = issues.json()["data"]["issues"]["pageInfo"]
        if page["hasNextPage"]:
            next_page = await client.post(
                endpoint,
                headers=headers,
                json={
                    "query": "query($first: Int, $after: String) { issues(first: $first, after: $after) { nodes { id } pageInfo { hasNextPage endCursor } } }",
                    "variables": {"first": 1, "after": page["endCursor"]},
                },
            )
            assert next_page.status_code == 200
        filtered = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "query($filter: IssueFilter) { issues(filter: $filter) { nodes { id title } } }",
                "variables": {"filter": {"title": {"contains": "Support"}}},
            },
        )
        assert filtered.status_code == 200
        assert all("support" in row["title"].lower() for row in filtered.json()["data"]["issues"]["nodes"])


@pytest.mark.anyio
async def test_issue_mutations_errors_and_reset(make_client: Any) -> None:
    endpoint = "https://api.linear.app/graphql"
    async with make_client("linear") as client:
        token = (await client.post("https://api.linear.app/_emulator/tokens", json={"user": "p001"})).json()[
            "access_token"
        ]
        headers = {"Authorization": f"Bearer {token}"}
        teams = await client.post(
            endpoint, headers=headers, json={"query": "{ teams(first: 1) { nodes { id } } }"}
        )
        team_id = teams.json()["data"]["teams"]["nodes"][0]["id"]
        create = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "mutation Create($input: IssueCreateInput!) { issueCreate(input: $input) { success issue { id title } } }",
                "variables": {"input": {"teamId": team_id, "title": "Created from test"}},
            },
        )
        assert create.status_code == 200
        assert create.json()["data"]["issueCreate"]["success"]
        issue_id = create.json()["data"]["issueCreate"]["issue"]["id"]
        update = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "mutation($id: ID!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success issue { id title } } }",
                "variables": {"id": issue_id, "input": {"title": "Updated from test", "priority": 1}},
            },
        )
        assert update.json()["data"]["issueUpdate"]["success"]
        assert update.json()["data"]["issueUpdate"]["issue"]["title"] == "Updated from test"
        comment = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "mutation($input: CommentCreateInput!) { commentCreate(input: $input) { success comment { body } } }",
                "variables": {"input": {"issueId": issue_id, "body": "Looks good"}},
            },
        )
        assert comment.json()["data"]["commentCreate"]["success"]
        unsupported = await client.post(
            endpoint, headers=headers, json={"query": "{ projects { nodes { id } } }"}
        )
        assert unsupported.status_code == 200
        assert unsupported.json()["errors"][0]["extensions"]["code"] == "GRAPHQL_VALIDATION_FAILED"
        malformed = await client.post(endpoint, headers=headers, content=b"not-json")
        assert malformed.status_code == 400
        invalid_variables = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "query($first: Int) { issues(first: $first) { nodes { id } } }",
                "variables": {"first": "nope"},
            },
        )
        assert invalid_variables.status_code == 200
        assert invalid_variables.json()["errors"][0]["extensions"]["code"] == "BAD_USER_INPUT"
        state = await client.get("https://api.linear.app/_emulator/state/teams")
        private = next(
            team for team in state.json()["records"] if team["private"] and "usr_" not in team["members"][:1]
        )
        denied = await client.post(
            endpoint,
            headers=headers,
            json={
                "query": "query($id: ID!) { team(id: $id) { id } }",
                "variables": {"id": private["id"]},
            },
        )
        assert denied.status_code == 200
        assert denied.json()["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        before_reset = await client.post(
            endpoint,
            headers=headers,
            json={"query": "query($id: ID!) { issue(id: $id) { id } }", "variables": {"id": issue_id}},
        )
        assert before_reset.json()["data"]["issue"]["id"] == issue_id
        reset = await client.post("https://api.linear.app/_emulator/reset")
        assert reset.status_code == 200
        token_after_reset = (
            await client.post("https://api.linear.app/_emulator/tokens", json={"user": "p001"})
        ).json()["access_token"]
        after_reset = await client.post(
            endpoint,
            headers={"Authorization": f"Bearer {token_after_reset}"},
            json={"query": "query($id: ID!) { issue(id: $id) { id } }", "variables": {"id": issue_id}},
        )
        assert after_reset.json()["errors"][0]["extensions"]["code"] == "FORBIDDEN"
