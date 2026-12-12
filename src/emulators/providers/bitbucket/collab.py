"""Pull requests, merges, issues, and comments routes for Bitbucket Cloud REST API 2.0."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request

from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.bitbucket import common as c

VALID_PR_STATES = {"OPEN", "MERGED", "DECLINED", "SUPERSEDED"}
VALID_ISSUE_STATES = {"new", "open", "resolved", "on hold", "invalid", "duplicate", "wontfix", "closed"}
VALID_ISSUE_KINDS = {"bug", "enhancement", "proposal", "task"}
VALID_ISSUE_PRIORITIES = {"trivial", "minor", "major", "critical", "blocker"}


def _extract_raw_content(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("raw") or "")
    if isinstance(value, str):
        return value
    return ""


def _resolve_user_ref(ctx: ProviderContext, raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        ident = raw.get("username") or raw.get("uuid") or raw.get("account_id") or raw.get("nickname")
    else:
        ident = str(raw)
    if not ident:
        return None
    user = c.find_user(ctx, str(ident))
    return user["username"] if user is not None else None


def _get_pr(ctx: ProviderContext, repo: Record, pr_id: int) -> Record:
    pr = ctx.store["pullrequests"].get(f"{repo['id']}:{pr_id}")
    if pr is None:
        raise c.bb_error(404, f"Pull request #{pr_id} not found.")
    return pr


def _get_issue(ctx: ProviderContext, repo: Record, issue_id: int) -> Record:
    issue = ctx.store["issues"].get(f"{repo['id']}:{issue_id}")
    if issue is None:
        raise c.bb_error(404, f"Issue #{issue_id} not found.")
    return issue


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Pull Requests ---------------------------------------------------------

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/pullrequests")
    async def list_pull_requests(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")

        raw_states = request.query_params.getlist("state")
        states: set[str] = set()
        for entry in raw_states:
            for part in entry.split(","):
                if part.strip():
                    states.add(part.strip().upper())
        if not states:
            states = {"OPEN"}

        prs = [
            pr
            for pr in ctx.store["pullrequests"]
            if pr["repo_id"] == repo["id"] and ("ALL" in states or pr["state"].upper() in states)
        ]
        prs.sort(key=lambda p: p["number"], reverse=True)
        serialized = [c.serialize_pr(request, ctx, repo, pr) for pr in prs]
        serialized = c.filter_q(
            serialized,
            request.query_params.get("q"),
            {"state": "state", "title": "title", "author.username": "author.username"},
        )
        return c.paginate(request, serialized, default_pagelen=10)

    @app.post("/2.0/repositories/{workspace}/{repo_slug}/pullrequests", status_code=201)
    async def create_pull_request(
        request: Request,
        workspace: str,
        repo_slug: str,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        author = c.authenticate(request, ctx, required=True)
        assert author is not None
        repo = c.get_repo(ctx, workspace, repo_slug, author, required_level="write")

        title = str(body.get("title") or "").strip()
        if not title:
            raise c.bb_error(400, "Pull request 'title' is required.")

        source_obj = body.get("source")
        src_branch = (
            source_obj.get("branch", {}).get("name")
            if isinstance(source_obj, dict) and isinstance(source_obj.get("branch"), dict)
            else None
        )
        if not src_branch or src_branch not in repo["branches"]:
            raise c.bb_error(400, f"Source branch '{src_branch}' does not exist.")

        dest_obj = body.get("destination")
        dest_branch = (
            dest_obj.get("branch", {}).get("name")
            if isinstance(dest_obj, dict) and isinstance(dest_obj.get("branch"), dict)
            else repo.get("mainbranch") or "main"
        )
        if not dest_branch or dest_branch not in repo["branches"]:
            raise c.bb_error(400, f"Destination branch '{dest_branch}' does not exist.")
        if src_branch == dest_branch:
            raise c.bb_error(400, "Source and destination branches must differ.")

        reviewers: list[str] = []
        if isinstance(body.get("reviewers"), list):
            for rev in body["reviewers"]:
                uname = _resolve_user_ref(ctx, rev)
                if uname and uname not in reviewers:
                    reviewers.append(uname)

        pr_num = c.next_seq(ctx, f"pr_seq:{repo['id']}")
        now = c.stamp(ctx)
        pr: Record = {
            "id": f"{repo['id']}:{pr_num}",
            "repo_id": repo["id"],
            "number": pr_num,
            "title": title,
            "description": str(body.get("description") or ""),
            "state": "OPEN",
            "author_username": author["username"],
            "source_branch": src_branch,
            "source_hash": repo["branches"][src_branch],
            "destination_branch": dest_branch,
            "destination_hash": repo["branches"][dest_branch],
            "merge_commit": None,
            "close_source_branch": bool(body.get("close_source_branch", False)),
            "closed_by": None,
            "reason": "",
            "reviewers": reviewers,
            "created_on": now,
            "updated_on": now,
        }
        ctx.store["pullrequests"].put(pr)
        repo["updated_on"] = now

        wire = c.serialize_pr(request, ctx, repo, pr)
        await c.emit_event(ctx, repo, "pullrequest:created", {"pullrequest": wire}, actor=author)
        return wire

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}")
    async def get_pull_request(
        request: Request, workspace: str, repo_slug: str, pr_id: int
    ) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        pr = _get_pr(ctx, repo, pr_id)
        return c.serialize_pr(request, ctx, repo, pr)

    @app.put("/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}")
    async def update_pull_request(
        request: Request,
        workspace: str,
        repo_slug: str,
        pr_id: int,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        actor = c.authenticate(request, ctx, required=True)
        assert actor is not None
        repo = c.get_repo(ctx, workspace, repo_slug, actor, required_level="write")
        pr = _get_pr(ctx, repo, pr_id)

        if "title" in body and body["title"] is not None:
            new_title = str(body["title"]).strip()
            if not new_title:
                raise c.bb_error(400, "Pull request 'title' cannot be empty.")
            pr["title"] = new_title
        if "description" in body and body["description"] is not None:
            pr["description"] = str(body["description"])
        if "close_source_branch" in body and body["close_source_branch"] is not None:
            pr["close_source_branch"] = bool(body["close_source_branch"])
        if "destination" in body and isinstance(body["destination"], dict):
            dest_name = (
                body["destination"].get("branch", {}).get("name")
                if isinstance(body["destination"].get("branch"), dict)
                else None
            )
            if dest_name:
                if dest_name not in repo["branches"]:
                    raise c.bb_error(400, f"Destination branch '{dest_name}' does not exist.")
                pr["destination_branch"] = dest_name
                pr["destination_hash"] = repo["branches"][dest_name]
        if "reviewers" in body and isinstance(body["reviewers"], list):
            reviewers: list[str] = []
            for rev in body["reviewers"]:
                uname = _resolve_user_ref(ctx, rev)
                if uname and uname not in reviewers:
                    reviewers.append(uname)
            pr["reviewers"] = reviewers
        if "state" in body and body["state"] is not None:
            new_state = str(body["state"]).upper()
            if new_state not in VALID_PR_STATES:
                raise c.bb_error(400, f"Invalid pull request state '{body['state']}'.")
            pr["state"] = new_state
            if new_state in ("DECLINED", "SUPERSEDED"):
                pr["closed_by"] = actor["username"]
                if "reason" in body:
                    pr["reason"] = str(body.get("reason") or "")

        now = c.stamp(ctx)
        pr["updated_on"] = now
        repo["updated_on"] = now

        wire = c.serialize_pr(request, ctx, repo, pr)
        event_key = "pullrequest:rejected" if pr["state"] == "DECLINED" else "pullrequest:updated"
        await c.emit_event(ctx, repo, event_key, {"pullrequest": wire}, actor=actor)
        return wire

    @app.post("/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}/merge")
    async def merge_pull_request(
        request: Request,
        workspace: str,
        repo_slug: str,
        pr_id: int,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        actor = c.authenticate(request, ctx, required=True)
        assert actor is not None
        repo = c.get_repo(ctx, workspace, repo_slug, actor, required_level="write")
        pr = _get_pr(ctx, repo, pr_id)

        if pr["state"] != "OPEN":
            raise c.bb_error(400, f"Pull request #{pr_id} is '{pr['state']}' and cannot be merged.")

        dest_branch = pr["destination_branch"]
        src_branch = pr["source_branch"]
        dest_sha = repo["branches"].get(dest_branch, pr["destination_hash"])
        src_sha = repo["branches"].get(src_branch, pr["source_hash"])
        dest_commit = c.get_commit(ctx, repo["id"], dest_sha)
        src_commit = c.get_commit(ctx, repo["id"], src_sha)

        merged_tree = dict(dest_commit["tree"]) if dest_commit else {}
        if src_commit:
            merged_tree.update(src_commit["tree"])

        strategy = str(body.get("merge_strategy") or "merge_commit").lower()
        if strategy not in ("merge_commit", "squash", "fast_forward"):
            raise c.bb_error(400, f"Invalid merge_strategy '{strategy}'.")

        message = str(
            body.get("message") or f"Merged in {src_branch} (pull request #{pr_id})\n\n{pr['title']}"
        )
        parents = [dest_sha, src_sha] if strategy == "merge_commit" else [dest_sha]
        now = c.stamp(ctx)
        merge_commit = c.create_commit(
            ctx,
            repo,
            tree=merged_tree,
            parents=parents,
            author=actor,
            message=message,
            timestamp=now,
        )
        repo["branches"][dest_branch] = merge_commit["hash"]
        repo["updated_on"] = now

        close_src = bool(body.get("close_source_branch", pr.get("close_source_branch", False)))
        pr["close_source_branch"] = close_src
        if close_src and src_branch != repo.get("mainbranch") and src_branch in repo["branches"]:
            del repo["branches"][src_branch]

        pr["state"] = "MERGED"
        pr["merge_commit"] = merge_commit["hash"]
        pr["closed_by"] = actor["username"]
        pr["destination_hash"] = merge_commit["hash"]
        pr["updated_on"] = now

        wire = c.serialize_pr(request, ctx, repo, pr)
        await c.emit_event(ctx, repo, "pullrequest:fulfilled", {"pullrequest": wire}, actor=actor)
        await c.emit_event(
            ctx,
            repo,
            "repo:push",
            {
                "push": {
                    "changes": [
                        {
                            "old": {
                                "type": "branch",
                                "name": dest_branch,
                                "target": c.serialize_commit_stub(None, ctx, repo, dest_sha),
                            },
                            "new": {
                                "type": "branch",
                                "name": dest_branch,
                                "target": c.serialize_commit(None, ctx, repo, merge_commit),
                            },
                        }
                    ]
                }
            },
            actor=actor,
        )
        return wire

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}/comments")
    async def list_pr_comments(
        request: Request, workspace: str, repo_slug: str, pr_id: int
    ) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        _get_pr(ctx, repo, pr_id)
        comments = [
            cm for cm in ctx.store["pr_comments"] if cm["repo_id"] == repo["id"] and cm["pr_number"] == pr_id
        ]
        comments.sort(key=lambda cm: cm["number"])
        serialized = [c.serialize_pr_comment(request, ctx, repo, cm) for cm in comments]
        return c.paginate(request, serialized, default_pagelen=10)

    @app.post("/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}/comments", status_code=201)
    async def create_pr_comment(
        request: Request,
        workspace: str,
        repo_slug: str,
        pr_id: int,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        author = c.authenticate(request, ctx, required=True)
        assert author is not None
        repo = c.get_repo(ctx, workspace, repo_slug, author, required_level="write")
        pr = _get_pr(ctx, repo, pr_id)

        raw = _extract_raw_content(body.get("content")).strip()
        if not raw:
            raise c.bb_error(400, "Comment 'content.raw' is required.")

        cid = c.next_seq(ctx, f"pr_comment_seq:{repo['id']}")
        now = c.stamp(ctx)
        parent_id = body.get("parent", {}).get("id") if isinstance(body.get("parent"), dict) else None
        inline = body.get("inline") if isinstance(body.get("inline"), dict) else None

        cm: Record = {
            "id": f"{repo['id']}:{pr_id}:{cid}",
            "repo_id": repo["id"],
            "pr_number": pr_id,
            "number": cid,
            "author_username": author["username"],
            "content_raw": raw,
            "inline": inline,
            "parent_id": parent_id,
            "created_on": now,
            "updated_on": now,
        }
        ctx.store["pr_comments"].put(cm)
        pr["updated_on"] = now

        wire = c.serialize_pr_comment(request, ctx, repo, cm)
        await c.emit_event(
            ctx,
            repo,
            "pullrequest:comment_created",
            {"pullrequest": c.serialize_pr(None, ctx, repo, pr), "comment": wire},
            actor=author,
        )
        return wire

    # -- Issues ----------------------------------------------------------------

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/issues")
    async def list_issues(request: Request, workspace: str, repo_slug: str) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")

        issues = [iss for iss in ctx.store["issues"] if iss["repo_id"] == repo["id"]]
        state_filter = (request.query_params.get("state") or "").strip().lower()
        kind_filter = (request.query_params.get("kind") or "").strip().lower()
        priority_filter = (request.query_params.get("priority") or "").strip().lower()

        if state_filter:
            issues = [i for i in issues if i["state"].lower() == state_filter]
        if kind_filter:
            issues = [i for i in issues if i["kind"].lower() == kind_filter]
        if priority_filter:
            issues = [i for i in issues if i["priority"].lower() == priority_filter]

        issues.sort(key=lambda i: i["number"], reverse=True)
        serialized = [c.serialize_issue(request, ctx, repo, i) for i in issues]
        serialized = c.filter_q(
            serialized,
            request.query_params.get("q"),
            {
                "state": "state",
                "kind": "kind",
                "priority": "priority",
                "title": "title",
                "assignee.username": "assignee.username",
                "reporter.username": "reporter.username",
            },
        )
        return c.paginate(request, serialized, default_pagelen=10)

    @app.post("/2.0/repositories/{workspace}/{repo_slug}/issues", status_code=201)
    async def create_issue(
        request: Request,
        workspace: str,
        repo_slug: str,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        reporter = c.authenticate(request, ctx, required=True)
        assert reporter is not None
        repo = c.get_repo(ctx, workspace, repo_slug, reporter, required_level="write")

        title = str(body.get("title") or "").strip()
        if not title:
            raise c.bb_error(400, "Issue 'title' is required.")

        state = str(body.get("state") or "new").strip().lower()
        if state not in VALID_ISSUE_STATES:
            raise c.bb_error(400, f"Invalid issue state '{state}'.")
        kind = str(body.get("kind") or "bug").strip().lower()
        if kind not in VALID_ISSUE_KINDS:
            raise c.bb_error(400, f"Invalid issue kind '{kind}'.")
        priority = str(body.get("priority") or "major").strip().lower()
        if priority not in VALID_ISSUE_PRIORITIES:
            raise c.bb_error(400, f"Invalid issue priority '{priority}'.")

        assignee_username = _resolve_user_ref(ctx, body.get("assignee"))
        issue_num = c.next_seq(ctx, f"issue_seq:{repo['id']}")
        now = c.stamp(ctx)
        issue: Record = {
            "id": f"{repo['id']}:{issue_num}",
            "repo_id": repo["id"],
            "number": issue_num,
            "title": title,
            "content_raw": _extract_raw_content(body.get("content")),
            "state": state,
            "kind": kind,
            "priority": priority,
            "reporter_username": reporter["username"],
            "assignee_username": assignee_username,
            "votes": 0,
            "watches": 1,
            "created_on": now,
            "updated_on": now,
        }
        ctx.store["issues"].put(issue)
        repo["updated_on"] = now

        wire = c.serialize_issue(request, ctx, repo, issue)
        await c.emit_event(ctx, repo, "issue:created", {"issue": wire}, actor=reporter)
        return wire

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/issues/{issue_id}")
    async def get_issue(request: Request, workspace: str, repo_slug: str, issue_id: int) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        issue = _get_issue(ctx, repo, issue_id)
        return c.serialize_issue(request, ctx, repo, issue)

    @app.put("/2.0/repositories/{workspace}/{repo_slug}/issues/{issue_id}")
    async def update_issue(
        request: Request,
        workspace: str,
        repo_slug: str,
        issue_id: int,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        actor = c.authenticate(request, ctx, required=True)
        assert actor is not None
        repo = c.get_repo(ctx, workspace, repo_slug, actor, required_level="write")
        issue = _get_issue(ctx, repo, issue_id)

        if "title" in body and body["title"] is not None:
            new_title = str(body["title"]).strip()
            if not new_title:
                raise c.bb_error(400, "Issue 'title' cannot be empty.")
            issue["title"] = new_title
        if "content" in body and body["content"] is not None:
            issue["content_raw"] = _extract_raw_content(body["content"])
        if "state" in body and body["state"] is not None:
            state = str(body["state"]).strip().lower()
            if state not in VALID_ISSUE_STATES:
                raise c.bb_error(400, f"Invalid issue state '{state}'.")
            issue["state"] = state
        if "kind" in body and body["kind"] is not None:
            kind = str(body["kind"]).strip().lower()
            if kind not in VALID_ISSUE_KINDS:
                raise c.bb_error(400, f"Invalid issue kind '{kind}'.")
            issue["kind"] = kind
        if "priority" in body and body["priority"] is not None:
            priority = str(body["priority"]).strip().lower()
            if priority not in VALID_ISSUE_PRIORITIES:
                raise c.bb_error(400, f"Invalid issue priority '{priority}'.")
            issue["priority"] = priority
        if "assignee" in body:
            issue["assignee_username"] = _resolve_user_ref(ctx, body["assignee"])

        now = c.stamp(ctx)
        issue["updated_on"] = now
        repo["updated_on"] = now

        wire = c.serialize_issue(request, ctx, repo, issue)
        await c.emit_event(ctx, repo, "issue:updated", {"issue": wire}, actor=actor)
        return wire

    @app.get("/2.0/repositories/{workspace}/{repo_slug}/issues/{issue_id}/comments")
    async def list_issue_comments(
        request: Request, workspace: str, repo_slug: str, issue_id: int
    ) -> dict[str, Any]:
        viewer = c.authenticate(request, ctx, required=False)
        repo = c.get_repo(ctx, workspace, repo_slug, viewer, required_level="read")
        _get_issue(ctx, repo, issue_id)
        comments = [
            cm
            for cm in ctx.store["issue_comments"]
            if cm["repo_id"] == repo["id"] and cm["issue_number"] == issue_id
        ]
        comments.sort(key=lambda cm: cm["number"])
        serialized = [c.serialize_issue_comment(request, ctx, repo, cm) for cm in comments]
        return c.paginate(request, serialized, default_pagelen=10)

    @app.post("/2.0/repositories/{workspace}/{repo_slug}/issues/{issue_id}/comments", status_code=201)
    async def create_issue_comment(
        request: Request,
        workspace: str,
        repo_slug: str,
        issue_id: int,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        author = c.authenticate(request, ctx, required=True)
        assert author is not None
        repo = c.get_repo(ctx, workspace, repo_slug, author, required_level="write")
        issue = _get_issue(ctx, repo, issue_id)

        raw = _extract_raw_content(body.get("content")).strip()
        if not raw:
            raise c.bb_error(400, "Comment 'content.raw' is required.")

        cid = c.next_seq(ctx, f"issue_comment_seq:{repo['id']}")
        now = c.stamp(ctx)
        cm: Record = {
            "id": f"{repo['id']}:{issue_id}:{cid}",
            "repo_id": repo["id"],
            "issue_number": issue_id,
            "number": cid,
            "author_username": author["username"],
            "content_raw": raw,
            "created_on": now,
            "updated_on": now,
        }
        ctx.store["issue_comments"].put(cm)
        issue["updated_on"] = now

        wire = c.serialize_issue_comment(request, ctx, repo, cm)
        await c.emit_event(
            ctx,
            repo,
            "issue:comment_created",
            {"issue": c.serialize_issue(None, ctx, repo, issue), "comment": wire},
            actor=author,
        )
        return wire
