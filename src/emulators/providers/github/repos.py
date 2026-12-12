"""Organizations, repositories, git contents, branches, refs, commits, and repo webhooks."""

from __future__ import annotations

import base64
import binascii
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.github import common as c
from emulators.providers.github.seed import DEFAULT_LABELS


def _serialize_file_entry(
    request: Request,
    ctx: ProviderContext,
    repo: Record,
    ref: str,
    path: str,
    sha: str,
    *,
    include_content: bool,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    name = path.rsplit("/", 1)[-1]
    size = c.blob_size(ctx, sha)
    self_url = c.api_url(request, ctx, f"/repos/{full_name}/contents/{path}?ref={ref}")
    git_url = c.api_url(request, ctx, f"/repos/{full_name}/git/blobs/{sha}")
    html_link = c.html_url(request, ctx, f"/{full_name}/blob/{ref}/{path}")
    entry: dict[str, Any] = {
        "name": name,
        "path": path,
        "sha": sha,
        "size": size,
        "url": self_url,
        "html_url": html_link,
        "git_url": git_url,
        "download_url": self_url,
        "type": "file",
        "_links": {"self": self_url, "git": git_url, "html": html_link},
    }
    if include_content:
        raw = c.get_blob(ctx, sha)
        entry["content"] = base64.b64encode(raw).decode("ascii")
        entry["encoding"] = "base64"
    return entry


def _serialize_dir_listing(
    request: Request,
    ctx: ProviderContext,
    repo: Record,
    ref: str,
    prefix: str,
    tree: dict[str, str],
) -> list[dict[str, Any]]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    seen_dirs: set[str] = set()
    entries: list[dict[str, Any]] = []
    prefix_slash = f"{prefix}/" if prefix else ""

    for path, sha in sorted(tree.items()):
        if prefix_slash and not path.startswith(prefix_slash):
            continue
        remainder = path[len(prefix_slash) :] if prefix_slash else path
        if "/" in remainder:
            sub = remainder.split("/", 1)[0]
            dir_path = f"{prefix_slash}{sub}"
            if dir_path not in seen_dirs:
                seen_dirs.add(dir_path)
                sub_tree = {k: v for k, v in tree.items() if k.startswith(dir_path + "/")}
                dir_sha = c.git_tree_sha(sub_tree)
                self_url = c.api_url(request, ctx, f"/repos/{full_name}/contents/{dir_path}?ref={ref}")
                git_url = c.api_url(request, ctx, f"/repos/{full_name}/git/trees/{dir_sha}")
                html_link = c.html_url(request, ctx, f"/{full_name}/tree/{ref}/{dir_path}")
                entries.append(
                    {
                        "name": sub,
                        "path": dir_path,
                        "sha": dir_sha,
                        "size": 0,
                        "url": self_url,
                        "html_url": html_link,
                        "git_url": git_url,
                        "download_url": None,
                        "type": "dir",
                        "_links": {"self": self_url, "git": git_url, "html": html_link},
                    }
                )
        else:
            entries.append(_serialize_file_entry(request, ctx, repo, ref, path, sha, include_content=False))

    entries.sort(key=lambda e: (0 if e["type"] == "dir" else 1, e["name"]))
    return entries


def _create_repo_record(
    ctx: ProviderContext,
    *,
    owner_login: str,
    owner_type: str,
    creator: Record,
    body: dict[str, Any],
) -> Record:
    raw_name = body.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise c.gh_error(
            422,
            "Repository creation failed.",
            errors=[{"resource": "Repository", "code": "missing_field", "field": "name"}],
        )
    name = raw_name.strip()
    if "/" in name or " " in name:
        raise c.gh_error(422, "Invalid repository name")
    repo_key = f"{owner_login.lower()}/{name.lower()}"
    if ctx.store["repos"].get(repo_key) is not None:
        raise c.gh_error(
            422,
            "Repository creation failed.",
            errors=[
                {
                    "resource": "Repository",
                    "code": "custom",
                    "field": "name",
                    "message": "name already exists on this account",
                }
            ],
        )

    now = c.stamp(ctx)
    default_branch = str(body.get("default_branch") or "main")
    repo_gh_id = c.next_seq(ctx, "next_repo_id")
    private = bool(body.get("private", False))
    members = [creator["login"]] if private else []
    repo: Record = {
        "id": repo_key,
        "gh_id": repo_gh_id,
        "node_id": c.node_id("010:Repository", repo_gh_id),
        "name": name,
        "owner_login": owner_login,
        "owner_type": owner_type,
        "private": private,
        "description": body.get("description"),
        "language": body.get("language"),
        "topics": list(body.get("topics") or []),
        "homepage": body.get("homepage"),
        "default_branch": default_branch,
        "stargazers_count": 0,
        "forks_count": 0,
        "size": 0,
        "has_issues": bool(body.get("has_issues", True)),
        "has_projects": bool(body.get("has_projects", True)),
        "has_wiki": bool(body.get("has_wiki", True)),
        "archived": False,
        "created_at": now,
        "updated_at": now,
        "pushed_at": now,
        "branches": {},
        "protected_branches": [],
        "members": members,
        "next_number": 0,
        "next_milestone_number": 0,
        "next_run_number": 0,
    }
    ctx.store["repos"].put(repo)

    for lbl_name, color, desc, is_default in DEFAULT_LABELS:
        lid = c.next_seq(ctx, "next_label_id")
        ctx.store["labels"].put(
            {
                "id": f"{repo_key}:{lbl_name.lower()}",
                "repo_id": repo_key,
                "gh_id": lid,
                "node_id": c.node_id("05:Label", lid),
                "name": lbl_name,
                "color": color,
                "description": desc,
                "default": is_default,
            }
        )

    if body.get("auto_init"):
        readme_text = f"# {name}\n\n{body.get('description') or ''}\n"
        blob_sha, size = c.put_blob(ctx, readme_text.encode("utf-8"))
        commit = c.create_commit(
            ctx,
            repo,
            tree={"README.md": blob_sha},
            parents=[],
            author=creator,
            message="Initial commit",
            timestamp=now,
        )
        repo["branches"][default_branch] = commit["sha"]
        repo["size"] = max(1, size // 1024)

    return repo


def _sort_repos(repos: list[Record], sort: str, direction: str) -> list[Record]:
    key_map = {
        "created": lambda r: r["created_at"],
        "updated": lambda r: r["updated_at"],
        "pushed": lambda r: r["pushed_at"],
        "full_name": lambda r: r["id"],
    }
    key_fn = key_map.get(sort, key_map["created"])
    reverse = direction.lower() != "asc"
    return sorted(repos, key=key_fn, reverse=reverse)


def _serialize_ref(
    request: Request, ctx: ProviderContext, repo: Record, branch: str, sha: str
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    return {
        "ref": f"refs/heads/{branch}",
        "node_id": c.node_id("03:Ref", f"{full_name}:{branch}"),
        "url": c.api_url(request, ctx, f"/repos/{full_name}/git/refs/heads/{branch}"),
        "object": {
            "sha": sha,
            "type": "commit",
            "url": c.api_url(request, ctx, f"/repos/{full_name}/git/commits/{sha}"),
        },
    }


def _push_payload(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    branch: str,
    before_sha: str,
    commit: Record,
    pusher: Record,
    *,
    added: list[str] | None = None,
    modified: list[str] | None = None,
    removed: list[str] | None = None,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    commit_payload = {
        "id": commit["sha"],
        "tree_id": commit["tree_sha"],
        "distinct": True,
        "message": commit["message"],
        "timestamp": commit["committer_date"],
        "url": c.html_url(request, ctx, f"/{full_name}/commit/{commit['sha']}"),
        "author": {
            "name": commit["author_name"],
            "email": commit["author_email"],
            "username": commit["author_login"],
        },
        "committer": {
            "name": commit["committer_name"],
            "email": commit["committer_email"],
            "username": commit["committer_login"],
        },
        "added": list(added or []),
        "removed": list(removed or []),
        "modified": list(modified or []),
    }
    return {
        "ref": f"refs/heads/{branch}",
        "before": before_sha,
        "after": commit["sha"],
        "pusher": {"name": pusher["login"], "email": pusher["email"]},
        "commits": [commit_payload],
        "head_commit": commit_payload,
    }


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Organizations ---------------------------------------------------------

    @app.get("/orgs/{org}")
    async def get_org(request: Request, org: str) -> dict[str, Any]:
        c.authenticate(request, ctx, required=False)
        record = ctx.store["orgs"].get(org.lower())
        if record is None:
            raise c.gh_error(404, "Not Found")
        return c.serialize_org(request, ctx, record)

    @app.get("/orgs/{org}/repos")
    async def list_org_repos(request: Request, response: Response, org: str) -> list[dict[str, Any]]:
        viewer = c.authenticate(request, ctx, required=False)
        record = ctx.store["orgs"].get(org.lower())
        if record is None:
            raise c.gh_error(404, "Not Found")
        repo_type = request.query_params.get("type", "all").lower()
        repos = [
            r
            for r in ctx.store["repos"]
            if r["owner_login"].lower() == record["login"].lower() and c.can_access_repo(r, viewer)
        ]
        if repo_type == "public":
            repos = [r for r in repos if not r["private"]]
        elif repo_type == "private":
            repos = [r for r in repos if r["private"]]
        sort = request.query_params.get("sort", "created")
        direction = request.query_params.get("direction", "desc")
        repos = _sort_repos(repos, sort, direction)
        page_items = c.paginate(request, response, repos)
        return [c.serialize_repo(request, ctx, r, viewer) for r in page_items]

    @app.post("/orgs/{org}/repos", status_code=201)
    async def create_org_repo(
        request: Request, org: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        org_rec = ctx.store["orgs"].get(org.lower())
        if org_rec is None:
            raise c.gh_error(404, "Not Found")
        repo = _create_repo_record(
            ctx,
            owner_login=org_rec["login"],
            owner_type="Organization",
            creator=user,
            body=body,
        )
        return c.serialize_repo(request, ctx, repo, user)

    @app.get("/orgs/{org}/members")
    async def list_org_members(request: Request, response: Response, org: str) -> list[dict[str, Any]]:
        c.authenticate(request, ctx, required=False)
        org_rec = ctx.store["orgs"].get(org.lower())
        if org_rec is None:
            raise c.gh_error(404, "Not Found")
        role_filter = request.query_params.get("role", "all").lower()
        members = list(ctx.store["users"])
        if role_filter == "admin":
            members = [u for u in members if u.get("_org_role") == "admin"]
        elif role_filter == "member":
            members = [u for u in members if u.get("_org_role") != "admin"]
        members.sort(key=lambda u: u["login"])
        page_items = c.paginate(request, response, members)
        return [c.serialize_user_summary(request, ctx, u) for u in page_items]

    # -- User repositories -----------------------------------------------------

    @app.get("/user/repos")
    async def list_my_repos(request: Request, response: Response) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        visibility = request.query_params.get("visibility", "all").lower()
        repos = [r for r in ctx.store["repos"] if c.can_access_repo(r, user)]
        if visibility == "public":
            repos = [r for r in repos if not r["private"]]
        elif visibility == "private":
            repos = [r for r in repos if r["private"]]
        sort = request.query_params.get("sort", "full_name")
        direction = request.query_params.get("direction", "asc" if sort == "full_name" else "desc")
        repos = _sort_repos(repos, sort, direction)
        page_items = c.paginate(request, response, repos)
        return [c.serialize_repo(request, ctx, r, user) for r in page_items]

    @app.post("/user/repos", status_code=201)
    async def create_user_repo(request: Request, body: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        repo = _create_repo_record(
            ctx,
            owner_login=user["login"],
            owner_type="User",
            creator=user,
            body=body,
        )
        return c.serialize_repo(request, ctx, repo, user)

    # -- Single repository CRUD ------------------------------------------------

    @app.get("/repos/{owner}/{repo}")
    async def get_repo_route(request: Request, owner: str, repo: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        return c.serialize_repo(request, ctx, rec, user)

    @app.patch("/repos/{owner}/{repo}")
    async def patch_repo_route(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        for field in ("description", "homepage", "archived", "has_issues", "has_projects", "has_wiki"):
            if field in body:
                rec[field] = body[field]
        if "private" in body:
            rec["private"] = bool(body["private"])
            if rec["private"] and user["login"] not in rec["members"]:
                rec["members"].append(user["login"])
        if "default_branch" in body:
            branch = str(body["default_branch"])
            if branch not in rec["branches"]:
                raise c.gh_error(422, f"Branch '{branch}' does not exist")
            rec["default_branch"] = branch
        if "topics" in body and isinstance(body["topics"], list):
            rec["topics"] = [str(t) for t in body["topics"]]
        if "name" in body and isinstance(body["name"], str) and body["name"].strip():
            new_name = body["name"].strip()
            new_key = f"{rec['owner_login'].lower()}/{new_name.lower()}"
            if new_key != rec["id"]:
                if ctx.store["repos"].get(new_key) is not None:
                    raise c.gh_error(422, "Repository name already exists")
                old_key = rec["id"]
                ctx.store["repos"].delete(old_key)
                rec["id"] = new_key
                rec["name"] = new_name
                ctx.store["repos"].put(rec)
                for coll_name in (
                    "commits",
                    "labels",
                    "milestones",
                    "issues",
                    "comments",
                    "pulls",
                    "reviews",
                    "workflows",
                    "workflow_runs",
                    "releases",
                    "hooks",
                ):
                    for item in ctx.store[coll_name].values():
                        if item.get("repo_id") == old_key:
                            item["repo_id"] = new_key
        rec["updated_at"] = c.stamp(ctx)
        return c.serialize_repo(request, ctx, rec, user)

    @app.delete("/repos/{owner}/{repo}", status_code=204)
    async def delete_repo_route(request: Request, owner: str, repo: str) -> Response:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        repo_key = rec["id"]
        ctx.store["repos"].delete(repo_key)
        for coll_name in (
            "commits",
            "labels",
            "milestones",
            "issues",
            "comments",
            "pulls",
            "reviews",
            "workflows",
            "workflow_runs",
            "releases",
            "hooks",
        ):
            coll = ctx.store[coll_name]
            for item in [r for r in coll.values() if r.get("repo_id") == repo_key]:
                coll.delete(item["id"])
        return Response(status_code=204)

    # -- Git Contents ----------------------------------------------------------

    def _get_contents_impl(request: Request, owner: str, repo: str, path: str) -> Any:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        ref_param = request.query_params.get("ref")
        if not rec["branches"] and not ref_param:
            raise c.gh_error(404, "This repository is empty.")
        resolved_ref, commit_sha = c.resolve_ref_sha(ctx, rec, ref_param)
        commit = c.get_commit(ctx, rec["id"], commit_sha)
        tree = commit["tree"] if commit else {}
        clean = path.strip("/")
        if not clean:
            return _serialize_dir_listing(request, ctx, rec, resolved_ref, "", tree)
        if clean in tree:
            return _serialize_file_entry(
                request, ctx, rec, resolved_ref, clean, tree[clean], include_content=True
            )
        dir_entries = _serialize_dir_listing(request, ctx, rec, resolved_ref, clean, tree)
        if dir_entries:
            return dir_entries
        raise c.gh_error(404, "Not Found")

    @app.get("/repos/{owner}/{repo}/contents")
    async def get_root_contents(request: Request, owner: str, repo: str) -> Any:
        return _get_contents_impl(request, owner, repo, "")

    @app.get("/repos/{owner}/{repo}/contents/{path:path}")
    async def get_contents(request: Request, owner: str, repo: str, path: str) -> Any:
        return _get_contents_impl(request, owner, repo, path)

    @app.put("/repos/{owner}/{repo}/contents/{path:path}")
    async def put_contents(
        request: Request,
        owner: str,
        repo: str,
        path: str,
        body: dict[str, Any] = Body(default={}),
    ) -> JSONResponse:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        clean = path.strip("/")
        if not clean:
            raise c.gh_error(422, "Invalid path")

        message = body.get("message")
        content_b64 = body.get("content")
        if not isinstance(message, str) or not message.strip():
            raise c.gh_error(422, 'Invalid request. "message" wasn\'t supplied.')
        if not isinstance(content_b64, str):
            raise c.gh_error(422, 'Invalid request. "content" wasn\'t supplied.')
        try:
            raw_bytes = base64.b64decode(content_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise c.gh_error(422, "content is not valid Base64") from exc

        branch = str(body.get("branch") or rec["default_branch"])
        if rec["branches"]:
            if branch not in rec["branches"]:
                raise c.gh_error(404, f"Branch {branch} not found")
            parent_sha = rec["branches"][branch]
            parent_commit = c.get_commit(ctx, rec["id"], parent_sha)
            tree = dict(parent_commit["tree"]) if parent_commit else {}
            parents = [parent_sha]
            before_sha = parent_sha
        else:
            tree = {}
            parents = []
            before_sha = "0" * 40

        supplied_sha = body.get("sha")
        existing_sha = tree.get(clean)
        is_update = existing_sha is not None
        if is_update:
            if not supplied_sha:
                raise c.gh_error(422, 'Invalid request. "sha" wasn\'t supplied.')
            if supplied_sha != existing_sha:
                raise c.gh_error(409, f"{clean} does not match {existing_sha}")
        elif supplied_sha:
            raise c.gh_error(409, f"{clean} does not match supplied sha {supplied_sha}")

        blob_sha, _ = c.put_blob(ctx, raw_bytes)
        tree[clean] = blob_sha
        now = c.stamp(ctx)
        commit = c.create_commit(
            ctx,
            rec,
            tree=tree,
            parents=parents,
            author=user,
            message=message,
            timestamp=now,
        )
        rec["branches"][branch] = commit["sha"]
        rec["pushed_at"] = now
        rec["updated_at"] = now

        await c.emit_event(
            ctx,
            rec,
            "push",
            _push_payload(
                request,
                ctx,
                rec,
                branch,
                before_sha,
                commit,
                user,
                added=[] if is_update else [clean],
                modified=[clean] if is_update else [],
            ),
            request=request,
            sender=user,
        )

        payload = {
            "content": _serialize_file_entry(
                request, ctx, rec, branch, clean, blob_sha, include_content=False
            ),
            "commit": c.serialize_git_commit_summary(request, ctx, rec, commit),
        }
        return JSONResponse(payload, status_code=200 if is_update else 201)

    @app.delete("/repos/{owner}/{repo}/contents/{path:path}")
    async def delete_contents(
        request: Request,
        owner: str,
        repo: str,
        path: str,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        clean = path.strip("/")
        message = body.get("message")
        supplied_sha = body.get("sha")
        if not isinstance(message, str) or not message.strip():
            raise c.gh_error(422, 'Invalid request. "message" wasn\'t supplied.')
        if not isinstance(supplied_sha, str) or not supplied_sha:
            raise c.gh_error(422, 'Invalid request. "sha" wasn\'t supplied.')

        branch = str(body.get("branch") or rec["default_branch"])
        if branch not in rec["branches"]:
            raise c.gh_error(404, f"Branch {branch} not found")
        parent_sha = rec["branches"][branch]
        parent_commit = c.get_commit(ctx, rec["id"], parent_sha)
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        if clean not in tree:
            raise c.gh_error(404, "Not Found")
        if tree[clean] != supplied_sha:
            raise c.gh_error(409, f"{clean} does not match {tree[clean]}")

        del tree[clean]
        now = c.stamp(ctx)
        commit = c.create_commit(
            ctx,
            rec,
            tree=tree,
            parents=[parent_sha],
            author=user,
            message=message,
            timestamp=now,
        )
        rec["branches"][branch] = commit["sha"]
        rec["pushed_at"] = now
        rec["updated_at"] = now

        await c.emit_event(
            ctx,
            rec,
            "push",
            _push_payload(request, ctx, rec, branch, parent_sha, commit, user, removed=[clean]),
            request=request,
            sender=user,
        )
        return {
            "content": None,
            "commit": c.serialize_git_commit_summary(request, ctx, rec, commit),
        }

    # -- Branches & Git Refs ---------------------------------------------------

    @app.get("/repos/{owner}/{repo}/branches")
    async def list_branches(
        request: Request, response: Response, owner: str, repo: str
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        full_name = f"{rec['owner_login']}/{rec['name']}"
        protected = set(rec.get("protected_branches", []))
        items = [
            {
                "name": name,
                "commit": {
                    "sha": sha,
                    "url": c.api_url(request, ctx, f"/repos/{full_name}/commits/{sha}"),
                },
                "protected": name in protected,
            }
            for name, sha in sorted(rec["branches"].items())
        ]
        return c.paginate(request, response, items)

    @app.get("/repos/{owner}/{repo}/branches/{branch:path}")
    async def get_branch(request: Request, owner: str, repo: str, branch: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        sha = rec["branches"].get(branch)
        if sha is None:
            raise c.gh_error(404, "Branch not found")
        commit = c.get_commit(ctx, rec["id"], sha)
        assert commit is not None
        return {
            "name": branch,
            "commit": c.serialize_commit(request, ctx, rec, commit),
            "protected": branch in rec.get("protected_branches", []),
        }

    @app.get("/repos/{owner}/{repo}/git/ref/heads/{branch:path}")
    @app.get("/repos/{owner}/{repo}/git/refs/heads/{branch:path}")
    async def get_git_ref(request: Request, owner: str, repo: str, branch: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        sha = rec["branches"].get(branch)
        if sha is None:
            raise c.gh_error(404, "Not Found")
        return _serialize_ref(request, ctx, rec, branch, sha)

    @app.post("/repos/{owner}/{repo}/git/refs", status_code=201)
    async def create_git_ref(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        ref = body.get("ref")
        sha = body.get("sha")
        if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
            raise c.gh_error(422, 'Invalid request. "ref" must start with "refs/heads/".')
        if not isinstance(sha, str) or c.get_commit(ctx, rec["id"], sha) is None:
            raise c.gh_error(422, "Object does not exist")
        branch = ref[len("refs/heads/") :]
        if not branch:
            raise c.gh_error(422, "Invalid branch name")
        if branch in rec["branches"]:
            raise c.gh_error(422, "Reference already exists")
        rec["branches"][branch] = sha
        rec["updated_at"] = c.stamp(ctx)
        return _serialize_ref(request, ctx, rec, branch, sha)

    @app.patch("/repos/{owner}/{repo}/git/refs/heads/{branch:path}")
    async def update_git_ref(
        request: Request, owner: str, repo: str, branch: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        if branch not in rec["branches"]:
            raise c.gh_error(404, "Reference does not exist")
        sha = body.get("sha")
        if not isinstance(sha, str) or c.get_commit(ctx, rec["id"], sha) is None:
            raise c.gh_error(422, "Object does not exist")
        rec["branches"][branch] = sha
        rec["updated_at"] = c.stamp(ctx)
        return _serialize_ref(request, ctx, rec, branch, sha)

    @app.delete("/repos/{owner}/{repo}/git/refs/heads/{branch:path}", status_code=204)
    async def delete_git_ref(request: Request, owner: str, repo: str, branch: str) -> Response:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        if branch not in rec["branches"]:
            raise c.gh_error(422, "Reference does not exist")
        if branch == rec["default_branch"]:
            raise c.gh_error(422, "Cannot delete the default branch")
        del rec["branches"][branch]
        return Response(status_code=204)

    # -- Commits ---------------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/commits")
    async def list_commits(
        request: Request, response: Response, owner: str, repo: str
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        if not rec["branches"]:
            return []
        _, tip_sha = c.resolve_ref_sha(ctx, rec, request.query_params.get("sha"))
        commits = c.commit_ancestors(ctx, rec["id"], tip_sha)

        author_filter = request.query_params.get("author")
        if author_filter:
            needle = author_filter.lower()
            commits = [
                cm
                for cm in commits
                if cm["author_login"].lower() == needle or cm["author_email"].lower() == needle
            ]
        path_filter = request.query_params.get("path")
        if path_filter:
            clean_path = path_filter.strip("/")
            filtered: list[Record] = []
            for cm in commits:
                parent_tree: dict[str, str] = {}
                if cm["parents"]:
                    parent = c.get_commit(ctx, rec["id"], cm["parents"][0])
                    if parent is not None:
                        parent_tree = parent["tree"]
                if cm["tree"].get(clean_path) != parent_tree.get(clean_path):
                    filtered.append(cm)
            commits = filtered
        since = request.query_params.get("since")
        if since:
            since_dt = parse_instant(since)
            commits = [cm for cm in commits if parse_instant(cm["committer_date"]) >= since_dt]
        until = request.query_params.get("until")
        if until:
            until_dt = parse_instant(until)
            commits = [cm for cm in commits if parse_instant(cm["committer_date"]) <= until_dt]

        page_items = c.paginate(request, response, commits)
        return [c.serialize_commit(request, ctx, rec, cm) for cm in page_items]

    @app.get("/repos/{owner}/{repo}/commits/{ref:path}")
    async def get_commit_route(request: Request, owner: str, repo: str, ref: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        _, sha = c.resolve_ref_sha(ctx, rec, ref)
        commit = c.get_commit(ctx, rec["id"], sha)
        if commit is None:
            raise c.gh_error(404, "Not Found")
        return c.serialize_commit(request, ctx, rec, commit, include_files=True)

    # -- Repository Webhooks ---------------------------------------------------

    @app.get("/repos/{owner}/{repo}/hooks")
    async def list_hooks(request: Request, response: Response, owner: str, repo: str) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user)
        hooks = [h for h in ctx.store["hooks"] if h["repo_id"] == rec["id"]]
        hooks.sort(key=lambda h: h["gh_id"])
        page_items = c.paginate(request, response, hooks)
        return [c.serialize_hook(request, ctx, rec, h) for h in page_items]

    @app.post("/repos/{owner}/{repo}/hooks", status_code=201)
    async def create_hook(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        config = body.get("config")
        if not isinstance(config, dict) or not isinstance(config.get("url"), str):
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "config.url", "code": "missing"}])
        parsed = urlsplit(config["url"])
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "config.url", "code": "invalid"}])

        events = body.get("events") or ["push"]
        if not isinstance(events, list) or not all(isinstance(e, str) for e in events):
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "events", "code": "invalid"}])

        now = c.stamp(ctx)
        hid = c.next_seq(ctx, "next_hook_id")
        hook: Record = {
            "id": str(hid),
            "gh_id": hid,
            "repo_id": rec["id"],
            "name": str(body.get("name") or "web"),
            "active": bool(body.get("active", True)),
            "events": list(events),
            "url": config["url"],
            "content_type": str(config.get("content_type") or "json"),
            "secret": str(config.get("secret") or ""),
            "insecure_ssl": str(config.get("insecure_ssl") or "0"),
            "created_at": now,
            "updated_at": now,
        }
        ctx.store["hooks"].put(hook)
        return c.serialize_hook(request, ctx, rec, hook)

    @app.get("/repos/{owner}/{repo}/hooks/{hook_id}")
    async def get_hook(request: Request, owner: str, repo: str, hook_id: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user)
        hook = ctx.store["hooks"].get(str(hook_id))
        if hook is None or hook["repo_id"] != rec["id"]:
            raise c.gh_error(404, "Not Found")
        return c.serialize_hook(request, ctx, rec, hook)

    @app.delete("/repos/{owner}/{repo}/hooks/{hook_id}", status_code=204)
    async def delete_hook(request: Request, owner: str, repo: str, hook_id: int) -> Response:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        hook = ctx.store["hooks"].get(str(hook_id))
        if hook is None or hook["repo_id"] != rec["id"]:
            raise c.gh_error(404, "Not Found")
        ctx.store["hooks"].delete(str(hook_id))
        return Response(status_code=204)

    @app.post("/repos/{owner}/{repo}/hooks/{hook_id}/pings", status_code=204)
    async def ping_hook(request: Request, owner: str, repo: str, hook_id: int) -> Response:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        hook = ctx.store["hooks"].get(str(hook_id))
        if hook is None or hook["repo_id"] != rec["id"]:
            raise c.gh_error(404, "Not Found")
        await c.emit_event(
            ctx,
            rec,
            "ping",
            {
                "zen": "Speak like a human.",
                "hook_id": hook["gh_id"],
                "hook": c.serialize_hook(request, ctx, rec, hook),
            },
            request=request,
            sender=user,
        )
        return Response(status_code=204)
