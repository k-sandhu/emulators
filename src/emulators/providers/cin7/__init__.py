"""Cin7 Core (DEAR Inventory) External API v2 emulator provider."""

from __future__ import annotations

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from . import catalog, inventory, purchasing, sales, webhooks
from .common import DEFAULT_ACCOUNT_ID, DEFAULT_APP_KEY, error_body, fail
from .seed import seed


class Cin7(Provider):
    name = "cin7"
    title = "Cin7 Core (DEAR Inventory)"
    default_port = 44153
    hosts = ("inventory.dearsystems.com", "api.cin7.com")
    description = (
        "Cin7 Core (DEAR Inventory) External API v2 — locations & bins, products, availability, "
        "stock adjustments & stocktakes, stock transfers, purchase orders & receiving, sales "
        "orders & pick/pack/ship fulfillment, and HMAC-signed webhooks."
    )
    credentials = {
        "api-auth-accountid": DEFAULT_ACCOUNT_ID,
        "api-auth-applicationkey": DEFAULT_APP_KEY,
        "admin_user": "p035",
        "employee_user": "p018",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def error_body(self, status: int, code: str, message: str) -> list[Record]:
        return error_body(status, code, message)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        catalog.build_catalog_routes(app, ctx)
        inventory.build_inventory_routes(app, ctx)
        purchasing.build_purchasing_routes(app, ctx)
        sales.build_sales_routes(app, ctx)
        webhooks.build_webhook_routes(app, ctx)


PROVIDER = Cin7()


def _require_ref(payload: Record, *keys: str) -> str:
    for key in keys:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    raise fail(400, f"One of {', '.join(keys)} is required.")


@PROVIDER.action("receive_purchase")
async def action_receive_purchase(ctx: ProviderContext, payload: Record) -> Record:
    """Receive pending stock on a purchase order, updating OnHand/Available/OnOrder and emitting webhooks."""
    ref = _require_ref(payload, "id", "ID", "TaskID", "task_id", "order_number", "OrderNumber")
    lines = payload.get("lines") if isinstance(payload.get("lines"), list) else payload.get("Lines")
    bin_name = payload.get("bin") or payload.get("Bin")
    return await purchasing.receive_purchase_action(
        ctx,
        ref,
        lines=lines if isinstance(lines, list) else None,
        bin_name=str(bin_name) if bin_name else None,
    )


@PROVIDER.action("ship_sale")
async def action_ship_sale(ctx: ProviderContext, payload: Record) -> Record:
    """Pick, pack, and ship a sale order, decrementing OnHand & Allocated and emitting webhooks."""
    ref = _require_ref(
        payload, "id", "ID", "SaleID", "sale_id", "TaskID", "task_id", "order_number", "OrderNumber"
    )
    carrier = payload.get("carrier") or payload.get("Carrier")
    tracking = payload.get("tracking_number") or payload.get("TrackingNumber")
    return await sales.ship_sale_action(
        ctx,
        ref,
        carrier=str(carrier) if carrier else None,
        tracking_number=str(tracking) if tracking else None,
    )


@PROVIDER.action("complete_transfer")
async def action_complete_transfer(ctx: ProviderContext, payload: Record) -> Record:
    """Complete a stock transfer, moving stock into destination OnHand/Available and emitting webhooks."""
    ref = _require_ref(payload, "id", "ID", "TaskID", "task_id", "number", "Number")
    return await inventory.complete_transfer(ctx, ref)
