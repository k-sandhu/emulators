"""Drive-native presentations enforce ACLs and commit Slides batches atomically."""

from __future__ import annotations

from io import BytesIO
from typing import Any

from pptx import Presentation

from emulators.providers.google.common import drive_id
from emulators.testing.helpers import bearer, mint


async def test_slides_batch_and_export(make_client: Any) -> None:
    async with make_client("google") as client:
        auth = bearer(await mint(client, "https://www.googleapis.com", user="p018"))
        created = await client.post(
            "https://www.googleapis.com/drive/v3/files",
            headers=auth,
            json={"name": "Deck", "mimeType": "application/vnd.google-apps.presentation"},
        )
        fid = created.json()["id"]
        base = f"https://slides.googleapis.com/v1/presentations/{fid}"
        original = (await client.get(base, headers=auth)).json()
        requests = [
            {"createSlide": {"objectId": "slide_123"}},
            {
                "createShape": {
                    "objectId": "shape_123",
                    "shapeType": "TEXT_BOX",
                    "elementProperties": {"pageObjectId": "slide_123"},
                }
            },
            {"insertText": {"objectId": "shape_123", "text": "Hello world", "insertionIndex": 0}},
            {
                "replaceAllText": {
                    "containsText": {"text": "world", "matchCase": True},
                    "replaceText": "Slides",
                }
            },
        ]
        bad = await client.post(
            base + ":batchUpdate",
            headers=auth,
            json={"requests": [*requests, {"deleteObject": {"objectId": "missing"}}]},
        )
        assert bad.status_code == 400, bad.text
        assert (await client.get(base, headers=auth)).json() == original
        changed = await client.post(
            base + ":batchUpdate",
            headers=auth,
            json={"requests": requests, "writeControl": {"requiredRevisionId": original["revisionId"]}},
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["replies"][-1]["replaceAllText"]["occurrencesChanged"] == 1
        current = (await client.get(base, headers=auth)).json()
        assert (
            current["slides"][0]["pageElements"][0]["shape"]["text"]["textElements"][0]["textRun"]["content"]
            == "Hello Slides\n"
        )
        stale = await client.post(
            base + ":batchUpdate",
            headers=auth,
            json={"writeControl": {"requiredRevisionId": original["revisionId"]}, "requests": []},
        )
        assert stale.status_code == 400
        target = await client.post(
            base + ":batchUpdate",
            headers=auth,
            json={"writeControl": {"targetRevisionId": original["revisionId"]}, "requests": []},
        )
        assert target.status_code == 400
        exported = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{fid}/export",
            headers=auth,
            params={"mimeType": "application/vnd.openxmlformats-officedocument.presentationml.presentation"},
        )
        assert exported.status_code == 200, exported.text
        deck = Presentation(BytesIO(exported.content))
        assert any(
            "Hello Slides" in shape.text
            for slide in deck.slides
            for shape in slide.shapes
            if shape.has_text_frame
        )
        deleted = await client.post(
            base + ":batchUpdate",
            headers=auth,
            json={"requests": [{"deleteObject": {"objectId": "slide_123"}}]},
        )
        assert deleted.status_code == 200
        assert (await client.get(base, headers=auth)).json()["slides"] == []
        readonly = bearer(
            await mint(
                client,
                "https://www.googleapis.com",
                user="p018",
                scopes=["https://www.googleapis.com/auth/presentations.readonly"],
            )
        )
        assert (await client.get(base, headers=readonly)).status_code == 200
        assert (
            await client.post(base + ":batchUpdate", headers=readonly, json={"requests": []})
        ).status_code == 403
        other = bearer(await mint(client, "https://www.googleapis.com", user="p019"))
        assert (await client.get(base, headers=other)).status_code == 404


async def test_seeded_native_presentation(make_client: Any) -> None:
    async with make_client("google") as client:
        auth = bearer(await mint(client, "https://www.googleapis.com", user="p018"))
        ctx = client.hub.context("google")
        document = next(
            d
            for d in ctx.world.documents
            if d.kind == "pptx" and d.space_id == "knowledge" and not d.restricted
        )
        fid = drive_id(ctx.world, "file", document.id)
        response = await client.get(f"https://slides.googleapis.com/v1/presentations/{fid}", headers=auth)
        assert response.status_code == 200, response.text
        assert response.json()["slides"]
