"""Microsoft Search (``POST /search/query``), the People API, followed sites and path casing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from emulators.providers.microsoft import common as c
from emulators.providers.microsoft.search import Doc as SearchDoc
from emulators.providers.microsoft.search import parse, words
from emulators.testing.helpers import bearer, mint

BASE = "https://graph.microsoft.com"
MAYA = "p018"  # Partner, Advisory
REPORT = "Q3 2026 Management Report.pdf"


async def search(client: Any, text: str, kinds: tuple[str, ...] = ("driveItem",), **more: Any) -> Any:
    request = {"entityTypes": list(kinds), "query": {"queryString": text}, **more}
    return await client.post("/v1.0/search/query", json={"requests": [request]})


def container(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()["value"][0]["hitsContainers"][0]


def names(response: Any) -> list[str]:
    return [hit["resource"]["name"] for hit in container(response).get("hits", [])]


@pytest.mark.parametrize("version", ["v1.0", "beta"])
async def test_search_response_shape(make_client: Callable[..., Any], version: str) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        request = {"entityTypes": ["driveItem"], "query": {"queryString": "Q3 management report"}}
        result = await client.post(f"/{version}/search/query", json={"requests": [request]})
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["@odata.context"] == (
            f"{BASE}/{version}/$metadata#Collection(microsoft.graph.searchResponse)"
        )
        response = body["value"][0]
        assert response["searchTerms"] == ["q3", "management", "report"]
        hits = response["hitsContainers"][0]
        assert hits["total"] == len(hits["hits"]) >= 1 and hits["moreResultsAvailable"] is False
        hit = hits["hits"][0]
        assert set(hit) == {"hitId", "rank", "summary", "resource"}
        assert hit["rank"] == 1 and hit["hitId"] == hit["resource"]["id"]
        resource = hit["resource"]
        assert resource["@odata.type"] == "#microsoft.graph.driveItem"
        assert resource["name"] == REPORT
        assert {"driveId", "id"} <= set(resource["parentReference"])
        assert not any(key.startswith("_") for key in resource)


async def test_a_file_hit_opens_with_the_ids_it_carries(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        resource = container(await search(client, "Q3 management report"))["hits"][0]["resource"]
        drive, item = resource["parentReference"]["driveId"], resource["id"]
        fetched = await client.get(f"/v1.0/drives/{drive}/items/{item}")
        assert fetched.status_code == 200 and fetched.json()["name"] == REPORT
        content = await client.get(f"/v1.0/drives/{drive}/items/{item}/content", follow_redirects=True)
        assert content.status_code == 200 and content.content[:4] == b"%PDF"


async def test_free_text_matches_whole_words_in_names_and_content(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        assert REPORT in names(await search(client, "management"))
        # Words, not substrings: "manage" is not "management"; a trailing star makes it a prefix.
        assert REPORT not in names(await search(client, "manage"))
        assert REPORT in names(await search(client, "manage*"))
        assert names(await search(client, '"management report"'))[0] == REPORT
        assert REPORT not in names(await search(client, '"report management"'))
        # Text inside a document is indexed as well as its name.
        ctx = client.hub.contexts["microsoft"]
        document = next(d for d in ctx.world.documents if d.kind == "docx" and len(d.paragraphs) > 1)
        phrase = " ".join(words(document.paragraphs[1])[:4])
        assert document.name in names(await search(client, f'"{phrase}"', size=200))


async def test_boolean_operators_and_property_restrictions(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        sheets = names(await search(client, "Orchid filetype:xlsx", size=200))
        assert sheets and all(name.endswith(".xlsx") for name in sheets)
        either = container(await search(client, "filetype:xlsx OR filetype:pdf", size=1))["total"]
        only_sheets = container(await search(client, "filetype:xlsx", size=1))["total"]
        only_pdfs = container(await search(client, "filetype:pdf", size=1))["total"]
        assert either == only_sheets + only_pdfs > only_sheets > 0
        assert container(await search(client, "management NOT report"))["total"] == 0 or REPORT not in names(
            await search(client, "management NOT report", size=200)
        )
        assert REPORT not in names(await search(client, "management -report", size=200))
        assert names(await search(client, 'filename:"Q3 2026 Management Report"')) == [REPORT]
        scoped = container(
            await search(client, 'path:"https://halcyonadvisory.sharepoint.com/sites/Finance"')
        )
        assert scoped["total"] > 0
        assert all("/sites/Finance" in hit["resource"]["webUrl"] for hit in scoped["hits"])


async def test_paging_with_from_and_size(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        first = container(await search(client, "filetype:docx", size=3))
        second = container(await search(client, "filetype:docx", size=3, **{"from": 3}))
        assert first["total"] == second["total"] > 6
        assert first["moreResultsAvailable"] is True
        assert [hit["rank"] for hit in first["hits"]] == [1, 2, 3]
        assert [hit["rank"] for hit in second["hits"]] == [4, 5, 6]
        assert not {hit["hitId"] for hit in first["hits"]} & {hit["hitId"] for hit in second["hits"]}
        past = container(await search(client, "filetype:docx", **{"from": first["total"]}))
        assert "hits" not in past and past["moreResultsAvailable"] is False
        nothing = container(await search(client, "zzzunmatchedzzz"))
        assert nothing == {"total": 0, "moreResultsAvailable": False}


async def test_results_are_trimmed_to_what_the_caller_can_open(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        hub = client.hub
        ctx = hub.contexts["microsoft"]
        everything = bearer(await mint(client, BASE, app_only=True))
        maya = bearer(await mint(client, BASE, user=MAYA))
        outsider = next(p for p in hub.world.people if p.is_external)
        guest = bearer(await mint(client, BASE, user=outsider.id))
        query = {"entityTypes": ["driveItem"], "query": {"queryString": "filetype:docx"}, "size": 1000}
        seen_by_maya = container(
            await client.post("/v1.0/search/query", json={"requests": [query]}, headers=maya)
        )
        for hit in seen_by_maya["hits"][:15]:
            drive, item = hit["resource"]["parentReference"]["driveId"], hit["hitId"]
            opened = await client.get(f"/v1.0/drives/{drive}/items/{item}", headers=maya)
            assert opened.status_code == 200, opened.text
        app = container(
            await client.post(
                "/v1.0/search/query", json={"requests": [{**query, "region": "NAM"}]}, headers=everything
            )
        )
        seen_by_guest = container(
            await client.post("/v1.0/search/query", json={"requests": [query]}, headers=guest)
        )
        total = len([i for i in ctx.store["ms_drive_items"] if i["name"].endswith(".docx")])
        assert app["total"] == total >= seen_by_maya["total"] > seen_by_guest["total"]


async def test_sites_drives_and_list_items(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        found = container(await search(client, "finance", kinds=("site",)))
        assert [hit["resource"]["displayName"] for hit in found["hits"]] == ["Finance & Operations"]
        assert found["hits"][0]["resource"]["@odata.type"] == "#microsoft.graph.site"
        by_id = await client.get(f"/v1.0/sites/{found['hits'][0]['hitId']}")
        assert by_id.status_code == 200
        library = (await client.get(f"/v1.0/sites/{found['hits'][0]['hitId']}/drive")).json()
        drives = container(await search(client, f'"{library["name"]}"', kinds=("drive",), size=200))
        assert library["id"] in {hit["hitId"] for hit in drives["hits"]}
        assert drives["hits"][0]["resource"]["@odata.type"] == "#microsoft.graph.drive"
        items = container(await search(client, "Q3 management report", kinds=("listItem",)))
        resource = items["hits"][0]["resource"]
        assert resource["@odata.type"] == "#microsoft.graph.listItem"
        assert resource["fields"] == {"title": REPORT} and resource["webUrl"].endswith(".pdf")
        # Asked for together, a file comes back once, as a driveItem.
        both = container(await search(client, "Q3 management report", kinds=("driveItem", "listItem")))
        assert [hit["resource"]["@odata.type"] for hit in both["hits"]] == ["#microsoft.graph.driveItem"]
        mixed = container(await search(client, "finance", kinds=("driveItem", "site"), size=200))
        assert "#microsoft.graph.site" in {hit["resource"]["@odata.type"] for hit in mixed["hits"]}


async def test_messages_events_and_people(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        ctx = client.hub.contexts["microsoft"]
        uid = c.user_id(client.hub.world, MAYA)
        message = next(
            m for m in ctx.store["mail_messages"].where(_owner=uid) if len(words(m["subject"])) >= 3
        )
        phrase = " ".join(words(message["subject"])[:3])
        mail = container(await search(client, f'subject:"{phrase}"', kinds=("message",)))
        assert mail["total"] >= 1 and len(mail["hits"]) <= 25
        hit = mail["hits"][0]["resource"]
        assert hit["@odata.type"] == "#microsoft.graph.message"
        assert phrase in " ".join(words(hit["subject"])) and "body" not in hit
        assert (await client.get(f"/v1.0/me/messages/{hit['id']}")).status_code == 200
        with_files = container(await search(client, "hasattachment:true", kinds=("message",)))
        assert all(h["resource"]["hasAttachments"] for h in with_files.get("hits", []))
        # Only the caller's own mailbox is searched.
        other = next(m for m in ctx.store["mail_messages"] if m["_owner"] != uid)
        owned = {m["id"] for m in ctx.store["mail_messages"].where(_owner=uid)}
        every = container(await search(client, "the OR a OR to OR for", kinds=("message",), size=25))
        assert other["id"] not in {h["hitId"] for h in every.get("hits", [])}
        assert {h["hitId"] for h in every.get("hits", [])} <= owned

        events = container(await search(client, "Leadership Sync", kinds=("event",)))
        assert events["total"] >= 1
        event = events["hits"][0]["resource"]
        assert event["@odata.type"] == "#microsoft.graph.event" and "Leadership" in event["subject"]
        assert (await client.get(f"/v1.0/me/events/{event['id']}")).status_code == 200

        people = container(await search(client, "Samuel Osei", kinds=("person",)))
        person = people["hits"][0]["resource"]
        assert person["@odata.type"] == "#microsoft.graph.person"
        assert person["displayName"] == "Samuel Osei"
        assert person["scoredEmailAddresses"][0]["address"] == "samuel.osei@halcyonadvisory.example"


async def test_several_requests_and_invalid_requests(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        maya = bearer(await mint(client, BASE, user=MAYA))
        app = bearer(await mint(client, BASE, app_only=True))
        two = await client.post(
            "/v1.0/search/query",
            headers=maya,
            json={
                "requests": [
                    {"entityTypes": ["site"], "query": {"queryString": "finance"}},
                    {"entityTypes": ["person"], "query": {"queryString": "Maya"}},
                ]
            },
        )
        assert two.status_code == 200 and len(two.json()["value"]) == 2
        bad_bodies: list[Any] = [
            {},
            {"requests": []},
            {"requests": [{"query": {"queryString": "x"}}]},
            {"requests": [{"entityTypes": ["driveItem"]}]},
            {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": " "}}]},
            {"requests": [{"entityTypes": ["nonsense"], "query": {"queryString": "x"}}]},
            {"requests": [{"entityTypes": ["message", "driveItem"], "query": {"queryString": "x"}}]},
            {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": "x"}, "size": -1}]},
            {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": "x"}, "from": "0"}]},
        ]
        for body in bad_bodies:
            result = await client.post("/v1.0/search/query", headers=maya, json=body)
            assert result.status_code == 400, (body, result.text)
            assert result.json()["error"]["code"] == "BadRequest"
        # Application permissions need a region, and cannot search a mailbox.
        files = {"entityTypes": ["driveItem"], "query": {"queryString": "report"}}
        assert (
            await client.post("/v1.0/search/query", headers=app, json={"requests": [files]})
        ).status_code == 400
        with_region = await client.post(
            "/v1.0/search/query", headers=app, json={"requests": [{**files, "region": "NAM"}]}
        )
        assert with_region.status_code == 200
        mailbox = {"entityTypes": ["message"], "query": {"queryString": "report"}, "region": "NAM"}
        assert (
            await client.post("/v1.0/search/query", headers=app, json={"requests": [mailbox]})
        ).status_code == 400
        assert (await client.post("/v1.0/search/query", json={"requests": [files]})).status_code == 401


def test_query_language() -> None:
    def doc(title: str, body: str = "", **props: str) -> SearchDoc:
        return SearchDoc("driveItem", {"id": title}, title, body, props)

    letter = doc("Engagement Letter.docx", "Fees are billed monthly.", filetype="docx", author="Maya Chen")
    budget = doc("Budget 2026.xlsx", "Travel and fees by month", filetype="xlsx", author="Noah Williams")

    def hits(text: str) -> list[str]:
        query = parse(text)
        return [d.record["id"] for d in (letter, budget) if query.match(d)]

    assert hits("fees") == ["Engagement Letter.docx", "Budget 2026.xlsx"]
    assert hits("fee") == ["Engagement Letter.docx", "Budget 2026.xlsx"]  # singular finds plural
    assert hits("fees monthly") == ["Engagement Letter.docx"]
    assert hits("fees AND monthly") == ["Engagement Letter.docx"]
    assert hits("letter OR budget") == ["Engagement Letter.docx", "Budget 2026.xlsx"]
    assert hits("fees NOT travel") == ["Engagement Letter.docx"]
    assert hits("fees -travel") == ["Engagement Letter.docx"]
    assert hits('"billed monthly"') == ["Engagement Letter.docx"]
    assert hits("bill*") == ["Engagement Letter.docx"]
    assert hits("bill") == []
    assert hits("fees filetype:xlsx") == ["Budget 2026.xlsx"]
    assert hits("FileType:.XLSX") == ["Budget 2026.xlsx"]
    assert hits('author:"maya chen"') == ["Engagement Letter.docx"]
    assert hits("(letter OR budget) filetype:docx") == ["Engagement Letter.docx"]
    assert hits("fees unknownproperty:whatever") == ["Engagement Letter.docx", "Budget 2026.xlsx"]
    assert parse('fees "billed monthly" -travel filetype:docx').terms == ["fees", "billed monthly"]


async def test_people_api(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        uid = c.user_id(client.hub.world, MAYA)
        result = await client.get("/v1.0/me/people")
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["@odata.context"] == f"{BASE}/v1.0/$metadata#users('{uid}')/people"
        people = body["value"]
        assert len(people) == 10 and "@odata.nextLink" in body
        assert uid not in {person["id"] for person in people}
        scores = [person["scoredEmailAddresses"][0]["relevanceScore"] for person in people]
        assert scores == sorted(scores, reverse=True) and scores[0] > 0
        first = people[0]
        assert first["personType"] == {"class": "Person", "subclass": "OrganizationUser"}
        assert {"displayName", "givenName", "surname", "jobTitle", "department", "userPrincipalName"} <= set(
            first
        )
        assert first["scoredEmailAddresses"][0]["address"].endswith("@halcyonadvisory.example")
        following = (await client.get(body["@odata.nextLink"])).json()["value"]
        assert following and not {p["id"] for p in following} & {p["id"] for p in people}

        found = await client.get("/v1.0/me/people", params={"$search": '"Samuel Osei"'})
        assert [person["displayName"] for person in found.json()["value"]] == ["Samuel Osei"]
        chosen = await client.get(
            "/v1.0/me/people", params={"$top": 3, "$select": "displayName,scoredEmailAddresses"}
        )
        assert len(chosen.json()["value"]) == 3
        assert set(chosen.json()["value"][0]) == {"id", "displayName", "scoredEmailAddresses"}
        team = await client.get("/v1.0/me/people", params={"$filter": "department eq 'Advisory'", "$top": 50})
        assert team.json()["value"] and {p["department"] for p in team.json()["value"]} == {"Advisory"}
        same = await client.get(f"/v1.0/users/{uid}/people")
        assert [p["id"] for p in same.json()["value"]] == [p["id"] for p in people]
        assert (await client.get("/v1.0/users/nobody@halcyonadvisory.example/people")).status_code == 404

        app = bearer(await mint(client, BASE, app_only=True))
        assert (await client.get("/v1.0/me/people", headers=app)).status_code == 400
        assert (await client.get(f"/v1.0/users/{uid}/people", headers=app)).status_code == 200


async def test_followed_sites_and_site_keyword_search(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        uid = c.user_id(client.hub.world, MAYA)
        followed = await client.get("/v1.0/me/followedSites")
        assert followed.status_code == 200, followed.text
        assert followed.json()["@odata.context"] == f"{BASE}/v1.0/$metadata#sites"
        titles = {site["displayName"] for site in followed.json()["value"]}
        assert {"Client Engagements", "Finance & Operations"} <= titles
        for site in followed.json()["value"]:
            assert (await client.get(f"/v1.0/sites/{site['id']}/drive")).status_code == 200
        own = await client.get(f"/v1.0/users/{uid}/followedSites")
        assert {site["displayName"] for site in own.json()["value"]} == titles
        other = c.user_id(client.hub.world, "p030")
        assert (await client.get(f"/v1.0/users/{other}/followedSites")).status_code == 403

        every = (await client.get("/v1.0/sites")).json()["value"]
        starred = (await client.get("/v1.0/sites", params={"search": "*"})).json()["value"]
        assert [site["id"] for site in starred] == [site["id"] for site in every] and len(every) > 2
        finance = (await client.get("/v1.0/sites", params={"search": "finance"})).json()["value"]
        assert [site["displayName"] for site in finance] == ["Finance & Operations"]
        # The keyword is matched as text, also where it is only part of a word.
        partial = (await client.get("/v1.0/sites", params={"search": "engage"})).json()["value"]
        assert [site["displayName"] for site in partial] == ["Client Engagements"]
        assert (await client.get("/v1.0/sites", params={"search": "zzzz"})).json()["value"] == []


async def test_path_names_are_matched_without_regard_to_case(make_client: Callable[..., Any]) -> None:
    async with make_client("microsoft", base_url=BASE) as client:
        client.headers.update(bearer(await mint(client, BASE, user=MAYA)))
        window = {"startDateTime": "2026-10-19T00:00:00Z", "endDateTime": "2026-10-20T00:00:00Z"}
        exact = await client.get("/v1.0/me/calendarView", params=window)
        lower = await client.get("/v1.0/me/calendarview", params=window)
        assert lower.status_code == 200 and lower.json()["value"] == exact.json()["value"]
        for path in (
            "/v1.0/me/mailfolders/inbox/messages",
            "/v1.0/Me/MailFolders/inbox/Messages",
            "/V1.0/ME/MESSAGES",
            "/v1.0/me/drive/Root/Children",
            "/v1.0/me/joinedteams",
            "/v1.0/me/followedsites",
            "/v1.0/Users",
        ):
            result = await client.get(path, params={"$top": 1})
            assert result.status_code == 200, (path, result.text)
        # Identifiers and addressed paths keep their case.
        folder = (await client.get("/v1.0/me/drive/root/children", params={"$top": 1})).json()["value"][0]
        by_path = await client.get(f"/v1.0/me/drive/root:/{folder['name']}")
        assert by_path.status_code == 200 and by_path.json()["id"] == folder["id"]
        assert (await client.get(f"/v1.0/me/drive/ITEMS/{folder['id']}")).status_code == 200
        assert (await client.get(f"/v1.0/me/drive/items/{folder['id'].lower()}x")).status_code == 404
        assert (await client.get("/v1.0/me/nosuchsegment")).status_code == 404
        # The documented short form of drive search.
        assert (await client.get("/v1.0/me/drive/search(q='notes')")).status_code == 200
