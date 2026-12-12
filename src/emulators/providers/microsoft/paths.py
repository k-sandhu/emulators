"""Graph matches the names in a URL path without regard to case.

``/v1.0/me/calendarview`` and ``/v1.0/Me/MailFolders`` reach the same resources as their
documented spellings (Microsoft's own examples use ``calendarview`` and ``mailfolders``).
The routes here are registered with one spelling each, so a small ASGI layer rewrites the
segments it recognises to that spelling before routing. Identifiers are left alone: only
purely alphabetic segments are considered, and nothing after a path-addressing colon
(``root:/Folder/File.docx``) is touched.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

from emulators.core.provider import ProviderContext
from emulators.providers.microsoft import common

#: Names handled inside catch-all routes, which the route table therefore does not list.
TAIL_NAMES = (
    "root",
    "items",
    "children",
    "content",
    "permissions",
    "versions",
    "thumbnails",
    "createLink",
    "invite",
    "copy",
    "checkin",
    "checkout",
    "delta",
    "recent",
    "sharedWithMe",
    "createUploadSession",
    "special",
    "follow",
    "unfollow",
    "restore",
    "preview",
    "listItem",
    "fields",
    "analytics",
    "drive",
    "drives",
    "lists",
    "columns",
    "sites",
    "channels",
    "messages",
    "replies",
    "members",
    "tabs",
    "filesFolder",
    "primaryChannel",
    "transcripts",
    "recordings",
    "attendanceReports",
    "attendanceRecords",
    "metadataContent",
    "workbook",
    "worksheets",
    "tables",
    "rows",
    "range",
    "usedRange",
    "sessions",
    "participants",
)
_NAME = re.compile(r"[A-Za-z][A-Za-z.$]*")


def _paths(routes: Any) -> Iterator[str]:
    """Every registered route path, including those of routers kept nested by ``include_router``."""
    for route in routes:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            yield path
        nested = getattr(route, "original_router", None) or getattr(route, "router", None)
        if nested is not None:
            yield from _paths(nested.routes)


class GraphPathCase:
    def __init__(self, app: ASGIApp, *, routes: FastAPI) -> None:
        self.app = app
        self.routes = routes
        self._names: dict[str, str] | None = None

    def names(self) -> dict[str, str]:
        if self._names is None:
            names = {name.casefold(): name for name in TAIL_NAMES}
            for path in _paths(self.routes.routes):
                for segment in path.split("/"):
                    if _NAME.fullmatch(segment):
                        # A name registered in more than one spelling keeps the first.
                        names.setdefault(segment.casefold(), segment)
            self._names = names
        return self._names

    def canonical(self, path: str) -> str:
        parts = path.split("/")
        start = next(
            (i + 1 for i, part in enumerate(parts) if part.casefold() in common.GRAPH_VERSIONS), None
        )
        if start is None:
            return path
        parts[start - 1] = parts[start - 1].casefold()
        names = self.names()
        for index in range(start, len(parts)):
            part = parts[index]
            if ":" in part:
                break
            known = names.get(part.casefold()) if _NAME.fullmatch(part) else None
            if known is not None:
                parts[index] = known
        return "/".join(parts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")
            fixed = self.canonical(path)
            if fixed != path:
                scope = dict(scope)
                scope["path"] = fixed
                raw: Any = scope.get("raw_path")
                if isinstance(raw, bytes):
                    scope["raw_path"] = self.canonical(raw.decode("latin-1")).encode("latin-1")
        await self.app(scope, receive, send)


def register(app: FastAPI, ctx: ProviderContext) -> None:
    app.add_middleware(GraphPathCase, routes=app)
