"""Exercise Slides through Google's official discovery client."""

from __future__ import annotations

from typing import Any

import pytest
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

pytestmark = pytest.mark.sdk


def test_slides_discovery_batch(emulator_intercept: Any) -> None:
    token = requests.post("https://www.googleapis.com/_emulator/tokens", json={"user": "p018"}, timeout=10)
    token.raise_for_status()
    credentials = Credentials(token=token.json()["access_token"])
    drive = build("drive", "v3", credentials=credentials, static_discovery=True)
    file = (
        drive.files()
        .create(body={"name": "SDK deck", "mimeType": "application/vnd.google-apps.presentation"})
        .execute()
    )
    presentations = build("slides", "v1", credentials=credentials, static_discovery=True).presentations()
    result = presentations.batchUpdate(
        presentationId=file["id"],
        body={
            "requests": [
                {"createSlide": {"objectId": "slide_sdk"}},
                {
                    "createShape": {
                        "objectId": "shape_sdk",
                        "shapeType": "TEXT_BOX",
                        "elementProperties": {"pageObjectId": "slide_sdk"},
                    }
                },
                {"insertText": {"objectId": "shape_sdk", "text": "SDK text"}},
            ]
        },
    ).execute()
    assert result["replies"][0]["createSlide"]["objectId"] == "slide_sdk"
    assert (
        presentations.get(presentationId=file["id"]).execute()["slides"][0]["pageElements"][0]["objectId"]
        == "shape_sdk"
    )
