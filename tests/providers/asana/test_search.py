from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest

from emulators.core.clock import parse_instant
from emulators.providers.asana.common import gid

from .conftest import BASE, project, task, workspace

CONTROL = "https://app.asana.com/_emulator"
ARJUN = {"Authorization": "Bearer asana-dev-p035"}
MAYA_GID, ARJUN_GID = gid("user", "p018"), gid("user", "p035")
MAYA_EMAIL, ARJUN_EMAIL = "maya.chen@halcyonadvisory.example", "arjun.mehta@halcyonadvisory.example"


async def search(
    client: httpx.AsyncClient, params: dict[str, Any], headers: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    wid = await workspace(client)
    response = await client.get(BASE + f"/workspaces/{wid}/tasks/search", params=params, headers=headers)
    assert response.status_code == 200, response.text
    # Search answers with one bounded page: there is never a next_page member.
    assert set(response.json()) == {"data"}
    return response.json()["data"]


async def typeahead(
    client: httpx.AsyncClient, params: dict[str, Any], headers: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    wid = await workspace(client)
    response = await client.get(BASE + f"/workspaces/{wid}/typeahead", params=params, headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"data"}
    return response.json()["data"]


def gids(rows: list[dict[str, Any]]) -> set[str]:
    return {row["gid"] for row in rows}


def names(rows: list[dict[str, Any]]) -> list[str]:
    return [row["name"] for row in rows]


async def scoped(client: httpx.AsyncClient, *scopes: str) -> dict[str, str]:
    minted = await client.post(CONTROL + "/tokens", json={"user": "p018", "scopes": list(scopes)})
    assert minted.status_code == 200, minted.text
    return {"Authorization": "Bearer " + minted.json()["access_token"]}


async def test_text_search_covers_name_and_notes_and_shapes_results(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    named = await task(client, name="Zephyrine Audit plan", assignee="me")
    noted = await task(client, name="Kickoff", notes="Agenda covers the zephyrine rollout")
    await task(client, name="Unrelated")
    rows = await search(client, {"text": "ZEPHYRINE"})
    assert gids(rows) == {named["gid"], noted["gid"]}
    assert {"gid": named["gid"], "resource_type": "task", "name": "Zephyrine Audit plan"}.items() <= next(
        row for row in rows if row["gid"] == named["gid"]
    ).items()
    assert all(set(row) == {"gid", "resource_type", "name", "resource_subtype"} for row in rows)
    # Every term must match, in either the name or the description.
    assert gids(await search(client, {"text": "audit  zephyrine"})) == {named["gid"]}
    assert gids(await search(client, {"text": "rollout zephyrine"})) == {noted["gid"]}
    assert await search(client, {"text": "zephyrine absentword"}) == []
    shaped = await search(
        client, {"text": "zephyrine audit", "opt_fields": "name,completed,assignee.email,projects.name"}
    )
    assert shaped == [
        {
            "gid": named["gid"],
            "name": "Zephyrine Audit plan",
            "completed": False,
            "assignee": {"gid": MAYA_GID, "email": MAYA_EMAIL},
            "projects": [],
        }
    ]
    # Unknown query parameters are ignored, as are blank list filters.
    assert gids(await search(client, {"text": "zephyrine", "unknown": "x", "tags.any": ""})) == gids(rows)


async def test_search_people_filters(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    wid = await workspace(client)
    mine = await task(client, name="pplq mine", assignee="me")
    delegated = await task(client, name="pplq delegated", assignee=ARJUN_GID)
    nobody = await task(client, name="pplq nobody")
    created = await client.post(
        BASE + "/tasks",
        headers=ARJUN,
        json={"data": {"name": "pplq theirs", "workspace": wid, "assignee": MAYA_GID}},
    )
    assert created.status_code == 201, created.text
    theirs = created.json()["data"]
    everything = {mine["gid"], delegated["gid"], nobody["gid"], theirs["gid"]}

    async def found(**params: str) -> set[str]:
        return gids(
            await search(client, {"text": "pplq", **{k.replace("__", "."): v for k, v in params.items()}})
        )

    assert await found() == everything
    assert await found(assignee__any="me") == {mine["gid"], theirs["gid"]}
    assert await found(assignee__any=ARJUN_EMAIL.upper()) == {delegated["gid"]}
    assert await found(assignee__any=f"me, {ARJUN_GID}") == everything - {nobody["gid"]}
    assert await found(assignee__any="null") == {nobody["gid"]}
    assert await found(assignee__any=f"null,{ARJUN_GID}") == {nobody["gid"], delegated["gid"]}
    assert await found(assignee__not="me") == {delegated["gid"], nobody["gid"]}
    assert await found(followers__any=ARJUN_GID) == {theirs["gid"]}
    assert await found(followers__not=ARJUN_GID) == everything - {theirs["gid"]}
    assert await found(created_by__any=ARJUN_EMAIL) == {theirs["gid"]}
    assert await found(created_by__not=ARJUN_GID) == everything - {theirs["gid"]}
    assert await found(created_by__any="me", assignee__not="me") == {delegated["gid"], nobody["gid"]}
    comment = await client.post(BASE + f"/tasks/{mine['gid']}/stories", json={"data": {"text": "Looks fine"}})
    assert comment.status_code == 201, comment.text
    assert await found(commented_on_by__not="me") == everything - {mine["gid"]}
    assert await found(commented_on_by__not=ARJUN_GID) == everything
    # No task carries a like, so excluding a liker removes nothing.
    assert await found(liked_by__not="me") == everything
    # Arjun sees only the tasks he is assigned, follows or created.
    assert gids(await search(client, {"text": "pplq"}, ARJUN)) == {delegated["gid"], theirs["gid"]}
    assert gids(await search(client, {"text": "pplq", "assignee.any": "me"}, ARJUN)) == {delegated["gid"]}


async def test_search_project_section_tag_and_team_filters(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    wid = await workspace(client)
    team = (
        await client.post(BASE + "/teams", json={"data": {"name": "Plcq squad", "organization": wid}})
    ).json()["data"]
    first = await project(client, name="First plcq")
    second = await project(client, name="Second plcq", team=team["gid"])
    section = (
        await client.post(BASE + f"/projects/{first['gid']}/sections", json={"data": {"name": "Doing"}})
    ).json()["data"]
    tags = [
        (await client.post(BASE + "/tags", json={"data": {"name": name, "workspace": wid}})).json()["data"]
        for name in ("plcq-a", "plcq-b")
    ]
    one = await task(client, name="plcq one", projects=[first["gid"]], tags=[tags[0]["gid"]])
    both = await task(
        client,
        name="plcq both",
        projects=[first["gid"], second["gid"]],
        tags=[tags[0]["gid"], tags[1]["gid"]],
    )
    other = await task(client, name="plcq other", projects=[second["gid"]])
    loose = await task(client, name="plcq loose")
    child = await task(client, name="plcq child", parent=one["gid"])
    moved = await client.post(
        BASE + f"/sections/{section['gid']}/addTask", json={"data": {"task": one["gid"]}}
    )
    assert moved.status_code == 200, moved.text
    everything = {row["gid"] for row in (one, both, other, loose, child)}

    async def found(name: str, *values: str) -> set[str]:
        return gids(await search(client, {"text": "plcq", name: ",".join(values)}))

    # Subtasks inherit the projects of their ancestors, as the reference describes for projects.any.
    assert await found("projects.any", first["gid"]) == {one["gid"], both["gid"], child["gid"]}
    assert await found("projects.any", first["gid"], second["gid"]) == everything - {loose["gid"]}
    assert await found("projects.all", first["gid"], second["gid"]) == {both["gid"]}
    assert await found("projects.not", first["gid"]) == {other["gid"], loose["gid"]}
    assert await found("sections.any", section["gid"]) == {one["gid"]}
    assert await found("sections.all", section["gid"]) == {one["gid"]}
    assert await found("sections.not", section["gid"]) == everything - {one["gid"]}
    assert await found("tags.any", tags[0]["gid"]) == {one["gid"], both["gid"]}
    assert await found("tags.any", tags[0]["gid"], tags[1]["gid"]) == {one["gid"], both["gid"]}
    assert await found("tags.all", tags[0]["gid"], tags[1]["gid"]) == {both["gid"]}
    assert await found("tags.not", tags[1]["gid"]) == everything - {both["gid"]}
    assert await found("teams.any", team["gid"]) == {both["gid"], other["gid"]}
    combined = await search(
        client,
        {"text": "plcq", "projects.any": first["gid"], "tags.not": tags[1]["gid"], "is_subtask": "false"},
    )
    assert gids(combined) == {one["gid"]}


async def test_search_state_filters(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    done = await task(client, name="sttq done", completed=True)
    milestone = await task(client, name="sttq milestone", resource_subtype="milestone")
    parent = await task(client, name="sttq parent")
    child = await task(client, name="sttq child", parent=parent["gid"])
    blocker = await task(client, name="sttq blocker")
    blocked = await task(client, name="sttq blocked")
    linked = await client.post(
        BASE + f"/tasks/{blocked['gid']}/addDependencies", json={"data": {"dependencies": [blocker["gid"]]}}
    )
    assert linked.status_code == 200, linked.text
    uploaded = await client.post(
        BASE + f"/tasks/{parent['gid']}/attachments", files={"file": ("evidence.txt", b"proof", "text/plain")}
    )
    assert uploaded.status_code == 201, uploaded.text
    everything = {row["gid"] for row in (done, milestone, parent, child, blocker, blocked)}

    async def found(**params: str) -> set[str]:
        return gids(await search(client, {"text": "sttq", **params}))

    assert await found(completed="true") == {done["gid"]}
    assert await found(completed="false") == everything - {done["gid"]}
    # The official Python SDK sends booleans capitalised.
    assert await found(completed="True") == {done["gid"]}
    assert await found(completed="False", sort_ascending="True") == everything - {done["gid"]}
    assert await found(resource_subtype="milestone") == {milestone["gid"]}
    assert await found(resource_subtype="default_task") == everything - {milestone["gid"]}
    assert await found(resource_subtype="custom") == set()
    assert await found(is_subtask="true") == {child["gid"]}
    assert await found(is_subtask="false") == everything - {child["gid"]}
    assert await found(has_attachment="true") == {parent["gid"]}
    assert await found(has_attachment="false") == everything - {parent["gid"]}
    assert await found(is_blocked="true") == {blocked["gid"]}
    assert await found(is_blocked="false") == everything - {blocked["gid"]}
    assert await found(is_blocking="true") == {blocker["gid"]}
    assert await found(is_blocking="false") == everything - {blocker["gid"]}
    finished = await client.put(BASE + f"/tasks/{blocker['gid']}", json={"data": {"completed": True}})
    assert finished.status_code == 200, finished.text
    # A completed dependency no longer blocks, and only incomplete tasks are blocking.
    assert await found(is_blocked="true") == set()
    assert await found(is_blocking="true") == set()
    deleted = await client.delete(BASE + f"/attachments/{uploaded.json()['data']['gid']}")
    assert deleted.status_code == 200
    assert await found(has_attachment="true") == set()


async def test_search_date_filters(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    client.hub.clock.freeze(parse_instant("2026-10-20T12:00:00Z"))
    early = await task(client, name="dteq early", due_on="2026-11-10", start_on="2026-11-01")
    late = await task(client, name="dteq late", due_on="2026-11-20")
    timed = await task(client, name="dteq timed", due_at="2026-11-15T14:00:00Z")
    undated = await task(client, name="dteq undated")
    everything = {row["gid"] for row in (early, late, timed, undated)}

    async def found(name: str, value: str) -> set[str]:
        return gids(await search(client, {"text": "dteq", name: value}))

    assert await found("due_on", "2026-11-10") == {early["gid"]}
    assert await found("due_on", "2026-11-15") == {timed["gid"]}
    assert await found("due_on", "null") == {undated["gid"]}
    assert await found("due_on.before", "2026-11-15") == {early["gid"]}
    assert await found("due_on.after", "2026-11-10") == {late["gid"], timed["gid"]}
    assert await found("due_at.before", "2026-11-15T15:00:00Z") == {timed["gid"]}
    assert await found("due_at.after", "2026-11-15T09:00:00-08:00") == set()
    assert await found("due_at.after", "2026-11-15T13:59:59Z") == {timed["gid"]}
    assert await found("start_on", "2026-11-01") == {early["gid"]}
    assert await found("start_on", "null") == everything - {early["gid"]}
    assert await found("start_on.after", "2026-10-31") == {early["gid"]}
    assert await found("start_on.before", "2026-11-01") == set()
    assert await found("created_on", "2026-10-20") == everything
    assert await found("created_on", "null") == set()
    assert await found("created_on.before", "2026-10-20") == set()
    assert await found("created_on.after", "2026-10-19") == everything
    assert await found("created_at.after", "2026-10-20T11:59:59Z") == everything
    assert await found("created_at.before", "2026-10-20T12:00:00Z") == set()

    client.hub.clock.advance(timedelta(days=1))
    finished = await client.put(BASE + f"/tasks/{late['gid']}", json={"data": {"completed": True}})
    assert finished.status_code == 200, finished.text
    assert await found("completed_on", "2026-10-21") == {late["gid"]}
    assert await found("completed_on", "null") == everything - {late["gid"]}
    assert await found("completed_on.after", "2026-10-20") == {late["gid"]}
    assert await found("completed_on.before", "2026-10-21") == set()
    assert await found("completed_at.after", "2026-10-20T12:00:00Z") == {late["gid"]}
    assert await found("completed_at.before", "2026-10-21T12:00:00Z") == set()
    assert await found("modified_on", "2026-10-21") == {late["gid"]}
    assert await found("modified_on.before", "2026-10-21") == everything - {late["gid"]}
    assert await found("modified_on.after", "2026-10-20") == {late["gid"]}
    assert await found("modified_at.before", "2026-10-21T00:00:00Z") == everything - {late["gid"]}
    assert await found("modified_at.after", "2026-10-21T00:00:00Z") == {late["gid"]}
    ranged = await search(
        client,
        {"text": "dteq", "due_on.after": "2026-11-09", "due_on.before": "2026-11-16", "completed": "false"},
    )
    assert gids(ranged) == {early["gid"], timed["gid"]}


async def test_search_sorting(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    client.hub.clock.freeze(parse_instant("2026-10-20T12:00:00Z"))
    rows: dict[str, str] = {}
    for label, extra in (
        ("a", {"name": "srtq a", "due_on": "2026-12-03"}),
        ("b", {"name": "srtq b", "due_at": "2026-12-01T09:00:00Z"}),
        ("c", {"name": "srtq c"}),
    ):
        rows[label] = (await task(client, **extra))["gid"]
        client.hub.clock.advance(timedelta(minutes=1))
    finished = await client.put(BASE + f"/tasks/{rows['a']}", json={"data": {"completed": True}})
    assert finished.status_code == 200, finished.text
    client.hub.clock.advance(timedelta(minutes=1))
    rows["d"] = (await task(client, name="Something else", notes="mentions srtq in passing"))["gid"]

    async def order(**params: str) -> str:
        found = await search(client, {"text": "srtq", **params})
        return "".join(next(label for label, value in rows.items() if value == row["gid"]) for row in found)

    assert await order() == "dacb"
    assert await order(sort_by="modified_at", sort_ascending="true") == "bcad"
    assert await order(sort_by="created_at") == "dcba"
    assert await order(sort_by="created_at", sort_ascending="true") == "abcd"
    # Tasks without the sort value trail in both directions.
    assert await order(sort_by="due_date", sort_ascending="true") == "bacd"
    assert await order(sort_by="due_date") == "abcd"
    assert await order(sort_by="completed_at") == "abcd"
    assert await order(sort_by="likes") == "abcd"
    # Name matches outrank description-only matches; recency breaks ties.
    assert await order(sort_by="relevance") == "acbd"
    assert await order(sort_by="created_at", limit="2") == "dc"


async def test_search_limit_bounds_and_default(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    assert len(await search(client, {})) == 20
    assert len(await search(client, {"limit": "1"})) == 1
    hundred = await search(client, {"limit": "100", "offset": "ignored"})
    assert len(hundred) == 100 and len(gids(hundred)) == 100
    # The default page is the head of the same ordering.
    assert [row["gid"] for row in await search(client, {})] == [row["gid"] for row in hundred[:20]]


async def test_search_only_returns_visible_tasks(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    private = await project(client, name="Visq vault", privacy_setting="private")
    secret = await task(client, name="visq secret", projects=[private["gid"]])
    child = await task(client, name="visq child", parent=secret["gid"])
    assert gids(await search(client, {"text": "visq"})) == {secret["gid"], child["gid"]}
    assert await search(client, {"text": "visq"}, ARJUN) == []
    wid = await workspace(client)
    denied = await client.get(
        BASE + f"/workspaces/{wid}/tasks/search", params={"projects.any": private["gid"]}, headers=ARJUN
    )
    assert denied.status_code == 403 and set(denied.json()) == {"errors"}
    shared = await client.post(
        BASE + f"/tasks/{secret['gid']}/addFollowers", json={"data": {"followers": [ARJUN_GID]}}
    )
    assert shared.status_code == 200, shared.text
    # Sharing the task exposes it and its subtask, but never the private project it lives in.
    visible = await search(client, {"text": "visq", "opt_fields": "name,projects.name,memberships"}, ARJUN)
    assert {row["name"]: (row["projects"], row["memberships"]) for row in visible} == {
        "visq secret": ([], []),
        "visq child": ([], []),
    }
    assert (await client.get(BASE + f"/projects/{private['gid']}", headers=ARJUN)).status_code == 403
    # Everything search returns is readable through the ordinary task route by the same caller.
    for row in await search(client, {"limit": "100"}, ARJUN):
        assert (await client.get(BASE + f"/tasks/{row['gid']}", headers=ARJUN)).status_code == 200
    removed = await client.delete(BASE + f"/tasks/{secret['gid']}")
    assert removed.status_code == 200
    # The deleted task is gone; its subtask stays visible only to its own collaborator.
    assert gids(await search(client, {"text": "visq"})) == {child["gid"]}
    assert await search(client, {"text": "visq"}, ARJUN) == []


@pytest.mark.parametrize(
    "params",
    [
        {"completed": "yes"},
        {"is_subtask": "1"},
        {"has_attachment": ""},
        {"due_on": "soon"},
        {"due_on.before": "2026-02-30"},
        {"due_at.after": "2026-11-01"},
        {"created_at.before": "2026-11-01T00:00:00"},
        {"modified_on.after": "null"},
        {"assignee.any": "nobody@halcyonadvisory.example"},
        {"assignee.not": "null"},
        {"followers.any": "12345"},
        {"assigned_by.any": "12345"},
        {"projects.any": "12345"},
        {"sections.not": "12345"},
        {"tags.all": "12345"},
        {"teams.any": "12345"},
        {"portfolios.any": "12345"},
        {"custom_fields.12345.value": "high"},
        {"custom_fields.12345.is_set": "true"},
        {"custom_types.12345.custom_type_status_option.gid": "678", "resource_subtype": "custom"},
        {"resource_subtype": "epic"},
        {"sort_by": "name"},
        {"sort_ascending": "up"},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "ten"},
        {"opt_fields": "not_a_field"},
    ],
)
async def test_search_rejects_invalid_parameters(
    asana_client: httpx.AsyncClient, params: dict[str, str]
) -> None:
    wid = await workspace(asana_client)
    response = await asana_client.get(BASE + f"/workspaces/{wid}/tasks/search", params=params)
    assert response.status_code == 400, response.text
    assert set(response.json()) == {"errors"} and response.json()["errors"][0]["message"]


async def test_search_and_typeahead_auth_scope_and_workspace_errors(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    wid = await workspace(client)
    routes = {
        "tasks:read": f"/workspaces/{wid}/tasks/search",
        "workspaces.typeahead:read": f"/workspaces/{wid}/typeahead?resource_type=user",
    }
    for scope, path in routes.items():
        unauthorized = await client.get(BASE + path, headers={"Authorization": "Bearer invalid"})
        assert unauthorized.status_code == 401 and set(unauthorized.json()) == {"errors"}
        assert unauthorized.headers["www-authenticate"] == "Bearer"
        assert (await client.get(BASE + path, headers=await scoped(client, scope))).status_code == 200
        forbidden = await client.get(BASE + path, headers=await scoped(client, "projects:read"))
        assert forbidden.status_code == 403 and set(forbidden.json()) == {"errors"}
        missing = await client.get(BASE + path.replace(wid, "404404"))
        assert missing.status_code == 404 and set(missing.json()) == {"errors"}
    # assigned_by is accepted with valid users even though no task records who assigned it.
    assert (
        await client.get(BASE + routes["tasks:read"], params={"assigned_by.any": "me"})
    ).status_code == 200


async def test_typeahead_tasks_rank_prefixes_first_and_respect_visibility(
    asana_client: httpx.AsyncClient,
) -> None:
    client = asana_client
    client.hub.clock.freeze(parse_instant("2026-10-20T12:00:00Z"))
    inner = await task(client, name="Gamma atypq")
    word = await task(client, name="Beta typq")
    client.hub.clock.advance(timedelta(minutes=1))
    newer_word = await task(client, name="Delta Typq")
    prefix = await task(client, name="Typq alpha")
    rows = await typeahead(client, {"resource_type": "task", "query": "  TYPQ "})
    assert [row["gid"] for row in rows] == [prefix["gid"], newer_word["gid"], word["gid"], inner["gid"]]
    assert rows[0] == {
        "gid": prefix["gid"],
        "resource_type": "task",
        "name": "Typq alpha",
        "resource_subtype": "default_task",
    }
    assert names(await typeahead(client, {"resource_type": "task", "query": "typq al"})) == ["Typq alpha"]
    assert names(await typeahead(client, {"resource_type": "task", "query": "typq", "count": "2"})) == [
        "Typq alpha",
        "Delta Typq",
    ]
    shaped = await typeahead(
        client,
        {"resource_type": "task", "query": "typq alpha", "opt_fields": "name,completed,created_by.email"},
    )
    assert shaped == [
        {
            "gid": prefix["gid"],
            "name": "Typq alpha",
            "completed": False,
            "created_by": {"gid": MAYA_GID, "email": MAYA_EMAIL},
        }
    ]
    # The deprecated `type` alias still selects the resource type; resource_type wins when both are sent.
    assert await typeahead(client, {"type": "task", "query": "typq"}) == rows
    assert await typeahead(client, {"resource_type": "task", "type": "user", "query": "typq"}) == rows
    assert await typeahead(client, {"resource_type": "task", "query": "typq"}, ARJUN) == []
    shared = await client.post(
        BASE + f"/tasks/{inner['gid']}/addFollowers", json={"data": {"followers": [ARJUN_GID]}}
    )
    assert shared.status_code == 200, shared.text
    assert names(await typeahead(client, {"resource_type": "task", "query": "typq"}, ARJUN)) == [
        "Gamma atypq"
    ]
    # With no query the caller's followed tasks lead the default set.
    assert names(await typeahead(client, {"resource_type": "task"}, ARJUN)) == ["Gamma atypq"]
    assert len(await typeahead(client, {"resource_type": "task", "query": ""})) == 20


async def test_typeahead_projects_users_tags_and_teams(asana_client: httpx.AsyncClient) -> None:
    client = asana_client
    wid = await workspace(client)
    private = await project(client, name="Typq vault", privacy_setting="private")
    open_project = await project(client, name="Open typq", privacy_setting="public_to_workspace")
    found = await typeahead(client, {"resource_type": "project", "query": "typq"})
    assert found == [
        {"gid": private["gid"], "resource_type": "project", "name": "Typq vault"},
        {"gid": open_project["gid"], "resource_type": "project", "name": "Open typq"},
    ]
    assert names(await typeahead(client, {"type": "project", "query": "typq"}, ARJUN)) == ["Open typq"]
    # The caller's own projects lead the default set; Arjun belongs to none but sees the public one.
    assert private["gid"] in gids(await typeahead(client, {"resource_type": "project", "count": "100"}))
    assert names(await typeahead(client, {"resource_type": "project"}, ARJUN)) == ["Open typq"]

    for kind in ("user", "actor"):
        assert await typeahead(client, {"resource_type": kind, "query": "maya ch"}) == [
            {"gid": MAYA_GID, "resource_type": "user", "name": "Maya Chen"}
        ]
    by_email = await typeahead(
        client, {"resource_type": "user", "query": "ARJUN.MEHTA@", "opt_fields": "name,email"}
    )
    assert by_email == [{"gid": ARJUN_GID, "name": "Arjun Mehta", "email": ARJUN_EMAIL}]
    assert await typeahead(client, {"resource_type": "user", "query": "no-such-person"}) == []
    default_users = await typeahead(client, {"resource_type": "user"})
    assert len(default_users) == 20 and default_users[0]["gid"] == MAYA_GID
    assert len(await typeahead(client, {"resource_type": "user", "count": "100"})) == 45
    assert len(await typeahead(client, {"resource_type": "user", "count": "3"})) == 3
    # Every employee shares the workspace domain, so a domain query matches all of them by email.
    assert len(await typeahead(client, {"type": "user", "query": "halcyonadvisory", "count": "100"})) == 45

    tag = (
        await client.post(BASE + "/tags", json={"data": {"name": "Typq urgent", "workspace": wid}})
    ).json()["data"]
    assert await typeahead(client, {"resource_type": "tag", "query": "typq"}) == [
        {"gid": tag["gid"], "resource_type": "tag", "name": "Typq urgent"}
    ]
    listed = names(await typeahead(client, {"type": "tag", "count": "100"}))
    assert len(listed) == 25 and listed == sorted(listed, key=str.lower)
    assert (await client.delete(BASE + f"/tags/{tag['gid']}")).status_code == 200
    assert await typeahead(client, {"resource_type": "tag", "query": "typq"}) == []

    team = (
        await client.post(BASE + "/teams", json={"data": {"name": "Typq squad", "organization": wid}})
    ).json()["data"]
    assert await typeahead(client, {"resource_type": "team", "query": "squad"}) == [
        {"gid": team["gid"], "resource_type": "team", "name": "Typq squad"}
    ]
    # A secret team is only offered to its members.
    assert await typeahead(client, {"resource_type": "team", "query": "squad"}, ARJUN) == []


@pytest.mark.parametrize("kind", ["agent", "custom_field", "goal", "portfolio", "project_template"])
async def test_typeahead_unmodelled_types_are_empty(asana_client: httpx.AsyncClient, kind: str) -> None:
    assert await typeahead(asana_client, {"resource_type": kind}) == []
    assert await typeahead(asana_client, {"resource_type": kind, "query": "a"}) == []


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"query": "maya"},
        {"resource_type": "story"},
        {"resource_type": "users"},
        {"resource_type": ""},
        {"type": "team"},
        {"type": "nothing"},
        {"resource_type": "user", "count": "0"},
        {"resource_type": "user", "count": "101"},
        {"resource_type": "user", "count": "many"},
        {"resource_type": "user", "opt_fields": "not_a_field"},
    ],
)
async def test_typeahead_rejects_invalid_parameters(
    asana_client: httpx.AsyncClient, params: dict[str, str]
) -> None:
    wid = await workspace(asana_client)
    response = await asana_client.get(BASE + f"/workspaces/{wid}/typeahead", params=params)
    assert response.status_code == 400, response.text
    assert set(response.json()) == {"errors"} and response.json()["errors"][0]["message"]
