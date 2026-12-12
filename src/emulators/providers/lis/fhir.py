"""FHIR R4 Laboratory Facade (``/fhir/R4/*``) projecting live LIS store records."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext, external_base, url_for_host
from emulators.core.store import Record

from .auth import FHIR_JSON, authenticate, lis_error
from .catalog import PANEL_BY_ID
from .engine import create_order

FHIR_ROOT = "/fhir/R4"

_SR_STATUS = {
    "ordered": "active",
    "collected": "active",
    "in_lab": "active",
    "preliminary": "active",
    "final": "completed",
    "amended": "completed",
    "cancelled": "revoked",
}

_DR_STATUS = {
    "ordered": "registered",
    "collected": "registered",
    "in_lab": "partial",
    "preliminary": "preliminary",
    "final": "final",
    "amended": "amended",
    "cancelled": "cancelled",
}

_FLAG_DISPLAY = {
    "N": "Normal",
    "L": "Low",
    "H": "High",
    "LL": "Critical low",
    "HH": "Critical high",
    "A": "Abnormal",
}


def _fhir_response(data: Record, status_code: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status_code, media_type=FHIR_JSON)


def _strip_patient_ref(raw: str | None) -> str:
    if not raw:
        return ""
    val = raw.strip()
    if "/" in val:
        val = val.rsplit("/", 1)[-1]
    return val


def _to_patient(rec: Record) -> Record:
    gender = {"F": "female", "M": "male"}.get(rec.get("sex", ""), "unknown")
    return {
        "resourceType": "Patient",
        "id": rec["mrn"],
        "identifier": [
            {
                "use": "usual",
                "type": {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/v2-0203",
                            "code": "MR",
                            "display": "Medical record number",
                        }
                    ]
                },
                "system": "urn:halcyon:mrn",
                "value": rec["mrn"],
            }
        ],
        "active": bool(rec.get("active", True)),
        "name": [
            {
                "use": "official",
                "text": rec["display_name"],
                "family": rec["last_name"],
                "given": [rec["first_name"]],
            }
        ],
        "telecom": [
            {"system": "email", "value": rec["email"]},
            {"system": "phone", "value": rec.get("phone", "")},
        ],
        "gender": gender,
        "birthDate": rec.get("date_of_birth"),
    }


def _to_service_request(order: Record) -> Record:
    codings = []
    for pid in order.get("panels", []):
        panel = PANEL_BY_ID.get(pid)
        if panel:
            codings.append(
                {
                    "system": "http://loinc.org",
                    "code": panel["code"],
                    "display": panel["name"],
                }
            )
    return {
        "resourceType": "ServiceRequest",
        "id": order["id"],
        "identifier": [
            {"system": "urn:halcyon:accession", "value": order["accession_number"]},
            {"system": "urn:halcyon:placer-order", "value": order["placer_order_number"]},
        ],
        "status": _SR_STATUS.get(order["status"], "active"),
        "intent": "order",
        "category": [
            {
                "coding": [
                    {
                        "system": "http://snomed.info/sct",
                        "code": "108252007",
                        "display": "Laboratory procedure",
                    }
                ]
            }
        ],
        "priority": order.get("priority", "routine"),
        "code": {
            "coding": codings,
            "text": ", ".join(order.get("panels", [])),
        },
        "subject": {"reference": f"Patient/{order['patient_mrn']}"},
        "authoredOn": order["ordered_at"],
        "requester": {"reference": f"Practitioner/{order['ordering_provider_id']}"},
        "reasonCode": [
            {
                "coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": code}],
            }
            for code in order.get("icd10_codes", [])
        ],
        "specimen": [{"reference": f"Specimen/{order['specimen_id']}"}],
    }


def _to_specimen(spec: Record) -> Record:
    fhir_status = "unsatisfactory" if spec["status"] in ("rejected", "cancelled") else "available"
    res: Record = {
        "resourceType": "Specimen",
        "id": spec["id"],
        "accessionIdentifier": {
            "system": "urn:halcyon:accession",
            "value": spec["accession_number"],
        },
        "identifier": [
            {"system": "urn:halcyon:barcode", "value": spec["barcode"]},
        ],
        "status": fhir_status,
        "type": {"text": spec["specimen_type"]},
        "subject": {"reference": f"Patient/{spec['patient_mrn']}"},
        "request": [{"reference": f"ServiceRequest/{spec['order_id']}"}],
        "container": [
            {
                "type": {"text": spec["container"]},
                "specimenQuantity": {"value": spec["volume_ml"], "unit": "mL"},
            }
        ],
        "condition": [{"text": spec["condition"]}],
    }
    if spec.get("received_at"):
        res["receivedTime"] = spec["received_at"]
    if spec.get("collected_at"):
        res["collection"] = {"collectedDateTime": spec["collected_at"]}
    if spec.get("parent_specimen_id"):
        res["parent"] = [{"reference": f"Specimen/{spec['parent_specimen_id']}"}]
    return res


def _to_observation(res: Record) -> Record:
    flag = res.get("abnormal_flag", "N")
    obs: Record = {
        "resourceType": "Observation",
        "id": res["id"],
        "status": res.get("status", "preliminary"),
        "category": [
            {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                        "code": "laboratory",
                        "display": "Laboratory",
                    }
                ]
            }
        ],
        "code": {
            "coding": [
                {
                    "system": "http://loinc.org",
                    "code": res["test_code"],
                    "display": res["test_name"],
                }
            ],
            "text": res["test_name"],
        },
        "subject": {"reference": f"Patient/{res['patient_mrn']}"},
        "effectiveDateTime": res["observed_at"],
        "basedOn": [{"reference": f"ServiceRequest/{res['order_id']}"}],
        "specimen": {"reference": f"Specimen/{res['specimen_id']}"},
        "interpretation": [
            {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                        "code": flag,
                        "display": _FLAG_DISPLAY.get(flag, flag),
                    }
                ]
            }
        ],
    }
    if isinstance(res["value"], (int, float)):
        obs["valueQuantity"] = {
            "value": res["value"],
            "unit": res.get("units", ""),
            "system": "http://unitsofmeasure.org",
            "code": res.get("units", ""),
        }
    else:
        obs["valueString"] = str(res["value"])

    ref_entry: Record = {}
    if res.get("ref_low") is not None:
        ref_entry["low"] = {"value": res["ref_low"], "unit": res.get("units", "")}
    if res.get("ref_high") is not None:
        ref_entry["high"] = {"value": res["ref_high"], "unit": res.get("units", "")}
    if res.get("reference_range"):
        ref_entry["text"] = res["reference_range"]
    if ref_entry:
        obs["referenceRange"] = [ref_entry]
    if res.get("verified_at"):
        obs["issued"] = res["verified_at"]
    return obs


def _to_diagnostic_report(ctx: ProviderContext, order: Record) -> Record:
    results = ctx.store["results"].where(order_id=order["id"])
    codings = []
    for pid in order.get("panels", []):
        panel = PANEL_BY_ID.get(pid)
        if panel:
            codings.append(
                {
                    "system": "http://loinc.org",
                    "code": panel["code"],
                    "display": panel["name"],
                }
            )
    dr: Record = {
        "resourceType": "DiagnosticReport",
        "id": f"dr-{order['id']}",
        "basedOn": [{"reference": f"ServiceRequest/{order['id']}"}],
        "status": _DR_STATUS.get(order["status"], "registered"),
        "category": [
            {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/v2-0074",
                        "code": "LAB",
                        "display": "Laboratory",
                    }
                ]
            }
        ],
        "code": {
            "coding": codings,
            "text": ", ".join(order.get("panels", [])),
        },
        "subject": {"reference": f"Patient/{order['patient_mrn']}"},
        "effectiveDateTime": order.get("collected_at") or order["ordered_at"],
        "issued": order.get("verified_at") or order["updated_at"],
        "specimen": [{"reference": f"Specimen/{order['specimen_id']}"}],
        "result": [{"reference": f"Observation/{r['id']}"} for r in results],
    }
    return dr


def _bundle(
    request: Request,
    resource_type: str,
    matched: list[Record],
    *,
    includes: list[Record] | None = None,
) -> Record:
    q = request.query_params
    try:
        count = int(q.get("_count", "25"))
        offset = int(q.get("_offset", "0"))
        if not 1 <= count <= 100 or offset < 0:
            raise ValueError
    except ValueError as exc:
        raise lis_error(
            400, "INVALID_PAGINATION", "_count must be 1..100 and _offset >= 0.", fhir=True
        ) from exc

    total = len(matched)
    page = matched[offset : offset + count]
    base = external_base(request) + FHIR_ROOT

    def _link_url(off: int) -> str:
        params = [(k, v) for k, v in q.multi_items() if k not in ("_offset", "_count")]
        params.append(("_count", str(count)))
        if off > 0:
            params.append(("_offset", str(off)))
        qs = urlencode(params)
        return f"{base}/{resource_type}?{qs}" if qs else f"{base}/{resource_type}"

    links = [{"relation": "self", "url": _link_url(offset)}]
    if offset + count < total:
        links.append({"relation": "next", "url": _link_url(offset + count)})

    entries: list[Record] = [
        {
            "fullUrl": f"{base}/{res['resourceType']}/{res['id']}",
            "resource": res,
            "search": {"mode": "match"},
        }
        for res in page
    ]
    if includes:
        seen = {(e["resource"]["resourceType"], e["resource"]["id"]) for e in entries}
        for inc in includes:
            key = (inc["resourceType"], inc["id"])
            if key not in seen:
                seen.add(key)
                entries.append(
                    {
                        "fullUrl": f"{base}/{inc['resourceType']}/{inc['id']}",
                        "resource": inc,
                        "search": {"mode": "include"},
                    }
                )

    return {
        "resourceType": "Bundle",
        "type": "searchset",
        "total": total,
        "link": links,
        "entry": entries,
    }


def mount_fhir(app: FastAPI, ctx: ProviderContext) -> None:
    """Register FHIR R4 lab facade routes on ``app``."""

    @app.get(f"{FHIR_ROOT}/metadata")
    async def fhir_metadata(request: Request) -> JSONResponse:
        auth_url = url_for_host(request, ctx, ctx.provider.hosts[0], "/oauth2/authorize")
        token_url = url_for_host(request, ctx, ctx.provider.hosts[0], "/oauth2/token")
        resources = [
            {"type": "Patient", "interaction": [{"code": "read"}, {"code": "search-type"}]},
            {
                "type": "ServiceRequest",
                "interaction": [{"code": "read"}, {"code": "search-type"}, {"code": "create"}],
            },
            {"type": "Specimen", "interaction": [{"code": "read"}, {"code": "search-type"}]},
            {"type": "Observation", "interaction": [{"code": "read"}, {"code": "search-type"}]},
            {"type": "DiagnosticReport", "interaction": [{"code": "read"}, {"code": "search-type"}]},
        ]
        return _fhir_response(
            {
                "resourceType": "CapabilityStatement",
                "status": "active",
                "date": isoformat_z(ctx.world.anchor),
                "kind": "instance",
                "software": {"name": ctx.provider.title},
                "implementation": {
                    "description": ctx.provider.description,
                    "url": external_base(request) + FHIR_ROOT,
                },
                "fhirVersion": "4.0.1",
                "format": ["json", FHIR_JSON],
                "rest": [
                    {
                        "mode": "server",
                        "security": {
                            "extension": [
                                {
                                    "url": "http://fhir-registry.smarthealthit.org/StructureDefinition/oauth-uris",
                                    "extension": [
                                        {"url": "authorize", "valueUri": auth_url},
                                        {"url": "token", "valueUri": token_url},
                                    ],
                                }
                            ]
                        },
                        "resource": resources,
                    }
                ],
            }
        )

    @app.get(f"{FHIR_ROOT}/Patient")
    async def fhir_patients(request: Request) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        q = request.query_params
        items = [p for p in ctx.store["patients"].values() if principal.can_read_patient(p["mrn"])]
        if ident := q.get("identifier"):
            mrn = ident.split("|")[-1]
            items = [p for p in items if p["mrn"] == mrn]
        if name := q.get("name"):
            needle = name.lower()
            items = [p for p in items if needle in p["display_name"].lower()]
        return _fhir_response(_bundle(request, "Patient", [_to_patient(p) for p in items]))

    @app.get(f"{FHIR_ROOT}/Patient/{{patient_id}}")
    async def fhir_patient_read(request: Request, patient_id: str) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        if not principal.can_read_patient(patient_id):
            raise lis_error(403, "FORBIDDEN", "Not authorized to read this patient.", fhir=True)
        rec = ctx.store["patients"].get(patient_id)
        if rec is None:
            raise lis_error(404, "NOT_FOUND", f"Patient/{patient_id} not found.", fhir=True)
        return _fhir_response(_to_patient(rec))

    @app.get(f"{FHIR_ROOT}/ServiceRequest")
    async def fhir_service_requests(request: Request) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        q = request.query_params
        orders = [o for o in ctx.store["orders"].values() if principal.can_access_order(o)]
        if patient := q.get("patient") or q.get("subject"):
            mrn = _strip_patient_ref(patient)
            orders = [o for o in orders if o["patient_mrn"] == mrn]
        if status := q.get("status"):
            orders = [o for o in orders if _SR_STATUS.get(o["status"]) == status or o["status"] == status]
        return _fhir_response(_bundle(request, "ServiceRequest", [_to_service_request(o) for o in orders]))

    @app.get(f"{FHIR_ROOT}/ServiceRequest/{{order_id}}")
    async def fhir_service_request_read(request: Request, order_id: str) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        order = ctx.store["orders"].get(order_id)
        if order is None:
            raise lis_error(404, "NOT_FOUND", f"ServiceRequest/{order_id} not found.", fhir=True)
        if not principal.can_access_order(order):
            raise lis_error(403, "FORBIDDEN", "Not authorized to access this ServiceRequest.", fhir=True)
        return _fhir_response(_to_service_request(order))

    @app.post(f"{FHIR_ROOT}/ServiceRequest", status_code=201)
    async def fhir_service_request_create(request: Request) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        try:
            body: dict[str, Any] = await request.json()
        except Exception as exc:
            raise lis_error(400, "INVALID_JSON", "Malformed JSON body.", fhir=True) from exc
        if body.get("resourceType") != "ServiceRequest":
            raise lis_error(400, "INVALID_RESOURCE", "Expected resourceType 'ServiceRequest'.", fhir=True)

        mrn = _strip_patient_ref((body.get("subject") or {}).get("reference"))
        if not mrn:
            raise lis_error(
                400, "MISSING_SUBJECT", "ServiceRequest.subject.reference is required.", fhir=True
            )
        if not principal.can_create_order_for(mrn):
            raise lis_error(403, "FORBIDDEN", "Not authorized to create orders for this patient.", fhir=True)

        codings = (body.get("code") or {}).get("coding") or []
        panel_refs = [c.get("code") for c in codings if isinstance(c, dict) and c.get("code")]
        if not panel_refs and (text := (body.get("code") or {}).get("text")):
            panel_refs = [p.strip() for p in str(text).split(",") if p.strip()]

        icd10s: list[str] = []
        for reason in body.get("reasonCode") or []:
            for coding in reason.get("coding") or []:
                if coding.get("code"):
                    icd10s.append(str(coding["code"]))

        requester = _strip_patient_ref((body.get("requester") or {}).get("reference")) or principal.person_id
        order, _ = await create_order(
            ctx,
            patient_mrn=mrn,
            panel_refs=panel_refs,
            ordering_provider_id=requester,
            priority=str(body.get("priority", "routine")),
            icd10_codes=icd10s or ["Z00.00"],
            actor=principal.actor_id,
            fhir=True,
        )
        return _fhir_response(_to_service_request(order), status_code=201)

    @app.get(f"{FHIR_ROOT}/Specimen")
    async def fhir_specimens(request: Request) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        q = request.query_params
        specs: list[Record] = []
        for s in ctx.store["specimens"].values():
            order = ctx.store["orders"].get(s["order_id"])
            if order and principal.can_access_order(order):
                specs.append(s)
        if patient := q.get("patient") or q.get("subject"):
            mrn = _strip_patient_ref(patient)
            specs = [s for s in specs if s["patient_mrn"] == mrn]
        if acc := q.get("accession"):
            specs = [s for s in specs if s["accession_number"] == acc]
        return _fhir_response(_bundle(request, "Specimen", [_to_specimen(s) for s in specs]))

    @app.get(f"{FHIR_ROOT}/Specimen/{{specimen_id}}")
    async def fhir_specimen_read(request: Request, specimen_id: str) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        spec = ctx.store["specimens"].get(specimen_id)
        if spec is None:
            raise lis_error(404, "NOT_FOUND", f"Specimen/{specimen_id} not found.", fhir=True)
        order = ctx.store["orders"].get(spec["order_id"])
        if order is None or not principal.can_access_order(order):
            raise lis_error(403, "FORBIDDEN", "Not authorized to access this Specimen.", fhir=True)
        return _fhir_response(_to_specimen(spec))

    @app.get(f"{FHIR_ROOT}/Observation")
    async def fhir_observations(request: Request) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        q = request.query_params
        results: list[Record] = []
        for r in ctx.store["results"].values():
            order = ctx.store["orders"].get(r["order_id"])
            if order and principal.can_access_order(order):
                results.append(r)

        if patient := q.get("patient") or q.get("subject"):
            mrn = _strip_patient_ref(patient)
            results = [r for r in results if r["patient_mrn"] == mrn]
        if code := q.get("code"):
            wanted = {c.split("|")[-1] for c in code.split(",") if c}
            results = [r for r in results if r["test_code"] in wanted or r["short_name"] in wanted]
        if status := q.get("status"):
            wanted_st = {s.strip() for s in status.split(",") if s.strip()}
            results = [r for r in results if r["status"] in wanted_st]
        if category := q.get("category"):
            wanted_cat = {c.split("|")[-1].lower() for c in category.split(",") if c}
            if "laboratory" not in wanted_cat:
                results = []

        return _fhir_response(_bundle(request, "Observation", [_to_observation(r) for r in results]))

    @app.get(f"{FHIR_ROOT}/Observation/{{result_id}}")
    async def fhir_observation_read(request: Request, result_id: str) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        res = ctx.store["results"].get(result_id)
        if res is None:
            raise lis_error(404, "NOT_FOUND", f"Observation/{result_id} not found.", fhir=True)
        order = ctx.store["orders"].get(res["order_id"])
        if order is None or not principal.can_access_order(order):
            raise lis_error(403, "FORBIDDEN", "Not authorized to access this Observation.", fhir=True)
        return _fhir_response(_to_observation(res))

    @app.get(f"{FHIR_ROOT}/DiagnosticReport")
    async def fhir_diagnostic_reports(request: Request) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        q = request.query_params
        orders = [o for o in ctx.store["orders"].values() if principal.can_access_order(o)]
        if patient := q.get("patient") or q.get("subject"):
            mrn = _strip_patient_ref(patient)
            orders = [o for o in orders if o["patient_mrn"] == mrn]
        if status := q.get("status"):
            wanted = {s.strip() for s in status.split(",") if s.strip()}
            orders = [o for o in orders if _DR_STATUS.get(o["status"]) in wanted or o["status"] in wanted]

        reports = [_to_diagnostic_report(ctx, o) for o in orders]
        includes: list[Record] = []
        include_params = q.getlist("_include")
        if "DiagnosticReport:result" in include_params:
            try:
                count = int(q.get("_count", "25"))
                offset = int(q.get("_offset", "0"))
            except ValueError:
                count, offset = 25, 0
            page_orders = orders[offset : offset + count]
            for o in page_orders:
                for r in ctx.store["results"].where(order_id=o["id"]):
                    includes.append(_to_observation(r))

        return _fhir_response(_bundle(request, "DiagnosticReport", reports, includes=includes))

    @app.get(f"{FHIR_ROOT}/DiagnosticReport/{{report_id}}")
    async def fhir_diagnostic_report_read(request: Request, report_id: str) -> JSONResponse:
        principal = authenticate(request, ctx, fhir=True)
        order_id = report_id[3:] if report_id.startswith("dr-") else report_id
        order = ctx.store["orders"].get(order_id)
        if order is None:
            raise lis_error(404, "NOT_FOUND", f"DiagnosticReport/{report_id} not found.", fhir=True)
        if not principal.can_access_order(order):
            raise lis_error(403, "FORBIDDEN", "Not authorized to access this DiagnosticReport.", fhir=True)
        return _fhir_response(_to_diagnostic_report(ctx, order))
