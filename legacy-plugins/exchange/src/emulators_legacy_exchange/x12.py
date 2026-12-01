"""A bounded, self-authored X12 214 shipment status interchange profile."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from emulators_legacy_exchange import ExchangeError

FIXTURE = {
    "shipment_id": "SHP000001",
    "tracking_id": "TRACK000001",
    "carrier": "HALC",
    "status": "X1",
    "reason": "NS",
    "date": "2026-10-16",
    "time": "13:00",
    "timezone": "ET",
    "city": "Toronto",
    "state": "ON",
    "country": "CA",
}


def _delimiters(element: str, component: str, segment: str) -> None:
    chars = (element, component, segment)
    if len(set(chars)) != 3 or any(
        len(c) != 1 or not c.isascii() or not c.isprintable() or c.isalnum() or c.isspace() for c in chars
    ):
        raise ExchangeError("separators must be three distinct printable ASCII punctuation characters")


def _token(value: Any, label: str, pattern: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value, flags=re.ASCII):
        raise ExchangeError(f"invalid {label}")
    return value


def _validate(payload: dict[str, Any]) -> None:
    for key in ("shipment_id", "tracking_id"):
        _token(payload.get(key), key, r"[A-Z0-9]{1,30}")
    _token(payload.get("carrier"), "carrier", r"[A-Z0-9]{2,4}")
    _token(payload.get("status"), "status", r"[A-Z0-9]{2}")
    _token(payload.get("reason"), "reason", r"[A-Z0-9]{2}")
    if payload["status"] not in ("X1", "AF", "D1") or payload["reason"] not in ("NS", "A1"):
        raise ExchangeError("status or reason outside this profile")
    _token(payload.get("timezone"), "timezone", r"[A-Z]{2}")
    _token(payload.get("city"), "city", r"[A-Za-z0-9 ]{1,30}")
    for key in ("state", "country"):
        _token(payload.get(key), key, r"[A-Z]{2}")
    try:
        stamp = datetime.strptime(f"{payload.get('date')} {payload.get('time')}", "%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise ExchangeError("invalid status date or time") from exc
    if stamp.strftime("%Y-%m-%d %H:%M") != f"{payload.get('date')} {payload.get('time')}":
        raise ExchangeError("status date/time must be YYYY-MM-DD and HH:MM")


def encode(
    payload: dict[str, Any],
    *,
    element: str = "*",
    component: str = ":",
    segment: str = "~",
    line_break: str = "none",
) -> bytes:
    _delimiters(element, component, segment)
    if line_break not in ("none", "lf", "crlf"):
        raise ExchangeError("line break must be none, lf or crlf")
    _validate(payload)
    for key, value in payload.items():
        if key in ("date", "time"):
            continue
        if isinstance(value, str) and any(c in value for c in (element, component, segment, "\r", "\n")):
            raise ExchangeError("payload contains a separator")
    d = element
    isa = d.join(
        [
            "ISA",
            "00",
            " " * 10,
            "00",
            " " * 10,
            "ZZ",
            f"{'HALCYON':<15}",
            "ZZ",
            f"{'RECEIVER':<15}",
            "261016",
            "1300",
            "U",
            "00401",
            "000000001",
            "0",
            "T",
            component,
        ]
    )
    if len(isa) != 105:
        raise ExchangeError("internal ISA width error")
    segments = [
        isa,
        d.join(["GS", "QM", "HALCYON", "RECEIVER", "20261016", "1300", "1", "X", "004010"]),
        d.join(["ST", "214", "0001"]),
        d.join(["B10", payload["tracking_id"], payload["shipment_id"], payload["carrier"]]),
        d.join(
            [
                "AT7",
                payload["status"],
                payload["reason"],
                "",
                "",
                payload["date"].replace("-", ""),
                payload["time"].replace(":", ""),
                payload["timezone"],
            ]
        ),
        d.join(["MS1", payload["city"], payload["state"], payload["country"]]),
        d.join(["SE", "5", "0001"]),
        d.join(["GE", "1", "1"]),
        d.join(["IEA", "1", "000000001"]),
    ]
    line = {"none": "", "lf": "\n", "crlf": "\r\n"}[line_break]
    return (segment + line).join(segments).encode("ascii") + (segment + line).encode("ascii")


def decode(data: bytes) -> list[dict[str, Any]]:
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ExchangeError("interchange must be ASCII") from exc
    if len(text) < 106 or not text.startswith("ISA"):
        raise ExchangeError("truncated or missing ISA header")
    element, component, segment = text[3], text[104], text[105]
    _delimiters(element, component, segment)
    if not text.rstrip("\r\n").endswith(segment):
        raise ExchangeError("truncated interchange: missing final segment terminator")
    segments = text.split(segment)
    if segments[-1].strip("\r\n"):
        raise ExchangeError("unexpected trailing data")
    rows = [part.lstrip("\r\n").split(element) for part in segments[:-1]]
    if len(rows) != 9 or [row[0] for row in rows] != [
        "ISA",
        "GS",
        "ST",
        "B10",
        "AT7",
        "MS1",
        "SE",
        "GE",
        "IEA",
    ]:
        raise ExchangeError("expected exactly one supported ISA/GS/ST 214 transaction")
    isa, gs, st, b10, at7, ms1, se, ge, iea = rows
    if len(isa) != 17 or len(element.join(isa)) != 105 or isa[16] != component:
        raise ExchangeError("malformed fixed-width ISA")
    if [len(x) for x in isa[1:]] != [2, 10, 2, 10, 2, 15, 2, 15, 6, 4, 1, 5, 9, 1, 1, 1]:
        raise ExchangeError("invalid ISA field widths")
    if not re.fullmatch(r"[0-9]{9}", isa[13]):
        raise ExchangeError("invalid ISA control id")
    if len(gs) != 9 or gs[1] != "QM" or not re.fullmatch(r"[0-9]{1,9}", gs[6]):
        raise ExchangeError("invalid GS group")
    if len(st) != 3 or st[1] != "214" or not re.fullmatch(r"[A-Z0-9]{4,9}", st[2]):
        raise ExchangeError("invalid ST transaction")
    if len(se) != 3 or se[1] != "5" or se[2] != st[2]:
        raise ExchangeError("SE segment count or transaction control id mismatch")
    if len(ge) != 3 or ge[1] != "1" or ge[2] != gs[6]:
        raise ExchangeError("GE group count or control id mismatch")
    if len(iea) != 3 or iea[1] != "1" or iea[2] != isa[13]:
        raise ExchangeError("IEA interchange count or control id mismatch")
    if len(b10) != 4 or len(at7) != 8 or len(ms1) != 4 or at7[3:5] != ["", ""]:
        raise ExchangeError("invalid bounded B10, AT7, or MS1 segment")
    if not re.fullmatch(r"[0-9]{8}", at7[5]) or not re.fullmatch(r"[0-9]{4}", at7[6]):
        raise ExchangeError("invalid status date or time")
    payload = {
        "tracking_id": b10[1],
        "shipment_id": b10[2],
        "carrier": b10[3],
        "status": at7[1],
        "reason": at7[2],
        "date": f"{at7[5][:4]}-{at7[5][4:6]}-{at7[5][6:]}",
        "time": f"{at7[6][:2]}:{at7[6][2:]}",
        "timezone": at7[7],
        "city": ms1[1],
        "state": ms1[2],
        "country": ms1[3],
    }
    _validate(payload)
    source_id = f"{payload['shipment_id']}:{at7[5]}{at7[6]}:{payload['status']}"
    return [{"source": "x12", "entity": "shipment_status", "source_id": source_id, "payload": payload}]
