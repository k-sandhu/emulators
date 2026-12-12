"""Tests for Confluence v1 and Jira v3 ACL sync endpoints (Issue #22)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.providers.atlassian.common import CLOUD_ID, account_id
from emulators.testing.helpers import bearer, mint

SITE = "https://halcyonadvisory.atlassian.net"
API = "https://api.atlassian.com"
CLIENTS_HOME = "28580455262078844"
DOCUMENT = "22006646768537502"

CONFLUENCE_BASES = [
    pytest.param(SITE + "/wiki/rest/api", id="site"),
    pytest.param(API + f"/ex/confluence/{CLOUD_ID}/wiki/rest/api", id="oauth-gateway"),
]
JIRA_BASES = [
    pytest.param(SITE + "/rest/api/3", id="site"),
    pytest.param(API + f"/ex/jira/{CLOUD_ID}/rest/api/3", id="oauth-gateway"),
]


async def collect_v1(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], **params: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    next_url: str | None = url
    query: dict[str, Any] | None = params or None
    while next_url:
        response = await client.get(next_url, headers=headers, params=query)
        response.raise_for_status()
        body = response.json()
        pages.append(body)
        items.extend(body["results"])
        nxt = body.get("_links", {}).get("next")
        next_url = urljoin(str(response.url), nxt) if nxt else None
        query = None
    return items, pages


@pytest.mark.parametrize("base", CONFLUENCE_BASES)
async def test_v1_space_content_page_pagination_expand_and_acls(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    expand = (
        "body.storage,version,ancestors,"
        "restrictions.read.restrictions.user,restrictions.read.restrictions.group"
    )
    items, pages = await collect_v1(client, f"{base}/space/KB/content/page", auth, limit=5, expand=expand)
    assert len(pages) > 1
    assert pages[0]["start"] == 0 and pages[0]["limit"] == 5 and pages[0]["size"] == 5
    assert pages[0]["_links"]["next"].startswith(base + "/space/KB/content/page?")
    assert "prev" in pages[1]["_links"]
    assert len(items) == len({p["id"] for p in items})
    assert all(p["type"] == "page" and p["body"]["storage"]["representation"] == "storage" for p in items)
    assert all("number" in p["version"] and isinstance(p["ancestors"], list) for p in items)
    assert all(
        "user" in p["restrictions"]["read"]["restrictions"]
        and "group" in p["restrictions"]["read"]["restrictions"]
        for p in items
    )

    # depth=root returns only the root page(s) in the space.
    roots = await client.get(f"{base}/space/KB/content/page", headers=auth, params={"depth": "root"})
    assert roots.status_code == 200 and len(roots.json()["results"]) == 1
    assert (
        await client.get(f"{base}/space/KB/content/page", headers=auth, params={"depth": "invalid"})
    ).status_code == 400

    # Space access enforcement: PARTNERS is restricted to partners.
    non_partner = bearer(await mint(client, SITE, user="p002"))
    assert (await client.get(f"{base}/space/PARTNERS/content/page", headers=auth)).status_code == 200
    denied_space = await client.get(f"{base}/space/PARTNERS/content/page", headers=non_partner)
    assert denied_space.status_code == 404 and denied_space.json()["statusCode"] == 404
    assert (await client.get(f"{base}/space/NO_SUCH_SPACE/content/page", headers=auth)).status_code == 404

    # Page read restriction enforcement: Salary Bands (d0260) in PEOPLE space.
    restricted = hub.context("atlassian").store["pages"].first(_world_id="d0260")
    hr = bearer(await mint(client, SITE, user="p031"))
    denied_user = bearer(await mint(client, SITE, user="p018"))
    hr_pages, _ = await collect_v1(
        client,
        f"{base}/space/PEOPLE/content/page",
        hr,
        limit=100,
        expand="restrictions.read.restrictions.user,restrictions.read.restrictions.group",
    )
    denied_pages, _ = await collect_v1(client, f"{base}/space/PEOPLE/content/page", denied_user, limit=100)
    salary_bands = next((p for p in hr_pages if p["id"] == restricted["id"]), None)
    assert salary_bands is not None
    assert len(salary_bands["restrictions"]["read"]["restrictions"]["user"]["results"]) == 3
    assert salary_bands["restrictions"]["read"]["restrictions"]["group"]["results"] == []
    assert restricted["id"] not in {p["id"] for p in denied_pages}


@pytest.mark.parametrize("base", CONFLUENCE_BASES)
async def test_v1_content_descendant_page_transitive_and_acls(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    expand = "body.storage,version,ancestors,restrictions.read.restrictions.user"
    descendants, pages = await collect_v1(
        client, f"{base}/content/{CLIENTS_HOME}/descendant/page", auth, limit=40, expand=expand
    )
    assert len(pages) > 1
    assert pages[0]["_links"]["next"].startswith(base + f"/content/{CLIENTS_HOME}/descendant/page?")
    assert len(descendants) == len({p["id"] for p in descendants})
    # Should include deep transitive pages (depth 3+: homepage -> client -> engagement -> document).
    doc_entry = next((p for p in descendants if p["id"] == DOCUMENT), None)
    assert doc_entry is not None
    assert len(doc_entry["ancestors"]) == 3
    assert doc_entry["body"]["storage"]["representation"] == "storage"
    assert doc_entry["version"]["number"] >= 1

    # Compare against all non-root pages in CLIENTS space.
    all_space_pages, _ = await collect_v1(client, f"{base}/space/CLIENTS/content/page", auth, limit=250)
    assert {p["id"] for p in descendants} == {p["id"] for p in all_space_pages if p["id"] != CLIENTS_HOME}

    # depth=root returns only direct children of CLIENTS_HOME (strictly fewer than transitive).
    direct, _ = await collect_v1(
        client, f"{base}/content/{CLIENTS_HOME}/descendant/page", auth, depth="root", limit=250
    )
    assert 0 < len(direct) < len(descendants)

    # Read restriction enforcement on descendants & restricted parent.
    people_space = hub.context("atlassian").store["spaces"].first(key="PEOPLE")
    restricted = hub.context("atlassian").store["pages"].first(_world_id="d0260")
    hr = bearer(await mint(client, SITE, user="p031"))
    denied = bearer(await mint(client, SITE, user="p018"))
    hr_desc, _ = await collect_v1(
        client, f"{base}/content/{people_space['homepageId']}/descendant/page", hr, limit=250
    )
    denied_desc, _ = await collect_v1(
        client, f"{base}/content/{people_space['homepageId']}/descendant/page", denied, limit=250
    )
    assert restricted["id"] in {p["id"] for p in hr_desc}
    assert restricted["id"] not in {p["id"] for p in denied_desc}

    # Restricted parent returns 404 to unauthorized user; missing parent returns 404.
    assert (
        await client.get(f"{base}/content/{restricted['id']}/descendant/page", headers=hr)
    ).status_code == 200
    assert (
        await client.get(f"{base}/content/{restricted['id']}/descendant/page", headers=denied)
    ).status_code == 404
    assert (await client.get(f"{base}/content/missing-id/descendant/page", headers=auth)).status_code == 404

    # Inherited read restriction hides entire subtree from unauthorized callers.
    kb_home = hub.context("atlassian").store["spaces"].first(key="KB")["homepageId"]
    parent_resp = await client.post(
        "/wiki/api/v2/pages?private=true",
        headers=auth,
        json={
            "spaceId": hub.context("atlassian").store["spaces"].first(key="KB")["id"],
            "title": "Private Parent For Descendants",
            "body": {"representation": "storage", "value": "<p>secret</p>"},
        },
    )
    assert parent_resp.status_code == 200
    priv_parent = parent_resp.json()["id"]
    child_resp = await client.post(
        "/wiki/api/v2/pages",
        headers=auth,
        json={
            "spaceId": hub.context("atlassian").store["spaces"].first(key="KB")["id"],
            "parentId": priv_parent,
            "title": "Inherited Secret Child",
            "body": {"representation": "storage", "value": "<p>child</p>"},
        },
    )
    assert child_resp.status_code == 200
    priv_child = child_resp.json()["id"]
    auth_kb_desc, _ = await collect_v1(client, f"{base}/content/{kb_home}/descendant/page", auth, limit=250)
    denied_kb_desc, _ = await collect_v1(
        client, f"{base}/content/{kb_home}/descendant/page", denied, limit=250
    )
    assert {priv_parent, priv_child} <= {p["id"] for p in auth_kb_desc}
    assert not ({priv_parent, priv_child} & {p["id"] for p in denied_kb_desc})


@pytest.mark.parametrize("base", CONFLUENCE_BASES)
async def test_v1_child_comment_expansions_pagination_and_acls(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    response = await client.get(
        f"{base}/content/{DOCUMENT}/child/comment",
        headers=auth,
        params={"start": 0, "limit": 10, "expand": "body.storage,version,history,space,container"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["start"] == 0 and body["limit"] == 10 and body["size"] >= 1
    assert body["_links"]["self"].startswith(base + f"/content/{DOCUMENT}/child/comment")
    comment = body["results"][0]
    assert comment["type"] == "comment" and comment["status"] == "current"
    assert comment["extensions"]["location"] == "footer"
    assert comment["body"]["storage"]["representation"] == "storage"
    assert "Reviewed" in comment["body"]["storage"]["value"]
    assert comment["version"]["number"] == 1 and comment["version"]["by"]["accountId"].startswith("712020:")
    assert comment["history"]["createdBy"]["accountId"] == comment["version"]["by"]["accountId"]
    assert comment["history"]["lastUpdated"]["when"] == comment["version"]["when"]
    assert comment["space"]["key"] == "CLIENTS" and comment["container"]["id"] == DOCUMENT

    # Without expand, body/version/history are omitted and listed in _expandable.
    compact = (await client.get(f"{base}/content/{DOCUMENT}/child/comment", headers=auth)).json()["results"][
        0
    ]
    assert "body" not in compact and "version" not in compact and "history" not in compact
    assert {"body", "version", "history"} <= set(compact["_expandable"])

    # Enforce read access to restricted page d0260.
    restricted = hub.context("atlassian").store["pages"].first(_world_id="d0260")
    hr = bearer(await mint(client, SITE, user="p031"))
    denied = bearer(await mint(client, SITE, user="p018"))
    assert (
        await client.get(f"{base}/content/{restricted['id']}/child/comment", headers=hr)
    ).status_code == 200
    assert (
        await client.get(f"{base}/content/{restricted['id']}/child/comment", headers=denied)
    ).status_code == 404
    assert (await client.get(f"{base}/content/missing-page/child/comment", headers=auth)).status_code == 404


@pytest.mark.parametrize("base", CONFLUENCE_BASES)
async def test_v1_attachment_download_bytes_headers_and_acls(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    # Restricted attachment: Payroll Calendar (d0252) in FINANCE.
    restricted_att = hub.context("atlassian").store["attachments"].first(_world_id="d0252")
    allowed = bearer(await mint(client, SITE, user="p025"))
    page_id = restricted_att["pageId"]
    att_id = restricted_att["id"]
    numeric_att_id = att_id.removeprefix("att")

    download = await client.get(
        f"{base}/content/{page_id}/child/attachment/{att_id}/download", headers=allowed
    )
    assert download.status_code == 200
    assert len(download.content) > 0
    assert download.headers.get("content-type")
    assert "attachment; filename*=UTF-8''" in download.headers["content-disposition"]
    assert "etag" in download.headers

    # Numeric attachment ID without "att" prefix also works and returns identical bytes.
    numeric_dl = await client.get(
        f"{base}/content/{page_id}/child/attachment/{numeric_att_id}/download", headers=allowed
    )
    assert numeric_dl.status_code == 200 and numeric_dl.content == download.content

    # Matches the legacy /wiki/download/attachments/{pageId}/{filename} bytes exactly.
    meta = (await client.get(f"/wiki/api/v2/attachments/{att_id}", headers=allowed)).json()
    legacy_dl = await client.get(meta["downloadLink"], headers=allowed)
    assert legacy_dl.status_code == 200 and legacy_dl.content == download.content

    # Unauthorized user gets 404.
    denied = await client.get(f"{base}/content/{page_id}/child/attachment/{att_id}/download", headers=auth)
    assert denied.status_code == 404 and denied.json()["statusCode"] == 404

    # Mismatched pageId (attachment belongs to another page) returns 404 even if caller can read both pages!
    mismatch = await client.get(
        f"{base}/content/{DOCUMENT}/child/attachment/{att_id}/download", headers=allowed
    )
    assert mismatch.status_code == 404

    # Missing attachment ID returns 404.
    assert (
        await client.get(f"{base}/content/{page_id}/child/attachment/att999999/download", headers=allowed)
    ).status_code == 404


async def test_v1_new_endpoints_enforce_granular_scopes(client: httpx.AsyncClient) -> None:
    comment_only = bearer(await mint(client, SITE, user="p001", scopes=["read:comment:confluence"]))
    page_only = bearer(await mint(client, SITE, user="p001", scopes=["read:page:confluence"]))
    hier_only = bearer(await mint(client, SITE, user="p001", scopes=["read:hierarchical-content:confluence"]))
    att_only = bearer(await mint(client, SITE, user="p001", scopes=["read:attachment:confluence"]))

    assert (
        await client.get(f"/wiki/rest/api/content/{DOCUMENT}/child/comment", headers=comment_only)
    ).status_code == 200
    assert (
        await client.get(f"/wiki/rest/api/content/{DOCUMENT}/child/comment", headers=page_only)
    ).status_code == 403
    assert (
        await client.get(f"/wiki/rest/api/content/{CLIENTS_HOME}/descendant/page", headers=page_only)
    ).status_code == 200
    assert (
        await client.get(f"/wiki/rest/api/content/{CLIENTS_HOME}/descendant/page", headers=hier_only)
    ).status_code == 200
    assert (
        await client.get(f"/wiki/rest/api/content/{CLIENTS_HOME}/descendant/page", headers=att_only)
    ).status_code == 403


@pytest.mark.parametrize("base", JIRA_BASES)
async def test_jira_permission_scheme_expansions_and_visibility(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    ctx = hub.context("atlassian")
    ops_id = ctx.store["projects"].first(key="OPS")["id"]
    eng_id = ctx.store["projects"].first(key="ENG")["id"]

    # OPS by key and by numeric ID with full expansion.
    ops_resp = await client.get(
        f"{base}/project/OPS/permissionscheme",
        headers=auth,
        params={"expand": "permissions,user,projectRole,group"},
    )
    assert ops_resp.status_code == 200, ops_resp.text
    ops_scheme = ops_resp.json()
    assert isinstance(ops_scheme["id"], int)
    assert ops_scheme["self"].startswith(base + "/permissionscheme/")
    assert ops_scheme["name"] and ops_scheme["description"]
    by_id = (
        await client.get(
            f"{base}/project/{ops_id}/permissionscheme",
            headers=auth,
            params={"expand": "permissions,user,projectRole,group"},
        )
    ).json()
    assert by_id == ops_scheme
    # Following self link returns the same permission scheme.
    self_resp = await client.get(
        ops_scheme["self"], headers=auth, params={"expand": "permissions,user,projectRole,group"}
    )
    assert self_resp.status_code == 200 and self_resp.json() == ops_scheme

    perms = ops_scheme["permissions"]
    perm_names = {p["permission"] for p in perms}
    assert {"BROWSE_PROJECTS", "CREATE_ISSUES", "EDIT_ISSUES", "ADMINISTER_PROJECTS"} <= perm_names

    # OPS includes group (confluence-users), projectRole, and user (p035) holders with expanded objects.
    browse_ops = [p["holder"] for p in perms if p["permission"] == "BROWSE_PROJECTS"]
    group_holders = [h for h in browse_ops if h["type"] == "group"]
    role_holders = [h for h in browse_ops if h["type"] == "projectRole"]
    assert any(
        h["parameter"] == "confluence-users"
        and h["group"]["name"] == "confluence-users"
        and h["group"]["groupId"]
        for h in group_holders
    )
    assert any(h["projectRole"]["name"] == "Users" and h["projectRole"]["id"] == 10004 for h in role_holders)
    admin_users = [
        p["holder"]
        for p in perms
        if p["permission"] == "ADMINISTER_PROJECTS" and p["holder"]["type"] == "user"
    ]
    assert len(admin_users) == 1
    assert admin_users[0]["value"] == account_id("p035")
    assert admin_users[0]["user"]["accountId"] == account_id("p035")

    # Without expand, nested expanded objects are omitted.
    unexpanded = (await client.get(f"{base}/project/OPS/permissionscheme", headers=auth)).json()
    for perm in unexpanded["permissions"]:
        holder = perm["holder"]
        assert "user" not in holder and "group" not in holder and "projectRole" not in holder
        assert holder["expand"] == holder["type"]

    # ENG is restricted: must NOT grant BROWSE_PROJECTS to confluence-users group.
    eng_scheme = (
        await client.get(
            f"{base}/project/{eng_id}/permissionscheme",
            headers=auth,
            params={"expand": "permissions,user,projectRole,group"},
        )
    ).json()
    eng_browse = [p["holder"] for p in eng_scheme["permissions"] if p["permission"] == "BROWSE_PROJECTS"]
    assert not any(h["type"] == "group" and h["parameter"] == "confluence-users" for h in eng_browse)
    assert {h["parameter"] for h in eng_browse if h["type"] == "projectRole"} == {"10002", "10003", "10004"}

    # Staff user p039 (not in ENG) gets 404 on ENG permission scheme, 200 on OPS.
    staff = bearer(await mint(client, SITE, user="p039"))
    assert (await client.get(f"{base}/project/OPS/permissionscheme", headers=staff)).status_code == 200
    denied = await client.get(f"{base}/project/ENG/permissionscheme", headers=staff)
    assert denied.status_code == 404 and "errorMessages" in denied.json()
    assert (await client.get(eng_scheme["self"], headers=staff)).status_code == 404
    assert (await client.get(f"{base}/project/MISSING/permissionscheme", headers=auth)).status_code == 404


@pytest.mark.parametrize("base", JIRA_BASES)
async def test_jira_project_roles_match_world_membership(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    ctx = hub.context("atlassian")
    eng_project = ctx.store["projects"].first(key="ENG")

    roles_map = (await client.get(f"{base}/project/ENG/role", headers=auth)).json()
    assert set(roles_map) == {"Administrators", "Developers", "Users"}
    assert all(url.startswith(base + f"/project/{eng_project['id']}/role/") for url in roles_map.values())

    # Fetch each role by following the returned link and verify actors match world groups/members.
    admins = (await client.get(roles_map["Administrators"], headers=auth)).json()
    assert admins["id"] == 10002 and admins["name"] == "Administrators"
    assert [a["actorGroup"]["name"] for a in admins["actors"]] == ["partners"]
    assert all(
        a["type"] == "atlassian-group-role-actor" and a["actorGroup"]["groupId"] for a in admins["actors"]
    )

    devs = (await client.get(f"{base}/project/ENG/role/10003", headers=auth)).json()
    assert devs["id"] == 10003 and devs["name"] == "Developers"
    assert {a["actorGroup"]["name"] for a in devs["actors"]} == {
        "partners",
        "audit-&-assurance",
        "tax",
        "advisory",
    }

    users = (await client.get(f"{base}/project/{eng_project['id']}/role/10004", headers=auth)).json()
    assert users["id"] == 10004 and users["name"] == "Users"
    assert {a["actorGroup"]["name"] for a in users["actors"]} == {
        "partners",
        "audit-&-assurance",
        "tax",
        "advisory",
        "finance-&-operations",
    }
    # Verify exact union of actor group members equals ENG._roles!
    resolved_eng_users = set()
    for actor in users["actors"]:
        group = ctx.store["groups"].get(actor["actorGroup"]["groupId"])
        assert group is not None
        resolved_eng_users.update(group["_members"])
    assert resolved_eng_users == set(eng_project["_roles"])

    # OPS Administrators is user actor p035; Developers & Users are group actor confluence-users.
    ops_admins = (await client.get(f"{base}/project/OPS/role/10002", headers=auth)).json()
    assert len(ops_admins["actors"]) == 1
    assert ops_admins["actors"][0]["type"] == "atlassian-user-role-actor"
    assert ops_admins["actors"][0]["actorUser"]["accountId"] == account_id("p035")
    ops_users = (await client.get(f"{base}/project/OPS/role/10004", headers=auth)).json()
    assert [a["actorGroup"]["name"] for a in ops_users["actors"]] == ["confluence-users"]

    # Unauthorized user gets 404 on ENG roles; unknown role returns 404.
    staff = bearer(await mint(client, SITE, user="p039"))
    assert (await client.get(f"{base}/project/ENG/role", headers=staff)).status_code == 404
    assert (await client.get(f"{base}/project/ENG/role/10004", headers=staff)).status_code == 404
    assert (await client.get(f"{base}/project/OPS/role/99999", headers=auth)).status_code == 404
    assert (await client.get(f"{base}/project/OPS/role/not-a-number", headers=auth)).status_code == 404


@pytest.mark.parametrize("base", JIRA_BASES)
async def test_jira_custom_restricted_project_permissions_and_roles(
    client: httpx.AsyncClient, auth: dict[str, str], base: str
) -> None:
    restricted_project = {
        "id": "990001",
        "key": "SEC",
        "name": "Security Audits",
        "projectTypeKey": "software",
        "simplified": False,
        "style": "classic",
        "isPrivate": True,
        "_roles": {"p001": "owner", "p018": "viewer"},
    }
    put_resp = await client.put("/_emulator/state/projects", json=restricted_project)
    assert put_resp.status_code == 200

    scheme = (
        await client.get(
            f"{base}/project/SEC/permissionscheme",
            headers=auth,
            params={"expand": "permissions,user,projectRole,group"},
        )
    ).json()
    browse_holders = [p["holder"] for p in scheme["permissions"] if p["permission"] == "BROWSE_PROJECTS"]
    assert not any(h["type"] == "group" for h in browse_holders)

    role_users = (await client.get(f"{base}/project/SEC/role/10004", headers=auth)).json()
    assert {a["actorUser"]["accountId"] for a in role_users["actors"]} == {
        account_id("p001"),
        account_id("p018"),
    }
    role_admins = (await client.get(f"{base}/project/SEC/role/10002", headers=auth)).json()
    assert [a["actorUser"]["accountId"] for a in role_admins["actors"]] == [account_id("p001")]

    # Non-member cannot see SEC permission scheme, roles, or security scheme.
    outsider = bearer(await mint(client, SITE, user="p026"))
    assert (await client.get(f"{base}/project/SEC/permissionscheme", headers=outsider)).status_code == 404
    assert (await client.get(f"{base}/project/SEC/role/10004", headers=outsider)).status_code == 404
    assert (
        await client.get(f"{base}/project/SEC/issuesecuritylevelscheme", headers=outsider)
    ).status_code == 404


@pytest.mark.parametrize("base", JIRA_BASES)
async def test_jira_issue_security_scheme_and_members_sync(
    client: httpx.AsyncClient, auth: dict[str, str], hub: EmulatorHub, base: str
) -> None:
    ctx = hub.context("atlassian")
    eng_id = ctx.store["projects"].first(key="ENG")["id"]

    # Fetch ENG security scheme by key and by numeric ID.
    scheme_resp = await client.get(f"{base}/project/ENG/issuesecuritylevelscheme", headers=auth)
    assert scheme_resp.status_code == 200, scheme_resp.text
    scheme = scheme_resp.json()
    assert scheme["id"] == 10000
    assert scheme["self"] == f"{base}/issuesecurityschemes/10000"
    assert scheme["defaultSecurityLevelId"] is None
    assert len(scheme["levels"]) == 15
    assert (
        await client.get(f"{base}/project/{eng_id}/issuesecuritylevelscheme", headers=auth)
    ).json() == scheme
    assert (await client.get(scheme["self"], headers=auth)).json() == scheme

    # Verify restricted issue ENG-3 links to its security level in ENG's scheme.
    eng3 = (await client.get(f"{base}/issue/ENG-3", headers=auth)).json()
    sec_field = eng3["fields"]["security"]
    assert sec_field["id"] in {lvl["id"] for lvl in scheme["levels"]}
    assert sec_field["self"] == f"{base}/securitylevel/{sec_field['id']}"
    level_resp = await client.get(sec_field["self"], headers=auth)
    assert level_resp.status_code == 200 and level_resp.json()["id"] == sec_field["id"]

    # Fetch paginated members for ENG's security scheme across multiple pages.
    all_members: list[dict[str, Any]] = []
    next_url: str | None = f"{base}/issuesecurityschemes/{scheme['id']}/members"
    params: dict[str, Any] | None = {"maxResults": 10, "expand": "user,group,projectRole"}
    page_count = 0
    while next_url:
        resp = await client.get(next_url, headers=auth, params=params)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        page_count += 1
        all_members.extend(body["values"])
        if body["isLast"]:
            assert "nextPage" not in body
            break
        assert body["nextPage"].startswith(f"{base}/issuesecurityschemes/{scheme['id']}/members?")
        next_url = body["nextPage"]
        params = None
    assert page_count > 1 and len(all_members) == body["total"]

    # Filter members by ENG-3's issueSecurityLevelId and verify exact ACL equivalence!
    filtered = (
        await client.get(
            f"{base}/issuesecurityschemes/{scheme['id']}/members",
            headers=auth,
            params={"issueSecurityLevelId": sec_field["id"], "expand": "user,group,projectRole"},
        )
    ).json()
    assert filtered["isLast"] is True and filtered["total"] == len(filtered["values"]) > 0
    assert all(m["issueSecurityLevelId"] == sec_field["id"] for m in filtered["values"])

    holders = [m["holder"] for m in filtered["values"]]
    assert any(h["type"] == "group" and h["group"]["name"] == "partners" for h in holders)
    assert any(h["type"] == "projectRole" and h["projectRole"]["name"] == "Administrators" for h in holders)
    assert any(h["type"] == "user" and h["user"]["accountId"].startswith("712020:") for h in holders)

    # Expand all holders into Halcyon world IDs and confirm exact match with ENG-3's _read ACL.
    resolved_readers: set[str] = set()
    for h in holders:
        if h["type"] == "group":
            group = ctx.store["groups"].get(h["value"])
            assert group is not None
            resolved_readers.update(group["_members"])
        elif h["type"] == "user":
            user = ctx.store["users"].get(h["value"])
            assert user is not None
            resolved_readers.add(user["_world_id"])
        elif h["type"] == "projectRole":
            role = (await client.get(f"{base}/project/ENG/role/{h['value']}", headers=auth)).json()
            for actor in role["actors"]:
                if actor["type"] == "atlassian-group-role-actor":
                    resolved_readers.update(
                        ctx.store["groups"].get(actor["actorGroup"]["groupId"])["_members"]
                    )
                else:
                    resolved_readers.add(ctx.store["users"].get(actor["actorUser"]["accountId"])["_world_id"])
    raw_eng3 = ctx.store["issues"].first(key="ENG-3")
    assert resolved_readers == set(raw_eng3["_read"])
    assert "p001" in resolved_readers and "p026" not in resolved_readers

    # Without expand, holder nested objects are omitted.
    compact = (
        await client.get(
            f"{base}/issuesecurityschemes/{scheme['id']}/members",
            headers=auth,
            params={"issueSecurityLevelId": sec_field["id"]},
        )
    ).json()
    assert all(
        "user" not in m["holder"] and "group" not in m["holder"] and "projectRole" not in m["holder"]
        for m in compact["values"]
    )

    # OPS has an empty issue security scheme.
    ops_sec = (await client.get(f"{base}/project/OPS/issuesecuritylevelscheme", headers=auth)).json()
    assert ops_sec["id"] == 10001 and ops_sec["levels"] == []
    ops_members = (
        await client.get(f"{base}/issuesecurityschemes/{ops_sec['id']}/members", headers=auth)
    ).json()
    assert ops_members["total"] == 0 and ops_members["isLast"] is True and ops_members["values"] == []

    # Access control: p039 (not in ENG) gets 404 on ENG security scheme, members, and level.
    staff = bearer(await mint(client, SITE, user="p039"))
    assert (
        await client.get(f"{base}/project/ENG/issuesecuritylevelscheme", headers=staff)
    ).status_code == 404
    assert (await client.get(f"{base}/issuesecurityschemes/10000/members", headers=staff)).status_code == 404
    assert (await client.get(sec_field["self"], headers=staff)).status_code == 404
    assert (await client.get(f"{base}/issuesecurityschemes/99999/members", headers=auth)).status_code == 404
    assert (
        await client.get(f"{base}/issuesecurityschemes/10000/members", headers=auth, params={"maxResults": 0})
    ).status_code == 400
