"""Project deterministic Linear teams, users, issues and comments from World."""

from __future__ import annotations

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext


def _id(kind: str, value: str) -> str:
    return f"{kind}_{stable_hash('linear', kind, value, length=16)}"


def seed(ctx: ProviderContext) -> None:
    world = ctx.world
    for person in world.active_employees:
        ctx.store["members"].put(
            {
                "id": _id("usr", person.id),
                "name": person.display_name,
                "displayName": person.display_name,
                "email": person.email,
                "avatarUrl": None,
                "admin": person.is_admin,
                "active": True,
                "timezone": person.timezone,
                "_world": person.id,
            }
        )
    for team in world.teams:
        ctx.store["teams"].put(
            {
                "id": _id("team", team.id),
                "key": "HAL" + team.id[:3].upper(),
                "name": team.name,
                "description": team.description,
                "private": team.visibility != "Public",
                "color": "#5E6AD2",
                "icon": None,
                "members": [
                    _id("usr", p) for p in team.member_ids if ctx.store["members"].get(_id("usr", p))
                ],
                "_world": team.id,
            }
        )
    fallback = next(iter(ctx.store["teams"]), None)
    for case in world.cases:
        team_world = next((t.id for t in world.teams if case.owner_id in t.member_ids), None)
        team = (
            ctx.store["teams"].get(_id("team", team_world or (fallback or {}).get("_world", ""))) or fallback
        )
        if team is None:
            continue
        issue_id = _id("issue", case.id)
        created = isoformat_z(case.created)
        issue = {
            "id": issue_id,
            "identifier": f"{team['key']}-{int(stable_hash('linear-number', case.id, length=6), 16) % 9000 + 1000}",
            "title": case.subject,
            "description": case.description,
            "priority": {"Low": 3, "Medium": 2, "High": 1}.get(case.priority, 0),
            "priorityLabel": case.priority,
            "state": {
                "id": _id("state", case.status),
                "name": case.status,
                "type": "completed" if case.closed else "started" if case.status == "Working" else "backlog",
            },
            "team": {"id": team["id"], "key": team["key"], "name": team["name"]},
            "team_id": team["id"],
            "assignee": ctx.store["members"].get(_id("usr", case.owner_id)),
            "creator": ctx.store["members"].get(_id("usr", case.contact_id))
            or ctx.store["members"].get(_id("usr", case.owner_id)),
            "createdAt": created,
            "completedAt": isoformat_z(case.closed) if case.closed else None,
            "updatedAt": isoformat_z(case.closed) if case.closed else created,
            "url": f"https://linear.app/{team['key']}/issue/{team['key']}-{issue_id[-6:]}",
            "comments": [],
            "_world": case.id,
        }
        ctx.store["issues"].put(issue)
    viewer = ctx.store["members"].get(_id("usr", world.active_employees[0].id))
    ctx.store.meta["viewer_id"] = viewer["id"] if viewer else None
