"""Native Python MCP 2025-03-26 server specs for the 11 Payments & Finance providers.

Every tool, resource, and prompt calls the provider's real emulated HTTP endpoints via
:class:`McpCallContext` so authentication, scopes, tenant isolation, journalling, faults,
webhooks, and reset apply identically to external clients.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from emulators.core.clock import isoformat_z
from emulators.mcp.protocol import (
    McpCallContext,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServerSpec,
    McpTool,
)


def _prompt_message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _json_str(value: Any) -> str:
    return json.dumps(value, indent=2, default=str, ensure_ascii=False)


def _bool_str(value: bool) -> str:
    return "true" if value else "false"


# ---------------------------------------------------------------------------
# 1. Stripe (official-matched: @stripe/agent-toolkit)
# ---------------------------------------------------------------------------


def _stripe_form(base: dict[str, Any], metadata: dict[str, Any] | None = None) -> dict[str, str]:
    form: dict[str, str] = {}
    for key, val in base.items():
        if val is None:
            continue
        if isinstance(val, bool):
            form[key] = _bool_str(val)
        else:
            form[key] = str(val)
    if metadata:
        for mk, mv in metadata.items():
            form[f"metadata[{mk}]"] = str(mv)
    return form


async def _stripe_list_customers(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/customers",
        params={
            "limit": args.get("limit"),
            "email": args.get("email"),
            "starting_after": args.get("starting_after"),
        },
        use_bearer=True,
    )


async def _stripe_create_customer(c: McpCallContext, args: dict[str, Any]) -> Any:
    data = _stripe_form(
        {
            "name": args.get("name"),
            "email": args.get("email"),
            "description": args.get("description"),
            "phone": args.get("phone"),
        },
        args.get("metadata"),
    )
    return await c.api_json("POST", "/v1/customers", data=data, use_bearer=True)


async def _stripe_list_products(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "limit": args.get("limit"),
        "starting_after": args.get("starting_after"),
    }
    if "active" in args and args["active"] is not None:
        params["active"] = _bool_str(bool(args["active"]))
    return await c.api_json("GET", "/v1/products", params=params, use_bearer=True)


async def _stripe_create_product(c: McpCallContext, args: dict[str, Any]) -> Any:
    data = _stripe_form(
        {
            "name": args["name"],
            "description": args.get("description"),
            "active": args.get("active"),
        },
        args.get("metadata"),
    )
    return await c.api_json("POST", "/v1/products", data=data, use_bearer=True)


async def _stripe_list_prices(c: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "product": args.get("product"),
        "limit": args.get("limit"),
        "starting_after": args.get("starting_after"),
    }
    if "active" in args and args["active"] is not None:
        params["active"] = _bool_str(bool(args["active"]))
    return await c.api_json("GET", "/v1/prices", params=params, use_bearer=True)


async def _stripe_create_price(c: McpCallContext, args: dict[str, Any]) -> Any:
    fields: dict[str, Any] = {
        "product": args["product"],
        "unit_amount": args["unit_amount"],
        "currency": args.get("currency", "usd"),
    }
    if interval := args.get("recurring_interval"):
        fields["recurring[interval]"] = interval
    return await c.api_json("POST", "/v1/prices", data=_stripe_form(fields), use_bearer=True)


async def _stripe_list_payment_intents(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/payment_intents",
        params={
            "customer": args.get("customer"),
            "limit": args.get("limit"),
            "starting_after": args.get("starting_after"),
        },
        use_bearer=True,
    )


async def _stripe_create_payment_intent(c: McpCallContext, args: dict[str, Any]) -> Any:
    fields: dict[str, Any] = {
        "amount": args["amount"],
        "currency": args.get("currency", "usd"),
        "customer": args.get("customer"),
        "description": args.get("description"),
        "payment_method": args.get("payment_method"),
        "confirm": args.get("confirm"),
    }
    return await c.api_json(
        "POST",
        "/v1/payment_intents",
        data=_stripe_form(fields, args.get("metadata")),
        use_bearer=True,
    )


async def _stripe_list_invoices(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/invoices",
        params={
            "customer": args.get("customer"),
            "status": args.get("status"),
            "limit": args.get("limit"),
            "starting_after": args.get("starting_after"),
        },
        use_bearer=True,
    )


async def _stripe_create_invoice(c: McpCallContext, args: dict[str, Any]) -> Any:
    fields: dict[str, Any] = {
        "customer": args["customer"],
        "description": args.get("description"),
        "collection_method": args.get("collection_method"),
        "days_until_due": args.get("days_until_due"),
        "auto_advance": args.get("auto_advance"),
    }
    return await c.api_json(
        "POST",
        "/v1/invoices",
        data=_stripe_form(fields, args.get("metadata")),
        use_bearer=True,
    )


async def _stripe_create_refund(c: McpCallContext, args: dict[str, Any]) -> Any:
    fields: dict[str, Any] = {
        "payment_intent": args.get("payment_intent"),
        "charge": args.get("charge"),
        "amount": args.get("amount"),
        "reason": args.get("reason"),
    }
    return await c.api_json("POST", "/v1/refunds", data=_stripe_form(fields), use_bearer=True)


async def _stripe_retrieve_balance(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json("GET", "/v1/balance", use_bearer=True)


async def _stripe_balance_resource(c: McpCallContext) -> str:
    bal = await c.api_json("GET", "/v1/balance", use_bearer=True)
    acct = await c.api_json("GET", "/v1/account", use_bearer=True)
    return _json_str({"account": acct, "balance": bal})


STRIPE_SPEC = McpServerSpec(
    provider="stripe",
    server_name="stripe-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://docs.stripe.com/mcp (@stripe/agent-toolkit)",
    official_notes=(
        "Matches official @stripe/agent-toolkit tool names and parameters against the local "
        "Stripe test-mode REST API (/v1/*)."
    ),
    instructions="Use Stripe MCP tools to manage customers, products, prices, payments, invoices, and refunds.",
    tools=[
        McpTool(
            name="list_customers",
            description="List Stripe customers with optional email filter and cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Number of customers to return (1-100)."},
                    "email": {"type": "string", "description": "Exact customer email filter."},
                    "starting_after": {"type": "string", "description": "Cursor customer ID for pagination."},
                },
            },
            handler=_stripe_list_customers,
        ),
        McpTool(
            name="create_customer",
            description="Create a new Stripe customer.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Customer full name or company name."},
                    "email": {"type": "string", "description": "Customer email address."},
                    "description": {"type": "string", "description": "Optional customer description."},
                    "phone": {"type": "string", "description": "Optional phone number."},
                    "metadata": {"type": "object", "description": "Optional string key-value metadata."},
                },
                "required": ["name"],
            },
            handler=_stripe_create_customer,
        ),
        McpTool(
            name="list_products",
            description="List Stripe catalog products.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of products (1-100)."},
                    "active": {"type": "boolean", "description": "Filter by active status."},
                    "starting_after": {"type": "string", "description": "Cursor product ID."},
                },
            },
            handler=_stripe_list_products,
        ),
        McpTool(
            name="create_product",
            description="Create a new Stripe product.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Product name."},
                    "description": {"type": "string", "description": "Product description."},
                    "active": {"type": "boolean", "description": "Whether the product is active."},
                    "metadata": {"type": "object", "description": "Optional string metadata."},
                },
                "required": ["name"],
            },
            handler=_stripe_create_product,
        ),
        McpTool(
            name="list_prices",
            description="List Stripe prices, optionally filtered by product.",
            input_schema={
                "type": "object",
                "properties": {
                    "product": {"type": "string", "description": "Filter by Stripe product ID."},
                    "limit": {"type": "integer", "description": "Maximum number of prices (1-100)."},
                    "active": {"type": "boolean", "description": "Filter by active status."},
                    "starting_after": {"type": "string", "description": "Cursor price ID."},
                },
            },
            handler=_stripe_list_prices,
        ),
        McpTool(
            name="create_price",
            description="Create a new price for an existing Stripe product.",
            input_schema={
                "type": "object",
                "properties": {
                    "product": {"type": "string", "description": "Stripe product ID (prod_...)."},
                    "unit_amount": {
                        "type": "integer",
                        "description": "Price amount in smallest currency unit.",
                    },
                    "currency": {
                        "type": "string",
                        "description": "3-letter ISO currency code (default usd).",
                    },
                    "recurring_interval": {
                        "type": "string",
                        "enum": ["day", "week", "month", "year"],
                        "description": "Optional billing interval for recurring prices.",
                    },
                },
                "required": ["product", "unit_amount"],
            },
            handler=_stripe_create_price,
        ),
        McpTool(
            name="list_payment_intents",
            description="List Stripe PaymentIntents, optionally filtered by customer.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer": {"type": "string", "description": "Filter by customer ID (cus_...)."},
                    "limit": {"type": "integer", "description": "Maximum number of intents (1-100)."},
                    "starting_after": {"type": "string", "description": "Cursor PaymentIntent ID."},
                },
            },
            handler=_stripe_list_payment_intents,
        ),
        McpTool(
            name="create_payment_intent",
            description="Create a Stripe PaymentIntent (optionally confirming immediately with a payment method).",
            input_schema={
                "type": "object",
                "properties": {
                    "amount": {
                        "type": "integer",
                        "description": "Amount in smallest currency unit (e.g. cents).",
                    },
                    "currency": {"type": "string", "description": "3-letter currency code (default usd)."},
                    "customer": {"type": "string", "description": "Optional customer ID."},
                    "description": {"type": "string", "description": "Optional payment description."},
                    "payment_method": {
                        "type": "string",
                        "description": "Optional payment method ID or pm_card_visa.",
                    },
                    "confirm": {"type": "boolean", "description": "Whether to confirm immediately."},
                    "metadata": {"type": "object", "description": "Optional string metadata."},
                },
                "required": ["amount"],
            },
            handler=_stripe_create_payment_intent,
        ),
        McpTool(
            name="list_invoices",
            description="List Stripe invoices, optionally filtered by customer or status.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer": {"type": "string", "description": "Filter by customer ID."},
                    "status": {
                        "type": "string",
                        "enum": ["draft", "open", "paid", "uncollectible", "void"],
                        "description": "Filter by invoice status.",
                    },
                    "limit": {"type": "integer", "description": "Maximum number of invoices (1-100)."},
                    "starting_after": {"type": "string", "description": "Cursor invoice ID."},
                },
            },
            handler=_stripe_list_invoices,
        ),
        McpTool(
            name="create_invoice",
            description="Create a draft Stripe invoice for a customer.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer": {"type": "string", "description": "Stripe customer ID (cus_...)."},
                    "description": {"type": "string", "description": "Invoice description."},
                    "collection_method": {
                        "type": "string",
                        "enum": ["charge_automatically", "send_invoice"],
                        "description": "How payment will be collected.",
                    },
                    "days_until_due": {
                        "type": "integer",
                        "description": "Days until due (for send_invoice).",
                    },
                    "auto_advance": {
                        "type": "boolean",
                        "description": "Whether Stripe auto-finalizes the draft.",
                    },
                    "metadata": {"type": "object", "description": "Optional string metadata."},
                },
                "required": ["customer"],
            },
            handler=_stripe_create_invoice,
        ),
        McpTool(
            name="create_refund",
            description="Issue a full or partial refund for a PaymentIntent or Charge.",
            input_schema={
                "type": "object",
                "properties": {
                    "payment_intent": {
                        "type": "string",
                        "description": "PaymentIntent ID (pi_...) to refund.",
                    },
                    "charge": {"type": "string", "description": "Charge ID (ch_...) to refund."},
                    "amount": {"type": "integer", "description": "Optional partial refund amount in cents."},
                    "reason": {
                        "type": "string",
                        "enum": ["duplicate", "fraudulent", "requested_by_customer"],
                        "description": "Optional refund reason.",
                    },
                },
            },
            handler=_stripe_create_refund,
        ),
        McpTool(
            name="retrieve_balance",
            description="Retrieve the current Stripe merchant available and pending balances.",
            input_schema={"type": "object", "properties": {}},
            handler=_stripe_retrieve_balance,
        ),
    ],
    resources=[
        McpResource(
            uri="stripe://account/balance",
            name="Stripe merchant account and balance",
            description="Live Stripe test-mode merchant account profile and available/pending balance.",
            reader=_stripe_balance_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="stripe_revenue_summary",
            description="Summarize Halcyon's Stripe balance, active customers, and recent invoices.",
            arguments=[
                McpPromptArgument(
                    name="customer_email",
                    description="Optional customer email to focus the billing review on.",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                "Call retrieve_balance, list_customers"
                + (f" (email={args['customer_email']})" if args.get("customer_email") else "")
                + ", and list_invoices to produce a concise billing and revenue summary."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 2. Square (official-matched: square-mcp-server)
# ---------------------------------------------------------------------------


async def _square_list_locations(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json("GET", "/v2/locations", use_bearer=True)


async def _square_list_catalog_objects(c: McpCallContext, args: dict[str, Any]) -> Any:
    types = args.get("types")
    if isinstance(types, list):
        types = ",".join(str(t) for t in types)
    return await c.api_json(
        "GET",
        "/v2/catalog/list",
        params={"types": types, "cursor": args.get("cursor")},
        use_bearer=True,
    )


async def _square_get_catalog_object(c: McpCallContext, args: dict[str, Any]) -> Any:
    obj_id = quote(str(args["object_id"]), safe="")
    params: dict[str, Any] = {}
    if args.get("include_related_objects") is not None:
        params["include_related_objects"] = _bool_str(bool(args["include_related_objects"]))
    return await c.api_json("GET", f"/v2/catalog/object/{obj_id}", params=params, use_bearer=True)


async def _square_search_catalog_objects(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {}
    if args.get("object_types"):
        body["object_types"] = args["object_types"]
    if args.get("keywords"):
        body["query"] = {"text_query": {"keywords": args["keywords"]}}
    if args.get("limit") is not None:
        body["limit"] = args["limit"]
    if args.get("cursor"):
        body["cursor"] = args["cursor"]
    return await c.api_json("POST", "/v2/catalog/search", json_body=body, use_bearer=True)


async def _square_search_catalog_items(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = {
        k: v
        for k, v in {
            "text_filter": args.get("text_filter"),
            "enabled_location_ids": args.get("enabled_location_ids"),
            "stock_levels": args.get("stock_levels"),
            "sort_order": args.get("sort_order"),
            "limit": args.get("limit"),
            "cursor": args.get("cursor"),
        }.items()
        if v is not None
    }
    return await c.api_json("POST", "/v2/catalog/search-catalog-items", json_body=body, use_bearer=True)


async def _square_get_inventory_count(c: McpCallContext, args: dict[str, Any]) -> Any:
    obj_id = quote(str(args["catalog_object_id"]), safe="")
    loc_ids = args.get("location_ids")
    if isinstance(loc_ids, list):
        loc_ids = ",".join(str(x) for x in loc_ids)
    return await c.api_json(
        "GET",
        f"/v2/inventory/{obj_id}",
        params={"location_ids": loc_ids, "cursor": args.get("cursor")},
        use_bearer=True,
    )


async def _square_batch_retrieve_inventory_counts(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = {
        k: v
        for k, v in {
            "catalog_object_ids": args.get("catalog_object_ids"),
            "location_ids": args.get("location_ids"),
            "states": args.get("states"),
            "limit": args.get("limit"),
            "cursor": args.get("cursor"),
        }.items()
        if v is not None
    }
    return await c.api_json("POST", "/v2/inventory/counts/batch-retrieve", json_body=body, use_bearer=True)


async def _square_batch_change_inventory(c: McpCallContext, args: dict[str, Any]) -> Any:
    change_type = str(args.get("change_type", "ADJUSTMENT")).upper()
    occurred_at = args.get("occurred_at") or isoformat_z(c.ctx.clock.now())
    if change_type == "PHYSICAL_COUNT":
        change: dict[str, Any] = {
            "type": "PHYSICAL_COUNT",
            "physical_count": {
                "catalog_object_id": args["catalog_object_id"],
                "location_id": args["location_id"],
                "state": args.get("state", "IN_STOCK"),
                "quantity": str(args["quantity"]),
                "occurred_at": occurred_at,
            },
        }
    else:
        change = {
            "type": "ADJUSTMENT",
            "adjustment": {
                "catalog_object_id": args["catalog_object_id"],
                "location_id": args["location_id"],
                "from_state": args.get("from_state", "IN_STOCK"),
                "to_state": args.get("to_state", "SOLD"),
                "quantity": str(args["quantity"]),
                "occurred_at": occurred_at,
            },
        }
    body = {
        "idempotency_key": args.get("idempotency_key") or str(uuid4()),
        "changes": [change],
    }
    return await c.api_json("POST", "/v2/inventory/changes/batch-create", json_body=body, use_bearer=True)


async def _square_locations_resource(c: McpCallContext) -> str:
    locs = await c.api_json("GET", "/v2/locations", use_bearer=True)
    items = await c.api_json("GET", "/v2/catalog/list", params={"types": "ITEM"}, use_bearer=True)
    return _json_str({"locations": locs.get("locations", []), "catalog_items": items.get("objects", [])})


SQUARE_SPEC = McpServerSpec(
    provider="square",
    server_name="square-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://developer.squareup.com/docs/mcp (square-mcp-server)",
    official_notes=(
        "Matches official Square MCP patterns for all emulated Square API domains "
        "(Locations, Catalog, and Inventory). Payments, Customers, Orders, and Invoices "
        "are outside the Square retail inventory emulator subset."
    ),
    instructions="Use Square MCP tools to inspect retail locations, search catalog items, and update inventory.",
    tools=[
        McpTool(
            name="list_locations",
            description="List all Square retail locations for Halcyon.",
            input_schema={"type": "object", "properties": {}},
            handler=_square_list_locations,
        ),
        McpTool(
            name="list_catalog_objects",
            description="List Square catalog objects such as ITEM and ITEM_VARIATION.",
            input_schema={
                "type": "object",
                "properties": {
                    "types": {
                        "type": "string",
                        "description": "Comma-separated object types (e.g. 'ITEM,ITEM_VARIATION').",
                    },
                    "cursor": {"type": "string", "description": "Pagination cursor."},
                },
            },
            handler=_square_list_catalog_objects,
        ),
        McpTool(
            name="get_catalog_object",
            description="Retrieve a single Square catalog item or variation by object ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "object_id": {"type": "string", "description": "Square catalog object ID."},
                    "include_related_objects": {"type": "boolean", "description": "Include related objects."},
                },
                "required": ["object_id"],
            },
            handler=_square_get_catalog_object,
        ),
        McpTool(
            name="search_catalog_objects",
            description="Search Square catalog objects by object types and keywords.",
            input_schema={
                "type": "object",
                "properties": {
                    "object_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Types such as ['ITEM', 'ITEM_VARIATION'].",
                    },
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Keyword search terms.",
                    },
                    "limit": {"type": "integer", "description": "Maximum results to return."},
                    "cursor": {"type": "string", "description": "Pagination cursor."},
                },
            },
            handler=_square_search_catalog_objects,
        ),
        McpTool(
            name="search_catalog_items",
            description="Search Square catalog items by text, SKU, location, or stock level.",
            input_schema={
                "type": "object",
                "properties": {
                    "text_filter": {
                        "type": "string",
                        "description": "Search text or SKU (e.g. 'HAG-AUDIT').",
                    },
                    "enabled_location_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Filter by enabled Square location IDs.",
                    },
                    "stock_levels": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["OUT", "LOW"]},
                        "description": "Filter by stock level ('OUT' or 'LOW').",
                    },
                    "sort_order": {"type": "string", "enum": ["ASC", "DESC"]},
                    "limit": {"type": "integer"},
                    "cursor": {"type": "string"},
                },
            },
            handler=_square_search_catalog_items,
        ),
        McpTool(
            name="get_inventory_count",
            description="Retrieve current inventory counts for a catalog variation across locations.",
            input_schema={
                "type": "object",
                "properties": {
                    "catalog_object_id": {"type": "string", "description": "Item variation ID."},
                    "location_ids": {
                        "type": "string",
                        "description": "Optional comma-separated location IDs.",
                    },
                    "cursor": {"type": "string"},
                },
                "required": ["catalog_object_id"],
            },
            handler=_square_get_inventory_count,
        ),
        McpTool(
            name="batch_retrieve_inventory_counts",
            description="Batch retrieve inventory counts filtered by variations, locations, and states.",
            input_schema={
                "type": "object",
                "properties": {
                    "catalog_object_ids": {"type": "array", "items": {"type": "string"}},
                    "location_ids": {"type": "array", "items": {"type": "string"}},
                    "states": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                    "cursor": {"type": "string"},
                },
            },
            handler=_square_batch_retrieve_inventory_counts,
        ),
        McpTool(
            name="batch_change_inventory",
            description="Apply an inventory adjustment or physical count to a variation at a location.",
            input_schema={
                "type": "object",
                "properties": {
                    "catalog_object_id": {"type": "string", "description": "Item variation ID."},
                    "location_id": {"type": "string", "description": "Square location ID."},
                    "quantity": {"type": "string", "description": "Decimal string quantity (e.g. '2')."},
                    "change_type": {
                        "type": "string",
                        "enum": ["ADJUSTMENT", "PHYSICAL_COUNT"],
                        "description": "Type of inventory change (default ADJUSTMENT).",
                    },
                    "from_state": {
                        "type": "string",
                        "description": "Source state for ADJUSTMENT (default IN_STOCK).",
                    },
                    "to_state": {
                        "type": "string",
                        "description": "Target state for ADJUSTMENT (default SOLD).",
                    },
                    "state": {
                        "type": "string",
                        "description": "Target state for PHYSICAL_COUNT (default IN_STOCK).",
                    },
                    "occurred_at": {"type": "string", "description": "Optional RFC 3339 timestamp."},
                    "idempotency_key": {"type": "string", "description": "Optional unique idempotency key."},
                },
                "required": ["catalog_object_id", "location_id", "quantity"],
            },
            handler=_square_batch_change_inventory,
        ),
    ],
    resources=[
        McpResource(
            uri="square://locations-and-catalog",
            name="Square locations and catalog snapshot",
            description="All Square retail locations and catalog items.",
            reader=_square_locations_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="square_inventory_audit",
            description="Audit stock quantities across Halcyon offices and highlight low or depleted items.",
            arguments=[
                McpPromptArgument(
                    name="sku",
                    description="Optional SKU filter such as HAG-AUDIT.",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                "Call list_locations, search_catalog_items"
                + (f" with text_filter='{args['sku']}'" if args.get("sku") else "")
                + ", and batch_retrieve_inventory_counts to report stock levels by location."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 3. Plaid (official-matched: Plaid MCP)
# ---------------------------------------------------------------------------


def _plaid_headers(c: McpCallContext) -> dict[str, str]:
    creds = c.ctx.provider.credentials
    return {
        "PLAID-CLIENT-ID": str(creds.get("client_id", "plaid-test-client")),
        "PLAID-SECRET": str(creds.get("secret", "plaid-test-secret")),
    }


async def _plaid_create_sandbox_public_token(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "institution_id": args.get("institution_id", "ins_109508"),
        "initial_products": args.get("initial_products") or ["transactions", "investments"],
    }
    if args.get("webhook"):
        body["options"] = {"webhook": args["webhook"]}
    return await c.api_json(
        "POST",
        "/sandbox/public_token/create",
        json_body=body,
        headers=_plaid_headers(c),
    )


async def _plaid_exchange_public_token(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/item/public_token/exchange",
        json_body={"public_token": args["public_token"]},
        headers=_plaid_headers(c),
    )


async def _plaid_get_item(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/item/get",
        json_body={"access_token": args["access_token"]},
        headers=_plaid_headers(c),
    )


async def _plaid_get_accounts(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"access_token": args["access_token"]}
    if args.get("account_ids"):
        body["options"] = {"account_ids": args["account_ids"]}
    return await c.api_json("POST", "/accounts/get", json_body=body, headers=_plaid_headers(c))


async def _plaid_get_balances(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"access_token": args["access_token"]}
    if args.get("account_ids"):
        body["options"] = {"account_ids": args["account_ids"]}
    return await c.api_json("POST", "/accounts/balance/get", json_body=body, headers=_plaid_headers(c))


async def _plaid_get_transactions(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"access_token": args["access_token"]}
    if args.get("cursor") is not None:
        body["cursor"] = args["cursor"]
    if args.get("count") is not None:
        body["count"] = args["count"]
    if args.get("account_id"):
        body["options"] = {"account_id": args["account_id"]}
    return await c.api_json("POST", "/transactions/sync", json_body=body, headers=_plaid_headers(c))


async def _plaid_create_sandbox_transactions(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/sandbox/transactions/create",
        json_body={
            "access_token": args["access_token"],
            "transactions": args["transactions"],
        },
        headers=_plaid_headers(c),
    )


async def _plaid_get_investments_holdings(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {"access_token": args["access_token"]}
    if args.get("account_ids"):
        body["options"] = {"account_ids": args["account_ids"]}
    return await c.api_json("POST", "/investments/holdings/get", json_body=body, headers=_plaid_headers(c))


async def _plaid_get_investments_transactions(c: McpCallContext, args: dict[str, Any]) -> Any:
    options = {
        k: v
        for k, v in {
            "account_ids": args.get("account_ids"),
            "count": args.get("count"),
            "offset": args.get("offset"),
        }.items()
        if v is not None
    }
    body: dict[str, Any] = {
        "access_token": args["access_token"],
        "start_date": args["start_date"],
        "end_date": args["end_date"],
    }
    if options:
        body["options"] = options
    return await c.api_json(
        "POST",
        "/investments/transactions/get",
        json_body=body,
        headers=_plaid_headers(c),
    )


def _plaid_sandbox_guide(c: McpCallContext) -> str:
    return _json_str(
        {
            "provider": "plaid",
            "default_institution_id": "ins_109508",
            "supported_products": ["transactions", "investments"],
            "workflow": [
                "1. create_sandbox_public_token",
                "2. exchange_public_token -> access_token",
                "3. get_accounts / get_balances / get_transactions / get_investments_holdings",
                "4. create_sandbox_transactions -> re-run get_transactions to observe delta",
            ],
            "anchor_date": c.ctx.world.anchor.date().isoformat(),
        }
    )


PLAID_SPEC = McpServerSpec(
    provider="plaid",
    server_name="plaid-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="Plaid MCP (dashboard/sandbox link, accounts, balances, transactions, investments)",
    official_notes=(
        "Matches Plaid MCP sandbox link, item, accounts, balances, transactions sync/creation, "
        "and investments holdings/transactions against local Plaid REST routes. Identity product "
        "is outside the emulated subset."
    ),
    instructions=(
        "Call create_sandbox_public_token and exchange_public_token first to obtain an access_token, "
        "then query accounts, balances, transactions, and investment holdings."
    ),
    tools=[
        McpTool(
            name="create_sandbox_public_token",
            description="Create a Plaid sandbox public_token for an institution and product list.",
            input_schema={
                "type": "object",
                "properties": {
                    "institution_id": {
                        "type": "string",
                        "description": "Institution ID (default 'ins_109508').",
                    },
                    "initial_products": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["transactions", "investments"]},
                        "description": "Products to enable (default ['transactions', 'investments']).",
                    },
                    "webhook": {"type": "string", "description": "Optional webhook URL for updates."},
                },
            },
            handler=_plaid_create_sandbox_public_token,
        ),
        McpTool(
            name="exchange_public_token",
            description="Exchange a single-use Plaid public_token for an Item access_token and item_id.",
            input_schema={
                "type": "object",
                "properties": {
                    "public_token": {
                        "type": "string",
                        "description": "Public token from create_sandbox_public_token.",
                    },
                },
                "required": ["public_token"],
            },
            handler=_plaid_exchange_public_token,
        ),
        McpTool(
            name="get_item",
            description="Retrieve metadata and consent status for a linked Plaid Item.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                },
                "required": ["access_token"],
            },
            handler=_plaid_get_item,
        ),
        McpTool(
            name="get_accounts",
            description="Retrieve checking and brokerage accounts associated with a Plaid Item.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                    "account_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional filter by account IDs.",
                    },
                },
                "required": ["access_token"],
            },
            handler=_plaid_get_accounts,
        ),
        McpTool(
            name="get_balances",
            description="Retrieve live available and current account balances for a Plaid Item.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                    "account_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["access_token"],
            },
            handler=_plaid_get_balances,
        ),
        McpTool(
            name="get_transactions",
            description="Synchronize posted bank transactions using Plaid /transactions/sync cursor pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                    "cursor": {
                        "type": "string",
                        "description": "Sync cursor from previous response (or 'now').",
                    },
                    "count": {"type": "integer", "description": "Page size (1-500, default 100)."},
                    "account_id": {"type": "string", "description": "Optional single account filter."},
                },
                "required": ["access_token"],
            },
            handler=_plaid_get_transactions,
        ),
        McpTool(
            name="create_sandbox_transactions",
            description="Post 1-10 custom sandbox transactions onto an Item's bank account.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                    "transactions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "description": {"type": "string"},
                                "amount": {"type": "number"},
                                "date_transacted": {"type": "string"},
                                "date_posted": {"type": "string"},
                                "account_id": {"type": "string"},
                            },
                            "required": ["description", "amount", "date_transacted", "date_posted"],
                        },
                        "description": "1 to 10 posted transactions to create.",
                    },
                },
                "required": ["access_token", "transactions"],
            },
            handler=_plaid_create_sandbox_transactions,
        ),
        McpTool(
            name="get_investments_holdings",
            description="Retrieve brokerage accounts, equity holdings, cost basis, and securities.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                    "account_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["access_token"],
            },
            handler=_plaid_get_investments_holdings,
        ),
        McpTool(
            name="get_investments_transactions",
            description="Retrieve investment buy/sell transactions over an inclusive date range.",
            input_schema={
                "type": "object",
                "properties": {
                    "access_token": {"type": "string", "description": "Plaid Item access_token."},
                    "start_date": {"type": "string", "description": "Inclusive start date (YYYY-MM-DD)."},
                    "end_date": {"type": "string", "description": "Inclusive end date (YYYY-MM-DD)."},
                    "account_ids": {"type": "array", "items": {"type": "string"}},
                    "count": {"type": "integer"},
                    "offset": {"type": "integer"},
                },
                "required": ["access_token", "start_date", "end_date"],
            },
            handler=_plaid_get_investments_transactions,
        ),
    ],
    resources=[
        McpResource(
            uri="plaid://sandbox/guide",
            name="Plaid sandbox link and products guide",
            description="Supported Plaid sandbox institution, products, and token workflow.",
            reader=_plaid_sandbox_guide,
        ),
    ],
    prompts=[
        McpPrompt(
            name="plaid_cashflow_review",
            description="Link a sandbox bank+brokerage item and summarize cash flow and investment holdings.",
            arguments=[],
            renderer=lambda _c, _args: _prompt_message(
                "Create a sandbox public token for transactions and investments, exchange it for an "
                "access_token, then call get_balances, get_transactions, and get_investments_holdings "
                "to summarize Halcyon's bank cash flow and brokerage portfolio."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 4. Alpaca (official-matched: alpaca-mcp-server)
# ---------------------------------------------------------------------------

_ALPACA_PAPER_HOST = "paper-api.alpaca.markets"
_ALPACA_DATA_HOST = "data.alpaca.markets"


async def _alpaca_get_account_info(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json("GET", "/v2/account", host=_ALPACA_PAPER_HOST, use_bearer=True)


async def _alpaca_get_all_positions(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json("GET", "/v2/positions", host=_ALPACA_PAPER_HOST, use_bearer=True)


async def _alpaca_get_open_position(c: McpCallContext, args: dict[str, Any]) -> Any:
    sym = quote(str(args["symbol_or_asset_id"]).upper(), safe="")
    return await c.api_json("GET", f"/v2/positions/{sym}", host=_ALPACA_PAPER_HOST, use_bearer=True)


async def _alpaca_get_orders(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v2/orders",
        host=_ALPACA_PAPER_HOST,
        params={
            "status": args.get("status"),
            "limit": args.get("limit"),
            "direction": args.get("direction"),
            "symbols": args.get("symbols"),
            "side": args.get("side"),
        },
        use_bearer=True,
    )


async def _alpaca_place_stock_order(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "symbol": str(args["symbol"]).upper(),
        "qty": str(args["qty"]),
        "side": args["side"],
        "type": args.get("type", "market"),
        "time_in_force": args.get("time_in_force", "day"),
    }
    if args.get("limit_price") is not None:
        body["limit_price"] = str(args["limit_price"])
    if args.get("client_order_id"):
        body["client_order_id"] = args["client_order_id"]
    return await c.api_json("POST", "/v2/orders", host=_ALPACA_PAPER_HOST, json_body=body, use_bearer=True)


async def _alpaca_cancel_order_by_id(c: McpCallContext, args: dict[str, Any]) -> Any:
    order_id = quote(str(args["order_id"]), safe="")
    return await c.api_json("DELETE", f"/v2/orders/{order_id}", host=_ALPACA_PAPER_HOST, use_bearer=True)


async def _alpaca_get_stock_latest_quote(c: McpCallContext, args: dict[str, Any]) -> Any:
    sym = quote(str(args["symbol"]).upper(), safe="")
    return await c.api_json(
        "GET",
        f"/v2/stocks/{sym}/quotes/latest",
        host=_ALPACA_DATA_HOST,
        use_bearer=True,
    )


async def _alpaca_get_stock_bars(c: McpCallContext, args: dict[str, Any]) -> Any:
    sym = quote(str(args["symbol"]).upper(), safe="")
    return await c.api_json(
        "GET",
        f"/v2/stocks/{sym}/bars",
        host=_ALPACA_DATA_HOST,
        params={
            "timeframe": args.get("timeframe", "1Day"),
            "start": args.get("start"),
            "end": args.get("end"),
            "limit": args.get("limit"),
            "sort": args.get("sort"),
        },
        use_bearer=True,
    )


async def _alpaca_get_all_assets(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v2/assets",
        host=_ALPACA_PAPER_HOST,
        params={"status": args.get("status"), "asset_class": args.get("asset_class")},
        use_bearer=True,
    )


async def _alpaca_get_portfolio_history(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v2/account/portfolio/history",
        host=_ALPACA_PAPER_HOST,
        params={
            "period": args.get("period", "7D"),
            "timeframe": args.get("timeframe", "1D"),
        },
        use_bearer=True,
    )


async def _alpaca_account_resource(c: McpCallContext) -> str:
    account = await c.api_json("GET", "/v2/account", host=_ALPACA_PAPER_HOST, use_bearer=True)
    positions = await c.api_json("GET", "/v2/positions", host=_ALPACA_PAPER_HOST, use_bearer=True)
    return _json_str({"account": account, "positions": positions})


ALPACA_SPEC = McpServerSpec(
    provider="alpaca",
    server_name="alpaca-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://github.com/alpacahq/alpaca-mcp-server",
    official_notes=(
        "Matches official alpaca-mcp-server tool names and parameters for paper trading "
        "(paper-api.alpaca.markets) and market data (data.alpaca.markets). Market clock "
        "endpoint is outside the emulated subset."
    ),
    instructions="Use Alpaca MCP tools to inspect paper account balances, positions, quotes, bars, and orders.",
    tools=[
        McpTool(
            name="get_account_info",
            description="Retrieve Alpaca paper trading account cash, equity, and buying power.",
            input_schema={"type": "object", "properties": {}},
            handler=_alpaca_get_account_info,
        ),
        McpTool(
            name="get_all_positions",
            description="List all open equity positions in the Alpaca paper account.",
            input_schema={"type": "object", "properties": {}},
            handler=_alpaca_get_all_positions,
        ),
        McpTool(
            name="get_open_position",
            description="Retrieve a single open position by stock symbol or asset ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol_or_asset_id": {
                        "type": "string",
                        "description": "Ticker symbol (e.g. 'AAPL') or asset ID.",
                    },
                },
                "required": ["symbol_or_asset_id"],
            },
            handler=_alpaca_get_open_position,
        ),
        McpTool(
            name="get_orders",
            description="List Alpaca paper orders filtered by status, side, or symbols.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "closed", "all"]},
                    "limit": {"type": "integer", "description": "Max orders to return (1-500)."},
                    "direction": {"type": "string", "enum": ["asc", "desc"]},
                    "symbols": {"type": "string", "description": "Comma-separated ticker symbols."},
                    "side": {"type": "string", "enum": ["buy", "sell"]},
                },
            },
            handler=_alpaca_get_orders,
        ),
        McpTool(
            name="place_stock_order",
            description="Submit a market or limit buy/sell stock order in the Alpaca paper account.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "Ticker symbol (e.g. 'AAPL', 'MSFT', 'HAG').",
                    },
                    "qty": {
                        "type": "string",
                        "description": "Share quantity as a decimal string (e.g. '2').",
                    },
                    "side": {"type": "string", "enum": ["buy", "sell"]},
                    "type": {
                        "type": "string",
                        "enum": ["market", "limit"],
                        "description": "Order type (default market).",
                    },
                    "time_in_force": {
                        "type": "string",
                        "enum": ["day", "gtc"],
                        "description": "Order duration (default day).",
                    },
                    "limit_price": {
                        "type": "string",
                        "description": "Limit price string (required for limit orders).",
                    },
                    "client_order_id": {"type": "string", "description": "Optional unique client order ID."},
                },
                "required": ["symbol", "qty", "side"],
            },
            handler=_alpaca_place_stock_order,
        ),
        McpTool(
            name="cancel_order_by_id",
            description="Cancel an open Alpaca order by its order ID.",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "Alpaca order UUID."},
                },
                "required": ["order_id"],
            },
            handler=_alpaca_cancel_order_by_id,
        ),
        McpTool(
            name="get_stock_latest_quote",
            description="Retrieve the latest bid/ask quote for a symbol from Alpaca Market Data.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol (e.g. 'AAPL', 'HAG001')."},
                },
                "required": ["symbol"],
            },
            handler=_alpaca_get_stock_latest_quote,
        ),
        McpTool(
            name="get_stock_bars",
            description="Retrieve historical OHLCV bars for a symbol from Alpaca Market Data.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol."},
                    "timeframe": {"type": "string", "description": "Bar timeframe (e.g. '1Day', '1Min')."},
                    "start": {
                        "type": "string",
                        "description": "Optional inclusive RFC 3339 or YYYY-MM-DD start.",
                    },
                    "end": {
                        "type": "string",
                        "description": "Optional inclusive RFC 3339 or YYYY-MM-DD end.",
                    },
                    "limit": {"type": "integer", "description": "Maximum number of bars."},
                    "sort": {"type": "string", "enum": ["asc", "desc"]},
                },
                "required": ["symbol"],
            },
            handler=_alpaca_get_stock_bars,
        ),
        McpTool(
            name="get_all_assets",
            description="List tradable synthetic US equities and ETFs on the paper exchange.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Asset status (e.g. 'active')."},
                    "asset_class": {"type": "string", "description": "Asset class (e.g. 'us_equity')."},
                },
            },
            handler=_alpaca_get_all_assets,
        ),
        McpTool(
            name="get_portfolio_history",
            description="Retrieve daily equity valuation and profit/loss history for the paper account.",
            input_schema={
                "type": "object",
                "properties": {
                    "period": {"type": "string", "description": "Lookback period such as '7D' or '1M'."},
                    "timeframe": {"type": "string", "description": "Resolution such as '1D'."},
                },
            },
            handler=_alpaca_get_portfolio_history,
        ),
    ],
    resources=[
        McpResource(
            uri="alpaca://account/snapshot",
            name="Alpaca paper account and positions",
            description="Current Alpaca paper trading account equity, buying power, and open positions.",
            reader=_alpaca_account_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="alpaca_portfolio_check",
            description="Review Alpaca paper buying power, open positions, open orders, and latest quotes.",
            arguments=[
                McpPromptArgument(
                    name="symbol",
                    description="Optional ticker symbol to inspect in detail (default AAPL).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Call get_account_info, get_all_positions, get_orders, and get_stock_latest_quote "
                f"for {args.get('symbol', 'AAPL')} to report portfolio health and available buying power."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 5. Alpha Vantage (official-matched: mcp.alphavantage.co)
# ---------------------------------------------------------------------------


def _av_apikey(c: McpCallContext) -> str:
    return str(c.ctx.setting("API_KEY", c.ctx.provider.credentials.get("apikey", "demo")))


async def _av_global_quote(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/query",
        params={"function": "GLOBAL_QUOTE", "symbol": str(args["symbol"]).upper(), "apikey": _av_apikey(c)},
    )


async def _av_time_series_daily(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/query",
        params={
            "function": "TIME_SERIES_DAILY",
            "symbol": str(args["symbol"]).upper(),
            "outputsize": args.get("outputsize", "compact"),
            "apikey": _av_apikey(c),
        },
    )


async def _av_time_series_daily_adjusted(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/query",
        params={
            "function": "TIME_SERIES_DAILY_ADJUSTED",
            "symbol": str(args["symbol"]).upper(),
            "outputsize": args.get("outputsize", "compact"),
            "apikey": _av_apikey(c),
        },
    )


async def _av_symbol_search(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/query",
        params={"function": "SYMBOL_SEARCH", "keywords": args["keywords"], "apikey": _av_apikey(c)},
    )


async def _av_currency_exchange_rate(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/query",
        params={
            "function": "CURRENCY_EXCHANGE_RATE",
            "from_currency": str(args["from_currency"]).upper(),
            "to_currency": str(args["to_currency"]).upper(),
            "apikey": _av_apikey(c),
        },
    )


async def _av_set_simulated_price(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/_emulator/actions/set_price",
        json_body={"symbol": str(args["symbol"]).upper(), "price": str(args["price"])},
    )


async def _av_listings_resource(c: McpCallContext) -> str:
    matches = await c.api_json(
        "GET",
        "/query",
        params={"function": "SYMBOL_SEARCH", "keywords": "HAG", "apikey": _av_apikey(c)},
    )
    fx = await c.api_json(
        "GET",
        "/query",
        params={
            "function": "CURRENCY_EXCHANGE_RATE",
            "from_currency": "USD",
            "to_currency": "CAD",
            "apikey": _av_apikey(c),
        },
    )
    return _json_str({"listings": matches, "usd_cad": fx})


ALPHAVANTAGE_SPEC = McpServerSpec(
    provider="alphavantage",
    server_name="alphavantage-mcp",
    server_version="1.0.0",
    matches_official=True,
    official_status="official-matched",
    official_reference="https://mcp.alphavantage.co (Alpha Vantage MCP)",
    official_notes=(
        "Matches Alpha Vantage MCP query tool names for all emulated query functions "
        "(GLOBAL_QUOTE, TIME_SERIES_DAILY, TIME_SERIES_DAILY_ADJUSTED, SYMBOL_SEARCH, "
        "CURRENCY_EXCHANGE_RATE) plus the local set_price simulation control action. "
        "TIME_SERIES_INTRADAY and OVERVIEW are outside the emulated subset."
    ),
    instructions="Use Alpha Vantage MCP tools to search Halcyon symbols, inspect quotes, daily series, and FX rates.",
    tools=[
        McpTool(
            name="global_quote",
            description="Retrieve the latest OHLC quote, volume, and change for a synthetic symbol.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "Ticker symbol (e.g. 'HAG', 'HAG001', 'HAG001.TRT').",
                    },
                },
                "required": ["symbol"],
            },
            handler=_av_global_quote,
        ),
        McpTool(
            name="time_series_daily",
            description="Retrieve daily OHLCV time series for a synthetic symbol.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol."},
                    "outputsize": {
                        "type": "string",
                        "enum": ["compact", "full"],
                        "description": "'compact' (100 weekdays) or 'full' (252 weekdays).",
                    },
                },
                "required": ["symbol"],
            },
            handler=_av_time_series_daily,
        ),
        McpTool(
            name="time_series_daily_adjusted",
            description="Retrieve daily adjusted OHLCV time series with dividend and split fields.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol."},
                    "outputsize": {"type": "string", "enum": ["compact", "full"]},
                },
                "required": ["symbol"],
            },
            handler=_av_time_series_daily_adjusted,
        ),
        McpTool(
            name="symbol_search",
            description="Search synthetic listings by ticker prefix or issuer name.",
            input_schema={
                "type": "object",
                "properties": {
                    "keywords": {"type": "string", "description": "Ticker or company name keywords."},
                },
                "required": ["keywords"],
            },
            handler=_av_symbol_search,
        ),
        McpTool(
            name="currency_exchange_rate",
            description="Retrieve the synthetic FX exchange rate between USD, CAD, EUR, and GBP.",
            input_schema={
                "type": "object",
                "properties": {
                    "from_currency": {
                        "type": "string",
                        "description": "Source currency (USD, CAD, EUR, GBP).",
                    },
                    "to_currency": {"type": "string", "description": "Target currency (USD, CAD, EUR, GBP)."},
                },
                "required": ["from_currency", "to_currency"],
            },
            handler=_av_currency_exchange_rate,
        ),
        McpTool(
            name="set_simulated_price",
            description="Update a synthetic listing's latest closing price via the emulator control action.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol to update (e.g. 'HAG001')."},
                    "price": {"type": "string", "description": "New closing price (e.g. '110.2500')."},
                },
                "required": ["symbol", "price"],
            },
            handler=_av_set_simulated_price,
        ),
    ],
    resources=[
        McpResource(
            uri="alphavantage://market/listings",
            name="Alpha Vantage Halcyon listings and FX",
            description="Sample Halcyon listings and USD/CAD exchange rate.",
            reader=_av_listings_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="alphavantage_market_brief",
            description="Compile a market brief with latest quote, daily history, and FX rate.",
            arguments=[
                McpPromptArgument(
                    name="symbol",
                    description="Ticker symbol to summarize (default HAG001).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Call global_quote and time_series_daily for {args.get('symbol', 'HAG001')} and "
                "currency_exchange_rate for USD to CAD to write a brief market snapshot."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 6. Xero (official-local-mirror: @xeroapi/xero-mcp-server@0.0.17)
# ---------------------------------------------------------------------------

_XERO_API_HOST = "api.xero.com"


async def _xero_headers(c: McpCallContext, tenant_id: str | None = None) -> dict[str, str]:
    tok = await c.bearer_token(host=_XERO_API_HOST)
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    if tenant_id:
        headers["xero-tenant-id"] = tenant_id
        return headers
    conns = await c.api_json("GET", "/connections", host=_XERO_API_HOST, headers=headers)
    if isinstance(conns, list) and conns:
        headers["xero-tenant-id"] = str(conns[0]["tenantId"])
    return headers


async def _xero_list_organisation_details(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json("GET", "/api.xro/2.0/Organisation", host=_XERO_API_HOST, headers=headers)


async def _xero_list_contacts(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Contacts",
        host=_XERO_API_HOST,
        params={
            "page": args.get("page"),
            "searchTerm": args.get("searchTerm"),
            "where": args.get("where"),
        },
        headers=headers,
    )


async def _xero_create_contact(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    contact: dict[str, Any] = {"Name": args["name"]}
    if args.get("firstName"):
        contact["FirstName"] = args["firstName"]
    if args.get("lastName"):
        contact["LastName"] = args["lastName"]
    if args.get("email"):
        contact["EmailAddress"] = args["email"]
    if args.get("phone"):
        contact["Phones"] = [{"PhoneType": "DEFAULT", "PhoneNumber": str(args["phone"])}]
    return await c.api_json(
        "POST",
        "/api.xro/2.0/Contacts",
        host=_XERO_API_HOST,
        json_body={"Contacts": [contact]},
        headers=headers,
    )


async def _xero_list_accounts(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Accounts",
        host=_XERO_API_HOST,
        params={"where": args.get("where"), "order": args.get("order")},
        headers=headers,
    )


async def _xero_list_invoices(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    statuses = args.get("statuses")
    if isinstance(statuses, list):
        statuses = ",".join(str(s) for s in statuses)
    contact_ids = args.get("contactIds")
    if isinstance(contact_ids, list):
        contact_ids = ",".join(str(cid) for cid in contact_ids)
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Invoices",
        host=_XERO_API_HOST,
        params={
            "page": args.get("page"),
            "Statuses": statuses,
            "ContactIDs": contact_ids,
            "where": args.get("where"),
        },
        headers=headers,
    )


async def _xero_create_invoice(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    lines = []
    for item in args["lineItems"]:
        line: dict[str, Any] = {
            "Description": item["description"],
            "Quantity": item.get("quantity", 1),
            "UnitAmount": item["unitAmount"],
            "AccountCode": str(item.get("accountCode", "4000")),
        }
        if item.get("taxType"):
            line["TaxType"] = item["taxType"]
        lines.append(line)
    invoice: dict[str, Any] = {
        "Type": args.get("type", "ACCREC"),
        "Contact": {"ContactID": args["contactId"]},
        "LineItems": lines,
        "Status": args.get("status", "DRAFT"),
    }
    if args.get("reference"):
        invoice["Reference"] = args["reference"]
    if args.get("dueDate"):
        invoice["DueDateString"] = args["dueDate"]
    return await c.api_json(
        "POST",
        "/api.xro/2.0/Invoices",
        host=_XERO_API_HOST,
        json_body={"Invoices": [invoice]},
        headers=headers,
    )


async def _xero_list_items(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Items",
        host=_XERO_API_HOST,
        params={"where": args.get("where"), "order": args.get("order")},
        headers=headers,
    )


async def _xero_list_payments(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Payments",
        host=_XERO_API_HOST,
        params={"page": args.get("page"), "where": args.get("where")},
        headers=headers,
    )


async def _xero_list_profit_and_loss(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Reports/ProfitAndLoss",
        host=_XERO_API_HOST,
        params={
            "fromDate": args.get("fromDate"),
            "toDate": args.get("toDate"),
            "periods": args.get("periods"),
            "timeframe": args.get("timeframe"),
        },
        headers=headers,
    )


async def _xero_list_quotes(c: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _xero_headers(c, args.get("tenantId"))
    return await c.api_json(
        "GET",
        "/api.xro/2.0/Quotes",
        host=_XERO_API_HOST,
        params={
            "page": args.get("page"),
            "Status": args.get("status"),
            "ContactID": args.get("contactId"),
        },
        headers=headers,
    )


async def _xero_org_resource(c: McpCallContext) -> str:
    headers = await _xero_headers(c)
    org = await c.api_json("GET", "/api.xro/2.0/Organisation", host=_XERO_API_HOST, headers=headers)
    return _json_str(org)


XERO_SPEC = McpServerSpec(
    provider="xero",
    server_name="xero-mcp-server",
    server_version="0.0.17",
    matches_official=True,
    official_status="official-local-mirror",
    official_reference="https://github.com/XeroAPI/xero-mcp-server (@xeroapi/xero-mcp-server@0.0.17)",
    official_notes=(
        "Native Python mirror of @xeroapi/xero-mcp-server@0.0.17 hyphenated tool names and "
        "schemas backed directly by Xero Accounting API 2.0. The pinned upstream Node MCP "
        "server container is also packaged in docker/mcp/xero."
    ),
    instructions="Use Xero MCP tools to inspect organisation details, contacts, chart of accounts, invoices, and reports.",
    tools=[
        McpTool(
            name="list-organisation-details",
            description="Retrieve Xero organisation profile details for the connected tenant.",
            input_schema={
                "type": "object",
                "properties": {"tenantId": {"type": "string", "description": "Optional Xero tenant UUID."}},
            },
            handler=_xero_list_organisation_details,
        ),
        McpTool(
            name="list-contacts",
            description="List Xero contacts with optional page, searchTerm, or where filter.",
            input_schema={
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "searchTerm": {"type": "string"},
                    "where": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_contacts,
        ),
        McpTool(
            name="create-contact",
            description="Create a new Xero customer or supplier contact.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Contact organisation or display name."},
                    "firstName": {"type": "string"},
                    "lastName": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
                "required": ["name"],
            },
            handler=_xero_create_contact,
        ),
        McpTool(
            name="list-accounts",
            description="List the Xero chart of accounts.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "order": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_accounts,
        ),
        McpTool(
            name="list-invoices",
            description="List Xero sales invoices (ACCREC) and bills (ACCPAY).",
            input_schema={
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "statuses": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Filter statuses such as ['AUTHORISED', 'PAID'].",
                    },
                    "contactIds": {"type": "array", "items": {"type": "string"}},
                    "where": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_invoices,
        ),
        McpTool(
            name="create-invoice",
            description="Create a Xero sales invoice (ACCREC) or bill (ACCPAY).",
            input_schema={
                "type": "object",
                "properties": {
                    "contactId": {"type": "string", "description": "Xero ContactID UUID."},
                    "type": {
                        "type": "string",
                        "enum": ["ACCREC", "ACCPAY"],
                        "description": "Invoice type (default ACCREC).",
                    },
                    "lineItems": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "description": {"type": "string"},
                                "quantity": {"type": "number"},
                                "unitAmount": {"type": "number"},
                                "accountCode": {"type": "string"},
                                "taxType": {"type": "string"},
                            },
                            "required": ["description", "unitAmount"],
                        },
                    },
                    "reference": {"type": "string"},
                    "dueDate": {"type": "string", "description": "Due date (YYYY-MM-DD)."},
                    "status": {"type": "string", "enum": ["DRAFT", "SUBMITTED", "AUTHORISED"]},
                    "tenantId": {"type": "string"},
                },
                "required": ["contactId", "lineItems"],
            },
            handler=_xero_create_invoice,
        ),
        McpTool(
            name="list-items",
            description="List Xero catalog service/product items.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "order": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_items,
        ),
        McpTool(
            name="list-payments",
            description="List Xero invoice and bill payments.",
            input_schema={
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "where": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_payments,
        ),
        McpTool(
            name="list-profit-and-loss",
            description="Run the Xero accrual Profit and Loss report.",
            input_schema={
                "type": "object",
                "properties": {
                    "fromDate": {"type": "string", "description": "Start date (YYYY-MM-DD)."},
                    "toDate": {"type": "string", "description": "End date (YYYY-MM-DD)."},
                    "periods": {"type": "integer"},
                    "timeframe": {"type": "string", "enum": ["MONTH", "QUARTER", "YEAR"]},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_profit_and_loss,
        ),
        McpTool(
            name="list-quotes",
            description="List Xero sales quotes.",
            input_schema={
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "status": {"type": "string"},
                    "contactId": {"type": "string"},
                    "tenantId": {"type": "string"},
                },
            },
            handler=_xero_list_quotes,
        ),
    ],
    resources=[
        McpResource(
            uri="xero://organisation/details",
            name="Xero organisation profile",
            description="Connected Xero tenant organisation metadata.",
            reader=_xero_org_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="xero_month_end_close",
            description="Review Xero organisation details, authorised invoices, payments, and P&L.",
            arguments=[],
            renderer=lambda _c, _args: _prompt_message(
                "Call list-organisation-details, list-invoices (statuses=['AUTHORISED']), "
                "list-payments, and list-profit-and-loss to summarize month-end receivables and net income."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 7. QuickBooks Online (custom-full)
# ---------------------------------------------------------------------------

_QBO_HOST = "quickbooks.api.intuit.com"
_QBO_HEADERS = {"Accept": "application/json"}


def _qbo_realm(c: McpCallContext) -> str:
    return str(c.ctx.provider.credentials.get("realm_id", "9341569385067351"))


async def _qbo_query(c: McpCallContext, sql: str) -> Any:
    realm_id = _qbo_realm(c)
    return await c.api_json(
        "GET",
        f"/v3/company/{realm_id}/query",
        host=_QBO_HOST,
        params={"query": sql},
        headers=_QBO_HEADERS,
        use_bearer=True,
    )


def _qbo_list_sql(entity: str, args: dict[str, Any]) -> str:
    parts = [f"SELECT * FROM {entity}"]
    if where := args.get("where"):
        parts.append(f"WHERE {where}")
    start_pos = int(args.get("start_position", 1))
    max_results = int(args.get("max_results", 50))
    parts.append(f"STARTPOSITION {start_pos} MAXRESULTS {max_results}")
    return " ".join(parts)


async def _qbo_get_company_info(c: McpCallContext, _args: dict[str, Any]) -> Any:
    realm_id = _qbo_realm(c)
    return await c.api_json(
        "GET",
        f"/v3/company/{realm_id}/companyinfo/{realm_id}",
        host=_QBO_HOST,
        headers=_QBO_HEADERS,
        use_bearer=True,
    )


async def _qbo_query_entities(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await _qbo_query(c, str(args["query"]))


async def _qbo_list_customers(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await _qbo_query(c, _qbo_list_sql("Customer", args))


async def _qbo_create_customer(c: McpCallContext, args: dict[str, Any]) -> Any:
    realm_id = _qbo_realm(c)
    body: dict[str, Any] = {"DisplayName": args["display_name"]}
    if args.get("company_name"):
        body["CompanyName"] = args["company_name"]
    if args.get("given_name"):
        body["GivenName"] = args["given_name"]
    if args.get("family_name"):
        body["FamilyName"] = args["family_name"]
    if args.get("email"):
        body["PrimaryEmailAddr"] = {"Address": args["email"]}
    if args.get("phone"):
        body["PrimaryPhone"] = {"FreeFormNumber": str(args["phone"])}
    return await c.api_json(
        "POST",
        f"/v3/company/{realm_id}/customer",
        host=_QBO_HOST,
        json_body=body,
        headers=_QBO_HEADERS,
        use_bearer=True,
    )


async def _qbo_list_invoices(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await _qbo_query(c, _qbo_list_sql("Invoice", args))


async def _qbo_create_invoice(c: McpCallContext, args: dict[str, Any]) -> Any:
    realm_id = _qbo_realm(c)
    lines = []
    for item in args["line_items"]:
        qty = float(item.get("qty", 1))
        unit_price = float(item.get("unit_price", item["amount"]))
        detail: dict[str, Any] = {
            "ItemRef": {"value": str(item.get("item_id", "1"))},
            "Qty": qty,
            "UnitPrice": unit_price,
        }
        line: dict[str, Any] = {
            "Amount": float(item["amount"]),
            "DetailType": "SalesItemLineDetail",
            "SalesItemLineDetail": detail,
        }
        if item.get("description"):
            line["Description"] = item["description"]
        lines.append(line)
    body: dict[str, Any] = {
        "CustomerRef": {"value": str(args["customer_id"])},
        "Line": lines,
    }
    if args.get("doc_number"):
        body["DocNumber"] = args["doc_number"]
    if args.get("due_date"):
        body["DueDate"] = args["due_date"]
    if args.get("txn_date"):
        body["TxnDate"] = args["txn_date"]
    return await c.api_json(
        "POST",
        f"/v3/company/{realm_id}/invoice",
        host=_QBO_HOST,
        json_body=body,
        headers=_QBO_HEADERS,
        use_bearer=True,
    )


async def _qbo_list_accounts(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await _qbo_query(c, _qbo_list_sql("Account", args))


async def _qbo_list_vendors(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await _qbo_query(c, _qbo_list_sql("Vendor", args))


async def _qbo_list_bills(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await _qbo_query(c, _qbo_list_sql("Bill", args))


async def _qbo_get_profit_and_loss(c: McpCallContext, args: dict[str, Any]) -> Any:
    realm_id = _qbo_realm(c)
    return await c.api_json(
        "GET",
        f"/v3/company/{realm_id}/reports/ProfitAndLoss",
        host=_QBO_HOST,
        params={
            "start_date": args.get("start_date"),
            "end_date": args.get("end_date"),
            "accounting_method": args.get("accounting_method"),
            "summarize_column_by": args.get("summarize_column_by"),
        },
        headers=_QBO_HEADERS,
        use_bearer=True,
    )


async def _qbo_company_resource(c: McpCallContext) -> str:
    return _json_str(await _qbo_get_company_info(c, {}))


QUICKBOOKS_SPEC = McpServerSpec(
    provider="quickbooks",
    server_name="quickbooks-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by the QuickBooks Online Accounting API v3 "
        "(CompanyInfo, Query Language, Customer/Invoice CRUD, Accounts, Vendors, Bills, and Reports)."
    ),
    instructions="Use QuickBooks Online MCP tools to query accounting entities, create customers/invoices, and run P&L reports.",
    tools=[
        McpTool(
            name="get_company_info",
            description="Retrieve QuickBooks Online CompanyInfo for Halcyon Advisory Group.",
            input_schema={"type": "object", "properties": {}},
            handler=_qbo_get_company_info,
        ),
        McpTool(
            name="query_entities",
            description="Execute a QuickBooks Online SQL query (e.g. SELECT * FROM Customer MAXRESULTS 20).",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "QBO SQL query string."}},
                "required": ["query"],
            },
            handler=_qbo_query_entities,
        ),
        McpTool(
            name="list_customers",
            description="List QuickBooks Online customers with optional WHERE clause and pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string", "description": "Optional QBO WHERE filter."},
                    "start_position": {"type": "integer", "description": "1-based start position."},
                    "max_results": {"type": "integer", "description": "Maximum rows (1-1000)."},
                },
            },
            handler=_qbo_list_customers,
        ),
        McpTool(
            name="create_customer",
            description="Create a new QuickBooks Online customer.",
            input_schema={
                "type": "object",
                "properties": {
                    "display_name": {"type": "string", "description": "Unique customer DisplayName."},
                    "company_name": {"type": "string"},
                    "given_name": {"type": "string"},
                    "family_name": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                },
                "required": ["display_name"],
            },
            handler=_qbo_create_customer,
        ),
        McpTool(
            name="list_invoices",
            description="List QuickBooks Online invoices.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "start_position": {"type": "integer"},
                    "max_results": {"type": "integer"},
                },
            },
            handler=_qbo_list_invoices,
        ),
        McpTool(
            name="create_invoice",
            description="Create a QuickBooks Online invoice for a customer with sales line items.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "string", "description": "QBO Customer Id (e.g. '1')."},
                    "line_items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "amount": {"type": "number"},
                                "description": {"type": "string"},
                                "item_id": {"type": "string", "description": "QBO Item Id (default '1')."},
                                "qty": {"type": "number"},
                                "unit_price": {"type": "number"},
                            },
                            "required": ["amount"],
                        },
                    },
                    "doc_number": {"type": "string"},
                    "txn_date": {"type": "string"},
                    "due_date": {"type": "string"},
                },
                "required": ["customer_id", "line_items"],
            },
            handler=_qbo_create_invoice,
        ),
        McpTool(
            name="list_accounts",
            description="List the QuickBooks Online chart of accounts.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "start_position": {"type": "integer"},
                    "max_results": {"type": "integer"},
                },
            },
            handler=_qbo_list_accounts,
        ),
        McpTool(
            name="list_vendors",
            description="List QuickBooks Online vendors.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "start_position": {"type": "integer"},
                    "max_results": {"type": "integer"},
                },
            },
            handler=_qbo_list_vendors,
        ),
        McpTool(
            name="list_bills",
            description="List QuickBooks Online vendor bills.",
            input_schema={
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "start_position": {"type": "integer"},
                    "max_results": {"type": "integer"},
                },
            },
            handler=_qbo_list_bills,
        ),
        McpTool(
            name="get_profit_and_loss",
            description="Run the QuickBooks Online ProfitAndLoss report.",
            input_schema={
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "Start date (YYYY-MM-DD)."},
                    "end_date": {"type": "string", "description": "End date (YYYY-MM-DD)."},
                    "accounting_method": {"type": "string", "enum": ["Accrual", "Cash"]},
                    "summarize_column_by": {
                        "type": "string",
                        "enum": ["Total", "Month", "Quarter", "Customer", "Class", "Vendor"],
                    },
                },
            },
            handler=_qbo_get_profit_and_loss,
        ),
    ],
    resources=[
        McpResource(
            uri="quickbooks://company/info",
            name="QuickBooks Online CompanyInfo",
            description="Live QuickBooks Online CompanyInfo record for Halcyon Advisory Group.",
            reader=_qbo_company_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="quickbooks_ar_ap_review",
            description="Summarize QuickBooks Online open receivables, vendor bills, and P&L performance.",
            arguments=[],
            renderer=lambda _c, _args: _prompt_message(
                "Call get_company_info, list_invoices, list_bills, and get_profit_and_loss to produce "
                "an accounts receivable, accounts payable, and profitability summary."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 8. Wise Platform (custom-full)
# ---------------------------------------------------------------------------


def _wise_user(c: McpCallContext) -> str:
    return c.user or str(c.ctx.provider.credentials.get("user", "p001"))


async def _wise_list_profiles(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json("GET", "/2026Q4/profiles", use_bearer=True, user=_wise_user(c), app_only=False)


async def _wise_list_balances(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = int(args["profile_id"])
    return await c.api_json(
        "GET",
        f"/2026Q4/profiles/{pid}/balances",
        params={"types": args.get("types", "STANDARD")},
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )


async def _wise_get_exchange_rate(c: McpCallContext, args: dict[str, Any]) -> Any:
    # Wise emulator computes authoritative FX rates via illustrative quotes on POST /2026Q4/quotes.
    src = str(args["source_currency"]).upper()
    tgt = str(args["target_currency"]).upper()
    amount = float(args.get("source_amount", 100.0))
    quote_res = await c.api_json(
        "POST",
        "/2026Q4/quotes",
        json_body={"sourceCurrency": src, "targetCurrency": tgt, "sourceAmount": amount},
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )
    return {
        "sourceCurrency": src,
        "targetCurrency": tgt,
        "rate": quote_res.get("rate"),
        "sampleSourceAmount": quote_res.get("sourceAmount"),
        "sampleTargetAmount": quote_res.get("targetAmount"),
        "rateType": quote_res.get("rateType"),
        "quote": quote_res,
    }


async def _wise_create_quote(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = int(args["profile_id"])
    body: dict[str, Any] = {
        "sourceCurrency": str(args["source_currency"]).upper(),
        "targetCurrency": str(args["target_currency"]).upper(),
    }
    if args.get("source_amount") is not None:
        body["sourceAmount"] = args["source_amount"]
    if args.get("target_amount") is not None:
        body["targetAmount"] = args["target_amount"]
    if args.get("target_account") is not None:
        body["targetAccount"] = int(args["target_account"])
    return await c.api_json(
        "POST",
        f"/2026Q4/profiles/{pid}/quotes",
        json_body=body,
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )


async def _wise_list_recipients(c: McpCallContext, args: dict[str, Any]) -> Any:
    result = await c.api_json(
        "GET",
        "/2026Q4/accounts",
        params={
            "profileId": args.get("profile_id"),
            "currency": args.get("currency"),
            "size": args.get("size"),
        },
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )
    # Wise returns a top-level "content" list, which McpServer._encode_tool_result would
    # otherwise treat as an already-encoded MCP content block list; serialize to JSON text.
    return _json_str(result)


async def _wise_create_transfer(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "targetAccount": int(args["target_account"]),
        "quoteUuid": args["quote_uuid"],
        "customerTransactionId": args.get("customer_transaction_id") or str(uuid4()),
    }
    if args.get("reference"):
        body["details"] = {"reference": args["reference"]}
    return await c.api_json(
        "POST",
        "/2026Q4/transfers",
        json_body=body,
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )


async def _wise_get_transfer(c: McpCallContext, args: dict[str, Any]) -> Any:
    tid = int(args["transfer_id"])
    return await c.api_json(
        "GET",
        f"/2026Q4/transfers/{tid}",
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )


async def _wise_fund_transfer(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = int(args["profile_id"])
    tid = int(args["transfer_id"])
    return await c.api_json(
        "POST",
        f"/2026Q4/profiles/{pid}/transfers/{tid}/payments",
        json_body={"type": "BALANCE"},
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )


async def _wise_cancel_transfer(c: McpCallContext, args: dict[str, Any]) -> Any:
    tid = int(args["transfer_id"])
    return await c.api_json(
        "PUT",
        f"/2026Q4/transfers/{tid}/cancel",
        use_bearer=True,
        user=_wise_user(c),
        app_only=False,
    )


async def _wise_profiles_resource(c: McpCallContext) -> str:
    profiles = await _wise_list_profiles(c, {})
    balances: list[Any] = []
    if isinstance(profiles, list) and profiles:
        pid = profiles[0]["id"]
        balances = await _wise_list_balances(c, {"profile_id": pid})
    return _json_str({"profiles": profiles, "balances": balances})


WISE_SPEC = McpServerSpec(
    provider="wise",
    server_name="wise-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by Wise Platform quarterly (/2026Q4) "
        "profiles, balances, recipients, FX quotes, and balance-funded transfers."
    ),
    instructions="Use Wise MCP tools to inspect multi-currency balances, quote FX conversions, and create/fund transfers.",
    tools=[
        McpTool(
            name="list_profiles",
            description="List Wise personal profiles accessible to the active employee.",
            input_schema={"type": "object", "properties": {}},
            handler=_wise_list_profiles,
        ),
        McpTool(
            name="list_balances",
            description="List multi-currency Wise balances for a profile.",
            input_schema={
                "type": "object",
                "properties": {
                    "profile_id": {"type": "integer", "description": "Wise profile ID (e.g. 30000001)."},
                    "types": {"type": "string", "description": "Balance type filter (default 'STANDARD')."},
                },
                "required": ["profile_id"],
            },
            handler=_wise_list_balances,
        ),
        McpTool(
            name="get_exchange_rate",
            description="Fetch the live Wise FX rate and fee preview between two currencies.",
            input_schema={
                "type": "object",
                "properties": {
                    "source_currency": {
                        "type": "string",
                        "description": "Source ISO currency (USD, CAD, GBP, EUR).",
                    },
                    "target_currency": {
                        "type": "string",
                        "description": "Target ISO currency (USD, CAD, GBP, EUR).",
                    },
                    "source_amount": {
                        "type": "number",
                        "description": "Optional sample amount (default 100).",
                    },
                },
                "required": ["source_currency", "target_currency"],
            },
            handler=_wise_get_exchange_rate,
        ),
        McpTool(
            name="create_quote",
            description="Create a locked 30-minute FX quote for a Wise profile.",
            input_schema={
                "type": "object",
                "properties": {
                    "profile_id": {"type": "integer", "description": "Wise profile ID."},
                    "source_currency": {"type": "string"},
                    "target_currency": {"type": "string"},
                    "source_amount": {
                        "type": "number",
                        "description": "Source amount (mutually exclusive with target_amount).",
                    },
                    "target_amount": {
                        "type": "number",
                        "description": "Target amount (mutually exclusive with source_amount).",
                    },
                    "target_account": {"type": "integer", "description": "Optional recipient account ID."},
                },
                "required": ["profile_id", "source_currency", "target_currency"],
            },
            handler=_wise_create_quote,
        ),
        McpTool(
            name="list_recipients",
            description="List saved payout recipient accounts for a profile.",
            input_schema={
                "type": "object",
                "properties": {
                    "profile_id": {"type": "integer"},
                    "currency": {"type": "string", "description": "Optional currency filter."},
                    "size": {"type": "integer", "description": "Page size (max 20)."},
                },
            },
            handler=_wise_list_recipients,
        ),
        McpTool(
            name="create_transfer",
            description="Create a Wise cross-currency transfer bound to a quote and recipient.",
            input_schema={
                "type": "object",
                "properties": {
                    "target_account": {"type": "integer", "description": "Recipient account ID."},
                    "quote_uuid": {"type": "string", "description": "Quote UUID from create_quote."},
                    "customer_transaction_id": {
                        "type": "string",
                        "description": "Optional idempotency UUID.",
                    },
                    "reference": {"type": "string", "description": "Optional payment reference note."},
                },
                "required": ["target_account", "quote_uuid"],
            },
            handler=_wise_create_transfer,
        ),
        McpTool(
            name="get_transfer",
            description="Retrieve the current status and details of a Wise transfer.",
            input_schema={
                "type": "object",
                "properties": {
                    "transfer_id": {"type": "integer", "description": "Wise transfer ID."},
                },
                "required": ["transfer_id"],
            },
            handler=_wise_get_transfer,
        ),
        McpTool(
            name="fund_transfer",
            description="Fund a waiting Wise transfer from the profile's source currency balance.",
            input_schema={
                "type": "object",
                "properties": {
                    "profile_id": {"type": "integer", "description": "Wise profile ID."},
                    "transfer_id": {"type": "integer", "description": "Wise transfer ID."},
                },
                "required": ["profile_id", "transfer_id"],
            },
            handler=_wise_fund_transfer,
        ),
        McpTool(
            name="cancel_transfer",
            description="Cancel a waiting or processing Wise transfer (refunding balance debits).",
            input_schema={
                "type": "object",
                "properties": {
                    "transfer_id": {"type": "integer", "description": "Wise transfer ID."},
                },
                "required": ["transfer_id"],
            },
            handler=_wise_cancel_transfer,
        ),
    ],
    resources=[
        McpResource(
            uri="wise://profile/balances",
            name="Wise profile and multi-currency balances",
            description="Active employee's Wise profile and USD/CAD/GBP/EUR standard balances.",
            reader=_wise_profiles_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="wise_cross_border_payout",
            description="Guide a cross-currency Wise payout from balance check through quote and transfer.",
            arguments=[
                McpPromptArgument(
                    name="source_currency", description="Source currency (e.g. USD).", required=False
                ),
                McpPromptArgument(
                    name="target_currency", description="Target currency (e.g. CAD).", required=False
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Call list_profiles, list_balances, list_recipients (currency={args.get('target_currency', 'CAD')}), "
                f"and get_exchange_rate ({args.get('source_currency', 'USD')} -> {args.get('target_currency', 'CAD')}) "
                "to prepare a cross-border payout."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 9. Modern Treasury (custom-full)
# ---------------------------------------------------------------------------


async def _mt_list_internal_accounts(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/internal_accounts",
        params={
            "name": args.get("name"),
            "per_page": args.get("per_page"),
            "after_cursor": args.get("after_cursor"),
        },
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_get_internal_account(c: McpCallContext, args: dict[str, Any]) -> Any:
    aid = quote(str(args["account_id"]), safe="")
    return await c.api_json(
        "GET",
        f"/api/internal_accounts/{aid}",
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_list_counterparties(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/counterparties",
        params={
            "external_id": args.get("external_id"),
            "name": args.get("name"),
            "per_page": args.get("per_page"),
            "after_cursor": args.get("after_cursor"),
        },
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_list_external_accounts(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/external_accounts",
        params={
            "counterparty_id": args.get("counterparty_id"),
            "per_page": args.get("per_page"),
            "after_cursor": args.get("after_cursor"),
        },
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_list_payment_orders(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/payment_orders",
        params={
            "status": args.get("status"),
            "type": args.get("type"),
            "direction": args.get("direction"),
            "originating_account_id": args.get("originating_account_id"),
            "receiving_account_id": args.get("receiving_account_id"),
            "external_id": args.get("external_id"),
            "per_page": args.get("per_page"),
            "after_cursor": args.get("after_cursor"),
        },
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_create_payment_order(c: McpCallContext, args: dict[str, Any]) -> Any:
    body = {
        k: v
        for k, v in {
            "type": args["type"],
            "direction": args["direction"],
            "amount": int(args["amount"]),
            "currency": args.get("currency", "USD"),
            "originating_account_id": args["originating_account_id"],
            "receiving_account_id": args["receiving_account_id"],
            "description": args.get("description"),
            "external_id": args.get("external_id"),
            "effective_date": args.get("effective_date"),
            "metadata": args.get("metadata"),
        }.items()
        if v is not None
    }
    headers: dict[str, str] = {}
    if args.get("idempotency_key"):
        headers["Idempotency-Key"] = str(args["idempotency_key"])
    return await c.api_json(
        "POST",
        "/api/payment_orders",
        json_body=body,
        headers=headers or None,
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_cancel_payment_order(c: McpCallContext, args: dict[str, Any]) -> Any:
    oid = quote(str(args["payment_order_id"]), safe="")
    return await c.api_json(
        "PATCH",
        f"/api/payment_orders/{oid}",
        json_body={"status": "cancelled"},
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_advance_payment_order(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/_emulator/actions/advance_payment",
        json_body={"id": args["payment_order_id"], "status": args["status"]},
    )


async def _mt_list_transactions(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/api/transactions",
        params={
            "internal_account_id": args.get("internal_account_id"),
            "per_page": args.get("per_page"),
            "after_cursor": args.get("after_cursor"),
        },
        use_bearer=True,
        user=None,
        app_only=True,
    )


async def _mt_accounts_resource(c: McpCallContext) -> str:
    return _json_str(await _mt_list_internal_accounts(c, {}))


MODERNTREASURY_SPEC = McpServerSpec(
    provider="moderntreasury",
    server_name="moderntreasury-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by Modern Treasury internal accounts, "
        "counterparties, external accounts, payment orders, transactions, and settlement actions. "
        "Counterparty creation, ledger accounts, and expected payments are outside the emulated subset."
    ),
    instructions="Use Modern Treasury MCP tools to inspect treasury accounts, counterparties, payment orders, and posted transactions.",
    tools=[
        McpTool(
            name="list_internal_accounts",
            description="List Modern Treasury internal cash accounts and their available/ledger balances.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_mt_list_internal_accounts,
        ),
        McpTool(
            name="get_internal_account",
            description="Retrieve one Modern Treasury internal account by ID.",
            input_schema={
                "type": "object",
                "properties": {"account_id": {"type": "string"}},
                "required": ["account_id"],
            },
            handler=_mt_get_internal_account,
        ),
        McpTool(
            name="list_counterparties",
            description="List Modern Treasury counterparties (including linked external accounts).",
            input_schema={
                "type": "object",
                "properties": {
                    "external_id": {"type": "string", "description": "Filter by external ID (e.g. 'c001')."},
                    "name": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_mt_list_counterparties,
        ),
        McpTool(
            name="list_external_accounts",
            description="List verified external bank accounts, optionally filtered by counterparty_id.",
            input_schema={
                "type": "object",
                "properties": {
                    "counterparty_id": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_mt_list_external_accounts,
        ),
        McpTool(
            name="list_payment_orders",
            description="List Modern Treasury payment orders with status, rail, and account filters.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string"},
                    "type": {"type": "string", "enum": ["ach", "wire", "book"]},
                    "direction": {"type": "string", "enum": ["credit", "debit"]},
                    "originating_account_id": {"type": "string"},
                    "receiving_account_id": {"type": "string"},
                    "external_id": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_mt_list_payment_orders,
        ),
        McpTool(
            name="create_payment_order",
            description="Create a pending ACH, wire, or internal book payment order (amount in USD cents).",
            input_schema={
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["ach", "wire", "book"]},
                    "direction": {"type": "string", "enum": ["credit", "debit"]},
                    "amount": {"type": "integer", "description": "Positive integer amount in USD cents."},
                    "originating_account_id": {"type": "string", "description": "Internal account ID."},
                    "receiving_account_id": {
                        "type": "string",
                        "description": "Internal account ID (for book) or external account ID (for ach/wire).",
                    },
                    "currency": {"type": "string", "description": "Currency code (default 'USD')."},
                    "description": {"type": "string"},
                    "external_id": {"type": "string"},
                    "effective_date": {
                        "type": "string",
                        "description": "Optional YYYY-MM-DD effective date.",
                    },
                    "metadata": {"type": "object"},
                    "idempotency_key": {"type": "string"},
                },
                "required": ["type", "direction", "amount", "originating_account_id", "receiving_account_id"],
            },
            handler=_mt_create_payment_order,
        ),
        McpTool(
            name="cancel_payment_order",
            description="Cancel a pending Modern Treasury payment order.",
            input_schema={
                "type": "object",
                "properties": {"payment_order_id": {"type": "string"}},
                "required": ["payment_order_id"],
            },
            handler=_mt_cancel_payment_order,
        ),
        McpTool(
            name="advance_payment_order",
            description="Advance a payment order through processing -> sent -> completed (or failed) to post transactions.",
            input_schema={
                "type": "object",
                "properties": {
                    "payment_order_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["processing", "sent", "completed", "failed"]},
                },
                "required": ["payment_order_id", "status"],
            },
            handler=_mt_advance_payment_order,
        ),
        McpTool(
            name="list_transactions",
            description="List posted bank transactions, optionally filtered by internal_account_id.",
            input_schema={
                "type": "object",
                "properties": {
                    "internal_account_id": {"type": "string"},
                    "per_page": {"type": "integer"},
                    "after_cursor": {"type": "string"},
                },
            },
            handler=_mt_list_transactions,
        ),
    ],
    resources=[
        McpResource(
            uri="moderntreasury://internal-accounts",
            name="Modern Treasury internal cash accounts",
            description="Live Operating and Reserve internal account balances.",
            reader=_mt_accounts_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="moderntreasury_payment_workflow",
            description="Inspect internal accounts, pick a counterparty, create a payment order, and reconcile.",
            arguments=[
                McpPromptArgument(
                    name="external_id", description="Counterparty external ID (e.g. c001).", required=False
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                "Call list_internal_accounts, list_counterparties"
                + (f" (external_id='{args['external_id']}')" if args.get("external_id") else "")
                + ", and list_payment_orders to summarize cash positions and prepare an outbound payment order."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 10. Questrade (custom-full)
# ---------------------------------------------------------------------------

_QT_HOST = "api01.iq.questrade.com"
_QT_SCOPES = ["read_acc", "read_md"]


def _qt_user(c: McpCallContext) -> str:
    return c.user or str(c.ctx.provider.credentials.get("user", "p001"))


async def _qt_list_accounts(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/accounts",
        host=_QT_HOST,
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_get_account_balances(c: McpCallContext, args: dict[str, Any]) -> Any:
    num = quote(str(args["account_number"]), safe="")
    return await c.api_json(
        "GET",
        f"/v1/accounts/{num}/balances",
        host=_QT_HOST,
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_get_account_positions(c: McpCallContext, args: dict[str, Any]) -> Any:
    num = quote(str(args["account_number"]), safe="")
    return await c.api_json(
        "GET",
        f"/v1/accounts/{num}/positions",
        host=_QT_HOST,
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_get_account_activities(c: McpCallContext, args: dict[str, Any]) -> Any:
    num = quote(str(args["account_number"]), safe="")
    now = c.ctx.clock.now()
    start_time = args.get("start_time") or isoformat_z(now - timedelta(days=14))
    end_time = args.get("end_time") or isoformat_z(now + timedelta(seconds=5))
    return await c.api_json(
        "GET",
        f"/v1/accounts/{num}/activities",
        host=_QT_HOST,
        params={"startTime": start_time, "endTime": end_time},
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_search_symbols(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/symbols/search",
        host=_QT_HOST,
        params={"prefix": args["prefix"], "offset": args.get("offset")},
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_get_quote(c: McpCallContext, args: dict[str, Any]) -> Any:
    sid = quote(str(args["symbol_id"]), safe="")
    return await c.api_json(
        "GET",
        f"/v1/markets/quotes/{sid}",
        host=_QT_HOST,
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_get_server_time(c: McpCallContext, _args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/time",
        host=_QT_HOST,
        use_bearer=True,
        user=_qt_user(c),
        scopes=_QT_SCOPES,
        app_only=False,
    )


async def _qt_simulate_deposit(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/_emulator/actions/deposit",
        host=_QT_HOST,
        json_body={
            "number": str(args["account_number"]),
            "amount": float(args["amount"]),
            "currency": str(args.get("currency", "CAD")).upper(),
        },
    )


async def _qt_accounts_resource(c: McpCallContext) -> str:
    return _json_str(await _qt_list_accounts(c, {}))


QUESTRADE_SPEC = McpServerSpec(
    provider="questrade",
    server_name="questrade-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by Questrade v1 accounts, balances, positions, "
        "activities, symbols, market quotes, server time, and the deposit simulation action. "
        "Order entry/reading endpoints are outside the read-only Questrade brokerage subset."
    ),
    instructions="Use Questrade MCP tools to inspect Canadian Margin/TFSA balances, positions, activities, and quotes.",
    tools=[
        McpTool(
            name="list_accounts",
            description="List Questrade Margin and TFSA brokerage accounts for the active user.",
            input_schema={"type": "object", "properties": {}},
            handler=_qt_list_accounts,
        ),
        McpTool(
            name="get_account_balances",
            description="Retrieve per-currency and combined CAD/USD balances for a Questrade account.",
            input_schema={
                "type": "object",
                "properties": {
                    "account_number": {"type": "string", "description": "Account number (e.g. '71000001')."}
                },
                "required": ["account_number"],
            },
            handler=_qt_get_account_balances,
        ),
        McpTool(
            name="get_account_positions",
            description="Retrieve open equity positions and P&L for a Questrade account.",
            input_schema={
                "type": "object",
                "properties": {"account_number": {"type": "string", "description": "Account number."}},
                "required": ["account_number"],
            },
            handler=_qt_get_account_positions,
        ),
        McpTool(
            name="get_account_activities",
            description="Retrieve account deposits and activities over a window up to 31 days.",
            input_schema={
                "type": "object",
                "properties": {
                    "account_number": {"type": "string", "description": "Account number."},
                    "start_time": {
                        "type": "string",
                        "description": "Optional ISO startTime (defaults to 14 days ago).",
                    },
                    "end_time": {"type": "string", "description": "Optional ISO endTime (defaults to now)."},
                },
                "required": ["account_number"],
            },
            handler=_qt_get_account_activities,
        ),
        McpTool(
            name="search_symbols",
            description="Search Questrade TSX and NYSE synthetic symbols by ticker or description prefix.",
            input_schema={
                "type": "object",
                "properties": {
                    "prefix": {"type": "string", "description": "Symbol or company prefix (e.g. 'HAG')."},
                    "offset": {"type": "integer"},
                },
                "required": ["prefix"],
            },
            handler=_qt_search_symbols,
        ),
        McpTool(
            name="get_quote",
            description="Retrieve a real-time synthetic market quote by numeric symbolId.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol_id": {
                        "type": "integer",
                        "description": "Numeric Questrade symbolId (e.g. 800001).",
                    },
                },
                "required": ["symbol_id"],
            },
            handler=_qt_get_quote,
        ),
        McpTool(
            name="get_server_time",
            description="Retrieve Questrade server time in America/Toronto offset.",
            input_schema={"type": "object", "properties": {}},
            handler=_qt_get_server_time,
        ),
        McpTool(
            name="simulate_deposit",
            description="Credit a simulated cash deposit to a Questrade account and append an activity.",
            input_schema={
                "type": "object",
                "properties": {
                    "account_number": {"type": "string", "description": "Account number (e.g. '71000001')."},
                    "amount": {"type": "number", "description": "Deposit amount in major currency units."},
                    "currency": {
                        "type": "string",
                        "enum": ["CAD", "USD"],
                        "description": "Currency (default CAD).",
                    },
                },
                "required": ["account_number", "amount"],
            },
            handler=_qt_simulate_deposit,
        ),
    ],
    resources=[
        McpResource(
            uri="questrade://accounts",
            name="Questrade brokerage accounts",
            description="Active employee's Questrade Margin and TFSA accounts.",
            reader=_qt_accounts_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="questrade_portfolio_summary",
            description="Summarize CAD/USD balances, equity holdings, and open P&L across Questrade accounts.",
            arguments=[],
            renderer=lambda _c, _args: _prompt_message(
                "Call list_accounts, then get_account_balances and get_account_positions for each account "
                "to present a consolidated Canadian/US brokerage valuation."
            ),
        ),
    ],
)


# ---------------------------------------------------------------------------
# 11. Root Platform Insurance (custom-full)
# ---------------------------------------------------------------------------


async def _root_list_policyholders(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/insurance/policyholders",
        params={
            "id_number": args.get("id_number"),
            "page": args.get("page"),
            "page_size": args.get("page_size"),
        },
        use_bearer=True,
    )


async def _root_create_policyholder(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "first_name": args["first_name"],
        "last_name": args["last_name"],
        "id": {
            "type": args.get("id_type", "passport"),
            "country": args.get("id_country", "GB"),
            "number": args["id_number"],
        },
    }
    for field in ("email", "date_of_birth", "cellphone", "app_data"):
        if args.get(field) is not None:
            body[field] = args[field]
    return await c.api_json("POST", "/v1/insurance/policyholders", json_body=body, use_bearer=True)


async def _root_create_quote(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/v1/insurance/quotes",
        json_body={
            "type": args.get("type", "halcyon_life"),
            "sum_assured": int(args["sum_assured"]),
        },
        use_bearer=True,
    )


async def _root_create_application(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/v1/insurance/applications",
        json_body={
            "policyholder_id": args["policyholder_id"],
            "quote_package_id": args["quote_package_id"],
            "billing_day": int(args.get("billing_day", 1)),
        },
        use_bearer=True,
    )


async def _root_list_applications(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/insurance/applications",
        params={
            "status": args.get("status"),
            "application_number": args.get("application_number"),
            "page": args.get("page"),
            "page_size": args.get("page_size"),
        },
        use_bearer=True,
    )


async def _root_record_evidence(c: McpCallContext, args: dict[str, Any]) -> Any:
    body: dict[str, Any] = {
        "application_id": args["application_id"],
        "consent": bool(args.get("consent", True)),
        "evidence": args["evidence"],
    }
    if args.get("candidate") is not None:
        body["candidate"] = args["candidate"]
    return await c.api_json("POST", "/_emulator/actions/record_evidence", json_body=body)


async def _root_underwrite_application(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/_emulator/actions/underwrite",
        json_body={
            "application_id": args["application_id"],
            "decision": args["decision"],
        },
    )


async def _root_issue_policy(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "POST",
        "/v1/insurance/policies",
        params={"idempotency_key": args.get("idempotency_key")},
        json_body={"application_id": args["application_id"]},
        use_bearer=True,
    )


async def _root_list_policies(c: McpCallContext, args: dict[str, Any]) -> Any:
    return await c.api_json(
        "GET",
        "/v1/insurance/policies",
        params={"page": args.get("page"), "page_size": args.get("page_size")},
        use_bearer=True,
    )


async def _root_get_policy(c: McpCallContext, args: dict[str, Any]) -> Any:
    pid = quote(str(args["policy_id"]), safe="")
    return await c.api_json("GET", f"/v1/insurance/policies/{pid}", use_bearer=True)


async def _root_policyholders_resource(c: McpCallContext) -> str:
    holders = await _root_list_policyholders(c, {"page": 1, "page_size": 10})
    return _json_str({"policyholders_sample": holders})


ROOT_SPEC = McpServerSpec(
    provider="root",
    server_name="root-mcp",
    server_version="1.0.0",
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server backed by Root Platform /v1/insurance policyholders, "
        "quotes, applications, evidence/underwriting review actions, and policy issuance. "
        "Claims endpoints are outside the emulated Root insurance subset."
    ),
    instructions=(
        "Use Root MCP tools to manage policyholders, generate quotes, submit applications, "
        "record underwriting evidence/decisions, and issue policies."
    ),
    tools=[
        McpTool(
            name="list_policyholders",
            description="List Root policyholders with optional id_number filter and pagination.",
            input_schema={
                "type": "object",
                "properties": {
                    "id_number": {
                        "type": "string",
                        "description": "Exact ID/passport number (e.g. 'TESTP001').",
                    },
                    "page": {"type": "integer"},
                    "page_size": {"type": "integer"},
                },
            },
            handler=_root_list_policyholders,
        ),
        McpTool(
            name="create_policyholder",
            description="Create a new individual Root policyholder.",
            input_schema={
                "type": "object",
                "properties": {
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "id_number": {"type": "string", "description": "Unique identification number."},
                    "id_type": {"type": "string", "description": "ID type (default 'passport')."},
                    "id_country": {"type": "string", "description": "ISO country code (default 'GB')."},
                    "email": {"type": "string"},
                    "date_of_birth": {"type": "string"},
                    "cellphone": {"type": "string"},
                    "app_data": {"type": "object"},
                },
                "required": ["first_name", "last_name", "id_number"],
            },
            handler=_root_create_policyholder,
        ),
        McpTool(
            name="create_quote",
            description="Generate an insurance quote package for halcyon_life or halcyon_motor.",
            input_schema={
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["halcyon_life", "halcyon_motor"],
                        "description": "Product module (default 'halcyon_life').",
                    },
                    "sum_assured": {
                        "type": "integer",
                        "description": "Sum assured in GBP minor units (1 to 1,000,000,000).",
                    },
                },
                "required": ["sum_assured"],
            },
            handler=_root_create_quote,
        ),
        McpTool(
            name="create_application",
            description="Create a pending insurance application from a quote package and policyholder.",
            input_schema={
                "type": "object",
                "properties": {
                    "policyholder_id": {"type": "string"},
                    "quote_package_id": {"type": "string"},
                    "billing_day": {"type": "integer", "description": "Day of month (1-31, default 1)."},
                },
                "required": ["policyholder_id", "quote_package_id"],
            },
            handler=_root_create_application,
        ),
        McpTool(
            name="list_applications",
            description="List Root insurance applications with optional status filter.",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string"},
                    "application_number": {"type": "string"},
                    "page": {"type": "integer"},
                    "page_size": {"type": "integer"},
                },
            },
            handler=_root_list_applications,
        ),
        McpTool(
            name="record_evidence",
            description="Record consented FHIR DocumentReference or Checkr report evidence for underwriting review.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "string"},
                    "consent": {
                        "type": "boolean",
                        "description": "Must be true to record consented evidence.",
                    },
                    "evidence": {
                        "type": "object",
                        "description": "FHIR DocumentReference or Checkr report object.",
                    },
                    "candidate": {
                        "type": "object",
                        "description": "Checkr candidate object (for halcyon_motor).",
                    },
                },
                "required": ["application_id", "evidence"],
            },
            handler=_root_record_evidence,
        ),
        McpTool(
            name="underwrite_application",
            description="Record a manual underwriting decision ('approved' or 'declined') for a referred application.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "string"},
                    "decision": {"type": "string", "enum": ["approved", "declined"]},
                },
                "required": ["application_id", "decision"],
            },
            handler=_root_underwrite_application,
        ),
        McpTool(
            name="issue_policy",
            description="Issue an active Root insurance policy for an approved application.",
            input_schema={
                "type": "object",
                "properties": {
                    "application_id": {"type": "string"},
                    "idempotency_key": {"type": "string", "description": "Optional idempotency key."},
                },
                "required": ["application_id"],
            },
            handler=_root_issue_policy,
        ),
        McpTool(
            name="list_policies",
            description="List issued Root insurance policies.",
            input_schema={
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "page_size": {"type": "integer"},
                },
            },
            handler=_root_list_policies,
        ),
        McpTool(
            name="get_policy",
            description="Retrieve one issued Root insurance policy by policy_id.",
            input_schema={
                "type": "object",
                "properties": {"policy_id": {"type": "string"}},
                "required": ["policy_id"],
            },
            handler=_root_get_policy,
        ),
    ],
    resources=[
        McpResource(
            uri="root://policyholders/sample",
            name="Root policyholders sample",
            description="First page of seeded Halcyon employee policyholders in Root Platform.",
            reader=_root_policyholders_resource,
        ),
    ],
    prompts=[
        McpPrompt(
            name="root_policy_issuing_workflow",
            description="Walk through quoting, applying, underwriting, and issuing a Root policy.",
            arguments=[
                McpPromptArgument(
                    name="id_number",
                    description="Policyholder passport/ID number (default TESTP001).",
                    required=False,
                ),
            ],
            renderer=lambda _c, args: _prompt_message(
                f"Look up policyholder {args.get('id_number', 'TESTP001')} via list_policyholders, "
                "call create_quote for halcyon_life, submit create_application, and inspect list_policies."
            ),
        ),
    ],
)


SPECS: dict[str, McpServerSpec] = {
    "stripe": STRIPE_SPEC,
    "square": SQUARE_SPEC,
    "plaid": PLAID_SPEC,
    "alpaca": ALPACA_SPEC,
    "alphavantage": ALPHAVANTAGE_SPEC,
    "xero": XERO_SPEC,
    "quickbooks": QUICKBOOKS_SPEC,
    "wise": WISE_SPEC,
    "moderntreasury": MODERNTREASURY_SPEC,
    "questrade": QUESTRADE_SPEC,
    "root": ROOT_SPEC,
}
