"""Exercise the Epic R4 sandbox through real hostname routing."""

from __future__ import annotations

from base64 import b64decode
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import fromstring

import httpx
import jwt
import pytest

from emulators.core.ids import b64url, stable_guid
from emulators.testing.helpers import bearer, mint

HOST = "https://fhir.epic.com"
ROOT = HOST + "/interconnect-fhir-oauth/api/FHIR/R4"
PID = stable_guid("patient", "p001")
OTHER = stable_guid("patient", "p002")


async def test_smart_standalone_pkce_and_refresh(make_client: Any) -> None:
    async with make_client("epic") as client:
        metadata = (await client.get(ROOT + "/metadata")).json()
        assert metadata["fhirVersion"] == "4.0.1"
        config = (await client.get(ROOT + "/.well-known/smart-configuration")).json()
        assert config["token_endpoint"] == HOST + "/interconnect-fhir-oauth/oauth2/token"
        verifier = "local-integration-test-verifier".ljust(48, "X")
        redirect = "https://test.example/callback"
        params = {
            "client_id": "client",
            "redirect_uri": redirect,
            "state": "opaque",
            "response_type": "code",
            "scope": "openid fhirUser launch/patient patient/Patient.rs offline_access",
            "login_hint": "eleanor.whitfield@halcyonadvisory.example",
            "aud": ROOT,
            "nonce": "random",
            "code_challenge_method": "S256",
            "code_challenge": b64url(sha256(verifier.encode()).digest()),
        }
        wrong = await client.get(
            config["authorization_endpoint"], params={**params, "aud": "https://test.example/r4"}
        )
        assert wrong.status_code == 400
        response = await client.get(config["authorization_endpoint"], params=params)
        assert response.status_code == 302
        result = parse_qs(urlsplit(response.headers["location"]).query)
        assert result["state"] == ["opaque"]
        token_url = config["token_endpoint"]
        data = {
            "grant_type": "authorization_code",
            "client_id": "client",
            "code": result["code"][0],
            "redirect_uri": redirect,
            "code_verifier": verifier,
        }
        bad = await client.post(token_url, data={**data, "code_verifier": "wrong"})
        assert bad.json()["error"] == "invalid_grant"
        tokens = (await client.post(token_url, data=data)).json()
        assert tokens["patient"] == PID
        key = (await client.get(config["jwks_uri"])).json()["keys"][0]
        claims = jwt.decode(
            tokens["id_token"],
            jwt.PyJWK(key).key,
            algorithms=["RS256"],
            audience="client",
            options={"verify_exp": False, "verify_iat": False},
        )
        assert claims["fhirUser"] == f"{ROOT}/Patient/{PID}"
        assert claims["nonce"] == "random"
        assert (await client.post(token_url, data=data)).status_code == 400
        refreshed = (
            await client.post(
                token_url,
                data={
                    "grant_type": "refresh_token",
                    "client_id": "client",
                    "refresh_token": tokens["refresh_token"],
                },
            )
        ).json()
        client.headers.update(bearer(refreshed["access_token"]))
        assert (await client.get(f"{ROOT}/Patient/{PID}")).json()["name"][0]["family"] == "Whitfield"
        assert (await client.get(f"{ROOT}/Patient/{OTHER}")).status_code == 404
        assert (await client.get(f"{ROOT}/Observation?patient={PID}&category=vital-signs")).status_code == 403


@pytest.mark.parametrize("host", [HOST, "http://localhost:44080/epic"])
async def test_patient_lab_chart_and_paging(make_hub: Any, host: str) -> None:
    root = ROOT.replace(HOST, host)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_hub("epic").gateway)) as client:
        client.headers.update(bearer(await mint(client, host, user="p001")))
        patients = (await client.get(root + "/Patient?identifier=p001&family=whit")).json()
        assert patients["entry"][0]["resource"]["id"] == PID
        assert (await client.get(root + "/Patient?identifier=p002")).json()["total"] == 0
        search = f"{root}/Observation?patient={PID}&category=vital-signs&_count=1"
        first = (await client.get(search)).json()
        assert first["total"] == 2
        link = next(link["url"] for link in first["link"] if link["relation"] == "next")
        assert link.startswith(root + "/Observation?sessionID=")
        second = (await client.get(link)).json()
        assert second["entry"][0]["fullUrl"] != first["entry"][0]["fullUrl"]
        assert (
            await client.get(link, headers=bearer(await mint(client, host, user="p002")))
        ).status_code == 400
        labs = (
            await client.get(
                root + "/Observation",
                params={
                    "subject": "Patient/" + PID,
                    "code": "http://loinc.org|718-7",
                    "date": "ge2026-10-01",
                },
            )
        ).json()
        assert labs["total"] == 1
        report = (
            await client.get(root + "/DiagnosticReport", params={"patient": PID, "category": "LAB"})
        ).json()
        ref = report["entry"][0]["resource"]["result"][0]["reference"]
        result = await client.get(root + "/" + ref)
        assert result.json() == labs["entry"][0]["resource"]
        encounter = (await client.get(root + "/" + result.json()["encounter"]["reference"])).json()
        assert encounter["subject"] == {"reference": "Patient/" + PID}
        assert (await client.get(root + "/Observation")).status_code == 400


async def test_document_as_cda_and_fhir_binary(make_client: Any) -> None:
    async with make_client("epic") as client:
        client.headers.update(bearer(await mint(client, HOST, user="p001")))
        bundle = (await client.get(f"{ROOT}/DocumentReference?patient={PID}")).json()
        attachment = bundle["entry"][0]["resource"]["content"][0]["attachment"]
        url = ROOT + "/" + attachment["url"]
        xml = await client.get(url, headers={"Accept": "application/xml"})
        assert xml.headers["content-type"] == "application/xml"
        cda = fromstring(xml.content)
        assert cda.tag == "{urn:hl7-org:v3}ClinicalDocument"
        assert cda.find(".//{*}patientRole/{*}id").attrib["extension"] == "p001"
        assert cda.find(".//{*}observation/{*}code[@code='718-7']") is not None
        binary = (await client.get(url, headers={"Accept": "application/fhir+json"})).json()
        assert b64decode(binary["data"]) == xml.content
        assert "_blob" not in binary
        assert (
            await client.get(url, headers=bearer(await mint(client, HOST, user="p002")))
        ).status_code == 404
        assert (await client.get(url, headers={"Accept": "application/pdf"})).status_code == 406


async def test_auth_errors_and_scope_granularity(make_client: Any) -> None:
    async with make_client("epic") as client:
        resource = f"{ROOT}/Patient/{PID}"
        for token in (None, "invalid", await mint(client, HOST, expires_in=-1)):
            response = await client.get(resource, headers=bearer(token) if token else {})
            assert response.status_code == 401
            assert response.json()["resourceType"] == "OperationOutcome"
            assert response.headers["www-authenticate"] == "Bearer"
        for scope in ("system/Patient.rs", "patient/Patient.s", "patient/Observation.read"):
            token = await mint(client, HOST, user="p001", scopes=[scope])
            assert (await client.get(resource, headers=bearer(token))).status_code == 403
        token = await mint(client, HOST, user="p001", scopes=["patient/Patient.s"])
        assert (await client.get(ROOT + "/Patient?_id=" + PID, headers=bearer(token))).json()["total"] == 1
        assert (await client.get(ROOT + "/_grants", headers=bearer(token))).status_code == 404
