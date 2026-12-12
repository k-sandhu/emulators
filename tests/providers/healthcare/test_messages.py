from __future__ import annotations

import base64
from typing import Any

import pytest

from emulators.testing.helpers import bearer, mint

HOST = "https://healthcare.googleapis.com"
BASE = HOST + "/v1/projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main/messages"


@pytest.mark.e2e
async def test_resolve_admission_to_epic_chart(make_client: Any) -> None:
    async with make_client("healthcare", "epic") as c:
        access = bearer(await mint(c, HOST))
        page = await c.get(
            BASE, params={"view": "PARSED_ONLY", "filter": 'PatientId("p001", "MRN")'}, headers=access
        )
        (admission,) = page.json()["hl7V2Messages"]
        mrn = admission["parsedData"]["segments"][2]["fields"]["3.1"]
        epic = "https://fhir.epic.com"
        base = epic + "/interconnect-fhir-oauth/api/FHIR/R4"
        c.headers.update(bearer(await mint(c, epic, user=mrn, scopes=["patient/*.rs"])))
        patient = (await c.get(base + "/Patient", params={"identifier": mrn})).json()["entry"][0]["resource"]
        query = {"patient": patient["id"], "clinical-status": "active"}
        problems = await c.get(base + "/Condition", params={**query, "category": "problem-list-item"})
        assert problems.json()["entry"][0]["resource"]["subject"]["reference"] == "Patient/" + patient["id"]
        allergies = await c.get(base + "/AllergyIntolerance", params=query)
        ref = allergies.json()["entry"][0]["fullUrl"]
        assert (await c.get(ref)).json()["category"] == ["food"]
        c.headers.update(bearer(await mint(c, epic, user="p002")))
        assert (await c.get(ref)).status_code == 404
        assert (await c.get(base + "/Condition", params=query)).json()["total"] == 0


async def test_scoped_access_and_paging(make_client: Any) -> None:
    async with make_client("healthcare", "google") as c:
        assert (await c.get(BASE)).status_code == 401
        assert (await c.get(BASE, headers=bearer(await mint(c, HOST, expires_in=0)))).status_code == 401
        c.headers.update(bearer(await mint(c, HOST, scopes=["email"])))
        assert (await c.get(BASE)).status_code == 403
        c.headers.update(
            bearer(
                await mint(
                    c,
                    "https://oauth2.googleapis.com",
                    scopes=["https://www.googleapis.com/auth/cloud-healthcare"],
                )
            )
        )
        first = (await c.get(BASE, params={"pageSize": 1})).json()
        item = first["hl7V2Messages"][0]
        assert set(item) == {"name"}
        second = (await c.get(BASE, params={"pageSize": 1, "pageToken": first["nextPageToken"]})).json()
        assert second["hl7V2Messages"][0] != item
        assert (await c.get(BASE, params={"pageToken": "bogus"})).status_code == 400
        c.headers.update(bearer(await mint(c, HOST, user="p018")))
        result = (await c.get(BASE, params={"view": "PARSED_ONLY"})).json()["hl7V2Messages"]
        assert len(result) == 1 and result[0]["patientIds"] == [{"type": "MRN", "value": "p018"}]
        assert "data" not in result[0]
        assert (await c.get(HOST + "/v1/" + item["name"])).status_code == 404
        assert (await c.delete(HOST + "/v1/" + result[0]["name"])).status_code == 403


async def test_reject_and_reset(make_client: Any) -> None:
    async with make_client("healthcare") as c:
        c.headers.update(bearer(await mint(c, HOST)))
        assert (await c.post(BASE + ":ingest", json={"message": {"data": "!!"}})).status_code == 400
        body = {"message": {"data": base64.b64encode(b"PID|1").decode()}}
        response = await c.post(BASE + ":ingest", json=body)
        assert b"MSA|AR|" in base64.b64decode(response.json()["hl7Ack"])
        assert (await c.post(BASE, json=body)).status_code == 400
        rows = (await c.get(BASE)).json()["hl7V2Messages"]
        assert len(rows) == 45
        url = HOST + "/v1/" + rows[0]["name"]
        assert (await c.delete(url)).json() == {}
        assert (await c.get(url)).status_code == 404
        await c.post(HOST + "/_emulator/reset")
        assert (await c.get(url)).status_code == 401
        c.headers.update(bearer(await mint(c, HOST)))
        assert (await c.get(url)).status_code == 200
