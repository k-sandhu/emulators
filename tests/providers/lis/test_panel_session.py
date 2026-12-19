"""Tests for the shared native 3270/5250 LIS PanelSession workflow."""

from __future__ import annotations

import logging

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.providers.lis.panel import COL, COLS, ROW, ROWS, WIDTH, Aid, Panel
from emulators.providers.lis.panel_session import PanelSession

API = "https://api.lis.halcyonadvisory.example"
API_KEY = "lis_test_local"
API_KEY_HEADER = {"X-API-Key": API_KEY}


def _assert_panel(panel: Panel | None, *, hidden: bool | None = None) -> Panel:
    assert isinstance(panel, Panel)
    assert len(panel.lines) == ROWS
    for line in panel.lines:
        assert len(line) == COLS
        assert line.encode("cp037").decode("cp037") == line
    row22 = panel.lines[ROW - 1]
    assert row22[:9].strip() != ""
    assert row22[9:].strip() == ""
    assert row22[COL - 1 : COL - 1 + WIDTH] == " " * WIDTH
    if hidden is not None:
        assert panel.hidden is hidden
    return panel


def _text(panel: Panel) -> str:
    return "\n".join(panel.lines)


def _uncred_client(hub: EmulatorHub) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=hub.async_transport(), base_url=API, timeout=30)


async def _sign_on(session: PanelSession, key: str = API_KEY) -> Panel:
    init = _assert_panel(session.initial(), hidden=True)
    assert key not in _text(init)
    panel = _assert_panel(await session.handle(Aid("ENTER", key)), hidden=False)
    assert key not in _text(panel)
    return panel


@pytest.mark.parametrize("mode", ["5250", "3270"])
async def test_transactional_worklist_input(mode: str) -> None:
    hub = EmulatorHub(providers=["lis"], anchor="2026-10-16")
    async with _uncred_client(hub) as client:
        session = PanelSession(client, mode)
        await session.handle(Aid("ENTER", "é"))
        first = await _sign_on(session)
        assert "ACC-2026-000002" in _text(first)
        await client.post("_emulator/faults", json={"path": "/v1/orders", "status": 503, "times": 1})
        failed = _assert_panel(await session.handle(Aid("F8")))
        assert "Page 1" in _text(failed) and "503" in _text(failed)
        invalid = _assert_panel(await session.handle(Aid("ENTER", "FLT status=final prio=unknown")))
        assert "Flt: none" in _text(invalid)
        second = _assert_panel(await session.handle(Aid("ENTER", "2")))
        assert "Detail: ACC-2026-000002" in _text(second)
        for command in ("RCV vol=nan", "RCV vol=inf", "VFY 1 2", "ACC bad/id"):
            rejected = _assert_panel(await session.handle(Aid("ENTER", command)))
            assert "CONFIRMATION REQUIRED" not in _text(rejected)
            assert "[VAL]" in _text(rejected) or "INVALID_ID" in _text(rejected)
        assert all(row["method"] == "GET" for row in hub.context("lis").journal.entries())


@pytest.mark.asyncio
async def test_invalid_mode_rejected(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        with pytest.raises(ValueError, match="Unsupported terminal mode"):
            PanelSession(client, "vt100")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["5250", "3270"])
async def test_hidden_login_no_echo_and_no_logging(make_hub, caplog, mode: str):
    caplog.set_level(logging.DEBUG)
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        session = PanelSession(client, mode)
        init = _assert_panel(session.initial(), hidden=True)
        assert API_KEY not in _text(init)

        # Empty input stays hidden on signon.
        empty = _assert_panel(await session.handle(Aid("ENTER", "   ")), hidden=True)
        assert "API key is required" in _text(empty)

        # Wrong key is rejected and never echoed.
        bad_key = "wrong_secret_key_999"
        rejected = _assert_panel(await session.handle(Aid("ENTER", bad_key)), hidden=True)
        assert "INVALID_API_KEY" in _text(rejected)
        assert bad_key not in _text(rejected)

        # Valid login opens worklist unhidden without echoing the key.
        worklist = _assert_panel(await session.handle(Aid("ENTER", API_KEY)), hidden=False)
        assert API_KEY not in _text(worklist)
        assert "ACC-2026-000001" in _text(worklist)
        assert "1-10 of 30" in _text(worklist)

        # Neither attempted nor valid keys appear in logs.
        assert bad_key not in caplog.text
        assert API_KEY not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["5250", "3270"])
async def test_worklist_paging_and_filters(make_hub, mode: str):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        session = PanelSession(client, mode)
        p1 = await _sign_on(session)
        assert "ACC-2026-000001" in _text(p1)
        assert "More..." in _text(p1)

        # Page down via F8, then PGDN to reach page 3 (Bottom).
        p2 = _assert_panel(await session.handle(Aid("F8")), hidden=False)
        assert "ACC-2026-000011" in _text(p2)
        assert "11-20 of 30" in _text(p2)

        p3 = _assert_panel(await session.handle(Aid("PGDN")), hidden=False)
        assert "ACC-2026-000021" in _text(p3)
        assert "21-30 of 30" in _text(p3)
        assert "Bottom" in _text(p3)

        # Bottom guard.
        still_p3 = _assert_panel(await session.handle(Aid("F8")), hidden=False)
        assert "Already at bottom" in _text(still_p3)

        # Page up via PGUP, then F7 back to page 1.
        back_p2 = _assert_panel(await session.handle(Aid("PGUP")), hidden=False)
        assert "11-20 of 30" in _text(back_p2)

        back_p1 = _assert_panel(await session.handle(Aid("F7")), hidden=False)
        assert "1-10 of 30" in _text(back_p1)

        top_guard = _assert_panel(await session.handle(Aid("F7")), hidden=False)
        assert "Already at first page" in _text(top_guard)

        # Filter and reset.
        filtered = _assert_panel(await session.handle(Aid("ENTER", "FLT status=final")), hidden=False)
        assert "status=final" in _text(filtered)
        assert "ordered" not in filtered.lines[6]

        bad_flt = _assert_panel(await session.handle(Aid("ENTER", "FLT status=bogus")), hidden=False)
        assert "[VAL]" in _text(bad_flt)

        reset = _assert_panel(await session.handle(Aid("ENTER", "FLT RESET")), hidden=False)
        assert "1-10 of 30" in _text(reset)


@pytest.mark.asyncio
async def test_lookup_detail_and_row_options_both_modes(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        # 5250 mode row options and lookups.
        s5250 = PanelSession(client, "5250")
        await _sign_on(s5250)

        det = _assert_panel(await s5250.handle(Aid("ENTER", "5 1")), hidden=False)
        assert "ACC-2026-000001" in _text(det)
        assert "Maya Chen" in _text(det)
        assert "Custody Log" in _text(det)

        res = _assert_panel(await s5250.handle(Aid("ENTER", "2 1")), hidden=False)
        assert "Results: ACC-2026-000001" in _text(res)

        rcv = _assert_panel(await s5250.handle(Aid("ENTER", "3 1")), hidden=False)
        assert "Receive Specimen" in _text(rcv)

        vfy = _assert_panel(await s5250.handle(Aid("ENTER", "4 1")), hidden=False)
        assert "Verify & Release Final" in _text(vfy)

        bad_opt = _assert_panel(await s5250.handle(Aid("ENTER", "S 1")), hidden=False)
        assert "[CPF9898]" in _text(bad_opt)

        # Lookup screen by order ID, specimen ID, and missing ID.
        lkp = _assert_panel(await s5250.handle(Aid("F4")), hidden=False)
        assert "Lookup Accession" in _text(lkp)
        by_ord = _assert_panel(await s5250.handle(Aid("ENTER", "ord-9bfbec352c74")), hidden=False)
        assert "ACC-2026-000001" in _text(by_ord)

        by_spec = _assert_panel(await s5250.handle(Aid("ENTER", "spec-d2817de132f3")), hidden=False)
        assert "ACC-2026-000001" in _text(by_spec)

        by_acc = _assert_panel(await s5250.handle(Aid("ENTER", "ACC-2026-000002")), hidden=False)
        assert "ACC-2026-000002" in _text(by_acc)

        missing = _assert_panel(await s5250.handle(Aid("ENTER", "ACC-2026-999999")), hidden=False)
        assert "ORDER_NOT_FOUND" in _text(missing)

        # 3270 mode line commands.
        s3270 = PanelSession(client, "3270")
        await _sign_on(s3270)

        det32 = _assert_panel(await s3270.handle(Aid("ENTER", "S 1")), hidden=False)
        assert "ACC-2026-000001" in _text(det32)
        res32 = _assert_panel(await s3270.handle(Aid("ENTER", "R 1")), hidden=False)
        assert "Results: ACC-2026-000001" in _text(res32)
        rcv32 = _assert_panel(await s3270.handle(Aid("ENTER", "C 1")), hidden=False)
        assert "Receive Specimen" in _text(rcv32)
        vfy32 = _assert_panel(await s3270.handle(Aid("ENTER", "V 1")), hidden=False)
        assert "Verify & Release Final" in _text(vfy32)
        bad32 = _assert_panel(await s3270.handle(Aid("ENTER", "5 1")), hidden=False)
        assert "[ISPP101]" in _text(bad32)


@pytest.mark.asyncio
async def test_mutations_require_confirmation_and_persist(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        # Create a fresh order via real ASGI POST.
        created = await client.post(
            "v1/orders",
            headers=API_KEY_HEADER,
            json={"patient_mrn": "p018", "panels": ["CMP"], "priority": "stat"},
        )
        assert created.status_code == 201
        order = created.json()
        oid = order["id"]
        sid = order["specimen_id"]
        acc = order["accession_number"]

        session = PanelSession(client, "5250")
        await _sign_on(session)
        await session.handle(Aid("ENTER", acc))

        # Receive: confirm required, abort leaves specimen untouched.
        _assert_panel(await session.handle(Aid("F10")), hidden=False)
        review = _assert_panel(await session.handle(Aid("ENTER", 'notes="tube check" cond=hemolyzed')))
        assert "hemolyzed" in _text(review) and "tube check" in _text(review)
        await session.handle(Aid("F1"))
        await session.handle(Aid("F8"))
        resumed = _assert_panel(await session.handle(Aid("F12")))
        assert "CONFIRMATION REQUIRED" in _text(resumed)
        await session.handle(Aid("F12"))
        conf_rcv = _assert_panel(
            await session.handle(Aid("ENTER", "cond=acceptable vol=5.0 loc=R-02/B-01/A2")),
            hidden=False,
        )
        assert "CONFIRMATION REQUIRED" in _text(conf_rcv)
        assert f"POST v1/specimens/{sid}/receive" in _text(conf_rcv)
        assert hub.context("lis").store["specimens"].get(sid)["status"] == "ordered"

        # F12 cancels without mutating.
        _assert_panel(await session.handle(Aid("F12")), hidden=False)
        assert hub.context("lis").store["specimens"].get(sid)["status"] == "ordered"

        # Bare ENTER on confirm does not mutate.
        _assert_panel(await session.handle(Aid("ENTER", "acceptable")), hidden=False)
        still_conf = _assert_panel(await session.handle(Aid("ENTER", "")), hidden=False)
        assert "CONFIRMATION REQUIRED" in _text(still_conf)
        assert hub.context("lis").store["specimens"].get(sid)["status"] == "ordered"

        # NO aborts without mutating.
        _assert_panel(await session.handle(Aid("ENTER", "NO")), hidden=False)
        assert hub.context("lis").store["specimens"].get(sid)["status"] == "ordered"

        # YES executes receive.
        _assert_panel(await session.handle(Aid("ENTER", "cond=acceptable vol=5.0")), hidden=False)
        done_rcv = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[RCV]" in _text(done_rcv)
        assert hub.context("lis").store["specimens"].get(sid)["status"] == "received"
        assert hub.context("lis").store["orders"].get(oid)["status"] == "in_lab"

        # Enter normal glucose and critical potassium results with confirmation.
        _assert_panel(await session.handle(Aid("F11")), hidden=False)
        conf_glu = _assert_panel(await session.handle(Aid("ENTER", "ADD 2345-7 92.0")), hidden=False)
        assert "ENTER ANALYTE RESULT" in _text(conf_glu)
        assert hub.context("lis").store["results"].where(order_id=oid) == []
        saved_glu = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[SAVED]" in _text(saved_glu)
        assert "2345-7" in _text(saved_glu)

        # Shorthand entry on results screen for critical K+ value.
        conf_k = _assert_panel(await session.handle(Aid("ENTER", "2823-3 6.8")), hidden=False)
        assert "CONFIRMATION REQUIRED" in _text(conf_k)
        saved_k = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[CRIT]" in _text(saved_k)
        assert "CRITICAL ALERT" in _text(saved_k)
        assert "HH*CRIT*" in _text(saved_k)

        # Verify order with confirmation.
        _assert_panel(await session.handle(Aid("F9")), hidden=False)
        conf_vfy = _assert_panel(
            await session.handle(Aid("ENTER", 'by=p035 comments="Reviewed critical K"')),
            hidden=False,
        )
        assert "VERIFY & RELEASE FINAL" in _text(conf_vfy)
        assert hub.context("lis").store["orders"].get(oid)["status"] == "preliminary"
        done_vfy = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[FINAL]" in _text(done_vfy)
        stored = hub.context("lis").store["orders"].get(oid)
        assert stored["status"] == "final"
        assert stored["verified_by"] == "p035"


@pytest.mark.asyncio
async def test_control_plane_actions_reflected_in_panel_session(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        order = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p001", "panels": ["CMP"]},
            )
        ).json()
        oid = order["id"]

        rcv_action = await client.post("_emulator/actions/receive_specimen", json={"order_id": oid})
        assert rcv_action.status_code == 200
        assert (
            await client.post(
                "_emulator/actions/post_instrument_result",
                json={"order_id": oid, "test_code": "2345-7", "value": 90.0},
            )
        ).status_code == 200
        assert (
            await client.post(
                "_emulator/actions/trigger_critical_value",
                json={"order_id": oid, "test_code": "2823-3"},
            )
        ).status_code == 200

        session = PanelSession(client, "3270")
        await _sign_on(session)
        det = _assert_panel(await session.handle(Aid("ENTER", oid)), hidden=False)
        assert "preliminary" in _text(det)
        res = _assert_panel(await session.handle(Aid("F4")), hidden=False)
        assert "CRITICAL ALERT" in _text(res)

        vfy_action = await client.post("_emulator/actions/verify_results", json={"order_id": oid})
        assert vfy_action.status_code == 200
        refreshed = _assert_panel(await session.handle(Aid("F10")), hidden=False)
        assert "final" in _text(refreshed)

        # Rejected specimen action surfaced in order detail.
        order2 = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p002", "panels": ["CBC"]},
            )
        ).json()
        assert (
            await client.post(
                "_emulator/actions/reject_specimen",
                json={"order_id": order2["id"], "condition": "hemolyzed", "reason": "Visible hemolysis"},
            )
        ).status_code == 200
        det2 = _assert_panel(await session.handle(Aid("ENTER", order2["id"])), hidden=False)
        assert "REJECTED: Visible hemolysis" in _text(det2)


@pytest.mark.asyncio
async def test_faults_and_auth_invalidation(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        session = PanelSession(client, "5250")
        await _sign_on(session)

        # 503 fault surfaces error without dropping session.
        await client.post("_emulator/faults", json={"path": "/v1/orders", "status": 503, "times": 1})
        err_503 = _assert_panel(await session.handle(Aid("F5")), hidden=False)
        assert "503" in _text(err_503)

        # Next refresh succeeds with same session.
        ok = _assert_panel(await session.handle(Aid("F5")), hidden=False)
        assert "1-10 of 30" in _text(ok)

        # 401 invalidation clears credentials and returns hidden sign-on panel.
        await client.post("_emulator/faults", json={"path": "/v1/orders", "status": 401, "times": 1})
        unauth = _assert_panel(await session.handle(Aid("F5")), hidden=True)
        assert "Session unauthorized" in _text(unauth)

        # Cannot access worklist again without re-authenticating.
        blocked = _assert_panel(await session.handle(Aid("F2")), hidden=True)
        assert "Sign on first" in _text(blocked)


@pytest.mark.asyncio
async def test_help_mode_switch_clear_unknown_and_disconnect(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        session = PanelSession(client, "5250")
        await _sign_on(session)

        # Help shows both 5250 and 3270 key hints.
        hlp = _assert_panel(await session.handle(Aid("F1")), hidden=False)
        hlp_text = _text(hlp)
        assert "5250 (IBM i)" in hlp_text
        assert "3270 (z/OS)" in hlp_text
        assert "PF1" in hlp_text
        assert "PF11" in hlp_text
        assert "F11" in hlp_text

        # Return from Help.
        back = _assert_panel(await session.handle(Aid("F12")), hidden=False)
        assert "Worklist" in _text(back)

        # Live mode switch 5250 -> 3270 -> 5250.
        sw32 = _assert_panel(await session.handle(Aid("F6")), hidden=False)
        assert "z/OS 3270" in _text(sw32)
        sw52 = _assert_panel(await session.handle(Aid("F9")), hidden=False)
        assert "IBM i 5250" in _text(sw52)

        # CLEAR refreshes; UNKNOWN surfaces error without crashing.
        refreshed = _assert_panel(await session.handle(Aid("CLEAR")), hidden=False)
        assert "1-10 of 30" in _text(refreshed)
        unk = _assert_panel(await session.handle(Aid("UNKNOWN")), hidden=False)
        assert "[AID]" in _text(unk)

        # F3 on subscreen returns to worklist; F3 on worklist disconnects (None).
        _assert_panel(await session.handle(Aid("F4")), hidden=False)
        wrk = _assert_panel(await session.handle(Aid("F3")), hidden=False)
        assert "Worklist" in _text(wrk)
        assert await session.handle(Aid("F3")) is None

        # 3270 PF11 signs off and disconnects.
        s32 = PanelSession(client, "3270")
        await _sign_on(s32)
        assert await s32.handle(Aid("F11")) is None

        # SIGNOFF command disconnects; F3 on signon disconnects.
        s_cmd = PanelSession(client, "5250")
        await _sign_on(s_cmd)
        assert await s_cmd.handle(Aid("ENTER", "SIGNOFF")) is None

        s_init = PanelSession(client, "5250")
        _assert_panel(s_init.initial(), hidden=True)
        assert await s_init.handle(Aid("F3")) is None


@pytest.mark.asyncio
async def test_per_session_auth_isolation_and_header_enforcement(make_hub):
    hub = make_hub("lis")
    seen_headers: list[dict[str, str]] = []
    inner = hub.async_transport()

    class _SpyTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seen_headers.append(
                {
                    "x-api-key": request.headers.get("x-api-key", ""),
                    "authorization": request.headers.get("authorization", ""),
                }
            )
            return await inner.handle_async_request(request)

    async with httpx.AsyncClient(transport=_SpyTransport(), base_url=API, timeout=30) as client:
        sess_a = PanelSession(client, "5250")
        sess_b = PanelSession(client, "3270")

        await _sign_on(sess_a)
        _assert_panel(sess_b.initial(), hidden=True)
        # Session B must remain unauthenticated despite session A being signed in.
        blocked_b = _assert_panel(await sess_b.handle(Aid("F2")), hidden=True)
        assert "Sign on first" in _text(blocked_b)

        await sess_a.handle(Aid("ENTER", "5 1"))
        assert len(seen_headers) >= 5
        assert all(h["x-api-key"] == API_KEY and h["authorization"] == "" for h in seen_headers)


@pytest.mark.asyncio
async def test_results_paging_and_cp037_sanitization(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        # ACC-2026-000002 is a seeded final CMP (12 analytes -> 2 pages at 8/page).
        session = PanelSession(client, "5250")
        await _sign_on(session)
        await session.handle(Aid("ENTER", "ACC-2026-000002"))
        r1 = _assert_panel(await session.handle(Aid("F11")), hidden=False)
        assert "1-8 of 12" in _text(r1)
        r2 = _assert_panel(await session.handle(Aid("PGDN")), hidden=False)
        assert "9-12 of 12" in _text(r2)
        back = _assert_panel(await session.handle(Aid("PGUP")), hidden=False)
        assert "1-8 of 12" in _text(back)

        # Inject non-ASCII and newline characters in a result note and verify CP037 safety.
        created = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CBC"]},
            )
        ).json()
        await client.post(
            f"v1/specimens/{created['specimen_id']}/receive",
            headers=API_KEY_HEADER,
            json={"notes": "Bench1\nLine2 \u2014 ok"},
        )
        await client.post(
            f"v1/orders/{created['id']}/results",
            headers=API_KEY_HEADER,
            json={"results": [{"test_code": "6690-2", "value": 7.1, "notes": "Line1\nLine2 \u2014 ok"}]},
        )
        det = _assert_panel(await session.handle(Aid("ENTER", created["id"])), hidden=False)
        assert created["accession_number"] in _text(det)
        assert "Bench1 Line2 ? ok" in _text(det)
        _assert_panel(await session.handle(Aid("F11")), hidden=False)


@pytest.mark.asyncio
async def test_created_and_custom_internal_ids_and_aliquot_receive(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        created = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CBC"]},
            )
        ).json()
        oid = created["id"]
        sid = created["specimen_id"]
        assert oid.startswith("ord_")
        assert sid.startswith("spec_")

        session = PanelSession(client, "5250")
        await _sign_on(session)

        # Direct lookup by created specimen ID (spec_...) and receive via RCV command.
        by_spec = _assert_panel(await session.handle(Aid("ENTER", sid)), hidden=False)
        assert created["accession_number"] in _text(by_spec)

        conf_rcv = _assert_panel(
            await session.handle(Aid("ENTER", f"RCV {sid} cond=acceptable vol=4.5")),
            hidden=False,
        )
        assert f"POST v1/specimens/{sid}/receive" in _text(conf_rcv)
        done_rcv = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[RCV]" in _text(done_rcv)
        assert hub.context("lis").store["specimens"].get(sid)["status"] == "received"

        # Aliquot specimen (spec_...) targets the aliquot itself rather than the primary specimen.
        aliquot = (
            await client.post(
                f"v1/specimens/{sid}/aliquots",
                headers=API_KEY_HEADER,
                json={"volume_ml": 1.5},
            )
        ).json()
        aid = aliquot["id"]
        assert aid.startswith("spec_") and aid != sid

        conf_aliq = _assert_panel(
            await session.handle(Aid("ENTER", f"RCV {aid} cond=acceptable")),
            hidden=False,
        )
        assert f"POST v1/specimens/{aid}/receive" in _text(conf_aliq)
        done_aliq = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[RCV]" in _text(done_aliq)
        assert aid in _text(done_aliq)

        # Non-prefixed internal order & specimen IDs resolve for lookup, receive, and verify.
        custom_spec = {
            **created["specimen"],
            "id": "tube-9001",
            "order_id": "req-9001",
            "accession_number": "LAB-9001",
            "status": "ordered",
        }
        custom_ord = {
            **{k: v for k, v in created.items() if k != "specimen"},
            "id": "req-9001",
            "specimen_id": "tube-9001",
            "accession_number": "LAB-9001",
            "status": "ordered",
            "specimen_status": "ordered",
        }
        assert (await client.put("_emulator/state/specimens", json=custom_spec)).status_code == 200
        assert (await client.put("_emulator/state/orders", json=custom_ord)).status_code == 200

        _assert_panel(await session.handle(Aid("F4")), hidden=False)
        det_custom = _assert_panel(await session.handle(Aid("ENTER", "req-9001")), hidden=False)
        assert "LAB-9001" in _text(det_custom)

        by_custom_spec = _assert_panel(await session.handle(Aid("ENTER", "ACC tube-9001")), hidden=False)
        assert "LAB-9001" in _text(by_custom_spec)
        assert "tube-9001" in _text(by_custom_spec)

        conf_custom_rcv = _assert_panel(
            await session.handle(Aid("ENTER", 'RCV "notes=tube check" tube-9001 cond=acceptable')),
            hidden=False,
        )
        assert "POST v1/specimens/tube-9001/receive" in _text(conf_custom_rcv)
        _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert hub.context("lis").store["specimens"].get("tube-9001")["status"] == "received"

        assert (
            await client.post(
                "v1/orders/req-9001/results",
                headers=API_KEY_HEADER,
                json={"results": [{"test_code": "6690-2", "value": 6.9}]},
            )
        ).status_code == 201
        conf_custom_vfy = _assert_panel(
            await session.handle(Aid("ENTER", "VFY comments=ok req-9001 by=p035")),
            hidden=False,
        )
        assert "POST v1/orders/req-9001/verify" in _text(conf_custom_vfy)
        done_custom_vfy = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[FINAL]" in _text(done_custom_vfy)
        assert hub.context("lis").store["orders"].get("req-9001")["status"] == "final"


@pytest.mark.asyncio
async def test_accented_latin1_text_preserved_with_cp037_safety(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        # Store an NFD-decomposed accented patient name; NFC + CP037 must preserve accents cleanly.
        pat = dict(hub.context("lis").store["patients"].get("p018"))
        pat["display_name"] = "Jose\u0301 Garci\u0301a"
        assert (await client.put("_emulator/state/patients", json=pat)).status_code == 200

        created = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CBC"]},
            )
        ).json()
        oid = created["id"]
        await client.post(
            f"v1/specimens/{created['specimen_id']}/receive",
            headers=API_KEY_HEADER,
            json={"notes": "Caf\u00e9 \u00b5g/dL \u2014 ok"},
        )
        await client.post(
            f"v1/orders/{oid}/results",
            headers=API_KEY_HEADER,
            json={"results": [{"test_code": "6690-2", "value": 7.0}]},
        )

        session = PanelSession(client, "5250")
        await _sign_on(session)
        det = _assert_panel(await session.handle(Aid("ENTER", oid)), hidden=False)
        det_text = _text(det)
        assert "Jos\u00e9 Garc\u00eda" in det_text
        assert "Caf\u00e9 \u00b5g/dL ? ok" in det_text

        # Accented verification comment survives confirmation display and API persistence.
        _assert_panel(await session.handle(Aid("F9")), hidden=False)
        conf = _assert_panel(
            await session.handle(Aid("ENTER", 'by=p035 comments="V\u00e9rifi\u00e9 par Ren\u00e9e"')),
            hidden=False,
        )
        assert "V\u00e9rifi\u00e9 par Ren\u00e9e" in _text(conf)
        done = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert "[FINAL]" in _text(done)
        verified = hub.context("lis").store["orders"].get(oid)
        assert verified["verification_comments"] == "V\u00e9rifi\u00e9 par Ren\u00e9e"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["5250", "3270"])
async def test_quoted_note_does_not_consume_a_different_target(make_hub, mode: str) -> None:
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        orders = []
        for patient in ("p018", "p019"):
            response = await client.post(
                "v1/orders", headers=API_KEY_HEADER, json={"patient_mrn": patient, "panels": ["CBC"]}
            )
            assert response.status_code == 201
            orders.append(response.json())
        first, second = orders
        session = PanelSession(client, mode)
        await _sign_on(session)
        for command, target in (
            (f'RCV notes="tube check" {second["specimen_id"]}', f"specimens/{second['specimen_id']}/receive"),
            (f'VFY comments="ok" {second["id"]}', f"orders/{second['id']}/verify"),
            (f"VFY comments=ok {second['id']}", f"orders/{second['id']}/verify"),
        ):
            await session.handle(Aid("ENTER", first["id"]))
            panel = _assert_panel(await session.handle(Aid("ENTER", command)))
            assert f"POST v1/{target}" in _text(panel)
            await session.handle(Aid("F12"))

        await session.handle(Aid("ENTER", first["id"]))
        for command in ('RCV notes="unclosed', "VFY comments='unclosed"):
            panel = _assert_panel(await session.handle(Aid("ENTER", command)))
            assert "Check quotes" in _text(panel)
            assert "CONFIRMATION REQUIRED" not in _text(panel)


@pytest.mark.asyncio
async def test_no_unwanted_mutation_after_signoff_or_error_and_reset(make_hub):
    hub = make_hub("lis")
    async with _uncred_client(hub) as client:
        order_a = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CBC"]},
            )
        ).json()
        oid_a = order_a["id"]
        sid_a = order_a["specimen_id"]

        session = PanelSession(client, "5250")
        await _sign_on(session)
        _assert_panel(await session.handle(Aid("ENTER", oid_a)), hidden=False)

        # Missing target in RCV/VFY must not stage a mutation against the previously active order.
        bad_rcv = _assert_panel(
            await session.handle(Aid("ENTER", "RCV ord-doesnotexist cond=acceptable")),
            hidden=False,
        )
        assert "ORDER_NOT_FOUND" in _text(bad_rcv)
        assert "CONFIRMATION REQUIRED" not in _text(bad_rcv)
        _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert hub.context("lis").store["specimens"].get(sid_a)["status"] == "ordered"

        await client.post(
            f"v1/orders/{oid_a}/results",
            headers=API_KEY_HEADER,
            json={"results": [{"test_code": "6690-2", "value": 6.5}]},
        )
        bad_vfy = _assert_panel(
            await session.handle(Aid("ENTER", "VFY ord-doesnotexist by=p035")),
            hidden=False,
        )
        assert "ORDER_NOT_FOUND" in _text(bad_vfy)
        assert "CONFIRMATION REQUIRED" not in _text(bad_vfy)
        _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert hub.context("lis").store["orders"].get(oid_a)["status"] == "preliminary"

        # 401 during VFY target load returns hidden sign-on without staging a pending mutation.
        await client.post("_emulator/faults", json={"path": f"/v1/orders/{oid_a}", "status": 401, "times": 1})
        unauth_vfy = _assert_panel(
            await session.handle(Aid("ENTER", f"VFY {oid_a} by=p035")),
            hidden=True,
        )
        assert "Session unauthorized" in _text(unauth_vfy)
        _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=True)
        assert hub.context("lis").store["orders"].get(oid_a)["status"] == "preliminary"

        # Navigating away from Help opened from Confirm clears pending mutation.
        await _sign_on(session)
        conf = _assert_panel(await session.handle(Aid("ENTER", f"VFY {oid_a} by=p035")), hidden=False)
        assert "CONFIRMATION REQUIRED" in _text(conf)
        _assert_panel(await session.handle(Aid("F1")), hidden=False)
        wrk = _assert_panel(await session.handle(Aid("F2")), hidden=False)
        assert "Worklist" in _text(wrk)
        _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=False)
        assert hub.context("lis").store["orders"].get(oid_a)["status"] == "preliminary"

        # SIGNOFF on Confirm aborts pending mutation and disconnects; later YES cannot mutate.
        conf2 = _assert_panel(await session.handle(Aid("ENTER", f"VFY {oid_a} by=p035")), hidden=False)
        assert "CONFIRMATION REQUIRED" in _text(conf2)
        assert await session.handle(Aid("ENTER", "SIGNOFF")) is None
        _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=True)
        assert hub.context("lis").store["orders"].get(oid_a)["status"] == "preliminary"

        # 401 on post-mutation reload keeps hidden sign-on and unauthorized status intact.
        await _sign_on(session)
        _assert_panel(await session.handle(Aid("ENTER", f"VFY {oid_a} by=p035")), hidden=False)
        await client.post(
            "_emulator/faults",
            json={"method": "GET", "path": f"/v1/orders/{oid_a}", "status": 401, "times": 1},
        )
        unauth_after = _assert_panel(await session.handle(Aid("ENTER", "YES")), hidden=True)
        assert "Session unauthorized" in _text(unauth_after)
        assert hub.context("lis").store["orders"].get(oid_a)["status"] == "final"

        # Reset while on page 4 and viewing a created order clears stale order and rewinds worklist.
        await _sign_on(session)
        order_b = (
            await client.post(
                "v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CBC"]},
            )
        ).json()
        _assert_panel(await session.handle(Aid("F5")), hidden=False)
        _assert_panel(await session.handle(Aid("F8")), hidden=False)
        _assert_panel(await session.handle(Aid("F8")), hidden=False)
        p4 = _assert_panel(await session.handle(Aid("F8")), hidden=False)
        assert "31-32 of 32" in _text(p4)

        _assert_panel(await session.handle(Aid("ENTER", order_b["id"])), hidden=False)
        _assert_panel(await session.handle(Aid("F10")), hidden=False)

        assert (await client.post("_emulator/reset")).status_code == 200
        gone = _assert_panel(await session.handle(Aid("F5")), hidden=False)
        assert "ORDER_NOT_FOUND" in _text(gone)
        blocked_go = _assert_panel(await session.handle(Aid("ENTER", "GO")), hidden=False)
        assert "[VAL]" in _text(blocked_go)
        assert "CONFIRMATION REQUIRED" not in _text(blocked_go)

        rewound = _assert_panel(await session.handle(Aid("F2")), hidden=False)
        assert "1-10 of 30" in _text(rewound)
