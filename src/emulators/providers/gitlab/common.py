"""Shared helpers, auth, ACL enforcement, pagination, git objects, serializers, and webhooks for GitLab."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urlencode

from fastapi import Request, Response

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext, ctx_url_for_host, external_base, url_for_host
from emulators.core.store import Record

DEFAULT_PAT = "glpat_halcyon_local"
DEFAULT_ADMIN_PERSON_ID = "p035"
SLASH_SENTINEL = "~2F~"

# Standard GitLab access levels
NO_ACCESS = 0
GUEST_ACCESS = 10
REPORTER_ACCESS = 20
DEVELOPER_ACCESS = 30
MAINTAINER_ACCESS = 40
OWNER_ACCESS = 50

VALID_VISIBILITIES = ("public", "internal", "private")
VALID_ACCESS_LEVELS = (GUEST_ACCESS, REPORTER_ACCESS, DEVELOPER_ACCESS, MAINTAINER_ACCESS, OWNER_ACCESS)


def gl_error(status: int, message: str | dict[str, Any]) -> EmulatorError:
    """Build a GitLab REST API v4 error envelope."""
    return EmulatorError(status, {"message": message})


def oauth_error(status: int, error: str, description: str) -> EmulatorError:
    """Build an RFC 6749 OAuth error envelope as returned by GitLab ``/oauth/*``."""
    return EmulatorError(status, {"error": error, "error_description": description})


def stamp(ctx: ProviderContext, dt: datetime | None = None) -> str:
    return isoformat_z(dt or ctx.clock.now())


def next_seq(ctx: ProviderContext, key: str, start: int = 1) -> int:
    with ctx.store.lock:
        current = ctx.store.meta.get(key)
        val = start if current is None else int(current) + 1
        ctx.store.meta[key] = val
        return val


def decode_path_id(raw: str) -> str:
    """Restore percent-encoded slashes preserved by ``EncodedSlashMiddleware``."""
    return unquote(raw).replace(SLASH_SENTINEL, "/").strip("/")


def web_url(request: Request | None, ctx: ProviderContext, path: str) -> str:
    if request is not None:
        return url_for_host(request, ctx, "gitlab.com", path)
    return ctx_url_for_host(ctx, "gitlab.com", path)


def relative_path(request: Request) -> str:
    """Provider-relative path with encoded slashes restored for Link headers."""
    raw = str(request.scope.get("path", request.url.path))
    root = str(request.scope.get("root_path", "")).rstrip("/")
    if root and raw.startswith(root + "/"):
        raw = raw[len(root) :]
    elif root and raw == root:
        raw = "/"
    return raw.replace(SLASH_SENTINEL, "%2F")


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._/-]+", "-", text.strip().lower())
    slug = re.sub(r"-{2,}", "-", slug).strip("-/")
    return slug or "untitled"


async def read_payload(request: Request) -> dict[str, Any]:
    """Read JSON body, form body, or query params (GitLab REST API v4 accepts all three)."""
    data: dict[str, Any] = {}
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    raw = await request.body()
    if raw:
        if ctype == "application/json" or raw.lstrip().startswith((b"{", b"[")):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    data.update(parsed)
            except ValueError as exc:
                raise gl_error(400, "Invalid JSON payload") from exc
        else:
            form = await request.form()
            for k, v in form.items():
                data[k] = str(v)
    for k, v in request.query_params.items():
        data.setdefault(k, v)
    return data


def parse_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def parse_labels(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(item).strip() for item in val if str(item).strip()]
    return [part.strip() for part in str(val).split(",") if part.strip()]


def parse_int_list(val: Any) -> list[int]:
    if val is None:
        return []
    if isinstance(val, list):
        items = val
    elif isinstance(val, int):
        items = [val]
    else:
        items = [p.strip() for p in str(val).split(",") if p.strip()]
    out: list[int] = []
    for item in items:
        try:
            out.append(int(item))
        except (TypeError, ValueError) as exc:
            raise gl_error(400, f"Invalid integer value '{item}'") from exc
    return out


# -- Authentication ------------------------------------------------------------


def extract_token(request: Request) -> str | None:
    """Extract GitLab PAT (``PRIVATE-TOKEN``) or Bearer/OAuth token."""
    private_token = request.headers.get("private-token", "").strip()
    if private_token:
        return private_token
    tok = bearer_token(request)
    if tok:
        return tok
    q_token = request.query_params.get("private_token") or request.query_params.get("access_token")
    if q_token and q_token.strip():
        return q_token.strip()
    return None


def find_user(ctx: ProviderContext, identifier: str | int | None) -> Record | None:
    if identifier is None:
        return None
    needle = str(identifier).strip()
    if not needle:
        return None
    users = ctx.store["users"]
    direct = users.get(needle)
    if direct is not None:
        return direct
    lower = needle.lower()
    dash_variant = lower.replace(".", "-")
    for user in users:
        uname = user["username"].lower()
        if (
            str(user["id"]) == needle
            or uname == lower
            or uname.replace(".", "-") == dash_variant
            or (user.get("_person_id") or "").lower() == lower
            or (user.get("email") or "").lower() == lower
        ):
            return user
    return None


def authenticate(request: Request, ctx: ProviderContext, *, required: bool = True) -> Record | None:
    """Resolve authenticated GitLab user from ``PRIVATE-TOKEN`` or ``Authorization: Bearer``.

    Returns ``None`` only when ``required=False`` and no credentials were sent.
    Invalid, revoked, or expired credentials always raise 401.
    """
    has_header = bool(
        request.headers.get("private-token", "").strip()
        or request.headers.get("authorization", "").strip()
        or request.query_params.get("private_token")
        or request.query_params.get("access_token")
    )
    if not has_header:
        if required:
            raise gl_error(401, "401 Unauthorized")
        return None

    token = extract_token(request)
    if not token:
        raise gl_error(401, "401 Unauthorized")

    configured_pat = ctx.setting("TOKEN", DEFAULT_PAT)
    if configured_pat and token == configured_pat:
        user = find_user(ctx, DEFAULT_ADMIN_PERSON_ID)
        if user is None:
            raise gl_error(401, "401 Unauthorized")
        return user

    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise gl_error(401, "401 Unauthorized")
    if grant.app_only or not grant.user_id:
        user = find_user(ctx, DEFAULT_ADMIN_PERSON_ID)
        if user is None:
            raise gl_error(401, "401 Unauthorized")
        return user
    user = find_user(ctx, grant.user_id)
    if user is None:
        raise gl_error(401, "401 Unauthorized")
    return user


# -- Visibility & Role ACLs (fail closed) --------------------------------------


def group_chain(ctx: ProviderContext, group: Record) -> list[Record]:
    """Return ``[group, parent, grandparent, ...]`` safely without cycles."""
    chain: list[Record] = []
    seen: set[int] = set()
    curr: Record | None = group
    while curr is not None and int(curr["id"]) not in seen:
        seen.add(int(curr["id"]))
        chain.append(curr)
        pid = curr.get("parent_id")
        curr = ctx.store["groups"].get(str(pid)) if pid is not None else None
    return chain


def effective_group_access(ctx: ProviderContext, group: Record, user: Record | None) -> int:
    """Return highest GitLab access level (0..50) for ``user`` on ``group`` (direct + ancestors)."""
    if user is None:
        return NO_ACCESS
    uid = str(user["id"])
    best = NO_ACCESS
    for g in group_chain(ctx, group):
        level = int(g.get("members", {}).get(uid, NO_ACCESS))
        if level > best:
            best = level
    return best


def effective_project_access(ctx: ProviderContext, project: Record, user: Record | None) -> int:
    """Return highest GitLab access level (0..50) for ``user`` on ``project`` (direct + inherited)."""
    if user is None:
        return NO_ACCESS
    uid = str(user["id"])
    best = int(project.get("members", {}).get(uid, NO_ACCESS))
    ns_kind = project.get("namespace_kind", "group")
    if ns_kind == "group":
        group = ctx.store["groups"].get(str(project["namespace_id"]))
        if group is not None:
            inherited = effective_group_access(ctx, group, user)
            if inherited > best:
                best = inherited
    elif str(project.get("namespace_id")) == uid:
        best = max(best, OWNER_ACCESS)
    return best


def can_view_group(ctx: ProviderContext, group: Record, user: Record | None) -> bool:
    vis = group.get("visibility", "private")
    if vis == "public":
        return True
    if vis == "internal":
        return user is not None
    # Private: strictly fail closed unless explicit member (direct or ancestor).
    return effective_group_access(ctx, group, user) >= GUEST_ACCESS


def can_view_project(ctx: ProviderContext, project: Record, user: Record | None) -> bool:
    vis = project.get("visibility", "private")
    if vis == "public":
        return True
    if vis == "internal":
        return user is not None
    # Private: strictly fail closed unless explicit direct or inherited group member.
    return effective_project_access(ctx, project, user) >= GUEST_ACCESS


def can_read_repository(ctx: ProviderContext, project: Record, user: Record | None) -> bool:
    """Guests on private projects cannot read repository code/MRs/wikis (Reporter 20+ required)."""
    if not can_view_project(ctx, project, user):
        return False
    if project.get("visibility") == "private":
        return effective_project_access(ctx, project, user) >= REPORTER_ACCESS
    return True


def find_group(ctx: ProviderContext, raw_id: str) -> Record | None:
    needle = decode_path_id(raw_id)
    if not needle:
        return None
    if needle.isdigit():
        found = ctx.store["groups"].get(needle)
        if found is not None:
            return found
    lower = needle.lower()
    for group in ctx.store["groups"]:
        if group["full_path"].lower() == lower or group["path"].lower() == lower:
            return group
    return None


def require_group(
    ctx: ProviderContext,
    raw_id: str,
    user: Record | None,
    *,
    min_access: int = NO_ACCESS,
) -> Record:
    group = find_group(ctx, raw_id)
    if group is None or not can_view_group(ctx, group, user):
        raise gl_error(404, "404 Group Not Found")
    if min_access > NO_ACCESS:
        if user is None:
            raise gl_error(401, "401 Unauthorized")
        if effective_group_access(ctx, group, user) < min_access:
            raise gl_error(403, "403 Forbidden")
    return group


def find_project(ctx: ProviderContext, raw_id: str) -> Record | None:
    needle = decode_path_id(raw_id)
    if not needle:
        return None
    if needle.isdigit():
        found = ctx.store["projects"].get(needle)
        if found is not None:
            return found
    lower = needle.lower()
    for project in ctx.store["projects"]:
        if project["path_with_namespace"].lower() == lower:
            return project
    return None


def require_project(
    ctx: ProviderContext,
    raw_id: str,
    user: Record | None,
    *,
    min_access: int = NO_ACCESS,
    repo_read: bool = False,
) -> Record:
    """Resolve a project by numeric ID or ``namespace/path`` with fail-closed ACL enforcement."""
    project = find_project(ctx, raw_id)
    if project is None or not can_view_project(ctx, project, user):
        raise gl_error(404, "404 Project Not Found")
    if repo_read and not can_read_repository(ctx, project, user):
        raise gl_error(403, "403 Forbidden")
    if min_access > NO_ACCESS:
        if user is None:
            raise gl_error(401, "401 Unauthorized")
        if effective_project_access(ctx, project, user) < min_access:
            raise gl_error(403, "403 Forbidden")
    return project


# -- Pagination ----------------------------------------------------------------


def parse_pagination(
    request: Request, *, default_per_page: int = 20, max_per_page: int = 100
) -> tuple[int, int]:
    try:
        per_page = int(request.query_params.get("per_page", str(default_per_page)))
        page = int(request.query_params.get("page", "1"))
    except ValueError as exc:
        raise gl_error(400, "Invalid pagination parameters") from exc
    per_page = max(1, min(per_page, max_per_page))
    page = max(1, page)
    return page, per_page


def paginate(
    request: Request,
    response: Response,
    items: list[Any],
    *,
    default_per_page: int = 20,
    max_per_page: int = 100,
) -> list[Any]:
    """Slice ``items`` and attach GitLab pagination headers (``X-Page``, ``X-Total``, ``Link``, etc.)."""
    page, per_page = parse_pagination(request, default_per_page=default_per_page, max_per_page=max_per_page)
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    start = (page - 1) * per_page
    sliced = items[start : start + per_page]

    next_page = str(page + 1) if page < total_pages else ""
    prev_page = str(page - 1) if page > 1 else ""

    response.headers["X-Page"] = str(page)
    response.headers["X-Per-Page"] = str(per_page)
    response.headers["X-Total"] = str(total)
    response.headers["X-Total-Pages"] = str(total_pages)
    response.headers["X-Next-Page"] = next_page
    response.headers["X-Prev-Page"] = prev_page

    base = external_base(request) + relative_path(request)
    params = dict(request.query_params)
    params["per_page"] = str(per_page)

    def page_url(p: int) -> str:
        q = dict(params)
        q["page"] = str(p)
        return f"{base}?{urlencode(q)}"

    links: list[str] = []
    if page < total_pages:
        links.append(f'<{page_url(page + 1)}>; rel="next"')
    if page > 1:
        links.append(f'<{page_url(page - 1)}>; rel="prev"')
    links.append(f'<{page_url(1)}>; rel="first"')
    links.append(f'<{page_url(total_pages)}>; rel="last"')
    response.headers["Link"] = ", ".join(links)
    return sliced


# -- Git Objects ---------------------------------------------------------------


def git_blob_sha(content: bytes) -> str:
    header = f"blob {len(content)}\x00".encode()
    return hashlib.sha1(header + content).hexdigest()


def put_blob(ctx: ProviderContext, content: bytes) -> tuple[str, str]:
    blob_sha = git_blob_sha(content)
    store_key = ctx.store.blobs.put(content)
    ctx.store["git_blobs"].put(
        {
            "id": blob_sha,
            "store_key": store_key,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    )
    return blob_sha, store_key


def get_blob_bytes(ctx: ProviderContext, blob_sha: str) -> bytes:
    rec = ctx.store["git_blobs"].get(blob_sha)
    if rec is None:
        return b""
    return ctx.store.blobs.get(rec["store_key"])


def commit_key(project_id: int, sha: str) -> str:
    return f"{project_id}:{sha}"


def get_commit(ctx: ProviderContext, project_id: int, sha: str) -> Record | None:
    exact = ctx.store["commits"].get(commit_key(project_id, sha))
    if exact is not None:
        return exact
    prefix = f"{project_id}:{sha.lower()}"
    for c in ctx.store["commits"]:
        if c["id"].startswith(prefix):
            return c
    return None


def create_commit(
    ctx: ProviderContext,
    project: Record,
    *,
    tree: dict[str, str],
    parents: list[str],
    author: Record,
    message: str,
    timestamp: str,
) -> Record:
    tree_sig = "|".join(f"{k}:{v}" for k, v in sorted(tree.items()))
    raw = f"{project['id']}|{','.join(parents)}|{author['email']}|{timestamp}|{message}|{tree_sig}".encode()
    sha = hashlib.sha1(raw).hexdigest()
    record: Record = {
        "id": commit_key(int(project["id"]), sha),
        "sha": sha,
        "project_id": int(project["id"]),
        "tree": dict(tree),
        "parent_ids": list(parents),
        "message": message,
        "author_name": author["name"],
        "author_email": author["email"],
        "author_id": int(author["id"]),
        "authored_date": timestamp,
        "committer_name": author["name"],
        "committer_email": author["email"],
        "committed_date": timestamp,
        "created_at": timestamp,
    }
    ctx.store["commits"].put(record)
    return record


def resolve_ref_commit(ctx: ProviderContext, project: Record, ref: str | None) -> tuple[str, Record | None]:
    """Resolve branch name, tag, or commit SHA to ``(resolved_ref_name, commit_record)``."""
    target = (ref or project["default_branch"]).strip()
    branches: dict[str, str] = project.get("branches", {})
    if target in branches:
        return target, get_commit(ctx, int(project["id"]), branches[target])
    commit = get_commit(ctx, int(project["id"]), target)
    if commit is not None:
        return target, commit
    return target, None


def walk_commits(ctx: ProviderContext, project_id: int, start_sha: str) -> list[Record]:
    out: list[Record] = []
    seen: set[str] = set()
    queue: list[str] = [start_sha]
    while queue:
        sha = queue.pop(0)
        if sha in seen:
            continue
        seen.add(sha)
        commit = get_commit(ctx, project_id, sha)
        if commit is None:
            continue
        out.append(commit)
        for p in commit.get("parent_ids", []):
            if p not in seen:
                queue.append(p)
    out.sort(key=lambda item: item["committed_date"], reverse=True)
    return out


def guess_media_type(path: str) -> str:
    guessed, _ = mimetypes.guess_type(path)
    if guessed:
        return guessed
    if path.endswith((".md", ".yml", ".yaml", ".toml", ".ts", ".go", ".py", ".json", ".txt")):
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


# -- Serializers ---------------------------------------------------------------


def serialize_user_brief(request: Request | None, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    return {
        "id": int(user["id"]),
        "username": user["username"],
        "name": user["name"],
        "state": user.get("state", "active"),
        "locked": False,
        "avatar_url": web_url(request, ctx, f"/uploads/-/system/user/avatar/{user['id']}/avatar.png"),
        "web_url": web_url(request, ctx, f"/{user['username']}"),
    }


def serialize_user_full(request: Request | None, ctx: ProviderContext, user: Record) -> dict[str, Any]:
    base = serialize_user_brief(request, ctx, user)
    return {
        **base,
        "created_at": user["created_at"],
        "bio": user.get("bio", ""),
        "location": user.get("location", ""),
        "public_email": user.get("email", ""),
        "organization": user.get("organization", ctx.world.org.name),
        "job_title": user.get("job_title", ""),
        "bot": False,
        "email": user.get("email", ""),
        "is_admin": bool(user.get("is_admin", False)),
        "can_create_group": True,
        "can_create_project": True,
        "two_factor_enabled": True,
    }


def serialize_member(
    request: Request | None,
    ctx: ProviderContext,
    user: Record,
    access_level: int,
    *,
    created_at: str | None = None,
) -> dict[str, Any]:
    return {
        **serialize_user_brief(request, ctx, user),
        "access_level": int(access_level),
        "created_at": created_at or user["created_at"],
        "expires_at": None,
        "membership_state": "active",
    }


def serialize_group(request: Request | None, ctx: ProviderContext, group: Record) -> dict[str, Any]:
    return {
        "id": int(group["id"]),
        "web_url": web_url(request, ctx, f"/groups/{group['full_path']}"),
        "name": group["name"],
        "path": group["path"],
        "description": group.get("description", ""),
        "visibility": group.get("visibility", "private"),
        "share_with_group_lock": False,
        "require_two_factor_authentication": False,
        "project_creation_level": "developer",
        "subgroup_creation_level": "maintainer",
        "full_name": group.get("full_name", group["name"]),
        "full_path": group["full_path"],
        "created_at": group["created_at"],
        "parent_id": group.get("parent_id"),
    }


def serialize_project(
    request: Request | None,
    ctx: ProviderContext,
    project: Record,
    viewer: Record | None,
) -> dict[str, Any]:
    full_path = project["path_with_namespace"]
    default_branch = project.get("default_branch", "main")
    ns_kind = project.get("namespace_kind", "group")
    if ns_kind == "group":
        grp = ctx.store["groups"].get(str(project["namespace_id"]))
        ns_name = grp["name"] if grp else project["namespace_path"]
        ns_path = grp["path"] if grp else project["namespace_path"]
        ns_full = grp["full_path"] if grp else project["namespace_path"]
        ns_parent = grp.get("parent_id") if grp else None
        ns_web = web_url(request, ctx, f"/groups/{ns_full}")
    else:
        owner = ctx.store["users"].get(str(project["namespace_id"]))
        ns_name = owner["name"] if owner else project["namespace_path"]
        ns_path = owner["username"] if owner else project["namespace_path"]
        ns_full = ns_path
        ns_parent = None
        ns_web = web_url(request, ctx, f"/{ns_full}")

    direct_level = int(project.get("members", {}).get(str(viewer["id"]), NO_ACCESS)) if viewer else NO_ACCESS
    group_level = NO_ACCESS
    if viewer and ns_kind == "group":
        grp = ctx.store["groups"].get(str(project["namespace_id"]))
        if grp is not None:
            group_level = effective_group_access(ctx, grp, viewer)

    return {
        "id": int(project["id"]),
        "description": project.get("description", ""),
        "name": project["name"],
        "name_with_namespace": f"{ns_name} / {project['name']}",
        "path": project["path"],
        "path_with_namespace": full_path,
        "created_at": project["created_at"],
        "updated_at": project["updated_at"],
        "default_branch": default_branch,
        "tag_list": list(project.get("topics", [])),
        "topics": list(project.get("topics", [])),
        "ssh_url_to_repo": f"git@gitlab.com:{full_path}.git",
        "http_url_to_repo": web_url(request, ctx, f"/{full_path}.git"),
        "web_url": web_url(request, ctx, f"/{full_path}"),
        "readme_url": web_url(request, ctx, f"/{full_path}/-/blob/{default_branch}/README.md"),
        "star_count": int(project.get("star_count", 0)),
        "forks_count": int(project.get("forks_count", 0)),
        "last_activity_at": project["updated_at"],
        "visibility": project.get("visibility", "private"),
        "archived": bool(project.get("archived", False)),
        "issues_enabled": bool(project.get("issues_enabled", True)),
        "merge_requests_enabled": bool(project.get("merge_requests_enabled", True)),
        "wiki_enabled": bool(project.get("wiki_enabled", True)),
        "namespace": {
            "id": int(project["namespace_id"]),
            "name": ns_name,
            "path": ns_path,
            "kind": ns_kind,
            "full_path": ns_full,
            "parent_id": ns_parent,
            "web_url": ns_web,
        },
        "permissions": {
            "project_access": (
                {"access_level": direct_level, "notification_level": 3} if direct_level > 0 else None
            ),
            "group_access": (
                {"access_level": group_level, "notification_level": 3} if group_level > 0 else None
            ),
        },
    }


def serialize_commit(
    request: Request | None, ctx: ProviderContext, project: Record, commit: Record
) -> dict[str, Any]:
    sha = commit["sha"]
    title = commit["message"].splitlines()[0] if commit["message"] else ""
    return {
        "id": sha,
        "short_id": sha[:8],
        "created_at": commit["created_at"],
        "parent_ids": list(commit.get("parent_ids", [])),
        "title": title,
        "message": commit["message"],
        "author_name": commit["author_name"],
        "author_email": commit["author_email"],
        "authored_date": commit["authored_date"],
        "committer_name": commit["committer_name"],
        "committer_email": commit["committer_email"],
        "committed_date": commit["committed_date"],
        "web_url": web_url(request, ctx, f"/{project['path_with_namespace']}/-/commit/{sha}"),
    }


def serialize_branch(
    request: Request | None,
    ctx: ProviderContext,
    project: Record,
    branch_name: str,
    sha: str,
    viewer: Record | None,
) -> dict[str, Any]:
    commit = get_commit(ctx, int(project["id"]), sha)
    is_default = branch_name == project.get("default_branch")
    is_protected = branch_name in set(project.get("protected_branches", [project.get("default_branch")]))
    access = effective_project_access(ctx, project, viewer)
    return {
        "name": branch_name,
        "commit": serialize_commit(request, ctx, project, commit) if commit else None,
        "merged": False,
        "protected": is_protected,
        "developers_can_push": not is_protected,
        "developers_can_merge": True,
        "can_push": access >= (MAINTAINER_ACCESS if is_protected else DEVELOPER_ACCESS),
        "default": is_default,
        "web_url": web_url(request, ctx, f"/{project['path_with_namespace']}/-/tree/{branch_name}"),
    }


def _resolve_users(
    request: Request | None, ctx: ProviderContext, user_ids: list[int]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for uid in user_ids:
        u = ctx.store["users"].get(str(uid))
        if u is not None:
            out.append(serialize_user_brief(request, ctx, u))
    return out


def count_notes(ctx: ProviderContext, project_id: int, noteable_type: str, noteable_iid: int) -> int:
    return sum(
        1
        for n in ctx.store["notes"]
        if n["project_id"] == project_id
        and n["noteable_type"] == noteable_type
        and n["noteable_iid"] == noteable_iid
    )


def serialize_issue(
    request: Request | None, ctx: ProviderContext, project: Record, issue: Record
) -> dict[str, Any]:
    author = ctx.store["users"].get(str(issue["author_id"]))
    closed_by = ctx.store["users"].get(str(issue["closed_by_id"])) if issue.get("closed_by_id") else None
    assignees = _resolve_users(request, ctx, issue.get("assignee_ids", []))
    iid = int(issue["iid"])
    full_path = project["path_with_namespace"]
    return {
        "id": int(issue["id"]),
        "iid": iid,
        "project_id": int(project["id"]),
        "title": issue["title"],
        "description": issue.get("description", ""),
        "state": issue["state"],
        "created_at": issue["created_at"],
        "updated_at": issue["updated_at"],
        "closed_at": issue.get("closed_at"),
        "closed_by": serialize_user_brief(request, ctx, closed_by) if closed_by else None,
        "labels": list(issue.get("labels", [])),
        "author": serialize_user_brief(request, ctx, author) if author else None,
        "assignees": assignees,
        "assignee": assignees[0] if assignees else None,
        "type": "ISSUE",
        "confidential": bool(issue.get("confidential", False)),
        "discussion_locked": None,
        "issue_type": "issue",
        "user_notes_count": count_notes(ctx, int(project["id"]), "Issue", iid),
        "due_date": issue.get("due_date"),
        "web_url": web_url(request, ctx, f"/{full_path}/-/issues/{iid}"),
        "references": {
            "short": f"#{iid}",
            "relative": f"#{iid}",
            "full": f"{full_path}#{iid}",
        },
    }


def serialize_merge_request(
    request: Request | None, ctx: ProviderContext, project: Record, mr: Record
) -> dict[str, Any]:
    author = ctx.store["users"].get(str(mr["author_id"]))
    merged_by = ctx.store["users"].get(str(mr["merged_by_id"])) if mr.get("merged_by_id") else None
    closed_by = ctx.store["users"].get(str(mr["closed_by_id"])) if mr.get("closed_by_id") else None
    assignees = _resolve_users(request, ctx, mr.get("assignee_ids", []))
    reviewers = _resolve_users(request, ctx, mr.get("reviewer_ids", []))
    iid = int(mr["iid"])
    full_path = project["path_with_namespace"]
    merged_user_wire = serialize_user_brief(request, ctx, merged_by) if merged_by else None
    draft = bool(mr.get("draft", False)) or mr["title"].startswith(("Draft:", "WIP:"))
    return {
        "id": int(mr["id"]),
        "iid": iid,
        "project_id": int(project["id"]),
        "title": mr["title"],
        "description": mr.get("description", ""),
        "state": mr["state"],
        "created_at": mr["created_at"],
        "updated_at": mr["updated_at"],
        "merged_by": merged_user_wire,
        "merge_user": merged_user_wire,
        "merged_at": mr.get("merged_at"),
        "closed_by": serialize_user_brief(request, ctx, closed_by) if closed_by else None,
        "closed_at": mr.get("closed_at"),
        "target_branch": mr["target_branch"],
        "source_branch": mr["source_branch"],
        "user_notes_count": count_notes(ctx, int(project["id"]), "MergeRequest", iid),
        "author": serialize_user_brief(request, ctx, author) if author else None,
        "assignees": assignees,
        "assignee": assignees[0] if assignees else None,
        "reviewers": reviewers,
        "source_project_id": int(project["id"]),
        "target_project_id": int(project["id"]),
        "labels": list(mr.get("labels", [])),
        "draft": draft,
        "work_in_progress": draft,
        "merge_when_pipeline_succeeds": False,
        "merge_status": "can_be_merged" if mr["state"] == "opened" else "cannot_be_merged",
        "detailed_merge_status": "mergeable" if mr["state"] == "opened" else "not_open",
        "sha": mr.get("sha"),
        "merge_commit_sha": mr.get("merge_commit_sha"),
        "squash_commit_sha": mr.get("squash_commit_sha"),
        "should_remove_source_branch": bool(mr.get("remove_source_branch", False)),
        "force_remove_source_branch": bool(mr.get("remove_source_branch", False)),
        "web_url": web_url(request, ctx, f"/{full_path}/-/merge_requests/{iid}"),
        "references": {
            "short": f"!{iid}",
            "relative": f"!{iid}",
            "full": f"{full_path}!{iid}",
        },
    }


def serialize_note(request: Request | None, ctx: ProviderContext, note: Record) -> dict[str, Any]:
    author = ctx.store["users"].get(str(note["author_id"]))
    return {
        "id": int(note["id"]),
        "type": note.get("type"),
        "body": note["body"],
        "author": serialize_user_brief(request, ctx, author) if author else None,
        "created_at": note["created_at"],
        "updated_at": note["updated_at"],
        "system": bool(note.get("system", False)),
        "noteable_id": int(note["noteable_id"]),
        "noteable_type": note["noteable_type"],
        "project_id": int(note["project_id"]),
        "noteable_iid": int(note["noteable_iid"]),
        "resolvable": bool(note.get("resolvable", False)),
        "confidential": bool(note.get("confidential", False)),
        "internal": bool(note.get("internal", False)),
    }


def serialize_discussions(
    request: Request | None,
    ctx: ProviderContext,
    notes: list[Record],
) -> list[dict[str, Any]]:
    grouped: dict[str, list[Record]] = {}
    order: list[str] = []
    for n in notes:
        did = n["discussion_id"]
        if did not in grouped:
            grouped[did] = []
            order.append(did)
        grouped[did].append(n)
    out: list[dict[str, Any]] = []
    for did in order:
        thread = grouped[did]
        individual = len(thread) == 1 and thread[0].get("type") is None
        out.append(
            {
                "id": did,
                "individual_note": individual,
                "notes": [serialize_note(request, ctx, item) for item in thread],
            }
        )
    return out


def serialize_wiki(wiki: Record, *, include_content: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "format": wiki.get("format", "markdown"),
        "slug": wiki["slug"],
        "title": wiki["title"],
        "encoding": "UTF-8",
    }
    if include_content:
        out["content"] = wiki.get("content", "")
    return out


def serialize_hook(hook: Record) -> dict[str, Any]:
    """Serialize a GitLab project webhook (never exposing the secret ``token``)."""
    return {
        "id": int(hook["id"]),
        "url": hook["url"],
        "project_id": int(hook["project_id"]),
        "created_at": hook["created_at"],
        "push_events": bool(hook.get("push_events", True)),
        "push_events_branch_filter": hook.get("push_events_branch_filter"),
        "issues_events": bool(hook.get("issues_events", False)),
        "confidential_issues_events": bool(hook.get("confidential_issues_events", False)),
        "merge_requests_events": bool(hook.get("merge_requests_events", False)),
        "tag_push_events": bool(hook.get("tag_push_events", False)),
        "note_events": bool(hook.get("note_events", False)),
        "confidential_note_events": bool(hook.get("confidential_note_events", False)),
        "job_events": bool(hook.get("job_events", False)),
        "pipeline_events": bool(hook.get("pipeline_events", False)),
        "wiki_page_events": bool(hook.get("wiki_page_events", False)),
        "enable_ssl_verification": bool(hook.get("enable_ssl_verification", True)),
        "alert_status": "executable",
    }


# -- Webhooks ------------------------------------------------------------------

EVENT_FLAG_MAP: dict[str, tuple[str, str]] = {
    "push": ("push_events", "Push Hook"),
    "issue": ("issues_events", "Issue Hook"),
    "merge_request": ("merge_requests_events", "Merge Request Hook"),
    "note": ("note_events", "Note Hook"),
    "wiki_page": ("wiki_page_events", "Wiki Page Hook"),
}


async def emit_event(
    ctx: ProviderContext,
    project: Record,
    event_kind: str,
    payload: dict[str, Any],
) -> None:
    """Deliver GitLab project webhooks with ``X-Gitlab-Event`` and ``X-Gitlab-Token`` headers."""
    flag_key, header_event = EVENT_FLAG_MAP.get(event_kind, ("push_events", "System Hook"))
    hooks = [
        h
        for h in ctx.store["hooks"]
        if int(h["project_id"]) == int(project["id"]) and bool(h.get(flag_key, False))
    ]
    if not hooks:
        return
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    instance = ctx_url_for_host(ctx, "gitlab.com", "/").rstrip("/")
    for hook in hooks:
        event_uuid = stable_hash(
            "gitlab-wh", hook["id"], event_kind, ctx.clock.timestamp(), ctx.ids.hex(8), length=32
        )
        headers: dict[str, str] = {
            "X-Gitlab-Event": header_event,
            "X-Gitlab-Event-UUID": event_uuid,
            "X-Gitlab-Instance": instance,
        }
        secret = hook.get("token")
        if secret:
            headers["X-Gitlab-Token"] = str(secret)
        await ctx.webhooks.deliver(
            hook["url"],
            body,
            headers=headers,
            event_type=header_event,
            metadata={"project_id": project["id"], "hook_id": hook["id"], "event": event_kind},
        )
