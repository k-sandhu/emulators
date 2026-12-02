"""End-to-end local APIs, captures, projections, failure handling and packaging."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "integration-plugins/local-warehouse/src"))

from emulators_local_warehouse.cli import main  # noqa: E402
from emulators_local_warehouse.extract import STRIPE_KEY, capture, extract, local_base  # noqa: E402
from emulators_local_warehouse.records import WarehouseError, read_records  # noqa: E402
from emulators_local_warehouse.warehouse import load, query  # noqa: E402

from emulators.testing.server import EmulatorServer  # noqa: E402


@pytest.mark.asyncio
async def test_live_emulator_extraction_replay_precision_and_reset(make_hub: Any, tmp_path: Path) -> None:
    hub = make_hub("stripe", "quickbooks")
    calls: list[str] = []

    async def remember(request: httpx.Request) -> None:
        calls.append(str(request.url))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway), event_hooks={"request": [remember]}
    ) as client:
        headers = {"Authorization": "Bearer " + STRIPE_KEY}
        for i, currency in enumerate(["usd", "jpy", "eur", "usd", "jpy"]):
            response = await client.post(
                "http://127.0.0.1/stripe/v1/payment_intents",
                headers=headers,
                data={"amount": str(1001 + i), "currency": currency},
            )
            assert response.status_code == 200, response.text
        calls.clear()
        rows = await extract(client, "http://127.0.0.1", page_size=3)
    assert sum("/stripe/v1/payment_intents" in path for path in calls) >= 2
    assert sum("/quickbooks/v3/company/" in path for path in calls) >= 2
    capture_path = capture(rows, tmp_path / "lake")
    assert read_records(capture_path) == rows
    original_bytes = capture_path.read_bytes()
    db = tmp_path / "warehouse.db"
    first = load(capture_path, db)
    stripe = [r for r in rows if r["source"].startswith("stripe:acct_")]
    invoices = [r for r in rows if r["source"].startswith("quickbooks:")]
    assert first["records"] == len(stripe) + len(invoices)
    assert {r["entity"]: r["records"] for r in first["sources"]} == {
        "payment_intent": len(stripe),
        "invoice": len(invoices),
    }
    assert len(query(db, "SELECT * FROM stripe_payment_intents")) == len(stripe)
    assert len(query(db, "SELECT * FROM quickbooks_invoices")) == len(invoices)
    assert {r["currency"] for r in query(db, "SELECT DISTINCT currency FROM stripe_payment_intents")} >= {
        "usd",
        "jpy",
        "eur",
    }
    for row in query(db, "SELECT total_decimal,total_unscaled,total_scale FROM quickbooks_invoices"):
        assert Decimal(row["total_decimal"]) == Decimal(row["total_unscaled"]).scaleb(-row["total_scale"])
    second = load(capture_path, db)
    assert first["run_id"] != second["run_id"]
    assert query(db, "SELECT COUNT(*) AS n FROM raw_records")[0]["n"] == len(rows)
    assert query(db, "SELECT COUNT(*) AS n FROM runs")[0]["n"] == 2
    assert capture_path.read_bytes() == original_bytes


@pytest.mark.asyncio
async def test_failed_pagination_does_not_change_warehouse(make_hub: Any, tmp_path: Path) -> None:
    hub = make_hub("stripe", "quickbooks")
    transport = httpx.ASGITransport(app=hub.gateway)
    async with httpx.AsyncClient(transport=transport) as client:
        rows = await extract(client, "http://127.0.0.1", page_size=3)
    path = capture(rows, tmp_path / "lake")
    db = tmp_path / "warehouse.db"
    load(path, db)
    before = query(db, "SELECT * FROM runs ORDER BY run_id")
    calls = 0

    async def failing(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if "/quickbooks/v3/company/" in request.url.path:
            calls += 1
            if calls == 2:
                return httpx.Response(503, request=request)
        return await transport.handle_async_request(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing)) as client:
        with pytest.raises(WarehouseError, match="local emulator request failed"):
            await extract(client, "http://127.0.0.1", page_size=3)
    assert calls == 2
    assert query(db, "SELECT * FROM runs ORDER BY run_id") == before
    assert len(list((tmp_path / "lake").glob("*.ndjson"))) == 1


def test_external_ingest_dedup_rollback_and_readonly(tmp_path: Path) -> None:
    rows = [
        {
            "source": "ibmi",
            "entity": "shipment",
            "source_id": "S1",
            "payload": {"amount": Decimal("1234567890.123456789"), "status": "ready"},
        },
        {"source": "x12", "entity": "invoice_810", "source_id": "A1", "payload": {"raw": "ISA*00*..."}},
    ]
    path = capture([*rows, rows[0]], tmp_path / "lake")
    db = tmp_path / "warehouse.db"
    result = load(path, db)
    assert result["records"] == 2
    assert query(db, "SELECT source,entity,source_id FROM raw_records ORDER BY source") == [
        {"source": "ibmi", "entity": "shipment", "source_id": "S1"},
        {"source": "x12", "entity": "invoice_810", "source_id": "A1"},
    ]
    raw = query(db, "SELECT payload_json FROM raw_records WHERE source='ibmi'")[0]["payload_json"]
    assert "1234567890.123456789" in raw
    before = query(db, "SELECT * FROM runs")
    conflict = capture([rows[0], {**rows[0], "payload": {"different": True}}], tmp_path / "lake")
    with pytest.raises(WarehouseError, match="conflicting duplicate"):
        load(conflict, db)
    bad = capture(
        [
            {
                "source": "stripe:acct_test",
                "entity": "payment_intent",
                "source_id": "pi_bad",
                "payload": {"id": "pi_bad", "amount": "bad"},
            }
        ],
        tmp_path / "lake",
    )
    with pytest.raises(WarehouseError, match="amount"):
        load(bad, db)
    assert query(db, "SELECT * FROM runs") == before
    for sql in (
        "DELETE FROM raw_records",
        "PRAGMA journal_mode=WAL",
        "ATTACH DATABASE ':memory:' AS extra",
        "SELECT 1; DELETE FROM raw_records",
    ):
        with pytest.raises(WarehouseError):
            query(db, sql)
    assert query(db, "SELECT COUNT(*) AS n FROM raw_records")[0]["n"] == 2


@pytest.mark.parametrize(
    "base",
    [
        "https://api.stripe.com",
        "http://example.com",
        "http://localhost.evil.example",
        "http://user:pass@localhost",
        "http://127.0.0.1/?x=1",
        "http://[::ffff:8.8.8.8]",
    ],
)
def test_only_loopback_http(base: str) -> None:
    with pytest.raises(WarehouseError):
        local_base(base)


def test_malformed_external_records_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "input.ndjson"
    for text in (
        '{"source":"ibmi","source":"x12","entity":"x","source_id":"1","payload":{}}',
        '{"source":"ibmi","entity":"x","source_id":"1","payload":[]}',
        '{"source":"ibmi","entity":"x","source_id":"1","payload":{"n":NaN}}',
        "\n",
    ):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(WarehouseError):
            read_records(path)


def test_decimal_scale_cli_ingest_and_database_failure_rollback(tmp_path: Path, capsys: Any) -> None:
    records = [
        {
            "source": "quickbooks:123",
            "entity": "invoice",
            "source_id": str(i),
            "payload": {
                "Id": str(i),
                "CustomerRef": {"value": "customer"},
                "CurrencyRef": {"value": currency},
                "TotalAmt": total,
                "Balance": total,
            },
        }
        for i, (currency, total) in enumerate((("BHD", Decimal("12.345")), ("JPY", Decimal("154"))))
    ]
    input_path = capture(records, tmp_path / "input")
    database = tmp_path / "warehouse.db"
    assert (
        main(["ingest", str(input_path), "--lake", str(tmp_path / "lake"), "--database", str(database)]) == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["records"] == 2 and Path(result["capture"]).exists()
    assert query(
        database,
        "SELECT currency,total_decimal,total_unscaled,total_scale FROM quickbooks_invoices ORDER BY currency",
    ) == [
        {"currency": "BHD", "total_decimal": "12.345", "total_unscaled": 12345, "total_scale": 3},
        {"currency": "JPY", "total_decimal": "154", "total_unscaled": 154, "total_scale": 0},
    ]
    before = query(database, "SELECT * FROM runs")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TRIGGER fail_insert BEFORE INSERT ON raw_records BEGIN SELECT RAISE(ABORT, 'injected'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        load(input_path, database)
    assert query(database, "SELECT * FROM runs") == before
    assert query(database, "SELECT COUNT(*) AS n FROM raw_records")[0]["n"] == 2
    assert main(["query", "--database", str(database), "--sql", "SELECT COUNT(*) AS n FROM raw_records"]) == 0
    assert json.loads(capsys.readouterr().out) == [{"n": 2}]


def test_cli_refresh_against_local_gateway(make_hub: Any, tmp_path: Path, capsys: Any) -> None:
    with EmulatorServer(make_hub("stripe", "quickbooks")) as server:
        response = httpx.post(
            server.url + "/stripe/v1/payment_intents",
            headers={"Authorization": "Bearer " + STRIPE_KEY},
            data={"amount": "999", "currency": "usd"},
            timeout=10,
            trust_env=False,
        )
        assert response.status_code == 200, response.text
        database = tmp_path / "warehouse.db"
        assert (
            main(
                [
                    "refresh",
                    "--base",
                    server.url,
                    "--lake",
                    str(tmp_path / "lake"),
                    "--database",
                    str(database),
                    "--page-size",
                    "25",
                ]
            )
            == 0
        )
        result = json.loads(capsys.readouterr().out)
        assert Path(result["capture"]).exists()
        assert query(database, "SELECT COUNT(*) AS n FROM stripe_payment_intents")[0]["n"] >= 1
        assert query(database, "SELECT COUNT(*) AS n FROM quickbooks_invoices")[0]["n"] >= 1


def test_wheel_build_and_console_entry(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv required for offline wheel test")
    wheels = tmp_path / "wheels"
    subprocess.run(
        [
            uv,
            "build",
            "--offline",
            "--wheel",
            "--out-dir",
            str(wheels),
            str(ROOT / "integration-plugins/local-warehouse"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(wheels.glob("*.whl"))
    installed = tmp_path / "installed"
    # Use the test environment's locked dependencies. A frozen sync caches the
    # wheels but does not need to fetch the index metadata for a new resolution.
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--python",
            sys.executable,
            "--target",
            str(installed),
            str(wheel),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    script = installed / "bin" / ("emulators-warehouse.exe" if os.name == "nt" else "emulators-warehouse")
    result = subprocess.run(
        [str(script), "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(installed)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert "refresh" in result.stdout and "ingest" in result.stdout
