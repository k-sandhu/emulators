"""Markdown content shares the block store with the JSON block endpoints."""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.auth import Grant
from emulators.core.provider import ProviderContext
from emulators.providers.notion.auth import capability
from emulators.providers.notion.blocks import append, container
from emulators.providers.notion.common import (
    allowed,
    authenticate,
    body,
    fail,
    invalid,
    record_by_id,
    text_of,
    title_of,
    touch,
)
from emulators.providers.notion.events import emit


def inline(items: list[dict[str, Any]]) -> str:
    result = []
    for item in items:
        value = item.get("plain_text", item.get("text", {}).get("content", ""))
        annotation = item.get("annotations", {})
        for flag, marker in (("code", "`"), ("bold", "**"), ("italic", "*"), ("strikethrough", "~~")):
            if annotation.get(flag):
                value = marker + value + marker
        if item.get("href"):
            value = f"[{value}]({item['href']})"
        result.append(value)
    return "".join(result)


def render(ctx: ProviderContext, root: dict[str, Any], grant: Grant) -> dict[str, Any]:
    unknown: list[str] = []
    count = 0

    def walk(record: dict[str, Any], depth: int = 0) -> str:
        nonlocal count
        chunks = []
        for identifier in record.get("_children", []):
            block = record_by_id(ctx, identifier)
            if not block or block.get("archived"):
                continue
            count += 1
            if count > 20000 or depth > 100 or not allowed(ctx, grant, block):
                unknown.append(identifier)
                chunks.append(f'<unknown url="https://www.notion.so/{identifier.replace("-", "")}"/>')
                continue
            kind = block.get("type", "")
            data = block.get(kind, {})
            text = inline(data.get("rich_text", []))
            if block["object"] in {"page", "database"}:
                tag = block["object"]
                text = f'<{tag} url="https://www.notion.so/{identifier.replace("-", "")}">{title_of(block)}</{tag}>'
            elif kind.startswith("heading_"):
                text = "#" * int(kind[-1]) + " " + text
            elif kind in {"bulleted_list_item", "numbered_list_item", "quote", "to_do"}:
                prefix = {
                    "bulleted_list_item": "- ",
                    "numbered_list_item": "1. ",
                    "quote": "> ",
                    "to_do": "- [x] " if data.get("checked") else "- [ ] ",
                }[kind]
                text = prefix + text
            elif kind == "code":
                text = f"```{data.get('language', '')}\n{text_of(data.get('rich_text', []))}\n```"
            elif kind == "divider":
                text = "---"
            elif kind in {"image", "file", "pdf", "video", "audio", "bookmark", "embed"}:
                url = data.get("url") or data.get(data.get("type", "external"), {}).get("url", "")
                text = ("!" if kind == "image" else "") + f"[{text_of(data.get('caption', []))}]({url})"
            elif kind == "equation":
                text = "$$" + data.get("expression", "") + "$$"
            elif kind not in {"paragraph", "callout", "toggle"}:
                unknown.append(identifier)
                text = f'<unknown url="https://www.notion.so/{identifier.replace("-", "")}"/>'
            if block["object"] == "block" and block.get("_children"):
                text += "\n" + "\n".join("\t" + line for line in walk(block, depth + 1).splitlines())
            chunks.append(text)
        return "\n\n".join(chunks)

    markdown = walk(root)
    return {
        "object": "page_markdown",
        "id": root["id"],
        "markdown": markdown,
        "truncated": count > 20000,
        "unknown_block_ids": unknown,
    }


def rich(value: str) -> list[dict[str, Any]]:
    """Parse the inline constructs emitted by the renderer into Notion rich text."""
    parts = re.split(r"(\*\*.+?\*\*|~~.+?~~|`[^`]+`|\*[^*]+\*|\[[^\]]*\]\([^\)]+\))", value)
    result = []
    for part in filter(None, parts):
        annotations: dict[str, bool] = {}
        link = None
        if match := re.fullmatch(r"\[([^\]]*)\]\(([^\)]+)\)", part):
            part, link = match[1], {"url": match[2]}
        else:
            for marker, flag in (("**", "bold"), ("~~", "strikethrough"), ("`", "code"), ("*", "italic")):
                if part.startswith(marker) and part.endswith(marker):
                    part = part[len(marker) : -len(marker)]
                    annotations[flag] = True
                    break
        for offset in range(0, len(part), 2000):
            result.append(
                {"text": {"content": part[offset : offset + 2000], "link": link}, "annotations": annotations}
            )
    return result


def parse(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, str):
        invalid("Markdown content must be a string.")
    lines = value.splitlines()
    result = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip():
            continue
        kind = "paragraph"
        extra: dict[str, Any] = {}
        if line.startswith("```"):
            language = line[3:].strip() or "plain text"
            content = []
            while index < len(lines) and not lines[index].startswith("```"):
                content.append(lines[index])
                index += 1
            index += 1
            code = "\n".join(content)
            result.append(
                {
                    "type": "code",
                    "code": {
                        "language": language,
                        "rich_text": [
                            {"text": {"content": code[offset : offset + 2000]}}
                            for offset in range(0, len(code), 2000)
                        ],
                    },
                }
            )
            continue
        if line == "---":
            result.append({"type": "divider", "divider": {}})
            continue
        if match := re.match(r"^(#{1,3}) (.*)$", line):
            kind, line = "heading_" + str(len(match[1])), match[2]
        elif match := re.match(r"^- \[([ xX])\] (.*)$", line):
            kind, line, extra = "to_do", match[2], {"checked": match[1].lower() == "x"}
        elif line.startswith("- "):
            kind, line = "bulleted_list_item", line[2:]
        elif match := re.match(r"^\d+\. (.*)$", line):
            kind, line = "numbered_list_item", match[1]
        elif line.startswith("> "):
            kind, line = "quote", line[2:]
        result.append({"type": kind, kind: {"rich_text": rich(line), **extra}})
    return result


def selection(markdown: str, value: Any) -> tuple[int, int]:
    if not isinstance(value, str) or not value:
        invalid("A nonempty content selection is required.")
    start, separator, end = value.partition("...")
    left = markdown.find(start)
    end_index = markdown.find(end, left + len(start)) if separator else left
    if not start or left < 0 or end_index < 0 or markdown.find(start, left + 1) >= 0:
        invalid("The content selection must match exactly one range.")
    right = end_index + len(end) if separator else left + len(start)
    return left, right


def edited(markdown: str, payload: dict[str, Any]) -> tuple[str, bool]:
    kind = payload.get("type")
    choices = {"replace_content", "update_content", "insert_content", "replace_content_range"}
    if not isinstance(kind, str) or kind not in choices or not isinstance(payload.get(kind), dict):
        invalid("Specify an edit type and its matching operation object.")
    if sum(k in payload for k in choices) != 1:
        invalid("Specify exactly one edit operation.")
    edit = payload[kind]
    allow = edit.get("allow_deleting_content", False)
    if not isinstance(allow, bool):
        invalid("allow_deleting_content must be boolean.")
    if kind == "replace_content":
        markdown = edit.get("new_str")
    elif kind == "update_content":
        updates = edit.get("content_updates")
        if not isinstance(updates, list) or not 1 <= len(updates) <= 100:
            invalid("content_updates must contain 1 to 100 edits.")
        for update in updates:
            if not isinstance(update, dict):
                invalid("Each content update must be an object.")
            old, new = update.get("old_str"), update.get("new_str")
            if not isinstance(old, str) or not old or not isinstance(new, str) or old not in markdown:
                invalid("old_str must match existing content and new_str must be a string.")
            all_matches = update.get("replace_all_matches", False)
            if not isinstance(all_matches, bool):
                invalid("replace_all_matches must be boolean.")
            markdown = markdown.replace(old, new, -1 if all_matches else 1)
    else:
        content = edit.get("content")
        if not isinstance(content, str):
            invalid("content must be a string.")
        if kind == "replace_content_range":
            left, right = selection(markdown, edit.get("content_range"))
            markdown = markdown[:left] + content + markdown[right:]
        elif "after" in edit:
            if "position" in edit:
                invalid("after and position cannot be combined.")
            _, right = selection(markdown, edit["after"])
            markdown = markdown[:right] + "\n\n" + content + markdown[right:]
        else:
            position = edit.get("position", {"type": "end"})
            if not isinstance(position, dict) or position.get("type") not in {"start", "end"}:
                invalid("position.type must be start or end.")
            markdown = (
                content + "\n\n" + markdown if position["type"] == "start" else markdown + "\n\n" + content
            )
    if not isinstance(markdown, str):
        invalid("new_str must be a string.")
    return markdown, allow


def build(app: FastAPI, ctx: ProviderContext) -> None:
    @app.api_route("/v1/pages/{page_id}/markdown", methods=["GET", "PATCH"])
    async def content(page_id: str, request: Request) -> dict[str, Any]:
        grant = authenticate(request, ctx)
        if request.headers.get("notion-version") != "2026-03-11":
            fail(400, "invalid_request_url", "Markdown endpoints require Notion-Version 2026-03-11.")
        writing = request.method == "PATCH"
        capability(grant, "update_content" if writing else "read_content")
        record = container(ctx, grant, page_id, write=writing)
        previous = render(ctx, record, grant)
        if not writing:
            return previous
        new, allow = edited(previous["markdown"], await body(request))
        protected = [record_by_id(ctx, i) for i in record.get("_children", [])]
        protected = [r for r in protected if r and r["object"] in {"page", "database"} and not r["archived"]]
        if protected and not allow:
            invalid("This edit would delete child pages or databases. Set allow_deleting_content to true.")
        if previous["unknown_block_ids"]:
            invalid("Retrieve unsupported blocks individually before replacing this content.")
        blocks = parse(new)
        snapshot = ctx.store.snapshot()
        try:
            for identifier in record.get("_children", []):
                old = record_by_id(ctx, identifier)
                if old:
                    old.update(archived=True, in_trash=True)
            record["_children"] = []
            record["has_children"] = False
            for offset in range(0, len(blocks), 100):
                append(ctx, record, blocks[offset : offset + 100], grant)
            touch(ctx, record, grant)
        except Exception:
            ctx.store.restore(snapshot)
            raise
        await emit(ctx, "page.content_updated", record["id"])
        return render(ctx, record, grant)
