"""Tests for GitHub issues, comments, labels, PRs/reviews/merges, Actions, releases, search, and signed webhooks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import httpx
from fastapi import FastAPI, Request

from emulators.testing.helpers import bearer, mint

API = "https://api.github.com"
PAT = "ghp_halcyon_local"


async def test_issues_comments_labels_and_filters(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)
        repo_base = f"{API}/repos/halcyonadvisory/halcyon-platform"

        # Create label + duplicate check
        lbl = await client.post(
            f"{repo_base}/labels",
            headers=hdrs,
            json={"name": "triaged", "color": "#1d76db", "description": "Reviewed by engineering"},
        )
        assert lbl.status_code == 201
        assert lbl.json()["color"] == "1d76db"

        dup_lbl = await client.post(
            f"{repo_base}/labels",
            headers=hdrs,
            json={"name": "TRIAGED", "color": "1d76db"},
        )
        assert dup_lbl.status_code == 422

        labels_list = await client.get(f"{repo_base}/labels", headers=hdrs)
        assert labels_list.status_code == 200
        assert any(item["name"] == "triaged" for item in labels_list.json())

        # Create issue
        created = await client.post(
            f"{repo_base}/issues",
            headers=hdrs,
            json={
                "title": "Add OpenTelemetry tracing middleware",
                "body": "Trace all incoming GraphQL and REST requests.",
                "labels": ["enhancement", "triaged"],
                "assignees": ["isabella-rossi"],
                "milestone": 2,
            },
        )
        assert created.status_code == 201
        issue = created.json()
        num = issue["number"]
        assert issue["state"] == "open"
        assert issue["assignee"]["login"] == "isabella-rossi"
        assert {item["name"] for item in issue["labels"]} == {"enhancement", "triaged"}

        # Filter issues by state, labels, assignee
        by_label = await client.get(
            f"{repo_base}/issues",
            params={"state": "open", "labels": "enhancement,triaged", "assignee": "isabella-rossi"},
            headers=hdrs,
        )
        assert by_label.status_code == 200
        assert [i["number"] for i in by_label.json()] == [num]

        closed_only = await client.get(f"{repo_base}/issues", params={"state": "closed"}, headers=hdrs)
        assert closed_only.status_code == 200
        assert all(i["state"] == "closed" for i in closed_only.json())
        assert len(closed_only.json()) >= 1

        # Add comment
        cmt = await client.post(
            f"{repo_base}/issues/{num}/comments",
            headers=hdrs,
            json={"body": "Tracking this for the v1.1.0 milestone."},
        )
        assert cmt.status_code == 201
        assert cmt.json()["user"]["login"] == "arjun-mehta"

        comments = await client.get(f"{repo_base}/issues/{num}/comments", headers=hdrs)
        assert comments.status_code == 200
        assert len(comments.json()) == 1

        # Patch issue to closed
        closed = await client.patch(
            f"{repo_base}/issues/{num}",
            headers=hdrs,
            json={"state": "closed", "title": "Add OpenTelemetry tracing middleware (done)"},
        )
        assert closed.status_code == 200
        assert closed.json()["state"] == "closed"
        assert closed.json()["closed_at"] is not None
        assert closed.json()["comments"] == 1


async def test_pull_requests_reviews_merge_and_signed_webhooks(make_client):
    received: list[tuple[dict[str, str], bytes]] = []
    receiver = FastAPI()

    @receiver.post("/gh-hook")
    async def handle_hook(request: Request) -> dict[str, bool]:
        received.append((dict(request.headers), await request.body()))
        return {"ok": True}

    async with make_client("github") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        hdrs = bearer(PAT)
        repo_base = f"{API}/repos/halcyonadvisory/halcyon-platform"

        # Register signed repo webhook
        secret = "whsec_halcyon_github_test"
        hook_res = await client.post(
            f"{repo_base}/hooks",
            headers=hdrs,
            json={
                "name": "web",
                "active": True,
                "events": ["push", "pull_request", "pull_request_review", "workflow_run"],
                "config": {
                    "url": "https://ci.halcyonadvisory.example/gh-hook",
                    "content_type": "json",
                    "secret": secret,
                },
            },
        )
        assert hook_res.status_code == 201
        hook = hook_res.json()
        assert hook["config"]["secret"] == "********"
        hook_id = hook["id"]

        hooks_list = await client.get(f"{repo_base}/hooks", headers=hdrs)
        assert hooks_list.status_code == 200
        assert len(hooks_list.json()) == 1

        # Create feature branch, add file, open PR
        main_sha = (await client.get(f"{repo_base}/git/ref/heads/main", headers=hdrs)).json()["object"]["sha"]
        br = await client.post(
            f"{repo_base}/git/refs",
            headers=hdrs,
            json={"ref": "refs/heads/feat/health-version", "sha": main_sha},
        )
        assert br.status_code == 201

        file_bytes = b'VERSION = "1.1.0"\n'
        put_res = await client.put(
            f"{repo_base}/contents/src/halcyon/version.py",
            headers=hdrs,
            json={
                "message": "feat: add version module",
                "content": base64.b64encode(file_bytes).decode(),
                "branch": "feat/health-version",
            },
        )
        assert put_res.status_code == 201
        head_commit_sha = put_res.json()["commit"]["sha"]

        pr_res = await client.post(
            f"{repo_base}/pulls",
            headers=hdrs,
            json={
                "title": "Add version module",
                "body": "Exposes semantic version constant for health checks.",
                "head": "feat/health-version",
                "base": "main",
            },
        )
        assert pr_res.status_code == 201
        pr = pr_res.json()
        pr_num = pr["number"]
        assert pr["merged"] is False
        assert pr["changed_files"] == 1

        # Check PR files diff
        files = await client.get(f"{repo_base}/pulls/{pr_num}/files", headers=hdrs)
        assert files.status_code == 200
        assert len(files.json()) == 1
        assert files.json()[0]["filename"] == "src/halcyon/version.py"
        assert files.json()[0]["status"] == "added"
        assert '+VERSION = "1.1.0"' in files.json()[0]["patch"]

        # Submit approving review as Maya Chen
        maya_tok = await mint(client, API, user="p018")
        rev = await client.post(
            f"{repo_base}/pulls/{pr_num}/reviews",
            headers=bearer(maya_tok),
            json={"event": "APPROVE", "body": "LGTM!"},
        )
        assert rev.status_code == 200
        assert rev.json()["state"] == "APPROVED"

        reviews = await client.get(f"{repo_base}/pulls/{pr_num}/reviews", headers=hdrs)
        assert reviews.status_code == 200
        assert len(reviews.json()) == 1

        # Merge with wrong sha -> 409
        bad_merge = await client.put(
            f"{repo_base}/pulls/{pr_num}/merge",
            headers=hdrs,
            json={"sha": "0" * 40, "merge_method": "squash"},
        )
        assert bad_merge.status_code == 409

        # Merge with squash -> 200, updates main tree and marks PR merged
        merged = await client.put(
            f"{repo_base}/pulls/{pr_num}/merge",
            headers=hdrs,
            json={
                "sha": head_commit_sha,
                "merge_method": "squash",
                "commit_title": "Add version module (#5)",
            },
        )
        assert merged.status_code == 200
        assert merged.json()["merged"] is True
        merge_sha = merged.json()["sha"]

        # Double merge -> 405
        again = await client.put(f"{repo_base}/pulls/{pr_num}/merge", headers=hdrs, json={})
        assert again.status_code == 405

        # File is now present on `main`
        on_main = await client.get(f"{repo_base}/contents/src/halcyon/version.py?ref=main", headers=hdrs)
        assert on_main.status_code == 200
        assert base64.b64decode(on_main.json()["content"]) == file_bytes

        pr_after = await client.get(f"{repo_base}/pulls/{pr_num}", headers=hdrs)
        assert pr_after.json()["merged"] is True
        assert pr_after.json()["merge_commit_sha"] == merge_sha
        assert pr_after.json()["state"] == "closed"

        # Verify signed webhooks delivered with valid X-Hub-Signature-256
        assert len(received) >= 4
        events_seen = []
        for req_headers, raw_body in received:
            event_name = req_headers["x-github-event"]
            events_seen.append(event_name)
            assert req_headers["x-github-delivery"]
            expected_sig = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
            assert req_headers["x-hub-signature-256"] == expected_sig

        assert "push" in events_seen
        assert "pull_request" in events_seen
        assert "pull_request_review" in events_seen

        # Find merged pull_request webhook payload
        pr_closed_payloads = [
            json.loads(body)
            for hdr, body in received
            if hdr["x-github-event"] == "pull_request" and json.loads(body).get("action") == "closed"
        ]
        assert len(pr_closed_payloads) == 1
        assert pr_closed_payloads[0]["pull_request"]["merged"] is True

        # Delete hook -> 204
        del_hook = await client.delete(f"{repo_base}/hooks/{hook_id}", headers=hdrs)
        assert del_hook.status_code == 204
        assert (await client.get(f"{repo_base}/hooks", headers=hdrs)).json() == []


async def test_actions_workflows_releases_and_search(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)
        repo_base = f"{API}/repos/halcyonadvisory/halcyon-platform"

        # Workflows & dispatches
        wfs = await client.get(f"{repo_base}/actions/workflows", headers=hdrs)
        assert wfs.status_code == 200
        assert wfs.json()["total_count"] == 2
        ci_wf = next(w for w in wfs.json()["workflows"] if w["name"] == "CI")

        dispatch = await client.post(
            f"{repo_base}/actions/workflows/{ci_wf['id']}/dispatches",
            headers=hdrs,
            json={"ref": "main", "inputs": {"environment": "production"}},
        )
        assert dispatch.status_code == 204

        # Also dispatch by workflow filename
        dispatch_by_name = await client.post(
            f"{repo_base}/actions/workflows/ci.yml/dispatches",
            headers=hdrs,
            json={"ref": "develop"},
        )
        assert dispatch_by_name.status_code == 204

        runs = await client.get(f"{repo_base}/actions/runs?event=workflow_dispatch", headers=hdrs)
        assert runs.status_code == 200
        assert runs.json()["total_count"] == 2
        queued_run = runs.json()["workflow_runs"][0]
        assert queued_run["status"] == "queued"
        assert queued_run["conclusion"] is None

        # Complete workflow run via action
        completed = await client.post(
            f"{API}/_emulator/actions/complete_workflow_run",
            json={"run_id": queued_run["id"], "conclusion": "success"},
        )
        assert completed.status_code == 200
        assert completed.json()["status"] == "completed"
        assert completed.json()["conclusion"] == "success"

        # Releases
        rels = await client.get(f"{repo_base}/releases", headers=hdrs)
        assert rels.status_code == 200
        assert rels.json()[0]["tag_name"] == "v1.0.0"

        new_rel = await client.post(
            f"{repo_base}/releases",
            headers=hdrs,
            json={
                "tag_name": "v1.1.0",
                "target_commitish": "main",
                "name": "halcyon-platform v1.1.0",
                "body": "Adds telemetry and cursor pagination.",
            },
        )
        assert new_rel.status_code == 201
        assert new_rel.json()["tag_name"] == "v1.1.0"

        dup_rel = await client.post(
            f"{repo_base}/releases",
            headers=hdrs,
            json={"tag_name": "v1.1.0"},
        )
        assert dup_rel.status_code == 422

        # Search repositories, issues, and code
        s_repos = await client.get(
            f"{API}/search/repositories",
            params={"q": "org:halcyonadvisory language:Python"},
            headers=hdrs,
        )
        assert s_repos.status_code == 200
        assert s_repos.json()["incomplete_results"] is False
        assert s_repos.json()["total_count"] == 2
        assert {r["name"] for r in s_repos.json()["items"]} == {"halcyon-platform", "clinical-lis-bridge"}

        # Search issues & PRs
        s_prs = await client.get(
            f"{API}/search/issues",
            params={"q": "org:halcyonadvisory is:pr is:open"},
            headers=hdrs,
        )
        assert s_prs.status_code == 200
        assert s_prs.json()["total_count"] == 2
        assert all("pull_request" in item for item in s_prs.json()["items"])

        s_bugs = await client.get(
            f"{API}/search/issues",
            params={"q": "org:halcyonadvisory is:issue label:bug"},
            headers=hdrs,
        )
        assert s_bugs.status_code == 200
        assert s_bugs.json()["total_count"] >= 2

        # Search code (respecting private repo visibility)
        s_code_admin = await client.get(
            f"{API}/search/code",
            params={"q": "SOC 2 org:halcyonadvisory"},
            headers=hdrs,
        )
        assert s_code_admin.status_code == 200
        assert s_code_admin.json()["total_count"] >= 1
        assert any(i["repository"]["name"] == "compliance-docs" for i in s_code_admin.json()["items"])

        maya_tok = await mint(client, API, user="p018")
        s_code_maya = await client.get(
            f"{API}/search/code",
            params={"q": "SOC 2 org:halcyonadvisory"},
            headers=bearer(maya_tok),
        )
        assert s_code_maya.status_code == 200
        assert s_code_maya.json()["total_count"] == 0

        s_code_public = await client.get(
            f"{API}/search/code",
            params={"q": "split_segments repo:halcyonadvisory/clinical-lis-bridge"},
            headers=bearer(maya_tok),
        )
        assert s_code_public.status_code == 200
        assert s_code_public.json()["total_count"] == 1
        assert s_code_public.json()["items"][0]["path"] == "src/bridge/parser.py"


async def test_pr_merge_methods_and_conflict(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)
        repo_base = f"{API}/repos/halcyonadvisory/clinical-lis-bridge"

        # Seeded open PR #2 merges cleanly with default "merge" method (2 parents)
        merge_res = await client.put(
            f"{repo_base}/pulls/2/merge",
            headers=hdrs,
            json={"merge_method": "merge"},
        )
        assert merge_res.status_code == 200
        merge_sha = merge_res.json()["sha"]
        merge_commit = (await client.get(f"{repo_base}/commits/{merge_sha}", headers=hdrs)).json()
        assert len(merge_commit["parents"]) == 2

        # Conflicting edits on same file on main and feature branch -> 409 Conflict
        main_sha = (await client.get(f"{repo_base}/git/ref/heads/main", headers=hdrs)).json()["object"]["sha"]
        await client.post(
            f"{repo_base}/git/refs",
            headers=hdrs,
            json={"ref": "refs/heads/feat/conflict", "sha": main_sha},
        )
        readme_sha = (await client.get(f"{repo_base}/contents/README.md", headers=hdrs)).json()["sha"]
        await client.put(
            f"{repo_base}/contents/README.md",
            headers=hdrs,
            json={
                "message": "edit README on main",
                "content": base64.b64encode(b"# Main Edit\n").decode(),
                "sha": readme_sha,
                "branch": "main",
            },
        )
        await client.put(
            f"{repo_base}/contents/README.md",
            headers=hdrs,
            json={
                "message": "edit README on branch",
                "content": base64.b64encode(b"# Branch Edit\n").decode(),
                "sha": readme_sha,
                "branch": "feat/conflict",
            },
        )
        pr = (
            await client.post(
                f"{repo_base}/pulls",
                headers=hdrs,
                json={"title": "Conflicting PR", "head": "feat/conflict", "base": "main"},
            )
        ).json()
        conflict = await client.put(
            f"{repo_base}/pulls/{pr['number']}/merge",
            headers=hdrs,
            json={"merge_method": "rebase"},
        )
        assert conflict.status_code == 409
        assert "README.md" in conflict.json()["message"]
