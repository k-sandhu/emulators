"""Bitbucket Cloud REST API 2.0 provider definition and simulator actions."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.providers.bitbucket import common as c


class Bitbucket(Provider):
    name = "bitbucket"
    title = "Bitbucket Cloud REST API 2.0"
    default_port = 44163
    hosts = ("bitbucket.org", "api.bitbucket.org")
    description = (
        "Bitbucket Cloud REST API 2.0 emulator: workspaces, members, repository ACLs, "
        "git branches/commits/source browsing, pull requests, merges, issues, comments, "
        "OAuth 2.0 with PKCE, App Passwords, and HMAC-SHA256 webhooks."
    )
    credentials = {
        "app_password": (
            f"{c.DEFAULT_ADMIN_USERNAME}:{c.DEFAULT_APP_PASSWORD} "
            "(HTTP Basic; any active employee username works with bb_app_local; "
            "override via EMULATORS_BITBUCKET_APP_PASSWORD)"
        ),
        "oauth": (
            "GET https://bitbucket.org/site/oauth2/authorize + "
            "POST https://bitbucket.org/site/oauth2/access_token"
        ),
        "tokens": "POST /_emulator/tokens with user=<username, email, person_id, or uuid>",
        "workspace": c.WORKSPACE_SLUG,
        "default_admin": f"{c.DEFAULT_ADMIN_USERNAME} ({c.DEFAULT_ADMIN_PERSON_ID})",
    }

    def __init__(self) -> None:
        super().__init__()
        from emulators.providers.bitbucket.auth import mint_token

        self.actions["mint_token"] = mint_token
        self.actions["push_commit"] = push_commit

    def error_body(self, status: int, code: str, message: str) -> Any:
        return {"type": "error", "error": {"message": message}}

    def seed(self, ctx: ProviderContext) -> None:
        from emulators.providers.bitbucket.seed import seed

        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        from emulators.providers.bitbucket import auth, collab, repos

        for module in (auth, repos, collab):
            module.register(app, ctx)


def _resolve_repo_for_action(ctx: ProviderContext, raw_repo: Any) -> Record:
    if not isinstance(raw_repo, str) or not raw_repo.strip():
        raise c.bb_error(400, 'Action requires "repo" (e.g. "halcyonadvisory/platform").')
    name = raw_repo.strip()
    key = name.lower() if "/" in name else f"{c.WORKSPACE_SLUG}/{name.lower()}"
    repo = ctx.store["repos"].get(key)
    if repo is None:
        raise c.bb_error(404, f"Repository '{name}' not found.")
    return repo


async def push_commit(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate a git push of file changes to a branch and emit a signed ``repo:push`` webhook."""
    repo = _resolve_repo_for_action(ctx, payload.get("repo"))
    branch = str(payload.get("branch") or repo.get("mainbranch") or "main")
    files = payload.get("files")
    if not isinstance(files, dict) or not files:
        raise c.bb_error(400, 'Action requires non-empty "files" dict mapping path -> content (or null).')

    author = c.find_user(ctx, str(payload.get("author") or c.DEFAULT_ADMIN_PERSON_ID))
    if author is None:
        raise c.bb_error(400, "Unknown author.")

    old_sha: str | None = repo["branches"].get(branch)
    if old_sha is not None:
        parent_commit = c.get_commit(ctx, repo["id"], old_sha)
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        parents = [old_sha]
    elif payload.get("create_branch"):
        main_sha = repo["branches"].get(repo.get("mainbranch") or "main")
        parent_commit = c.get_commit(ctx, repo["id"], main_sha) if main_sha else None
        tree = dict(parent_commit["tree"]) if parent_commit else {}
        parents = [main_sha] if main_sha else []
    else:
        raise c.bb_error(404, f"Branch '{branch}' not found.")

    for raw_path, content in files.items():
        clean = str(raw_path).strip("/")
        if content is None:
            tree.pop(clean, None)
        else:
            raw_bytes = content.encode("utf-8") if isinstance(content, str) else bytes(content)
            blob_sha, _ = c.put_blob(ctx, raw_bytes)
            tree[clean] = blob_sha

    now = c.stamp(ctx)
    commit = c.create_commit(
        ctx,
        repo,
        tree=tree,
        parents=parents,
        author=author,
        message=str(payload.get("message") or "Simulated commit"),
        timestamp=now,
    )
    repo["branches"][branch] = commit["hash"]
    repo["updated_on"] = now

    for pr in ctx.store["pullrequests"]:
        if pr["repo_id"] == repo["id"] and pr["state"] == "OPEN" and pr["source_branch"] == branch:
            pr["source_hash"] = commit["hash"]
            pr["updated_on"] = now

    await c.emit_event(
        ctx,
        repo,
        "repo:push",
        {
            "push": {
                "changes": [
                    {
                        "old": (
                            {
                                "type": "branch",
                                "name": branch,
                                "target": c.serialize_commit_stub(None, ctx, repo, old_sha),
                            }
                            if old_sha
                            else None
                        ),
                        "new": {
                            "type": "branch",
                            "name": branch,
                            "target": c.serialize_commit(None, ctx, repo, commit),
                        },
                    }
                ]
            }
        },
        actor=author,
    )
    return c.serialize_commit(None, ctx, repo, commit)
