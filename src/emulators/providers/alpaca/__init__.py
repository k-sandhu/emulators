"""Alpaca paper trading and historical stock data."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from fastapi import FastAPI, Request, Response

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.provider import Provider, ProviderContext

from . import book
from .book import CENT, OPEN, Record, error, number, public
from .data import build_data, instant, size
from .oauth import build_oauth
from .options import build_options


def authenticate(ctx: ProviderContext, request: Request) -> Record:
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "")).split(":")[0].lower()
    data_route = request.url.path.startswith(("/v2/stocks/", "/v1beta1/options/"))
    expected = "data.alpaca.markets" if data_route else "paper-api.alpaca.markets"
    if host in ctx.provider.hosts and host != expected:
        raise error(404, "endpoint not found")
    if token := bearer_token(request):
        grant = ctx.tokens.resolve(token)
        if not grant:
            raise error(401, "unauthorized.")
        owner = grant.user_id or (ctx.world.active_employees[0].id if grant.app_only else None)
        if owner and "@" in owner:
            person = ctx.world.person_by_email(owner)
            owner = person.id if person else None
        if (
            request.method != "GET"
            and (grant.scopes or grant.extra.get("oauth"))
            and "trading" not in grant.scopes
        ):
            raise error(403, "forbidden.")
    else:
        owner = request.headers.get("APCA-API-KEY-ID", "").removeprefix("PK-TEST-")
        if (
            not owner
            or request.headers.get("APCA-API-KEY-ID") != "PK-TEST-" + owner
            or request.headers.get("APCA-API-SECRET-KEY") != "paper-secret-" + owner
        ):
            raise error(401, "unauthorized.")
    account = ctx.store.collection("accounts").first(owner=owner)
    if not account:
        raise error(401, "unauthorized.")
    if (
        getattr(request.state, "usage_plan", None) == "basic"
        and request.query_params.get("feed") == "sip"
        and "/v2/stocks/" in request.url.path
    ):
        end = request.query_params.get("end")
        if (
            request.url.path.endswith("/latest")
            or not end
            or instant(end) > ctx.clock.now() - timedelta(minutes=15)
        ):
            raise error(403, "subscription does not permit querying recent SIP data")
    return account


def cancel(ctx: ProviderContext, order: Record) -> None:
    if order["status"] not in OPEN:
        raise error(422, "order is not cancelable")
    now = isoformat_z(ctx.clock.now(), timespec="microseconds")
    order.update(status="canceled", canceled_at=now, updated_at=now)


async def payload(request: Request) -> Record:
    try:
        data = await request.json()
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise error(400, "request body format is invalid")


class Alpaca(Provider):
    name = "alpaca"
    title = "Alpaca Paper Trading and Market Data"
    hosts = ("paper-api.alpaca.markets", "data.alpaca.markets", "app.alpaca.markets", "api.alpaca.markets")
    default_port = 44141
    description = "Simulated US equities, cash accounts and synthetic quotes."
    credentials = {"APCA-API-KEY-ID": "PK-TEST-p001", "APCA-API-SECRET-KEY": "paper-secret-p001"}

    def seed(self, ctx: ProviderContext) -> None:
        book.seed(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"code": status * 100000 + 10000, "message": message}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        def account(request: Request) -> Record:
            return authenticate(ctx, request)

        build_data(app, ctx, account)
        build_options(app, ctx, account)
        build_oauth(app, ctx)

        @app.get("/v2/account")
        async def get_account(request: Request) -> Record:
            return book.balance(ctx, account(request))

        @app.get("/v2/account/configurations")
        async def get_configurations(request: Request) -> Record:
            account(request)
            # The paper book supports only long positions in cash accounts.
            return {
                "dtbp_check": "entry",
                "trade_confirm_email": "all",
                "suspend_trade": False,
                "no_shorting": True,
                "fractional_trading": True,
                "max_margin_multiplier": "1",
                "pdt_check": "entry",
            }

        @app.get("/v2/account/portfolio/history")
        async def portfolio(request: Request) -> Record:
            return book.portfolio(ctx, account(request), request.query_params)

        @app.get("/v2/account/activities")
        @app.get("/v2/account/activities/{activity}")
        async def activities(request: Request, activity: str = "FILL") -> list[Record]:
            owner = account(request)
            if activity != "FILL" or "FILL" not in request.query_params.get("activity_types", "FILL").split(
                ","
            ):
                return []
            result = ctx.store.collection("fills").where(_account=owner["id"])
            if request.query_params.get("direction") != "asc":
                result.reverse()
            if cursor := request.query_params.get("page_token"):
                ids = [row["id"] for row in result]
                if cursor not in ids:
                    raise error(400, "invalid page_token")
                result = result[ids.index(cursor) + 1 :]
            try:
                count = int(request.query_params.get("page_size", "100"))
                if count < 1 or count > 100:
                    raise ValueError
            except ValueError as exc:
                raise error(400, "invalid page_size") from exc
            return [public(row) for row in result[:count]]

        @app.get("/v2/assets")
        async def assets(request: Request) -> list[Record]:
            account(request)
            q = request.query_params
            return [
                a
                for a in ctx.store.collection("assets")
                if all(
                    q.get(key, a[field]) == a[field]
                    for key, field in (
                        ("asset_class", "class"),
                        ("status", "status"),
                        ("exchange", "exchange"),
                    )
                )
            ]

        @app.get("/v2/assets/{symbol}")
        async def asset(request: Request, symbol: str) -> Record:
            account(request)
            return book.asset(ctx, symbol)

        @app.get("/v2/positions")
        async def positions(request: Request) -> list[Record]:
            owner = account(request)
            return [
                book.position(ctx, owner, p) for p in ctx.store.collection("lots").where(account=owner["id"])
            ]

        @app.get("/v2/positions/{symbol}")
        async def position(request: Request, symbol: str) -> Record:
            owner = account(request)
            item = book.lot(ctx, owner, book.asset(ctx, symbol)["symbol"])
            if item["qty"] == "0":
                raise error(404, "position does not exist")
            return book.position(ctx, owner, item)

        @app.delete("/v2/positions/{symbol}")
        async def close(request: Request, symbol: str) -> Record:
            owner = account(request)
            sym = book.asset(ctx, symbol)["symbol"]
            qty = Decimal(book.lot(ctx, owner, sym)["qty"])
            if not qty:
                raise error(404, "position does not exist")
            q = request.query_params
            if "percentage" in q:
                pct = number(q["percentage"], "percentage")
                if "qty" in q or pct > 100:
                    raise error(422, "invalid percentage")
                qty = (qty * pct / 100).quantize(book.SHARE)
            return book.submit(
                ctx,
                owner,
                {
                    "symbol": sym,
                    "side": "sell",
                    "qty": q.get("qty", str(qty)),
                    "type": "market",
                    "time_in_force": "day",
                },
            )

        @app.get("/v2/orders")
        async def orders(request: Request) -> list[Record]:
            rows = book.orders(ctx, account(request))
            q = request.query_params
            state = q.get("status", "open")
            if state not in ("open", "closed", "all") or q.get("direction", "desc") not in ("asc", "desc"):
                raise error(422, "invalid status or direction")
            if state != "all":
                rows = [o for o in rows if (o["status"] in OPEN) == (state == "open")]
            if q.get("symbols"):
                rows = [o for o in rows if o["symbol"] in q["symbols"].upper().split(",")]
            if q.get("side"):
                rows = [o for o in rows if o["side"] == q["side"]]
            if q.get("after"):
                after = instant(q["after"])
                rows = [o for o in rows if instant(o["submitted_at"]) > after]
            if q.get("until"):
                until = instant(q["until"])
                rows = [o for o in rows if instant(o["submitted_at"]) < until]
            if q.get("direction", "desc") == "desc":
                rows.reverse()
            return [public(o) for o in rows[: size(request, 50, 500)]]

        @app.post("/v2/orders")
        async def place(request: Request) -> Record:
            owner = account(request)
            return book.submit(ctx, owner, await payload(request))

        @app.get("/v2/orders:by_client_order_id")
        async def find(request: Request) -> Record:
            owner = account(request)
            order = ctx.store.collection("orders").first(
                _account=owner["id"], client_order_id=request.query_params.get("client_order_id")
            )
            if not order:
                raise error(404, "order not found")
            return public(order)

        @app.get("/v2/orders/{identifier}")
        async def read(request: Request, identifier: str) -> Record:
            return public(book.lookup(ctx, account(request), identifier))

        @app.patch("/v2/orders/{identifier}")
        async def replace(request: Request, identifier: str) -> Record:
            owner = account(request)
            body = await payload(request)
            return book.submit(ctx, owner, body, book.lookup(ctx, owner, identifier))

        @app.delete("/v2/orders/{identifier}")
        async def remove(request: Request, identifier: str) -> Response:
            cancel(ctx, book.lookup(ctx, account(request), identifier))
            return Response(status_code=204)

        @app.delete("/v2/orders", status_code=207)
        async def remove_all(request: Request) -> list[Record]:
            result = []
            for order in book.orders(ctx, account(request)):
                if order["status"] in OPEN:
                    cancel(ctx, order)
                    result.append({"id": order["id"], "status": 200})
            return result


PROVIDER = Alpaca()


@PROVIDER.action("fill_order")
def fill_order(ctx: ProviderContext, payload: dict[str, Any]) -> Record:
    """Fill some or all of an open order at its limit price or better."""
    order = ctx.store.collection("orders").get(payload.get("order_id"))
    if not order:
        raise error(404, "order not found")
    qty = number(payload.get("qty", book.remaining(order)), "qty")
    price = number(payload.get("price", order["limit_price"]), "price", CENT)
    return book.fill(ctx, order, qty, price)


@PROVIDER.action("set_quote")
def set_quote(ctx: ProviderContext, payload: dict[str, Any]) -> Record:
    """Update a shared quote and execute marketable limits on all paper accounts."""
    symbol = str(payload.get("symbol", "")).upper()
    row = book.quote(ctx, symbol)
    bid = number(payload.get("bid"), "bid", CENT)
    ask = number(payload.get("ask"), "ask", CENT)
    if ask < bid:
        raise error(422, "ask is below bid")
    row.update(
        bid=book.fmt(bid),
        ask=book.fmt(ask),
        mark=book.fmt((ask + bid) / 2),
        time=isoformat_z(ctx.clock.now()),
    )
    filled = []
    for order in ctx.store.collection("orders").where(symbol=symbol):
        if order["status"] in OPEN and book.match(ctx, order)["status"] == "filled":
            filled.append(order["id"])
    for lot in ctx.store.collection("lots").where(symbol=symbol):
        book.record_equity(ctx, ctx.store.collection("accounts").get(lot["account"]))
    return {"symbol": symbol, "filled_order_ids": filled}
