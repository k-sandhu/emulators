"""Workspace task search and typeahead apply the same visibility rule as the list and get routes.

Both endpoints answer with one bounded page and no ``next_page``: Asana documents that search
results cannot be paged with offsets and that typeahead is a single size-limited result set.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.auth import Grant
from emulators.core.clock import parse_instant
from emulators.core.provider import ProviderContext
from emulators.providers.asana import common as c

Task = dict[str, Any]
Test = Callable[[Task], bool]

SUBTYPES = ("default_task", "milestone", "approval", "custom")
SORTS = ("due_date", "created_at", "completed_at", "likes", "modified_at", "relevance")
TYPEAHEAD_TYPES = (
    "actor",
    "agent",
    "custom_field",
    "goal",
    "project",
    "project_template",
    "portfolio",
    "tag",
    "task",
    "team",
    "user",
)
LEGACY_TYPEAHEAD_TYPES = ("custom_field", "portfolio", "project", "tag", "task", "user")
# Every documented people filter; assigned_by is validated but cannot be answered (see Known gaps).
PEOPLE_FILTERS = (
    ("assignee", ("any", "not")),
    ("followers", ("any", "not")),
    ("created_by", ("any", "not")),
    ("assigned_by", ("any", "not")),
    ("liked_by", ("not",)),
    ("commented_on_by", ("not",)),
)
PLACE_FILTERS = (
    ("portfolios", ("any",)),
    ("projects", ("any", "not", "all")),
    ("sections", ("any", "not", "all")),
    ("tags", ("any", "not", "all")),
    ("teams", ("any",)),
)
DATE_FIELDS = ("due", "start", "created", "completed", "modified")


def bounded(request: Request, name: str) -> int:
    """Search ``limit`` and typeahead ``count`` share the same 1-100 range and default of 20."""
    raw = request.query_params.get(name)
    if raw is None:
        return 20
    if not re.fullmatch(r"\d{1,3}", raw) or not 1 <= int(raw) <= 100:
        c.invalid(f"{name}: must be between 1 and 100")
    return int(raw)


def listed(request: Request, name: str) -> list[str]:
    """Split a comma-separated filter; an absent or blank parameter is no filter at all."""
    raw = request.query_params.get(name, "")
    return list(dict.fromkeys(item.strip() for item in raw.split(",") if item.strip()))


def people(ctx: ProviderContext, grant: Grant, request: Request, name: str) -> set[str | None]:
    """Resolve user identifiers (``me``, an email or a gid); ``null`` selects unassigned tasks."""
    found: set[str | None] = set()
    for value in listed(request, name):
        if value == "null" and name == "assignee.any":
            found.add(None)
            continue
        if value == "me":
            found.add(c.actor(ctx, grant))
            continue
        match = [u["gid"] for u in ctx.store["users"] if value.lower() in (u["gid"], u["email"].lower())]
        if not match:
            c.invalid(f"{name}: Not a recognized ID: {value}")
        found.add(match[0])
    return found


def places(ctx: ProviderContext, grant: Grant, request: Request, name: str) -> set[str]:
    """Resolve object gids; a filter may only name objects the caller could read directly."""
    collection = name.split(".", 1)[0]
    found: set[str] = set()
    for value in listed(request, name):
        row = ctx.store[collection].get(value) if collection in c.COLLECTIONS else None
        if row is None or row.get("_deleted"):
            c.invalid(f"{name}: Not a recognized ID: {value}")
        if not c.allowed(ctx, grant, row):
            raise c.error(403, "Forbidden")
        found.add(value)
    return found


def moment(task: Task, field: str) -> datetime | None:
    value = task.get(field + "_at")
    return parse_instant(value) if value else None


def day(task: Task, field: str) -> date | None:
    """The calendar day of a date-or-instant field pair, in UTC."""
    if task.get(field + "_on"):
        return date.fromisoformat(task[field + "_on"])
    instant = moment(task, field)
    return instant.date() if instant else None


def matching_tasks(request: Request, ctx: ProviderContext, grant: Grant, workspace: Task) -> list[Task]:
    """Validate every search parameter, then filter and order the tasks the caller can see."""
    query = request.query_params
    for name in query:
        if name.startswith(("custom_fields.", "custom_types.")):
            # Neither custom fields nor custom task types exist here, so no gid can be valid.
            c.invalid(f"{name}: Not a recognized ID: {name.split('.')[1]}")

    rows = [
        task
        for task in ctx.store["tasks"]
        if task["workspace"]["gid"] == workspace["gid"] and c.allowed(ctx, grant, task)
    ]
    by_id = {task["gid"]: task for task in rows}
    readable = {p["gid"]: p for p in ctx.store["projects"] if c.allowed(ctx, grant, p)}
    tests: list[Test] = []

    terms = query.get("text", "").lower().split()

    def name_hits(task: Task) -> int:
        return sum(term in task["name"].lower() for term in terms)

    if terms:
        tests.append(lambda t: all(term in (t["name"] + "\n" + t["notes"]).lower() for term in terms))

    subtype = query.get("resource_subtype")
    if subtype is not None:
        if subtype not in SUBTYPES:
            c.invalid("resource_subtype: must be one of " + ", ".join(SUBTYPES))
        tests.append(lambda t: t["resource_subtype"] == subtype)

    commenters: dict[str, set[str | None]] = {}
    for story in ctx.store["stories"]:
        if not story.get("_deleted") and story.get("resource_subtype") == "comment_added":
            commenters.setdefault(story["target"]["gid"], set()).add(
                (story.get("created_by") or {}).get("gid")
            )
    involved: dict[str, Callable[[Task], set[str | None]]] = {
        "assignee": lambda t: {(t.get("assignee") or {}).get("gid")},
        "followers": lambda t: {u["gid"] for u in t.get("followers", [])},
        "created_by": lambda t: {(t.get("created_by") or {}).get("gid")},
        "liked_by": lambda t: {(like.get("user") or {}).get("gid") for like in t.get("likes", [])},
        "commented_on_by": lambda t: commenters.get(t["gid"], set()),
    }
    for field, operators in PEOPLE_FILTERS:
        for operator in operators:
            wanted = people(ctx, grant, request, f"{field}.{operator}")
            if not wanted or field not in involved:
                continue
            tests.append(
                lambda t, get=involved[field], wanted=wanted, keep=operator == "any": (
                    bool(get(t) & wanted) is keep
                )
            )

    def projects_of(task: Task) -> set[str]:
        """Readable projects of the task and of its ancestors, which subtasks inherit in search."""
        found: set[str] = set()
        seen: set[str] = set()
        node: Task | None = task
        while node and not node.get("_deleted") and node["gid"] not in seen:
            seen.add(node["gid"])
            found.update(ref["gid"] for ref in node["projects"] if ref["gid"] in readable)
            node = ctx.store["tasks"].get((node.get("parent") or {}).get("gid"))
        return found

    located: dict[str, Callable[[Task], set[str | None]]] = {
        "portfolios": lambda t: set(),
        "projects": lambda t: set(projects_of(t)),
        "sections": lambda t: {
            (m.get("section") or {}).get("gid") for m in t["memberships"] if m["project"]["gid"] in readable
        },
        "tags": lambda t: {ref["gid"] for ref in t["tags"]},
        "teams": lambda t: {(readable[pid].get("team") or {}).get("gid") for pid in projects_of(t)},
    }
    for field, operators in PLACE_FILTERS:
        for operator in operators:
            chosen = places(ctx, grant, request, f"{field}.{operator}")
            if not chosen:
                continue
            get = located[field]
            if operator == "all":
                tests.append(lambda t, get=get, chosen=chosen: chosen <= get(t))
            else:
                tests.append(
                    lambda t, get=get, chosen=chosen, keep=operator == "any": bool(get(t) & chosen) is keep
                )

    for field in DATE_FIELDS:
        exact = query.get(field + "_on")
        if exact is not None:
            # The literal ``null`` asks for tasks that have no such date.
            on = None
            if exact != "null":
                c.date_value(exact, field + "_on")
                on = date.fromisoformat(exact)
            tests.append(lambda t, field=field, on=on: day(t, field) == on)
        for suffix, read in (("_on", day), ("_at", moment)):
            for operator in ("before", "after"):
                name = f"{field}{suffix}.{operator}"
                if name not in query or (field, suffix) == ("start", "_at"):
                    continue
                c.date_value(query[name], name, instant=suffix == "_at")
                instant = parse_instant(query[name])
                bound: Any = instant if suffix == "_at" else instant.date()
                tests.append(
                    lambda t, field=field, read=read, bound=bound, earlier=operator == "before": (
                        (value := read(t, field)) is not None
                        and (value < bound if earlier else value > bound)
                    )
                )

    attached = {
        row["parent"]["gid"]
        for row in ctx.store["attachments"]
        if not row.get("_deleted") and row.get("parent")
    }
    blocking = {ref["gid"] for task in rows for ref in task["dependencies"]}
    flags: dict[str, Test] = {
        "completed": lambda t: t["completed"],
        "is_subtask": lambda t: bool(t.get("parent")),
        "has_attachment": lambda t: t["gid"] in attached,
        "is_blocked": lambda t: any(
            not by_id[ref["gid"]]["completed"] for ref in t["dependencies"] if ref["gid"] in by_id
        ),
        "is_blocking": lambda t: not t["completed"] and t["gid"] in blocking,
    }
    for name, check in flags.items():
        expected = c.query_bool(request, name)
        if expected is not None:
            tests.append(lambda t, check=check, expected=expected: bool(check(t)) is expected)

    sort_by = query.get("sort_by", "modified_at")
    if sort_by not in SORTS:
        c.invalid("sort_by: must be one of " + ", ".join(SORTS))
    ascending = c.query_bool(request, "sort_ascending", False)
    keys: dict[str, Callable[[Task], Any]] = {
        "due_date": lambda t: moment(t, "due") or (parse_instant(t["due_on"]) if t.get("due_on") else None),
        "created_at": lambda t: moment(t, "created"),
        "completed_at": lambda t: moment(t, "completed"),
        "likes": lambda t: t.get("num_likes", 0),
        "modified_at": lambda t: moment(t, "modified"),
        "relevance": lambda t: (name_hits(t), moment(t, "modified")),
    }
    key = keys[sort_by]
    found = sorted((task for task in rows if all(test(task) for test in tests)), key=lambda t: t["gid"])
    # Tasks without the sort value trail the result in either direction; gid keeps ties stable.
    dated = sorted((task for task in found if key(task) is not None), key=key, reverse=not ascending)
    return dated + [task for task in found if key(task) is None]


def words(text: str) -> list[str]:
    return [word for word in re.split(r"[\W_]+", text.lower()) if word]


def relevance(row: dict[str, Any], needle: str) -> int | None:
    """Rank a typeahead candidate: whole-name prefix, then word prefixes, then substrings."""
    if not needle:
        return 0
    texts = [row["name"].lower()] + ([row["email"].lower()] if row["resource_type"] == "user" else [])
    tokens = needle.split()
    best: int | None = None
    for text in texts:
        if not all(token in text for token in tokens):
            continue
        if text.startswith(needle):
            rank = 0
        elif all(
            any(word.startswith(part) for word in words(text)) for token in tokens for part in words(token)
        ):
            rank = 1
        else:
            rank = 2
        best = rank if best is None else min(best, rank)
    return best


def candidates(ctx: ProviderContext, grant: Grant, workspace: Task, kind: str) -> list[dict[str, Any]]:
    """Objects of one type that the caller can see, in the default order Asana describes for it."""
    me = c.actor(ctx, grant)
    wid = workspace["gid"]
    if kind in ("user", "actor"):
        # "Most contacted" is approximated by shared project memberships and shared tasks.
        contact: dict[str, int] = {}
        for project in ctx.store["projects"]:
            if not project.get("_deleted") and me in project.get("_members", []):
                for uid in project["_members"]:
                    contact[uid] = contact.get(uid, 0) + 1
        for task in ctx.store["tasks"]:
            if task.get("_deleted"):
                continue
            involved = {(task.get("assignee") or {}).get("gid"), *[u["gid"] for u in task["followers"]]}
            if me in involved:
                for uid in involved - {None}:
                    contact[uid] = contact.get(uid, 0) + 1
        return sorted(
            ctx.store["users"], key=lambda u: (-contact.get(u["gid"], 0), u["name"].lower(), u["gid"])
        )
    if kind == "project":
        rows = [p for p in ctx.store["projects"] if p["workspace"]["gid"] == wid and c.allowed(ctx, grant, p)]
        rows.sort(key=lambda p: p["gid"])
        rows.sort(key=lambda p: parse_instant(p["modified_at"]), reverse=True)
        return sorted(rows, key=lambda p: me not in p.get("_members", []))
    if kind == "task":
        rows = [t for t in ctx.store["tasks"] if t["workspace"]["gid"] == wid and c.allowed(ctx, grant, t)]
        rows.sort(key=lambda t: t["gid"])
        rows.sort(key=lambda t: parse_instant(t["modified_at"]), reverse=True)
        return sorted(rows, key=lambda t: me not in {u["gid"] for u in t["followers"]})
    if kind == "tag":
        rows = [t for t in ctx.store["tags"] if t["workspace"]["gid"] == wid and c.allowed(ctx, grant, t)]
        return sorted(rows, key=lambda t: (t["name"].lower(), t["gid"]))
    if kind == "team":
        rows = [t for t in ctx.store["teams"] if t["organization"]["gid"] == wid and c.allowed(ctx, grant, t)]
        return sorted(rows, key=lambda t: (t["name"].lower(), t["gid"]))
    # Agents, custom fields, goals, portfolios and project templates are not modelled: none exist.
    return []


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get(c.BASE + "/workspaces/{workspace_gid}/tasks/search")
    async def search_tasks(workspace_gid: str, request: Request) -> dict[str, Any]:
        grant = c.principal(request, ctx, "tasks:read")
        workspace = c.require(ctx, grant, "workspaces", workspace_gid)
        if getattr(request.state, "usage_plan", None) == "free":
            raise c.error(402, "Task search requires premium access.")
        limit = bounded(request, "limit")
        rows = matching_tasks(request, ctx, grant, workspace)
        return {"data": [c.render(request, ctx, grant, row, brief=True) for row in rows[:limit]]}

    @app.get(c.BASE + "/workspaces/{workspace_gid}/typeahead")
    async def typeahead(workspace_gid: str, request: Request) -> dict[str, Any]:
        grant = c.principal(request, ctx, "workspaces.typeahead:read")
        workspace = c.require(ctx, grant, "workspaces", workspace_gid)
        query = request.query_params
        kind = query.get("resource_type")
        if kind is not None:
            if kind not in TYPEAHEAD_TYPES:
                c.invalid("resource_type: must be one of " + ", ".join(TYPEAHEAD_TYPES))
        else:
            kind = query.get("type")
            if kind is None:
                c.invalid("resource_type: Missing input")
            if kind not in LEGACY_TYPEAHEAD_TYPES:
                c.invalid("type: must be one of " + ", ".join(LEGACY_TYPEAHEAD_TYPES))
        count = bounded(request, "count")
        needle = " ".join(query.get("query", "").lower().split())
        ranked = [
            (rank, row)
            for row in candidates(ctx, grant, workspace, kind)
            if (rank := relevance(row, needle)) is not None
        ]
        ranked.sort(key=lambda item: item[0])
        return {"data": [c.render(request, ctx, grant, row, brief=True) for _, row in ranked[:count]]}
