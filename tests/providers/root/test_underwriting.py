from __future__ import annotations

import hmac
import json
from datetime import timedelta
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest

from emulators.testing.helpers import bearer, mint
from emulators.world.documents import make_pdf

HOST = "https://sandbox.uk.rootplatform.com"
API = HOST + "/v1/insurance"
ACTIONS = HOST + "/_emulator/actions"
KEY = ("root_test_key", "")
EPIC = "https://fhir.epic.com"
FHIR = EPIC + "/interconnect-fhir-oauth/api/FHIR/R4"
CHECKR = "https://api.checkr.com"
CHECKR_KEY = ("checkr_test_key", "")


async def _application(client: httpx.AsyncClient, holder: dict[str, Any], product: str) -> dict[str, str]:
    quote = (
        await client.post(API + "/quotes", auth=KEY, json={"type": product, "sum_assured": 1_000_000})
    ).json()[0]
    body = {
        "policyholder_id": holder["policyholder_id"],
        "quote_package_id": quote["quote_package_id"],
        "billing_day": 31,
    }
    application = (await client.post(API + "/applications", auth=KEY, json=body)).json()
    assert application["status"] == "pending" and application["monthly_premium"] == quote["suggested_premium"]
    assert application["module"]["underwriting_status"] == "awaiting_evidence"
    return {"application_id": application["application_id"]}


async def test_quotes_expire_and_holders_are_isolated(make_client: Any) -> None:
    async with make_client("root") as client:
        holders = API + "/policyholders"
        missing = await client.get(holders)
        assert missing.status_code == 401 and missing.json()["error"]["type"] == "authentication_error"
        assert (await client.get(holders + "?page_size=101", auth=KEY)).status_code == 400
        page = (await client.get(holders, auth=KEY)).json()
        assert len(page) == 30
        assert (await client.get(holders + "?page_size=1&page=2", auth=KEY)).json() == [page[1]]
        owner = bearer(await mint(client, HOST, user="p001"))
        assert (await client.get(holders, headers=owner)).json() == [page[0]]
        assert (
            await client.get(holders + "/" + page[1]["policyholder_id"], headers=owner)
        ).status_code == 404
        assert (await client.post(API + "/quotes", json={}, headers=owner)).status_code == 403
        identity = {"type": "passport", "number": "TESTCOPY", "country": "CA"}
        body = {**page[0], "id": identity}
        person = (await client.post(holders, json=body, auth=KEY)).json()
        assert person["policyholder_id"] != page[0]["policyholder_id"]
        assert (await client.post(holders, json=body, auth=KEY)).status_code == 409
        quote = {"type": "halcyon_life", "sum_assured": 1000}
        assert (
            await client.post(API + "/quotes", json={**quote, "sum_assured": True}, auth=KEY)
        ).status_code == 400
        package = (await client.post(API + "/quotes", auth=KEY, json=quote)).json()[0]
        data = {
            "quote_package_id": package["quote_package_id"],
            "policyholder_id": person["policyholder_id"],
            "billing_day": 1,
        }
        assert (
            await client.post(API + "/applications", auth=KEY, json={**data, "billing_day": 0})
        ).status_code == 400
        client.hub.clock.advance(timedelta(weeks=1))
        expired = await client.post(API + "/applications", auth=KEY, json=data)
        assert expired.status_code == 400 and "expired" in expired.json()["error"]["message"]
        await client.post(HOST + "/_emulator/reset")
        assert (await client.get(holders + "?id_number=TESTCOPY", auth=KEY)).json() == []


@pytest.mark.e2e
async def test_life_evidence_from_epic_and_idempotent_issue(
    make_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    deliveries: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        deliveries.append(request)
        return httpx.Response(204)

    async with make_client("root", "epic") as client:
        settings = client.hub.context("root").settings
        monkeypatch.setitem(settings, "WEBHOOK_URL", "https://events.example/insurance")
        monkeypatch.setitem(settings, "WEBHOOK_SECRET", "test-secret")
        client.hub.webhook_transport = httpx.MockTransport(receive)
        person = (await client.get(API + "/policyholders?id_number=TESTP001", auth=KEY)).json()[0]
        ref = await _application(client, person, "halcyon_life")
        assert (await client.post(API + "/policies", auth=KEY, json=ref)).status_code == 400
        decision = {**ref, "decision": "approved"}
        assert (await client.post(ACTIONS + "/underwrite", json=decision)).status_code == 409

        access = bearer(await mint(client, EPIC, user=person["app_data"]["employee_id"]))
        bundle = (
            await client.get(
                FHIR + "/DocumentReference",
                params={"patient": person["app_data"]["patient_id"]},
                headers=access,
            )
        ).json()
        document = bundle["entry"][0]["resource"]
        attachment = document["content"][0]["attachment"]
        summary = await client.get(
            FHIR + "/" + attachment["url"], headers={**access, "Accept": "application/xml"}
        )
        assert ElementTree.fromstring(summary.content).tag == "{urn:hl7-org:v3}ClinicalDocument"
        action = ACTIONS + "/record_evidence"
        payload = {**ref, "evidence": document, "consent": True}
        assert (await client.post(action, json={**payload, "consent": False})).status_code == 400
        wrong = {**document, "subject": {"reference": "Patient/another"}}
        assert (await client.post(action, json={**payload, "evidence": wrong})).status_code == 400
        review = (await client.post(action, json=payload)).json()
        assert review["module"]["underwriting_status"] == "referred"
        assert review["restricted_data"]["evidence"]["id"] == document["id"]
        assert (await client.post(API + "/policies", auth=KEY, json=ref)).status_code == 400
        approved = (await client.post(ACTIONS + "/underwrite", json=decision)).json()
        assert approved["module"]["underwriting_status"] == "approved"
        issue = API + "/policies?idempotency_key=first"
        policy = (await client.post(issue, auth=KEY, json=ref)).json()
        assert policy["status"] == "active"
        assert (await client.post(issue, auth=KEY, json=ref)).json() == policy
        assert (await client.post(API + "/policies", auth=KEY, json=ref)).status_code == 409
        assert len(deliveries) == 1
        assert json.loads(deliveries[0].content)["policy"] == policy
        assert (
            deliveries[0].headers["X-Hook-Signature-256"]
            == hmac.digest(b"test-secret", deliveries[0].content, "sha256").hex()
        )

        reader = bearer(await mint(client, HOST, user="p001"))
        application = (
            API + "/applications/" + ref["application_id"] + "?include=policy;policyholder;quote_package"
        )
        issued = (await client.get(application, headers=reader)).json()
        assert issued["status"] == "issued" and "restricted_data" not in issued
        assert issued["policy"] == policy
        assert issued["policyholder"]["policy_ids"] == [policy["policy_id"]]
        assert issued["quote_package"]["module"]["type"] == "halcyon_life"
        assert (await client.get(API + "/policies/" + policy["policy_id"], headers=reader)).json() == policy
        assert (
            await client.get(
                API + "/policyholders/" + person["policyholder_id"] + "/policies", headers=reader
            )
        ).json() == [policy]


@pytest.mark.e2e
async def test_driver_evidence_from_checkr_and_decline(make_client: Any) -> None:
    async with make_client("root", "checkr") as client:
        person = (await client.get(API + "/policyholders?id_number=TESTP001", auth=KEY)).json()[0]
        ref = await _application(client, person, "halcyon_motor")
        lookup = await client.get(
            CHECKR + "/v1/candidates", params={"email": person["email"]}, auth=CHECKR_KEY
        )
        candidate = lookup.json()["data"][0]
        doc = await client.post(
            CHECKR + candidate["uri"] + "/documents",
            auth=CHECKR_KEY,
            data={"type": "consent"},
            files={
                "file": (
                    "consent.pdf",
                    make_pdf("Synthetic consent", [candidate["email"]]),
                    "application/pdf",
                )
            },
        )
        order = {
            "candidate_id": candidate["id"],
            "package": "motor_vehicle_report",
            "consent_document_ids": [doc.json()["id"]],
        }
        pending = (await client.post(CHECKR + "/v1/reports", auth=CHECKR_KEY, json=order)).json()
        candidate = (await client.get(CHECKR + candidate["uri"], auth=CHECKR_KEY)).json()
        evidence = {**ref, "evidence": pending, "candidate": candidate, "consent": True}
        action = ACTIONS + "/record_evidence"
        assert (await client.post(action, json=evidence)).status_code == 400
        await client.post(
            CHECKR + "/_emulator/actions/complete_report",
            json={"report_id": pending["id"], "result": "consider"},
        )
        report = (await client.get(CHECKR + pending["uri"], auth=CHECKR_KEY)).json()
        evidence["evidence"] = report
        other = (await client.get(API + "/policyholders?id_number=TESTP002", auth=KEY)).json()[0]
        other_ref = await _application(client, other, "halcyon_motor")
        assert (await client.post(action, json={**evidence, **other_ref})).status_code == 400
        assert (
            await client.post(action, json={**evidence, "evidence": {**report, "id": "unknown"}})
        ).status_code == 400
        assert (
            await client.post(action, json={**evidence, "candidate": {**candidate, "id": "incorrect"}})
        ).status_code == 400
        result = (await client.post(action, json=evidence)).json()
        assert result["restricted_data"]["evidence"]["result"] == "consider"
        decline = (await client.post(ACTIONS + "/underwrite", json={**ref, "decision": "declined"})).json()
        assert decline["status"] == "cancelled"
        assert (await client.post(API + "/policies", auth=KEY, json=ref)).status_code == 409
        assert (await client.get(API + "/applications?status=cancelled", auth=KEY)).json() == [decline]
        assert (await client.get(API + "/policies", auth=KEY)).json() == []
