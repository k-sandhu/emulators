"""Plaid Link, deposit account synchronization and investment portfolios."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, FastAPI, Request

from emulators.core.auth import bearer_token
from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record
from emulators.core.usage import Budget

from .ledger import amount, change, execute, fail, ledger_for, parse_date, seed, transaction

PRODUCTS = ("transactions", "investments")


def _products(ctx: ProviderContext, values: Any) -> list[str]:
    if not isinstance(values, list) or not values or any(v not in PRODUCTS for v in values):
        raise fail(ctx, "INVALID_PRODUCT", "Expected transactions or investments", "INVALID_INPUT")
    return list(dict.fromkeys(values))


def _options(ctx: ProviderContext, body: Record) -> Record:
    options = body.get("options", {})
    if not isinstance(options, dict):
        raise fail(ctx, "INVALID_FIELD", "Invalid options")
    return options


def _public(
    ctx: ProviderContext, institution: str, products: list[str], webhook: str, user: str | None = None
) -> Record:
    if not isinstance(institution, str) or not institution.startswith("ins_"):
        raise fail(ctx, "INVALID_INSTITUTION", "Invalid institution", "INVALID_INPUT")
    if webhook and (not isinstance(webhook, str) or not webhook.startswith(("http://", "https://"))):
        raise fail(ctx, "INVALID_FIELD", "Invalid webhook URL")
    token = "public-sandbox-" + ctx.ids.guid()
    ctx.tokens.issue(
        "public",
        client_id=ctx.provider.credentials["client_id"],
        user_id=user,
        scopes=products,
        token=token,
        ttl=timedelta(minutes=30),
        extra={"institution": institution, "webhook": webhook},
    )
    return {"public_token": token}


def _create(
    ctx: ProviderContext,
    products: list[str],
    institution: str,
    webhook: str,
    user: str | None,
    ttl: timedelta | None = None,
) -> Record:
    key = ctx.ids.base62(37)
    item = ctx.store["items"].put(
        {
            "item_id": key,
            "institution_id": institution,
            "institution_name": None,
            "consented_products": products,
            "products": products,
            "billed_products": products,
            "available_products": [p for p in PRODUCTS if p not in products],
            "consent_expiration_time": None,
            "error": None,
            "webhook": webhook,
            "update_type": "background",
        },
        key="item_id",
    )
    ledger_for(ctx, item)
    grant = ctx.tokens.issue_access(
        token="access-sandbox-" + ctx.ids.guid(),
        client_id=ctx.provider.credentials["client_id"],
        user_id=user,
        scopes=products,
        ttl=ttl,
        extra={"item_id": key, "control_token": ttl is not None},
    )
    return {"access_token": grant.token, "item_id": key}


def _get(
    ctx: ProviderContext, key: str, product: str | None = None, allow_error: bool = False
) -> tuple[Record, Record]:
    item = ctx.store["items"].get(key)
    if not item:
        raise fail(ctx, "INVALID_ACCESS_TOKEN", "Invalid access token", "INVALID_INPUT")
    if item["error"] and not allow_error:
        raise fail(ctx, "ITEM_LOGIN_REQUIRED", "Authentication required", "ITEM_ERROR")
    if product and product not in item["consented_products"]:
        raise fail(ctx, "ADDITIONAL_CONSENT_REQUIRED", "Product consent required", "ITEM_ERROR")
    return item, ctx.store["_ledgers"].get(key)


def _accounts(ctx: ProviderContext, ledger: Record, options: Record, kind: str | None = None) -> list[Record]:
    rows = [a for a in ledger["accounts"] if not kind or a["type"] == kind]
    ids = options.get("account_ids")
    if ids is None:
        return rows
    if not isinstance(ids, list) or not ids or any(k not in [a["account_id"] for a in rows] for k in ids):
        raise fail(ctx, "INVALID_ACCOUNT_ID", "Invalid account", "INVALID_INPUT")
    return [a for a in rows if a["account_id"] in ids]


def _count(ctx: ProviderContext, data: Record) -> int:
    count = data.get("count", 100)
    if type(count) is not int or not 1 <= count <= 500:
        raise fail(ctx, "INVALID_FIELD", "Expected count from 1 to 500")
    return count


def _sync(ctx: ProviderContext, item: Record, ledger: Record, body: Record, options: Record) -> Record:
    account = options.get("account_id")
    if account is not None and account != ledger["bank"]["account_id"]:
        raise fail(ctx, "INVALID_ACCOUNT_ID", "Invalid account", "INVALID_INPUT")
    stream = (item["item_id"], account)
    count = _count(ctx, body)
    cursor = body.get("cursor")
    events = ledger["events"]
    start = 0
    if cursor == "now":
        start = len(events)
    elif cursor:
        saved = ctx.store["_cursors"].get(cursor)
        if not saved or saved["stream"] != stream:
            raise fail(ctx, "INVALID_CURSOR", "Unknown cursor", "INVALID_INPUT")
        if saved["snapshot"] is not None and saved["snapshot"] != len(events):
            raise fail(
                ctx,
                "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
                "Restart pagination",
                "TRANSACTIONS_ERROR",
            )
        start = saved["position"]
    end = min(start + count, len(events))
    more = end < len(events)
    snapshot = len(events) if more else None
    next_cursor = stable_hash(*stream, end, snapshot, length=64)
    ctx.store["_cursors"].put_as(next_cursor, {"stream": stream, "position": end, "snapshot": snapshot})
    result = {"added": [], "modified": [], "removed": []}
    for kind, row in events[start:end]:
        result[kind].append(row)
    return {
        **result,
        "accounts": [ledger["bank"]],
        "next_cursor": next_cursor,
        "has_more": more,
        "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE",
    }


class Plaid(Provider):
    name = "plaid"
    title = "Plaid"
    description = "Plaid Link, Transactions Sync and Investments"
    hosts = ("sandbox.plaid.com", "production.plaid.com")
    default_port = 44142
    credentials = {
        "client_id": "plaid-test-client",
        "secret": "plaid-test-secret",
        "institution_id": "ins_109508",
    }

    def __init__(self) -> None:
        super().__init__()
        self.signer = ec.generate_private_key(ec.SECP256R1())
        self.jwk = {
            **json.loads(jwt.algorithms.ECAlgorithm.to_jwk(self.signer.public_key())),
            "kid": "plaid-test-key",
            "alg": "ES256",
            "use": "sig",
            "expired_at": None,
        }

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {
            "error_type": "INVALID_REQUEST" if status < 500 else "API_ERROR",
            "error_code": code,
            "error_message": message,
            "display_message": None,
            "request_id": stable_hash(code, message, length=15),
        }

    async def notify(self, ctx: ProviderContext, item: Record, kind: str, code: str, **details: Any) -> None:
        if not item["webhook"]:
            return
        data = {
            "webhook_type": kind,
            "webhook_code": code,
            "item_id": item["item_id"],
            "environment": "sandbox",
            **details,
        }

        def sign(raw: bytes, attempt: int) -> dict[str, str]:
            token = jwt.encode(
                {"iat": ctx.clock.timestamp(), "request_body_sha256": hashlib.sha256(raw).hexdigest()},
                self.signer,
                algorithm="ES256",
                headers={"kid": self.jwk["kid"]},
            )
            return {"Plaid-Verification": token}

        await ctx.webhooks.deliver(
            item["webhook"], json.dumps(data, indent=2).encode(), event_type=code, sign=sign
        )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        async def auth(request: Request, body: dict[str, Any]) -> None:
            client = request.headers.get("plaid-client-id", body.get("client_id"))
            secret = request.headers.get("plaid-secret", body.get("secret"))
            request.state.access = bearer_token(request) or body.get("access_token")
            if client != self.credentials["client_id"] or secret != self.credentials["secret"]:
                grant = ctx.tokens.resolve(bearer_token(request))
                if (
                    not client
                    and not secret
                    and grant
                    and grant.extra.get("control_token")
                    and request.scope["route"].path
                    not in ("/sandbox/public_token/create", "/item/public_token/exchange")
                ):
                    return
                raise fail(ctx, "INVALID_API_KEYS", "Invalid client_id or secret", "INVALID_INPUT")

        api = APIRouter(dependencies=[Depends(auth)])

        def response(**kwargs: Any) -> Record:
            return {**kwargs, "request_id": ctx.ids.base62(15)}

        def lookup(
            request: Request, product: str | None = None, *, allow_error: bool = False
        ) -> tuple[Record, Record]:
            access = request.state.access
            grant = ctx.tokens.resolve(access) if isinstance(access, str) else None
            return _get(ctx, grant.extra["item_id"] if grant else "", product, allow_error)

        @api.post("/link/token/create")
        async def link(request: Request, body: dict[str, Any]) -> Record:
            user = body.get("user")
            if (
                not isinstance(user, dict)
                or not user.get("client_user_id")
                or not all(body.get(k) for k in ("country_codes", "language", "client_name"))
            ):
                raise fail(ctx, "MISSING_FIELDS", "Missing Link parameters")
            key = None
            if request.state.access:
                item, _ = lookup(request, allow_error=True)
                owner = ctx.tokens.resolve(request.state.access).user_id
                if owner and owner != user["client_user_id"]:
                    raise fail(ctx, "INVALID_FIELD", "The Item belongs to another user")
                key = item["item_id"]
                products = item["consented_products"]
            else:
                products = _products(ctx, body.get("products"))
            ttl = timedelta(minutes=30) if key else timedelta(hours=4)
            token = "link-sandbox-" + ctx.ids.guid()
            grant = ctx.tokens.issue(
                "link",
                client_id=self.credentials["client_id"],
                user_id=user["client_user_id"],
                token=token,
                ttl=ttl,
                scopes=products,
                extra={"webhook": body.get("webhook", ""), "item_id": key},
            )
            return response(link_token=token, expiration=isoformat_z(grant.expires_at))

        @api.post("/sandbox/public_token/create")
        async def public(body: dict[str, Any]) -> Record:
            options = _options(ctx, body)
            return response(
                **_public(
                    ctx,
                    body.get("institution_id"),
                    _products(ctx, body.get("initial_products")),
                    options.get("webhook", ""),
                )
            )

        @api.post("/item/public_token/exchange")
        async def exchange(body: dict[str, Any]) -> Record:
            grant = ctx.tokens.resolve(body.get("public_token"), kind="public")
            if not grant:
                raise fail(ctx, "INVALID_PUBLIC_TOKEN", "Invalid or expired public token", "INVALID_INPUT")
            ctx.tokens.revoke(grant.token)
            return response(
                **_create(
                    ctx, grant.scopes, grant.extra["institution"], grant.extra["webhook"], grant.user_id
                )
            )

        @api.post("/item/get")
        async def get_item(request: Request) -> Record:
            item, _ = lookup(request, allow_error=True)
            return response(item=item, status=None)

        @api.post("/item/remove")
        async def remove(request: Request) -> Record:
            item, _ = lookup(request, allow_error=True)
            ctx.tokens.revoke(request.state.access)
            ctx.store["items"].delete(item["item_id"])
            ctx.store["_ledgers"].delete(item["item_id"])
            return response()

        @api.post("/sandbox/item/reset_login")
        async def reset_login(request: Request) -> Record:
            item, _ = lookup(request)
            item["error"] = fail(ctx, "ITEM_LOGIN_REQUIRED", "Authentication required", "ITEM_ERROR").body
            await self.notify(ctx, item, "ITEM", "ERROR", error=item["error"])
            return response(reset_login=True)

        @api.post("/accounts/get")
        @api.post("/accounts/balance/get")
        async def accounts(request: Request, body: dict[str, Any]) -> Record:
            item, ledger = lookup(request)
            plan = getattr(request.state, "usage_plan", None)
            if (
                ctx.usage
                and plan in ("production", "sandbox")
                and request.url.path.endswith("/accounts/balance/get")
            ):
                minute, hour = (5, 30) if plan == "production" else (25, 1500)
                limits = [
                    (("balance", item["item_id"], duration), Budget(limit=count, seconds=duration))
                    for duration, count in ((60, minute), (3600, hour))
                ]
                if ctx.usage.reserve(limits, request.scope):
                    raise fail(
                        ctx,
                        "BALANCE_LIMIT",
                        "Balance request limit exceeded for this Item.",
                        "RATE_LIMIT_EXCEEDED",
                        429,
                    )
            return response(item=item, accounts=_accounts(ctx, ledger, _options(ctx, body)))

        @api.post("/transactions/sync")
        async def sync(request: Request, body: dict[str, Any]) -> Record:
            item, ledger = lookup(request, "transactions")
            return response(**_sync(ctx, item, ledger, body, _options(ctx, body)))

        @api.post("/sandbox/transactions/create")
        async def add(request: Request, body: dict[str, Any]) -> Record:
            item, ledger = lookup(request, "transactions")
            rows = body.get("transactions")
            if (
                not isinstance(rows, list)
                or not 1 <= len(rows) <= 10
                or not all(isinstance(r, dict) for r in rows)
            ):
                raise fail(ctx, "INVALID_FIELD", "Expected one to ten transactions")
            entries = [transaction(ctx, ledger["bank"], r) for r in rows]
            for entry in entries:
                change(ledger, "added", entry)
            await self.notify(
                ctx,
                item,
                "TRANSACTIONS",
                "SYNC_UPDATES_AVAILABLE",
                initial_update_complete=True,
                historical_update_complete=True,
            )
            return response()

        @api.post("/investments/holdings/get")
        async def holdings(request: Request, body: dict[str, Any]) -> Record:
            item, ledger = lookup(request, "investments")
            selected = _accounts(ctx, ledger, _options(ctx, body), "investment")
            ids = {h["security_id"] for h in ledger["holdings"]}
            return response(
                item=item,
                accounts=selected,
                holdings=ledger["holdings"],
                securities=[s for s in ledger["securities"] if s["security_id"] in ids],
            )

        @api.post("/investments/transactions/get")
        async def trades(request: Request, body: dict[str, Any]) -> Record:
            item, ledger = lookup(request, "investments")
            options = _options(ctx, body)
            selected = _accounts(ctx, ledger, options, "investment")
            start = parse_date(ctx, body.get("start_date"))
            end = parse_date(ctx, body.get("end_date"))
            offset = options.get("offset", 0)
            if type(offset) is not int or offset < 0 or start > end:
                raise fail(ctx, "INVALID_FIELD", "Invalid offset or date range")
            rows = [r for r in ledger["trades"] if start.isoformat() <= r["date"] <= end.isoformat()]
            page = rows[offset : offset + _count(ctx, options)]
            ids = {r["security_id"] for r in page}
            return response(
                item=item,
                accounts=selected,
                investment_transactions=page,
                total_investment_transactions=len(rows),
                securities=[s for s in ledger["securities"] if s["security_id"] in ids],
            )

        @api.post("/webhook_verification_key/get")
        async def verification(body: dict[str, Any]) -> Record:
            if body.get("key_id") != self.jwk["kid"]:
                raise fail(ctx, "INVALID_FIELD", "Unknown verification key")
            return response(key={**self.jwk, "created_at": int(ctx.world.anchor.timestamp())})

        app.include_router(api)


PROVIDER = Plaid()


@PROVIDER.action("mint_token")
def mint(ctx: ProviderContext, payload: Record) -> Record:
    """Create an isolated linked Item and a temporary access token."""
    products = _products(ctx, payload.get("scopes") or list(PRODUCTS))
    seconds = int(payload.get("expires_in", 3600))
    return {
        **_create(
            ctx,
            products,
            PROVIDER.credentials["institution_id"],
            "",
            payload.get("user"),
            timedelta(seconds=seconds),
        ),
        "token_type": "Bearer",
        "expires_in": seconds,
    }


@PROVIDER.action("complete_link")
def complete_link(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate the Link consent screen and onSuccess callback."""
    grant = ctx.tokens.resolve(payload.get("link_token"), kind="link")
    if not grant:
        raise fail(ctx, "INVALID_LINK_TOKEN", "Invalid or expired Link token", "INVALID_INPUT")
    if payload.get("consent") is not True:
        ctx.tokens.revoke(grant.token)
        return {"exit_status": "requires_credentials"}
    if grant.extra["item_id"]:
        item, _ = _get(ctx, grant.extra["item_id"], allow_error=True)
        item["error"] = None
        result = {"public_token": None}
    else:
        result = _public(
            ctx,
            payload.get("institution_id", PROVIDER.credentials["institution_id"]),
            grant.scopes,
            grant.extra["webhook"],
            grant.user_id,
        )
    ctx.tokens.revoke(grant.token)
    return result


@PROVIDER.action("change_transaction")
async def edit(ctx: ProviderContext, payload: Record) -> Record:
    """Modify a posted amount or remove a transaction to exercise incremental sync."""
    item, ledger = _get(ctx, payload.get("item_id"), "transactions")
    row = ledger["posted"].get(str(payload.get("transaction_id")))
    if not row:
        raise fail(ctx, "INVALID_FIELD", "Transaction not found")
    kind = "removed" if payload.get("remove") is True else "modified"
    if kind == "modified":
        row = {**row, "amount": float(amount(ctx, payload.get("amount")))}
    change(ledger, kind, row)
    await PROVIDER.notify(
        ctx,
        item,
        "TRANSACTIONS",
        "SYNC_UPDATES_AVAILABLE",
        initial_update_complete=True,
        historical_update_complete=True,
    )
    return {"transaction_id": row["transaction_id"]}


@PROVIDER.action("investment_trade")
async def trade(ctx: ProviderContext, payload: Record) -> Record:
    """Post a whole-unit buy or sale to this synthetic brokerage account."""
    item, ledger = _get(ctx, payload.get("item_id"), "investments")
    existing = any(h["security_id"] == payload.get("security_id") for h in ledger["holdings"])
    row = execute(ctx, ledger, payload, ctx.clock.now().date())
    await PROVIDER.notify(
        ctx,
        item,
        "INVESTMENTS_TRANSACTIONS",
        "DEFAULT_UPDATE",
        new_investments_transactions=1,
        canceled_investments_transactions=0,
        error=None,
    )
    await PROVIDER.notify(
        ctx,
        item,
        "HOLDINGS",
        "DEFAULT_UPDATE",
        new_holdings=int(not existing),
        updated_holdings=int(existing),
        error=None,
    )
    return row
