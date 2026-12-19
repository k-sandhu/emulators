"""Unit and loopback TCP tests for RFC 854 TN3270 / TN5250 telnet framing and negotiation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import cast

import pytest

from emulators.providers.lis.telnet import (
    DO,
    DONT,
    EOR,
    IAC,
    NOP,
    OPT_BINARY,
    OPT_ECHO,
    OPT_EOR,
    OPT_NEW_ENV,
    OPT_SGA,
    OPT_TN3270E,
    OPT_TTYPE,
    SB,
    SE,
    TTYPE_IS,
    TTYPE_SEND,
    WILL,
    WONT,
    TelnetConnection,
)


def _cmd(*parts: int) -> bytes:
    return bytes((IAC, *parts))


def _ttype_is(name: bytes) -> bytes:
    return bytes((IAC, SB, OPT_TTYPE, TTYPE_IS)) + name + bytes((IAC, SE))


class _MemoryWriter:
    """Minimal StreamWriter test double capturing bytes written by TelnetConnection."""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self._closing = False

    def write(self, data: bytes | bytearray | memoryview) -> None:
        if self._closing:
            raise ConnectionResetError("writer closed")
        self.buffer.extend(data)

    async def drain(self) -> None:
        if self._closing:
            raise ConnectionResetError("writer closed")

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        self._closing = True

    async def wait_closed(self) -> None:
        return None


def _memory_pair(
    wire: bytes,
    mode: str = "3270",
    *,
    eof: bool = True,
    max_record_size: int = 65_536,
    max_subneg_size: int = 1_024,
    max_negotiation_steps: int = 128,
    max_control_per_record: int = 64,
    read_chunk_size: int = 4_096,
) -> tuple[TelnetConnection, _MemoryWriter]:
    reader = asyncio.StreamReader()
    if wire:
        reader.feed_data(wire)
    if eof:
        reader.feed_eof()
    writer = _MemoryWriter()
    conn = TelnetConnection(
        reader,
        cast(asyncio.StreamWriter, writer),
        mode,
        max_record_size=max_record_size,
        max_subneg_size=max_subneg_size,
        max_negotiation_steps=max_negotiation_steps,
        max_control_per_record=max_control_per_record,
        read_chunk_size=read_chunk_size,
    )
    return conn, writer


type _Endpoint = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@asynccontextmanager
async def _tcp_pair() -> AsyncIterator[tuple[_Endpoint, _Endpoint]]:
    """Open a loopback TCP (server, client) endpoint pair."""
    accepted: asyncio.Future[_Endpoint] = asyncio.get_running_loop().create_future()

    def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not accepted.done():
            accepted.set_result((reader, writer))

    server = await asyncio.start_server(on_connect, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client_reader, client_writer = await asyncio.open_connection("127.0.0.1", port)
    server_reader, server_writer = await accepted
    try:
        yield (server_reader, server_writer), (client_reader, client_writer)
    finally:
        for w in (client_writer, server_writer):
            if not w.is_closing():
                w.close()
            with suppress(ConnectionError):
                await w.wait_closed()
        server.close()
        await server.wait_closed()


async def _drive_rfc_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    term_type: bytes,
    proactive: bytes = b"",
    refuse_do: set[int] | None = None,
    refuse_will: set[int] | None = None,
) -> list[tuple[int, int]]:
    """Simulate a real TN3270/TN5250 client responding to server telnet negotiation.

    Returns the list of (cmd, opt) commands received from the server during negotiation.
    """
    refuse_do = refuse_do or set()
    refuse_will = refuse_will or set()
    received: list[tuple[int, int]] = []
    if proactive:
        writer.write(proactive)
        await writer.drain()

    have_ttype_sent = False
    client_eor = False
    server_eor = False
    client_bin = False
    server_bin = False

    while not (have_ttype_sent and client_eor and server_eor and client_bin and server_bin):
        b = await reader.readexactly(1)
        if b[0] != IAC:
            continue
        cmd = (await reader.readexactly(1))[0]
        if cmd in (DO, DONT, WILL, WONT):
            opt = (await reader.readexactly(1))[0]
            received.append((cmd, opt))
            if cmd == DO:
                if opt in refuse_do:
                    writer.write(_cmd(WONT, opt))
                    await writer.drain()
                    return received
                if opt in (OPT_TTYPE, OPT_EOR, OPT_BINARY):
                    writer.write(_cmd(WILL, opt))
                    await writer.drain()
                    if opt == OPT_EOR:
                        client_eor = True
                    elif opt == OPT_BINARY:
                        client_bin = True
                else:
                    writer.write(_cmd(WONT, opt))
                    await writer.drain()
            elif cmd == WILL:
                if opt in refuse_will:
                    writer.write(_cmd(DONT, opt))
                    await writer.drain()
                    return received
                if opt in (OPT_EOR, OPT_BINARY):
                    writer.write(_cmd(DO, opt))
                    await writer.drain()
                    if opt == OPT_EOR:
                        server_eor = True
                    elif opt == OPT_BINARY:
                        server_bin = True
                else:
                    writer.write(_cmd(DONT, opt))
                    await writer.drain()
        elif cmd == SB:
            sub = bytearray()
            while True:
                ch = (await reader.readexactly(1))[0]
                if ch == IAC:
                    nxt = (await reader.readexactly(1))[0]
                    if nxt == SE:
                        break
                    if nxt == IAC:
                        sub.append(IAC)
                else:
                    sub.append(ch)
            if len(sub) >= 2 and sub[0] == OPT_TTYPE and sub[1] == TTYPE_SEND:
                writer.write(_ttype_is(term_type))
                await writer.drain()
                have_ttype_sent = True

    return received


# ---------------------------------------------------------------------------
# Constructor Validation
# ---------------------------------------------------------------------------


async def test_init_rejects_invalid_mode_and_limits() -> None:
    reader = asyncio.StreamReader()
    writer = cast(asyncio.StreamWriter, _MemoryWriter())

    with pytest.raises(ValueError, match="Unsupported telnet mode"):
        TelnetConnection(reader, writer, "vt100")
    with pytest.raises(ValueError, match="max_record_size"):
        TelnetConnection(reader, writer, "3270", max_record_size=0)
    with pytest.raises(ValueError, match="max_subneg_size"):
        TelnetConnection(reader, writer, "3270", max_subneg_size=0)
    with pytest.raises(ValueError, match="max_negotiation_steps"):
        TelnetConnection(reader, writer, "5250", max_negotiation_steps=0)
    with pytest.raises(ValueError, match="max_control_per_record"):
        TelnetConnection(reader, writer, "5250", max_control_per_record=-1)
    with pytest.raises(ValueError, match="read_chunk_size"):
        TelnetConnection(reader, writer, "3270", read_chunk_size=0)


# ---------------------------------------------------------------------------
# TN3270 & TN5250 Loopback Negotiation
# ---------------------------------------------------------------------------


async def test_basic_tn3270_negotiation_and_record_exchange() -> None:
    async with _tcp_pair() as ((s_reader, s_writer), (c_reader, c_writer)):
        conn = TelnetConnection(s_reader, s_writer, "3270")
        client_task = asyncio.create_task(_drive_rfc_client(c_reader, c_writer, term_type=b"IBM-3278-2-E"))
        term = await conn.negotiate()
        received = await client_task

        assert term == "IBM-3278-2-E"
        assert conn.terminal_type == "IBM-3278-2-E"
        # Never offer TN3270E; must negotiate TTYPE, EOR, and BINARY in both directions.
        assert (DO, OPT_TN3270E) not in received
        assert (DO, OPT_TTYPE) in received
        assert (DO, OPT_EOR) in received
        assert (WILL, OPT_EOR) in received
        assert (DO, OPT_BINARY) in received
        assert (WILL, OPT_BINARY) in received

        # Calling negotiate() again is idempotent.
        assert await conn.negotiate() == "IBM-3278-2-E"

        # Server -> client write_record doubles IAC and appends IAC EOR.
        payload = b"\xf5\xc3\x11\x40\x40\xff\x01\xff\xef\x00"
        await conn.write_record(payload)
        raw_from_server = await c_reader.readexactly(len(payload) + 2 + 2)
        assert raw_from_server == b"\xf5\xc3\x11\x40\x40\xff\xff\x01\xff\xff\xef\x00\xff\xef"

        # Client -> server read_record unescapes IAC IAC and strips IAC EOR.
        c_writer.write(b"\x7d\x5d\x7f\xff\xff\x11\xff\xef")
        await c_writer.drain()
        assert await conn.read_record() == b"\x7d\x5d\x7f\xff\x11"


async def test_tn3270_explicitly_declines_tn3270e_and_falls_back() -> None:
    async with _tcp_pair() as ((s_reader, s_writer), (c_reader, c_writer)):
        conn = TelnetConnection(s_reader, s_writer, "3270")
        proactive = (
            _cmd(WILL, OPT_TN3270E) + _cmd(DO, OPT_TN3270E) + bytes((IAC, SB, OPT_TN3270E, 2, 7, IAC, SE))
        )
        client_task = asyncio.create_task(
            _drive_rfc_client(
                c_reader,
                c_writer,
                term_type=b"IBM-3279-2-E",
                proactive=proactive,
            )
        )
        term = await conn.negotiate()
        received = await client_task

        assert term == "IBM-3279-2-E"
        assert (DONT, OPT_TN3270E) in received
        assert (WONT, OPT_TN3270E) in received
        assert (DO, OPT_TN3270E) not in received
        assert (WILL, OPT_TN3270E) not in received


async def test_tn5250_rfc1205_negotiation_and_unsupported_options_refused() -> None:
    async with _tcp_pair() as ((s_reader, s_writer), (c_reader, c_writer)):
        conn = TelnetConnection(s_reader, s_writer, "5250")
        proactive = (
            _cmd(WILL, OPT_NEW_ENV)
            + _cmd(DO, OPT_NEW_ENV)
            + _cmd(DO, OPT_SGA)
            + _cmd(WILL, OPT_ECHO)
            + _cmd(NOP)
        )
        client_task = asyncio.create_task(
            _drive_rfc_client(
                c_reader,
                c_writer,
                term_type=b"IBM-3179-2",
                proactive=proactive,
            )
        )
        term = await conn.negotiate()
        received = await client_task

        assert term == "IBM-3179-2"
        assert (DONT, OPT_NEW_ENV) in received
        assert (WONT, OPT_NEW_ENV) in received
        assert (WONT, OPT_SGA) in received
        assert (DONT, OPT_ECHO) in received
        assert (DO, OPT_EOR) in received
        assert (WILL, OPT_EOR) in received
        assert (DO, OPT_BINARY) in received
        assert (WILL, OPT_BINARY) in received

        c_writer.write(b"\x00\x0c\x12\xa0\x00\x00\x04\x00\x00\x03\x16\x0c\xff\xef")
        await c_writer.drain()
        assert await conn.read_record() == b"\x00\x0c\x12\xa0\x00\x00\x04\x00\x00\x03\x16\x0c"


async def test_client_early_option_offers_avoid_duplicate_requests() -> None:
    wire = (
        _cmd(WILL, OPT_EOR)
        + _cmd(DO, OPT_EOR)
        + _cmd(WILL, OPT_BINARY)
        + _cmd(DO, OPT_BINARY)
        + _cmd(WILL, OPT_TTYPE)
        + _ttype_is(b"IBM-5291-1\x00")
    )
    conn, writer = _memory_pair(wire, mode="5250")

    term = await conn.negotiate()
    assert term == "IBM-5291-1"

    sent = bytes(writer.buffer)
    # Each required option should be sent exactly once (no RFC 1143 loops).
    assert sent.count(_cmd(DO, OPT_TTYPE)) == 1
    assert sent.count(_cmd(DO, OPT_EOR)) == 1
    assert sent.count(_cmd(WILL, OPT_EOR)) == 1
    assert sent.count(_cmd(DO, OPT_BINARY)) == 1
    assert sent.count(_cmd(WILL, OPT_BINARY)) == 1


# ---------------------------------------------------------------------------
# Pipelining, Fragmentation, Escaping & Mid-Record Commands
# ---------------------------------------------------------------------------


async def test_pipelined_records_after_negotiation_are_preserved() -> None:
    wire = (
        _cmd(WILL, OPT_TTYPE)
        + _ttype_is(b"IBM-3278-2")
        + _cmd(WILL, OPT_EOR)
        + _cmd(DO, OPT_EOR)
        + _cmd(WILL, OPT_BINARY)
        + _cmd(DO, OPT_BINARY)
        + b"\x7d\x40\x40\xff\xff\xef\xff\xef"
        + b"\xf3\x5d\x7f\xff\xef"
    )
    conn, _ = _memory_pair(wire, mode="3270")

    assert await conn.negotiate() == "IBM-3278-2"
    assert await conn.read_record() == b"\x7d\x40\x40\xff\xef"
    assert await conn.read_record() == b"\xf3\x5d\x7f"


@pytest.mark.parametrize("chunk_size", [1, 2, 3])
async def test_fragmented_negotiation_and_records(chunk_size: int) -> None:
    wire = (
        _cmd(WILL, OPT_TN3270E)
        + _cmd(WILL, OPT_TTYPE)
        + _ttype_is(b"IBM-3278-2-E")
        + _cmd(WILL, OPT_EOR)
        + _cmd(DO, OPT_EOR)
        + _cmd(WILL, OPT_BINARY)
        + _cmd(DO, OPT_BINARY)
        + b"AB\xff\xffCD\xff\xef"
        + b"\xff\xff\xff\xef"
    )
    conn, writer = _memory_pair(wire, mode="3270", read_chunk_size=chunk_size)

    assert await conn.negotiate() == "IBM-3278-2-E"
    assert _cmd(DONT, OPT_TN3270E) in bytes(writer.buffer)
    assert await conn.read_record() == b"AB\xffCD"
    assert await conn.read_record() == b"\xff"


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"\xff",
        b"\xff\xff",
        b"\xff\xef",
        b"\xff\xef\xff\xff\x00\xef\xff",
        bytes(range(256)),
    ],
)
async def test_write_and_read_record_round_trip_all_bytes(payload: bytes) -> None:
    sink_conn, writer = _memory_pair(b"", mode="3270")
    await sink_conn.write_record(payload)

    framed = bytes(writer.buffer)
    assert framed.endswith(bytes((IAC, EOR)))
    assert framed == payload.replace(b"\xff", b"\xff\xff") + bytes((IAC, EOR))

    read_conn, _ = _memory_pair(framed, mode="3270", read_chunk_size=1)
    assert await read_conn.read_record() == payload


async def test_mid_record_control_commands_and_subneg_are_handled() -> None:
    wire = (
        b"\x7d\x40"
        + _cmd(NOP)
        + b"\x40"
        + _cmd(WILL, OPT_ECHO)
        + bytes((IAC, SB, OPT_NEW_ENV, 0, 1, IAC, IAC, 2, IAC, SE))
        + b"\x11\xff\xff"
        + _cmd(EOR)
    )
    conn, writer = _memory_pair(wire, mode="5250", read_chunk_size=2)

    assert await conn.read_record() == b"\x7d\x40\x40\x11\xff"
    assert bytes(writer.buffer) == _cmd(DONT, OPT_ECHO)


# ---------------------------------------------------------------------------
# Negotiation Refusals, Invalid Terminal Types & Mid-Session Option Disable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("refuse_do", "refuse_will"),
    [
        ({OPT_TTYPE}, set()),
        ({OPT_EOR}, set()),
        (set(), {OPT_EOR}),
        ({OPT_BINARY}, set()),
        (set(), {OPT_BINARY}),
    ],
)
async def test_negotiation_refusal_raises_value_error(
    refuse_do: set[int],
    refuse_will: set[int],
) -> None:
    async with _tcp_pair() as ((s_reader, s_writer), (c_reader, c_writer)):
        conn = TelnetConnection(s_reader, s_writer, "3270")
        client_task = asyncio.create_task(
            _drive_rfc_client(
                c_reader,
                c_writer,
                term_type=b"IBM-3278-2",
                refuse_do=refuse_do,
                refuse_will=refuse_will,
            )
        )
        with pytest.raises(ValueError, match="refused"):
            await conn.negotiate()
        await client_task


@pytest.mark.parametrize(
    "bad_ttype",
    [
        b"",
        b"   ",
        b"\x00\x00",
        b"IBM-\x80",
        b"IBM\x013278",
    ],
)
async def test_invalid_terminal_type_raises_value_error(bad_ttype: bytes) -> None:
    wire = _cmd(WILL, OPT_TTYPE) + _ttype_is(bad_ttype)
    conn, _ = _memory_pair(wire, mode="3270")
    with pytest.raises(ValueError):
        await conn.negotiate()


async def test_disabling_required_option_mid_session_raises_value_error() -> None:
    wire = (
        _cmd(WILL, OPT_TTYPE)
        + _ttype_is(b"IBM-3278-2")
        + _cmd(WILL, OPT_EOR)
        + _cmd(DO, OPT_EOR)
        + _cmd(WILL, OPT_BINARY)
        + _cmd(DO, OPT_BINARY)
        + b"ab"
        + _cmd(WONT, OPT_BINARY)
    )
    conn, writer = _memory_pair(wire, mode="3270")
    await conn.negotiate()

    with pytest.raises(ValueError, match="disabled"):
        await conn.read_record()
    assert bytes(writer.buffer).endswith(_cmd(DONT, OPT_BINARY))


# ---------------------------------------------------------------------------
# Limits & Oversize Enforcement
# ---------------------------------------------------------------------------


async def test_record_size_limit_exact_boundary_and_oversize() -> None:
    exact_plain = b"ABCD" + _cmd(EOR)
    conn_ok, _ = _memory_pair(exact_plain, max_record_size=4)
    assert await conn_ok.read_record() == b"ABCD"

    exact_iac = b"\xff\xff" * 4 + _cmd(EOR)
    conn_iac_ok, _ = _memory_pair(exact_iac, max_record_size=4, read_chunk_size=1)
    assert await conn_iac_ok.read_record() == b"\xff\xff\xff\xff"

    over_plain = b"ABCDE" + _cmd(EOR)
    conn_over, _ = _memory_pair(over_plain, max_record_size=4)
    with pytest.raises(ValueError, match="exceeds limit"):
        await conn_over.read_record()

    over_iac = b"ABCD\xff\xff" + _cmd(EOR)
    conn_over_iac, _ = _memory_pair(over_iac, max_record_size=4)
    with pytest.raises(ValueError, match="exceeds limit"):
        await conn_over_iac.read_record()

    # write_record also enforces max_record_size.
    write_conn, _ = _memory_pair(b"", max_record_size=4)
    await write_conn.write_record(b"1234")
    with pytest.raises(ValueError, match="exceeds limit"):
        await write_conn.write_record(b"12345")


async def test_subneg_size_limit_and_nop_flood_inside_sb() -> None:
    huge_ttype = _cmd(WILL, OPT_TTYPE) + _ttype_is(b"A" * 64)
    conn, _ = _memory_pair(huge_ttype, max_subneg_size=16)
    with pytest.raises(ValueError, match="subnegotiation exceeds limit"):
        await conn.negotiate()

    nop_flood = _cmd(WILL, OPT_TTYPE) + bytes((IAC, SB, OPT_TTYPE)) + _cmd(NOP) * 50 + bytes((IAC, SE))
    conn_flood, _ = _memory_pair(nop_flood, max_subneg_size=8)
    with pytest.raises(ValueError, match="subnegotiation exceeds limit"):
        await conn_flood.negotiate()


async def test_negotiation_step_limit_and_control_limit() -> None:
    spam_wire = _cmd(WILL, OPT_ECHO) * 20
    conn, _ = _memory_pair(spam_wire, max_negotiation_steps=10)
    with pytest.raises(ValueError, match="negotiation exceeded limit"):
        await conn.negotiate()

    http_garbage = b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n"
    conn_http, _ = _memory_pair(http_garbage, max_negotiation_steps=10)
    with pytest.raises(ValueError, match="negotiation exceeded limit"):
        await conn_http.negotiate()

    nop_record = _cmd(NOP) * 6 + _cmd(EOR)
    conn_ctrl, _ = _memory_pair(nop_record, max_control_per_record=5)
    with pytest.raises(ValueError, match="Too many telnet control commands"):
        await conn_ctrl.read_record()


# ---------------------------------------------------------------------------
# EOF & Closed Connection Handling
# ---------------------------------------------------------------------------


async def test_eof_during_negotiation_and_records_raises_eof_error() -> None:
    # Immediate EOF during negotiation.
    conn_empty, _ = _memory_pair(b"")
    with pytest.raises(EOFError):
        await conn_empty.negotiate()

    # EOF mid-subnegotiation.
    conn_mid_sb, _ = _memory_pair(_cmd(WILL, OPT_TTYPE) + bytes((IAC, SB, OPT_TTYPE, TTYPE_IS)) + b"IBM")
    with pytest.raises(EOFError):
        await conn_mid_sb.negotiate()

    # Clean EOF on read_record.
    conn_clean, _ = _memory_pair(b"")
    with pytest.raises(EOFError):
        await conn_clean.read_record()

    # Truncated record without IAC EOR.
    conn_trunc, _ = _memory_pair(b"\x7d\x40\x40")
    with pytest.raises(EOFError):
        await conn_trunc.read_record()

    # Truncated immediately after IAC byte.
    conn_iac_eof, _ = _memory_pair(b"\x7d\xff")
    with pytest.raises(EOFError):
        await conn_iac_eof.read_record()


async def test_write_record_on_closed_writer_raises_connection_error() -> None:
    conn, _ = _memory_pair(b"")
    await conn.close()
    with pytest.raises(ConnectionError):
        await conn.write_record(b"hello")
