"""Exercise both EMRs with the SMART Health IT Python R4 client."""

from __future__ import annotations

from typing import Any

import pytest
import requests


@pytest.mark.sdk
@pytest.mark.parametrize(
    ("host", "path"),
    [
        ("https://fhir.epic.com", "/interconnect-fhir-oauth/api/FHIR/R4"),
        ("https://fhir-ehr.cerner.com", "/r4/ec2458f2-1e24-41c8-b71b-0e701af7583d"),
    ],
)
def test_smart_chart(emulator_intercept: Any, host: str, path: str) -> None:
    pytest.importorskip("fhirclient")
    from fhirclient.models.allergyintolerance import AllergyIntolerance
    from fhirclient.models.condition import Condition
    from fhirclient.models.diagnosticreport import DiagnosticReport
    from fhirclient.models.documentreference import DocumentReference
    from fhirclient.models.encounter import Encounter
    from fhirclient.models.observation import Observation
    from fhirclient.models.patient import Patient
    from fhirclient.server import FHIRServer

    token = requests.post(host + "/_emulator/tokens", json={"user": "p018"}, timeout=10).json()[
        "access_token"
    ]
    server = FHIRServer(None, base_uri=host + path)
    with server.session as session:
        session.headers.update(Authorization=f"Bearer {token}")
        assert server.capabilityStatement.fhirVersion == "4.0.1"
        (patient,) = Patient.where(struct={"identifier": "p018"}).perform_resources(server)
        assert patient.name[0].family == "Chen"
        query = {"patient": patient.id}
        (allergy,) = AllergyIntolerance.where(struct=query).perform_resources(server)
        assert allergy.patient.reference == "Patient/" + patient.id
        assert (
            Condition.where(struct={**query, "category": "problem-list-item"}).perform_resources(server) == []
        )
        (encounter,) = Encounter.where(struct=query).perform_resources(server)
        (report,) = DiagnosticReport.where(struct=query).perform_resources(server)
        assert report.encounter.reference == "Encounter/" + encounter.id
        obs = Observation.read(report.result[0].reference.split("/")[-1], server)
        assert obs.subject.reference == "Patient/" + patient.id
        documents = DocumentReference.where(struct=query).perform_resources(server)
        assert documents[0].content[0].attachment.size > 0
