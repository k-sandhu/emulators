"""Contract tests for the deterministic Bank of Canada Valet and FRED macrodata provider."""

from __future__ import annotations

import csv
import re
from datetime import date
from decimal import Decimal
from io import StringIO
from typing import Any

import httpx

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import discover_mcp_specs

BOC = "https://www.bankofcanada.ca"
FRED = "https://fred.stlouisfed.org"
PRE_LINE_RE = re.compile(r"^#(\d{4}-\d{2}-\d{2})\| (\d+\.\d{2})$")


def _extract_pre_lines(html_text: str) -> list[tuple[str, str]]:
    match = re.search(r"<pre>\s*(.*?)\s*</pre>", html_text, re.DOTALL)
    assert match is not None, "Expected <pre> block in FRED HTML"
    parsed: list[tuple[str, str]] = []
    for line in match.group(1).splitlines():
        m = PRE_LINE_RE.match(line)
        assert m is not None, f"Unexpected FRED <pre> line: {line!r}"
        parsed.append((m.group(1), m.group(2)))
    return parsed


def _parse_csv(text: str) -> tuple[list[str], list[tuple[str, str]]]:
    rows = list(csv.reader(StringIO(text)))
    assert rows, "Expected CSV rows"
    return rows[0], [(r[0], r[1]) for r in rows[1:]]


async def test_metadata_and_synthetic_tickers(make_client: Any) -> None:
    async with make_client("macrodata") as c:
        info_resp = await c.get(f"{BOC}/_emulator/info")
        assert info_resp.status_code == 200
        info = info_resp.json()
        assert info["name"] == "macrodata"
        assert info["default_port"] == 44175
        assert set(info["hosts"]) == {"www.bankofcanada.ca", "fred.stlouisfed.org"}
        assert info["credentials"] == {}

        sec_resp = await c.get(f"{BOC}/_emulator/state/securities")
        assert sec_resp.status_code == 200
        securities = {rec["id"]: rec for rec in sec_resp.json()["records"]}

        world = c.hub.world
        assert securities["HAG"] == {
            "id": "HAG",
            "name": world.org.name,
            "currency": "USD",
            "price": "100.00",
        }
        for client in world.clients:
            idx = int(client.id[1:])
            code = f"HAG{client.id[1:]}"
            expected = f"{Decimal('100') + idx * Decimal('2.50'):.2f}"
            assert securities[code] == {
                "id": code,
                "name": client.name,
                "currency": "USD",
                "price": expected,
            }


async def test_anchor_rolls_back_to_utc_weekday() -> None:
    # 2026-10-18 is Sunday UTC -> rolls back to Friday 2026-10-16.
    hub_sun = EmulatorHub(providers=["macrodata"], anchor="2026-10-18T12:00:00Z")
    # 2026-10-17T01:00:00+02:00 is 2026-10-16T23:00:00Z (Friday).
    hub_tz = EmulatorHub(providers=["macrodata"], anchor="2026-10-17T01:00:00+02:00")
    for hub in (hub_sun, hub_tz):
        async with httpx.AsyncClient(transport=hub.async_transport()) as c:
            r = await c.get(f"{BOC}/valet/observations/FXUSDCAD/json", params={"recent": 1})
            assert r.status_code == 200
            obs = r.json()["observations"]
            assert len(obs) == 1
            assert obs[0]["d"] == "2026-10-16"


async def test_boc_valet_full_range_and_causality(make_client: Any) -> None:
    async with make_client("macrodata") as c:
        for series in ("FXUSDCAD", "TB.CDN.90D.MID"):
            full_resp = await c.get(f"{BOC}/valet/observations/{series}/json")
            assert full_resp.status_code == 200
            body = full_resp.json()
            assert body["terms"]["url"] == "https://www.bankofcanada.ca/terms/"
            assert series in body["seriesDetail"]
            obs = body["observations"]
            assert len(obs) >= 5 * 255

            dates = [date.fromisoformat(o["d"]) for o in obs]
            assert dates == sorted(dates)
            assert len(dates) == len(set(dates))
            assert all(d.weekday() < 5 for d in dates)
            assert dates[-1] == date(2026, 10, 16)
            assert (dates[-1] - dates[0]).days >= 365 * 5

            for o in obs:
                val = o[series]["v"]
                assert isinstance(val, str)
                assert Decimal(val) > 0

            # Causal date slicing: overlapping values must match full series identically.
            by_date = {o["d"]: o[series]["v"] for o in obs}
            slice_resp = await c.get(
                f"{BOC}/valet/observations/{series}/json",
                params={"start_date": "2024-03-01", "end_date": "2024-03-15"},
            )
            assert slice_resp.status_code == 200
            sliced = slice_resp.json()["observations"]
            assert sliced
            assert [o["d"] for o in sliced] == [d for d in by_date if "2024-03-01" <= d <= "2024-03-15"]
            for o in sliced:
                assert o[series]["v"] == by_date[o["d"]]

            # Future end_date clamps to anchor weekday without altering earlier observations.
            future_resp = await c.get(
                f"{BOC}/valet/observations/{series}/json",
                params={"start_date": "2026-10-01", "end_date": "2099-12-31"},
            )
            assert future_resp.status_code == 200
            future_obs = future_resp.json()["observations"]
            assert future_obs[-1]["d"] == "2026-10-16"
            for o in future_obs:
                assert o[series]["v"] == by_date[o["d"]]

            # recent=5 matches the last 5 observations; order_dir=desc reverses them.
            recent_resp = await c.get(f"{BOC}/valet/observations/{series}/json", params={"recent": 5})
            assert recent_resp.status_code == 200
            assert recent_resp.json()["observations"] == obs[-5:]

            desc_resp = await c.get(
                f"{BOC}/valet/observations/{series}/json",
                params={"recent": 5, "order_dir": "desc"},
            )
            assert desc_resp.status_code == 200
            assert desc_resp.json()["observations"] == list(reversed(obs[-5:]))

            # Weekend-only date range yields an empty observation list.
            wknd_resp = await c.get(
                f"{BOC}/valet/observations/{series}/json",
                params={"start_date": "2026-10-10", "end_date": "2026-10-11"},
            )
            assert wknd_resp.status_code == 200
            assert wknd_resp.json()["observations"] == []


async def test_boc_valet_validation_errors(make_client: Any) -> None:
    async with make_client("macrodata") as c:
        bad_cases: list[tuple[str, dict[str, str], int]] = [
            ("UNKNOWN", {}, 404),
            ("DTB3", {}, 404),
            ("FXUSDCAD", {"recent": "5", "start_date": "2026-01-01"}, 400),
            ("FXUSDCAD", {"recent": "5", "end_date": "2026-01-31"}, 400),
            ("FXUSDCAD", {"recent": "0"}, 400),
            ("FXUSDCAD", {"recent": "abc"}, 400),
            ("FXUSDCAD", {"start_date": "not-a-date"}, 400),
            ("FXUSDCAD", {"start_date": "2026-05-01", "end_date": "2026-01-01"}, 400),
            ("FXUSDCAD", {"order_dir": "sideways"}, 400),
        ]
        for series, params, expected_status in bad_cases:
            r = await c.get(f"{BOC}/valet/observations/{series}/json", params=params)
            assert r.status_code == expected_status, (series, params, r.status_code, r.text)
            body = r.json()
            assert "message" in body
            assert body["docs"] == "https://www.bankofcanada.ca/valet/docs"


async def test_fred_html_and_csv_match_and_validate(make_client: Any) -> None:
    async with make_client("macrodata") as c:
        html_resp = await c.get(f"{FRED}/data/DTB3")
        assert html_resp.status_code == 200
        assert "text/html" in html_resp.headers["content-type"]
        html_text = html_resp.text
        assert "<td>DTB3</td>" in html_text
        assert "3-Month Treasury Bill Secondary Market Rate" in html_text
        html_rows = _extract_pre_lines(html_text)
        assert len(html_rows) >= 5 * 255

        csv_resp = await c.get(f"{FRED}/graph/fredgraph.csv", params={"id": "DTB3"})
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers["content-type"]
        header, csv_rows = _parse_csv(csv_resp.text)
        assert header == ["observation_date", "DTB3"]
        assert csv_rows == html_rows

        dates = [date.fromisoformat(d) for d, _ in csv_rows]
        assert dates == sorted(dates)
        assert all(d.weekday() < 5 for d in dates)
        assert dates[-1] == date(2026, 10, 16)
        assert (dates[-1] - dates[0]).days >= 365 * 5
        assert all(Decimal(v) > 0 for _, v in csv_rows)

        # Causal date filtering on CSV matches the unfiltered series.
        sub_resp = await c.get(
            f"{FRED}/graph/fredgraph.csv",
            params={"id": "DTB3", "cosd": "2025-02-01", "coed": "2025-02-14"},
        )
        assert sub_resp.status_code == 200
        sub_header, sub_rows = _parse_csv(sub_resp.text)
        assert sub_header == ["observation_date", "DTB3"]
        assert sub_rows == [r for r in csv_rows if "2025-02-01" <= r[0] <= "2025-02-14"]

        # Error cases.
        assert (await c.get(f"{FRED}/graph/fredgraph.csv")).status_code == 400
        assert (await c.get(f"{FRED}/graph/fredgraph.csv", params={"id": "NOPE"})).status_code == 404
        bad_cosd = await c.get(f"{FRED}/graph/fredgraph.csv", params={"id": "DTB3", "cosd": "bad"})
        assert bad_cosd.status_code == 400
        bad_range = await c.get(
            f"{FRED}/graph/fredgraph.csv",
            params={"id": "DTB3", "cosd": "2026-05-01", "coed": "2026-01-01"},
        )
        assert bad_range.status_code == 400
        assert (await c.get(f"{FRED}/data/UNKNOWN")).status_code == 404


async def test_host_isolation_and_gateway_prefix(make_hub: Any) -> None:
    hub = make_hub("macrodata")
    async with httpx.AsyncClient(transport=hub.async_transport()) as c:
        assert (await c.get(f"{FRED}/valet/observations/FXUSDCAD/json")).status_code == 404
        assert (await c.get(f"{BOC}/data/DTB3")).status_code == 404
        assert (await c.get(f"{BOC}/graph/fredgraph.csv", params={"id": "DTB3"})).status_code == 404

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub.gateway), base_url="http://localhost:44080"
    ) as gw:
        r_boc = await gw.get("/macrodata/valet/observations/TB.CDN.90D.MID/json", params={"recent": 2})
        assert r_boc.status_code == 200
        assert len(r_boc.json()["observations"]) == 2
        r_csv = await gw.get("/macrodata/graph/fredgraph.csv", params={"id": "DTB3"})
        assert r_csv.status_code == 200
        assert r_csv.text.startswith("observation_date,DTB3\n")


async def test_state_mutation_fault_and_reset(make_client: Any) -> None:
    async with make_client("macrodata") as c:
        r_before = await c.get(f"{BOC}/valet/observations/FXUSDCAD/json", params={"recent": 1})
        before = r_before.json()["observations"][0]["FXUSDCAD"]["v"]

        mut_series = await c.put(
            f"{BOC}/_emulator/state/series",
            json={
                "id": "FXUSDCAD",
                "source": "boc",
                "label": "USD/CAD",
                "description": "US dollar to Canadian dollar daily exchange rate",
                "units": "CAD per USD",
                "frequency": "Daily",
                "seasonal_adjustment": "Not Seasonally Adjusted",
                "base_value": "1.5000",
                "decimals": 4,
            },
        )
        assert mut_series.status_code == 200
        r_changed = await c.get(f"{BOC}/valet/observations/FXUSDCAD/json", params={"recent": 1})
        changed = r_changed.json()["observations"][0]["FXUSDCAD"]["v"]
        assert Decimal(changed) > Decimal(before)

        mut_sec = await c.put(
            f"{BOC}/_emulator/state/securities",
            json={"id": "HAG", "name": "Mutated", "currency": "USD", "price": "999.00"},
        )
        assert mut_sec.status_code == 200

        fault = await c.post(
            f"{BOC}/_emulator/faults",
            json={"path": r"^/valet/", "status": 503},
        )
        assert fault.status_code == 200
        faulted = await c.get(f"{BOC}/valet/observations/FXUSDCAD/json")
        assert faulted.status_code == 503
        assert faulted.json()["docs"] == "https://www.bankofcanada.ca/valet/docs"

        reset = await c.post(f"{BOC}/_emulator/reset")
        assert reset.status_code == 200

        r_after = await c.get(f"{BOC}/valet/observations/FXUSDCAD/json", params={"recent": 1})
        assert r_after.status_code == 200
        after = r_after.json()["observations"][0]["FXUSDCAD"]["v"]
        assert after == before

        sec_after = (await c.get(f"{BOC}/_emulator/state/securities", params={"id": "HAG"})).json()
        assert sec_after["price"] == "100.00"


async def test_mcp_server_http(make_client: Any) -> None:
    specs = discover_mcp_specs()
    assert "macrodata" in specs
    assert specs["macrodata"].official_status == "custom-full"
    assert specs["macrodata"].matches_official is False

    async with make_client("macrodata") as c:
        meta = await c.get(f"{BOC}/_emulator/mcp")
        assert meta.status_code == 200
        assert meta.json()["available"] is True
        assert meta.json()["officialStatus"] == "custom-full"

        async def rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
            r = await c.post(
                f"{BOC}/_emulator/mcp",
                json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
            )
            assert r.status_code == 200
            return r.json()

        init = await rpc("initialize")
        assert init["result"]["serverInfo"]["name"] == "macrodata-mcp"

        tools = [t["name"] for t in (await rpc("tools/list"))["result"]["tools"]]
        assert set(tools) == {
            "get_boc_observations",
            "get_fred_csv",
            "get_fred_data",
            "latest_rates",
            "bill_spread",
        }

        boc_call = await rpc(
            "tools/call",
            {"name": "get_boc_observations", "arguments": {"series": "FXUSDCAD", "recent": 3}},
        )
        assert boc_call["result"]["isError"] is False
        assert "FXUSDCAD" in boc_call["result"]["content"][0]["text"]

        csv_call = await rpc(
            "tools/call",
            {
                "name": "get_fred_csv",
                "arguments": {"id": "DTB3", "cosd": "2026-10-12", "coed": "2026-10-16"},
            },
        )
        assert csv_call["result"]["isError"] is False
        assert csv_call["result"]["content"][0]["text"].startswith("observation_date,DTB3\n")

        html_call = await rpc(
            "tools/call",
            {"name": "get_fred_data", "arguments": {"series": "DTB3"}},
        )
        assert html_call["result"]["isError"] is False
        assert "<td>DTB3</td>" in html_call["result"]["content"][0]["text"]

        bad_call = await rpc(
            "tools/call",
            {"name": "get_boc_observations", "arguments": {"series": "FXUSDCAD", "recent": 0}},
        )
        assert bad_call["error"]["code"] == -32602

        resources = await rpc("resources/list")
        uris = [r["uri"] for r in resources["result"]["resources"]]
        assert "macrodata://rates/latest" in uris

        read_res = await rpc("resources/read", {"uri": "macrodata://rates/latest"})
        assert "TB.CDN.90D.MID" in read_res["result"]["contents"][0]["text"]

        prompts = await rpc("prompts/list")
        assert any(p["name"] == "macrodata_rate_snapshot" for p in prompts["result"]["prompts"])

        got_prompt = await rpc(
            "prompts/get", {"name": "macrodata_rate_snapshot", "arguments": {"recent": "3"}}
        )
        assert "FXUSDCAD" in got_prompt["result"]["messages"][0]["content"]["text"]
