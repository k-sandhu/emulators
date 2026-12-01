"""Every tool in Twilio's pinned 2010 profile, including stateful CRUD round trips."""

from __future__ import annotations

from typing import Any

import pytest

from emulators.providers.twilio.resources import OPERATIONS
from tests.mcp_tools import MCP
from tests.mcp_tools import mcp_gateway as mcp_gateway
from tests.mcp_tools import official_mcp as official_mcp


@pytest.mark.sdk
@pytest.mark.parametrize("official_mcp", ["twilio"], indirect=True)
def test_all_twilio_tools(official_mcp: MCP) -> None:
    m = official_mcp
    deletions: list[tuple[str, dict[str, Any]]] = []

    def call(name: str, **args: Any) -> Any:
        if name.startswith("Delete"):
            m.api("/_emulator/requests", method="DELETE")
            full = "TwilioApiV2010--" + name
            result = m.client.call("tools/call", {"name": full, "arguments": args}, allow_error=True)
            assert result == {
                "error": {"code": -32603, "message": "An error occurred while making the request"}
            }, (name, result)
            requests = m.api("/_emulator/requests")["requests"]
            assert requests[-1]["method"] == "DELETE" and requests[-1]["status"] == 204, (name, requests[-1])
            m.covered.add(full)
            return None
        result = m.call(name, **args)
        assert not isinstance(result, dict) or "error" not in result, (name, result)
        requests = m.api("/_emulator/requests")["requests"]
        expected = 200 if name == "FetchRecordingAddOnResultPayloadData" else OPERATIONS[name]["status"]
        assert requests[-1]["status"] == expected, (name, requests[-1])
        return result

    def lifecycle(
        kind: str,
        key: str,
        create: dict[str, Any],
        update: dict[str, Any] | None = None,
        parent: dict[str, Any] | None = None,
        *,
        create_name: str | None = None,
    ) -> dict[str, Any]:
        args = parent or {}
        record = call(create_name or "Create" + kind, **args, **create)
        sid = record["sid"]
        assert any(r["sid"] == sid for r in call("List" + kind, **args)[key]), kind
        assert call("Fetch" + kind, **args, Sid=sid)["sid"] == sid
        if update is not None:
            changed = call("Update" + kind, **args, Sid=sid, **update)
            read = call("Fetch" + kind, **args, Sid=sid)
            if "FriendlyName" in update:
                assert read["friendly_name"] == update["FriendlyName"], (kind, read)
            assert changed["sid"] == sid
        deletions.append(("Delete" + kind, {**args, "Sid": sid}))
        return record

    account = call("ListAccount")["accounts"][0]
    call("FetchAccount", Sid=account["sid"])
    sub = call("CreateAccount", FriendlyName="Halcyon MCP subaccount")
    assert (
        call("UpdateAccount", Sid=sub["sid"], FriendlyName="Halcyon MCP updated")["friendly_name"]
        == "Halcyon MCP updated"
    )
    assert call("FetchBalance")["currency"] == "USD"
    call("ListAvailablePhoneNumberCountry")
    call("FetchAvailablePhoneNumberCountry", CountryCode="US")
    for kind in ("Local", "MachineToMachine", "Mobile", "National", "SharedCost", "TollFree", "Voip"):
        assert "available_phone_numbers" in call("ListAvailablePhoneNumber" + kind, CountryCode="US")
    for period in (
        "",
        "AllTime",
        "Daily",
        "LastMonth",
        "Monthly",
        "ThisMonth",
        "Today",
        "Yearly",
        "Yesterday",
    ):
        assert "usage_records" in call("ListUsageRecord" + period)
    address = lifecycle(
        "Address",
        "addresses",
        {
            "CustomerName": "Halcyon Advisory Group",
            "Street": "1 Test Street",
            "City": "Toronto",
            "Region": "ON",
            "PostalCode": "M5V 1A1",
            "IsoCountry": "CA",
        },
        {"FriendlyName": "MCP address"},
    )
    call("ListDependentPhoneNumber", AddressSid=address["sid"])
    lifecycle(
        "Application", "applications", {"FriendlyName": "Halcyon MCP"}, {"FriendlyName": "MCP app updated"}
    )
    lifecycle(
        "Key",
        "keys",
        {"FriendlyName": "MCP key"},
        {"FriendlyName": "MCP key updated"},
        create_name="CreateNewKey",
    )
    lifecycle(
        "SigningKey",
        "signing_keys",
        {"FriendlyName": "MCP signing"},
        {"FriendlyName": "MCP signing updated"},
        create_name="CreateNewSigningKey",
    )
    for kind, number in (
        ("", "+14165550190"),
        ("Local", "+14165550191"),
        ("Mobile", "+14165550192"),
        ("TollFree", "+18005550193"),
    ):
        bought = call("CreateIncomingPhoneNumber" + kind, PhoneNumber=number)
        assert any(
            r["sid"] == bought["sid"]
            for r in call("ListIncomingPhoneNumber" + kind)["incoming_phone_numbers"]
        )
        call("FetchIncomingPhoneNumber", Sid=bought["sid"])
        call("UpdateIncomingPhoneNumber", Sid=bought["sid"], FriendlyName="MCP line")
        deletions.append(("DeleteIncomingPhoneNumber", {"Sid": bought["sid"]}))
    number = call("ListIncomingPhoneNumber")["incoming_phone_numbers"][0]
    addon = lifecycle(
        "IncomingPhoneNumberAssignedAddOn",
        "assigned_add_ons",
        {"InstalledAddOnSid": "XE" + "1" * 32},
        parent={"ResourceSid": number["sid"]},
    )
    extensions = call(
        "ListIncomingPhoneNumberAssignedAddOnExtension",
        ResourceSid=number["sid"],
        AssignedAddOnSid=addon["sid"],
    )
    extension = extensions["extensions"][0]
    call(
        "FetchIncomingPhoneNumberAssignedAddOnExtension",
        ResourceSid=number["sid"],
        AssignedAddOnSid=addon["sid"],
        Sid=extension["sid"],
    )
    message = call("CreateMessage", From="+14165550188", To="+14165550189", Body="MCP stateful message")
    assert any(r["sid"] == message["sid"] for r in call("ListMessage")["messages"])
    call("FetchMessage", Sid=message["sid"])
    call("UpdateMessage", Sid=message["sid"], Body="")
    call("CreateMessageFeedback", MessageSid=message["sid"], Outcome="confirmed")
    deletions.append(("DeleteMessage", {"Sid": message["sid"]}))
    # Existing seeded MMS owns actual media blobs.
    messages = call("ListMessage", PageSize=1000)["messages"]
    media_parent = next(r for r in messages if int(r["num_media"]) > 0)
    media = call("ListMedia", MessageSid=media_parent["sid"])["media_list"][0]
    call("FetchMedia", MessageSid=media_parent["sid"], Sid=media["sid"])
    deletions.append(("DeleteMedia", {"MessageSid": media_parent["sid"], "Sid": media["sid"]}))
    new_call = call(
        "CreateCall", From="+14165550188", To="+14165550189", Twiml="<Response><Say>Hello</Say></Response>"
    )
    calls = call("ListCall")["calls"]
    call("FetchCall", Sid=new_call["sid"])
    deletions.append(("DeleteCall", {"Sid": new_call["sid"]}))
    assert any(c["sid"] == new_call["sid"] for c in calls)
    base_call = new_call
    m.api(
        "/_emulator/actions/advance_call",
        method="POST",
        data={"sid": base_call["sid"], "status": "in-progress"},
    )
    call("ListCallEvent", CallSid=base_call["sid"])
    notification = call("ListNotification")["notifications"][0]
    call("FetchNotification", Sid=notification["sid"])
    call("ListCallNotification", CallSid=notification["call_sid"])
    call("FetchCallNotification", CallSid=notification["call_sid"], Sid=notification["sid"])
    recordings = call("ListRecording")["recordings"]
    recording = next(r for r in recordings if r["source"] != "Conference")
    call("FetchRecording", Sid=recording["sid"])
    created_recording = call("CreateCallRecording", CallSid=base_call["sid"])
    call("ListCallRecording", CallSid=base_call["sid"])
    call("FetchCallRecording", CallSid=base_call["sid"], Sid=created_recording["sid"])
    call("UpdateCallRecording", CallSid=base_call["sid"], Sid=created_recording["sid"], Status="paused")
    deletions.append(("DeleteCallRecording", {"CallSid": base_call["sid"], "Sid": created_recording["sid"]}))
    deletions.append(("DeleteRecording", {"Sid": recordings[-1]["sid"]}))
    conference = call("ListConference")["conferences"][0]
    cf = conference["sid"]
    call("FetchConference", Sid=cf)
    participant = call("CreateParticipant", ConferenceSid=cf, From="+14165550188", To="+14165550189")
    call("ListParticipant", ConferenceSid=cf)
    call("FetchParticipant", ConferenceSid=cf, CallSid=participant["call_sid"])
    assert call("UpdateParticipant", ConferenceSid=cf, CallSid=participant["call_sid"], Muted=True)["muted"]
    call("DeleteParticipant", ConferenceSid=cf, CallSid=participant["call_sid"])
    cf_recording = call("ListConferenceRecording", ConferenceSid=cf)["recordings"][0]
    call("FetchConferenceRecording", ConferenceSid=cf, Sid=cf_recording["sid"])
    call("UpdateConferenceRecording", ConferenceSid=cf, Sid=cf_recording["sid"], Status="paused")
    deletions.append(("DeleteConferenceRecording", {"ConferenceSid": cf, "Sid": cf_recording["sid"]}))
    call("UpdateConference", Sid=cf, Status="completed")
    connect = call("ListConnectApp")["connect_apps"][0]
    call("FetchConnectApp", Sid=connect["sid"])
    call("UpdateConnectApp", Sid=connect["sid"], FriendlyName="MCP connect")
    call("ListAuthorizedConnectApp")
    call("FetchAuthorizedConnectApp", ConnectAppSid=connect["sid"])
    deletions.append(("DeleteConnectApp", {"Sid": connect["sid"]}))
    caller = call("ListOutgoingCallerId")["outgoing_caller_ids"][0]
    call("FetchOutgoingCallerId", Sid=caller["sid"])
    call("UpdateOutgoingCallerId", Sid=caller["sid"], FriendlyName="MCP caller")
    call("CreateValidationRequest", PhoneNumber="+14165550189")
    deletions.append(("DeleteOutgoingCallerId", {"Sid": caller["sid"]}))
    queue = call("ListQueue")["queues"][0]
    member = call("ListMember", QueueSid=queue["sid"])["queue_members"][0]
    call("FetchMember", QueueSid=queue["sid"], CallSid=member["call_sid"])
    call(
        "UpdateMember",
        QueueSid=queue["sid"],
        CallSid=member["call_sid"],
        Url="https://halcyonadvisory.example/voice",
    )
    lifecycle(
        "Queue", "queues", {"FriendlyName": "MCP queue"}, {"FriendlyName": "MCP queue updated", "MaxSize": 10}
    )
    for kind, extra, update in (
        ("Stream", {"Url": "wss://halcyonadvisory.example/audio"}, {"Status": "stopped"}),
        ("Siprec", {"ConnectorName": "Halcyon"}, {"Status": "stopped"}),
        ("RealtimeTranscription", {}, {"Status": "stopped"}),
        (
            "Payments",
            {"IdempotencyKey": "mcp-create", "StatusCallback": "https://halcyonadvisory.example/payment"},
            {
                "IdempotencyKey": "mcp-update",
                "StatusCallback": "https://halcyonadvisory.example/payment",
                "Status": "cancel",
            },
        ),
    ):
        resource = call("Create" + kind, CallSid=base_call["sid"], **extra)
        changed = call("Update" + kind, CallSid=base_call["sid"], Sid=resource["sid"], **update)
        assert changed["sid"] == resource["sid"]
    call("CreateUserDefinedMessage", CallSid=base_call["sid"], Content='{"message":"MCP"}')
    subscription = call(
        "CreateUserDefinedMessageSubscription",
        CallSid=base_call["sid"],
        Callback="https://halcyonadvisory.example/events",
    )
    call("DeleteUserDefinedMessageSubscription", CallSid=base_call["sid"], Sid=subscription["sid"])
    assert call("CreateToken", Ttl=600)["ttl"] == "600"
    transcription = call("ListTranscription")["transcriptions"][0]
    call("FetchTranscription", Sid=transcription["sid"])
    call("ListRecordingTranscription", RecordingSid=transcription["recording_sid"])
    call("FetchRecordingTranscription", RecordingSid=transcription["recording_sid"], Sid=transcription["sid"])
    deletions.extend(
        [
            (
                "DeleteRecordingTranscription",
                {"RecordingSid": transcription["recording_sid"], "Sid": transcription["sid"]},
            ),
            ("DeleteTranscription", {"Sid": call("ListTranscription")["transcriptions"][1]["sid"]}),
        ]
    )
    addon_result = call("ListRecordingAddOnResult", ReferenceSid=recording["sid"])["add_on_results"][0]
    result_args = {"ReferenceSid": recording["sid"], "Sid": addon_result["sid"]}
    call("FetchRecordingAddOnResult", **result_args)
    payload_args = {"ReferenceSid": recording["sid"], "AddOnResultSid": addon_result["sid"]}
    payload = call("ListRecordingAddOnResultPayload", **payload_args)["payloads"][0]
    call("FetchRecordingAddOnResultPayload", **payload_args, Sid=payload["sid"])
    assert "transcript" in call(
        "FetchRecordingAddOnResultPayloadData", **payload_args, PayloadSid=payload["sid"]
    )
    deletions.extend(
        [
            ("DeleteRecordingAddOnResultPayload", {**payload_args, "Sid": payload["sid"]}),
            ("DeleteRecordingAddOnResult", result_args),
        ]
    )
    short_code = call("ListShortCode")["short_codes"][0]
    call("FetchShortCode", Sid=short_code["sid"])
    call("UpdateShortCode", Sid=short_code["sid"], FriendlyName="MCP short code")
    credentials = lifecycle(
        "SipCredentialList",
        "credential_lists",
        {"FriendlyName": "MCP credentials"},
        {"FriendlyName": "MCP credentials updated"},
    )
    lifecycle(
        "SipCredential",
        "credentials",
        {"Username": "halcyon", "Password": "SyntheticPassword123!"},
        {"Password": "SyntheticReplacement456!"},
        {"CredentialListSid": credentials["sid"]},
    )
    acl = lifecycle(
        "SipIpAccessControlList",
        "ip_access_control_lists",
        {"FriendlyName": "MCP ACL"},
        {"FriendlyName": "MCP ACL updated"},
    )
    lifecycle(
        "SipIpAddress",
        "ip_addresses",
        {"FriendlyName": "MCP address", "IpAddress": "192.0.2.10"},
        {"FriendlyName": "MCP address updated", "IpAddress": "192.0.2.11"},
        {"IpAccessControlListSid": acl["sid"]},
    )
    domain = lifecycle(
        "SipDomain", "domains", {"DomainName": "halcyon-mcp.sip.twilio.com"}, {"FriendlyName": "MCP SIP"}
    )
    for kind, key, fields in (
        ("SipCredentialListMapping", "credential_list_mappings", {"CredentialListSid": credentials["sid"]}),
        ("SipAuthCallsCredentialListMapping", "contents", {"CredentialListSid": credentials["sid"]}),
        ("SipAuthRegistrationsCredentialListMapping", "contents", {"CredentialListSid": credentials["sid"]}),
        (
            "SipIpAccessControlListMapping",
            "ip_access_control_list_mappings",
            {"IpAccessControlListSid": acl["sid"]},
        ),
        ("SipAuthCallsIpAccessControlListMapping", "contents", {"IpAccessControlListSid": acl["sid"]}),
    ):
        lifecycle(kind, key, fields, parent={"DomainSid": domain["sid"]})
    lifecycle(
        "UsageTrigger",
        "usage_triggers",
        {
            "CallbackUrl": "https://halcyonadvisory.example/usage",
            "TriggerValue": "10",
            "UsageCategory": "calls",
        },
        {"FriendlyName": "MCP usage"},
    )
    call("UpdateCall", Sid=new_call["sid"], Status="completed")
    # Child resources are removed before their parents, preserving reference validity.
    order = {"DeleteCall": 2, "DeleteRecording": 1, "DeleteCallRecording": 1, "DeleteConferenceRecording": 1}
    for name, args in sorted(deletions, key=lambda item: (order.get(item[0], 0), -len(item[1]))):
        call(name, **args)
    m.complete()
