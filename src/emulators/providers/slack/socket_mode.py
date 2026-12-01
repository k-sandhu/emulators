"""Slack Socket Mode tickets and acknowledgement-driven event delivery."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from emulators.core.provider import ProviderContext, url_for_host
from emulators.providers.slack import access
from emulators.providers.slack.runtime import APP, Call, SlackError, api

TICKETS = "_socket_tickets"
PENDING = "_socket_pending"


@api("apps.connections.open", kinds=(APP,), scopes=("connections:write",))
async def open_connection(call: Call) -> dict[str, Any]:
    if not call.request.headers.get("authorization"):
        raise SlackError("not_authed")
    if call.me.app_id != access.app_config(call.ctx)["app_id"]:
        raise SlackError("invalid_auth")
    ticket = call.ctx.ids.hex(32)
    call.ctx.store.collection(TICKETS).put(
        {"id": ticket, "expires": call.ctx.clock.now().timestamp() + 30, "app_id": call.me.app_id}
    )
    url = url_for_host(call.request, call.ctx, "slack.com", f"/socket-mode?ticket={ticket}")
    return {"url": url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)}


def enqueue(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    record = {
        "id": payload["event_id"],
        "envelope_id": payload["event_id"],
        "type": "events_api",
        "accepts_response_payload": False,
        "payload": payload,
    }
    ctx.store.collection(PENDING).put(record)
    for event in getattr(ctx, "_slack_socket_waiters", []):
        event.set()
    return record


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.websocket("/socket-mode")
    async def socket(ws: WebSocket) -> None:
        ticket = ws.query_params.get("ticket", "")
        entry = ctx.store.collection(TICKETS).get(ticket)
        if not entry or entry["expires"] <= ctx.clock.now().timestamp():
            await ws.close(code=1008)
            return
        ctx.store.collection(TICKETS).delete(ticket)
        await ws.accept()
        await ws.send_json(
            {
                "type": "hello",
                "connection_info": {"app_id": entry.get("app_id", "")},
                "debug_info": {
                    "host": "emulator",
                    "started": ctx.clock.now().isoformat(),
                    "approximate_connection_time": 3600,
                },
                "num_connections": 1,
            }
        )
        sent: set[str] = set()
        changed_event = asyncio.Event()
        waiters = getattr(ctx, "_slack_socket_waiters", None)
        if waiters is None:
            waiters = []
            ctx._slack_socket_waiters = waiters  # type: ignore[attr-defined]
        waiters.append(changed_event)
        tasks: set[asyncio.Task[Any]] = set()
        try:
            while True:
                changed_event.clear()
                for rec in ctx.store.collection(PENDING).values():
                    if rec["payload"].get("api_app_id") == entry["app_id"] and rec["id"] not in sent:
                        await ws.send_json({k: v for k, v in rec.items() if k != "id"})
                        sent.add(rec["id"])
                receive = asyncio.create_task(ws.receive_json())
                changed = asyncio.create_task(changed_event.wait())
                tasks = {receive, changed}
                done, pending = await asyncio.wait({receive, changed}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if receive in done:
                    data = receive.result()
                    envelope_id = data.get("envelope_id") if isinstance(data, dict) else None
                    if isinstance(envelope_id, str) and envelope_id in sent:
                        ctx.store.collection(PENDING).delete(envelope_id)
        except (WebSocketDisconnect, asyncio.CancelledError):
            return
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            waiters.remove(changed_event)
