"""Official `blpapi` SDK contract tests driven through `LocalSession`."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import httpx
import pytest

from emulators.core.clock import Clock, parse_instant
from emulators.core.hub import EmulatorHub

pytestmark = pytest.mark.sdk

REFDATA_SERVICE = "//blp/refdata"
MKTDATA_SERVICE = "//blp/mktdata"
ANCHOR_DATE = "2026-10-16"
ANCHOR_DAY = date(2026, 10, 16)


def _make_hub() -> EmulatorHub:
    return EmulatorHub(
        providers=["bloomberg"],
        anchor=ANCHOR_DATE,
        clock=Clock(parse_instant(ANCHOR_DATE)),
    )


def _issue_token(hub: EmulatorHub, *, user_id: str | None = "p001", app_only: bool = False) -> str:
    if app_only:
        return (
            hub.context("bloomberg").tokens.issue_access(user_id=None, client_id="test", app_only=True).token
        )
    return hub.context("bloomberg").tokens.issue_access(user_id=user_id, client_id="test").token


def _drain_messages(
    session: Any,
    blpapi: Any,
    *,
    event_type: Any | None = None,
    timeout_ms: int = 200,
    max_events: int = 20,
) -> list[Any]:
    messages: list[Any] = []
    for _ in range(max_events):
        event = session.tryNextEvent()
        if event is None:
            if messages or timeout_ms <= 0:
                break
            event = session.nextEvent(timeout_ms)
        assert isinstance(event, blpapi.Event)
        if event.eventType() == blpapi.Event.TIMEOUT:
            break
        if event_type is None or event.eventType() == event_type:
            for msg in event:
                assert isinstance(msg, blpapi.Message)
                messages.append(msg)
    return messages


def _collect_response_messages(
    session: Any,
    blpapi: Any,
    correlation_id: Any,
    *,
    timeout_ms: int = 1000,
    max_events: int = 20,
) -> list[Any]:
    responses: list[Any] = []
    for _ in range(max_events):
        event = session.nextEvent(timeout_ms)
        assert isinstance(event, blpapi.Event)
        ev_type = event.eventType()
        assert ev_type != blpapi.Event.TIMEOUT, "Timed out waiting for BLPAPI response event"
        if ev_type not in (blpapi.Event.PARTIAL_RESPONSE, blpapi.Event.RESPONSE):
            continue
        matched = False
        for msg in event:
            assert isinstance(msg, blpapi.Message)
            if msg.correlationId() == correlation_id:
                responses.append(msg)
                matched = True
        if matched and ev_type == blpapi.Event.RESPONSE:
            return responses
    pytest.fail("Did not receive final BLPAPI RESPONSE event")


def _extract_bar_date(bar: Any) -> date:
    raw = bar.getElementAsDatetime("date")
    if isinstance(raw, datetime):
        return raw.date()
    assert isinstance(raw, date)
    return raw


@pytest.fixture
def blpapi_env() -> Iterator[dict[str, Any]]:
    blpapi = pytest.importorskip("blpapi")
    from emulators.providers.bloomberg.blpapi import LocalSession

    hub = _make_hub()
    token = _issue_token(hub)
    session = LocalSession(hub, token)
    try:
        yield {
            "blpapi": blpapi,
            "LocalSession": LocalSession,
            "hub": hub,
            "token": token,
            "session": session,
        }
    finally:
        session.stop()


def test_session_start_open_service_and_stop() -> None:
    blpapi = pytest.importorskip("blpapi")
    from emulators.providers.bloomberg.blpapi import LocalSession

    hub = _make_hub()
    session = LocalSession(hub, _issue_token(hub))
    stopped = False
    try:
        assert session.start() is True
        start_msgs = _drain_messages(session, blpapi, event_type=blpapi.Event.SESSION_STATUS)
        start_types = [msg.messageType() for msg in start_msgs]
        assert blpapi.Names.SESSION_STARTED in start_types

        assert session.openService(REFDATA_SERVICE) is True
        ref_status = _drain_messages(session, blpapi, event_type=blpapi.Event.SERVICE_STATUS)
        assert any(msg.messageType() == blpapi.Names.SERVICE_OPENED for msg in ref_status)
        for msg in ref_status:
            if msg.messageType() == blpapi.Names.SERVICE_OPENED and msg.hasElement("serviceName"):
                assert msg.getElementAsString("serviceName") == REFDATA_SERVICE

        refdata = session.getService(REFDATA_SERVICE)
        assert isinstance(refdata, blpapi.Service)
        assert refdata.name() == REFDATA_SERVICE
        assert refdata.hasOperation("ReferenceDataRequest")
        assert refdata.hasOperation("HistoricalDataRequest")

        req = refdata.createRequest("ReferenceDataRequest")
        assert isinstance(req, blpapi.Request)

        assert session.openService(MKTDATA_SERVICE) is True
        mkt_status = _drain_messages(session, blpapi, event_type=blpapi.Event.SERVICE_STATUS)
        assert any(msg.messageType() == blpapi.Names.SERVICE_OPENED for msg in mkt_status)
        mktdata = session.getService(MKTDATA_SERVICE)
        assert isinstance(mktdata, blpapi.Service)
        assert mktdata.name() == MKTDATA_SERVICE

        assert session.stop() is True
        stopped = True
        stop_msgs = _drain_messages(session, blpapi, event_type=blpapi.Event.SESSION_STATUS)
        assert blpapi.Names.SESSION_TERMINATED in [msg.messageType() for msg in stop_msgs]
    finally:
        if not stopped:
            session.stop()


def test_reference_data_request_fields_and_correlators(blpapi_env: dict[str, Any]) -> None:
    blpapi = blpapi_env["blpapi"]
    session = blpapi_env["session"]

    assert session.start() is True
    assert session.openService(REFDATA_SERVICE) is True
    _drain_messages(session, blpapi, timeout_ms=0)

    service = session.getService(REFDATA_SERVICE)
    request = service.createRequest("ReferenceDataRequest")
    assert isinstance(request, blpapi.Request)
    request.append("securities", "HAG US Equity")
    request.append("fields", "PX_LAST")
    request.append("fields", "NAME")

    explicit_cid = blpapi.CorrelationId(101)
    returned_cid = session.sendRequest(request, correlationId=explicit_cid)
    assert isinstance(returned_cid, blpapi.CorrelationId)
    assert returned_cid == explicit_cid

    messages = _collect_response_messages(session, blpapi, explicit_cid)
    assert len(messages) == 1
    msg = messages[0]
    assert msg.messageType() == "ReferenceDataResponse"
    assert msg.correlationId() == explicit_cid

    sec_array = msg.getElement("securityData")
    assert sec_array.numValues() == 1
    sec_data = sec_array.getValueAsElement(0)
    assert sec_data.getElementAsString("security") == "HAG US Equity"
    assert not sec_data.hasElement("securityError")
    if sec_data.hasElement("fieldExceptions"):
        assert sec_data.getElement("fieldExceptions").numValues() == 0

    field_data = sec_data.getElement("fieldData")
    assert field_data.getElementAsFloat("PX_LAST") == pytest.approx(100.0)
    assert field_data.getElementAsString("NAME") == "Halcyon Advisory Group"

    auto_request = service.createRequest("ReferenceDataRequest")
    auto_request.append("securities", "HAG US Equity")
    auto_request.append("fields", "PX_LAST")
    auto_cid = session.sendRequest(auto_request, correlationId=None)
    assert isinstance(auto_cid, blpapi.CorrelationId)
    assert auto_cid.type() != blpapi.CorrelationType.UNSET_TYPE

    auto_messages = _collect_response_messages(session, blpapi, auto_cid)
    assert len(auto_messages) == 1
    assert auto_messages[0].correlationId() == auto_cid
    auto_sec = auto_messages[0].getElement("securityData").getValueAsElement(0)
    assert auto_sec.getElement("fieldData").getElementAsFloat("PX_LAST") == pytest.approx(100.0)


def test_reference_data_unknown_ticker_and_unknown_field(blpapi_env: dict[str, Any]) -> None:
    blpapi = blpapi_env["blpapi"]
    session = blpapi_env["session"]

    assert session.start() is True
    assert session.openService(REFDATA_SERVICE) is True
    _drain_messages(session, blpapi, timeout_ms=0)

    service = session.getService(REFDATA_SERVICE)
    request = service.createRequest("ReferenceDataRequest")
    request.append("securities", "NOPE US Equity")
    request.append("securities", "HAG US Equity")
    request.append("fields", "PX_LAST")
    request.append("fields", "NO_SUCH_FIELD")

    cid = blpapi.CorrelationId(102)
    assert session.sendRequest(request, correlationId=cid) == cid
    messages = _collect_response_messages(session, blpapi, cid)
    assert len(messages) == 1

    sec_array = messages[0].getElement("securityData")
    by_security = {
        sec_array.getValueAsElement(idx).getElementAsString("security"): sec_array.getValueAsElement(idx)
        for idx in range(sec_array.numValues())
    }
    assert set(by_security) == {"NOPE US Equity", "HAG US Equity"}

    unknown_sec = by_security["NOPE US Equity"]
    assert unknown_sec.hasElement("securityError")
    sec_err = unknown_sec.getElement("securityError")
    assert sec_err.hasElement("message") or sec_err.hasElement("category")

    valid_sec = by_security["HAG US Equity"]
    assert not valid_sec.hasElement("securityError")
    assert valid_sec.getElement("fieldData").getElementAsFloat("PX_LAST") == pytest.approx(100.0)
    assert valid_sec.hasElement("fieldExceptions")
    field_exceptions = valid_sec.getElement("fieldExceptions")
    assert field_exceptions.numValues() == 1
    field_exc = field_exceptions.getValueAsElement(0)
    assert field_exc.getElementAsString("fieldId") == "NO_SUCH_FIELD"
    assert field_exc.hasElement("errorInfo")


def test_historical_data_request_date_and_ohlc(blpapi_env: dict[str, Any]) -> None:
    blpapi = blpapi_env["blpapi"]
    session = blpapi_env["session"]

    assert session.start() is True
    assert session.openService(REFDATA_SERVICE) is True
    _drain_messages(session, blpapi, timeout_ms=0)

    service = session.getService(REFDATA_SERVICE)
    request = service.createRequest("HistoricalDataRequest")
    request.append("securities", "HAG US Equity")
    for field_name in ("PX_OPEN", "PX_HIGH", "PX_LOW", "PX_LAST", "VOLUME"):
        request.append("fields", field_name)
    request.set("startDate", "20261001")
    request.set("endDate", "20261016")
    request.set("periodicitySelection", "DAILY")

    cid = blpapi.CorrelationId(103)
    assert session.sendRequest(request, correlationId=cid) == cid
    messages = _collect_response_messages(session, blpapi, cid)
    assert messages

    bars_by_date: dict[date, Any] = {}
    for msg in messages:
        assert msg.messageType() == "HistoricalDataResponse"
        assert msg.correlationId() == cid
        sec_data = msg.getElement("securityData")
        assert sec_data.getElementAsString("security") == "HAG US Equity"
        field_data = sec_data.getElement("fieldData")
        for idx in range(field_data.numValues()):
            bar = field_data.getValueAsElement(idx)
            bar_date = _extract_bar_date(bar)
            assert date(2026, 10, 1) <= bar_date <= ANCHOR_DAY
            open_px = bar.getElementAsFloat("PX_OPEN")
            high_px = bar.getElementAsFloat("PX_HIGH")
            low_px = bar.getElementAsFloat("PX_LOW")
            last_px = bar.getElementAsFloat("PX_LAST")
            assert low_px > 0
            assert high_px >= max(open_px, last_px)
            assert low_px <= min(open_px, last_px)
            bars_by_date[bar_date] = bar

    assert len(bars_by_date) >= 5
    assert ANCHOR_DAY in bars_by_date
    assert bars_by_date[ANCHOR_DAY].getElementAsFloat("PX_LAST") == pytest.approx(100.0)


def test_market_data_subscription_and_unsubscribe(blpapi_env: dict[str, Any]) -> None:
    blpapi = blpapi_env["blpapi"]
    session = blpapi_env["session"]

    assert session.start() is True
    assert session.openService(MKTDATA_SERVICE) is True
    _drain_messages(session, blpapi, timeout_ms=0)

    sub_cid = blpapi.CorrelationId(202)
    subs = blpapi.SubscriptionList()
    subs.add("HAG US Equity", ["LAST_PRICE", "BID", "ASK"], correlationId=sub_cid)
    session.subscribe(subs)

    started = False
    data_msg: Any | None = None
    for _ in range(20):
        event = session.nextEvent(1000)
        assert isinstance(event, blpapi.Event)
        if event.eventType() == blpapi.Event.TIMEOUT:
            break
        for msg in event:
            assert isinstance(msg, blpapi.Message)
            if msg.correlationId() != sub_cid:
                continue
            if (
                event.eventType() == blpapi.Event.SUBSCRIPTION_STATUS
                and msg.messageType() == blpapi.Names.SUBSCRIPTION_STARTED
            ):
                started = True
            elif event.eventType() == blpapi.Event.SUBSCRIPTION_DATA:
                data_msg = msg
        if started and data_msg is not None:
            break

    assert started is True
    assert data_msg is not None
    assert data_msg.correlationId() == sub_cid
    last_field = "LAST_PRICE" if data_msg.hasElement("LAST_PRICE") else "PX_LAST"
    assert data_msg.hasElement(last_field)
    assert data_msg.getElementAsFloat(last_field) == pytest.approx(100.0)
    assert data_msg.getElementAsFloat("BID") == pytest.approx(99.99)
    assert data_msg.getElementAsFloat("ASK") == pytest.approx(100.01)

    session.unsubscribe(subs)
    terminated = False
    for _ in range(20):
        event = session.nextEvent(1000)
        assert isinstance(event, blpapi.Event)
        if event.eventType() == blpapi.Event.TIMEOUT:
            break
        if event.eventType() != blpapi.Event.SUBSCRIPTION_STATUS:
            continue
        for msg in event:
            assert isinstance(msg, blpapi.Message)
            if msg.correlationId() == sub_cid and msg.messageType() == blpapi.Names.SUBSCRIPTION_TERMINATED:
                terminated = True
                break
        if terminated:
            break
    assert terminated is True


def test_queue_timeout_and_try_next_event(blpapi_env: dict[str, Any]) -> None:
    blpapi = blpapi_env["blpapi"]
    session = blpapi_env["session"]

    assert session.start() is True
    _drain_messages(session, blpapi, timeout_ms=0)

    assert session.tryNextEvent() is None

    started = time.monotonic()
    event = session.nextEvent(50)
    elapsed = time.monotonic() - started
    assert isinstance(event, blpapi.Event)
    assert event.eventType() == blpapi.Event.TIMEOUT
    assert elapsed < 2.0


async def test_subscription_recovers_and_reports_expiry(blpapi_env: dict[str, Any]) -> None:
    sdk, hub = blpapi_env["blpapi"], blpapi_env["hub"]
    session = blpapi_env["session"]
    assert session.start() and session.openService(MKTDATA_SERVICE)
    _drain_messages(session, sdk, timeout_ms=0)
    subs = sdk.SubscriptionList()
    cid = sdk.CorrelationId(72)
    subs.add("//blp/mktdata/ticker/HAG%20US%20Equity", ["LAST_PRICE", "BID"], correlationId=cid)
    session.subscribe(subs)
    assert session.nextEvent(500).eventType() == sdk.Event.SUBSCRIPTION_STATUS
    assert next(iter(session.nextEvent(500))).getElementAsFloat("LAST_PRICE") == 100
    async with httpx.AsyncClient(
        transport=hub.async_transport(), base_url="https://bloomberg.emulators.local"
    ) as client:
        fault = await client.post(
            "/_emulator/faults", json={"path": "^/v1/securities/HAG$", "status": 503, "times": 1}
        )
        assert fault.is_success
        assert (
            await client.post("/_emulator/actions/set_price", json={"ticker": "HAG", "price": 121})
        ).is_success
    update = next(iter(session.nextEvent(3000)))
    assert update.correlationId() == cid and update.getElementAsFloat("LAST_PRICE") == 121
    assert any(row["status"] == 503 for row in hub.context("bloomberg").journal.entries())
    hub.context("bloomberg").tokens.revoke(blpapi_env["token"])
    failure = next(iter(session.nextEvent(3000)))
    assert failure.messageType() == sdk.Names.SUBSCRIPTION_FAILURE
    assert failure.getElement("reason").getElementAsInteger("errorCode") == 401
    assert not session.openService(REFDATA_SERVICE)


def test_historical_partial_and_final_events(blpapi_env: dict[str, Any]) -> None:
    session = blpapi_env["session"]
    sdk = blpapi_env["blpapi"]
    assert session.start() and session.openService(REFDATA_SERVICE)
    _drain_messages(session, sdk, timeout_ms=0)
    req = session.getService(REFDATA_SERVICE).createRequest("HistoricalDataRequest")
    req.fromPy(
        {
            "securities": ["HAG US Equity", "HAG001 US Equity"],
            "fields": ["PX_LAST"],
            "startDate": "20261016",
            "endDate": "20261016",
        }
    )
    cid = session.sendRequest(req)
    for seq, kind in enumerate([sdk.Event.PARTIAL_RESPONSE, sdk.Event.RESPONSE]):
        event = session.nextEvent(500)
        assert event.eventType() == kind
        msg = next(iter(event))
        assert msg.correlationId() == cid
        row = msg.getElement("securityData")
        assert row.getElementAsInteger("sequenceNumber") == seq
        assert _extract_bar_date(row.getElement("fieldData").getValueAsElement(0)) == ANCHOR_DAY


def test_http_journal_records_requests(blpapi_env: dict[str, Any]) -> None:
    blpapi = blpapi_env["blpapi"]
    hub = blpapi_env["hub"]
    token = blpapi_env["token"]
    session = blpapi_env["session"]

    journal = hub.context("bloomberg").journal
    journal.clear()

    assert session.start() is True
    assert session.openService(REFDATA_SERVICE) is True
    _drain_messages(session, blpapi, timeout_ms=0)

    service = session.getService(REFDATA_SERVICE)
    ref_req = service.createRequest("ReferenceDataRequest")
    ref_req.append("securities", "HAG US Equity")
    ref_req.append("fields", "PX_LAST")
    ref_cid = session.sendRequest(ref_req, correlationId=blpapi.CorrelationId(301))
    _collect_response_messages(session, blpapi, ref_cid)

    hist_req = service.createRequest("HistoricalDataRequest")
    hist_req.append("securities", "HAG US Equity")
    hist_req.append("fields", "PX_LAST")
    hist_req.set("startDate", "20261001")
    hist_req.set("endDate", "20261016")
    hist_req.set("periodicitySelection", "DAILY")
    hist_cid = session.sendRequest(hist_req, correlationId=blpapi.CorrelationId(302))
    _collect_response_messages(session, blpapi, hist_cid)

    entries = journal.entries()
    assert entries
    assert all(entry["provider"] == "bloomberg" for entry in entries)
    assert all(entry["path"].startswith("/v1/") for entry in entries)
    assert all(entry["status"] == 200 for entry in entries)
    assert any("HAG" in entry["path"] for entry in entries)

    auth_headers = [
        entry["headers"]["authorization"] for entry in entries if "authorization" in entry["headers"]
    ]
    assert auth_headers
    assert all(token not in header for header in auth_headers)


@pytest.mark.parametrize(
    ("token_kind", "expected_status"),
    [
        ("invalid", 401),
        ("app_only", 403),
    ],
)
def test_invalid_credentials_rejected(token_kind: str, expected_status: int) -> None:
    blpapi = pytest.importorskip("blpapi")
    from emulators.providers.bloomberg.blpapi import LocalSession

    hub = _make_hub()
    token = "bbg-invalid-token" if token_kind == "invalid" else _issue_token(hub, app_only=True)
    session = LocalSession(hub, token)
    try:
        assert session.start() is False
        msgs = _drain_messages(session, blpapi, event_type=blpapi.Event.SESSION_STATUS)
        assert blpapi.Names.SESSION_STARTUP_FAILURE in [msg.messageType() for msg in msgs]
    finally:
        session.stop()

    entries = hub.context("bloomberg").journal.entries()
    assert any(entry["status"] == expected_status for entry in entries)
