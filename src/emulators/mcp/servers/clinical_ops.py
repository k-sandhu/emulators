"""Native MCP server specifications for Clinical & Healthcare providers.

Covers ``lis``, ``benchling``, ``epic``, ``cerner``, and ``healthcare``. None of these
vendors publish an official public MCP server, so each spec declares
``matches_official=False`` / ``official_status="custom-full"`` and drives the
provider's real emulated HTTP API (REST, FHIR R4, HL7v2) through :class:`McpCallContext`.
"""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import quote

from emulators.core.clock import isoformat_z
from emulators.mcp.protocol import (
    McpCallContext,
    McpError,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServerSpec,
    McpTool,
)

EPIC_FHIR_BASE = "/interconnect-fhir-oauth/api/FHIR/R4"
CERNER_TENANT = "ec2458f2-1e24-41c8-b71b-0e701af7583d"
CERNER_FHIR_BASE = f"/r4/{CERNER_TENANT}"
DEFAULT_HEALTHCARE_STORE = "projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main"
FHIR_JSON = "application/fhir+json"

_READ_ONLY: dict[str, Any] = {"readOnlyHint": True}
_MUTATING: dict[str, Any] = {"readOnlyHint": False, "destructiveHint": False}
_DESTRUCTIVE: dict[str, Any] = {"readOnlyHint": False, "destructiveHint": True}


def _clean_params(raw: dict[str, Any]) -> dict[str, Any]:
    """Drop None and empty-string query values so strict FHIR/REST validators do not reject them."""
    return {k: v for k, v in raw.items() if v is not None and v != ""}


def _clean_body(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in raw.items() if v is not None}


def _user_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _quote_seg(value: Any) -> str:
    return quote(str(value), safe="")


# =============================================================================
# 1. Clinical LIS (Laboratory Information System)
# =============================================================================


async def _lis_list_panels(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/catalog/panels",
        params=_clean_params(
            {
                "department": args.get("department"),
                "specimen_type": args.get("specimen_type"),
                "limit": args.get("limit"),
                "cursor": args.get("cursor"),
            }
        ),
        use_bearer=True,
    )


async def _lis_list_patients(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/patients",
        params=_clean_params(
            {
                "q": args.get("q"),
                "limit": args.get("limit"),
                "cursor": args.get("cursor"),
            }
        ),
        use_bearer=True,
    )


async def _lis_list_orders(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/orders",
        params=_clean_params(
            {
                "patient_mrn": args.get("patient_mrn"),
                "status": args.get("status"),
                "priority": args.get("priority"),
                "panel": args.get("panel"),
                "limit": args.get("limit"),
                "cursor": args.get("cursor"),
            }
        ),
        use_bearer=True,
    )


async def _lis_create_order(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _clean_body(
        {
            "patient_mrn": args["patient_mrn"],
            "panels": args["panels"],
            "priority": args.get("priority"),
            "ordering_provider_id": args.get("ordering_provider_id"),
            "icd10_codes": args.get("icd10_codes"),
            "facility_id": args.get("facility_id"),
            "account_id": args.get("account_id"),
            "placer_order_number": args.get("placer_order_number"),
            "clinical_notes": args.get("clinical_notes"),
        }
    )
    return await c.api_json("POST", "/v1/orders", json_body=body, use_bearer=True)


async def _lis_receive_specimen(c: McpCallContext, args: dict[str, Any]) -> Any:
    sid = _quote_seg(args["specimen_id"])
    body = _clean_body(
        {
            "condition": args.get("condition"),
            "volume_ml": args.get("volume_ml"),
            "storage_location": args.get("storage_location"),
            "collected_at": args.get("collected_at"),
            "notes": args.get("notes"),
        }
    )
    return await c.api_json("POST", f"/v1/specimens/{sid}/receive", json_body=body, use_bearer=True)


async def _lis_enter_results(c: McpCallContext, args: dict[str, Any]) -> Any:
    oid = _quote_seg(args["order_id"])
    body = _clean_body(
        {
            "results": args["results"],
            "instrument_id": args.get("instrument_id"),
        }
    )
    return await c.api_json("POST", f"/v1/orders/{oid}/results", json_body=body, use_bearer=True)


async def _lis_verify_order_results(c: McpCallContext, args: dict[str, Any]) -> Any:
    oid = _quote_seg(args["order_id"])
    body = _clean_body(
        {
            "verified_by": args.get("verified_by"),
            "comments": args.get("comments"),
        }
    )
    return await c.api_json("POST", f"/v1/orders/{oid}/verify", json_body=body, use_bearer=True)


async def _lis_list_critical_alerts(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/critical-alerts",
        params=_clean_params(
            {
                "status": args.get("status"),
                "patient_mrn": args.get("patient_mrn"),
                "limit": args.get("limit"),
                "cursor": args.get("cursor"),
            }
        ),
        use_bearer=True,
    )


async def _lis_acknowledge_critical_alert(c: McpCallContext, args: dict[str, Any]) -> Any:
    aid = _quote_seg(args["alert_id"])
    body = _clean_body(
        {
            "read_back_by": args["read_back_by"],
            "notes": args.get("notes", ""),
        }
    )
    return await c.api_json("POST", f"/v1/critical-alerts/{aid}/acknowledge", json_body=body, use_bearer=True)


async def _lis_run_qc(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _clean_body(
        {
            "instrument_id": args["instrument_id"],
            "test_code": args["test_code"],
            "measured_value": args["measured_value"],
            "level": args.get("level"),
            "lot_number": args.get("lot_number"),
            "operator_id": args.get("operator_id"),
            "target_mean": args.get("target_mean"),
            "target_sd": args.get("target_sd"),
        }
    )
    return await c.api_json("POST", "/v1/qc-runs", json_body=body, use_bearer=True)


async def _lis_get_hl7_oru(c: McpCallContext, args: dict[str, Any]) -> Any:
    oid = _quote_seg(args["order_id"])
    resp = await c.request("GET", f"/v1/orders/{oid}/hl7/oru", use_bearer=True)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} on GET /v1/orders/{oid}/hl7/oru: {resp.text[:600]}")
    return {
        "order_id": args["order_id"],
        "content_type": resp.headers.get("content-type", "text/plain; charset=utf-8"),
        "hl7": resp.text,
    }


async def _lis_ingest_hl7(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/v1/hl7/inbound",
        json_body={"message": args["message"]},
        use_bearer=True,
    )


async def _lis_resource_compendium(c: McpCallContext) -> str:
    data = await c.api_json("GET", "/v1/catalog/panels", params={"limit": 100}, use_bearer=True)
    return json.dumps(data, indent=2)


async def _lis_resource_open_alerts(c: McpCallContext) -> str:
    data = await c.api_json(
        "GET", "/v1/critical-alerts", params={"status": "open", "limit": 100}, use_bearer=True
    )
    return json.dumps(data, indent=2)


async def _lis_resource_instruments(c: McpCallContext) -> str:
    data = await c.api_json("GET", "/v1/instruments", params={"limit": 100}, use_bearer=True)
    return json.dumps(data, indent=2)


def _lis_prompt_critical_triage(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("patient_mrn", "").strip()
    scope = f"for patient MRN {mrn}" if mrn else "across all patients"
    return _user_message(
        f"Triage open critical value alerts {scope} in the Clinical LIS:\n"
        "1. Call `list_critical_alerts` with status='open'"
        + (f" and patient_mrn='{mrn}'." if mrn else ".")
        + "\n2. For each open alert, call `list_orders` to inspect the associated order and clinical context.\n"
        "3. Summarize abnormal flags, delta checks, and recommended clinician escalation.\n"
        "4. Once clinician read-back is confirmed, call `acknowledge_critical_alert` with `read_back_by`."
    )


def _lis_prompt_order_workflow(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("patient_mrn", "p018")
    panel = args.get("panel", "CBC")
    return _user_message(
        f"Run an end-to-end laboratory order workflow for patient MRN `{mrn}` (panel `{panel}`):\n"
        "1. Verify panel availability with `list_panels`.\n"
        "2. Create the requisition via `create_order`.\n"
        "3. Accession the generated specimen via `receive_specimen`.\n"
        "4. Enter analyte results via `enter_results` and release them with `verify_order_results`.\n"
        "5. Export the outbound HL7v2 ORU^R01 message using `get_hl7_oru`."
    )


LIS_SPEC = McpServerSpec(
    provider="lis",
    server_name="emulators-lis",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "No official public vendor MCP server exists for this multi-vendor Clinical LIS API; "
        "this custom server exposes full compendium, order/specimen, result verification, "
        "critical alert, Westgard QC, and HL7v2 workflows."
    ),
    instructions=(
        "Clinical Laboratory Information System (LIS) MCP server. Use LOINC panel IDs or codes "
        "(e.g. CBC / 58410-2, CMP / 24323-8) and employee MRNs (e.g. p018, p035)."
    ),
    tools=[
        McpTool(
            name="list_panels",
            description="List LOINC-coded laboratory test panels in the LIS compendium.",
            input_schema={
                "type": "object",
                "properties": {
                    "department": {"type": "string", "description": "Filter by lab department."},
                    "specimen_type": {"type": "string", "description": "Filter by specimen type."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "cursor": {"type": "string"},
                },
            },
            handler=_lis_list_panels,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="list_patients",
            description="Search or list patients in the LIS directory (MRN matches world person ID).",
            input_schema={
                "type": "object",
                "properties": {
                    "q": {"type": "string", "description": "Search by display name, MRN, or email."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "cursor": {"type": "string"},
                },
            },
            handler=_lis_list_patients,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="list_orders",
            description="List laboratory orders/requisitions with optional patient, status, priority, and panel filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient_mrn": {"type": "string", "description": "Patient MRN (e.g. p018)."},
                    "status": {
                        "type": "string",
                        "enum": [
                            "ordered",
                            "collected",
                            "in_lab",
                            "preliminary",
                            "final",
                            "amended",
                            "cancelled",
                        ],
                    },
                    "priority": {"type": "string", "enum": ["routine", "stat", "asap"]},
                    "panel": {"type": "string", "description": "Panel ID or LOINC code (e.g. CBC, 58410-2)."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "cursor": {"type": "string"},
                },
            },
            handler=_lis_list_orders,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="create_order",
            description="Create a laboratory order requisition and auto-generate its primary specimen and accession number.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient_mrn": {"type": "string", "description": "Patient MRN (e.g. p018)."},
                    "panels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "One or more panel IDs or LOINC codes (e.g. ['CBC', 'CMP']).",
                    },
                    "priority": {"type": "string", "enum": ["routine", "stat", "asap"]},
                    "ordering_provider_id": {"type": "string"},
                    "icd10_codes": {"type": "array", "items": {"type": "string"}},
                    "facility_id": {"type": "string"},
                    "account_id": {"type": "string"},
                    "placer_order_number": {"type": "string"},
                    "clinical_notes": {"type": "string"},
                },
                "required": ["patient_mrn", "panels"],
            },
            handler=_lis_create_order,
            annotations=_MUTATING,
        ),
        McpTool(
            name="receive_specimen",
            description="Accession/receive a specimen into the laboratory, assign a storage slot, and advance its order to in_lab.",
            input_schema={
                "type": "object",
                "properties": {
                    "specimen_id": {"type": "string", "description": "Specimen ID (e.g. spec-...)."},
                    "condition": {
                        "type": "string",
                        "enum": ["acceptable", "hemolyzed", "lipemic", "qns", "clotted"],
                    },
                    "volume_ml": {"type": "number"},
                    "storage_location": {
                        "type": "object",
                        "properties": {
                            "rack": {"type": "string"},
                            "box": {"type": "string"},
                            "slot": {"type": "string"},
                        },
                    },
                    "collected_at": {"type": "string", "description": "ISO-8601 collection timestamp."},
                    "notes": {"type": "string"},
                },
                "required": ["specimen_id"],
            },
            handler=_lis_receive_specimen,
            annotations=_MUTATING,
        ),
        McpTool(
            name="enter_results",
            description="Enter analyte results for an order, computing abnormal flags, delta checks, and critical panic alerts.",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "LIS order ID."},
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "test_code": {
                                    "type": "string",
                                    "description": "LOINC code or short name (e.g. 6690-2, WBC, 2823-3, K).",
                                },
                                "value": {"description": "Numeric or qualitative analyte value."},
                                "units": {"type": "string"},
                                "notes": {"type": "string"},
                                "observed_at": {"type": "string"},
                            },
                            "required": ["test_code", "value"],
                        },
                    },
                    "instrument_id": {"type": "string"},
                },
                "required": ["order_id", "results"],
            },
            handler=_lis_enter_results,
            annotations=_MUTATING,
        ),
        McpTool(
            name="verify_order_results",
            description="Verify and release preliminary results on an order to final status.",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "LIS order ID."},
                    "verified_by": {"type": "string", "description": "Verifier clinician/pathologist ID."},
                    "comments": {"type": "string"},
                },
                "required": ["order_id"],
            },
            handler=_lis_verify_order_results,
            annotations=_MUTATING,
        ),
        McpTool(
            name="list_critical_alerts",
            description="List critical panic-value alerts with optional status and patient MRN filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "acknowledged"]},
                    "patient_mrn": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "cursor": {"type": "string"},
                },
            },
            handler=_lis_list_critical_alerts,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="acknowledge_critical_alert",
            description="Acknowledge an open critical value alert with documented clinician read-back.",
            input_schema={
                "type": "object",
                "properties": {
                    "alert_id": {"type": "string", "description": "Critical alert ID (e.g. crit-...)."},
                    "read_back_by": {
                        "type": "string",
                        "description": "Clinician name or ID confirming read-back.",
                    },
                    "notes": {"type": "string"},
                },
                "required": ["alert_id", "read_back_by"],
            },
            handler=_lis_acknowledge_critical_alert,
            annotations=_MUTATING,
        ),
        McpTool(
            name="run_qc",
            description="Record a quality-control (QC) analyzer run and evaluate Westgard rules (1-2s, 1-3s, 2-2s).",
            input_schema={
                "type": "object",
                "properties": {
                    "instrument_id": {
                        "type": "string",
                        "description": "Analyzer ID (e.g. inst-sysmex-xn1000, inst-roche-c503).",
                    },
                    "test_code": {
                        "type": "string",
                        "description": "Analyte LOINC code (e.g. 6690-2, 2823-3).",
                    },
                    "measured_value": {"type": "number"},
                    "level": {"type": "string", "description": "QC control level (default L1)."},
                    "lot_number": {"type": "string"},
                    "operator_id": {"type": "string"},
                    "target_mean": {"type": "number"},
                    "target_sd": {"type": "number"},
                },
                "required": ["instrument_id", "test_code", "measured_value"],
            },
            handler=_lis_run_qc,
            annotations=_MUTATING,
        ),
        McpTool(
            name="get_hl7_oru",
            description="Export a spec-valid HL7v2 ORU^R01 result message for a laboratory order.",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "LIS order ID."},
                },
                "required": ["order_id"],
            },
            handler=_lis_get_hl7_oru,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="ingest_hl7",
            description="Ingest a raw HL7v2 ORM^O01 or ORU^R01 message into the LIS and receive the HL7 ACK.",
            input_schema={
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "Raw HL7v2 message text starting with MSH|^~\\&|...",
                    },
                },
                "required": ["message"],
            },
            handler=_lis_ingest_hl7,
            annotations=_MUTATING,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://lis/compendium",
            name="LIS LOINC test compendium",
            description="All LOINC-coded laboratory panels available for ordering.",
            mime_type="application/json",
            reader=_lis_resource_compendium,
        ),
        McpResource(
            uri="emulators://lis/critical-alerts/open",
            name="Open critical value alerts",
            description="Currently unacknowledged critical panic-value alerts requiring read-back.",
            mime_type="application/json",
            reader=_lis_resource_open_alerts,
        ),
        McpResource(
            uri="emulators://lis/instruments",
            name="Laboratory analyzers and QC targets",
            description="Configured LIS analyzers with supported panels and Westgard QC target means/SDs.",
            mime_type="application/json",
            reader=_lis_resource_instruments,
        ),
    ],
    prompts=[
        McpPrompt(
            name="critical_value_triage",
            description="Triage open critical value alerts and document clinician read-back.",
            arguments=[
                McpPromptArgument(
                    name="patient_mrn",
                    description="Optional patient MRN to scope the triage.",
                    required=False,
                )
            ],
            renderer=_lis_prompt_critical_triage,
        ),
        McpPrompt(
            name="accession_and_verify_order",
            description="Run an end-to-end LIS order, accessioning, result entry, verification, and ORU export flow.",
            arguments=[
                McpPromptArgument(
                    name="patient_mrn",
                    description="Patient MRN (e.g. p018).",
                    required=True,
                ),
                McpPromptArgument(
                    name="panel",
                    description="Panel code/ID (default CBC).",
                    required=False,
                ),
            ],
            renderer=_lis_prompt_order_workflow,
        ),
    ],
)


# =============================================================================
# 2. Benchling LIMS (REST API v2)
# =============================================================================


async def _bch_list_projects(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/projects",
        params=_clean_params(
            {
                "name": args.get("name"),
                "archiveReason": args.get("archiveReason"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_list_custom_entities(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/custom-entities",
        params=_clean_params(
            {
                "folderId": args.get("folderId"),
                "projectId": args.get("projectId"),
                "schemaId": args.get("schemaId"),
                "name": args.get("name"),
                "entityRegistryId": args.get("entityRegistryId"),
                "accessionNumber": args.get("accessionNumber"),
                "patientMrn": args.get("patientMrn"),
                "orderId": args.get("orderId"),
                "archiveReason": args.get("archiveReason"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_create_custom_entity(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _clean_body(
        {
            "name": args["name"],
            "folderId": args["folderId"],
            "projectId": args.get("projectId"),
            "schemaId": args.get("schemaId"),
            "entityRegistryId": args.get("entityRegistryId"),
            "aliases": args.get("aliases"),
            "fields": args.get("fields"),
            "customFields": args.get("customFields"),
            "authorIds": args.get("authorIds"),
        }
    )
    return await c.api_json("POST", "/api/v2/custom-entities", json_body=body, use_bearer=True)


async def _bch_list_dna_sequences(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/dna-sequences",
        params=_clean_params(
            {
                "folderId": args.get("folderId"),
                "projectId": args.get("projectId"),
                "name": args.get("name"),
                "entityRegistryId": args.get("entityRegistryId"),
                "archiveReason": args.get("archiveReason"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_create_dna_sequence(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _clean_body(
        {
            "name": args["name"],
            "bases": args["bases"],
            "isCircular": args.get("isCircular"),
            "folderId": args.get("folderId"),
            "projectId": args.get("projectId"),
            "entityRegistryId": args.get("entityRegistryId"),
            "annotations": args.get("annotations"),
            "aliases": args.get("aliases"),
            "fields": args.get("fields"),
            "customFields": args.get("customFields"),
            "authorIds": args.get("authorIds"),
        }
    )
    return await c.api_json("POST", "/api/v2/dna-sequences", json_body=body, use_bearer=True)


async def _bch_list_boxes(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/boxes",
        params=_clean_params(
            {
                "projectId": args.get("projectId"),
                "name": args.get("name"),
                "barcode": args.get("barcode"),
                "archiveReason": args.get("archiveReason"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_list_containers(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/containers",
        params=_clean_params(
            {
                "parentStorageId": args.get("parentStorageId"),
                "projectId": args.get("projectId"),
                "schemaId": args.get("schemaId"),
                "barcode": args.get("barcode"),
                "name": args.get("name"),
                "entityId": args.get("entityId"),
                "checkoutStatus": args.get("checkoutStatus"),
                "archiveReason": args.get("archiveReason"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_transfer_container(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _clean_body(
        {
            "sourceContainerId": args["sourceContainerId"],
            "destinationContainerId": args["destinationContainerId"],
            "transferVolume": args["transferVolume"],
            "sourceEntityId": args.get("sourceEntityId"),
            "finalConcentration": args.get("finalConcentration"),
        }
    )
    return await c.api_json("POST", "/api/v2/containers:transfer", json_body=body, use_bearer=True)


async def _bch_list_assay_results(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/assay-results",
        params=_clean_params(
            {
                "schemaId": args.get("schemaId"),
                "projectId": args.get("projectId"),
                "entityIds": args.get("entityIds"),
                "entityId": args.get("entityId"),
                "orderId": args.get("orderId"),
                "accessionNumber": args.get("accessionNumber"),
                "analyteCode": args.get("analyteCode"),
                "flag": args.get("flag"),
                "instrumentId": args.get("instrumentId"),
                "archiveReason": args.get("archiveReason"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_create_assay_result(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _clean_body(
        {
            "schemaId": args["schemaId"],
            "entityId": args.get("entityId"),
            "projectId": args.get("projectId"),
            "fields": args.get("fields"),
        }
    )
    return await c.api_json("POST", "/api/v2/assay-results", json_body=body, use_bearer=True)


async def _bch_list_workflow_tasks(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/v2/workflow-tasks",
        params=_clean_params(
            {
                "status": args.get("status"),
                "assigneeId": args.get("assigneeId"),
                "projectId": args.get("projectId"),
                "folderId": args.get("folderId"),
                "orderId": args.get("orderId"),
                "pageSize": args.get("pageSize"),
                "nextToken": args.get("nextToken"),
            }
        ),
        use_bearer=True,
    )


async def _bch_resource_projects(c: McpCallContext) -> str:
    data = await c.api_json("GET", "/api/v2/projects", params={"pageSize": 100}, use_bearer=True)
    return json.dumps(data, indent=2)


async def _bch_resource_folders(c: McpCallContext) -> str:
    data = await c.api_json("GET", "/api/v2/folders", params={"pageSize": 100}, use_bearer=True)
    return json.dumps(data, indent=2)


async def _bch_resource_schemas(c: McpCallContext) -> str:
    entity_schemas = await c.api_json(
        "GET", "/api/v2/entity-schemas", params={"pageSize": 100}, use_bearer=True
    )
    assay_schemas = await c.api_json(
        "GET", "/api/v2/assay-result-schemas", params={"pageSize": 100}, use_bearer=True
    )
    container_schemas = await c.api_json(
        "GET", "/api/v2/container-schemas", params={"pageSize": 100}, use_bearer=True
    )
    return json.dumps(
        {
            "entitySchemas": entity_schemas.get("entitySchemas", []),
            "assayResultSchemas": assay_schemas.get("assayResultSchemas", []),
            "containerSchemas": container_schemas.get("containerSchemas", []),
        },
        indent=2,
    )


def _bch_prompt_sample_audit(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("patient_mrn", "p018")
    return _user_message(
        f"Audit Benchling LIMS sample tracking records for patient MRN `{mrn}`:\n"
        f"1. Call `list_custom_entities` with `patientMrn='{mrn}'`.\n"
        "2. For each specimen entity, call `list_containers` with `entityId` to confirm box position and remaining volume.\n"
        "3. Call `list_assay_results` with `entityId` to review recorded analytes and flags.\n"
        "4. Check pending work with `list_workflow_tasks`."
    )


def _bch_prompt_dna_registration(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    seq_name = args.get("sequence_name", "QC-Amplicon-01")
    return _user_message(
        f"Register and verify DNA sequence `{seq_name}` in Benchling:\n"
        "1. Inspect projects via `list_projects` and existing sequences via `list_dna_sequences`.\n"
        "2. Create the construct with `create_dna_sequence` (valid IUPAC nucleotides).\n"
        "3. Report the computed sequence length, GC content percentage, and generated annotations."
    )


BENCHLING_SPEC = McpServerSpec(
    provider="benchling",
    server_name="emulators-benchling",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Benchling does not publish an official public MCP server; this custom server "
        "exposes Benchling REST API v2 endpoints for projects, custom entities, DNA sequences, "
        "96-well boxes, containers/transfers, assay results, and workflow tasks."
    ),
    instructions=(
        "Benchling LIMS REST API v2 MCP server. Read `emulators://benchling/folders` and "
        "`emulators://benchling/schemas` to discover valid folderId and schemaId values before creating records."
    ),
    tools=[
        McpTool(
            name="list_projects",
            description="List visible Benchling LIMS projects.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Case-insensitive project name substring."},
                    "archiveReason": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_projects,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="list_custom_entities",
            description="List Benchling custom specimen entities with folder, project, schema, accession, or MRN filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "folderId": {"type": "string"},
                    "projectId": {"type": "string"},
                    "schemaId": {"type": "string"},
                    "name": {"type": "string"},
                    "entityRegistryId": {"type": "string"},
                    "accessionNumber": {"type": "string"},
                    "patientMrn": {"type": "string"},
                    "orderId": {"type": "string"},
                    "archiveReason": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_custom_entities,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="create_custom_entity",
            description="Create a new Benchling custom entity inside a folder.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Custom entity display name."},
                    "folderId": {"type": "string", "description": "Destination folder ID (lib_...)."},
                    "projectId": {"type": "string"},
                    "schemaId": {"type": "string", "description": "Optional entity schema ID (ts_...)."},
                    "entityRegistryId": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "fields": {
                        "type": "object",
                        "description": "Schema field map (plain values or {value:...}).",
                    },
                    "customFields": {"type": "object"},
                    "authorIds": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "folderId"],
            },
            handler=_bch_create_custom_entity,
            annotations=_MUTATING,
        ),
        McpTool(
            name="list_dna_sequences",
            description="List DNA sequence records with optional folder, project, name, or registry ID filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "folderId": {"type": "string"},
                    "projectId": {"type": "string"},
                    "name": {"type": "string"},
                    "entityRegistryId": {"type": "string"},
                    "archiveReason": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_dna_sequences,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="create_dna_sequence",
            description="Create a DNA sequence (validates IUPAC bases and computes length and GC content annotation).",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "bases": {
                        "type": "string",
                        "description": "IUPAC DNA nucleotide string (ATGCNRYKMSWBDHV).",
                    },
                    "isCircular": {"type": "boolean"},
                    "folderId": {"type": "string"},
                    "projectId": {"type": "string"},
                    "entityRegistryId": {"type": "string"},
                    "annotations": {"type": "array", "items": {"type": "object"}},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "fields": {"type": "object"},
                    "customFields": {"type": "object"},
                    "authorIds": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "bases"],
            },
            handler=_bch_create_dna_sequence,
            annotations=_MUTATING,
        ),
        McpTool(
            name="list_boxes",
            description="List cryo/storage grid boxes and their occupied position maps.",
            input_schema={
                "type": "object",
                "properties": {
                    "projectId": {"type": "string"},
                    "name": {"type": "string"},
                    "barcode": {"type": "string"},
                    "archiveReason": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_boxes,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="list_containers",
            description="List laboratory sample containers, volumes, barcodes, and storage box coordinates.",
            input_schema={
                "type": "object",
                "properties": {
                    "parentStorageId": {"type": "string", "description": "Filter by box ID."},
                    "projectId": {"type": "string"},
                    "schemaId": {"type": "string"},
                    "barcode": {"type": "string"},
                    "name": {"type": "string"},
                    "entityId": {"type": "string"},
                    "checkoutStatus": {"type": "string", "enum": ["AVAILABLE", "CHECKED_OUT"]},
                    "archiveReason": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_containers,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="transfer_container",
            description="Transfer liquid volume and entity contents from one Benchling container to another.",
            input_schema={
                "type": "object",
                "properties": {
                    "sourceContainerId": {"type": "string"},
                    "destinationContainerId": {"type": "string"},
                    "transferVolume": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "number"},
                            "units": {"type": "string", "enum": ["nL", "uL", "mL", "L"]},
                        },
                        "required": ["value", "units"],
                    },
                    "sourceEntityId": {"type": "string"},
                    "finalConcentration": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "number"},
                            "units": {"type": "string"},
                        },
                        "required": ["value", "units"],
                    },
                },
                "required": ["sourceContainerId", "destinationContainerId", "transferVolume"],
            },
            handler=_bch_transfer_container,
            annotations=_MUTATING,
        ),
        McpTool(
            name="list_assay_results",
            description="List Benchling assay results with schema, entity, accession, analyte, and flag filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "schemaId": {"type": "string"},
                    "projectId": {"type": "string"},
                    "entityIds": {"type": "string", "description": "Comma-separated entity IDs."},
                    "entityId": {"type": "string"},
                    "orderId": {"type": "string"},
                    "accessionNumber": {"type": "string"},
                    "analyteCode": {"type": "string"},
                    "flag": {"type": "string"},
                    "instrumentId": {"type": "string"},
                    "archiveReason": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_assay_results,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="create_assay_result",
            description="Record a new Benchling assay result against an assay result schema and optional entity.",
            input_schema={
                "type": "object",
                "properties": {
                    "schemaId": {"type": "string", "description": "Assay result schema ID (assaysch_...)."},
                    "entityId": {"type": "string", "description": "Linked custom entity ID (bfi_...)."},
                    "projectId": {"type": "string"},
                    "fields": {"type": "object", "description": "Assay result fields map."},
                },
                "required": ["schemaId"],
            },
            handler=_bch_create_assay_result,
            annotations=_MUTATING,
        ),
        McpTool(
            name="list_workflow_tasks",
            description="List Benchling workflow tasks filtered by status, assignee, project, folder, or order ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["TODO", "IN_PROGRESS", "COMPLETED", "FAILED"]},
                    "assigneeId": {"type": "string"},
                    "projectId": {"type": "string"},
                    "folderId": {"type": "string"},
                    "orderId": {"type": "string"},
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 100},
                    "nextToken": {"type": "string"},
                },
            },
            handler=_bch_list_workflow_tasks,
            annotations=_READ_ONLY,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://benchling/projects",
            name="Benchling projects",
            description="All visible Benchling LIMS projects.",
            mime_type="application/json",
            reader=_bch_resource_projects,
        ),
        McpResource(
            uri="emulators://benchling/folders",
            name="Benchling folders",
            description="All visible Benchling folders across lab projects.",
            mime_type="application/json",
            reader=_bch_resource_folders,
        ),
        McpResource(
            uri="emulators://benchling/schemas",
            name="Benchling schemas catalog",
            description="Entity schemas, assay result schemas, and container schemas.",
            mime_type="application/json",
            reader=_bch_resource_schemas,
        ),
    ],
    prompts=[
        McpPrompt(
            name="sample_tracking_audit",
            description="Audit custom entities, containers, assay results, and workflow tasks for a patient MRN.",
            arguments=[
                McpPromptArgument(
                    name="patient_mrn",
                    description="Patient MRN (e.g. p018).",
                    required=True,
                )
            ],
            renderer=_bch_prompt_sample_audit,
        ),
        McpPrompt(
            name="dna_registration_workflow",
            description="Guide registering a DNA construct and verifying GC content and annotations.",
            arguments=[
                McpPromptArgument(
                    name="sequence_name",
                    description="Name for the DNA sequence construct.",
                    required=True,
                )
            ],
            renderer=_bch_prompt_dna_registration,
        ),
    ],
)


# =============================================================================
# 3. Epic on FHIR R4
# =============================================================================


async def _epic_capability_statement(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/metadata",
        headers={"Accept": FHIR_JSON},
        use_bearer=False,
    )


async def _epic_search_patients(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "identifier": args.get("identifier"),
            "name": args.get("name"),
            "family": args.get("family"),
            "given": args.get("given"),
            "birthdate": args.get("birthdate"),
            "gender": args.get("gender"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            "sessionID": args.get("sessionID"),
        }
    )
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/Patient",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_get_patient(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _quote_seg(str(args["patient_id"]).removeprefix("Patient/"))
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/Patient/{pid}",
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_search_observations(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "category": args.get("category"),
            "code": args.get("code"),
            "date": args.get("date"),
            "status": args.get("status"),
            "encounter": args.get("encounter"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            "sessionID": args.get("sessionID"),
        }
    )
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/Observation",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_search_encounters(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "date": args.get("date"),
            "status": args.get("status"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            "sessionID": args.get("sessionID"),
        }
    )
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/Encounter",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_search_conditions(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "clinical-status": args.get("clinical-status") or args.get("clinical_status"),
            "verification-status": args.get("verification-status") or args.get("verification_status"),
            "category": args.get("category"),
            "code": args.get("code"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            "sessionID": args.get("sessionID"),
        }
    )
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/Condition",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_search_diagnostic_reports(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "category": args.get("category"),
            "code": args.get("code"),
            "date": args.get("date"),
            "status": args.get("status"),
            "encounter": args.get("encounter"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            "sessionID": args.get("sessionID"),
        }
    )
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/DiagnosticReport",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_search_document_references(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "type": args.get("type"),
            "category": args.get("category"),
            "status": args.get("status"),
            "date": args.get("date"),
            "encounter": args.get("encounter"),
            "contenttype": args.get("contenttype"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            "sessionID": args.get("sessionID"),
        }
    )
    return await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/DocumentReference",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _epic_resource_capability(c: McpCallContext) -> str:
    data = await _epic_capability_statement(c, {})
    return json.dumps(data, indent=2)


async def _epic_resource_smart(c: McpCallContext) -> str:
    data = await c.api_json(
        "GET",
        f"{EPIC_FHIR_BASE}/.well-known/smart-configuration",
        headers={"Accept": "application/json"},
        use_bearer=False,
    )
    return json.dumps(data, indent=2)


def _epic_prompt_chart_summary(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("mrn", "p001")
    return _user_message(
        f"Compile a FHIR R4 clinical chart summary from Epic for patient MRN `{mrn}`:\n"
        f"1. Call `search_patients` with `identifier='{mrn}'` to retrieve the Patient FHIR ID.\n"
        "2. Call `search_conditions`, `search_observations`, `search_encounters`, "
        "`search_diagnostic_reports`, and `search_document_references` with `patient=<fhir_id>`.\n"
        "3. Present demographics, active problems, vital signs, laboratory results, encounters, and CDA summaries."
    )


def _epic_prompt_lab_review(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    pid = args.get("patient_id", "")
    return _user_message(
        f"Review laboratory observations and diagnostic reports in Epic for Patient `{pid}`:\n"
        f"1. Call `search_observations` with `patient='{pid}'` and `category='laboratory'`.\n"
        f"2. Call `search_diagnostic_reports` with `patient='{pid}'`.\n"
        "3. Summarize result values, reference interpretations, and report status."
    )


EPIC_SPEC = McpServerSpec(
    provider="epic",
    server_name="emulators-epic",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Epic Systems does not publish an official public MCP server; this custom server "
        "exposes SMART on FHIR R4 discovery and read-only clinical chart search tools."
    ),
    instructions=(
        "Epic on FHIR R4 MCP server. Search patients by MRN (`identifier`, e.g. p001) or name first, "
        "then pass the returned FHIR Patient ID to chart resource search tools."
    ),
    tools=[
        McpTool(
            name="fhir_capability_statement",
            description="Retrieve Epic's FHIR R4 CapabilityStatement (/metadata).",
            input_schema={"type": "object", "properties": {}},
            handler=_epic_capability_statement,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_patients",
            description="Search Epic FHIR R4 Patient resources (requires identifier/MRN, name, family, given, birthdate, or _id).",
            input_schema={
                "type": "object",
                "properties": {
                    "identifier": {"type": "string", "description": "Patient MRN (e.g. p001)."},
                    "name": {"type": "string"},
                    "family": {"type": "string"},
                    "given": {"type": "string"},
                    "birthdate": {"type": "string", "description": "YYYY, YYYY-MM, or YYYY-MM-DD."},
                    "gender": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "sessionID": {"type": "string", "description": "Opaque Epic pagination token."},
                },
            },
            handler=_epic_search_patients,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="get_patient",
            description="Read a single Epic FHIR R4 Patient resource by its FHIR ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient_id": {"type": "string", "description": "FHIR Patient UUID."},
                },
                "required": ["patient_id"],
            },
            handler=_epic_get_patient,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_observations",
            description="Search Epic FHIR R4 Observation resources (vital signs and lab results).",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {
                        "type": "string",
                        "description": "FHIR Patient ID (required unless subject/_id set).",
                    },
                    "subject": {"type": "string"},
                    "category": {"type": "string", "description": "e.g. vital-signs, laboratory."},
                    "code": {"type": "string", "description": "LOINC code or system|code."},
                    "date": {"type": "string"},
                    "status": {"type": "string"},
                    "encounter": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "sessionID": {"type": "string"},
                },
            },
            handler=_epic_search_observations,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_encounters",
            description="Search Epic FHIR R4 Encounter resources for a patient.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {"type": "string"},
                    "subject": {"type": "string"},
                    "date": {"type": "string"},
                    "status": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "sessionID": {"type": "string"},
                },
            },
            handler=_epic_search_encounters,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_conditions",
            description="Search Epic FHIR R4 Condition (problem list) resources for a patient.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {"type": "string"},
                    "subject": {"type": "string"},
                    "clinical_status": {"type": "string", "description": "e.g. active, resolved."},
                    "verification_status": {"type": "string", "description": "e.g. confirmed."},
                    "category": {"type": "string", "description": "e.g. problem-list-item."},
                    "code": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "sessionID": {"type": "string"},
                },
            },
            handler=_epic_search_conditions,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_diagnostic_reports",
            description="Search Epic FHIR R4 DiagnosticReport resources for a patient.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {"type": "string"},
                    "subject": {"type": "string"},
                    "category": {"type": "string"},
                    "code": {"type": "string"},
                    "date": {"type": "string"},
                    "status": {"type": "string"},
                    "encounter": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "sessionID": {"type": "string"},
                },
            },
            handler=_epic_search_diagnostic_reports,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_document_references",
            description="Search Epic FHIR R4 DocumentReference resources (including generated CDA summaries).",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {"type": "string"},
                    "subject": {"type": "string"},
                    "type": {"type": "string", "description": "LOINC code (e.g. 34133-9)."},
                    "category": {"type": "string"},
                    "status": {"type": "string"},
                    "date": {"type": "string"},
                    "encounter": {"type": "string"},
                    "contenttype": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "sessionID": {"type": "string"},
                },
            },
            handler=_epic_search_document_references,
            annotations=_READ_ONLY,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://epic/capability-statement",
            name="Epic FHIR R4 CapabilityStatement",
            description="Supported FHIR R4 resources, interactions, and OAuth endpoints.",
            mime_type="application/json",
            reader=_epic_resource_capability,
        ),
        McpResource(
            uri="emulators://epic/smart-configuration",
            name="Epic SMART on FHIR configuration",
            description="OAuth 2.0 / SMART discovery document (/.well-known/smart-configuration).",
            mime_type="application/json",
            reader=_epic_resource_smart,
        ),
    ],
    prompts=[
        McpPrompt(
            name="patient_chart_summary",
            description="Compile a full Epic FHIR R4 chart summary for a patient MRN.",
            arguments=[
                McpPromptArgument(
                    name="mrn",
                    description="Patient MRN (e.g. p001).",
                    required=True,
                )
            ],
            renderer=_epic_prompt_chart_summary,
        ),
        McpPrompt(
            name="lab_trends_review",
            description="Review laboratory observations and diagnostic reports for an Epic patient.",
            arguments=[
                McpPromptArgument(
                    name="patient_id",
                    description="FHIR Patient UUID.",
                    required=True,
                )
            ],
            renderer=_epic_prompt_lab_review,
        ),
    ],
)


# =============================================================================
# 4. Oracle Health Millennium (Cerner FHIR R4)
# =============================================================================


def _cerner_paging_params(args: dict[str, Any]) -> dict[str, Any]:
    page_ctx = args.get("page_context") or args.get("-pageContext")
    if not page_ctx:
        return {}
    return {"-pageContext": page_ctx, "-pageDirection": "NEXT"}


async def _cerner_capability_statement(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/metadata",
        headers={"Accept": FHIR_JSON},
        use_bearer=False,
    )


async def _cerner_search_patients(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "identifier": args.get("identifier"),
            "name": args.get("name"),
            "family": args.get("family"),
            "given": args.get("given"),
            "birthdate": args.get("birthdate"),
            "gender": args.get("gender"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            **_cerner_paging_params(args),
        }
    )
    return await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/Patient",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _cerner_get_patient(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = _quote_seg(str(args["patient_id"]).removeprefix("Patient/"))
    return await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/Patient/{pid}",
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _cerner_search_observations(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "category": args.get("category"),
            "code": args.get("code"),
            "date": args.get("date"),
            "status": args.get("status"),
            "encounter": args.get("encounter"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            **_cerner_paging_params(args),
        }
    )
    return await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/Observation",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _cerner_search_document_references(c: McpCallContext, args: dict[str, Any]) -> Any:
    params = _clean_params(
        {
            "patient": args.get("patient"),
            "subject": args.get("subject"),
            "type": args.get("type"),
            "category": args.get("category"),
            "status": args.get("status"),
            "date": args.get("date"),
            "encounter": args.get("encounter"),
            "contenttype": args.get("contenttype"),
            "_id": args.get("_id"),
            "_count": args.get("_count"),
            "_summary": args.get("_summary"),
            **_cerner_paging_params(args),
        }
    )
    return await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/DocumentReference",
        params=params,
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )


async def _cerner_get_ccd_summary(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = str(args["patient_id"]).removeprefix("Patient/")
    doc_type = str(args.get("type") or "http://loinc.org|34133-9")
    fmt = str(args.get("format") or "xml").lower()

    docref_bundle = await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/DocumentReference/$docref",
        params={"patient": pid, "type": doc_type},
        headers={"Accept": FHIR_JSON},
        use_bearer=True,
    )
    if fmt == "docref_only":
        return docref_bundle

    entries = docref_bundle.get("entry") or []
    doc_ref = entries[0].get("resource") if entries else None

    if fmt == "fhir_binary":
        binary_json = await c.api_json(
            "GET",
            f"{CERNER_FHIR_BASE}/Binary/$autogen-ccd-if",
            params={"patient": pid},
            headers={"Accept": FHIR_JSON},
            use_bearer=True,
        )
        return {
            "patientId": pid,
            "documentReference": doc_ref,
            "binary": binary_json,
        }

    resp = await c.request(
        "GET",
        f"{CERNER_FHIR_BASE}/Binary/$autogen-ccd-if",
        params={"patient": pid},
        headers={"Accept": "application/xml"},
        use_bearer=True,
    )
    if resp.status_code >= 400:
        raise RuntimeError(
            f"HTTP {resp.status_code} on GET {CERNER_FHIR_BASE}/Binary/$autogen-ccd-if: {resp.text[:600]}"
        )
    return {
        "patientId": pid,
        "documentReference": doc_ref,
        "contentType": resp.headers.get("content-type", "application/xml"),
        "ccdXml": resp.text,
    }


async def _cerner_create_clinical_document(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = str(args["patient_id"]).removeprefix("Patient/")
    raw_b64 = args.get("content_base64")
    raw_text = args.get("content_text")
    if raw_b64 is not None:
        encoded = str(raw_b64)
    elif raw_text is not None:
        encoded = base64.b64encode(str(raw_text).encode("utf-8")).decode("ascii")
    else:
        raise McpError(-32602, "Provide either 'content_text' or 'content_base64'.")

    enc_id = args.get("encounter_id")
    if not enc_id:
        enc_bundle = await c.api_json(
            "GET",
            f"{CERNER_FHIR_BASE}/Encounter",
            params={"patient": pid, "_count": 1},
            headers={"Accept": FHIR_JSON},
            use_bearer=True,
        )
        enc_entries = enc_bundle.get("entry") or []
        if not enc_entries:
            raise RuntimeError(f"No matching Encounter found for Patient/{pid}.")
        enc_id = enc_entries[0]["resource"]["id"]
    enc_ref = f"Encounter/{str(enc_id).removeprefix('Encounter/')}"

    now_iso = isoformat_z(c.ctx.clock.now())
    period_end = str(args.get("period_end") or now_iso)
    period_start = str(args.get("period_start") or period_end)

    loinc_code = str(args.get("loinc_code") or "34133-9")
    loinc_display = str(args.get("loinc_display") or "Clinical document")
    content_type = str(args.get("content_type") or "text/plain;charset=utf-8")
    doc_status = str(args.get("doc_status") or "final")

    attachment: dict[str, Any] = {
        "contentType": content_type,
        "data": encoded,
    }
    if args.get("title"):
        attachment["title"] = str(args["title"])

    doc_body: dict[str, Any] = {
        "resourceType": "DocumentReference",
        "status": "current",
        "docStatus": doc_status,
        "type": {
            "coding": [
                {
                    "system": "http://loinc.org",
                    "code": loinc_code,
                    "display": loinc_display,
                }
            ]
        },
        "subject": {"reference": f"Patient/{pid}"},
        "context": {
            "encounter": [{"reference": enc_ref}],
            "period": {"start": period_start, "end": period_end},
        },
        "content": [{"attachment": attachment}],
    }

    resp = await c.request(
        "POST",
        f"{CERNER_FHIR_BASE}/DocumentReference",
        json_body=doc_body,
        headers={"Content-Type": FHIR_JSON, "Accept": FHIR_JSON},
        use_bearer=True,
    )
    if resp.status_code >= 400:
        raise RuntimeError(
            f"HTTP {resp.status_code} on POST {CERNER_FHIR_BASE}/DocumentReference: {resp.text[:600]}"
        )
    location = resp.headers.get("location", "")
    doc_id = location.rstrip("/").rsplit("/", 1)[-1] if location else ""
    return {
        "status": resp.status_code,
        "id": doc_id,
        "location": location,
        "etag": resp.headers.get("etag"),
        "requestId": resp.headers.get("x-request-id"),
    }


async def _cerner_resource_capability(c: McpCallContext) -> str:
    data = await _cerner_capability_statement(c, {})
    return json.dumps(data, indent=2)


async def _cerner_resource_smart(c: McpCallContext) -> str:
    data = await c.api_json(
        "GET",
        f"{CERNER_FHIR_BASE}/.well-known/smart-configuration",
        headers={"Accept": "application/json"},
        use_bearer=False,
    )
    return json.dumps(data, indent=2)


def _cerner_prompt_ccd_exchange(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    pid = args.get("patient_id", "")
    return _user_message(
        f"Execute a Millennium CCD summary and clinical document exchange workflow for Patient `{pid}`:\n"
        f"1. Call `get_ccd_summary` with `patient_id='{pid}'` to retrieve the auto-generated Continuity of Care Document XML.\n"
        f"2. Call `search_document_references` with `patient='{pid}'` to list existing progress notes and imported documents.\n"
        "3. Use `create_clinical_document` with a LOINC type (e.g. `34133-9` or `11506-3`) to archive an external summary or note."
    )


def _cerner_prompt_clinical_review(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("mrn", "p001")
    return _user_message(
        f"Review Oracle Health Millennium chart data for MRN `{mrn}`:\n"
        f"1. Call `search_patients` with `identifier='{mrn}'`.\n"
        "2. Call `search_observations` and `search_document_references` using the returned Patient FHIR ID.\n"
        "3. Summarize vital signs, lab results, and clinical notes."
    )


CERNER_SPEC = McpServerSpec(
    provider="cerner",
    server_name="emulators-cerner",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Oracle Health Millennium (Cerner) does not publish an official public MCP server; "
        "this custom server exposes FHIR R4 chart search, $docref/$autogen-ccd-if CCD generation, "
        "and system-authorized DocumentReference creation tools."
    ),
    instructions=(
        f"Oracle Health Millennium (Cerner) FHIR R4 MCP server (sandbox tenant {CERNER_TENANT}). "
        "Search patients by MRN (`identifier`) or name first, then query observations, notes, CCD summaries, "
        "or create clinical DocumentReference records."
    ),
    tools=[
        McpTool(
            name="fhir_capability_statement",
            description="Retrieve Oracle Health Millennium's FHIR R4 CapabilityStatement (/metadata).",
            input_schema={"type": "object", "properties": {}},
            handler=_cerner_capability_statement,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_patients",
            description="Search Cerner Millennium FHIR R4 Patient resources by MRN, name, birthdate, or _id.",
            input_schema={
                "type": "object",
                "properties": {
                    "identifier": {"type": "string", "description": "Patient MRN (e.g. p001)."},
                    "name": {"type": "string"},
                    "family": {"type": "string"},
                    "given": {"type": "string"},
                    "birthdate": {"type": "string"},
                    "gender": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "page_context": {
                        "type": "string",
                        "description": "Opaque Millennium -pageContext token.",
                    },
                },
            },
            handler=_cerner_search_patients,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="get_patient",
            description="Read a single Cerner Millennium FHIR R4 Patient resource by its FHIR ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient_id": {"type": "string", "description": "FHIR Patient UUID."},
                },
                "required": ["patient_id"],
            },
            handler=_cerner_get_patient,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_observations",
            description="Search Cerner Millennium FHIR R4 Observation resources for a patient.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {"type": "string"},
                    "subject": {"type": "string"},
                    "category": {"type": "string", "description": "e.g. vital-signs, laboratory."},
                    "code": {"type": "string"},
                    "date": {"type": "string"},
                    "status": {"type": "string"},
                    "encounter": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "page_context": {"type": "string"},
                },
            },
            handler=_cerner_search_observations,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="search_document_references",
            description="Search Cerner Millennium clinical notes and imported DocumentReference resources.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient": {"type": "string"},
                    "subject": {"type": "string"},
                    "type": {"type": "string", "description": "LOINC code (e.g. 11506-3, 34133-9)."},
                    "category": {"type": "string"},
                    "status": {"type": "string"},
                    "date": {"type": "string"},
                    "encounter": {"type": "string"},
                    "contenttype": {"type": "string"},
                    "_id": {"type": "string"},
                    "_count": {"type": "integer", "minimum": 1},
                    "_summary": {"type": "string", "enum": ["count"]},
                    "page_context": {"type": "string"},
                },
            },
            handler=_cerner_search_document_references,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="get_ccd_summary",
            description="Generate a patient's Continuity of Care Document (CCD) via DocumentReference/$docref and Binary/$autogen-ccd-if.",
            input_schema={
                "type": "object",
                "properties": {
                    "patient_id": {"type": "string", "description": "FHIR Patient UUID."},
                    "type": {
                        "type": "string",
                        "description": "LOINC document type token (default http://loinc.org|34133-9).",
                    },
                    "format": {
                        "type": "string",
                        "enum": ["xml", "fhir_binary", "docref_only"],
                        "description": "Return decoded CCD XML (default), FHIR Binary JSON, or $docref Bundle only.",
                    },
                },
                "required": ["patient_id"],
            },
            handler=_cerner_get_ccd_summary,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="create_clinical_document",
            description="Import/create a clinical DocumentReference in Cerner Millennium (system authorization required).",
            input_schema={
                "type": "object",
                "properties": {
                    "patient_id": {"type": "string", "description": "FHIR Patient UUID."},
                    "encounter_id": {
                        "type": "string",
                        "description": "Matching FHIR Encounter UUID (auto-resolved for patient if omitted).",
                    },
                    "loinc_code": {"type": "string", "description": "LOINC document code (default 34133-9)."},
                    "loinc_display": {"type": "string"},
                    "content_type": {
                        "type": "string",
                        "enum": [
                            "text/plain;charset=utf-8",
                            "application/xml;charset=utf-8",
                            "application/pdf",
                            "text/html;charset=utf-8",
                            "application/xhtml+xml;charset=utf-8",
                            "text/richtext;charset=utf-8",
                            "text/rtf;charset=utf-8",
                        ],
                        "description": "Attachment MIME type (default text/plain;charset=utf-8).",
                    },
                    "content_text": {
                        "type": "string",
                        "description": "UTF-8 clinical document text/XML (base64-encoded automatically).",
                    },
                    "content_base64": {
                        "type": "string",
                        "description": "Pre-encoded Base64 attachment payload (alternative to content_text).",
                    },
                    "title": {"type": "string"},
                    "doc_status": {"type": "string", "enum": ["final", "amended"]},
                    "period_start": {"type": "string", "description": "Timezone-aware ISO-8601 timestamp."},
                    "period_end": {"type": "string", "description": "Timezone-aware ISO-8601 timestamp."},
                },
                "required": ["patient_id"],
            },
            handler=_cerner_create_clinical_document,
            annotations=_MUTATING,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://cerner/capability-statement",
            name="Cerner FHIR R4 CapabilityStatement",
            description="Supported FHIR R4 resources, DocumentReference create capability, and OAuth endpoints.",
            mime_type="application/json",
            reader=_cerner_resource_capability,
        ),
        McpResource(
            uri="emulators://cerner/smart-configuration",
            name="Cerner SMART on FHIR configuration",
            description="Oracle Health SMART discovery document (/.well-known/smart-configuration).",
            mime_type="application/json",
            reader=_cerner_resource_smart,
        ),
    ],
    prompts=[
        McpPrompt(
            name="ccd_exchange_workflow",
            description="Retrieve a patient's CCD XML summary and import clinical documents into Millennium.",
            arguments=[
                McpPromptArgument(
                    name="patient_id",
                    description="FHIR Patient UUID.",
                    required=True,
                )
            ],
            renderer=_cerner_prompt_ccd_exchange,
        ),
        McpPrompt(
            name="patient_clinical_review",
            description="Review demographics, observations, and clinical notes in Oracle Health Millennium.",
            arguments=[
                McpPromptArgument(
                    name="mrn",
                    description="Patient MRN (e.g. p001).",
                    required=True,
                )
            ],
            renderer=_cerner_prompt_clinical_review,
        ),
    ],
)


# =============================================================================
# 5. Google Cloud Healthcare HL7v2 API
# =============================================================================


def _hc_store(c: McpCallContext) -> str:
    return str(c.ctx.setting("STORE") or DEFAULT_HEALTHCARE_STORE)


def _hc_messages_base(c: McpCallContext) -> str:
    return f"/v1/{_hc_store(c)}/messages"


def _hc_normalize_message_id(raw_id: str) -> str:
    text = str(raw_id).strip()
    if "/messages/" in text:
        return text.rsplit("/messages/", 1)[-1]
    return text


def _hc_encode_payload(args: dict[str, Any]) -> dict[str, Any]:
    raw_b64 = args.get("data_base64")
    raw_hl7 = args.get("raw_hl7")
    if raw_b64 is not None:
        encoded = str(raw_b64)
    elif raw_hl7 is not None:
        encoded = base64.b64encode(str(raw_hl7).encode("utf-8")).decode("ascii")
    else:
        raise McpError(-32602, "Provide either 'raw_hl7' or 'data_base64'.")
    msg: dict[str, Any] = {"data": encoded}
    if args.get("labels") is not None:
        msg["labels"] = args["labels"]
    return {"message": msg}


async def _hc_list_messages(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        _hc_messages_base(c),
        params=_clean_params(
            {
                "view": args.get("view"),
                "filter": args.get("filter"),
                "orderBy": args.get("orderBy"),
                "pageSize": args.get("pageSize"),
                "pageToken": args.get("pageToken"),
            }
        ),
        use_bearer=True,
    )


async def _hc_get_message(c: McpCallContext, args: dict[str, Any]) -> Any:
    mid = _quote_seg(_hc_normalize_message_id(args["message_id"]))
    return await c.api_json(
        "GET",
        f"{_hc_messages_base(c)}/{mid}",
        params=_clean_params({"view": args.get("view")}),
        use_bearer=True,
    )


async def _hc_ingest_message(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _hc_encode_payload(args)
    data = await c.api_json(
        "POST",
        f"{_hc_messages_base(c)}:ingest",
        json_body=body,
        use_bearer=True,
    )
    if isinstance(data, dict) and isinstance(data.get("hl7Ack"), str):
        try:
            decoded_ack = base64.b64decode(data["hl7Ack"]).decode("utf-8", errors="replace")
            return {**data, "hl7AckDecoded": decoded_ack}
        except ValueError:
            pass
    return data


async def _hc_create_message(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = _hc_encode_payload(args)
    return await c.api_json(
        "POST",
        _hc_messages_base(c),
        json_body=body,
        use_bearer=True,
    )


async def _hc_delete_message(c: McpCallContext, args: dict[str, Any]) -> Any:
    mid = _hc_normalize_message_id(args["message_id"])
    await c.api_json(
        "DELETE",
        f"{_hc_messages_base(c)}/{_quote_seg(mid)}",
        use_bearer=True,
    )
    return {"deleted": True, "messageId": mid}


async def _hc_resource_store_summary(c: McpCallContext) -> str:
    store = _hc_store(c)
    listing = await c.api_json(
        "GET",
        f"/v1/{store}/messages",
        params={"view": "PARSED_ONLY", "orderBy": "send_time desc", "pageSize": 10},
        use_bearer=True,
    )
    msgs = listing.get("hl7V2Messages", []) if isinstance(listing, dict) else []
    return json.dumps(
        {
            "store": store,
            "sampleCount": len(msgs),
            "hasMore": bool(listing.get("nextPageToken")) if isinstance(listing, dict) else False,
            "recentMessages": msgs,
        },
        indent=2,
    )


def _hc_prompt_admission_lookup(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("patient_mrn", "p018")
    return _user_message(
        f"Find HL7v2 ADT admission messages for patient MRN `{mrn}` in Google Cloud Healthcare:\n"
        f'1. Call `list_hl7_messages` with `filter=\'message_type = "ADT" AND PatientId("{mrn}", "MRN")\'` '
        "and `view='PARSED_ONLY'`.\n"
        "2. Inspect the PID, EVN, and PV1 segments for admission time, sending facility, and demographics.\n"
        "3. Retrieve the full raw message with `get_hl7_message` if needed."
    )


def _hc_prompt_ingestion(_c: McpCallContext, args: dict[str, str]) -> list[dict[str, Any]]:
    mrn = args.get("patient_mrn", "p018")
    msg_type = args.get("message_type", "ADT^A01")
    return _user_message(
        f"Ingest a synthetic HL7v2 `{msg_type}` message for patient MRN `{mrn}`:\n"
        "1. Format valid MSH and PID segments using standard `|^~\\&` delimiters and `\\r` terminators.\n"
        "2. Call `ingest_hl7_message` with `raw_hl7` and optional lowercase `labels`.\n"
        "3. Verify that `hl7AckDecoded` contains `MSA|AA|` and confirm storage via `get_hl7_message`."
    )


HEALTHCARE_SPEC = McpServerSpec(
    provider="healthcare",
    server_name="emulators-healthcare",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Google Cloud Healthcare HL7v2 API does not publish an official public MCP server; "
        "this custom server exposes HL7v2 message listing, retrieval, ingestion with AA/AR ACKs, "
        "creation, and deletion."
    ),
    instructions=(
        "Google Cloud Healthcare HL7v2 MCP server. Supports filter expressions such as "
        '`message_type = "ADT" AND PatientId("p018", "MRN")`, and accepts either raw HL7v2 '
        "text (`raw_hl7`) or pre-encoded Base64 (`data_base64`) on ingest/create."
    ),
    tools=[
        McpTool(
            name="list_hl7_messages",
            description="List HL7v2 messages in the configured Google Cloud Healthcare HL7v2 store.",
            input_schema={
                "type": "object",
                "properties": {
                    "view": {
                        "type": "string",
                        "enum": ["BASIC", "FULL", "RAW_ONLY", "PARSED_ONLY", "SCHEMATIZED_ONLY"],
                    },
                    "filter": {
                        "type": "string",
                        "description": 'Filter expression, e.g. message_type = "ADT" AND PatientId("p018", "MRN").',
                    },
                    "orderBy": {
                        "type": "string",
                        "enum": ["send_time", "send_time asc", "send_time desc"],
                    },
                    "pageSize": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "pageToken": {"type": "string"},
                },
            },
            handler=_hc_list_messages,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="get_hl7_message",
            description="Retrieve one HL7v2 message by message ID or full resource name.",
            input_schema={
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "description": "Message ID or full projects/.../messages/<id> resource name.",
                    },
                    "view": {
                        "type": "string",
                        "enum": ["BASIC", "FULL", "RAW_ONLY", "PARSED_ONLY", "SCHEMATIZED_ONLY"],
                    },
                },
                "required": ["message_id"],
            },
            handler=_hc_get_message,
            annotations=_READ_ONLY,
        ),
        McpTool(
            name="ingest_hl7_message",
            description="Ingest an HL7v2 message via messages:ingest and return the stored message plus HL7 ACK (AA or AR).",
            input_schema={
                "type": "object",
                "properties": {
                    "raw_hl7": {
                        "type": "string",
                        "description": "Raw HL7v2 message string (auto-encoded to Base64).",
                    },
                    "data_base64": {
                        "type": "string",
                        "description": "Pre-encoded Base64 HL7v2 bytes (alternative to raw_hl7).",
                    },
                    "labels": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": "Optional lowercase labels map (e.g. {'priority': 'high'}).",
                    },
                },
            },
            handler=_hc_ingest_message,
            annotations=_MUTATING,
        ),
        McpTool(
            name="create_hl7_message",
            description="Create/store an HL7v2 message via POST /messages (returns 400 on malformed HL7).",
            input_schema={
                "type": "object",
                "properties": {
                    "raw_hl7": {
                        "type": "string",
                        "description": "Raw HL7v2 message string (auto-encoded to Base64).",
                    },
                    "data_base64": {
                        "type": "string",
                        "description": "Pre-encoded Base64 HL7v2 bytes (alternative to raw_hl7).",
                    },
                    "labels": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                },
            },
            handler=_hc_create_message,
            annotations=_MUTATING,
        ),
        McpTool(
            name="delete_hl7_message",
            description="Delete an HL7v2 message from the store by message ID or full resource name.",
            input_schema={
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "description": "Message ID or full projects/.../messages/<id> resource name.",
                    },
                },
                "required": ["message_id"],
            },
            handler=_hc_delete_message,
            annotations=_DESTRUCTIVE,
        ),
    ],
    resources=[
        McpResource(
            uri="emulators://healthcare/store-summary",
            name="HL7v2 store summary",
            description="Configured HL7v2 store name and sample of recent parsed messages.",
            mime_type="application/json",
            reader=_hc_resource_store_summary,
        ),
    ],
    prompts=[
        McpPrompt(
            name="hl7_admission_lookup",
            description="Look up HL7v2 ADT admission records for a patient MRN.",
            arguments=[
                McpPromptArgument(
                    name="patient_mrn",
                    description="Patient MRN (e.g. p018).",
                    required=True,
                )
            ],
            renderer=_hc_prompt_admission_lookup,
        ),
        McpPrompt(
            name="hl7_message_ingestion",
            description="Guide formatting, ingesting, and validating ACK codes for an HL7v2 message.",
            arguments=[
                McpPromptArgument(
                    name="patient_mrn",
                    description="Patient MRN (e.g. p018).",
                    required=True,
                ),
                McpPromptArgument(
                    name="message_type",
                    description="HL7v2 message type (default ADT^A01).",
                    required=False,
                ),
            ],
            renderer=_hc_prompt_ingestion,
        ),
    ],
)


SPECS: dict[str, McpServerSpec] = {
    "lis": LIS_SPEC,
    "benchling": BENCHLING_SPEC,
    "epic": EPIC_SPEC,
    "cerner": CERNER_SPEC,
    "healthcare": HEALTHCARE_SPEC,
}
