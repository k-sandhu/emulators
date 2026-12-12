"""Shopify Admin REST Customers & Search endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .auth import authenticate
from .common import (
    API_PREFIX,
    fail,
    filter_by_time,
    fmt_money,
    next_int_id,
    paginate_cursor,
    parse_csv_ints,
    project_fields,
    public,
    unwrap_resource,
)
from .webhooks import emit_event


def _normalize_addresses(
    ctx: ProviderContext,
    customer_id: int,
    raw_addresses: Any,
    *,
    first_name: str,
    last_name: str,
    phone: str | None,
) -> list[Record]:
    if not isinstance(raw_addresses, list):
        return []
    out: list[Record] = []
    for idx, addr in enumerate(raw_addresses):
        if not isinstance(addr, dict):
            continue
        aid = int(addr["id"]) if addr.get("id") is not None else next_int_id(ctx, "address", start=62001001)
        fn = str(addr.get("first_name", first_name))
        ln = str(addr.get("last_name", last_name))
        out.append(
            {
                "id": aid,
                "customer_id": customer_id,
                "first_name": fn,
                "last_name": ln,
                "name": str(addr.get("name") or f"{fn} {ln}".strip()),
                "company": addr.get("company"),
                "address1": str(addr.get("address1") or ""),
                "address2": str(addr.get("address2") or ""),
                "city": str(addr.get("city") or ""),
                "province": str(addr.get("province") or ""),
                "province_code": str(addr.get("province_code") or addr.get("province") or ""),
                "zip": str(addr.get("zip") or ""),
                "country": str(addr.get("country") or ""),
                "country_code": str(addr.get("country_code") or ""),
                "country_name": str(addr.get("country_name") or addr.get("country") or ""),
                "phone": addr.get("phone", phone),
                "default": bool(addr.get("default", idx == 0)),
            }
        )
    if out and not any(a["default"] for a in out):
        out[0]["default"] = True
    return out


def _matches_search(customer: Record, query: str) -> bool:
    """Evaluate Shopify-style customer search query (plain terms or ``field:value`` tokens)."""
    tokens = query.strip().split()
    if not tokens:
        return True
    default_addr = customer.get("default_address") or {}
    company = str(default_addr.get("company") or "")
    country = str(default_addr.get("country") or "")
    country_code = str(default_addr.get("country_code") or "")
    city = str(default_addr.get("city") or "")

    haystack = " ".join(
        str(v or "")
        for v in (
            customer.get("first_name"),
            customer.get("last_name"),
            customer.get("email"),
            customer.get("phone"),
            customer.get("tags"),
            customer.get("note"),
            company,
            city,
            country,
            country_code,
        )
    ).lower()

    for token in tokens:
        if ":" in token:
            field, _, value = token.partition(":")
            f = field.lower()
            v = value.strip('"').strip("'").lower()
            if f == "email":
                if v not in str(customer.get("email") or "").lower():
                    return False
            elif f == "first_name":
                if v not in str(customer.get("first_name") or "").lower():
                    return False
            elif f == "last_name":
                if v not in str(customer.get("last_name") or "").lower():
                    return False
            elif f == "phone":
                if v not in str(customer.get("phone") or "").lower():
                    return False
            elif f == "state":
                if str(customer.get("state") or "").lower() != v:
                    return False
            elif f in ("tag", "tags"):
                tags = [t.strip().lower() for t in str(customer.get("tags") or "").split(",") if t.strip()]
                if not any(v in t for t in tags):
                    return False
            elif f == "country":
                if v not in country.lower() and v != country_code.lower():
                    return False
            elif f == "company":
                if v not in company.lower():
                    return False
            else:
                if v not in haystack:
                    return False
        else:
            if token.lower() not in haystack:
                return False
    return True


def _filter_customers(request: Request, ctx: ProviderContext) -> list[Record]:
    qp = request.query_params
    rows = ctx.store.collection("customers").values()

    ids = parse_csv_ints(qp.get("ids"), "ids")
    if ids is not None:
        rows = [r for r in rows if int(r["id"]) in ids]

    since_id = qp.get("since_id")
    if since_id is not None:
        try:
            sid = int(since_id)
        except ValueError as exc:
            raise fail(400, "since_id must be an integer.") from exc
        rows = [r for r in rows if int(r["id"]) > sid]

    rows = filter_by_time(rows, "created_at", qp.get("created_at_min"), qp.get("created_at_max"))
    rows = filter_by_time(rows, "updated_at", qp.get("updated_at_min"), qp.get("updated_at_max"))
    rows.sort(key=lambda r: int(r["id"]))
    return rows


def build_customer_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register Shopify Admin REST customer endpoints."""

    @app.get(f"{API_PREFIX}/customers/count.json")
    async def count_customers(request: Request) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_customers")
        return {"count": len(_filter_customers(request, ctx))}

    @app.get(f"{API_PREFIX}/customers/search.json")
    async def search_customers(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_customers")
        query = request.query_params.get("query") or request.query_params.get("q") or ""
        rows = [r for r in ctx.store.collection("customers").values() if _matches_search(r, query)]
        rows.sort(key=lambda r: int(r["id"]))
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"customers": [project_fields(r, fields) for r in page]}

    @app.get(f"{API_PREFIX}/customers.json")
    async def list_customers(request: Request, response: Response) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_customers")
        rows = _filter_customers(request, ctx)
        page = paginate_cursor(request, response, rows)
        fields = request.query_params.get("fields")
        return {"customers": [project_fields(r, fields) for r in page]}

    @app.post(f"{API_PREFIX}/customers.json", status_code=201)
    async def create_customer(request: Request, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_customers")
        data = unwrap_resource(body, "customer")

        email = str(data.get("email") or "").strip().lower() or None
        first_name = str(data.get("first_name") or "").strip()
        last_name = str(data.get("last_name") or "").strip()
        phone = str(data.get("phone")).strip() if data.get("phone") else None

        if not email and not first_name and not last_name and not phone:
            raise fail(422, errors={"base": ["Customer must have a name, phone number or email address"]})

        coll = ctx.store.collection("customers")
        if email:
            for existing in coll.values():
                if (existing.get("email") or "").lower() == email:
                    raise fail(422, errors={"email": ["has already been taken"]})

        now = isoformat_z(ctx.clock.now())
        cid = next_int_id(ctx, "customer", start=63001001)
        addresses = _normalize_addresses(
            ctx,
            cid,
            data.get("addresses"),
            first_name=first_name,
            last_name=last_name,
            phone=phone,
        )
        default_addr = next((a for a in addresses if a.get("default")), addresses[0] if addresses else None)

        tags = data.get("tags", "")
        if isinstance(tags, list):
            tags = ", ".join(str(t) for t in tags)

        record: Record = {
            "id": cid,
            "email": email,
            "created_at": now,
            "updated_at": now,
            "first_name": first_name,
            "last_name": last_name,
            "orders_count": 0,
            "state": str(data.get("state") or "enabled"),
            "total_spent": fmt_money(0.0),
            "last_order_id": None,
            "note": data.get("note"),
            "verified_email": bool(data.get("verified_email", True)),
            "multipass_identifier": data.get("multipass_identifier"),
            "tax_exempt": bool(data.get("tax_exempt", False)),
            "tags": str(tags),
            "last_order_name": None,
            "currency": str(data.get("currency") or "USD"),
            "phone": phone,
            "addresses": addresses,
            "default_address": default_addr,
            "accepts_marketing": bool(data.get("accepts_marketing", False)),
            "admin_graphql_api_id": f"gid://shopify/Customer/{cid}",
        }
        coll.put(record)
        await emit_event(ctx, "customers/create", public(record))
        return {"customer": public(record)}

    @app.get(f"{API_PREFIX}/customers/{{customer_id}}.json")
    async def get_customer(request: Request, customer_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("read_customers")
        record = ctx.store.collection("customers").get(str(customer_id))
        if record is None:
            raise fail(404)
        return {"customer": project_fields(record, request.query_params.get("fields"))}

    @app.put(f"{API_PREFIX}/customers/{{customer_id}}.json")
    async def update_customer(request: Request, customer_id: int, body: Any = Body(...)) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_customers")
        coll = ctx.store.collection("customers")
        record = coll.get(str(customer_id))
        if record is None:
            raise fail(404)
        data = unwrap_resource(body, "customer")

        if "email" in data:
            new_email = str(data["email"] or "").strip().lower() or None
            if new_email:
                for other in coll.values():
                    if int(other["id"]) != customer_id and (other.get("email") or "").lower() == new_email:
                        raise fail(422, errors={"email": ["has already been taken"]})
            record["email"] = new_email

        for field in (
            "first_name",
            "last_name",
            "phone",
            "note",
            "state",
            "verified_email",
            "tax_exempt",
            "accepts_marketing",
            "currency",
        ):
            if field in data:
                record[field] = data[field]

        if "tags" in data:
            tags = data["tags"]
            record["tags"] = ", ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")

        if "addresses" in data and isinstance(data["addresses"], list):
            addresses = _normalize_addresses(
                ctx,
                customer_id,
                data["addresses"],
                first_name=str(record.get("first_name") or ""),
                last_name=str(record.get("last_name") or ""),
                phone=record.get("phone"),
            )
            record["addresses"] = addresses
            record["default_address"] = next(
                (a for a in addresses if a.get("default")), addresses[0] if addresses else None
            )

        record["updated_at"] = isoformat_z(ctx.clock.now())
        coll.put(record)
        await emit_event(ctx, "customers/update", public(record))
        return {"customer": public(record)}

    @app.delete(f"{API_PREFIX}/customers/{{customer_id}}.json")
    async def delete_customer(request: Request, customer_id: int) -> Record:
        auth = authenticate(request, ctx)
        auth.require_scope("write_customers")
        if ctx.store.collection("customers").delete(str(customer_id)) is None:
            raise fail(404)
        return {}
