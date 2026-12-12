"""Google Healthcare's schemaless HL7v2 representation and response messages."""

from __future__ import annotations

import base64
import re
from datetime import datetime
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext


def _segment(row: list[str]) -> dict[str, Any]:
    fields = {}
    for pos, field in enumerate(row):
        if row[0] == "MSH" and pos == 1:
            fields["1"] = field
            continue
        repeats = field.split("~")
        for i, item in enumerate(repeats):
            key = str(pos) if len(repeats) == 1 else f"{pos}[{i}]"
            for j, component in enumerate(item.split("^"), 1):
                prefix = f"{key}.{j}" if "^" in item else key
                for k, part in enumerate(component.split("&"), 1):
                    if part:
                        fields[f"{prefix}.{k}" if "&" in component else prefix] = part
    return {"segmentId": row[0], "fields": fields}


def _timestamp(value: str) -> str:
    match = re.fullmatch(r"(\d{8})(\d{2}(?:\d{2}(?:\d{2})?)?)?(\.\d{1,4})?([+-]\d{4})?", value)
    if not match:
        raise ValueError("Invalid MSH-7")
    day, time, fraction, offset = match.groups("")
    when = datetime.strptime(day + time.ljust(6, "0") + (offset or "+0000"), "%Y%m%d%H%M%S%z")
    return isoformat_z(when)[:-1] + fraction + "Z"


def parse(raw: bytes) -> dict[str, Any]:
    rows = [s.split("|") for s in raw.decode().strip("\r\n").splitlines()]
    if not rows or any(not re.fullmatch("[A-Z0-9]{3}", row[0]) for row in rows):
        raise ValueError("Invalid segment")
    msh = rows[0]
    if len(msh) < 12 or msh[:2] != ["MSH", "^~\\&"] or not all(msh[8:12]):
        raise ValueError("Invalid message header")
    message: dict[str, Any] = {
        "messageType": msh[8].split("^")[0],
        "parsedData": {"segments": [_segment(row) for row in rows]},
    }
    if msh[3]:
        message["sendFacility"] = msh[3]
    if msh[6]:
        message["sendTime"] = _timestamp(msh[6])
    patients = []
    for row in rows:
        if row[0] == "PID":
            for field in row[2:5]:
                for repetition in field.split("~"):
                    parts = repetition.split("^")
                    if parts[0]:
                        patient = {"value": parts[0]}
                        if len(parts) > 4 and parts[4]:
                            patient["type"] = parts[4]
                        patients.append(patient)
    if patients:
        message["patientIds"] = patients
    return message


def acknowledge(ctx: ProviderContext, raw: bytes, status: str) -> str:
    """Swap receiver and sender, echoing the inbound message control ID in MSA-2."""
    header = raw.decode(errors="replace").splitlines()[:1]
    msh = (header or [""])[0].split("|") + [""] * 12
    when = ctx.clock.now().strftime("%Y%m%d%H%M%S")
    ack = [
        "MSH",
        "^~\\&",
        *msh[4:6],
        *msh[2:4],
        when,
        "",
        "ACK",
        ctx.ids.guid(),
        msh[10] or "T",
        msh[11] or "2.5",
    ]
    return base64.b64encode(("|".join(ack) + f"\rMSA|{status}|{msh[9]}").encode()).decode()
