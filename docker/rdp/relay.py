"""Delay the local xrdp byte stream without terminating TLS or inspecting user input."""

from __future__ import annotations

import asyncio
import os
import random
import signal
from contextlib import suppress
from functools import partial


async def forward(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, latency_ms: int, jitter_ms: int
) -> None:
    """Pipeline chunks in order so latency does not multiply with the size of a frame."""
    queue: asyncio.Queue[tuple[float, bytes]] = asyncio.Queue(maxsize=32)
    loop = asyncio.get_running_loop()

    async def receive() -> None:
        while True:
            try:
                data = await reader.read(65536)
            except OSError:
                data = b""
            delay = max(0, latency_ms + random.randint(-jitter_ms, jitter_ms))
            await queue.put((loop.time() + delay / 1000, data))
            if not data:
                return

    task = asyncio.create_task(receive())
    try:
        while True:
            due, data = await queue.get()
            if not data:
                return
            await asyncio.sleep(max(0, due - loop.time()))
            writer.write(data)
            await writer.drain()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class Relay:
    def __init__(self, latency_ms: int, jitter_ms: int, disconnect_ms: int, *, port: int = 3390) -> None:
        if min(latency_ms, jitter_ms, disconnect_ms) < 0:
            raise ValueError("RDP delays must be nonnegative milliseconds")
        self.port = port
        self.latency_ms = latency_ms
        self.jitter_ms = jitter_ms
        self.disconnect_ms = disconnect_ms
        self.clients: set[asyncio.StreamWriter] = set()

    def disconnect(self) -> None:
        for client in self.clients:
            client.close()

    async def handle(self, reader: asyncio.StreamReader, client: asyncio.StreamWriter) -> None:
        self.clients.add(client)
        try:
            upstream, server = await asyncio.open_connection("127.0.0.1", self.port)
            pipe = partial(forward, latency_ms=self.latency_ms, jitter_ms=self.jitter_ms)
            tasks = [asyncio.create_task(pipe(reader, server)), asyncio.create_task(pipe(upstream, client))]
            try:
                await asyncio.wait(
                    tasks, timeout=self.disconnect_ms / 1000 or None, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                server.close()
        except OSError:
            # xrdp may still be starting, or shutting down during a restart.
            pass
        finally:
            self.clients.discard(client)
            client.close()


async def main() -> None:
    relay = Relay(*(int(os.getenv(f"RDP_{key}_MS", "0")) for key in ("LATENCY", "JITTER", "DISCONNECT")))
    asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, relay.disconnect)
    async with await asyncio.start_server(relay.handle, "0.0.0.0", 3389) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
