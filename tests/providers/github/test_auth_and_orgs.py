"""Tests for GitHub auth (PAT, OAuth 2.0, token minting), users, orgs, headers, pagination, and private repo ACLs."""

from __future__ import annotations

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

API = "https://api.github.com"
WEB = "https://github.com"
PAT = "ghp_halcyon_local"


async def test_pat_auth_and_headers(make_client):
    async with make_client("github") as client:
        # Missing auth on /user -> 401 GitHub error envelope
        unauth = await client.get(f"{API}/user")
        assert unauth.status_code == 401
        err = unauth.json()
        assert err["message"] == "Requires authentication"
        assert err["documentation_url"] == "https://docs.github.com/rest"
        assert err["status"] == "401"
        assert unauth.headers["X-GitHub-Api-Version"] == "2022-11-28"

        # Invalid token -> 401 Bad credentials
        bad = await client.get(f"{API}/user", headers={"Authorization": "Bearer ghp_invalid"})
        assert bad.status_code == 401
        assert bad.json()["message"] == "Bad credentials"

        # Bearer PAT -> Arjun Mehta (p035)
        r1 = await client.get(f"{API}/user", headers={"Authorization": f"Bearer {PAT}"})
        assert r1.status_code == 200
        me = r1.json()
        assert me["login"] == "arjun-mehta"
        assert me["email"] == "arjun.mehta@halcyonadvisory.example"
        assert me["two_factor_authentication"] is True
        assert r1.headers["X-GitHub-Api-Version"] == "2022-11-28"
        assert r1.headers["X-RateLimit-Limit"] == "5000"
        rem1 = int(r1.headers["X-RateLimit-Remaining"])

        # Classic `token <pat>` scheme also works and decrements rate-limit remaining
        r2 = await client.get(f"{API}/user", headers={"Authorization": f"token {PAT}"})
        assert r2.status_code == 200
        assert r2.json()["login"] == "arjun-mehta"
        rem2 = int(r2.headers["X-RateLimit-Remaining"])
        assert rem2 == rem1 - 1


async def test_env_token_override(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EMULATORS_GITHUB_TOKEN", "ghp_custom_override_token")
    hub = EmulatorHub(providers=["github"], anchor="2026-10-16", webhook_mode="sync")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        old = await client.get(f"{API}/user", headers={"Authorization": f"Bearer {PAT}"})
        assert old.status_code == 401
        ok = await client.get(f"{API}/user", headers={"Authorization": "Bearer ghp_custom_override_token"})
        assert ok.status_code == 200
        assert ok.json()["login"] == "arjun-mehta"


async def test_oauth_flow_pkce_and_formats(make_client):
    async with make_client("github") as client:
        # Without login_hint -> HTML account picker
        picker = await client.get(
            f"{WEB}/login/oauth/authorize",
            params={"client_id": "cli-app", "redirect_uri": "https://app.example/cb", "scope": "repo user"},
        )
        assert picker.status_code == 200
        assert "Sign in to GitHub" in picker.text
        assert "maya-chen" in picker.text

        # With login_hint + PKCE S256 -> 302 redirect with code & state
        verifier = "github-pkce-verifier-string-1234567890"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        redir = await client.get(
            f"{WEB}/login/oauth/authorize",
            params={
                "client_id": "cli-app",
                "redirect_uri": "https://app.example/cb",
                "scope": "repo read:org",
                "state": "xyz-state",
                "login_hint": "maya-chen",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert redir.status_code == 302
        qs = parse_qs(urlsplit(redir.headers["location"]).query)
        assert qs["state"] == ["xyz-state"]
        code = qs["code"][0]

        # Exchange code with Accept: application/json
        tok_res = await client.post(
            f"{WEB}/login/oauth/access_token",
            data={
                "client_id": "cli-app",
                "client_secret": "any-secret",
                "code": code,
                "redirect_uri": "https://app.example/cb",
                "code_verifier": verifier,
            },
            headers={"Accept": "application/json"},
        )
        assert tok_res.status_code == 200
        tok_body = tok_res.json()
        assert tok_body["access_token"].startswith("gho_")
        assert tok_body["token_type"] == "bearer"
        assert "repo" in tok_body["scope"]

        me = await client.get(f"{API}/user", headers=bearer(tok_body["access_token"]))
        assert me.status_code == 200
        assert me["login"] if isinstance(me, dict) else me.json()["login"] == "maya-chen"

        # Second flow: default form-encoded response when Accept is not application/json
        redir2 = await client.get(
            f"{WEB}/login/oauth/authorize",
            params={
                "client_id": "cli-app",
                "redirect_uri": "https://app.example/cb",
                "login": "arjun-mehta",
            },
            follow_redirects=False,
        )
        code2 = parse_qs(urlsplit(redir2.headers["location"]).query)["code"][0]
        form_res = await client.post(
            f"{WEB}/login/oauth/access_token",
            data={"client_id": "cli-app", "client_secret": "s", "code": code2},
        )
        assert form_res.status_code == 200
        assert "application/x-www-form-urlencoded" in form_res.headers["content-type"]
        parsed = parse_qs(form_res.text)
        assert parsed["access_token"][0].startswith("gho_")
        assert parsed["token_type"] == ["bearer"]


async def test_orgs_users_and_link_pagination(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)

        org = await client.get(f"{API}/orgs/halcyonadvisory", headers=hdrs)
        assert org.status_code == 200
        assert org.json()["login"] == "halcyonadvisory"
        assert org.json()["public_repos"] == 4
        assert org.json()["total_private_repos"] == 1

        # Org members pagination & Link header
        p1 = await client.get(f"{API}/orgs/halcyonadvisory/members?per_page=10&page=1", headers=hdrs)
        assert p1.status_code == 200
        assert len(p1.json()) == 10
        link1 = p1.headers["Link"]
        assert 'rel="next"' in link1
        assert 'rel="last"' in link1
        assert "https://api.github.com/orgs/halcyonadvisory/members?" in link1
        assert "page=2" in link1

        p2 = await client.get(f"{API}/orgs/halcyonadvisory/members?per_page=10&page=2", headers=hdrs)
        assert p2.status_code == 200
        assert 'rel="prev"' in p2.headers["Link"]
        assert 'rel="first"' in p2.headers["Link"]

        # Org repos pagination
        repos_p1 = await client.get(f"{API}/orgs/halcyonadvisory/repos?per_page=2&page=1", headers=hdrs)
        assert repos_p1.status_code == 200
        assert len(repos_p1.json()) == 2
        assert 'rel="next"' in repos_p1.headers["Link"]
        assert "page=3" in repos_p1.headers["Link"]

        # User profile lookup
        maya = await client.get(f"{API}/users/maya-chen", headers=hdrs)
        assert maya.status_code == 200
        assert maya.json()["name"] == "Maya Chen"
        assert maya.json()["email"] == "maya.chen@halcyonadvisory.example"

        missing = await client.get(f"{API}/users/no-such-person", headers=hdrs)
        assert missing.status_code == 404


async def test_private_repo_visibility_enforced(make_client):
    async with make_client("github") as client:
        # Admin PAT sees all 5 repos including compliance-docs
        admin_repos = await client.get(f"{API}/orgs/halcyonadvisory/repos", headers=bearer(PAT))
        assert admin_repos.status_code == 200
        assert len(admin_repos.json()) == 5
        assert any(r["name"] == "compliance-docs" and r["private"] for r in admin_repos.json())

        admin_get = await client.get(f"{API}/repos/halcyonadvisory/compliance-docs", headers=bearer(PAT))
        assert admin_get.status_code == 200

        # Non-member delegated user (Maya Chen p018) gets 404 on compliance-docs and doesn't see it in listings
        maya_tok = await mint(client, API, user="p018")
        maya_hdrs = bearer(maya_tok)

        me = await client.get(f"{API}/user", headers=maya_hdrs)
        assert me.status_code == 200
        assert me.json()["login"] == "maya-chen"

        maya_org_repos = await client.get(f"{API}/orgs/halcyonadvisory/repos", headers=maya_hdrs)
        assert maya_org_repos.status_code == 200
        names = [r["name"] for r in maya_org_repos.json()]
        assert "compliance-docs" not in names
        assert len(names) == 4

        maya_user_repos = await client.get(f"{API}/user/repos", headers=maya_hdrs)
        assert maya_user_repos.status_code == 200
        assert "compliance-docs" not in [r["name"] for r in maya_user_repos.json()]

        for path in (
            "/repos/halcyonadvisory/compliance-docs",
            "/repos/halcyonadvisory/compliance-docs/contents/README.md",
            "/repos/halcyonadvisory/compliance-docs/branches",
            "/repos/halcyonadvisory/compliance-docs/commits",
            "/repos/halcyonadvisory/compliance-docs/issues",
            "/repos/halcyonadvisory/compliance-docs/pulls",
        ):
            res = await client.get(f"{API}{path}", headers=maya_hdrs)
            assert res.status_code == 404, f"Expected 404 on {path}, got {res.status_code}"

        # Authorized private repo member (Kwame Asante p037) CAN access compliance-docs
        kwame_tok = await mint(client, API, user="kwame-asante")
        kwame_res = await client.get(
            f"{API}/repos/halcyonadvisory/compliance-docs", headers=bearer(kwame_tok)
        )
        assert kwame_res.status_code == 200
        assert kwame_res.json()["private"] is True


def test_seed_is_fast_and_deterministic():
    t0 = time.perf_counter()
    h1 = EmulatorHub(providers=["github"], anchor="2026-10-16", webhook_mode="sync")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.3

    h2 = EmulatorHub(providers=["github"], anchor="2026-10-16", webhook_mode="sync")
    r1 = h1.context("github").store["repos"].get("halcyonadvisory/halcyon-platform")
    r2 = h2.context("github").store["repos"].get("halcyonadvisory/halcyon-platform")
    assert r1 is not None and r2 is not None
    assert r1["branches"]["main"] == r2["branches"]["main"]
    assert r1["gh_id"] == r2["gh_id"]


async def test_prefix_mode_faults_and_reset(make_client):
    async with make_client("github") as client:
        prefix = "http://localhost:44080/github"
        hdrs = bearer(PAT)

        # Prefix mode Link header uses external_base(request)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.hub.gateway)) as gw_client:
            p1 = await gw_client.get(f"{prefix}/orgs/halcyonadvisory/repos?per_page=2&page=1", headers=hdrs)
            assert p1.status_code == 200
            assert f"<{prefix}/orgs/halcyonadvisory/repos?" in p1.headers["Link"]

        # Fault injection renders GitHub error envelope and API version header
        add_fault = await client.post(
            f"{API}/_emulator/faults",
            json={"method": "GET", "path": "/orgs/halcyonadvisory", "status": 503, "times": 1},
        )
        assert add_fault.status_code == 200
        faulted = await client.get(f"{API}/orgs/halcyonadvisory", headers=hdrs)
        assert faulted.status_code == 503
        assert faulted.json()["documentation_url"] == "https://docs.github.com/rest"
        assert faulted.json()["status"] == "503"
        assert faulted.headers["X-GitHub-Api-Version"] == "2022-11-28"

        # Reset restores state & rate-limit counter cleanly
        await client.post(
            f"{API}/orgs/halcyonadvisory/repos",
            headers=hdrs,
            json={"name": "ephemeral-repo"},
        )
        reset_res = await client.post(f"{API}/_emulator/reset")
        assert reset_res.status_code == 200
        gone = await client.get(f"{API}/repos/halcyonadvisory/ephemeral-repo", headers=hdrs)
        assert gone.status_code == 404
        assert int(gone.headers["X-RateLimit-Remaining"]) == 4999
