"""Async RFC 854 Telnet parser and server negotiation for basic TN3270 and TN5250 (RFC 1205)."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from enum import IntEnum

# RFC 854 / RFC 885 Telnet commands.
IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251
SB = 250
GA = 249
EL = 248
EC = 247
AYT = 246
AO = 245
IP = 244
BRK = 243
DM = 242
NOP = 241
SE = 240
EOR = 239

# Telnet options relevant to TN3270 (RFC 1576 / RFC 2355) and TN5250 (RFC 1205).
OPT_BINARY = 0
OPT_ECHO = 1
OPT_SGA = 3
OPT_TTYPE = 24
OPT_EOR = 25
OPT_NEW_ENV = 39
OPT_TN3270E = 40

# RFC 1091 TERMINAL-TYPE subnegotiation sub-commands.
TTYPE_IS = 0
TTYPE_SEND = 1

VALID_MODES = frozenset({"3270", "5250"})

DEFAULT_MAX_RECORD_SIZE = 65_536
DEFAULT_MAX_SUBNEG_SIZE = 1_024
DEFAULT_MAX_NEGOTIATION_STEPS = 128
DEFAULT_MAX_CONTROL_PER_RECORD = 64
DEFAULT_READ_CHUNK_SIZE = 4_096

_IAC_BYTES = bytes((IAC,))
_IAC_ESCAPED = bytes((IAC, IAC))
_IAC_EOR = bytes((IAC, EOR))

_REQUIRED_REMOTE = frozenset({OPT_TTYPE, OPT_EOR, OPT_BINARY})
_REQUIRED_LOCAL = frozenset({OPT_EOR, OPT_BINARY})

_OPTION_NAMES: dict[int, str] = {
    OPT_BINARY: "TRANSMIT-BINARY",
    OPT_ECHO: "ECHO",
    OPT_SGA: "SUPPRESS-GO-AHEAD",
    OPT_TTYPE: "TERMINAL-TYPE",
    OPT_EOR: "END-OF-RECORD",
    OPT_NEW_ENV: "NEW-ENVIRON",
    OPT_TN3270E: "TN3270E",
}


class _OptState(IntEnum):
    """Per-direction RFC 1143 option state to prevent negotiation loops."""

    NO = 0
    WANTYES = 1
    YES = 2


def _opt_name(opt: int) -> str:
    return _OPTION_NAMES.get(opt, f"option({opt})")


class TelnetConnection:
    """RFC 854 server-side telnet framing and negotiation for basic TN3270 and TN5250.

    Handles IAC escaping/unescaping, EOR record boundaries, arbitrary TCP fragmentation,
    and pipelined data buffered behind negotiation commands. Unsupported options
    (including TN3270E option 40 and NEW-ENVIRON option 39) are explicitly declined
    so real clients fall back to basic TN3270 or RFC 1205 TN5250.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        mode: str,
        *,
        max_record_size: int = DEFAULT_MAX_RECORD_SIZE,
        max_subneg_size: int = DEFAULT_MAX_SUBNEG_SIZE,
        max_negotiation_steps: int = DEFAULT_MAX_NEGOTIATION_STEPS,
        max_control_per_record: int = DEFAULT_MAX_CONTROL_PER_RECORD,
        read_chunk_size: int = DEFAULT_READ_CHUNK_SIZE,
    ) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported telnet mode {mode!r}; expected '3270' or '5250'")
        if max_record_size <= 0:
            raise ValueError("max_record_size must be positive")
        if max_subneg_size <= 0:
            raise ValueError("max_subneg_size must be positive")
        if max_negotiation_steps <= 0:
            raise ValueError("max_negotiation_steps must be positive")
        if max_control_per_record < 0:
            raise ValueError("max_control_per_record must be non-negative")
        if read_chunk_size <= 0:
            raise ValueError("read_chunk_size must be positive")

        self.reader = reader
        self.writer = writer
        self.mode = mode
        self.max_record_size = max_record_size
        self.max_subneg_size = max_subneg_size
        self.max_negotiation_steps = max_negotiation_steps
        self.max_control_per_record = max_control_per_record
        self._read_chunk_size = read_chunk_size

        self._buf = b""
        self._pos = 0
        self._us: dict[int, _OptState] = {}
        self._them: dict[int, _OptState] = {}
        self._terminal_type: str | None = None
        self._negotiated = False

    @property
    def terminal_type(self) -> str | None:
        """Negotiated RFC 1091 terminal type string, or None before negotiation."""
        return self._terminal_type

    async def negotiate(self) -> str:
        """Negotiate TERMINAL-TYPE, EOR, and BINARY in both directions and return terminal type."""
        if self._negotiated and self._terminal_type is not None:
            return self._terminal_type

        steps = 0

        def _bump_step() -> None:
            nonlocal steps
            steps += 1
            if steps > self.max_negotiation_steps:
                raise ValueError(f"Telnet negotiation exceeded limit of {self.max_negotiation_steps} steps")

        # Phase 1: Request TERMINAL-TYPE (RFC 1091). Never offer TN3270E; any client
        # WILL/DO TN3270E is explicitly declined by _handle_option so it falls back.
        if self._them.get(OPT_TTYPE, _OptState.NO) == _OptState.NO:
            self._them[OPT_TTYPE] = _OptState.WANTYES
            await self._send_raw(bytes((IAC, DO, OPT_TTYPE)))

        while self._them.get(OPT_TTYPE, _OptState.NO) != _OptState.YES:
            _bump_step()
            await self._process_negotiation_step()

        # Phase 2: Query client terminal type via SB TERMINAL-TYPE SEND SE.
        if self._terminal_type is None:
            await self._send_raw(bytes((IAC, SB, OPT_TTYPE, TTYPE_SEND, IAC, SE)))

        while self._terminal_type is None:
            _bump_step()
            await self._process_negotiation_step()

        # Phase 3: Enable END-OF-RECORD (RFC 885) and TRANSMIT-BINARY (RFC 856) in both directions.
        outbound = bytearray()
        if self._them.get(OPT_EOR, _OptState.NO) == _OptState.NO:
            self._them[OPT_EOR] = _OptState.WANTYES
            outbound.extend((IAC, DO, OPT_EOR))
        if self._us.get(OPT_EOR, _OptState.NO) == _OptState.NO:
            self._us[OPT_EOR] = _OptState.WANTYES
            outbound.extend((IAC, WILL, OPT_EOR))
        if self._them.get(OPT_BINARY, _OptState.NO) == _OptState.NO:
            self._them[OPT_BINARY] = _OptState.WANTYES
            outbound.extend((IAC, DO, OPT_BINARY))
        if self._us.get(OPT_BINARY, _OptState.NO) == _OptState.NO:
            self._us[OPT_BINARY] = _OptState.WANTYES
            outbound.extend((IAC, WILL, OPT_BINARY))

        if outbound:
            await self._send_raw(bytes(outbound))

        while not self._options_ready():
            _bump_step()
            await self._process_negotiation_step()

        self._negotiated = True
        return self._terminal_type

    async def read_record(self) -> bytes:
        """Read one EOR-terminated record with IAC IAC unescaped and IAC EOR stripped."""
        record = bytearray()
        controls = 0
        last_nop = 0.0
        while True:
            if self._pos >= len(self._buf):
                await self._fill()

            iac_idx = self._buf.find(_IAC_BYTES, self._pos)
            if iac_idx == -1:
                chunk_len = len(self._buf) - self._pos
                if len(record) + chunk_len > self.max_record_size:
                    raise ValueError(f"Telnet record exceeds limit of {self.max_record_size} bytes")
                record.extend(self._buf[self._pos :])
                self._pos = len(self._buf)
                continue

            if iac_idx > self._pos:
                chunk_len = iac_idx - self._pos
                if len(record) + chunk_len > self.max_record_size:
                    raise ValueError(f"Telnet record exceeds limit of {self.max_record_size} bytes")
                record.extend(self._buf[self._pos : iac_idx])

            self._pos = iac_idx + 1
            cmd = await self._read_byte()
            if cmd == IAC:
                if len(record) >= self.max_record_size:
                    raise ValueError(f"Telnet record exceeds limit of {self.max_record_size} bytes")
                record.append(IAC)
                continue
            if cmd == EOR:
                return bytes(record)

            if cmd == NOP and not record:
                now = asyncio.get_running_loop().time()
                if now - last_nop >= 1:
                    # Periodic keepalives should not consume the control burst budget.
                    last_nop = now
                    controls = 0
            controls += 1
            if controls > self.max_control_per_record:
                raise ValueError(
                    f"Too many telnet control commands ({self.max_control_per_record}) in one record"
                )

            if cmd in (WILL, WONT, DO, DONT):
                opt = await self._read_byte()
                await self._handle_option(cmd, opt)
            elif cmd == SB:
                sub = await self._read_subnegotiation()
                if sub is not None:
                    self._handle_subnegotiation(sub[0], sub[1])
            # Remaining 2-byte commands (NOP, GA, DM, AYT, etc.) are ignored.

    async def write_record(self, record: bytes) -> None:
        """Escape IAC bytes (0xFF -> 0xFF 0xFF), append IAC EOR, and flush to the transport."""
        raw = bytes(record)
        if len(raw) > self.max_record_size:
            raise ValueError(f"Telnet record exceeds limit of {self.max_record_size} bytes")
        framed = raw.replace(_IAC_BYTES, _IAC_ESCAPED) + _IAC_EOR
        await self._send_raw(framed)

    async def close(self) -> None:
        """Close the underlying writer cleanly."""
        if not self.writer.is_closing():
            self.writer.close()
        with suppress(ConnectionError):
            await self.writer.wait_closed()

    def _options_ready(self) -> bool:
        return (
            self._them.get(OPT_EOR) == _OptState.YES
            and self._us.get(OPT_EOR) == _OptState.YES
            and self._them.get(OPT_BINARY) == _OptState.YES
            and self._us.get(OPT_BINARY) == _OptState.YES
        )

    async def _fill(self) -> None:
        chunk = await self.reader.read(self._read_chunk_size)
        if not chunk:
            raise EOFError("Telnet connection closed")
        self._buf = chunk
        self._pos = 0

    async def _read_byte(self) -> int:
        if self._pos >= len(self._buf):
            await self._fill()
        b = self._buf[self._pos]
        self._pos += 1
        return b

    async def _send_raw(self, data: bytes) -> None:
        if self.writer.is_closing():
            raise ConnectionError("Telnet connection is closed")
        self.writer.write(data)
        await self.writer.drain()

    async def _process_negotiation_step(self) -> None:
        b = await self._read_byte()
        if b != IAC:
            return
        cmd = await self._read_byte()
        if cmd == IAC:
            return
        if cmd in (WILL, WONT, DO, DONT):
            opt = await self._read_byte()
            await self._handle_option(cmd, opt)
            return
        if cmd == SB:
            sub = await self._read_subnegotiation()
            if sub is not None:
                self._handle_subnegotiation(sub[0], sub[1])
            return
        # Ignore 2-byte commands (NOP, GA, EOR, DM, AYT, etc.) during negotiation.

    async def _handle_option(self, cmd: int, opt: int) -> None:
        """Apply RFC 1143 state transitions for an incoming DO/DONT/WILL/WONT command."""
        if cmd == WILL:
            if opt in _REQUIRED_REMOTE:
                state = self._them.get(opt, _OptState.NO)
                if state == _OptState.NO:
                    self._them[opt] = _OptState.YES
                    await self._send_raw(bytes((IAC, DO, opt)))
                elif state == _OptState.WANTYES:
                    self._them[opt] = _OptState.YES
            else:
                await self._send_raw(bytes((IAC, DONT, opt)))
        elif cmd == WONT:
            state = self._them.get(opt, _OptState.NO)
            if state == _OptState.WANTYES:
                self._them[opt] = _OptState.NO
                if opt in _REQUIRED_REMOTE:
                    raise ValueError(f"Client refused required telnet option {_opt_name(opt)}")
            elif state == _OptState.YES:
                self._them[opt] = _OptState.NO
                await self._send_raw(bytes((IAC, DONT, opt)))
                if opt in _REQUIRED_REMOTE:
                    raise ValueError(f"Client disabled required telnet option {_opt_name(opt)}")
        elif cmd == DO:
            if opt in _REQUIRED_LOCAL:
                state = self._us.get(opt, _OptState.NO)
                if state == _OptState.NO:
                    self._us[opt] = _OptState.YES
                    await self._send_raw(bytes((IAC, WILL, opt)))
                elif state == _OptState.WANTYES:
                    self._us[opt] = _OptState.YES
            else:
                await self._send_raw(bytes((IAC, WONT, opt)))
        elif cmd == DONT:
            state = self._us.get(opt, _OptState.NO)
            if state == _OptState.WANTYES:
                self._us[opt] = _OptState.NO
                if opt in _REQUIRED_LOCAL:
                    raise ValueError(f"Client refused server telnet option {_opt_name(opt)}")
            elif state == _OptState.YES:
                self._us[opt] = _OptState.NO
                await self._send_raw(bytes((IAC, WONT, opt)))
                if opt in _REQUIRED_LOCAL:
                    raise ValueError(f"Client disabled server telnet option {_opt_name(opt)}")

    async def _read_subnegotiation(self) -> tuple[int, bytes] | None:
        """Read bytes following IAC SB up to IAC SE, unescaping IAC IAC."""
        data = bytearray()
        max_wire_bytes = self.max_subneg_size * 2 + 16
        wire_bytes = 0
        while True:
            b = await self._read_byte()
            wire_bytes += 1
            if wire_bytes > max_wire_bytes:
                raise ValueError(f"Telnet subnegotiation exceeds limit of {self.max_subneg_size} bytes")
            if b == IAC:
                nxt = await self._read_byte()
                wire_bytes += 1
                if nxt == SE:
                    break
                if wire_bytes > max_wire_bytes:
                    raise ValueError(f"Telnet subnegotiation exceeds limit of {self.max_subneg_size} bytes")
                if nxt == IAC:
                    if len(data) >= self.max_subneg_size:
                        raise ValueError(
                            f"Telnet subnegotiation exceeds limit of {self.max_subneg_size} bytes"
                        )
                    data.append(IAC)
                    continue
                if nxt in (WILL, WONT, DO, DONT):
                    await self._read_byte()
                    wire_bytes += 1
                continue
            if len(data) >= self.max_subneg_size:
                raise ValueError(f"Telnet subnegotiation exceeds limit of {self.max_subneg_size} bytes")
            data.append(b)
        if not data:
            return None
        return data[0], bytes(data[1:])

    def _handle_subnegotiation(self, opt: int, payload: bytes) -> None:
        if opt != OPT_TTYPE or not payload or payload[0] != TTYPE_IS:
            return
        if self._terminal_type is not None:
            return
        raw_name = payload[1:].rstrip(b"\x00")
        try:
            term = raw_name.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise ValueError("Terminal type must be valid ASCII") from exc
        if not term or any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in term):
            raise ValueError(f"Invalid terminal type: {raw_name!r}")
        self._terminal_type = term
