"""Opt-in loopback MLLP TCP adapter routing framed HL7v2 messages through ``POST /v1/hl7/inbound``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx

from emulators.core.hub import EmulatorHub

from .hl7 import build_ack

START = b"\x0b"
END = b"\x1c\r"


@asynccontextmanager
async def lis_mllp_server(hub: EmulatorHub, token: str, *, port: int = 0) -> AsyncIterator[int]:
    """Run an in-process loopback MLLP TCP listener for the lifetime of an async context."""
    ctx = hub.context("lis")
    connections: set[asyncio.Task[None]] = set()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway),
        base_url="https://api.lis.halcyonadvisory.example",
        headers={"Authorization": f"Bearer {token}", "Accept": "text/plain"},
    ) as client:

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while await reader.readexactly(1) == START:
                    raw = (await reader.readuntil(END))[: -len(END)]
                    response = await client.post(
                        "/v1/hl7/inbound",
                        content=raw,
                        headers={"Content-Type": "text/plain"},
                    )
                    if response.is_success:
                        ack_bytes = response.content
                    else:
                        ack_bytes = build_ack(
                            ctx,
                            raw.decode("utf-8", errors="replace"),
                            "AE",
                            f"HTTP {response.status_code}",
                        ).encode("utf-8")
                    writer.write(START + ack_bytes.rstrip(b"\r") + b"\r" + END)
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
