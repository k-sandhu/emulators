"""Oracle Health Millennium R4 sandbox, including CCD generation and document intake."""

from __future__ import annotations

from base64 import b64decode
from copy import deepcopy
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext, external_base
from emulators.providers._fhir import FhirProvider
from emulators.providers._fhir.records import FHIR_JSON, LOINC, Record, concept, store_document
from emulators.providers._fhir.smart import Smart, access, failure

TENANT = "ec2458f2-1e24-41c8-b71b-0e701af7583d"
SMART = f"/tenants/{TENANT}/protocols/oauth2/profiles/smart-v1"
TYPES = {
    "application/pdf",
    "application/xml;charset=utf-8",
    "text/plain;charset=utf-8",
    "text/richtext;charset=utf-8",
    "text/rtf;charset=utf-8",
    "text/html;charset=utf-8",
    "application/xhtml+xml;charset=utf-8",
}


def parse_document(body: Record, ctx: ProviderContext) -> tuple[Record, bytes]:
    """Validate the supported system-write subset before persisting either resource."""
    try:
        if (
            body["resourceType"] != "DocumentReference"
            or body["status"] != "current"
            or body["docStatus"] not in ("final", "amended")
        ):
            raise ValueError
        subject = body["subject"]["reference"]
        context = body["context"]
        refs = context["encounter"]
        if not isinstance(refs, list) or len(refs) != 1:
            raise ValueError
        reference = refs[0]["reference"]
        encounter = ctx.store.collection("Encounter").get(reference.removeprefix("Encounter/"))
        if (
            not reference.startswith("Encounter/")
            or not encounter
            or encounter["subject"]["reference"] != subject
        ):
            raise ValueError
        coding = body["type"]["coding"]
        if (
            not isinstance(coding, list)
            or not coding
            or not all(c["system"] == LOINC and isinstance(c["code"], str) and c["code"] for c in coding)
        ):
            raise ValueError
        content = body["content"]
        if not isinstance(content, list) or len(content) != 1:
            raise ValueError
        attachment = content[0]["attachment"]
        if (
            attachment["contentType"] not in TYPES
            or not isinstance(attachment["data"], str)
            or not attachment["data"]
        ):
            raise ValueError
        data = b64decode(attachment["data"], validate=True)
        period = context["period"]
        end = datetime.fromisoformat(period["end"])
        start = datetime.fromisoformat(period.get("start", period["end"]))
        if not start.tzinfo or not end.tzinfo or start > end:
            raise ValueError
        if "creation" in attachment and not datetime.fromisoformat(attachment["creation"]).tzinfo:
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        raise failure(
            422,
            "Expected a current clinical document with LOINC type, matching encounter, period and one Base64 attachment.",
        ) from exc
    doc = {key: body[key] for key in ("resourceType", "status", "docStatus", "type", "subject", "context")}
    doc.update(id=ctx.ids.digits(9), date=isoformat_z(ctx.clock.now()), meta={"versionId": "1"})
    doc["content"] = [
        {"attachment": {k: attachment[k] for k in ("contentType", "title", "creation") if k in attachment}}
    ]
    return doc, data


class Millennium(FhirProvider):
    name = "cerner"
    title = "Oracle Health Millennium (Cerner) FHIR R4"
    hosts = ("fhir-ehr.cerner.com", "authorization.cerner.com", "fhir-ehr-code.cerner.com")
    default_port = 44132
    root = f"/r4/{TENANT}"
    smart = Smart(hosts[1], SMART + "/personas/provider/authorize", SMART + "/token", "/jwk")
    page_key = "-pageContext"
    limits = {"DocumentReference": (10, 100)}
    writes_documents = True

    def seed(self, ctx: ProviderContext) -> None:
        super().seed(ctx)
        for summary in ctx.store.collection("DocumentReference"):
            pid = summary["subject"]["reference"].split("/")[-1]
            summary["content"][0]["attachment"]["url"] = f"Binary/$autogen-ccd-if?patient={pid}"
            note = {
                **summary,
                "id": stable_guid("note", pid),
                "type": concept(LOINC, "11506-3", "Progress note"),
                "category": [
                    concept(
                        "http://hl7.org/fhir/us/core/CodeSystem/us-core-documentreference-category",
                        "clinical-note",
                        "Clinical Note",
                    )
                ],
                "content": [
                    {
                        "attachment": {
                            "contentType": "text/plain;charset=utf-8",
                            "title": "Progress note",
                            "creation": summary["date"],
                        }
                    }
                ],
            }
            text = f"Ambulatory visit on {summary['date']}. Vital signs and laboratory results recorded."
            store_document(ctx, note, text.encode(), stable_guid("note-content", pid))

    def render(self, record: Record, url: str) -> Record:
        if record["resourceType"] == "DocumentReference":
            record = deepcopy(record)
            attachment = record["content"][0]["attachment"]
            attachment["url"] = url + "/" + attachment["url"]
        return record

    def eligible(self, record: Record, operation: str) -> bool:
        if record["resourceType"] != "DocumentReference":
            return True
        generated = record["content"][0]["attachment"]["url"].startswith("Binary/$autogen-ccd-if")
        return generated == (operation == "/$docref")

    def binary(
        self, request: Request, ctx: ProviderContext, record: Record, *, default_json: bool = False
    ) -> Response:
        access(request, ctx, "DocumentReference", "r")
        return super().binary(request, ctx, record, default_json=default_json)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.get(self.root + "/DocumentReference/$docref")
        async def docref(request: Request) -> JSONResponse:
            return self.find(request, ctx, "DocumentReference", "/$docref")

        @app.get(self.root + "/Binary/$autogen-ccd-if")
        async def generated(request: Request) -> Response:
            restriction = access(request, ctx, "Binary", "r")
            patient = request.query_params.get("patient", "").removeprefix("Patient/")
            if not patient:
                raise failure(400, "Missing patient.")
            record = ctx.store.collection("Binary").get(stable_guid("binary", patient))
            if not record or (restriction and record["_patient"] != restriction):
                raise failure(404, "Resource not found.")
            return self.binary(request, ctx, record, default_json=True)

        @app.post(self.root + "/DocumentReference")
        async def create(request: Request) -> Response:
            access(request, ctx, "DocumentReference", "c", system_only=True)
            if request.headers.get("content-type", "").partition(";")[0] not in (
                FHIR_JSON,
                "application/json",
            ):
                raise failure(415, "Expected FHIR JSON.")
            try:
                body = await request.json()
            except ValueError as exc:
                raise failure(400, "Invalid JSON.") from exc
            doc, data = parse_document(body, ctx)
            store_document(ctx, doc, data, "R-" + doc["id"])
            location = f"{external_base(request)}{self.root}/DocumentReference/{doc['id']}"
            return Response(
                status_code=201,
                media_type=FHIR_JSON,
                headers={
                    "Location": location,
                    "ETag": 'W/"1"',
                    "Cache-Control": "no-cache",
                    "X-Request-Id": ctx.ids.guid(),
                },
            )

        super().build(app, ctx)


PROVIDER = Millennium()
