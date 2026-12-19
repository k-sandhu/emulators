"""Unit and wire-vector tests for basic TN3270 (RFC 1576) 24x80 codec."""

from __future__ import annotations

import pytest

from emulators.providers.lis.panel import COLS, ROWS, Aid, Panel
from emulators.providers.lis.tn3270 import decode, encode

_SCREEN_SIZE = ROWS * COLS


def _decode_baddr(b1: int, b2: int) -> int:
    if (b1 & 0xC0) == 0x00:
        return ((b1 & 0x3F) << 8) | b2
    return ((b1 & 0x3F) << 6) | (b2 & 0x3F)


def _apply_ew(stream: bytes) -> tuple[bytearray, dict[int, int], int, int]:
    """Minimal 3270 Erase/Write buffer interpreter for verifying encoded screens."""
    assert stream[0] == 0xF5  # Erase/Write
    wcc = stream[1]
    buf = bytearray(_SCREEN_SIZE)
    fields: dict[int, int] = {}
    baddr = 0
    cursor = -1
    pos = 2
    while pos < len(stream):
        b = stream[pos]
        if b == 0x11:  # SBA
            baddr = _decode_baddr(stream[pos + 1], stream[pos + 2])
            pos += 3
        elif b == 0x1D:  # SF
            fields[baddr] = stream[pos + 1]
            baddr = (baddr + 1) % _SCREEN_SIZE
            pos += 2
        elif b == 0x13:  # IC
            cursor = baddr
            pos += 1
        else:
            assert b >= 0x40, f"Unexpected control/order byte 0x{b:02x} in text"
            buf[baddr] = b
            fields.pop(baddr, None)
            baddr = (baddr + 1) % _SCREEN_SIZE
            pos += 1
    return buf, fields, cursor, wcc


def _effective_attr(fields: dict[int, int], addr: int) -> int:
    """Return the active field attribute covering addr (with 3270 buffer wrap-around)."""
    for step in range(_SCREEN_SIZE):
        pos = (addr - step) % _SCREEN_SIZE
        if pos in fields:
            return fields[pos]
    raise AssertionError("Screen is unformatted (no SF attribute bytes)")


def test_encode_empty_panel_wire_vector():
    data = encode(Panel(lines=()))
    assert data == b"\xf5\xc3\x11\x5a\x5a\x1d\x40\x13\x11\x5b\xd7\x1d\x60"


def test_encode_hidden_panel_wire_vector():
    data = encode(Panel(lines=(), hidden=True))
    assert data == b"\xf5\xc3\x11\x5a\x5a\x1d\x4c\x13\x11\x5b\xd7\x1d\x60"


def test_encode_text_and_label_wire_vector():
    lines = ["HALCYON LIS"] + [""] * 20 + ["Command:"]
    data = encode(Panel(lines=tuple(lines)))
    expected = (
        b"\xf5\xc3"
        b"\x11\x40\x40\xc8\xc1\xd3\xc3\xe8\xd6\xd5\x40\xd3\xc9\xe2"  # row 1: HALCYON LIS
        b"\x11\x5a\x50\xc3\x96\x94\x94\x81\x95\x84\x7a"  # row 22: Command:
        b"\x11\x5a\x5a\x1d\x40\x13"  # SF unprotected at (22,11) + IC at (22,12)
        b"\x11\x5b\xd7\x1d\x60"  # SF protected at (22,72)
    )
    assert data == expected


def test_encode_layout_protection_and_cursor():
    lines = tuple(
        ["H" + "X" * 79]
        + [f"ROW {r:02d}" for r in range(2, 22)]
        + ["Password:"]
        + ["F2=Help", "END" + " " * 76 + "!"]
    )
    data = encode(Panel(lines=lines, hidden=True))
    buf, fields, cursor, wcc = _apply_ew(data)

    # WCC sets keyboard restore (0x02) and reset MDT (0x01).
    assert wcc & 0x03 == 0x03
    # Exactly two SF bytes: input start at (22,11) and closing protected at (22,72).
    assert fields == {1690: 0x4C, 1751: 0x60}
    # Cursor at (22,12).
    assert cursor == 1691
    # Row 1 col 1 is preserved (not stolen by an SF byte).
    assert buf[0:80].decode("cp037") == "H" + "X" * 79
    # Row 24 col 80 is preserved.
    assert buf[23 * 80 : 24 * 80].decode("cp037") == "END" + " " * 76 + "!"
    # Row 22 label cols 1..9 are preserved and protected.
    assert buf[21 * 80 : 21 * 80 + 9].decode("cp037") == "Password:"
    for addr in range(21 * 80, 21 * 80 + 10):
        assert _effective_attr(fields, addr) & 0x20  # protected
    # Editable field at row 22 cols 12..71 is unprotected, non-display, and null-initialized.
    for addr in range(1691, 1751):
        attr = _effective_attr(fields, addr)
        assert not (attr & 0x20)
        assert attr & 0x0C == 0x0C
        assert buf[addr] == 0x00
    # Rows 1..21 and 23..24 inherit protection via buffer wrap-around.
    for addr in list(range(0, 21 * 80)) + list(range(22 * 80, _SCREEN_SIZE)):
        assert _effective_attr(fields, addr) & 0x20


def test_encode_truncates_and_scrubs_control_bytes():
    lines = ["A\x00\x11\x1d\nB" + "Z" * 100] + [""] * 20 + ["LABEL12345OVERFLOW" + "Q" * 60]
    lines += ["R23", "R24", "R25-DROPPED"]
    data = encode(Panel(lines=tuple(lines)))
    buf, fields, cursor, _ = _apply_ew(data)

    assert cursor == 1691
    assert fields == {1690: 0x40, 1751: 0x60}
    assert buf[0:6].decode("cp037") == "A    B"
    assert buf[6:80].decode("cp037") == "Z" * 74
    assert buf[21 * 80 : 21 * 80 + 10].decode("cp037") == "LABEL12345"
    assert buf[1691:1751] == b"\x00" * 60
    assert buf[22 * 80 : 22 * 80 + 3].decode("cp037") == "R23"
    assert buf[23 * 80 : 23 * 80 + 3].decode("cp037") == "R24"


def test_encode_replaces_non_cp037_and_does_not_iac_escape():
    data = encode(Panel(lines=("ok\u20ac", "\x9f")))
    buf, _, _, _ = _apply_ew(data)
    assert buf[0:3].decode("cp037") == "ok?"
    # U+009F encodes to single 0xFF in cp037; codec must not double-escape it.
    assert data.count(b"\xff") == 1
    assert b"\xff\xff" not in data


def test_decode_enter_12bit_wire_vector():
    # ENTER, cursor at (22, 15)=1694 (0x5A 0x5E), SBA(22, 12)=1691 (0x5A 0x5B), "abc"
    assert decode(b"\x7d\x5a\x5e\x11\x5a\x5b\x81\x82\x83") == Aid(key="ENTER", text="abc")


def test_decode_enter_14bit_wire_vector():
    # ENTER, cursor at (22, 12)=1691 (0x06 0x9B), SBA(22, 12)=1691 (0x06 0x9B), "CBC"
    assert decode(b"\x7d\x06\x9b\x11\x06\x9b\xc3\xc2\xc3") == Aid(key="ENTER", text="CBC")


def test_decode_mixed_and_boundary_addresses():
    # 12-bit cursor (1, 1)=0 and 14-bit SBA (22, 12)=1691
    assert decode(b"\x7d\x40\x40\x11\x06\x9b\xc1") == Aid(key="ENTER", text="A")
    # Last valid cell (24, 80)=1919 in 12-bit (0x5D 0x7F) and 14-bit (0x07 0x7F)
    assert decode(b"\x7d\x5d\x7f") == Aid(key="ENTER", text="")
    assert decode(b"\x7d\x07\x7f") == Aid(key="ENTER", text="")


@pytest.mark.parametrize(
    ("aid_byte", "expected_key"),
    [
        (0xF1, "F1"),
        (0xF2, "F2"),
        (0xF3, "F3"),
        (0xF4, "F4"),
        (0xF5, "F5"),
        (0xF6, "F6"),
        (0xF7, "F7"),
        (0xF8, "F8"),
        (0xF9, "F9"),
        (0x7A, "F10"),
        (0x7B, "F11"),
        (0x7C, "F12"),
    ],
)
def test_decode_pf_keys(aid_byte: int, expected_key: str):
    rec = bytes((aid_byte, 0x5A, 0x5B))
    assert decode(rec) == Aid(key=expected_key, text="")
    rec_with_text = rec + b"\x11\x5a\x5b" + "Q".encode("cp037")
    assert decode(rec_with_text) == Aid(key=expected_key, text="Q")


def test_decode_short_reads_and_unknown_aids():
    assert decode(b"\x6d") == Aid(key="CLEAR", text="")
    assert decode(b"\x6d\x5a\x5b") == Aid(key="CLEAR", text="")
    assert decode(b"\x6c") == Aid(key="UNKNOWN", text="")  # PA1
    assert decode(b"\x6e") == Aid(key="UNKNOWN", text="")  # PA2
    assert decode(b"\x6b") == Aid(key="UNKNOWN", text="")  # PA3
    # PF13 (0xC1) is valid framing but unmapped in Aid.key set
    assert decode(b"\xc1\x5a\x5b\x11\x5a\x5b\x96\x92") == Aid(key="UNKNOWN", text="ok")


def test_decode_nulls_spaces_clamping_and_field_isolation():
    # Null bytes inside field are stripped; user spaces are preserved.
    payload = b"\x00" + "  a b  ".encode("cp037") + b"\x00\x00"
    assert decode(b"\x7d\x5a\x5b\x11\x5a\x5b" + payload) == Aid(key="ENTER", text="  a b  ")

    # Over-long field data is clamped to WIDTH (60).
    too_long = ("X" * 75).encode("cp037")
    assert decode(b"\x7d\x5a\x5b\x11\x5a\x5b" + too_long) == Aid(key="ENTER", text="X" * 60)

    # SBA outside row 22 cols 12..71 is ignored (no leakage into Aid.text).
    outside = b"\x11\x40\x40" + "SECRET".encode("cp037")
    assert decode(b"\x7d\x5a\x5b" + outside) == Aid(key="ENTER", text="")

    # Multiple SBAs: only the editable field is captured.
    inside = b"\x11\x5a\x5b" + "OK".encode("cp037")
    assert decode(b"\x7d\x5a\x5b" + outside + inside) == Aid(key="ENTER", text="OK")

    # SBA starting mid-field at (22, 15)=1694 clamps to remaining 57 columns.
    mid = b"\x11\x5a\x5e" + ("Y" * 70).encode("cp037")
    assert decode(b"\x7d\x5a\x5e" + mid) == Aid(key="ENTER", text="Y" * 57)


@pytest.mark.parametrize(
    "bad_record",
    [
        b"",  # empty
        b"\x60",  # NO AID
        b"\x88\x00\x05\x81\x80\x80",  # structured field reply
        b"\x7d",  # ENTER missing cursor
        b"\x7d\x5a",  # ENTER truncated cursor
        b"\xf1",  # F1 missing cursor
        b"\xf1\x5a",  # F1 truncated cursor
        b"\x7d\x80\x40",  # invalid cursor high bits
        b"\x7d\x5a\x80",  # invalid 12-bit cursor low byte high bits
        b"\x7d\x07\x80",  # 14-bit cursor out of bounds (1920)
        b"\x7d\x5e\x40",  # 12-bit cursor out of bounds (1920)
        b"\x7d\x5a\x5b\x00",  # garbage byte instead of SBA
        b"\x7d\x5a\x5b\xc1\xc2",  # text without leading SBA
        b"\x7d\x5a\x5b\x11",  # truncated SBA (0 addr bytes)
        b"\x7d\x5a\x5b\x11\x5a",  # truncated SBA (1 addr byte)
        b"\x7d\x5a\x5b\x11\x80\x40",  # invalid SBA high bits
        b"\x7d\x5a\x5b\x11\x5a\x80",  # invalid 12-bit SBA low byte high bits
        b"\x7d\x5a\x5b\x11\x07\x80",  # 14-bit SBA out of bounds (1920)
        b"\x7d\x5a\x5b\x11\x5e\x40",  # 12-bit SBA out of bounds (1920)
        b"\x7d\x5a\x5b\x11\x5a\x5b\xc1\x11\x5a",  # second SBA truncated
    ],
)
def test_decode_malformed_and_non_aid(bad_record: bytes):
    assert decode(bad_record) is None
