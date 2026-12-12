"""Opt-in loopback async TCP SSH2/SFTP v3 server adapter and live session registry."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from .keys import (
    host_ed25519_key,
    host_rsa_key,
    public_key_to_openssh,
    public_key_to_ssh_blob,
    ssh_fingerprint_sha256,
)
from .ssh import SshServerSession

if TYPE_CHECKING:
    from emulators.core.hub import EmulatorHub
    from emulators.core.provider import ProviderContext
    from emulators.core.store import Store


@dataclass(frozen=True, slots=True)
class SftpServerInfo:
    """Connection details yielded by :func:`sftp_server`."""

    host: str
    port: int
    host_key_fingerprint: str
    ed25519_public_key: str
    rsa_public_key: str


class _RuntimeRegistry:
    def __init__(self) -> None:
        self.sessions: dict[str, SshServerSession] = {}
        self.listener_count: int = 0
        self._seq: int = 0

    def next_session_id(self) -> str:
        self._seq += 1
        return f"sftp-conn-{self._seq}"


_REGISTRIES: WeakKeyDictionary[Store, _RuntimeRegistry] = WeakKeyDictionary()


def _registry(ctx: ProviderContext) -> _RuntimeRegistry:
    reg = _REGISTRIES.get(ctx.store)
    if reg is None:
        reg = _RuntimeRegistry()
        _REGISTRIES[ctx.store] = reg
    return reg


def active_sessions(ctx: ProviderContext) -> list[dict[str, Any]]:
    return [sess.summary() for sess in list(_registry(ctx).sessions.values())]


def has_active_listener(ctx: ProviderContext) -> bool:
    return _registry(ctx).listener_count > 0


async def disconnect_session(ctx: ProviderContext, conn_id: str) -> bool:
    sess = _registry(ctx).sessions.get(conn_id)
    if sess is None:
        return False
    await sess.force_close("Disconnected via API")
    return True


async def disconnect_all_sessions(ctx: ProviderContext, *, username: str | None = None) -> int:
    targets = [
        sess
        for sess in list(_registry(ctx).sessions.values())
        if username is None or sess.username == username
    ]
    for sess in targets:
        await sess.force_close("Disconnected by emulator action")
    return len(targets)


def current_host_keys_info(ctx: ProviderContext) -> dict[str, Any]:
    """Return current Ed25519 and RSA host keys and SHA-256 fingerprints."""
    gen = int(ctx.store.meta.get("sftp_host_key_gen", 0))
    ed_priv = host_ed25519_key(ctx.hub.seed, gen)
    _, ed_blob = public_key_to_ssh_blob(ed_priv.public_key())
    ed_pub = public_key_to_openssh(ed_priv.public_key(), comment="sftp.halcyonadvisory.example")
    ed_fp = ssh_fingerprint_sha256(ed_blob)

    rsa_priv = host_rsa_key(ctx.hub.seed, gen)
    _, rsa_blob = public_key_to_ssh_blob(rsa_priv.public_key())
    rsa_pub = public_key_to_openssh(rsa_priv.public_key(), comment="sftp.halcyonadvisory.example")
    rsa_fp = ssh_fingerprint_sha256(rsa_blob)

    return {
        "generation": gen,
        "ed25519": {"algorithm": "ssh-ed25519", "public_key": ed_pub, "fingerprint_sha256": ed_fp},
        "rsa": {"algorithm": "ssh-rsa", "public_key": rsa_pub, "fingerprint_sha256": rsa_fp},
    }


@asynccontextmanager
async def sftp_server(
    hub: EmulatorHub,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> AsyncIterator[SftpServerInfo]:
    """Run an opt-in loopback SSH2 + SFTP v3 TCP server bound to ``hub``'s ``sftp`` provider."""
    ctx = hub.context("sftp")
    reg = _registry(ctx)
    tasks: set[asyncio.Task[None]] = set()

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        remote_addr = f"{peer[0]}:{peer[1]}" if isinstance(peer, tuple) and len(peer) >= 2 else "127.0.0.1:0"
        conn_id = reg.next_session_id()
        session = SshServerSession(ctx, conn_id, reader, writer, remote_addr=remote_addr)
        reg.sessions[conn_id] = session
        try:
            await session.run()
        finally:
            reg.sessions.pop(conn_id, None)

    def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(handle_client(reader, writer))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    server = await asyncio.start_server(connected, host, port, limit=4 * 1024 * 1024)
    reg.listener_count += 1
    try:
        sock = server.sockets[0]
        bound_host, bound_port = sock.getsockname()[:2]
        hk = current_host_keys_info(ctx)
        yield SftpServerInfo(
            host=str(bound_host),
            port=int(bound_port),
            host_key_fingerprint=str(hk["ed25519"]["fingerprint_sha256"]),
            ed25519_public_key=str(hk["ed25519"]["public_key"]),
            rsa_public_key=str(hk["rsa"]["public_key"]),
        )
    finally:
        reg.listener_count = max(0, reg.listener_count - 1)
        server.close()
        for sess in list(reg.sessions.values()):
            with suppress(Exception):
                await sess.force_close("Server shutting down")
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await server.wait_closed()
