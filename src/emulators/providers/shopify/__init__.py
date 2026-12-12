"""Shopify Admin REST API (2024-10) emulator provider."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from . import auth, customers, inventory, orders, shop, webhooks
from .common import (
    API_VERSION,
    BUCKET_LEAK_PER_SEC,
    BUCKET_LIMIT,
    DEFAULT_ACCESS_TOKEN,
    DEFAULT_CLIENT_ID,
    DEFAULT_CLIENT_SECRET,
    DEFAULT_WEBHOOK_SECRET,
    SHOP_DOMAIN,
    error_body,
    fail,
)
from .seed import seed


class Shopify(Provider):
    name = "shopify"
    title = "Shopify Admin API"
    default_port = 44159
    hosts = (SHOP_DOMAIN, "*.myshopify.com")
    description = (
        "Shopify Admin REST API (2024-10) — shop, locations, products & variants, inventory levels, "
        "customers & search, orders, fulfillments, draft orders, OAuth 2.0, and HMAC-SHA256 webhooks."
    )
    credentials = {
        "access_token": DEFAULT_ACCESS_TOKEN,
        "shop_domain": SHOP_DOMAIN,
        "client_id": DEFAULT_CLIENT_ID,
        "client_secret": DEFAULT_CLIENT_SECRET,
        "webhook_secret": DEFAULT_WEBHOOK_SECRET,
        "login_hint": "arjun.mehta@halcyonadvisory.example",
    }

    def __init__(self) -> None:
        super().__init__()
        self.actions["mint_token"] = auth.mint_token

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return error_body(status, code, message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        return {
            "X-Request-Id": str(uuid4()),
            "X-Shopify-API-Version": API_VERSION,
        }

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.middleware("http")
        async def shopify_headers(
            request: Request,
            call_next: Callable[[Request], Awaitable[Response]],
        ) -> Response:
            response = await call_next(request)
            path = request.url.path.removeprefix(request.scope.get("root_path", ""))
            response.headers.setdefault("X-Request-Id", str(uuid4()))
            response.headers.setdefault("X-Shopify-API-Version", API_VERSION)
            if not path.startswith("/_emulator") and not path.startswith("/admin/oauth"):
                now_ts = ctx.clock.now().timestamp()
                limits = ctx.store.collection("_rate_limits")
                bucket = limits.get("default")
                if bucket is None:
                    used = 1
                else:
                    elapsed = max(0.0, now_ts - float(bucket["ts"]))
                    leaked = int(elapsed * BUCKET_LEAK_PER_SEC)
                    used = min(BUCKET_LIMIT, max(0, int(bucket["used"]) - leaked) + 1)
                limits.put({"id": "default", "used": used, "ts": now_ts})
                response.headers["X-Shopify-Shop-Api-Call-Limit"] = f"{used}/{BUCKET_LIMIT}"
            return response

        auth.build_auth_routes(app, ctx)
        shop.build_shop_routes(app, ctx)
        inventory.build_inventory_routes(app, ctx)
        customers.build_customer_routes(app, ctx)
        orders.build_order_routes(app, ctx)
        webhooks.build_webhook_routes(app, ctx)


PROVIDER = Shopify()


def _require_order_id(payload: Record) -> int:
    for key in ("order_id", "id"):
        if payload.get(key) is not None:
            try:
                return int(payload[key])
            except (TypeError, ValueError) as exc:
                raise fail(400, f"{key} must be an integer.") from exc
    raise fail(400, "order_id (or id) is required.")


@PROVIDER.action("fulfill_order")
async def action_fulfill_order(ctx: ProviderContext, payload: Record) -> Record:
    """Fulfill an order, update line item & order fulfillment status, and emit ``orders/fulfilled``."""
    return await orders.fulfill_order_action(ctx, _require_order_id(payload), payload)


@PROVIDER.action("refund_order")
async def action_refund_order(ctx: ProviderContext, payload: Record) -> Record:
    """Refund an order (full or partial), update financial_status, and optionally restock inventory."""
    return await orders.refund_order_action(ctx, _require_order_id(payload), payload)
