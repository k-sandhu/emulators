from __future__ import annotations

import base64
from typing import Any

import pytest
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build


@pytest.mark.sdk
def test_exchange_result(emulator_intercept: Any) -> None:
    token = requests.post("https://healthcare.googleapis.com/_emulator/tokens", json={}, timeout=10).json()[
        "access_token"
    ]
    api = build("healthcare", "v1", credentials=Credentials(token=token), static_discovery=True)
    messages = api.projects().locations().datasets().hl7V2Stores().messages()
    parent = "projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main"
    raw = (
        b"MSH|^~\\&|LAB|TOR|EMR|HQ|20261016091500-0400||ORU^R01|T42|T|2.5\r"
        b"PID|1||p018^^^^MRN~123^^^^LOCAL\rOBR|1|||EXAM\rOBX|1|ST|STATUS||Final\r"
    )
    payload = {"message": {"data": base64.b64encode(raw).decode(), "labels": {"priority": "high"}}}
    result = messages.ingest(parent=parent, body=payload).execute()
    assert b"MSA|AA|T42" in base64.b64decode(result["hl7Ack"])
    name = result["message"]["name"]
    fetched = messages.get(name=name, view="FULL").execute()
    assert base64.b64decode(fetched["data"]) == raw
    assert fetched["sendTime"] == "2026-10-16T13:15:00Z"
    assert fetched["parsedData"]["segments"][1]["fields"]["3[1].5"] == "LOCAL"
    found = messages.list(
        parent=parent, filter='message_type = "ORU" AND PatientId("p018", "MRN") AND labels."priority"="high"'
    ).execute()
    assert found["hl7V2Messages"] == [{"name": name}]
