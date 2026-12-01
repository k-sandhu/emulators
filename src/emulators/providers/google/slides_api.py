"""Slides edit native Drive presentations with atomic, validated batches."""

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
from emulators.providers.google.drive_seed import SLIDE

_ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_:-]{4,49}$")


def _shape(object_id: str, text: str = "") -> dict[str, Any]:
    return {
        "objectId": object_id,
        "shape": {
            "shapeType": "TEXT_BOX",
            "text": {
                "textElements": [
                    {
                        "startIndex": 0,
                        "endIndex": len((text + "\n").encode("utf-16-le")) // 2,
                        "textRun": {"content": text + "\n"},
                    }
                ]
            },
        },
    }


def _seed(row: dict[str, Any]) -> list[dict[str, Any]]:
    if "_slides" in row:
        return copy.deepcopy(row["_slides"])
    paragraphs = row.get("_paragraphs") or []
    return [
        {
            "objectId": f"slide_{i // 4:04d}",
            "pageType": "SLIDE",
            "pageElements": [_shape(f"shape_{i // 4:04d}", "\n".join(paragraphs[i : i + 4]))],
        }
        for i in range(0, len(paragraphs), 4)
    ]


def _text(element: dict[str, Any]) -> str:
    return element["shape"]["text"]["textElements"][0]["textRun"]["content"].removesuffix("\n")


def _replace_text(element: dict[str, Any], value: str) -> None:
    element["shape"]["text"] = _shape(element["objectId"], value)["shape"]["text"]


def _find(
    slides: list[dict[str, Any]], object_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    for slide in slides:
        if slide["objectId"] == object_id:
            return slide, None
        for element in slide["pageElements"]:
            if element["objectId"] == object_id:
                return slide, element
    return None, None


def _error(message: str) -> Any:
    return google_error(400, message, legacy=False)


def register(app: FastAPI, ctx: ProviderContext) -> None:
    def presentation(fid: str, request: Request, *, write: bool = False) -> dict[str, Any]:
        row = get_file(ctx, principal(request, ctx, legacy=False), fid, write=write)
        if row["mimeType"] != SLIDE:
            raise _error("This operation is not supported for this document")
        return row

    @app.get("/v1/presentations/{fid}")
    async def get(fid: str, request: Request) -> dict[str, Any]:
        row = presentation(fid, request)
        return select(
            {"presentationId": fid, "title": row["name"], "revisionId": row["version"], "slides": _seed(row)},
            request.query_params.get("fields"),
        )

    @app.post("/v1/presentations/{fid}:batchUpdate")
    async def batch_update(fid: str, request: Request) -> dict[str, Any]:
        row = presentation(fid, request, write=True)
        data = await json_object(request)
        control = data.get("writeControl") or {}
        if not isinstance(control, dict) or (
            "requiredRevisionId" in control and "targetRevisionId" in control
        ):
            raise _error("Invalid writeControl")
        if "targetRevisionId" in control:
            raise _error("targetRevisionId is not supported")
        if control.get("requiredRevisionId", row["version"]) != row["version"]:
            raise _error("The provided revision ID does not match the current revision ID.")
        requests = data.get("requests", [])
        if not isinstance(requests, list):
            raise _error("Invalid requests")
        slides = _seed(row)
        replies = []
        for item in requests:
            if not isinstance(item, dict) or len(item) != 1:
                raise _error("Each request must contain exactly one operation")
            operation, edit = next(iter(item.items()))
            if not isinstance(edit, dict):
                raise _error("Invalid request")
            if operation in ("createSlide", "createShape"):
                object_id = edit.get("objectId") or "obj_" + ctx.ids.hex(20)
                if (
                    not isinstance(object_id, str)
                    or not _ID.fullmatch(object_id)
                    or _find(slides, object_id)[0]
                ):
                    raise _error("Invalid or duplicate object ID")
                if operation == "createSlide":
                    layout = edit.get("slideLayoutReference", {})
                    if (
                        not isinstance(layout, dict)
                        or layout.get("predefinedLayout", "BLANK") != "BLANK"
                        or layout.get("layoutId")
                        or edit.get("placeholderIdMappings")
                    ):
                        raise _error("Unsupported slide layout")
                    index = edit.get("insertionIndex", len(slides))
                    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index <= len(slides):
                        raise _error("Invalid insertion index")
                    slides.insert(index, {"objectId": object_id, "pageType": "SLIDE", "pageElements": []})
                else:
                    props = edit.get("elementProperties", {})
                    if not isinstance(props, dict) or edit.get("shapeType") != "TEXT_BOX":
                        raise _error("Only text boxes are supported")
                    slide, element = _find(slides, props.get("pageObjectId", ""))
                    if not slide or element:
                        raise _error("Page not found")
                    slide["pageElements"].append(_shape(object_id))
                replies.append({operation: {"objectId": object_id}})
            elif operation == "deleteObject":
                slide, element = _find(slides, edit.get("objectId", ""))
                if not slide:
                    raise _error("Object not found")
                if element:
                    slide["pageElements"].remove(element)
                else:
                    slides.remove(slide)
                replies.append({})
            elif operation == "insertText":
                _, element = _find(slides, edit.get("objectId", ""))
                value = edit.get("text")
                if not element or not isinstance(value, str):
                    raise _error("Invalid text insertion")
                encoded = _text(element).encode("utf-16-le")
                index = edit.get("insertionIndex", 0)
                if (
                    not isinstance(index, int)
                    or isinstance(index, bool)
                    or not 0 <= index <= len(encoded) // 2
                ):
                    raise _error("Invalid insertion index")
                try:
                    new_text = (
                        encoded[: index * 2] + value.encode("utf-16-le") + encoded[index * 2 :]
                    ).decode("utf-16-le")
                except UnicodeDecodeError:
                    raise _error("Invalid UTF-16 insertion index") from None
                _replace_text(element, new_text)
                replies.append({})
            elif operation == "replaceAllText":
                contains = edit.get("containsText") or {}
                if (
                    not isinstance(contains, dict)
                    or not isinstance(contains.get("text"), str)
                    or not contains["text"]
                    or not isinstance(edit.get("replaceText", ""), str)
                ):
                    raise _error("Invalid replaceAllText")
                pages = edit.get("pageObjectIds", [])
                if not isinstance(pages, list) or any(
                    not isinstance(p, str) or not _find(slides, p)[0] or _find(slides, p)[1] for p in pages
                ):
                    raise _error("Invalid pageObjectIds")
                pattern = re.compile(
                    re.escape(contains["text"]), 0 if contains.get("matchCase") else re.IGNORECASE
                )
                count = 0
                for slide in slides:
                    if pages and slide["objectId"] not in pages:
                        continue
                    for element in slide["pageElements"]:
                        text, n = pattern.subn(
                            lambda _, replacement=edit.get("replaceText", ""): replacement, _text(element)
                        )
                        _replace_text(element, text)
                        count += n
                replies.append({"replaceAllText": {"occurrencesChanged": count}})
            else:
                raise _error("Unsupported request")
        row["_slides"] = slides
        row["_paragraphs"] = [_text(element) for slide in slides for element in slide["pageElements"]]
        row.pop("_exports", None)
        row["version"] = str(int(row["version"]) + 1)
        row["modifiedTime"] = isoformat_z(ctx.clock.now(), timespec="milliseconds")
        row["_modified_by"] = principal(request, ctx).person_id
        save_revision(ctx, row)
        await record_change(ctx, row, changed="content")
        return {
            "presentationId": fid,
            "replies": replies,
            "writeControl": {"requiredRevisionId": row["version"]},
        }
