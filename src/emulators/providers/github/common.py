"""Shared helpers, auth, pagination, git objects, serialization and webhook delivery for GitHub."""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from fastapi import Request, Response

from emulators.core.auth import basic_credentials
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext, ctx_url_for_host, external_base, url_for_host
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

API_VERSION = "2022-11-28"
DEFAULT_PAT = "ghp_halcyon_local"
DEFAULT_ADMIN_PERSON_ID = "p035"
ORG_LOGIN = "halcyonadvisory"
DOCS_URL = "https://docs.github.com/rest"
RATE_LIMIT_MAX = 5000


def gh_error(
    status: int,
    message: str,
    *,
    errors: list[dict[str, Any]] | None = None,
    documentation_url: str = DOCS_URL,
) -> EmulatorError:
    body: dict[str, Any] = {
        "message": message,
        "documentation_url": documentation_url,
        "status": str(status),
    }
    if errors:
        body["errors"] = errors
    return EmulatorError(
        status,
        body,
        headers={"X-GitHub-Api-Version": API_VERSION},
    )


def stamp(ctx: ProviderContext, dt: datetime | None = None) -> str:
    return isoformat_z(dt or ctx.clock.now())


def next_seq(ctx: ProviderContext, key: str) -> int:
    with ctx.store.lock:
        val = int(ctx.store.meta.get(key, 0)) + 1
        ctx.store.meta[key] = val
        return val


def node_id(prefix: str, item_id: int | str) -> str:
    return base64.b64encode(f"{prefix}{item_id}".encode()).decode()


def login_for_username(username: str) -> str:
    return username.replace(".", "-").lower()


# -- URLs ----------------------------------------------------------------------


def api_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    if request is not None:
        return url_for_host(request, ctx, "api.github.com", path)
    return ctx_url_for_host(ctx, "api.github.com", path)


def html_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    if request is not None:
        return url_for_host(request, ctx, "github.com", path)
    return ctx_url_for_host(ctx, "github.com", path)


def uploads_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    if request is not None:
        return url_for_host(request, ctx, "uploads.github.com", path)
    return ctx_url_for_host(ctx, "uploads.github.com", path)


# -- Auth & permissions --------------------------------------------------------


def extract_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    scheme_lower = scheme.lower()
    if scheme_lower in ("bearer", "token", "oauth") and value.strip():
        return value.strip()
    if scheme_lower == "basic":
        creds = basic_credentials(request)
        if creds:
            user, password = creds
            return password or user
    return None


def find_user(ctx: ProviderContext, identifier: str | None) -> Record | None:
    if not identifier:
        return None
    needle = identifier.strip().lower()
    users = ctx.store["users"]
    direct = users.get(needle)
    if direct is not None:
        return direct
    for user in users:
        if (
            user["login"].lower() == needle
            or (user.get("_person_id") or "").lower() == needle
            or (user.get("email") or "").lower() == needle
        ):
            return user
    return None


def authenticate(request: Request, ctx: ProviderContext, *, required: bool = True) -> Record | None:
    """Resolve the authenticated GitHub user record from Authorization header.

    Returns ``None`` only when ``required=False`` and no Authorization header was sent.
    Invalid or expired credentials always raise 401.
    """
    raw_header = request.headers.get("authorization", "").strip()
    if not raw_header:
        if required:
            raise gh_error(401, "Requires authentication")
        return None
    token = extract_token(request)
    if not token:
        raise gh_error(401, "Bad credentials")

    configured_pat = ctx.setting("TOKEN", DEFAULT_PAT)
    if configured_pat and token == configured_pat:
        user = find_user(ctx, DEFAULT_ADMIN_PERSON_ID)
        if user is None:
            raise gh_error(401, "Bad credentials")
        return user

    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise gh_error(401, "Bad credentials")
    if grant.app_only or not grant.user_id:
        user = find_user(ctx, DEFAULT_ADMIN_PERSON_ID)
        if user is None:
            raise gh_error(401, "Bad credentials")
        return user
    user = find_user(ctx, grant.user_id)
    if user is None:
        raise gh_error(401, "Bad credentials")
    return user


def is_org_admin(user: Record | None) -> bool:
    return bool(user and user.get("_org_role") == "admin")


def can_access_repo(repo: Record, user: Record | None) -> bool:
    if not repo.get("private"):
        return True
    if user is None:
        return False
    login = user["login"].lower()
    if repo["owner_login"].lower() == login:
        return True
    if repo["owner_type"] == "Organization" and is_org_admin(user):
        return True
    members = {m.lower() for m in repo.get("members", [])}
    return login in members


def get_repo(
    ctx: ProviderContext,
    owner: str,
    repo_name: str,
    user: Record | None,
    *,
    write: bool = False,
) -> Record:
    key = f"{owner.lower()}/{repo_name.lower()}"
    repo = ctx.store["repos"].get(key)
    if repo is None or not can_access_repo(repo, user):
        raise gh_error(404, "Not Found")
    if write and user is None:
        raise gh_error(401, "Requires authentication")
    return repo


# -- Pagination & Link header --------------------------------------------------


def relative_path(request: Request) -> str:
    """Path relative to the provider app root (strips gateway mount ``root_path`` if present)."""
    raw = str(request.scope.get("path", request.url.path))
    root = str(request.scope.get("root_path", "")).rstrip("/")
    if root and raw.startswith(root + "/"):
        return raw[len(root) :]
    if root and raw == root:
        return "/"
    return raw


def parse_pagination(
    request: Request, *, default_per_page: int = 30, max_per_page: int = 100
) -> tuple[int, int]:
    try:
        per_page = int(request.query_params.get("per_page", str(default_per_page)))
        page = int(request.query_params.get("page", "1"))
    except ValueError as exc:
        raise gh_error(422, "Invalid pagination parameters") from exc
    per_page = max(1, min(per_page, max_per_page))
    page = max(1, page)
    return page, per_page


def paginate(
    request: Request,
    response: Response,
    items: list[Any],
    *,
    default_per_page: int = 30,
    max_per_page: int = 100,
) -> list[Any]:
    page, per_page = parse_pagination(request, default_per_page=default_per_page, max_per_page=max_per_page)
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    start = (page - 1) * per_page
    sliced = items[start : start + per_page]

    if total_pages > 1:
        base = external_base(request) + relative_path(request)
        params = dict(request.query_params)
        params["per_page"] = str(per_page)

        def page_url(p: int) -> str:
            q = dict(params)
            q["page"] = str(p)
            return f"{base}?{urlencode(q)}"

        links: list[str] = []
        if page > 1:
            links.append(f'<{page_url(page - 1)}>; rel="prev"')
        if page < total_pages:
            links.append(f'<{page_url(page + 1)}>; rel="next"')
            links.append(f'<{page_url(total_pages)}>; rel="last"')
        if page > 1:
            links.append(f'<{page_url(1)}>; rel="first"')
        if links:
            response.headers["Link"] = ", ".join(links)

    return sliced


# -- Git blobs, trees, commits, diffs -----------------------------------------


def git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode()
    return hashlib.sha1(header + data).hexdigest()


def git_tree_sha(tree: dict[str, str]) -> str:
    lines = "\n".join(f"{path}:{sha}" for path, sha in sorted(tree.items()))
    payload = f"tree {len(lines)}\0{lines}".encode()
    return hashlib.sha1(payload).hexdigest()


def git_commit_sha(
    tree_sha: str,
    parents: list[str],
    author_email: str,
    timestamp: str,
    message: str,
    nonce: int = 0,
) -> str:
    body = f"tree {tree_sha}\nparents {','.join(parents)}\nauthor {author_email} {timestamp}\nnonce {nonce}\n\n{message}"
    return hashlib.sha1(f"commit {len(body)}\0{body}".encode()).hexdigest()


def put_blob(ctx: ProviderContext, data: bytes) -> tuple[str, int]:
    sha = git_blob_sha(data)
    blob_key = ctx.store.blobs.put(data)
    ctx.store["_blob_index"].put({"id": sha, "blob_key": blob_key, "size": len(data)})
    return sha, len(data)


def get_blob(ctx: ProviderContext, sha: str) -> bytes:
    meta = ctx.store["_blob_index"].get(sha)
    if meta is None:
        return b""
    return ctx.store.blobs.get(meta["blob_key"])


def blob_size(ctx: ProviderContext, sha: str) -> int:
    meta = ctx.store["_blob_index"].get(sha)
    return int(meta["size"]) if meta else 0


def commit_key(repo_key: str, sha: str) -> str:
    return f"{repo_key}:{sha}"


def get_commit(ctx: ProviderContext, repo_key: str, sha: str) -> Record | None:
    return ctx.store["commits"].get(commit_key(repo_key, sha))


def resolve_ref_sha(ctx: ProviderContext, repo: Record, ref: str | None) -> tuple[str, str]:
    """Return ``(resolved_ref_name, commit_sha)`` for a branch name or commit SHA."""
    target = ref or repo["default_branch"]
    branches: dict[str, str] = repo["branches"]
    if target in branches:
        return target, branches[target]
    if target.startswith("refs/heads/"):
        short = target[len("refs/heads/") :]
        if short in branches:
            return short, branches[short]
    commit = get_commit(ctx, repo["id"], target)
    if commit is not None:
        return target, commit["sha"]
    raise gh_error(404, f"No commit found for the ref {target}")


def create_commit(
    ctx: ProviderContext,
    repo: Record,
    *,
    tree: dict[str, str],
    parents: list[str],
    author: Record,
    message: str,
    timestamp: str,
    committer: Record | None = None,
) -> Record:
    committer_rec = committer or author
    tree_sha = git_tree_sha(tree)
    nonce = 0
    sha = git_commit_sha(tree_sha, parents, author["email"], timestamp, message, nonce)
    while get_commit(ctx, repo["id"], sha) is not None:
        nonce += 1
        sha = git_commit_sha(tree_sha, parents, author["email"], timestamp, message, nonce)

    record: Record = {
        "id": commit_key(repo["id"], sha),
        "repo_id": repo["id"],
        "sha": sha,
        "tree_sha": tree_sha,
        "tree": dict(tree),
        "parents": list(parents),
        "message": message,
        "author_login": author["login"],
        "author_name": author["name"],
        "author_email": author["email"],
        "author_date": timestamp,
        "committer_login": committer_rec["login"],
        "committer_name": committer_rec["name"],
        "committer_email": committer_rec["email"],
        "committer_date": timestamp,
    }
    ctx.store["commits"].put(record)
    return record


def commit_ancestors(ctx: ProviderContext, repo_id: str, start_sha: str) -> list[Record]:
    """Return commits reachable from ``start_sha`` in reverse-chronological BFS/DFS order."""
    visited: set[str] = set()
    ordered: list[Record] = []
    stack = [start_sha]
    while stack:
        sha = stack.pop(0)
        if sha in visited:
            continue
        commit = get_commit(ctx, repo_id, sha)
        if commit is None:
            continue
        visited.add(sha)
        ordered.append(commit)
        for parent_sha in commit["parents"]:
            if parent_sha not in visited:
                stack.append(parent_sha)
    ordered.sort(key=lambda c: c["committer_date"], reverse=True)
    return ordered


def find_merge_base(ctx: ProviderContext, repo_id: str, base_sha: str, head_sha: str) -> str | None:
    """Find the nearest common ancestor SHA between ``base_sha`` and ``head_sha``."""
    base_ancestors: set[str] = set()
    queue = [base_sha]
    while queue:
        sha = queue.pop(0)
        if sha in base_ancestors:
            continue
        commit = get_commit(ctx, repo_id, sha)
        if commit is None:
            continue
        base_ancestors.add(sha)
        queue.extend(commit["parents"])

    seen: set[str] = set()
    queue = [head_sha]
    while queue:
        sha = queue.pop(0)
        if sha in seen:
            continue
        if sha in base_ancestors:
            return sha
        seen.add(sha)
        commit = get_commit(ctx, repo_id, sha)
        if commit is not None:
            queue.extend(commit["parents"])
    return None


def compute_tree_diff(
    ctx: ProviderContext,
    base_tree: dict[str, str],
    head_tree: dict[str, str],
) -> list[dict[str, Any]]:
    """Compute GitHub-style file diffs between two trees."""
    paths = sorted(set(base_tree) | set(head_tree))
    diffs: list[dict[str, Any]] = []
    for path in paths:
        old_sha = base_tree.get(path)
        new_sha = head_tree.get(path)
        if old_sha == new_sha:
            continue
        old_bytes = get_blob(ctx, old_sha) if old_sha else b""
        new_bytes = get_blob(ctx, new_sha) if new_sha else b""
        old_lines = old_bytes.decode("utf-8", errors="replace").splitlines()
        new_lines = new_bytes.decode("utf-8", errors="replace").splitlines()
        diff_lines = list(
            difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="")
        )
        # Skip the --- / +++ header lines for GitHub's `patch` field.
        patch_lines = diff_lines[2:] if len(diff_lines) >= 2 else diff_lines
        additions = sum(1 for line in patch_lines if line.startswith("+") and not line.startswith("+++"))
        deletions = sum(1 for line in patch_lines if line.startswith("-") and not line.startswith("---"))
        if old_sha is None:
            status = "added"
        elif new_sha is None:
            status = "removed"
        else:
            status = "modified"
        diffs.append(
            {
                "sha": new_sha or old_sha or "",
                "filename": path,
                "status": status,
                "additions": additions,
                "deletions": deletions,
                "changes": additions + deletions,
                "patch": "\n".join(patch_lines),
            }
        )
    return diffs


def merge_trees(
    merge_base_tree: dict[str, str],
    base_tree: dict[str, str],
    head_tree: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Three-way tree merge returning ``(merged_tree, conflict_paths)``."""
    merged = dict(base_tree)
    conflicts: list[str] = []
    for path in sorted(set(merge_base_tree) | set(base_tree) | set(head_tree)):
        orig = merge_base_tree.get(path)
        ours = base_tree.get(path)
        theirs = head_tree.get(path)
        if theirs == orig:
            continue
        if ours in (orig, theirs):
            if theirs is None:
                merged.pop(path, None)
            else:
                merged[path] = theirs
        else:
            conflicts.append(path)
    return merged, conflicts


# -- Wire serializers ----------------------------------------------------------


def serialize_user_summary(request: Request | None, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    login = user["login"]
    return {
        "login": login,
        "id": user["gh_id"],
        "node_id": user["node_id"],
        "avatar_url": html_url(request, ctx, f"/{login}.png"),
        "gravatar_id": "",
        "url": api_url(request, ctx, f"/users/{login}"),
        "html_url": html_url(request, ctx, f"/{login}"),
        "followers_url": api_url(request, ctx, f"/users/{login}/followers"),
        "following_url": api_url(request, ctx, f"/users/{login}/following{{/other_user}}"),
        "gists_url": api_url(request, ctx, f"/users/{login}/gists{{/gist_id}}"),
        "starred_url": api_url(request, ctx, f"/users/{login}/starred{{/owner}}{{/repo}}"),
        "subscriptions_url": api_url(request, ctx, f"/users/{login}/subscriptions"),
        "organizations_url": api_url(request, ctx, f"/users/{login}/orgs"),
        "repos_url": api_url(request, ctx, f"/users/{login}/repos"),
        "events_url": api_url(request, ctx, f"/users/{login}/events{{/privacy}}"),
        "received_events_url": api_url(request, ctx, f"/users/{login}/received_events"),
        "type": user.get("type", "User"),
        "site_admin": False,
    }


def serialize_user(
    request: Request | None,
    ctx: ProviderContext,
    user: Record,
    *,
    authenticated_self: bool = False,
) -> dict[str, Any]:
    public_repos = sum(
        1
        for r in ctx.store["repos"]
        if r["owner_login"].lower() == user["login"].lower() and not r["private"]
    )
    private_repos = sum(
        1 for r in ctx.store["repos"] if r["owner_login"].lower() == user["login"].lower() and r["private"]
    )
    out = {
        **serialize_user_summary(request, ctx, user),
        "name": user["name"],
        "company": user.get("company"),
        "blog": user.get("blog", ""),
        "location": user.get("location"),
        "email": user.get("email"),
        "hireable": None,
        "bio": user.get("bio"),
        "twitter_username": None,
        "public_repos": public_repos,
        "public_gists": 0,
        "followers": user.get("followers", 4),
        "following": user.get("following", 6),
        "created_at": user["created_at"],
        "updated_at": user["updated_at"],
    }
    if authenticated_self:
        out.update(
            {
                "private_gists": 0,
                "total_private_repos": private_repos,
                "owned_private_repos": private_repos,
                "disk_usage": 1024,
                "collaborators": 0,
                "two_factor_authentication": True,
                "plan": {
                    "name": "enterprise",
                    "space": 976562499,
                    "collaborators": 0,
                    "private_repos": 9999,
                },
            }
        )
    return out


def serialize_org_summary(request: Request | None, ctx: ProviderContext, org: Record) -> dict[str, Any]:
    login = org["login"]
    return {
        "login": login,
        "id": org["gh_id"],
        "node_id": org["node_id"],
        "avatar_url": html_url(request, ctx, f"/{login}.png"),
        "gravatar_id": "",
        "url": api_url(request, ctx, f"/orgs/{login}"),
        "html_url": html_url(request, ctx, f"/{login}"),
        "repos_url": api_url(request, ctx, f"/orgs/{login}/repos"),
        "events_url": api_url(request, ctx, f"/orgs/{login}/events"),
        "hooks_url": api_url(request, ctx, f"/orgs/{login}/hooks"),
        "issues_url": api_url(request, ctx, f"/orgs/{login}/issues"),
        "members_url": api_url(request, ctx, f"/orgs/{login}/members{{/member}}"),
        "public_members_url": api_url(request, ctx, f"/orgs/{login}/public_members{{/member}}"),
        "type": "Organization",
        "site_admin": False,
    }


def serialize_org(request: Request | None, ctx: ProviderContext, org: Record) -> dict[str, Any]:
    public_repos = sum(
        1 for r in ctx.store["repos"] if r["owner_login"].lower() == org["login"].lower() and not r["private"]
    )
    private_repos = sum(
        1 for r in ctx.store["repos"] if r["owner_login"].lower() == org["login"].lower() and r["private"]
    )
    return {
        **serialize_org_summary(request, ctx, org),
        "archived_at": org.get("archived_at"),
        "description": org["description"],
        "name": org["name"],
        "company": None,
        "blog": org["blog"],
        "location": org["location"],
        "email": org["email"],
        "is_verified": True,
        "has_organization_projects": True,
        "has_repository_projects": True,
        "public_repos": public_repos,
        "public_gists": 0,
        "followers": 0,
        "following": 0,
        "total_private_repos": private_repos,
        "owned_private_repos": private_repos,
        "created_at": org["created_at"],
        "updated_at": org["updated_at"],
    }


def owner_summary(
    request: Request | None, ctx: ProviderContext, owner_login: str, owner_type: str
) -> dict[str, Any]:
    if owner_type == "Organization":
        org = ctx.store["orgs"].get(owner_login.lower())
        if org is not None:
            return serialize_user_summary(request, ctx, {**org, "type": "Organization"})
    user = find_user(ctx, owner_login)
    if user is not None:
        return serialize_user_summary(request, ctx, user)
    return {
        "login": owner_login,
        "id": 1,
        "node_id": node_id("04:User", 1),
        "type": owner_type,
        "site_admin": False,
    }


REPO_LINKS = {
    "archive_url": "{archive_format}{/ref}",
    "assignees_url": "assignees{/user}",
    "blobs_url": "git/blobs{/sha}",
    "branches_url": "branches{/branch}",
    "collaborators_url": "collaborators{/collaborator}",
    "comments_url": "comments{/number}",
    "commits_url": "commits{/sha}",
    "compare_url": "compare/{base}...{head}",
    "contents_url": "contents/{+path}",
    "contributors_url": "contributors",
    "deployments_url": "deployments",
    "downloads_url": "downloads",
    "events_url": "events",
    "forks_url": "forks",
    "git_commits_url": "git/commits{/sha}",
    "git_refs_url": "git/refs{/sha}",
    "git_tags_url": "git/tags{/sha}",
    "issue_comment_url": "issues/comments{/number}",
    "issue_events_url": "issues/events{/number}",
    "issues_url": "issues{/number}",
    "keys_url": "keys{/key_id}",
    "labels_url": "labels{/name}",
    "languages_url": "languages",
    "merges_url": "merges",
    "milestones_url": "milestones{/number}",
    "notifications_url": "notifications{?since,all,participating}",
    "pulls_url": "pulls{/number}",
    "releases_url": "releases{/id}",
    "stargazers_url": "stargazers",
    "statuses_url": "statuses/{sha}",
    "subscribers_url": "subscribers",
    "subscription_url": "subscription",
    "tags_url": "tags",
    "teams_url": "teams",
    "trees_url": "git/trees{/sha}",
    "hooks_url": "hooks",
}


def serialize_repo(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    viewer: Record | None = None,
) -> dict[str, Any]:
    owner = repo["owner_login"]
    name = repo["name"]
    full_name = f"{owner}/{name}"
    open_issues = sum(
        1 for i in ctx.store["issues"] if i["repo_id"] == repo["id"] and i["state"] == "open"
    ) + sum(1 for p in ctx.store["pulls"] if p["repo_id"] == repo["id"] and p["state"] == "open")
    is_admin = bool(
        viewer
        and (
            viewer["login"].lower() == owner.lower()
            or (repo["owner_type"] == "Organization" and is_org_admin(viewer))
        )
    )
    return {
        "id": repo["gh_id"],
        "node_id": repo["node_id"],
        "name": name,
        "full_name": full_name,
        "private": repo["private"],
        "owner": owner_summary(request, ctx, owner, repo["owner_type"]),
        "html_url": html_url(request, ctx, f"/{full_name}"),
        "description": repo.get("description"),
        "fork": False,
        "url": api_url(request, ctx, f"/repos/{full_name}"),
        **{key: api_url(request, ctx, f"/repos/{full_name}/{path}") for key, path in REPO_LINKS.items()},
        "mirror_url": repo.get("mirror_url"),
        "svn_url": html_url(request, ctx, f"/{full_name}"),
        "network_count": repo.get("forks_count", 0),
        "subscribers_count": repo.get("subscribers_count", 0),
        "has_discussions": repo.get("has_discussions", False),
        "created_at": repo["created_at"],
        "updated_at": repo["updated_at"],
        "pushed_at": repo["pushed_at"],
        "git_url": f"git://github.com/{full_name}.git",
        "ssh_url": f"git@github.com:{full_name}.git",
        "clone_url": html_url(request, ctx, f"/{full_name}.git"),
        "homepage": repo.get("homepage"),
        "size": repo.get("size", 128),
        "stargazers_count": repo.get("stargazers_count", 0),
        "watchers_count": repo.get("stargazers_count", 0),
        "language": repo.get("language"),
        "has_issues": repo.get("has_issues", True),
        "has_projects": repo.get("has_projects", True),
        "has_downloads": True,
        "has_wiki": repo.get("has_wiki", True),
        "has_pages": False,
        "forks_count": repo.get("forks_count", 0),
        "archived": repo.get("archived", False),
        "disabled": False,
        "open_issues_count": open_issues,
        "license": None,
        "allow_forking": not repo["private"],
        "is_template": False,
        "topics": list(repo.get("topics", [])),
        "visibility": "private" if repo["private"] else "public",
        "forks": repo.get("forks_count", 0),
        "open_issues": open_issues,
        "watchers": repo.get("stargazers_count", 0),
        "default_branch": repo["default_branch"],
        "permissions": {
            "admin": is_admin,
            "maintain": is_admin,
            "push": viewer is not None and can_access_repo(repo, viewer),
            "triage": viewer is not None and can_access_repo(repo, viewer),
            "pull": True,
        },
    }


def serialize_commit(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    commit: Record,
    *,
    include_files: bool = False,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    sha = commit["sha"]
    author_user = find_user(ctx, commit["author_login"])
    committer_user = find_user(ctx, commit["committer_login"])
    out: dict[str, Any] = {
        "sha": sha,
        "node_id": node_id("06:Commit", sha),
        "commit": {
            "author": {
                "name": commit["author_name"],
                "email": commit["author_email"],
                "date": commit["author_date"],
            },
            "committer": {
                "name": commit["committer_name"],
                "email": commit["committer_email"],
                "date": commit["committer_date"],
            },
            "message": commit["message"],
            "tree": {
                "sha": commit["tree_sha"],
                "url": api_url(request, ctx, f"/repos/{full_name}/git/trees/{commit['tree_sha']}"),
            },
            "url": api_url(request, ctx, f"/repos/{full_name}/git/commits/{sha}"),
            "comment_count": 0,
        },
        "url": api_url(request, ctx, f"/repos/{full_name}/commits/{sha}"),
        "html_url": html_url(request, ctx, f"/{full_name}/commit/{sha}"),
        "comments_url": api_url(request, ctx, f"/repos/{full_name}/commits/{sha}/comments"),
        "author": serialize_user_summary(request, ctx, author_user) if author_user else None,
        "committer": serialize_user_summary(request, ctx, committer_user) if committer_user else None,
        "parents": [
            {
                "sha": psha,
                "url": api_url(request, ctx, f"/repos/{full_name}/commits/{psha}"),
                "html_url": html_url(request, ctx, f"/{full_name}/commit/{psha}"),
            }
            for psha in commit["parents"]
        ],
    }
    if include_files:
        parent_tree: dict[str, str] = {}
        if commit["parents"]:
            parent_commit = get_commit(ctx, repo["id"], commit["parents"][0])
            if parent_commit is not None:
                parent_tree = parent_commit["tree"]
        raw_diffs = compute_tree_diff(ctx, parent_tree, commit["tree"])
        files = [
            {
                **d,
                "blob_url": html_url(request, ctx, f"/{full_name}/blob/{sha}/{d['filename']}"),
                "raw_url": html_url(request, ctx, f"/{full_name}/raw/{sha}/{d['filename']}"),
                "contents_url": api_url(
                    request, ctx, f"/repos/{full_name}/contents/{d['filename']}?ref={sha}"
                ),
            }
            for d in raw_diffs
        ]
        additions = sum(f["additions"] for f in files)
        deletions = sum(f["deletions"] for f in files)
        out["stats"] = {"total": additions + deletions, "additions": additions, "deletions": deletions}
        out["files"] = files
    return out


def serialize_git_commit_summary(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    commit: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    sha = commit["sha"]
    return {
        "sha": sha,
        "node_id": node_id("06:Commit", sha),
        "url": api_url(request, ctx, f"/repos/{full_name}/git/commits/{sha}"),
        "html_url": html_url(request, ctx, f"/{full_name}/commit/{sha}"),
        "author": {
            "name": commit["author_name"],
            "email": commit["author_email"],
            "date": commit["author_date"],
        },
        "committer": {
            "name": commit["committer_name"],
            "email": commit["committer_email"],
            "date": commit["committer_date"],
        },
        "tree": {
            "sha": commit["tree_sha"],
            "url": api_url(request, ctx, f"/repos/{full_name}/git/trees/{commit['tree_sha']}"),
        },
        "message": commit["message"],
        "parents": [
            {
                "sha": psha,
                "url": api_url(request, ctx, f"/repos/{full_name}/git/commits/{psha}"),
                "html_url": html_url(request, ctx, f"/{full_name}/commit/{psha}"),
            }
            for psha in commit["parents"]
        ],
    }


def serialize_label(
    request: Request | None, ctx: ProviderContext, repo: Record, label: Record
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    return {
        "id": label["gh_id"],
        "node_id": label["node_id"],
        "url": api_url(request, ctx, f"/repos/{full_name}/labels/{label['name']}"),
        "name": label["name"],
        "description": label.get("description") or "",
        "color": label["color"],
        "default": label.get("default", False),
        "archived_at": label.get("archived_at"),
        "archived_by": label.get("archived_by"),
    }


def serialize_milestone(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    ms: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    creator = find_user(ctx, ms["creator_login"])
    open_issues = sum(
        1
        for i in ctx.store["issues"]
        if i["repo_id"] == repo["id"] and i.get("milestone_number") == ms["number"] and i["state"] == "open"
    )
    closed_issues = sum(
        1
        for i in ctx.store["issues"]
        if i["repo_id"] == repo["id"] and i.get("milestone_number") == ms["number"] and i["state"] == "closed"
    )
    return {
        "url": api_url(request, ctx, f"/repos/{full_name}/milestones/{ms['number']}"),
        "html_url": html_url(request, ctx, f"/{full_name}/milestone/{ms['number']}"),
        "labels_url": api_url(request, ctx, f"/repos/{full_name}/milestones/{ms['number']}/labels"),
        "id": ms["gh_id"],
        "node_id": ms["node_id"],
        "number": ms["number"],
        "state": ms["state"],
        "title": ms["title"],
        "description": ms.get("description") or "",
        "creator": serialize_user_summary(request, ctx, creator) if creator else None,
        "open_issues": open_issues,
        "closed_issues": closed_issues,
        "created_at": ms["created_at"],
        "updated_at": ms["updated_at"],
        "closed_at": ms.get("closed_at"),
        "due_on": ms.get("due_on"),
    }


def _resolve_issue_labels(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    label_names: list[str],
) -> list[dict[str, Any]]:
    by_lower = {lbl["name"].lower(): lbl for lbl in ctx.store["labels"] if lbl["repo_id"] == repo["id"]}
    out: list[dict[str, Any]] = []
    for name in label_names:
        lbl = by_lower.get(name.lower())
        if lbl is not None:
            out.append(serialize_label(request, ctx, repo, lbl))
    return out


def serialize_issue(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    issue: Record,
    *,
    is_pr: bool = False,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    number = issue["number"]
    author = find_user(ctx, issue["user_login"])
    assignees = [
        serialize_user_summary(request, ctx, u)
        for login in issue.get("assignee_logins", [])
        if (u := find_user(ctx, login)) is not None
    ]
    ms = None
    if issue.get("milestone_number") is not None:
        ms_rec = ctx.store["milestones"].get(f"{repo['id']}:{issue['milestone_number']}")
        if ms_rec is not None:
            ms = serialize_milestone(request, ctx, repo, ms_rec)
    comments_count = sum(
        1 for c in ctx.store["comments"] if c["repo_id"] == repo["id"] and c["issue_number"] == number
    )
    out: dict[str, Any] = {
        "id": issue["gh_id"],
        "node_id": issue["node_id"],
        "url": api_url(request, ctx, f"/repos/{full_name}/issues/{number}"),
        "repository_url": api_url(request, ctx, f"/repos/{full_name}"),
        "labels_url": api_url(request, ctx, f"/repos/{full_name}/issues/{number}/labels{{/name}}"),
        "comments_url": api_url(request, ctx, f"/repos/{full_name}/issues/{number}/comments"),
        "events_url": api_url(request, ctx, f"/repos/{full_name}/issues/{number}/events"),
        "html_url": html_url(request, ctx, f"/{full_name}/{'pull' if is_pr else 'issues'}/{number}"),
        "number": number,
        "state": issue["state"],
        "title": issue["title"],
        "body": issue.get("body"),
        "user": serialize_user_summary(request, ctx, author) if author else None,
        "labels": _resolve_issue_labels(request, ctx, repo, issue.get("labels", [])),
        "assignee": assignees[0] if assignees else None,
        "assignees": assignees,
        "milestone": ms,
        "locked": False,
        "comments": comments_count,
        "created_at": issue["created_at"],
        "updated_at": issue["updated_at"],
        "closed_at": issue.get("closed_at"),
        "author_association": "MEMBER",
        "state_reason": issue.get("state_reason"),
    }
    if is_pr:
        out["draft"] = bool(issue.get("draft", False))
        out["pull_request"] = {
            "url": api_url(request, ctx, f"/repos/{full_name}/pulls/{number}"),
            "html_url": html_url(request, ctx, f"/{full_name}/pull/{number}"),
            "diff_url": html_url(request, ctx, f"/{full_name}/pull/{number}.diff"),
            "patch_url": html_url(request, ctx, f"/{full_name}/pull/{number}.patch"),
            "merged_at": issue.get("merged_at"),
        }
    return out


def serialize_comment(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    comment: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    author = find_user(ctx, comment["user_login"])
    return {
        "id": comment["gh_id"],
        "node_id": comment["node_id"],
        "url": api_url(request, ctx, f"/repos/{full_name}/issues/comments/{comment['gh_id']}"),
        "html_url": html_url(
            request, ctx, f"/{full_name}/issues/{comment['issue_number']}#issuecomment-{comment['gh_id']}"
        ),
        "issue_url": api_url(request, ctx, f"/repos/{full_name}/issues/{comment['issue_number']}"),
        "user": serialize_user_summary(request, ctx, author) if author else None,
        "created_at": comment["created_at"],
        "updated_at": comment["updated_at"],
        "author_association": "MEMBER",
        "body": comment["body"],
    }


def pr_diff_files(ctx: ProviderContext, repo: Record, pr: Record) -> list[dict[str, Any]]:
    if pr.get("merged") and pr.get("frozen_files") is not None:
        return list(pr["frozen_files"])
    head_sha = repo["branches"].get(pr["head_ref"], pr["head_sha"])
    base_sha = repo["branches"].get(pr["base_ref"], pr["base_sha"])
    merge_base_sha = (
        find_merge_base(ctx, repo["id"], base_sha, head_sha) or pr.get("merge_base_sha") or base_sha
    )
    base_commit = get_commit(ctx, repo["id"], merge_base_sha)
    head_commit = get_commit(ctx, repo["id"], head_sha)
    base_tree = base_commit["tree"] if base_commit else {}
    head_tree = head_commit["tree"] if head_commit else {}
    return compute_tree_diff(ctx, base_tree, head_tree)


def serialize_pull(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    pr: Record,
    viewer: Record | None = None,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    number = pr["number"]
    author = find_user(ctx, pr["user_login"])
    merged_by = find_user(ctx, pr.get("merged_by_login")) if pr.get("merged_by_login") else None
    head_sha = pr["head_sha"] if pr.get("merged") else repo["branches"].get(pr["head_ref"], pr["head_sha"])
    base_sha = pr["base_sha"] if pr.get("merged") else repo["branches"].get(pr["base_ref"], pr["base_sha"])
    diffs = pr_diff_files(ctx, repo, pr)
    additions = sum(d["additions"] for d in diffs)
    deletions = sum(d["deletions"] for d in diffs)
    comments_count = sum(
        1 for c in ctx.store["comments"] if c["repo_id"] == repo["id"] and c["issue_number"] == number
    )
    reviews_count = sum(
        1 for rv in ctx.store["reviews"] if rv["repo_id"] == repo["id"] and rv["pull_number"] == number
    )
    assignees = [
        serialize_user_summary(request, ctx, u)
        for login in pr.get("assignee_logins", [])
        if (u := find_user(ctx, login)) is not None
    ]
    repo_obj = serialize_repo(request, ctx, repo, viewer)
    owner_obj = owner_summary(request, ctx, repo["owner_login"], repo["owner_type"])
    links = {
        "self": api_url(request, ctx, f"/repos/{full_name}/pulls/{number}"),
        "html": html_url(request, ctx, f"/{full_name}/pull/{number}"),
        "issue": api_url(request, ctx, f"/repos/{full_name}/issues/{number}"),
        "commits": api_url(request, ctx, f"/repos/{full_name}/pulls/{number}/commits"),
        "review_comments": api_url(request, ctx, f"/repos/{full_name}/pulls/{number}/comments"),
        "review_comment": api_url(request, ctx, f"/repos/{full_name}/pulls/comments{{/number}}"),
        "comments": api_url(request, ctx, f"/repos/{full_name}/issues/{number}/comments"),
        "statuses": api_url(request, ctx, f"/repos/{full_name}/statuses/{head_sha}"),
    }
    return {
        "url": links["self"],
        **{f"{key}_url": href for key, href in links.items() if key != "self"},
        "_links": {key: {"href": href} for key, href in links.items()},
        "auto_merge": pr.get("auto_merge"),
        "maintainer_can_modify": pr.get("maintainer_can_modify", False),
        "id": pr["gh_id"],
        "node_id": pr["node_id"],
        "diff_url": html_url(request, ctx, f"/{full_name}/pull/{number}.diff"),
        "patch_url": html_url(request, ctx, f"/{full_name}/pull/{number}.patch"),
        "number": number,
        "state": pr["state"],
        "locked": False,
        "title": pr["title"],
        "user": serialize_user_summary(request, ctx, author) if author else None,
        "body": pr.get("body"),
        "created_at": pr["created_at"],
        "updated_at": pr["updated_at"],
        "closed_at": pr.get("closed_at"),
        "merged_at": pr.get("merged_at"),
        "merge_commit_sha": pr.get("merge_commit_sha"),
        "assignee": assignees[0] if assignees else None,
        "assignees": assignees,
        "requested_reviewers": [],
        "labels": _resolve_issue_labels(request, ctx, repo, pr.get("labels", [])),
        "milestone": None,
        "draft": bool(pr.get("draft", False)),
        "head": {
            "label": f"{repo['owner_login']}:{pr['head_ref']}",
            "ref": pr["head_ref"],
            "sha": head_sha,
            "user": owner_obj,
            "repo": repo_obj,
        },
        "base": {
            "label": f"{repo['owner_login']}:{pr['base_ref']}",
            "ref": pr["base_ref"],
            "sha": base_sha,
            "user": owner_obj,
            "repo": repo_obj,
        },
        "author_association": "MEMBER",
        "merged": bool(pr.get("merged", False)),
        "mergeable": None if pr["state"] != "open" else True,
        "mergeable_state": "clean" if pr["state"] == "open" else "unknown",
        "merged_by": serialize_user_summary(request, ctx, merged_by) if merged_by else None,
        "comments": comments_count,
        "review_comments": reviews_count,
        "commits": max(1, len(diffs)),
        "additions": additions,
        "deletions": deletions,
        "changed_files": len(diffs),
    }


def serialize_review(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    review: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    author = find_user(ctx, review["user_login"])
    result = {
        "id": review["gh_id"],
        "node_id": review["node_id"],
        "user": serialize_user_summary(request, ctx, author) if author else None,
        "body": review.get("body") or "",
        "state": review["state"],
        "html_url": html_url(
            request, ctx, f"/{full_name}/pull/{review['pull_number']}#pullrequestreview-{review['gh_id']}"
        ),
        "pull_request_url": api_url(request, ctx, f"/repos/{full_name}/pulls/{review['pull_number']}"),
        "submitted_at": review["submitted_at"],
        "commit_id": review["commit_id"],
        "author_association": "MEMBER",
    }
    result["_links"] = {key: {"href": result[key + "_url"]} for key in ("html", "pull_request")}
    return result


def serialize_workflow(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    wf: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    return {
        "id": wf["gh_id"],
        "node_id": wf["node_id"],
        "name": wf["name"],
        "path": wf["path"],
        "state": wf.get("state", "active"),
        "created_at": wf["created_at"],
        "updated_at": wf["updated_at"],
        "url": api_url(request, ctx, f"/repos/{full_name}/actions/workflows/{wf['gh_id']}"),
        "html_url": html_url(request, ctx, f"/{full_name}/blob/{repo['default_branch']}/{wf['path']}"),
        "badge_url": html_url(request, ctx, f"/{full_name}/workflows/{wf['name']}/badge.svg"),
    }


def serialize_workflow_run(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    run: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    actor = find_user(ctx, run["actor_login"])
    actor_obj = serialize_user_summary(request, ctx, actor) if actor else None
    run_url = api_url(request, ctx, f"/repos/{full_name}/actions/runs/{run['gh_id']}")
    repository = serialize_repo(request, ctx, repo)
    commit = get_commit(ctx, repo["id"], run["head_sha"])
    head_commit = None
    if commit:
        head_commit = {
            "id": run["head_sha"],
            "tree_id": commit["tree_sha"],
            "message": commit["message"],
            "timestamp": commit["committer_date"],
            "author": {"name": commit["author_name"], "email": commit["author_email"]},
            "committer": {"name": commit["committer_name"], "email": commit["committer_email"]},
        }
    return {
        "repository": repository,
        "head_repository": repository,
        "head_commit": head_commit,
        "pull_requests": run.get("pull_requests", []),
        **{
            f"{action}_url": f"{run_url}/{action}"
            for action in ("logs", "jobs", "artifacts", "cancel", "rerun")
        },
        "workflow_url": api_url(request, ctx, f"/repos/{full_name}/actions/workflows/{run['workflow_id']}"),
        "check_suite_url": api_url(
            request, ctx, f"/repos/{full_name}/check-suites/{run.get('check_suite_id', run['gh_id'])}"
        ),
        "id": run["gh_id"],
        "name": run["name"],
        "node_id": run["node_id"],
        "head_branch": run["head_branch"],
        "head_sha": run["head_sha"],
        "path": run["path"],
        "display_title": run.get("display_title") or run["name"],
        "run_number": run["run_number"],
        "event": run["event"],
        "status": run["status"],
        "conclusion": run.get("conclusion"),
        "workflow_id": run["workflow_id"],
        "url": run_url,
        "html_url": html_url(request, ctx, f"/{full_name}/actions/runs/{run['gh_id']}"),
        "created_at": run["created_at"],
        "updated_at": run["updated_at"],
        "run_attempt": run.get("run_attempt", 1),
        "run_started_at": run.get("run_started_at", run["created_at"]),
        "actor": actor_obj,
        "triggering_actor": actor_obj,
        "inputs": run.get("inputs", {}),
    }


def serialize_release(
    request: Request | None,
    ctx: ProviderContext,
    repo: Record,
    rel: Record,
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    author = find_user(ctx, rel["author_login"])
    return {
        "url": api_url(request, ctx, f"/repos/{full_name}/releases/{rel['gh_id']}"),
        "assets_url": api_url(request, ctx, f"/repos/{full_name}/releases/{rel['gh_id']}/assets"),
        "upload_url": uploads_url(
            request, ctx, f"/repos/{full_name}/releases/{rel['gh_id']}/assets{{?name,label}}"
        ),
        "html_url": html_url(request, ctx, f"/{full_name}/releases/tag/{rel['tag_name']}"),
        "id": rel["gh_id"],
        "author": serialize_user_summary(request, ctx, author) if author else None,
        "node_id": rel["node_id"],
        "tag_name": rel["tag_name"],
        "target_commitish": rel["target_commitish"],
        "name": rel["name"],
        "draft": rel["draft"],
        "prerelease": rel["prerelease"],
        "created_at": rel["created_at"],
        "published_at": rel.get("published_at"),
        "assets": [],
        "tarball_url": api_url(request, ctx, f"/repos/{full_name}/tarball/{rel['tag_name']}"),
        "zipball_url": api_url(request, ctx, f"/repos/{full_name}/zipball/{rel['tag_name']}"),
        "body": rel.get("body") or "",
    }


def serialize_hook(
    request: Request | None, ctx: ProviderContext, repo: Record, hook: Record
) -> dict[str, Any]:
    full_name = f"{repo['owner_login']}/{repo['name']}"
    config: dict[str, Any] = {
        "url": hook["url"],
        "content_type": hook.get("content_type", "json"),
        "insecure_ssl": hook.get("insecure_ssl", "0"),
    }
    if hook.get("secret"):
        config["secret"] = "********"
    return {
        "type": "Repository",
        "id": hook["gh_id"],
        "last_response": hook.get("last_response", {"code": None, "status": "unused", "message": None}),
        "name": hook.get("name", "web"),
        "active": hook.get("active", True),
        "events": list(hook.get("events", ["push"])),
        "config": config,
        "updated_at": hook["updated_at"],
        "created_at": hook["created_at"],
        "url": api_url(request, ctx, f"/repos/{full_name}/hooks/{hook['gh_id']}"),
        "test_url": api_url(request, ctx, f"/repos/{full_name}/hooks/{hook['gh_id']}/test"),
        "ping_url": api_url(request, ctx, f"/repos/{full_name}/hooks/{hook['gh_id']}/pings"),
        "deliveries_url": api_url(request, ctx, f"/repos/{full_name}/hooks/{hook['gh_id']}/deliveries"),
    }


# -- Webhook delivery ----------------------------------------------------------


async def emit_event(
    ctx: ProviderContext,
    repo: Record,
    event_name: str,
    payload: dict[str, Any],
    *,
    request: Request | None = None,
    sender: Record | None = None,
) -> list[dict[str, Any]]:
    hooks = [
        h
        for h in ctx.store["hooks"]
        if h["repo_id"] == repo["id"]
        and h.get("active", True)
        and ("*" in h.get("events", []) or event_name in h.get("events", []))
    ]
    if not hooks:
        return []
    full_payload = {
        **payload,
        "repository": serialize_repo(request, ctx, repo),
    }
    if sender is not None and "sender" not in full_payload:
        full_payload["sender"] = serialize_user_summary(request, ctx, sender)
    body = json.dumps(full_payload, separators=(",", ":")).encode("utf-8")
    deliveries: list[dict[str, Any]] = []
    for hook in hooks:
        delivery_id = ctx.ids.guid()
        headers: dict[str, str] = {
            "X-GitHub-Event": event_name,
            "X-GitHub-Delivery": delivery_id,
            "X-GitHub-Hook-ID": str(hook["gh_id"]),
            "User-Agent": "GitHub-Hookshot/emulator",
        }
        secret = hook.get("secret")
        if secret:
            headers["X-Hub-Signature-256"] = "sha256=" + hmac_sha256_hex(secret, body)
        rec = await ctx.webhooks.deliver(
            hook["url"],
            body,
            headers=headers,
            event_type=event_name,
            metadata={"hook_id": hook["gh_id"], "repo": repo["id"], "delivery_id": delivery_id},
        )
        deliveries.append(rec)
    return deliveries
