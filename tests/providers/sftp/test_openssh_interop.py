"""Live wire-compatibility proof driving the system OpenSSH ``sftp`` binary against our TCP server."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from emulators.core.hub import EmulatorHub
from emulators.providers.sftp.keys import maya_test_ed25519_key
from emulators.providers.sftp.server import sftp_server

SFTP_BIN = shutil.which("sftp")


@pytest.mark.skipif(SFTP_BIN is None, reason="OpenSSH sftp client binary not installed on host")
@pytest.mark.asyncio
async def test_real_openssh_sftp_client_full_roundtrip(tmp_path: Path) -> None:
    """Prove RFC 4251-4254 SSH-2.0 crypto + SFTP v3 framing using the real OS OpenSSH ``sftp`` CLI."""
    hub = EmulatorHub(providers=["sftp", "filesystem"], anchor="2026-10-16")
    priv = maya_test_ed25519_key(hub.seed)
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    )

    key_file = tmp_path / "maya_ed25519"
    key_file.write_bytes(pem)
    if os.name == "nt":
        user = os.environ.get("USERNAME", "")
        acl_proc = await asyncio.create_subprocess_exec(
            "icacls",
            str(key_file),
            "/inheritance:r",
            "/grant:r",
            f"{user}:(R)",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await acl_proc.wait()
    else:
        key_file.chmod(0o600)

    upload_src = tmp_path / "manifest.csv"
    payload = "order_id,sku,qty\nFO-1001,HAG-KIT-001,12\n"
    upload_src.write_text(payload, encoding="utf-8")
    download_dst = tmp_path / "downloaded.csv"

    src_s = str(upload_src).replace("\\", "/")
    dst_s = str(download_dst).replace("\\", "/")
    batch = tmp_path / "batch.sftp"
    batch.write_text(
        "pwd\n"
        "ls -la\n"
        "mkdir openssh_verified\n"
        f'put "{src_s}" openssh_verified/manifest.csv\n'
        "rename openssh_verified/manifest.csv openssh_verified/manifest_v2.csv\n"
        f'get openssh_verified/manifest_v2.csv "{dst_s}"\n'
        "chmod 640 openssh_verified/manifest_v2.csv\n"
        "ls -la openssh_verified\n"
        "rm openssh_verified/manifest_v2.csv\n"
        "rmdir openssh_verified\n",
        encoding="utf-8",
    )

    out_file = tmp_path / "stdout.txt"
    err_file = tmp_path / "stderr.txt"
    known_hosts = "NUL" if os.name == "nt" else "/dev/null"

    async with sftp_server(hub, port=0) as info:
        cmd = [
            str(SFTP_BIN),
            "-i",
            str(key_file),
            "-P",
            str(info.port),
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            f"UserKnownHostsFile={known_hosts}",
            "-o",
            "BatchMode=yes",
            "-b",
            str(batch),
            "maya.chen@127.0.0.1",
        ]
        with out_file.open("wb") as fo, err_file.open("wb") as fe:
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=fo, stderr=fe)
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=20)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                pytest.fail(f"OpenSSH sftp timed out; stderr:\n{err_file.read_text(errors='replace')}")

    stdout = out_file.read_text(errors="replace")
    stderr = err_file.read_text(errors="replace")
    assert rc == 0, f"OpenSSH sftp failed (rc={rc}):\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    assert "Remote working directory: /" in stdout
    assert "README.txt" in stdout
    assert "manifest_v2.csv" in stdout
    assert download_dst.read_text(encoding="utf-8") == payload
