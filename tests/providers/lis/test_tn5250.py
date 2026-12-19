"""Tests for native RFC 1205 / IBM 5250 GDS record codec."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from emulators.providers.lis.panel import COL, COLS, ROW, ROWS, WIDTH, Aid, Panel
from emulators.providers.lis.tn5250 import decode, encode


@dataclass(frozen=True)
class _ParsedField:
    attr_row: int
    attr_col: int
    start_row: int
    start_col: int
    ffw1: int
    ffw2: int
    attr: int
    length: int


@dataclass(frozen=True)
class _ParsedOutbound:
    flags: bytes
    opcode: int
    commands: tuple[int, ...]
    wtd_cc1: int | None
    wtd_cc2: int | None
    read_cc1: int | None
    read_cc2: int | None
    ic: tuple[int, int] | None
    fields: tuple[_ParsedField, ...]
    screen: bytes

    def row_bytes(self, row: int) -> bytes:
        start = (row - 1) * COLS
        return self.screen[start : start + COLS]

    def row_text(self, row: int, col_start: int = 1, col_end: int = COLS) -> str:
        raw = self.row_bytes(row)[col_start - 1 : col_end]
        return raw.replace(b"\x00", b"\x40").decode("cp037").rstrip(" ")


def _parse_outbound_record(raw: bytes) -> _ParsedOutbound:
    """Independent RFC 1205 / IBM 5250 outbound record parser for test verification."""
    assert len(raw) >= 10
    rec_len = int.from_bytes(raw[0:2], "big")
    assert rec_len == len(raw)
    assert raw[2:4] == b"\x12\xa0"
    assert raw[4:6] == b"\x00\x00"
    var_hdr_len = raw[6]
    assert var_hdr_len == 4
    flags = raw[7:9]
    opcode = raw[9]

    stream = raw[6 + var_hdr_len :]
    screen = bytearray(ROWS * COLS)
    commands: list[int] = []
    fields: list[_ParsedField] = []
    wtd_cc1: int | None = None
    wtd_cc2: int | None = None
    read_cc1: int | None = None
    read_cc2: int | None = None
    ic: tuple[int, int] | None = None
    pos = 0
    i = 0

    while i < len(stream):
        assert stream[i] == 0x04, f"Expected ESC (0x04) at stream offset {i}, got 0x{stream[i]:02X}"
        cmd = stream[i + 1]
        i += 2
        commands.append(cmd)

        if cmd == 0x40:
            screen = bytearray(ROWS * COLS)
            fields.clear()
            pos = 0
            ic = None
        elif cmd == 0x11:
            wtd_cc1 = stream[i]
            wtd_cc2 = stream[i + 1]
            i += 2
            while i < len(stream) and stream[i] != 0x04:
                b = stream[i]
                if b == 0x11:
                    r, c = stream[i + 1], stream[i + 2]
                    i += 3
                    assert 1 <= r <= ROWS
                    assert 1 <= c <= COLS
                    pos = (r - 1) * COLS + (c - 1)
                elif b == 0x13:
                    r, c = stream[i + 1], stream[i + 2]
                    i += 3
                    assert 1 <= r <= ROWS
                    assert 1 <= c <= COLS
                    ic = (r, c)
                elif b == 0x1D:
                    i += 1
                    ffw1, ffw2 = stream[i], stream[i + 1]
                    i += 2
                    assert (ffw1 & 0xC0) == 0x40
                    attr = stream[i]
                    i += 1
                    assert 0x20 <= attr <= 0x3F
                    length = int.from_bytes(stream[i : i + 2], "big")
                    i += 2
                    attr_row = pos // COLS + 1
                    attr_col = pos % COLS + 1
                    screen[pos] = attr
                    pos = (pos + 1) % (ROWS * COLS)
                    start_row = pos // COLS + 1
                    start_col = pos % COLS + 1
                    fields.append(
                        _ParsedField(
                            attr_row=attr_row,
                            attr_col=attr_col,
                            start_row=start_row,
                            start_col=start_col,
                            ffw1=ffw1,
                            ffw2=ffw2,
                            attr=attr,
                            length=length,
                        )
                    )
                elif 0x20 <= b <= 0x3F:
                    screen[pos] = b
                    pos = (pos + 1) % (ROWS * COLS)
                    i += 1
                else:
                    assert 0x40 <= b < 0xFF, f"Unexpected control byte 0x{b:02X} in WTD text"
                    screen[pos] = b
                    pos = (pos + 1) % (ROWS * COLS)
                    i += 1
        elif cmd == 0x52:
            read_cc1 = stream[i]
            read_cc2 = stream[i + 1]
            i += 2
        else:
            pytest.fail(f"Unexpected 5250 command 0x{cmd:02X}")

    return _ParsedOutbound(
        flags=flags,
        opcode=opcode,
        commands=tuple(commands),
        wtd_cc1=wtd_cc1,
        wtd_cc2=wtd_cc2,
        read_cc1=read_cc1,
        read_cc2=read_cc2,
        ic=ic,
        fields=tuple(fields),
        screen=bytes(screen),
    )


def test_encode_gds_header_and_command_sequence() -> None:
    panel = Panel(lines=("HALCYON CLINICAL LIS", "", "ENTER OPTION BELOW"))
    raw = encode(panel)

    assert not raw.endswith(b"\xff\xef")
    parsed = _parse_outbound_record(raw)
    assert parsed.flags == b"\x00\x00"
    assert parsed.opcode == 0x03
    assert parsed.commands == (0x40, 0x11, 0x52)
    assert parsed.wtd_cc1 == 0x00
    assert parsed.wtd_cc2 is not None
    assert parsed.wtd_cc2 & 0x08  # Restore / unlock keyboard
    assert not (parsed.wtd_cc2 & 0x40)  # Move cursor to IC address
    assert parsed.read_cc1 == 0x00
    assert parsed.read_cc2 == 0x00
    assert parsed.ic == (ROW, COL)
    assert parsed.row_text(1) == "HALCYON CLINICAL LIS"
    assert parsed.row_text(3) == "ENTER OPTION BELOW"


def test_encode_visible_input_field_placement_and_boundaries() -> None:
    lines = [""] * ROWS
    lines[0] = "SIGN ON - HALCYON LIS"
    lines[ROW - 1] = "OPTION:  "
    lines[22] = "F3=Exit   F12=Cancel"
    lines[23] = "READY"

    raw = encode(Panel(lines=tuple(lines), hidden=False))
    parsed = _parse_outbound_record(raw)

    assert len(parsed.fields) == 1
    field = parsed.fields[0]
    assert (field.attr_row, field.attr_col) == (ROW, COL - 1)
    assert (field.start_row, field.start_col) == (ROW, COL)
    assert field.start_col + field.length - 1 == 71
    assert field.length == WIDTH
    assert field.ffw1 == 0x40  # Input, non-bypass, MDT=0, alpha shift
    assert field.ffw2 == 0x00  # Mixed case, no auto-enter
    assert field.attr == 0x24  # Visible underline input field

    row22 = parsed.row_bytes(ROW)
    assert parsed.row_text(ROW, 1, 9) == "OPTION:"
    assert row22[COL - 3] == 0x00  # Col 10 remains blank
    assert row22[COL - 2] == 0x24  # Col 11 holds SF attribute
    assert row22[COL - 1 : COL - 1 + WIDTH] == b"\x00" * WIDTH  # Cols 12..71 empty editable cells
    assert row22[COL + WIDTH - 1] == 0x20  # Col 72 terminates field attribute with Normal (0x20)

    assert parsed.row_text(1) == "SIGN ON - HALCYON LIS"
    assert parsed.row_text(23) == "F3=Exit   F12=Cancel"
    assert parsed.row_text(24) == "READY"
    assert parsed.ic == (22, 12)


def test_encode_hidden_input_field_uses_nondisplay_attribute() -> None:
    lines = [""] * ROWS
    lines[ROW - 1] = "PASSWORD:"
    lines[22] = "F3=Exit"

    raw = encode(Panel(lines=tuple(lines), hidden=True))
    parsed = _parse_outbound_record(raw)

    assert len(parsed.fields) == 1
    field = parsed.fields[0]
    assert (field.attr_row, field.attr_col) == (22, 11)
    assert (field.start_row, field.start_col) == (22, 12)
    assert field.length == 60
    assert field.attr == 0x27  # Non-display (hidden) attribute

    row22 = parsed.row_bytes(ROW)
    assert row22[10] == 0x27  # Col 11: Non-Display
    assert row22[11:71] == b"\x00" * 60  # Cols 12..71: editable password field
    assert row22[71] == 0x20  # Col 72: Normal attribute restores visibility for rows 23-24
    assert parsed.row_text(23) == "F3=Exit"


def test_encode_field_placement_boundaries_overlong_and_empty_panels() -> None:
    lines = ["R" * 100] * 30
    lines[ROW - 1] = "1234567890" + "Z" * 70

    raw = encode(Panel(lines=tuple(lines), hidden=False))
    parsed = _parse_outbound_record(raw)

    assert len(parsed.fields) == 1
    assert parsed.row_text(1) == "R" * COLS
    assert parsed.row_text(24) == "R" * COLS

    # Overlong row 22 text must never overwrite SF at col 11 or editable cols 12..71.
    row22 = parsed.row_bytes(ROW)
    assert row22[10] == 0x24
    assert row22[11:71] == b"\x00" * WIDTH
    assert row22[71] == 0x20

    # Empty panel still produces a valid screen with the single input field and cursor.
    empty_parsed = _parse_outbound_record(encode(Panel(lines=())))
    assert empty_parsed.commands == (0x40, 0x11, 0x52)
    assert len(empty_parsed.fields) == 1
    assert empty_parsed.ic == (ROW, COL)


def test_encode_sanitizes_control_bytes_and_non_cp037_chars() -> None:
    panel = Panel(lines=("HDR\x04\x11\x1d\x00\tEND", "BOX ── OK"))
    parsed = _parse_outbound_record(encode(panel))

    assert parsed.row_text(1) == "HDR     END"
    assert parsed.row_text(2) == "BOX ?? OK"


def test_encode_no_iac_escaping_when_length_contains_ff() -> None:
    # 36 bytes fixed framing + 3 * (3 + 70) = 255 == 0x00FF bytes total.
    panel = Panel(lines=("A" * 70, "B" * 70, "C" * 70))
    raw = encode(panel)

    assert len(raw) == 0x00FF
    assert raw[0:2] == b"\x00\xff"
    assert raw[2:4] == b"\x12\xa0"
    assert not raw.endswith(b"\xff\xef")
    parsed = _parse_outbound_record(raw)
    assert parsed.row_text(1) == "A" * 70
    assert parsed.row_text(2) == "B" * 70
    assert parsed.row_text(3) == "C" * 70


def test_decode_real_enter_with_sba_cp037_bytes() -> None:
    # Real IBM i / tn5250 PUT_GET (0x03) record: cursor (22, 17), AID ENTER (0xF1),
    # SBA (22, 12), CP037 "arjun" (81 99 91 A4 95).
    put_get_rec = bytes.fromhex("0015 12a0 0000 04 0000 03 1611 f1 11160c 819991a495")
    assert decode(put_get_rec) == Aid(key="ENTER", text="arjun")

    # Real lib5250 NO_OP (0x00) record: cursor (22, 16), AID ENTER (0xF1),
    # SBA (22, 12), CP037 "HELP" (C8 C5 D3 D7).
    noop_rec = bytes.fromhex("0014 12a0 0000 04 0000 00 1610 f1 11160c c8c5d3d7")
    assert decode(noop_rec) == Aid(key="ENTER", text="HELP")


def test_decode_enter_without_field_data() -> None:
    raw = bytes.fromhex("000d 12a0 0000 04 0000 03 160c f1")
    assert decode(raw) == Aid(key="ENTER", text="")


@pytest.mark.parametrize(
    ("aid_hex", "expected_key"),
    [
        ("31", "F1"),
        ("32", "F2"),
        ("33", "F3"),
        ("34", "F4"),
        ("35", "F5"),
        ("36", "F6"),
        ("37", "F7"),
        ("38", "F8"),
        ("39", "F9"),
        ("3a", "F10"),
        ("3b", "F11"),
        ("3c", "F12"),
    ],
)
def test_decode_all_function_keys_f1_through_f12(aid_hex: str, expected_key: str) -> None:
    raw = bytes.fromhex(f"000d 12a0 0000 04 0000 03 160c {aid_hex}")
    assert decode(raw) == Aid(key=expected_key, text="")


def test_decode_function_key_with_sba_text() -> None:
    # F5 (0x35) with SBA (22, 12) + CP037 "LIST" (D3 C9 E2 E3).
    raw = bytes.fromhex("0014 12a0 0000 04 0000 03 1610 35 11160c d3c9e2e3")
    assert decode(raw) == Aid(key="F5", text="LIST")


def test_decode_clear_pgup_pgdn_and_unknown_aids() -> None:
    clear_rec = bytes.fromhex("000d 12a0 0000 04 0000 00 0000 bd")
    pgup_rec = bytes.fromhex("000d 12a0 0000 04 0000 03 160c f4")
    pgdn_rec = bytes.fromhex("000d 12a0 0000 04 0000 03 160c f5")
    f13_rec = bytes.fromhex("000d 12a0 0000 04 0000 03 160c b1")
    help_rec = bytes.fromhex("000d 12a0 0000 04 0000 03 160c f3")
    print_rec = bytes.fromhex("000d 12a0 0000 04 0000 03 160c f6")

    assert decode(clear_rec) == Aid(key="CLEAR", text="")
    assert decode(pgup_rec) == Aid(key="PGUP", text="")
    assert decode(pgdn_rec) == Aid(key="PGDN", text="")
    assert decode(f13_rec) == Aid(key="UNKNOWN", text="")
    assert decode(help_rec) == Aid(key="UNKNOWN", text="")
    assert decode(print_rec) == Aid(key="UNKNOWN", text="")


def test_decode_variable_header_lengths() -> None:
    # Minimal GDS record with variable header length 0 (payload begins at offset 7).
    var0 = bytes.fromhex("000a 12a0 0000 00 160c f1")
    assert decode(var0) == Aid(key="ENTER", text="")

    # Extended variable header length 6 (2 extra header bytes before payload at offset 12).
    var6 = bytes.fromhex("000f 12a0 0000 06 0000 03 cafe 160c 33")
    assert decode(var6) == Aid(key="F3", text="")


def test_decode_sba_padding_multiple_fields_and_no_sba() -> None:
    # Internal null becomes space; trailing nulls and EBCDIC spaces (0x40) are stripped.
    padded = bytes.fromhex("0018 12a0 0000 04 0000 03 1612 f1 11160c d3c1c200f1004040")
    assert decode(padded) == Aid(key="ENTER", text="LAB 1")

    # Multiple SBAs: prefers the editable field at (22, 12) over (5, 10).
    multi = bytes.fromhex("0017 12a0 0000 04 0000 03 160e f1 11050a d5d6 11160c d6d2")
    assert decode(multi) == Aid(key="ENTER", text="OK")

    # Raw CP037 field bytes without SBA (e.g. Read Input Fields response).
    no_sba = bytes.fromhex("0011 12a0 0000 04 0000 03 160c f1 c8c5d3d7")
    assert decode(no_sba) == Aid(key="ENTER", text="HELP")

    # Truncated trailing SBA is handled safely without raising.
    trunc_sba = bytes.fromhex("000f 12a0 0000 04 0000 03 160c f1 1116")
    assert decode(trunc_sba) == Aid(key="ENTER", text="")


def test_decode_negative_response_and_control_signals_return_none() -> None:
    # RFC 1205 Negative Responses (ERR flag 0x80 + 4-byte SNA sense code).
    neg_invalid_order = bytes.fromhex("000e 12a0 0000 04 8000 00 1005012b")
    neg_invalid_addr = bytes.fromhex("000e 12a0 0000 04 8000 03 10050122")
    # Out-of-band SNA control signals: Attention, System Request, Test Request.
    atn = bytes.fromhex("000a 12a0 0000 04 4000 00")
    srq = bytes.fromhex("000e 12a0 0000 04 2000 00 c1c2c3c4")
    trq = bytes.fromhex("000a 12a0 0000 04 1000 00")

    assert decode(neg_invalid_order) is None
    assert decode(neg_invalid_addr) is None
    assert decode(atn) is None
    assert decode(srq) is None
    assert decode(trq) is None


@pytest.mark.parametrize(
    "bad_record",
    [
        b"",
        b"\x00\x05\x12\xa0\x00",
        bytes.fromhex("000d 12a1 0000 04 0000 03 160c f1"),  # Wrong GDS record type
        bytes.fromhex("0020 12a0 0000 04 0000 03 160c f1"),  # Declared length > buffer
        bytes.fromhex("0006 12a0 0000 04 0000 03 160c f1"),  # Declared length < fixed+varlen
        bytes.fromhex("000d 12a0 0000 09 0000 03 160c f1"),  # var_hdr_len exceeds record
        bytes.fromhex("000a 12a0 0000 04 0000 03"),  # Empty payload
        bytes.fromhex("000c 12a0 0000 04 0000 03 160c"),  # Missing AID byte
    ],
)
def test_decode_malformed_and_truncated_records_return_none(bad_record: bytes) -> None:
    assert decode(bad_record) is None


def test_decode_ignores_trailing_bytes_after_declared_record_length() -> None:
    raw = bytes.fromhex("000d 12a0 0000 04 0000 03 160c f1 deadbeef")
    assert decode(raw) == Aid(key="ENTER", text="")
