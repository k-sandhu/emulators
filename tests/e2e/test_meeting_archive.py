"""Exercise the complete transcript archive flow over vendor HTTP and a local webhook."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.clock import parse_instant
from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

pytestmark = pytest.mark.e2e

ZOOM = "https://api.zoom.us"
DRIVE = "https://www.googleapis.com"
FILES = f"{DRIVE}/drive/v3/files"
TRANSCRIPT_EVENT = "recording.transcript_completed"
SIGNING_SECRET = b"synthetic-meeting-archive-secret"


async def action(client: httpx.AsyncClient, name: str, **payload: Any) -> dict[str, Any]:
    response = await client.post(f"{ZOOM}/_emulator/actions/{name}", json=payload)
    response.raise_for_status()
    return response.json()


async def archived_files(
    client: httpx.AsyncClient, auth: dict[str, str], transcript_id: str
) -> list[dict[str, Any]]:
    response = await client.get(
        FILES,
        headers=auth,
        params={
            "q": f"trashed = false and appProperties has {{ key='zoomTranscriptId' and value='{transcript_id}' }}",
            "fields": "files(id,name,parents,appProperties)",
        },
    )
    response.raise_for_status()
    return response.json()["files"]


async def archive_transcript(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    folder: str,
    event: dict[str, Any],
) -> str:
    """Find an existing archive by the source recording's stable file ID."""
    (transcript,) = event["payload"]["object"]["recording_files"]
    assert transcript["file_type"] == "TRANSCRIPT"
    transcript_id = transcript["id"]
    existing = await archived_files(client, auth, transcript_id)
    if existing:
        (file,) = existing
        return file["id"]

    source = await client.get(
        transcript["download_url"], headers=bearer(event["download_token"]), follow_redirects=True
    )
    source.raise_for_status()
    assert source.content.startswith(b"WEBVTT")
    metadata = {
        "name": "Engagement transcript.vtt",
        "parents": [folder],
        "appProperties": {"zoomTranscriptId": transcript_id},
    }
    boundary = "meeting-archive"
    body = (
        (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata)}\r\n--{boundary}\r\nContent-Type: text/vtt\r\n\r\n"
        ).encode()
        + source.content
        + f"\r\n--{boundary}--\r\n".encode()
    )
    saved = await client.post(
        f"{DRIVE}/upload/drive/v3/files",
        params={"uploadType": "multipart"},
        headers={**auth, "Content-Type": f"multipart/related; boundary={boundary}"},
        content=body,
    )
    saved.raise_for_status()
    return saved.json()["id"]


async def test_recording_webhook_replay_and_drive_permission_revocation(
    make_hub: Callable[..., EmulatorHub],
) -> None:
    hub = make_hub("zoom", "google")
    hub.clock.freeze(parse_instant("2026-10-16T14:00:00Z"))
    receiver = FastAPI()
    events: list[dict[str, Any]] = []

    @receiver.post("/zoom")
    async def receive(request: Request) -> dict[str, str]:
        raw = await request.body()
        event = await request.json()
        if event["event"] == "endpoint.url_validation":
            token = event["payload"]["plainToken"]
            return {
                "plainToken": token,
                "encryptedToken": hmac.new(SIGNING_SECRET, token.encode(), hashlib.sha256).hexdigest(),
            }
        timestamp = request.headers["x-zm-request-timestamp"]
        digest = hmac.new(SIGNING_SECRET, f"v0:{timestamp}:".encode() + raw, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(request.headers["x-zm-signature"], f"v0={digest}")
        events.append(event)
        return {}

    hub.webhook_transport = httpx.ASGITransport(app=receiver)
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        zoom_auth = bearer(await mint(client, ZOOM, user="p018", scopes=["meeting:write"]))
        drive_scope = ["https://www.googleapis.com/auth/drive"]
        owner = bearer(await mint(client, DRIVE, user="p018", scopes=drive_scope))
        reader = bearer(await mint(client, DRIVE, user="p001", scopes=drive_scope))
        expiring = bearer(await mint(client, DRIVE, user="p018", scopes=drive_scope, expires_in=30))

        folder = await client.post(
            FILES,
            headers=owner,
            json={"name": "Northwind Logistics engagement", "mimeType": "application/vnd.google-apps.folder"},
        )
        folder.raise_for_status()
        folder_id = folder.json()["id"]
        permissions = f"{FILES}/{folder_id}/permissions"
        share = await client.post(
            permissions,
            headers=owner,
            params={"sendNotificationEmail": "false"},
            json={
                "emailAddress": "eleanor.whitfield@halcyonadvisory.example",
                "type": "user",
                "role": "reader",
            },
        )
        share.raise_for_status()

        await action(
            client,
            "configure_webhook",
            url="https://meeting-archive.example/zoom",
            secret_token=SIGNING_SECRET.decode(),
            events=[TRANSCRIPT_EVENT],
        )
        created = await client.post(
            f"{ZOOM}/v2/users/me/meetings",
            headers=zoom_auth,
            json={
                "topic": "Northwind Logistics engagement review",
                "type": 2,
                "start_time": "2026-10-16T14:00:00Z",
                "duration": 10,
            },
        )
        assert created.status_code == 201, created.text
        meeting_id = created.json()["id"]
        await action(client, "start_meeting", meeting_id=meeting_id, participants=["p001"])
        instance = await action(client, "end_meeting", meeting_id=meeting_id, record=True, transcribe=True)
        (event,) = events
        assert event["event"] == TRANSCRIPT_EVENT
        assert event["payload"]["object"]["uuid"] == instance["uuid"]

        hub.clock.advance(timedelta(minutes=1))
        with pytest.raises(httpx.HTTPStatusError) as rejected:
            await archive_transcript(client, expiring, folder_id, event)
        assert rejected.value.response.status_code == 401

        file_id = await archive_transcript(client, owner, folder_id, event)
        await action(client, "replay_event", event=TRANSCRIPT_EVENT, uuid=instance["uuid"])
        assert len(events) == 2
        assert await archive_transcript(client, owner, folder_id, events[1]) == file_id
        (source,) = event["payload"]["object"]["recording_files"]
        assert await archived_files(client, owner, source["id"]) == [
            {
                "id": file_id,
                "name": "Engagement transcript.vtt",
                "parents": [folder_id],
                "appProperties": {"zoomTranscriptId": source["id"]},
            }
        ]

        original = await client.get(
            source["download_url"], headers=bearer(event["download_token"]), follow_redirects=True
        )
        original.raise_for_status()
        download = f"{FILES}/{file_id}?alt=media"
        shared = await client.get(download, headers=reader)
        assert shared.status_code == 200
        assert shared.content == original.content

        removed = await client.delete(f"{permissions}/{share.json()['id']}", headers=owner)
        assert removed.status_code == 204
        assert (await client.get(download, headers=reader)).status_code == 404
        owned = await client.get(download, headers=owner)
        assert owned.status_code == 200
        assert owned.content == original.content
