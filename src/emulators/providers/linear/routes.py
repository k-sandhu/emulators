"""Small, maintainable GraphQL subset used by common Linear clients."""

from __future__ import annotations

import copy
import json
import operator
import re
from typing import Any

from fastapi import FastAPI, Request

from emulators.core.auth import bearer_token
from emulators.core.clock import parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext


def _gql_error(
    message: str, code: str = "BAD_USER_INPUT", *, path: list[str] | None = None
) -> dict[str, Any]:
    value: dict[str, Any] = {"message": message, "extensions": {"code": code}}
    if path:
        value["path"] = path
    return value


def _auth(request: Request, ctx: ProviderContext) -> dict[str, Any]:
    authorization = request.headers.get("authorization", "").strip()
    token = bearer_token(request) or (authorization if authorization and " " not in authorization else None)
    if not token:
        raise EmulatorError(
            401,
            {"errors": [_gql_error("Authentication required", "UNAUTHENTICATED")]},
            headers={"WWW-Authenticate": "Bearer"},
        )
    grant = ctx.tokens.resolve(token)
    user_id = grant.user_id if grant else None
    if grant is None and token.startswith("lin_api_"):
        user_id = token.removeprefix("lin_api_")
    member = next((m for m in ctx.store["members"] if user_id in (m["id"], m.get("_world"))), None)
    if member is None:
        raise EmulatorError(
            401,
            {"errors": [_gql_error("Invalid API key", "UNAUTHENTICATED")]},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return member


def _parse_selection(source: str) -> dict[str, tuple[str, dict[str, Any]]]:
    start = source.find("{")
    if start < 0:
        return {}
    i = start + 1

    def block(pos: int) -> tuple[dict[str, tuple[str, dict[str, Any]]], int]:
        out: dict[str, tuple[str, dict[str, Any]]] = {}
        while pos < len(source):
            while pos < len(source) and (source[pos].isspace() or source[pos] == ","):
                pos += 1
            if pos >= len(source) or source[pos] == "}":
                return out, pos + 1
            match = re.match(r"[_A-Za-z][_0-9A-Za-z]*", source[pos:])
            if not match:
                pos += 1
                continue
            first = match.group(0)
            pos += len(first)
            while pos < len(source) and source[pos].isspace():
                pos += 1
            actual = first
            if pos < len(source) and source[pos] == ":":
                pos += 1
                while pos < len(source) and source[pos].isspace():
                    pos += 1
                alias = first
                match = re.match(r"[_A-Za-z][_0-9A-Za-z]*", source[pos:])
                if not match:
                    continue
                actual, first = match.group(0), alias
                pos += len(actual)
            while pos < len(source) and source[pos].isspace():
                pos += 1
            if pos < len(source) and source[pos] == "(":
                depth = 1
                pos += 1
                while pos < len(source) and depth:
                    depth += source[pos] == "("
                    depth -= source[pos] == ")"
                    pos += 1
            while pos < len(source) and source[pos].isspace():
                pos += 1
            child: dict[str, tuple[str, dict[str, Any]]] = {}
            if pos < len(source) and source[pos] == "{":
                child, pos = block(pos + 1)
            out[first] = (actual, child)
        return out, pos

    parsed, _ = block(i)
    return parsed


def _project(value: Any, selection: dict[str, tuple[str, dict[str, Any]]]) -> Any:
    if isinstance(value, list):
        return [_project(item, selection) for item in value]
    if not isinstance(value, dict) or not selection:
        return copy.deepcopy(value)
    result: dict[str, Any] = {}
    for response_name, (actual, child) in selection.items():
        source_name = actual if actual in value else response_name
        if source_name in value:
            result[response_name] = _project(value[source_name], child)
    return result


def _connection(rows: list[dict[str, Any]], first: int | None, after: str | None) -> dict[str, Any]:
    start = 0
    if after:
        try:
            start = int(after)
        except ValueError as err:
            raise ValueError("Invalid cursor") from err
    if first is not None and (isinstance(first, bool) or not isinstance(first, int)):
        raise ValueError("first must be an integer")
    size = min(max(first or 50, 1), 100)
    page = rows[start : start + size]
    end = start + size < len(rows)
    return {
        "nodes": page,
        "pageInfo": {
            "hasNextPage": end,
            "hasPreviousPage": start > 0,
            "startCursor": str(start) if page else None,
            "endCursor": str(start + len(page)) if page else None,
        },
    }


def _visible(ctx: ProviderContext, member: dict[str, Any], team_id: str) -> bool:
    team = ctx.store["teams"].get(team_id)
    return bool(team and (not team["private"] or member["id"] in team["members"]))


def _input(payload: dict[str, Any], root: str) -> dict[str, Any]:
    variables = payload.get("variables") or {}
    value = variables.get(root)
    if isinstance(value, dict):
        return value
    query = payload.get("query", "")
    match = re.search(rf"{root}\s*:\s*\{{([^}}]*)\}}", query)
    return (
        {} if not match else {k: v.strip(' "') for k, v in re.findall(r"(\w+)\s*:\s*([^,]+)", match.group(1))}
    )


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.post("/graphql")
    async def graphql(request: Request) -> Any:
        member = _auth(request, ctx)
        try:
            payload = await request.json()
        except (ValueError, json.JSONDecodeError) as err:
            raise EmulatorError(400, {"errors": [_gql_error("Malformed JSON", "BAD_REQUEST")]}) from err
        if not isinstance(payload, dict) or not isinstance(payload.get("query"), str):
            raise EmulatorError(400, {"errors": [_gql_error("query is required", "BAD_REQUEST")]})
        query = payload["query"]
        selection = _parse_selection(query)
        mutation = bool(re.search(r"\bmutation\b", query))
        data: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        for response_name, (field, _) in selection.items():
            try:
                if not mutation and field == "viewer":
                    data[response_name] = member
                elif not mutation and field == "team":
                    variables = payload.get("variables") or {}
                    args = {key: variables.get(key) for key in ("id", "key") if key in variables}
                    key = args.get("id") or args.get("key")
                    team = next((t for t in ctx.store["teams"] if key in (t["id"], t["key"])), None)
                    if team is None or not _visible(ctx, member, team["id"]):
                        raise ValueError("Team not found")
                    data[response_name] = team
                elif not mutation and field == "teams":
                    variables = payload.get("variables") or {}
                    args = variables.get("filter", {}) if isinstance(variables, dict) else {}
                    rows = [t for t in ctx.store["teams"] if _visible(ctx, member, t["id"])]
                    if (
                        isinstance(args, dict)
                        and isinstance(args.get("name"), dict)
                        and args["name"].get("contains")
                    ):
                        rows = [t for t in rows if args["name"]["contains"].lower() in t["name"].lower()]
                    data[response_name] = _connection(rows, variables.get("first"), variables.get("after"))
                elif not mutation and field == "issue":
                    variables = payload.get("variables") or {}
                    key = variables.get("id")
                    issue = next((i for i in ctx.store["issues"] if key in (i["id"], i["identifier"])), None)
                    if issue is None or not _visible(ctx, member, issue["team_id"]):
                        raise ValueError("Issue not found")
                    data[response_name] = issue
                elif not mutation and field == "issues":
                    variables = payload.get("variables") or {}
                    rows = [i for i in ctx.store["issues"] if _visible(ctx, member, i["team_id"])]
                    filt = variables.get("filter") if isinstance(variables, dict) else None
                    if isinstance(filt, dict):
                        if isinstance(filt.get("team"), dict) and filt["team"].get("id"):
                            rows = [i for i in rows if i["team_id"] == filt["team"]["id"]]
                        if isinstance(filt.get("title"), dict) and filt["title"].get("contains"):
                            rows = [
                                i for i in rows if filt["title"]["contains"].lower() in i["title"].lower()
                            ]
                        if isinstance(filt.get("completedAt"), dict):
                            ops = {
                                "gt": operator.gt,
                                "gte": operator.ge,
                                "lt": operator.lt,
                                "lte": operator.le,
                                "eq": operator.eq,
                            }
                            for key, value in filt["completedAt"].items():
                                if key not in ops:
                                    raise ValueError("Invalid completion date comparator.")
                                when = parse_instant(value)
                                rows = [
                                    i
                                    for i in rows
                                    if i.get("completedAt")
                                    and ops[key](parse_instant(i["completedAt"]), when)
                                ]
                    data[response_name] = _connection(rows, variables.get("first"), variables.get("after"))
                elif mutation and field == "issueCreate":
                    inp = _input(payload, "input")
                    team_id = inp.get("teamId")
                    team = ctx.store["teams"].get(team_id)
                    if team is None or not _visible(ctx, member, team_id):
                        raise ValueError("Team not found")
                    if not isinstance(inp.get("title"), str) or not inp["title"]:
                        raise ValueError("title is required")
                    new_id = f"iss_{stable_hash('linear-runtime', str(len(ctx.store['issues'].ids()) + 1), length=16)}"
                    issue = {
                        "id": new_id,
                        "identifier": f"{team['key']}-{len(ctx.store['issues'].ids()) + 1}",
                        "title": inp["title"],
                        "description": inp.get("description", ""),
                        "priority": inp.get("priority", 0),
                        "priorityLabel": "No priority",
                        "state": {
                            "id": inp.get("stateId", "state_backlog"),
                            "name": "Backlog",
                            "type": "backlog",
                        },
                        "team": {"id": team["id"], "key": team["key"], "name": team["name"]},
                        "team_id": team["id"],
                        "assignee": ctx.store["members"].get(inp.get("assigneeId")),
                        "creator": member,
                        "createdAt": ctx.clock.now().isoformat().replace("+00:00", "Z"),
                        "updatedAt": ctx.clock.now().isoformat().replace("+00:00", "Z"),
                        "url": f"https://linear.app/{team['key']}/issue/{team['key']}-{new_id[-6:]}",
                        "comments": [],
                        "_world": None,
                    }
                    ctx.store["issues"].put(issue)
                    data[response_name] = {"success": True, "issue": issue, "lastSyncId": None}
                elif mutation and field == "issueUpdate":
                    variables = payload.get("variables") or {}
                    issue_id = variables.get("id")
                    issue = ctx.store["issues"].get(issue_id)
                    inp = _input(payload, "input")
                    if issue is None or not _visible(ctx, member, issue["team_id"]):
                        raise ValueError("Issue not found")
                    for key in ("title", "description", "priority"):
                        if key in inp:
                            issue[key] = inp[key]
                    issue["updatedAt"] = ctx.clock.now().isoformat().replace("+00:00", "Z")
                    data[response_name] = {"success": True, "issue": issue}
                elif mutation and field == "commentCreate":
                    inp = _input(payload, "input")
                    issue = ctx.store["issues"].get(inp.get("issueId"))
                    if issue is None or not _visible(ctx, member, issue["team_id"]):
                        raise ValueError("Issue not found")
                    if not isinstance(inp.get("body"), str) or not inp["body"]:
                        raise ValueError("body is required")
                    comment = {
                        "id": f"com_{stable_hash('linear-comment', str(len(issue['comments']) + 1), issue['id'], length=16)}",
                        "body": inp["body"],
                        "user": member,
                        "createdAt": ctx.clock.now().isoformat().replace("+00:00", "Z"),
                        "issue": issue,
                    }
                    issue["comments"].append(comment)
                    data[response_name] = {"success": True, "comment": comment}
                else:
                    errors.append(
                        _gql_error(
                            f"Unsupported operation field '{field}'",
                            "GRAPHQL_VALIDATION_FAILED",
                            path=[response_name],
                        )
                    )
            except ValueError as exc:
                errors.append(
                    _gql_error(
                        str(exc),
                        "FORBIDDEN" if "not found" in str(exc).lower() else "BAD_USER_INPUT",
                        path=[response_name],
                    )
                )
        projected = _project(data, selection)
        response: dict[str, Any] = {"data": projected}
        if errors:
            response["errors"] = errors
        return response
