"""GitLab REST API v4 issues, merge requests, notes/discussions, wikis, webhooks, and search."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.gitlab import common as c
from emulators.providers.gitlab.repository import push_hook_payload


def _find_issue(ctx: ProviderContext, project_id: int, iid: int) -> Record | None:
    for issue in ctx.store["issues"]:
        if int(issue["project_id"]) == project_id and int(issue["iid"]) == iid:
            return issue
    return None


def _find_mr(ctx: ProviderContext, project_id: int, iid: int) -> Record | None:
    for mr in ctx.store["merge_requests"]:
        if int(mr["project_id"]) == project_id and int(mr["iid"]) == iid:
            return mr
    return None


def _list_notes(ctx: ProviderContext, project_id: int, noteable_type: str, noteable_iid: int) -> list[Record]:
    notes = [
        n
        for n in ctx.store["notes"]
        if int(n["project_id"]) == project_id
        and n["noteable_type"] == noteable_type
        and int(n["noteable_iid"]) == noteable_iid
    ]
    notes.sort(key=lambda item: (item["created_at"], int(item["id"])))
    return notes


def _create_note(
    ctx: ProviderContext,
    *,
    project: Record,
    user: Record,
    noteable_type: str,
    noteable_id: int,
    noteable_iid: int,
    body: str,
    discussion_id: str | None = None,
    as_discussion: bool = False,
) -> Record:
    nid = c.next_seq(ctx, "note_id", start=7100)
    now = c.stamp(ctx)
    disc_id = discussion_id or stable_hash("disc", project["id"], noteable_type, noteable_iid, nid, length=40)
    note: Record = {
        "id": str(nid),
        "discussion_id": disc_id,
        "type": "DiscussionNote" if (as_discussion or discussion_id) else None,
        "body": body,
        "author_id": int(user["id"]),
        "project_id": int(project["id"]),
        "noteable_type": noteable_type,
        "noteable_id": int(noteable_id),
        "noteable_iid": int(noteable_iid),
        "system": False,
        "resolvable": bool(as_discussion or discussion_id),
        "confidential": False,
        "internal": False,
        "created_at": now,
        "updated_at": now,
    }
    ctx.store["notes"].put(note)
    return note


def _find_wiki(ctx: ProviderContext, project_id: int, raw_slug: str) -> Record | None:
    slug = c.decode_path_id(raw_slug)
    direct = ctx.store["wikis"].get(f"{project_id}:{slug}")
    if direct is not None:
        return direct
    lower = slug.lower()
    for wiki in ctx.store["wikis"]:
        if int(wiki["project_id"]) == project_id and wiki["slug"].lower() == lower:
            return wiki
    return None


def _search_in_projects(
    request: Request,
    ctx: ProviderContext,
    projects: list[Record],
    viewer: Record | None,
    scope: str,
    query: str,
) -> list[dict[str, Any]]:
    needle = query.strip().lower()
    if scope == "projects":
        matched = [
            p
            for p in projects
            if not needle
            or needle in p["name"].lower()
            or needle in p["path_with_namespace"].lower()
            or needle in p.get("description", "").lower()
            or any(needle in t.lower() for t in p.get("topics", []))
        ]
        matched.sort(key=lambda item: int(item["id"]))
        return [c.serialize_project(request, ctx, p, viewer) for p in matched]

    project_map = {int(p["id"]): p for p in projects}
    if scope == "issues":
        items = [
            issue
            for issue in ctx.store["issues"]
            if int(issue["project_id"]) in project_map
            and (
                not needle
                or needle in issue["title"].lower()
                or needle in issue.get("description", "").lower()
            )
        ]
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return [c.serialize_issue(request, ctx, project_map[int(i["project_id"])], i) for i in items]

    if scope == "merge_requests":
        readable_ids = {pid for pid, proj in project_map.items() if c.can_read_repository(ctx, proj, viewer)}
        items = [
            mr
            for mr in ctx.store["merge_requests"]
            if int(mr["project_id"]) in readable_ids
            and (not needle or needle in mr["title"].lower() or needle in mr.get("description", "").lower())
        ]
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return [c.serialize_merge_request(request, ctx, project_map[int(m["project_id"])], m) for m in items]

    if scope == "blobs":
        results: list[dict[str, Any]] = []
        for proj in sorted(projects, key=lambda item: int(item["id"])):
            if not c.can_read_repository(ctx, proj, viewer):
                continue
            ref = proj["default_branch"]
            _, tip = c.resolve_ref_commit(ctx, proj, ref)
            if tip is None:
                continue
            for fpath, blob_sha in sorted(tip["tree"].items()):
                raw = c.get_blob_bytes(ctx, blob_sha)
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if needle and needle not in fpath.lower() and needle not in text.lower():
                    continue
                startline = 1
                snippet = text[:400]
                if needle:
                    for idx, line in enumerate(text.splitlines(), start=1):
                        if needle in line.lower():
                            startline = idx
                            lines = text.splitlines()
                            snippet = "\n".join(lines[max(0, idx - 2) : idx + 3])
                            break
                basename = fpath.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                results.append(
                    {
                        "basename": basename,
                        "data": snippet,
                        "path": fpath,
                        "filename": fpath,
                        "id": blob_sha,
                        "ref": ref,
                        "startline": startline,
                        "project_id": int(proj["id"]),
                    }
                )
        return results

    raise c.gl_error(400, f"Unsupported search scope '{scope}'")


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Issues ----------------------------------------------------------------

    @app.get("/api/v4/projects/{project_id}/issues")
    async def list_issues(request: Request, response: Response, project_id: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        pid = int(project["id"])
        q = request.query_params
        state = (q.get("state") or "all").lower()
        labels = [lbl.lower() for lbl in c.parse_labels(q.get("labels"))]
        author_username = (q.get("author_username") or "").strip().lower()
        assignee_username = (q.get("assignee_username") or "").strip().lower()
        search = (q.get("search") or "").strip().lower()
        iids_raw = q.getlist("iids[]") or q.getlist("iids")
        iids = {int(v) for v in iids_raw if v.isdigit()} if iids_raw else None

        issues: list[Record] = []
        for issue in ctx.store["issues"]:
            if int(issue["project_id"]) != pid:
                continue
            if state != "all" and issue["state"] != state:
                continue
            if iids is not None and int(issue["iid"]) not in iids:
                continue
            if labels:
                issue_labels = {lbl.lower() for lbl in issue.get("labels", [])}
                if not all(lbl in issue_labels for lbl in labels):
                    continue
            if author_username:
                author = ctx.store["users"].get(str(issue["author_id"]))
                if author is None or author["username"].lower() != author_username:
                    continue
            if assignee_username:
                assigned_names = {
                    (ctx.store["users"].get(str(uid)) or {}).get("username", "").lower()
                    for uid in issue.get("assignee_ids", [])
                }
                if assignee_username not in assigned_names:
                    continue
            if search and (
                search not in issue["title"].lower() and search not in issue.get("description", "").lower()
            ):
                continue
            issues.append(issue)

        reverse = q.get("sort", "desc").lower() != "asc"
        order_by = q.get("order_by", "created_at")
        if order_by == "updated_at":
            issues.sort(key=lambda item: item["updated_at"], reverse=reverse)
        else:
            issues.sort(key=lambda item: (item["created_at"], int(item["iid"])), reverse=reverse)

        page_items = c.paginate(request, response, issues)
        return [c.serialize_issue(request, ctx, project, i) for i in page_items]

    @app.post("/api/v4/projects/{project_id}/issues")
    async def create_issue(request: Request, project_id: str) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user)
        payload = await c.read_payload(request)
        title = str(payload.get("title") or "").strip()
        if not title:
            raise c.gl_error(400, "title is required")

        pid = int(project["id"])
        iid = c.next_seq(ctx, f"issue_iid:{pid}", start=1)
        gid = c.next_seq(ctx, "issue_id", start=5100)
        now = c.stamp(ctx)
        assignee_ids = c.parse_int_list(payload.get("assignee_ids") or payload.get("assignee_id"))
        issue: Record = {
            "id": str(gid),
            "iid": iid,
            "project_id": pid,
            "title": title,
            "description": str(payload.get("description") or ""),
            "state": "opened",
            "author_id": int(user["id"]),
            "assignee_ids": assignee_ids,
            "labels": c.parse_labels(payload.get("labels")),
            "confidential": c.parse_bool(payload.get("confidential"), default=False),
            "due_date": payload.get("due_date"),
            "created_at": now,
            "updated_at": now,
            "closed_at": None,
            "closed_by_id": None,
        }
        ctx.store["issues"].put(issue)
        project["updated_at"] = now
        wire = c.serialize_issue(request, ctx, project, issue)
        await c.emit_event(
            ctx,
            project,
            "issue",
            {
                "object_kind": "issue",
                "event_type": "issue",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": pid, "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": "open"},
            },
        )
        return JSONResponse(wire, status_code=201)

    @app.get("/api/v4/projects/{project_id}/issues/{iid}")
    async def get_issue(request: Request, project_id: str, iid: int) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        return c.serialize_issue(request, ctx, project, issue)

    @app.put("/api/v4/projects/{project_id}/issues/{iid}")
    async def update_issue(request: Request, project_id: str, iid: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        access = c.effective_project_access(ctx, project, user)
        if access < c.REPORTER_ACCESS and int(issue["author_id"]) != int(user["id"]):
            raise c.gl_error(403, "403 Forbidden")

        payload = await c.read_payload(request)
        now = c.stamp(ctx)
        action = "update"
        if "title" in payload and str(payload["title"]).strip():
            issue["title"] = str(payload["title"]).strip()
        if "description" in payload:
            issue["description"] = str(payload["description"] or "")
        if "labels" in payload:
            issue["labels"] = c.parse_labels(payload["labels"])
        if "add_labels" in payload:
            existing = list(issue.get("labels", []))
            for lbl in c.parse_labels(payload["add_labels"]):
                if lbl not in existing:
                    existing.append(lbl)
            issue["labels"] = existing
        if "remove_labels" in payload:
            to_drop = {lbl.lower() for lbl in c.parse_labels(payload["remove_labels"])}
            issue["labels"] = [lbl for lbl in issue.get("labels", []) if lbl.lower() not in to_drop]
        if "assignee_ids" in payload or "assignee_id" in payload:
            issue["assignee_ids"] = c.parse_int_list(
                payload.get("assignee_ids") if "assignee_ids" in payload else payload.get("assignee_id")
            )
        if "confidential" in payload:
            issue["confidential"] = c.parse_bool(payload["confidential"])
        if "due_date" in payload:
            issue["due_date"] = payload["due_date"]
        state_event = str(payload.get("state_event") or "").lower()
        if state_event == "close":
            issue["state"] = "closed"
            issue["closed_at"] = now
            issue["closed_by_id"] = int(user["id"])
            action = "close"
        elif state_event == "reopen":
            issue["state"] = "opened"
            issue["closed_at"] = None
            issue["closed_by_id"] = None
            action = "reopen"

        issue["updated_at"] = now
        project["updated_at"] = now
        wire = c.serialize_issue(request, ctx, project, issue)
        await c.emit_event(
            ctx,
            project,
            "issue",
            {
                "object_kind": "issue",
                "event_type": "issue",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": action},
            },
        )
        return wire

    @app.get("/api/v4/projects/{project_id}/issues/{iid}/notes")
    async def list_issue_notes(
        request: Request, response: Response, project_id: str, iid: int
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        notes = _list_notes(ctx, int(project["id"]), "Issue", iid)
        page_items = c.paginate(request, response, notes)
        return [c.serialize_note(request, ctx, n) for n in page_items]

    @app.post("/api/v4/projects/{project_id}/issues/{iid}/notes")
    async def create_issue_note(request: Request, project_id: str, iid: int) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        payload = await c.read_payload(request)
        body = str(payload.get("body") or "").strip()
        if not body:
            raise c.gl_error(400, "body is required")
        note = _create_note(
            ctx,
            project=project,
            user=user,
            noteable_type="Issue",
            noteable_id=int(issue["id"]),
            noteable_iid=iid,
            body=body,
        )
        issue["updated_at"] = note["created_at"]
        wire = c.serialize_note(request, ctx, note)
        await c.emit_event(
            ctx,
            project,
            "note",
            {
                "object_kind": "note",
                "event_type": "note",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": wire,
            },
        )
        return JSONResponse(wire, status_code=201)

    @app.get("/api/v4/projects/{project_id}/issues/{iid}/discussions")
    async def list_issue_discussions(
        request: Request, response: Response, project_id: str, iid: int
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        notes = _list_notes(ctx, int(project["id"]), "Issue", iid)
        discussions = c.serialize_discussions(request, ctx, notes)
        return c.paginate(request, response, discussions)

    @app.post("/api/v4/projects/{project_id}/issues/{iid}/discussions")
    async def create_issue_discussion(request: Request, project_id: str, iid: int) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        payload = await c.read_payload(request)
        body = str(payload.get("body") or "").strip()
        if not body:
            raise c.gl_error(400, "body is required")
        note = _create_note(
            ctx,
            project=project,
            user=user,
            noteable_type="Issue",
            noteable_id=int(issue["id"]),
            noteable_iid=iid,
            body=body,
            as_discussion=True,
        )
        issue["updated_at"] = note["created_at"]
        wire = c.serialize_note(request, ctx, note)
        await c.emit_event(
            ctx,
            project,
            "note",
            {
                "object_kind": "note",
                "event_type": "note",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": wire,
            },
        )
        return JSONResponse(
            {"id": note["discussion_id"], "individual_note": False, "notes": [wire]},
            status_code=201,
        )

    @app.post("/api/v4/projects/{project_id}/issues/{iid}/discussions/{discussion_id}/notes")
    async def reply_issue_discussion(
        request: Request, project_id: str, iid: int, discussion_id: str
    ) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user)
        issue = _find_issue(ctx, int(project["id"]), iid)
        if issue is None:
            raise c.gl_error(404, "404 Issue Not Found")
        existing = [
            n
            for n in _list_notes(ctx, int(project["id"]), "Issue", iid)
            if n["discussion_id"] == discussion_id
        ]
        if not existing:
            raise c.gl_error(404, "404 Discussion Not Found")
        payload = await c.read_payload(request)
        body = str(payload.get("body") or "").strip()
        if not body:
            raise c.gl_error(400, "body is required")
        note = _create_note(
            ctx,
            project=project,
            user=user,
            noteable_type="Issue",
            noteable_id=int(issue["id"]),
            noteable_iid=iid,
            body=body,
            discussion_id=discussion_id,
            as_discussion=True,
        )
        return JSONResponse(c.serialize_note(request, ctx, note), status_code=201)

    # -- Merge Requests --------------------------------------------------------

    @app.get("/api/v4/projects/{project_id}/merge_requests")
    async def list_merge_requests(
        request: Request, response: Response, project_id: str
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        pid = int(project["id"])
        q = request.query_params
        state = (q.get("state") or "all").lower()
        source_branch = (q.get("source_branch") or "").strip()
        target_branch = (q.get("target_branch") or "").strip()
        labels = [lbl.lower() for lbl in c.parse_labels(q.get("labels"))]
        author_username = (q.get("author_username") or "").strip().lower()
        search = (q.get("search") or "").strip().lower()

        mrs: list[Record] = []
        for mr in ctx.store["merge_requests"]:
            if int(mr["project_id"]) != pid:
                continue
            if state != "all" and mr["state"] != state:
                continue
            if source_branch and mr["source_branch"] != source_branch:
                continue
            if target_branch and mr["target_branch"] != target_branch:
                continue
            if labels:
                mr_labels = {lbl.lower() for lbl in mr.get("labels", [])}
                if not all(lbl in mr_labels for lbl in labels):
                    continue
            if author_username:
                author = ctx.store["users"].get(str(mr["author_id"]))
                if author is None or author["username"].lower() != author_username:
                    continue
            if search and (
                search not in mr["title"].lower() and search not in mr.get("description", "").lower()
            ):
                continue
            mrs.append(mr)

        reverse = q.get("sort", "desc").lower() != "asc"
        mrs.sort(key=lambda item: (item["created_at"], int(item["iid"])), reverse=reverse)
        page_items = c.paginate(request, response, mrs)
        return [c.serialize_merge_request(request, ctx, project, m) for m in page_items]

    @app.post("/api/v4/projects/{project_id}/merge_requests")
    async def create_merge_request(request: Request, project_id: str) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        payload = await c.read_payload(request)
        source_branch = str(payload.get("source_branch") or "").strip()
        target_branch = str(payload.get("target_branch") or project["default_branch"]).strip()
        title = str(payload.get("title") or "").strip()
        if not source_branch or not target_branch or not title:
            raise c.gl_error(400, "source_branch, target_branch, and title are required")
        if source_branch == target_branch:
            raise c.gl_error(400, "source_branch and target_branch must be different")
        branches = project.get("branches", {})
        if source_branch not in branches:
            raise c.gl_error(400, f"Source branch '{source_branch}' does not exist")
        if target_branch not in branches:
            raise c.gl_error(400, f"Target branch '{target_branch}' does not exist")

        pid = int(project["id"])
        iid = c.next_seq(ctx, f"mr_iid:{pid}", start=1)
        gid = c.next_seq(ctx, "mr_id", start=6100)
        now = c.stamp(ctx)
        mr: Record = {
            "id": str(gid),
            "iid": iid,
            "project_id": pid,
            "title": title,
            "description": str(payload.get("description") or ""),
            "state": "opened",
            "source_branch": source_branch,
            "target_branch": target_branch,
            "author_id": int(user["id"]),
            "assignee_ids": c.parse_int_list(payload.get("assignee_ids") or payload.get("assignee_id")),
            "reviewer_ids": c.parse_int_list(payload.get("reviewer_ids")),
            "labels": c.parse_labels(payload.get("labels")),
            "draft": c.parse_bool(payload.get("draft"), default=False),
            "remove_source_branch": c.parse_bool(payload.get("remove_source_branch"), default=False),
            "sha": branches[source_branch],
            "merge_commit_sha": None,
            "squash_commit_sha": None,
            "created_at": now,
            "updated_at": now,
            "merged_at": None,
            "merged_by_id": None,
            "closed_at": None,
            "closed_by_id": None,
        }
        ctx.store["merge_requests"].put(mr)
        project["updated_at"] = now
        wire = c.serialize_merge_request(request, ctx, project, mr)
        await c.emit_event(
            ctx,
            project,
            "merge_request",
            {
                "object_kind": "merge_request",
                "event_type": "merge_request",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": pid, "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": "open"},
            },
        )
        return JSONResponse(wire, status_code=201)

    @app.get("/api/v4/projects/{project_id}/merge_requests/{iid}")
    async def get_merge_request(request: Request, project_id: str, iid: int) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        return c.serialize_merge_request(request, ctx, project, mr)

    @app.put("/api/v4/projects/{project_id}/merge_requests/{iid}")
    async def update_merge_request(request: Request, project_id: str, iid: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        access = c.effective_project_access(ctx, project, user)
        if access < c.DEVELOPER_ACCESS and int(mr["author_id"]) != int(user["id"]):
            raise c.gl_error(403, "403 Forbidden")

        payload = await c.read_payload(request)
        now = c.stamp(ctx)
        action = "update"
        if "title" in payload and str(payload["title"]).strip():
            mr["title"] = str(payload["title"]).strip()
        if "description" in payload:
            mr["description"] = str(payload["description"] or "")
        if "target_branch" in payload:
            tb = str(payload["target_branch"]).strip()
            if tb not in project["branches"]:
                raise c.gl_error(400, f"Target branch '{tb}' does not exist")
            mr["target_branch"] = tb
        if "labels" in payload:
            mr["labels"] = c.parse_labels(payload["labels"])
        if "assignee_ids" in payload or "assignee_id" in payload:
            mr["assignee_ids"] = c.parse_int_list(
                payload.get("assignee_ids") if "assignee_ids" in payload else payload.get("assignee_id")
            )
        if "reviewer_ids" in payload:
            mr["reviewer_ids"] = c.parse_int_list(payload["reviewer_ids"])
        if "remove_source_branch" in payload:
            mr["remove_source_branch"] = c.parse_bool(payload["remove_source_branch"])
        state_event = str(payload.get("state_event") or "").lower()
        if state_event == "close" and mr["state"] == "opened":
            mr["state"] = "closed"
            mr["closed_at"] = now
            mr["closed_by_id"] = int(user["id"])
            action = "close"
        elif state_event == "reopen" and mr["state"] == "closed":
            mr["state"] = "opened"
            mr["closed_at"] = None
            mr["closed_by_id"] = None
            action = "reopen"

        mr["updated_at"] = now
        project["updated_at"] = now
        wire = c.serialize_merge_request(request, ctx, project, mr)
        await c.emit_event(
            ctx,
            project,
            "merge_request",
            {
                "object_kind": "merge_request",
                "event_type": "merge_request",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": action},
            },
        )
        return wire

    @app.put("/api/v4/projects/{project_id}/merge_requests/{iid}/merge")
    async def merge_merge_request(request: Request, project_id: str, iid: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        if mr["state"] != "opened":
            raise c.gl_error(405, "Method Not Allowed: merge request is not open")

        payload = await c.read_payload(request)
        expected_sha = payload.get("sha")
        if expected_sha and str(expected_sha) != str(mr.get("sha")):
            raise c.gl_error(409, "SHA does not match HEAD of source branch")

        branches = project["branches"]
        src_branch = mr["source_branch"]
        tgt_branch = mr["target_branch"]
        src_sha = branches.get(src_branch) or mr.get("sha")
        tgt_sha = branches.get(tgt_branch)
        if not src_sha or not tgt_sha:
            raise c.gl_error(406, "Branch cannot be merged")

        pid = int(project["id"])
        src_commit = c.get_commit(ctx, pid, src_sha)
        tgt_commit = c.get_commit(ctx, pid, tgt_sha)
        merged_tree = dict(tgt_commit["tree"]) if tgt_commit else {}
        if src_commit:
            merged_tree.update(src_commit["tree"])

        now = c.stamp(ctx)
        merge_msg = str(
            payload.get("merge_commit_message")
            or f"Merge branch '{src_branch}' into '{tgt_branch}'\n\n{mr['title']}\n\nSee merge request {project['path_with_namespace']}!{iid}"
        )
        squash = c.parse_bool(payload.get("squash"), default=False)
        parents = [tgt_sha] if squash else [tgt_sha, src_sha]
        merge_commit = c.create_commit(
            ctx,
            project,
            tree=merged_tree,
            parents=parents,
            author=user,
            message=merge_msg,
            timestamp=now,
        )
        branches[tgt_branch] = merge_commit["sha"]

        should_remove = c.parse_bool(
            payload.get("should_remove_source_branch"),
            default=bool(mr.get("remove_source_branch", False)),
        )
        if should_remove and src_branch != project["default_branch"]:
            branches.pop(src_branch, None)

        mr["state"] = "merged"
        mr["merged_at"] = now
        mr["merged_by_id"] = int(user["id"])
        mr["merge_commit_sha"] = merge_commit["sha"]
        if squash:
            mr["squash_commit_sha"] = merge_commit["sha"]
        mr["updated_at"] = now
        project["updated_at"] = now

        wire = c.serialize_merge_request(request, ctx, project, mr)
        await c.emit_event(
            ctx,
            project,
            "merge_request",
            {
                "object_kind": "merge_request",
                "event_type": "merge_request",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": pid, "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": "merge"},
            },
        )
        await c.emit_event(
            ctx,
            project,
            "push",
            push_hook_payload(request, ctx, project, tgt_branch, tgt_sha, merge_commit, user),
        )
        return wire

    @app.get("/api/v4/projects/{project_id}/merge_requests/{iid}/notes")
    async def list_mr_notes(
        request: Request, response: Response, project_id: str, iid: int
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        notes = _list_notes(ctx, int(project["id"]), "MergeRequest", iid)
        page_items = c.paginate(request, response, notes)
        return [c.serialize_note(request, ctx, n) for n in page_items]

    @app.post("/api/v4/projects/{project_id}/merge_requests/{iid}/notes")
    async def create_mr_note(request: Request, project_id: str, iid: int) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        payload = await c.read_payload(request)
        body = str(payload.get("body") or "").strip()
        if not body:
            raise c.gl_error(400, "body is required")
        note = _create_note(
            ctx,
            project=project,
            user=user,
            noteable_type="MergeRequest",
            noteable_id=int(mr["id"]),
            noteable_iid=iid,
            body=body,
        )
        mr["updated_at"] = note["created_at"]
        wire = c.serialize_note(request, ctx, note)
        await c.emit_event(
            ctx,
            project,
            "note",
            {
                "object_kind": "note",
                "event_type": "note",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": wire,
            },
        )
        return JSONResponse(wire, status_code=201)

    @app.get("/api/v4/projects/{project_id}/merge_requests/{iid}/discussions")
    async def list_mr_discussions(
        request: Request, response: Response, project_id: str, iid: int
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        notes = _list_notes(ctx, int(project["id"]), "MergeRequest", iid)
        discussions = c.serialize_discussions(request, ctx, notes)
        return c.paginate(request, response, discussions)

    @app.post("/api/v4/projects/{project_id}/merge_requests/{iid}/discussions")
    async def create_mr_discussion(request: Request, project_id: str, iid: int) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        payload = await c.read_payload(request)
        body = str(payload.get("body") or "").strip()
        if not body:
            raise c.gl_error(400, "body is required")
        note = _create_note(
            ctx,
            project=project,
            user=user,
            noteable_type="MergeRequest",
            noteable_id=int(mr["id"]),
            noteable_iid=iid,
            body=body,
            as_discussion=True,
        )
        mr["updated_at"] = note["created_at"]
        wire = c.serialize_note(request, ctx, note)
        await c.emit_event(
            ctx,
            project,
            "note",
            {
                "object_kind": "note",
                "event_type": "note",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": wire,
            },
        )
        return JSONResponse(
            {"id": note["discussion_id"], "individual_note": False, "notes": [wire]},
            status_code=201,
        )

    @app.post("/api/v4/projects/{project_id}/merge_requests/{iid}/discussions/{discussion_id}/notes")
    async def reply_mr_discussion(
        request: Request, project_id: str, iid: int, discussion_id: str
    ) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, repo_read=True)
        mr = _find_mr(ctx, int(project["id"]), iid)
        if mr is None:
            raise c.gl_error(404, "404 Merge Request Not Found")
        existing = [
            n
            for n in _list_notes(ctx, int(project["id"]), "MergeRequest", iid)
            if n["discussion_id"] == discussion_id
        ]
        if not existing:
            raise c.gl_error(404, "404 Discussion Not Found")
        payload = await c.read_payload(request)
        body = str(payload.get("body") or "").strip()
        if not body:
            raise c.gl_error(400, "body is required")
        note = _create_note(
            ctx,
            project=project,
            user=user,
            noteable_type="MergeRequest",
            noteable_id=int(mr["id"]),
            noteable_iid=iid,
            body=body,
            discussion_id=discussion_id,
            as_discussion=True,
        )
        return JSONResponse(c.serialize_note(request, ctx, note), status_code=201)

    # -- Wikis -----------------------------------------------------------------

    @app.get("/api/v4/projects/{project_id}/wikis")
    async def list_wikis(request: Request, response: Response, project_id: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        pid = int(project["id"])
        with_content = c.parse_bool(request.query_params.get("with_content"), default=False)
        wikis = [w for w in ctx.store["wikis"] if int(w["project_id"]) == pid]
        wikis.sort(key=lambda item: item["slug"])
        page_items = c.paginate(request, response, wikis)
        return [c.serialize_wiki(w, include_content=with_content) for w in page_items]

    @app.post("/api/v4/projects/{project_id}/wikis")
    async def create_wiki(request: Request, project_id: str) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        payload = await c.read_payload(request)
        title = str(payload.get("title") or "").strip()
        content = payload.get("content")
        if not title or content is None:
            raise c.gl_error(400, "title and content are required")
        fmt = str(payload.get("format") or "markdown").lower()
        slug = c.slugify(str(payload.get("slug") or title))
        pid = int(project["id"])
        if _find_wiki(ctx, pid, slug) is not None:
            raise c.gl_error(422, f"Wiki page '{slug}' already exists")
        wiki: Record = {
            "id": f"{pid}:{slug}",
            "project_id": pid,
            "slug": slug,
            "title": title,
            "content": str(content),
            "format": fmt,
            "updated_at": c.stamp(ctx),
        }
        ctx.store["wikis"].put(wiki)
        wire = c.serialize_wiki(wiki, include_content=True)
        await c.emit_event(
            ctx,
            project,
            "wiki_page",
            {
                "object_kind": "wiki_page",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": pid, "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": "create"},
            },
        )
        return JSONResponse(wire, status_code=201)

    @app.get("/api/v4/projects/{project_id}/wikis/{slug:path}")
    async def get_wiki(request: Request, project_id: str, slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        wiki = _find_wiki(ctx, int(project["id"]), slug)
        if wiki is None:
            raise c.gl_error(404, "404 Wiki Page Not Found")
        return c.serialize_wiki(wiki, include_content=True)

    @app.put("/api/v4/projects/{project_id}/wikis/{slug:path}")
    async def update_wiki(request: Request, project_id: str, slug: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        wiki = _find_wiki(ctx, int(project["id"]), slug)
        if wiki is None:
            raise c.gl_error(404, "404 Wiki Page Not Found")
        payload = await c.read_payload(request)
        if "title" in payload and str(payload["title"]).strip():
            wiki["title"] = str(payload["title"]).strip()
        if "content" in payload:
            wiki["content"] = str(payload["content"])
        if "format" in payload:
            wiki["format"] = str(payload["format"]).lower()
        wiki["updated_at"] = c.stamp(ctx)
        wire = c.serialize_wiki(wiki, include_content=True)
        await c.emit_event(
            ctx,
            project,
            "wiki_page",
            {
                "object_kind": "wiki_page",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**wire, "action": "update"},
            },
        )
        return wire

    @app.delete("/api/v4/projects/{project_id}/wikis/{slug:path}")
    async def delete_wiki(request: Request, project_id: str, slug: str) -> Response:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        wiki = _find_wiki(ctx, int(project["id"]), slug)
        if wiki is None:
            raise c.gl_error(404, "404 Wiki Page Not Found")
        ctx.store["wikis"].delete(wiki["id"])
        await c.emit_event(
            ctx,
            project,
            "wiki_page",
            {
                "object_kind": "wiki_page",
                "user": c.serialize_user_brief(request, ctx, user),
                "project": {"id": int(project["id"]), "path_with_namespace": project["path_with_namespace"]},
                "object_attributes": {**c.serialize_wiki(wiki, include_content=False), "action": "delete"},
            },
        )
        return Response(status_code=204)

    # -- Project Webhooks ------------------------------------------------------

    @app.get("/api/v4/projects/{project_id}/hooks")
    async def list_hooks(request: Request, response: Response, project_id: str) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.MAINTAINER_ACCESS)
        pid = int(project["id"])
        hooks = [h for h in ctx.store["hooks"] if int(h["project_id"]) == pid]
        hooks.sort(key=lambda item: int(item["id"]))
        page_items = c.paginate(request, response, hooks)
        return [c.serialize_hook(h) for h in page_items]

    @app.post("/api/v4/projects/{project_id}/hooks")
    async def create_hook(request: Request, project_id: str) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.MAINTAINER_ACCESS)
        payload = await c.read_payload(request)
        url = str(payload.get("url") or "").strip()
        if not url:
            raise c.gl_error(400, "url is required")
        hid = c.next_seq(ctx, "hook_id", start=8001)
        hook: Record = {
            "id": str(hid),
            "project_id": int(project["id"]),
            "url": url,
            "token": payload.get("token"),
            "push_events": c.parse_bool(payload.get("push_events"), default=True),
            "push_events_branch_filter": payload.get("push_events_branch_filter"),
            "issues_events": c.parse_bool(payload.get("issues_events"), default=False),
            "confidential_issues_events": c.parse_bool(
                payload.get("confidential_issues_events"), default=False
            ),
            "merge_requests_events": c.parse_bool(payload.get("merge_requests_events"), default=False),
            "tag_push_events": c.parse_bool(payload.get("tag_push_events"), default=False),
            "note_events": c.parse_bool(payload.get("note_events"), default=False),
            "confidential_note_events": c.parse_bool(payload.get("confidential_note_events"), default=False),
            "job_events": c.parse_bool(payload.get("job_events"), default=False),
            "pipeline_events": c.parse_bool(payload.get("pipeline_events"), default=False),
            "wiki_page_events": c.parse_bool(payload.get("wiki_page_events"), default=False),
            "enable_ssl_verification": c.parse_bool(payload.get("enable_ssl_verification"), default=True),
            "created_at": c.stamp(ctx),
        }
        ctx.store["hooks"].put(hook)
        return JSONResponse(c.serialize_hook(hook), status_code=201)

    @app.delete("/api/v4/projects/{project_id}/hooks/{hook_id}")
    async def delete_hook(request: Request, project_id: str, hook_id: int) -> Response:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.MAINTAINER_ACCESS)
        hook = ctx.store["hooks"].get(str(hook_id))
        if hook is None or int(hook["project_id"]) != int(project["id"]):
            raise c.gl_error(404, "404 Hook Not Found")
        ctx.store["hooks"].delete(str(hook_id))
        return Response(status_code=204)

    # -- Global & Project Search (ACL-filtered) --------------------------------

    @app.get("/api/v4/search")
    async def global_search(request: Request, response: Response) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        scope = (request.query_params.get("scope") or "").strip().lower()
        search = request.query_params.get("search") or ""
        if not scope:
            raise c.gl_error(400, "scope is required")
        visible_projects = [p for p in ctx.store["projects"] if c.can_view_project(ctx, p, viewer)]
        results = _search_in_projects(request, ctx, visible_projects, viewer, scope, search)
        return c.paginate(request, response, results)

    @app.get("/api/v4/projects/{project_id}/search")
    async def project_search(request: Request, response: Response, project_id: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer)
        scope = (request.query_params.get("scope") or "").strip().lower()
        search = request.query_params.get("search") or ""
        if not scope:
            raise c.gl_error(400, "scope is required")
        results = _search_in_projects(request, ctx, [project], viewer, scope, search)
        return c.paginate(request, response, results)
