"""HL7v2 parser, inbound ORM^O01/ORU^R01 router, ACK builder, and outbound ORU^R01 generator."""

from __future__ import annotations

from typing import Any

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .catalog import PANEL_BY_ID, resolve_panel, resolve_test
from .engine import cancel_order, create_order, enter_results, verify_order

_PRIORITY_TO_HL7 = {"stat": "S", "asap": "A", "routine": "R"}
_HL7_TO_PRIORITY = {
    "S": "stat",
    "STAT": "stat",
    "A": "asap",
    "ASAP": "asap",
    "R": "routine",
    "ROUTINE": "routine",
}
_STATUS_TO_HL7 = {
    "ordered": "SC",
    "collected": "SC",
    "in_lab": "IP",
    "preliminary": "P",
    "final": "F",
    "amended": "C",
    "cancelled": "CA",
}


def _field(seg: list[str], idx: int) -> str:
    return seg[idx].strip() if idx < len(seg) else ""


def _comp(value: str, idx: int = 0) -> str:
    parts = value.split("^")
    return parts[idx].strip() if idx < len(parts) else ""


def _hl7_ts(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    return parse_instant(iso_str).strftime("%Y%m%d%H%M%S")


def build_ack(
    ctx: ProviderContext,
    raw: str,
    ack_code: str,
    text: str = "",
) -> str:
    """Build a spec-valid HL7v2 ACK swapping sender/receiver and echoing MSH-10 in MSA-2."""
    lines = [line for line in raw.replace("\r\n", "\r").replace("\n", "\r").split("\r") if line.strip()]
    msh = lines[0].split("|") if lines and lines[0].startswith("MSH|") else []
    send_app = _field(msh, 2) or "EMR"
    send_fac = _field(msh, 3) or "EXT"
    recv_app = _field(msh, 4) or "LIS"
    recv_fac = _field(msh, 5) or "HALCYON"
    msg_type = _field(msh, 8)
    trigger = _comp(msg_type, 1)
    ack_type = f"ACK^{trigger}" if trigger else "ACK"
    orig_ctrl = _field(msh, 9) or "UNKNOWN"
    proc_id = _field(msh, 10) or "P"
    version = _field(msh, 11) or "2.5.1"
    ts = ctx.clock.now().strftime("%Y%m%d%H%M%S")
    ack_ctrl = ctx.ids.prefixed("ACK", 12, sep="-")

    msh_seg = f"MSH|^~\\&|{recv_app}|{recv_fac}|{send_app}|{send_fac}|{ts}||{ack_type}|{ack_ctrl}|{proc_id}|{version}"
    msa_seg = f"MSA|{ack_code}|{orig_ctrl}|{text}" if text else f"MSA|{ack_code}|{orig_ctrl}"
    return f"{msh_seg}\r{msa_seg}\r"


def _locate_order(
    ctx: ProviderContext,
    *,
    filler_id: str,
    placer_id: str,
    mrn: str,
    panel_id: str | None = None,
) -> Record | None:
    if filler_id:
        if order := ctx.store["orders"].get(filler_id):
            return order
        if order := ctx.store["orders"].first(accession_number=filler_id):
            return order
    if placer_id:
        if order := ctx.store["orders"].first(placer_order_number=placer_id):
            return order
        if order := ctx.store["orders"].first(accession_number=placer_id):
            return order
    if mrn:
        candidates = [
            o
            for o in reversed(ctx.store["orders"].values())
            if o["patient_mrn"] == mrn and o["status"] != "cancelled"
        ]
        if panel_id:
            for o in candidates:
                if panel_id in o["panels"]:
                    return o
        if candidates:
            return candidates[0]
    return None


def _log_hl7(
    ctx: ProviderContext,
    *,
    direction: str,
    message_type: str,
    control_id: str,
    raw: str,
    ack_code: str | None = None,
    ack: str | None = None,
    order_id: str | None = None,
) -> Record:
    rec: Record = {
        "id": ctx.ids.prefixed("hl7", 16),
        "direction": direction,
        "message_type": message_type,
        "control_id": control_id,
        "order_id": order_id,
        "ack_code": ack_code,
        "raw": raw,
        "ack": ack,
        "timestamp": isoformat_z(ctx.clock.now()),
    }
    ctx.store["hl7_messages"].put(rec)
    return rec


async def ingest_hl7(ctx: ProviderContext, raw: str, *, actor: str = "hl7") -> Record:
    """Parse and process an inbound HL7v2 message (ORM^O01 or ORU^R01) and return audit + ACK."""
    lines = [line for line in raw.replace("\r\n", "\r").replace("\n", "\r").split("\r") if line.strip()]
    if not lines or not lines[0].startswith("MSH|"):
        ack = build_ack(ctx, raw, "AR", "Invalid HL7v2 message: missing MSH segment")
        return _log_hl7(
            ctx,
            direction="inbound",
            message_type="UNKNOWN",
            control_id="UNKNOWN",
            raw=raw,
            ack_code="AR",
            ack=ack,
        )

    segments = [line.split("|") for line in lines]
    msh = segments[0]
    if len(msh) < 10 or _field(msh, 1) != "^~\\&" or not _field(msh, 8) or not _field(msh, 9):
        ack = build_ack(ctx, raw, "AR", "Malformed MSH header")
        return _log_hl7(
            ctx,
            direction="inbound",
            message_type=_field(msh, 8) or "UNKNOWN",
            control_id=_field(msh, 9) or "UNKNOWN",
            raw=raw,
            ack_code="AR",
            ack=ack,
        )

    msg_type = _field(msh, 8)
    base_type = _comp(msg_type, 0).upper()
    ctrl_id = _field(msh, 9)

    pid = next((s for s in segments if s[0] == "PID"), [])
    orc = next((s for s in segments if s[0] == "ORC"), [])
    obrs = [s for s in segments if s[0] == "OBR"]
    obxs = [s for s in segments if s[0] == "OBX"]
    dg1s = [s for s in segments if s[0] == "DG1"]

    mrn = _comp(_field(pid, 3), 0)

    if base_type == "ORM":
        order_ctrl = _field(orc, 1).upper() or "NW"
        placer = _field(orc, 2) or (_field(obrs[0], 2) if obrs else "")
        filler = _field(orc, 3) or (_field(obrs[0], 3) if obrs else "")
        provider_id = _comp(_field(orc, 12), 0) or None

        if order_ctrl == "NW":
            panel_refs: list[str] = []
            priority = "routine"
            for obr in obrs:
                svc = _field(obr, 4)
                code = _comp(svc, 0)
                if code:
                    panel_refs.append(code)
                p_raw = _field(obr, 5).upper()
                if p_raw in _HL7_TO_PRIORITY:
                    priority = _HL7_TO_PRIORITY[p_raw]
            icd10s = [_comp(_field(d, 3), 0) for d in dg1s if _comp(_field(d, 3), 0)]
            try:
                order, _ = await create_order(
                    ctx,
                    patient_mrn=mrn,
                    panel_refs=panel_refs,
                    ordering_provider_id=provider_id,
                    priority=priority,
                    icd10_codes=icd10s or ["Z00.00"],
                    placer_order_number=placer or None,
                    actor=actor,
                )
            except EmulatorError as exc:
                msg = (
                    exc.body.get("error", {}).get("message", str(exc))
                    if isinstance(exc.body, dict)
                    else str(exc)
                )
                ack = build_ack(ctx, raw, "AE", msg)
                return _log_hl7(
                    ctx,
                    direction="inbound",
                    message_type=msg_type,
                    control_id=ctrl_id,
                    raw=raw,
                    ack_code="AE",
                    ack=ack,
                )
            ack = build_ack(ctx, raw, "AA", f"Order {order['id']} accepted ({order['accession_number']})")
            return _log_hl7(
                ctx,
                direction="inbound",
                message_type=msg_type,
                control_id=ctrl_id,
                raw=raw,
                ack_code="AA",
                ack=ack,
                order_id=order["id"],
            )

        if order_ctrl == "CA":
            order = _locate_order(ctx, filler_id=filler, placer_id=placer, mrn=mrn)
            if order is None:
                ack = build_ack(ctx, raw, "AE", "Order not found for cancellation")
                return _log_hl7(
                    ctx,
                    direction="inbound",
                    message_type=msg_type,
                    control_id=ctrl_id,
                    raw=raw,
                    ack_code="AE",
                    ack=ack,
                )
            try:
                await cancel_order(ctx, order["id"], reason="Cancelled via HL7 ORM^O01 (CA)", actor=actor)
            except EmulatorError as exc:
                msg = (
                    exc.body.get("error", {}).get("message", str(exc))
                    if isinstance(exc.body, dict)
                    else str(exc)
                )
                ack = build_ack(ctx, raw, "AE", msg)
                return _log_hl7(
                    ctx,
                    direction="inbound",
                    message_type=msg_type,
                    control_id=ctrl_id,
                    raw=raw,
                    ack_code="AE",
                    ack=ack,
                    order_id=order["id"],
                )
            ack = build_ack(ctx, raw, "AA", f"Order {order['id']} cancelled")
            return _log_hl7(
                ctx,
                direction="inbound",
                message_type=msg_type,
                control_id=ctrl_id,
                raw=raw,
                ack_code="AA",
                ack=ack,
                order_id=order["id"],
            )

        ack = build_ack(ctx, raw, "AR", f"Unsupported ORM order control '{order_ctrl}'")
        return _log_hl7(
            ctx,
            direction="inbound",
            message_type=msg_type,
            control_id=ctrl_id,
            raw=raw,
            ack_code="AR",
            ack=ack,
        )

    if base_type == "ORU":
        obr0 = obrs[0] if obrs else []
        placer = _field(obr0, 2) or _field(orc, 2)
        filler = _field(obr0, 3) or _field(orc, 3)
        panel_ref = _comp(_field(obr0, 4), 0)
        resolved_panel = resolve_panel(panel_ref) if panel_ref else None
        order = _locate_order(
            ctx,
            filler_id=filler,
            placer_id=placer,
            mrn=mrn,
            panel_id=resolved_panel["id"] if resolved_panel else None,
        )
        if order is None:
            ack = build_ack(ctx, raw, "AE", "No matching order or accession found for ORU^R01")
            return _log_hl7(
                ctx,
                direction="inbound",
                message_type=msg_type,
                control_id=ctrl_id,
                raw=raw,
                ack_code="AE",
                ack=ack,
            )

        items: list[dict[str, Any]] = []
        for obx in obxs:
            obs_id = _field(obx, 3)
            code = _comp(obs_id, 0) or _comp(obs_id, 1)
            val_raw = _field(obx, 5)
            units = _field(obx, 6)
            if not code or not val_raw:
                continue
            test_def = resolve_test(code) or resolve_test(_comp(obs_id, 1))
            if test_def is None:
                continue
            val: Any = val_raw
            if test_def["value_type"] == "numeric":
                try:
                    val = float(val_raw)
                except ValueError:
                    continue
            items.append(
                {
                    "test_code": test_def["code"],
                    "value": val,
                    "units": units or test_def["units"],
                }
            )

        if not items:
            ack = build_ack(ctx, raw, "AE", "ORU^R01 contained no recognized OBX observations")
            return _log_hl7(
                ctx,
                direction="inbound",
                message_type=msg_type,
                control_id=ctrl_id,
                raw=raw,
                ack_code="AE",
                ack=ack,
                order_id=order["id"],
            )

        try:
            await enter_results(ctx, order["id"], items, actor=actor)
            if _field(obr0, 25).upper() == "F":
                await verify_order(ctx, order["id"], verifier_id=actor)
        except EmulatorError as exc:
            msg = (
                exc.body.get("error", {}).get("message", str(exc)) if isinstance(exc.body, dict) else str(exc)
            )
            ack = build_ack(ctx, raw, "AE", msg)
            return _log_hl7(
                ctx,
                direction="inbound",
                message_type=msg_type,
                control_id=ctrl_id,
                raw=raw,
                ack_code="AE",
                ack=ack,
                order_id=order["id"],
            )

        ack = build_ack(ctx, raw, "AA", f"Ingested {len(items)} result(s) for {order['id']}")
        return _log_hl7(
            ctx,
            direction="inbound",
            message_type=msg_type,
            control_id=ctrl_id,
            raw=raw,
            ack_code="AA",
            ack=ack,
            order_id=order["id"],
        )

    ack = build_ack(ctx, raw, "AR", f"Unsupported HL7 message type '{msg_type}'")
    return _log_hl7(
        ctx,
        direction="inbound",
        message_type=msg_type,
        control_id=ctrl_id,
        raw=raw,
        ack_code="AR",
        ack=ack,
    )


def generate_oru_r01(ctx: ProviderContext, order: Record) -> str:
    """Generate a spec-valid HL7v2 ORU^R01 message with ``\\r`` segment terminators."""
    patient = ctx.store["patients"].get(order["patient_mrn"]) or {}
    results = ctx.store["results"].where(order_id=order["id"])
    alerts = ctx.store["critical_alerts"].where(order_id=order["id"])
    primary_panel = PANEL_BY_ID.get(order["panels"][0]) if order.get("panels") else None

    ts = ctx.clock.now().strftime("%Y%m%d%H%M%S")
    ctrl_id = ctx.ids.prefixed("ORU", 12, sep="-")
    facility = order.get("facility_id") or "HALCYON"
    dob = str(patient.get("date_of_birth", "")).replace("-", "")
    sex = patient.get("sex", "U")
    last_name = patient.get("last_name", "Unknown")
    first_name = patient.get("first_name", "")

    placer = order.get("placer_order_number", "")
    filler = order["id"]
    panel_code = primary_panel["code"] if primary_panel else ""
    panel_name = primary_panel["name"] if primary_panel else ""
    prio_hl7 = _PRIORITY_TO_HL7.get(order.get("priority", "routine"), "R")
    obr_status = _STATUS_TO_HL7.get(order["status"], "P")
    provider_id = order.get("ordering_provider_id", "")

    segs: list[str] = [
        f"MSH|^~\\&|LIS|HALCYON|EMR|{facility}|{ts}||ORU^R01|{ctrl_id}|P|2.5.1",
        f"PID|1||{order['patient_mrn']}^^^HALCYON^MRN||{last_name}^{first_name}||{dob}|{sex}",
        f"ORC|RE|{placer}|{filler}||{obr_status}||||{_hl7_ts(order.get('ordered_at'))}|||{provider_id}",
        (
            f"OBR|1|{placer}|{filler}|{panel_code}^{panel_name}^LN|{prio_hl7}||"
            f"{_hl7_ts(order.get('collected_at'))}|||||||{_hl7_ts(order.get('received_at'))}||"
            f"{provider_id}||||||{_hl7_ts(order.get('verified_at') or order.get('updated_at'))}|||{obr_status}"
        ),
    ]

    for idx, res in enumerate(results, start=1):
        val_type = "NM" if isinstance(res["value"], (int, float)) else "ST"
        obx_status = _STATUS_TO_HL7.get(res.get("status", "preliminary"), "P")
        segs.append(
            f"OBX|{idx}|{val_type}|{res['test_code']}^{res['test_name']}^LN||{res['value']}|"
            f"{res.get('units', '')}|{res.get('reference_range', '')}|{res.get('abnormal_flag', 'N')}|||"
            f"{obx_status}|||{_hl7_ts(res.get('observed_at'))}||||{res.get('instrument_id', '')}"
        )

    note_parts: list[str] = [f"Accession: {order['accession_number']}; Status: {order['status']}"]
    if order.get("verified_by"):
        note_parts.append(f"Verified by {order['verified_by']} at {order['verified_at']}")
    if alerts:
        note_parts.append(f"Critical alerts: {len(alerts)}")
    if order.get("amendment_history"):
        note_parts.append(f"Amended: {order['amendment_history'][-1]['reason']}")
    segs.append(f"NTE|1|L|{'; '.join(note_parts)}")

    message = "\r".join(segs) + "\r"
    _log_hl7(
        ctx,
        direction="outbound",
        message_type="ORU^R01",
        control_id=ctrl_id,
        raw=message,
        order_id=order["id"],
    )
    return message
