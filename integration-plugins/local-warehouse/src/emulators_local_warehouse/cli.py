"""Command-line access to local captures and read-only warehouse queries."""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import httpx

from emulators_local_warehouse.extract import DEFAULT_REALM, capture, extract
from emulators_local_warehouse.records import WarehouseError, read_records
from emulators_local_warehouse.warehouse import load, query


async def _extract(args: argparse.Namespace) -> Path:
    async with httpx.AsyncClient(timeout=30, trust_env=False, follow_redirects=False) as client:
        records = await extract(client, args.base, args.realm, page_size=args.page_size)
    return capture(records, args.lake)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="emulators-warehouse")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("extract", "refresh"):
        command = commands.add_parser(name, help="capture both local API sources")
        command.add_argument("--base", default="http://127.0.0.1:44080")
        command.add_argument("--realm", default=DEFAULT_REALM)
        command.add_argument("--page-size", type=int, default=100)
        command.add_argument("--lake", type=Path, required=True)
        if name == "refresh":
            command.add_argument("--database", type=Path, required=True)
    loading = commands.add_parser("load", help="load an existing captured NDJSON file")
    loading.add_argument("file", type=Path)
    loading.add_argument("--database", type=Path, required=True)
    ingest = commands.add_parser("ingest", help="capture and load an external NDJSON feed")
    ingest.add_argument("file", type=Path)
    ingest.add_argument("--lake", type=Path, required=True)
    ingest.add_argument("--database", type=Path, required=True)
    sql = commands.add_parser("query", help="run read-only SQL against a warehouse")
    sql.add_argument("--database", type=Path, required=True)
    sql.add_argument("--sql", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result: Any
        if args.command in ("extract", "refresh"):
            path = asyncio.run(_extract(args))
            result = {"capture": str(path)}
            if args.command == "refresh":
                result.update(load(path, args.database))
        elif args.command == "load":
            result = load(args.file, args.database)
        elif args.command == "ingest":
            path = capture(read_records(args.file), args.lake)
            result = {"capture": str(path), **load(path, args.database)}
        else:
            result = query(args.database, args.sql)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (WarehouseError, OSError, sqlite3.Error) as exc:
        print(f"emulators-warehouse: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
