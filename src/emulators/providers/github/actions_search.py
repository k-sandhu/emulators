"""GitHub Actions workflows & runs, repository releases, and GitHub Search endpoints."""

from __future__ import annotations

import shlex
from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.github import common as c


def _find_workflow(ctx: ProviderContext, repo: Record, workflow_id: str) -> Record | None:
    needle = workflow_id.strip()
    for wf in ctx.store["workflows"]:
        if wf["repo_id"] != repo["id"]:
            continue
        if str(wf["gh_id"]) == needle or wf["path"] == needle or wf["path"].rsplit("/", 1)[-1] == needle:
            return wf
    return None


def _parse_search_query(q: str) -> tuple[list[str], dict[str, list[str]]]:
    """Split a GitHub search query into ``(free_terms, qualifiers_map)``."""
    try:
        tokens = shlex.split(q)
    except ValueError:
        tokens = q.split()
    terms: list[str] = []
    qualifiers: dict[str, list[str]] = {}
    for tok in tokens:
        if ":" in tok and not tok.startswith(":"):
            k, v = tok.split(":", 1)
            qualifiers.setdefault(k.lower(), []).append(v)
        else:
            terms.append(tok.lower())
    return terms, qualifiers


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Actions Workflows & Runs ----------------------------------------------

    @app.get("/repos/{owner}/{repo}/actions/workflows")
    async def list_workflows(request: Request, response: Response, owner: str, repo: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        workflows = [wf for wf in ctx.store["workflows"] if wf["repo_id"] == rec["id"]]
        workflows.sort(key=lambda wf: wf["gh_id"])
        page_items = c.paginate(request, response, workflows)
        return {
            "total_count": len(workflows),
            "workflows": [c.serialize_workflow(request, ctx, rec, wf) for wf in page_items],
        }

    @app.get("/repos/{owner}/{repo}/actions/workflows/{workflow_id}")
    async def get_workflow(request: Request, owner: str, repo: str, workflow_id: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        wf = _find_workflow(ctx, rec, workflow_id)
        if wf is None:
            raise c.gh_error(404, "Not Found")
        return c.serialize_workflow(request, ctx, rec, wf)

    @app.post("/repos/{owner}/{repo}/actions/workflows/{workflow_id}/dispatches", status_code=204)
    async def dispatch_workflow(
        request: Request,
        owner: str,
        repo: str,
        workflow_id: str,
        body: dict[str, Any] = Body(default={}),
    ) -> Response:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        wf = _find_workflow(ctx, rec, workflow_id)
        if wf is None:
            raise c.gh_error(404, "Not Found")
        ref = body.get("ref")
        if not isinstance(ref, str) or not ref.strip():
            raise c.gh_error(422, 'Invalid request. "ref" is required.')
        branch = ref.strip()
        if branch.startswith("refs/heads/"):
            branch = branch[len("refs/heads/") :]
        if branch not in rec["branches"]:
            raise c.gh_error(422, f"No ref found for: {ref}")

        head_sha = rec["branches"][branch]
        inputs = body.get("inputs") or {}
        if not isinstance(inputs, dict):
            raise c.gh_error(422, "inputs must be an object")

        rec["next_run_number"] += 1
        run_id = c.next_seq(ctx, "next_run_id")
        now = c.stamp(ctx)
        run: Record = {
            "id": str(run_id),
            "gh_id": run_id,
            "node_id": c.node_id("011:WorkflowRun", run_id),
            "repo_id": rec["id"],
            "workflow_id": wf["gh_id"],
            "name": wf["name"],
            "path": wf["path"],
            "display_title": wf["name"],
            "run_number": rec["next_run_number"],
            "event": "workflow_dispatch",
            "status": "queued",
            "conclusion": None,
            "head_branch": branch,
            "head_sha": head_sha,
            "actor_login": user["login"],
            "created_at": now,
            "updated_at": now,
            "run_started_at": now,
            "inputs": dict(inputs),
        }
        ctx.store["workflow_runs"].put(run)
        await c.emit_event(
            ctx,
            rec,
            "workflow_run",
            {
                "action": "requested",
                "workflow": c.serialize_workflow(request, ctx, rec, wf),
                "workflow_run": c.serialize_workflow_run(request, ctx, rec, run),
            },
            request=request,
            sender=user,
        )
        return Response(status_code=204)

    @app.get("/repos/{owner}/{repo}/actions/runs")
    async def list_workflow_runs(
        request: Request, response: Response, owner: str, repo: str
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        query = request.query_params
        runs = [r for r in ctx.store["workflow_runs"] if r["repo_id"] == rec["id"]]
        if actor := query.get("actor"):
            runs = [r for r in runs if r["actor_login"].lower() == actor.lower()]
        if branch := query.get("branch"):
            runs = [r for r in runs if r["head_branch"] == branch]
        if event := query.get("event"):
            runs = [r for r in runs if r["event"] == event]
        if status := query.get("status"):
            runs = [r for r in runs if r["status"] == status or r.get("conclusion") == status]
        runs.sort(key=lambda r: (r["created_at"], r["gh_id"]), reverse=True)
        page_items = c.paginate(request, response, runs)
        return {
            "total_count": len(runs),
            "workflow_runs": [c.serialize_workflow_run(request, ctx, rec, r) for r in page_items],
        }

    @app.get("/repos/{owner}/{repo}/actions/runs/{run_id}")
    async def get_workflow_run(request: Request, owner: str, repo: str, run_id: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        run = ctx.store["workflow_runs"].get(str(run_id))
        if run is None or run["repo_id"] != rec["id"]:
            raise c.gh_error(404, "Not Found")
        return c.serialize_workflow_run(request, ctx, rec, run)

    # -- Releases --------------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/releases")
    async def list_releases(
        request: Request, response: Response, owner: str, repo: str
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        releases = [rel for rel in ctx.store["releases"] if rel["repo_id"] == rec["id"]]
        releases.sort(key=lambda rel: (rel["created_at"], rel["gh_id"]), reverse=True)
        page_items = c.paginate(request, response, releases)
        return [c.serialize_release(request, ctx, rec, rel) for rel in page_items]

    @app.get("/repos/{owner}/{repo}/releases/latest")
    async def get_latest_release(request: Request, owner: str, repo: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        releases = [
            rel
            for rel in ctx.store["releases"]
            if rel["repo_id"] == rec["id"] and not rel["draft"] and not rel["prerelease"]
        ]
        if not releases:
            raise c.gh_error(404, "Not Found")
        releases.sort(key=lambda rel: (rel["created_at"], rel["gh_id"]), reverse=True)
        return c.serialize_release(request, ctx, rec, releases[0])

    @app.get("/repos/{owner}/{repo}/releases/tags/{tag:path}")
    async def get_release_by_tag(request: Request, owner: str, repo: str, tag: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        for rel in ctx.store["releases"]:
            if rel["repo_id"] == rec["id"] and rel["tag_name"] == tag:
                return c.serialize_release(request, ctx, rec, rel)
        raise c.gh_error(404, "Not Found")

    @app.get("/repos/{owner}/{repo}/releases/{release_id}")
    async def get_release(request: Request, owner: str, repo: str, release_id: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        rel = ctx.store["releases"].get(str(release_id))
        if rel is None or rel["repo_id"] != rec["id"]:
            raise c.gh_error(404, "Not Found")
        return c.serialize_release(request, ctx, rec, rel)

    @app.post("/repos/{owner}/{repo}/releases", status_code=201)
    async def create_release(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        tag_name = body.get("tag_name")
        if not isinstance(tag_name, str) or not tag_name.strip():
            raise c.gh_error(
                422,
                "Validation Failed",
                errors=[{"resource": "Release", "field": "tag_name", "code": "missing_field"}],
            )
        tag = tag_name.strip()
        for existing in ctx.store["releases"]:
            if existing["repo_id"] == rec["id"] and existing["tag_name"] == tag:
                raise c.gh_error(
                    422,
                    "Validation Failed",
                    errors=[{"resource": "Release", "field": "tag_name", "code": "already_exists"}],
                )

        now = c.stamp(ctx)
        draft = bool(body.get("draft", False))
        prerelease = bool(body.get("prerelease", False))
        rel_id = c.next_seq(ctx, "next_release_id")
        rel: Record = {
            "id": str(rel_id),
            "gh_id": rel_id,
            "node_id": c.node_id("07:Release", rel_id),
            "repo_id": rec["id"],
            "tag_name": tag,
            "target_commitish": str(body.get("target_commitish") or rec["default_branch"]),
            "name": str(body.get("name") or tag),
            "body": str(body.get("body") or ""),
            "draft": draft,
            "prerelease": prerelease,
            "author_login": user["login"],
            "created_at": now,
            "published_at": None if draft else now,
        }
        ctx.store["releases"].put(rel)
        wire = c.serialize_release(request, ctx, rec, rel)
        await c.emit_event(
            ctx,
            rec,
            "release",
            {"action": "created" if draft else "published", "release": wire},
            request=request,
            sender=user,
        )
        return wire

    # -- Search ----------------------------------------------------------------

    @app.get("/search/repositories")
    async def search_repositories(request: Request, response: Response) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        q = request.query_params.get("q", "").strip()
        if not q:
            raise c.gh_error(
                422, "Validation Failed", errors=[{"resource": "Search", "field": "q", "code": "missing"}]
            )
        terms, quals = _parse_search_query(q)

        matches: list[Record] = []
        for repo in ctx.store["repos"]:
            if not c.can_access_repo(repo, viewer):
                continue
            if "org" in quals and repo["owner_login"].lower() not in {o.lower() for o in quals["org"]}:
                continue
            if "user" in quals and repo["owner_login"].lower() not in {u.lower() for u in quals["user"]}:
                continue
            if "language" in quals:
                lang = (repo.get("language") or "").lower()
                if lang not in {v.lower() for v in quals["language"]}:
                    continue
            if "is" in quals:
                flags = {v.lower() for v in quals["is"]}
                if "private" in flags and not repo["private"]:
                    continue
                if "public" in flags and repo["private"]:
                    continue
            if "topic" in quals:
                topics = {t.lower() for t in repo.get("topics", [])}
                if not all(t.lower() in topics for t in quals["topic"]):
                    continue

            haystack = " ".join(
                [
                    repo["name"],
                    repo["id"],
                    repo.get("description") or "",
                    " ".join(repo.get("topics", [])),
                ]
            ).lower()
            if all(term in haystack for term in terms):
                matches.append(repo)

        sort = request.query_params.get("sort", "").lower()
        order = request.query_params.get("order", "desc").lower()
        reverse = order != "asc"
        if sort == "stars":
            matches.sort(key=lambda r: r.get("stargazers_count", 0), reverse=reverse)
        elif sort == "forks":
            matches.sort(key=lambda r: r.get("forks_count", 0), reverse=reverse)
        elif sort == "updated":
            matches.sort(key=lambda r: r["updated_at"], reverse=reverse)
        else:
            matches.sort(key=lambda r: (r.get("stargazers_count", 0), r["name"]), reverse=True)

        page_items = c.paginate(request, response, matches)
        return {
            "total_count": len(matches),
            "incomplete_results": False,
            "items": [{**c.serialize_repo(request, ctx, r, viewer), "score": 1.0} for r in page_items],
        }

    @app.get("/search/issues")
    async def search_issues(request: Request, response: Response) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        q = request.query_params.get("q", "").strip()
        if not q:
            raise c.gh_error(
                422, "Validation Failed", errors=[{"resource": "Search", "field": "q", "code": "missing"}]
            )
        terms, quals = _parse_search_query(q)

        accessible_repos = {r["id"]: r for r in ctx.store["repos"] if c.can_access_repo(r, viewer)}
        candidates: list[tuple[Record, Record, bool]] = []
        for issue in ctx.store["issues"]:
            repo = accessible_repos.get(issue["repo_id"])
            if repo is not None:
                candidates.append((repo, issue, False))
        for pr in ctx.store["pulls"]:
            repo = accessible_repos.get(pr["repo_id"])
            if repo is not None:
                candidates.append((repo, pr, True))

        is_flags = {v.lower() for v in quals.get("is", [])}
        type_flags = {v.lower() for v in quals.get("type", [])}
        wanted_states = {v.lower() for v in quals.get("state", [])}
        if "open" in is_flags:
            wanted_states.add("open")
        if "closed" in is_flags:
            wanted_states.add("closed")

        matches: list[tuple[Record, Record, bool]] = []
        for repo, item, is_pr in candidates:
            if ("issue" in is_flags or "issue" in type_flags) and is_pr:
                continue
            if ("pr" in is_flags or "pr" in type_flags or "pull-request" in is_flags) and not is_pr:
                continue
            if "merged" in is_flags and not item.get("merged"):
                continue
            if "unmerged" in is_flags and item.get("merged"):
                continue
            if wanted_states and item["state"].lower() not in wanted_states:
                continue
            if "repo" in quals and repo["id"].lower() not in {r.lower() for r in quals["repo"]}:
                continue
            if "org" in quals and repo["owner_login"].lower() not in {o.lower() for o in quals["org"]}:
                continue
            if "author" in quals and item["user_login"].lower() not in {a.lower() for a in quals["author"]}:
                continue
            if "assignee" in quals:
                assignees = {a.lower() for a in item.get("assignee_logins", [])}
                if not any(a.lower() in assignees for a in quals["assignee"]):
                    continue
            if "label" in quals:
                item_labels = {lbl.lower() for lbl in item.get("labels", [])}
                if not all(lbl.lower() in item_labels for lbl in quals["label"]):
                    continue
            haystack = f"{item['title']} {item.get('body') or ''}".lower()
            if all(term in haystack for term in terms):
                matches.append((repo, item, is_pr))

        sort = request.query_params.get("sort", "created").lower()
        order = request.query_params.get("order", "desc").lower()
        reverse = order != "asc"
        if sort == "updated":
            matches.sort(key=lambda pair: (pair[1]["updated_at"], pair[1]["number"]), reverse=reverse)
        else:
            matches.sort(key=lambda pair: (pair[1]["created_at"], pair[1]["number"]), reverse=reverse)

        page_items = c.paginate(request, response, matches)
        return {
            "total_count": len(matches),
            "incomplete_results": False,
            "items": [
                {**c.serialize_issue(request, ctx, repo, item, is_pr=is_pr), "score": 1.0}
                for repo, item, is_pr in page_items
            ],
        }

    @app.get("/search/code")
    async def search_code(request: Request, response: Response) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        q = request.query_params.get("q", "").strip()
        if not q:
            raise c.gh_error(
                422, "Validation Failed", errors=[{"resource": "Search", "field": "q", "code": "missing"}]
            )
        terms, quals = _parse_search_query(q)

        matches: list[dict[str, Any]] = []
        for repo in ctx.store["repos"]:
            if not c.can_access_repo(repo, viewer):
                continue
            if "repo" in quals and repo["id"].lower() not in {r.lower() for r in quals["repo"]}:
                continue
            if "org" in quals and repo["owner_login"].lower() not in {o.lower() for o in quals["org"]}:
                continue
            if "language" in quals:
                lang = (repo.get("language") or "").lower()
                if lang not in {v.lower() for v in quals["language"]}:
                    continue

            default_branch = repo["default_branch"]
            tip_sha = repo["branches"].get(default_branch)
            if not tip_sha:
                continue
            commit = c.get_commit(ctx, repo["id"], tip_sha)
            if commit is None:
                continue
            full_name = f"{repo['owner_login']}/{repo['name']}"
            repo_summary = {
                "id": repo["gh_id"],
                "node_id": repo["node_id"],
                "name": repo["name"],
                "full_name": full_name,
                "private": repo["private"],
                "owner": c.owner_summary(request, ctx, repo["owner_login"], repo["owner_type"]),
                "html_url": c.html_url(request, ctx, f"/{full_name}"),
                "description": repo.get("description"),
                "url": c.api_url(request, ctx, f"/repos/{full_name}"),
            }

            for path, blob_sha in sorted(commit["tree"].items()):
                filename = path.rsplit("/", 1)[-1]
                if "filename" in quals and not any(f.lower() in filename.lower() for f in quals["filename"]):
                    continue
                if "path" in quals and not any(p.lower() in path.lower() for p in quals["path"]):
                    continue
                if "extension" in quals:
                    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
                    if ext not in {e.lstrip(".").lower() for e in quals["extension"]}:
                        continue

                text = c.get_blob(ctx, blob_sha).decode("utf-8", errors="replace").lower()
                haystack = f"{path.lower()}\n{text}"
                if all(term in haystack for term in terms):
                    matches.append(
                        {
                            "name": filename,
                            "path": path,
                            "sha": blob_sha,
                            "url": c.api_url(
                                request, ctx, f"/repos/{full_name}/contents/{path}?ref={tip_sha}"
                            ),
                            "git_url": c.api_url(request, ctx, f"/repos/{full_name}/git/blobs/{blob_sha}"),
                            "html_url": c.html_url(request, ctx, f"/{full_name}/blob/{tip_sha}/{path}"),
                            "repository": repo_summary,
                            "score": 1.0,
                        }
                    )

        page_items = c.paginate(request, response, matches)
        return {
            "total_count": len(matches),
            "incomplete_results": False,
            "items": page_items,
        }
