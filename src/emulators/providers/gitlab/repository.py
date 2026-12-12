"""GitLab REST API v4 repository routes: branches, tree, files, raw blobs, and commits."""

from __future__ import annotations

import base64
import hashlib
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.gitlab import common as c


def push_hook_payload(
    request: Request | None,
    ctx: ProviderContext,
    project: Record,
    branch: str,
    before_sha: str,
    commit: Record,
    actor: Record,
    *,
    added: list[str] | None = None,
    modified: list[str] | None = None,
    removed: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "object_kind": "push",
        "event_name": "push",
        "before": before_sha,
        "after": commit["sha"],
        "ref": f"refs/heads/{branch}",
        "checkout_sha": commit["sha"],
        "user_id": int(actor["id"]),
        "user_name": actor["name"],
        "user_username": actor["username"],
        "user_email": actor["email"],
        "project_id": int(project["id"]),
        "project": {
            "id": int(project["id"]),
            "name": project["name"],
            "path_with_namespace": project["path_with_namespace"],
            "web_url": c.web_url(request, ctx, f"/{project['path_with_namespace']}"),
            "default_branch": project["default_branch"],
        },
        "commits": [
            {
                "id": commit["sha"],
                "message": commit["message"],
                "title": commit["message"].splitlines()[0] if commit["message"] else "",
                "timestamp": commit["committed_date"],
                "url": c.web_url(request, ctx, f"/{project['path_with_namespace']}/-/commit/{commit['sha']}"),
                "author": {"name": commit["author_name"], "email": commit["author_email"]},
                "added": added or [],
                "modified": modified or [],
                "removed": removed or [],
            }
        ],
        "total_commits_count": 1,
    }


def _build_tree_entries(
    tree_map: dict[str, str],
    *,
    subpath: str = "",
    recursive: bool = False,
) -> list[dict[str, Any]]:
    prefix = subpath.strip("/")
    prefix_slash = f"{prefix}/" if prefix else ""

    seen_dirs: set[str] = set()
    entries: list[dict[str, Any]] = []

    for full_path, blob_sha in sorted(tree_map.items()):
        if prefix_slash and not full_path.startswith(prefix_slash):
            continue
        rel = full_path[len(prefix_slash) :] if prefix_slash else full_path
        if not rel:
            continue
        parts = rel.split("/")
        if recursive:
            # Emit intermediate directories once, then the blob itself.
            for idx in range(1, len(parts)):
                dir_rel = "/".join(parts[:idx])
                dir_full = f"{prefix_slash}{dir_rel}" if prefix_slash else dir_rel
                if dir_full not in seen_dirs:
                    seen_dirs.add(dir_full)
                    entries.append(
                        {
                            "id": hashlib.sha1(f"tree:{dir_full}".encode()).hexdigest(),
                            "name": parts[idx - 1],
                            "type": "tree",
                            "path": dir_full,
                            "mode": "040000",
                        }
                    )
            entries.append(
                {
                    "id": blob_sha,
                    "name": parts[-1],
                    "type": "blob",
                    "path": full_path,
                    "mode": "100644",
                }
            )
        else:
            if len(parts) > 1:
                dir_name = parts[0]
                dir_full = f"{prefix_slash}{dir_name}" if prefix_slash else dir_name
                if dir_full not in seen_dirs:
                    seen_dirs.add(dir_full)
                    entries.append(
                        {
                            "id": hashlib.sha1(f"tree:{dir_full}".encode()).hexdigest(),
                            "name": dir_name,
                            "type": "tree",
                            "path": dir_full,
                            "mode": "040000",
                        }
                    )
            else:
                entries.append(
                    {
                        "id": blob_sha,
                        "name": parts[0],
                        "type": "blob",
                        "path": full_path,
                        "mode": "100644",
                    }
                )

    # GitLab lists directories ("tree") before files ("blob"), sorted alphabetically by path.
    entries.sort(key=lambda e: (0 if e["type"] == "tree" else 1, e["path"]))
    return entries


def register(app: FastAPI, ctx: ProviderContext) -> None:
    @app.get("/api/v4/projects/{project_id}/repository/branches")
    async def list_branches(request: Request, response: Response, project_id: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        search = (request.query_params.get("search") or "").strip().lower()

        branches = [
            (name, sha)
            for name, sha in sorted(project.get("branches", {}).items())
            if not search or search in name.lower()
        ]
        page_items = c.paginate(request, response, branches)
        return [c.serialize_branch(request, ctx, project, name, sha, viewer) for name, sha in page_items]

    @app.post("/api/v4/projects/{project_id}/repository/branches")
    async def create_branch(request: Request, project_id: str) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        payload = await c.read_payload(request)
        branch_name = str(payload.get("branch") or "").strip()
        ref = str(payload.get("ref") or project["default_branch"]).strip()
        if not branch_name:
            raise c.gl_error(400, "branch is required")
        if branch_name in project["branches"]:
            raise c.gl_error(400, f"Branch '{branch_name}' already exists")
        _, commit = c.resolve_ref_commit(ctx, project, ref)
        if commit is None:
            raise c.gl_error(400, f"Invalid reference name '{ref}'")
        project["branches"][branch_name] = commit["sha"]
        project["updated_at"] = c.stamp(ctx)
        return JSONResponse(
            c.serialize_branch(request, ctx, project, branch_name, commit["sha"], user),
            status_code=201,
        )

    @app.get("/api/v4/projects/{project_id}/repository/branches/{branch:path}")
    async def get_branch(request: Request, project_id: str, branch: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        branch_name = c.decode_path_id(branch)
        sha = project.get("branches", {}).get(branch_name)
        if sha is None:
            raise c.gl_error(404, "404 Branch Not Found")
        return c.serialize_branch(request, ctx, project, branch_name, sha, viewer)

    @app.get("/api/v4/projects/{project_id}/repository/tree")
    async def get_repository_tree(
        request: Request, response: Response, project_id: str
    ) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        ref = request.query_params.get("ref")
        subpath = (request.query_params.get("path") or "").strip("/")
        recursive = c.parse_bool(request.query_params.get("recursive"), default=False)

        _, commit = c.resolve_ref_commit(ctx, project, ref)
        if commit is None:
            raise c.gl_error(404, "404 Tree Not Found")
        entries = _build_tree_entries(commit["tree"], subpath=subpath, recursive=recursive)
        if subpath and not entries:
            raise c.gl_error(404, "404 Tree Not Found")
        return c.paginate(request, response, entries)

    # IMPORTANT: /raw MUST be registered before the catch-all {file_path:path} route.
    @app.get("/api/v4/projects/{project_id}/repository/files/{file_path:path}/raw")
    async def get_file_raw(request: Request, project_id: str, file_path: str) -> Response:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        clean_path = c.decode_path_id(file_path)
        ref_param = request.query_params.get("ref")
        resolved_ref, commit = c.resolve_ref_commit(ctx, project, ref_param)
        if commit is None:
            raise c.gl_error(404, "404 Commit Not Found")
        blob_sha = commit["tree"].get(clean_path)
        if blob_sha is None:
            raise c.gl_error(404, "404 File Not Found")
        raw = c.get_blob_bytes(ctx, blob_sha)
        file_name = clean_path.rsplit("/", 1)[-1]
        sha256 = hashlib.sha256(raw).hexdigest()
        return Response(
            content=raw,
            media_type=c.guess_media_type(clean_path),
            headers={
                "X-Gitlab-Blob-Id": blob_sha,
                "X-Gitlab-Commit-Id": commit["sha"],
                "X-Gitlab-Content-Sha256": sha256,
                "X-Gitlab-File-Name": file_name,
                "X-Gitlab-File-Path": clean_path,
                "X-Gitlab-Last-Commit-Id": commit["sha"],
                "X-Gitlab-Ref": resolved_ref,
                "X-Gitlab-Size": str(len(raw)),
            },
        )

    @app.get("/api/v4/projects/{project_id}/repository/files/{file_path:path}")
    async def get_file(request: Request, project_id: str, file_path: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        clean_path = c.decode_path_id(file_path)
        ref_param = request.query_params.get("ref")
        resolved_ref, commit = c.resolve_ref_commit(ctx, project, ref_param)
        if commit is None:
            raise c.gl_error(404, "404 Commit Not Found")
        blob_sha = commit["tree"].get(clean_path)
        if blob_sha is None:
            raise c.gl_error(404, "404 File Not Found")
        raw = c.get_blob_bytes(ctx, blob_sha)
        file_name = clean_path.rsplit("/", 1)[-1]
        return {
            "file_name": file_name,
            "file_path": clean_path,
            "size": len(raw),
            "encoding": "base64",
            "content_sha256": hashlib.sha256(raw).hexdigest(),
            "ref": resolved_ref,
            "blob_id": blob_sha,
            "commit_id": commit["sha"],
            "last_commit_id": commit["sha"],
            "execute_filemode": False,
            "content": base64.b64encode(raw).decode("ascii"),
        }

    async def _upsert_file(
        request: Request, project_id: str, file_path: str, *, is_create: bool
    ) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        project = c.require_project(ctx, project_id, user, min_access=c.DEVELOPER_ACCESS)
        clean_path = c.decode_path_id(file_path)
        payload = await c.read_payload(request)
        branch = str(payload.get("branch") or "").strip()
        commit_msg = str(payload.get("commit_message") or "").strip()
        if not branch or not commit_msg:
            raise c.gl_error(400, "branch and commit_message are required")
        if "content" not in payload:
            raise c.gl_error(400, "content is required")

        encoding = str(payload.get("encoding") or "text").lower()
        raw_content = str(payload["content"])
        if encoding == "base64":
            try:
                raw_bytes = base64.b64decode(raw_content)
            except ValueError as exc:
                raise c.gl_error(400, "Invalid base64 content") from exc
        else:
            raw_bytes = raw_content.encode("utf-8")

        if branch in project["branches"]:
            before_sha = project["branches"][branch]
            parent_commit = c.get_commit(ctx, int(project["id"]), before_sha)
            tree = dict(parent_commit["tree"]) if parent_commit else {}
            parents = [before_sha]
        elif payload.get("start_branch") and str(payload["start_branch"]) in project["branches"]:
            start_sha = project["branches"][str(payload["start_branch"])]
            before_sha = start_sha
            parent_commit = c.get_commit(ctx, int(project["id"]), start_sha)
            tree = dict(parent_commit["tree"]) if parent_commit else {}
            parents = [start_sha]
        else:
            before_sha = "0" * 40
            tree = {}
            parents = []

        if is_create and clean_path in tree:
            raise c.gl_error(400, "A file with this name already exists")
        if not is_create and clean_path not in tree:
            raise c.gl_error(400, "A file with this name doesn't exist")

        blob_sha, _ = c.put_blob(ctx, raw_bytes)
        tree[clean_path] = blob_sha
        now = c.stamp(ctx)
        commit = c.create_commit(
            ctx,
            project,
            tree=tree,
            parents=parents,
            author=user,
            message=commit_msg,
            timestamp=now,
        )
        project["branches"][branch] = commit["sha"]
        project["updated_at"] = now

        await c.emit_event(
            ctx,
            project,
            "push",
            push_hook_payload(
                request,
                ctx,
                project,
                branch,
                before_sha,
                commit,
                user,
                added=[clean_path] if is_create else [],
                modified=[] if is_create else [clean_path],
            ),
        )
        return JSONResponse(
            {"file_path": clean_path, "branch": branch},
            status_code=201 if is_create else 200,
        )

    @app.post("/api/v4/projects/{project_id}/repository/files/{file_path:path}")
    async def create_file(request: Request, project_id: str, file_path: str) -> JSONResponse:
        return await _upsert_file(request, project_id, file_path, is_create=True)

    @app.put("/api/v4/projects/{project_id}/repository/files/{file_path:path}")
    async def update_file(request: Request, project_id: str, file_path: str) -> JSONResponse:
        return await _upsert_file(request, project_id, file_path, is_create=False)

    @app.get("/api/v4/projects/{project_id}/repository/commits")
    async def list_commits(request: Request, response: Response, project_id: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        q = request.query_params
        ref_name = q.get("ref_name") or project["default_branch"]
        _, tip = c.resolve_ref_commit(ctx, project, ref_name)
        if tip is None:
            return c.paginate(request, response, [])

        commits = c.walk_commits(ctx, int(project["id"]), tip["sha"])
        path_filter = (q.get("path") or "").strip("/")
        author_filter = (q.get("author") or "").strip().lower()
        since = q.get("since")
        until = q.get("until")

        filtered: list[Record] = []
        for commit in commits:
            if author_filter and (
                author_filter not in commit["author_name"].lower()
                and author_filter not in commit["author_email"].lower()
            ):
                continue
            if since and commit["committed_date"] < since:
                continue
            if until and commit["committed_date"] > until:
                continue
            if path_filter:
                parent_sha = commit["parent_ids"][0] if commit["parent_ids"] else None
                parent = c.get_commit(ctx, int(project["id"]), parent_sha) if parent_sha else None
                parent_tree = parent["tree"] if parent else {}
                if commit["tree"].get(path_filter) == parent_tree.get(path_filter):
                    continue
            filtered.append(commit)

        page_items = c.paginate(request, response, filtered)
        return [c.serialize_commit(request, ctx, project, cm) for cm in page_items]

    @app.get("/api/v4/projects/{project_id}/repository/commits/{sha}")
    async def get_commit_detail(request: Request, project_id: str, sha: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        project = c.require_project(ctx, project_id, viewer, repo_read=True)
        commit = c.get_commit(ctx, int(project["id"]), sha)
        if commit is None:
            raise c.gl_error(404, "404 Commit Not Found")
        return c.serialize_commit(request, ctx, project, commit)
