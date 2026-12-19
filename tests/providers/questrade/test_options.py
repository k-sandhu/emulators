"""Tests for Questrade market data batch endpoints, option chains, and option quotes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

HOST = "https://api01.iq.questrade.com"
PRACTICE_HOST = "https://api01.iq.practice.questrade.com"
GATEWAY_PREFIX = "http://localhost:44080/questrade"
API = HOST + "/v1"
OPTION_QUOTES = API + "/markets/quotes/options"


async def test_large_symbol_and_offset_return_questrade_error(make_client: Any) -> None:
    async with make_client("questrade") as c:
        auth = bearer(await mint(c, HOST, user="p001", scopes=["read_md"]))
        for prefix in ("/symbols?ids=", "/markets/quotes/", "/symbols/search?prefix=HAG&offset="):
            response = await c.get(API + prefix + "9" * 4500, headers=auth)
            assert response.status_code == 400 and response.json()["code"] == 1002


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_number(value: Any) -> bool:
    return type(value) in (int, float)


def _assert_iso(value: Any) -> datetime:
    assert isinstance(value, str)
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None
    return parsed


def _collect_option_ids(chain: dict[str, Any]) -> list[int]:
    ids: list[int] = []
    for expiry in chain["options"]:
        for root in expiry["chainPerRoot"]:
            for row in root["chainPerStrikePrice"]:
                ids.append(row["callSymbolId"])
                ids.append(row["putSymbolId"])
    return ids


async def test_markets_symbols_batch_and_equity_quotes_batch(make_client: Any) -> None:
    async with make_client("questrade") as c:
        md_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_md"]))
        acc_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_acc"]))
        other_headers = bearer(await mint(c, HOST, user="p001", scopes=["other"]))

        markets = await c.get(API + "/markets", headers=md_headers)
        assert markets.status_code == 200
        venues = {row["name"]: row for row in markets.json()["markets"]}
        assert {"NYSE", "OPRA", "TSX"} <= venues.keys()
        assert venues["NYSE"]["currency"] == "USD"
        assert venues["OPRA"]["currency"] == "USD"
        assert venues["TSX"]["currency"] == "CAD"
        for row in venues.values():
            _assert_iso(row["startTime"])
            _assert_iso(row["endTime"])
            _assert_iso(row["extendedStartTime"])
            _assert_iso(row["extendedEndTime"])

        assert (await c.get(API + "/markets", headers=acc_headers)).status_code == 403
        assert (await c.get(API + "/markets")).json()["code"] == 1014

        names_query = {"names": "hag, HAG001, HAG.TO, HAG"}
        batch = await c.get(API + "/symbols", params=names_query, headers=md_headers)
        assert batch.status_code == 200
        symbols = batch.json()["symbols"]
        assert [s["symbol"] for s in symbols] == ["HAG", "HAG001", "HAG.TO"]
        assert [s["symbolId"] for s in symbols] == [800000, 800002, 800001]
        assert [s["hasOptions"] for s in symbols] == [True, True, False]

        acc_sym = await c.get(API + "/symbols", params={"names": "HAG"}, headers=acc_headers)
        assert acc_sym.status_code == 200
        other_sym = await c.get(API + "/symbols", params={"names": "HAG"}, headers=other_headers)
        assert other_sym.status_code == 403
        bad_names = await c.get(API + "/symbols", params={"names": "HAG,"}, headers=md_headers)
        assert bad_names.status_code == 400 and bad_names.json()["code"] == 1002
        missing_sym = await c.get(API + "/symbols", params={"names": "NOPE"}, headers=md_headers)
        assert missing_sym.status_code == 404 and missing_sym.json()["code"] == 1019
        zero_id = await c.get(API + "/symbols", params={"ids": "0"}, headers=md_headers)
        assert zero_id.status_code == 400 and zero_id.json()["code"] == 1002

        quotes_url = API + "/markets/quotes"
        quotes_resp = await c.get(quotes_url, params={"ids": "800000, 800002"}, headers=md_headers)
        assert quotes_resp.status_code == 200
        quotes = quotes_resp.json()["quotes"]
        assert [q["symbolId"] for q in quotes] == [800000, 800002]
        assert [q["symbol"] for q in quotes] == ["HAG", "HAG001"]
        bad_q_names = await c.get(quotes_url, params={"names": "HAG"}, headers=md_headers)
        assert bad_q_names.status_code == 400 and bad_q_names.json()["code"] == 1002
        bad_q_id = await c.get(quotes_url, params={"ids": "abc"}, headers=md_headers)
        assert bad_q_id.status_code == 400 and bad_q_id.json()["code"] == 1002
        missing_q = await c.get(quotes_url, params={"ids": "999999"}, headers=md_headers)
        assert missing_q.status_code == 404 and missing_q.json()["code"] == 1019
        forbidden_q = await c.get(quotes_url, params={"ids": "800000"}, headers=acc_headers)
        assert forbidden_q.status_code == 403 and forbidden_q.json()["code"] == 1016


async def test_symbol_option_chain_shape_permissions_and_errors(make_client: Any) -> None:
    async with make_client("questrade") as c:
        md_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_md"]))
        acc_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_acc"]))
        app_headers = bearer(await mint(c, HOST, app_only=True, scopes=["read_md"]))

        assert (await c.get(API + "/symbols/800000/options")).json()["code"] == 1014
        bad_token = await c.get(API + "/symbols/800000/options", headers=bearer("invalid-token"))
        assert bad_token.status_code == 401 and bad_token.json()["code"] == 1017
        forbidden_scope = await c.get(API + "/symbols/800000/options", headers=acc_headers)
        assert forbidden_scope.status_code == 403 and forbidden_scope.json()["code"] == 1016
        forbidden_app = await c.get(API + "/symbols/800000/options", headers=app_headers)
        assert forbidden_app.status_code == 403 and forbidden_app.json()["code"] == 1016

        for bad_sid in ("abc", "0", "-10"):
            bad = await c.get(f"{API}/symbols/{bad_sid}/options", headers=md_headers)
            assert bad.status_code == 400 and bad.json()["code"] == 1002

        missing = await c.get(API + "/symbols/999999/options", headers=md_headers)
        assert missing.status_code == 404 and missing.json()["code"] == 1019

        cad = await c.get(API + "/symbols/800001/options", headers=md_headers)
        assert cad.status_code == 200 and cad.json() == {"options": []}

        resp = await c.get(API + "/symbols/800000/options", headers=md_headers)
        assert resp.status_code == 200
        options = resp.json()["options"]
        assert len(options) >= 3

        seen_ids: set[int] = set()
        prev_expiry: datetime | None = None
        for entry in options:
            exp_dt = _assert_iso(entry["expiryDate"])
            assert exp_dt.date() > c.hub.world.anchor.date()
            if prev_expiry is not None:
                assert exp_dt > prev_expiry
            prev_expiry = exp_dt
            assert entry["optionExerciseType"] == "American"
            assert entry["listingExchange"] == "OPRA"
            roots = entry["chainPerRoot"]
            assert len(roots) == 1
            root = roots[0]
            assert root["root"] == "HAG"
            assert root["multiplier"] == 100
            strikes = root["chainPerStrikePrice"]
            assert len(strikes) >= 5
            strike_values = [row["strikePrice"] for row in strikes]
            assert strike_values == sorted(strike_values)
            assert len(set(strike_values)) == len(strike_values)
            for row in strikes:
                assert _is_number(row["strikePrice"]) and row["strikePrice"] > 0
                for key in ("callSymbolId", "putSymbolId"):
                    oid = row[key]
                    assert _is_int(oid) and oid > 0
                    assert oid not in seen_ids
                    seen_ids.add(oid)

        first_call = options[0]["chainPerRoot"][0]["chainPerStrikePrice"][0]["callSymbolId"]
        sym_lookup = await c.get(f"{API}/symbols/{first_call}", headers=md_headers)
        assert sym_lookup.status_code == 200
        opt_sym = sym_lookup.json()["symbols"][0]
        assert opt_sym["symbolId"] == first_call
        assert opt_sym["securityType"] == "Option"
        assert opt_sym["underlyingId"] == 800000
        assert opt_sym["listingExchange"] == "OPRA"


async def test_option_quotes_payload_greeks_and_validation(make_client: Any) -> None:
    async with make_client("questrade") as c:
        md_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_md"]))
        acc_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_acc"]))

        hag_chain = (await c.get(API + "/symbols/800000/options", headers=md_headers)).json()
        first_strikes = hag_chain["options"][0]["chainPerRoot"][0]["chainPerStrikePrice"]
        atm_row = first_strikes[len(first_strikes) // 2]
        call_id = atm_row["callSymbolId"]
        put_id = atm_row["putSymbolId"]

        client_chain = (await c.get(API + "/symbols/800002/options", headers=md_headers)).json()
        client_strikes = client_chain["options"][0]["chainPerRoot"][0]["chainPerStrikePrice"]
        client_call_id = client_strikes[2]["callSymbolId"]

        resp = await c.post(
            OPTION_QUOTES,
            headers=md_headers,
            json={"ids": [put_id, call_id, client_call_id]},
        )
        assert resp.status_code == 200
        quotes = resp.json()["quotes"]
        assert [q["symbolId"] for q in quotes] == [put_id, call_id, client_call_id]
        assert [q["underlyingId"] for q in quotes] == [800000, 800000, 800002]

        for q in quotes:
            assert _is_int(q["symbolId"]) and q["symbolId"] > 0
            assert _is_int(q["underlyingId"]) and q["underlyingId"] > 0
            for price_key in ("bidPrice", "askPrice", "lastTradePrice"):
                assert _is_number(q[price_key]) and q[price_key] > 0
            assert q["bidPrice"] <= q["lastTradePrice"] <= q["askPrice"]
            assert q["bidPrice"] < q["askPrice"]
            for int_key in ("bidSize", "askSize", "lastTradeSize", "volume", "openInterest", "delay"):
                assert _is_int(q[int_key])
            assert q["bidSize"] > 0 and q["askSize"] > 0 and q["lastTradeSize"] > 0
            assert q["volume"] >= 0 and q["openInterest"] > 0 and q["delay"] == 0
            assert type(q["isHalted"]) is bool and q["isHalted"] is False
            assert _is_number(q["volatility"]) and q["volatility"] > 0
            for greek in ("delta", "gamma", "theta", "vega", "rho"):
                assert _is_number(q[greek])
            assert q["gamma"] > 0 and q["vega"] > 0 and q["theta"] < 0
            _assert_iso(q["lastTradeTime"])
            _assert_iso(q["quoteTime"])

        put_q, call_q, _ = quotes
        assert -1.0 < put_q["delta"] < 0.0
        assert 0.0 < call_q["delta"] < 1.0
        assert put_q["rho"] < 0.0 and call_q["rho"] > 0.0
        assert call_q["delta"] - put_q["delta"] == pytest.approx(1.0, abs=1e-4)

        all_ids: list[int] = []
        for underlying_id in (800000, 800002, 800004, 800006):
            ch = (await c.get(f"{API}/symbols/{underlying_id}/options", headers=md_headers)).json()
            all_ids.extend(_collect_option_ids(ch))
        assert len(all_ids) >= 101

        max_batch = await c.post(OPTION_QUOTES, headers=md_headers, json={"ids": all_ids[:100]})
        assert max_batch.status_code == 200
        assert [q["symbolId"] for q in max_batch.json()["quotes"]] == all_ids[:100]

        too_many = await c.post(OPTION_QUOTES, headers=md_headers, json={"ids": all_ids[:101]})
        assert too_many.status_code == 400 and too_many.json()["code"] == 1002

        invalid_payloads: list[tuple[Any, int]] = [
            ({}, 1004),
            ({"ids": None}, 1004),
            ([], 1002),
            ("not-an-object", 1002),
            ({"ids": []}, 1002),
            ({"ids": "9000000"}, 1002),
            ({"ids": [call_id, call_id]}, 1002),
            ({"ids": [0]}, 1002),
            ({"ids": [-5]}, 1002),
            ({"ids": [True]}, 1002),
            ({"ids": [False]}, 1002),
            ({"ids": [float(call_id)]}, 1002),
            ({"ids": [str(call_id)]}, 1002),
            ({"ids": [None]}, 1002),
        ]
        for bad_body, expected_code in invalid_payloads:
            bad = await c.post(OPTION_QUOTES, headers=md_headers, json=bad_body)
            assert bad.status_code == 400 and bad.json()["code"] == expected_code

        malformed = await c.post(
            OPTION_QUOTES,
            headers={**md_headers, "content-type": "application/json"},
            content=b"{broken",
        )
        assert malformed.status_code == 400 and malformed.json()["code"] == 1002

        # Auth runs before body parsing.
        unauth = await c.post(
            OPTION_QUOTES,
            headers={"content-type": "application/json"},
            content=b"{broken",
        )
        assert unauth.status_code == 401 and unauth.json()["code"] == 1014
        wrong_scope = await c.post(OPTION_QUOTES, headers=acc_headers, json={"ids": [call_id]})
        assert wrong_scope.status_code == 403 and wrong_scope.json()["code"] == 1016

        for unknown_id in (9999999, 800000):
            not_found = await c.post(OPTION_QUOTES, headers=md_headers, json={"ids": [unknown_id]})
            assert not_found.status_code == 404 and not_found.json()["code"] == 1019

        wrong_method = await c.get(OPTION_QUOTES, headers=md_headers)
        assert wrong_method.status_code == 405 and wrong_method.json()["code"] == 1012


async def test_options_determinism_repricing_reset_and_hosts(make_client: Any) -> None:
    hub_a = EmulatorHub(providers=["questrade"], anchor="2026-10-16", seed="option-determinism")
    hub_b = EmulatorHub(providers=["questrade"], anchor="2026-10-16", seed="option-determinism")
    async with (
        httpx.AsyncClient(transport=hub_a.async_transport()) as ca,
        httpx.AsyncClient(transport=hub_b.async_transport()) as cb,
    ):
        ha = bearer(await mint(ca, HOST, user="p001", scopes=["read_md"]))
        hb = bearer(await mint(cb, HOST, user="p001", scopes=["read_md"]))
        chain_a = (await ca.get(API + "/symbols/800000/options", headers=ha)).json()
        chain_b = (await cb.get(API + "/symbols/800000/options", headers=hb)).json()
        assert chain_a == chain_b
        ids = _collect_option_ids(chain_a)[:10]
        qa = (await ca.post(OPTION_QUOTES, headers=ha, json={"ids": ids})).json()
        qb = (await cb.post(OPTION_QUOTES, headers=hb, json={"ids": ids})).json()
        assert qa == qb

    async with make_client("questrade") as c:
        headers = bearer(await mint(c, HOST, user="p001", scopes=["read_md"]))
        chain = (await c.get(API + "/symbols/800000/options", headers=headers)).json()
        atm = chain["options"][0]["chainPerRoot"][0]["chainPerStrikePrice"][2]
        ids = [atm["callSymbolId"], atm["putSymbolId"]]

        before = (await c.post(OPTION_QUOTES, headers=headers, json={"ids": ids})).json()
        c.hub.clock.advance(timedelta(minutes=5))
        move = await c.post(HOST + "/_emulator/actions/set_quote", json={"symbolId": 800000, "price": 115.0})
        assert move.status_code == 200
        after = (await c.post(OPTION_QUOTES, headers=headers, json={"ids": ids})).json()
        assert after["quotes"][0]["lastTradePrice"] > before["quotes"][0]["lastTradePrice"]
        assert after["quotes"][0]["delta"] > before["quotes"][0]["delta"]
        assert after["quotes"][1]["lastTradePrice"] < before["quotes"][1]["lastTradePrice"]
        assert after["quotes"][1]["delta"] > before["quotes"][1]["delta"]
        assert after["quotes"][0]["quoteTime"] != before["quotes"][0]["quoteTime"]

        assert (await c.post(HOST + "/_emulator/reset")).status_code == 200
        fresh_headers = bearer(await mint(c, HOST, user="p001", scopes=["read_md"]))
        restored = (await c.post(OPTION_QUOTES, headers=fresh_headers, json={"ids": ids})).json()
        assert restored == before

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.hub.gateway)) as gateway:
            for base in (PRACTICE_HOST, GATEWAY_PREFIX):
                alt_chain = await gateway.get(base + "/v1/symbols/800000/options", headers=fresh_headers)
                assert alt_chain.status_code == 200 and alt_chain.json() == chain
                alt_quotes = await gateway.post(
                    base + "/v1/markets/quotes/options", headers=fresh_headers, json={"ids": ids}
                )
                assert alt_quotes.status_code == 200 and alt_quotes.json() == before


async def test_options_share_market_data_quota_bucket() -> None:
    hub = EmulatorHub(
        providers=["questrade"],
        anchor="2026-10-16",
        settings={"questrade": {"USAGE_PLAN": "standard"}},
    )
    hub.clock.freeze(hub.world.anchor)
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=HOST) as client:
        auth = bearer(await mint(client, HOST, user="p018", scopes=["read_acc", "read_md"]))
        chain = await client.get("/v1/symbols/800000/options", headers=auth)
        assert chain.status_code == 200
        assert chain.headers["X-RateLimit-Remaining"] == "19"
        opt_id = chain.json()["options"][0]["chainPerRoot"][0]["chainPerStrikePrice"][2]["callSymbolId"]

        calls = [
            ("GET", "/v1/markets", None),
            ("GET", "/v1/symbols?names=HAG,HAG001", None),
            ("GET", "/v1/markets/quotes?ids=800000,800002", None),
            ("POST", "/v1/markets/quotes/options", {"ids": [opt_id]}),
        ]
        for idx in range(19):
            method, path, body = calls[idx % len(calls)]
            res = await client.request(method, path, headers=auth, json=body)
            assert res.status_code == 200
            assert int(res.headers["X-RateLimit-Remaining"]) == 18 - idx

        throttled = await client.post("/v1/markets/quotes/options", headers=auth, json={"ids": [opt_id]})
        assert throttled.status_code == 429
        assert throttled.json()["code"] == 1006
        assert throttled.headers["Retry-After"] == "1"

        # Account endpoints use a separate 30/sec counter.
        accounts = await client.get("/v1/accounts", headers=auth)
        assert accounts.status_code == 200
        assert accounts.headers["X-RateLimit-Remaining"] == "29"

        hub.clock.advance(timedelta(seconds=1))
        recovered = await client.post("/v1/markets/quotes/options", headers=auth, json={"ids": [opt_id]})
        assert recovered.status_code == 200
        assert recovered.headers["X-RateLimit-Remaining"] == "19"
