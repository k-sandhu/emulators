"""Synthetic Canadian brokerage accounts, activity and market data."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request, Response

from emulators.core.auth import bearer_token
from emulators.core.clock import parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.provider import Provider, ProviderContext, url_for_host
from emulators.core.store import Record
from emulators.providers.questrade.options import reprice_underlying_options, seed_options

ERRORS = {
    1001: "Invalid endpoint.",
    1002: "Invalid or malformed argument.",
    1004: "Missing required argument.",
    1014: "Missing authorization header.",
    1016: "Request is out-of-allowed OAuth scopes.",
    1017: "Access token is invalid.",
    1018: "Account number not found.",
    1019: "Symbol not found.",
}
FX = Decimal("1.35")
CAD = "CAD"
USD = "USD"


def _fail(code: int) -> EmulatorError:
    status = {1014: 401, 1016: 403, 1017: 401, 1018: 404, 1019: 404}.get(code, 400)
    return EmulatorError(status, {"code": code, "message": ERRORS[code]})


def _stamp(when: datetime) -> str:
    return when.astimezone(ZoneInfo("America/Toronto")).isoformat(timespec="microseconds")


def _money(amount: Decimal) -> float:
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _owner(ctx: ProviderContext, req: Request, *scopes: str) -> str:
    wanted = scopes or ("read_acc",)
    grant = ctx.tokens.resolve(bearer_token(req))
    if not grant:
        raise _fail(1017 if "authorization" in req.headers else 1014)
    if grant.app_only or (grant.scopes and not grant.has_scope(*wanted)):
        raise _fail(1016)
    for p in ctx.world.active_employees:
        if grant.user_id in (p.id, p.email):
            return p.id
    raise _fail(1016)


def _account(ctx: ProviderContext, req: Request, number: str) -> Record:
    owner = _owner(ctx, req)
    row = ctx.store["accounts"].get(number)
    if not row or row["owner"] != owner:
        raise _fail(1018)
    return row


def _positions(ctx: ProviderContext, account: Record, opening: bool = False) -> list[Record]:
    rows = []
    for item in account["lots"]:
        quote = ctx.store["quotes"].get(item["symbolId"])
        price = Decimal(str(quote["openPrice" if opening else "lastTradePrice"]))
        qty = item["quantity"]
        cost = Decimal(str(item["entry"])) * qty
        rows.append(
            {
                "symbol": quote["symbol"],
                "symbolId": item["symbolId"],
                "openQuantity": qty,
                "closedQuantity": 0,
                "currentMarketValue": _money(price * qty),
                "currentPrice": float(price),
                "averageEntryPrice": item["entry"],
                "closedPnl": 0,
                "openPnl": _money(price * qty - cost),
                "totalCost": _money(cost),
                "isRealTime": True,
                "isUnderReorg": False,
            }
        )
    return rows


def _balance(ccy: str, cash: Decimal, value: Decimal) -> Record:
    return {
        "currency": ccy,
        "cash": _money(cash),
        "marketValue": _money(value),
        "totalEquity": _money(cash + value),
        "buyingPower": _money(cash),
        "maintenanceExcess": _money(cash),
        "isRealTime": True,
    }


def _balances(ctx: ProviderContext, account: Record) -> Record:
    result = {}
    for opening in (False, True):
        amounts = {CAD: Decimal(0), USD: Decimal(0)}
        for position in _positions(ctx, account, opening):
            currency = ctx.store["symbols"].get(position["symbolId"])["currency"]
            amounts[currency] += Decimal(str(position["currentMarketValue"]))
        cash = account["opening"] if opening else account["cash"]
        ca, us = (Decimal(str(cash[c])) for c in (CAD, USD))
        result["sodPerCurrencyBalances" if opening else "perCurrencyBalances"] = [
            _balance(CAD, ca, amounts[CAD]),
            _balance(USD, us, amounts[USD]),
        ]
        result["sodCombinedBalances" if opening else "combinedBalances"] = [
            _balance(CAD, ca + us * FX, amounts[CAD] + amounts[USD] * FX),
            _balance(USD, us + ca / FX, amounts[USD] + amounts[CAD] / FX),
        ]
    return result


def _activity(when: datetime, amount: float, currency: str) -> Record:
    stamp = _stamp(when)
    return {
        "tradeDate": stamp,
        "transactionDate": stamp,
        "settlementDate": stamp,
        "action": "DEP",
        "symbol": "",
        "symbolId": 0,
        "description": "Synthetic deposit",
        "currency": currency,
        "quantity": 0,
        "price": 0,
        "grossAmount": amount,
        "commission": 0,
        "netAmount": amount,
        "type": "Deposits",
    }


def _parse_symbol_id(raw: str) -> int:
    text = raw.strip()
    if len(text) > 20 or not text.isascii() or not text.isdigit():
        raise _fail(1002)
    value = int(text)
    if value <= 0:
        raise _fail(1002)
    return value


def _parse_option_quote_ids(payload: object) -> list[int]:
    if not isinstance(payload, dict):
        raise _fail(1002)
    raw_ids = payload.get("ids")
    if raw_ids is None:
        raise _fail(1004)
    if not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= 100:
        raise _fail(1002)
    seen: set[int] = set()
    option_ids: list[int] = []
    for item in raw_ids:
        if type(item) is not int or item <= 0 or item in seen:
            raise _fail(1002)
        seen.add(item)
        option_ids.append(item)
    return option_ids


def _select(ctx: ProviderContext, req: Request, sid: str | None, *, quotes: bool = False) -> Record:
    if quotes:
        _owner(ctx, req, "read_md")
    else:
        _owner(ctx, req, "read_md", "read_acc")
    ids, names = req.query_params.get("ids"), req.query_params.get("names")
    if sum(s is not None for s in (sid, ids, names)) != 1 or (names is not None and quotes):
        raise _fail(1002)
    raw = sid if sid is not None else (ids if ids is not None else names)
    assert raw is not None
    parts = [part.strip() for part in raw.split(",")]
    if not parts or any(not part for part in parts):
        raise _fail(1002)
    items: list[Record] = []
    seen: set[int] = set()
    for part in parts:
        if names is not None:
            upper = part.upper()
            symbol = ctx.store["symbols"].first(symbol=upper)
            if not symbol:
                symbol = ctx.store["option_symbols"].first(symbol=upper)
        else:
            sym_id = _parse_symbol_id(part)
            symbol = ctx.store["symbols"].get(str(sym_id))
            if not symbol and not quotes:
                symbol = ctx.store["option_symbols"].get(str(sym_id))
        if not symbol:
            raise _fail(1019)
        symbol_id = int(symbol["symbolId"])
        if symbol_id in seen:
            continue
        seen.add(symbol_id)
        if quotes:
            quote = ctx.store["quotes"].get(str(symbol_id))
            if not quote:
                raise _fail(1019)
            items.append(quote)
        else:
            items.append(symbol)
    return {"quotes" if quotes else "symbols": items}


class Questrade(Provider):
    name = "questrade"
    title = "Questrade"
    description = "Delegated Canadian brokerage portfolios, balances, activities and market data."
    default_port = 44145
    hosts = (
        "login.questrade.com",
        "practicelogin.questrade.com",
        "api01.iq.questrade.com",
        "api01.iq.practice.questrade.com",
        "api*.iq.questrade.com",
        "api*.iq.practice.questrade.com",
    )
    credentials = {"refresh_token": "local-questrade-refresh", "user": "p001"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        number = {400: 1002, 401: 1017, 403: 1016, 404: 1001, 405: 1012, 429: 1006, 503: 1011}.get(
            status, 1009
        )
        return {"code": number, "message": ERRORS.get(number, message)}

    def seed(self, ctx: ProviderContext) -> None:
        ctx.tokens.issue_refresh(
            client_id="local",
            user_id=ctx.world.active_employees[0].id,
            token=self.credentials["refresh_token"],
            scopes=["read_acc", "read_md"],
            ttl=timedelta(days=7),
        )
        issuers = [ctx.world.org.name, *(c.name for c in ctx.world.clients)]
        usd_stocks: list[tuple[int, Record, Decimal, str, str]] = []
        for i, name in enumerate(issuers):
            entity_id = ctx.world.org.slug if not i else ctx.world.clients[i - 1].id
            industry = ctx.world.org.industry if not i else ctx.world.clients[i - 1].industry
            for n, ccy in enumerate((USD, CAD)):
                sid = 800000 + i * 2 + n
                ticker = ("HAG" if not i else f"HAG{i:03}") + (".TO" if n else "")
                price = Decimal(100) + i * Decimal("2.50")
                if n:
                    price = Decimal(str(_money(price * FX)))
                symbol = {
                    "symbol": ticker,
                    "symbolId": sid,
                    "description": name,
                    "securityType": "Stock",
                    "listingExchange": "TSX" if n else "NYSE",
                    "currency": ccy,
                    "isTradable": True,
                    "isQuotable": True,
                    "hasOptions": not n,
                }
                ctx.store["symbols"].put(symbol, key="symbolId")
                if not n:
                    usd_stocks.append((i, symbol, price, entity_id, industry))
                ctx.store["quotes"].put(
                    {
                        "symbol": ticker,
                        "symbolId": sid,
                        "tier": "",
                        "bidPrice": _money(price - Decimal(".01")),
                        "bidSize": 100,
                        "askPrice": _money(price + Decimal(".01")),
                        "askSize": 100,
                        "lastTradePriceTrHrs": float(price),
                        "lastTradePrice": float(price),
                        "lastTradeSize": 100,
                        "lastTradeTick": "Equal",
                        "lastTradeTime": _stamp(ctx.world.anchor),
                        "volume": 20000,
                        "openPrice": float(price),
                        "highPrice": float(price),
                        "lowPrice": float(price),
                        "delay": 0,
                        "isHalted": False,
                    },
                    key="symbolId",
                )
        seed_options(ctx, usd_stocks)
        for i, p in enumerate(ctx.world.active_employees):
            for n, kind in enumerate(("Margin", "TFSA")):
                number = str(71000001 + i * 2 + n)
                lots = []
                for sid in (800001, 800002 + 2 * ((i + n) % len(ctx.world.clients))):
                    quote = ctx.store["quotes"].get(sid)
                    lots.append(
                        {
                            "symbolId": sid,
                            "quantity": 10 + n * 5,
                            "entry": _money(Decimal(str(quote["openPrice"])) - 5),
                        }
                    )
                cash = {CAD: 2500 + 100 * i, USD: 1000}
                info = {
                    "type": kind,
                    "number": number,
                    "status": "Active",
                    "isPrimary": not n,
                    "isBilling": not n,
                    "clientAccountType": "Individual",
                }
                ctx.store["accounts"].put_as(
                    number,
                    {
                        "account": info,
                        "owner": p.id,
                        "userId": 510000 + i,
                        "cash": cash,
                        "opening": cash.copy(),
                        "lots": lots,
                        "activities": [_activity(ctx.world.anchor - timedelta(days=2), 500, CAD)],
                    },
                )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.post("/oauth2/token")
        @app.get("/oauth2/token")
        async def refresh(req: Request) -> Record:
            data = {**req.query_params, **(await req.form())}
            if data.get("grant_type") != "refresh_token":
                raise EmulatorError(400, {"error": "unsupported_grant_type"})
            with ctx.store.lock:
                prior = ctx.tokens.resolve(data.get("refresh_token"), "refresh")
                if not prior:
                    raise EmulatorError(400, {"error": "invalid_grant"})
                ctx.tokens.revoke(prior.token)
                args = {"client_id": prior.client_id, "user_id": prior.user_id, "scopes": prior.scopes}
                access = ctx.tokens.issue_access(**args, ttl=timedelta(minutes=30))
                new = ctx.tokens.issue_refresh(**args, ttl=timedelta(days=7))
            login_host = req.headers.get("x-forwarded-host", req.headers["host"]).split(":")[0].lower()
            host = (
                "api01.iq.practice.questrade.com"
                if login_host == "practicelogin.questrade.com"
                else "api01.iq.questrade.com"
            )
            return {
                "access_token": access.token,
                "refresh_token": new.token,
                "expires_in": 1800,
                "token_type": "Bearer",
                "api_server": url_for_host(req, ctx, host, "/"),
            }

        @app.post("/oauth2/revoke")
        async def revoke(req: Request) -> Response:
            data = {**req.query_params, **(await req.form())}
            ctx.tokens.revoke(str(data.get("token", "")))
            return Response(status_code=200)

        @app.get("/v1/time")
        async def clock(req: Request) -> Record:
            _owner(ctx, req)
            return {"time": _stamp(ctx.clock.now())}

        @app.get("/v1/accounts")
        async def accounts(req: Request) -> Record:
            owner = _owner(ctx, req)
            rows = ctx.store["accounts"].where(owner=owner)
            user_id = (
                rows[0]["userId"]
                if rows
                else next(
                    510000 + i for i, person in enumerate(ctx.world.active_employees) if person.id == owner
                )
            )
            return {"accounts": [r["account"] for r in rows], "userId": user_id}

        @app.get("/v1/accounts/{number}/positions")
        async def positions(req: Request, number: str) -> Record:
            return {"positions": _positions(ctx, _account(ctx, req, number))}

        @app.get("/v1/accounts/{number}/balances")
        async def balances(req: Request, number: str) -> Record:
            return _balances(ctx, _account(ctx, req, number))

        @app.get("/v1/accounts/{number}/activities")
        async def activities(req: Request, number: str) -> Record:
            row = _account(ctx, req, number)
            try:
                start = parse_instant(req.query_params["startTime"])
                end = parse_instant(req.query_params["endTime"])
            except KeyError as exc:
                raise _fail(1004) from exc
            except (ValueError, OverflowError) as exc:
                raise _fail(1002) from exc
            if not timedelta(0) < end - start <= timedelta(days=31):
                raise _fail(1002)
            return {
                "activities": [
                    a for a in row["activities"] if start <= parse_instant(a["transactionDate"]) <= end
                ]
            }

        @app.get("/v1/symbols/search")
        async def search(req: Request) -> Record:
            _owner(ctx, req, "read_md", "read_acc")
            prefix = req.query_params.get("prefix", "").casefold()
            if not prefix:
                raise _fail(1004)
            offset_raw = req.query_params.get("offset")
            offset = 0
            if offset_raw is not None:
                text = offset_raw.strip()
                if len(text) > 20 or not text.isascii() or not text.isdigit():
                    raise _fail(1002)
                offset = int(text)
            matched: list[Record] = []
            for s in ctx.store["symbols"]:
                words = [s["symbol"], *s["description"].split()]
                if any(word.casefold().startswith(prefix) for word in words):
                    matched.append(s)
            return {"symbols": matched[offset:]}

        @app.get("/v1/symbols/{sid}/options")
        async def symbol_options(req: Request, sid: str) -> Record:
            _owner(ctx, req, "read_md")
            key = str(_parse_symbol_id(sid))
            if not ctx.store["symbols"].get(key) and not ctx.store["option_symbols"].get(key):
                raise _fail(1019)
            chain = ctx.store["option_chains"].get(key)
            return {"options": chain["options"] if chain else []}

        @app.get("/v1/symbols")
        @app.get("/v1/symbols/{sid}")
        async def symbols(req: Request, sid: str | None = None) -> Record:
            return _select(ctx, req, sid)

        @app.get("/v1/markets")
        async def markets(req: Request) -> Record:
            _owner(ctx, req, "read_md")
            today = ctx.clock.now().astimezone(ZoneInfo("America/Toronto"))
            while today.weekday() >= 5:
                today += timedelta(days=1)

            def at(hour: int, minute: int = 0) -> str:
                return _stamp(today.replace(hour=hour, minute=minute, second=0, microsecond=0))

            venues = {s["listingExchange"] for s in ctx.store["symbols"]}
            for chain in ctx.store["option_chains"]:
                for entry in chain["options"]:
                    venues.add(entry["listingExchange"])
            rows = []
            for name in sorted(venues):
                canadian = name == "TSX"
                options_venue = name == "OPRA"
                rows.append(
                    {
                        "name": name,
                        "currency": CAD if canadian else USD,
                        "tradingVenues": [name],
                        "defaultTradingVenue": "AUTO",
                        "primaryOrderRoutes": ["AUTO"],
                        "secondaryOrderRoutes": [name, "AUTO"],
                        "level1Feeds": [name],
                        "level2Feeds": [],
                        "extendedStartTime": at(9, 30) if options_venue else at(7 if canadian else 4),
                        "startTime": at(9, 30),
                        "endTime": at(16),
                        "extendedEndTime": at(16) if options_venue else at(17 if canadian else 20),
                        "snapQuotesLimit": 0,
                    }
                )
            return {"markets": rows}

        @app.post("/v1/markets/quotes/options")
        async def option_quotes(req: Request) -> Record:
            _owner(ctx, req, "read_md")
            try:
                payload = await req.json()
            except (ValueError, RecursionError) as exc:
                raise _fail(1002) from exc
            option_ids = _parse_option_quote_ids(payload)
            rows: list[Record] = []
            for oid in option_ids:
                quote = ctx.store["option_quotes"].get(str(oid))
                if not quote:
                    raise _fail(1019)
                rows.append(quote)
            return {"quotes": rows}

        @app.get("/v1/markets/quotes")
        @app.get("/v1/markets/quotes/{sid}")
        async def quotes(req: Request, sid: str | None = None) -> Record:
            if sid == "options":
                raise EmulatorError(405, self.error_body(405, "method_not_allowed", "Method Not Allowed"))
            if sid is not None and "," in sid:
                raise _fail(1002)
            return _select(ctx, req, sid, quotes=True)


PROVIDER = Questrade()


def _amount(payload: Record, key: str) -> Decimal:
    value = payload.get(key)
    if (
        type(value) not in (int, float)
        or not 0 < value <= 100000000
        or Decimal(str(value)).as_tuple().exponent < -2
    ):
        raise _fail(1002)
    return Decimal(str(value))


@PROVIDER.action("deposit")
def deposit(ctx: ProviderContext, payload: Record) -> Record:
    row = ctx.store["accounts"].get(payload.get("number"))
    if not row:
        raise _fail(1018)
    currency = payload.get("currency", CAD)
    if currency not in (CAD, USD):
        raise _fail(1002)
    amount = _amount(payload, "amount")
    entry = _activity(ctx.clock.now(), float(amount), currency)
    with ctx.store.lock:
        row["cash"][currency] = _money(Decimal(str(row["cash"][currency])) + amount)
        row["activities"].insert(0, entry)
    return entry


@PROVIDER.action("set_quote")
def set_quote(ctx: ProviderContext, payload: Record) -> Record:
    row = ctx.store["quotes"].get(payload.get("symbolId"))
    if not row:
        raise _fail(1019)
    amount = _amount(payload, "price")
    price = float(amount)
    stamp = _stamp(ctx.clock.now())
    row.update(
        lastTradePrice=price,
        lastTradePriceTrHrs=price,
        bidPrice=_money(amount - Decimal(".01")),
        askPrice=_money(amount + Decimal(".01")),
        lastTradeTime=stamp,
        highPrice=max(price, row["highPrice"]),
        lowPrice=min(price, row["lowPrice"]),
        lastTradeTick="Up"
        if price > row["lastTradePrice"]
        else "Down"
        if price < row["lastTradePrice"]
        else "Equal",
    )
    reprice_underlying_options(ctx, int(row["symbolId"]), price, stamp)
    return row
