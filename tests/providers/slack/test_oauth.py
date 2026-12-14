"""OAuth v2 install and user flows, token rotation, and Sign in with Slack."""

from __future__ import annotations

import re
from datetime import timedelta
from html import unescape
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest

from emulators.core.hub import EmulatorHub

if TYPE_CHECKING:
    from .conftest import Slack

SLACK = "https://slack.com"
REDIRECT = "https://consumer.example/slack/callback"
USER_AUTHORIZE = "/oauth/v2_user/authorize"
USER_ACCESS = "/api/oauth.v2.user.access"
# RFC 7636 Appendix B test vector
PKCE_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
PKCE_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def creds(slack: Slack) -> tuple[str, str]:
    app = slack.ctx.store.collection("app_config").get("app")
    return app["client_id"], app["client_secret"]


async def authorize(
    slack: Slack,
    hint: str | None = "maya.chen@halcyonadvisory.example",
    *,
    path: str = "/oauth/v2/authorize",
    **params: Any,
) -> httpx.Response:
    client_id, _ = creds(slack)
    query: dict[str, Any] = {"client_id": client_id, "redirect_uri": REDIRECT, "state": "xyz", **params}
    if hint:
        query["login_hint"] = hint
    return await slack.client.get(f"{SLACK}{path}", params=query)


def code_of(response: httpx.Response) -> str:
    assert response.status_code == 302, response.text
    location = urlsplit(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == REDIRECT
    query = parse_qs(location.query)
    assert query["state"] == ["xyz"]
    return query["code"][0]


async def exchange(slack: Slack, code: str, **extra: Any) -> dict[str, Any]:
    client_id, secret = creds(slack)
    r = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        auth=(client_id, secret),
        data={"code": code, "redirect_uri": REDIRECT, **extra},
    )
    assert r.status_code == 200
    return r.json()


async def test_install_flow_returns_bot_and_user_tokens(slack: Slack) -> None:
    response = await authorize(slack, scope="chat:write,channels:read", user_scope="users:read,search:read")
    body = await exchange(slack, code_of(response))
    app = slack.ctx.store.collection("app_config").get("app")
    assert body["ok"] is True and body["app_id"] == app["app_id"]
    assert body["token_type"] == "bot" and body["access_token"].startswith("xoxb-")
    assert body["scope"] == "chat:write,channels:read" and body["bot_user_id"] == app["bot_user_id"]
    assert body["team"] == {"id": slack.ctx.world.org.slack_team_id, "name": "Halcyon Advisory Group"}
    assert body["enterprise"] is None and body["is_enterprise_install"] is False
    user = body["authed_user"]
    assert (
        user["id"] == slack.uid("p018")
        and user["token_type"] == "user"
        and user["access_token"].startswith("xoxp-")
    )
    assert user["scope"] == "users:read,search:read"
    assert "incoming_webhook" not in body
    bot_auth = await slack.ok("auth.test", body["access_token"])
    assert bot_auth["user_id"] == app["bot_user_id"] and bot_auth["bot_id"] == app["bot_id"]
    user_auth = await slack.ok("auth.test", user["access_token"])
    assert user_auth["user_id"] == slack.uid("p018") and "bot_id" not in user_auth
    scoped = await slack.api(
        "chat.postMessage", body["access_token"], channel=slack.channel_id("general"), text="hi"
    )
    assert scoped["ok"] is True
    assert await slack.err("users.list", body["access_token"]) == "missing_scope"
    assert (await slack.ok("search.messages", user["access_token"], query="coffee"))["ok"]


async def test_user_scope_only_install_and_no_user_scope_install(slack: Slack) -> None:
    user_only = await exchange(slack, code_of(await authorize(slack, user_scope="users:read")))
    assert "access_token" not in user_only and "bot_user_id" not in user_only
    assert user_only["authed_user"]["scope"] == "users:read"
    bot_only = await exchange(slack, code_of(await authorize(slack, scope="chat:write")))
    assert bot_only["authed_user"] == {"id": slack.uid("p018")}
    assert bot_only["access_token"].startswith("xoxb-")


async def test_login_hint_accepts_email_user_id_person_id_and_username(slack: Slack) -> None:
    for hint in ("maya.chen@halcyonadvisory.example", slack.uid("p018"), "p018", "maya.chen"):
        body = await exchange(slack, code_of(await authorize(slack, hint, scope="chat:write")))
        assert body["authed_user"]["id"] == slack.uid("p018"), hint


async def test_authorize_without_login_hint_renders_account_picker(slack: Slack) -> None:
    response = await authorize(slack, None, scope="chat:write")
    assert response.status_code == 200 and "text/html" in response.headers["content-type"]
    assert "login_hint=maya.chen%40halcyonadvisory.example" in response.text
    assert "Halcyon Bot" in response.text and "paul.henderson" not in response.text


async def test_authorize_errors(slack: Slack) -> None:
    client_id, _ = creds(slack)
    assert (await slack.client.get(f"{SLACK}/oauth/v2/authorize")).status_code == 400
    unknown = await authorize(slack, "nobody@halcyonadvisory.example", scope="chat:write")
    assert unknown.status_code == 404
    departed = await authorize(slack, slack.person_email("p046"), scope="chat:write")
    assert departed.status_code == 404
    other_team = await authorize(slack, scope="chat:write", team="TOTHERTEAM")
    assert other_team.status_code == 404
    denied = await authorize(slack, "deny", scope="chat:write")
    location = urlsplit(denied.headers["location"])
    assert parse_qs(location.query) == {"error": ["access_denied"], "state": ["xyz"]}
    no_redirect = await slack.client.get(
        f"{SLACK}/oauth/v2/authorize",
        params={"client_id": client_id, "login_hint": "p018", "scope": "chat:write"},
    )
    assert no_redirect.status_code == 200 and "code=" in no_redirect.text


async def test_code_exchange_errors(slack: Slack) -> None:
    client_id, secret = creds(slack)
    assert (await exchange(slack, "not-a-code"))["error"] == "invalid_code"
    code = code_of(await authorize(slack, scope="chat:write"))
    assert (await exchange(slack, code, redirect_uri="https://evil.example/cb"))[
        "error"
    ] == "bad_redirect_uri"
    code = code_of(await authorize(slack, scope="chat:write"))
    assert (await exchange(slack, code))["ok"] is True
    assert (await exchange(slack, code))["error"] == "invalid_code"
    r = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access", data={"client_id": client_id, "client_secret": secret}
    )
    assert r.json()["error"] == "invalid_code"
    r = await slack.client.post(f"{SLACK}/api/oauth.v2.access", data={"code": "x"})
    assert r.json()["error"] == "invalid_client_id"
    r = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        data={"client_id": client_id, "client_secret": secret, "grant_type": "password"},
    )
    assert r.json()["error"] == "invalid_grant_type"
    other_client = code_of(await authorize(slack, scope="chat:write"))
    r = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        data={"client_id": "other.client", "client_secret": "s", "code": other_client},
    )
    assert r.json()["error"] == "invalid_client_id"


async def test_client_credentials_are_checked_in_strict_mode() -> None:
    hub = EmulatorHub(providers=["slack"], anchor="2026-10-16", lenient_clients=False)
    ctx = hub.context("slack")
    app = ctx.store.collection("app_config").get("app")
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=SLACK) as client:
        wrong = await client.post(
            "/api/oauth.v2.access", data={"client_id": app["client_id"], "client_secret": "bad", "code": "c"}
        )
        assert wrong.json()["error"] == "bad_client_secret"
        unknown = await client.post(
            "/api/oauth.v2.access", data={"client_id": "who.dis", "client_secret": "x", "code": "c"}
        )
        assert unknown.json()["error"] == "invalid_client_id"
        good = await client.post(
            "/api/oauth.v2.access",
            data={"client_id": app["client_id"], "client_secret": app["client_secret"], "code": "c"},
        )
        assert good.json()["error"] == "invalid_code"


async def test_incoming_webhook_scope_creates_a_webhook(slack: Slack) -> None:
    general = slack.channel_id("it-help")
    body = await exchange(
        slack, code_of(await authorize(slack, scope="chat:write,incoming-webhook", channel=general))
    )
    hook = body["incoming_webhook"]
    assert hook["channel"] == "#it-help" and hook["channel_id"] == general
    assert hook["url"].startswith("https://hooks.slack.com/services/T") and hook[
        "configuration_url"
    ].startswith("https://halcyonadvisory.slack.com/services/B")
    posted = await slack.client.post(hook["url"], json={"text": "installed!"})
    assert (posted.status_code, posted.text) == (200, "ok")
    assert (await slack.history(general, limit=1))[0]["text"] == "installed!"
    default = await exchange(slack, code_of(await authorize(slack, scope="incoming-webhook")))
    assert default["incoming_webhook"]["channel"] == "#general"


async def test_token_rotation_refresh_flow(slack: Slack) -> None:
    configured = await slack.client.post(
        f"{SLACK}/_emulator/actions/configure_app", json={"token_rotation": True}
    )
    assert configured.json()["token_rotation"] is True
    client_id, secret = creds(slack)
    body = await exchange(slack, code_of(await authorize(slack, scope="chat:write", user_scope="users:read")))
    assert body["access_token"].startswith("xoxe.xoxb-1-") and body["refresh_token"].startswith("xoxe-1-")
    assert body["expires_in"] == 43200
    assert (
        body["authed_user"]["access_token"].startswith("xoxe.xoxp-1-")
        and body["authed_user"]["refresh_token"]
    )
    assert (await slack.ok("auth.test", body["access_token"]))["ok"]
    r = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        data={
            "client_id": client_id,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": body["refresh_token"],
        },
    )
    refreshed = r.json()
    assert refreshed["ok"] is True and refreshed["token_type"] == "bot"
    assert (
        refreshed["access_token"] != body["access_token"]
        and refreshed["refresh_token"] != body["refresh_token"]
    )
    assert refreshed["expires_in"] == 43200 and refreshed["scope"] == "chat:write"
    again = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        data={
            "client_id": client_id,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": body["refresh_token"],
        },
    )
    assert again.json()["error"] == "invalid_refresh_token"
    user_refresh = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        data={
            "client_id": client_id,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": body["authed_user"]["refresh_token"],
        },
    )
    assert user_refresh.json()["token_type"] == "user" and user_refresh.json()["access_token"].startswith(
        "xoxe.xoxp-1-"
    )
    slack.hub.clock.advance(timedelta(hours=13))
    try:
        assert await slack.err("auth.test", refreshed["access_token"]) == "token_expired"
    finally:
        slack.hub.clock.advance(timedelta(hours=-13))


async def test_refresh_requires_rotation_to_be_enabled(slack: Slack) -> None:
    client_id, secret = creds(slack)
    r = await slack.client.post(
        f"{SLACK}/api/oauth.v2.access",
        data={
            "client_id": client_id,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": "xoxe-1-x",
        },
    )
    assert r.json()["error"] == "invalid_refresh_token"


# -- OAuth v2 user tokens -----------------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["", "/slack"])
async def test_user_authorize_account_picker(slack: Slack, prefix: str) -> None:
    client_id, _ = creds(slack)
    base = "http://localhost:44080" if prefix else SLACK
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=slack.hub.gateway), base_url=base
    ) as client:
        response = await client.get(
            prefix + USER_AUTHORIZE,
            params={
                "client_id": client_id,
                "redirect_uri": REDIRECT,
                "state": "xyz",
                "team": slack.ctx.world.org.slack_team_id,
                "scope": "channels:read,search:read",
                "code_challenge": PKCE_CHALLENGE,
                "code_challenge_method": "S256",
            },
        )
        assert response.status_code == 200 and "text/html" in response.headers["content-type"]
        assert "Maya Chen" in response.text and "paul.henderson" not in response.text
        assert "user: channels:read" in response.text
        links = re.findall(r'href="([^"]+)"', response.text)
        assert len(links) == 45
        assert all(urlsplit(link).path == prefix + USER_AUTHORIZE for link in links)
        maya = next(unescape(link) for link in links if "login_hint=maya.chen%" in link)
        query = parse_qs(urlsplit(maya).query)
        assert query["scope"] == ["channels:read,search:read"]
        assert query["code_challenge"] == [PKCE_CHALLENGE] and query["code_challenge_method"] == ["S256"]
        assert code_of(await client.get(maya))


@pytest.mark.parametrize("hint", ["deny", "access_denied"])
async def test_user_authorize_denial_preserves_state(slack: Slack, hint: str) -> None:
    response = await authorize(slack, hint, path=USER_AUTHORIZE, scope="chat:write")
    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    assert location._replace(query="").geturl() == REDIRECT
    assert parse_qs(location.query) == {"error": ["access_denied"], "state": ["xyz"]}


async def test_user_pkce_exchange_and_web_api(slack: Slack, monkeypatch: pytest.MonkeyPatch) -> None:
    # A configured client secret must not be required for a verified public exchange.
    monkeypatch.setattr(slack.ctx.tokens, "lenient_clients", False)
    client_id, _ = creds(slack)
    code = code_of(
        await authorize(
            slack,
            path=USER_AUTHORIZE,
            scope="channels:read chat:write,search:read",
            code_challenge=PKCE_CHALLENGE,
            code_challenge_method="S256",
        )
    )
    response = await slack.client.post(
        f"{SLACK}{USER_ACCESS}",
        data={"client_id": client_id, "code": code, "code_verifier": PKCE_VERIFIER, "redirect_uri": REDIRECT},
    )
    body = response.json()
    assert response.status_code == 200 and body["ok"] is True
    token = body["access_token"]
    uid = slack.uid("p018")
    scope = "channels:read,chat:write,search:read"
    assert token.startswith("xoxp-")
    assert body == {
        "ok": True,
        "app_id": slack.ctx.store.collection("app_config").get("app")["app_id"],
        "token_type": "user",
        "access_token": token,
        "scope": scope,
        "authed_user": {"id": uid, "scope": scope, "token_type": "user", "access_token": token},
        "team": {"id": slack.ctx.world.org.slack_team_id, "name": "Halcyon Advisory Group"},
        "enterprise": None,
        "is_enterprise_install": False,
    }
    auth = await slack.ok("auth.test", token)
    assert auth["user_id"] == uid and auth["team_id"] == body["team"]["id"]
    headers = {"Authorization": f"Bearer {token}"}
    channels = await slack.client.get(f"{SLACK}/api/conversations.list", headers=headers)
    assert channels.status_code == 200 and channels.json()["ok"] is True
    general = slack.channel_id("general")
    assert general in {channel["id"] for channel in channels.json()["channels"]}
    text = "OAuth user token integration check"
    posted = await slack.ok("chat.postMessage", token, channel=general, text=text)
    assert posted["message"]["user"] == uid
    found = await slack.client.get(f"{SLACK}/api/search.messages", params={"query": text}, headers=headers)
    assert found.status_code == 200 and found.json()["ok"] is True
    assert posted["ts"] in {match["ts"] for match in found.json()["messages"]["matches"]}
    assert await slack.err("users.list", token) == "missing_scope"


async def test_user_codes_are_bound_to_their_endpoint(slack: Slack) -> None:
    client_id, secret = creds(slack)
    for authorize_path, token_path, scope in (
        (USER_AUTHORIZE, USER_ACCESS, "channels:read"),
        ("/oauth/v2/authorize", "/api/oauth.v2.access", "chat:write"),
        ("/openid/connect/authorize", "/api/openid.connect.token", "openid"),
    ):
        code = code_of(await authorize(slack, path=authorize_path, scope=scope))
        forms = {"code": code, "redirect_uri": REDIRECT}
        for wrong_path in {USER_ACCESS, "/api/oauth.v2.access", "/api/openid.connect.token"} - {token_path}:
            wrong = await slack.client.post(f"{SLACK}{wrong_path}", auth=(client_id, secret), data=forms)
            assert wrong.status_code == 200 and wrong.json() == {"ok": False, "error": "invalid_code"}
        exchanged = await slack.client.post(f"{SLACK}{token_path}", auth=(client_id, secret), data=forms)
        assert exchanged.json()["ok"] is True


async def test_user_pkce_exchange_rejects_bad_credentials_binding_and_replay(
    slack: Slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id, secret = creds(slack)
    other_id = "another.example"
    monkeypatch.setattr(slack.ctx.tokens, "lenient_clients", False)
    slack.ctx.tokens.register_client(other_id)
    code = code_of(
        await authorize(
            slack,
            path=USER_AUTHORIZE,
            scope="chat:write",
            code_challenge=PKCE_CHALLENGE,
            code_challenge_method="S256",
        )
    )
    form = {
        "client_id": client_id,
        "code": code,
        "code_verifier": PKCE_VERIFIER,
        "redirect_uri": REDIRECT,
        "grant_type": "authorization_code",
    }
    for overrides, error in (
        ({"client_id": other_id}, "invalid_client_id"),
        ({"redirect_uri": ""}, "bad_redirect_uri"),
        ({"redirect_uri": "https://another.example/callback"}, "bad_redirect_uri"),
        ({"code_verifier": ""}, "invalid_code_verifier"),
        ({"code_verifier": "incorrect"}, "invalid_code_verifier"),
        ({"client_secret": "incorrect"}, "bad_client_secret"),
    ):
        rejected = await slack.client.post(f"{SLACK}{USER_ACCESS}", data={**form, **overrides})
        assert rejected.json() == {"ok": False, "error": error}
    exchanged = await slack.client.get(f"{SLACK}{USER_ACCESS}", params={**form, "client_secret": secret})
    assert exchanged.status_code == 200 and exchanged.json()["ok"] is True
    replayed = await slack.client.post(f"{SLACK}{USER_ACCESS}", data=form)
    assert replayed.json() == {"ok": False, "error": "invalid_code"}


async def test_user_exchange_without_pkce_requires_secret(slack: Slack) -> None:
    client_id, secret = creds(slack)
    code = code_of(await authorize(slack, path=USER_AUTHORIZE, scope="channels:read"))
    form = {"client_id": client_id, "code": code, "redirect_uri": REDIRECT}
    missing = await slack.client.post(f"{SLACK}{USER_ACCESS}", data=form)
    assert missing.json() == {"ok": False, "error": "bad_client_secret"}
    valid = await slack.client.post(f"{SLACK}{USER_ACCESS}", data={**form, "client_secret": secret})
    assert valid.json()["ok"] is True


async def test_user_refresh_rotates_and_preserves_public_client_access(
    slack: Slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id, secret = creds(slack)
    configured = await slack.client.post(
        f"{SLACK}/_emulator/actions/configure_app", json={"token_rotation": True}
    )
    assert configured.json()["token_rotation"] is True
    monkeypatch.setattr(slack.ctx.tokens, "lenient_clients", False)
    code = code_of(
        await authorize(
            slack,
            path=USER_AUTHORIZE,
            scope="channels:read",
            code_challenge=PKCE_CHALLENGE,
            code_challenge_method="S256",
        )
    )
    response = await slack.client.post(
        f"{SLACK}{USER_ACCESS}",
        data={"client_id": client_id, "code": code, "code_verifier": PKCE_VERIFIER, "redirect_uri": REDIRECT},
    )
    issued = response.json()
    assert issued["ok"] is True and issued["expires_in"] == 43200
    assert issued["access_token"].startswith("xoxe.xoxp-1-")
    assert issued["refresh_token"].startswith("xoxe-1-")
    assert issued["authed_user"]["refresh_token"] == issued["refresh_token"]
    assert issued["authed_user"]["expires_in"] == issued["expires_in"]
    form = {"client_id": client_id, "grant_type": "refresh_token", "refresh_token": issued["refresh_token"]}
    wrong = await slack.client.post(f"{SLACK}/api/oauth.v2.access", auth=(client_id, secret), data=form)
    assert wrong.json() == {"ok": False, "error": "invalid_refresh_token"}
    bot = await exchange(slack, code_of(await authorize(slack, scope="chat:write")))
    wrong = await slack.client.post(
        f"{SLACK}{USER_ACCESS}", data={**form, "refresh_token": bot["refresh_token"]}
    )
    assert wrong.json() == {"ok": False, "error": "invalid_refresh_token"}
    refreshed = (await slack.client.post(f"{SLACK}{USER_ACCESS}", data=form)).json()
    assert refreshed["ok"] is True and refreshed["token_type"] == "user"
    assert refreshed["access_token"].startswith("xoxe.xoxp-1-")
    assert refreshed["access_token"] != issued["access_token"]
    assert refreshed["refresh_token"] != issued["refresh_token"]
    for field in ("scope", "team", "app_id", "expires_in"):
        assert refreshed[field] == issued[field]
    assert (await slack.ok("auth.test", refreshed["access_token"]))["user_id"] == slack.uid("p018")
    replayed = await slack.client.post(f"{SLACK}{USER_ACCESS}", data=form)
    assert replayed.json() == {"ok": False, "error": "invalid_refresh_token"}
    again = await slack.client.post(
        f"{SLACK}{USER_ACCESS}", data={**form, "refresh_token": refreshed["refresh_token"]}
    )
    assert again.json()["ok"] is True


# -- Sign in with Slack --------------------------------------------------------------------------


async def oidc_login(slack: Slack, scope: str = "openid email profile", **extra: Any) -> dict[str, Any]:
    client_id, secret = creds(slack)
    r = await slack.client.get(
        f"{SLACK}/openid/connect/authorize",
        params={
            "response_type": "code",
            "scope": scope,
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "state": "xyz",
            "nonce": "n-0S6_WzA2Mj",
            "login_hint": "maya.chen@halcyonadvisory.example",
            **extra,
        },
    )
    code = code_of(r)
    token = await slack.client.post(
        f"{SLACK}/api/openid.connect.token",
        data={
            "client_id": client_id,
            "client_secret": secret,
            "code": code,
            "redirect_uri": REDIRECT,
            "grant_type": "authorization_code",
        },
    )
    return token.json()


async def test_sign_in_with_slack(slack: Slack) -> None:
    client_id, _ = creds(slack)
    token = await oidc_login(slack)
    assert (
        token["ok"] is True and token["token_type"] == "Bearer" and token["access_token"].startswith("xoxp-")
    )
    claims = slack.ctx.signing_key.verify(token["id_token"], audience=client_id)
    assert claims["iss"] == "https://slack.com" and claims["sub"] == slack.uid("p018")
    assert (
        claims["nonce"] == "n-0S6_WzA2Mj"
        and claims["https://slack.com/team_id"] == slack.ctx.world.org.slack_team_id
    )
    assert claims["email"] == slack.person_email("p018") and claims["email_verified"] is True
    assert (
        claims["name"] == "Maya Chen" and claims["given_name"] == "Maya" and claims["family_name"] == "Chen"
    )
    assert claims["https://slack.com/team_domain"] == "halcyonadvisory"
    header = jwt.get_unverified_header(token["id_token"])
    jwks = (await slack.client.get(f"{SLACK}/openid/connect/keys")).json()
    assert header["kid"] in {k["kid"] for k in jwks["keys"]} and header["alg"] == "RS256"
    info = (
        await slack.client.get(
            f"{SLACK}/api/openid.connect.userInfo",
            headers={"Authorization": f"Bearer {token['access_token']}"},
        )
    ).json()
    assert (
        info["ok"] is True
        and info["sub"] == slack.uid("p018")
        and info["email"] == slack.person_email("p018")
    )
    assert info["https://slack.com/user_id"] == slack.uid("p018") and info["picture"].startswith("https://")
    assert info["https://slack.com/user_image_192"].startswith("https://")
    assert info["name"] == "Maya Chen" and info["https://slack.com/team_name"] == "Halcyon Advisory Group"


async def test_openid_scopes_limit_claims(slack: Slack) -> None:
    token = await oidc_login(slack, scope="openid")
    info = (
        await slack.client.post(
            f"{SLACK}/api/openid.connect.userInfo",
            headers={"Authorization": f"Bearer {token['access_token']}"},
        )
    ).json()
    assert set(info) == {"ok", "sub", "https://slack.com/user_id", "https://slack.com/team_id"}
    email_only = await oidc_login(slack, scope="openid email")
    info = (
        await slack.client.post(
            f"{SLACK}/api/openid.connect.userInfo",
            headers={"Authorization": f"Bearer {email_only['access_token']}"},
        )
    ).json()
    assert info["email"] and "name" not in info
    plain = await slack.mint(user="p018", scopes=["users:read"])
    body = await slack.api("openid.connect.userInfo", plain)
    assert body["error"] == "missing_scope" and body["needed"] == "openid"
    assert await slack.err("openid.connect.userInfo", None) == "not_allowed_token_type"


async def test_openid_errors_and_discovery(slack: Slack) -> None:
    client_id, secret = creds(slack)
    bad = await slack.client.post(
        f"{SLACK}/api/openid.connect.token",
        data={"client_id": client_id, "client_secret": secret, "code": "nope"},
    )
    assert bad.json()["error"] == "invalid_code"
    no_openid = await slack.client.get(
        f"{SLACK}/openid/connect/authorize",
        params={
            "response_type": "code",
            "scope": "email",
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "login_hint": "p018",
        },
    )
    assert no_openid.status_code == 400
    doc = (await slack.client.get(f"{SLACK}/.well-known/openid-configuration")).json()
    assert doc["issuer"] == "https://slack.com"
    assert doc["token_endpoint"] == "https://slack.com/api/openid.connect.token"
    assert doc["userinfo_endpoint"] == "https://slack.com/api/openid.connect.userInfo"
    assert doc["jwks_uri"] == "https://slack.com/openid/connect/keys"
    assert doc["id_token_signing_alg_values_supported"] == ["RS256"]


async def test_authorize_is_also_served_on_the_workspace_domain(slack: Slack) -> None:
    client_id, _ = creds(slack)
    r = await slack.client.get(
        "https://halcyonadvisory.slack.com/oauth/v2/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "state": "xyz",
            "scope": "chat:write",
            "login_hint": "p018",
        },
    )
    body = await exchange(slack, code_of(r))
    assert body["ok"] is True and body["authed_user"]["id"] == slack.uid("p018")
    legacy = await slack.client.get(
        "https://halcyonadvisory.slack.com/oauth",
        params={
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "state": "xyz",
            "scope": "chat:write",
            "login_hint": "p018",
        },
    )
    assert legacy.status_code == 302


async def test_authorize_through_the_prefix_gateway_builds_picker_links(slack: Slack) -> None:
    client_id, _ = creds(slack)
    transport = httpx.ASGITransport(app=slack.hub.gateway)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:44080") as client:
        page = await client.get(
            "/slack/oauth/v2/authorize",
            params={"client_id": client_id, "redirect_uri": REDIRECT, "scope": "chat:write"},
        )
    assert page.status_code == 200
    assert 'href="http://localhost:44080/slack/oauth/v2/authorize?' in page.text
