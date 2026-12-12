"""Real TCP SSH-2.0 + SFTP v3 wire protocol tests (including cross-hub filesystem bridge)."""

from __future__ import annotations

import asyncio
import shutil
import stat as _stat
from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from emulators.core.hub import EmulatorHub
from emulators.providers.sftp import (
    SftpClient,
    SftpProtocolError,
    SshAuthError,
    maya_test_ed25519_key,
    sftp_server,
)
from emulators.providers.sftp.keys import public_key_to_openssh
from emulators.providers.sftp.sftp_proto import (
    SSH_FX_FAILURE,
    SSH_FX_NO_SUCH_FILE,
    SSH_FX_PERMISSION_DENIED,
    SSH_FXE_STATVFS_ST_RDONLY,
    SSH_FXF_APPEND,
    SSH_FXF_CREAT,
    SSH_FXF_EXCL,
    SSH_FXF_READ,
    SSH_FXF_TRUNC,
    SSH_FXF_WRITE,
)
from emulators.testing.helpers import bearer, mint

SFTP_BASE = "https://api.sftp.halcyonadvisory.example"
FS_BASE = "https://fs.halcyonadvisory.example"
API_KEY_HEADERS = {"X-SFTPGO-API-KEY": "sftpgo_test_key_local"}


async def test_ssh_password_auth_and_failure_states(make_hub) -> None:
    hub = make_hub("sftp")
    async with sftp_server(hub, port=0) as info:
        # 1. Valid password auth
        async with await SftpClient.connect(
            info.host, info.port, username="maya.chen", password="halcyon"
        ) as sftp:
            assert sftp.server_banner == b"SSH-2.0-EmulatorsSFTP_1.0"
            assert sftp.sftp_version == 3
            assert sftp.sftp_extensions["posix-rename@openssh.com"] == "1"
            assert sftp.sftp_extensions["statvfs@openssh.com"] == "2"
            assert sftp.server_host_key_fingerprint == info.host_key_fingerprint
            assert await sftp.realpath(".") == "/"

        # 2. Wrong password -> SshAuthError + login_failed audit event
        with pytest.raises(SshAuthError):
            await SftpClient.connect(info.host, info.port, username="maya.chen", password="wrong")

        async with httpx.AsyncClient(transport=hub.async_transport()) as client:
            ev_resp = await client.get(
                f"{SFTP_BASE}/api/v2/events",
                params={"username": "maya.chen", "action": "login_failed"},
                headers=API_KEY_HEADERS,
            )
            assert ev_resp.status_code == 200
            assert len(ev_resp.json()) >= 1

            # 3. Disable user -> login rejected
            r = await client.put(
                f"{SFTP_BASE}/api/v2/users/arjun.mehta",
                json={"status": 0},
                headers=API_KEY_HEADERS,
            )
            assert r.status_code == 200

        with pytest.raises(SshAuthError):
            await SftpClient.connect(info.host, info.port, username="arjun.mehta", password="halcyon")

        # 4. Expiration date honored via ctx.clock
        exp_ms = int((hub.clock.now() + timedelta(minutes=10)).timestamp() * 1000)
        async with httpx.AsyncClient(transport=hub.async_transport()) as client:
            r = await client.put(
                f"{SFTP_BASE}/api/v2/users/maya.chen",
                json={"expiration_date": exp_ms},
                headers=API_KEY_HEADERS,
            )
            assert r.status_code == 200

        # Still valid before expiry
        async with await SftpClient.connect(
            info.host, info.port, username="maya.chen", password="halcyon"
        ) as sftp:
            assert await sftp.realpath("/") == "/"

        # Advance clock past expiration -> rejected
        hub.clock.advance(timedelta(minutes=15))
        with pytest.raises(SshAuthError):
            await SftpClient.connect(info.host, info.port, username="maya.chen", password="halcyon")


async def test_ssh_pubkey_auth_ed25519_rsa_and_unauthorized(make_hub) -> None:
    hub = make_hub("sftp")
    maya_ed = maya_test_ed25519_key(hub.seed)
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_pub_line = public_key_to_openssh(rsa_priv.public_key(), comment="arjun-rsa")
    unauth_ed = ed25519.Ed25519PrivateKey.generate()

    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        r = await client.put(
            f"{SFTP_BASE}/api/v2/users/arjun.mehta",
            json={"public_keys": [rsa_pub_line]},
            headers=API_KEY_HEADERS,
        )
        assert r.status_code == 200

    async with sftp_server(hub, port=0) as info:
        # 1. Seeded Ed25519 key on maya.chen (with PK_OK query phase)
        async with await SftpClient.connect(
            info.host,
            info.port,
            username="maya.chen",
            private_key=maya_ed,
            query_pubkey=True,
        ) as sftp:
            assert sftp.pk_query_accepted is True
            readme = await sftp.read_file("/README.txt")
            assert b"Maya Chen" in readme

        # 2. Registered RSA key on arjun.mehta (rsa-sha2-256, query + signed auth)
        async with await SftpClient.connect(
            info.host,
            info.port,
            username="arjun.mehta",
            private_key=rsa_priv,
            key_algorithm="rsa-sha2-256",
            query_pubkey=True,
        ) as sftp:
            assert sftp.pk_query_accepted is True
            assert await sftp.realpath(".") == "/"

        # 3. Unauthorized key rejected (both query and direct signed auth)
        with pytest.raises(SshAuthError):
            await SftpClient.connect(
                info.host, info.port, username="maya.chen", private_key=unauth_ed, query_pubkey=True
            )
        with pytest.raises(SshAuthError):
            await SftpClient.connect(
                info.host, info.port, username="maya.chen", private_key=unauth_ed, query_pubkey=False
            )

        # 4. auth_none reports available methods
        with pytest.raises(SshAuthError, match="password"):
            await SftpClient.connect(info.host, info.port, username="maya.chen")


async def test_kex_algorithms_and_ciphers(make_hub) -> None:
    hub = make_hub("sftp")
    async with sftp_server(hub, port=0) as info:
        # 1. curve25519-sha256 + ssh-ed25519 + aes256-ctr + hmac-sha2-256
        async with await SftpClient.connect(
            info.host,
            info.port,
            username="maya.chen",
            password="halcyon",
            kex_algorithms=["curve25519-sha256"],
            host_key_algorithms=["ssh-ed25519"],
            ciphers=["aes256-ctr"],
            macs=["hmac-sha2-256"],
        ) as sftp:
            assert sftp.negotiated is not None
            assert sftp.negotiated.kex == "curve25519-sha256"
            assert sftp.negotiated.host_key == "ssh-ed25519"
            assert await sftp.realpath("/") == "/"

        # 2. curve25519-sha256@libssh.org + aes128-ctr + hmac-sha1
        async with await SftpClient.connect(
            info.host,
            info.port,
            username="maya.chen",
            password="halcyon",
            kex_algorithms=["curve25519-sha256@libssh.org"],
            host_key_algorithms=["ssh-ed25519"],
            ciphers=["aes128-ctr"],
            macs=["hmac-sha1"],
        ) as sftp:
            assert sftp.negotiated is not None
            assert sftp.negotiated.kex == "curve25519-sha256@libssh.org"
            assert sftp.negotiated.cipher_c2s == "aes128-ctr"
            assert sftp.negotiated.mac_c2s == "hmac-sha1"
            assert len(await sftp.listdir("/")) >= 3

        # 3. diffie-hellman-group14-sha256 + rsa-sha2-256
        async with await SftpClient.connect(
            info.host,
            info.port,
            username="maya.chen",
            password="halcyon",
            kex_algorithms=["diffie-hellman-group14-sha256"],
            host_key_algorithms=["rsa-sha2-256"],
            ciphers=["aes256-ctr"],
            macs=["hmac-sha2-256"],
        ) as sftp:
            assert sftp.negotiated is not None
            assert sftp.negotiated.kex == "diffie-hellman-group14-sha256"
            assert sftp.negotiated.host_key == "rsa-sha2-256"
            data = await sftp.read_file("/shared/welcome.txt")
            assert b"Halcyon Advisory Group" in data


async def test_sftp_v3_full_operations_and_chroot_jail(make_hub) -> None:
    hub = make_hub("sftp")
    async with (
        sftp_server(hub, port=0) as info,
        await SftpClient.connect(info.host, info.port, username="maya.chen", password="halcyon") as sftp,
    ):
        # REALPATH & chroot escape clamping
        assert await sftp.realpath("") == "/"
        assert await sftp.realpath("/shared/../README.txt") == "/README.txt"
        escaped = await sftp.realpath("/../../etc/passwd")
        assert escaped == "/etc/passwd"
        with pytest.raises(SftpProtocolError) as exc_info:
            await sftp.stat("/../../etc/passwd")
        assert exc_info.value.status == SSH_FX_NO_SUCH_FILE

        # OPENDIR / READDIR / CLOSE with authentic ls -l longname & virtual folders
        root_entries = await sftp.listdir("/")
        names = {e.filename for e in root_entries}
        assert {"README.txt", "shared", "archive"}.issubset(names)
        readme_entry = next(e for e in root_entries if e.filename == "README.txt")
        assert readme_entry.longname.startswith("-rw-r-----")
        assert "maya.chen" in readme_entry.longname
        assert readme_entry.longname.endswith("README.txt")

        # Large chunked upload & download (> 64 KiB)
        big_payload = bytes(range(256)) * 300  # 76,800 bytes
        await sftp.write_file("/big.bin", big_payload, chunk_size=16384, permissions=0o640)
        assert await sftp.read_file("/big.bin", chunk_size=12000) == big_payload

        # Random-access offset write, O_APPEND, O_EXCL, O_TRUNC, FSTAT, FSETSTAT
        fh = await sftp.open("/random.dat", SSH_FXF_WRITE | SSH_FXF_CREAT | SSH_FXF_EXCL)
        await sftp.write(fh, 0, b"AAAA____CCCC")
        await sftp.write(fh, 4, b"BBBB")
        fst = await sftp.fstat(fh)
        assert fst.size == 12
        await sftp.fsetstat(fh, permissions=0o600, atime=1700000000, mtime=1700000100)
        await sftp.close(fh)
        assert await sftp.read_file("/random.dat") == b"AAAABBBBCCCC"

        # O_EXCL on existing file fails
        with pytest.raises(SftpProtocolError) as excl_err:
            await sftp.open("/random.dat", SSH_FXF_WRITE | SSH_FXF_CREAT | SSH_FXF_EXCL)
        assert excl_err.value.status == SSH_FX_FAILURE

        # O_APPEND appends to end regardless of offset
        ah = await sftp.open("/random.dat", SSH_FXF_WRITE | SSH_FXF_APPEND)
        await sftp.write(ah, 0, b"DDDD")
        await sftp.close(ah)
        assert await sftp.read_file("/random.dat") == b"AAAABBBBCCCCDDDD"

        # SETSTAT truncate + chmod + utimes
        await sftp.setstat("/random.dat", size=8, permissions=0o644, atime=1710000000, mtime=1710000200)
        st = await sftp.stat("/random.dat")
        assert st.size == 8
        assert (st.permissions or 0) & 0o777 == 0o644
        assert st.mtime == 1710000200
        assert await sftp.read_file("/random.dat") == b"AAAABBBB"

        # O_TRUNC truncates existing file
        th = await sftp.open("/random.dat", SSH_FXF_WRITE | SSH_FXF_TRUNC)
        await sftp.write(th, 0, b"ZZ")
        await sftp.close(th)
        assert await sftp.read_file("/random.dat") == b"ZZ"

        # Read past EOF returns b""
        rh = await sftp.open("/random.dat", SSH_FXF_READ)
        assert await sftp.read(rh, 100, 32) == b""
        await sftp.close(rh)

        # MKDIR / RMDIR / REMOVE
        await sftp.mkdir("/work", permissions=0o750)
        await sftp.write_file("/work/a.txt", b"first")
        await sftp.write_file("/work/b.txt", b"second")

        # Standard SFTP v3 RENAME fails when target exists
        with pytest.raises(SftpProtocolError) as ren_err:
            await sftp.rename("/work/a.txt", "/work/b.txt")
        assert ren_err.value.status == SSH_FX_FAILURE

        # posix-rename@openssh.com atomically overwrites existing target
        await sftp.posix_rename("/work/a.txt", "/work/b.txt")
        assert await sftp.read_file("/work/b.txt") == b"first"
        with pytest.raises(SftpProtocolError) as gone_err:
            await sftp.stat("/work/a.txt")
        assert gone_err.value.status == SSH_FX_NO_SUCH_FILE

        # Standard RENAME to non-existent destination succeeds
        await sftp.rename("/work/b.txt", "/work/c.txt")
        assert await sftp.read_file("/work/c.txt") == b"first"

        # SYMLINK / READLINK / LSTAT vs STAT
        await sftp.symlink("/work/c.txt", "/work/link-to-c")
        assert await sftp.readlink("/work/link-to-c") == "/work/c.txt"
        lst = await sftp.lstat("/work/link-to-c")
        assert _stat.S_ISLNK(lst.permissions or 0)
        fst_target = await sftp.stat("/work/link-to-c")
        assert _stat.S_ISREG(fst_target.permissions or 0)
        assert fst_target.size == 5

        await sftp.remove("/work/link-to-c")
        await sftp.remove("/work/c.txt")
        await sftp.rmdir("/work")

        # statvfs@openssh.com on writable root vs read-only /archive
        sv_root = await sftp.statvfs("/")
        assert sv_root.bsize == 4096
        assert (sv_root.flag & SSH_FXE_STATVFS_ST_RDONLY) == 0
        sv_arch = await sftp.statvfs("/archive")
        assert (sv_arch.flag & SSH_FXE_STATVFS_ST_RDONLY) == SSH_FXE_STATVFS_ST_RDONLY


async def test_sftp_permissions_readonly_archive_and_quota(make_hub) -> None:
    hub = make_hub("sftp")
    async with sftp_server(hub, port=0) as info:
        # 1. partner-ro can list & download, denied on all writes
        async with await SftpClient.connect(
            info.host, info.port, username="partner-ro", password="partner-ro"
        ) as partner:
            entries = {e.filename for e in await partner.listdir("/")}
            assert "Q3-Logistics-Summary.txt" in entries
            assert "archive" in entries
            summary = await partner.read_file("/Q3-Logistics-Summary.txt")
            assert b"Northwind Logistics" in summary

            with pytest.raises(SftpProtocolError) as up_err:
                await partner.write_file("/blocked.txt", b"nope")
            assert up_err.value.status == SSH_FX_PERMISSION_DENIED

            with pytest.raises(SftpProtocolError) as del_err:
                await partner.remove("/Q3-Logistics-Summary.txt")
            assert del_err.value.status == SSH_FX_PERMISSION_DENIED

            with pytest.raises(SftpProtocolError) as mk_err:
                await partner.mkdir("/newdir")
            assert mk_err.value.status == SSH_FX_PERMISSION_DENIED

        # 2. maya.chen can read lazy world documents from /archive, cannot write to /archive
        async with await SftpClient.connect(
            info.host, info.port, username="maya.chen", password="halcyon"
        ) as maya:
            arch_dirs = await maya.listdir("/archive")
            assert len(arch_dirs) >= 1
            # Walk down to find a seeded world document and read its lazy rendered bytes
            found_bytes = b""
            for d in arch_dirs:
                sub = await maya.listdir(f"/archive/{d.filename}")
                for item in sub:
                    if _stat.S_ISREG(item.attrs.permissions or 0):
                        found_bytes = await maya.read_file(f"/archive/{d.filename}/{item.filename}")
                        break
                    if _stat.S_ISDIR(item.attrs.permissions or 0):
                        nested = await maya.listdir(f"/archive/{d.filename}/{item.filename}")
                        for nitem in nested:
                            if _stat.S_ISREG(nitem.attrs.permissions or 0):
                                found_bytes = await maya.read_file(
                                    f"/archive/{d.filename}/{item.filename}/{nitem.filename}"
                                )
                                break
                    if found_bytes:
                        break
                if found_bytes:
                    break
            assert len(found_bytes) > 0

            with pytest.raises(SftpProtocolError) as ro_err:
                await maya.write_file("/archive/attempt.txt", b"ro")
            assert ro_err.value.status == SSH_FX_PERMISSION_DENIED

            # 3. Quota enforcement
            async with httpx.AsyncClient(transport=hub.async_transport()) as client:
                await client.put(
                    f"{SFTP_BASE}/api/v2/users/maya.chen",
                    json={"quota_size": 256},
                    headers=API_KEY_HEADERS,
                )
            with pytest.raises(SftpProtocolError) as q_err:
                await maya.write_file("/too-big.bin", b"X" * 512)
            assert q_err.value.status == SSH_FX_FAILURE


async def test_live_sessions_disconnect_and_host_key_rotation(make_hub) -> None:
    hub = make_hub("sftp")
    async with sftp_server(hub, port=0) as info:
        original_fp = info.host_key_fingerprint
        sftp = await SftpClient.connect(info.host, info.port, username="maya.chen", password="halcyon")
        try:
            async with httpx.AsyncClient(transport=hub.async_transport()) as client:
                status_resp = await client.get(f"{SFTP_BASE}/api/v2/status", headers=API_KEY_HEADERS)
                assert status_resp.status_code == 200
                assert status_resp.json()["services"]["sftp"]["is_active"] is True
                assert status_resp.json()["active_connections"] >= 1

                conns = (await client.get(f"{SFTP_BASE}/api/v2/connections", headers=API_KEY_HEADERS)).json()
                assert len(conns) == 1
                assert conns[0]["username"] == "maya.chen"
                assert conns[0]["protocol"] == "SFTP"

                # Forcibly close the live session via REST API
                del_resp = await client.delete(
                    f"{SFTP_BASE}/api/v2/connections/{conns[0]['id']}", headers=API_KEY_HEADERS
                )
                assert del_resp.status_code == 200

            # Subsequent SFTP operation on the disconnected client fails
            with pytest.raises((ConnectionError, asyncio.IncompleteReadError)):
                await sftp.realpath("/")
        finally:
            await sftp.close_connection()

        # Host key rotation changes presented fingerprint, and hub.reset() restores it
        async with httpx.AsyncClient(transport=hub.async_transport()) as client:
            rot = await client.post(f"{SFTP_BASE}/_emulator/actions/rotate_host_key", json={})
            assert rot.status_code == 200
            new_fp = rot.json()["ed25519"]["fingerprint_sha256"]
            assert new_fp != original_fp

        async with await SftpClient.connect(
            info.host, info.port, username="maya.chen", password="halcyon"
        ) as sftp2:
            assert sftp2.server_host_key_fingerprint == new_fp

        hub.reset()
        async with await SftpClient.connect(
            info.host, info.port, username="maya.chen", password="halcyon"
        ) as sftp3:
            assert sftp3.server_host_key_fingerprint == original_fp


async def test_cross_hub_filesystem_bridge_live(make_hub) -> None:
    hub = make_hub("filesystem", "sftp")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        fs_admin_tok = await mint(client, FS_BASE, app_only=True)

        # Mount filesystem's /mnt/world into SFTP virtual folder /world-fs via control-plane action
        mnt_resp = await client.post(
            f"{SFTP_BASE}/_emulator/actions/mount_filesystem",
            json={
                "source_path": "/mnt/world",
                "folder_name": "world-fs",
                "virtual_path": "/world-fs",
                "users": ["maya.chen"],
            },
        )
        assert mnt_resp.status_code == 200
        assert mnt_resp.json()["folder"]["source_provider"] == "filesystem"

        # Write a file via filesystem HTTP REST API
        put_resp = await client.put(
            f"{FS_BASE}/v1/files/mnt/world/from-filesystem.txt",
            content=b"hello from filesystem REST API",
            headers=bearer(fs_admin_tok),
        )
        assert put_resp.status_code in (200, 201)

        # Read it live over SFTP TCP AND write back over SFTP TCP
        async with (
            sftp_server(hub, port=0) as info,
            await SftpClient.connect(info.host, info.port, username="maya.chen", password="halcyon") as sftp,
        ):
            entries = {e.filename for e in await sftp.listdir("/world-fs")}
            assert "from-filesystem.txt" in entries
            content = await sftp.read_file("/world-fs/from-filesystem.txt")
            assert content == b"hello from filesystem REST API"

            await sftp.write_file("/world-fs/from-sftp.txt", b"uploaded over SFTP TCP!")

        # Verify the SFTP upload appears live in filesystem HTTP REST API
        get_resp = await client.get(
            f"{FS_BASE}/v1/files/mnt/world/from-sftp.txt",
            headers=bearer(fs_admin_tok),
        )
        assert get_resp.status_code == 200
        assert get_resp.content == b"uploaded over SFTP TCP!"


async def test_cross_hub_share_filesystem_setting() -> None:
    hub = EmulatorHub(
        providers=["filesystem", "sftp"],
        anchor="2026-10-16",
        webhook_mode="sync",
        settings={"sftp": {"SHARE_FILESYSTEM": "1"}},
    )
    async with (
        sftp_server(hub, port=0) as info,
        await SftpClient.connect(info.host, info.port, username="maya.chen", password="halcyon") as sftp,
    ):
        root_names = {e.filename for e in await sftp.listdir("/")}
        assert "filesystem" in root_names
        fs_entries = await sftp.listdir("/filesystem")
        assert len(fs_entries) >= 1


async def test_system_ssh_banner_handshake_if_available(make_hub) -> None:
    ssh_bin = shutil.which("ssh")
    if not ssh_bin:
        pytest.skip("System ssh binary not available")
    hub = make_hub("sftp")
    async with sftp_server(hub, port=0) as info:
        proc = await asyncio.create_subprocess_exec(
            ssh_bin,
            "-vv",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "PreferredAuthentications=none",
            "-o",
            "ConnectTimeout=5",
            "-p",
            str(info.port),
            f"maya.chen@{info.host}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _out, err = await asyncio.wait_for(proc.communicate(), timeout=10)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            pytest.skip("System ssh command timed out in this environment")
        stderr_text = err.decode("utf-8", errors="replace")
        assert "EmulatorsSFTP_1.0" in stderr_text
