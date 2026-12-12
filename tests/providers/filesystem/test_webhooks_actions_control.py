"""Tests for webhooks (HMAC-SHA256), control-plane actions, faults, and reset."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from emulators.core.webhooks import hmac_sha256_hex

FS_BASE = "https://fs.halcyonadvisory.example"


def basic(user: str, password: str) -> dict[str, str]:
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


@pytest.mark.asyncio
async def test_webhooks_hmac_and_all_event_types(make_client) -> None:
    received: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(
            {
                "event": request.headers.get("x-fs-event"),
                "signature": request.headers.get("x-fs-signature"),
                "raw_body": request.content,
                "json": json.loads(request.content),
            }
        )
        return httpx.Response(200, json={"ok": True})

    async with make_client("filesystem") as client:
        client.hub.webhook_transport = httpx.MockTransport(handler)
        adm = basic("admin", "admin")

        # Register webhook
        secret = "fs-test-secret-123"
        sub = await client.post(
            f"{FS_BASE}/v1/webhooks",
            json={
                "url": "https://hooks.consumer.example/fs",
                "events": [
                    "fs.created",
                    "fs.modified",
                    "fs.deleted",
                    "fs.renamed",
                    "fs.mounted",
                    "fs.unmounted",
                    "fs.quota_exceeded",
                ],
                "secret": secret,
            },
            headers=adm,
        )
        assert sub.status_code == 201
        sub_id = sub.json()["id"]

        # List webhooks
        lst = await client.get(f"{FS_BASE}/v1/webhooks", headers=adm)
        assert len(lst.json()["webhooks"]) == 1

        # Trigger fs.mounted
        mnt = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={
                "target": "/mnt/hooked",
                "fstype": "tmpfs",
                "quota_bytes": 16,
                "create_target": True,
            },
            headers=adm,
        )
        assert mnt.status_code == 201
        mnt_id = mnt.json()["id"]

        # Trigger fs.created, fs.modified, fs.renamed, fs.quota_exceeded, fs.deleted, fs.unmounted
        await client.put(f"{FS_BASE}/v1/files/mnt/hooked/a.txt", content=b"1234", headers=adm)
        await client.put(f"{FS_BASE}/v1/files/mnt/hooked/a.txt", content=b"5678", headers=adm)
        await client.post(
            f"{FS_BASE}/v1/rename",
            json={"src": "/mnt/hooked/a.txt", "dst": "/mnt/hooked/b.txt"},
            headers=adm,
        )
        r_quota = await client.put(f"{FS_BASE}/v1/files/mnt/hooked/huge.bin", content=b"x" * 100, headers=adm)
        assert r_quota.status_code == 507
        await client.delete(f"{FS_BASE}/v1/rm", params={"path": "/mnt/hooked/b.txt"}, headers=adm)
        await client.delete(f"{FS_BASE}/v1/mounts/{mnt_id}", headers=adm)

        seen_events = [r["event"] for r in received]
        for expected in (
            "fs.mounted",
            "fs.created",
            "fs.modified",
            "fs.renamed",
            "fs.quota_exceeded",
            "fs.deleted",
            "fs.unmounted",
        ):
            assert expected in seen_events

        # Verify HMAC-SHA256 signature on every delivery
        for item in received:
            expected_sig = f"sha256={hmac_sha256_hex(secret, item['raw_body'])}"
            assert item["signature"] == expected_sig
            assert item["json"]["type"] == item["event"]

        # Delete webhook
        del_wh = await client.delete(f"{FS_BASE}/v1/webhooks/{sub_id}", headers=adm)
        assert del_wh.status_code == 200


@pytest.mark.asyncio
async def test_actions_faults_and_reset(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # Action: mount + remount + drop_file + fill_quota + unmount
        a_mnt = await client.post(
            f"{FS_BASE}/_emulator/actions/mount",
            json={"target": "/mnt/act", "fstype": "tmpfs", "quota_bytes": 256},
        )
        assert a_mnt.status_code == 200
        mid = a_mnt.json()["id"]

        a_drop = await client.post(
            f"{FS_BASE}/_emulator/actions/drop_file",
            json={"path": "/mnt/act/sub/hello.txt", "content": "from-action", "user": "p018"},
        )
        assert a_drop.status_code == 200
        assert a_drop.json()["owner"] == "maya.chen"

        dl = await client.get(f"{FS_BASE}/v1/files/mnt/act/sub/hello.txt", headers=adm)
        assert dl.content == b"from-action"

        # Action: drop_file with base64
        b64_payload = base64.b64encode(b"\x00\x01\x02\x03").decode()
        a_b64 = await client.post(
            f"{FS_BASE}/_emulator/actions/drop_file",
            json={"path": "/mnt/act/bin.dat", "content_base64": b64_payload},
        )
        assert a_b64.status_code == 200
        assert (
            await client.get(f"{FS_BASE}/v1/files/mnt/act/bin.dat", headers=adm)
        ).content == b"\x00\x01\x02\x03"

        # Action: fill_quota leaves 4 bytes free, so 10-byte write hits 507 ENOSPC
        a_fill = await client.post(
            f"{FS_BASE}/_emulator/actions/fill_quota",
            json={"mount": "/mnt/act", "leave_free_bytes": 4},
        )
        assert a_fill.status_code == 200
        r_over = await client.put(f"{FS_BASE}/v1/files/mnt/act/over.bin", content=b"0123456789", headers=adm)
        assert r_over.status_code == 507

        # Action: remount ro, then unmount
        a_rem = await client.post(
            f"{FS_BASE}/_emulator/actions/remount",
            json={"mount_id": mid, "readonly": True},
        )
        assert a_rem.status_code == 200
        assert a_rem.json()["readonly"] is True

        a_um = await client.post(
            f"{FS_BASE}/_emulator/actions/unmount",
            json={"mount_id": mid},
        )
        assert a_um.status_code == 200

        # Fault injection (503 & 401 with WWW-Authenticate)
        await client.post(
            f"{FS_BASE}/_emulator/faults",
            json={"path": "/v1/df", "status": 503, "times": 1},
        )
        f503 = await client.get(f"{FS_BASE}/v1/df", headers=adm)
        assert f503.status_code == 503
        assert f503.json()["error"]["code"] == "ServiceUnavailable"

        await client.post(
            f"{FS_BASE}/_emulator/faults",
            json={"path": "/v1/df", "status": 401, "times": 1},
        )
        f401 = await client.get(f"{FS_BASE}/v1/df", headers=adm)
        assert f401.status_code == 401
        assert "Basic" in f401.headers["www-authenticate"]

        # Create runtime state, then hub.reset() restores cleanly
        await client.put(f"{FS_BASE}/v1/files/tmp/ephemeral.txt", content=b"temp", headers=adm)
        await client.post(
            f"{FS_BASE}/v1/mounts",
            json={"target": "/mnt/temp-mnt", "fstype": "memfs", "create_target": True},
            headers=adm,
        )
        client.hub.reset("filesystem")

        assert (
            await client.get(f"{FS_BASE}/v1/stat", params={"path": "/tmp/ephemeral.txt"}, headers=adm)
        ).status_code == 404
        mounts_after = [
            m["target"] for m in (await client.get(f"{FS_BASE}/v1/mounts", headers=adm)).json()["mounts"]
        ]
        assert "/mnt/temp-mnt" not in mounts_after
        assert "/mnt/world" in mounts_after
        assert "/mnt/workspace" in mounts_after
