"""Opt-in loopback MLLP adapter for applications that send framed HL7v2 over TCP."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx

from emulators.core.hub import EmulatorHub

from . import DEFAULT_STORE
from .hl7 import acknowledge

START = b"\x0b"
END = b"\x1c\r"


@asynccontextmanager
async def mllp_server(hub: EmulatorHub, token: str, *, port: int = 0) -> AsyncIterator[int]:
    """Keep the listener and all accepted connections within the lifetime of the test."""
    ctx = hub.context("healthcare")
    parent = ctx.setting("STORE") or DEFAULT_STORE
    connections: set[asyncio.Task[None]] = set()
    # Use the existing HTTP boundary so auth, journalling, faults and resets apply to TCP clients too.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway),
        base_url="https://healthcare.googleapis.com",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while await reader.readexactly(1) == START:
                    raw = (await reader.readuntil(END))[: -len(END)]
                    response = await client.post(
                        f"/v1/{parent}/messages:ingest",
                        json={"message": {"data": base64.b64encode(raw).decode()}},
                    )
                    if response.is_success:
                        ack = base64.b64decode(response.json()["hl7Ack"])
                    else:
                        ack = base64.b64decode(acknowledge(ctx, raw, "AE"))
                    writer.write(START + ack.rstrip(b"\r") + b"\r" + END)
                    await writer.drain()
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                pass
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()

        def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.create_task(serve(reader, writer))
            connections.add(task)
            task.add_done_callback(connections.discard)

        server = await asyncio.start_server(connected, "127.0.0.1", port, limit=4 * 1024 * 1024)
        try:
            yield server.sockets[0].getsockname()[1]
        finally:
            server.close()
            for task in connections:
                task.cancel()
            await asyncio.gather(*connections, return_exceptions=True)
            await server.wait_closed()
