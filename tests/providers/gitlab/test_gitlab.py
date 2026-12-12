"""Comprehensive integration tests for the GitLab REST API v4 provider and native MCP server."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request as StarletteRequest
from starlette.responses import JSONResponse as StarletteJSONResponse
from starlette.routing import Route

from emulators.core.hub import EmulatorHub

BASE = "https://gitlab.com"
API_HOST = "https://api.gitlab.com"
PAT_HEADERS = {"PRIVATE-TOKEN": "glpat_halcyon_local"}


async def _mint(client: httpx.AsyncClient, user: str) -> dict[str, str]:
    resp = await client.post(f"{BASE}/_emulator/tokens", json={"user": user})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    assert token.startswith("gloas_")
    return {"Authorization": f"Bearer {token}"}


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# ---------------------------------------------------------------------------
# 1. Authentication (PAT, Bearer, OAuth 2.0 + PKCE + Revoke, Users)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_auth_pat_bearer_and_errors(make_client: Any) -> None:
    async with make_client("gitlab") as client:
        # Missing auth -> 401 GitLab error envelope
        r = await client.get(f"{BASE}/api/v4/user")
        assert r.status_code == 401
        assert r.json() == {"message": "401 Unauthorized"}

        # Invalid token -> 401
        r = await client.get(f"{BASE}/api/v4/user", headers={"PRIVATE-TOKEN": "glpat_wrong"})
        assert r.status_code == 401

        # Default PAT via PRIVATE-TOKEN -> p035 (Arjun Mehta)
        r = await client.get(f"{BASE}/api/v4/user", headers=PAT_HEADERS)
        assert r.status_code == 200
        me = r.json()
        assert me["username"] == "arjun.mehta"
        assert me["email"] == "arjun.mehta@halcyonadvisory.example"
        assert me["is_admin"] is True

        # Same PAT via Authorization: Bearer
        r2 = await client.get(
            f"{API_HOST}/api/v4/user",
            headers={"Authorization": "Bearer glpat_halcyon_local"},
        )
        assert r2.status_code == 200
        assert r2.json()["id"] == me["id"]

        # Users directory & single user lookup
        users_resp = await client.get(f"{BASE}/api/v4/users?search=maya", headers=PAT_HEADERS)
        assert users_resp.status_code == 200
        users = users_resp.json()
        assert len(users) == 1
        assert users[0]["username"] == "maya.chen"

        user_detail = await client.get(f"{BASE}/api/v4/users/{users[0]['id']}", headers=PAT_HEADERS)
        assert user_detail.status_code == 200
        assert user_detail.json()["name"] == "Maya Chen"


@pytest.mark.anyio
async def test_custom_pat_override() -> None:
    hub = EmulatorHub(
        providers=["gitlab"],
        anchor="2026-10-16",
        settings={"gitlab": {"TOKEN": "glpat_custom_override"}},
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        r_old = await client.get(f"{BASE}/api/v4/user", headers=PAT_HEADERS)
        assert r_old.status_code == 401
        r_new = await client.get(f"{BASE}/api/v4/user", headers={"PRIVATE-TOKEN": "glpat_custom_override"})
        assert r_new.status_code == 200
        assert r_new.json()["username"] == "arjun.mehta"


@pytest.mark.anyio
async def test_oauth_pkce_refresh_and_revoke(make_client: Any) -> None:
    async with make_client("gitlab") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{BASE}/oauth/authorize",
            params={
                "client_id": "cli-app",
                "redirect_uri": "https://app.example/callback",
                "response_type": "code",
                "scope": "api read_user",
            },
        )
        assert picker.status_code == 200
        assert "Sign in to GitLab" in picker.text
        assert "maya.chen" in picker.text

        # With login_hint + PKCE S256
        verifier = "gitlab-pkce-verifier-9876543210-abcdef"
        challenge = _pkce_s256(verifier)
        authz = await client.get(
            f"{BASE}/oauth/authorize",
            params={
                "client_id": "cli-app",
                "redirect_uri": "https://app.example/callback",
                "response_type": "code",
                "scope": "api read_user",
                "state": "xyz-state",
                "login_hint": "maya.chen",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlsplit(authz.headers["location"]).query)
        assert qs["state"] == ["xyz-state"]
        code = qs["code"][0]

        # Wrong PKCE verifier fails
        bad = await client.post(
            f"{BASE}/oauth/token",
            data={
                "client_id": "cli-app",
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.example/callback",
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_grant"

        # Valid exchange returns access + refresh token
        tok_resp = await client.post(
            f"{BASE}/oauth/token",
            data={
                "client_id": "cli-app",
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://app.example/callback",
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200
        tokens = tok_resp.json()
        access = tokens["access_token"]
        refresh = tokens["refresh_token"]
        assert access.startswith("gloas_")
        assert refresh.startswith("glrt_")

        me = await client.get(f"{BASE}/api/v4/user", headers={"Authorization": f"Bearer {access}"})
        assert me.status_code == 200
        assert me.json()["username"] == "maya.chen"

        # Refresh token grant rotates tokens
        ref_resp = await client.post(
            f"{BASE}/oauth/token",
            json={"client_id": "cli-app", "grant_type": "refresh_token", "refresh_token": refresh},
        )
        assert ref_resp.status_code == 200
        new_access = ref_resp.json()["access_token"]
        assert new_access != access

        # Revoke new access token -> subsequent API call returns 401
        rev = await client.post(f"{BASE}/oauth/revoke", json={"token": new_access})
        assert rev.status_code == 200
        after_rev = await client.get(f"{BASE}/api/v4/user", headers={"Authorization": f"Bearer {new_access}"})
        assert after_rev.status_code == 401


# ---------------------------------------------------------------------------
# 2. Strict Visibility & Role ACLs (Fail Closed)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_visibility_and_private_fail_closed_acls(make_client: Any) -> None:
    async with make_client("gitlab") as client:
        # Unauthenticated sees ONLY public group & public projects
        anon_groups = (await client.get(f"{BASE}/api/v4/groups")).json()
        assert [g["full_path"] for g in anon_groups] == ["halcyon"]

        anon_projects = (await client.get(f"{BASE}/api/v4/projects")).json()
        assert {p["path_with_namespace"] for p in anon_projects} == {
            "halcyon/platform",
            "halcyon/clinical-lis",
        }
        # Internal & private return 404 to unauthenticated caller
        assert (await client.get(f"{BASE}/api/v4/projects/halcyon%2Fwms-sync")).status_code == 404
        assert (
            await client.get(f"{BASE}/api/v4/projects/compliance-private%2Faudit-vault")
        ).status_code == 404
        assert (await client.get(f"{BASE}/api/v4/groups/compliance-private")).status_code == 404

        # Delegated non-member (p018 Maya Chen): sees public + internal, NEVER private
        maya_hdr = await _mint(client, "p018")
        maya_groups = (await client.get(f"{BASE}/api/v4/groups", headers=maya_hdr)).json()
        assert "compliance-private" not in {g["full_path"] for g in maya_groups}
        assert "halcyon" in {g["full_path"] for g in maya_groups}
        assert "it" in {g["full_path"] for g in maya_groups}

        maya_projects = (await client.get(f"{BASE}/api/v4/projects", headers=maya_hdr)).json()
        maya_paths = {p["path_with_namespace"] for p in maya_projects}
        assert "halcyon/wms-sync" in maya_paths
        assert "compliance-private/audit-vault" not in maya_paths

        # Every private group & project sub-endpoint MUST fail closed with 404 for non-members
        private_urls = [
            f"{BASE}/api/v4/groups/compliance-private",
            f"{BASE}/api/v4/groups/compliance-private/members",
            f"{BASE}/api/v4/groups/compliance-private/members/all",
            f"{BASE}/api/v4/groups/compliance-private/projects",
            f"{BASE}/api/v4/projects/compliance-private%2Faudit-vault",
            f"{BASE}/api/v4/projects/1005",
            f"{BASE}/api/v4/projects/1005/members",
            f"{BASE}/api/v4/projects/1005/members/all",
            f"{BASE}/api/v4/projects/1005/repository/branches",
            f"{BASE}/api/v4/projects/1005/repository/tree",
            f"{BASE}/api/v4/projects/1005/repository/files/README.md?ref=main",
            f"{BASE}/api/v4/projects/1005/repository/files/README.md/raw?ref=main",
            f"{BASE}/api/v4/projects/1005/repository/commits",
            f"{BASE}/api/v4/projects/1005/issues",
            f"{BASE}/api/v4/projects/1005/issues/1",
            f"{BASE}/api/v4/projects/1005/merge_requests",
            f"{BASE}/api/v4/projects/1005/merge_requests/1",
            f"{BASE}/api/v4/projects/1005/wikis",
            f"{BASE}/api/v4/projects/1005/wikis/home",
            f"{BASE}/api/v4/projects/1005/hooks",
        ]
        for url in private_urls:
            resp = await client.get(url, headers=maya_hdr)
            assert resp.status_code == 404, f"Expected 404 for non-member on {url}, got {resp.status_code}"

        # Search across all scopes MUST NOT leak private canary data to non-members
        for scope in ("projects", "issues", "merge_requests", "blobs"):
            sr = await client.get(
                f"{BASE}/api/v4/search",
                params={"scope": scope, "search": "SOC2-VAULT-TOKEN-CANARY"},
                headers=maya_hdr,
            )
            assert sr.status_code == 200
            assert sr.json() == [], f"Private data leaked in scope={scope}!"

        # Owner (PAT / p035) CAN see private project and canary in search
        for scope in ("issues", "merge_requests", "blobs"):
            sr_admin = await client.get(
                f"{BASE}/api/v4/search",
                params={"scope": scope, "search": "SOC2-VAULT-TOKEN-CANARY"},
                headers=PAT_HEADERS,
            )
            assert sr_admin.status_code == 200
            assert len(sr_admin.json()) >= 1


@pytest.mark.anyio
async def test_role_access_levels_on_private_project(make_client: Any) -> None:
    async with make_client("gitlab") as client:
        # Direct members vs inherited (/members vs /members/all) on compliance-private/audit-vault (1005)
        direct = (await client.get(f"{BASE}/api/v4/projects/1005/members", headers=PAT_HEADERS)).json()
        all_m = (await client.get(f"{BASE}/api/v4/projects/1005/members/all", headers=PAT_HEADERS)).json()
        assert {m["username"] for m in direct} == {"arjun.mehta", "kwame.asante"}
        assert {m["username"]: m["access_level"] for m in all_m} == {
            "arjun.mehta": 50,
            "kwame.asante": 40,
            "daniel.kowalski": 30,
            "eleanor.whitfield": 20,
            "sofia.alvarez": 10,
        }

        # Guest (p005, level 10): can view project & issues, blocked (403) on repo/MRs/wikis/hooks
        guest_hdr = await _mint(client, "p005")
        assert (await client.get(f"{BASE}/api/v4/projects/1005", headers=guest_hdr)).status_code == 200
        assert (await client.get(f"{BASE}/api/v4/projects/1005/issues", headers=guest_hdr)).status_code == 200
        assert (
            await client.get(f"{BASE}/api/v4/projects/1005/repository/tree", headers=guest_hdr)
        ).status_code == 403
        assert (
            await client.get(f"{BASE}/api/v4/projects/1005/merge_requests", headers=guest_hdr)
        ).status_code == 403
        assert (await client.get(f"{BASE}/api/v4/projects/1005/wikis", headers=guest_hdr)).status_code == 403
        assert (await client.get(f"{BASE}/api/v4/projects/1005/hooks", headers=guest_hdr)).status_code == 403

        # Reporter (p001, level 20): can read tree/files/MRs/wikis, blocked (403) on creating wiki/MR/hooks
        rep_hdr = await _mint(client, "p001")
        assert (
            await client.get(f"{BASE}/api/v4/projects/1005/repository/tree", headers=rep_hdr)
        ).status_code == 200
        assert (
            await client.get(f"{BASE}/api/v4/projects/1005/merge_requests", headers=rep_hdr)
        ).status_code == 200
        assert (
            await client.post(
                f"{BASE}/api/v4/projects/1005/wikis",
                json={"title": "Blocked", "content": "nope"},
                headers=rep_hdr,
            )
        ).status_code == 403

        # Developer (p004, level 30): can create wiki, blocked (403) on managing hooks
        dev_hdr = await _mint(client, "p004")
        w_ok = await client.post(
            f"{BASE}/api/v4/projects/1005/wikis",
            json={"title": "Audit Checklist", "content": "# Checklist\n- Verify keys"},
            headers=dev_hdr,
        )
        assert w_ok.status_code == 201
        assert (await client.get(f"{BASE}/api/v4/projects/1005/hooks", headers=dev_hdr)).status_code == 403

        # Maintainer (p037, level 40): can manage hooks
        mnt_hdr = await _mint(client, "p037")
        assert (await client.get(f"{BASE}/api/v4/projects/1005/hooks", headers=mnt_hdr)).status_code == 200


# ---------------------------------------------------------------------------
# 3. Groups, Projects, Encoded Paths, Prefix Mode, Repository Tree/Files/Commits
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_groups_projects_and_repository_operations(make_client: Any) -> None:
    async with make_client("gitlab") as client:
        # URL-encoded project path matches numeric ID
        p_enc = await client.get(f"{BASE}/api/v4/projects/halcyon%2Fplatform", headers=PAT_HEADERS)
        p_num = await client.get(f"{BASE}/api/v4/projects/1001", headers=PAT_HEADERS)
        assert p_enc.status_code == 200
        assert p_enc.json()["id"] == p_num.json()["id"] == 1001

        # Gateway prefix mode also handles %2F project paths
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.hub.gateway)) as gw_client:
            p_pref = await gw_client.get(
                "http://localhost:44080/gitlab/api/v4/projects/halcyon%2Fplatform", headers=PAT_HEADERS
            )
            assert p_pref.status_code == 200
            assert p_pref.json()["path_with_namespace"] == "halcyon/platform"

        # Group projects
        gp = await client.get(f"{BASE}/api/v4/groups/halcyon/projects", headers=PAT_HEADERS)
        assert gp.status_code == 200
        assert len(gp.json()) == 4

        # Create group & project
        cg = await client.post(
            f"{BASE}/api/v4/groups",
            json={"name": "Analytics Lab", "path": "analytics-lab", "visibility": "private"},
            headers=PAT_HEADERS,
        )
        assert cg.status_code == 201
        gid = cg.json()["id"]

        cp = await client.post(
            f"{BASE}/api/v4/projects",
            json={
                "name": "forecasting",
                "namespace_id": gid,
                "visibility": "private",
                "initialize_with_readme": True,
            },
            headers=PAT_HEADERS,
        )
        assert cp.status_code == 201
        assert cp.json()["path_with_namespace"] == "analytics-lab/forecasting"

        # Branches
        br = await client.get(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/branches", headers=PAT_HEADERS
        )
        assert br.status_code == 200
        bnames = {b["name"] for b in br.json()}
        assert {"main", "develop", "feat/rate-limit-metrics"} <= bnames

        # Tree (non-recursive vs recursive)
        tree_root = (
            await client.get(
                f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/tree",
                params={"ref": "main"},
                headers=PAT_HEADERS,
            )
        ).json()
        assert any(e["type"] == "tree" and e["name"] == "src" for e in tree_root)
        assert any(e["type"] == "blob" and e["path"] == "README.md" for e in tree_root)

        tree_rec = (
            await client.get(
                f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/tree",
                params={"ref": "main", "recursive": "true"},
                headers=PAT_HEADERS,
            )
        ).json()
        assert any(e["path"] == "src/halcyon/api.py" and e["type"] == "blob" for e in tree_rec)

        # File metadata (base64) + raw file bytes with URL-encoded path
        f_json = await client.get(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/files/src%2Fhalcyon%2Fapi.py",
            params={"ref": "main"},
            headers=PAT_HEADERS,
        )
        assert f_json.status_code == 200
        fdata = f_json.json()
        assert fdata["file_name"] == "api.py"
        assert fdata["file_path"] == "src/halcyon/api.py"
        assert fdata["encoding"] == "base64"
        decoded = base64.b64decode(fdata["content"]).decode("utf-8")
        assert "def health()" in decoded

        f_raw = await client.get(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/files/src%2Fhalcyon%2Fapi.py/raw",
            params={"ref": "main"},
            headers=PAT_HEADERS,
        )
        assert f_raw.status_code == 200
        assert f_raw.text == decoded
        assert f_raw.headers["X-Gitlab-File-Path"] == "src/halcyon/api.py"
        assert f_raw.headers["X-Gitlab-Blob-Id"] == fdata["blob_id"]

        # Commits
        commits = await client.get(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/commits",
            params={"ref_name": "feat/rate-limit-metrics"},
            headers=PAT_HEADERS,
        )
        assert commits.status_code == 200
        clist = commits.json()
        assert len(clist) >= 3
        assert "rate-limit" in clist[0]["message"].lower()


# ---------------------------------------------------------------------------
# 4. Issues, Merge Requests, Notes/Discussions, Wikis, Webhooks
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_issues_mrs_discussions_wikis_and_webhooks(make_client: Any) -> None:
    received: list[dict[str, Any]] = []

    async def webhook_receiver(request: StarletteRequest) -> StarletteJSONResponse:
        received.append(
            {
                "event": request.headers.get("x-gitlab-event"),
                "token": request.headers.get("x-gitlab-token"),
                "body": await request.json(),
            }
        )
        return StarletteJSONResponse({"ok": True})

    receiver_app = Starlette(routes=[Route("/hook", webhook_receiver, methods=["POST"])])

    async with make_client("gitlab") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver_app)

        # Register project hook (token must NOT be returned in response)
        hook_resp = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/hooks",
            json={
                "url": "https://hooks.example/hook",
                "token": "gl-wh-secret-999",
                "push_events": True,
                "issues_events": True,
                "merge_requests_events": True,
                "note_events": True,
                "wiki_page_events": True,
            },
            headers=PAT_HEADERS,
        )
        assert hook_resp.status_code == 201
        hook = hook_resp.json()
        assert "token" not in hook
        hook_id = hook["id"]

        # Create, update, comment, and start discussion on an issue
        ci = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues",
            json={
                "title": "Add OpenTelemetry trace propagation",
                "description": "Propagate W3C traceparent headers across workers.",
                "labels": ["observability", "enhancement"],
            },
            headers=PAT_HEADERS,
        )
        assert ci.status_code == 201
        iid = ci.json()["iid"]

        ui = await client.put(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues/{iid}",
            json={"state_event": "close", "add_labels": "done"},
            headers=PAT_HEADERS,
        )
        assert ui.status_code == 200
        assert ui.json()["state"] == "closed"
        assert "done" in ui.json()["labels"]

        note = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues/{iid}/notes",
            json={"body": "Verified in staging."},
            headers=PAT_HEADERS,
        )
        assert note.status_code == 201

        disc = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues/{iid}/discussions",
            json={"body": "Should we also sample 10% in prod?"},
            headers=PAT_HEADERS,
        )
        assert disc.status_code == 201
        disc_id = disc.json()["id"]

        reply = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues/{iid}/discussions/{disc_id}/notes",
            json={"body": "Yes, 10% head-based sampling."},
            headers=PAT_HEADERS,
        )
        assert reply.status_code == 201

        discs = (
            await client.get(
                f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues/{iid}/discussions",
                headers=PAT_HEADERS,
            )
        ).json()
        matching = [d for d in discs if d["id"] == disc_id]
        assert len(matching) == 1
        assert len(matching[0]["notes"]) == 2

        # Open a new MR, add note & discussion, test stale SHA 409, then merge MR !1
        mr1 = (
            await client.get(
                f"{BASE}/api/v4/projects/halcyon%2Fplatform/merge_requests/1", headers=PAT_HEADERS
            )
        ).json()
        assert mr1["state"] == "opened"

        mr_note = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/merge_requests/1/notes",
            json={"body": "LGTM!"},
            headers=PAT_HEADERS,
        )
        assert mr_note.status_code == 201

        stale = await client.put(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/merge_requests/1/merge",
            json={"sha": "0" * 40},
            headers=PAT_HEADERS,
        )
        assert stale.status_code == 409

        merged = await client.put(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/merge_requests/1/merge",
            json={"sha": mr1["sha"], "should_remove_source_branch": True},
            headers=PAT_HEADERS,
        )
        assert merged.status_code == 200
        assert merged.json()["state"] == "merged"
        assert merged.json()["merge_commit_sha"]

        # Merged file from feat/rate-limit-metrics is now on main!
        merged_file = await client.get(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/repository/files/src%2Fhalcyon%2Fmetrics.py/raw",
            params={"ref": "main"},
            headers=PAT_HEADERS,
        )
        assert merged_file.status_code == 200
        assert "record_rate_limit" in merged_file.text

        # Merging again -> 405
        again = await client.put(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/merge_requests/1/merge",
            headers=PAT_HEADERS,
        )
        assert again.status_code == 405

        # Wiki CRUD (including nested slug)
        wikis_no_content = (
            await client.get(f"{BASE}/api/v4/projects/halcyon%2Fplatform/wikis", headers=PAT_HEADERS)
        ).json()
        assert len(wikis_no_content) == 2
        assert "content" not in wikis_no_content[0]

        nested_wiki = await client.get(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/wikis/architecture%2Foverview",
            headers=PAT_HEADERS,
        )
        assert nested_wiki.status_code == 200
        assert "PostgreSQL" in nested_wiki.json()["content"]

        cw = await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/wikis",
            json={"title": "Release Runbook", "content": "# Releases\n1. Tag v1.3.0"},
            headers=PAT_HEADERS,
        )
        assert cw.status_code == 201
        wslug = cw.json()["slug"]

        uw = await client.put(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/wikis/{wslug}",
            json={"content": "# Releases\n1. Tag v1.4.0"},
            headers=PAT_HEADERS,
        )
        assert uw.status_code == 200
        assert "v1.4.0" in uw.json()["content"]

        dw = await client.delete(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/wikis/{wslug}", headers=PAT_HEADERS
        )
        assert dw.status_code == 204

        # Simulator action push_commit emits Push Hook
        push_res = await client.post(
            f"{BASE}/_emulator/actions/push_commit",
            json={
                "project": "halcyon/platform",
                "branch": "main",
                "author": "p038",
                "message": "chore: add changelog",
                "files": {"CHANGELOG.md": "# Changelog\n- v1.2.1\n"},
            },
        )
        assert push_res.status_code == 200

        # Verify webhooks delivered with exact X-Gitlab-Token & X-Gitlab-Event headers
        events = {item["event"] for item in received}
        assert {"Issue Hook", "Note Hook", "Merge Request Hook", "Push Hook", "Wiki Page Hook"} <= events
        assert all(item["token"] == "gl-wh-secret-999" for item in received)

        # Delete webhook
        del_h = await client.delete(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/hooks/{hook_id}", headers=PAT_HEADERS
        )
        assert del_h.status_code == 204


# ---------------------------------------------------------------------------
# 5. Pagination Headers, Faults, Reset, and Seed Speed
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_pagination_faults_reset_and_seed_speed(make_client: Any) -> None:
    t0 = time.perf_counter()
    hub = EmulatorHub(providers=["gitlab"], anchor="2026-10-16")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.3, f"GitLab seed took {elapsed:.3f}s (expected < 0.3s)"
    assert len(hub.contexts["gitlab"].store["users"]) == 45

    async with make_client("gitlab") as client:
        # Pagination headers
        p1 = await client.get(
            f"{BASE}/api/v4/projects", params={"per_page": 2, "page": 1}, headers=PAT_HEADERS
        )
        assert p1.status_code == 200
        assert len(p1.json()) == 2
        assert p1.headers["X-Page"] == "1"
        assert p1.headers["X-Per-Page"] == "2"
        assert int(p1.headers["X-Total"]) == 6
        assert p1.headers["X-Total-Pages"] == "3"
        assert p1.headers["X-Next-Page"] == "2"
        assert p1.headers["X-Prev-Page"] == ""
        assert 'rel="next"' in p1.headers["Link"]
        assert "https://gitlab.com/api/v4/projects" in p1.headers["Link"]

        # Fault injection uses GitLab {"message": ...} envelope
        await client.post(
            f"{BASE}/_emulator/faults",
            json={"method": "GET", "path": "/api/v4/projects", "status": 429, "times": 1},
        )
        faulted = await client.get(f"{BASE}/api/v4/projects", headers=PAT_HEADERS)
        assert faulted.status_code == 429
        assert "message" in faulted.json()
        assert "Retry-After" in faulted.headers

        # Reset restores state
        await client.post(
            f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues",
            json={"title": "Ephemeral issue"},
            headers=PAT_HEADERS,
        )
        assert (
            len(
                (
                    await client.get(f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues", headers=PAT_HEADERS)
                ).json()
            )
            == 4
        )
        rst = await client.post(f"{BASE}/_emulator/reset")
        assert rst.status_code == 200
        assert (
            len(
                (
                    await client.get(f"{BASE}/api/v4/projects/halcyon%2Fplatform/issues", headers=PAT_HEADERS)
                ).json()
            )
            == 3
        )


# ---------------------------------------------------------------------------
# 6. Native MCP Server (/_emulator/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_gitlab_mcp_server_tools_resources_prompts_and_acls(make_client: Any) -> None:
    async with make_client("gitlab") as client:
        # Discovery metadata
        info_resp = await client.get(f"{BASE}/_emulator/mcp")
        assert info_resp.status_code == 200
        info = info_resp.json()
        assert info["available"] is True
        assert info["provider"] == "gitlab"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"
        assert info["officialReference"] is None
        assert info["toolCount"] >= 10
        expected_tools = {
            "list_groups",
            "list_projects",
            "get_project_tree",
            "get_file_contents",
            "list_issues",
            "create_issue",
            "list_merge_requests",
            "create_merge_request",
            "list_wiki_pages",
            "search_gitlab",
        }
        assert expected_tools <= set(info["tools"])

        async def rpc(
            method: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None
        ) -> dict[str, Any]:
            r = await client.post(
                f"{BASE}/_emulator/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers=headers or {},
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert "error" not in body, body
            return body["result"]

        # initialize
        init = await rpc("initialize")
        assert init["serverInfo"]["matchesOfficial"] is False
        assert init["serverInfo"]["officialStatus"] == "custom-full"

        # resources/list + resources/read
        res_list = await rpc("resources/list")
        uris = {r["uri"] for r in res_list["resources"]}
        assert "gitlab://projects" in uris
        res_read = await rpc("resources/read", {"uri": "gitlab://projects"})
        proj_summary = json.loads(res_read["contents"][0]["text"])
        assert proj_summary["count"] == 6

        # prompts/list + prompts/get
        prompts = await rpc("prompts/list")
        assert any(p["name"] == "review_project_activity" for p in prompts["prompts"])
        prompt_out = await rpc(
            "prompts/get",
            {"name": "review_project_activity", "arguments": {"project_id": "halcyon/platform"}},
        )
        assert "halcyon/platform" in prompt_out["messages"][0]["content"]["text"]

        # Call MCP tools
        async def call_tool(
            name: str, arguments: dict[str, Any], headers: dict[str, str] | None = None
        ) -> Any:
            res = await rpc("tools/call", {"name": name, "arguments": arguments}, headers=headers)
            assert res["isError"] is False, res
            return json.loads(res["content"][0]["text"])

        groups = await call_tool("list_groups", {})
        assert any(g["full_path"] == "compliance-private" for g in groups)

        projects = await call_tool("list_projects", {"group_id": "halcyon"})
        assert len(projects) == 4

        tree = await call_tool("get_project_tree", {"project_id": "halcyon/platform", "recursive": True})
        assert any(item["path"] == "src/halcyon/api.py" for item in tree)

        f = await call_tool(
            "get_file_contents", {"project_id": "halcyon/platform", "file_path": "src/halcyon/api.py"}
        )
        assert "def health()" in f["decoded_content"]

        created_issue = await call_tool(
            "create_issue",
            {"project_id": "halcyon/platform", "title": "MCP-created issue", "labels": ["mcp"]},
        )
        assert created_issue["title"] == "MCP-created issue"

        issues = await call_tool("list_issues", {"project_id": "halcyon/platform", "labels": ["mcp"]})
        assert len(issues) == 1

        created_mr = await call_tool(
            "create_merge_request",
            {
                "project_id": "halcyon/platform",
                "source_branch": "develop",
                "target_branch": "main",
                "title": "MCP-created MR",
            },
        )
        assert created_mr["title"] == "MCP-created MR"

        mrs = await call_tool("list_merge_requests", {"project_id": "halcyon/platform", "state": "opened"})
        assert any(m["title"] == "MCP-created MR" for m in mrs)

        wikis = await call_tool("list_wiki_pages", {"project_id": "halcyon/platform", "with_content": True})
        assert len(wikis) == 2
        assert "content" in wikis[0]

        search_admin = await call_tool(
            "search_gitlab", {"scope": "blobs", "search": "SOC2-VAULT-TOKEN-CANARY"}
        )
        assert len(search_admin) >= 1

        # Delegated MCP user (p018 Maya Chen) MUST NOT see private vault via MCP!
        search_maya = await call_tool(
            "search_gitlab",
            {"scope": "blobs", "search": "SOC2-VAULT-TOKEN-CANARY"},
            headers={"X-Emulator-User": "p018"},
        )
        assert search_maya == []

        maya_projs = await call_tool("list_projects", {}, headers={"X-Emulator-User": "p018"})
        assert "compliance-private/audit-vault" not in {p["path_with_namespace"] for p in maya_projs}
