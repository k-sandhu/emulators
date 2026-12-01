"""Contract tests for the isolated fictional legacy exchange wheel."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "legacy-plugins" / "exchange"
sys.path.insert(0, str(PLUGIN / "src"))
from emulators_legacy_exchange import ExchangeError, ibmi, x12  # noqa: E402


@pytest.mark.parametrize("encoding", ["cp037", "ascii"])
@pytest.mark.parametrize("terminator", ["none", "lf", "crlf"])
def test_fixed_exact_bytes_and_roundtrip(encoding: str, terminator: str) -> None:
    data = ibmi.encode(list(ibmi.FIXTURES), encoding=encoding, terminator=terminator)
    separator = {"none": "", "lf": "\n", "crlf": "\r\n"}[terminator].encode(encoding)
    assert len(data) == 3 * (80 + len(separator))
    assert data == ibmi.encode(list(ibmi.FIXTURES), encoding=encoding, terminator=terminator)
    rows = ibmi.decode(data, encoding=encoding, terminator=terminator)
    assert rows == [{"source": "ibmi", **record} for record in ibmi.FIXTURES]
    assert rows[1]["payload"]["amount"] == "1250.75"
    assert rows[2]["payload"]["amount"] == "-32.05"
    assert data[:1] == (b"\xc3" if encoding == "cp037" else b"C")
    assert ibmi.encode(rows, encoding=encoding, terminator=terminator) == data


def test_fixed_validation_and_boundaries() -> None:
    data = ibmi.encode(list(ibmi.FIXTURES), encoding="ascii", terminator="lf")
    for bad in [data[:-1], data[:-10], data[:80] + b"!" + data[81:], b"Z" + data[1:]]:
        with pytest.raises(ExchangeError):
            ibmi.decode(bad, encoding="ascii", terminator="lf")
    for amount in ("1", "1.001", "-0.00", "1000000000.00", "NaN", 1.0):
        invoice: dict[str, Any] = {
            **ibmi.FIXTURES[1],
            "payload": {**ibmi.FIXTURES[1]["payload"], "amount": amount},
        }
        with pytest.raises(ExchangeError):
            ibmi.encode([invoice])
    for amount in ("999999999.99", "-999999999.99", "0.00"):
        invoice = {**ibmi.FIXTURES[1], "payload": {**ibmi.FIXTURES[1]["payload"], "amount": amount}}
        assert ibmi.decode(ibmi.encode([invoice]))[0]["payload"]["amount"] == amount
    for index, replacement in [(25, "X"), (33, "?"), (45, "1"), (13, "!")]:
        record = bytearray(ibmi.encode([ibmi.FIXTURES[1]], encoding="ascii"))
        record[index] = ord(replacement)
        with pytest.raises(ExchangeError):
            ibmi.decode(bytes(record), encoding="ascii")


@pytest.mark.parametrize(
    ("element", "component", "segment", "line_break"),
    [
        ("*", ":", "~", "none"),
        ("|", ">", "!", "lf"),
        ("^", ":", "~", "crlf"),
    ],
)
def test_x12_roundtrip_separators(element: str, component: str, segment: str, line_break: str) -> None:
    data = x12.encode(
        x12.FIXTURE, element=element, component=component, segment=segment, line_break=line_break
    )
    assert data == x12.encode(
        x12.FIXTURE, element=element, component=component, segment=segment, line_break=line_break
    )
    assert len(data[:106]) == 106 and data[3] == ord(element) and data[104] == ord(component)
    assert data[105] == ord(segment)
    result = x12.decode(data)
    assert result == [
        {
            "source": "x12",
            "entity": "shipment_status",
            "source_id": "SHP000001:202610161300:X1",
            "payload": x12.FIXTURE,
        }
    ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"SE*5*0001", b"SE*6*0001"),
        (b"SE*5*0001", b"SE*5*0002"),
        (b"GE*1*1", b"GE*2*1"),
        (b"GE*1*1", b"GE*1*2"),
        (b"IEA*1*000000001", b"IEA*2*000000001"),
        (b"IEA*1*000000001", b"IEA*1*000000002"),
        (b"ST*214*0001", b"ST*999*0001"),
        (b"AT7*X1*NS", b"AT7*ZZ*NS"),
    ],
)
def test_x12_rejects_invalid_controls_and_status(old: bytes, new: bytes) -> None:
    data = x12.encode(x12.FIXTURE)
    assert old in data
    with pytest.raises(ExchangeError):
        x12.decode(data.replace(old, new))


def test_x12_rejects_truncation_and_invalid_separator() -> None:
    data = x12.encode(x12.FIXTURE)
    for bad in (b"", data[:105], data[:-1], data[:-12], data + b"garbage", data.replace(b"MS1*", b"XXX*")):
        with pytest.raises(ExchangeError):
            x12.decode(bad)
    for separators in [("*", "*", "~"), ("a", ":", "~"), ("\x7f", ":", "~")]:
        with pytest.raises(ExchangeError):
            x12.encode(x12.FIXTURE, element=separators[0], component=separators[1], segment=separators[2])


def test_isolated_wheel_cli(tmp_path: Path) -> None:
    dist, target = tmp_path / "dist", tmp_path / "site"
    subprocess.run(
        ["uv", "build", "--wheel", "--offline", str(PLUGIN), "--out-dir", str(dist)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(dist.glob("*.whl"))
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--python",
            sys.executable,
            "--target",
            str(target),
            str(wheel),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(target)
    executable = target / "bin" / ("emulators-legacy.exe" if os.name == "nt" else "emulators-legacy")
    assert executable.exists()

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(executable), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

    for profile in ("ibmi", "x12"):
        path = tmp_path / f"{profile}.dat"
        run("generate", profile, str(path))
        first = path.read_bytes()
        run("generate", profile, str(path))
        assert first == path.read_bytes()
        rows = [json.loads(line) for line in run("decode", profile, str(path)).stdout.splitlines()]
        assert rows and all(set(row) == {"source", "entity", "source_id", "payload"} for row in rows)
        assert all(row["source"] == profile for row in rows)
    assert rows[0]["source_id"] == "SHP000001:202610161300:X1"
    ascii_file = tmp_path / "ascii.txt"
    run("generate", "ibmi", str(ascii_file), "--encoding", "ascii", "--terminator", "crlf")
    decoded = run("decode", "ibmi", str(ascii_file), "--encoding", "ascii", "--terminator", "crlf")
    assert len(decoded.stdout.splitlines()) == 3
    bad = tmp_path / "bad.edi"
    bad.write_bytes(x12.encode(x12.FIXTURE)[:-1])
    rejected = subprocess.run(
        [str(executable), "decode", "x12", str(bad)], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert rejected.returncode == 2 and not rejected.stdout and "truncated" in rejected.stderr
