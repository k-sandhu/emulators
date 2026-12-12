"""Stdio JSON-RPC 2.0 transport runner for ``emulators mcp <provider>``."""

from __future__ import annotations

import asyncio
import json
import sys
from typing import TextIO

from emulators.core.hub import EmulatorHub

from .registry import build_mcp_server


async def serve_stdio(
    provider: str,
    *,
    seed: str | None = None,
    anchor: str | None = None,
    user: str | None = None,
    remote_url: str | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run an MCP 2025-03-26 stdio server loop for ``provider``."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    hub = EmulatorHub(providers=[provider], seed=seed, anchor=anchor)
    ctx = hub.context(provider)
    server = build_mcp_server(provider, hub, ctx, user=user, remote_base_url=remote_url)
    try:
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: invalid JSON."},
                }
                out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue
            reply = await server.handle_message(msg)
            if reply is not None:
                out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out_stream.flush()
    finally:
        await server.aclose()
    return 0


def run_stdio_sync(
    provider: str,
    *,
    seed: str | None = None,
    anchor: str | None = None,
    user: str | None = None,
    remote_url: str | None = None,
) -> int:
    return asyncio.run(
        serve_stdio(
            provider,
            seed=seed,
            anchor=anchor,
            user=user,
            remote_url=remote_url,
        )
    )
