"""End-to-end HTTP and MCP contract tests for the Figma REST API v1 emulator."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

API = "https://api.figma.com"
WEB = "https://www.figma.com"
PAT_HEADERS = {"X-Figma-Token": "figd_halcyon_local"}


def _pkce_pair(verifier: str) -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def _seed_ids(hub: EmulatorHub) -> dict[str, Any]:
    store = hub.contexts["figma"].store
    teams = {t["name"]: t for t in store["teams"]}
    projects = {p["name"]: p for p in store["projects"]}
    files = {f["slug"]: f for f in store["files"]}
    return {"teams": teams, "projects": projects, "files": files}


async def _mcp_call(
    client: httpx.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = await client.post(
        f"{API}/_emulator/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Authentication, PAT, env override, Bearer tokens, and OAuth 2.0 + PKCE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_pat_bearer_and_errors(make_client: Any) -> None:
    async with make_client("figma") as client:
        # Missing token -> Figma 403 envelope
        r_missing = await client.get(f"{API}/v1/me")
        assert r_missing.status_code == 403
        assert r_missing.json() == {"status": 403, "err": "Invalid token"}

        # Invalid PAT -> 403
        r_bad_pat = await client.get(f"{API}/v1/me", headers={"X-Figma-Token": "figd_wrong"})
        assert r_bad_pat.status_code == 403
        assert r_bad_pat.json() == {"status": 403, "err": "Invalid token"}

        # Invalid Bearer -> 403
        r_bad_bearer = await client.get(f"{API}/v1/me", headers=bearer("figu_nope"))
        assert r_bad_bearer.status_code == 403
        assert r_bad_bearer.json() == {"status": 403, "err": "Invalid token"}

        # Default PAT -> admin user Arjun Mehta
        r_pat = await client.get(f"{API}/v1/me", headers=PAT_HEADERS)
        assert r_pat.status_code == 200
        me = r_pat.json()
        assert set(me) == {"id", "handle", "img_url", "email"}
        assert me["email"] == "arjun.mehta@halcyonadvisory.example"
        assert me["handle"] == "Arjun Mehta"
        assert me["img_url"].startswith("https://www.figma.com/avatars/")

        # Minted Bearer token for Maya Chen
        maya_tok = await mint(client, API, user="p018")
        r_maya = await client.get(f"{API}/v1/me", headers=bearer(maya_tok))
        assert r_maya.status_code == 200
        assert r_maya.json()["email"] == "maya.chen@halcyonadvisory.example"
        assert r_maya.json()["handle"] == "Maya Chen"


@pytest.mark.asyncio
async def test_pat_override_via_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_FIGMA_TOKEN", "figd_custom_secret_token")
    hub = EmulatorHub(providers=["figma"], anchor="2026-10-16", webhook_mode="sync")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        assert (await client.get(f"{API}/v1/me", headers=PAT_HEADERS)).status_code == 403
        ok = await client.get(f"{API}/v1/me", headers={"X-Figma-Token": "figd_custom_secret_token"})
        assert ok.status_code == 200
        assert ok.json()["email"] == "arjun.mehta@halcyonadvisory.example"


@pytest.mark.asyncio
async def test_oauth_pkce_exchange_and_refresh(make_client: Any) -> None:
    async with make_client("figma") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{WEB}/oauth",
            params={
                "client_id": "figma-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/callback",
                "scope": "file_content:read,file_comments:write",
                "state": "st-123",
                "response_type": "code",
            },
        )
        assert picker.status_code == 200
        assert "text/html" in picker.headers["content-type"]
        assert "maya.chen@halcyonadvisory.example" in picker.text

        # With login_hint + PKCE S256 -> 302 redirect with code & state
        verifier, challenge = _pkce_pair("halcyon-figma-pkce-verifier-0123456789abcdef")
        authz = await client.get(
            f"{WEB}/oauth",
            params={
                "client_id": "figma-halcyon-app",
                "redirect_uri": "https://app.halcyonadvisory.example/callback",
                "scope": "file_content:read file_comments:write",
                "state": "st-pkce-99",
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": "maya.chen@halcyonadvisory.example",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlsplit(authz.headers["location"]).query)
        assert qs["state"] == ["st-pkce-99"]
        code = qs["code"][0]

        # Wrong PKCE verifier -> rejected
        bad_pkce = await client.post(
            f"{API}/v1/oauth/token",
            data={
                "client_id": "figma-halcyon-app",
                "client_secret": "figma-halcyon-secret",
                "redirect_uri": "https://app.halcyonadvisory.example/callback",
                "code": code,
                "grant_type": "authorization_code",
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_pkce.status_code == 400

        # Valid exchange on /api/oauth/token with HTTP Basic Auth
        tok_resp = await client.post(
            f"{API}/api/oauth/token",
            auth=("figma-halcyon-app", "figma-halcyon-secret"),
            data={
                "redirect_uri": "https://app.halcyonadvisory.example/callback",
                "code": code,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200, tok_resp.text
        tok_data = tok_resp.json()
        assert tok_data["access_token"].startswith("figu_")
        assert tok_data["refresh_token"].startswith("figr_")
        assert tok_data["user_id_string"]
        assert tok_data["expires_in"] == 7_776_000

        # Code is single-use
        replay = await client.post(
            f"{API}/v1/oauth/token",
            auth=("figma-halcyon-app", "figma-halcyon-secret"),
            data={
                "redirect_uri": "https://app.halcyonadvisory.example/callback",
                "code": code,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
        )
        assert replay.status_code == 400

        # Access token works on /v1/me
        me = await client.get(f"{API}/v1/me", headers=bearer(tok_data["access_token"]))
        assert me.status_code == 200
        assert me.json()["email"] == "maya.chen@halcyonadvisory.example"

        # Refresh on /v1/oauth/refresh and /api/oauth/refresh
        for refresh_path in ("/v1/oauth/refresh", "/api/oauth/refresh"):
            ref = await client.post(
                f"{API}{refresh_path}",
                auth=("figma-halcyon-app", "figma-halcyon-secret"),
                data={"refresh_token": tok_data["refresh_token"]},
            )
            assert ref.status_code == 200, ref.text
            ref_tok = ref.json()["access_token"]
            assert ref_tok != tok_data["access_token"]
            check = await client.get(f"{API}/v1/me", headers=bearer(ref_tok))
            assert check.status_code == 200
            assert check.json()["email"] == "maya.chen@halcyonadvisory.example"


# ---------------------------------------------------------------------------
# 2. Seeding Determinism & Performance
# ---------------------------------------------------------------------------


def test_deterministic_seeding_and_speed() -> None:
    t0 = time.perf_counter()
    hub1 = EmulatorHub(providers=["figma"], anchor="2026-10-16")
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.5  # includes world + hub init; figma seed itself is < 0.05s

    t1 = time.perf_counter()
    hub1.reset("figma")
    assert (time.perf_counter() - t1) < 0.3

    hub2 = EmulatorHub(providers=["figma"], anchor="2026-10-16")
    s1 = hub1.contexts["figma"].store
    s2 = hub2.contexts["figma"].store
    assert len(s1["teams"]) == 3
    assert len(s1["projects"]) == 6
    assert len(s1["files"]) == 10
    assert s1["teams"].ids() == s2["teams"].ids()
    assert s1["projects"].ids() == s2["projects"].ids()
    assert s1["files"].ids() == s2["files"].ids()


# ---------------------------------------------------------------------------
# 3. Fail-Closed Team, Project & File ACL Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_team_project_file_acl_fail_closed(make_client: Any) -> None:
    async with make_client("figma") as client:
        ids = _seed_ids(client.hub)
        design_team = ids["teams"]["Halcyon Design Systems"]
        exec_team = ids["teams"]["Executive Confidential"]
        core_proj = ids["projects"]["Core UI Foundations"]
        board_proj = ids["projects"]["Board & Partner Decks"]
        rebrand_proj = ids["projects"]["Executive Brand Redesign"]
        tokens_file = ids["files"]["halcyon-design-tokens-v2"]
        strategy_file = ids["files"]["fy2026-annual-strategy-deck"]
        rebrand_file = ids["files"]["halcyon-2027-rebrand-concept"]

        # Aisha Bello (p007, Audit) is NOT a member of Halcyon Design Systems or Executive Confidential.
        audit_tok = await mint(client, API, user="p007")
        audit_hdr = bearer(audit_tok)
        for path in (
            f"/v1/teams/{design_team['id']}/projects",
            f"/v1/teams/{exec_team['id']}/projects",
            f"/v1/projects/{core_proj['id']}/files",
            f"/v1/files/{tokens_file['key']}",
            f"/v1/files/{tokens_file['key']}/nodes?ids=1:2",
            f"/v1/files/{tokens_file['key']}/meta",
            f"/v1/files/{tokens_file['key']}/comments",
            f"/v1/files/{tokens_file['key']}/versions",
        ):
            r = await client.get(f"{API}{path}", headers=audit_hdr)
            assert r.status_code == 403, f"Expected 403 for p007 on {path}, got {r.status_code}"
            assert r.json()["status"] == 403

        r_post = await client.post(
            f"{API}/v1/files/{tokens_file['key']}/comments",
            headers=audit_hdr,
            json={"message": "Should be denied"},
        )
        assert r_post.status_code == 403

        # Maya Chen (p018) IS in Executive Confidential team, but:
        # - NOT in restricted project 'Executive Brand Redesign'
        # - NOT in file-level restricted 'FY2026 Annual Strategy Deck'
        maya_tok = await mint(client, API, user="p018")
        maya_hdr = bearer(maya_tok)

        team_projs = await client.get(f"{API}/v1/teams/{exec_team['id']}/projects", headers=maya_hdr)
        assert team_projs.status_code == 200
        proj_names = [p["name"] for p in team_projs.json()["projects"]]
        assert "Board & Partner Decks" in proj_names
        assert "Executive Brand Redesign" not in proj_names

        # Direct access to restricted project & its file -> 403
        for path in (
            f"/v1/projects/{rebrand_proj['id']}/files",
            f"/v1/files/{rebrand_file['key']}",
            f"/v1/files/{rebrand_file['key']}/comments",
            f"/v1/files/{rebrand_file['key']}/versions",
        ):
            assert (await client.get(f"{API}{path}", headers=maya_hdr)).status_code == 403

        # Project 'Board & Partner Decks' is visible to Maya, but omits file-level restricted strategy deck
        board_files = await client.get(f"{API}/v1/projects/{board_proj['id']}/files", headers=maya_hdr)
        assert board_files.status_code == 200
        assert all(f["key"] != strategy_file["key"] for f in board_files.json()["files"])
        assert (
            await client.get(f"{API}/v1/files/{strategy_file['key']}", headers=maya_hdr)
        ).status_code == 403

        # CEO Eleanor Whitfield (p001) & Admin PAT CAN access both restricted project and restricted file!
        ceo_tok = await mint(client, API, user="p001")
        for hdr in (bearer(ceo_tok), PAT_HEADERS):
            exec_projs = await client.get(f"{API}/v1/teams/{exec_team['id']}/projects", headers=hdr)
            assert exec_projs.status_code == 200
            names = [p["name"] for p in exec_projs.json()["projects"]]
            assert "Executive Brand Redesign" in names
            assert (await client.get(f"{API}/v1/files/{rebrand_file['key']}", headers=hdr)).status_code == 200
            assert (
                await client.get(f"{API}/v1/files/{strategy_file['key']}", headers=hdr)
            ).status_code == 200


# ---------------------------------------------------------------------------
# 4. Files, Document Node Tree, ?depth=, /nodes, /meta, /images
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_files_document_tree_depth_nodes_and_meta(make_client: Any) -> None:
    async with make_client("figma") as client:
        ids = _seed_ids(client.hub)
        design_team = ids["teams"]["Halcyon Design Systems"]
        core_proj = ids["projects"]["Core UI Foundations"]
        tokens_file = ids["files"]["halcyon-design-tokens-v2"]
        fkey = tokens_file["key"]

        # Teams -> Projects -> Files traversal
        projs = (await client.get(f"{API}/v1/teams/{design_team['id']}/projects", headers=PAT_HEADERS)).json()
        assert projs["name"] == "Halcyon Design Systems"
        assert len(projs["projects"]) == 2

        pfiles = (await client.get(f"{API}/v1/projects/{core_proj['id']}/files", headers=PAT_HEADERS)).json()
        assert pfiles["name"] == "Core UI Foundations"
        assert any(
            f["key"] == fkey and "thumbnail_url" in f and "last_modified" in f for f in pfiles["files"]
        )

        # Full file fetch
        full = (await client.get(f"{API}/v1/files/{fkey}", headers=PAT_HEADERS)).json()
        assert full["name"] == "Halcyon Design Tokens v2"
        assert full["schemaVersion"] == 0
        assert full["document"]["type"] == "DOCUMENT"
        assert full["components"]
        assert full["styles"]

        # Verify DOCUMENT -> CANVAS -> FRAME -> TEXT/COMPONENT/VECTOR structure
        canvas = full["document"]["children"][0]
        assert canvas["type"] == "CANVAS"
        frame = canvas["children"][0]
        assert frame["type"] == "FRAME"
        child_types = {child["type"] for child in frame["children"]}
        assert {"TEXT", "COMPONENT", "VECTOR"}.issubset(child_types)
        text_node = next(c for c in frame["children"] if c["type"] == "TEXT")
        assert "Halcyon Advisory Group" in text_node["characters"]
        assert text_node["style"]["fontFamily"] == "Inter"
        assert text_node["style"]["fontSize"] == 32.0

        # ?depth=1 returns CANVAS nodes with children stripped
        d1 = (await client.get(f"{API}/v1/files/{fkey}", params={"depth": 1}, headers=PAT_HEADERS)).json()
        assert d1["document"]["children"][0]["type"] == "CANVAS"
        assert d1["document"]["children"][0]["children"] == []

        # ?depth=2 returns FRAME nodes with children stripped
        d2 = (await client.get(f"{API}/v1/files/{fkey}", params={"depth": 2}, headers=PAT_HEADERS)).json()
        assert d2["document"]["children"][0]["children"][0]["type"] == "FRAME"
        assert d2["document"]["children"][0]["children"][0]["children"] == []

        # Invalid depth -> 400
        bad_depth = await client.get(f"{API}/v1/files/{fkey}", params={"depth": 0}, headers=PAT_HEADERS)
        assert bad_depth.status_code == 400
        assert bad_depth.json()["status"] == 400

        # /nodes lookup (valid + nonexistent node id)
        nodes_resp = await client.get(
            f"{API}/v1/files/{fkey}/nodes",
            params={"ids": f"{frame['id']},{text_node['id']},999:999"},
            headers=PAT_HEADERS,
        )
        assert nodes_resp.status_code == 200
        nodes = nodes_resp.json()["nodes"]
        assert nodes[frame["id"]]["document"]["type"] == "FRAME"
        assert nodes[text_node["id"]]["document"]["characters"] == text_node["characters"]
        assert nodes["999:999"] is None

        # /nodes without ids -> 400
        assert (await client.get(f"{API}/v1/files/{fkey}/nodes", headers=PAT_HEADERS)).status_code == 400

        # /meta
        meta = (await client.get(f"{API}/v1/files/{fkey}/meta", headers=PAT_HEADERS)).json()["file"]
        assert meta["name"] == "Halcyon Design Tokens v2"
        assert meta["folder_name"] == "Core UI Foundations"
        assert meta["creator"]["handle"] == "Gabriel Santos"
        assert f"/design/{fkey}/" in meta["url"]

        # /thumbnail and /images
        thumb = await client.get(f"{API}/v1/files/{fkey}/thumbnail", headers=PAT_HEADERS)
        assert thumb.status_code == 200
        assert thumb.headers["content-type"] == "image/png"
        imgs = (
            await client.get(
                f"{API}/v1/images/{fkey}",
                params={"ids": f"{frame['id']},999:999"},
                headers=PAT_HEADERS,
            )
        ).json()
        assert imgs["err"] is None
        assert imgs["images"][frame["id"]].startswith(f"{API}/v1/files/{fkey}/thumbnail")
        assert imgs["images"]["999:999"] is None


# ---------------------------------------------------------------------------
# 5. Threaded Comments & File Versions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_comments_crud_and_versions(make_client: Any) -> None:
    async with make_client("figma") as client:
        ids = _seed_ids(client.hub)
        fkey = ids["files"]["halcyon-design-tokens-v2"]["key"]

        # Seeded threaded comments include client_meta and resolved_at
        listed = (await client.get(f"{API}/v1/files/{fkey}/comments", headers=PAT_HEADERS)).json()["comments"]
        assert len(listed) >= 3
        assert any(c["resolved_at"] is not None for c in listed)
        assert any(c["parent_id"] != "" for c in listed)
        assert any(isinstance(c["client_meta"], dict) and "node_id" in c["client_meta"] for c in listed)

        # Post new top-level comment as Maya Chen
        maya_hdr = bearer(await mint(client, API, user="p018"))
        created = await client.post(
            f"{API}/v1/files/{fkey}/comments",
            headers=maya_hdr,
            json={"message": "Align card padding to 24px.", "client_meta": {"x": 120.0, "y": 240.0}},
        )
        assert created.status_code == 200
        root = created.json()
        assert root["parent_id"] == ""
        assert root["order_id"] is not None
        assert root["client_meta"] == {"x": 120.0, "y": 240.0}
        assert root["user"]["handle"] == "Maya Chen"

        # Reply to thread as Gabriel Santos
        gabe_hdr = bearer(await mint(client, API, user="p041"))
        reply_resp = await client.post(
            f"{API}/v1/files/{fkey}/comments",
            headers=gabe_hdr,
            json={"message": "Updated padding to 24px across all frames.", "comment_id": root["id"]},
        )
        assert reply_resp.status_code == 200
        reply = reply_resp.json()
        assert reply["parent_id"] == root["id"]
        assert reply["order_id"] is None

        # Non-author non-admin (Gabriel) cannot delete Maya's root comment -> 403
        deny_del = await client.delete(f"{API}/v1/files/{fkey}/comments/{root['id']}", headers=gabe_hdr)
        assert deny_del.status_code == 403

        # Author (Maya) deletes root comment -> cascades reply
        ok_del = await client.delete(f"{API}/v1/files/{fkey}/comments/{root['id']}", headers=maya_hdr)
        assert ok_del.status_code == 200
        remaining_ids = {
            c["id"]
            for c in (await client.get(f"{API}/v1/files/{fkey}/comments", headers=PAT_HEADERS)).json()[
                "comments"
            ]
        }
        assert root["id"] not in remaining_ids
        assert reply["id"] not in remaining_ids

        # File versions + pagination
        ver_page1 = (
            await client.get(f"{API}/v1/files/{fkey}/versions", params={"page_size": 2}, headers=PAT_HEADERS)
        ).json()
        assert len(ver_page1["versions"]) == 2
        assert ver_page1["versions"][0]["label"] == "Release Candidate"
        assert "next_page" in ver_page1["pagination"]

        ver_page2 = (await client.get(ver_page1["pagination"]["next_page"], headers=PAT_HEADERS)).json()
        assert len(ver_page2["versions"]) == 1
        assert ver_page2["versions"][0]["label"] == "Initial Draft"


# ---------------------------------------------------------------------------
# 6. Webhooks v2 (Passcode Verification), Faults & Reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhooks_v2_passcode_faults_and_reset(make_client: Any) -> None:
    received: list[dict[str, Any]] = []
    receiver = FastAPI()

    @receiver.post("/figma-events")
    async def receive_hook(request: Request) -> dict[str, bool]:
        received.append(await request.json())
        return {"ok": True}

    async with make_client("figma") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        ids = _seed_ids(client.hub)
        design_team = ids["teams"]["Halcyon Design Systems"]
        fkey = ids["files"]["halcyon-design-tokens-v2"]["key"]

        # Unauthorized user cannot create webhook on team
        audit_hdr = bearer(await mint(client, API, user="p007"))
        denied = await client.post(
            f"{API}/v2/webhooks",
            headers=audit_hdr,
            json={
                "event_type": "FILE_COMMENT",
                "team_id": design_team["id"],
                "endpoint": "http://consumer.test/figma-events",
                "passcode": "halcyon-passcode-123",
            },
        )
        assert denied.status_code == 403

        # Create active FILE_COMMENT webhook -> immediately triggers PING with passcode
        created = await client.post(
            f"{API}/v2/webhooks",
            headers=PAT_HEADERS,
            json={
                "event_type": "FILE_COMMENT",
                "team_id": design_team["id"],
                "endpoint": "http://consumer.test/figma-events",
                "passcode": "halcyon-passcode-123",
                "description": "Design review comment notifications",
            },
        )
        assert created.status_code == 200, created.text
        hook = created.json()
        assert hook["passcode"] == "halcyon-passcode-123"
        assert hook["protocol_version"] == "2"
        assert len(received) == 1
        assert received[0]["event_type"] == "PING"
        assert received[0]["passcode"] == "halcyon-passcode-123"
        assert received[0]["webhook_id"] == hook["id"]

        # Posting a comment fires FILE_COMMENT webhook with matching passcode
        await client.post(
            f"{API}/v1/files/{fkey}/comments",
            headers=PAT_HEADERS,
            json={"message": "Trigger webhook delivery!"},
        )
        assert len(received) == 2
        assert received[1]["event_type"] == "FILE_COMMENT"
        assert received[1]["passcode"] == "halcyon-passcode-123"
        assert received[1]["file_key"] == fkey

        # List, update, and delete webhook
        listed = (
            await client.get(f"{API}/v2/webhooks", params={"team_id": design_team["id"]}, headers=PAT_HEADERS)
        ).json()["webhooks"]
        assert [h["id"] for h in listed] == [hook["id"]]

        updated = (
            await client.put(
                f"{API}/v2/webhooks/{hook['id']}",
                headers=PAT_HEADERS,
                json={"event_type": "FILE_UPDATE", "passcode": "rotated-pass-456"},
            )
        ).json()
        assert updated["passcode"] == "rotated-pass-456"

        # Trigger FILE_UPDATE via control-plane action
        act = await client.post(
            f"{API}/_emulator/actions/trigger_webhook",
            json={"event_type": "FILE_UPDATE", "file_key": fkey},
        )
        assert act.status_code == 200
        assert act.json()["delivered"] == 1
        assert received[-1]["event_type"] == "FILE_UPDATE"
        assert received[-1]["passcode"] == "rotated-pass-456"

        deleted = await client.delete(f"{API}/v2/webhooks/{hook['id']}", headers=PAT_HEADERS)
        assert deleted.status_code == 200
        assert (await client.get(f"{API}/v2/webhooks/{hook['id']}", headers=PAT_HEADERS)).status_code == 404

        # Fault injection uses Figma error envelope
        await client.post(f"{API}/_emulator/faults", json={"path": "/v1/me", "status": 429, "times": 1})
        throttled = await client.get(f"{API}/v1/me", headers=PAT_HEADERS)
        assert throttled.status_code == 429
        assert throttled.headers["retry-after"] == "2"
        assert throttled.json()["status"] == 429
        assert "err" in throttled.json()

        # Reset restores seeded comments count
        before_reset = (await client.get(f"{API}/v1/files/{fkey}/comments", headers=PAT_HEADERS)).json()[
            "comments"
        ]
        assert any(c["message"] == "Trigger webhook delivery!" for c in before_reset)
        assert (await client.post(f"{API}/_emulator/reset")).status_code == 200
        after_reset = (await client.get(f"{API}/v1/files/{fkey}/comments", headers=PAT_HEADERS)).json()[
            "comments"
        ]
        assert all(c["message"] != "Trigger webhook delivery!" for c in after_reset)


# ---------------------------------------------------------------------------
# 7. Native MCP Server (/_emulator/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_figma_mcp_server_tools_resources_prompts_and_acls(make_client: Any) -> None:
    async with make_client("figma") as client:
        ids = _seed_ids(client.hub)
        design_team = ids["teams"]["Halcyon Design Systems"]
        core_proj = ids["projects"]["Core UI Foundations"]
        tokens_file = ids["files"]["halcyon-design-tokens-v2"]
        rebrand_file = ids["files"]["halcyon-2027-rebrand-concept"]
        fkey = tokens_file["key"]

        # GET /_emulator/mcp metadata & official parity
        info = (await client.get(f"{API}/_emulator/mcp")).json()
        assert info["available"] is True
        assert info["matchesOfficial"] is True
        assert info["officialStatus"] == "official-matched"
        assert "developers.figma.com/docs/figma-mcp-server/" in info["officialReference"]
        assert info["toolCount"] == 10
        assert info["resourceCount"] == 1
        assert info["promptCount"] == 1
        assert set(info["tools"]) == {
            "whoami",
            "get_design_context",
            "get_me",
            "list_team_projects",
            "list_project_files",
            "get_file",
            "get_file_nodes",
            "get_file_comments",
            "post_file_comment",
            "get_file_versions",
        }

        # initialize + tools/list + resources/read + prompts/get
        init = await _mcp_call(client, "initialize", req_id=1)
        assert init["result"]["serverInfo"]["matchesOfficial"] is True

        res_list = await _mcp_call(client, "resources/list", req_id=2)
        uris = {r["uri"] for r in res_list["result"]["resources"]}
        assert "figma://teams" in uris

        teams_res = await _mcp_call(client, "resources/read", {"uri": "figma://teams"}, req_id=3)
        teams_data = json.loads(teams_res["result"]["contents"][0]["text"])
        assert len(teams_data["teams"]) == 3

        prompt_res = await _mcp_call(
            client,
            "prompts/get",
            {"name": "design_review", "arguments": {"file_key": fkey, "focus": "WCAG contrast"}},
            req_id=4,
        )
        assert fkey in prompt_res["result"]["messages"][0]["content"]["text"]

        # Exercise the MCP tools end-to-end
        r_me = await _mcp_call(client, "tools/call", {"name": "get_me", "arguments": {}}, req_id=10)
        assert r_me["result"]["isError"] is False
        assert (
            json.loads(r_me["result"]["content"][0]["text"])["email"] == "arjun.mehta@halcyonadvisory.example"
        )

        r_tp = await _mcp_call(
            client,
            "tools/call",
            {"name": "list_team_projects", "arguments": {"team_id": design_team["id"]}},
            req_id=11,
        )
        assert r_tp["result"]["isError"] is False
        assert len(json.loads(r_tp["result"]["content"][0]["text"])["projects"]) == 2

        r_pf = await _mcp_call(
            client,
            "tools/call",
            {"name": "list_project_files", "arguments": {"project_id": core_proj["id"]}},
            req_id=12,
        )
        assert r_pf["result"]["isError"] is False
        assert any(f["key"] == fkey for f in json.loads(r_pf["result"]["content"][0]["text"])["files"])

        r_file = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_file", "arguments": {"file_key": fkey, "depth": 2}},
            req_id=13,
        )
        assert r_file["result"]["isError"] is False
        file_data = json.loads(r_file["result"]["content"][0]["text"])
        assert file_data["name"] == "Halcyon Design Tokens v2"

        r_nodes = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_file_nodes", "arguments": {"file_key": fkey, "ids": "1:2,1:3"}},
            req_id=14,
        )
        assert r_nodes["result"]["isError"] is False
        nodes_data = json.loads(r_nodes["result"]["content"][0]["text"])["nodes"]
        assert nodes_data["1:3"]["document"]["type"] == "TEXT"
        context = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_design_context", "arguments": {"fileKey": fkey, "nodeId": "1-3"}},
            req_id=31,
        )
        assert json.loads(context["result"]["content"][0]["text"])["document"]["type"] == "TEXT"
        who = await _mcp_call(client, "tools/call", {"name": "whoami", "arguments": {}}, req_id=32)
        assert not who["result"]["isError"]

        r_post = await _mcp_call(
            client,
            "tools/call",
            {
                "name": "post_file_comment",
                "arguments": {
                    "file_key": fkey,
                    "message": "Posted via Figma MCP server.",
                    "client_meta": {"x": 40.0, "y": 80.0},
                },
            },
            req_id=15,
        )
        assert r_post["result"]["isError"] is False
        posted_id = json.loads(r_post["result"]["content"][0]["text"])["id"]

        r_comments = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_file_comments", "arguments": {"file_key": fkey}},
            req_id=16,
        )
        assert r_comments["result"]["isError"] is False
        assert any(
            c["id"] == posted_id for c in json.loads(r_comments["result"]["content"][0]["text"])["comments"]
        )

        r_versions = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_file_versions", "arguments": {"file_key": fkey, "page_size": 5}},
            req_id=17,
        )
        assert r_versions["result"]["isError"] is False
        assert len(json.loads(r_versions["result"]["content"][0]["text"])["versions"]) == 3

        # User-scoped MCP call respects fail-closed ACLs (Maya p018 denied on Executive Brand Redesign)
        denied_mcp = await _mcp_call(
            client,
            "tools/call",
            {"name": "get_file", "arguments": {"file_key": rebrand_file["key"]}},
            req_id=18,
            headers={"X-Emulator-User": "p018"},
        )
        assert denied_mcp["result"]["isError"] is True
        assert "HTTP 403" in denied_mcp["result"]["content"][0]["text"]
