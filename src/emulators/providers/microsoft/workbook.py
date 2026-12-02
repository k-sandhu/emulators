"""Small Excel workbook surface backed by the actual XLSX bytes in Drive."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

from fastapi import Request

from emulators.core.provider import ProviderContext
from emulators.providers.microsoft import common, drive_upload
from emulators.providers.microsoft import drive_model as dm

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CELL = re.compile(r"^([A-Za-z]{1,3})([1-9][0-9]*)$")
RANGE = re.compile(r"^([A-Za-z]{1,3}[1-9][0-9]*)(?::([A-Za-z]{1,3}[1-9][0-9]*))?$")


def _require(
    ctx: ProviderContext,
    drive: dict[str, Any],
    item_id: str,
    p: common.Principal,
    *,
    write: bool = False,
) -> tuple[dict[str, Any], bytes]:
    if p.app_only:
        raise common.access_denied("Excel workbook APIs require delegated Files permissions.")
    scopes = {s.removeprefix("https://graph.microsoft.com/") for s in p.scopes}
    allowed = {"Files.Read", "Files.ReadWrite", "Files.ReadWrite.All", "Files.Read.All"}
    if not scopes.intersection(allowed):
        raise common.access_denied("The token does not include a Files permission.")
    if write and not scopes.intersection({"Files.ReadWrite", "Files.ReadWrite.All"}):
        raise common.access_denied("The token does not include Files.ReadWrite permission.")
    item = dm.require_item(ctx, drive["id"], item_id, p, write=write)
    mime = item.get("file", {}).get("mimeType", "")
    if (
        not item.get("name", "").lower().endswith(".xlsx")
        and mime != "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ):
        raise common.graph_error(400, "invalidRequest", "The item is not an Excel workbook.")
    data, _ = dm.content(ctx, item)
    return item, data


def _parts(data: bytes) -> tuple[zipfile.ZipFile, dict[str, str], dict[str, str], list[str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError, zipfile.BadZipFile) as err:
        raise common.graph_error(400, "invalidRequest", "The workbook is not a valid XLSX file.") from err
    rel_targets = {
        rel.attrib["Id"]: rel.attrib["Target"] for rel in rels.findall(f"{{{PKG_REL}}}Relationship")
    }
    sheets: dict[str, str] = {}
    ids: dict[str, str] = {}
    names: list[str] = []
    for index, sheet in enumerate(workbook.findall(f"{{{MAIN}}}sheets/{{{MAIN}}}sheet")):
        name = sheet.attrib.get("name", "")
        rid = sheet.attrib.get(f"{{{REL}}}id")
        target = rel_targets.get(rid or "", "")
        target = target.removeprefix("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        sheets[name.casefold()] = target
        ids[name.casefold()] = f"sheet-{index + 1}"
        names.append(name)
    return archive, sheets, ids, names


def _sheet(name: str, sheets: dict[str, str], ids: dict[str, str]) -> tuple[str, str, str]:
    key = name.casefold()
    if key not in sheets and key.startswith("sheet-"):
        try:
            key = next(k for k, value in ids.items() if value == key)
        except StopIteration:
            pass
    if key not in sheets:
        raise common.graph_error(404, "itemNotFound", "The worksheet could not be found.")
    return key, sheets[key], ids[key]


def _col_number(value: str) -> int:
    result = 0
    for char in value.upper():
        result = result * 26 + ord(char) - 64
    return result


def _address(value: str) -> tuple[int, int, int, int, str]:
    match = RANGE.fullmatch(value)
    if not match:
        raise common.graph_error(400, "invalidRequest", "The range address must be A1-style.")
    first = CELL.fullmatch(match[1])
    last = CELL.fullmatch(match[2] or match[1])
    assert first and last
    c1, r1 = _col_number(first[1]), int(first[2])
    c2, r2 = _col_number(last[1]), int(last[2])
    if c2 < c1 or r2 < r1 or c2 - c1 > 200 or r2 - r1 > 200:
        raise common.graph_error(400, "invalidRequest", "The requested range is unsupported.")
    return r1, c1, r2, c2, f"{first[1].upper()}{r1}:{last[1].upper()}{r2}"


def _value(cell: ET.Element, shared: list[str]) -> Any:
    kind = cell.attrib.get("t")
    if kind == "inlineStr":
        return "".join(cell.itertext())
    raw = cell.findtext(f"{{{MAIN}}}v", "")
    if kind == "s":
        return shared[int(raw)] if raw else ""
    if kind == "b":
        return raw == "1"
    if raw == "":
        return None
    try:
        number = float(raw)
        return int(number) if number.is_integer() else number
    except ValueError:
        return raw


def _read(data: bytes, sheet_name: str, address: str) -> dict[str, Any]:
    archive, sheets, ids, _ = _parts(data)
    _, target, _sheet_id = _sheet(sheet_name, sheets, ids)
    r1, c1, r2, c2, clean_address = _address(address)
    root = ET.fromstring(archive.read(target))
    shared_root = (
        ET.fromstring(archive.read("xl/sharedStrings.xml"))
        if "xl/sharedStrings.xml" in archive.namelist()
        else None
    )
    shared = ["".join(node.itertext()) for node in shared_root] if shared_root is not None else []
    cells = {cell.attrib.get("r", ""): cell for cell in root.findall(f".//{{{MAIN}}}c")}
    values = []
    for row in range(r1, r2 + 1):
        current = []
        for column in range(c1, c2 + 1):
            letters, number = "", column
            while number:
                number, remainder = divmod(number - 1, 26)
                letters = chr(65 + remainder) + letters
            current.append(_value(cells[f"{letters}{row}"], shared) if f"{letters}{row}" in cells else None)
        values.append(current)
    return {
        "address": f"{sheet_name}!{clean_address}",
        "addressLocal": f"{sheet_name}!{clean_address}",
        "cellCount": (r2 - r1 + 1) * (c2 - c1 + 1),
        "rowCount": r2 - r1 + 1,
        "columnCount": c2 - c1 + 1,
        "columnIndex": c1 - 1,
        "values": values,
        "text": [["" if value is None else str(value) for value in row] for row in values],
        "valueTypes": [
            [
                "Empty"
                if value is None
                else "Boolean"
                if isinstance(value, bool)
                else "Double"
                if isinstance(value, (float, int))
                else "String"
                for value in row
            ]
            for row in values
        ],
    }


def _write(data: bytes, sheet_name: str, address: str, values: list[list[Any]]) -> bytes:
    archive, sheets, ids, _ = _parts(data)
    _, target, _ = _sheet(sheet_name, sheets, ids)
    r1, c1, r2, c2, _ = _address(address)
    if len(values) != r2 - r1 + 1 or any(
        not isinstance(row, list) or len(row) != c2 - c1 + 1 for row in values
    ):
        raise common.graph_error(400, "invalidRequest", "values dimensions must match the requested range.")
    for row in values:
        for value in row:
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise common.graph_error(400, "invalidRequest", "Only scalar Excel values are supported.")
    root = ET.fromstring(archive.read(target))
    sheet_data = root.find(f"{{{MAIN}}}sheetData")
    if sheet_data is None:
        sheet_data = ET.SubElement(root, f"{{{MAIN}}}sheetData")
    rows = {
        int(item.attrib["r"]): item
        for item in sheet_data.findall(f"{{{MAIN}}}row")
        if item.attrib.get("r", "").isdigit()
    }
    for row_number, row_values in zip(range(r1, r2 + 1), values, strict=False):
        row = rows.get(row_number)
        if row is None:
            row = ET.SubElement(sheet_data, f"{{{MAIN}}}row", {"r": str(row_number)})
        cells = {cell.attrib.get("r", ""): cell for cell in row.findall(f"{{{MAIN}}}c")}
        for column, value in zip(range(c1, c2 + 1), row_values, strict=False):
            letters, number = "", column
            while number:
                number, remainder = divmod(number - 1, 26)
                letters = chr(65 + remainder) + letters
            if value is None:
                continue
            cell = cells.get(f"{letters}{row_number}")
            if cell is None:
                cell = ET.SubElement(row, f"{{{MAIN}}}c", {"r": f"{letters}{row_number}"})
            for child in list(cell):
                cell.remove(child)
            cell.attrib.pop("t", None)
            if isinstance(value, bool):
                cell.attrib["t"] = "b"
                ET.SubElement(cell, f"{{{MAIN}}}v").text = "1" if value else "0"
            elif isinstance(value, str):
                cell.attrib["t"] = "inlineStr"
                inline = ET.SubElement(cell, f"{{{MAIN}}}is")
                ET.SubElement(inline, f"{{{MAIN}}}t").text = value
            else:
                ET.SubElement(cell, f"{{{MAIN}}}v").text = str(value)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as writer:
        for name in archive.namelist():
            writer.writestr(
                name,
                ET.tostring(root, encoding="utf-8", xml_declaration=True)
                if name == target
                else archive.read(name),
            )
    return output.getvalue()


async def handle(
    request: Request,
    ctx: ProviderContext,
    drive: dict[str, Any],
    item: dict[str, Any],
    operation: str,
    p: common.Principal,
) -> Any:
    item, data = _require(ctx, drive, item["id"], p, write=request.method == "PATCH")
    parts = operation.split("/")
    if len(parts) < 2 or parts[0] != "workbook" or parts[1] != "worksheets":
        raise common.graph_error(404, "itemNotFound", "Workbook resource not found.")
    _archive, sheets, ids, names = _parts(data)
    if len(parts) == 2:
        if request.method != "GET":
            raise common.graph_error(405, "methodNotAllowed", "Worksheets are read-only here.")
        return {
            "@odata.context": common.context_url(request, "Collection(workbookWorksheet)"),
            "value": [
                {"id": ids[name.casefold()], "name": name, "position": index}
                for index, name in enumerate(names)
            ],
        }
    sheet_name = parts[2]
    if len(parts) == 3:
        _, _, sheet_id = _sheet(sheet_name, sheets, ids)
        actual = next(
            name
            for name in names
            if name.casefold() == sheet_name.casefold() or ids[name.casefold()] == sheet_name
        )
        return {
            "@odata.context": common.context_url(request, "microsoft.graph.workbookWorksheet"),
            "id": sheet_id,
            "name": actual,
            "position": names.index(actual),
        }
    if parts[3].startswith("range"):
        match = re.fullmatch(r"range\(address='([^']+)'\)", "/".join(parts[3:]))
        if not match:
            raise common.graph_error(400, "invalidRequest", "A valid range(address='A1:B2') is required.")
        if request.method == "GET":
            return {
                "@odata.context": common.context_url(request, "microsoft.graph.workbookRange"),
                **_read(data, sheet_name, match[1]),
            }
        if request.method == "PATCH":
            payload = await dm.json_body(request)
            if set(payload) - {"values"} or not isinstance(payload.get("values"), list):
                raise common.graph_error(400, "invalidRequest", "Only a values matrix can be patched.")
            item, data = _require(ctx, drive, item["id"], p, write=True)
            updated = _write(data, sheet_name, match[1], payload["values"])
            await drive_upload.replace_content(ctx, item, updated, p)
            return {
                "@odata.context": common.context_url(request, "microsoft.graph.workbookRange"),
                **_read(updated, sheet_name, match[1]),
            }
    raise common.graph_error(405, "methodNotAllowed", "The workbook operation is not supported.")
