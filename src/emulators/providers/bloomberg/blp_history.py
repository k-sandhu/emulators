"""BLPAPI v3 HistoricalDataRequest adapter backed by Bloomberg emulator HTTP endpoints."""

from __future__ import annotations

import math
import re
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx

MAX_HISTORY_DAYS = 252
VALID_PERIODICITIES: frozenset[str] = frozenset({"DAILY", "WEEKLY", "MONTHLY"})

_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,15}$")
_DATE_YYYYMMDD_RE = re.compile(r"^\d{8}$")

# Fields served from Bloomberg /v1/securities/{ticker}/chart daily OHLCV bars.
_FLOAT_FIELDS: frozenset[str] = frozenset(
    {
        "PX_LAST",
        "PX_OPEN",
        "PX_HIGH",
        "PX_LOW",
        "PX_CLOSE_1D",
        "CHG_NET_1D",
        "CHG_PCT_1D",
    }
)
_INT_FIELDS: frozenset[str] = frozenset({"PX_VOLUME"})
SUPPORTED_FIELDS: frozenset[str] = _FLOAT_FIELDS | _INT_FIELDS

# Known Bloomberg fields that are snapshot/reference-only and not present in historical bars.
_NON_HISTORICAL_FIELDS: frozenset[str] = frozenset(
    {
        "NAME",
        "SECURITY_NAME",
        "TICKER",
        "CRNCY",
        "PX_BID",
        "PX_ASK",
        "CUR_MKT_CAP",
    }
)


def _error_info(code: int, category: str, message: str, subcategory: str) -> dict[str, Any]:
    """Build a BLPAPI v3 errorInfo payload."""
    return {
        "source": "blp",
        "code": code,
        "category": category,
        "message": message,
        "subcategory": subcategory,
    }


def _response_error(code: int, category: str, message: str, subcategory: str) -> list[dict[str, Any]]:
    return [{"responseError": _error_info(code, category, message, subcategory)}]


def _security_error_response(
    security: str,
    sequence_number: int,
    error_info: dict[str, Any],
) -> dict[str, Any]:
    return {
        "securityData": {
            "security": security,
            "sequenceNumber": sequence_number,
            "fieldData": [],
            "fieldExceptions": [],
            "securityError": error_info,
        }
    }


def _parse_yyyymmdd(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not _DATE_YYYYMMDD_RE.match(text):
        return None
    try:
        return date(int(text[0:4]), int(text[4:6]), int(text[6:8]))
    except ValueError:
        return None


def _normalize_security(raw: Any) -> str | None:
    """Accept only ``<TICKER>`` or ``<TICKER> US Equity``; reject all other forms."""
    if not isinstance(raw, str):
        return None
    parts = [part.upper() for part in raw.strip().split() if part.strip()]
    if not parts:
        return None
    symbol = parts[0]
    if not _TICKER_RE.match(symbol):
        return None
    rest = parts[1:]
    if rest in ([], ["US", "EQUITY"]):
        return symbol
    return None


_ValidatedRequest = tuple[list[Any], list[str], list[dict[str, Any]], date, date, str, int | None]


def _validate_request(request: Any) -> _ValidatedRequest | list[dict[str, Any]]:
    if not isinstance(request, dict):
        return _response_error(15, "BAD_ARGS", "Request must be a JSON object.", "INVALID_REQUEST")

    securities = request.get("securities")
    if not isinstance(securities, list) or not securities:
        return _response_error(
            15,
            "BAD_ARGS",
            "Field 'securities' must be a non-empty list.",
            "INVALID_SECURITIES",
        )

    fields = request.get("fields")
    if not isinstance(fields, list) or not fields:
        return _response_error(15, "BAD_ARGS", "Field 'fields' must be a non-empty list.", "INVALID_FIELDS")

    supported_fields: list[str] = []
    field_exceptions: list[dict[str, Any]] = []
    seen_fields: set[str] = set()
    for raw_field in fields:
        if not isinstance(raw_field, str) or not raw_field.strip():
            return _response_error(
                15,
                "BAD_ARGS",
                "Each entry in 'fields' must be a non-empty string.",
                "INVALID_FIELDS",
            )
        field_clean = raw_field.strip()
        field_upper = field_clean.upper()
        if field_upper in seen_fields:
            continue
        seen_fields.add(field_upper)
        if field_upper in SUPPORTED_FIELDS:
            supported_fields.append(field_upper)
        elif field_upper in _NON_HISTORICAL_FIELDS:
            field_exceptions.append(
                {
                    "fieldId": field_clean,
                    "errorInfo": _error_info(
                        2,
                        "BAD_FLD",
                        f"Field '{field_upper}' is not applicable to historical data requests.",
                        "NOT_APPLICABLE_TO_HIST_DATA",
                    ),
                }
            )
        else:
            field_exceptions.append(
                {
                    "fieldId": field_clean,
                    "errorInfo": _error_info(
                        1,
                        "BAD_FLD",
                        f"Field '{field_clean}' is not supported.",
                        "INVALID_FIELD",
                    ),
                }
            )

    start_date = _parse_yyyymmdd(request.get("startDate"))
    if start_date is None:
        return _response_error(
            15,
            "BAD_ARGS",
            "Field 'startDate' must be a valid YYYYMMDD calendar date.",
            "INVALID_DATE",
        )

    end_date = _parse_yyyymmdd(request.get("endDate"))
    if end_date is None:
        return _response_error(
            15,
            "BAD_ARGS",
            "Field 'endDate' must be a valid YYYYMMDD calendar date.",
            "INVALID_DATE",
        )

    if start_date > end_date:
        return _response_error(
            15,
            "BAD_ARGS",
            "Field 'startDate' must not be later than 'endDate'.",
            "INVALID_DATE_RANGE",
        )

    raw_periodicity = request.get("periodicitySelection")
    if raw_periodicity is None:
        periodicity = "DAILY"
    elif isinstance(raw_periodicity, str) and raw_periodicity.strip().upper() in VALID_PERIODICITIES:
        periodicity = raw_periodicity.strip().upper()
    else:
        return _response_error(
            15,
            "BAD_ARGS",
            "Field 'periodicitySelection' must be DAILY, WEEKLY, or MONTHLY.",
            "INVALID_PERIODICITY",
        )

    raw_max_points = request.get("maxDataPoints")
    if raw_max_points is None:
        max_data_points: int | None = None
    elif isinstance(raw_max_points, bool) or not isinstance(raw_max_points, int) or raw_max_points < 1:
        return _response_error(
            15,
            "BAD_ARGS",
            "Field 'maxDataPoints' must be a positive integer.",
            "INVALID_MAX_DATA_POINTS",
        )
    else:
        max_data_points = raw_max_points

    return (
        securities,
        supported_fields,
        field_exceptions,
        start_date,
        end_date,
        periodicity,
        max_data_points,
    )


def _chart_url(client: httpx.AsyncClient, ticker: str) -> str:
    base = str(client.base_url).rstrip("/")
    path = f"/v1/securities/{quote(ticker, safe='')}/chart"
    return f"{base}{path}" if base else path


def _http_error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()
    return f"HTTP {response.status_code}"


def _map_http_error(response: httpx.Response, security: str) -> dict[str, Any]:
    status = response.status_code
    message = _http_error_message(response)
    if status == 401:
        return _error_info(401, "NO_AUTH", message, "UNAUTHENTICATED")
    if status == 403:
        return _error_info(403, "NO_AUTH", message, "PERMISSION_DENIED")
    if status == 404:
        return _error_info(15, "BAD_SEC", f"Security '{security}' not found: {message}", "INVALID_SECURITY")
    if status == 400:
        return _error_info(400, "BAD_ARGS", message, "HTTP_BAD_REQUEST")
    if status == 429:
        return _error_info(429, "LIMIT", message, "RATE_LIMITED")
    if 500 <= status <= 599:
        return _error_info(status, "INTERNAL_ERROR", message, "HTTP_ERROR")
    return _error_info(status, "INTERNAL_ERROR", message, "UNEXPECTED_STATUS")


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _parse_daily_bar(raw: Any) -> dict[str, Any] | None:
    """Validate and normalize a single OHLCV bar from the chart endpoint."""
    if not isinstance(raw, dict):
        return None
    raw_date = raw.get("date")
    if not isinstance(raw_date, str):
        return None
    try:
        bar_date = date.fromisoformat(raw_date)
    except ValueError:
        return None

    open_px = _as_finite_float(raw.get("open"))
    high_px = _as_finite_float(raw.get("high"))
    low_px = _as_finite_float(raw.get("low"))
    close_px = _as_finite_float(raw.get("close"))
    change = _as_finite_float(raw.get("change"))
    change_pct = _as_finite_float(raw.get("change_pct"))
    volume = _as_int(raw.get("volume"))
    if (
        open_px is None
        or high_px is None
        or low_px is None
        or close_px is None
        or change is None
        or change_pct is None
        or volume is None
    ):
        return None

    prev_close = round(close_px - change, 2)
    return {
        "_date": bar_date,
        "date": bar_date.isoformat(),
        "PX_OPEN": open_px,
        "PX_HIGH": high_px,
        "PX_LOW": low_px,
        "PX_LAST": close_px,
        "PX_CLOSE_1D": prev_close,
        "CHG_NET_1D": change,
        "CHG_PCT_1D": change_pct,
        "PX_VOLUME": volume,
    }


def _resample_bars(bars: list[dict[str, Any]], periodicity: str) -> list[dict[str, Any]]:
    if periodicity == "DAILY" or not bars:
        return bars

    def _bucket_key(bar_date: date) -> tuple[int, int]:
        if periodicity == "WEEKLY":
            iso = bar_date.isocalendar()
            return (iso.year, iso.week)
        return (bar_date.year, bar_date.month)

    groups: list[list[dict[str, Any]]] = []
    current_key: tuple[int, int] | None = None
    for bar in bars:
        key = _bucket_key(bar["_date"])
        if key != current_key:
            groups.append([bar])
            current_key = key
        else:
            groups[-1].append(bar)

    aggregated: list[dict[str, Any]] = []
    for group in groups:
        first = group[0]
        last = group[-1]
        aggregated.append(
            {
                "_date": last["_date"],
                "date": last["date"],
                "PX_OPEN": first["PX_OPEN"],
                "PX_HIGH": max(item["PX_HIGH"] for item in group),
                "PX_LOW": min(item["PX_LOW"] for item in group),
                "PX_LAST": last["PX_LAST"],
                "PX_CLOSE_1D": last["PX_CLOSE_1D"],
                "CHG_NET_1D": last["CHG_NET_1D"],
                "CHG_PCT_1D": last["CHG_PCT_1D"],
                "PX_VOLUME": sum(item["PX_VOLUME"] for item in group),
            }
        )
    return aggregated


def _project_bars(bars: list[dict[str, Any]], supported_fields: list[str]) -> list[dict[str, Any]]:
    if not supported_fields:
        return []
    projected: list[dict[str, Any]] = []
    for bar in bars:
        row: dict[str, Any] = {"date": bar["date"]}
        for field in supported_fields:
            row[field] = bar[field]
        projected.append(row)
    return projected


async def history(client: httpx.AsyncClient, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Execute a BLPAPI v3 HistoricalDataRequest against the Bloomberg emulator HTTP API."""
    validated = _validate_request(request)
    if isinstance(validated, list):
        return validated

    (
        securities,
        supported_fields,
        field_exceptions,
        start_date,
        end_date,
        periodicity,
        max_data_points,
    ) = validated

    responses: list[dict[str, Any]] = []
    for seq_num, raw_security in enumerate(securities):
        display_security = raw_security if isinstance(raw_security, str) else str(raw_security)
        ticker = _normalize_security(raw_security)
        if ticker is None:
            responses.append(
                _security_error_response(
                    display_security,
                    seq_num,
                    _error_info(
                        15,
                        "BAD_SEC",
                        (
                            f"Invalid security specification '{display_security}'. "
                            "Use '<TICKER>' or '<TICKER> US Equity'."
                        ),
                        "INVALID_SECURITY",
                    ),
                )
            )
            continue

        try:
            resp = await client.get(_chart_url(client, ticker), params={"days": MAX_HISTORY_DAYS})
        except httpx.HTTPError as exc:
            responses.append(
                _security_error_response(
                    display_security,
                    seq_num,
                    _error_info(
                        503,
                        "INTERNAL_ERROR",
                        f"HTTP request failed for '{display_security}': {exc}",
                        "TRANSPORT_ERROR",
                    ),
                )
            )
            continue

        if resp.status_code in (401, 403, 429):
            # These failures affect the entire request, including remaining tickers.
            return [{"responseError": _map_http_error(resp, display_security)}]
        if resp.status_code != 200:
            responses.append(
                _security_error_response(
                    display_security,
                    seq_num,
                    _map_http_error(resp, display_security),
                )
            )
            continue

        try:
            payload = resp.json()
        except ValueError:
            responses.append(
                _security_error_response(
                    display_security,
                    seq_num,
                    _error_info(
                        502,
                        "INTERNAL_ERROR",
                        f"Invalid JSON payload returned for '{display_security}'.",
                        "INVALID_RESPONSE",
                    ),
                )
            )
            continue

        if not isinstance(payload, dict) or not isinstance(payload.get("bars"), list):
            responses.append(
                _security_error_response(
                    display_security,
                    seq_num,
                    _error_info(
                        502,
                        "INTERNAL_ERROR",
                        f"Malformed chart payload returned for '{display_security}'.",
                        "INVALID_RESPONSE",
                    ),
                )
            )
            continue

        parsed_bars: list[dict[str, Any]] = []
        malformed = False
        for raw_bar in payload["bars"]:
            parsed = _parse_daily_bar(raw_bar)
            if parsed is None:
                malformed = True
                break
            parsed_bars.append(parsed)

        if malformed:
            responses.append(
                _security_error_response(
                    display_security,
                    seq_num,
                    _error_info(
                        502,
                        "INTERNAL_ERROR",
                        f"Malformed historical bar returned for '{display_security}'.",
                        "INVALID_RESPONSE",
                    ),
                )
            )
            continue

        filtered = sorted(
            (bar for bar in parsed_bars if start_date <= bar["_date"] <= end_date),
            key=lambda item: item["_date"],
        )
        resampled = _resample_bars(filtered, periodicity)
        if max_data_points is not None:
            resampled = resampled[-max_data_points:]

        responses.append(
            {
                "securityData": {
                    "security": display_security,
                    "sequenceNumber": seq_num,
                    "fieldData": _project_bars(resampled, supported_fields),
                    "fieldExceptions": [
                        {"fieldId": exc["fieldId"], "errorInfo": dict(exc["errorInfo"])}
                        for exc in field_exceptions
                    ],
                }
            }
        )

    return responses


__all__ = ["MAX_HISTORY_DAYS", "SUPPORTED_FIELDS", "history"]
