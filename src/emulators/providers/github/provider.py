"""GitHub REST API v3 provider definition, headers middleware, and simulator actions."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.errors import EmulatorError
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.github import common as c


class GitHub(Provider):
    name = "github"
    defer_routes = True
    title = "GitHub REST API"
    default_port = 44157
    hosts = ("api.github.com", "github.com", "uploads.github.com")
    description = (
        "GitHub REST API v3 emulator: orgs, users, repos, git contents/branches/commits, "
        "issues, pull requests, reviews, merges, Actions workflows, releases, search, OAuth, and signed webhooks."
    )
    credentials = {
        "pat": "ghp_halcyon_local (Authorization: Bearer ghp_halcyon_local or token ghp_halcyon_local; override via EMULATORS_GITHUB_TOKEN)",
        "oauth": "GET https://github.com/login/oauth/authorize + POST https://github.com/login/oauth/access_token",
        "tokens": "POST /_emulator/tokens with user=<person id, email, or GitHub login>",
        "org": c.ORG_LOGIN,
        "default_admin": "arjun-mehta (p035)",
    }

    def __init__(self) -> None:
        super().__init__()
        from emulators.providers.github.auth import mint_token

        self.actions["mint_token"] = mint_token
        self.actions["push_commit"] = push_commit
        self.actions["complete_workflow_run"] = complete_workflow_run

    def error_body(self, status: int, code: str, message: str) -> Any:
        return {
            "message": message,
            "documentation_url": c.DOCS_URL,
            "status": str(status),
        }

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        return {"X-GitHub-Api-Version": c.API_VERSION}

    def seed(self, ctx: ProviderContext) -> None:
        from emulators.providers.github.seed import seed

        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        from emulators.providers.github import actions_search, auth, issues, repos

        @app.middleware("http")
        async def _github_headers(request: Request, call_next: Any) -> Response:
            path = c.relative_path(request)
            if path.startswith(("/_emulator", "/login/oauth")):
                return await call_next(request)
            try:
                actor = c.authenticate(request, ctx, required=False)
            except EmulatorError:
                # Let authentication failures keep their own response and leave user budgets intact.
                return await call_next(request)
            resource = "core"
            window = 3600
            if actor:
                identity = actor["login"]
                limit = c.RATE_LIMIT_MAX
                grant = ctx.tokens.resolve(c.extract_token(request))
                enterprise_clients = (ctx.setting("ENTERPRISE_CLIENTS", "") or "").split(",")
                if grant and grant.client_id and grant.client_id in enterprise_clients:
                    limit = 15000
            else:
                identity = request.client.host if request.client else "local"
                limit = 60
            if path.startswith("/search/"):
                resource = "code_search" if path == "/search/code" else "search"
                window = 60
                limit = 30 if actor and resource == "search" else 10
            now = ctx.clock.timestamp()
            # Reserve before dispatch so an exhausted write never reaches the repository.
            buckets = ctx.store.meta.setdefault("github_rate_limits", {})
            key = f"{resource}:{'user' if actor else 'ip'}:{identity}"
            if key not in buckets or buckets[key]["reset"] <= now:
                buckets[key] = {"used": 0, "reset": now + window}
            bucket = buckets[key]
            if bucket["used"] >= limit:
                response = JSONResponse(
                    self.error_body(403, "rate_limit", "API rate limit exceeded."), status_code=403
                )
            else:
                bucket["used"] += 1
                response = await call_next(request)
            response.headers.setdefault("X-GitHub-Api-Version", c.API_VERSION)
            response.headers["X-RateLimit-Limit"] = str(limit)
            response.headers["X-RateLimit-Remaining"] = str(max(0, limit - bucket["used"]))
            response.headers["X-RateLimit-Used"] = str(bucket["used"])
            response.headers["X-RateLimit-Reset"] = str(bucket["reset"])
            response.headers["X-RateLimit-Resource"] = resource
            return response

        for module in (auth, repos, issues, actions_search):
            module.register(app, ctx)


def _resolve_repo_for_action(ctx: ProviderContext, raw_repo: Any) -> Record:
    if not isinstance(raw_repo, str) or not raw_repo.strip():
        raise c.gh_error(422, 'Action requires "repo" (e.g. "halcyonadvisory/halcyon-platform")')
    name = raw_repo.strip()
    key = name.lower() if "/" in name else f"{c.ORG_LOGIN}/{name.lower()}"
    repo = ctx.store["repos"].get(key)
    if repo is None:
        raise c.gh_error(404, f"Repository '{name}' not found")
    return repo


async def push_commit(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate a git push of file changes to a repository branch and emit a signed ``push`` webhook."""
    from emulators.providers.github.repos import _push_payload

    repo = _resolve_repo_for_action(ctx, payload.get("repo"))
    branch = str(payload.get("branch") or repo["default_branch"])
    files = payload.get("files")
    if not isinstance(files, dict) or not files:
        raise c.gh_error(
            422, 'Action requires non-empty "files" dict mapping path -> content (or null to delete)'
        )

    author = c.find_user(ctx, str(payload.get("author") or c.DEFAULT_ADMIN_PERSON_ID))
    if author is None:
        raise c.gh_error(422, "Unknown author")

    if branch in repo["branches"]:
        parent_sha = repo["branches"][branch]
        parent_commit = c.get_commit(ctx, repo["id"], parent_sha)
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        parents = [parent_sha]
        before_sha = parent_sha
    elif payload.get("create_branch"):
        default_sha = repo["branches"].get(repo["default_branch"])
        parent_commit = c.get_commit(ctx, repo["id"], default_sha) if default_sha else None
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        parents = [default_sha] if default_sha else []
        before_sha = default_sha or ("0" * 40)
    else:
        raise c.gh_error(404, f"Branch '{branch}' not found")

    added: list[str] = []
    modified: list[str] = []
    removed: list[str] = []
    for raw_path, content in files.items():
        clean = str(raw_path).strip("/")
        if content is None:
            if clean in tree:
                del tree[clean]
                removed.append(clean)
        else:
            raw_bytes = content.encode("utf-8") if isinstance(content, str) else bytes(content)
            blob_sha, _ = c.put_blob(ctx, raw_bytes)
            if clean in tree:
                modified.append(clean)
            else:
                added.append(clean)
            tree[clean] = blob_sha

    message = str(payload.get("message") or "Simulated commit")
    now = c.stamp(ctx)
    commit = c.create_commit(
        ctx,
        repo,
        tree=tree,
        parents=parents,
        author=author,
        message=message,
        timestamp=now,
    )
    repo["branches"][branch] = commit["sha"]
    repo["pushed_at"] = now
    repo["updated_at"] = now

    for pr in ctx.store["pulls"]:
        if pr["repo_id"] == repo["id"] and pr["state"] == "open" and pr["head_ref"] == branch:
            pr["head_sha"] = commit["sha"]
            pr["updated_at"] = now

    await c.emit_event(
        ctx,
        repo,
        "push",
        _push_payload(
            None,
            ctx,
            repo,
            branch,
            before_sha,
            commit,
            author,
            added=added,
            modified=modified,
            removed=removed,
        ),
        sender=author,
    )
    return c.serialize_commit(None, ctx, repo, commit, include_files=True)


async def complete_workflow_run(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Complete a queued or in-progress GitHub Actions workflow run and emit ``workflow_run`` webhook."""
    run_id = payload.get("run_id")
    if run_id is None:
        raise c.gh_error(422, 'Action requires "run_id"')
    run = ctx.store["workflow_runs"].get(str(run_id))
    if run is None:
        raise c.gh_error(404, f"Workflow run '{run_id}' not found")
    repo = ctx.store["repos"].get(run["repo_id"])
    if repo is None:
        raise c.gh_error(404, "Repository not found")

    conclusion = str(payload.get("conclusion") or "success").lower()
    allowed_conclusions = {
        "success",
        "failure",
        "cancelled",
        "skipped",
        "timed_out",
        "action_required",
        "neutral",
        "stale",
    }
    if conclusion not in allowed_conclusions:
        raise c.gh_error(422, f"Invalid conclusion '{conclusion}'")

    status = str(payload.get("status") or "completed").lower()
    if status not in ("queued", "in_progress", "completed"):
        raise c.gh_error(422, f"Invalid status '{status}'")

    now = c.stamp(ctx)
    run["status"] = status
    run["conclusion"] = conclusion if status == "completed" else None
    run["updated_at"] = now

    actor = c.find_user(ctx, run["actor_login"])
    wf = ctx.store["workflows"].get(str(run["workflow_id"]))
    wire = c.serialize_workflow_run(None, ctx, repo, run)
    event_payload: dict[str, Any] = {
        "action": "completed" if status == "completed" else "in_progress",
        "workflow_run": wire,
    }
    if wf is not None:
        event_payload["workflow"] = c.serialize_workflow(None, ctx, repo, wf)
    await c.emit_event(ctx, repo, "workflow_run", event_payload, sender=actor)
    return wire
