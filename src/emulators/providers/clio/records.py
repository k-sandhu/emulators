"""Project world clients, engagements and teams into legal case files."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

from fastapi import Request

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.world.model import Person

from .http import error


def save(ctx: ProviderContext, kind: str, row: Record, when: datetime) -> Record:
    row.setdefault("created_at", isoformat_z(when))
    row["updated_at"] = isoformat_z(when)
    row["etag"] = '"' + stable_hash(kind, row, length=32) + '"'
    return ctx.store[kind].put(row)


def seed(ctx: ProviderContext) -> None:
    when = ctx.world.anchor
    for p in ctx.world.active_employees:
        save(
            ctx,
            "users",
            {
                "id": int(p.id[1:]),
                "name": p.display_name,
                "first_name": p.first_name,
                "last_name": p.last_name,
                "email": p.email,
                "enabled": True,
                "initials": p.initials,
                "account_owner": p.id == "p001",
            },
            when,
        )
    for client in ctx.world.clients:
        save(
            ctx,
            "contacts",
            {
                "id": int(client.id[1:]),
                "name": client.name,
                "type": "Company",
                "is_client": True,
                "first_name": None,
                "last_name": None,
                "primary_email_address": ctx.world.person(client.primary_contact_id).email,
                "primary_phone_number": client.phone,
            },
            when,
        )
    for eng in ctx.world.engagements:
        contact = int(eng.client_id[1:])
        number = ctx.ids.sequence("matters", 1001)
        status = {"Planned": "Pending", "Completed": "Closed"}.get(eng.status, "Open")
        team = [int(pid[1:]) for pid in (*eng.team_ids, ctx.world.client(eng.client_id).owner_id)]
        save(
            ctx,
            "matters",
            {
                "id": number,
                "number": number,
                "display_number": f"{number:05}-{ctx.world.client(eng.client_id).name}",
                "client": {"id": contact},
                "client_id": contact,
                "client_reference": eng.id,
                "responsible_attorney": {"id": int(eng.lead_id[1:])},
                "description": eng.name,
                "status": status,
                "billable": True,
                "_members": team,
                "open_date": eng.start.isoformat() if status != "Pending" else None,
                "pending_date": when.date().isoformat() if status == "Pending" else None,
                "close_date": eng.end.isoformat() if status == "Closed" else None,
            },
            when,
        )


def visible(ctx: ProviderContext, actor: Person, kind: str, row: Record) -> bool:
    if kind == "webhooks":
        return row["user"]["id"] == int(actor.id[1:])
    if kind == "activities":
        row = ctx.store["matters"].get(str(row["matter"]["id"]))
        kind = "matters"
    if kind != "matters":
        return True
    uid = int(actor.id[1:])
    return bool(row) and (
        actor.is_admin or uid == 1 or uid in row["_members"] or row["responsible_attorney"]["id"] == uid
    )


def lookup(ctx: ProviderContext, actor: Person, kind: str, rid: str) -> Record:
    row = ctx.store[kind].get(rid)
    if not row or not visible(ctx, actor, kind, row):
        raise error(404, "Record not found.")
    return row


def filtered(ctx: ProviderContext, actor: Person, kind: str, request: Request) -> list[Record]:
    q = request.query_params
    ids = q.getlist("ids[]")
    search = q.get("query", "").casefold()
    result = []
    for row in ctx.store[kind]:
        if not visible(ctx, actor, kind, row) or (ids and str(row["id"]) not in ids):
            continue
        if search and not any(
            search in str(row.get(k, "")).casefold()
            for k in ("name", "description", "display_number", "note")
        ):
            continue
        if "status" in q and row.get("status", "").lower() not in q["status"].lower().split(","):
            continue
        if "type" in q and row.get("type") != q["type"]:
            continue
        if "billable" in q and str(row.get("billable")).lower() != q["billable"]:
            continue
        if any(
            k + "_id" in q and str(row.get(k, {}).get("id")) != q[k + "_id"]
            for k in ("client", "responsible_attorney", "matter", "user")
        ):
            continue
        result.append(row)
    return result


def iso_date(raw: Any) -> str:
    try:
        return date.fromisoformat(str(raw)).isoformat()
    except ValueError as exc:
        raise error(422, "Expected an ISO date.") from exc


def reference(ctx: ProviderContext, actor: Person, kind: str, value: Any) -> Record:
    if not isinstance(value, dict) or not isinstance(value.get("id"), int):
        raise error(422, "Expected a reference with an id.")
    row = lookup(ctx, actor, kind, str(value["id"]))
    return {"id": row["id"]}


def matter(ctx: ProviderContext, actor: Person, data: Record, old: Record | None = None) -> Record:
    uid = int(actor.id[1:])
    row = (
        dict(old)
        if old
        else {
            "responsible_attorney": {"id": uid},
            "billable": True,
            "_members": [uid],
            "client_reference": None,
            "open_date": None,
            "close_date": None,
            "pending_date": None,
        }
    )
    for key in ("description", "billable", "client_reference"):
        if key in data:
            row[key] = data[key]
    if not isinstance(row.get("description"), str) or not row["description"].strip():
        raise error(422, "Description can't be blank.")
    if not isinstance(row["billable"], bool):
        raise error(422, "Billable must be a boolean.")
    if "client" in data or not old:
        row["client"] = reference(ctx, actor, "contacts", data.get("client"))
        row["client_id"] = row["client"]["id"]
    if "responsible_attorney" in data:
        row["responsible_attorney"] = reference(ctx, actor, "users", data["responsible_attorney"])
    now = ctx.clock.now()
    dates = {"open": "open_date", "closed": "close_date", "pending": "pending_date"}
    if "status" in data or not old:
        status = str(data.get("status", "open")).lower()
        if status not in dates:
            raise error(422, "Invalid matter status.")
        if row.get("status") != status.title():
            row[dates[status]] = now.date().isoformat()
        row["status"] = status.title()
    for key in dates.values():
        if key in data:
            row[key] = iso_date(data[key]) if data[key] is not None else None
    if not old:
        row["number"] = row["id"] = ctx.ids.sequence("matters", 1001)
    contact = ctx.store["contacts"].get(str(row["client_id"]))
    row["display_number"] = f"{row['number']:05}-{contact['name']}"
    return save(ctx, "matters", row, now)


def time_entry(ctx: ProviderContext, actor: Person, data: Record) -> Record:
    if data.get("type") != "TimeEntry":
        raise error(422, "Expected a TimeEntry.")
    matter_ref = reference(ctx, actor, "matters", data.get("matter"))
    try:
        seconds = float(data["quantity"])
        rate = float(data["price"])
        total = seconds / 3600 * rate
        if min(seconds, rate) < 0 or not math.isfinite(total):
            raise ValueError
    except (ValueError, OverflowError, TypeError, KeyError) as exc:
        raise error(422, "Invalid quantity or price.") from exc
    day = iso_date(data.get("date"))
    return save(
        ctx,
        "activities",
        {
            "id": ctx.ids.sequence("activities", 5001),
            "type": "TimeEntry",
            "matter": matter_ref,
            "user": {"id": int(actor.id[1:])},
            "date": day,
            "note": data.get("note"),
            "quantity": seconds,
            "quantity_in_hours": seconds / 3600,
            "price": rate,
            "total": round(total, 2),
            "on_bill": False,
            "billed": False,
        },
        ctx.clock.now(),
    )
