"""End-to-end tests for Clinical & Healthcare native MCP servers (lis, benchling, epic, cerner, healthcare)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from emulators.mcp.protocol import PROTOCOL_VERSION
from emulators.mcp.registry import discover_mcp_specs

PROVIDER_HOSTS: dict[str, str] = {
    "lis": "https://api.lis.halcyonadvisory.example",
    "benchling": "https://api.benchling.com",
    "epic": "https://fhir.epic.com",
    "cerner": "https://fhir-ehr.cerner.com",
    "healthcare": "https://healthcare.googleapis.com",
}

EXPECTED_TOOLS: dict[str, set[str]] = {
    "lis": {
        "list_panels",
        "list_patients",
        "list_orders",
        "create_order",
        "receive_specimen",
        "enter_results",
        "verify_order_results",
        "list_critical_alerts",
        "acknowledge_critical_alert",
        "run_qc",
        "get_hl7_oru",
        "ingest_hl7",
    },
    "benchling": {
        "list_projects",
        "list_custom_entities",
        "create_custom_entity",
        "list_dna_sequences",
        "create_dna_sequence",
        "list_boxes",
        "list_containers",
        "transfer_container",
        "list_assay_results",
        "create_assay_result",
        "list_workflow_tasks",
    },
    "epic": {
        "fhir_capability_statement",
        "search_patients",
        "get_patient",
        "search_observations",
        "search_encounters",
        "search_conditions",
        "search_diagnostic_reports",
        "search_document_references",
    },
    "cerner": {
        "fhir_capability_statement",
        "search_patients",
        "get_patient",
        "search_observations",
        "search_document_references",
        "get_ccd_summary",
        "create_clinical_document",
    },
    "healthcare": {
        "list_hl7_messages",
        "get_hl7_message",
        "ingest_hl7_message",
        "create_hl7_message",
        "delete_hl7_message",
    },
}


async def _rpc(
    client: httpx.AsyncClient,
    host: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
    user: str | None = None,
) -> dict[str, Any]:
    headers = {"x-emulator-user": user} if user else {}
    resp = await client.post(
        f"{host}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, f"Unexpected HTTP {resp.status_code}: {resp.text}"
    return resp.json()


async def _call_tool(
    client: httpx.AsyncClient,
    host: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    expect_error: bool = False,
    user: str | None = None,
) -> Any:
    reply = await _rpc(
        client,
        host,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        user=user,
    )
    assert "result" in reply, f"Expected JSON-RPC result for {name}, got: {reply}"
    res = reply["result"]
    if expect_error:
        assert res["isError"] is True, f"Expected isError=True for {name}, got: {res}"
        return res["content"][0]["text"]
    assert res["isError"] is False, f"Tool {name} returned error: {res}"
    text = res["content"][0]["text"]
    return json.loads(text)


async def _read_resource(
    client: httpx.AsyncClient,
    host: str,
    uri: str,
    *,
    user: str | None = None,
) -> Any:
    reply = await _rpc(client, host, "resources/read", {"uri": uri}, user=user)
    assert "result" in reply, f"Expected JSON-RPC result for resource {uri}, got: {reply}"
    contents = reply["result"]["contents"]
    assert len(contents) == 1
    assert contents[0]["uri"] == uri
    return json.loads(contents[0]["text"])


def test_registry_discovers_all_clinical_ops_specs() -> None:
    specs = discover_mcp_specs()
    for provider, expected_tools in EXPECTED_TOOLS.items():
        assert provider in specs
        spec = specs[provider]
        assert spec.matches_official is False
        assert spec.official_status == "custom-full"
        assert spec.official_reference is None
        assert spec.official_notes
        assert {t.name for t in spec.tools} == expected_tools


@pytest.mark.parametrize("provider", list(PROVIDER_HOSTS.keys()))
async def test_initialize_metadata_and_discovery(make_client: Any, provider: str) -> None:
    host = PROVIDER_HOSTS[provider]
    async with make_client(provider) as client:
        info_resp = await client.get(f"{host}/_emulator/mcp")
        assert info_resp.status_code == 200
        info = info_resp.json()
        assert info["available"] is True
        assert info["provider"] == provider
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert info["officialReference"] is None
        assert info["officialNotes"]
        assert set(info["tools"]) == EXPECTED_TOOLS[provider]

        init = await _rpc(client, host, "initialize")
        result = init["result"]
        assert result["protocolVersion"] == PROTOCOL_VERSION
        server_info = result["serverInfo"]
        assert server_info["provider"] == provider
        assert server_info["matchesOfficial"] is False
        assert server_info["officialStatus"] == "custom-full"
        assert server_info["officialReference"] is None

        tools_reply = await _rpc(client, host, "tools/list")
        tool_names = {t["name"] for t in tools_reply["result"]["tools"]}
        assert tool_names == EXPECTED_TOOLS[provider]

        compat = await _read_resource(client, host, f"emulators://{provider}/mcp-compatibility")
        assert compat["provider"] == provider
        assert compat["matchesOfficial"] is False
        assert compat["officialStatus"] == "custom-full"

        unknown = await _rpc(client, host, "tools/call", {"name": "nonexistent_tool", "arguments": {}})
        assert unknown["error"]["code"] == -32602


async def test_lis_mcp_end_to_end(make_client: Any) -> None:
    host = PROVIDER_HOSTS["lis"]
    async with make_client("lis") as client:
        # Resources & Prompts
        res_list = await _rpc(client, host, "resources/list")
        uris = {r["uri"] for r in res_list["result"]["resources"]}
        assert "emulators://lis/compendium" in uris
        assert "emulators://lis/critical-alerts/open" in uris
        assert "emulators://lis/instruments" in uris

        compendium = await _read_resource(client, host, "emulators://lis/compendium")
        assert compendium["total"] == 9
        instruments = await _read_resource(client, host, "emulators://lis/instruments")
        assert len(instruments["data"]) == 3

        prompts_list = await _rpc(client, host, "prompts/list")
        prompt_names = {p["name"] for p in prompts_list["result"]["prompts"]}
        assert {"critical_value_triage", "accession_and_verify_order"} <= prompt_names

        prompt = await _rpc(
            client,
            host,
            "prompts/get",
            {"name": "critical_value_triage", "arguments": {"patient_mrn": "p018"}},
        )
        assert "p018" in prompt["result"]["messages"][0]["content"]["text"]

        # Read tools
        panels = await _call_tool(client, host, "list_panels", {"department": "Chemistry"})
        assert panels["total"] >= 1
        assert any(p["id"] == "CMP" for p in panels["data"])

        patients = await _call_tool(client, host, "list_patients", {"q": "p018"})
        assert patients["total"] == 1
        assert patients["data"][0]["mrn"] == "p018"

        orders = await _call_tool(client, host, "list_orders", {"patient_mrn": "p018"})
        assert orders["total"] >= 2

        # End-to-end order -> specimen receive -> panic result -> verify -> alert ack -> ORU
        created = await _call_tool(
            client,
            host,
            "create_order",
            {
                "patient_mrn": "p018",
                "panels": ["CMP"],
                "priority": "stat",
                "clinical_notes": "MCP stat electrolyte check",
            },
        )
        order_id = created["id"]
        specimen_id = created["specimen"]["id"]
        assert created["status"] == "ordered"

        received = await _call_tool(
            client,
            host,
            "receive_specimen",
            {"specimen_id": specimen_id, "condition": "acceptable", "notes": "Received via MCP"},
        )
        assert received["status"] == "received"
        assert received["storage_location"] is not None

        entered = await _call_tool(
            client,
            host,
            "enter_results",
            {
                "order_id": order_id,
                "instrument_id": "inst-roche-c503",
                "results": [
                    {"test_code": "2823-3", "value": 6.8},  # Panic high Potassium -> HH + critical alert
                    {"test_code": "2951-2", "value": 140.0},
                ],
            },
        )
        assert entered["status"] == "preliminary"
        assert len(entered["critical_alerts"]) == 1
        alert_id = entered["critical_alerts"][0]["id"]
        assert entered["critical_alerts"][0]["abnormal_flag"] == "HH"

        verified = await _call_tool(
            client,
            host,
            "verify_order_results",
            {"order_id": order_id, "verified_by": "p035", "comments": "Verified via MCP"},
        )
        assert verified["order"]["status"] == "final"

        open_alerts = await _call_tool(
            client, host, "list_critical_alerts", {"status": "open", "patient_mrn": "p018"}
        )
        assert any(a["id"] == alert_id for a in open_alerts["data"])

        acked = await _call_tool(
            client,
            host,
            "acknowledge_critical_alert",
            {"alert_id": alert_id, "read_back_by": "Dr. Arjun Mehta", "notes": "Notified attending"},
        )
        assert acked["status"] == "acknowledged"
        assert acked["read_back_by"] == "Dr. Arjun Mehta"

        qc = await _call_tool(
            client,
            host,
            "run_qc",
            {
                "instrument_id": "inst-roche-c503",
                "test_code": "2823-3",
                "measured_value": 4.02,
                "level": "L1",
            },
        )
        assert qc["qc_status"] == "pass"

        oru = await _call_tool(client, host, "get_hl7_oru", {"order_id": order_id})
        assert "ORU^R01" in oru["hl7"]
        assert "2823-3" in oru["hl7"]

        orm_msg = (
            "MSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016123000||ORM^O01|MCP-ORM-1|P|2.5.1\r"
            "PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
            "ORC|NW|PLC-MCP-1||||||||||p035\r"
            "OBR|1|PLC-MCP-1||58410-2^CBC^LN|R\r"
        )
        ingested = await _call_tool(client, host, "ingest_hl7", {"message": orm_msg})
        assert ingested["ack_code"] == "AA"
        assert ingested["order_id"]

        # Delegated user RBAC through x-emulator-user header
        delegated_patients = await _call_tool(client, host, "list_patients", {}, user="p018")
        assert delegated_patients["total"] == 1
        assert delegated_patients["data"][0]["mrn"] == "p018"


async def test_benchling_mcp_end_to_end(make_client: Any) -> None:
    host = PROVIDER_HOSTS["benchling"]
    async with make_client("benchling") as client:
        # Resources & Prompts
        res_list = await _rpc(client, host, "resources/list")
        uris = {r["uri"] for r in res_list["result"]["resources"]}
        assert {
            "emulators://benchling/projects",
            "emulators://benchling/folders",
            "emulators://benchling/schemas",
        } <= uris

        folders_data = await _read_resource(client, host, "emulators://benchling/folders")
        assert len(folders_data["folders"]) >= 1
        folder_id = folders_data["folders"][0]["id"]

        schemas_data = await _read_resource(client, host, "emulators://benchling/schemas")
        assert len(schemas_data["assayResultSchemas"]) >= 1
        assay_schema_id = schemas_data["assayResultSchemas"][0]["id"]

        prompt = await _rpc(
            client,
            host,
            "prompts/get",
            {"name": "sample_tracking_audit", "arguments": {"patient_mrn": "p018"}},
        )
        assert "p018" in prompt["result"]["messages"][0]["content"]["text"]

        # Projects & Custom Entities
        projects = await _call_tool(client, host, "list_projects")
        assert len(projects["projects"]) == 5

        entities = await _call_tool(client, host, "list_custom_entities", {"pageSize": 10})
        assert len(entities["customEntities"]) >= 1

        new_entity = await _call_tool(
            client,
            host,
            "create_custom_entity",
            {
                "name": "MCP Specimen Sample 01",
                "folderId": folder_id,
                "fields": {"patient_mrn": "p018", "accession_number": "ACC-MCP-001"},
            },
        )
        assert new_entity["id"].startswith("bfi_")
        assert new_entity["folderId"] == folder_id

        # DNA Sequences
        seqs = await _call_tool(client, host, "list_dna_sequences")
        assert len(seqs["dnaSequences"]) == 3

        new_seq = await _call_tool(
            client,
            host,
            "create_dna_sequence",
            {
                "name": "MCP QC Amplicon",
                "bases": "ATGCGCATGCGC",
                "isCircular": False,
                "folderId": folder_id,
            },
        )
        assert new_seq["id"].startswith("seq_")
        assert new_seq["length"] == 12
        assert new_seq["gcContent"] == 66.67

        # Boxes, Containers & Transfer
        boxes = await _call_tool(client, host, "list_boxes")
        assert len(boxes["boxes"]) >= 1

        containers = await _call_tool(client, host, "list_containers", {"pageSize": 20})
        usable = [
            c
            for c in containers["containers"]
            if c.get("volume") and c["volume"]["value"] >= 1.0 and not c.get("expired")
        ]
        assert len(usable) >= 2
        src_con, dst_con = usable[0], usable[1]
        src_before = src_con["volume"]["value"]
        dst_before = dst_con["volume"]["value"]

        xfer = await _call_tool(
            client,
            host,
            "transfer_container",
            {
                "sourceContainerId": src_con["id"],
                "destinationContainerId": dst_con["id"],
                "transferVolume": {"value": 0.5, "units": "mL"},
            },
        )
        assert len(xfer["transfers"]) == 1
        assert xfer["sourceContainer"]["volume"]["value"] < src_before
        assert xfer["destinationContainer"]["volume"]["value"] > dst_before

        # Assay Results & Workflow Tasks
        results = await _call_tool(client, host, "list_assay_results", {"pageSize": 10})
        assert len(results["assayResults"]) >= 1

        new_result = await _call_tool(
            client,
            host,
            "create_assay_result",
            {
                "schemaId": assay_schema_id,
                "entityId": new_entity["id"],
                "fields": {"analyte_code": "6690-2", "value": 7.1, "unit": "10^3/uL", "flag": "N"},
            },
        )
        assert new_result["id"].startswith("asr_")
        assert new_result["entityId"] == new_entity["id"]

        tasks = await _call_tool(client, host, "list_workflow_tasks", {"pageSize": 10})
        assert len(tasks["workflowTasks"]) >= 1


async def test_epic_mcp_end_to_end(make_client: Any) -> None:
    host = PROVIDER_HOSTS["epic"]
    async with make_client("epic") as client:
        # Resources & Prompts
        cap_res = await _read_resource(client, host, "emulators://epic/capability-statement")
        assert cap_res["resourceType"] == "CapabilityStatement"
        smart_res = await _read_resource(client, host, "emulators://epic/smart-configuration")
        assert "token_endpoint" in smart_res

        prompt = await _rpc(
            client,
            host,
            "prompts/get",
            {"name": "patient_chart_summary", "arguments": {"mrn": "p001"}},
        )
        assert "p001" in prompt["result"]["messages"][0]["content"]["text"]

        # Tools
        cap = await _call_tool(client, host, "fhir_capability_statement")
        assert cap["resourceType"] == "CapabilityStatement"
        assert cap["fhirVersion"] == "4.0.1"

        patients = await _call_tool(client, host, "search_patients", {"identifier": "p001"})
        assert patients["resourceType"] == "Bundle"
        assert patients["total"] == 1
        pid = patients["entry"][0]["resource"]["id"]

        patient = await _call_tool(client, host, "get_patient", {"patient_id": pid})
        assert patient["resourceType"] == "Patient"
        assert patient["id"] == pid

        obs = await _call_tool(
            client, host, "search_observations", {"patient": pid, "category": "vital-signs"}
        )
        assert obs["resourceType"] == "Bundle"
        assert obs["total"] >= 2

        encounters = await _call_tool(client, host, "search_encounters", {"patient": pid})
        assert encounters["resourceType"] == "Bundle"
        assert encounters["total"] >= 1

        conditions = await _call_tool(
            client,
            host,
            "search_conditions",
            {"patient": pid, "clinical_status": "active", "category": "problem-list-item"},
        )
        assert conditions["resourceType"] == "Bundle"
        assert conditions["total"] >= 1

        reports = await _call_tool(client, host, "search_diagnostic_reports", {"patient": pid})
        assert reports["resourceType"] == "Bundle"
        assert reports["total"] >= 1

        docs = await _call_tool(
            client, host, "search_document_references", {"patient": pid, "type": "34133-9"}
        )
        assert docs["resourceType"] == "Bundle"
        assert docs["total"] == 1


async def test_cerner_mcp_end_to_end(make_client: Any) -> None:
    host = PROVIDER_HOSTS["cerner"]
    async with make_client("cerner") as client:
        # Resources & Prompts
        cap_res = await _read_resource(client, host, "emulators://cerner/capability-statement")
        assert cap_res["resourceType"] == "CapabilityStatement"
        smart_res = await _read_resource(client, host, "emulators://cerner/smart-configuration")
        assert "authorization.cerner.com" in smart_res["token_endpoint"]

        prompt = await _rpc(
            client,
            host,
            "prompts/get",
            {"name": "patient_clinical_review", "arguments": {"mrn": "p001"}},
        )
        assert "p001" in prompt["result"]["messages"][0]["content"]["text"]

        # Read tools
        cap = await _call_tool(client, host, "fhir_capability_statement")
        assert cap["resourceType"] == "CapabilityStatement"
        assert cap["fhirVersion"] == "4.0.1"

        patients = await _call_tool(client, host, "search_patients", {"identifier": "p001"})
        assert patients["total"] == 1
        pid = patients["entry"][0]["resource"]["id"]

        patient = await _call_tool(client, host, "get_patient", {"patient_id": pid})
        assert patient["id"] == pid

        obs = await _call_tool(
            client, host, "search_observations", {"patient": pid, "category": "vital-signs"}
        )
        assert obs["total"] >= 2

        docs_before = await _call_tool(client, host, "search_document_references", {"patient": pid})
        assert docs_before["total"] == 1

        # CCD generation ($docref + $autogen-ccd-if)
        ccd_xml = await _call_tool(client, host, "get_ccd_summary", {"patient_id": pid})
        assert ccd_xml["patientId"] == pid
        assert "ClinicalDocument" in ccd_xml["ccdXml"]
        assert 'extension="p001"' in ccd_xml["ccdXml"]

        ccd_bin = await _call_tool(
            client, host, "get_ccd_summary", {"patient_id": pid, "format": "fhir_binary"}
        )
        assert ccd_bin["binary"]["resourceType"] == "Binary"
        assert ccd_bin["binary"]["data"]

        # Create clinical document (system write)
        created_doc = await _call_tool(
            client,
            host,
            "create_clinical_document",
            {
                "patient_id": pid,
                "loinc_code": "11506-3",
                "loinc_display": "Progress note",
                "content_type": "text/plain;charset=utf-8",
                "content_text": "Follow-up clinical note imported through MCP.",
                "title": "MCP Progress Note",
            },
        )
        assert created_doc["status"] == 201
        assert created_doc["id"]
        assert created_doc["etag"] == 'W/"1"'

        docs_after = await _call_tool(client, host, "search_document_references", {"patient": pid})
        assert docs_after["total"] == 2


async def test_healthcare_mcp_end_to_end(make_client: Any) -> None:
    host = PROVIDER_HOSTS["healthcare"]
    async with make_client("healthcare") as client:
        # Resources & Prompts
        summary = await _read_resource(client, host, "emulators://healthcare/store-summary")
        assert summary["store"].endswith("/hl7V2Stores/main")
        assert summary["sampleCount"] == 10

        prompt = await _rpc(
            client,
            host,
            "prompts/get",
            {"name": "hl7_admission_lookup", "arguments": {"patient_mrn": "p018"}},
        )
        assert "p018" in prompt["result"]["messages"][0]["content"]["text"]

        # List & filter
        listed = await _call_tool(
            client,
            host,
            "list_hl7_messages",
            {"filter": 'message_type = "ADT" AND PatientId("p018", "MRN")', "view": "PARSED_ONLY"},
        )
        assert len(listed["hl7V2Messages"]) == 1
        msg_name = listed["hl7V2Messages"][0]["name"]

        # Get by full resource name
        fetched = await _call_tool(client, host, "get_hl7_message", {"message_id": msg_name, "view": "FULL"})
        assert fetched["name"] == msg_name
        assert fetched["data"]
        assert fetched["parsedData"]["segments"][0]["segmentId"] == "MSH"

        # Ingest valid HL7v2 message -> AA ACK
        valid_hl7 = (
            "MSH|^~\\&|LIS|TOR|EXCHANGE|HALCYON|20261016140000||ORU^R01|MCP-HC-1|T|2.5\r"
            "PID|1||p018^^^EMR^MRN||Chen^Maya\r"
        )
        ingested = await _call_tool(
            client,
            host,
            "ingest_hl7_message",
            {"raw_hl7": valid_hl7, "labels": {"priority": "high"}},
        )
        assert "MSA|AA|MCP-HC-1" in ingested["hl7AckDecoded"]
        assert ingested["message"]["labels"] == {"priority": "high"}

        # Ingest malformed HL7v2 -> AR ACK without storing
        rejected = await _call_tool(client, host, "ingest_hl7_message", {"raw_hl7": "PID|1"})
        assert "MSA|AR|" in rejected["hl7AckDecoded"]
        assert "message" not in rejected

        # Create & Delete message
        create_hl7 = (
            "MSH|^~\\&|EMR|NYC|EXCHANGE|HALCYON|20261016141500||ADT^A04|MCP-HC-2|T|2.5\r"
            "PID|1||p018^^^EMR^MRN||Chen^Maya\r"
        )
        created = await _call_tool(
            client,
            host,
            "create_hl7_message",
            {"raw_hl7": create_hl7, "labels": {"source": "mcp"}},
        )
        created_name = created["name"]
        assert created["messageType"] == "ADT"

        deleted = await _call_tool(client, host, "delete_hl7_message", {"message_id": created_name})
        assert deleted["deleted"] is True

        # Verify deleted message now returns tool error (404)
        err_text = await _call_tool(
            client, host, "get_hl7_message", {"message_id": created_name}, expect_error=True
        )
        assert "404" in err_text

        # Missing both raw_hl7 and data_base64 triggers JSON-RPC -32602
        invalid_args = await _rpc(client, host, "tools/call", {"name": "create_hl7_message", "arguments": {}})
        assert invalid_args["error"]["code"] == -32602
