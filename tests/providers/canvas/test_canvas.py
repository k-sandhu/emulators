from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from emulators.testing.helpers import bearer, mint

BASE = "https://canvas.instructure.com"
API = BASE + "/api/v1"
COURSES = API + "/courses"
TASKS = COURSES + "/101/assignments"


async def test_submit_grade_resubmit(make_client: Any) -> None:
    async with make_client("canvas") as client:
        teacher = bearer(await mint(client, BASE, user="p001"))
        student = bearer(await mint(client, BASE, user="maya.chen@halcyonadvisory.example"))
        peer = bearer(await mint(client, BASE, user="p002"))
        data = {
            "assignment[name]": "Review",
            "assignment[published]": "true",
            "assignment[submission_types][]": "online_text_entry",
            "assignment[points_possible]": "50",
            "assignment[due_at]": "2020-12-01T00:00:00Z",
        }
        assert (await client.post(TASKS, headers=student, data=data)).status_code == 401
        created = await client.post(TASKS, headers=teacher, data=data)
        assert created.status_code == 201
        url = f"{TASKS}/{created.json()['id']}"
        subs = url + "/submissions"
        assert (await client.get(subs + "/self", headers=student)).json()["workflow_state"] == "unsubmitted"
        bad = await client.post(
            subs, headers=student, json={"submission": {"submission_type": "online_upload"}}
        )
        assert bad.status_code == 400
        submission = {
            "submission": {"submission_type": "online_text_entry", "body": "<p>Review complete</p>"}
        }
        saved = await client.post(subs, headers=student, json=submission)
        assert saved.status_code == 201 and saved.headers["Location"] == subs + "/18"
        assert saved.json()["attempt"] == 1 and saved.json()["late"]
        assert (await client.get(url, headers=teacher)).json()["has_submitted_submissions"]
        assert (await client.get(subs + "/18", headers=peer)).status_code == 401
        assert (await client.get(subs, headers=student)).status_code == 401
        assert (await client.get(subs + "?workflow_state=submitted", headers=teacher)).json() == [
            saved.json()
        ]
        grade = {"submission[posted_grade]": "90%"}
        assert (await client.put(subs + "/18", headers=student, data=grade)).status_code == 401
        graded = await client.put(subs + "/18", headers=teacher, data=grade)
        assert graded.json()["score"] == 45 and graded.json()["grader_id"] == 1
        assert (await client.get(subs + "/self", headers=student)).json()["workflow_state"] == "graded"
        again = await client.post(subs, headers=student, json=submission)
        assert again.json()["attempt"] == 2 and not again.json()["grade_matches_current_submission"]
        await client.post(BASE + "/_emulator/reset")
        fresh = bearer(await mint(client, BASE, user="p001"))
        assert (await client.get(url, headers=fresh)).status_code == 404


@pytest.mark.parametrize("host", [BASE, "http://localhost:44080/canvas"])
async def test_course_access_roster_paging(make_hub: Any, host: str) -> None:
    hub = make_hub("canvas")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.gateway)) as client:
        courses = host + "/api/v1/courses"
        instructor = await mint(client, host, user="p001")
        roster = courses + "/101/users"
        first = await client.get(roster, params={"access_token": instructor, "enrollment_type[]": "student"})
        assert len(first.json()) == 10
        assert instructor not in first.headers["link"]
        url = first.links["next"]["url"]
        assert url.startswith(roster + "?") and "prev" not in first.links
        second = await client.get(url, headers=bearer(instructor))
        assert "prev" in second.links
        assert first.json()[0]["id"] == 2 and second.json()[0]["id"] == 12
        student = bearer(await mint(client, host, user="p018"))
        taught = await client.get(courses + "?enrollment_type=teacher", headers=student)
        assert [r["id"] for r in taught.json()] == [104]
        assert (await client.get(courses + "/102", headers=student)).status_code == 401
        assert (await client.get(courses + "/104/assignments/1001", headers=student)).status_code == 404


async def test_drafts_and_invalid_input(make_client: Any) -> None:
    async with make_client("canvas") as client:
        teacher = bearer(await mint(client, BASE, user="p001"))
        student = bearer(await mint(client, BASE, user="p002"))
        draft = await client.post(TASKS, headers=teacher, json={"assignment": {"name": "Draft"}})
        assert draft.status_code == 201
        assert (await client.get(TASKS + "?search_term=Draft", headers=student)).json() == []
        assert (await client.get(f"{TASKS}/{draft.json()['id']}", headers=student)).status_code == 404
        path = f"{TASKS}/{draft.json()['id']}"
        publish = {"assignment": {"published": True, "submission_types": ["online_text_entry"]}}
        assert (await client.put(path, headers=student, json=publish)).status_code == 401
        assert (await client.put(path, headers=teacher, json=publish)).status_code == 200
        assert (await client.get(path, headers=student)).json()["published"]
        form = {"submission[submission_type]": "online_text_entry", "submission[body]": "First draft"}
        assert (await client.post(path + "/submissions", headers=student, data=form)).status_code == 201
        hide = {"assignment": {"published": False}}
        assert (await client.put(path, headers=teacher, json=hide)).status_code == 400
        invalid = await client.post(
            TASKS, headers=teacher, json={"assignment": {"name": "Final", "points_possible": "NaN"}}
        )
        assert invalid.status_code == 400 and "errors" in invalid.json()


async def test_oauth_and_scopes(make_client: Any) -> None:
    async with make_client("canvas") as client:
        assert (await client.get(COURSES)).status_code == 401
        for payload in ({"app_only": True}, {"user": "p001", "expires_in": -1}, {"user": "p999"}):
            token = await mint(client, BASE, **payload)
            assert (await client.get(COURSES, headers=bearer(token))).status_code == 401
        auth = BASE + "/login/oauth2"
        app = {"client_id": "1234", "redirect_uri": "https://client.example/cb"}
        grant = await client.get(
            auth + "/auth",
            params={
                **app,
                "response_type": "code",
                "login_hint": "p018",
                "state": "a",
                "scope": "url:GET|/api/v1/courses",
            },
        )
        callback = parse_qs(urlsplit(grant.headers["location"]).query)
        assert callback["state"] == ["a"]
        form = {
            **app,
            "client_secret": "canvas-test",
            "grant_type": "authorization_code",
            "code": callback["code"][0],
        }
        first = (await client.post(auth + "/token", data=form)).json()
        assert first["user"]["id"] == 18 and first["expires_in"] == 3600
        assert (await client.post(auth + "/token", data=form)).status_code == 400
        refresh = await client.post(
            auth + "/token",
            data={**form, "grant_type": "refresh_token", "refresh_token": first["refresh_token"]},
        )
        assert "refresh_token" not in refresh.json()
        headers = bearer(refresh.json()["access_token"])
        assert (await client.get(COURSES, headers=headers)).status_code == 200
        assert (await client.get(TASKS, headers=headers)).status_code == 401
        assert (await client.get(COURSES, headers=bearer(first["access_token"]))).status_code == 401
        assert (await client.delete(auth + "/token", headers=headers)).status_code == 200
        assert (await client.get(COURSES, headers=headers)).status_code == 401
        replay = await client.post(
            auth + "/token",
            data={**form, "grant_type": "refresh_token", "refresh_token": first["refresh_token"]},
        )
        assert replay.status_code == 400
