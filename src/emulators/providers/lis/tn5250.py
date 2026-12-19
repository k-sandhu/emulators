"""Native RFC 1205 / IBM 5250 GDS record codec (no Telnet IAC framing)."""

from __future__ import annotations

from .panel import COL, COLS, ROW, ROWS, WIDTH, Aid, Panel

GDS_RECORD_TYPE = b"\x12\xa0"
_GDS_FIXED_LEN = 6
_GDS_VAR_HDR_LEN = 4
_GDS_HEADER_LEN = _GDS_FIXED_LEN + _GDS_VAR_HDR_LEN

# RFC 1205 GDS variable-header flags (byte 7).
FLAG_ERR = 0x80  # Data stream output error (Negative Response)
FLAG_ATN = 0x40  # Attention
FLAG_SRQ = 0x20  # System Request
FLAG_TRQ = 0x10  # Test Request
_CONTROL_FLAGS_MASK = FLAG_ERR | FLAG_ATN | FLAG_SRQ | FLAG_TRQ

# RFC 1205 GDS operation codes (byte 9).
OPCODE_NO_OP = 0x00
OPCODE_PUT_GET = 0x03

# 5250 data stream command escape and commands.
_ESC = 0x04
CMD_WRITE_TO_DISPLAY = 0x11
CMD_CLEAR_UNIT = 0x40
CMD_READ_MDT_FIELDS = 0x52

# Write to Display control characters (IBM 5494 Functions Reference).
_WTD_CC1_LOCK = 0x00
_WTD_CC2_UNLOCK_KBD = 0x08  # Bit 4: unlock/restore keyboard; bit 1=0 moves cursor to IC.

# 5250 orders.
ORDER_SBA = 0x11  # Set Buffer Address (1-based row, col)
ORDER_IC = 0x13  # Insert Cursor (1-based row, col)
ORDER_SF = 0x1D  # Start of Field

# Start of Field Format Word (FFW) for a single mixed-case, non-bypass, alpha-shift input field.
_FFW1_ALPHA_INPUT = 0x40  # Bits 0-1=01 (FFW), bypass=0, dup=0, MDT=0, alpha shift=000
_FFW2_DEFAULT = 0x00  # Auto-enter=0, FER=0, monocase=0, mandatory=0

# 5250 screen display attributes (0x20..0x3F).
ATTR_NORMAL = 0x20  # Green, visible, no underline
ATTR_INPUT = 0x24  # Green, underlined (standard visible input field)
ATTR_NONDISPLAY = 0x27  # Non-display (hidden/password input field)

_EBCDIC_SPACE = 0x40

# IBM 5250 Attention Identifier (AID) bytes.
AID_KEYS: dict[int, str] = {
    0xF1: "ENTER",
    0x31: "F1",
    0x32: "F2",
    0x33: "F3",
    0x34: "F4",
    0x35: "F5",
    0x36: "F6",
    0x37: "F7",
    0x38: "F8",
    0x39: "F9",
    0x3A: "F10",
    0x3B: "F11",
    0x3C: "F12",
    0xBD: "CLEAR",
    0xF4: "PGUP",  # Roll Down (Page Up)
    0xF5: "PGDN",  # Roll Up (Page Down)
}

__all__ = [
    "AID_KEYS",
    "ATTR_INPUT",
    "ATTR_NONDISPLAY",
    "ATTR_NORMAL",
    "CMD_CLEAR_UNIT",
    "CMD_READ_MDT_FIELDS",
    "CMD_WRITE_TO_DISPLAY",
    "FLAG_ATN",
    "FLAG_ERR",
    "FLAG_SRQ",
    "FLAG_TRQ",
    "GDS_RECORD_TYPE",
    "OPCODE_NO_OP",
    "OPCODE_PUT_GET",
    "ORDER_IC",
    "ORDER_SBA",
    "ORDER_SF",
    "decode",
    "encode",
]


def _encode_text(text: str) -> bytes:
    """Encode screen text to CP037, scrubbing control/attribute bytes (< 0x40 or 0xFF)."""
    raw = text.encode("cp037", errors="replace")
    if all(_EBCDIC_SPACE <= b < 0xFF for b in raw):
        return raw
    return bytes(b if _EBCDIC_SPACE <= b < 0xFF else _EBCDIC_SPACE for b in raw)


def _decode_ebcdic_field(raw: bytes) -> str:
    """Decode CP037 inbound field bytes, stripping trailing padding and normalizing internal nulls."""
    trimmed = raw.rstrip(b"\x00\x40")
    if not trimmed:
        return ""
    normalized = trimmed.replace(b"\x00", b"\x40")
    return normalized.decode("cp037", errors="replace").rstrip(" ")


def _extract_field_text(data: bytes) -> str:
    """Extract input text from optional SBA-delimited or raw inbound field bytes."""
    if not data:
        return ""
    if data[0] != ORDER_SBA:
        return _decode_ebcdic_field(data[:WIDTH])

    fields: list[tuple[int, int, bytes]] = []
    i = 0
    n = len(data)
    while i < n:
        if data[i] != ORDER_SBA:
            i += 1
            continue
        if i + 2 >= n:
            break
        row = data[i + 1]
        col = data[i + 2]
        i += 3
        start = i
        while i < n and data[i] != ORDER_SBA:
            i += 1
        fields.append((row, col, data[start:i]))

    if not fields:
        return ""

    for row, col, raw in fields:
        if row == ROW and col == COL:
            return _decode_ebcdic_field(raw[:WIDTH])
    for row, col, raw in fields:
        if row == ROW and COL <= col < COL + WIDTH:
            return _decode_ebcdic_field(raw[: COL + WIDTH - col])
    return ""


def encode(panel: Panel) -> bytes:
    """Encode a Panel into a single RFC 1205 GDS length-prefixed 5250 output record."""
    stream = bytearray()

    # Clear Unit resets the 24x80 display buffer and clears the format table.
    stream.extend((_ESC, CMD_CLEAR_UNIT))

    # Write to Display locks during write and restores/unlocks keyboard on completion.
    stream.extend((_ESC, CMD_WRITE_TO_DISPLAY, _WTD_CC1_LOCK, _WTD_CC2_UNLOCK_KBD))

    lines = panel.lines[:ROWS]
    label_limit = max(0, COL - 2)

    # Render rows before the input row.
    for row_idx in range(min(len(lines), ROW - 1)):
        text = lines[row_idx][:COLS].rstrip()
        if text:
            stream.extend((ORDER_SBA, row_idx + 1, 1))
            stream.extend(_encode_text(text))

    # Render row 22 label (strictly before the SF attribute cell at COL - 1).
    if len(lines) >= ROW:
        label = lines[ROW - 1][:label_limit].rstrip()
        if label:
            stream.extend((ORDER_SBA, ROW, 1))
            stream.extend(_encode_text(label))

    # Place SF attribute at (ROW, COL - 1) so the editable field occupies COL..COL+WIDTH-1.
    field_attr = ATTR_NONDISPLAY if panel.hidden else ATTR_INPUT
    stream.extend((ORDER_SBA, ROW, COL - 1))
    stream.extend((ORDER_SF, _FFW1_ALPHA_INPUT, _FFW2_DEFAULT, field_attr))
    stream.extend(WIDTH.to_bytes(2, "big"))

    # Terminate the field's display attribute right after the editable span so later rows stay visible.
    end_col = COL + WIDTH
    if end_col <= COLS:
        stream.extend((ORDER_SBA, ROW, end_col))
        stream.append(ATTR_NORMAL)
    elif ROW < ROWS:
        stream.extend((ORDER_SBA, ROW + 1, 1))
        stream.append(ATTR_NORMAL)

    # Render remaining rows after the input row.
    for row_idx in range(ROW, len(lines)):
        text = lines[row_idx][:COLS].rstrip()
        if text:
            stream.extend((ORDER_SBA, row_idx + 1, 1))
            stream.extend(_encode_text(text))

    # Position cursor at the first editable column of the input field.
    stream.extend((ORDER_IC, ROW, COL))

    # Chain Read MDT Fields with zeroed command key masks (all keys enabled).
    stream.extend((_ESC, CMD_READ_MDT_FIELDS, 0x00, 0x00))

    total_len = _GDS_HEADER_LEN + len(stream)
    header = (
        total_len.to_bytes(2, "big")
        + GDS_RECORD_TYPE
        + b"\x00\x00"
        + bytes((_GDS_VAR_HDR_LEN, 0x00, 0x00, OPCODE_PUT_GET))
    )
    return header + bytes(stream)


def decode(record: bytes) -> Aid | None:
    """Decode a single RFC 1205 5250 GDS inbound record into an Aid, or None if non-input/invalid."""
    if len(record) < _GDS_FIXED_LEN + 1:
        return None

    rec_len = int.from_bytes(record[0:2], "big")
    if rec_len < _GDS_FIXED_LEN + 1 or rec_len > len(record):
        return None

    frame = bytes(record[:rec_len])
    if frame[2:4] != GDS_RECORD_TYPE:
        return None

    var_hdr_len = frame[6]
    if var_hdr_len == 0:
        payload_offset = _GDS_FIXED_LEN + 1
        flags_hi = 0
    else:
        payload_offset = _GDS_FIXED_LEN + var_hdr_len
        if payload_offset > rec_len:
            return None
        flags_hi = frame[7] if var_hdr_len >= 2 else 0

    if flags_hi & _CONTROL_FLAGS_MASK:
        return None

    payload = frame[payload_offset:]
    if len(payload) < 3:
        return None

    aid_byte = payload[2]
    key = AID_KEYS.get(aid_byte, "UNKNOWN")
    text = _extract_field_text(payload[3:])
    return Aid(key=key, text=text)
