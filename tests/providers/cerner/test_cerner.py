"""Exchange chart evidence between two independently authenticated EMRs."""

from __future__ import annotations

from base64 import b64encode
from typing import Any
from xml.etree.ElementTree import fromstring

from emulators.core.ids import stable_guid
from emulators.testing.helpers import bearer, mint

HOST = "https://fhir-ehr.cerner.com"
TENANT = "ec2458f2-1e24-41c8-b71b-0e701af7583d"
ROOT = f"{HOST}/r4/{TENANT}"
PID = stable_guid("patient", "p001")
EPIC = "https://fhir.epic.com"


async def test_backend_chart_and_generated_ccd(make_client: Any) -> None:
    async with make_client("cerner") as client:
        config = (await client.get(ROOT + "/.well-known/smart-configuration")).json()
        assert (
            config["token_endpoint"]
            == f"https://authorization.cerner.com/tenants/{TENANT}/protocols/oauth2/profiles/smart-v1/token"
        )
        response = await client.post(
            config["token_endpoint"],
            auth=("fake-client", "test-secret"),
            data={"grant_type": "client_credentials", "scope": "system/*.read"},
        )
        client.headers.update(bearer(response.json()["access_token"]))
        query = f"{ROOT}/Observation?patient={PID}&category=vital-signs&_count=1"
        first = (await client.get(query)).json()
        url = next(link["url"] for link in first["link"] if link["relation"] == "next")
        assert "-pageContext=" in url and "-pageDirection=NEXT" in url
        assert (await client.get(url)).json()["entry"][0]["fullUrl"] != first["entry"][0]["fullUrl"]
        params = {"patient": PID, "type": "http://loinc.org|34133-9"}
        docs = (await client.get(ROOT + "/DocumentReference/$docref", params=params)).json()
        assert docs["total"] == 1
        url = docs["entry"][0]["resource"]["content"][0]["attachment"]["url"]
        assert url == ROOT + "/Binary/$autogen-ccd-if?patient=" + PID
        assert (await client.get(url)).json()["resourceType"] == "Binary"
        summary = await client.get(url, headers={"Accept": "application/xml"})
        assert fromstring(summary.content).find(".//{*}patientRole/{*}id").attrib["extension"] == "p001"
        assert (
            await client.get(ROOT + "/DocumentReference/$docref", params={"patient": PID})
        ).status_code == 400
        for scopes in (["patient/Binary.read"], ["patient/DocumentReference.read"]):
            token = await mint(client, HOST, user="p001", scopes=scopes)
            assert (await client.get(url, headers=bearer(token))).status_code == 403
        other = await mint(client, HOST, user="p002")
        assert (await client.get(url, headers=bearer(other))).status_code == 404


async def test_document_transfer_epic_to_millennium(make_client: Any) -> None:
    async with make_client("epic", "cerner") as client:
        source = EPIC + "/interconnect-fhir-oauth/api/FHIR/R4"
        client.headers.update(bearer(await mint(client, EPIC, user="p001")))
        query = (await client.get(source + "/DocumentReference", params={"patient": PID})).json()
        doc = query["entry"][0]["resource"]
        attachment = doc["content"][0]["attachment"]
        data = (
            await client.get(source + "/" + attachment["url"], headers={"Accept": "application/xml"})
        ).content
        target = ROOT + "/DocumentReference"
        assert (await client.get(target, params={"patient": PID})).status_code == 401
        client.headers.update(bearer(await mint(client, HOST, user="p001")))
        assert (await client.post(target, json=doc)).status_code == 403
        write = await mint(client, HOST, app_only=True, scopes=["system/DocumentReference.c"])
        assert (await client.post(target, json=doc, headers=bearer(write))).status_code == 422
        doc["content"] = [
            {
                "attachment": {
                    "contentType": "application/xml;charset=utf-8",
                    "data": b64encode(data).decode(),
                    "title": "External summary",
                }
            }
        ]
        response = await client.post(
            target, json=doc, headers={**bearer(write), "Content-Type": "application/fhir+json"}
        )
        assert response.status_code == 201 and response.content == b""
        assert response.headers["etag"] == 'W/"1"'
        location = response.headers["location"]
        assert location.startswith(target + "/")
        read = (await client.get(location)).json()
        uploaded = read["content"][0]["attachment"]
        assert "data" not in uploaded
        assert (await client.get(uploaded["url"], headers={"Accept": "application/xml"})).content == data
        assert (await client.get(location, headers=bearer(write))).status_code == 403
        docs = (await client.get(target, params={"patient": PID, "type": "34133-9"})).json()
        assert docs["entry"][0]["fullUrl"] == location
        assert (await client.get(target, params={"patient": PID})).json()["total"] == 2
        await client.post(HOST + "/_emulator/reset")
        client.headers.update(bearer(await mint(client, HOST, user="p001")))
        assert (await client.get(location)).status_code == 404
        assert (await client.get(uploaded["url"])).status_code == 404
        assert (await client.get(target, params={"patient": PID})).json()["total"] == 1


async def test_reject_mismatched_patient_and_corrupt_data(make_client: Any) -> None:
    async with make_client("cerner") as client:
        client.headers.update(bearer(await mint(client, HOST)))
        docs = ROOT + "/DocumentReference"
        doc = (await client.get(docs, params={"patient": PID})).json()["entry"][0]["resource"]
        attachment = doc["content"][0]["attachment"]
        attachment["data"] = "!!"
        assert (await client.post(docs, json=doc)).status_code == 422
        attachment["data"] = b64encode(b"Note").decode()
        doc["subject"]["reference"] = "Patient/" + stable_guid("patient", "p002")
        assert (await client.post(docs, json=doc)).status_code == 422
        assert (await client.get(docs, params={"patient": PID})).json()["total"] == 1
        assert (
            await client.post(docs, content=b"{", headers={"Content-Type": "application/fhir+json"})
        ).status_code == 400
        assert (await client.post(docs, content=b"{}")).status_code == 415
