"""PPM market-data collector contracts for Alpaca stocks and options snapshots."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from emulators.testing.helpers import bearer, mint

DATA = "https://data.alpaca.markets"
PAPER = "https://paper-api.alpaca.markets"
KEYS = {"APCA-API-KEY-ID": "PK-TEST-p001", "APCA-API-SECRET-KEY": "paper-secret-p001"}
NY = ZoneInfo("America/New_York")
OCC_RE = re.compile(r"^[A-Z0-9]+\d{6}[CP]\d{8}$")


def _parse_rfc3339_utc(value: str) -> datetime:
    assert value.endswith("Z")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    assert parsed.tzinfo == UTC
    return parsed


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _assert_bar(bar: dict[str, Any]) -> None:
    dt = _parse_rfc3339_utc(bar["t"])
    local = dt.astimezone(NY)
    assert (local.hour, local.minute, local.second) == (0, 0, 0)
    for key in ("o", "h", "l", "c", "vw"):
        assert _is_number(bar[key]) and bar[key] > 0
    for key in ("v", "n"):
        assert _is_int(bar[key]) and bar[key] > 0
    assert bar["l"] <= bar["o"] <= bar["h"]
    assert bar["l"] <= bar["c"] <= bar["h"]
    assert bar["l"] <= bar["vw"] <= bar["h"]


async def test_stock_bars_collector_contract(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        params = {
            "symbols": "HAG",
            "timeframe": "1Day",
            "adjustment": "raw",
            "feed": "iex",
            "sort": "asc",
            "limit": 10000,
            "asof": "-",
            "start": "2026-10-01T00:00:00Z",
            "end": "2026-10-16T23:59:59Z",
            "page_token": "",
        }
        resp = await client.get(DATA + "/v2/stocks/bars", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert body["next_page_token"] is None
        bars = body["bars"]["HAG"]
        assert len(bars) > 0
        for bar in bars:
            _assert_bar(bar)
        timestamps = [_parse_rfc3339_utc(bar["t"]) for bar in bars]
        assert timestamps == sorted(timestamps)
        assert bars[-1]["c"] == 100.0

        paged = (await client.get(DATA + "/v2/stocks/bars", params={**params, "limit": 2})).json()
        assert len(paged["bars"]["HAG"]) == 2
        token = paged["next_page_token"]
        assert token
        bad_feed = await client.get(
            DATA + "/v2/stocks/bars",
            params={**params, "limit": 2, "feed": "sip", "page_token": token},
        )
        assert bad_feed.status_code == 400
        bad_adj = await client.get(
            DATA + "/v2/stocks/bars",
            params={**params, "limit": 2, "adjustment": "split", "page_token": token},
        )
        assert bad_adj.status_code == 400

        for override in (
            {"adjustment": "invalid"},
            {"feed": "invalid"},
            {"asof": "not-a-timestamp"},
        ):
            err = await client.get(DATA + "/v2/stocks/bars", params={**params, **override})
            assert err.status_code == 400 and err.json()["code"] == 40010000


async def test_stock_quotes_latest_collector_contract(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        resp = await client.get(DATA + "/v2/stocks/quotes/latest", params={"symbols": "HAG", "feed": "iex"})
        assert resp.status_code == 200
        item = resp.json()["quotes"]["HAG"]
        assert _is_number(item["bp"]) and _is_number(item["ap"]) and item["bp"] < item["ap"]
        assert _is_int(item["bs"]) and item["bs"] > 0
        assert _is_int(item["as"]) and item["as"] > 0
        _parse_rfc3339_utc(item["t"])
        assert item["bp"] == 99.99 and item["ap"] == 100.01

        err = await client.get(DATA + "/v2/stocks/quotes/latest", params={"symbols": "HAG", "feed": "bad"})
        assert err.status_code == 400 and err.json()["code"] == 40010000


async def test_options_snapshots_shape_greeks_and_determinism(make_client: Any) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        url = DATA + "/v1beta1/options/snapshots/HAG"
        params = {"feed": "indicative", "limit": 1000, "page_token": ""}
        first = await client.get(url, params=params)
        second = await client.get(url, params=params)
        assert first.status_code == 200
        assert first.json() == second.json()
        body = first.json()
        assert body["next_page_token"] is None
        snapshots = body["snapshots"]
        assert "HAG261120C00100000" in snapshots
        assert len(snapshots) == 20
        for occ, snap in snapshots.items():
            assert OCC_RE.fullmatch(occ)
            q = snap["latestQuote"]
            assert _is_number(q["bp"]) and _is_number(q["ap"]) and 0 < q["bp"] < q["ap"]
            assert _is_int(q["bs"]) and q["bs"] > 0
            assert _is_int(q["as"]) and q["as"] > 0
            _parse_rfc3339_utc(q["t"])

            tr = snap["latestTrade"]
            assert _is_number(tr["p"]) and q["bp"] <= tr["p"] <= q["ap"]
            assert _is_int(tr["s"]) and tr["s"] > 0
            _parse_rfc3339_utc(tr["t"])

            _assert_bar(snap["dailyBar"])
            assert _is_number(snap["impliedVolatility"]) and snap["impliedVolatility"] > 0

            g = snap["greeks"]
            for key in ("delta", "theta", "gamma", "rho", "vega"):
                assert _is_number(g[key])
            assert g["gamma"] > 0 and g["vega"] > 0
            if occ[len("HAG") + 6] == "C":
                assert 0 < g["delta"] < 1 and g["rho"] > 0
            else:
                assert -1 < g["delta"] < 0 and g["rho"] < 0

        issuer = await client.get(DATA + "/v1beta1/options/snapshots/HAG001", params={"feed": "indicative"})
        assert issuer.status_code == 200
        assert all(key.startswith("HAG001") for key in issuer.json()["snapshots"])


async def test_options_snapshots_paging_auth_hosts_and_reset(make_client: Any) -> None:
    async with make_client("alpaca") as client:
        url = DATA + "/v1beta1/options/snapshots/HAG"
        assert (await client.get(url)).status_code == 401
        assert (await client.get(PAPER + "/v1beta1/options/snapshots/HAG", headers=KEYS)).status_code == 404
        assert (
            await client.get("https://api.alpaca.markets/v1beta1/options/snapshots/HAG", headers=KEYS)
        ).status_code == 404

        token = await mint(client, PAPER, user="p001", scopes=["account:read"])
        full = (await client.get(url, headers=bearer(token), params={"limit": 1000})).json()["snapshots"]

        collected: dict[str, Any] = {}
        page_token: str | None = None
        pages = 0
        while True:
            q: dict[str, Any] = {"feed": "indicative", "limit": 7}
            if page_token is not None:
                q["page_token"] = page_token
            resp = await client.get(url, headers=KEYS, params=q)
            assert resp.status_code == 200
            data = resp.json()
            assert not (collected.keys() & data["snapshots"].keys())
            collected.update(data["snapshots"])
            pages += 1
            page_token = data["next_page_token"]
            if page_token is None:
                break
        assert pages == 3
        assert collected == full

        paged = (await client.get(url, headers=KEYS, params={"feed": "indicative", "limit": 5})).json()
        cursor = paged["next_page_token"]
        assert cursor
        assert (
            await client.get(url, headers=KEYS, params={"feed": "opra", "limit": 5, "page_token": cursor})
        ).status_code == 400
        assert (
            await client.get(DATA + "/v1beta1/options/snapshots/UNKNOWN", headers=KEYS)
        ).status_code == 404

        await client.post(
            PAPER + "/_emulator/actions/set_quote",
            headers=KEYS,
            json={"symbol": "HAG", "bid": "109.99", "ask": "110.01"},
        )
        repriced = (await client.get(url, headers=KEYS)).json()["snapshots"]
        assert "HAG261120C00120000" in repriced
        await client.post(PAPER + "/_emulator/reset")
        assert (
            await client.get(
                url, headers=KEYS, params={"feed": "indicative", "limit": 5, "page_token": cursor}
            )
        ).status_code == 400


@pytest.mark.parametrize(
    "params",
    [
        {"feed": "invalid"},
        {"limit": 0},
        {"limit": 1001},
        {"limit": "abc"},
    ],
)
async def test_options_snapshots_validation(make_client: Any, params: dict[str, Any]) -> None:
    async with make_client("alpaca", headers=KEYS) as client:
        err = await client.get(DATA + "/v1beta1/options/snapshots/HAG", params=params)
        assert err.status_code == 400 and err.json()["code"] == 40010000
