"""SFTPGo v2 REST Admin & WebClient API, webhooks, actions, faults, and reset tests."""

from __future__ import annotations

import base64
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import ed25519
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from emulators.core.webhooks import hmac_sha256_hex
from emulators.providers.sftp.keys import public_key_to_openssh
from emulators.testing.helpers import bearer, mint

SFTP_BASE = "https://api.sftp.halcyonadvisory.example"
API_KEY_HEADERS = {"X-SFTPGO-API-KEY": "sftpgo_test_key_local"}


async def test_admin_and_user_auth_and_rbac(make_client) -> None:
    async with make_client("sftp") as client:
        # 1. Missing credentials -> 401
        r = await client.get(f"{SFTP_BASE}/api/v2/status")
        assert r.status_code == 401
        assert "error" in r.json()

        # 2. Wrong API key -> 401
        r = await client.get(f"{SFTP_BASE}/api/v2/status", headers={"X-SFTPGO-API-KEY": "bad"})
        assert r.status_code == 401

        # 3. Valid API key -> 200
        r = await client.get(f"{SFTP_BASE}/api/v2/status", headers=API_KEY_HEADERS)
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["users_count"] >= 46  # 45 employees + partner-ro
        assert body["folders_count"] >= 4

        # 4. Admin Basic token -> 200
        bad_tok = await client.get(f"{SFTP_BASE}/api/v2/token", auth=("admin", "wrong"))
        assert bad_tok.status_code == 401
        tok_resp = await client.get(f"{SFTP_BASE}/api/v2/token", auth=("admin", "admin"))
        assert tok_resp.status_code == 200
        admin_tok = tok_resp.json()["access_token"]
        assert tok_resp.json()["expires_at"]
        r = await client.get(f"{SFTP_BASE}/api/v2/hostkeys", headers=bearer(admin_tok))
        assert r.status_code == 200
        algs = {k["algorithm"] for k in r.json()["keys"]}
        assert {"ssh-ed25519", "ssh-rsa"} == algs

        # 5. Control-plane tokens: app-only & admin employee (p035 arjun.mehta) allowed on admin API
        app_tok = await mint(client, SFTP_BASE, app_only=True)
        assert (await client.get(f"{SFTP_BASE}/api/v2/users", headers=bearer(app_tok))).status_code == 200
        arjun_tok = await mint(client, SFTP_BASE, user="p035")
        assert (await client.get(f"{SFTP_BASE}/api/v2/users", headers=bearer(arjun_tok))).status_code == 200

        # 6. Delegated non-admin employee (p018 maya.chen) -> 403 on admin API, 200 on WebClient
        maya_tok = await mint(client, SFTP_BASE, user="p018")
        assert (await client.get(f"{SFTP_BASE}/api/v2/users", headers=bearer(maya_tok))).status_code == 403
        files_resp = await client.get(f"{SFTP_BASE}/api/v2/user/files", headers=bearer(maya_tok))
        assert files_resp.status_code == 200
        assert any(f["name"] == "README.txt" for f in files_resp.json())

        # 7. User Basic token -> 403 on admin API, 200 on WebClient
        bad_utok = await client.get(f"{SFTP_BASE}/api/v2/user/token", auth=("maya.chen", "nope"))
        assert bad_utok.status_code == 401
        utok_resp = await client.get(f"{SFTP_BASE}/api/v2/user/token", auth=("maya.chen", "halcyon"))
        assert utok_resp.status_code == 200
        user_tok = utok_resp.json()["access_token"]
        assert (await client.get(f"{SFTP_BASE}/api/v2/users", headers=bearer(user_tok))).status_code == 403
        assert (
            await client.get(f"{SFTP_BASE}/api/v2/user/files", headers=bearer(user_tok))
        ).status_code == 200


async def test_users_and_folders_crud(make_client) -> None:
    async with make_client("sftp") as client:
        # List seeded users & verify plaintext password is never returned
        users = (await client.get(f"{SFTP_BASE}/api/v2/users", headers=API_KEY_HEADERS)).json()
        maya = next(u for u in users if u["username"] == "maya.chen")
        assert maya["has_password"] is True
        assert "password" not in maya
        assert "_password" not in maya
        assert len(maya["public_keys"]) == 1

        # Create a custom folder
        cf = await client.post(
            f"{SFTP_BASE}/api/v2/folders",
            json={"name": "edi-out", "mapped_path": "/sftp/edi-out", "description": "EDI Outbound"},
            headers=API_KEY_HEADERS,
        )
        assert cf.status_code == 201
        assert cf.json()["name"] == "edi-out"

        # Update folder
        uf = await client.put(
            f"{SFTP_BASE}/api/v2/folders/edi-out",
            json={"description": "EDI Outbound Updated", "readonly": True},
            headers=API_KEY_HEADERS,
        )
        assert uf.status_code == 200
        assert uf.json()["readonly"] is True

        # Create user with valid Ed25519 key and virtual folder
        priv = ed25519.Ed25519PrivateKey.generate()
        pub_line = public_key_to_openssh(priv.public_key(), comment="vendor-bot")
        cu = await client.post(
            f"{SFTP_BASE}/api/v2/users",
            json={
                "username": "vendor-bot",
                "password": "secret",
                "public_keys": [pub_line],
                "permissions": {"/": ["list", "download", "upload"]},
                "virtual_folders": [{"name": "edi-out", "virtual_path": "/edi"}],
                "quota_size": 1024 * 1024,
            },
            headers=API_KEY_HEADERS,
        )
        assert cu.status_code == 201
        assert cu.json()["username"] == "vendor-bot"
        assert cu.json()["quota_size"] == 1024 * 1024

        # Duplicate user -> 409; invalid public key -> 400
        dup = await client.post(
            f"{SFTP_BASE}/api/v2/users",
            json={"username": "vendor-bot", "password": "x"},
            headers=API_KEY_HEADERS,
        )
        assert dup.status_code == 409
        bad_key = await client.put(
            f"{SFTP_BASE}/api/v2/users/vendor-bot",
            json={"public_keys": ["not-a-valid-key"]},
            headers=API_KEY_HEADERS,
        )
        assert bad_key.status_code == 400

        # Folder shows attached user
        gf = await client.get(f"{SFTP_BASE}/api/v2/folders/edi-out", headers=API_KEY_HEADERS)
        assert "vendor-bot" in gf.json()["users"]

        # Delete folder & user
        assert (
            await client.delete(f"{SFTP_BASE}/api/v2/folders/edi-out", headers=API_KEY_HEADERS)
        ).status_code == 200
        assert (
            await client.delete(f"{SFTP_BASE}/api/v2/users/vendor-bot", headers=API_KEY_HEADERS)
        ).status_code == 200
        assert (
            await client.get(f"{SFTP_BASE}/api/v2/users/vendor-bot", headers=API_KEY_HEADERS)
        ).status_code == 404


async def test_webclient_file_operations_and_permissions(make_client) -> None:
    async with make_client("sftp") as client:
        maya_tok = (await client.get(f"{SFTP_BASE}/api/v2/user/token", auth=("maya.chen", "halcyon"))).json()[
            "access_token"
        ]
        headers = bearer(maya_tok)

        # Create directory
        mk = await client.post(f"{SFTP_BASE}/api/v2/user/dirs", params={"path": "/reports"}, headers=headers)
        assert mk.status_code == 201

        # Raw upload
        up = await client.post(
            f"{SFTP_BASE}/api/v2/user/files/upload",
            params={"path": "/reports/q3.txt"},
            content=b"Q3 financial summary",
            headers=headers,
        )
        assert up.status_code == 201
        assert up.json()["size"] == 20

        # Multipart upload
        mp = await client.post(
            f"{SFTP_BASE}/api/v2/user/files/upload",
            params={"path": "/reports/"},
            files={"file": ("notes.csv", b"col1,col2\n1,2\n", "text/csv")},
            headers=headers,
        )
        assert mp.status_code == 201
        assert mp.json()["path"] == "/reports/notes.csv"

        # List directory
        listing = (
            await client.get(f"{SFTP_BASE}/api/v2/user/files", params={"path": "/reports"}, headers=headers)
        ).json()
        assert {f["name"] for f in listing} == {"q3.txt", "notes.csv"}

        # Download
        dl = await client.get(
            f"{SFTP_BASE}/api/v2/user/files/download", params={"path": "/reports/q3.txt"}, headers=headers
        )
        assert dl.status_code == 200
        assert dl.content == b"Q3 financial summary"

        # Rename
        rn = await client.put(
            f"{SFTP_BASE}/api/v2/user/files/rename",
            params={"path": "/reports/q3.txt", "target": "/reports/q3-final.txt"},
            headers=headers,
        )
        assert rn.status_code == 200

        # Delete file & dir
        assert (
            await client.delete(
                f"{SFTP_BASE}/api/v2/user/files", params={"path": "/reports/q3-final.txt"}, headers=headers
            )
        ).status_code == 200
        assert (
            await client.delete(
                f"{SFTP_BASE}/api/v2/user/files", params={"path": "/reports/notes.csv"}, headers=headers
            )
        ).status_code == 200
        assert (
            await client.delete(
                f"{SFTP_BASE}/api/v2/user/files", params={"path": "/reports"}, headers=headers
            )
        ).status_code == 200

        # Partner-ro cannot upload or delete
        partner_tok = (
            await client.get(f"{SFTP_BASE}/api/v2/user/token", auth=("partner-ro", "partner-ro"))
        ).json()["access_token"]
        p_up = await client.post(
            f"{SFTP_BASE}/api/v2/user/files/upload",
            params={"path": "/nope.txt"},
            content=b"blocked",
            headers=bearer(partner_tok),
        )
        assert p_up.status_code == 403


async def test_webhooks_hmac_signature_actions_faults_and_reset(make_client) -> None:
    received: list[dict[str, Any]] = []

    async def sink(request: Request) -> JSONResponse:
        raw = await request.body()
        received.append(
            {
                "event": request.headers.get("x-sftpgo-event"),
                "signature": request.headers.get("x-sftpgo-signature"),
                "raw": raw,
                "json": await request.json(),
            }
        )
        return JSONResponse({"ok": True})

    sink_app = Starlette(routes=[Route("/hook", sink, methods=["POST"])])

    async with make_client("sftp") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=sink_app)
        secret = "whsec_sftp_test_123"

        # Register webhook
        wh = await client.post(
            f"{SFTP_BASE}/api/v2/webhooks",
            json={
                "url": "https://consumer.example/hook",
                "secret": secret,
                "events": ["upload", "login_failed"],
            },
            headers=API_KEY_HEADERS,
        )
        assert wh.status_code == 201
        wh_id = wh.json()["id"]

        # Action: drop_inbound_file into user chroot and virtual folder
        drop1 = await client.post(
            f"{SFTP_BASE}/_emulator/actions/drop_inbound_file",
            json={
                "username": "maya.chen",
                "path": "/inbound/edi.csv",
                "content": "id,total\n1,500\n",
            },
        )
        assert drop1.status_code == 200

        drop2 = await client.post(
            f"{SFTP_BASE}/_emulator/actions/drop_inbound_file",
            json={
                "folder": "dropzone",
                "path": "/batch.bin",
                "content_base64": base64.b64encode(b"\x01\x02\x03").decode(),
            },
        )
        assert drop2.status_code == 200
        assert drop2.json()["size"] == 3

        # Trigger login_failed
        await client.get(f"{SFTP_BASE}/api/v2/user/token", auth=("maya.chen", "badpw"))

        # Verify webhook deliveries & HMAC-SHA256 signatures
        assert len(received) == 3
        assert [r["event"] for r in received] == ["upload", "upload", "login_failed"]
        for item in received:
            expected_sig = hmac_sha256_hex(secret, item["raw"])
            assert item["signature"] == expected_sig

        # Verify events endpoint filtering
        ev_fail = (
            await client.get(
                f"{SFTP_BASE}/api/v2/events",
                params={"action": "login_failed", "username": "maya.chen"},
                headers=API_KEY_HEADERS,
            )
        ).json()
        assert len(ev_fail) == 1

        # Remove webhook
        assert (
            await client.delete(f"{SFTP_BASE}/api/v2/webhooks/{wh_id}", headers=API_KEY_HEADERS)
        ).status_code == 200

        # Fault injection returns SFTPGo error envelope
        await client.post(
            f"{SFTP_BASE}/_emulator/faults",
            json={"path": "/api/v2/status", "status": 503, "times": 1},
        )
        faulted = await client.get(f"{SFTP_BASE}/api/v2/status", headers=API_KEY_HEADERS)
        assert faulted.status_code == 503
        assert faulted.json()["error"] == "ServiceUnavailable"

        # Reset restores seeded state (dropped file & events disappear)
        client.hub.reset()
        maya_tok = await mint(client, SFTP_BASE, user="p018")
        missing = await client.get(
            f"{SFTP_BASE}/api/v2/user/files/download",
            params={"path": "/inbound/edi.csv"},
            headers=bearer(maya_tok),
        )
        assert missing.status_code == 404
        events_after = (await client.get(f"{SFTP_BASE}/api/v2/events", headers=API_KEY_HEADERS)).json()
        assert events_after == []
