"""Contract tests for Bloomberg BLPAPI TestUtil XML schemas against native blpapi."""

from __future__ import annotations

from datetime import date

import pytest

from emulators.providers.bloomberg import blp_schema

blpapi = pytest.importorskip("blpapi")

pytestmark = pytest.mark.sdk

_FULL_FIELD_DATA: dict[str, str | float | int] = {
    "NAME": "Halcyon Advisory Group",
    "SECURITY_NAME": "Halcyon Advisory Group",
    "TICKER": "HAG",
    "CRNCY": "USD",
    "PX_LAST": 100.0,
    "PX_BID": 99.99,
    "PX_ASK": 100.01,
    "PX_OPEN": 99.5,
    "PX_HIGH": 101.25,
    "PX_LOW": 99.1,
    "PX_CLOSE_1D": 99.25,
    "CHG_NET_1D": 0.75,
    "CHG_PCT_1D": 0.76,
    "CUR_MKT_CAP": 1500000000.0,
    "PX_VOLUME": 2500000000,
}


def test_service_caching_and_unknown_rejection() -> None:
    refdata_first = blp_schema.service("//blp/refdata")
    refdata_second = blp_schema.service("//blp/refdata")
    mktdata_first = blp_schema.service("//blp/mktdata")
    mktdata_second = blp_schema.service("//blp/mktdata")

    assert refdata_first is refdata_second
    assert mktdata_first is mktdata_second
    assert refdata_first.name() == "//blp/refdata"
    assert mktdata_first.name() == "//blp/mktdata"

    with pytest.raises(ValueError, match="Unsupported Bloomberg service"):
        blp_schema.service("//blp/unknown")

    assert set(blp_schema._SERVICE_CACHE) <= {"//blp/refdata", "//blp/mktdata"}


def test_reference_data_create_request() -> None:
    svc = blp_schema.service("//blp/refdata")
    assert svc.hasOperation("ReferenceDataRequest")

    req = svc.createRequest("ReferenceDataRequest")
    req.append("securities", "HAG US Equity")
    req.append("securities", "HAG001 US Equity")
    req.append("fields", "NAME")
    req.append("fields", "PX_LAST")
    req.append("fields", "PX_VOLUME")

    securities = req.getElement("securities")
    fields = req.getElement("fields")
    assert [securities.getValueAsString(i) for i in range(securities.numValues())] == [
        "HAG US Equity",
        "HAG001 US Equity",
    ]
    assert [fields.getValueAsString(i) for i in range(fields.numValues())] == [
        "NAME",
        "PX_LAST",
        "PX_VOLUME",
    ]


def test_historical_data_create_request() -> None:
    svc = blp_schema.service("//blp/refdata")
    assert svc.hasOperation("HistoricalDataRequest")

    req = svc.createRequest("HistoricalDataRequest")
    req.append("securities", "HAG US Equity")
    req.append("fields", "PX_OPEN")
    req.append("fields", "PX_LAST")
    req.append("fields", "PX_VOLUME")
    req.set("startDate", "20261201")
    req.set("endDate", "20261218")
    req.set("periodicitySelection", "DAILY")
    req.set("maxDataPoints", 20)

    elem = req.asElement()
    assert elem.getElement("securities").getValueAsString(0) == "HAG US Equity"
    assert elem.getElement("fields").numValues() == 3
    assert elem.getElementAsString("startDate") == "20261201"
    assert elem.getElementAsString("endDate") == "20261218"
    assert elem.getElementAsString("periodicitySelection") == "DAILY"
    assert elem.getElementAsInteger("maxDataPoints") == 20


def test_reference_data_response_nested_event() -> None:
    svc = blp_schema.service("//blp/refdata")
    op = svc.getOperation("ReferenceDataRequest")
    assert op.numResponseDefinitions() == 1
    resp_def = op.getResponseDefinitionAt(0)

    event = blpapi.test.createEvent(blpapi.Event.RESPONSE)
    props = blpapi.test.MessageProperties()
    props.setCorrelationIds([blpapi.CorrelationId(101)])
    props.setService(svc)
    formatter = blpapi.test.appendMessage(event, resp_def, props)
    formatter.formatMessageDict(
        {
            "securityData": [
                {
                    "security": "HAG US Equity",
                    "sequenceNumber": 0,
                    "fieldData": dict(_FULL_FIELD_DATA),
                    "fieldExceptions": [
                        {
                            "fieldId": "UNKNOWN_FIELD",
                            "errorInfo": {
                                "source": "blp",
                                "code": 9,
                                "category": "BAD_FLD",
                                "message": "Field not valid",
                                "subcategory": "INVALID_FIELD",
                            },
                        },
                    ],
                },
                {
                    "security": "BAD US Equity",
                    "sequenceNumber": 1,
                    "securityError": {
                        "source": "blp",
                        "code": 15,
                        "category": "BAD_SEC",
                        "message": "Unknown/Invalid security",
                        "subcategory": "INVALID_SECURITY",
                    },
                },
            ],
        }
    )

    assert event.eventType() == blpapi.Event.RESPONSE
    messages = list(event)
    assert len(messages) == 1
    msg = messages[0]
    assert msg.messageType() == blpapi.Name("ReferenceDataResponse")
    cid = msg.correlationId()
    assert cid is not None
    assert cid.value() == 101

    sec_array = msg.getElement("securityData")
    assert sec_array.numValues() == 2

    sec0 = sec_array.getValueAsElement(0)
    assert sec0.getElementAsString("security") == "HAG US Equity"
    assert sec0.getElementAsInteger("sequenceNumber") == 0
    field_data = sec0.getElement("fieldData")
    assert field_data.getElementAsString("NAME") == "Halcyon Advisory Group"
    assert field_data.getElementAsString("SECURITY_NAME") == "Halcyon Advisory Group"
    assert field_data.getElementAsString("TICKER") == "HAG"
    assert field_data.getElementAsString("CRNCY") == "USD"
    assert field_data.getElementAsFloat("PX_LAST") == pytest.approx(100.0)
    assert field_data.getElementAsFloat("PX_BID") == pytest.approx(99.99)
    assert field_data.getElementAsFloat("PX_ASK") == pytest.approx(100.01)
    assert field_data.getElementAsFloat("PX_OPEN") == pytest.approx(99.5)
    assert field_data.getElementAsFloat("PX_HIGH") == pytest.approx(101.25)
    assert field_data.getElementAsFloat("PX_LOW") == pytest.approx(99.1)
    assert field_data.getElementAsFloat("PX_CLOSE_1D") == pytest.approx(99.25)
    assert field_data.getElementAsFloat("CHG_NET_1D") == pytest.approx(0.75)
    assert field_data.getElementAsFloat("CHG_PCT_1D") == pytest.approx(0.76)
    assert field_data.getElementAsFloat("CUR_MKT_CAP") == pytest.approx(1500000000.0)
    assert field_data.getElementAsInteger("PX_VOLUME") == 2500000000

    field_exceptions = sec0.getElement("fieldExceptions")
    assert field_exceptions.numValues() == 1
    exc0 = field_exceptions.getValueAsElement(0)
    assert exc0.getElementAsString("fieldId") == "UNKNOWN_FIELD"
    exc_err = exc0.getElement("errorInfo")
    assert exc_err.getElementAsString("source") == "blp"
    assert exc_err.getElementAsInteger("code") == 9
    assert exc_err.getElementAsString("category") == "BAD_FLD"
    assert exc_err.getElementAsString("message") == "Field not valid"
    assert exc_err.getElementAsString("subcategory") == "INVALID_FIELD"

    sec1 = sec_array.getValueAsElement(1)
    assert sec1.getElementAsString("security") == "BAD US Equity"
    assert sec1.getElementAsInteger("sequenceNumber") == 1
    sec_err = sec1.getElement("securityError")
    assert sec_err.getElementAsString("source") == "blp"
    assert sec_err.getElementAsInteger("code") == 15
    assert sec_err.getElementAsString("category") == "BAD_SEC"
    assert sec_err.getElementAsString("subcategory") == "INVALID_SECURITY"


def test_response_error_on_refdata_responses() -> None:
    svc = blp_schema.service("//blp/refdata")
    for op_name, expected_msg in (
        ("ReferenceDataRequest", "ReferenceDataResponse"),
        ("HistoricalDataRequest", "HistoricalDataResponse"),
    ):
        resp_def = svc.getOperation(op_name).getResponseDefinitionAt(0)
        event = blpapi.test.createEvent(blpapi.Event.RESPONSE)
        formatter = blpapi.test.appendMessage(event, resp_def)
        formatter.formatMessageDict(
            {
                "responseError": {
                    "source": "blp",
                    "code": 500,
                    "category": "LIMIT",
                    "message": "Daily limit reached",
                    "subcategory": "DAILY_LIMIT",
                },
            }
        )
        msg = next(iter(event))
        assert msg.messageType() == blpapi.Name(expected_msg)
        err = msg.getElement("responseError")
        assert err.getElementAsString("source") == "blp"
        assert err.getElementAsInteger("code") == 500
        assert err.getElementAsString("category") == "LIMIT"
        assert err.getElementAsString("message") == "Daily limit reached"
        assert err.getElementAsString("subcategory") == "DAILY_LIMIT"


def test_historical_data_response_nested_event() -> None:
    svc = blp_schema.service("//blp/refdata")
    op = svc.getOperation("HistoricalDataRequest")
    resp_def = op.getResponseDefinitionAt(0)

    event = blpapi.test.createEvent(blpapi.Event.RESPONSE)
    formatter = blpapi.test.appendMessage(event, resp_def)
    formatter.pushElement("securityData")
    formatter.setElement("security", "HAG US Equity")
    formatter.setElement("sequenceNumber", 0)
    formatter.pushElement("fieldData")

    formatter.appendElement()
    formatter.setElement("date", date(2026, 12, 17))
    formatter.setElement("PX_OPEN", 98.75)
    formatter.setElement("PX_LAST", 99.25)
    formatter.setElement("PX_VOLUME", 41000)
    formatter.popElement()

    formatter.appendElement()
    formatter.setElement("date", date(2026, 12, 18))
    formatter.setElement("PX_OPEN", 99.5)
    formatter.setElement("PX_LAST", 100.0)
    formatter.setElement("PX_VOLUME", 45200)
    formatter.popElement()

    formatter.popElement()
    formatter.popElement()

    msg = next(iter(event))
    assert msg.messageType() == blpapi.Name("HistoricalDataResponse")
    sec_data = msg.getElement("securityData")
    assert sec_data.getElementAsString("security") == "HAG US Equity"
    assert sec_data.getElementAsInteger("sequenceNumber") == 0

    bars = sec_data.getElement("fieldData")
    assert bars.numValues() == 2

    bar0 = bars.getValueAsElement(0)
    assert bar0.getElementAsDatetime("date") == date(2026, 12, 17)
    assert bar0.getElementAsFloat("PX_OPEN") == pytest.approx(98.75)
    assert bar0.getElementAsFloat("PX_LAST") == pytest.approx(99.25)
    assert bar0.getElementAsInteger("PX_VOLUME") == 41000

    bar1 = bars.getValueAsElement(1)
    assert bar1.getElementAsDatetime("date") == date(2026, 12, 18)
    assert bar1.getElementAsFloat("PX_OPEN") == pytest.approx(99.5)
    assert bar1.getElementAsFloat("PX_LAST") == pytest.approx(100.0)
    assert bar1.getElementAsInteger("PX_VOLUME") == 45200


def test_mktdata_subscription_event() -> None:
    svc = blp_schema.service("//blp/mktdata")
    assert svc.hasEventDefinition("MarketDataEvents")
    ev_def = svc.getEventDefinition("MarketDataEvents")
    assert ev_def.typeDefinition().name() == blpapi.Name("MarketDataUpdate")

    event = blpapi.test.createEvent(blpapi.Event.SUBSCRIPTION_DATA)
    props = blpapi.test.MessageProperties()
    props.setCorrelationIds([blpapi.CorrelationId("HAG US Equity")])
    props.setService(svc)
    formatter = blpapi.test.appendMessage(event, ev_def, props)
    formatter.formatMessageDict(dict(_FULL_FIELD_DATA))

    assert event.eventType() == blpapi.Event.SUBSCRIPTION_DATA
    msg = next(iter(event))
    assert msg.messageType() == blpapi.Name("MarketDataEvents")
    cid = msg.correlationId()
    assert cid is not None
    assert cid.value() == "HAG US Equity"
    assert msg.getElementAsString("NAME") == "Halcyon Advisory Group"
    assert msg.getElementAsString("TICKER") == "HAG"
    assert msg.getElementAsString("CRNCY") == "USD"
    assert msg.getElementAsFloat("PX_LAST") == pytest.approx(100.0)
    assert msg.getElementAsFloat("CUR_MKT_CAP") == pytest.approx(1500000000.0)
    assert msg.getElementAsInteger("PX_VOLUME") == 2500000000
