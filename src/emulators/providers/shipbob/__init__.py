"""ShipBob WMS & Inventory Management API (v1.0 & v2.0) emulator provider."""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.auth import bearer_token
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from . import auth, catalog, inventory, orders, receiving, webhooks
from .common import RATE_LIMIT_PER_MINUTE, error_body, fail
from .seed import seed


class ShipBob(Provider):
    name = "shipbob"
    title = "ShipBob WMS & Inventory"
    default_port = 44148
    hosts = ("api.shipbob.com", "sandbox-api.shipbob.com", "auth.shipbob.com")
    description = (
        "ShipBob WMS & Inventory API (v1.0 & v2.0) with channels, fulfillment centers, "
        "bin/lot inventory, WROs, order allocation, returns, OAuth 2.0, and signed webhooks."
    )
    credentials = {
        "pat": "sb_pat_local",
        "client_id": "shipbob-test-client",
        "client_secret": "shipbob-test-secret",
        "default_channel_id": 1001,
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
        return {"X-Request-Id": str(uuid4())}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.middleware("http")
        async def shipbob_headers(
            request: Request,
            call_next: Callable[[Request], Awaitable[Response]],
        ) -> Response:
            path = request.url.path.removeprefix(request.scope.get("root_path", ""))
            if path.startswith(("/_emulator", "/oauth")):
                return await call_next(request)
            token = bearer_token(request)
            grant = ctx.tokens.resolve(token)
            if token and token == ctx.setting("API_KEY", "sb_pat_local"):
                key = "pat"
            elif grant:
                key = json.dumps([grant.client_id, grant.user_id])
            else:
                response = await call_next(request)
                response.headers.setdefault("X-Request-Id", str(uuid4()))
                return response
            now = ctx.clock.now().timestamp()
            limits = ctx.store.collection("_rate_limits")
            bucket = limits.get(key)
            recent = [t for t in bucket["times"] if now - t < 60] if bucket else []
            if len(recent) >= RATE_LIMIT_PER_MINUTE:
                response = JSONResponse(
                    error_body(429, "TooManyRequests", "Too many requests."),
                    status_code=429,
                    headers={"Retry-After": str(math.ceil(recent[0] + 60 - now))},
                )
            else:
                recent.append(now)
                limits.put({"id": key, "times": recent})
                response = await call_next(request)
            response.headers.setdefault("X-Request-Id", str(uuid4()))
            response.headers["X-Rate-Limit-Limit"] = str(RATE_LIMIT_PER_MINUTE)
            response.headers["X-Rate-Limit-Remaining"] = str(RATE_LIMIT_PER_MINUTE - len(recent))
            return response

        auth.build_auth_routes(app, ctx)
        catalog.build_catalog_routes(app, ctx)
        inventory.build_inventory_routes(app, ctx)
        receiving.build_receiving_routes(app, ctx)
        orders.build_order_routes(app, ctx)
        webhooks.build_webhook_routes(app, ctx)


PROVIDER = ShipBob()


def _require_id(payload: Record, *keys: str) -> int:
    for key in keys:
        if payload.get(key) is not None:
            try:
                return int(payload[key])
            except (TypeError, ValueError) as exc:
                raise fail(400, f"{key} must be an integer.") from exc
    raise fail(400, f"One of {', '.join(keys)} is required.")


@PROVIDER.action("arrive_wro")
def action_arrive_wro(ctx: ProviderContext, payload: Record) -> Record:
    """Mark an Awaiting WRO as Arrived at the fulfillment center."""
    return receiving.arrive_wro(ctx, _require_id(payload, "id", "wro_id"))


@PROVIDER.action("complete_wro")
async def action_complete_wro(ctx: ProviderContext, payload: Record) -> Record:
    """Complete a WRO, move awaiting stock to on-hand + fulfillable, and emit webhooks."""
    return await receiving.complete_wro(
        ctx,
        _require_id(payload, "id", "wro_id"),
        received_quantities=payload.get("received_quantities"),
        bin_code=payload.get("bin_code"),
    )


@PROVIDER.action("pack_shipment")
async def action_pack_shipment(ctx: ProviderContext, payload: Record) -> Record:
    """Mark a Processing shipment as packed and emit shipment_packed."""
    return await orders.pack_shipment(
        ctx,
        _require_id(payload, "id", "shipment_id"),
        package_type=str(payload.get("package_type") or "Box"),
    )


@PROVIDER.action("ship_shipment")
async def action_ship_shipment(ctx: ProviderContext, payload: Record) -> Record:
    """Ship a shipment: decrement on-hand + committed, assign tracking, and emit order_shipped."""
    return await orders.ship_shipment(
        ctx,
        _require_id(payload, "id", "shipment_id"),
        carrier=payload.get("carrier"),
        tracking_number=payload.get("tracking_number"),
    )


@PROVIDER.action("deliver_shipment")
async def action_deliver_shipment(ctx: ProviderContext, payload: Record) -> Record:
    """Mark a shipped shipment as delivered and emit order_shipment_delivered."""
    return await orders.deliver_shipment(ctx, _require_id(payload, "id", "shipment_id"))


@PROVIDER.action("hold_shipment")
async def action_hold_shipment(ctx: ProviderContext, payload: Record) -> Record:
    """Place an active shipment on hold and emit order_shipment_on_hold."""
    return await orders.hold_shipment(
        ctx,
        _require_id(payload, "id", "shipment_id"),
        reason=str(payload.get("reason") or "Manual hold"),
    )


@PROVIDER.action("complete_return")
async def action_complete_return(ctx: ProviderContext, payload: Record) -> Record:
    """Complete a return (Restock / Quarantine / Dispose) and emit return_completed."""
    return await orders.complete_return(
        ctx,
        _require_id(payload, "id", "return_id"),
        bin_code=str(payload.get("bin_code") or "A-01-01"),
    )


@PROVIDER.action("complete_transfer")
async def action_complete_transfer(ctx: ProviderContext, payload: Record) -> Record:
    """Complete an InTransit internal inventory transfer and stow stock at the destination FC."""
    return await inventory.complete_transfer(
        ctx,
        _require_id(payload, "id", "transfer_id"),
        items_override=payload.get("items") if isinstance(payload.get("items"), list) else None,
        actor="warehouse",
    )
