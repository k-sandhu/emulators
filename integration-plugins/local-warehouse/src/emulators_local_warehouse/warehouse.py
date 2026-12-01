"""Atomically upsert raw envelopes and supported typed projections into SQLite."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from emulators_local_warehouse.records import WarehouseError, encode, read_records

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, captured_at TEXT NOT NULL, capture_path TEXT NOT NULL, capture_sha256 TEXT NOT NULL, records INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS run_sources (run_id TEXT NOT NULL, source TEXT NOT NULL, entity TEXT NOT NULL, records INTEGER NOT NULL, PRIMARY KEY(run_id,source,entity), FOREIGN KEY(run_id) REFERENCES runs(run_id))",
    "CREATE TABLE IF NOT EXISTS raw_records (source TEXT NOT NULL, entity TEXT NOT NULL, source_id TEXT NOT NULL, payload_json TEXT NOT NULL, last_run_id TEXT NOT NULL, PRIMARY KEY(source,entity,source_id), FOREIGN KEY(last_run_id) REFERENCES runs(run_id))",
    "CREATE TABLE IF NOT EXISTS stripe_payment_intents (source TEXT NOT NULL, source_id TEXT NOT NULL, amount_minor INTEGER NOT NULL, amount_received_minor INTEGER NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL, customer_id TEXT, created_unix INTEGER, last_run_id TEXT NOT NULL, PRIMARY KEY(source,source_id), FOREIGN KEY(last_run_id) REFERENCES runs(run_id))",
    "CREATE TABLE IF NOT EXISTS quickbooks_invoices (source TEXT NOT NULL, source_id TEXT NOT NULL, doc_number TEXT, customer_id TEXT, currency TEXT NOT NULL, total_decimal TEXT NOT NULL, total_unscaled INTEGER NOT NULL, total_scale INTEGER NOT NULL, balance_decimal TEXT NOT NULL, balance_unscaled INTEGER NOT NULL, balance_scale INTEGER NOT NULL, txn_date TEXT, last_run_id TEXT NOT NULL, PRIMARY KEY(source,source_id), FOREIGN KEY(last_run_id) REFERENCES runs(run_id))",
)
_MIN = -(2**63)
_MAX = 2**63 - 1


def _integer(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not _MIN <= value <= _MAX:
        raise WarehouseError(f"{name} must be a signed 64-bit integer")
    return value


def _money(value: Any, name: str) -> tuple[str, int, int]:
    if not isinstance(value, (int, Decimal)) or isinstance(value, bool):
        raise WarehouseError(f"{name} must be a JSON number")
    try:
        amount = Decimal(value)
        if not amount.is_finite():
            raise WarehouseError(f"{name} must be finite")
        sign, digits, exponent = amount.as_tuple()
        if abs(exponent) > 18 or len(digits) > 19:
            raise WarehouseError(f"{name} exceeds supported precision")
        coefficient = int("".join(map(str, digits)) or "0") * (-1 if sign else 1)
        if exponent > 0:
            coefficient *= 10**exponent
        _integer(coefficient, name)
        return format(amount, "f"), coefficient, max(0, -exponent)
    except (InvalidOperation, OverflowError) as exc:
        raise WarehouseError(f"invalid {name}") from exc


def _text(value: Any, name: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value:
        raise WarehouseError(f"{name} must be a nonempty string")
    return value


def _projection(record: dict[str, Any], run_id: str) -> tuple[str, tuple[Any, ...]] | None:
    source, entity, source_id, p = (record[k] for k in ("source", "entity", "source_id", "payload"))
    if source.startswith("stripe:acct_") and entity == "payment_intent":
        if p.get("id") != source_id:
            raise WarehouseError("Stripe source_id does not match payload id")
        customer = p.get("customer")
        if isinstance(customer, dict):
            customer = customer.get("id")
        created = p.get("created")
        return "stripe_payment_intents", (
            source,
            source_id,
            _integer(p.get("amount"), "amount"),
            _integer(p.get("amount_received", 0), "amount_received"),
            _text(p.get("currency"), "currency"),
            _text(p.get("status"), "status"),
            _text(customer, "customer", optional=True),
            _integer(created, "created") if created is not None else None,
            run_id,
        )
    if (
        source.startswith("quickbooks:")
        and source.removeprefix("quickbooks:").isdigit()
        and entity == "invoice"
    ):
        if p.get("Id") != source_id:
            raise WarehouseError("QuickBooks source_id does not match payload Id")
        currency = p.get("CurrencyRef")
        customer = p.get("CustomerRef")
        if not isinstance(currency, dict) or not isinstance(customer, dict):
            raise WarehouseError("Invoice requires CurrencyRef and CustomerRef")
        return "quickbooks_invoices", (
            source,
            source_id,
            _text(p.get("DocNumber"), "DocNumber", optional=True),
            _text(customer.get("value"), "CustomerRef.value"),
            _text(currency.get("value"), "CurrencyRef.value"),
            *_money(p.get("TotalAmt"), "TotalAmt"),
            *_money(p.get("Balance"), "Balance"),
            _text(p.get("TxnDate"), "TxnDate", optional=True),
            run_id,
        )
    return None


def load(path: Path, database: Path) -> dict[str, Any]:
    """A failed validation or SQLite operation leaves every existing table unchanged."""
    content = path.read_bytes()
    records = read_records(path, content)
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for record in records:
        key = (record["source"], record["entity"], record["source_id"])
        previous = unique.get(key)
        if previous is not None and encode(previous["payload"]) != encode(record["payload"]):
            raise WarehouseError(f"conflicting duplicate record {key!r}")
        unique[key] = record
    run_id = uuid.uuid4().hex
    projections = [_projection(record, run_id) for record in unique.values()]
    counts = Counter((record["source"], record["entity"]) for record in unique.values())
    checksum = hashlib.sha256(content).hexdigest()
    database.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        for statement in SCHEMA:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?)",
            (run_id, datetime.now(UTC).isoformat(), str(path.resolve()), checksum, len(unique)),
        )
        for (source, entity), count in sorted(counts.items()):
            connection.execute("INSERT INTO run_sources VALUES (?,?,?,?)", (run_id, source, entity, count))
        for record in unique.values():
            connection.execute(
                "INSERT INTO raw_records VALUES (?,?,?,?,?) ON CONFLICT(source,entity,source_id) DO UPDATE SET payload_json=excluded.payload_json,last_run_id=excluded.last_run_id",
                (record["source"], record["entity"], record["source_id"], encode(record["payload"]), run_id),
            )
        for projection in projections:
            if projection is None:
                continue
            table, values = projection
            # INSERT OR REPLACE is safe here: these rows have no child references.
            connection.execute(
                f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' for _ in values)})", values
            )
    return {
        "run_id": run_id,
        "records": len(unique),
        "sources": [
            {"source": source, "entity": entity, "records": count}
            for (source, entity), count in sorted(counts.items())
        ],
    }


def query(database: Path, sql: str) -> list[dict[str, Any]]:
    """Allow only read-only statements on the explicitly opened database."""
    uri = "file:" + quote(str(database.resolve()).replace("\\", "/"), safe="/:") + "?mode=ro"
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
    with sqlite3.connect(uri, uri=True) as connection:
        connection.row_factory = sqlite3.Row

        def authorize(
            action: int, arg1: str | None, arg2: str | None, db: str | None, trigger: str | None
        ) -> int:
            if action not in allowed or (
                action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() == "load_extension"
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        try:
            cursor = connection.execute(sql)
            return [dict(row) for row in cursor.fetchall()]
        except sqlite3.Error as exc:
            raise WarehouseError(f"read-only query failed: {exc}") from exc
