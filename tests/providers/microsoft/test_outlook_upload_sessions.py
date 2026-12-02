"""Exercise capability authorization and cancellation during a streamed upload."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx

from emulators.testing.helpers import bearer, mint

BASE = "https://graph.microsoft.com"
CHUNK_HEADERS = {"Content-Range": "bytes 0-2/3", "Content-Type": "application/octet-stream"}


async def create_session(client: httpx.AsyncClient) -> tuple[httpx.URL, str, dict[str, str]]:
    auth = bearer(await mint(client, BASE, user="p018", scopes=["Mail.ReadWrite"]))
    draft = await client.post(f"{BASE}/v1.0/me/messages", headers=auth, json={"subject": "Upload"})
    draft.raise_for_status()
    message = f"{BASE}/v1.0/me/messages/{draft.json()['id']}"
    created = await client.post(
        f"{message}/attachments/createUploadSession",
        headers=auth,
        json={"AttachmentItem": {"attachmentType": "file", "name": "attachment.bin", "size": 3}},
    )
    created.raise_for_status()
    return httpx.URL(created.json()["uploadUrl"]), message, auth


async def test_upload_requires_capability_and_redacts_it_from_the_journal(make_client: Any) -> None:
    async with make_client("microsoft") as client:
        url, _, _ = await create_session(client)
        token = url.params["authtoken"]
        assert token not in url.path
        missing_token = url.copy_remove_param("authtoken")
        wrong_token = url.copy_set_param("authtoken", "invalid-capability")
        assert (await client.get(missing_token)).status_code == 404
        assert (await client.delete(wrong_token)).status_code == 404
        assert (await client.put(wrong_token, headers=CHUNK_HEADERS, content=b"abc")).status_code == 404
        assert (await client.get(url)).json()["nextExpectedRanges"] == ["0"]
        assert (await client.put(url, headers=CHUNK_HEADERS, content=b"abc")).status_code == 201

        journal = (await client.get(f"{BASE}/_emulator/requests")).json()["requests"]
        upload_entries = [entry for entry in journal if entry["path"] == url.path]
        assert len(upload_entries) == 5
        assert {entry["query"] for entry in upload_entries} == {"", "authtoken=<redacted>"}


async def test_upload_cancelled_while_receiving_does_not_attach_file(make_client: Any) -> None:
    async with make_client("microsoft") as client:
        url, message, auth = await create_session(client)
        receiving = asyncio.Event()
        resume = asyncio.Event()

        async def body() -> AsyncIterator[bytes]:
            receiving.set()
            await resume.wait()
            yield b"abc"

        pending = asyncio.create_task(client.put(url, headers=CHUNK_HEADERS, content=body()))
        try:
            await asyncio.wait_for(receiving.wait(), timeout=5)
            assert (await client.delete(url)).status_code == 204
        finally:
            resume.set()
        assert (await pending).status_code == 404
        assert (await client.get(f"{message}/attachments", headers=auth)).json()["value"] == []
