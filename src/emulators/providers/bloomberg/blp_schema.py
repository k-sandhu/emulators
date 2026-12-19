"""Minimal Bloomberg BLPAPI TestUtil XML schema generator for native SDK 3.26.11.1."""

from __future__ import annotations

from threading import Lock
from typing import Any
from weakref import WeakValueDictionary

REFDATA_SERVICE = "//blp/refdata"
MKTDATA_SERVICE = "//blp/mktdata"

MARKET_DATA_FIELDS: tuple[tuple[str, str], ...] = (
    ("NAME", "String"),
    ("SECURITY_NAME", "String"),
    ("TICKER", "String"),
    ("CRNCY", "String"),
    ("PX_LAST", "Float64"),
    ("PX_BID", "Float64"),
    ("PX_ASK", "Float64"),
    ("PX_OPEN", "Float64"),
    ("PX_HIGH", "Float64"),
    ("PX_LOW", "Float64"),
    ("PX_CLOSE_1D", "Float64"),
    ("CHG_NET_1D", "Float64"),
    ("CHG_PCT_1D", "Float64"),
    ("CUR_MKT_CAP", "Float64"),
    ("PX_VOLUME", "Int64"),
)

_ERROR_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("source", "String", "1"),
    ("code", "Int32", "1"),
    ("category", "String", "1"),
    ("message", "String", "1"),
    ("subcategory", "String", "1"),
)

_FIELD_EXCEPTION_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("fieldId", "String", "1"),
    ("errorInfo", "ErrorInfo", "1"),
)

_SCALAR_MARKET_FIELDS: tuple[tuple[str, str, str], ...] = tuple(
    (field_name, field_type, "1") for field_name, field_type in MARKET_DATA_FIELDS
)

_HISTORICAL_MARKET_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("date", "Date", "1"),
    *_SCALAR_MARKET_FIELDS,
)

_REF_SECURITY_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("security", "String", "1"),
    ("sequenceNumber", "Int32", "1"),
    ("fieldData", "FieldData", "1"),
    ("securityError", "ErrorInfo", "1"),
    ("fieldExceptions", "FieldException", "unbounded"),
)

_HIST_SECURITY_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("security", "String", "1"),
    ("sequenceNumber", "Int32", "1"),
    ("fieldData", "HistoricalFieldData", "unbounded"),
    ("securityError", "ErrorInfo", "1"),
    ("fieldExceptions", "FieldException", "unbounded"),
)

_REF_REQUEST_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("securities", "String", "unbounded"),
    ("fields", "String", "unbounded"),
)

_HIST_REQUEST_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("securities", "String", "unbounded"),
    ("fields", "String", "unbounded"),
    ("startDate", "String", "1"),
    ("endDate", "String", "1"),
    ("periodicitySelection", "String", "1"),
    ("maxDataPoints", "Int32", "1"),
)

_REF_RESPONSE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("responseError", "ErrorInfo", "1"),
    ("securityData", "ReferenceSecurityData", "unbounded"),
)

_HIST_RESPONSE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("responseError", "ErrorInfo", "1"),
    ("securityData", "HistoricalSecurityData", "1"),
)

_REQUEST_CHOICES: tuple[tuple[str, str], ...] = (
    ("ReferenceDataRequest", "ReferenceDataRequest"),
    ("HistoricalDataRequest", "HistoricalDataRequest"),
)

_RESPONSE_CHOICES: tuple[tuple[str, str], ...] = (
    ("ReferenceDataResponse", "ReferenceDataResponse"),
    ("HistoricalDataResponse", "HistoricalDataResponse"),
)


def _sequence_type(name: str, fields: tuple[tuple[str, str, str], ...]) -> str:
    lines = [f'    <sequenceType name="{name}">']
    for field_name, field_type, max_occurs in fields:
        element = (
            f'      <element name="{field_name}" type="{field_type}" minOccurs="0" maxOccurs="{max_occurs}"/>'
        )
        lines.append(element)
    lines.append("    </sequenceType>")
    return "\n".join(lines)


def _choice_type(name: str, options: tuple[tuple[str, str], ...]) -> str:
    lines = [f'    <choiceType name="{name}">']
    for option_name, option_type in options:
        lines.append(f'      <element name="{option_name}" type="{option_type}"/>')
    lines.append("    </choiceType>")
    return "\n".join(lines)


def _operation(name: str, request_selection: str, response_selection: str, service_id: int = 2) -> str:
    lines = [
        f'    <operation name="{name}" serviceId="{service_id}">',
        "      <request>Request</request>",
        f"      <requestSelection>{request_selection}</requestSelection>",
        "      <response>Response</response>",
        f"      <responseSelection>{response_selection}</responseSelection>",
        "    </operation>",
    ]
    return "\n".join(lines)


def _build_refdata_xml() -> str:
    operations = [
        _operation("ReferenceDataRequest", "ReferenceDataRequest", "ReferenceDataResponse"),
        _operation("HistoricalDataRequest", "HistoricalDataRequest", "HistoricalDataResponse"),
    ]
    schema_types = [
        _sequence_type("ErrorInfo", _ERROR_FIELDS),
        _sequence_type("FieldException", _FIELD_EXCEPTION_FIELDS),
        _sequence_type("FieldData", _SCALAR_MARKET_FIELDS),
        _sequence_type("HistoricalFieldData", _HISTORICAL_MARKET_FIELDS),
        _sequence_type("ReferenceSecurityData", _REF_SECURITY_FIELDS),
        _sequence_type("HistoricalSecurityData", _HIST_SECURITY_FIELDS),
        _sequence_type("ReferenceDataRequest", _REF_REQUEST_FIELDS),
        _sequence_type("HistoricalDataRequest", _HIST_REQUEST_FIELDS),
        _sequence_type("ReferenceDataResponse", _REF_RESPONSE_FIELDS),
        _sequence_type("HistoricalDataResponse", _HIST_RESPONSE_FIELDS),
        _choice_type("Request", _REQUEST_CHOICES),
        _choice_type("Response", _RESPONSE_CHOICES),
    ]
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<ServiceDefinition name="blp.refdata" version="1.0.0.0">',
        f'  <service name="{REFDATA_SERVICE}" version="1.0.0.0">',
        *operations,
        "  </service>",
        "  <schema>",
        *schema_types,
        "  </schema>",
        "</ServiceDefinition>",
    ]
    return "\n".join(lines)


def _build_mktdata_xml() -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<ServiceDefinition name="blp.mktdata" version="1.0.0.0">',
        f'  <service name="{MKTDATA_SERVICE}" version="1.0.0.0">',
        '    <event name="MarketDataEvents" eventType="MarketDataUpdate">',
        "      <eventId>0</eventId>",
        "    </event>",
        "  </service>",
        "  <schema>",
        _sequence_type(
            "MarketDataUpdate",
            (
                *_SCALAR_MARKET_FIELDS,
                ("LAST_PRICE", "Float64", "1"),
                ("BID", "Float64", "1"),
                ("ASK", "Float64", "1"),
                ("VOLUME", "Int64", "1"),
            ),
        ),
        "  </schema>",
        "</ServiceDefinition>",
    ]
    return "\n".join(lines)


_SERVICE_XML: dict[str, str] = {
    REFDATA_SERVICE: _build_refdata_xml(),
    MKTDATA_SERVICE: _build_mktdata_xml(),
}

# TestUtil retains each service until its exit hook. A second strong reference
# here would release native handles after the Bloomberg library unloads.
_SERVICE_CACHE: WeakValueDictionary[str, Any] = WeakValueDictionary()
_SERVICE_LOCK = Lock()


def service_xml(name: str) -> str:
    """Return the TestUtil ServiceDefinition XML for a supported Bloomberg service."""
    xml = _SERVICE_XML.get(name)
    if xml is None:
        raise ValueError(f"Unsupported Bloomberg service: {name!r}")
    return xml


def service(name: str) -> Any:
    """Return a cached native ``blpapi.Service`` deserialized via ``blpapi.test``."""
    xml = service_xml(name)
    from blpapi.test import deserializeService

    with _SERVICE_LOCK:
        cached = _SERVICE_CACHE.get(name)
        if cached is None:
            cached = _SERVICE_CACHE[name] = deserializeService(xml)
        return cached
