"""Shared helpers for Figma auth, fail-closed ACLs, wire envelopes, and node trees."""

from __future__ import annotations

import copy
from typing import Any

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, url_for_host
from emulators.core.store import Record

DEFAULT_PAT = "figd_halcyon_local"
DEFAULT_PAT_USER = "p035"  # Arjun Mehta (Director of Technology, admin)


def figma_error(status: int, message: str) -> EmulatorError:
    """Raise a Figma-shaped error envelope: ``{"status": <int>, "err": <str>}``."""
    return EmulatorError(status, {"status": status, "err": message})


def resolve_user(ctx: ProviderContext, identifier: str | None) -> Record | None:
    """Resolve a seeded Figma user by Figma id, world person id, email, or username."""
    if not identifier:
        return None
    needle = str(identifier).strip()
    lower = needle.lower()
    for user in ctx.store["users"]:
        if (
            user["id"] == needle
            or user["world_id"] == needle
            or user["email"].lower() == lower
            or user["username"].lower() == lower
        ):
            return user
    return None


def authenticate(request: Request, ctx: ProviderContext) -> Record:
    """Authenticate via ``X-Figma-Token`` PAT or ``Authorization: Bearer <token>``.

    Real Figma returns HTTP 403 with ``{"status": 403, "err": "Invalid token"}`` when
    credentials are missing, expired, or invalid.
    """
    pat = request.headers.get("x-figma-token")
    if pat is not None:
        pat = pat.strip()
        expected = ctx.setting("TOKEN", DEFAULT_PAT)
        if pat and expected and pat == expected:
            user = resolve_user(ctx, DEFAULT_PAT_USER)
            if user is not None:
                return user
        grant = ctx.tokens.resolve(pat) if pat else None
        if grant is not None:
            target = DEFAULT_PAT_USER if (grant.app_only and not grant.user_id) else grant.user_id
            user = resolve_user(ctx, target)
            if user is not None:
                return user
        raise figma_error(403, "Invalid token")

    token = bearer_token(request)
    if not token:
        raise figma_error(403, "Invalid token")

    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise figma_error(403, "Invalid token")

    target = DEFAULT_PAT_USER if (grant.app_only and not grant.user_id) else grant.user_id
    user = resolve_user(ctx, target)
    if user is None:
        raise figma_error(403, "Invalid token")
    return user


def _in_members(user: Record, members: Any) -> bool:
    if not isinstance(members, list):
        return False
    return user["world_id"] in members or user["id"] in members


def can_access_team(user: Record, team: Record | None) -> bool:
    """Fail-closed team membership check."""
    if team is None:
        return False
    return _in_members(user, team.get("member_ids"))


def can_access_project(user: Record, project: Record | None, team: Record | None) -> bool:
    """Fail-closed project ACL: requires team membership plus explicit project membership if set."""
    if project is None or not can_access_team(user, team):
        return False
    project_members = project.get("member_ids")
    if project_members is not None:
        return _in_members(user, project_members)
    return True


def can_access_file(
    user: Record, file_rec: Record | None, project: Record | None, team: Record | None
) -> bool:
    """Fail-closed file ACL: inherits project ACL plus optional ``restricted_members``."""
    if file_rec is None or not can_access_project(user, project, team):
        return False
    restricted = file_rec.get("restricted_members")
    if restricted is not None:
        return _in_members(user, restricted)
    return True


def require_team_access(ctx: ProviderContext, user: Record, team_id: str) -> Record:
    team = ctx.store["teams"].get(team_id)
    if team is None:
        raise figma_error(404, "Not found")
    if not can_access_team(user, team):
        raise figma_error(403, "Forbidden")
    return team


def require_project_access(ctx: ProviderContext, user: Record, project_id: str) -> tuple[Record, Record]:
    project = ctx.store["projects"].get(project_id)
    if project is None:
        raise figma_error(404, "Not found")
    team = ctx.store["teams"].get(project.get("team_id"))
    if team is None or not can_access_project(user, project, team):
        raise figma_error(403, "Forbidden")
    return project, team


def require_file_access(ctx: ProviderContext, user: Record, file_key: str) -> tuple[Record, Record, Record]:
    file_rec = ctx.store["files"].get(file_key)
    if file_rec is None:
        raise figma_error(404, "Not found")
    project = ctx.store["projects"].get(file_rec.get("project_id"))
    team = ctx.store["teams"].get(project.get("team_id")) if project else None
    if project is None or team is None or not can_access_file(user, file_rec, project, team):
        raise figma_error(403, "Forbidden")
    return file_rec, project, team


def file_role(user: Record, file_rec: Record, project: Record) -> str:
    if user["world_id"] == file_rec.get("owner_world_id") or user.get("is_admin"):
        return "owner"
    if project.get("view_only"):
        return "viewer"
    return "editor"


def user_profile(request: Request, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    """Full ``/v1/me`` user object."""
    return {
        "id": user["id"],
        "email": user["email"],
        "handle": user["handle"],
        "img_url": url_for_host(request, ctx, "www.figma.com", f"/avatars/{user['username']}.png"),
    }


def user_summary(request: Request, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    """Embedded user summary used in comments, versions, and file metadata."""
    return {
        "id": user["id"],
        "handle": user["handle"],
        "img_url": url_for_host(request, ctx, "www.figma.com", f"/avatars/{user['username']}.png"),
    }


def thumbnail_url(request: Request, ctx: ProviderContext, file_key: str) -> str:
    return url_for_host(request, ctx, "api.figma.com", f"/v1/files/{file_key}/thumbnail")


def prune_node(node: dict[str, Any], depth: int | None) -> dict[str, Any]:
    """Return a deep copy of ``node`` pruned to ``depth`` levels below it.

    Matches Figma REST API semantics: ``depth=1`` on ``DOCUMENT`` includes ``CANVAS``
    pages without their children; ``depth=2`` includes top-level ``FRAME`` nodes without
    their children.
    """
    if depth is None:
        return copy.deepcopy(node)
    if depth <= 0:
        # Containers retain the required array at the cut-off, with no descendants.
        return {k: [] if k == "children" else copy.deepcopy(v) for k, v in node.items()}
    out: dict[str, Any] = {}
    for k, v in node.items():
        if k == "children" and isinstance(v, list):
            out["children"] = [prune_node(child, depth - 1) for child in v]
        else:
            out[k] = copy.deepcopy(v)
    return out


def index_nodes(
    node: dict[str, Any], out: dict[str, dict[str, Any]] | None = None
) -> dict[str, dict[str, Any]]:
    """Build a ``node_id -> node`` lookup map across a document tree."""
    result = {} if out is None else out
    node_id = node.get("id")
    if isinstance(node_id, str):
        result[node_id] = node
    for child in node.get("children") or []:
        if isinstance(child, dict):
            index_nodes(child, result)
    return result


def collect_node_ids(node: dict[str, Any]) -> set[str]:
    return set(index_nodes(node).keys())


def filter_tree_by_ids(node: dict[str, Any], target_ids: set[str]) -> dict[str, Any] | None:
    """Keep only branches of ``node`` that contain at least one id in ``target_ids``."""
    if node.get("id") in target_ids:
        return copy.deepcopy(node)
    children = node.get("children")
    if not isinstance(children, list):
        return None
    kept = [
        filtered
        for child in children
        if isinstance(child, dict) and (filtered := filter_tree_by_ids(child, target_ids)) is not None
    ]
    if not kept:
        return None
    out = {k: copy.deepcopy(v) for k, v in node.items() if k != "children"}
    out["children"] = kept
    return out
