"""Shared helpers, auth, ACLs, pagination, git helpers, serialization, and webhooks for Bitbucket."""

from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import Request

from emulators.core.auth import basic_credentials, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_guid, stable_hash
from emulators.core.provider import ProviderContext, ctx_url_for_host, external_base, url_for_host
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex

WORKSPACE_SLUG = "halcyonadvisory"
DEFAULT_APP_PASSWORD = "bb_app_local"
DEFAULT_ADMIN_PERSON_ID = "p035"
DEFAULT_ADMIN_USERNAME = "arjun.mehta"

PERM_RANK: dict[str, int] = {
    "none": 0,
    "read": 1,
    "write": 2,
    "admin": 3,
}


def bb_error(
    status: int,
    message: str,
    *,
    detail: str | None = None,
    fields: dict[str, Any] | None = None,
) -> EmulatorError:
    """Build a Bitbucket Cloud REST API 2.0 error envelope."""
    err: dict[str, Any] = {"message": message}
    if detail is not None:
        err["detail"] = detail
    if fields is not None:
        err["fields"] = fields
    return EmulatorError(status, {"type": "error", "error": err})


def stamp(ctx: ProviderContext, dt: datetime | None = None) -> str:
    """Bitbucket Cloud ISO-8601 UTC timestamp with ``+00:00`` offset."""
    value = dt or ctx.clock.now()
    return value.replace(microsecond=0).isoformat()


def next_seq(ctx: ProviderContext, key: str) -> int:
    with ctx.store.lock:
        val = int(ctx.store.meta.get(key, 0)) + 1
        ctx.store.meta[key] = val
        return val


def bb_uuid(*parts: object) -> str:
    """Deterministic Bitbucket brace-wrapped UUID ``{xxxxxxxx-...}``."""
    return "{" + stable_guid("bitbucket", *parts) + "}"


def normalize_uuid(raw: str) -> str:
    cleaned = raw.strip().strip("{}").lower()
    return "{" + cleaned + "}"


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", text.strip().lower()).strip("-")
    return slug or "repo"


def rendered_markdown(raw: str) -> dict[str, str]:
    escaped = html.escape(raw)
    html_body = f"<p>{escaped}</p>" if raw else ""
    return {
        "type": "rendered",
        "raw": raw,
        "markup": "markdown",
        "html": html_body,
    }


# -- URLs ----------------------------------------------------------------------


def api_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    if request is not None:
        return url_for_host(request, ctx, "api.bitbucket.org", path)
    return ctx_url_for_host(ctx, "api.bitbucket.org", path)


def web_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    if request is not None:
        return url_for_host(request, ctx, "bitbucket.org", path)
    return ctx_url_for_host(ctx, "bitbucket.org", path)


def relative_path(request: Request) -> str:
    """Path relative to the provider app root (strips gateway mount ``root_path`` if present)."""
    raw = str(request.scope.get("path", request.url.path))
    root = str(request.scope.get("root_path", "")).rstrip("/")
    if root and raw.startswith(root + "/"):
        return raw[len(root) :]
    if root and raw == root:
        return "/"
    return raw


# -- Pagination ----------------------------------------------------------------


def paginate(
    request: Request,
    items: list[Any],
    *,
    default_pagelen: int = 10,
    max_pagelen: int = 100,
) -> dict[str, Any]:
    """Return a Bitbucket Cloud 2.0 paginated envelope with ``next``/``previous`` links."""
    try:
        pagelen = int(request.query_params.get("pagelen", str(default_pagelen)))
        page = int(request.query_params.get("page", "1"))
    except ValueError as exc:
        raise bb_error(400, "Invalid pagination parameters: page and pagelen must be integers.") from exc
    if pagelen < 1:
        raise bb_error(400, "pagelen must be >= 1.")
    if page < 1:
        raise bb_error(400, "page must be >= 1.")
    pagelen = min(pagelen, max_pagelen)

    total = len(items)
    start = (page - 1) * pagelen
    end = start + pagelen
    sliced = items[start:end]

    base = external_base(request) + relative_path(request)
    base_params = list(request.query_params.multi_items())

    def _page_url(target_page: int) -> str:
        filtered = [(k, v) for k, v in base_params if k not in ("page", "pagelen")]
        filtered.append(("page", str(target_page)))
        filtered.append(("pagelen", str(pagelen)))
        return f"{base}?{urlencode(filtered)}"

    out: dict[str, Any] = {
        "pagelen": pagelen,
        "page": page,
        "size": total,
        "values": sliced,
    }
    if end < total:
        out["next"] = _page_url(page + 1)
    if page > 1 and start > 0:
        out["previous"] = _page_url(page - 1)
    return out


# -- Auth & Users --------------------------------------------------------------


def find_user(ctx: ProviderContext, identifier: str | None) -> Record | None:
    if not identifier:
        return None
    needle = identifier.strip().lower()
    needle_uuid = normalize_uuid(needle)
    users = ctx.store["users"]
    direct = users.get(needle)
    if direct is not None:
        return direct
    for user in users:
        if (
            user["username"].lower() == needle
            or user["nickname"].lower() == needle
            or (user.get("_person_id") or "").lower() == needle
            or (user.get("email") or "").lower() == needle
            or user["uuid"].lower() == needle_uuid
            or user["account_id"].lower() == needle
        ):
            return user
    return None


def authenticate(request: Request, ctx: ProviderContext, *, required: bool = True) -> Record | None:
    """Resolve authenticated Bitbucket user from Bearer OAuth token or Basic App Password.

    Returns ``None`` only when ``required=False`` and no ``Authorization`` header is present.
    Invalid, unknown, or expired credentials always raise 401.
    """
    raw_header = request.headers.get("authorization", "").strip()
    if not raw_header:
        if required:
            raise bb_error(401, "Authentication credentials were not provided.")
        return None

    scheme = raw_header.partition(" ")[0].lower()
    if scheme == "basic":
        creds = basic_credentials(request)
        if creds is None:
            raise bb_error(401, "Invalid Basic authentication header.")
        username, password = creds
        expected_pw = ctx.setting("APP_PASSWORD", DEFAULT_APP_PASSWORD)
        if not expected_pw or password != expected_pw:
            raise bb_error(401, "Invalid username or app password.")
        user = find_user(ctx, username)
        if user is None:
            raise bb_error(401, "Invalid username or app password.")
        return user

    tok = bearer_token(request)
    if not tok:
        raise bb_error(401, "Unsupported or malformed Authorization header.")

    grant = ctx.tokens.resolve(tok)
    if grant is None:
        raise bb_error(401, "Access token expired or invalid.")
    if grant.app_only or not grant.user_id:
        admin = find_user(ctx, DEFAULT_ADMIN_PERSON_ID)
        if admin is None:
            raise bb_error(401, "Access token expired or invalid.")
        return admin
    user = find_user(ctx, grant.user_id)
    if user is None:
        raise bb_error(401, "Access token expired or invalid.")
    return user


# -- Workspace groups & Repository ACLs (fail closed) --------------------------


def get_workspace(ctx: ProviderContext, workspace_ref: str) -> Record:
    needle = workspace_ref.strip().lower()
    needle_uuid = normalize_uuid(needle)
    ws = ctx.store["workspaces"].get(needle)
    if ws is not None:
        return ws
    for rec in ctx.store["workspaces"]:
        if rec["slug"].lower() == needle or rec["uuid"].lower() == needle_uuid:
            return rec
    raise bb_error(404, f"Workspace '{workspace_ref}' not found.")


def user_groups(ctx: ProviderContext, workspace_slug: str, username: str) -> list[str]:
    """Return sorted group slugs in ``workspace_slug`` that contain ``username``."""
    uname = username.lower()
    groups: list[str] = []
    for grp in ctx.store["groups"]:
        if grp["workspace_slug"].lower() != workspace_slug.lower():
            continue
        if uname in {m.lower() for m in grp.get("members", [])}:
            groups.append(grp["slug"])
    return sorted(groups)


def effective_repo_permission(ctx: ProviderContext, repo: Record, user: Record | None) -> str:
    """Compute effective repository permission (``none`` | ``read`` | ``write`` | ``admin``).

    Fail-closed policy for private repositories:
      - Unauthenticated callers always get ``none`` on private repos (``read`` on public repos).
      - Workspace admins (``user["_is_admin"]``) always get ``admin``.
      - Explicitly granted users (``repo["user_permissions"]``) get their granted level.
      - Members of authorized workspace groups (``repo["group_permissions"]``) get the highest
        level granted to any group they belong to.
      - For public repos, any authenticated workspace member gets at least ``read`` (and
        explicitly configured group/user grants may elevate to ``write`` or ``admin``).
    """
    is_private = bool(repo.get("is_private", False))
    if user is None:
        return "none" if is_private else "read"

    if user.get("_is_admin"):
        return "admin"

    uname = user["username"].lower()
    best = "none" if is_private else "read"

    user_perms: dict[str, str] = {
        k.lower(): v.lower() for k, v in (repo.get("user_permissions") or {}).items()
    }
    if uname in user_perms and PERM_RANK.get(user_perms[uname], 0) > PERM_RANK[best]:
        best = user_perms[uname]

    group_perms: dict[str, str] = {
        k.lower(): v.lower() for k, v in (repo.get("group_permissions") or {}).items()
    }
    if group_perms:
        for grp_slug in user_groups(ctx, repo["workspace_slug"], uname):
            level = group_perms.get(grp_slug.lower())
            if level and PERM_RANK.get(level, 0) > PERM_RANK[best]:
                best = level

    return best


def can_access_repo(
    ctx: ProviderContext,
    repo: Record,
    user: Record | None,
    *,
    required_level: str = "read",
) -> bool:
    return PERM_RANK[effective_repo_permission(ctx, repo, user)] >= PERM_RANK[required_level]


def get_repo(
    ctx: ProviderContext,
    workspace_ref: str,
    repo_slug: str,
    user: Record | None,
    *,
    required_level: str = "read",
) -> Record:
    """Lookup a repository and fail closed on missing permissions."""
    ws = get_workspace(ctx, workspace_ref)
    key = f"{ws['slug'].lower()}/{repo_slug.strip().lower()}"
    repo = ctx.store["repos"].get(key)
    if repo is None:
        raise bb_error(404, f"Repository '{ws['slug']}/{repo_slug}' not found.")

    if required_level != "read" and user is None:
        raise bb_error(401, "Authentication credentials were not provided.")

    if not can_access_repo(ctx, repo, user, required_level=required_level):
        raise bb_error(403, f"You do not have {required_level} access to this repository.")
    return repo


# -- Git blobs & commits -------------------------------------------------------


def put_blob(ctx: ProviderContext, data: bytes) -> tuple[str, str]:
    """Store raw file bytes in ``ctx.store.blobs`` and return ``(git_blob_sha, blob_ref)``."""
    header = f"blob {len(data)}\0".encode()
    git_sha = hashlib.sha1(header + data).hexdigest()
    ref = ctx.store.blobs.put(data)
    ctx.store["blob_index"].put({"id": git_sha, "ref": ref, "size": len(data)})
    return git_sha, ref


def get_blob_bytes(ctx: ProviderContext, git_sha: str) -> bytes | None:
    entry = ctx.store["blob_index"].get(git_sha)
    if entry is None:
        return None
    return ctx.store.blobs.get(entry["ref"])


def get_commit(ctx: ProviderContext, repo_id: str, commit_hash: str) -> Record | None:
    direct = ctx.store["commits"].get(f"{repo_id}:{commit_hash}")
    if direct is not None:
        return direct
    prefix = commit_hash.lower()
    if len(prefix) >= 7:
        for rec in ctx.store["commits"]:
            if rec["repo_id"] == repo_id and rec["hash"].lower().startswith(prefix):
                return rec
    return None


def create_commit(
    ctx: ProviderContext,
    repo: Record,
    *,
    tree: dict[str, str],
    parents: list[str],
    author: Record,
    message: str,
    timestamp: str,
    seed_key: str | None = None,
) -> Record:
    if seed_key is not None:
        commit_hash = stable_hash("bitbucket-commit", repo["id"], seed_key, length=40)
    else:
        seq = next_seq(ctx, "commit_seq")
        raw = json.dumps(
            {
                "repo": repo["id"],
                "seq": seq,
                "tree": sorted(tree.items()),
                "parents": parents,
                "author": author["username"],
                "message": message,
                "date": timestamp,
            },
            sort_keys=True,
        ).encode()
        commit_hash = hashlib.sha1(raw).hexdigest()

    rec = {
        "id": f"{repo['id']}:{commit_hash}",
        "repo_id": repo["id"],
        "hash": commit_hash,
        "tree": dict(tree),
        "parents": list(parents),
        "author_username": author["username"],
        "author_name": author["display_name"],
        "author_email": author["email"],
        "message": message,
        "date": timestamp,
    }
    ctx.store["commits"].put(rec)
    return rec


def resolve_revision(ctx: ProviderContext, repo: Record, revision: str | None) -> Record:
    """Resolve a branch name or commit hash to a commit record."""
    target = (revision or repo.get("mainbranch") or "main").strip()
    branches: dict[str, str] = repo.get("branches") or {}
    if target in branches:
        commit = get_commit(ctx, repo["id"], branches[target])
        if commit is not None:
            return commit
    commit = get_commit(ctx, repo["id"], target)
    if commit is not None:
        return commit
    raise bb_error(404, f"Commit or ref '{target}' not found.")


def walk_commits(ctx: ProviderContext, repo: Record, start_hash: str) -> list[Record]:
    """Walk parent chain starting at ``start_hash`` in reverse chronological order."""
    visited: set[str] = set()
    queue: list[str] = [start_hash]
    out: list[Record] = []
    while queue:
        sha = queue.pop(0)
        if sha in visited:
            continue
        visited.add(sha)
        rec = get_commit(ctx, repo["id"], sha)
        if rec is None:
            continue
        out.append(rec)
        for parent in rec.get("parents", []):
            if parent not in visited:
                queue.append(parent)
    out.sort(key=lambda r: r["date"], reverse=True)
    return out


def guess_mimetype(path: str) -> str:
    if path.endswith(".md"):
        return "text/markdown"
    if path.endswith(".ts"):
        return "text/typescript"
    if path.endswith(".go"):
        return "text/x-go"
    if path.endswith(".toml"):
        return "application/toml"
    if path.endswith(".yml") or path.endswith(".yaml"):
        return "application/x-yaml"
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "text/plain"


# -- Query filtering helper ----------------------------------------------------


def filter_q(items: list[dict[str, Any]], q: str | None, field_map: dict[str, str]) -> list[dict[str, Any]]:
    """Apply basic Bitbucket Cloud ``q`` filter expressions (``=``, ``~``) joined by ``AND``."""
    if not q or not q.strip():
        return items
    clauses = [
        clause.strip() for clause in re.split(r"\s+AND\s+", q.strip(), flags=re.IGNORECASE) if clause.strip()
    ]
    result = list(items)
    for clause in clauses:
        m = re.match(r'^([a-zA-Z0-9_.]+)\s*(=|~)\s*"?([^"]*)"?$', clause)
        if not m:
            continue
        raw_field, op, raw_val = m.group(1), m.group(2), m.group(3)
        attr = field_map.get(raw_field, raw_field)
        val_lower = raw_val.lower()
        filtered: list[dict[str, Any]] = []
        for item in result:
            cur: Any = item
            for part in attr.split("."):
                cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                continue
            cur_str = str(cur).lower()
            if isinstance(cur, bool):
                cur_str = "true" if cur else "false"
            if (op == "=" and cur_str == val_lower) or (op == "~" and val_lower in cur_str):
                filtered.append(item)
        result = filtered
    return result


# -- Wire serializers ----------------------------------------------------------


def serialize_user_summary(request: Request | None, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    encoded_uuid = quote(user["uuid"], safe="")
    return {
        "type": "user",
        "uuid": user["uuid"],
        "username": user["username"],
        "nickname": user["nickname"],
        "display_name": user["display_name"],
        "account_id": user["account_id"],
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/users/{encoded_uuid}")},
            "html": {"href": web_url(request, ctx, f"/{encoded_uuid}/")},
            "avatar": {"href": web_url(request, ctx, f"/account/{user['username']}/avatar/")},
        },
    }


def serialize_user(request: Request | None, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    base = serialize_user_summary(request, ctx, user)
    base.update(
        {
            "account_status": "active",
            "created_on": user["created_on"],
            "is_staff": False,
        }
    )
    return base


def serialize_workspace_summary(request: Request | None, ctx: ProviderContext, ws: Record) -> dict[str, Any]:
    slug = ws["slug"]
    return {
        "type": "workspace",
        "uuid": ws["uuid"],
        "slug": slug,
        "name": ws["name"],
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/workspaces/{slug}")},
            "html": {"href": web_url(request, ctx, f"/{slug}/")},
            "avatar": {"href": web_url(request, ctx, f"/workspaces/{slug}/avatar/")},
        },
    }


def serialize_workspace(request: Request | None, ctx: ProviderContext, ws: Record) -> dict[str, Any]:
    slug = ws["slug"]
    data = serialize_workspace_summary(request, ctx, ws)
    data["is_private"] = bool(ws.get("is_private", False))
    data["created_on"] = ws["created_on"]
    data["links"]["repositories"] = {"href": api_url(request, ctx, f"/2.0/repositories/{slug}")}
    data["links"]["members"] = {"href": api_url(request, ctx, f"/2.0/workspaces/{slug}/members")}
    return data


def serialize_repo_summary(request: Request | None, ctx: ProviderContext, repo: Record) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    return {
        "type": "repository",
        "uuid": repo["uuid"],
        "slug": repo["slug"],
        "name": repo["name"],
        "full_name": full,
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}")},
            "html": {"href": web_url(request, ctx, f"/{full}")},
            "avatar": {"href": web_url(request, ctx, f"/{full}/avatar/")},
        },
    }


def serialize_repo(request: Request | None, ctx: ProviderContext, repo: Record) -> dict[str, Any]:
    ws = get_workspace(ctx, repo["workspace_slug"])
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    mainbranch = repo.get("mainbranch") or "main"
    return {
        "type": "repository",
        "uuid": repo["uuid"],
        "slug": repo["slug"],
        "name": repo["name"],
        "full_name": full,
        "description": repo.get("description", ""),
        "is_private": bool(repo.get("is_private", False)),
        "scm": repo.get("scm", "git"),
        "language": repo.get("language", ""),
        "has_issues": bool(repo.get("has_issues", True)),
        "has_wiki": bool(repo.get("has_wiki", False)),
        "fork_policy": repo.get("fork_policy", "allow_forks"),
        "size": int(repo.get("size", 1024)),
        "created_on": repo["created_on"],
        "updated_on": repo["updated_on"],
        "mainbranch": {"type": "branch", "name": mainbranch},
        "workspace": serialize_workspace_summary(request, ctx, ws),
        "owner": serialize_workspace_summary(request, ctx, ws),
        "project": {
            "type": "project",
            "key": repo.get("project_key", "HAL"),
            "name": repo.get("project_name", "Halcyon Engineering"),
            "uuid": bb_uuid("project", repo.get("project_key", "HAL")),
        },
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}")},
            "html": {"href": web_url(request, ctx, f"/{full}")},
            "commits": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/commits")},
            "branches": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/refs/branches")},
            "pullrequests": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests")},
            "issues": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/issues")},
            "source": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/src")},
            "hooks": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/hooks")},
            "clone": [
                {"name": "https", "href": web_url(request, ctx, f"/{full}.git")},
                {"name": "ssh", "href": f"git@bitbucket.org:{full}.git"},
            ],
        },
    }


def serialize_commit_stub(
    request: Request | None, ctx: ProviderContext, repo: Record, commit_hash: str
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    return {
        "type": "commit",
        "hash": commit_hash,
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/commit/{commit_hash}")},
            "html": {"href": web_url(request, ctx, f"/{full}/commits/{commit_hash}")},
        },
    }


def serialize_commit(
    request: Request | None, ctx: ProviderContext, repo: Record, commit: Record
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    author = find_user(ctx, commit.get("author_username"))
    author_obj: dict[str, Any] = {
        "type": "author",
        "raw": f"{commit['author_name']} <{commit['author_email']}>",
    }
    if author is not None:
        author_obj["user"] = serialize_user_summary(request, ctx, author)
    return {
        "type": "commit",
        "hash": commit["hash"],
        "date": commit["date"],
        "message": commit["message"],
        "summary": rendered_markdown(commit["message"]),
        "author": author_obj,
        "parents": [serialize_commit_stub(request, ctx, repo, p) for p in commit.get("parents", [])],
        "repository": serialize_repo_summary(request, ctx, repo),
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/commit/{commit['hash']}")},
            "html": {"href": web_url(request, ctx, f"/{full}/commits/{commit['hash']}")},
        },
    }


def serialize_branch(
    request: Request | None, ctx: ProviderContext, repo: Record, name: str, tip_hash: str
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    encoded = quote(name, safe="")
    commit = get_commit(ctx, repo["id"], tip_hash)
    target = (
        serialize_commit(request, ctx, repo, commit)
        if commit is not None
        else serialize_commit_stub(request, ctx, repo, tip_hash)
    )
    return {
        "type": "branch",
        "name": name,
        "default_merge_strategy": "merge_commit",
        "merge_strategies": ["merge_commit", "squash", "fast_forward"],
        "target": target,
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/refs/branches/{encoded}")},
            "commits": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/commits/{encoded}")},
            "html": {"href": web_url(request, ctx, f"/{full}/branch/{encoded}")},
        },
    }


def serialize_pr(request: Request | None, ctx: ProviderContext, repo: Record, pr: Record) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    pr_id = pr["number"]
    author = find_user(ctx, pr["author_username"])
    closed_by = find_user(ctx, pr.get("closed_by")) if pr.get("closed_by") else None
    repo_summary = serialize_repo_summary(request, ctx, repo)
    reviewers = []
    for r_name in pr.get("reviewers", []):
        u = find_user(ctx, r_name)
        if u is not None:
            reviewers.append(serialize_user_summary(request, ctx, u))
    comment_count = sum(
        1 for cm in ctx.store["pr_comments"] if cm["repo_id"] == repo["id"] and cm["pr_number"] == pr_id
    )
    merge_commit = (
        serialize_commit_stub(request, ctx, repo, pr["merge_commit"]) if pr.get("merge_commit") else None
    )
    return {
        "type": "pullrequest",
        "id": pr_id,
        "title": pr["title"],
        "description": pr.get("description", ""),
        "summary": rendered_markdown(pr.get("description", "")),
        "state": pr["state"],
        "author": serialize_user_summary(request, ctx, author) if author else None,
        "source": {
            "branch": {"name": pr["source_branch"]},
            "commit": serialize_commit_stub(request, ctx, repo, pr["source_hash"]),
            "repository": repo_summary,
        },
        "destination": {
            "branch": {"name": pr["destination_branch"]},
            "commit": serialize_commit_stub(request, ctx, repo, pr["destination_hash"]),
            "repository": repo_summary,
        },
        "merge_commit": merge_commit,
        "close_source_branch": bool(pr.get("close_source_branch", False)),
        "closed_by": serialize_user_summary(request, ctx, closed_by) if closed_by else None,
        "reason": pr.get("reason", ""),
        "comment_count": comment_count,
        "task_count": 0,
        "reviewers": reviewers,
        "participants": [
            {"type": "participant", "user": rev, "role": "REVIEWER", "approved": False} for rev in reviewers
        ],
        "created_on": pr["created_on"],
        "updated_on": pr["updated_on"],
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests/{pr_id}")},
            "html": {"href": web_url(request, ctx, f"/{full}/pull-requests/{pr_id}")},
            "commits": {
                "href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests/{pr_id}/commits")
            },
            "comments": {
                "href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests/{pr_id}/comments")
            },
            "merge": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests/{pr_id}/merge")},
        },
    }


def serialize_pr_comment(
    request: Request | None, ctx: ProviderContext, repo: Record, comment: Record
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    pr_id = comment["pr_number"]
    cid = comment["number"]
    author = find_user(ctx, comment["author_username"])
    out: dict[str, Any] = {
        "type": "pullrequest_comment",
        "id": cid,
        "content": rendered_markdown(comment["content_raw"]),
        "user": serialize_user_summary(request, ctx, author) if author else None,
        "pullrequest": {
            "type": "pullrequest",
            "id": pr_id,
            "links": {
                "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests/{pr_id}")},
                "html": {"href": web_url(request, ctx, f"/{full}/pull-requests/{pr_id}")},
            },
        },
        "deleted": False,
        "created_on": comment["created_on"],
        "updated_on": comment["updated_on"],
        "links": {
            "self": {
                "href": api_url(request, ctx, f"/2.0/repositories/{full}/pullrequests/{pr_id}/comments/{cid}")
            },
            "html": {"href": web_url(request, ctx, f"/{full}/pull-requests/{pr_id}#comment-{cid}")},
        },
    }
    if comment.get("inline"):
        out["inline"] = comment["inline"]
    if comment.get("parent_id"):
        out["parent"] = {"id": comment["parent_id"]}
    return out


def serialize_issue(
    request: Request | None, ctx: ProviderContext, repo: Record, issue: Record
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    issue_id = issue["number"]
    reporter = find_user(ctx, issue["reporter_username"])
    assignee = find_user(ctx, issue.get("assignee_username")) if issue.get("assignee_username") else None
    return {
        "type": "issue",
        "id": issue_id,
        "title": issue["title"],
        "content": rendered_markdown(issue.get("content_raw", "")),
        "state": issue["state"],
        "kind": issue["kind"],
        "priority": issue["priority"],
        "reporter": serialize_user_summary(request, ctx, reporter) if reporter else None,
        "assignee": serialize_user_summary(request, ctx, assignee) if assignee else None,
        "repository": serialize_repo_summary(request, ctx, repo),
        "votes": int(issue.get("votes", 0)),
        "watches": int(issue.get("watches", 1)),
        "created_on": issue["created_on"],
        "updated_on": issue["updated_on"],
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/issues/{issue_id}")},
            "html": {"href": web_url(request, ctx, f"/{full}/issues/{issue_id}")},
            "comments": {
                "href": api_url(request, ctx, f"/2.0/repositories/{full}/issues/{issue_id}/comments")
            },
        },
    }


def serialize_issue_comment(
    request: Request | None, ctx: ProviderContext, repo: Record, comment: Record
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    issue_id = comment["issue_number"]
    cid = comment["number"]
    author = find_user(ctx, comment["author_username"])
    return {
        "type": "issue_comment",
        "id": cid,
        "content": rendered_markdown(comment["content_raw"]),
        "user": serialize_user_summary(request, ctx, author) if author else None,
        "issue": {
            "type": "issue",
            "id": issue_id,
            "links": {
                "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/issues/{issue_id}")},
                "html": {"href": web_url(request, ctx, f"/{full}/issues/{issue_id}")},
            },
        },
        "created_on": comment["created_on"],
        "updated_on": comment["updated_on"],
        "links": {
            "self": {
                "href": api_url(request, ctx, f"/2.0/repositories/{full}/issues/{issue_id}/comments/{cid}")
            },
            "html": {"href": web_url(request, ctx, f"/{full}/issues/{issue_id}#comment-{cid}")},
        },
    }


def serialize_hook(
    request: Request | None, ctx: ProviderContext, repo: Record, hook: Record
) -> dict[str, Any]:
    full = f"{repo['workspace_slug']}/{repo['slug']}"
    encoded_uid = quote(hook["uuid"], safe="")
    return {
        "type": "webhook_subscription",
        "uuid": hook["uuid"],
        "url": hook["url"],
        "description": hook.get("description", ""),
        "active": bool(hook.get("active", True)),
        "secret_set": bool(hook.get("secret")),
        "events": list(hook.get("events", [])),
        "subject_type": "repository",
        "subject": serialize_repo_summary(request, ctx, repo),
        "created_at": hook["created_at"],
        "links": {
            "self": {"href": api_url(request, ctx, f"/2.0/repositories/{full}/hooks/{encoded_uid}")},
        },
    }


# -- Webhook delivery ----------------------------------------------------------


async def emit_event(
    ctx: ProviderContext,
    repo: Record,
    event_key: str,
    payload: dict[str, Any],
    *,
    actor: Record | None = None,
) -> None:
    """Deliver a Bitbucket Cloud webhook event with HMAC-SHA256 ``X-Hub-Signature``."""
    hooks = [
        h
        for h in ctx.store["hooks"]
        if h["repo_id"] == repo["id"]
        and h.get("active", True)
        and (event_key in h.get("events", []) or "*" in h.get("events", []))
    ]
    if not hooks:
        return

    body_dict = dict(payload)
    body_dict.setdefault("repository", serialize_repo(None, ctx, repo))
    if actor is not None:
        body_dict.setdefault("actor", serialize_user_summary(None, ctx, actor))
    body_bytes = json.dumps(body_dict, separators=(",", ":"), default=str).encode("utf-8")

    for hook in hooks:
        request_uuid = "{" + ctx.ids.guid() + "}"
        secret = hook.get("secret") or ""

        def _sign(raw: bytes, attempt: int, _secret: str = secret) -> dict[str, str]:
            hdrs: dict[str, str] = {"X-Attempt-Number": str(attempt)}
            if _secret:
                hdrs["X-Hub-Signature"] = f"sha256={hmac_sha256_hex(_secret, raw)}"
            return hdrs

        await ctx.webhooks.deliver(
            hook["url"],
            body_bytes,
            headers={
                "X-Event-Key": event_key,
                "X-Hook-UUID": hook["uuid"],
                "X-Request-UUID": request_uuid,
                "User-Agent": "Bitbucket-Webhooks/2.0",
            },
            event_type=event_key,
            metadata={"repo": f"{repo['workspace_slug']}/{repo['slug']}", "hook_uuid": hook["uuid"]},
            sign=_sign,
        )
