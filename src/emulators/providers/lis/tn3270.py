"""Basic TN3270 (RFC 1576, 24x80) data stream codec compatible with s3270.

Operates on raw 3270 records without TN3270E 5-byte headers or telnet framing/IAC escaping.
"""

from __future__ import annotations

from .panel import COL, COLS, ROW, ROWS, WIDTH, Aid, Panel

_SCREEN_SIZE = ROWS * COLS
_FIELD_ATTR_ADDR = (ROW - 1) * COLS + (COL - 2)  # (22, 11) -> 1690
_FIELD_START_ADDR = (ROW - 1) * COLS + (COL - 1)  # (22, 12) -> 1691
_FIELD_END_ADDR = _FIELD_START_ADDR + WIDTH  # (22, 72) -> 1751
_LABEL_MAX_LEN = COL - 2  # row 22 cols 1..10 (label is cols 1..9; col 11 holds SF)

# Non-SNA 3270 command and Write Control Character (RFC 1576 / GA23-0059).
_CMD_EW = 0xF5  # Erase/Write
_WCC_RESTORE = 0xC3  # Reset + keyboard restore + reset MDT

# 3270 buffer orders.
_ORDER_SBA = 0x11  # Set Buffer Address
_ORDER_IC = 0x13  # Insert Cursor
_ORDER_SF = 0x1D  # Start Field

# Pre-encoded 3270 field attribute bytes (from _CODE_TABLE below).
_ATTR_UNPROTECTED = 0x40  # 0x00: unprotected, alphanumeric, normal display, MDT=0
_ATTR_UNPROTECTED_HIDDEN = 0x4C  # 0x0C: unprotected, alphanumeric, non-display, MDT=0
_ATTR_PROTECTED = 0x60  # 0x20: protected, alphanumeric, normal display, MDT=0

# Standard IBM 3270 6-bit-to-EBCDIC address/attribute translation table (GA23-0059).
_CODE_TABLE = bytes.fromhex(
    "40c1c2c3c4c5c6c7c8c94a4b4c4d4e4f"
    "50d1d2d3d4d5d6d7d8d95a5b5c5d5e5f"
    "6061e2e3e4e5e6e7e8e96a6b6c6d6e6f"
    "f0f1f2f3f4f5f6f7f8f97a7b7c7d7e7f"
)

# Attention Identifier (AID) codes.
_AID_NO_AID = 0x60
_AID_STRUCTURED_FIELD = 0x88
_AID_CLEAR = 0x6D
_SHORT_READ_AIDS = frozenset((_AID_CLEAR, 0x6B, 0x6C, 0x6E))  # CLEAR, PA3, PA1, PA2
_AID_KEYS: dict[int, str] = {
    0x7D: "ENTER",
    _AID_CLEAR: "CLEAR",
    0xF1: "F1",
    0xF2: "F2",
    0xF3: "F3",
    0xF4: "F4",
    0xF5: "F5",
    0xF6: "F6",
    0xF7: "F7",
    0xF8: "F8",
    0xF9: "F9",
    0x7A: "F10",
    0x7B: "F11",
    0x7C: "F12",
}


def _encode_addr(addr: int) -> bytes:
    """Encode a 0-based buffer offset using 12-bit 3270 addressing."""
    if not (0 <= addr < _SCREEN_SIZE):
        raise ValueError(f"3270 buffer address out of range: {addr}")
    return bytes((_CODE_TABLE[(addr >> 6) & 0x3F], _CODE_TABLE[addr & 0x3F]))


def _decode_addr(b1: int, b2: int) -> int | None:
    """Decode a 12-bit or 14-bit 3270 buffer address, rejecting invalid encodings."""
    tag = b1 & 0xC0
    if tag == 0x00:
        addr = ((b1 & 0x3F) << 8) | b2
    elif tag in (0x40, 0xC0):
        if (b2 & 0xC0) == 0x80:
            return None
        addr = ((b1 & 0x3F) << 6) | (b2 & 0x3F)
    else:
        return None
    return addr if addr < _SCREEN_SIZE else None


def _encode_text(text: str) -> bytes:
    """Encode text as cp037, mapping unencodable chars to '?' and bytes < 0x40 to space."""
    out = bytearray()
    for ch in text:
        try:
            b = ch.encode("cp037")[0]
        except UnicodeEncodeError:
            b = 0x6F  # cp037 '?'
        out.append(0x40 if b < 0x40 else b)
    return bytes(out)


def encode(panel: Panel) -> bytes:
    """Encode a 24x80 Panel into a basic 3270 Erase/Write record.

    Places one unprotected input field at row 22 cols 12..71 (bounded by SF bytes at
    col 11 and col 72), sets IC at col 12, and restores the keyboard with reset MDT.
    Because 3270 field attributes wrap around from (22, 72) to (1, 1), all text rows
    1..21, row 22 label (cols 1..9), and rows 23..24 inherit protection without losing
    column 1.
    """
    out = bytearray((_CMD_EW, _WCC_RESTORE))

    for row_idx, raw_line in enumerate(panel.lines[:ROWS]):
        row = row_idx + 1
        limit = _LABEL_MAX_LEN if row == ROW else COLS
        text = raw_line[:limit].rstrip()
        if not text:
            continue
        out.append(_ORDER_SBA)
        out.extend(_encode_addr(row_idx * COLS))
        out.extend(_encode_text(text))

    field_attr = _ATTR_UNPROTECTED_HIDDEN if panel.hidden else _ATTR_UNPROTECTED
    out.append(_ORDER_SBA)
    out.extend(_encode_addr(_FIELD_ATTR_ADDR))
    out.extend((_ORDER_SF, field_attr, _ORDER_IC))

    out.append(_ORDER_SBA)
    out.extend(_encode_addr(_FIELD_END_ADDR))
    out.extend((_ORDER_SF, _ATTR_PROTECTED))

    return bytes(out)


def decode(record: bytes) -> Aid | None:
    """Decode a basic 3270 read-modified inbound record into an Aid, or None if invalid/non-AID."""
    if not record:
        return None

    aid_byte = record[0]
    if aid_byte in (_AID_NO_AID, _AID_STRUCTURED_FIELD):
        return None

    key = _AID_KEYS.get(aid_byte, "UNKNOWN")
    if aid_byte in _SHORT_READ_AIDS:
        return Aid(key=key, text="")

    if len(record) < 3:
        return None
    if _decode_addr(record[1], record[2]) is None:
        return None

    text = ""
    pos = 3
    n = len(record)
    while pos < n:
        if record[pos] != _ORDER_SBA or pos + 3 > n:
            return None
        field_addr = _decode_addr(record[pos + 1], record[pos + 2])
        if field_addr is None:
            return None
        pos += 3
        start = pos
        while pos < n and record[pos] != _ORDER_SBA:
            pos += 1
        if _FIELD_START_ADDR <= field_addr < _FIELD_END_ADDR:
            max_len = _FIELD_END_ADDR - field_addr
            field_bytes = record[start:pos].replace(b"\x00", b"")[:max_len]
            text = field_bytes.decode("cp037")

    return Aid(key=key, text=text)
