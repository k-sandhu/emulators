"""An 80-byte fictional fixed-record invoice and customer exchange."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from emulators_legacy_exchange import ExchangeError

WIDTH = 80
FIXTURES: tuple[dict[str, Any], ...] = (
    {"entity": "customer", "source_id": "CUST000001", "payload": {"name": "Northstar Fabrication"}},
    {
        "entity": "invoice",
        "source_id": "INV000001",
        "payload": {
            "customer_id": "CUST000001",
            "date": "2026-10-16",
            "amount": "1250.75",
            "currency": "USD",
            "customer_name": "Northstar Fabrication",
        },
    },
    {
        "entity": "invoice",
        "source_id": "INV000002",
        "payload": {
            "customer_id": "CUST000001",
            "date": "2026-10-17",
            "amount": "-32.05",
            "currency": "USD",
            "customer_name": "Northstar Fabrication",
        },
    },
)


def _codec(encoding: str) -> str:
    if encoding not in ("cp037", "ascii"):
        raise ExchangeError("encoding must be cp037 or ascii")
    return encoding


def _separator(terminator: str, encoding: str) -> bytes:
    if terminator not in ("none", "lf", "crlf"):
        raise ExchangeError("terminator must be none, lf or crlf")
    return {"none": "", "lf": "\n", "crlf": "\r\n"}[terminator].encode(encoding)


def _key(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{1,12}", value):
        raise ExchangeError("keys must contain 1 to 12 uppercase letters or digits")
    return value


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 32:
        raise ExchangeError("name must have 1 to 32 characters and no surrounding spaces")
    if any(ord(c) < 32 or ord(c) > 126 for c in value):
        raise ExchangeError("name must contain printable ASCII characters")
    return value


def _money(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,8})\.[0-9]{2}", value):
        raise ExchangeError("amount must be a decimal string with exactly two fractional digits")
    try:
        amount = Decimal(value)
        cents = int(abs(amount) * 100)
    except InvalidOperation as exc:
        raise ExchangeError("invalid amount") from exc
    if cents > 99999999999 or (amount.is_zero() and value.startswith("-")):
        raise ExchangeError("amount out of range or negative zero")
    return ("-" if amount < 0 else "+") + f"{cents:011d}"


def _date(value: Any) -> str:
    if not isinstance(value, str):
        raise ExchangeError("date must be an ISO date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ExchangeError("date must be an ISO date") from exc
    if parsed.isoformat() != value:
        raise ExchangeError("date must be YYYY-MM-DD")
    return value.replace("-", "")


def encode(records: list[dict[str, Any]], *, encoding: str = "cp037", terminator: str = "none") -> bytes:
    codec = _codec(encoding)
    separator = _separator(terminator, codec)
    output = []
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("payload"), dict):
            raise ExchangeError("record requires a payload object")
        payload = rec["payload"]
        key = _key(rec.get("source_id"))
        if rec.get("entity") == "customer":
            row = f"C{key:<12}{'':<35}{_name(payload.get('name')):<32}"
        elif rec.get("entity") == "invoice":
            customer = _key(payload.get("customer_id"))
            date_text = _date(payload.get("date"))
            amount = _money(payload.get("amount"))
            currency = payload.get("currency")
            if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
                raise ExchangeError("currency must be three uppercase letters")
            row = f"I{key:<12}{customer:<12}{date_text}{amount}{currency}{_name(payload.get('customer_name')):<32}"
        else:
            raise ExchangeError("record entity must be customer or invoice")
        raw = row.encode(codec)
        if len(raw) != WIDTH:
            raise ExchangeError("record width is not 80 bytes")
        output.append(raw + separator)
    return b"".join(output)


def decode(data: bytes, *, encoding: str = "cp037", terminator: str = "none") -> list[dict[str, Any]]:
    codec = _codec(encoding)
    sep = _separator(terminator, codec)
    size = WIDTH + len(sep)
    if len(data) % size:
        raise ExchangeError("truncated fixed record or missing record terminator")
    records: list[dict[str, Any]] = []
    for offset in range(0, len(data), size):
        block = data[offset : offset + size]
        if sep and block[WIDTH:] != sep:
            raise ExchangeError(f"invalid terminator at record {offset // size + 1}")
        try:
            row = block[:WIDTH].decode(codec)
        except UnicodeDecodeError as exc:
            raise ExchangeError(f"invalid {codec} bytes at record {offset // size + 1}") from exc
        key = _key(row[1:13].rstrip())
        if row[0] == "C":
            if row[13:48] != " " * 35:
                raise ExchangeError("customer reserved fields must be blank")
            payload = {"name": _name(row[48:80].rstrip())}
            entity = "customer"
        elif row[0] == "I":
            customer, raw_date, raw_amount, currency = row[13:25].rstrip(), row[25:33], row[33:45], row[45:48]
            _key(customer)
            if not re.fullmatch(r"[0-9]{8}", raw_date):
                raise ExchangeError("invalid invoice date")
            iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
            _date(iso_date)
            if not re.fullmatch(r"[+-][0-9]{11}", raw_amount) or raw_amount == "-00000000000":
                raise ExchangeError("invalid signed cents")
            if not re.fullmatch(r"[A-Z]{3}", currency):
                raise ExchangeError("invalid currency")
            cents = int(raw_amount[1:])
            amount = ("-" if raw_amount[0] == "-" else "") + f"{cents // 100}.{cents % 100:02d}"
            payload = {
                "customer_id": customer,
                "date": iso_date,
                "amount": amount,
                "currency": currency,
                "customer_name": _name(row[48:80].rstrip()),
            }
            entity = "invoice"
        else:
            raise ExchangeError("unknown record type")
        records.append({"source": "ibmi", "entity": entity, "source_id": key, "payload": payload})
    return records
