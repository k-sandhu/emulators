"""BLPAPI v3 ReferenceDataResponse adapter backed by the Bloomberg emulator HTTP API.

Translates Bloomberg reference-data and single-security quote requests into authenticated
HTTP calls against ``/v1/securities/{ticker}`` and returns plain ``dict[str, Any]``
payloads shaped for mapping into the official BLPAPI ``TestUtil`` schema.
"""

from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import quote as url_quote

import httpx

DEFAULT_BASE_URL = "https://bloomberg.emulators.local"

_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,15}$")

_FIELDS: dict[str, tuple[str, str]] = {
    "NAME": ("name", "str"),
    "SECURITY_NAME": ("name", "str"),
    "TICKER": ("ticker", "str"),
    "CRNCY": ("currency", "str"),
    "PX_LAST": ("last_price", "float"),
    "PX_BID": ("bid_price", "float"),
    "PX_ASK": ("ask_price", "float"),
    "PX_OPEN": ("open_price", "float"),
    "PX_HIGH": ("high_price", "float"),
    "PX_LOW": ("low_price", "float"),
    "PX_CLOSE_1D": ("prev_close", "float"),
    "CHG_NET_1D": ("change", "float"),
    "CHG_PCT_1D": ("change_pct", "float"),
    "CUR_MKT_CAP": ("market_cap", "float"),
    "PX_VOLUME": ("volume", "int"),
}

STRING_FIELDS: frozenset[str] = frozenset(k for k, (_, t) in _FIELDS.items() if t == "str")
FLOAT_FIELDS: frozenset[str] = frozenset(k for k, (_, t) in _FIELDS.items() if t == "float")
INT_FIELDS: frozenset[str] = frozenset(k for k, (_, t) in _FIELDS.items() if t == "int")
SUPPORTED_FIELDS: frozenset[str] = frozenset(_FIELDS)

__all__ = [
    "DEFAULT_BASE_URL",
    "FLOAT_FIELDS",
    "INT_FIELDS",
    "STRING_FIELDS",
    "SUPPORTED_FIELDS",
    "quote",
    "reference",
]


def _blp_error(code: int, category: str, subcategory: str, message: str) -> dict[str, Any]:
    return {
        "source": "blp",
        "code": int(code),
        "category": category,
        "message": message,
        "subcategory": subcategory,
    }


def _parse_security(raw: str) -> str | None:
    """Accept only ``<TICKER>`` or ``<TICKER> US Equity`` (case-insensitive)."""
    parts = raw.strip().split()
    if not parts:
        return None
    symbol = parts[0].upper()
    if not _TICKER_RE.match(symbol):
        return None
    rest = [part.upper() for part in parts[1:]]
    if rest in ([], ["US", "EQUITY"]):
        return symbol
    return None


def _security_url(client: httpx.AsyncClient, ticker: str) -> str:
    encoded = url_quote(ticker, safe="")
    raw_base = getattr(client, "base_url", None)
    base = str(raw_base).rstrip("/") if raw_base is not None else ""
    if base:
        return f"{base}/v1/securities/{encoded}"
    return f"{DEFAULT_BASE_URL}/v1/securities/{encoded}"


def _extract_http_error(response: httpx.Response, fallback: str) -> tuple[str | None, str]:
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return None, text[:300] if text else fallback
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            code = err.get("code") if isinstance(err.get("code"), str) else None
            msg = err.get("message")
            if isinstance(msg, str) and msg.strip():
                return code, msg.strip()
            return code, fallback
        for key in ("message", "detail"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return None, val.strip()
    return None, fallback


def _http_response_error(response: httpx.Response) -> dict[str, Any]:
    status = response.status_code
    if status == 401:
        _, message = _extract_http_error(response, "Authentication required or access token invalid.")
        return _blp_error(401, "NO_AUTH", "UNAUTHORIZED", message)
    if status == 403:
        api_code, message = _extract_http_error(response, "Access to Bloomberg market data is forbidden.")
        subcat = "INSUFFICIENT_SCOPE" if api_code == "INSUFFICIENT_SCOPE" else "FORBIDDEN"
        return _blp_error(403, "NO_AUTH", subcat, message)
    if status == 429:
        _, message = _extract_http_error(response, "Rate limit exceeded.")
        return _blp_error(429, "LIMIT", "RATE_LIMIT", message)
    if status >= 500:
        _, message = _extract_http_error(response, f"Bloomberg service error (HTTP {status}).")
        subcat = "SERVICE_UNAVAILABLE" if status == 503 else "SERVER_ERROR"
        return _blp_error(status, "SERVER", subcat, message)
    _, message = _extract_http_error(response, f"Unexpected HTTP {status} response from Bloomberg API.")
    return _blp_error(status, "SERVER", "HTTP_ERROR", message)


def _coerce_field(raw_value: Any, kind: str) -> Any | None:
    if raw_value is None:
        return None
    if kind == "str":
        return raw_value if isinstance(raw_value, str) else str(raw_value)
    if isinstance(raw_value, bool):
        return None
    if kind == "float":
        try:
            num = float(raw_value)
        except (TypeError, ValueError):
            return None
        return num if math.isfinite(num) else None
    if kind == "int":
        if isinstance(raw_value, int):
            return raw_value
        try:
            num = float(raw_value)
        except (TypeError, ValueError):
            return None
        return int(num) if math.isfinite(num) and num.is_integer() else None
    return None


def _extract_fields(
    payload: dict[str, Any],
    fields: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    field_data: dict[str, Any] = {}
    field_exceptions: list[dict[str, Any]] = []
    seen_bad: set[str] = set()

    for raw_field in fields:
        canonical = raw_field.strip().upper()
        spec = _FIELDS.get(canonical)
        if spec is None:
            if raw_field not in seen_bad:
                seen_bad.add(raw_field)
                field_exceptions.append(
                    {
                        "fieldId": raw_field,
                        "errorInfo": _blp_error(
                            9,
                            "BAD_FLD",
                            "INVALID_FIELD",
                            f"Field '{raw_field}' is not supported.",
                        ),
                    }
                )
            continue

        source_key, kind = spec
        coerced = _coerce_field(payload.get(source_key), kind)
        if coerced is None:
            if canonical not in seen_bad:
                seen_bad.add(canonical)
                field_exceptions.append(
                    {
                        "fieldId": canonical,
                        "errorInfo": _blp_error(
                            9,
                            "BAD_FLD",
                            "NOT_APPLICABLE",
                            f"Field '{canonical}' is not available for this security.",
                        ),
                    }
                )
            continue

        field_data[canonical] = coerced

    return field_data, field_exceptions


def _validate_request(request: Any) -> tuple[list[str], list[str]] | dict[str, Any]:
    if not isinstance(request, dict):
        return _blp_error(400, "BAD_ARGS", "INVALID_REQUEST", "Request must be a JSON object.")

    raw_securities = request.get("securities")
    if not isinstance(raw_securities, (list, tuple)) or not raw_securities:
        return _blp_error(
            400,
            "BAD_ARGS",
            "INVALID_REQUEST",
            "Request must include a non-empty 'securities' list.",
        )
    if not all(isinstance(sec, str) for sec in raw_securities):
        return _blp_error(
            400,
            "BAD_ARGS",
            "INVALID_REQUEST",
            "Every entry in 'securities' must be a string.",
        )

    raw_fields = request.get("fields")
    if not isinstance(raw_fields, (list, tuple)) or not raw_fields:
        return _blp_error(
            400,
            "BAD_ARGS",
            "INVALID_REQUEST",
            "Request must include a non-empty 'fields' list.",
        )
    if not all(isinstance(field, str) for field in raw_fields):
        return _blp_error(
            400,
            "BAD_ARGS",
            "INVALID_REQUEST",
            "Every entry in 'fields' must be a string.",
        )

    return list(raw_securities), list(raw_fields)


async def reference(client: httpx.AsyncClient, request: dict[str, Any]) -> dict[str, Any]:
    """Execute a BLPAPI-shaped ReferenceDataRequest over the Bloomberg HTTP API."""
    validated = _validate_request(request)
    if isinstance(validated, dict):
        return {"responseError": validated}

    securities, fields = validated
    security_data: list[dict[str, Any]] = []

    for seq_num, raw_security in enumerate(securities):
        ticker = _parse_security(raw_security)
        if ticker is None:
            msg = f"Invalid security specification '{raw_security}'. Use '<TICKER>' or '<TICKER> US Equity'."
            security_data.append(
                {
                    "security": raw_security,
                    "sequenceNumber": seq_num,
                    "fieldData": {},
                    "fieldExceptions": [],
                    "securityError": _blp_error(15, "BAD_SEC", "INVALID_SECURITY", msg),
                }
            )
            continue

        url = _security_url(client, ticker)
        try:
            response = await client.get(url, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            err = _blp_error(503, "SERVER", "TRANSPORT_ERROR", f"Bloomberg HTTP transport failure: {exc}")
            return {"responseError": err}

        if response.status_code == 404:
            _, message = _extract_http_error(response, f"Unknown/Invalid security '{raw_security}'.")
            security_data.append(
                {
                    "security": raw_security,
                    "sequenceNumber": seq_num,
                    "fieldData": {},
                    "fieldExceptions": [],
                    "securityError": _blp_error(15, "BAD_SEC", "INVALID_SECURITY", message),
                }
            )
            continue

        if response.status_code == 400:
            api_code, message = _extract_http_error(
                response,
                f"Invalid security specification '{raw_security}'.",
            )
            if api_code == "INVALID_TICKER":
                security_data.append(
                    {
                        "security": raw_security,
                        "sequenceNumber": seq_num,
                        "fieldData": {},
                        "fieldExceptions": [],
                        "securityError": _blp_error(15, "BAD_SEC", "INVALID_SECURITY", message),
                    }
                )
                continue
            return {"responseError": _blp_error(400, "BAD_ARGS", "INVALID_REQUEST", message)}

        if response.status_code != 200:
            return {"responseError": _http_response_error(response)}

        try:
            payload = response.json()
        except ValueError:
            err = _blp_error(502, "SERVER", "INVALID_RESPONSE", "Bloomberg API returned non-JSON payload.")
            return {"responseError": err}

        if not isinstance(payload, dict) or not isinstance(payload.get("ticker"), str):
            err = _blp_error(
                502,
                "SERVER",
                "INVALID_RESPONSE",
                "Bloomberg API returned an unexpected security payload.",
            )
            return {"responseError": err}

        field_data, field_exceptions = _extract_fields(payload, fields)
        security_data.append(
            {
                "security": raw_security,
                "sequenceNumber": seq_num,
                "fieldData": field_data,
                "fieldExceptions": field_exceptions,
            }
        )

    return {"securityData": security_data}


async def quote(client: httpx.AsyncClient, security: str, fields: list[str]) -> dict[str, Any]:
    """Return ``fieldData`` for a single security or raise ``ValueError`` on any error."""
    if not isinstance(security, str):
        raise ValueError("Security must be a string.")
    if not isinstance(fields, (list, tuple)) or not fields or not all(isinstance(f, str) for f in fields):
        raise ValueError("Fields must be a non-empty list of strings.")

    response = await reference(client, {"securities": [security], "fields": list(fields)})
    response_error = response.get("responseError")
    if isinstance(response_error, dict):
        msg = f"{response_error['category']} ({response_error['code']}): {response_error['message']}"
        raise ValueError(msg)

    items = response.get("securityData")
    if not isinstance(items, list) or not items:
        raise ValueError("Bloomberg reference response contained no securityData.")

    entry = items[0]
    security_error = entry.get("securityError")
    if isinstance(security_error, dict):
        msg = f"{security_error['category']} ({security_error['code']}): {security_error['message']}"
        raise ValueError(msg)

    field_exceptions = entry.get("fieldExceptions") or []
    if field_exceptions:
        details = "; ".join(f"{exc['fieldId']}: {exc['errorInfo']['message']}" for exc in field_exceptions)
        raise ValueError(f"Field error(s) for '{security}': {details}")

    return dict(entry["fieldData"])
