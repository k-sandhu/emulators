"""Lossless JSON envelopes shared by extraction and imported feeds."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any


class WarehouseError(ValueError):
    """Input, source or warehouse contract violation."""


def encode(value: Any) -> str:
    """Encode Decimal as a JSON number without an intermediate binary float."""
    if value is None or isinstance(value, (bool, int, str)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise WarehouseError("non-finite number in record")
        return str(value)
    if isinstance(value, float):
        return json.dumps(value, allow_nan=False)
    if isinstance(value, list):
        return "[" + ",".join(encode(item) for item in value) + "]"
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return "{" + ",".join(encode(key) + ":" + encode(value[key]) for key in sorted(value)) + "}"
    raise WarehouseError(f"unsupported JSON value: {type(value).__name__}")


def decode(text: str) -> Any:
    def invalid(value: str) -> Any:
        raise WarehouseError(f"invalid JSON number: {value}")

    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise WarehouseError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(text, parse_float=Decimal, parse_constant=invalid, object_pairs_hook=unique_pairs)
    except (json.JSONDecodeError, ValueError) as exc:
        raise WarehouseError(f"invalid JSON: {exc}") from exc


def validate(record: Any) -> dict[str, Any]:
    if not isinstance(record, dict) or set(record) != {"source", "entity", "source_id", "payload"}:
        raise WarehouseError("record must contain exactly source, entity, source_id and payload")
    if any(
        not isinstance(record[k], str) or not record[k].strip() for k in ("source", "entity", "source_id")
    ):
        raise WarehouseError("source, entity and source_id must be nonempty strings")
    if not isinstance(record["payload"], dict):
        raise WarehouseError("payload must be a JSON object")
    encode(record)
    return record


def read_records(path: Path, data: bytes | None = None) -> list[dict[str, Any]]:
    result = []
    try:
        lines = (data if data is not None else path.read_bytes()).decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise WarehouseError(f"{path}: invalid UTF-8") from exc
    for line_number, line in enumerate(lines, 1):
        try:
            if not line.strip():
                raise WarehouseError("blank line")
            result.append(validate(decode(line)))
        except WarehouseError as exc:
            raise WarehouseError(f"{path}:{line_number}: {exc}") from exc
    return result
