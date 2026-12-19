"""Loopback Telnet listeners sharing the hub's clinical API and its control plane."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx

from emulators.core.hub import EmulatorHub

from . import tn3270, tn5250
from .panel_session import PanelSession
from .telnet import TelnetConnection

_CODECS = {"3270": tn3270, "5250": tn5250}


@asynccontextmanager
async def lis_terminal_server(
    hub: EmulatorHub, mode: str, *, port: int = 0, idle_timeout: float = 900, max_clients: int = 32
) -> AsyncIterator[int]:
    """Serve one protocol on loopback only. Telnet carries unencrypted test data."""
    if "lis" not in hub.providers:
        raise ValueError("Native terminals require the lis provider")
    if mode not in _CODECS or idle_timeout <= 0 or max_clients <= 0:
        raise ValueError("Expected 3270 or 5250 and positive connection limits")
    codec = _CODECS[mode]
    clients: set[asyncio.Task[None]] = set()
    closing = False

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        wire = TelnetConnection(reader, writer, mode)
        try:
            async with asyncio.timeout(min(15, idle_timeout)):
                await wire.negotiate()
            # Each operator has a private credential and HTTP session. Do not forward
            # credentials between terminals, even when the host and mode match.
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=hub.gateway, raise_app_exceptions=False),
                base_url="https://api.lis.halcyonadvisory.example",
            ) as client:
                session = PanelSession(client, mode)
                panel = session.initial()
                while panel is not None:
                    async with asyncio.timeout(idle_timeout):
                        # Redisplay after an unrecognized read to unlock the keyboard.
                        # Close after repeated rejections to avoid a client error loop.
                        for _ in range(2):
                            await wire.write_record(codec.encode(panel))
                            aid = codec.decode(await wire.read_record())
                            if aid is not None:
                                panel = await session.handle(aid)
                                break
                        else:
                            return
        except (OSError, EOFError, ValueError, httpx.HTTPError):
            # Never log the incoming record. Sign-on input may contain a key.
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if closing or len(clients) >= max_clients:
            writer.close()
            return
        task = asyncio.create_task(serve(reader, writer))
        clients.add(task)
        task.add_done_callback(clients.discard)

    server = await asyncio.start_server(connected, "127.0.0.1", port)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        closing = True
        server.close()
        active = list(clients)
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        await server.wait_closed()
