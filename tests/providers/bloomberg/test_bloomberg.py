"""End-to-end HTTP, ACL, command engine, UI shell, and MCP tests for the Bloomberg emulator."""

from __future__ import annotations

import ast
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import discover_mcp_specs
from emulators.testing.helpers import bearer, mint

HOST_BASE = "https://bloomberg.emulators.local"
MCP_HOST_BASE = "https://mcp.bloomberg.emulators.local"
PREFIX_BASE = "http://localhost:44080/bloomberg"
PORT_BASE = "http://localhost:44172"
QT_BASE = "https://api01.iq.questrade.com"


async def _mcp_rpc(
    client: httpx.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    url: str = f"{HOST_BASE}/_emulator/mcp",
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = await client.post(
        url,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_provider_metadata_deterministic_seed_and_no_cross_provider_imports() -> None:
    hub1 = EmulatorHub(providers=["bloomberg"], anchor="2026-10-16")
    hub2 = EmulatorHub(providers=["bloomberg"], anchor="2026-10-16")

    provider = hub1.providers["bloomberg"]
    assert provider.name == "bloomberg"
    assert provider.default_port == 44172
    assert provider.hosts == ("bloomberg.emulators.local",)

    s1 = hub1.contexts["bloomberg"].store
    s2 = hub2.contexts["bloomberg"].store
    assert len(s1["securities"]) == 1 + len(hub1.world.clients)
    assert s1["securities"].ids() == s2["securities"].ids()
    assert s1["watchlists"].ids() == s2["watchlists"].ids()
    assert s1["command_history"].ids() == s2["command_history"].ids()

    hag = s1["securities"].get("HAG")
    hag001 = s1["securities"].get("HAG001")
    assert hag is not None and hag["last_price"] == 100.0
    assert hag001 is not None and hag001["last_price"] == 102.5

    # Provider package must never import across providers (e.g. questrade).
    pkg_dir = Path(__file__).resolve().parents[3] / "src" / "emulators" / "providers" / "bloomberg"
    py_files = list(pkg_dir.glob("*.py"))
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "questrade" not in alias.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "questrade" not in node.module

    # Empty seed mode must initialize cleanly.
    empty_hub = EmulatorHub(providers=["bloomberg"], seed_mode="empty")
    assert len(empty_hub.contexts["bloomberg"].store["securities"]) == 0


async def test_ticker_and_last_price_match_questrade_without_importing(make_client: Any) -> None:
    async with make_client("bloomberg", "questrade") as client:
        bbg_hdr = bearer(await mint(client, HOST_BASE, user="p001"))
        qt_hdr = bearer(await mint(client, QT_BASE, user="p001"))

        sec_list = (await client.get(f"{HOST_BASE}/v1/securities", headers=bbg_hdr)).json()
        assert sec_list["count"] >= 25

        for ticker in ("HAG", "HAG001", "HAG005", "HAG024"):
            bbg_des = (await client.get(f"{HOST_BASE}/v1/securities/{ticker}", headers=bbg_hdr)).json()
            qt_sym = (
                await client.get(f"{QT_BASE}/v1/symbols", params={"names": ticker}, headers=qt_hdr)
            ).json()["symbols"][0]
            qt_quote = (
                await client.get(f"{QT_BASE}/v1/markets/quotes/{qt_sym['symbolId']}", headers=qt_hdr)
            ).json()["quotes"][0]
            assert bbg_des["ticker"] == qt_sym["symbol"]
            assert bbg_des["last_price"] == qt_quote["lastTradePrice"]


async def test_auth_fail_closed_delegated_acl_and_oauth_refresh(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        # Missing / invalid / expired auth -> 401
        missing = await client.get(f"{HOST_BASE}/v1/securities")
        assert missing.status_code == 401
        assert "www-authenticate" in missing.headers
        assert missing.json()["error"]["code"] == "UNAUTHENTICATED"

        bad = await client.get(f"{HOST_BASE}/v1/securities", headers=bearer("bbg-invalid-token"))
        assert bad.status_code == 401
        assert bad.json()["error"]["code"] == "INVALID_TOKEN"

        short_tok = await mint(client, HOST_BASE, user="p001", expires_in=5)
        client.hub.clock.advance(timedelta(seconds=30))
        expired = await client.get(f"{HOST_BASE}/v1/session", headers=bearer(short_tok))
        assert expired.status_code == 401

        # App-only, external contact, and inactive/departed employee -> 403
        app_tok = await mint(client, HOST_BASE, app_only=True)
        assert (await client.get(f"{HOST_BASE}/v1/session", headers=bearer(app_tok))).status_code == 403

        ext_id = client.hub.world.external_people[0].id
        ext_tok = await mint(client, HOST_BASE, user=ext_id)
        assert (await client.get(f"{HOST_BASE}/v1/session", headers=bearer(ext_tok))).status_code == 403

        inactive_emp = next(p for p in client.hub.world.employees if not p.active)
        inactive_tok = await mint(client, HOST_BASE, user=inactive_emp.id)
        assert (await client.get(f"{HOST_BASE}/v1/session", headers=bearer(inactive_tok))).status_code == 403

        # Read-only scope allows reads, denies watchlist/history mutations
        ro_hdr = bearer(await mint(client, HOST_BASE, user="p001", scopes=["terminal:read"]))
        assert (await client.get(f"{HOST_BASE}/v1/securities", headers=ro_hdr)).status_code == 200
        ro_des = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=ro_hdr,
            json={"command": "HAG US Equity DES"},
        )
        assert ro_des.status_code == 200
        ro_add = await client.post(f"{HOST_BASE}/v1/watchlist", headers=ro_hdr, json={"ticker": "HAG015"})
        assert ro_add.status_code == 403
        ro_mon_cmd = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=ro_hdr,
            json={"command": "MON ADD HAG015"},
        )
        assert ro_mon_cmd.status_code == 403
        assert (await client.delete(f"{HOST_BASE}/v1/history", headers=ro_hdr)).status_code == 403

        # Strict per-user delegated isolation between p001 and p018
        hdr_p001 = bearer(await mint(client, HOST_BASE, user="p001"))
        hdr_p018 = bearer(await mint(client, HOST_BASE, user="p018"))

        assert (await client.get(f"{HOST_BASE}/v1/users/p001/watchlist", headers=hdr_p001)).status_code == 200
        assert (await client.get(f"{HOST_BASE}/v1/users/p018/watchlist", headers=hdr_p001)).status_code == 403
        assert (await client.get(f"{HOST_BASE}/v1/users/p018/history", headers=hdr_p001)).status_code == 403

        p018_wl_before = (await client.get(f"{HOST_BASE}/v1/watchlist", headers=hdr_p018)).json()["items"]
        p018_hist_before = (await client.get(f"{HOST_BASE}/v1/history", headers=hdr_p018)).json()["entries"]

        # Pick a ticker not in p001's seeded watchlist and add it
        p001_wl_tickers = {
            item["ticker"]
            for item in (await client.get(f"{HOST_BASE}/v1/watchlist", headers=hdr_p001)).json()["items"]
        }
        candidate = next(f"HAG{i:03d}" for i in range(1, 25) if f"HAG{i:03d}" not in p001_wl_tickers)
        added = await client.post(f"{HOST_BASE}/v1/watchlist", headers=hdr_p001, json={"ticker": candidate})
        assert added.status_code == 201
        await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=hdr_p001,
            json={"command": f"{candidate} US Equity DES"},
        )

        # p018's watchlist and history remain untouched
        p018_wl_after = (await client.get(f"{HOST_BASE}/v1/watchlist", headers=hdr_p018)).json()["items"]
        p018_hist_after = (await client.get(f"{HOST_BASE}/v1/history", headers=hdr_p018)).json()["entries"]
        assert p018_wl_after == p018_wl_before
        assert p018_hist_after == p018_hist_before

        # OAuth2 refresh_token rotation
        tok_resp = await client.post(
            f"{HOST_BASE}/oauth2/token",
            data={"grant_type": "refresh_token", "refresh_token": "local-bloomberg-refresh"},
        )
        assert tok_resp.status_code == 200, tok_resp.text
        tok_data = tok_resp.json()
        assert tok_data["token_type"] == "Bearer"
        assert tok_data["refresh_token"] != "local-bloomberg-refresh"

        # Single-use replay rejected
        replay = await client.post(
            f"{HOST_BASE}/oauth2/token",
            data={"grant_type": "refresh_token", "refresh_token": "local-bloomberg-refresh"},
        )
        assert replay.status_code == 400
        assert replay.json()["error"]["code"] == "INVALID_GRANT"

        # Issued Bearer works on /v1/session
        sess = await client.get(f"{HOST_BASE}/v1/session", headers=bearer(tok_data["access_token"]))
        assert sess.status_code == 200
        assert sess.json()["user"]["id"] == "p001"


async def test_commands_des_gp_hp_mon_help_history_and_validation(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        hdr = bearer(await mint(client, HOST_BASE, user="p001"))

        # DES via command line
        des_resp = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=hdr,
            json={"command": "HAG001 US Equity DES"},
        )
        assert des_resp.status_code == 200, des_resp.text
        des = des_resp.json()
        assert des["view"] == "DES"
        assert des["security"] == "HAG001 US Equity"
        assert des["data"]["ticker"] == "HAG001"
        assert des["data"]["last_price"] == 102.5
        assert des["data"]["figi"].startswith("BBG000")
        assert des["data"]["isin"].startswith("US")

        # GP price chart via function-only command with active_security
        gp_resp = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=hdr,
            json={"command": "GP 1M", "active_security": "HAG001 US Equity"},
        )
        assert gp_resp.status_code == 200
        gp = gp_resp.json()
        assert gp["view"] == "GP"
        assert gp["security"] == "HAG001 US Equity"
        assert gp["data"]["range"] == "1M"
        assert len(gp["data"]["bars"]) == 22
        assert gp["data"]["bars"][-1]["close"] == 102.5
        assert gp["data"]["summary"]["period_high"] >= gp["data"]["summary"]["period_low"]

        # HP historical price table aligns with GP on overlapping dates
        hp_resp = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=hdr,
            json={"command": "HAG001 US Equity HP 10"},
        )
        assert hp_resp.status_code == 200
        hp = hp_resp.json()
        assert hp["view"] == "HP"
        assert len(hp["data"]["rows"]) == 10
        assert hp["data"]["rows"][0]["date"] == gp["data"]["bars"][-1]["date"]
        assert hp["data"]["rows"][0]["close"] == gp["data"]["bars"][-1]["close"]

        # MON add & remove via command line and REST
        wl_existing = {
            item["ticker"]
            for item in (await client.get(f"{HOST_BASE}/v1/watchlist", headers=hdr)).json()["items"]
        }
        new_ticker = next(f"HAG{i:03d}" for i in range(1, 25) if f"HAG{i:03d}" not in wl_existing)

        mon_add = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=hdr,
            json={"command": f"MON ADD {new_ticker} US Equity"},
        )
        assert mon_add.status_code == 200
        assert mon_add.json()["view"] == "MON"
        assert any(i["ticker"] == new_ticker for i in mon_add.json()["data"]["items"])

        # Duplicate add -> 409
        dup = await client.post(f"{HOST_BASE}/v1/watchlist", headers=hdr, json={"ticker": new_ticker})
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "ALREADY_IN_WATCHLIST"

        mon_del = await client.post(
            f"{HOST_BASE}/v1/commands",
            headers=hdr,
            json={"command": f"MON DEL {new_ticker}"},
        )
        assert mon_del.status_code == 200
        assert all(i["ticker"] != new_ticker for i in mon_del.json()["data"]["items"])

        # Deleting missing ticker -> 404
        missing_del = await client.delete(f"{HOST_BASE}/v1/watchlist/{new_ticker}", headers=hdr)
        assert missing_del.status_code == 404
        assert missing_del.json()["error"]["code"] == "NOT_IN_WATCHLIST"

        # SECF, HELP, and HISTORY
        secf = await client.post(f"{HOST_BASE}/v1/commands", headers=hdr, json={"command": "SECF HAG00"})
        assert secf.status_code == 200
        assert secf.json()["view"] == "SECF"
        assert secf.json()["data"]["count"] >= 9

        help_resp = await client.post(f"{HOST_BASE}/v1/commands", headers=hdr, json={"command": "HELP"})
        assert help_resp.status_code == 200
        assert help_resp.json()["view"] == "HELP"
        assert any(c["mnemonic"] == "DES" for c in help_resp.json()["data"]["commands"])

        help_gp = await client.get(f"{HOST_BASE}/v1/help", params={"topic": "GP"}, headers=hdr)
        assert help_gp.status_code == 200
        assert len(help_gp.json()["commands"]) == 1

        hist_resp = await client.post(f"{HOST_BASE}/v1/commands", headers=hdr, json={"command": "HISTORY"})
        assert hist_resp.status_code == 200
        commands_logged = [entry["command"] for entry in hist_resp.json()["data"]["entries"]]
        assert "HAG001 US Equity DES" in commands_logged
        assert "GP 1M" in commands_logged

        # Clear history
        cleared = await client.delete(f"{HOST_BASE}/v1/history", headers=hdr)
        assert cleared.status_code == 200
        assert (await client.get(f"{HOST_BASE}/v1/history", headers=hdr)).json()["count"] == 0

        # Validation errors
        for bad_cmd, expected_status in (
            ("", 400),
            ("   ", 400),
            ("X" * 300, 400),
            ("INVALIDFN", 400),
            ("MON BOGUS HAG", 400),
            ("ZZZZ US Equity DES", 404),
            ("HAG LN Equity DES", 400),
            ("HAG US Equity GP 999", 400),
            ("HAG US Equity HP abc", 400),
        ):
            r = await client.post(f"{HOST_BASE}/v1/commands", headers=hdr, json={"command": bad_cmd})
            assert r.status_code == expected_status, f"{bad_cmd!r} -> {r.status_code} ({r.text})"

        bad_days = await client.get(
            f"{HOST_BASE}/v1/securities/HAG/history",
            params={"days": "500"},
            headers=hdr,
        )
        assert bad_days.status_code == 400
        bad_limit = await client.get(f"{HOST_BASE}/v1/securities", params={"limit": "0"}, headers=hdr)
        assert bad_limit.status_code == 400


async def test_set_price_action_and_reset_restores_seeded_state(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        hdr = bearer(await mint(client, HOST_BASE, user="p001"))

        # Mutate price via control-plane action
        upd = await client.post(
            f"{HOST_BASE}/_emulator/actions/set_price",
            json={"ticker": "HAG", "price": 112.75},
        )
        assert upd.status_code == 200, upd.text
        assert upd.json()["last_price"] == 112.75

        # DES, GP, HP, and MON immediately reflect the updated price
        des = (await client.get(f"{HOST_BASE}/v1/securities/HAG", headers=hdr)).json()
        gp_r = await client.get(f"{HOST_BASE}/v1/securities/HAG/chart", params={"range": "1M"}, headers=hdr)
        hp_r = await client.get(f"{HOST_BASE}/v1/securities/HAG/history", params={"days": "5"}, headers=hdr)
        gp = gp_r.json()
        hp = hp_r.json()
        wl = (await client.get(f"{HOST_BASE}/v1/watchlist", headers=hdr)).json()
        assert des["last_price"] == 112.75
        assert gp["bars"][-1]["close"] == 112.75
        assert hp["rows"][0]["close"] == 112.75
        assert next(i for i in wl["items"] if i["ticker"] == "HAG")["last_price"] == 112.75

        # Invalid price payloads rejected
        for bad_price in (-10, 0, 100.123, True, "not-a-number"):
            r = await client.post(
                f"{HOST_BASE}/_emulator/actions/set_price",
                json={"ticker": "HAG", "price": bad_price},
            )
            assert r.status_code == 400

        # Mutate watchlist & history, then reset
        await client.delete(f"{HOST_BASE}/v1/watchlist/HAG", headers=hdr)
        await client.delete(f"{HOST_BASE}/v1/history", headers=hdr)
        assert (await client.post(f"{HOST_BASE}/_emulator/reset")).status_code == 200

        hdr_after = bearer(await mint(client, HOST_BASE, user="p001"))
        des_after = (await client.get(f"{HOST_BASE}/v1/securities/HAG", headers=hdr_after)).json()
        wl_after = (await client.get(f"{HOST_BASE}/v1/watchlist", headers=hdr_after)).json()
        hist_after = (await client.get(f"{HOST_BASE}/v1/history", headers=hdr_after)).json()
        assert des_after["last_price"] == 100.0
        assert any(i["ticker"] == "HAG" for i in wl_after["items"])
        assert hist_after["count"] == 3


async def test_ui_shell_offline_dom_safe_and_all_routing_modes(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        # 1. Host mode: https://bloomberg.emulators.local/ui
        ui_host = await client.get(f"{HOST_BASE}/ui")
        assert ui_host.status_code == 200
        assert "text/html" in ui_host.headers["content-type"]
        assert ui_host.headers.get("cache-control") == "no-store"
        assert "content-security-policy" in ui_host.headers
        html = ui_host.text

        # Self-contained offline & DOM-safe checks
        assert "https://" not in html
        http_urls = re.findall(r"http://[^\s'\"<>]+", html)
        assert all(u == "http://www.w3.org/2000/svg" for u in http_urls)
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "localStorage",
            "sessionStorage",
            "document.cookie",
        ):
            assert forbidden not in html, f"Found forbidden sink/storage token: {forbidden}"

        # Relative fetch('./...') paths & Bloomberg terminal features present
        for expected in (
            "./_emulator/tokens",
            "./v1/session",
            "./v1/securities",
            "./v1/watchlist",
            "./v1/history",
            "./v1/commands",
            "DES",
            "GP",
            "HP",
            "MON",
            "HELP",
            "&lt;GO&gt;",
            "p001",
        ):
            assert expected in html

        # Simulate browser relative fetch('./...') resolution across all 3 routing modes:
        # Mode 1: Host routing
        host_tok_url = urljoin(f"{HOST_BASE}/ui", "./_emulator/tokens")
        host_sec_url = urljoin(f"{HOST_BASE}/ui", "./v1/securities")
        tok_r = await client.post(host_tok_url, json={"user": "p001"})
        assert tok_r.status_code == 200
        sec_r = await client.get(host_sec_url, headers=bearer(tok_r.json()["access_token"]))
        assert sec_r.status_code == 200 and sec_r.json()["count"] >= 25

        # Mode 2: Gateway prefix routing (/bloomberg/ui -> /bloomberg/...)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway),
            base_url="http://localhost:44080",
        ) as gw_client:
            ui_gw = await gw_client.get("/bloomberg/ui")
            assert ui_gw.status_code == 200
            gw_tok_url = urljoin(f"{PREFIX_BASE}/ui", "./_emulator/tokens")
            gw_sec_url = urljoin(f"{PREFIX_BASE}/ui", "./v1/securities")
            assert gw_tok_url == f"{PREFIX_BASE}/_emulator/tokens"
            assert gw_sec_url == f"{PREFIX_BASE}/v1/securities"
            gw_tok = await gw_client.post(gw_tok_url, json={"user": "p001"})
            assert gw_tok.status_code == 200
            gw_sec = await gw_client.get(gw_sec_url, headers=bearer(gw_tok.json()["access_token"]))
            assert gw_sec.status_code == 200 and gw_sec.json()["count"] >= 25

        # Mode 3: Dedicated port mode (app mounted directly at root on :44172)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.apps["bloomberg"]),
            base_url=PORT_BASE,
        ) as port_client:
            ui_port = await port_client.get("/ui")
            assert ui_port.status_code == 200
            port_tok_url = urljoin(f"{PORT_BASE}/ui", "./_emulator/tokens")
            port_sec_url = urljoin(f"{PORT_BASE}/ui", "./v1/securities")
            assert port_tok_url == f"{PORT_BASE}/_emulator/tokens"
            assert port_sec_url == f"{PORT_BASE}/v1/securities"
            p_tok = await port_client.post(port_tok_url, json={"user": "p001"})
            assert p_tok.status_code == 200
            p_sec = await port_client.get(port_sec_url, headers=bearer(p_tok.json()["access_token"]))
            assert p_sec.status_code == 200 and p_sec.json()["count"] >= 25


async def test_mcp_server_discovery_tools_resources_and_acl(make_client: Any) -> None:
    specs = discover_mcp_specs()
    assert "bloomberg" in specs
    spec = specs["bloomberg"]
    assert spec.server_name == "bloomberg-mcp"
    assert spec.matches_official is False
    assert spec.official_status == "custom-full"

    async with make_client("bloomberg") as client:
        # Initialize via mcp.bloomberg.emulators.local host
        init = await _mcp_rpc(client, "initialize", url=f"{MCP_HOST_BASE}/mcp")
        info = init["result"]["serverInfo"]
        assert info["name"] == "bloomberg-mcp"
        assert info["matchesOfficial"] is False
        assert info["officialStatus"] == "custom-full"

        # List tools
        listed = await _mcp_rpc(client, "tools/list", req_id=2)
        tool_names = {t["name"] for t in listed["result"]["tools"]}
        assert {
            "list_securities",
            "get_security_description",
            "get_price_chart",
            "get_historical_prices",
            "get_watchlist",
            "add_to_watchlist",
            "remove_from_watchlist",
            "run_terminal_command",
            "get_command_history",
            "get_help",
        }.issubset(tool_names)

        # Clear request journal to verify MCP tools execute via real HTTP
        client.hub.contexts["bloomberg"].journal.clear()

        des_call = await _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_security_description", "arguments": {"ticker": "HAG001 US Equity"}},
            req_id=3,
        )
        assert des_call["result"]["isError"] is False
        des_payload = json.loads(des_call["result"]["content"][0]["text"])
        assert des_payload["ticker"] == "HAG001"
        assert des_payload["last_price"] == 102.5

        # Verify the underlying HTTP request was captured by the request journal
        journal_paths = [entry["path"] for entry in client.hub.contexts["bloomberg"].journal.entries()]
        assert any(path.startswith("/v1/securities/") for path in journal_paths)

        cmd_call = await _mcp_rpc(
            client,
            "tools/call",
            {"name": "run_terminal_command", "arguments": {"command": "HAG US Equity GP 1M"}},
            req_id=4,
        )
        assert cmd_call["result"]["isError"] is False
        cmd_payload = json.loads(cmd_call["result"]["content"][0]["text"])
        assert cmd_payload["view"] == "GP"
        assert len(cmd_payload["data"]["bars"]) == 22

        # Delegated ACL via MCP Bearer token (p018 isolated from p001, app_only rejected)
        p018_hdr = bearer(await mint(client, HOST_BASE, user="p018"))
        wl_p018 = await _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_watchlist", "arguments": {}},
            req_id=5,
            headers=p018_hdr,
        )
        assert wl_p018["result"]["isError"] is False
        assert json.loads(wl_p018["result"]["content"][0]["text"])["owner"] == "p018"

        app_hdr = bearer(await mint(client, HOST_BASE, app_only=True))
        denied = await _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_watchlist", "arguments": {}},
            req_id=6,
            headers=app_hdr,
        )
        assert denied["result"]["isError"] is True
        assert "403" in denied["result"]["content"][0]["text"]

        # Resources and prompts
        res_read = await _mcp_rpc(
            client,
            "resources/read",
            {"uri": "bloomberg://securities"},
            req_id=7,
        )
        assert json.loads(res_read["result"]["contents"][0]["text"])["count"] >= 25

        prompt_get = await _mcp_rpc(
            client,
            "prompts/get",
            {"name": "equity_research_brief", "arguments": {"ticker": "HAG001"}},
            req_id=8,
        )
        assert "HAG001 US Equity" in prompt_get["result"]["messages"][0]["content"]["text"]
