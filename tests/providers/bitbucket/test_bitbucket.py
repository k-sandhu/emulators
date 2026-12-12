"""Comprehensive contract tests for the Bitbucket Cloud REST API 2.0 provider and MCP server."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.hub import EmulatorHub

API = "https://api.bitbucket.org"
WEB = "https://bitbucket.org"
WS = "halcyonadvisory"


def _pkce_pair(verifier: str = "bitbucket-test-pkce-verifier-0123456789abcdef") -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


async def _mint(client: httpx.AsyncClient, user: str) -> str:
    r = await client.post(f"{API}/_emulator/tokens", json={"user": user})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _assert_bb_error(resp: httpx.Response, expected_status: int) -> dict[str, Any]:
    assert resp.status_code == expected_status, (
        f"Expected {expected_status}, got {resp.status_code}: {resp.text}"
    )
    body = resp.json()
    assert body["type"] == "error"
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    return body


# ---------------------------------------------------------------------------
# Seeding & determinism
# ---------------------------------------------------------------------------


def test_seed_fast_and_deterministic() -> None:
    hub1 = EmulatorHub(providers=["bitbucket"], anchor="2026-10-16", webhook_mode="sync")
    ctx = hub1.contexts["bitbucket"]
    ctx.store.clear()
    t0 = time.perf_counter()
    ctx.provider.seed(ctx)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.3, f"Bitbucket provider.seed() took {elapsed:.3f}s (must be < 0.3s)"

    hub2 = EmulatorHub(providers=["bitbucket"], anchor="2026-10-16", webhook_mode="sync")
    repos1 = sorted(r["uuid"] for r in hub1.contexts["bitbucket"].store["repos"])
    repos2 = sorted(r["uuid"] for r in hub2.contexts["bitbucket"].store["repos"])
    assert repos1 == repos2
    assert len(repos1) == 5


# ---------------------------------------------------------------------------
# Auth: App Passwords, Bearer tokens, OAuth 2.0 + PKCE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_app_passwords_bearer_and_401(make_client: Any) -> None:
    async with make_client("bitbucket") as client:
        # Missing auth -> 401 Bitbucket error envelope
        _assert_bb_error(await client.get(f"{API}/2.0/user"), 401)
        # Invalid bearer -> 401
        _assert_bb_error(await client.get(f"{API}/2.0/user", headers=_bearer("invalid_tok")), 401)
        # Invalid app password -> 401
        _assert_bb_error(await client.get(f"{API}/2.0/user", auth=("arjun.mehta", "wrong_pw")), 401)

        # Default admin App Password
        r_admin = await client.get(f"{API}/2.0/user", auth=("arjun.mehta", "bb_app_local"))
        assert r_admin.status_code == 200
        me = r_admin.json()
        assert me["type"] == "user"
        assert me["username"] == "arjun.mehta"
        assert me["uuid"].startswith("{") and me["uuid"].endswith("}")

        # Any active employee works with bb_app_local
        r_maya = await client.get(f"{API}/2.0/user", auth=("maya.chen", "bb_app_local"))
        assert r_maya.status_code == 200
        assert r_maya.json()["username"] == "maya.chen"

        # Minted Bearer token via /_emulator/tokens
        tok = await _mint(client, "kwame.asante")
        r_kwame = await client.get(f"{API}/2.0/user", headers=_bearer(tok))
        assert r_kwame.status_code == 200
        assert r_kwame.json()["username"] == "kwame.asante"


@pytest.mark.asyncio
async def test_app_password_env_override() -> None:
    hub = EmulatorHub(
        providers=["bitbucket"],
        anchor="2026-10-16",
        webhook_mode="sync",
        settings={"bitbucket": {"APP_PASSWORD": "custom_secret_pw"}},
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        _assert_bb_error(await client.get(f"{API}/2.0/user", auth=("arjun.mehta", "bb_app_local")), 401)
        r = await client.get(f"{API}/2.0/user", auth=("arjun.mehta", "custom_secret_pw"))
        assert r.status_code == 200
        assert r.json()["username"] == "arjun.mehta"


@pytest.mark.asyncio
async def test_oauth2_pkce_account_picker_and_refresh(make_client: Any) -> None:
    async with make_client("bitbucket") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{WEB}/site/oauth2/authorize",
            params={
                "client_id": "bb-demo-client",
                "response_type": "code",
                "redirect_uri": "https://app.example/cb",
            },
        )
        assert picker.status_code == 200
        assert "text/html" in picker.headers["content-type"]
        assert "arjun.mehta" in picker.text

        # Authorize with PKCE S256 + login_hint
        verifier, challenge = _pkce_pair()
        auth_resp = await client.get(
            f"{WEB}/site/oauth2/authorize",
            params={
                "client_id": "bb-demo-client",
                "response_type": "code",
                "redirect_uri": "https://app.example/cb",
                "scope": "account repository pullrequest",
                "state": "xyz123",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": "isabella.rossi",
            },
            follow_redirects=False,
        )
        assert auth_resp.status_code == 302
        qs = parse_qs(urlsplit(auth_resp.headers["location"]).query)
        assert qs["state"] == ["xyz123"]
        code = qs["code"][0]

        # Wrong PKCE verifier fails
        bad_tok = await client.post(
            f"{WEB}/site/oauth2/access_token",
            auth=("bb-demo-client", "secret"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.example/cb",
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_tok.status_code == 400
        assert bad_tok.json()["error"] == "invalid_grant"

        # Correct PKCE verifier succeeds
        tok_resp = await client.post(
            f"{WEB}/site/oauth2/access_token",
            auth=("bb-demo-client", "secret"),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.example/cb",
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200
        tok_data = tok_resp.json()
        assert tok_data["token_type"] == "bearer"
        assert tok_data["access_token"].startswith("bb_oauth_")
        assert tok_data["refresh_token"].startswith("bb_refresh_")

        me = await client.get(f"{API}/2.0/user", headers=_bearer(tok_data["access_token"]))
        assert me.status_code == 200
        assert me.json()["username"] == "isabella.rossi"

        # Refresh token exchange
        ref_resp = await client.post(
            f"{WEB}/site/oauth2/access_token",
            auth=("bb-demo-client", "secret"),
            data={"grant_type": "refresh_token", "refresh_token": tok_data["refresh_token"]},
        )
        assert ref_resp.status_code == 200
        new_access = ref_resp.json()["access_token"]
        me2 = await client.get(f"{API}/2.0/user", headers=_bearer(new_access))
        assert me2.status_code == 200
        assert me2.json()["username"] == "isabella.rossi"


# ---------------------------------------------------------------------------
# Workspaces, members, permissions, and fail-closed private repo ACLs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workspaces_members_and_fail_closed_acls(make_client: Any) -> None:
    async with make_client("bitbucket") as client:
        admin_hdr = _bearer(await _mint(client, "arjun.mehta"))
        group_hdr = _bearer(await _mint(client, "kwame.asante"))  # compliance-restricted (write)
        readonly_hdr = _bearer(await _mint(client, "sofia.alvarez"))  # explicit user grant (read)
        unauthz_hdr = _bearer(await _mint(client, "maya.chen"))  # operations only (no access to private repo)

        # Workspaces & single workspace
        ws_list = (await client.get(f"{API}/2.0/workspaces", headers=admin_hdr)).json()
        assert ws_list["size"] == 1
        assert ws_list["values"][0]["slug"] == WS

        ws = (await client.get(f"{API}/2.0/workspaces/{WS}", headers=admin_hdr)).json()
        assert ws["name"] == "Halcyon Advisory Group"

        # Workspace members include groups
        members_resp = (
            await client.get(f"{API}/2.0/workspaces/{WS}/members", params={"pagelen": 50}, headers=admin_hdr)
        ).json()
        assert members_resp["size"] == 45
        by_user = {m["user"]["username"]: m for m in members_resp["values"]}
        assert "administrators" in by_user["arjun.mehta"]["groups"]
        assert "engineering" in by_user["isabella.rossi"]["groups"]
        assert "operations" in by_user["maya.chen"]["groups"]
        assert "compliance-restricted" in by_user["kwame.asante"]["groups"]

        # Repo listings: admin & compliance-restricted & explicit user see all 5; maya & anon see only 4
        admin_repos = {
            r["slug"]
            for r in (await client.get(f"{API}/2.0/repositories/{WS}", headers=admin_hdr)).json()["values"]
        }
        assert admin_repos == {"platform", "clinical-lis", "wms-sync", "dispatch-router", "compliance-vault"}

        kwame_repos = {
            r["slug"]
            for r in (await client.get(f"{API}/2.0/repositories/{WS}", headers=group_hdr)).json()["values"]
        }
        assert "compliance-vault" in kwame_repos

        sofia_repos = {
            r["slug"]
            for r in (await client.get(f"{API}/2.0/repositories/{WS}", headers=readonly_hdr)).json()["values"]
        }
        assert "compliance-vault" in sofia_repos

        maya_repos = {
            r["slug"]
            for r in (await client.get(f"{API}/2.0/repositories/{WS}", headers=unauthz_hdr)).json()["values"]
        }
        assert "compliance-vault" not in maya_repos
        assert len(maya_repos) == 4

        anon_repos = {r["slug"] for r in (await client.get(f"{API}/2.0/repositories/{WS}")).json()["values"]}
        assert "compliance-vault" not in anon_repos

        # Permissions endpoint never leaks private repo to unauthorized users
        maya_perms = (
            await client.get(
                f"{API}/2.0/workspaces/{WS}/permissions/repositories",
                params={"q": 'repository.slug="compliance-vault"'},
                headers=unauthz_hdr,
            )
        ).json()
        assert maya_perms["size"] == 0

        admin_perms = (
            await client.get(
                f"{API}/2.0/workspaces/{WS}/permissions/repositories",
                params={"q": 'repository.slug="compliance-vault"', "pagelen": 50},
                headers=admin_hdr,
            )
        ).json()
        perm_map = {p["user"]["username"]: p["permission"] for p in admin_perms["values"]}
        assert perm_map["arjun.mehta"] == "admin"
        assert perm_map["kwame.asante"] == "write"
        assert perm_map["daniel.kowalski"] == "write"
        assert perm_map["sofia.alvarez"] == "read"
        assert "maya.chen" not in perm_map

        # Fail-closed 403 on EVERY endpoint of compliance-vault for unauthorized user (maya.chen)
        private_paths = [
            f"/2.0/repositories/{WS}/compliance-vault",
            f"/2.0/repositories/{WS}/compliance-vault/refs/branches",
            f"/2.0/repositories/{WS}/compliance-vault/commits",
            f"/2.0/repositories/{WS}/compliance-vault/src",
            f"/2.0/repositories/{WS}/compliance-vault/src/main/README.md",
            f"/2.0/repositories/{WS}/compliance-vault/pullrequests",
            f"/2.0/repositories/{WS}/compliance-vault/pullrequests/1",
            f"/2.0/repositories/{WS}/compliance-vault/pullrequests/1/comments",
            f"/2.0/repositories/{WS}/compliance-vault/issues",
            f"/2.0/repositories/{WS}/compliance-vault/issues/1",
            f"/2.0/repositories/{WS}/compliance-vault/issues/1/comments",
        ]
        for path in private_paths:
            _assert_bb_error(await client.get(f"{API}{path}", headers=unauthz_hdr), 403)
            _assert_bb_error(await client.get(f"{API}{path}"), 403)

        # Unauthorized write attempts also fail closed with 403
        _assert_bb_error(
            await client.post(
                f"{API}/2.0/repositories/{WS}/compliance-vault/issues",
                headers=unauthz_hdr,
                json={"title": "Should fail"},
            ),
            403,
        )
        _assert_bb_error(
            await client.post(
                f"{API}/2.0/repositories/{WS}/compliance-vault/pullrequests/1/comments",
                headers=unauthz_hdr,
                json={"content": {"raw": "Should fail"}},
            ),
            403,
        )

        # Read-only explicit user (sofia.alvarez) can READ private repo & source, but CANNOT write
        assert (
            await client.get(
                f"{API}/2.0/repositories/{WS}/compliance-vault/src/main/README.md", headers=readonly_hdr
            )
        ).status_code == 200
        _assert_bb_error(
            await client.post(
                f"{API}/2.0/repositories/{WS}/compliance-vault/issues",
                headers=readonly_hdr,
                json={"title": "Read-only cannot create"},
            ),
            403,
        )

        # Group write member (kwame.asante) CAN read and write on compliance-vault
        r_issue = await client.post(
            f"{API}/2.0/repositories/{WS}/compliance-vault/issues",
            headers=group_hdr,
            json={"title": "Audit Q4 access logs", "kind": "task", "priority": "major"},
        )
        assert r_issue.status_code == 201


# ---------------------------------------------------------------------------
# Repositories, branches, commits, and source browsing (/src)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_repos_branches_commits_and_src(make_client: Any) -> None:
    async with make_client("bitbucket") as client:
        hdr = _bearer(await _mint(client, "arjun.mehta"))

        # Create a new repo via POST /2.0/repositories/{workspace}
        created = await client.post(
            f"{API}/2.0/repositories/{WS}",
            headers=hdr,
            json={
                "name": "analytics-pipeline",
                "description": "Internal ETL jobs",
                "is_private": True,
                "language": "python",
            },
        )
        assert created.status_code == 201
        repo = created.json()
        assert repo["slug"] == "analytics-pipeline"
        assert repo["is_private"] is True
        assert repo["full_name"] == f"{WS}/analytics-pipeline"

        # Branches & commits on platform
        branches = (
            await client.get(f"{API}/2.0/repositories/{WS}/platform/refs/branches", headers=hdr)
        ).json()
        branch_names = {b["name"] for b in branches["values"]}
        assert {"main", "develop", "feat/audit-export-cursor"} <= branch_names

        commits = (await client.get(f"{API}/2.0/repositories/{WS}/platform/commits", headers=hdr)).json()
        assert commits["size"] >= 2
        tip_hash = commits["values"][0]["hash"]
        assert len(tip_hash) == 40

        # Root directory listing (/src)
        root_src = (await client.get(f"{API}/2.0/repositories/{WS}/platform/src", headers=hdr)).json()
        root_entries = {e["path"]: e["type"] for e in root_src["values"]}
        assert root_entries["README.md"] == "commit_file"
        assert root_entries["src"] == "commit_directory"

        # Nested directory listing (/src/{commit}/{dir})
        nested_dir = (
            await client.get(f"{API}/2.0/repositories/{WS}/platform/src/main/src/platform", headers=hdr)
        ).json()
        nested_paths = {e["path"] for e in nested_dir["values"]}
        assert "src/platform/api.py" in nested_paths
        assert "src/platform/config.py" in nested_paths

        # Raw file bytes (/src/{commit}/{file}) — exact Bitbucket Cloud behavior
        raw_resp = await client.get(
            f"{API}/2.0/repositories/{WS}/platform/src/{tip_hash}/src/platform/api.py", headers=hdr
        )
        assert raw_resp.status_code == 200
        assert "def health()" in raw_resp.text
        assert "application/json" not in raw_resp.headers["content-type"]

        # Branch with slash in name
        feat_file = await client.get(
            f"{API}/2.0/repositories/{WS}/platform/src/feat/audit-export-cursor/src/platform/pagination.py",
            headers=hdr,
        )
        assert feat_file.status_code == 200
        assert "encode_cursor" in feat_file.text

        # Metadata mode (?format=meta)
        meta = (
            await client.get(
                f"{API}/2.0/repositories/{WS}/platform/src/main/README.md",
                params={"format": "meta"},
                headers=hdr,
            )
        ).json()
        assert meta["type"] == "commit_file"
        assert meta["path"] == "README.md"

        # Nonexistent file -> 404 Bitbucket error
        _assert_bb_error(
            await client.get(
                f"{API}/2.0/repositories/{WS}/platform/src/main/does/not/exist.txt", headers=hdr
            ),
            404,
        )


# ---------------------------------------------------------------------------
# Pull requests, merges, comments, issues, and signed webhooks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prs_merges_issues_comments_and_signed_webhooks(make_client: Any) -> None:
    received: list[tuple[dict[str, str], bytes]] = []
    receiver = FastAPI()

    @receiver.post("/hook")
    async def _recv(request: Request) -> dict[str, bool]:
        received.append((dict(request.headers), await request.body()))
        return {"ok": True}

    async with make_client("bitbucket") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        admin_hdr = _bearer(await _mint(client, "arjun.mehta"))
        eng_hdr = _bearer(await _mint(client, "isabella.rossi"))
        secret = "bb-webhook-super-secret"

        # Register webhook
        hook_resp = await client.post(
            f"{API}/2.0/repositories/{WS}/platform/hooks",
            headers=admin_hdr,
            json={
                "description": "CI listener",
                "url": "https://consumer.example/hook",
                "active": True,
                "secret": secret,
                "events": [
                    "repo:push",
                    "pullrequest:created",
                    "pullrequest:updated",
                    "pullrequest:fulfilled",
                    "pullrequest:comment_created",
                    "issue:created",
                    "issue:updated",
                    "issue:comment_created",
                ],
            },
        )
        assert hook_resp.status_code == 201
        hook = hook_resp.json()
        assert hook["secret_set"] is True
        assert "secret" not in hook

        hooks_list = (
            await client.get(f"{API}/2.0/repositories/{WS}/platform/hooks", headers=admin_hdr)
        ).json()
        assert hooks_list["size"] == 1

        # Create PR from develop -> main
        pr_resp = await client.post(
            f"{API}/2.0/repositories/{WS}/platform/pullrequests",
            headers=eng_hdr,
            json={
                "title": "Promote develop config changes",
                "description": "Raises request timeout and enables tracing.",
                "source": {"branch": {"name": "develop"}},
                "destination": {"branch": {"name": "main"}},
            },
        )
        assert pr_resp.status_code == 201
        pr = pr_resp.json()
        pr_id = pr["id"]
        assert pr["state"] == "OPEN"

        # Update PR
        upd = await client.put(
            f"{API}/2.0/repositories/{WS}/platform/pullrequests/{pr_id}",
            headers=eng_hdr,
            json={"title": "Promote develop config changes (v2)"},
        )
        assert upd.status_code == 200
        assert upd.json()["title"] == "Promote develop config changes (v2)"

        # PR comment
        cm = await client.post(
            f"{API}/2.0/repositories/{WS}/platform/pullrequests/{pr_id}/comments",
            headers=admin_hdr,
            json={"content": {"raw": "Approved for merge."}},
        )
        assert cm.status_code == 201
        pr_comments = (
            await client.get(
                f"{API}/2.0/repositories/{WS}/platform/pullrequests/{pr_id}/comments", headers=admin_hdr
            )
        ).json()
        assert pr_comments["size"] == 1

        # Merge PR
        merged = await client.post(
            f"{API}/2.0/repositories/{WS}/platform/pullrequests/{pr_id}/merge",
            headers=admin_hdr,
            json={"merge_strategy": "merge_commit", "message": "Merge develop into main"},
        )
        assert merged.status_code == 200
        mdata = merged.json()
        assert mdata["state"] == "MERGED"
        assert mdata["merge_commit"]["hash"]

        # Verify merged file is now on main
        cfg = await client.get(
            f"{API}/2.0/repositories/{WS}/platform/src/main/src/platform/config.py", headers=admin_hdr
        )
        assert "ENABLE_TRACING = True" in cfg.text

        # Second merge fails with 400
        _assert_bb_error(
            await client.post(
                f"{API}/2.0/repositories/{WS}/platform/pullrequests/{pr_id}/merge", headers=admin_hdr
            ),
            400,
        )

        # Issues: create, get, update, comment
        iss_resp = await client.post(
            f"{API}/2.0/repositories/{WS}/platform/issues",
            headers=eng_hdr,
            json={
                "title": "Add structured request IDs",
                "content": {"raw": "Attach correlation IDs to every API log entry."},
                "kind": "enhancement",
                "priority": "major",
                "assignee": {"username": "arjun.mehta"},
            },
        )
        assert iss_resp.status_code == 201
        issue_id = iss_resp.json()["id"]

        iss_get = await client.get(f"{API}/2.0/repositories/{WS}/platform/issues/{issue_id}", headers=eng_hdr)
        assert iss_get.status_code == 200
        assert iss_get.json()["assignee"]["username"] == "arjun.mehta"

        iss_put = await client.put(
            f"{API}/2.0/repositories/{WS}/platform/issues/{issue_id}",
            headers=admin_hdr,
            json={"state": "resolved", "priority": "minor"},
        )
        assert iss_put.status_code == 200
        assert iss_put.json()["state"] == "resolved"

        iss_cm = await client.post(
            f"{API}/2.0/repositories/{WS}/platform/issues/{issue_id}/comments",
            headers=admin_hdr,
            json={"content": {"raw": "Shipped in release 2.2."}},
        )
        assert iss_cm.status_code == 201
        iss_cms = (
            await client.get(
                f"{API}/2.0/repositories/{WS}/platform/issues/{issue_id}/comments", headers=admin_hdr
            )
        ).json()
        assert iss_cms["size"] == 1

        # Verify signed HMAC-SHA256 webhook deliveries
        events_seen = {hdrs["x-event-key"] for hdrs, _ in received}
        assert {
            "pullrequest:created",
            "pullrequest:updated",
            "pullrequest:comment_created",
            "pullrequest:fulfilled",
            "repo:push",
            "issue:created",
            "issue:updated",
            "issue:comment_created",
        } <= events_seen

        for hdrs, raw_body in received:
            expected_sig = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
            assert hdrs["x-hub-signature"] == expected_sig
            assert hdrs["x-hook-uuid"] == hook["uuid"]

        # Delete webhook
        del_resp = await client.delete(
            f"{API}/2.0/repositories/{WS}/platform/hooks/{hook['uuid']}", headers=admin_hdr
        )
        assert del_resp.status_code == 204
        hooks_after = (
            await client.get(f"{API}/2.0/repositories/{WS}/platform/hooks", headers=admin_hdr)
        ).json()
        assert hooks_after["size"] == 0


# ---------------------------------------------------------------------------
# Pagination, fault injection, and reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pagination_faults_and_reset(make_client: Any) -> None:
    async with make_client("bitbucket") as client:
        hdr = _bearer(await _mint(client, "arjun.mehta"))

        # Paginate through all 45 workspace members with pagelen=15
        seen: list[str] = []
        url: str | None = f"{API}/2.0/workspaces/{WS}/members?pagelen=15"
        pages = 0
        while url:
            resp = await client.get(url, headers=hdr)
            assert resp.status_code == 200
            data = resp.json()
            assert data["pagelen"] == 15
            assert data["size"] == 45
            seen.extend(m["user"]["username"] for m in data["values"])
            url = data.get("next")
            if url:
                assert url.startswith(f"{API}/2.0/workspaces/{WS}/members")
            pages += 1
        assert pages == 3
        assert len(seen) == 45
        assert len(set(seen)) == 45

        # Fault injection returns Bitbucket error envelope
        fault = await client.post(
            f"{API}/_emulator/faults",
            json={"path_pattern": "/2.0/repositories/*", "status": 503, "times": 1},
        )
        assert fault.status_code == 200
        _assert_bb_error(await client.get(f"{API}/2.0/repositories/{WS}", headers=hdr), 503)
        assert (await client.get(f"{API}/2.0/repositories/{WS}", headers=hdr)).status_code == 200

        # Mutate state and verify /_emulator/reset restores clean seed
        c_resp = await client.post(
            f"{API}/2.0/repositories/{WS}",
            headers=hdr,
            json={"name": "ephemeral-repo"},
        )
        assert c_resp.status_code == 201
        assert (
            await client.get(f"{API}/2.0/repositories/{WS}/ephemeral-repo", headers=hdr)
        ).status_code == 200

        reset_resp = await client.post(f"{API}/_emulator/reset")
        assert reset_resp.status_code == 200
        # Re-mint after reset (grants are reset too)
        hdr2 = _bearer(await _mint(client, "arjun.mehta"))
        _assert_bb_error(await client.get(f"{API}/2.0/repositories/{WS}/ephemeral-repo", headers=hdr2), 404)


# ---------------------------------------------------------------------------
# Native MCP server (/_emulator/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_server_tools_resources_prompts_and_acls(make_client: Any) -> None:
    async with make_client("bitbucket") as client:
        # Discovery metadata
        info = (await client.get(f"{API}/_emulator/mcp")).json()
        assert info["available"] is True
        assert info["provider"] == "bitbucket"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert info["officialReference"] is None
        assert info["toolCount"] == 10
        assert info["resourceCount"] == 1
        assert info["promptCount"] == 1

        async def rpc(
            method: str, params: dict[str, Any] | None = None, *, user: str | None = None
        ) -> dict[str, Any]:
            headers = {"X-Emulator-User": user} if user else {}
            r = await client.post(
                f"{API}/_emulator/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            )
            assert r.status_code == 200, r.text
            return r.json()

        # Initialize & list capabilities
        init = await rpc("initialize")
        assert init["result"]["serverInfo"]["provider"] == "bitbucket"
        assert init["result"]["serverInfo"]["matchesOfficial"] is False

        tools = (await rpc("tools/list"))["result"]["tools"]
        tool_names = {t["name"] for t in tools}
        assert tool_names == {
            "get_me",
            "list_workspaces",
            "list_repositories",
            "get_source",
            "list_branches",
            "list_commits",
            "list_pull_requests",
            "create_pull_request",
            "list_issues",
            "create_issue",
        }

        async def call_tool(
            name: str, arguments: dict[str, Any], *, user: str | None = None
        ) -> dict[str, Any]:
            res = (await rpc("tools/call", {"name": name, "arguments": arguments}, user=user))["result"]
            return res

        # 1. get_me
        me_res = await call_tool("get_me", {})
        assert me_res["isError"] is False
        assert json.loads(me_res["content"][0]["text"])["username"] == "arjun.mehta"

        # 2. list_workspaces
        ws_res = json.loads((await call_tool("list_workspaces", {}))["content"][0]["text"])
        assert ws_res["values"][0]["slug"] == WS

        # 3. list_repositories (admin sees 5; maya.chen sees 4 without compliance-vault)
        repos_admin = json.loads((await call_tool("list_repositories", {}))["content"][0]["text"])
        assert repos_admin["size"] == 5

        repos_maya = json.loads(
            (await call_tool("list_repositories", {}, user="maya.chen"))["content"][0]["text"]
        )
        assert repos_maya["size"] == 4
        assert "compliance-vault" not in {r["slug"] for r in repos_maya["values"]}

        # 4. get_source (dir + file + ACL denial for maya.chen on compliance-vault)
        src_dir = json.loads((await call_tool("get_source", {"repo_slug": "platform"}))["content"][0]["text"])
        assert any(e["path"] == "README.md" for e in src_dir["values"])

        src_file = json.loads(
            (
                await call_tool(
                    "get_source", {"repo_slug": "platform", "commit": "main", "path": "src/platform/api.py"}
                )
            )["content"][0]["text"]
        )
        assert "def health()" in src_file["text"]

        denied_src = await call_tool(
            "get_source",
            {"repo_slug": "compliance-vault", "commit": "main", "path": "README.md"},
            user="maya.chen",
        )
        assert denied_src["isError"] is True
        assert "403" in denied_src["content"][0]["text"]

        # 5. list_branches
        br_res = json.loads(
            (await call_tool("list_branches", {"repo_slug": "platform"}))["content"][0]["text"]
        )
        assert "main" in {b["name"] for b in br_res["values"]}

        # 6. list_commits
        cm_res = json.loads(
            (await call_tool("list_commits", {"repo_slug": "platform"}))["content"][0]["text"]
        )
        assert cm_res["size"] >= 2

        # 7. list_pull_requests & 8. create_pull_request
        prs_before = json.loads(
            (await call_tool("list_pull_requests", {"repo_slug": "platform"}))["content"][0]["text"]
        )
        assert prs_before["size"] == 1

        pr_new = json.loads(
            (
                await call_tool(
                    "create_pull_request",
                    {
                        "repo_slug": "platform",
                        "title": "MCP PR from develop",
                        "source_branch": "develop",
                        "destination_branch": "main",
                        "description": "Created via Bitbucket MCP tool.",
                    },
                )
            )["content"][0]["text"]
        )
        assert pr_new["state"] == "OPEN"
        assert pr_new["title"] == "MCP PR from develop"

        # 9. list_issues & 10. create_issue
        iss_before = json.loads(
            (await call_tool("list_issues", {"repo_slug": "platform"}))["content"][0]["text"]
        )
        assert iss_before["size"] == 2

        iss_new = json.loads(
            (
                await call_tool(
                    "create_issue",
                    {
                        "repo_slug": "platform",
                        "title": "MCP created issue",
                        "content": "Details from MCP tool.",
                        "kind": "task",
                        "priority": "minor",
                    },
                )
            )["content"][0]["text"]
        )
        assert iss_new["title"] == "MCP created issue"
        assert iss_new["kind"] == "task"

        # Resource read
        resources = (await rpc("resources/list"))["result"]["resources"]
        assert any(r["uri"] == "emulators://bitbucket/workspace/halcyonadvisory" for r in resources)
        res_data = (await rpc("resources/read", {"uri": "emulators://bitbucket/workspace/halcyonadvisory"}))[
            "result"
        ]
        overview = json.loads(res_data["contents"][0]["text"])
        assert overview["workspace"]["slug"] == WS
        assert len(overview["repositories"]) == 5

        # Prompt get
        prompts = (await rpc("prompts/list"))["result"]["prompts"]
        assert [p["name"] for p in prompts] == ["review_pull_request"]
        prompt_out = (
            await rpc(
                "prompts/get",
                {"name": "review_pull_request", "arguments": {"repo_slug": "platform", "pr_id": "1"}},
            )
        )["result"]
        assert "Add cursor pagination" in prompt_out["messages"][0]["content"]["text"]


@pytest.mark.asyncio
async def test_prefix_mode_pagination_and_push_commit_action(make_hub: Any) -> None:
    hub = make_hub("bitbucket")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway),
        base_url="http://localhost:44080",
    ) as client:
        # Prefix-mode pagination preserves /bitbucket prefix via external_base(request)
        r = await client.get(
            f"/bitbucket/2.0/workspaces/{WS}/members",
            params={"pagelen": 10},
            auth=("arjun.mehta", "bb_app_local"),
        )
        assert r.status_code == 200
        data = r.json()
        assert data["next"].startswith(f"http://localhost:44080/bitbucket/2.0/workspaces/{WS}/members")

        # push_commit action creates a commit & updates source browsing
        push = await client.post(
            "/bitbucket/_emulator/actions/push_commit",
            json={
                "repo": f"{WS}/platform",
                "branch": "main",
                "author": "isabella.rossi",
                "message": "feat: add healthcheck doc",
                "files": {"docs/health.md": "# Health\n\nOK\n"},
            },
        )
        assert push.status_code == 200
        new_hash = push.json()["hash"]
        f_resp = await client.get(
            f"/bitbucket/2.0/repositories/{WS}/platform/src/{new_hash}/docs/health.md",
            auth=("arjun.mehta", "bb_app_local"),
        )
        assert f_resp.status_code == 200
        assert "# Health" in f_resp.text
