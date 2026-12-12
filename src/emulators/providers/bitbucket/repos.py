"""Repository, branch, commit, source browsing, and webhook routes for Bitbucket Cloud 2.0."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import Body, FastAPI, Request, Response

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.bitbucket import common as c

ROLE_MIN_RANK: dict[str, int] = {
    "member": 1,
    "contributor": 2,
    "admin": 3,
    "owner": 3,
}


def _create_repo_impl(
    request: Request,
    ctx: ProviderContext,
    workspace: str,
    body: dict[str, Any],
    *,
    path_slug: str | None = None,
) -> dict[str, Any]:
    user = c.authenticate(request, ctx, required=True)
    assert user is not None
    ws = c.get_workspace(ctx, workspace)

    raw_slug = path_slug or body.get("slug") or body.get("name")
    if not raw_slug or not str(raw_slug).strip():
        raise c.bb_error(400, "Repository 'name' or 'slug' is required.")
    slug = c.slugify(str(raw_slug))
    name = str(body.get("name") or slug).strip() or slug
    repo_id = f"{ws['slug'].lower()}/{slug}"
    if ctx.store["repos"].get(repo_id) is not None:
        raise c.bb_error(400, f"Repository '{repo_id}' already exists.")

    is_private = bool(body.get("is_private", False))
    group_permissions: dict[str, str] = {"administrators": "admin"}
    if not is_private:
        group_permissions["engineering"] = "write"
        group_permissions["operations"] = "read"
    if isinstance(body.get("group_permissions"), dict):
        for g_slug, perm in body["group_permissions"].items():
            if str(perm).lower() in ("read", "write", "admin"):
                group_permissions[str(g_slug).lower()] = str(perm).lower()

    user_permissions: dict[str, str] = {user["username"]: "admin"}
    if isinstance(body.get("user_permissions"), dict):
        for u_name, perm in body["user_permissions"].items():
            if str(perm).lower() in ("read", "write", "admin"):
                user_permissions[str(u_name).lower()] = str(perm).lower()

    now = c.stamp(ctx)
    mainbranch = str(
        body.get("mainbranch", {}).get("name") if isinstance(body.get("mainbranch"), dict) else "main"
    )
    repo: Record = {
        "id": repo_id,
        "uuid": c.bb_uuid("repo", repo_id, c.next_seq(ctx, "repo_seq")),
        "workspace_slug": ws["slug"],
        "slug": slug,
        "name": name,
        "description": str(body.get("description") or ""),
        "is_private": is_private,
        "scm": str(body.get("scm") or "git"),
        "language": str(body.get("language") or ""),
        "has_issues": bool(body.get("has_issues", True)),
        "has_wiki": bool(body.get("has_wiki", False)),
        "fork_policy": str(body.get("fork_policy") or ("no_public_forks" if is_private else "allow_forks")),
        "project_key": str(
            body.get("project", {}).get("key") if isinstance(body.get("project"), dict) else "HAL"
        ),
        "project_name": str(
            body.get("project", {}).get("name")
            if isinstance(body.get("project"), dict)
            else "Halcyon Engineering"
        ),
        "mainbranch": mainbranch,
        "branches": {},
        "group_permissions": group_permissions,
        "user_permissions": user_permissions,
        "size": 1024,
        "created_on": now,
        "updated_on": now,
    }

    readme = f"# {name}\n\n{repo['description'] or 'Created in Bitbucket Cloud emulator.'}\n".encode()
    blob_sha, _ = c.put_blob(ctx, readme)
    init_commit = c.create_commit(
        ctx,
        repo,
        tree={"README.md": blob_sha},
        parents=[],
        author=user,
        message="Initial commit",
        timestamp=now,
    )
    repo["branches"][mainbranch] = init_commit["hash"]
    ctx.store["repos"].put(repo)
    return c.serialize_repo(request, ctx, repo)


def _split_commit_and_path(ctx: ProviderContext, repo: Record, commit: str, path: str) -> tuple[Record, str]:
    """Resolve ``(commit, path)``, supporting branch names that contain slashes."""
    clean_path = path.strip("/")
    branches: dict[str, str] = repo.get("branches") or {}

    # Check if commit + prefix of path forms a branch name containing '/'
    combined = f"{commit}/{clean_path}" if clean_path else commit
    for branch_name in sorted(branches, key=len, reverse=True):
        if combined == branch_name:
            rec = c.get_commit(ctx, repo["id"], branches[branch_name])
            if rec is not None:
                return rec, ""
        elif combined.startswith(branch_name + "/"):
            rec = c.get_commit(ctx, repo["id"], branches[branch_name])
            if rec is not None:
                return rec, combined[len(branch_name) + 1 :]

    rec = c.resolve_revision(ctx, repo, commit)
    return rec, clean_path


def _serialize_tree_listing(
    request: Request,
    ctx: ProviderContext,
    repo: Record,
    commit: Record,
    dir_path: str,
) -> dict[str, Any]:
    """Build Bitbucket Cloud paginated directory listing JSON for ``dir_path``."""
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    tree: dict[str, str] = commit.get("tree") or {}
    prefix = f"{dir_path}/" if dir_path else ""
    commit_stub = c.serialize_commit_stub(request, ctx, repo, commit["hash"])

    dirs: dict[str, str] = {}
    files: list[tuple[str, str]] = []
    for file_path, blob_sha in sorted(tree.items()):
        if prefix and not file_path.startswith(prefix):
            continue
        remainder = file_path[len(prefix) :]
        if not remainder:
            continue
        if "/" in remainder:
            child_dir = remainder.split("/", 1)[0]
            child_full = f"{prefix}{child_dir}"
            dirs[child_full] = child_full
        else:
            files.append((file_path, blob_sha))

    entries: list[dict[str, Any]] = []
    for d_path in sorted(dirs):
        encoded = "/".join(quote(seg, safe="") for seg in d_path.split("/"))
        self_href = c.api_url(request, ctx, f"/2.0/repositories/{full}/src/{commit['hash']}/{encoded}")
        entries.append(
            {
                "type": "commit_directory",
                "path": d_path,
                "commit": commit_stub,
                "links": {
                    "self": {"href": self_href},
                    "meta": {"href": f"{self_href}?format=meta"},
                },
            }
        )
    for f_path, blob_sha in sorted(files):
        raw = c.get_blob_bytes(ctx, blob_sha) or b""
        encoded = "/".join(quote(seg, safe="") for seg in f_path.split("/"))
        self_href = c.api_url(request, ctx, f"/2.0/repositories/{full}/src/{commit['hash']}/{encoded}")
        entries.append(
            {
                "type": "commit_file",
                "path": f_path,
                "size": len(raw),
                "mimetype": c.guess_mimetype(f_path),
                "commit": commit_stub,
                "attributes": [],
                "links": {
                    "self": {"href": self_href},
                    "meta": {"href": f"{self_href}?format=meta"},
                },
            }
        )
    return c.paginate(request, entries, default_pagelen=10)


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Repositories ----------------------------------------------------------

    @app.get("/2.0/repositories/{workspace}")
    async def list_repositories(request: Request, workspace: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        ws = c.get_workspace(ctx, workspace)

        role_filter = (request.query_params.get("role") or "").strip().lower()
        min_rank = ROLE_MIN_RANK.get(role_filter, 1)

        visible: list[dict[str, Any]] = []
        for repo in ctx.store["repos"]:
            if repo["workspace_slug"].lower() != ws["slug"].lower():
                continue
            perm = c.effective_repo_permission(ctx, repo, viewer)
            if c.PERM_RANK[perm] < min_rank:
                continue
            if role_filter and viewer is None:
                continue
            visible.append(c.serialize_repo(request, ctx, repo))

        q = request.query_params.get("q")
        visible = c.filter_q(
            visible,
            q,
            {
                "name": "name",
                "slug": "slug",
                "full_name": "full_name",
                "language": "language",
                "is_private": "is_private",
                "project.key": "project.key",
            },
        )

        sort = (request.query_params.get("sort") or "slug").strip()
        reverse = sort.startswith("-")
        sort_key = sort.lstrip("-")
        if sort_key in ("name", "slug", "created_on", "updated_on"):
            visible.sort(key=lambda r: str(r.get(sort_key, "")), reverse=reverse)
        else:
            visible.sort(key=lambda r: r["slug"])

        return c.paginate(request, visible, default_pagelen=10)

    @app.post("/2.0/repositories/{workspace}", status_code=201)
    async def create_repository_in_workspace(
        request: Request, workspace: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        return _create_repo_impl(request, ctx, workspace, body)

    @app.post("/2.0/repositories/{workspace}/{repo_slug}", status_code=201)
    async def create_repository_by_slug(
        request: Request,
        workspace: str,
        repo_slug: str,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        return _create_repo_impl(request, ctx, workspace, body, path_slug=repo_slug)

    @app.get("/2.0/repositories/{workspace}/{repo_slug}")
    async def get_repository(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        return c.serialize_repo(request, ctx, repo)

    # -- Branches --------------------------------------------------------------

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/refs/branches")
    async def list_branches(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        branches = [
            c.serialize_branch(request, ctx, repo, name, tip)
            for name, tip in sorted((repo.get("branches") or {}).items())
        ]
        branches = c.filter_q(branches, request.query_params.get("q"), {"name": "name"})
        return c.paginate(request, branches, default_pagelen=10)

    # -- Commits ---------------------------------------------------------------

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/commits")
    async def list_commits(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        return _commits_response(request, ctx, repo, revision=request.query_params.get("include"))

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/commits/{revision:path}")
    async def list_commits_for_revision(
        request: Request, workspace: str, repo_slug: str, revision: str
    ) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        return _commits_response(request, ctx, repo, revision=revision)

    # -- Source browsing (/src) ------------------------------------------------

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/src")
    async def get_root_source(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        ref = request.query_params.get("at") or repo.get("mainbranch") or "main"
        commit = c.resolve_revision(ctx, repo, ref)
        return _serialize_tree_listing(request, ctx, repo, commit, "")

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/src/{commit}")
    async def get_commit_root_source(
        request: Request, workspace: str, repo_slug: str, commit: str
    ) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        commit_rec = c.resolve_revision(ctx, repo, commit)
        return _serialize_tree_listing(request, ctx, repo, commit_rec, "")

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/src/{commit}/{path:path}")
    async def get_source_path(
        request: Request, workspace: str, repo_slug: str, commit: str, path: str
    ) -> Any:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        commit_rec, clean_path = _split_commit_and_path(ctx, repo, commit, path)
        tree: dict[str, str] = commit_rec.get("tree") or {}

        if not clean_path:
            return _serialize_tree_listing(request, ctx, repo, commit_rec, "")

        if clean_path in tree:
            raw = c.get_blob_bytes(ctx, tree[clean_path])
            if raw is None:
                raise c.bb_error(404, f"File content not found for '{clean_path}'.")
            if request.query_params.get("format") == "meta":
                full = f"{repo['workspace_slug']}/{repo['slug']}"
                encoded = "/".join(quote(seg, safe="") for seg in clean_path.split("/"))
                self_href = c.api_url(
                    request, ctx, f"/2.0/repositories/{full}/src/{commit_rec['hash']}/{encoded}"
                )
                return {
                    "type": "commit_file",
                    "path": clean_path,
                    "size": len(raw),
                    "mimetype": c.guess_mimetype(clean_path),
                    "commit": c.serialize_commit_stub(request, ctx, repo, commit_rec["hash"]),
                    "attributes": [],
                    "links": {
                        "self": {"href": self_href},
                        "meta": {"href": f"{self_href}?format=meta"},
                    },
                }
            return Response(content=raw, media_type=c.guess_mimetype(clean_path))

        prefix = f"{clean_path}/"
        if any(k.startswith(prefix) for k in tree):
            return _serialize_tree_listing(request, ctx, repo, commit_rec, clean_path)

        raise c.bb_error(404, f"No such file or directory: '{clean_path}'.")

    # -- Webhooks (/hooks) -----------------------------------------------------

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/hooks")
    async def list_hooks(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=True)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        hooks = [
            c.serialize_hook(request, ctx, repo, h) for h in ctx.store["hooks"] if h["repo_id"] == repo["id"]
        ]
        hooks.sort(key=lambda h: h["created_at"])
        return c.paginate(request, hooks, default_pagelen=10)

    @app.post("/2.0/repositories/{workspace}/{repo_slug}/hooks", status_code=201)
    async def create_hook(
        request: Request,
        workspace: str,
        repo_slug: str,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=True)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="admin")
        url = str(body.get("url") or "").strip()
        if not url:
            raise c.bb_error(400, "Webhook 'url' is required.")
        raw_events = body.get("events")
        if not isinstance(raw_events, list) or not raw_events:
            raise c.bb_error(400, "Webhook 'events' must be a non-empty list.")
        events = [str(e).strip() for e in raw_events if str(e).strip()]
        seq = c.next_seq(ctx, "hook_seq")
        hook_uuid = c.bb_uuid("hook", repo["id"], seq)
        rec: Record = {
            "id": hook_uuid.lower(),
            "uuid": hook_uuid,
            "repo_id": repo["id"],
            "url": url,
            "description": str(body.get("description") or ""),
            "active": bool(body.get("active", True)),
            "secret": str(body.get("secret") or ""),
            "events": events,
            "created_at": c.stamp(ctx),
        }
        ctx.store["hooks"].put(rec)
        return c.serialize_hook(request, ctx, repo, rec)

    @app.delete("/2.0/repositories/{workspace}/{repo_slug}/hooks/{hook_uid}", status_code=204)
    async def delete_hook(request: Request, workspace: str, repo_slug: str, hook_uid: str) -> Response:
        viewer = c.authenticate(request, ctx, required=True)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="admin")
        norm = c.normalize_uuid(hook_uid)
        hook = ctx.store["hooks"].get(norm)
        if hook is None or hook["repo_id"] != repo["id"]:
            raise c.bb_error(404, f"Webhook '{hook_uid}' not found.")
        ctx.store["hooks"].delete(norm)
        return Response(status_code=204)


def _commits_response(
    request: Request, ctx: ProviderContext, repo: Record, *, revision: str | None
) -> dict[str, Any]:
    start = c.resolve_revision(ctx, repo, revision)
    commits = c.walk_commits(ctx, repo, start["hash"])

    exclude_ref = request.query_params.get("exclude")
    if exclude_ref:
        ex_commit = c.resolve_revision(ctx, repo, exclude_ref)
        excluded_hashes = {cm["hash"] for cm in c.walk_commits(ctx, repo, ex_commit["hash"])}
        commits = [cm for cm in commits if cm["hash"] not in excluded_hashes]

    path_filter = (request.query_params.get("path") or "").strip("/")
    if path_filter:
        matched: list[Record] = []
        for cm in commits:
            cur_blob = (cm.get("tree") or {}).get(path_filter)
            if not cm.get("parents"):
                if cur_blob is not None:
                    matched.append(cm)
                continue
            parent = c.get_commit(ctx, repo["id"], cm["parents"][0])
            parent_blob = (parent.get("tree") or {}).get(path_filter) if parent else None
            if cur_blob != parent_blob:
                matched.append(cm)
        commits = matched

    serialized = [c.serialize_commit(request, ctx, repo, cm) for cm in commits]
    return c.paginate(request, serialized, default_pagelen=30)
