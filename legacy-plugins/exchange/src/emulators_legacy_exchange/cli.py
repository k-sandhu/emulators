"""Portable local file generator and NDJSON decoder for the exchange profiles."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from emulators_legacy_exchange import ExchangeError, ibmi, x12


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="emulators-legacy")
    sub = parser.add_subparsers(dest="command", required=True)
    generate = sub.add_parser("generate", help="write a deterministic fictional exchange file")
    generate.add_argument("profile", choices=("ibmi", "x12"))
    generate.add_argument("output", type=Path)
    decode = sub.add_parser("decode", help="decode an exchange file to NDJSON")
    decode.add_argument("profile", choices=("ibmi", "x12"))
    decode.add_argument("input", type=Path)
    for item in (generate, decode):
        item.add_argument(
            "--encoding", choices=("cp037", "ascii"), default="cp037", help="IBM i profile only"
        )
        item.add_argument(
            "--terminator", choices=("none", "lf", "crlf"), default="none", help="IBM i profile only"
        )
    args = parser.parse_args(argv)
    try:
        if args.command == "generate":
            data = (
                ibmi.encode(list(ibmi.FIXTURES), encoding=args.encoding, terminator=args.terminator)
                if args.profile == "ibmi"
                else x12.encode(x12.FIXTURE)
            )
            args.output.write_bytes(data)
        else:
            data = args.input.read_bytes()
            records = (
                ibmi.decode(data, encoding=args.encoding, terminator=args.terminator)
                if args.profile == "ibmi"
                else x12.decode(data)
            )
            for record in records:
                print(json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    except (ExchangeError, OSError) as exc:
        print(f"emulators-legacy: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
