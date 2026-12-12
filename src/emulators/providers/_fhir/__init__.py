"""Shared HL7 R4 interactions for the sandbox EMR providers."""

from __future__ import annotations

from base64 import b64encode

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import Provider, ProviderContext, external_base

from .records import FHIR_JSON, RESOURCES, Record, seed_charts
from .search import search, subject
from .smart import Smart, access, failure, outcome


class FhirProvider(Provider):
    root: str
    smart: Smart
    page_key: str
    limits: dict[str, tuple[int, int]] = {}
    default_limits = (50, 200)
    writes_documents = False
    description = "SMART on FHIR R4 patient charts and synthetic clinical documents"
    credentials = {"client_id": "emulator-client", "login_hint": "eleanor.whitfield@halcyonadvisory.example"}

    def seed(self, ctx: ProviderContext) -> None:
        seed_charts(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return outcome(status, message)

    def error_headers_for(self, scope: Record | None, status: int) -> dict[str, str]:
        return {"content-type": FHIR_JSON}

    def render(self, record: Record, url: str) -> Record:
        return record

    def eligible(self, record: Record, operation: str) -> bool:
        return True

    def binary(
        self, request: Request, ctx: ProviderContext, record: Record, *, default_json: bool = False
    ) -> Response:
        data = ctx.store.blobs.get(record["_blob"])
        accept = request.headers.get("accept", "*/*").lower()
        if (
            FHIR_JSON in accept
            or request.query_params.get("_format") in ("json", FHIR_JSON)
            or (default_json and accept == "*/*")
        ):
            wire = {k: v for k, v in record.items() if not k.startswith("_")}
            return JSONResponse({**wire, "data": b64encode(data).decode()}, media_type=FHIR_JSON)
        if "*/*" not in accept and record["contentType"].partition(";")[0] not in accept:
            raise failure(406, "Unsupported Binary format.")
        return Response(
            data,
            media_type=record["contentType"],
            headers={
                "X-Security-Context": record["securityContext"]["reference"],
                "Content-Disposition": "attachment",
                "X-Content-Type-Options": "nosniff",
            },
        )

    def find(self, request: Request, ctx: ProviderContext, kind: str, operation: str = "") -> JSONResponse:
        if kind not in RESOURCES or kind == "Binary":
            raise failure(404, "Unknown search interaction.")
        restriction = access(request, ctx, kind, "s")
        url = external_base(request) + self.root
        bundle = search(
            ctx,
            kind,
            url,
            request.query_params,
            restriction,
            lambda r: self.render(r, url),
            page_key=self.page_key,
            limits=self.limits.get(kind, self.default_limits),
            operation=operation,
            eligible=self.eligible,
        )
        return JSONResponse(bundle, media_type=FHIR_JSON)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        self.smart.mount(app, ctx, self.root)

        @app.get(self.root + "/metadata")
        async def metadata(request: Request) -> JSONResponse:
            config = self.smart.configuration(request, ctx)
            resources = []
            for kind in RESOURCES:
                interactions = ["read"]
                if kind != "Binary":
                    interactions.append("search-type")
                if self.writes_documents and kind == "DocumentReference":
                    interactions.append("create")
                resources.append({"type": kind, "interaction": [{"code": c} for c in interactions]})
            oauth = {
                "url": "http://fhir-registry.smarthealthit.org/StructureDefinition/oauth-uris",
                "extension": [
                    {"url": "authorize", "valueUri": config["authorization_endpoint"]},
                    {"url": "token", "valueUri": config["token_endpoint"]},
                ],
            }
            return JSONResponse(
                {
                    "resourceType": "CapabilityStatement",
                    "status": "active",
                    "date": isoformat_z(ctx.world.anchor),
                    "kind": "instance",
                    "software": {"name": self.title},
                    "implementation": {
                        "description": self.description,
                        "url": external_base(request) + self.root,
                    },
                    "fhirVersion": "4.0.1",
                    "format": ["json"],
                    "rest": [{"mode": "server", "security": {"extension": [oauth]}, "resource": resources}],
                },
                media_type=FHIR_JSON,
            )

        @app.get(self.root + "/{kind}")
        async def search_type(request: Request, kind: str) -> JSONResponse:
            return self.find(request, ctx, kind)

        @app.get(self.root + "/{kind}/{identifier}")
        async def read(request: Request, kind: str, identifier: str) -> Response:
            if kind not in RESOURCES:
                raise failure(404, "Unknown resource type.")
            restriction = access(request, ctx, kind, "r")
            record = ctx.store.collection(kind).get(identifier)
            if not record or (restriction and subject(record) != restriction):
                raise failure(404, "Resource not found.")
            if kind == "Binary":
                return self.binary(request, ctx, record)
            return JSONResponse(self.render(record, external_base(request) + self.root), media_type=FHIR_JSON)
