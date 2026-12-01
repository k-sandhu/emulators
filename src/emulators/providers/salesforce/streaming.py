"""A provider-local Bayeux long-polling slice for REST record changes."""

from __future__ import annotations

import copy
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from emulators.core.provider import ProviderContext
from emulators.providers.salesforce.auth import authenticate
from emulators.providers.salesforce.dml import Txn
from emulators.providers.salesforce.org import Org, Session
from emulators.providers.salesforce.sharing import Access

EVENTS = "_sf_cdc_events"
CLIENTS = "_sf_cdc_clients"
OBJECTS = {"Account", "Contact", "Opportunity", "Lead", "Case"}


def publish(ctx: ProviderContext, org: Org, txn: Txn, session: Session, target: str) -> None:
    """Publish committed direct REST DML after the transaction has succeeded."""
    for op, name, rid in txn.events:
        if (
            name not in OBJECTS
            or name.casefold() != target.casefold()
            or op not in ("create", "update", "delete")
        ):
            continue
        rec = org.coll(name).get(rid)
        if not rec:
            continue
        before = next((old for obj, key, old in txn.undo if obj == name and key == rid), None)
        fields = {k: copy.deepcopy(v) for k, v in rec.items() if not k.startswith("_") and k != "attributes"}
        changed = [] if op != "update" else [k for k, v in fields.items() if before and before.get(k) != v]
        data = (
            {k: v for k, v in fields.items() if v is not None}
            if op == "create"
            else {k: fields[k] for k in changed}
            if op == "update"
            else {}
        )
        coll = ctx.store.collection(EVENTS)
        seq = len(coll) + 1
        header = {
            "entityName": name,
            "recordIds": [rid],
            "changeType": op.upper(),
            "changeOrigin": "com/salesforce/api/rest",
            "transactionKey": str(seq),
            "sequenceNumber": 1,
            "commitTimestamp": int(ctx.clock.now().timestamp() * 1000),
            "commitNumber": seq,
            "commitUser": session.user["Id"],
            "changedFields": changed,
        }
        coll.put(
            {
                "id": str(seq),
                "replay": seq,
                "object": name,
                "record": copy.deepcopy(rec),
                "payload": {"ChangeEventHeader": header, **data},
            }
        )


def register(app: FastAPI, ctx: ProviderContext, org: Org) -> None:
    @app.post("/cometd/{version}")
    async def cometd(version: str, request: Request) -> JSONResponse:
        session = authenticate(ctx, org, request)
        incoming = await request.json()
        if not isinstance(incoming, list):
            return JSONResponse([], status_code=400)
        out: list[dict[str, Any]] = []
        for msg in incoming:
            if not isinstance(msg, dict):
                continue
            channel = msg.get("channel", "")
            reply: dict[str, Any] = {"channel": channel, "successful": True}
            if "id" in msg:
                reply["id"] = msg["id"]
            clients = ctx.store.collection(CLIENTS)
            if channel == "/meta/handshake":
                cid = ctx.ids.hex(24)
                clients.put({"id": cid, "user": session.user["Id"], "subscriptions": {}})
                reply.update(
                    clientId=cid,
                    version="1.0",
                    supportedConnectionTypes=["long-polling"],
                    advice={"reconnect": "retry", "interval": 0},
                )
            else:
                cid = msg.get("clientId", "")
                client = clients.get(cid) if isinstance(cid, str) else None
                if not client or client["user"] != session.user["Id"]:
                    reply.update(
                        successful=False, error="402::Unknown client", advice={"reconnect": "handshake"}
                    )
                elif channel == "/meta/subscribe":
                    sub = msg.get("subscription", "")
                    if not isinstance(sub, str):
                        reply.update(successful=False, error="400::Invalid subscription")
                        out.append(reply)
                        continue
                    obj = sub.removeprefix("/data/").removesuffix("ChangeEvent")
                    if (
                        sub != f"/data/{obj}ChangeEvent"
                        or obj not in OBJECTS
                        or not Access(org, session.user).view_all
                    ):
                        reply.update(successful=False, error="403::Unknown or unauthorized channel")
                    else:
                        ext = msg.get("ext")
                        replay = ext.get("replay") if isinstance(ext, dict) else None
                        cursor = replay.get(sub, -1) if isinstance(replay, dict) else -1
                        latest = len(ctx.store.collection(EVENTS))
                        if not isinstance(cursor, int) or cursor < -2:
                            reply.update(successful=False, error="400::Invalid replay id")
                        else:
                            client["subscriptions"][sub] = (
                                latest if cursor == -1 else 0 if cursor == -2 else cursor
                            )
                    reply["subscription"] = sub
                elif channel == "/meta/unsubscribe":
                    sub = msg.get("subscription", "")
                    if isinstance(sub, str):
                        client["subscriptions"].pop(sub, None)
                    else:
                        reply.update(successful=False, error="400::Invalid subscription")
                    reply["subscription"] = sub
                elif channel == "/meta/disconnect":
                    clients.delete(cid)
                elif channel == "/meta/connect":
                    reply["advice"] = {"reconnect": "retry", "interval": 0, "timeout": 0}
                    for sub, cursor in list(client["subscriptions"].items()):
                        obj = sub.removeprefix("/data/").removesuffix("ChangeEvent")
                        for event in ctx.store.collection(EVENTS):
                            if event["replay"] <= cursor or event["object"] != obj:
                                continue
                            client["subscriptions"][sub] = event["replay"]
                            if Access(org, session.user).view_all:
                                out.append(
                                    {
                                        "channel": sub,
                                        "data": {
                                            "schema": "emulator",
                                            "payload": event["payload"],
                                            "event": {"replayId": event["replay"]},
                                        },
                                    }
                                )
                else:
                    reply.update(successful=False, error="400::Unsupported channel")
            out.append(reply)
        return JSONResponse(out)
