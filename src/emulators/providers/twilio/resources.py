"""Stateful 2010 resource families, using the pinned Twilio OpenAPI wire schemas."""

from __future__ import annotations

import copy
import ipaddress
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from emulators.core.provider import ProviderContext, url_for_host
from emulators.providers.twilio.common import (
    API_HOST,
    API_VERSION,
    check_account,
    creds,
    fail,
    form_params,
    not_found,
    page_2010,
    require_auth,
    rfc2822,
    route_path,
    stable_sid,
    valid_e164,
)

_SPEC = json.loads(Path(__file__).with_name("api_v2010.json").read_text())


def resolve(value: Any) -> Any:
    if isinstance(value, list):
        return [resolve(v) for v in value]
    if not isinstance(value, dict):
        return value
    if "$ref" in value:
        return resolve(_SPEC["schemas"][value["$ref"].rsplit("/", 1)[-1]])
    return {k: resolve(v) for k, v in value.items()}


OPERATIONS: dict[str, Any] = resolve(_SPEC["operations"])
EXISTING = {
    "Calls": "calls",
    "Recordings": "recordings",
    "Messages": "messages",
    "IncomingPhoneNumbers": "numbers",
    "Keys": "api_keys",
    "SigningKeys": "api_keys",
}


def snake(value: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", value).lower()


def substituted(path: str, params: dict[str, str]) -> str:
    for key, value in params.items():
        path = path.replace("{" + key + "}", value)
    return path


def stored(ctx: ProviderContext, path: str, account: str) -> dict[str, Any] | None:
    record = ctx.store.collection("api_resources").get(path)
    if record and record["_account"] == account:
        return record
    parts = path.removesuffix(".json").split("/")
    if len(parts) >= 6 and parts[4] in EXISTING:
        collection = EXISTING[parts[4]]
        if parts[4] == "Calls" and len(parts) == 8 and parts[6] == "Recordings":
            collection = "recordings"
        elif len(parts) != 6:
            return None
        record = ctx.store.collection(collection).get(parts[-1])
        if record and record.get("_account") == account:
            if len(parts) == 8 and record.get("call_sid") != parts[5]:
                return None
            return record
    return None


def require(ctx: ProviderContext, path: str, account: str) -> dict[str, Any]:
    record = stored(ctx, path, account)
    if record is None:
        raise not_found(path)
    return record


def model_record(
    ctx: ProviderContext,
    operation: str,
    params: dict[str, str],
    values: dict[str, Any],
    *,
    identifier: str | None = None,
    created: datetime | None = None,
) -> dict[str, Any]:
    op = OPERATIONS[operation]
    properties = op["model"].get("properties", {})
    prefix = properties.get("sid", {}).get("pattern", "^XX")[1:3]
    identifier = identifier or prefix + ctx.ids.hex(32)
    record: dict[str, Any] = {}
    for key, spec in properties.items():
        default = spec.get("default")
        if default is None:
            default = False if spec.get("type") == "boolean" else {} if spec.get("type") == "object" else None
        record[key] = copy.deepcopy(default)
    record.update({k: v for k, v in values.items() if k in properties})
    for key, value in params.items():
        field = snake(key)
        if field in properties:
            record[field] = value
    if "sid" in properties:
        record["sid"] = identifier
    for key in ("date_created", "date_updated", "date_enqueued"):
        if key in properties:
            record[key] = rfc2822(created or ctx.clock.now())
    if "api_version" in properties:
        record["api_version"] = API_VERSION
    for key in properties:
        if key.endswith("_method") and record[key] is None:
            record[key] = "POST"
    if "friendly_name" in properties and not record["friendly_name"]:
        record["friendly_name"] = identifier
    base = substituted(op["path"], params)
    if operation.startswith("Create") and operation not in {
        "CreateToken",
        "CreateValidationRequest",
        "CreateMessageFeedback",
    }:
        base = base.removesuffix(".json") + "/" + identifier + ".json"
    else:
        base = base.replace("{Sid}", identifier)
    if "uri" in properties:
        record["uri"] = base
    record.update(_account=params["AccountSid"], _path=base)
    return record


def save(ctx: ProviderContext, record: dict[str, Any]) -> None:
    ctx.store.collection("api_resources").put_as(record["_path"], record)


def delete_recording(ctx: ProviderContext, account: str, identifier: str) -> None:
    """Recording aliases and dependent resources disappear together."""
    ctx.store.collection("recordings").delete(identifier)
    prefix = f"/{API_VERSION}/Accounts/{account}/Recordings/{identifier}/"
    for child in list(ctx.store.collection("api_resources")):
        if child["_account"] == account and (
            child.get("sid") == identifier
            or child.get("recording_sid") == identifier
            or child["_path"].startswith(prefix)
        ):
            ctx.store.collection("api_resources").delete(child["_path"])


def wire(record: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    return {key: copy.deepcopy(record.get(key)) for key in op["model"].get("properties", {})}


def validate(raw: dict[str, str], schema: dict[str, Any], multi: dict[str, list[str]]) -> dict[str, Any]:
    for key in schema.get("required", []):
        if not raw.get(key):
            raise fail(400, 20001, f"Missing required parameter {key}")
    result = {}
    for key, spec in schema.get("properties", {}).items():
        if key not in raw:
            continue
        value: Any = raw[key]
        kind = spec.get("type")
        try:
            if kind == "boolean":
                if value not in {"true", "false"}:
                    raise ValueError
                value = value == "true"
            elif kind == "integer":
                value = int(value)
            elif kind == "number":
                value = float(value)
                if not math.isfinite(value):
                    raise ValueError
            elif kind == "array":
                value = multi[key]
            elif kind == "object":
                value = json.loads(value)
                if not isinstance(value, dict):
                    raise ValueError
            if "enum" in spec and value not in spec["enum"]:
                raise ValueError
            if isinstance(value, str) and "pattern" in spec and not re.fullmatch(spec["pattern"], value):
                raise ValueError
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and not spec.get("minimum", float("-inf")) <= value <= spec.get("maximum", float("inf"))
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise fail(400, 20001, f"Invalid parameter {key}") from None
        result[snake(key)] = value
    if "ip_address" in result:
        try:
            ipaddress.ip_address(result["ip_address"])
        except ValueError:
            raise fail(400, 20001, "Invalid IpAddress") from None
    if "max_size" in result and not 1 <= result["max_size"] <= 5000:
        raise fail(400, 20001, "MaxSize must be between 1 and 5000")
    return result


def seed(ctx: ProviderContext) -> None:
    """Resources normally provisioned in Console or TwiML belong to the shared world."""
    account = creds(ctx)["account_sid"]
    params = {"AccountSid": account}

    def add(op: str, fields: dict[str, Any], extra: dict[str, str] | None = None) -> dict[str, Any]:
        spec = OPERATIONS[op]["model"].get("properties", {})
        prefix = spec.get("sid", {}).get("pattern", "^XX")[1:3]
        record = model_record(
            ctx,
            op,
            {**params, **(extra or {})},
            fields,
            identifier=stable_sid(prefix, op, ctx.world.org.domain),
            created=ctx.world.anchor,
        )
        save(ctx, record)
        return record

    call = next(iter(ctx.store.collection("calls")))
    recording = next(iter(ctx.store.collection("recordings")))
    number = next(iter(ctx.store.collection("numbers")))
    conference = add(
        "FetchConference",
        {"friendly_name": ctx.world.meetings[0].title, "status": "in-progress", "region": "us1"},
    )
    conference["subresource_uris"] = {
        k: conference["_path"].removesuffix(".json") + "/" + k.title() + ".json"
        for k in ("participants", "recordings")
    }
    conference_recording = add(
        "FetchConferenceRecording",
        {**recording, "conference_sid": conference["sid"], "source": "Conference", "status": "in-progress"},
        {"ConferenceSid": conference["sid"]},
    )
    conference_recording["call_sid"] = None
    global_recording = copy.deepcopy(recording)
    global_recording.update(
        {k: v for k, v in conference_recording.items() if not k.startswith("_") and k != "uri"}
    )
    global_recording.update(
        id=conference_recording["sid"],
        uri=f"/{API_VERSION}/Accounts/{account}/Recordings/{conference_recording['sid']}.json",
        _created=ctx.world.anchor.isoformat(),
        _blob=None,
    )
    global_recording["subresource_uris"] = {
        k: global_recording["uri"].removesuffix(".json") + "/" + v + ".json"
        for k, v in (("add_on_results", "AddOnResults"), ("transcriptions", "Transcriptions"))
    }
    ctx.store.collection("recordings").put(global_recording)
    queue = add(
        "CreateQueue",
        {
            "friendly_name": ctx.world.org.name + " reception",
            "max_size": 100,
            "current_size": 1,
            "average_wait_time": 0,
        },
    )
    add("FetchMember", {"position": 1, "wait_time": 0}, {"QueueSid": queue["sid"], "CallSid": call["sid"]})
    connect = add(
        "FetchConnectApp",
        {
            "friendly_name": ctx.world.org.name,
            "company_name": ctx.world.org.name,
            "permissions": ["get-all"],
            "homepage_url": "https://halcyonadvisory.example",
        },
    )
    add(
        "FetchAuthorizedConnectApp",
        {
            "connect_app_company_name": ctx.world.org.name,
            "connect_app_friendly_name": ctx.world.org.name,
            "permissions": ["get-all"],
        },
        {"ConnectAppSid": connect["sid"]},
    )
    add(
        "FetchOutgoingCallerId", {"phone_number": number["phone_number"], "friendly_name": ctx.world.org.name}
    )
    add("FetchShortCode", {"short_code": "55501", "friendly_name": ctx.world.org.name})
    notification = add(
        "FetchNotification",
        {
            "call_sid": call["sid"],
            "log": "warning",
            "error_code": "11200",
            "message_text": "Synthetic webhook delivery diagnostic",
            "request_method": "POST",
            "request_url": "https://halcyonadvisory.example/voice",
            "message_date": rfc2822(ctx.world.anchor),
        },
    )
    duplicate = copy.deepcopy(notification)
    duplicate["_path"] = (
        f"/{API_VERSION}/Accounts/{account}/Calls/{call['sid']}/Notifications/{notification['sid']}.json"
    )
    duplicate["uri"] = duplicate["_path"]
    save(ctx, duplicate)
    transcript = add(
        "FetchTranscription",
        {
            "recording_sid": recording["sid"],
            "status": "completed",
            "type": "fast",
            "transcription_text": ctx.world.meetings[0].title,
            "duration": recording["duration"],
            "price": "0.00000",
            "price_unit": "USD",
        },
    )
    duplicate = copy.deepcopy(transcript)
    duplicate["_path"] = (
        f"/{API_VERSION}/Accounts/{account}/Recordings/{recording['sid']}/Transcriptions/{transcript['sid']}.json"
    )
    duplicate["uri"] = duplicate["_path"]
    save(ctx, duplicate)
    second_transcript = copy.deepcopy(transcript)
    second_transcript["sid"] = stable_sid("TR", "second-transcript", ctx.world.org.domain)
    second_transcript["_path"] = transcript["_path"].replace(transcript["sid"], second_transcript["sid"])
    second_transcript["uri"] = second_transcript["_path"]
    save(ctx, second_transcript)
    second_nested = copy.deepcopy(second_transcript)
    second_nested["_path"] = duplicate["_path"].replace(transcript["sid"], second_transcript["sid"])
    second_nested["uri"] = second_nested["_path"]
    save(ctx, second_nested)
    addon = add(
        "FetchRecordingAddOnResult",
        {
            "status": "completed",
            "reference_sid": recording["sid"],
            "add_on_sid": stable_sid("XB", ctx.world.org.domain),
        },
        {"ReferenceSid": recording["sid"]},
    )
    payload = add(
        "FetchRecordingAddOnResultPayload",
        {
            "content_type": "application/json",
            "label": "transcript",
            "reference_sid": recording["sid"],
            "add_on_sid": addon["add_on_sid"],
        },
        {"ReferenceSid": recording["sid"], "AddOnResultSid": addon["sid"]},
    )
    payload["_data"] = {"transcript": transcript["transcription_text"]}
    for owner, child, key in ((addon, payload, "payloads"), (payload, payload, "data")):
        owner["subresource_uris"] = {
            key: child["_path"].rsplit("/", 1)[0] + ".json"
            if key == "payloads"
            else child["_path"].removesuffix(".json") + "/Data.json"
        }


async def create(
    ctx: ProviderContext, name: str, params: dict[str, str], values: dict[str, Any]
) -> dict[str, Any]:
    account = params["AccountSid"]
    base = f"/{API_VERSION}/Accounts/{account}"
    identifier = None
    if name == "CreatePayments":
        existing = ctx.store.collection("api_resources").first(
            _account=account, _idempotency_key=values["idempotency_key"], call_sid=params["CallSid"]
        )
        if existing:
            return existing
    if name == "CreateStream" and not values["url"].startswith("wss://"):
        raise fail(400, 20001, "Url must use wss://")
    if "Mapping" in name:
        field, folder = (
            ("credential_list_sid", "CredentialLists")
            if "CredentialList" in name
            else ("ip_access_control_list_sid", "IpAccessControlLists")
        )
        target = require(ctx, f"{base}/SIP/{folder}/{values[field]}.json", account)
        identifier = target["sid"]
        values["friendly_name"] = target["friendly_name"]
    if name == "CreateParticipant":
        from emulators.providers.twilio.voice import create_call_record

        to, caller = values["to"], values["from"]
        phone_destination = valid_e164(to)
        if not (phone_destination or re.fullmatch(r"client:.+|sip:[^@]+@.+", to)):
            raise fail(400, 21211, "The To endpoint is not valid")
        if phone_destination and not valid_e164(caller):
            raise fail(400, 21210, "From must be a verified phone number when To is a phone number")
        if valid_e164(caller) and caller != "+15005550006":
            owned = any(
                r.get("_account") == account and r.get("phone_number") == caller
                for r in ctx.store.collection("numbers")
            )
            verified = any(
                r["_account"] == account
                and "/OutgoingCallerIds/" in r["_path"]
                and r.get("phone_number") == caller
                for r in ctx.store.collection("api_resources")
            )
            if not (owned or verified):
                raise fail(400, 21210, "The From phone number is not verified for this account")
        conference = stored(ctx, f"{base}/Conferences/{params['ConferenceSid']}.json", account)
        new_conference = conference is None
        if new_conference:
            conference = model_record(
                ctx,
                "FetchConference",
                {"AccountSid": account},
                {"friendly_name": params["ConferenceSid"], "status": "in-progress", "region": "us1"},
            )
        if conference["status"] == "completed":
            raise fail(400, 16004, "Conference is not in progress")
        call, _ = await create_call_record(
            ctx,
            account=account,
            to=values["to"],
            from_=values["from"],
            url=None,
            twiml='<Response><Pause length="60"/></Response>',
            status_callback=None,
            status_callback_method="POST",
            events=[],
            record_flag=False,
        )
        identifier = call["sid"]
        if new_conference:
            save(ctx, conference)
        params["ConferenceSid"] = conference["sid"]
        values.update(call_sid=identifier, status="queued", start_conference_on_enter=True, queue_time="0")
    if name == "CreateQueue":
        values = {"current_size": 0, "average_wait_time": 0, "max_size": 100, **values}
    if name in {"CreateStream", "CreateSiprec", "CreateRealtimeTranscription"}:
        values["status"] = "in-progress"
    if name == "CreateUsageTrigger":
        values = {"trigger_by": "count", "current_value": "0", "recurring": None, **values}
        values["usage_record_uri"] = base + "/Usage/Records.json?Category=" + values["usage_category"]
    if name == "CreateSipIpAddress":
        values.setdefault("cidr_prefix_length", 32)
    if name == "CreateSipDomain":
        values.setdefault("auth_type", "IP_ACL")
    record = model_record(ctx, name, params, values, identifier=identifier)
    if name == "CreateToken":
        ttl = values.get("ttl", 86400)
        if not 1 <= ttl <= 86400:
            raise fail(400, 20001, "Ttl must be between 1 and 86400")
        record.update(username=ctx.ids.hex(64), password=ctx.ids.hex(32), ttl=str(ttl))
        record["ice_servers"] = [
            {"urls": "stun:global.stun.twilio.com:3478"},
            *[
                {"urls": url, "username": record["username"], "credential": record["password"]}
                for url in (
                    "turn:global.turn.twilio.com:3478?transport=udp",
                    "turn:global.turn.twilio.com:3478?transport=tcp",
                    "turn:global.turn.twilio.com:443?transport=tcp",
                )
            ],
        ]
    if name == "CreateValidationRequest":
        record.update(call_sid="CA" + ctx.ids.hex(32), validation_code="555123")
    # These POSTs issue a fresh result, not a persistent resource at the collection URL.
    if name in {"CreateToken", "CreateValidationRequest"}:
        return record
    if name == "CreateSipCredential":
        record["_password"] = values["password"]
    if name == "CreatePayments":
        record.update(_idempotency_key=values["idempotency_key"], _payment_status="active")
    if stored(ctx, record["_path"], account):
        raise fail(400, 20001, "This resource already exists")
    save(ctx, record)
    if name == "CreateIncomingPhoneNumberAssignedAddOn":
        record.update(configuration=values.get("configuration", {}), unique_name="halcyon_call_insights")
        extension = model_record(
            ctx,
            "FetchIncomingPhoneNumberAssignedAddOnExtension",
            {**params, "AssignedAddOnSid": record["sid"]},
            {
                "friendly_name": "Incoming voice",
                "product_name": "Programmable Voice",
                "unique_name": "voice",
                "enabled": True,
            },
        )
        save(ctx, extension)
        record["subresource_uris"] = {
            "extensions": record["_path"].removesuffix(".json") + "/Extensions.json"
        }
    if "subresource_uris" in record and not record["subresource_uris"]:
        for operation, spec in OPERATIONS.items():
            path = substituted(
                spec["path"],
                {
                    **params,
                    "CredentialListSid": record.get("sid", ""),
                    "IpAccessControlListSid": record.get("sid", ""),
                    "DomainSid": record.get("sid", ""),
                },
            )
            if operation.startswith("List") and path.startswith(record["_path"].removesuffix(".json") + "/"):
                record["subresource_uris"][spec["key"]] = path
    return record


def register(app: FastAPI, ctx: ProviderContext) -> None:
    def endpoint(name: str, op: dict[str, Any]) -> Any:
        async def handle(request: Request) -> Response:
            require_auth(request, ctx)
            params = dict(request.path_params)
            account = check_account(ctx, params.get("AccountSid", ""), request)
            params["AccountSid"] = account
            if "ConferenceSid" in params and not re.fullmatch(r"CF[0-9a-fA-F]{32}", params["ConferenceSid"]):
                conference = next(
                    (
                        r
                        for r in ctx.store.collection("api_resources")
                        if r["_account"] == account
                        and r.get("friendly_name") == params["ConferenceSid"]
                        and r.get("sid", "").startswith("CF")
                        and r.get("status") != "completed"
                    ),
                    None,
                )
                if conference:
                    params["ConferenceSid"] = conference["sid"]
            path = substituted(op["path"], params)
            if "CallSid" in params and name in {
                "FetchParticipant",
                "UpdateParticipant",
                "DeleteParticipant",
                "FetchMember",
                "UpdateMember",
            }:
                prefix = path.rsplit("/", 1)[0] + "/"
                selected = next(
                    (
                        r
                        for r in ctx.store.collection("api_resources")
                        if r["_account"] == account
                        and r["_path"].startswith(prefix)
                        and (r.get("label") == params["CallSid"] or params["CallSid"] == "Front")
                    ),
                    None,
                )
                if selected:
                    params["CallSid"] = selected["call_sid"]
                    path = substituted(op["path"], params)
            # Each path parent must exist under this account before its children can be accessed.
            for match in re.finditer(r"\{(\w+)\}", op["path"]):
                key = match[1]
                if key == "AccountSid" or match.end() == len(op["path"]) - 5:
                    continue
                parent = substituted(op["path"][: match.end()] + ".json", params)
                if key == "CountryCode":
                    continue
                if (
                    key == "ConferenceSid"
                    and name == "CreateParticipant"
                    and not re.fullmatch(r"CF[0-9a-fA-F]{32}", params[key])
                ):
                    # A named conference is created only after the participant validates.
                    continue
                require(ctx, parent, account)
            if name.startswith("List"):
                prefix = path.removesuffix(".json") + "/"
                records = [
                    r
                    for r in ctx.store.collection("api_resources")
                    if r["_account"] == account
                    and r["_path"].startswith(prefix)
                    and "/" not in r["_path"][len(prefix) :]
                ]
                if name == "ListDependentPhoneNumber":
                    records = [
                        r
                        for r in ctx.store.collection("numbers")
                        if r.get("_account") == account and r.get("address_sid") == params["AddressSid"]
                    ]
                if name.startswith("ListAvailablePhoneNumber"):
                    records = []
                for param in op["parameters"]:
                    key = param["name"]
                    if (
                        param["in"] == "query"
                        and key in request.query_params
                        and key not in {"Page", "PageToken", "PageSize"}
                    ):
                        field = snake(key)
                        records = [
                            r
                            for r in records
                            if str(r.get(field, "")).lower() == request.query_params[key].lower()
                        ]
                return JSONResponse(
                    page_2010(request, op["key"], [wire(r, op) for r in records], route_path(request.scope))
                )
            if name == "FetchRecordingAddOnResultPayloadData":
                parent = require(ctx, path.removesuffix("/Data.json") + ".json", account)
                url = url_for_host(
                    request, ctx, API_HOST, "/2010-04-01/LocalPayloads/" + parent["sid"] + ".json"
                )
                return RedirectResponse(url, status_code=307)
            if name.startswith("Create"):
                raw, multi = await form_params(request)
                values = validate(raw, op["body"], multi)
                record = await create(ctx, name, params, values)
            else:
                record = require(ctx, path, account)
                if name.startswith("Delete"):
                    if name == "DeleteConferenceRecording":
                        delete_recording(ctx, account, record["sid"])
                    elif name == "DeleteCall":
                        if record["status"] not in {"completed", "canceled", "busy", "failed", "no-answer"}:
                            raise fail(400, 21220, "Call is not completed")
                        ctx.store.collection("calls").delete(record["sid"])
                    else:
                        if name == "DeleteQueue" and record["current_size"]:
                            raise fail(400, 20001, "A nonempty queue cannot be deleted")
                        ctx.store.collection("api_resources").delete(path)
                        for child in list(ctx.store.collection("api_resources")):
                            if child["_path"].startswith(path.removesuffix(".json") + "/") or (
                                name in {"DeleteTranscription", "DeleteRecordingTranscription"}
                                and child.get("sid") == record["sid"]
                                and child["_account"] == account
                            ):
                                ctx.store.collection("api_resources").delete(child["_path"])
                    return Response(status_code=op["status"])
                if name.startswith("Update"):
                    raw, multi = await form_params(request)
                    values = validate(raw, op["body"], multi)
                    if (
                        name in {"UpdateCallRecording", "UpdateConferenceRecording"}
                        and values.get("status") == "stopped"
                    ):
                        values["status"] = "completed"
                    if (
                        name in {"UpdateStream", "UpdateSiprec", "UpdateRealtimeTranscription"}
                        and record["status"] == "stopped"
                    ):
                        raise fail(400, 20001, "The resource is already stopped")
                    record.update({k: v for k, v in values.items() if k in op["model"].get("properties", {})})
                    if name == "UpdateSipCredential" and "password" in values:
                        record["_password"] = values["password"]
                    if name == "UpdatePayments":
                        record["_payment_status"] = values.get(
                            "status", record.get("_payment_status", "active")
                        )
                    if "date_updated" in record:
                        record["date_updated"] = rfc2822(ctx.clock.now())
                    if name == "UpdateConferenceRecording":
                        canonical = ctx.store.collection("recordings").get(record["sid"])
                        if canonical is not None:
                            canonical.update(status=record["status"], date_updated=record["date_updated"])
                    if name == "UpdateConference" and values.get("status") == "completed":
                        record["reason_conference_ended"] = "conference-ended-via-api"
                        for child in list(ctx.store.collection("api_resources")):
                            if child.get("conference_sid") == record["sid"] and "muted" in child:
                                ctx.store.collection("api_resources").delete(child["_path"])
                    if name == "UpdateMember":
                        ctx.store.collection("api_resources").delete(path)
                        queue = require(ctx, path.split("/Members/")[0] + ".json", account)
                        queue["current_size"] = max(0, queue["current_size"] - 1)
            return JSONResponse(wire(record, op), status_code=op["status"])

        return handle

    # Existing implementations retain their specialised messaging/voice semantics.
    for name, op in OPERATIONS.items():
        sample = re.sub(r"\{\w+\}", "sample", op["path"])
        if any(
            getattr(r, "path_regex", re.compile("^$")).fullmatch(sample)
            and op["method"] in getattr(r, "methods", set())
            for r in app.routes
        ):
            continue
        app.add_api_route(op["path"], endpoint(name, op), methods=[op["method"]], name=name)

    @app.get("/2010-04-01/LocalPayloads/{identifier}.json")
    async def payload_data(identifier: str, request: Request) -> Response:
        auth = require_auth(request, ctx)
        record = next(
            (
                r
                for r in ctx.store.collection("api_resources")
                if r.get("sid") == identifier and "_data" in r and r["_account"] == auth.account_sid
            ),
            None,
        )
        if record is None:
            raise not_found(route_path(request.scope))
        return JSONResponse(record["_data"])
