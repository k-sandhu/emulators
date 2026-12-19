"""Tests for the BLPAPI v3 ReferenceDataResponse HTTP adapter for Bloomberg."""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from emulators.providers.bloomberg.blp_reference import (
    FLOAT_FIELDS,
    INT_FIELDS,
    STRING_FIELDS,
    SUPPORTED_FIELDS,
    quote,
    reference,
)
from emulators.testing.helpers import bearer, mint

HOST_BASE = "https://bloomberg.emulators.local"
PREFIX_BASE = "http://localhost:44080/bloomberg"
PORT_BASE = "http://localhost:44172"

EXPECTED_STRINGS = frozenset({"NAME", "SECURITY_NAME", "TICKER", "CRNCY"})
EXPECTED_FLOATS = frozenset(
    {
        "PX_LAST",
        "PX_BID",
        "PX_ASK",
        "PX_OPEN",
        "PX_HIGH",
        "PX_LOW",
        "PX_CLOSE_1D",
        "CHG_NET_1D",
        "CHG_PCT_1D",
        "CUR_MKT_CAP",
    }
)
EXPECTED_INTS = frozenset({"PX_VOLUME"})
ALL_FIELDS = [
    "NAME",
    "SECURITY_NAME",
    "TICKER",
    "CRNCY",
    "PX_LAST",
    "PX_BID",
    "PX_ASK",
    "PX_OPEN",
    "PX_HIGH",
    "PX_LOW",
    "PX_CLOSE_1D",
    "CHG_NET_1D",
    "CHG_PCT_1D",
    "CUR_MKT_CAP",
    "PX_VOLUME",
]
ERROR_KEYS = {"source", "code", "category", "message", "subcategory"}


def _assert_error_shape(
    error: Any,
    *,
    code: int | None = None,
    category: str | None = None,
    subcategory: str | None = None,
) -> None:
    assert isinstance(error, dict)
    assert set(error) == ERROR_KEYS
    assert error["source"] == "blp"
    assert type(error["code"]) is int
    assert isinstance(error["category"], str) and error["category"]
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["subcategory"], str) and error["subcategory"]
    if code is not None:
        assert error["code"] == code
    if category is not None:
        assert error["category"] == category
    if subcategory is not None:
        assert error["subcategory"] == subcategory


def test_module_has_no_blpapi_store_or_cross_provider_imports_and_exact_field_sets() -> None:
    root = Path(__file__).resolve().parents[3]
    module_path = root / "src" / "emulators" / "providers" / "bloomberg" / "blp_reference.py"
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "blpapi" not in alias.name
                assert "questrade" not in alias.name
                assert "emulators.core.store" not in alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert "blpapi" not in node.module
            assert "questrade" not in node.module
            assert "emulators.core.store" not in node.module

    assert STRING_FIELDS == EXPECTED_STRINGS
    assert FLOAT_FIELDS == EXPECTED_FLOATS
    assert INT_FIELDS == EXPECTED_INTS
    assert SUPPORTED_FIELDS == EXPECTED_STRINGS | EXPECTED_FLOATS | EXPECTED_INTS
    assert len(SUPPORTED_FIELDS) == 15


async def test_reference_all_fields_exact_types_values_and_real_http_journal(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        token = await mint(client, HOST_BASE, user="p001")
        client.headers.update(bearer(token))

        des_hag = (await client.get(f"{HOST_BASE}/v1/securities/HAG")).json()
        des_hag001 = (await client.get(f"{HOST_BASE}/v1/securities/HAG001")).json()

        client.hub.contexts["bloomberg"].journal.clear()

        resp = await reference(
            client,
            {"securities": ["HAG", "HAG001 US Equity"], "fields": ALL_FIELDS},
        )
        assert "responseError" not in resp
        assert set(resp) == {"securityData"}
        items = resp["securityData"]
        assert len(items) == 2

        for seq, (sec_label, raw_des) in enumerate((("HAG", des_hag), ("HAG001 US Equity", des_hag001))):
            item = items[seq]
            assert set(item) == {"security", "sequenceNumber", "fieldData", "fieldExceptions"}
            assert item["security"] == sec_label
            assert item["sequenceNumber"] == seq
            assert item["fieldExceptions"] == []

            fd = item["fieldData"]
            assert set(fd) == set(ALL_FIELDS)
            for fname in EXPECTED_STRINGS:
                assert type(fd[fname]) is str
            for fname in EXPECTED_FLOATS:
                assert type(fd[fname]) is float
            for fname in EXPECTED_INTS:
                assert type(fd[fname]) is int

            assert fd["NAME"] == raw_des["name"]
            assert fd["SECURITY_NAME"] == raw_des["name"]
            assert fd["TICKER"] == raw_des["ticker"]
            assert fd["CRNCY"] == "USD"
            assert fd["PX_LAST"] == raw_des["last_price"]
            assert fd["PX_BID"] == raw_des["bid_price"]
            assert fd["PX_ASK"] == raw_des["ask_price"]
            assert fd["PX_OPEN"] == raw_des["open_price"]
            assert fd["PX_HIGH"] == raw_des["high_price"]
            assert fd["PX_LOW"] == raw_des["low_price"]
            assert fd["PX_CLOSE_1D"] == raw_des["prev_close"]
            assert fd["CHG_NET_1D"] == raw_des["change"]
            assert fd["CHG_PCT_1D"] == raw_des["change_pct"]
            assert fd["CUR_MKT_CAP"] == raw_des["market_cap"]
            assert fd["PX_VOLUME"] == raw_des["volume"]

        assert items[0]["fieldData"]["PX_LAST"] == 100.0
        assert items[1]["fieldData"]["PX_LAST"] == 102.5

        journal_paths = [entry["path"] for entry in client.hub.contexts["bloomberg"].journal.entries()]
        assert journal_paths == ["/v1/securities/HAG", "/v1/securities/HAG001"]

        # Lowercase field mnemonics normalize to exact canonical schema keys.
        lower_resp = await reference(
            client,
            {"securities": ["hag us equity"], "fields": ["px_last", "crncy"]},
        )
        lower_fd = lower_resp["securityData"][0]["fieldData"]
        assert set(lower_fd) == {"PX_LAST", "CRNCY"}
        assert lower_fd["PX_LAST"] == 100.0
        assert lower_fd["CRNCY"] == "USD"


async def test_reference_strict_security_validation_and_unknown_ticker_no_fallback(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        token = await mint(client, HOST_BASE, user="p001")
        client.headers.update(bearer(token))

        bad_securities = [
            "HAG US",
            "HAG Equity",
            "HAG LN Equity",
            "HAG US Govt",
            "HAG US Equity DES",
            "",
            "   ",
            "../watchlist",
            "HAG/chart",
            "AAPL US Equity",
            "ZZZZ",
            "HAG999 US Equity",
        ]
        mixed = ["HAG US Equity", *bad_securities, "hag002 us equity"]
        resp = await reference(client, {"securities": mixed, "fields": ["PX_LAST", "TICKER"]})
        assert "responseError" not in resp
        items = resp["securityData"]
        assert len(items) == len(mixed)

        assert "securityError" not in items[0]
        assert items[0]["sequenceNumber"] == 0
        assert items[0]["fieldData"] == {"PX_LAST": 100.0, "TICKER": "HAG"}

        for idx, bad_sec in enumerate(bad_securities, start=1):
            entry = items[idx]
            assert entry["security"] == bad_sec
            assert entry["sequenceNumber"] == idx
            assert entry["fieldData"] == {}
            assert entry["fieldExceptions"] == []
            assert "securityError" in entry
            _assert_error_shape(
                entry["securityError"],
                code=15,
                category="BAD_SEC",
                subcategory="INVALID_SECURITY",
            )

        last = items[-1]
        assert "securityError" not in last
        assert last["sequenceNumber"] == len(mixed) - 1
        assert last["fieldData"] == {"PX_LAST": 105.0, "TICKER": "HAG002"}


async def test_reference_field_exceptions_and_invalid_requests(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        token = await mint(client, HOST_BASE, user="p001")
        client.headers.update(bearer(token))

        # Mix of valid and unsupported fields
        mixed_fields = ["PX_LAST", "BOGUS_FIELD", "PE_RATIO", "BOGUS_FIELD"]
        resp = await reference(client, {"securities": ["HAG US Equity"], "fields": mixed_fields})
        assert "responseError" not in resp
        entry = resp["securityData"][0]
        assert "securityError" not in entry
        assert entry["fieldData"] == {"PX_LAST": 100.0}
        assert len(entry["fieldExceptions"]) == 2
        assert [ex["fieldId"] for ex in entry["fieldExceptions"]] == ["BOGUS_FIELD", "PE_RATIO"]
        for ex in entry["fieldExceptions"]:
            assert set(ex) == {"fieldId", "errorInfo"}
            _assert_error_shape(ex["errorInfo"], code=9, category="BAD_FLD", subcategory="INVALID_FIELD")

        # Unknown security with unknown field still reports securityError (not fieldExceptions)
        unknown_resp = await reference(
            client,
            {"securities": ["ZZZZ US Equity"], "fields": ["BOGUS_FIELD"]},
        )
        unknown_entry = unknown_resp["securityData"][0]
        assert unknown_entry["fieldData"] == {}
        assert unknown_entry["fieldExceptions"] == []
        _assert_error_shape(
            unknown_entry["securityError"],
            code=15,
            category="BAD_SEC",
            subcategory="INVALID_SECURITY",
        )

        # Invalid request shapes return responseError only
        bad_requests: list[Any] = [
            None,
            "HAG",
            [],
            {},
            {"securities": [], "fields": ["PX_LAST"]},
            {"securities": ["HAG"], "fields": []},
            {"securities": "HAG", "fields": ["PX_LAST"]},
            {"securities": ["HAG"], "fields": "PX_LAST"},
            {"securities": [123], "fields": ["PX_LAST"]},
            {"securities": ["HAG"], "fields": [None]},
        ]
        for bad_req in bad_requests:
            err_resp = await reference(client, bad_req)
            assert set(err_resp) == {"responseError"}
            _assert_error_shape(
                err_resp["responseError"],
                code=400,
                category="BAD_ARGS",
                subcategory="INVALID_REQUEST",
            )


async def test_reference_auth_rate_limit_faults_and_transport_errors(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        req = {"securities": ["HAG US Equity"], "fields": ["PX_LAST"]}

        # 401 missing auth
        missing = await reference(client, req)
        assert set(missing) == {"responseError"}
        _assert_error_shape(
            missing["responseError"],
            code=401,
            category="NO_AUTH",
            subcategory="UNAUTHORIZED",
        )

        # 401 expired token
        short_tok = await mint(client, HOST_BASE, user="p001", expires_in=5)
        client.hub.clock.advance(timedelta(seconds=30))
        client.headers.update(bearer(short_tok))
        expired = await reference(client, req)
        assert set(expired) == {"responseError"}
        _assert_error_shape(
            expired["responseError"],
            code=401,
            category="NO_AUTH",
            subcategory="UNAUTHORIZED",
        )

        # 403 app-only token
        app_tok = await mint(client, HOST_BASE, app_only=True)
        client.headers.update(bearer(app_tok))
        forbidden = await reference(client, req)
        assert set(forbidden) == {"responseError"}
        _assert_error_shape(
            forbidden["responseError"],
            code=403,
            category="NO_AUTH",
            subcategory="FORBIDDEN",
        )

        # 403 insufficient scope
        bad_scope_tok = await mint(client, HOST_BASE, user="p001", scopes=["other:none"])
        client.headers.update(bearer(bad_scope_tok))
        no_scope = await reference(client, req)
        assert set(no_scope) == {"responseError"}
        _assert_error_shape(
            no_scope["responseError"],
            code=403,
            category="NO_AUTH",
            subcategory="INSUFFICIENT_SCOPE",
        )

        # Valid token for fault injection scenarios
        valid_tok = await mint(client, HOST_BASE, user="p001")
        client.headers.update(bearer(valid_tok))

        # 429 rate limit fault
        fault_429 = await client.post(
            f"{HOST_BASE}/_emulator/faults",
            json={"path": r"/v1/securities/.*", "status": 429, "times": 1},
        )
        assert fault_429.status_code in (200, 201)
        rate_limited = await reference(client, req)
        assert set(rate_limited) == {"responseError"}
        _assert_error_shape(
            rate_limited["responseError"],
            code=429,
            category="LIMIT",
            subcategory="RATE_LIMIT",
        )

        # 503 service unavailable fault
        fault_503 = await client.post(
            f"{HOST_BASE}/_emulator/faults",
            json={"path": r"/v1/securities/.*", "status": 503, "times": 1},
        )
        assert fault_503.status_code in (200, 201)
        unavailable = await reference(client, req)
        assert set(unavailable) == {"responseError"}
        _assert_error_shape(
            unavailable["responseError"],
            code=503,
            category="SERVER",
            subcategory="SERVICE_UNAVAILABLE",
        )

        # 500 internal error fault
        fault_500 = await client.post(
            f"{HOST_BASE}/_emulator/faults",
            json={"path": r"/v1/securities/.*", "status": 500, "times": 1},
        )
        assert fault_500.status_code in (200, 201)
        server_err = await reference(client, req)
        assert set(server_err) == {"responseError"}
        _assert_error_shape(
            server_err["responseError"],
            code=500,
            category="SERVER",
            subcategory="SERVER_ERROR",
        )

    # Non-JSON 200 payload handled gracefully
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="not-json")),
        base_url=HOST_BASE,
    ) as bad_json_client:
        bad_json = await reference(bad_json_client, {"securities": ["HAG"], "fields": ["PX_LAST"]})
        assert set(bad_json) == {"responseError"}
        _assert_error_shape(
            bad_json["responseError"],
            code=502,
            category="SERVER",
            subcategory="INVALID_RESPONSE",
        )

    # Transport error handled gracefully
    def _boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_boom),
        base_url=HOST_BASE,
    ) as broken_client:
        transport_err = await reference(broken_client, {"securities": ["HAG"], "fields": ["PX_LAST"]})
        assert set(transport_err) == {"responseError"}
        _assert_error_shape(
            transport_err["responseError"],
            code=503,
            category="SERVER",
            subcategory="TRANSPORT_ERROR",
        )


async def test_quote_helper_success_live_updates_and_value_errors(make_client: Any) -> None:
    async with make_client("bloomberg") as client:
        # Unauthenticated -> ValueError
        with pytest.raises(ValueError, match="401"):
            await quote(client, "HAG US Equity", ["PX_LAST"])

        token = await mint(client, HOST_BASE, user="p001")
        client.headers.update(bearer(token))

        fd = await quote(client, "HAG US Equity", ["PX_LAST", "PX_BID", "PX_ASK", "PX_VOLUME", "TICKER"])
        assert set(fd) == {"PX_LAST", "PX_BID", "PX_ASK", "PX_VOLUME", "TICKER"}
        assert fd["PX_LAST"] == 100.0
        assert fd["PX_BID"] == 99.99
        assert fd["PX_ASK"] == 100.01
        assert type(fd["PX_VOLUME"]) is int
        assert fd["TICKER"] == "HAG"

        # Price update via control-plane action flows through real HTTP immediately
        upd = await client.post(
            f"{HOST_BASE}/_emulator/actions/set_price",
            json={"ticker": "HAG", "price": 115.25},
        )
        assert upd.status_code == 200
        updated_fd = await quote(client, "HAG", ["PX_LAST", "PX_BID", "PX_ASK"])
        assert updated_fd == {"PX_LAST": 115.25, "PX_BID": 115.24, "PX_ASK": 115.26}

        # Unknown security, invalid syntax, unknown fields, and invalid args all raise ValueError
        for bad_sec, bad_fields in (
            ("ZZZZ US Equity", ["PX_LAST"]),
            ("HAG US", ["PX_LAST"]),
            ("HAG LN Equity", ["PX_LAST"]),
            ("", ["PX_LAST"]),
            ("HAG US Equity", ["UNKNOWN_FIELD"]),
            ("HAG US Equity", ["PX_LAST", "UNKNOWN_FIELD"]),
            ("HAG US Equity", []),
        ):
            with pytest.raises(ValueError):
                await quote(client, bad_sec, bad_fields)

        # Rate-limit / fault responses raise ValueError
        await client.post(
            f"{HOST_BASE}/_emulator/faults",
            json={"path": r"/v1/securities/.*", "status": 429, "times": 1},
        )
        with pytest.raises(ValueError, match="429"):
            await quote(client, "HAG US Equity", ["PX_LAST"])

        await client.post(
            f"{HOST_BASE}/_emulator/faults",
            json={"path": r"/v1/securities/.*", "status": 503, "times": 1},
        )
        with pytest.raises(ValueError, match="503"):
            await quote(client, "HAG US Equity", ["PX_LAST"])


async def test_reference_and_quote_work_across_host_prefix_and_port_clients(make_hub: Any) -> None:
    hub = make_hub("bloomberg")

    # Mode 1: Host routing with explicit base_url
    async with httpx.AsyncClient(transport=hub.async_transport(), base_url=HOST_BASE) as host_client:
        tok = await mint(host_client, HOST_BASE, user="p001")
        host_client.headers.update(bearer(tok))
        q_host = await quote(host_client, "HAG US Equity", ["PX_LAST", "NAME"])
        assert q_host["PX_LAST"] == 100.0

    # Mode 2: Gateway prefix routing (/bloomberg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway),
        base_url=PREFIX_BASE,
    ) as gw_client:
        tok = await mint(gw_client, PREFIX_BASE, user="p001")
        gw_client.headers.update(bearer(tok))
        r_gw = await reference(gw_client, {"securities": ["HAG001 US Equity"], "fields": ["PX_LAST"]})
        assert r_gw["securityData"][0]["fieldData"] == {"PX_LAST": 102.5}

    # Mode 3: Dedicated port routing (:44172)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.apps["bloomberg"]),
        base_url=PORT_BASE,
    ) as port_client:
        tok = await mint(port_client, PORT_BASE, user="p001")
        port_client.headers.update(bearer(tok))
        q_port = await quote(port_client, "HAG002", ["PX_LAST", "CRNCY"])
        assert q_port == {"PX_LAST": 105.0, "CRNCY": "USD"}
