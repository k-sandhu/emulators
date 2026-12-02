"""Sequential upload sessions for large Outlook message file attachments."""

from __future__ import annotations

import re
import secrets
from datetime import timedelta
from hashlib import sha256
from typing import Any
from urllib.parse import quote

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


def _message_path(session: dict[str, Any]) -> str:
    return f"Users('{session['owner']}')/Messages('{session['message']}')"


def _session_url(request: Request, ctx: ProviderContext, session: dict[str, Any], token: str) -> str:
    """Use Outlook's opaque AttachmentSessions URL shape for pre-authenticated PUTs."""
    return url_for_host(
        request,
        ctx,
        OUTLOOK_HOST,
        f"/api/v2.0/{_message_path(session)}/AttachmentSessions('{session['id']}')?authtoken={token}",
    )


def _location(request: Request, ctx: ProviderContext, session: dict[str, Any], attachment_id: str) -> str:
    return url_for_host(
        request, ctx, OUTLOOK_HOST, f"/api/v2.0/{_message_path(session)}/Attachments('{attachment_id}')"
    )


async def create_session(
    request: Request, ctx: ProviderContext, identifier: str = "me", mid: str = ""
) -> Any:
    owner = s.mailbox(request, ctx, identifier)
    _draft_message(ctx, owner["id"], mid)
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
        or size <= 0
        or size > MAX_SIZE
    ):
        raise c.graph_error(400, "ErrorInvalidParameter", "AttachmentItem.name and size are invalid.")
    if item.get("isInline", False) is not False and not isinstance(item.get("isInline"), bool):
        raise c.invalid_json()
    sid = ctx.ids.guid()
    token = secrets.token_urlsafe(32)
    expiry = isoformat_z(ctx.clock.now() + timedelta(hours=1))
    session = ctx.store[SESSIONS].put(
        {
            "id": sid,
            "token_hash": sha256(token.encode()).hexdigest(),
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
            "uploadUrl": _session_url(request, ctx, session, token),
            "expirationDateTime": expiry,
            "nextExpectedRanges": ["0-"],
        },
        status_code=201,
    )


def _draft_message(ctx: ProviderContext, owner: str, mid: str) -> dict[str, Any]:
    message = h.message(ctx, owner, mid)
    if not message["isDraft"]:
        raise c.graph_error(
            400, "ErrorInvalidOperation", "Attachments can only be uploaded to a draft message."
        )
    return message


async def upload(
    request: Request,
    ctx: ProviderContext,
    sid: str,
    *,
    owner: str,
    mid: str,
) -> Any:
    sessions = ctx.store[SESSIONS]
    session = sessions.get(sid)
    token_hash = sha256(request.query_params.get("authtoken", "").encode()).hexdigest()
    if (
        session is None
        or owner != session["owner"]
        or mid != session["message"]
        or parse_instant(session["expires"]) <= ctx.clock.now()
        or not secrets.compare_digest(token_hash, session["token_hash"])
    ):
        raise c.item_not_found()
    if request.method == "DELETE":
        sessions.delete(sid)
        return Response(status_code=204)
    if request.method == "GET":
        return {"expirationDateTime": session["expires"], "nextExpectedRanges": [str(session["received"])]}
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", request.headers.get("content-range", ""))
    if not match:
        raise c.graph_error(400, "invalidRange", "A valid Content-Range header is required.")
    start, end, total = map(int, match.groups())
    data = await request.body()
    if sessions.get(sid) is not session or parse_instant(session["expires"]) <= ctx.clock.now():
        raise c.item_not_found()
    if (
        total != session["size"]
        or start != session["received"]
        or end < start
        or end >= total
        or len(data) != end - start + 1
        or len(data) > MAX_CHUNK
    ):
        raise c.graph_error(416, "invalidRange", "The byte range is invalid or out of order.")
    message = _draft_message(ctx, owner, mid)
    session["chunks"].append(ctx.store.blobs.put(data))
    session["received"] = end + 1
    if session["received"] < total:
        message_path = quote(_message_path(session), safe="/()'")
        return JSONResponse(
            {
                "@odata.context": url_for_host(
                    request,
                    ctx,
                    OUTLOOK_HOST,
                    f"/api/v2.0/$metadata#{message_path}/AttachmentSessions/$entity",
                ),
                "ExpirationDateTime": session["expires"],
                "nextExpectedRanges": [str(session["received"])],
            },
            status_code=200,
        )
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
    sessions.delete(sid)
    await h.changed(ctx, message, "updated")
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
