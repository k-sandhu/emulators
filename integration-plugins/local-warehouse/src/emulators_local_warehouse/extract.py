"""Read only local emulator endpoints and publish immutable JSON Lines captures."""

from __future__ import annotations

import ipaddress
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from emulators_local_warehouse.records import WarehouseError, decode, encode, validate

STRIPE_KEY = "sk_test_51HalcyonAdvisoryEmulator000000000000"
DEFAULT_REALM = "9341569385067351"


def local_base(value: str) -> str:
    parsed = urlsplit(value)
    try:
        allowed = parsed.hostname == "localhost" or bool(
            parsed.hostname and ipaddress.ip_address(parsed.hostname).is_loopback
        )
    except ValueError:
        allowed = False
    if (
        parsed.scheme != "http"
        or not allowed
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise WarehouseError("base URL must be an http loopback URL without credentials, query or fragment")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise WarehouseError("invalid loopback port") from exc
    return value.rstrip("/")


async def _json(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> Any:
    try:
        response = await client.request(method, url, follow_redirects=False, **kwargs)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        # Do not echo tokens or response bodies in diagnostics.
        raise WarehouseError(f"local emulator request failed ({type(exc).__name__})") from exc
    return decode(response.text)


async def extract(
    client: httpx.AsyncClient, base: str, realm: str = DEFAULT_REALM, *, page_size: int = 100
) -> list[dict[str, Any]]:
    base = local_base(base)
    if not realm.isascii() or not realm.isdigit() or not 1 <= page_size <= 100:
        raise WarehouseError("realm must be numeric and page size must be between 1 and 100")
    records: list[dict[str, Any]] = []
    stripe_headers = {"Authorization": "Bearer " + STRIPE_KEY}
    account = await _json(client, "GET", base + "/stripe/v1/account", headers=stripe_headers)
    if (
        not isinstance(account, dict)
        or not isinstance(account.get("id"), str)
        or not account["id"].startswith("acct_")
    ):
        raise WarehouseError("invalid Stripe account response")
    stripe_source = "stripe:" + account["id"]
    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(100000):
        params: dict[str, Any] = {"limit": page_size}
        if cursor:
            params["starting_after"] = cursor
        response = await _json(
            client,
            "GET",
            base + "/stripe/v1/payment_intents",
            params=params,
            headers=stripe_headers,
        )
        if (
            not isinstance(response, dict)
            or not isinstance(response.get("data"), list)
            or not isinstance(response.get("has_more"), bool)
        ):
            raise WarehouseError("invalid Stripe list response")
        page = response["data"]
        for item in page:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not item["id"]
                or item["id"] in seen
            ):
                raise WarehouseError("invalid or duplicate Stripe PaymentIntent id")
            seen.add(item["id"])
            records.append(
                validate(
                    {
                        "source": stripe_source,
                        "entity": "payment_intent",
                        "source_id": item["id"],
                        "payload": item,
                    }
                )
            )
        if not response["has_more"]:
            break
        if not page:
            raise WarehouseError("Stripe pagination has_more with empty page")
        cursor = page[-1]["id"]
    else:
        raise WarehouseError("Stripe pagination limit exceeded")

    token_response = await _json(
        client, "POST", base + "/quickbooks/_emulator/tokens", json={"app_only": True}
    )
    if (
        not isinstance(token_response, dict)
        or not isinstance(token_response.get("access_token"), str)
        or not token_response["access_token"]
    ):
        raise WarehouseError("invalid QuickBooks emulator token response")
    headers = {"Authorization": "Bearer " + token_response["access_token"], "Accept": "application/json"}
    seen = set()
    start = 1
    for _ in range(100000):
        response = await _json(
            client,
            "GET",
            f"{base}/quickbooks/v3/company/{realm}/query",
            params={"query": f"SELECT * FROM Invoice STARTPOSITION {start} MAXRESULTS {page_size}"},
            headers=headers,
        )
        if not isinstance(response, dict) or not isinstance(response.get("QueryResponse"), dict):
            raise WarehouseError("invalid QuickBooks query response")
        page = response["QueryResponse"].get("Invoice", [])
        if not isinstance(page, list) or len(page) > page_size:
            raise WarehouseError("invalid QuickBooks invoice page")
        for item in page:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("Id"), str)
                or not item["Id"]
                or item["Id"] in seen
            ):
                raise WarehouseError("invalid or duplicate QuickBooks Invoice id")
            seen.add(item["Id"])
            records.append(
                validate(
                    {
                        "source": f"quickbooks:{realm}",
                        "entity": "invoice",
                        "source_id": item["Id"],
                        "payload": item,
                    }
                )
            )
        if len(page) < page_size:
            break
        start += len(page)
    else:
        raise WarehouseError("QuickBooks pagination limit exceeded")
    return records


def capture(records: list[dict[str, Any]], lake: Path) -> Path:
    """Publish a unique immutable file only after every line is written."""
    content = "".join(encode(validate(record)) + "\n" for record in records)
    lake.mkdir(parents=True, exist_ok=True)
    target = lake / f"capture-{uuid.uuid4().hex}.ndjson"
    fd, temporary = tempfile.mkstemp(prefix=".capture-", suffix=".tmp", dir=lake)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target)
    finally:
        os.unlink(temporary)
    return target
