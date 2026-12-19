"""Independent black-box RFC Telnet / TN3270 / TN5250 wire contract tests for LIS native terminals.

No server encoder, decoder, or panel module is imported here: every frame, Telnet option,
EBCDIC payload, 3270 order stream, and 5250 GDS record is encoded and parsed independently
against the wire specifications.
"""

from __future__ import annotations

import asyncio
import struct
from contextlib import suppress
from dataclasses import dataclass

import pytest

from emulators.core.hub import EmulatorHub
from emulators.core.middleware import FaultRule
from emulators.providers.lis.native import lis_terminal_server

# Independent 24x80 panel contract constants.
ROWS = 24
COLS = 80
CELLS = ROWS * COLS
FIELD_ROW = 22
FIELD_COL = 12
FIELD_WIDTH = 60

# Telnet commands and options (RFC 854, RFC 856, RFC 885, RFC 1091).
IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251
SB = 250
SE = 240
EOR = 239
NOP = 241
GA = 249

OPT_BINARY = 0
OPT_TTYPE = 24
OPT_EOR = 25
TTYPE_IS = 0
TTYPE_SEND = 1

SUPPORTED_REMOTE_OPTS = frozenset({OPT_BINARY, OPT_EOR})
SUPPORTED_LOCAL_OPTS = frozenset({OPT_BINARY, OPT_EOR, OPT_TTYPE})

# IBM 3270 12-bit buffer address table (GA23-0059).
_ADDR_3270 = bytes.fromhex(
    "40C1C2C3C4C5C6C7C8C94A4B4C4D4E4F"
    "50D1D2D3D4D5D6D7D8D95A5B5C5D5E5F"
    "6061E2E3E4E5E6E7E8E96A6B6C6D6E6F"
    "F0F1F2F3F4F5F6F7F8F97A7B7C7D7E7F"
)

# 3270 wire AID codes.
AID_3270 = {
    "ENTER": 0x7D,
    "CLEAR": 0x6D,
    "F1": 0xF1,
    "F2": 0xF2,
    "F3": 0xF3,
    "F4": 0xF4,
    "F5": 0xF5,
    "F6": 0xF6,
    "F7": 0xF7,
    "F8": 0xF8,
    "F9": 0xF9,
    "F10": 0x7A,
    "F11": 0x7B,
    "F12": 0x7C,
    "PGUP": 0xF7,
    "PGDN": 0xF8,
}

# 5250 wire AID codes (IBM 5494 / RFC 1205).
AID_5250 = {
    "ENTER": 0xF1,
    "CLEAR": 0xBD,
    "F1": 0x31,
    "F2": 0x32,
    "F3": 0x33,
    "F4": 0x34,
    "F5": 0x35,
    "F6": 0x36,
    "F7": 0x37,
    "F8": 0x38,
    "F9": 0x39,
    "F10": 0x3A,
    "F11": 0x3B,
    "F12": 0x3C,
    "PGUP": 0xF4,
    "PGDN": 0xF5,
}

DEADLINE = 5.0
VALID_KEY = "lis_test_local"
INVALID_KEY = "wrong_api_key"


@dataclass(frozen=True)
class Field:
    row: int  # 1-based
    col: int  # 1-based
    length: int
    attr: int
    hidden: bool


@dataclass(frozen=True)
class Screen:
    lines: tuple[str, ...]
    fields: tuple[Field, ...]
    cursor: tuple[int, int] | None  # 1-based (row, col)
    raw_records: tuple[bytes, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _decode_3270_addr(b1: int, b2: int) -> int:
    if (b1 & 0xC0) == 0x00:
        return ((b1 & 0x3F) << 8) | b2
    return ((b1 & 0x3F) << 6) | (b2 & 0x3F)


def _encode_3270_addr(pos: int) -> bytes:
    pos %= CELLS
    return bytes([_ADDR_3270[(pos >> 6) & 0x3F], _ADDR_3270[pos & 0x3F]])


def _pos_to_rc(pos: int) -> tuple[int, int]:
    pos %= CELLS
    return (pos // COLS) + 1, (pos % COLS) + 1


def _rc_to_pos(row: int, col: int) -> int:
    return ((row - 1) * COLS + (col - 1)) % CELLS


class TelnetClient:
    """Minimal independent RFC Telnet client handling BINARY, EOR, and TTYPE dynamically."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, terminal_type: bytes):
        self.reader = reader
        self.writer = writer
        self.terminal_type = terminal_type
        self._buf = bytearray()

        # Negotiation state (prevents duplicate sends / option loops).
        self.remote_enabled: set[int] = set()
        self.local_enabled: set[int] = set()
        self.remote_refused: set[int] = set()
        self.local_refused: set[int] = set()
        self.ttype_sent = False
        self.saw_server_will: set[int] = set()
        self.saw_server_do: set[int] = set()

    @classmethod
    async def connect(cls, port: int, mode: str, *, seconds: float = DEADLINE) -> TelnetClient:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port),
            timeout=seconds,
        )
        ttype = b"IBM-3278-2" if mode == "3270" else b"IBM-3179-2"
        return cls(reader, writer, ttype)

    async def _next_byte(self, deadline: float) -> int:
        if not self._buf:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for Telnet bytes")
            chunk = await asyncio.wait_for(self.reader.read(4096), timeout=remaining)
            if not chunk:
                raise EOFError("Server closed Telnet connection")
            self._buf.extend(chunk)
        value = self._buf[0]
        del self._buf[0]
        return value

    async def _send_raw(self, data: bytes, seconds: float = DEADLINE) -> None:
        self.writer.write(data)
        await asyncio.wait_for(self.writer.drain(), timeout=seconds)

    async def _handle_iac(self, cmd: int, record: bytearray, deadline: float) -> bool:
        """Handle a Telnet command after IAC. Returns True when IAC EOR finishes a record."""
        if cmd == IAC:
            record.append(IAC)
            return False
        if cmd == EOR:
            return True
        if cmd in (NOP, GA):
            return False
        if cmd == WILL:
            opt = await self._next_byte(deadline)
            self.saw_server_will.add(opt)
            if opt in SUPPORTED_REMOTE_OPTS:
                if opt not in self.remote_enabled:
                    self.remote_enabled.add(opt)
                    await self._send_raw(bytes([IAC, DO, opt]))
            elif opt not in self.remote_refused:
                self.remote_refused.add(opt)
                await self._send_raw(bytes([IAC, DONT, opt]))
            return False
        if cmd == DO:
            opt = await self._next_byte(deadline)
            self.saw_server_do.add(opt)
            if opt in SUPPORTED_LOCAL_OPTS:
                if opt not in self.local_enabled:
                    self.local_enabled.add(opt)
                    await self._send_raw(bytes([IAC, WILL, opt]))
            elif opt not in self.local_refused:
                self.local_refused.add(opt)
                await self._send_raw(bytes([IAC, WONT, opt]))
            return False
        if cmd == WONT:
            opt = await self._next_byte(deadline)
            if opt in self.remote_enabled:
                self.remote_enabled.discard(opt)
                await self._send_raw(bytes([IAC, DONT, opt]))
            return False
        if cmd == DONT:
            opt = await self._next_byte(deadline)
            if opt in self.local_enabled:
                self.local_enabled.discard(opt)
                await self._send_raw(bytes([IAC, WONT, opt]))
            return False
        if cmd == SB:
            opt = await self._next_byte(deadline)
            params = bytearray()
            while True:
                b = await self._next_byte(deadline)
                if b == IAC:
                    nxt = await self._next_byte(deadline)
                    if nxt == SE:
                        break
                    if nxt == IAC:
                        params.append(IAC)
                        continue
                    # Unexpected command inside subnegotiation; stop consuming.
                    break
                params.append(b)
            if opt == OPT_TTYPE and params and params[0] == TTYPE_SEND:
                self.ttype_sent = True
                await self._send_raw(
                    bytes([IAC, SB, OPT_TTYPE, TTYPE_IS]) + self.terminal_type + bytes([IAC, SE])
                )
            return False
        return False

    async def recv_record(self, *, seconds: float = DEADLINE) -> bytes:
        deadline = asyncio.get_running_loop().time() + seconds
        record = bytearray()
        while True:
            b = await self._next_byte(deadline)
            if b == IAC:
                cmd = await self._next_byte(deadline)
                if await self._handle_iac(cmd, record, deadline):
                    return bytes(record)
            else:
                record.append(b)

    async def send_record(self, payload: bytes, *, seconds: float = DEADLINE) -> None:
        escaped = payload.replace(b"\xff", b"\xff\xff")
        await self._send_raw(escaped + bytes([IAC, EOR]), seconds=seconds)

    async def close(self) -> None:
        self.writer.close()
        with suppress(OSError, ConnectionError):
            await asyncio.wait_for(self.writer.wait_closed(), timeout=2.0)


class Terminal3270Client:
    """Independent black-box TN3270 client (RFC 1576 / GA23-0059)."""

    def __init__(self, telnet: TelnetClient):
        self.telnet = telnet
        self.buf = [0x40] * CELLS  # EBCDIC space
        self.attrs: dict[int, int] = {}
        self.cursor: tuple[int, int] | None = None

    @classmethod
    async def connect(cls, port: int, *, seconds: float = DEADLINE) -> Terminal3270Client:
        return cls(await TelnetClient.connect(port, "3270", seconds=seconds))

    def _apply_record(self, data: bytes) -> None:
        assert data, "Empty TN3270 record"
        cmd = data[0]
        if cmd in (0xF5, 0x7E, 0x05, 0x0D):  # EW / EWA
            self.buf = [0x40] * CELLS
            self.attrs.clear()
            self.cursor = None
            i = 2  # skip cmd + WCC
        elif cmd in (0xF1, 0x01):  # W
            i = 2
        elif cmd in (0xF3, 0x0F):  # EAU
            self.cursor = None
            return
        else:
            raise AssertionError(f"Unexpected 3270 outbound command byte: 0x{cmd:02x}")

        pos = 0
        n = len(data)
        while i < n:
            b = data[i]
            if b == 0x11:  # SBA
                assert i + 2 < n, "Truncated 3270 SBA order"
                pos = _decode_3270_addr(data[i + 1], data[i + 2]) % CELLS
                i += 3
            elif b == 0x1D:  # SF
                assert i + 1 < n, "Truncated 3270 SF order"
                self.attrs[pos] = data[i + 1]
                self.buf[pos] = 0x40
                pos = (pos + 1) % CELLS
                i += 2
            elif b == 0x29:  # SFE
                assert i + 1 < n, "Truncated 3270 SFE count"
                count = data[i + 1]
                i += 2
                assert i + 2 * count <= n, "Truncated 3270 SFE attribute pairs"
                basic_attr = 0x20
                for _ in range(count):
                    atype, aval = data[i], data[i + 1]
                    if atype == 0xC0:
                        basic_attr = aval
                    i += 2
                self.attrs[pos] = basic_attr
                self.buf[pos] = 0x40
                pos = (pos + 1) % CELLS
            elif b == 0x28:  # SA
                assert i + 2 < n, "Truncated 3270 SA order"
                i += 3
            elif b == 0x13:  # IC
                self.cursor = _pos_to_rc(pos)
                i += 1
            elif b == 0x3C:  # RA
                assert i + 3 < n, "Truncated 3270 RA order"
                target = _decode_3270_addr(data[i + 1], data[i + 2]) % CELLS
                fill = data[i + 3]
                i += 4
                if fill == 0x08 and i < n:  # GE
                    fill = data[i]
                    i += 1
                for _ in range(CELLS):
                    self.buf[pos] = fill
                    pos = (pos + 1) % CELLS
                    if pos == target:
                        break
            elif b == 0x12:  # EUA
                assert i + 2 < n, "Truncated 3270 EUA order"
                i += 3
            elif b == 0x08:  # GE
                assert i + 1 < n, "Truncated 3270 GE order"
                self.buf[pos] = data[i + 1]
                pos = (pos + 1) % CELLS
                i += 2
            elif b == 0x05:  # PT
                i += 1
            else:
                self.buf[pos] = b
                pos = (pos + 1) % CELLS
                i += 1

    def _snapshot(self, raw_records: tuple[bytes, ...]) -> Screen:
        decoded = bytes(self.buf).decode("cp037", errors="replace")
        lines = tuple(decoded[r * COLS : (r + 1) * COLS] for r in range(ROWS))
        sorted_positions = sorted(self.attrs)
        fields: list[Field] = []
        for idx, attr_pos in enumerate(sorted_positions):
            attr = self.attrs[attr_pos]
            if attr & 0x20:  # protected
                continue
            start = (attr_pos + 1) % CELLS
            next_attr_pos = sorted_positions[(idx + 1) % len(sorted_positions)]
            length = (next_attr_pos - start) % CELLS
            row, col = _pos_to_rc(start)
            hidden = (attr & 0x0C) == 0x0C
            fields.append(Field(row=row, col=col, length=length, attr=attr, hidden=hidden))
        return Screen(lines=lines, fields=tuple(fields), cursor=self.cursor, raw_records=raw_records)

    async def recv_screen(self, *, seconds: float = DEADLINE) -> Screen:
        raw = await self.telnet.recv_record(seconds=seconds)
        self._apply_record(raw)
        return self._snapshot((raw,))

    async def send_aid(self, key: str, text: str = "", *, row: int = FIELD_ROW, col: int = FIELD_COL) -> None:
        aid = AID_3270[key]
        if key == "CLEAR":
            await self.telnet.send_record(bytes([aid]))
            return
        pos = _rc_to_pos(row, col)
        payload = bytearray([aid])
        payload.extend(_encode_3270_addr(pos))
        if text:
            payload.append(0x11)  # SBA
            payload.extend(_encode_3270_addr(pos))
            payload.extend(text.encode("cp037"))
        await self.telnet.send_record(bytes(payload))

    async def close(self) -> None:
        await self.telnet.close()


class Terminal5250Client:
    """Independent black-box TN5250 client (RFC 1205 / IBM 5494)."""

    def __init__(self, telnet: TelnetClient):
        self.telnet = telnet
        self.buf = [0x40] * CELLS  # EBCDIC space
        self.fields: list[Field] = []
        self.cursor: tuple[int, int] | None = None

    @classmethod
    async def connect(cls, port: int, *, seconds: float = DEADLINE) -> Terminal5250Client:
        return cls(await TelnetClient.connect(port, "5250", seconds=seconds))

    def _apply_record(self, raw: bytes) -> bool:
        """Parse one RFC 1205 GDS record. Returns True when a Read command requests user input."""
        assert len(raw) >= 10, f"TN5250 GDS record too short: {len(raw)} bytes"
        rec_len, rec_type = struct.unpack_from("!HH", raw, 0)
        assert rec_len == len(raw), f"TN5250 GDS length mismatch: header={rec_len} actual={len(raw)}"
        assert rec_type == 0x12A0, f"Unexpected TN5250 record type: 0x{rec_type:04x}"
        var_hdr_len = raw[6]
        assert var_hdr_len >= 4 and 6 + var_hdr_len <= len(raw), "Invalid TN5250 variable header length"

        i = 6 + var_hdr_len
        n = len(raw)
        ready_for_input = False

        while i < n:
            assert raw[i] == 0x04, f"Expected 5250 ESC (0x04) at offset {i}, got 0x{raw[i]:02x}"
            assert i + 1 < n, "Truncated 5250 command after ESC"
            cmd = raw[i + 1]
            i += 2

            if cmd == 0x40:  # Clear Unit
                self.buf = [0x40] * CELLS
                self.fields.clear()
                self.cursor = None
            elif cmd == 0x20:  # Clear Unit Alternate
                self.buf = [0x40] * CELLS
                self.fields.clear()
                self.cursor = None
                if i < n and raw[i] == 0x00:
                    i += 1
            elif cmd == 0x01:  # Clear Format Table
                self.fields.clear()
            elif cmd in (0x42, 0x52):  # Read MDT Fields / Read Input Fields
                assert i + 2 <= n, "Truncated 5250 Read command control bytes"
                i += 2
                ready_for_input = True
            elif cmd in (0x12, 0x62, 0x72):  # Read Immediate variants
                ready_for_input = True
            elif cmd == 0xF3:  # Write Structured Field
                assert i + 2 <= n, "Truncated 5250 WSF length"
                wsf_len = struct.unpack_from("!H", raw, i)[0]
                i += max(2, wsf_len)
            elif cmd in (0x11, 0x13):  # Write to Display / Write Error Code
                if cmd == 0x11:
                    assert i + 2 <= n, "Truncated 5250 WTD control bytes"
                    i += 2  # CC1, CC2
                pos = 0
                while i < n and raw[i] != 0x04:
                    b = raw[i]
                    if b == 0x11:  # SBA (1-based row, col)
                        assert i + 2 < n, "Truncated 5250 SBA order"
                        row, col = raw[i + 1], raw[i + 2]
                        assert 1 <= row <= ROWS and 1 <= col <= COLS, f"Invalid 5250 SBA ({row}, {col})"
                        pos = _rc_to_pos(row, col)
                        i += 3
                    elif b == 0x13:  # IC (1-based row, col)
                        assert i + 2 < n, "Truncated 5250 IC order"
                        self.cursor = (raw[i + 1], raw[i + 2])
                        i += 3
                    elif b == 0x1D:  # SF (Start of Field)
                        i += 1
                        ffw: tuple[int, int] | None = None
                        if i + 1 < n and (raw[i] & 0xC0) == 0x40:
                            ffw = (raw[i], raw[i + 1])
                            i += 2
                        while i + 1 < n and (raw[i] & 0xC0) == 0x80:
                            i += 2  # optional FCW(s)
                        assert i + 3 <= n, "Truncated 5250 SF attribute/length"
                        attr = raw[i]
                        length = struct.unpack_from("!H", raw, i + 1)[0]
                        i += 3
                        # Beginning attribute occupies pos; editable data starts at pos + 1.
                        self.buf[pos] = 0x40
                        pos = (pos + 1) % CELLS
                        bypass = ffw is None or bool(ffw[0] & 0x20)
                        if not bypass:
                            frow, fcol = _pos_to_rc(pos)
                            hidden = (attr & 0x07) == 0x07
                            self.fields.append(
                                Field(row=frow, col=fcol, length=length, attr=attr, hidden=hidden)
                            )
                    elif b == 0x02:  # RA (Repeat to Address, inclusive)
                        assert i + 3 < n, "Truncated 5250 RA order"
                        trow, tcol, fill = raw[i + 1], raw[i + 2], raw[i + 3]
                        assert 1 <= trow <= ROWS and 1 <= tcol <= COLS, f"Invalid 5250 RA ({trow}, {tcol})"
                        target = _rc_to_pos(trow, tcol)
                        i += 4
                        for _ in range(CELLS):
                            self.buf[pos] = fill
                            if pos == target:
                                pos = (pos + 1) % CELLS
                                break
                            pos = (pos + 1) % CELLS
                    elif b == 0x01:  # SOH
                        assert i + 1 < n, "Truncated 5250 SOH length"
                        soh_len = raw[i + 1]
                        i += 2 + soh_len
                    elif b == 0x12:  # WEA
                        assert i + 2 < n, "Truncated 5250 WEA order"
                        i += 3
                    elif 0x20 <= b <= 0x3F:  # inline screen attribute byte
                        self.buf[pos] = 0x40
                        pos = (pos + 1) % CELLS
                        i += 1
                    else:
                        self.buf[pos] = b
                        pos = (pos + 1) % CELLS
                        i += 1
            else:
                raise AssertionError(f"Unexpected 5250 command byte: 0x{cmd:02x}")

        return ready_for_input

    def _snapshot(self, raw_records: tuple[bytes, ...]) -> Screen:
        decoded = bytes(self.buf).decode("cp037", errors="replace")
        lines = tuple(decoded[r * COLS : (r + 1) * COLS] for r in range(ROWS))
        return Screen(lines=lines, fields=tuple(self.fields), cursor=self.cursor, raw_records=raw_records)

    async def recv_screen(self, *, seconds: float = DEADLINE) -> Screen:
        deadline = asyncio.get_running_loop().time() + seconds
        records: list[bytes] = []
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for 5250 Read command")
            raw = await self.telnet.recv_record(seconds=remaining)
            records.append(raw)
            if self._apply_record(raw):
                return self._snapshot(tuple(records))

    async def send_aid(self, key: str, text: str = "", *, row: int = FIELD_ROW, col: int = FIELD_COL) -> None:
        aid = AID_5250[key]
        body = bytearray([row, col, aid])
        if key != "CLEAR" and text:
            body.extend([0x11, row, col])  # SBA
            body.extend(text.encode("cp037"))
        header = struct.pack("!HHHHBB", 10 + len(body), 0x12A0, 0x0000, 0x0400, 0x00, 0x00)
        await self.telnet.send_record(header + bytes(body))

    async def close(self) -> None:
        await self.telnet.close()


async def _connect_client(port: int, mode: str) -> Terminal3270Client | Terminal5250Client:
    if mode == "3270":
        return await Terminal3270Client.connect(port)
    return await Terminal5250Client.connect(port)


def _assert_single_command_field(screen: Screen, *, hidden: bool) -> Field:
    assert len(screen.lines) == ROWS
    assert all(len(line) == COLS for line in screen.lines)
    assert len(screen.fields) == 1, f"Expected 1 editable field, got {screen.fields}"
    field = screen.fields[0]
    assert (field.row, field.col) == (FIELD_ROW, FIELD_COL)
    assert field.length == FIELD_WIDTH
    assert field.hidden is hidden
    row22 = screen.lines[FIELD_ROW - 1]
    assert row22[:9].strip(), f"Expected label in row 22 cols 1-9, got {row22[:12]!r}"
    return field


def _assert_telnet_negotiated(client: Terminal3270Client | Terminal5250Client) -> None:
    tn = client.telnet
    assert OPT_BINARY in tn.remote_enabled and OPT_BINARY in tn.local_enabled
    assert OPT_EOR in tn.remote_enabled and OPT_EOR in tn.local_enabled
    assert OPT_TTYPE in tn.local_enabled
    assert tn.ttype_sent is True


def _make_hub() -> EmulatorHub:
    return EmulatorHub(providers=["lis"], anchor="2026-10-16")


def _has_seeded_accession(hub: EmulatorHub, text: str) -> bool:
    return any(order["accession_number"] in text for order in hub.context("lis").store["orders"].values())


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["3270", "5250"])
async def test_telnet_negotiation_and_hidden_api_key_prompt(mode: str) -> None:
    hub = _make_hub()
    async with lis_terminal_server(hub, mode, port=0) as port:
        client = await _connect_client(port, mode)
        try:
            screen = await client.recv_screen()
            _assert_telnet_negotiated(client)
            _assert_single_command_field(screen, hidden=True)
            assert screen.cursor == (FIELD_ROW, FIELD_COL)
            assert "key" in screen.text.lower()
            assert VALID_KEY not in screen.text
            assert not _has_seeded_accession(hub, screen.text)
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["3270", "5250"])
async def test_invalid_then_valid_api_key_signon_and_journal(mode: str) -> None:
    hub = _make_hub()
    journal = hub.context("lis").journal

    async with lis_terminal_server(hub, mode, port=0) as port:
        client = await _connect_client(port, mode)
        try:
            prompt = await client.recv_screen()
            _assert_single_command_field(prompt, hidden=True)

            # 1. Invalid API key via raw EBCDIC ENTER.
            seq0 = max((e["seq"] for e in journal.entries()), default=0)
            await client.send_aid("ENTER", INVALID_KEY)
            rejected = await client.recv_screen()
            _assert_single_command_field(rejected, hidden=True)
            assert INVALID_KEY not in rejected.text
            assert not _has_seeded_accession(hub, rejected.text)
            bad_entries = journal.entries(since=seq0)
            assert any(e["status"] == 401 for e in bad_entries), f"Expected 401 in journal: {bad_entries}"

            # 2. Valid API key via raw EBCDIC ENTER.
            seq1 = max((e["seq"] for e in journal.entries()), default=0)
            await client.send_aid("ENTER", VALID_KEY)
            orders_screen = await client.recv_screen()
            _assert_single_command_field(orders_screen, hidden=False)
            assert VALID_KEY not in orders_screen.text
            assert _has_seeded_accession(hub, orders_screen.text)
            good_entries = journal.entries(since=seq1, path=r"^/v1/orders$")
            assert any(e["status"] == 200 for e in good_entries), (
                f"Expected 200 /v1/orders in journal: {good_entries}"
            )
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["3270", "5250"])
async def test_injected_fault_surfaces_via_journal_and_recovers(mode: str) -> None:
    hub = _make_hub()
    ctx = hub.context("lis")
    rule = ctx.faults.add(FaultRule(path=r"^/v1/orders$", status=503, times=1))

    async with lis_terminal_server(hub, mode, port=0) as port:
        client = await _connect_client(port, mode)
        try:
            prompt = await client.recv_screen()
            _assert_single_command_field(prompt, hidden=True)

            await client.send_aid("ENTER", VALID_KEY)
            fault_screen = await client.recv_screen()
            assert any(
                e["status"] == 503 and e["fault"] == rule.id
                for e in ctx.journal.entries(path=r"^/v1/orders$")
            )
            low = fault_screen.text.lower()
            assert any(word in low for word in ("503", "error", "unavailable", "fault"))

            # Recover once the one-shot fault has been consumed.
            seq_before_retry = max((e["seq"] for e in ctx.journal.entries()), default=0)
            assert len(fault_screen.fields) == 1, f"Expected 1 editable field, got {fault_screen.fields}"
            retry_field = _assert_single_command_field(fault_screen, hidden=fault_screen.fields[0].hidden)
            await client.send_aid("ENTER", VALID_KEY if retry_field.hidden else "")
            recovered = await client.recv_screen()
            _assert_single_command_field(recovered, hidden=False)
            assert _has_seeded_accession(hub, recovered.text)
            assert any(
                e["status"] == 200 and e["fault"] is None
                for e in ctx.journal.entries(since=seq_before_retry, path=r"^/v1/orders$")
            )
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["3270", "5250"])
async def test_navigation_keys_and_clear_keep_session_alive(mode: str) -> None:
    hub = _make_hub()
    async with lis_terminal_server(hub, mode, port=0) as port:
        client = await _connect_client(port, mode)
        try:
            await client.recv_screen()
            await client.send_aid("ENTER", VALID_KEY)
            signed_on = await client.recv_screen()
            _assert_single_command_field(signed_on, hidden=False)
            assert _has_seeded_accession(hub, signed_on.text)

            for key in ("PGDN", "PGUP"):
                await client.send_aid(key)
                screen = await client.recv_screen()
                _assert_single_command_field(screen, hidden=False)

            await client.send_aid("CLEAR")
            cleared = await client.recv_screen()
            assert len(cleared.fields) == 1, f"Expected 1 editable field, got {cleared.fields}"
            _assert_single_command_field(cleared, hidden=cleared.fields[0].hidden)
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["3270", "5250"])
async def test_concurrent_session_isolation(mode: str) -> None:
    hub = _make_hub()
    async with lis_terminal_server(hub, mode, port=0) as port:
        authed = await _connect_client(port, mode)
        unauthed = await _connect_client(port, mode)
        try:
            await asyncio.gather(authed.recv_screen(), unauthed.recv_screen())
            await asyncio.gather(
                authed.send_aid("ENTER", VALID_KEY),
                unauthed.send_aid("ENTER", INVALID_KEY),
            )
            authed_screen, unauthed_screen = await asyncio.gather(
                authed.recv_screen(),
                unauthed.recv_screen(),
            )
            _assert_single_command_field(authed_screen, hidden=False)
            assert _has_seeded_accession(hub, authed_screen.text)

            _assert_single_command_field(unauthed_screen, hidden=True)
            assert not _has_seeded_accession(hub, unauthed_screen.text)
        finally:
            await asyncio.gather(authed.close(), unauthed.close())


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["3270", "5250"])
async def test_malformed_client_isolation_and_clean_teardown(mode: str) -> None:
    hub = _make_hub()
    idle_client: Terminal3270Client | Terminal5250Client | None = None

    async with lis_terminal_server(hub, mode, port=0) as port:
        bound_port = port

        async def _abrupt_close() -> None:
            _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=2.0)
            transport = writer.transport
            if transport is not None:
                transport.abort()
            else:
                writer.close()

        async def _garbage_and_unterminated_sb() -> None:
            _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=2.0)
            with suppress(ConnectionError, OSError, TimeoutError):
                writer.write(b"\x00\x01\xff\xfa\x18\x01unterminated")
                await asyncio.wait_for(writer.drain(), timeout=1.0)
            writer.close()
            with suppress(ConnectionError, OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)

        async def _oversized_frame() -> None:
            _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=2.0)
            with suppress(ConnectionError, OSError, TimeoutError):
                writer.write(b"\x41" * (128 * 1024))
                await asyncio.wait_for(writer.drain(), timeout=1.5)
            writer.close()
            with suppress(ConnectionError, OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)

        async def _bad_record_with_escaped_iac() -> None:
            client = await _connect_client(port, mode)
            with suppress(ConnectionError, EOFError, OSError, TimeoutError):
                await client.recv_screen(seconds=2.0)
                await client.telnet.send_record(b"\x7d\x5a\x5b\x11\x5a\x5b\x81\xff\x82")
                await client.telnet.recv_record(seconds=1.0)
            await client.close()

        await asyncio.gather(
            _abrupt_close(),
            _garbage_and_unterminated_sb(),
            _oversized_frame(),
            _bad_record_with_escaped_iac(),
        )

        # Healthy client must remain completely unaffected and able to sign on.
        healthy = await _connect_client(port, mode)
        try:
            prompt = await healthy.recv_screen()
            _assert_telnet_negotiated(healthy)
            _assert_single_command_field(prompt, hidden=True)
            await healthy.send_aid("ENTER", VALID_KEY)
            orders = await healthy.recv_screen()
            _assert_single_command_field(orders, hidden=False)
            assert _has_seeded_accession(hub, orders.text)
        finally:
            await healthy.close()

        # Leave one client connected to confirm teardown closes active sessions cleanly.
        idle_client = await _connect_client(port, mode)
        await idle_client.recv_screen()

    assert idle_client is not None
    try:
        with suppress(ConnectionError, OSError):
            data = await asyncio.wait_for(idle_client.telnet.reader.read(4096), timeout=2.0)
            assert data == b""
    finally:
        await idle_client.close()

    # Listener must be closed immediately after context exit.
    with pytest.raises(OSError):
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", bound_port), timeout=1.0)
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
