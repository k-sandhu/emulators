"""GitLab REST API v4 group and project routes with strict visibility & role ACLs."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.gitlab import common as c


def _sorted_members(
    request: Request,
    ctx: ProviderContext,
    member_map: dict[str, int],
    *,
    query: str = "",
) -> list[dict[str, Any]]:
    needle = query.strip().lower()
    entries: list[tuple[int, dict[str, Any]]] = []
    for uid, level in member_map.items():
        user = ctx.store["users"].get(str(uid))
        if user is None:
            continue
        if needle and needle not in user["username"].lower() and needle not in user["name"].lower():
            continue
        entries.append((int(user["id"]), c.serialize_member(request, ctx, user, level)))
    entries.sort(key=lambda item: item[0])
    return [item[1] for item in entries]


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Groups ----------------------------------------------------------------

    @app.get("/api/v4/groups")
    async def list_groups(request: Request, response: Response) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        q = request.query_params
        search = (q.get("search") or "").strip().lower()
        vis = (q.get("visibility") or "").strip().lower()
        owned = c.parse_bool(q.get("owned"), default=False)
        min_access = int(q["min_access_level"]) if q.get("min_access_level") else 0

        groups: list[Record] = []
        for g in ctx.store["groups"]:
            if not c.can_view_group(ctx, g, viewer):
                continue
            if vis and g.get("visibility") != vis:
                continue
            if search and search not in g["name"].lower() and search not in g["full_path"].lower():
                continue
            level = c.effective_group_access(ctx, g, viewer)
            if owned and level < c.OWNER_ACCESS:
                continue
            if min_access and level < min_access:
                continue
            groups.append(g)

        order_by = q.get("order_by", "name")
        reverse = q.get("sort", "asc").lower() == "desc"
        if order_by == "id":
            groups.sort(key=lambda item: int(item["id"]), reverse=reverse)
        elif order_by == "path":
            groups.sort(key=lambda item: item["full_path"].lower(), reverse=reverse)
        else:
            groups.sort(key=lambda item: item["name"].lower(), reverse=reverse)

        page_items = c.paginate(request, response, groups)
        return [c.serialize_group(request, ctx, g) for g in page_items]

    @app.post("/api/v4/groups")
    async def create_group(request: Request) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        payload = await c.read_payload(request)
        name = str(payload.get("name") or "").strip()
        path = str(payload.get("path") or "").strip()
        if not name or not path:
            raise c.gl_error(400, "name and path are required")

        visibility = str(payload.get("visibility") or "private").lower()
        if visibility not in c.VALID_VISIBILITIES:
            raise c.gl_error(400, f"Invalid visibility '{visibility}'")

        parent_id = payload.get("parent_id")
        parent: Record | None = None
        if parent_id is not None and str(parent_id).strip():
            parent = c.require_group(ctx, str(parent_id), user, min_access=c.MAINTAINER_ACCESS)
            full_path = f"{parent['full_path']}/{path}"
            full_name = f"{parent['full_name']} / {name}"
        else:
            full_path = path
            full_name = name

        for existing in ctx.store["groups"]:
            if existing["full_path"].lower() == full_path.lower():
                raise c.gl_error(400, f"Group path '{full_path}' has already been taken")

        gid = c.next_seq(ctx, "group_id", start=20)
        now = c.stamp(ctx)
        group: Record = {
            "id": str(gid),
            "name": name,
            "full_name": full_name,
            "path": path,
            "full_path": full_path,
            "description": str(payload.get("description") or ""),
            "visibility": visibility,
            "parent_id": int(parent["id"]) if parent else None,
            "created_at": now,
            "members": {str(user["id"]): c.OWNER_ACCESS},
        }
        ctx.store["groups"].put(group)
        return JSONResponse(c.serialize_group(request, ctx, group), status_code=201)

    @app.get("/api/v4/groups/{group_id}")
    async def get_group(request: Request, group_id: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        group = c.require_group(ctx, group_id, viewer)
        data = c.serialize_group(request, ctx, group)
        data["projects"] = [
            c.serialize_project(request, ctx, p, viewer)
            for p in ctx.store["projects"]
            if p.get("namespace_kind") == "group"
            and int(p["namespace_id"]) == int(group["id"])
            and c.can_view_project(ctx, p, viewer)
        ]
        return data

    @app.get("/api/v4/groups/{group_id}/members")
    async def list_group_members(request: Request, response: Response, group_id: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        group = c.require_group(ctx, group_id, viewer)
        members = _sorted_members(
            request, ctx, dict(group.get("members", {})), query=request.query_params.get("query", "")
        )
        return c.paginate(request, response, members)

    @app.get("/api/v4/groups/{group_id}/members/all")
    async def list_group_members_all(
        request: Request, response: Response, group_id: str
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        group = c.require_group(ctx, group_id, viewer)
        merged: dict[str, int] = {}
        for g in c.group_chain(ctx, group):
            for uid, level in g.get("members", {}).items():
                merged[uid] = max(merged.get(uid, 0), int(level))
        members = _sorted_members(request, ctx, merged, query=request.query_params.get("query", ""))
        return c.paginate(request, response, members)

    @app.get("/api/v4/groups/{group_id}/projects")
    async def list_group_projects(
        request: Request, response: Response, group_id: str
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        group = c.require_group(ctx, group_id, viewer)
        q = request.query_params
        include_subgroups = c.parse_bool(q.get("include_subgroups"), default=False)
        search = (q.get("search") or "").strip().lower()
        vis = (q.get("visibility") or "").strip().lower()

        target_group_ids = {int(group["id"])}
        if include_subgroups:
            prefix = group["full_path"].lower() + "/"
            for g in ctx.store["groups"]:
                if g["full_path"].lower().startswith(prefix) and c.can_view_group(ctx, g, viewer):
                    target_group_ids.add(int(g["id"]))

        projects: list[Record] = []
        for p in ctx.store["projects"]:
            if p.get("namespace_kind") != "group" or int(p["namespace_id"]) not in target_group_ids:
                continue
            if not c.can_view_project(ctx, p, viewer):
                continue
            if vis and p.get("visibility") != vis:
                continue
            if (
                search
                and search not in p["name"].lower()
                and search not in p["path_with_namespace"].lower()
                and search not in p.get("description", "").lower()
            ):
                continue
            projects.append(p)

        projects.sort(key=lambda item: int(item["id"]))
        page_items = c.paginate(request, response, projects)
        return [c.serialize_project(request, ctx, p, viewer) for p in page_items]

    # -- Projects --------------------------------------------------------------

    @app.get("/api/v4/projects")
    async def list_projects(request: Request, response: Response) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        q = request.query_params
        search = (q.get("search") or "").strip().lower()
        vis = (q.get("visibility") or "").strip().lower()
        membership = c.parse_bool(q.get("membership"), default=False)
        owned = c.parse_bool(q.get("owned"), default=False)
        archived_raw = q.get("archived")
        min_access = int(q["min_access_level"]) if q.get("min_access_level") else 0

        projects: list[Record] = []
        for p in ctx.store["projects"]:
            if not c.can_view_project(ctx, p, viewer):
                continue
            if vis and p.get("visibility") != vis:
                continue
            if archived_raw is not None and bool(p.get("archived", False)) != c.parse_bool(archived_raw):
                continue
            level = c.effective_project_access(ctx, p, viewer)
            if membership and level < c.GUEST_ACCESS:
                continue
            if owned and level < c.OWNER_ACCESS:
                continue
            if min_access and level < min_access:
                continue
            if (
                search
                and search not in p["name"].lower()
                and search not in p["path_with_namespace"].lower()
                and search not in p.get("description", "").lower()
            ):
                continue
            projects.append(p)

        order_by = q.get("order_by", "id")
        reverse = q.get("sort", "asc").lower() == "desc"
        if order_by == "name":
            projects.sort(key=lambda item: item["name"].lower(), reverse=reverse)
        elif order_by == "last_activity_at":
            projects.sort(key=lambda item: item["updated_at"], reverse=reverse)
        else:
            projects.sort(key=lambda item: int(item["id"]), reverse=reverse)

        page_items = c.paginate(request, response, projects)
        return [c.serialize_project(request, ctx, p, viewer) for p in page_items]

    @app.post("/api/v4/projects")
    async def create_project(request: Request) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        payload = await c.read_payload(request)
        name = str(payload.get("name") or payload.get("path") or "").strip()
        if not name:
            raise c.gl_error(400, "name is required")
        path = str(payload.get("path") or c.slugify(name)).strip()

        visibility = str(payload.get("visibility") or "private").lower()
        if visibility not in c.VALID_VISIBILITIES:
            raise c.gl_error(400, f"Invalid visibility '{visibility}'")

        ns_id_raw = payload.get("namespace_id")
        if ns_id_raw is not None and str(ns_id_raw).strip():
            group = c.require_group(ctx, str(ns_id_raw), user, min_access=c.DEVELOPER_ACCESS)
            ns_id = int(group["id"])
            ns_kind = "group"
            ns_path = group["full_path"]
        else:
            ns_id = int(user["id"])
            ns_kind = "user"
            ns_path = user["username"]

        full_path = f"{ns_path}/{path}"
        for existing in ctx.store["projects"]:
            if existing["path_with_namespace"].lower() == full_path.lower():
                raise c.gl_error(400, f"Project '{full_path}' already exists")

        pid = c.next_seq(ctx, "project_id", start=1010)
        now = c.stamp(ctx)
        default_branch = str(payload.get("default_branch") or "main").strip() or "main"
        project: Record = {
            "id": str(pid),
            "name": name,
            "path": path,
            "path_with_namespace": full_path,
            "namespace_id": ns_id,
            "namespace_kind": ns_kind,
            "namespace_path": ns_path,
            "description": str(payload.get("description") or ""),
            "visibility": visibility,
            "default_branch": default_branch,
            "protected_branches": [default_branch],
            "topics": c.parse_labels(payload.get("topics") or payload.get("tag_list")),
            "star_count": 0,
            "forks_count": 0,
            "archived": False,
            "issues_enabled": True,
            "merge_requests_enabled": True,
            "wiki_enabled": True,
            "members": {str(user["id"]): c.OWNER_ACCESS},
            "branches": {},
            "created_at": now,
            "updated_at": now,
        }
        ctx.store["projects"].put(project)

        if c.parse_bool(payload.get("initialize_with_readme"), default=False):
            readme = f"# {name}\n\n{project['description']}\n".encode()
            blob_sha, _ = c.put_blob(ctx, readme)
            commit = c.create_commit(
                ctx,
                project,
                tree={"README.md": blob_sha},
                parents=[],
                author=user,
                message="Initial commit",
                timestamp=now,
            )
            project["branches"][default_branch] = commit["sha"]

        return JSONResponse(c.serialize_project(request, ctx, project, user), status_code=201)

    @app.get("/api/v4/projects/{project_id}")
    async def get_project(request: Request, project_id: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        return c.serialize_project(request, ctx, project, viewer)

    @app.get("/api/v4/projects/{project_id}/members")
    async def list_project_members(
        request: Request, response: Response, project_id: str
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        members = _sorted_members(
            request, ctx, dict(project.get("members", {})), query=request.query_params.get("query", "")
        )
        return c.paginate(request, response, members)

    @app.get("/api/v4/projects/{project_id}/members/all")
    async def list_project_members_all(
        request: Request, response: Response, project_id: str
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        merged: dict[str, int] = {str(k): int(v) for k, v in project.get("members", {}).items()}
        if project.get("namespace_kind") == "group":
            grp = ctx.store["groups"].get(str(project["namespace_id"]))
            if grp is not None:
                for g in c.group_chain(ctx, grp):
                    for uid, level in g.get("members", {}).items():
                        merged[uid] = max(merged.get(uid, 0), int(level))
        members = _sorted_members(request, ctx, merged, query=request.query_params.get("query", ""))
        return c.paginate(request, response, members)
