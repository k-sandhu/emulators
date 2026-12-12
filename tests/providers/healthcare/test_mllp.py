from __future__ import annotations

import asyncio
import base64
from typing import Any

from emulators.providers.healthcare.mllp import mllp_server
from emulators.testing.helpers import bearer, mint


async def test_mllp_tcp_to_message_store(make_client: Any) -> None:
    host = "https://healthcare.googleapis.com"
    path = "/v1/projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main/messages"
    raw = b"MSH|^~\\&|LAB|TOR|CHART|HQ|20261016000000||ORU^R01|R15|T|2.5\rPID|1||p018^^^^MRN\r"
    async with make_client("healthcare") as c, asyncio.timeout(10):
        token = await mint(c, host)
        async with mllp_server(c.hub, token) as port:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                writer.write(b"\x0b" + raw[:25])
                await writer.drain()
                writer.write(raw[25:] + b"\x1c\r\x0bPID|1\r\x1c\r")
                await writer.drain()
                result = await reader.readuntil(b"\x1c\r")
                assert result.startswith(b"\x0bMSH|") and result.endswith(b"MSA|AA|R15\r\x1c\r")
                assert b"MSA|AR|" in await reader.readuntil(b"\x1c\r")
                query = {"filter": 'message_type = "ORU"', "view": "RAW_ONLY"}
                response = await c.get(host + path, params=query, headers=bearer(token))
                assert base64.b64decode(response.json()["hl7V2Messages"][0]["data"]) == raw
                await c.post(host + "/_emulator/reset")
                writer.write(b"\x0b" + raw + b"\x1c\r")
                await writer.drain()
                assert b"MSA|AE|R15" in await reader.readuntil(b"\x1c\r")
            finally:
                writer.close()
                await writer.wait_closed()
