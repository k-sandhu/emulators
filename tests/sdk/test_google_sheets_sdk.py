"""Exercise the Sheets endpoint through Google's discovery client."""

from __future__ import annotations

from typing import Any

import pytest
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

pytestmark = pytest.mark.sdk


def test_sheets_discovery_values(emulator_intercept: Any) -> None:
    token = requests.post("https://www.googleapis.com/_emulator/tokens", json={"user": "p018"}, timeout=10)
    token.raise_for_status()
    credentials = Credentials(token=token.json()["access_token"])
    drive = build("drive", "v3", credentials=credentials, static_discovery=True)
    file = (
        drive.files()
        .create(body={"name": "SDK sheet", "mimeType": "application/vnd.google-apps.spreadsheet"})
        .execute()
    )
    values = build("sheets", "v4", credentials=credentials, static_discovery=True).spreadsheets().values()
    values.update(
        spreadsheetId=file["id"], range="Sheet1!A1:B1", valueInputOption="RAW", body={"values": [["SDK", 4]]}
    ).execute()
    read = values.get(
        spreadsheetId=file["id"], range="Sheet1!A1:B1", valueRenderOption="UNFORMATTED_VALUE"
    ).execute()
    assert read["values"] == [["SDK", 4]]
