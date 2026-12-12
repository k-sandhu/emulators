"""Issues, comments, labels, milestones, pull requests, reviews, and merges."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import parse_instant
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.github import common as c
from emulators.providers.github.repos import _push_payload


def _ensure_labels(ctx: ProviderContext, repo: Record, names: list[str]) -> list[str]:
    existing = {
        lbl["name"].lower(): lbl["name"] for lbl in ctx.store["labels"] if lbl["repo_id"] == repo["id"]
    }
    resolved: list[str] = []
    for raw in names:
        name = str(raw).strip()
        if not name:
            continue
        key = name.lower()
        if key not in existing:
            lid = c.next_seq(ctx, "next_label_id")
            ctx.store["labels"].put(
                {
                    "id": f"{repo['id']}:{key}",
                    "repo_id": repo["id"],
                    "gh_id": lid,
                    "node_id": c.node_id("05:Label", lid),
                    "name": name,
                    "color": "ededed",
                    "description": "",
                    "default": False,
                }
            )
            existing[key] = name
        canonical = existing[key]
        if canonical not in resolved:
            resolved.append(canonical)
    return resolved


def _resolve_assignees(ctx: ProviderContext, body: dict[str, Any]) -> list[str]:
    raw_list: list[str] = []
    if "assignees" in body and isinstance(body["assignees"], list):
        raw_list.extend(str(a) for a in body["assignees"] if a)
    elif body.get("assignee"):
        raw_list.append(str(body["assignee"]))
    resolved: list[str] = []
    for ident in raw_list:
        user = c.find_user(ctx, ident)
        if user is not None and user["login"] not in resolved:
            resolved.append(user["login"])
    return resolved


def _find_issue_or_pr(ctx: ProviderContext, repo: Record, number: int) -> tuple[Record, bool]:
    key = f"{repo['id']}:{number}"
    issue = ctx.store["issues"].get(key)
    if issue is not None:
        return issue, False
    pr = ctx.store["pulls"].get(key)
    if pr is not None:
        return pr, True
    raise c.gh_error(404, "Not Found")


def register(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Labels ----------------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/labels")
    async def list_labels(
        request: Request, response: Response, owner: str, repo: str
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        labels = [lbl for lbl in ctx.store["labels"] if lbl["repo_id"] == rec["id"]]
        labels.sort(key=lambda lbl: lbl["name"].lower())
        page_items = c.paginate(request, response, labels)
        return [c.serialize_label(request, ctx, rec, lbl) for lbl in page_items]

    @app.post("/repos/{owner}/{repo}/labels", status_code=201)
    async def create_label(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        raw_name = body.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise c.gh_error(
                422, "Validation Failed", errors=[{"resource": "Label", "field": "name", "code": "missing"}]
            )
        name = raw_name.strip()
        key = f"{rec['id']}:{name.lower()}"
        if ctx.store["labels"].get(key) is not None:
            raise c.gh_error(
                422,
                "Validation Failed",
                errors=[{"resource": "Label", "field": "name", "code": "already_exists"}],
            )
        color = str(body.get("color") or "ededed").lstrip("#").lower()
        if len(color) != 6 or any(ch not in "0123456789abcdef" for ch in color):
            raise c.gh_error(
                422,
                "Validation Failed",
                errors=[{"resource": "Label", "field": "color", "code": "invalid"}],
            )
        lid = c.next_seq(ctx, "next_label_id")
        label: Record = {
            "id": key,
            "repo_id": rec["id"],
            "gh_id": lid,
            "node_id": c.node_id("05:Label", lid),
            "name": name,
            "color": color,
            "description": str(body.get("description") or ""),
            "default": False,
        }
        ctx.store["labels"].put(label)
        return c.serialize_label(request, ctx, rec, label)

    # -- Milestones ------------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/milestones")
    async def list_milestones(
        request: Request, response: Response, owner: str, repo: str
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        state = request.query_params.get("state", "open").lower()
        items = [ms for ms in ctx.store["milestones"] if ms["repo_id"] == rec["id"]]
        if state in ("open", "closed"):
            items = [ms for ms in items if ms["state"] == state]
        items.sort(key=lambda ms: ms["number"])
        page_items = c.paginate(request, response, items)
        return [c.serialize_milestone(request, ctx, rec, ms) for ms in page_items]

    @app.post("/repos/{owner}/{repo}/milestones", status_code=201)
    async def create_milestone(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        title = body.get("title")
        if not isinstance(title, str) or not title.strip():
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "title", "code": "missing"}])
        rec["next_milestone_number"] += 1
        num = rec["next_milestone_number"]
        ms_id = c.next_seq(ctx, "next_milestone_id")
        now = c.stamp(ctx)
        ms: Record = {
            "id": f"{rec['id']}:{num}",
            "repo_id": rec["id"],
            "gh_id": ms_id,
            "node_id": c.node_id("09:Milestone", ms_id),
            "number": num,
            "title": title.strip(),
            "state": str(body.get("state") or "open"),
            "description": str(body.get("description") or ""),
            "creator_login": user["login"],
            "created_at": now,
            "updated_at": now,
            "closed_at": now if body.get("state") == "closed" else None,
            "due_on": body.get("due_on"),
        }
        ctx.store["milestones"].put(ms)
        return c.serialize_milestone(request, ctx, rec, ms)

    # -- Issues ----------------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/issues")
    async def list_issues(
        request: Request, response: Response, owner: str, repo: str
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        query = request.query_params

        state = query.get("state", "open").lower()
        labels_raw = query.get("labels", "")
        wanted_labels = [lbl.strip().lower() for lbl in labels_raw.split(",") if lbl.strip()]
        assignee_filter = query.get("assignee")
        creator_filter = query.get("creator")
        milestone_filter = query.get("milestone")
        since_filter = query.get("since")
        sort = query.get("sort", "created").lower()
        direction = query.get("direction", "desc").lower()

        combined: list[tuple[Record, bool]] = [
            (i, False) for i in ctx.store["issues"] if i["repo_id"] == rec["id"]
        ] + [(p, True) for p in ctx.store["pulls"] if p["repo_id"] == rec["id"]]

        filtered: list[tuple[Record, bool]] = []
        since_dt = parse_instant(since_filter) if since_filter else None
        for item, is_pr in combined:
            if state in ("open", "closed") and item["state"] != state:
                continue
            if wanted_labels:
                item_labels = {lbl.lower() for lbl in item.get("labels", [])}
                if not all(wl in item_labels for wl in wanted_labels):
                    continue
            if assignee_filter is not None:
                assignees = [a.lower() for a in item.get("assignee_logins", [])]
                if assignee_filter == "none":
                    if assignees:
                        continue
                elif assignee_filter == "*":
                    if not assignees:
                        continue
                elif assignee_filter.lower() not in assignees:
                    continue
            if creator_filter and item["user_login"].lower() != creator_filter.lower():
                continue
            if milestone_filter is not None:
                ms_num = item.get("milestone_number")
                if milestone_filter == "none":
                    if ms_num is not None:
                        continue
                elif milestone_filter == "*":
                    if ms_num is None:
                        continue
                elif str(ms_num) != milestone_filter:
                    continue
            if since_dt is not None and parse_instant(item["updated_at"]) < since_dt:
                continue
            filtered.append((item, is_pr))

        def sort_key(pair: tuple[Record, bool]) -> Any:
            item = pair[0]
            if sort == "updated":
                return (item["updated_at"], item["number"])
            if sort == "comments":
                cnt = sum(
                    1
                    for cm in ctx.store["comments"]
                    if cm["repo_id"] == rec["id"] and cm["issue_number"] == item["number"]
                )
                return (cnt, item["number"])
            return (item["created_at"], item["number"])

        filtered.sort(key=sort_key, reverse=(direction != "asc"))
        page_items = c.paginate(request, response, filtered)
        return [c.serialize_issue(request, ctx, rec, item, is_pr=is_pr) for item, is_pr in page_items]

    @app.post("/repos/{owner}/{repo}/issues", status_code=201)
    async def create_issue(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        title = body.get("title")
        if not isinstance(title, str) or not title.strip():
            raise c.gh_error(
                422,
                "Validation Failed",
                errors=[{"resource": "Issue", "field": "title", "code": "missing_field"}],
            )
        rec["next_number"] += 1
        num = rec["next_number"]
        gh_id = c.next_seq(ctx, "next_issue_id")
        now = c.stamp(ctx)
        labels = _ensure_labels(ctx, rec, body.get("labels") or [])
        assignees = _resolve_assignees(ctx, body)
        milestone_num = body.get("milestone")
        if milestone_num is not None and ctx.store["milestones"].get(f"{rec['id']}:{milestone_num}") is None:
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "milestone", "code": "invalid"}])

        issue: Record = {
            "id": f"{rec['id']}:{num}",
            "repo_id": rec["id"],
            "gh_id": gh_id,
            "node_id": c.node_id("05:Issue", gh_id),
            "number": num,
            "title": title.strip(),
            "body": body.get("body"),
            "state": "open",
            "state_reason": None,
            "user_login": user["login"],
            "assignee_logins": assignees,
            "labels": labels,
            "milestone_number": milestone_num,
            "created_at": now,
            "updated_at": now,
            "closed_at": None,
        }
        ctx.store["issues"].put(issue)
        rec["updated_at"] = now
        wire = c.serialize_issue(request, ctx, rec, issue)
        await c.emit_event(
            ctx,
            rec,
            "issues",
            {"action": "opened", "issue": wire},
            request=request,
            sender=user,
        )
        return wire

    @app.get("/repos/{owner}/{repo}/issues/{issue_number}")
    async def get_issue(request: Request, owner: str, repo: str, issue_number: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        item, is_pr = _find_issue_or_pr(ctx, rec, issue_number)
        return c.serialize_issue(request, ctx, rec, item, is_pr=is_pr)

    @app.patch("/repos/{owner}/{repo}/issues/{issue_number}")
    async def patch_issue(
        request: Request,
        owner: str,
        repo: str,
        issue_number: int,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        item, is_pr = _find_issue_or_pr(ctx, rec, issue_number)
        prev_state = item["state"]
        now = c.stamp(ctx)

        if "title" in body and isinstance(body["title"], str):
            item["title"] = body["title"].strip()
        if "body" in body:
            item["body"] = body["body"]
        if "state" in body:
            new_state = str(body["state"]).lower()
            if new_state not in ("open", "closed"):
                raise c.gh_error(422, "Validation Failed", errors=[{"field": "state", "code": "invalid"}])
            if is_pr and item.get("merged") and new_state == "open":
                raise c.gh_error(422, "Cannot reopen a merged pull request")
            item["state"] = new_state
            if new_state == "closed":
                item["closed_at"] = now
                item["state_reason"] = body.get("state_reason") or "completed"
            else:
                item["closed_at"] = None
                item["state_reason"] = "reopened"
        if "labels" in body and isinstance(body["labels"], list):
            item["labels"] = _ensure_labels(ctx, rec, body["labels"])
        if "assignees" in body or "assignee" in body:
            item["assignee_logins"] = _resolve_assignees(ctx, body)
        if "milestone" in body:
            ms_val = body["milestone"]
            if ms_val is not None and ctx.store["milestones"].get(f"{rec['id']}:{ms_val}") is None:
                raise c.gh_error(422, "Validation Failed", errors=[{"field": "milestone", "code": "invalid"}])
            item["milestone_number"] = ms_val

        item["updated_at"] = now
        wire = c.serialize_issue(request, ctx, rec, item, is_pr=is_pr)
        action = "edited"
        if item["state"] != prev_state:
            action = "closed" if item["state"] == "closed" else "reopened"
        await c.emit_event(
            ctx,
            rec,
            "issues",
            {"action": action, "issue": wire},
            request=request,
            sender=user,
        )
        return wire

    # -- Issue Comments --------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/issues/{issue_number}/comments")
    async def list_issue_comments(
        request: Request, response: Response, owner: str, repo: str, issue_number: int
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        _find_issue_or_pr(ctx, rec, issue_number)
        comments = [
            cm
            for cm in ctx.store["comments"]
            if cm["repo_id"] == rec["id"] and cm["issue_number"] == issue_number
        ]
        comments.sort(key=lambda cm: cm["gh_id"])
        page_items = c.paginate(request, response, comments)
        return [c.serialize_comment(request, ctx, rec, cm) for cm in page_items]

    @app.post("/repos/{owner}/{repo}/issues/{issue_number}/comments", status_code=201)
    async def create_issue_comment(
        request: Request,
        owner: str,
        repo: str,
        issue_number: int,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        item, is_pr = _find_issue_or_pr(ctx, rec, issue_number)
        text = body.get("body")
        if not isinstance(text, str) or not text.strip():
            raise c.gh_error(
                422,
                "Validation Failed",
                errors=[{"resource": "IssueComment", "field": "body", "code": "missing_field"}],
            )
        now = c.stamp(ctx)
        cid = c.next_seq(ctx, "next_comment_id")
        comment: Record = {
            "id": str(cid),
            "gh_id": cid,
            "node_id": c.node_id("012:IssueComment", cid),
            "repo_id": rec["id"],
            "issue_number": issue_number,
            "user_login": user["login"],
            "body": text,
            "created_at": now,
            "updated_at": now,
        }
        ctx.store["comments"].put(comment)
        item["updated_at"] = now
        wire = c.serialize_comment(request, ctx, rec, comment)
        await c.emit_event(
            ctx,
            rec,
            "issue_comment",
            {
                "action": "created",
                "issue": c.serialize_issue(request, ctx, rec, item, is_pr=is_pr),
                "comment": wire,
            },
            request=request,
            sender=user,
        )
        return wire

    # -- Pull Requests ---------------------------------------------------------

    @app.get("/repos/{owner}/{repo}/pulls")
    async def list_pulls(request: Request, response: Response, owner: str, repo: str) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        query = request.query_params
        state = query.get("state", "open").lower()
        head_filter = query.get("head")
        base_filter = query.get("base")
        sort = query.get("sort", "created").lower()
        direction = query.get("direction", "desc").lower()

        pulls = [p for p in ctx.store["pulls"] if p["repo_id"] == rec["id"]]
        if state in ("open", "closed"):
            pulls = [p for p in pulls if p["state"] == state]
        if head_filter:
            branch = head_filter.split(":", 1)[-1]
            pulls = [p for p in pulls if p["head_ref"] == branch]
        if base_filter:
            pulls = [p for p in pulls if p["base_ref"] == base_filter]

        if sort == "updated":
            pulls.sort(key=lambda p: (p["updated_at"], p["number"]), reverse=(direction != "asc"))
        else:
            pulls.sort(key=lambda p: (p["created_at"], p["number"]), reverse=(direction != "asc"))

        page_items = c.paginate(request, response, pulls)
        return [c.serialize_pull(request, ctx, rec, p, user) for p in page_items]

    @app.post("/repos/{owner}/{repo}/pulls", status_code=201)
    async def create_pull(
        request: Request, owner: str, repo: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)

        title = body.get("title")
        head_raw = body.get("head")
        base_ref = body.get("base")
        if not isinstance(title, str) or not title.strip():
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "title", "code": "missing_field"}])
        if not isinstance(head_raw, str) or not head_raw.strip():
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "head", "code": "missing_field"}])
        if not isinstance(base_ref, str) or not base_ref.strip():
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "base", "code": "missing_field"}])

        head_ref = head_raw.split(":", 1)[-1].strip()
        base_ref = base_ref.strip()
        if head_ref not in rec["branches"]:
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "head", "code": "invalid"}])
        if base_ref not in rec["branches"]:
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "base", "code": "invalid"}])
        if head_ref == base_ref:
            raise c.gh_error(
                422, "Validation Failed", errors=[{"message": "head and base cannot be the same"}]
            )

        for existing in ctx.store["pulls"]:
            if (
                existing["repo_id"] == rec["id"]
                and existing["state"] == "open"
                and existing["head_ref"] == head_ref
                and existing["base_ref"] == base_ref
            ):
                raise c.gh_error(
                    422,
                    "Validation Failed",
                    errors=[
                        {"message": f"A pull request already exists for {rec['owner_login']}:{head_ref}."}
                    ],
                )

        head_sha = rec["branches"][head_ref]
        base_sha = rec["branches"][base_ref]
        merge_base_sha = c.find_merge_base(ctx, rec["id"], base_sha, head_sha) or base_sha

        rec["next_number"] += 1
        num = rec["next_number"]
        pr_gh_id = c.next_seq(ctx, "next_pr_id")
        now = c.stamp(ctx)
        pr: Record = {
            "id": f"{rec['id']}:{num}",
            "repo_id": rec["id"],
            "gh_id": pr_gh_id,
            "node_id": c.node_id("011:PullRequest", pr_gh_id),
            "number": num,
            "title": title.strip(),
            "body": body.get("body"),
            "state": "open",
            "draft": bool(body.get("draft", False)),
            "user_login": user["login"],
            "assignee_logins": [],
            "labels": [],
            "head_ref": head_ref,
            "head_sha": head_sha,
            "base_ref": base_ref,
            "base_sha": base_sha,
            "merge_base_sha": merge_base_sha,
            "merged": False,
            "merged_at": None,
            "merged_by_login": None,
            "merge_commit_sha": None,
            "frozen_files": None,
            "created_at": now,
            "updated_at": now,
            "closed_at": None,
        }
        ctx.store["pulls"].put(pr)
        wire = c.serialize_pull(request, ctx, rec, pr, user)
        await c.emit_event(
            ctx,
            rec,
            "pull_request",
            {"action": "opened", "number": num, "pull_request": wire},
            request=request,
            sender=user,
        )
        return wire

    @app.get("/repos/{owner}/{repo}/pulls/{pull_number}")
    async def get_pull(request: Request, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        pr = ctx.store["pulls"].get(f"{rec['id']}:{pull_number}")
        if pr is None:
            raise c.gh_error(404, "Not Found")
        return c.serialize_pull(request, ctx, rec, pr, user)

    @app.patch("/repos/{owner}/{repo}/pulls/{pull_number}")
    async def patch_pull(
        request: Request,
        owner: str,
        repo: str,
        pull_number: int,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        pr = ctx.store["pulls"].get(f"{rec['id']}:{pull_number}")
        if pr is None:
            raise c.gh_error(404, "Not Found")
        prev_state = pr["state"]
        now = c.stamp(ctx)

        if "title" in body and isinstance(body["title"], str):
            pr["title"] = body["title"].strip()
        if "body" in body:
            pr["body"] = body["body"]
        if "draft" in body:
            pr["draft"] = bool(body["draft"])
        if "base" in body and isinstance(body["base"], str):
            new_base = body["base"].strip()
            if new_base not in rec["branches"]:
                raise c.gh_error(422, "Validation Failed", errors=[{"field": "base", "code": "invalid"}])
            pr["base_ref"] = new_base
            pr["base_sha"] = rec["branches"][new_base]
        if "state" in body:
            new_state = str(body["state"]).lower()
            if new_state not in ("open", "closed"):
                raise c.gh_error(422, "Validation Failed", errors=[{"field": "state", "code": "invalid"}])
            if pr.get("merged") and new_state == "open":
                raise c.gh_error(
                    422, "Validation Failed", errors=[{"message": "Pull request is already merged"}]
                )
            pr["state"] = new_state
            pr["closed_at"] = now if new_state == "closed" else None

        pr["updated_at"] = now
        wire = c.serialize_pull(request, ctx, rec, pr, user)
        action = "edited"
        if pr["state"] != prev_state:
            action = "closed" if pr["state"] == "closed" else "reopened"
        await c.emit_event(
            ctx,
            rec,
            "pull_request",
            {"action": action, "number": pull_number, "pull_request": wire},
            request=request,
            sender=user,
        )
        return wire

    @app.get("/repos/{owner}/{repo}/pulls/{pull_number}/files")
    async def list_pull_files(
        request: Request, response: Response, owner: str, repo: str, pull_number: int
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        pr = ctx.store["pulls"].get(f"{rec['id']}:{pull_number}")
        if pr is None:
            raise c.gh_error(404, "Not Found")
        full_name = f"{rec['owner_login']}/{rec['name']}"
        head_sha = pr["head_sha"] if pr.get("merged") else rec["branches"].get(pr["head_ref"], pr["head_sha"])
        raw_diffs = c.pr_diff_files(ctx, rec, pr)
        files = [
            {
                **d,
                "blob_url": c.html_url(request, ctx, f"/{full_name}/blob/{head_sha}/{d['filename']}"),
                "raw_url": c.html_url(request, ctx, f"/{full_name}/raw/{head_sha}/{d['filename']}"),
                "contents_url": c.api_url(
                    request, ctx, f"/repos/{full_name}/contents/{d['filename']}?ref={head_sha}"
                ),
            }
            for d in raw_diffs
        ]
        return c.paginate(request, response, files)

    @app.get("/repos/{owner}/{repo}/pulls/{pull_number}/reviews")
    async def list_pull_reviews(
        request: Request, response: Response, owner: str, repo: str, pull_number: int
    ) -> list[dict[str, Any]]:
        user = c.authenticate(request, ctx, required=False)
        rec = c.get_repo(ctx, owner, repo, user)
        pr = ctx.store["pulls"].get(f"{rec['id']}:{pull_number}")
        if pr is None:
            raise c.gh_error(404, "Not Found")
        reviews = [
            rv
            for rv in ctx.store["reviews"]
            if rv["repo_id"] == rec["id"] and rv["pull_number"] == pull_number
        ]
        reviews.sort(key=lambda rv: rv["gh_id"])
        page_items = c.paginate(request, response, reviews)
        return [c.serialize_review(request, ctx, rec, rv) for rv in page_items]

    @app.post("/repos/{owner}/{repo}/pulls/{pull_number}/reviews")
    async def create_pull_review(
        request: Request,
        owner: str,
        repo: str,
        pull_number: int,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        pr = ctx.store["pulls"].get(f"{rec['id']}:{pull_number}")
        if pr is None:
            raise c.gh_error(404, "Not Found")

        event_map = {
            "APPROVE": "APPROVED",
            "REQUEST_CHANGES": "CHANGES_REQUESTED",
            "COMMENT": "COMMENTED",
            None: "PENDING",
        }
        event = body.get("event")
        if event is not None:
            event = str(event).upper()
        if event not in event_map:
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "event", "code": "invalid"}])
        review_body = str(body.get("body") or "")
        if event in ("REQUEST_CHANGES", "COMMENT") and not review_body.strip():
            raise c.gh_error(
                422,
                "Validation Failed",
                errors=[{"message": "Body can't be blank for this review event"}],
            )

        commit_id = str(body.get("commit_id") or rec["branches"].get(pr["head_ref"], pr["head_sha"]))
        now = c.stamp(ctx)
        rev_id = c.next_seq(ctx, "next_review_id")
        review: Record = {
            "id": str(rev_id),
            "gh_id": rev_id,
            "node_id": c.node_id("017:PullRequestReview", rev_id),
            "repo_id": rec["id"],
            "pull_number": pull_number,
            "user_login": user["login"],
            "body": review_body,
            "state": event_map[event],
            "commit_id": commit_id,
            "submitted_at": now,
        }
        ctx.store["reviews"].put(review)
        pr["updated_at"] = now
        wire = c.serialize_review(request, ctx, rec, review)
        await c.emit_event(
            ctx,
            rec,
            "pull_request_review",
            {
                "action": "submitted",
                "review": wire,
                "pull_request": c.serialize_pull(request, ctx, rec, pr, user),
            },
            request=request,
            sender=user,
        )
        return wire

    @app.put("/repos/{owner}/{repo}/pulls/{pull_number}/merge")
    async def merge_pull(
        request: Request,
        owner: str,
        repo: str,
        pull_number: int,
        body: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx, required=True)
        assert user is not None
        rec = c.get_repo(ctx, owner, repo, user, write=True)
        pr = ctx.store["pulls"].get(f"{rec['id']}:{pull_number}")
        if pr is None:
            raise c.gh_error(404, "Not Found")
        if pr.get("merged") or pr["state"] != "open":
            raise c.gh_error(405, "Pull Request is not mergeable")

        merge_method = str(body.get("merge_method") or "merge").lower()
        if merge_method not in ("merge", "squash", "rebase"):
            raise c.gh_error(422, "Validation Failed", errors=[{"field": "merge_method", "code": "invalid"}])

        head_ref = pr["head_ref"]
        base_ref = pr["base_ref"]
        head_sha = rec["branches"].get(head_ref, pr["head_sha"])
        base_sha = rec["branches"].get(base_ref, pr["base_sha"])

        expected_sha = body.get("sha")
        if expected_sha and expected_sha != head_sha:
            raise c.gh_error(409, "Head branch was modified. Review and try the merge again.")

        merge_base_sha = (
            c.find_merge_base(ctx, rec["id"], base_sha, head_sha) or pr.get("merge_base_sha") or base_sha
        )
        mb_commit = c.get_commit(ctx, rec["id"], merge_base_sha)
        base_commit = c.get_commit(ctx, rec["id"], base_sha)
        head_commit = c.get_commit(ctx, rec["id"], head_sha)

        mb_tree = mb_commit["tree"] if mb_commit else {}
        base_tree = base_commit["tree"] if base_commit else {}
        head_tree = head_commit["tree"] if head_commit else {}

        merged_tree, conflicts = c.merge_trees(mb_tree, base_tree, head_tree)
        if conflicts:
            raise c.gh_error(
                409, f"Pull Request is not mergeable due to conflicts in: {', '.join(conflicts)}"
            )

        diffs = c.compute_tree_diff(ctx, base_tree, merged_tree)
        pr["frozen_files"] = c.compute_tree_diff(ctx, mb_tree, head_tree)

        commit_title = body.get("commit_title")
        if not commit_title:
            if merge_method == "squash":
                commit_title = f"{pr['title']} (#{pull_number})"
            elif merge_method == "rebase":
                commit_title = pr["title"]
            else:
                commit_title = f"Merge pull request #{pull_number} from {rec['owner_login']}/{head_ref}"
        commit_message = str(commit_title)
        if body.get("commit_message"):
            commit_message = f"{commit_message}\n\n{body['commit_message']}"

        parents = [base_sha, head_sha] if merge_method == "merge" else [base_sha]
        now = c.stamp(ctx)
        merge_commit = c.create_commit(
            ctx,
            rec,
            tree=merged_tree,
            parents=parents,
            author=user,
            message=commit_message,
            timestamp=now,
        )

        rec["branches"][base_ref] = merge_commit["sha"]
        rec["pushed_at"] = now
        rec["updated_at"] = now

        pr["head_sha"] = head_sha
        pr["base_sha"] = base_sha
        pr["state"] = "closed"
        pr["merged"] = True
        pr["merged_at"] = now
        pr["closed_at"] = now
        pr["updated_at"] = now
        pr["merge_commit_sha"] = merge_commit["sha"]
        pr["merged_by_login"] = user["login"]

        pr_wire = c.serialize_pull(request, ctx, rec, pr, user)
        await c.emit_event(
            ctx,
            rec,
            "pull_request",
            {"action": "closed", "number": pull_number, "pull_request": pr_wire},
            request=request,
            sender=user,
        )
        added = [d["filename"] for d in diffs if d["status"] == "added"]
        modified = [d["filename"] for d in diffs if d["status"] == "modified"]
        removed = [d["filename"] for d in diffs if d["status"] == "removed"]
        await c.emit_event(
            ctx,
            rec,
            "push",
            _push_payload(
                request,
                ctx,
                rec,
                base_ref,
                base_sha,
                merge_commit,
                user,
                added=added,
                modified=modified,
                removed=removed,
            ),
            request=request,
            sender=user,
        )

        return {
            "sha": merge_commit["sha"],
            "merged": True,
            "message": "Pull Request successfully merged",
        }
