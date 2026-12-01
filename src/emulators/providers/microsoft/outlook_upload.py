"""Sequential upload sessions for large Outlook message file attachments."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext, url_for_host
from emulators.providers.microsoft import common as c
from emulators.providers.microsoft import directory_support as s
from emulators.providers.microsoft import mail_helpers as h
from emulators.providers.microsoft import outlook_attachments as attachments

SESSIONS = "ms_outlook_upload_sessions"
MAX_SIZE = 150 * 1024 * 1024
MAX_CHUNK = 4 * 1024 * 1024
OUTLOOK_HOST = "outlook.office.com"


def _session_path(session: dict[str, Any]) -> str:
    """Use Outlook's opaque AttachmentSessions URL shape for pre-authenticated PUTs."""
    return (
        f"/api/v2.0/Users('{session['owner']}')/Messages('{session['message']}')/"
        f"AttachmentSessions('{session['id']}')"
    )


def _session_url(request: Request, ctx: ProviderContext, session: dict[str, Any]) -> str:
    return url_for_host(
        request,
        ctx,
        OUTLOOK_HOST,
        _session_path(session) + f"?authtoken={session['id']}",
    )


def _location(request: Request, ctx: ProviderContext, session: dict[str, Any], attachment_id: str) -> str:
    path = _session_path(session).replace("AttachmentSessions", "Attachments")
    return url_for_host(request, ctx, OUTLOOK_HOST, path.replace(session["id"], attachment_id))


async def create_session(
    request: Request, ctx: ProviderContext, identifier: str = "me", mid: str = ""
) -> Any:
    owner = s.mailbox(request, ctx, identifier)
    message = h.message(ctx, owner["id"], mid)
    if not message["isDraft"]:
        raise c.graph_error(
            400, "ErrorInvalidOperation", "Attachments can only be uploaded to a draft message."
        )
    body = await c.json_body(request)
    item = body.get("AttachmentItem")
    if not isinstance(item, dict) or item.get("attachmentType") != "file":
        raise c.graph_error(400, "ErrorInvalidParameter", "AttachmentItem.attachmentType must be file.")
    name, size = item.get("name"), item.get("size")
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(size, int)
        or isinstance(size, bool)
        or size < 0
        or size > MAX_SIZE
    ):
        raise c.graph_error(400, "ErrorInvalidParameter", "AttachmentItem.name and size are invalid.")
    if item.get("isInline", False) is not False and not isinstance(item.get("isInline"), bool):
        raise c.invalid_json()
    sid = ctx.ids.guid()
    expiry = isoformat_z(ctx.clock.now() + timedelta(hours=1))
    ctx.store[SESSIONS].put(
        {
            "id": sid,
            "owner": owner["id"],
            "message": mid,
            "name": name,
            "size": size,
            "isInline": item.get("isInline", False),
            "contentId": item.get("contentId"),
            "expires": expiry,
            "received": 0,
            "chunks": [],
        }
    )
    return JSONResponse(
        {
            "@odata.context": c.context_url(request, "microsoft.graph.uploadSession"),
            "uploadUrl": _session_url(request, ctx, ctx.store[SESSIONS].get(sid)),
            "expirationDateTime": expiry,
            "nextExpectedRanges": ["0"],
        },
        status_code=201,
    )


async def upload(
    request: Request,
    ctx: ProviderContext,
    sid: str,
    *,
    owner: str | None = None,
    mid: str | None = None,
) -> Any:
    session = ctx.store[SESSIONS].get(sid)
    if session is None or parse_instant(session["expires"]) <= ctx.clock.now():
        raise c.item_not_found()
    if owner is not None and (owner != session["owner"] or mid != session["message"]):
        raise c.item_not_found()
    if request.method == "DELETE":
        ctx.store[SESSIONS].delete(sid)
        return Response(status_code=204)
    if request.method == "GET":
        return {"expirationDateTime": session["expires"], "nextExpectedRanges": [str(session["received"])]}
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", request.headers.get("content-range", ""))
    if not match:
        raise c.graph_error(400, "invalidRange", "A valid Content-Range header is required.")
    start, end, total = map(int, match.groups())
    data = await request.body()
    if (
        total != session["size"]
        or start != session["received"]
        or end < start
        or end >= total
        or len(data) != end - start + 1
        or len(data) > MAX_CHUNK
    ):
        raise c.graph_error(416, "invalidRange", "The byte range is invalid or out of order.")
    session["chunks"].append(ctx.store.blobs.put(data))
    session["received"] = end + 1
    if session["received"] < total:
        return JSONResponse(
            {
                "ExpirationDateTime": session["expires"],
                "nextExpectedRanges": [str(session["received"])],
            },
            status_code=200,
        )
    message = h.message(ctx, session["owner"], session["message"])
    content = b"".join(ctx.store.blobs.get(chunk) for chunk in session["chunks"])
    attachment_id = s.outlook_id(ctx)
    item = {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "id": attachment_id,
        "name": session["name"],
        "contentType": "application/octet-stream",
        "size": len(content),
        "isInline": session["isInline"],
        "contentId": session["contentId"],
        "lastModifiedDateTime": s.now(ctx),
        "_blob": ctx.store.blobs.put(content),
    }
    message["_attachments"].append(item)
    message["hasAttachments"] = True
    attachments.touch(ctx, message)
    await h.changed(ctx, message, "updated")
    ctx.store[SESSIONS].delete(sid)
    return Response(
        status_code=201,
        headers={
            "Location": _location(request, ctx, session, attachment_id),
            "Content-Length": "0",
        },
    )


def register(app: Any, ctx: ProviderContext) -> None:
    @app.api_route(
        "/api/v2.0/Users('{owner}')/Messages('{mid}')/AttachmentSessions('{sid}')",
        methods=["GET", "PUT", "DELETE"],
    )
    async def outlook_session_route(request: Request, owner: str, mid: str, sid: str) -> Any:
        return await upload(request, ctx, sid, owner=owner, mid=mid)

    @app.api_route("/_api/v2.0/outlook-upload/{sid}", methods=["GET", "PUT", "DELETE"])
    async def session_route(request: Request, sid: str) -> Any:
        return await upload(request, ctx, sid)
