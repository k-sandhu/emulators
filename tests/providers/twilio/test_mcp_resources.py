"""HTTP invariants beyond the upstream MCP package's happy-path workflows."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from .conftest import account_base


async def test_sip_resources_enforce_parent_and_account_boundaries(twilio: httpx.AsyncClient) -> None:
    base = account_base(twilio)
    one = (await twilio.post(base + "/SIP/CredentialLists.json", data={"FriendlyName": "First"})).json()
    two = (await twilio.post(base + "/SIP/CredentialLists.json", data={"FriendlyName": "Second"})).json()
    parent = base + "/SIP/CredentialLists/" + one["sid"]
    credential = await twilio.post(
        parent + "/Credentials.json", data={"Username": "halcyon", "Password": "Synthetic123!"}
    )
    assert credential.status_code == 201
    assert "password" not in credential.json()
    identifier = credential.json()["sid"]
    wrong_parent = await twilio.get(
        base + "/SIP/CredentialLists/" + two["sid"] + "/Credentials/" + identifier + ".json"
    )
    assert wrong_parent.status_code == 404 and wrong_parent.json()["code"] == 20404
    sub = (
        await twilio.post(
            "https://api.twilio.com/2010-04-01/Accounts.json", data={"FriendlyName": "Subaccount"}
        )
    ).json()
    denied = await twilio.get(
        parent + "/Credentials.json", auth=httpx.BasicAuth(sub["sid"], sub["auth_token"])
    )
    assert denied.status_code == 403
    sub_base = base.replace(twilio.account_sid, sub["sid"])  # type: ignore[attr-defined]
    foreign = await twilio.get(sub_base + "/SIP/CredentialLists/" + one["sid"] + "/Credentials.json")
    assert foreign.status_code == 404
    assert (await twilio.delete(parent + ".json")).status_code == 204
    assert (await twilio.get(parent + "/Credentials/" + identifier + ".json")).status_code == 404


async def test_queue_pagination_update_and_empty_delete(twilio: httpx.AsyncClient) -> None:
    url = account_base(twilio) + "/Queues.json"
    first = (await twilio.post(url, data={"FriendlyName": "MCP one", "MaxSize": "12"})).json()
    second = (await twilio.post(url, data={"FriendlyName": "MCP two"})).json()
    page = (await twilio.get(url, params={"PageSize": 1})).json()
    assert page["next_page_uri"] and len(page["queues"]) == 1
    next_page = (await twilio.get("https://api.twilio.com" + page["next_page_uri"])).json()
    assert next_page["queues"][0]["sid"] == first["sid"]
    individual = url.removesuffix(".json") + "/" + first["sid"] + ".json"
    assert (await twilio.post(individual, data={"MaxSize": "0"})).status_code == 400
    assert (await twilio.get(individual)).json()["max_size"] == 12
    assert (await twilio.post(individual, data={"MaxSize": "20"})).status_code == 200
    assert (await twilio.get(individual)).json()["max_size"] == 20
    assert (await twilio.delete(individual)).status_code == 204
    assert (await twilio.get(individual)).status_code == 404
    assert any(q["sid"] == second["sid"] for q in (await twilio.get(url)).json()["queues"])


async def test_conference_names_participant_labels_and_mute_persist(twilio: httpx.AsyncClient) -> None:
    base = account_base(twilio)
    response = await twilio.post(
        base + "/Conferences/HalcyonMeeting/Participants.json",
        data={"From": "+14165550188", "To": "+14165550189", "Label": "host"},
    )
    assert response.status_code == 201, response.text
    participant = response.json()
    url = base + "/Conferences/" + participant["conference_sid"] + "/Participants/host.json"
    assert (await twilio.post(url, data={"Muted": "true"})).json()["muted"] is True
    assert (await twilio.get(url)).json()["muted"] is True
    assert (await twilio.post(url, data={"Muted": "invalid"})).status_code == 400
    assert (await twilio.delete(url)).status_code == 204
    assert (await twilio.get(url)).status_code == 404


async def test_recording_transcription_deletion_removes_both_views(twilio: httpx.AsyncClient) -> None:
    base = account_base(twilio)
    record = (await twilio.get(base + "/Transcriptions.json")).json()["transcriptions"][0]
    nested = base + f"/Recordings/{record['recording_sid']}/Transcriptions/{record['sid']}.json"
    assert (await twilio.delete(nested)).status_code == 204
    assert (await twilio.get(base + f"/Transcriptions/{record['sid']}.json")).status_code == 404


async def test_token_and_validation_requests_can_be_repeated(twilio: httpx.AsyncClient) -> None:
    base = account_base(twilio)
    tokens, calls = [], []
    for _ in range(2):
        token = await twilio.post(base + "/Tokens.json", data={"Ttl": "600"})
        assert token.status_code == 201, token.text
        assert token.json()["ttl"] == "600" and len(token.json()["ice_servers"]) == 4
        tokens.append(token.json()["username"])
        validation = await twilio.post(base + "/OutgoingCallerIds.json", data={"PhoneNumber": "+14165550189"})
        assert validation.status_code == 200, validation.text
        calls.append(validation.json()["call_sid"])
    assert len(set(tokens)) == len(set(calls)) == 2


async def test_invalid_participant_does_not_create_a_conference(twilio: httpx.AsyncClient) -> None:
    base = account_base(twilio)
    before = (await twilio.get(base + "/Conferences.json")).json()["conferences"]
    for data in ({}, {"From": "invalid", "To": "+14165550189"}):
        result = await twilio.post(base + "/Conferences/InvalidMeeting/Participants.json", data=data)
        assert result.status_code == 400, result.text
        assert (await twilio.get(base + "/Conferences.json")).json()["conferences"] == before


async def test_conference_recording_global_view_and_deletion(twilio: httpx.AsyncClient) -> None:
    base = account_base(twilio)
    conference = (await twilio.get(base + "/Conferences.json")).json()["conferences"][0]
    path = base + "/Conferences/" + conference["sid"] + "/Recordings"
    recording = (await twilio.get(path + ".json")).json()["recordings"][0]
    nested = path + "/" + recording["sid"] + ".json"
    global_url = base + "/Recordings/" + recording["sid"] + ".json"
    assert (await twilio.get(global_url)).json()["conference_sid"] == conference["sid"]
    assert (await twilio.post(nested, data={"Status": "stopped"})).json()["status"] == "completed"
    assert (await twilio.get(global_url)).json()["status"] == "completed"
    assert (await twilio.delete(global_url)).status_code == 204
    assert (await twilio.get(nested)).status_code == 404


@pytest.mark.parametrize(
    "path,payload",
    [
        ("Addresses", {}),
        ("Addresses", {"CustomerName": "Halcyon"}),
        ("Queues", {"FriendlyName": "Bad", "MaxSize": "NaN"}),
        ("Queues", {"FriendlyName": "Bad", "MaxSize": "-10"}),
        ("SIP/Domains", {"DomainName": "halcyon.sip.twilio.com", "Secure": "maybe"}),
        (
            "Usage/Triggers",
            {
                "CallbackUrl": "https://halcyonadvisory.example",
                "TriggerValue": "10",
                "UsageCategory": "invalid",
            },
        ),
    ],
)
async def test_bad_resource_parameters_are_vendor_errors(
    twilio: httpx.AsyncClient, path: str, payload: dict[str, Any]
) -> None:
    response = await twilio.post(account_base(twilio) + "/" + path + ".json", data=payload)
    assert response.status_code == 400, response.text
    assert response.json()["code"] == 20001 and response.json()["status"] == 400


def test_metadata_matches_the_locked_official_specification() -> None:
    root = Path(__file__).resolve().parents[3]
    metadata = json.loads((root / "src/emulators/providers/twilio/api_v2010.json").read_text())
    contract = json.loads((root / "docker/mcp/twilio/contract.json").read_text())
    assert {"TwilioApiV2010--" + n for n in metadata["operations"]} == {
        t["name"] for t in contract["tools"]["tools"]
    }
    spec = (
        root / "docker/mcp/twilio/node_modules/@twilio-alpha/mcp/twilio-oai/spec/yaml/twilio_api_v2010.yaml"
    )
    if spec.exists():
        assert hashlib.sha256(spec.read_bytes()).hexdigest() == metadata["source_sha256"]
