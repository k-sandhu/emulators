"""Synthetic R4 records and a CDA summary of the same measurements."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from xml.etree.ElementTree import Element, SubElement, tostring

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext
from emulators.world.model import Person

LOINC = "http://loinc.org"
TERM = "http://terminology.hl7.org/CodeSystem/"
SNOMED = "http://snomed.info/sct"
RESOURCES = (
    "Patient",
    "Encounter",
    "Condition",
    "AllergyIntolerance",
    "Observation",
    "DiagnosticReport",
    "DocumentReference",
    "Binary",
)
FHIR_JSON = "application/fhir+json"
type Record = dict[str, Any]


def concept(system: str, code: str, display: str) -> Record:
    return {"coding": [{"system": system, "code": code, "display": display}], "text": display}


def patient_id(person: Person) -> str:
    return stable_guid("patient", person.id)


def cda(person: Person, at: datetime, org: str, observations: list[Record]) -> bytes:
    """A compact CCD fixture for testing XML exchange, including machine-readable quantities."""
    stamp = at.strftime("%Y%m%d%H%M%S+0000")
    doc = Element(
        "ClinicalDocument",
        xmlns="urn:hl7-org:v3",
        **{"xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance"},
    )
    SubElement(doc, "realmCode", code="US")
    SubElement(doc, "typeId", root="2.16.840.1.113883.1.3", extension="POCD_HD000040")
    for template in ("1", "2"):
        SubElement(doc, "templateId", root=f"2.16.840.1.113883.10.20.22.1.{template}", extension="2015-08-01")
    SubElement(doc, "id", root=stable_guid("ccd", person.id, stamp))
    loinc = "2.16.840.1.113883.6.1"
    SubElement(doc, "code", code="34133-9", codeSystem=loinc)
    SubElement(doc, "title").text = "Continuity of Care Document"
    SubElement(doc, "effectiveTime", value=stamp)
    SubElement(doc, "confidentialityCode", code="N", codeSystem="2.16.840.1.113883.5.25")
    SubElement(doc, "languageCode", code="en-US")
    role = SubElement(SubElement(doc, "recordTarget"), "patientRole")
    SubElement(role, "id", root=stable_guid("mrn", org), extension=person.id)
    SubElement(role, "id", root=patient_id(person))
    patient = SubElement(role, "patient")
    name = SubElement(patient, "name")
    SubElement(name, "given").text = person.first_name
    SubElement(name, "family").text = person.last_name
    SubElement(patient, "administrativeGenderCode", nullFlavor="UNK")
    if person.birthday:
        SubElement(patient, "birthTime", value=person.birthday.strftime("%Y%m%d"))
    author = SubElement(doc, "author")
    SubElement(author, "time", value=stamp)
    assigned = SubElement(author, "assignedAuthor")
    SubElement(assigned, "id", root=stable_guid("device", org))
    SubElement(SubElement(assigned, "assignedAuthoringDevice"), "softwareName").text = "Synthetic EMR"
    custodian = SubElement(SubElement(doc, "custodian"), "assignedCustodian")
    owner = SubElement(custodian, "representedCustodianOrganization")
    SubElement(owner, "id", root=stable_guid("org", org))
    SubElement(owner, "name").text = org
    body = SubElement(SubElement(doc, "component"), "structuredBody")
    for category, code, title in (
        ("vital-signs", "8716-3", "Vital Signs"),
        ("laboratory", "30954-2", "Results"),
    ):
        section = SubElement(SubElement(body, "component"), "section")
        SubElement(section, "code", code=code, codeSystem=loinc)
        SubElement(section, "title").text = title
        text = SubElement(section, "text")
        for obs in observations:
            if obs["category"][0]["coding"][0]["code"] != category:
                continue
            coding = obs["code"]["coding"][0]
            qty = obs["valueQuantity"]
            SubElement(text, "paragraph").text = f"{coding['display']}: {qty['value']} {qty['unit']}"
            entry = SubElement(SubElement(section, "entry"), "observation", classCode="OBS", moodCode="EVN")
            SubElement(entry, "id", root=obs["id"])
            SubElement(entry, "code", code=coding["code"], codeSystem=loinc, displayName=coding["display"])
            SubElement(entry, "statusCode", code="completed")
            SubElement(entry, "effectiveTime", value=stamp)
            SubElement(entry, "value", value=str(qty["value"]), unit=qty["code"], **{"xsi:type": "PQ"})
    return tostring(doc, encoding="utf-8", xml_declaration=True)


def store_document(ctx: ProviderContext, doc: Record, data: bytes, binary_id: str) -> None:
    attachment = doc["content"][0]["attachment"]
    attachment.update(url=f"Binary/{binary_id}", size=len(data))
    ctx.store.collection("Binary").put(
        {
            "resourceType": "Binary",
            "id": binary_id,
            "contentType": attachment["contentType"],
            "securityContext": {"reference": f"DocumentReference/{doc['id']}"},
            "_blob": ctx.store.blobs.put(data),
            "_patient": doc["subject"]["reference"],
        }
    )
    ctx.store.collection("DocumentReference").put(doc)


def seed_charts(ctx: ProviderContext) -> None:
    for index, person in enumerate(ctx.world.active_employees):
        pid = patient_id(person)
        patient: Record = {
            "resourceType": "Patient",
            "id": pid,
            "active": True,
            "identifier": [
                {
                    "use": "usual",
                    "type": concept(TERM + "v2-0203", "MR", "Medical record number"),
                    "system": f"https://{ctx.world.org.domain}/mrn",
                    "value": person.id,
                }
            ],
            "name": [
                {
                    "use": "official",
                    "given": [person.first_name],
                    "family": person.last_name,
                    "text": person.display_name,
                }
            ],
            "telecom": [{"system": "email", "value": person.email, "use": "work"}],
            "gender": "unknown",
        }
        if person.birthday:
            patient["birthDate"] = person.birthday.isoformat()
        ctx.store.collection("Patient").put(patient)
        subject = {"reference": f"Patient/{pid}"}
        at = ctx.world.anchor - timedelta(days=index + 1)
        when = isoformat_z(at)
        eid = stable_guid("encounter", pid)
        encounter = {"reference": f"Encounter/{eid}"}
        period = {"start": isoformat_z(at - timedelta(hours=1)), "end": when}
        ctx.store.collection("Encounter").put(
            {
                "resourceType": "Encounter",
                "id": eid,
                "subject": subject,
                "status": "finished",
                "class": {"system": TERM + "v3-ActCode", "code": "AMB", "display": "ambulatory"},
                "period": period,
            }
        )
        # Include genuinely empty problem lists and explicit negative allergy histories.
        if index % 4 == 0:
            ctx.store["Condition"].put(
                {
                    "resourceType": "Condition",
                    "id": stable_guid("condition", pid),
                    "clinicalStatus": concept(TERM + "condition-clinical", "active", "Active"),
                    "verificationStatus": concept(TERM + "condition-ver-status", "confirmed", "Confirmed"),
                    "category": [
                        concept(TERM + "condition-category", "problem-list-item", "Problem List Item")
                    ],
                    "subject": subject,
                    "encounter": encounter,
                    "code": concept(SNOMED, "195967001", "Asthma"),
                    "recordedDate": when,
                }
            )
        allergy = {
            "resourceType": "AllergyIntolerance",
            "id": stable_guid("allergy", pid),
            "clinicalStatus": concept(TERM + "allergyintolerance-clinical", "active", "Active"),
            "verificationStatus": concept(TERM + "allergyintolerance-verification", "confirmed", "Confirmed"),
            "patient": subject,
            "recordedDate": when,
            "code": concept(SNOMED, "716186003", "No Known Allergy (situation)"),
        }
        if index % 5 == 0:
            allergy.update(
                category=["food"], type="allergy", code=concept(SNOMED, "3718001", "Cow's milk (substance)")
            )
        ctx.store["AllergyIntolerance"].put(allergy)
        observations = []
        for group, code, label, value, unit in (
            ("vital-signs", "8302-2", "Body height", 160 + index % 30, "cm"),
            ("vital-signs", "29463-7", "Body weight", 64 + index % 20, "kg"),
            ("laboratory", "718-7", "Hemoglobin [Mass/volume] in Blood", 13 + index % 4, "g/dL"),
        ):
            observation = ctx.store.collection("Observation").put(
                {
                    "resourceType": "Observation",
                    "id": stable_guid("observation", pid, code),
                    "status": "final",
                    "subject": subject,
                    "encounter": encounter,
                    "category": [concept(TERM + "observation-category", group, group.title())],
                    "code": concept(LOINC, code, label),
                    "effectiveDateTime": when,
                    "issued": when,
                    "valueQuantity": {
                        "value": value,
                        "unit": unit,
                        "system": "http://unitsofmeasure.org",
                        "code": unit,
                    },
                }
            )
            observations.append(observation)
        lab = observations[-1]
        ctx.store.collection("DiagnosticReport").put(
            {
                "resourceType": "DiagnosticReport",
                "id": stable_guid("report", pid),
                "subject": subject,
                "status": "final",
                "encounter": encounter,
                "effectiveDateTime": when,
                "issued": when,
                "code": lab["code"],
                "category": [concept(TERM + "v2-0074", "LAB", "Laboratory")],
                "result": [{"reference": f"Observation/{lab['id']}"}],
            }
        )
        doc = {
            "resourceType": "DocumentReference",
            "id": stable_guid("summary", pid),
            "status": "current",
            "docStatus": "final",
            "subject": subject,
            "date": when,
            "type": concept(LOINC, "34133-9", "Summary of episode note"),
            "content": [
                {
                    "attachment": {
                        "contentType": "application/xml",
                        "title": "Continuity of Care Document",
                        "creation": when,
                    },
                    "format": {
                        "system": "urn:oid:1.3.6.1.4.1.19376.1.2.3",
                        "code": "urn:hl7-org:sdwg:ccda-structuredBody:2.1",
                    },
                }
            ],
            "context": {"encounter": [encounter], "period": period},
        }
        store_document(
            ctx, doc, cda(person, at, ctx.world.org.name, observations), stable_guid("binary", pid)
        )
