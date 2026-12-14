"""GitLab REST API v4 provider definition, encoded-slash ASGI middleware, and simulator actions."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

from emulators.core.provider import Provider, ProviderContext
from emulators.providers.gitlab import common as c

_ENCODED_SLASH_RE = re.compile(r"%2[fF]")


class EncodedSlashMiddleware:
    """Preserve percent-encoded slashes (``%2F``) inside GitLab path parameters.

    GitLab REST API v4 addresses projects and groups via URL-encoded full paths
    (e.g. ``/api/v4/projects/halcyon%2Fplatform/repository/files/src%2Fhalcyon%2Fapi.py``).
    ASGI decodes ``%2F`` into ``/`` before Starlette routing, which would split one path
    segment into multiple segments. Rewriting ``%2F`` to a safe sentinel per slash-delimited
    segment from ``scope["raw_path"]`` lets FastAPI route cleanly while handlers restore ``/``.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            raw_path: bytes = scope.get("raw_path") or b""
            if b"%2f" in raw_path.lower():
                raw_str = raw_path.decode("latin-1")
                rewritten = "/".join(
                    unquote(_ENCODED_SLASH_RE.sub(c.SLASH_SENTINEL, seg)) for seg in raw_str.split("/")
                )
                root_path = str(scope.get("root_path") or "").rstrip("/")
                orig_path = str(scope.get("path") or "")
                if (
                    root_path
                    and not orig_path.startswith(root_path + "/")
                    and rewritten.startswith(root_path + "/")
                ):
                    rewritten = rewritten[len(root_path) :]
                scope = dict(scope)
                scope["path"] = rewritten
        await self.app(scope, receive, send)


class GitLab(Provider):
    name = "gitlab"
    defer_routes = True
    title = "GitLab REST API v4"
    default_port = 44162
    hosts = ("gitlab.com", "api.gitlab.com")
    description = (
        "GitLab REST API v4 emulator: OAuth 2.0 + PAT auth, strict public/internal/private "
        "visibility & role ACLs, groups, projects, branches, trees, blobs, commits, issues, "
        "merge requests, notes/discussions, wikis, search, and X-Gitlab-Token webhooks."
    )
    credentials = {
        "pat": (
            "glpat_halcyon_local (PRIVATE-TOKEN: glpat_halcyon_local or "
            "Authorization: Bearer glpat_halcyon_local; override via EMULATORS_GITLAB_TOKEN)"
        ),
        "oauth": "GET https://gitlab.com/oauth/authorize + POST https://gitlab.com/oauth/token + POST /oauth/revoke",
        "tokens": "POST /_emulator/tokens with user=<person id, username, or email>",
        "default_admin": "arjun.mehta (p035)",
    }

    def __init__(self) -> None:
        super().__init__()
        from emulators.providers.gitlab.auth import mint_token

        self.actions["mint_token"] = mint_token
        self.actions["push_commit"] = push_commit

    def error_body(self, status: int, code: str, message: str) -> Any:
        return {"message": message}

    def error_body_for(self, scope: dict[str, Any] | None, status: int, code: str, message: str) -> Any:
        path = str((scope or {}).get("path", ""))
        if "/oauth/" in path:
            return {"error": code.lower(), "error_description": message}
        return {"message": message}

    def seed(self, ctx: ProviderContext) -> None:
        from emulators.providers.gitlab.seed import seed

        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        from emulators.providers.gitlab import auth, groups_projects, issues_mrs, repository

        app.add_middleware(EncodedSlashMiddleware)
        for module in (auth, groups_projects, repository, issues_mrs):
            module.register(app, ctx)


async def push_commit(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate a git push to a GitLab project branch and deliver matching ``Push Hook`` webhooks."""
    from emulators.providers.gitlab.repository import push_hook_payload

    raw_project = payload.get("project") or payload.get("project_id")
    if not raw_project:
        raise c.gl_error(400, 'Action requires "project" (numeric ID or "namespace/path")')
    project = c.find_project(ctx, str(raw_project))
    if project is None:
        raise c.gl_error(404, "404 Project Not Found")

    branch = str(payload.get("branch") or project["default_branch"]).strip()
    files = payload.get("files")
    if not isinstance(files, dict) or not files:
        raise c.gl_error(400, 'Action requires non-empty "files" dict mapping path -> content (or null)')

    author = c.find_user(ctx, str(payload.get("author") or c.DEFAULT_ADMIN_PERSON_ID))
    if author is None:
        raise c.gl_error(400, "Unknown author")

    pid = int(project["id"])
    if branch in project["branches"]:
        before_sha = project["branches"][branch]
        parent_commit = c.get_commit(ctx, pid, before_sha)
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        parents = [before_sha]
    elif payload.get("create_branch"):
        default_sha = project["branches"].get(project["default_branch"])
        before_sha = default_sha or ("0" * 40)
        parent_commit = c.get_commit(ctx, pid, default_sha) if default_sha else None
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        parents = [default_sha] if default_sha else []
    else:
        raise c.gl_error(404, f"404 Branch '{branch}' Not Found")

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

    message = str(payload.get("message") or "Simulated push commit")
    now = c.stamp(ctx)
    commit = c.create_commit(
        ctx,
        project,
        tree=tree,
        parents=parents,
        author=author,
        message=message,
        timestamp=now,
    )
    project["branches"][branch] = commit["sha"]
    project["updated_at"] = now

    for mr in ctx.store["merge_requests"]:
        if int(mr["project_id"]) == pid and mr["state"] == "opened" and mr["source_branch"] == branch:
            mr["sha"] = commit["sha"]
            mr["updated_at"] = now

    await c.emit_event(
        ctx,
        project,
        "push",
        push_hook_payload(
            None,
            ctx,
            project,
            branch,
            before_sha,
            commit,
            author,
            added=added,
            modified=modified,
            removed=removed,
        ),
    )
    return c.serialize_commit(None, ctx, project, commit)
