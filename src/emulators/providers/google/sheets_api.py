"""Sheets values share Drive's native file identity, ACLs, and export state."""

from __future__ import annotations

import copy
import re
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.providers.google.common import google_error, json_object
from emulators.providers.google.drive_access import get_file, principal
from emulators.providers.google.drive_changes import record_change
from emulators.providers.google.drive_fields import select
from emulators.providers.google.drive_mutations import save_revision
from emulators.providers.google.drive_seed import SHEET
from emulators.providers.google.sheet_math import SheetValues

_RANGE = re.compile(
    r"(?:(?:'((?:[^']|'')+)'|([^'!]+))!)?([A-Za-z]+)([1-9][0-9]*)(?::([A-Za-z]+)([1-9][0-9]*))?$"
)


def _column(value: str) -> int:
    result = 0
    for char in value.upper():
        result = result * 26 + ord(char) - 64
    return result - 1


def _name(index: int) -> str:
    result = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _parse(value: str) -> tuple[int, int, int, int]:
    match = _RANGE.fullmatch(value)
    if not match or (match.group(1) or match.group(2) or "Sheet1").replace("''", "'") != "Sheet1":
        raise google_error(400, f"Unable to parse range: {value}", legacy=False)
    c1, r1 = _column(match.group(3)), int(match.group(4)) - 1
    c2, r2 = _column(match.group(5) or match.group(3)), int(match.group(6) or match.group(4)) - 1
    if c2 < c1 or r2 < r1 or c2 >= 18278 or r2 >= 100000:
        raise google_error(400, f"Unable to parse range: {value}", legacy=False)
    return r1, c1, r2, c2


def _range(r1: int, c1: int, r2: int, c2: int) -> str:
    return f"Sheet1!{_name(c1)}{r1 + 1}:{_name(c2)}{r2 + 1}"


def _values(table: list[list[Any]], address: str, major: str, render: str) -> dict[str, Any]:
    r1, c1, r2, c2 = _parse(address)
    if major not in ("ROWS", "COLUMNS") or render not in ("FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA"):
        raise google_error(400, "Invalid value render or major dimension", legacy=False)
    sheet = SheetValues(table)
    values = [
        [sheet.read(r, c, formula=render == "FORMULA") for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)
    ]
    if major == "COLUMNS":
        values = [list(col) for col in zip(*values, strict=True)]
    for line in values:
        while line and line[-1] in (None, ""):
            line.pop()
        if render == "FORMATTED_VALUE":
            line[:] = [str(v).upper() if isinstance(v, bool) else str(v) for v in line]
    while values and not values[-1]:
        values.pop()
    result: dict[str, Any] = {"range": _range(r1, c1, r2, c2), "majorDimension": major}
    if values:
        result["values"] = values
    return result


def _update(table: list[list[Any]], address: str, data: dict[str, Any], option: str) -> dict[str, Any]:
    r1, c1, r2, c2 = _parse(address)
    if option not in ("RAW", "USER_ENTERED"):
        raise google_error(400, "Invalid valueInputOption", legacy=False)
    major = data.get("majorDimension", "ROWS")
    values = data.get("values", [])
    if (
        major not in ("ROWS", "COLUMNS")
        or not isinstance(values, list)
        or any(not isinstance(v, list) for v in values)
    ):
        raise google_error(400, "Invalid values", legacy=False)
    cells: list[tuple[int, int, Any]] = []
    for i, line in enumerate(values):
        for j, value in enumerate(line):
            if value is None:
                continue
            if not isinstance(value, (str, int, float, bool)):
                raise google_error(400, "Invalid cell value", legacy=False)
            r, c = (r1 + i, c1 + j) if major == "ROWS" else (r1 + j, c1 + i)
            if option == "USER_ENTERED" and isinstance(value, str):
                if value.startswith("="):
                    value = {"formulaValue": value}
                elif value.startswith("'"):
                    value = value[1:]
                elif value.upper() in ("TRUE", "FALSE"):
                    value = value.upper() == "TRUE"
                else:
                    try:
                        value = float(value) if "." in value else int(value)
                    except ValueError:
                        pass
            cells.append((r, c, value))
    if cells and (max(x[0] for x in cells) > r2 or max(x[1] for x in cells) > c2) and (r1, c1) != (r2, c2):
        raise google_error(400, "Values exceed range", legacy=False)
    for r, c, value in cells:
        while len(table) <= r:
            table.append([])
        table[r].extend([""] * max(0, c + 1 - len(table[r])))
        table[r][c] = value
    last_r = max((x[0] for x in cells), default=r1)
    last_c = max((x[1] for x in cells), default=c1)
    return {
        "updatedRange": _range(r1, c1, last_r, last_c),
        "updatedRows": last_r - r1 + 1 if cells else 0,
        "updatedColumns": last_c - c1 + 1 if cells else 0,
        "updatedCells": len(cells),
    }


def register(app: FastAPI, ctx: ProviderContext) -> None:
    def sheet(fid: str, request: Request, *, write: bool = False) -> dict[str, Any]:
        row = get_file(ctx, principal(request, ctx, legacy=False), fid, write=write)
        if row["mimeType"] != SHEET:
            raise google_error(400, "This operation is not supported for this document", legacy=False)
        return row

    async def commit(row: dict[str, Any], table: list[list[Any]], request: Request) -> None:
        row["_table"] = table
        row.pop("_exports", None)
        row["version"] = str(int(row["version"]) + 1)
        row["modifiedTime"] = isoformat_z(ctx.clock.now(), timespec="milliseconds")
        row["_modified_by"] = principal(request, ctx).person_id
        save_revision(ctx, row)
        await record_change(ctx, row, changed="content")

    @app.get("/v4/spreadsheets/{fid}")
    async def get(fid: str, request: Request) -> dict[str, Any]:
        row = sheet(fid, request)
        return select(
            {
                "spreadsheetId": fid,
                "properties": {"title": row["name"]},
                "sheets": [
                    {
                        "properties": {
                            "sheetId": 0,
                            "title": "Sheet1",
                            "index": 0,
                            "sheetType": "GRID",
                            "gridProperties": {"rowCount": 1000, "columnCount": 26},
                        }
                    }
                ],
            },
            request.query_params.get("fields"),
        )

    @app.get("/v4/spreadsheets/{fid}/values:batchGet")
    async def batch_get(fid: str, request: Request) -> dict[str, Any]:
        row = sheet(fid, request)
        major = request.query_params.get("majorDimension", "ROWS")
        render = request.query_params.get("valueRenderOption", "FORMATTED_VALUE")
        return {
            "spreadsheetId": fid,
            "valueRanges": [
                _values(row.get("_table") or [], a, major, render)
                for a in request.query_params.getlist("ranges")
            ],
        }

    @app.post("/v4/spreadsheets/{fid}/values:batchUpdate")
    async def batch_update(fid: str, request: Request) -> dict[str, Any]:
        row = sheet(fid, request, write=True)
        data = await json_object(request)
        entries = data.get("data", [])
        if not isinstance(entries, list) or any(
            not isinstance(v, dict) or not isinstance(v.get("range"), str) for v in entries
        ):
            raise google_error(400, "Invalid data", legacy=False)
        table = copy.deepcopy(row.get("_table") or [])
        results = [
            {"spreadsheetId": fid, **_update(table, v["range"], v, data.get("valueInputOption", ""))}
            for v in entries
        ]
        await commit(row, table, request)
        return {
            "spreadsheetId": fid,
            "totalUpdatedRows": sum(v["updatedRows"] for v in results),
            "totalUpdatedColumns": sum(v["updatedColumns"] for v in results),
            "totalUpdatedCells": sum(v["updatedCells"] for v in results),
            "totalUpdatedSheets": int(bool(results)),
            "responses": results,
        }

    @app.get("/v4/spreadsheets/{fid}/values/{address:path}")
    async def get_values(fid: str, address: str, request: Request) -> dict[str, Any]:
        row = sheet(fid, request)
        return _values(
            row.get("_table") or [],
            address,
            request.query_params.get("majorDimension", "ROWS"),
            request.query_params.get("valueRenderOption", "FORMATTED_VALUE"),
        )

    @app.post("/v4/spreadsheets/{fid}/values/{address:path}:append")
    async def append_values(fid: str, address: str, request: Request) -> dict[str, Any]:
        row = sheet(fid, request, write=True)
        r1, c1, _r2, c2 = _parse(address)
        table = copy.deepcopy(row.get("_table") or [])
        last = r1 - 1
        for i in range(r1, len(table)):
            if any(v not in (None, "") for v in table[i][c1 : c2 + 1]):
                last = i
        start = last + 1
        data = await json_object(request)
        result = _update(
            table, _range(start, c1, start, c1), data, request.query_params.get("valueInputOption", "")
        )
        await commit(row, table, request)
        return {
            "spreadsheetId": fid,
            "tableRange": _range(r1, c1, last, c2) if last >= r1 else "",
            "updates": {"spreadsheetId": fid, **result},
        }

    @app.put("/v4/spreadsheets/{fid}/values/{address:path}")
    async def update_values(fid: str, address: str, request: Request) -> dict[str, Any]:
        row = sheet(fid, request, write=True)
        data = await json_object(request)
        table = copy.deepcopy(row.get("_table") or [])
        result = _update(table, address, data, request.query_params.get("valueInputOption", ""))
        await commit(row, table, request)
        return {"spreadsheetId": fid, **result}
