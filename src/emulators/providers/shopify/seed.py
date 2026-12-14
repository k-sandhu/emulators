"""Deterministic seeding for Shopify Admin REST API (2024-10) from ``ctx.world``."""

from __future__ import annotations

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .common import (
    DEFAULT_CLIENT_ID,
    DEFAULT_CLIENT_SECRET,
    SHOP_DOMAIN,
    fmt_money,
    shopify_address,
    slugify,
)
from .inventory import level_key
from .orders import _customer_summary


def seed(ctx: ProviderContext) -> None:
    """Project Halcyon Advisory Group operational world records into Shopify 2024-10 wire state."""
    world = ctx.world
    anchor_iso = isoformat_z(world.anchor)

    # Register default OAuth app client.
    ctx.tokens.register_client(
        DEFAULT_CLIENT_ID,
        DEFAULT_CLIENT_SECRET,
        name="Halcyon Shopify Integration",
    )

    office_by_id = {o.id: o for o in world.offices}
    vendor_by_id = {v.id: v for v in world.vendors}
    sku_by_id = {s.id: s for s in world.inventory_skus}
    client_by_id = {c.id: c for c in world.clients}

    # 1. Locations (1-to-1 from ctx.world.warehouses)
    locations_coll = ctx.store.collection("locations")
    loc_id_by_wh: dict[str, int] = {}
    for idx, wh in enumerate(world.warehouses, start=1):
        lid = 61000000 + idx
        loc_id_by_wh[wh.id] = lid
        office = office_by_id.get(wh.office_id)
        locations_coll.put(
            {
                "id": lid,
                "name": wh.name,
                "address1": wh.address.street,
                "address2": "",
                "city": wh.address.city,
                "zip": wh.address.postal_code,
                "province": wh.address.state,
                "province_code": wh.address.state,
                "country": wh.address.country_code,
                "country_code": wh.address.country_code,
                "country_name": wh.address.country,
                "phone": office.phone if office else world.org.phone,
                "created_at": anchor_iso,
                "updated_at": anchor_iso,
                "active": wh.active,
                "legacy": False,
                "localized_country_name": wh.address.country,
                "localized_province_name": wh.address.state,
                "admin_graphql_api_id": f"gid://shopify/Location/{lid}",
                "_warehouse_id": wh.id,
                "_code": wh.code,
            }
        )

    primary_location_id = loc_id_by_wh[world.warehouses[0].id] if world.warehouses else 61000001

    # 2. Shop
    plan = ctx.setting("PLAN", "shopify_plus")
    display = {
        "basic": "Basic Shopify",
        "advanced": "Advanced Shopify",
        "shopify_plus": "Shopify Plus",
        "enterprise": "Shopify for enterprise",
    }
    if plan not in display:
        raise ValueError("Unsupported Shopify PLAN")
    hq_office = world.offices[0] if world.offices else None
    org = world.org
    ctx.store.collection("shop").put_as(
        "shop",
        {
            "id": 60000001,
            "name": org.name,
            "email": f"ops@{org.domain}",
            "customer_email": f"support@{org.domain}",
            "domain": org.domain,
            "myshopify_domain": SHOP_DOMAIN,
            "province": org.address.state,
            "province_code": org.address.state,
            "country": org.address.country_code,
            "country_code": org.address.country_code,
            "country_name": org.address.country,
            "address1": org.address.street,
            "address2": "",
            "zip": org.address.postal_code,
            "city": org.address.city,
            "phone": org.phone,
            "latitude": world.warehouses[0].latitude if world.warehouses else 43.6532,
            "longitude": world.warehouses[0].longitude if world.warehouses else -79.3832,
            "primary_locale": "en",
            "currency": org.currency,
            "money_format": "${{amount}}",
            "money_with_currency_format": f"${{{{amount}}}} {org.currency}",
            "iana_timezone": hq_office.timezone if hq_office else "America/Toronto",
            "weight_unit": "oz",
            "primary_location_id": primary_location_id,
            "shop_owner": world.active_employees[0].display_name if world.active_employees else org.name,
            "plan_name": plan,
            "plan_display_name": display[plan],
            "taxes_included": False,
            "tax_shipping": None,
            "created_at": f"{org.founded.isoformat()}T00:00:00Z",
            "updated_at": anchor_iso,
            "admin_graphql_api_id": "gid://shopify/Shop/60000001",
        },
    )

    # Pre-sum fulfillable stock per SKU from ctx.world.stock_positions
    total_avail_by_sku: dict[str, int] = {}
    for pos in world.stock_positions:
        total_avail_by_sku[pos.sku_id] = total_avail_by_sku.get(pos.sku_id, 0) + pos.fulfillable

    # 3. Products, Variants & Inventory Items (1-to-1 from ctx.world.inventory_skus)
    products_coll = ctx.store.collection("products")
    inv_items_coll = ctx.store.collection("inventory_items")
    prod_id_by_sku_id: dict[str, int] = {}
    var_id_by_sku_id: dict[str, int] = {}
    inv_item_id_by_sku_id: dict[str, int] = {}

    for idx, sku in enumerate(world.inventory_skus, start=1):
        pid = 71000000 + idx
        vid = 41000000 + idx
        inv_id = 42000000 + idx
        opt_id = 43000000 + idx
        prod_id_by_sku_id[sku.id] = pid
        var_id_by_sku_id[sku.id] = vid
        inv_item_id_by_sku_id[sku.id] = inv_id

        vendor = vendor_by_id.get(sku.vendor_id)
        vendor_name = vendor.name if vendor else org.name
        grams = round(sku.weight_oz * 28.349523125)
        avail = total_avail_by_sku.get(sku.id, 0)
        tags_list = [sku.category]
        if sku.track_lots:
            tags_list.append("lot-tracked")
        if sku.track_expiry:
            tags_list.append("cold-chain")

        inv_items_coll.put(
            {
                "id": inv_id,
                "sku": sku.sku,
                "created_at": anchor_iso,
                "updated_at": anchor_iso,
                "requires_shipping": True,
                "cost": fmt_money(sku.unit_cost),
                "country_code_of_origin": "US",
                "tracked": True,
                "admin_graphql_api_id": f"gid://shopify/InventoryItem/{inv_id}",
                "_sku_id": sku.id,
            }
        )

        variant: Record = {
            "id": vid,
            "product_id": pid,
            "title": "Default Title",
            "price": fmt_money(sku.unit_price),
            "sku": sku.sku,
            "position": 1,
            "inventory_policy": "deny",
            "compare_at_price": None,
            "fulfillment_service": "manual",
            "inventory_management": "shopify",
            "option1": "Default Title",
            "option2": None,
            "option3": None,
            "created_at": anchor_iso,
            "updated_at": anchor_iso,
            "taxable": True,
            "barcode": sku.barcode,
            "grams": grams,
            "weight": sku.weight_oz,
            "weight_unit": "oz",
            "inventory_item_id": inv_id,
            "inventory_quantity": avail,
            "old_inventory_quantity": avail,
            "requires_shipping": True,
            "admin_graphql_api_id": f"gid://shopify/ProductVariant/{vid}",
        }

        products_coll.put(
            {
                "id": pid,
                "title": sku.name,
                "body_html": f"<p>{sku.name} ({sku.sku}) — {sku.category}</p>",
                "vendor": vendor_name,
                "product_type": sku.category,
                "created_at": anchor_iso,
                "handle": slugify(f"{sku.name}-{sku.sku}"),
                "updated_at": anchor_iso,
                "published_at": anchor_iso,
                "template_suffix": None,
                "published_scope": "web",
                "tags": ", ".join(tags_list),
                "status": "active",
                "admin_graphql_api_id": f"gid://shopify/Product/{pid}",
                "variants": [variant],
                "options": [
                    {
                        "id": opt_id,
                        "product_id": pid,
                        "name": "Title",
                        "position": 1,
                        "values": ["Default Title"],
                    }
                ],
                "images": [],
                "image": None,
                "_sku_id": sku.id,
            }
        )

    # 4. Inventory Levels (1-to-1 from ctx.world.stock_positions)
    levels_coll = ctx.store.collection("inventory_levels")
    for pos in world.stock_positions:
        inv_id = inv_item_id_by_sku_id[pos.sku_id]
        lid = loc_id_by_wh[pos.warehouse_id]
        levels_coll.put_as(
            level_key(inv_id, lid),
            {
                "inventory_item_id": inv_id,
                "location_id": lid,
                "available": pos.fulfillable,
                "updated_at": anchor_iso,
                "admin_graphql_api_id": f"gid://shopify/InventoryLevel/{inv_id}?inventory_item_id={inv_id}",
                "_stock_position_id": pos.id,
                "_bin_code": pos.bin_code,
            },
        )

    # 5. Customers (from ctx.world.clients & primary contacts)
    customers_coll = ctx.store.collection("customers")
    cust_id_by_client_id: dict[str, int] = {}
    for idx, client in enumerate(world.clients, start=1):
        cid = 63000000 + idx
        aid = 62000000 + idx
        cust_id_by_client_id[client.id] = cid
        contact = world.person(client.primary_contact_id)
        phone = contact.phone_business or client.phone
        addr = shopify_address(
            client.address,
            first_name=contact.first_name,
            last_name=contact.last_name,
            company=client.name,
            phone=phone,
        )
        addr["id"] = aid
        addr["customer_id"] = cid
        addr["default"] = True

        created_iso = f"{client.client_since.isoformat()}T00:00:00Z"
        customers_coll.put(
            {
                "id": cid,
                "email": contact.email,
                "created_at": created_iso,
                "updated_at": anchor_iso,
                "first_name": contact.first_name,
                "last_name": contact.last_name,
                "orders_count": 0,
                "state": "enabled" if client.status == "Active" else "disabled",
                "total_spent": "0.00",
                "last_order_id": None,
                "note": f"Client {client.id}: {client.name}",
                "verified_email": True,
                "multipass_identifier": None,
                "tax_exempt": False,
                "tags": f"{client.industry}, {client.status}, {client.rating}",
                "last_order_name": None,
                "currency": org.currency,
                "phone": phone,
                "addresses": [addr],
                "default_address": addr,
                "accepts_marketing": client.status == "Active",
                "admin_graphql_api_id": f"gid://shopify/Customer/{cid}",
                "_client_id": client.id,
                "_contact_id": contact.id,
            }
        )

    # 6. Orders & Fulfillments (1-to-1 from ctx.world.fulfillment_orders)
    orders_coll = ctx.store.collection("orders")
    fulfillments_coll = ctx.store.collection("fulfillments")
    fin_status_map = {
        "Processing": "paid",
        "Completed": "paid",
        "Cancelled": "refunded",
        "Exception": "authorized",
        "OnHold": "pending",
    }

    line_item_seq = 11000000
    fulfillment_seq = 52000000

    for idx, fo in enumerate(world.fulfillment_orders, start=1):
        oid = 51000000 + idx
        order_num = 1000 + idx
        order_name = f"#{order_num}"
        client = client_by_id[fo.client_id]
        contact = world.person(fo.contact_id)
        customer = customers_coll.get(str(cust_id_by_client_id[fo.client_id]))
        lid = loc_id_by_wh[fo.warehouse_id]
        is_completed = fo.status == "Completed"
        is_cancelled = fo.status == "Cancelled"

        created_iso = isoformat_z(fo.created_at)
        updated_iso = isoformat_z(fo.delivered_at or fo.shipped_at or fo.created_at)

        line_items: list[Record] = []
        subtotal = 0.0
        total_weight = 0
        for line in fo.lines:
            line_item_seq += 1
            sku = sku_by_id[line.sku_id]
            pid = prod_id_by_sku_id[line.sku_id]
            vid = var_id_by_sku_id[line.sku_id]
            inv_id = inv_item_id_by_sku_id[line.sku_id]
            vendor = vendor_by_id.get(sku.vendor_id)
            grams = round(sku.weight_oz * 28.349523125)
            subtotal = round(subtotal + line.quantity * line.unit_price, 2)
            total_weight += grams * line.quantity
            line_items.append(
                {
                    "id": line_item_seq,
                    "variant_id": vid,
                    "product_id": pid,
                    "title": sku.name,
                    "name": sku.name,
                    "variant_title": "",
                    "sku": sku.sku,
                    "vendor": vendor.name if vendor else org.name,
                    "quantity": line.quantity,
                    "fulfillable_quantity": 0 if is_completed else line.quantity,
                    "fulfillment_service": "manual",
                    "fulfillment_status": "fulfilled" if is_completed else None,
                    "grams": grams,
                    "price": fmt_money(line.unit_price),
                    "total_discount": "0.00",
                    "requires_shipping": True,
                    "taxable": True,
                    "properties": [],
                    "admin_graphql_api_id": f"gid://shopify/LineItem/{line_item_seq}",
                    "_inventory_item_id": inv_id,
                }
            )

        fulfillments: list[Record] = []
        if is_completed:
            fulfillment_seq += 1
            ship_iso = isoformat_z(fo.shipped_at or fo.created_at)
            f_rec: Record = {
                "id": fulfillment_seq,
                "order_id": oid,
                "status": "success",
                "created_at": ship_iso,
                "updated_at": isoformat_z(fo.delivered_at or fo.shipped_at or fo.created_at),
                "service": "manual",
                "tracking_company": fo.carrier,
                "shipment_status": "delivered" if fo.delivered_at else "in_transit",
                "location_id": lid,
                "name": f"{order_name}.1",
                "tracking_number": fo.tracking_number,
                "tracking_numbers": [fo.tracking_number],
                "tracking_url": f"https://tracking.halcyonadvisory.example/{fo.tracking_number}",
                "tracking_urls": [f"https://tracking.halcyonadvisory.example/{fo.tracking_number}"],
                "notify_customer": False,
                "line_items": [{k: v for k, v in li.items() if not k.startswith("_")} for li in line_items],
                "admin_graphql_api_id": f"gid://shopify/Fulfillment/{fulfillment_seq}",
            }
            fulfillments.append(f_rec)
            fulfillments_coll.put(f_rec)

        if customer is not None:
            customer["orders_count"] = int(customer["orders_count"]) + 1
            customer["total_spent"] = fmt_money(float(customer["total_spent"]) + subtotal)
            customer["last_order_id"] = oid
            customer["last_order_name"] = order_name
            customers_coll.put(customer)

        dest_addr = shopify_address(
            fo.destination,
            first_name=contact.first_name,
            last_name=contact.last_name,
            company=client.name,
            phone=contact.phone_business or client.phone,
        )

        orders_coll.put(
            {
                "id": oid,
                "admin_graphql_api_id": f"gid://shopify/Order/{oid}",
                "name": order_name,
                "number": idx,
                "order_number": order_num,
                "email": contact.email,
                "phone": contact.phone_business or client.phone,
                "created_at": created_iso,
                "updated_at": updated_iso,
                "processed_at": created_iso,
                "closed_at": None,
                "cancelled_at": created_iso if is_cancelled else None,
                "cancel_reason": "customer" if is_cancelled else None,
                "currency": org.currency,
                "financial_status": fin_status_map[fo.status],
                "fulfillment_status": "fulfilled" if is_completed else None,
                "location_id": lid,
                "subtotal_price": fmt_money(subtotal),
                "total_line_items_price": fmt_money(subtotal),
                "total_discounts": "0.00",
                "total_tax": "0.00",
                "total_price": fmt_money(subtotal),
                "total_weight": total_weight,
                "taxes_included": False,
                "test": False,
                "confirmed": True,
                "note": f"Ref: {fo.reference_id} ({fo.order_number})",
                "note_attributes": [
                    {"name": "reference_id", "value": fo.reference_id},
                    {"name": "world_order_number", "value": fo.order_number},
                ],
                "tags": f"{fo.shipping_method}, {fo.status}",
                "source_name": "web",
                "buyer_accepts_marketing": False,
                "customer": _customer_summary(customer) if customer else None,
                "billing_address": dest_addr,
                "shipping_address": dest_addr,
                "shipping_lines": [
                    {
                        "id": 56000000 + idx,
                        "title": fo.shipping_method,
                        "code": fo.shipping_method.upper(),
                        "price": "0.00",
                        "source": fo.carrier,
                    }
                ],
                "line_items": line_items,
                "fulfillments": fulfillments,
                "refunds": [],
                "_fulfillment_order_id": fo.id,
                "_reference_id": fo.reference_id,
            }
        )

    # 7. Seed 2 open Draft Orders from active clients & SKUs
    drafts_coll = ctx.store.collection("draft_orders")
    active_clients = [c for c in world.clients if c.status == "Active"] or world.clients
    for d_idx in range(1, min(3, len(active_clients) + 1)):
        did = 81000000 + d_idx
        client = active_clients[d_idx - 1]
        customer = customers_coll.get(str(cust_id_by_client_id[client.id]))
        sku = world.inventory_skus[d_idx - 1]
        pid = prod_id_by_sku_id[sku.id]
        vid = var_id_by_sku_id[sku.id]
        inv_id = inv_item_id_by_sku_id[sku.id]
        qty = d_idx + 1
        sub = round(sku.unit_price * qty, 2)
        dli_id = 82000000 + d_idx
        drafts_coll.put(
            {
                "id": did,
                "order_id": None,
                "name": f"#D{d_idx}",
                "customer": _customer_summary(customer) if customer else None,
                "shipping_address": customer.get("default_address") if customer else None,
                "billing_address": customer.get("default_address") if customer else None,
                "note": f"Draft replenishment for {client.name}",
                "note_attributes": [],
                "email": customer.get("email") if customer else None,
                "currency": org.currency,
                "invoice_sent_at": None,
                "invoice_url": f"https://{SHOP_DOMAIN}/invoices/{did}",
                "line_items": [
                    {
                        "id": dli_id,
                        "variant_id": vid,
                        "product_id": pid,
                        "title": sku.name,
                        "name": sku.name,
                        "variant_title": "",
                        "sku": sku.sku,
                        "vendor": vendor_by_id[sku.vendor_id].name
                        if sku.vendor_id in vendor_by_id
                        else org.name,
                        "quantity": qty,
                        "fulfillable_quantity": qty,
                        "fulfillment_service": "manual",
                        "fulfillment_status": None,
                        "grams": round(sku.weight_oz * 28.349523125),
                        "price": fmt_money(sku.unit_price),
                        "total_discount": "0.00",
                        "requires_shipping": True,
                        "taxable": True,
                        "properties": [],
                        "admin_graphql_api_id": f"gid://shopify/LineItem/{dli_id}",
                        "_inventory_item_id": inv_id,
                    }
                ],
                "shipping_line": None,
                "tags": "draft, wholesale",
                "tax_exempt": False,
                "taxes_included": False,
                "total_tax": "0.00",
                "subtotal_price": fmt_money(sub),
                "total_price": fmt_money(sub),
                "completed_at": None,
                "created_at": anchor_iso,
                "updated_at": anchor_iso,
                "status": "open",
                "location_id": primary_location_id,
                "admin_graphql_api_id": f"gid://shopify/DraftOrder/{did}",
            }
        )

    # Touch empty collections so /_emulator/state and snapshots track them cleanly.
    ctx.store.collection("webhooks")
    ctx.store.collection("_rate_limits")

    ctx.store.meta["_counters"] = {
        "product": 71001000,
        "variant": 41001000,
        "inventory_item": 42001000,
        "option": 43001000,
        "address": 62001000,
        "customer": 63001000,
        "order": 51001000,
        "order_number": 1000 + len(world.fulfillment_orders),
        "line_item": line_item_seq,
        "fulfillment": fulfillment_seq,
        "refund": 53001000,
        "refund_line_item": 54001000,
        "transaction": 55001000,
        "draft_order": 81001000,
        "draft_order_number": min(2, len(active_clients)),
        "draft_line_item": 82001000,
        "webhook": 91000000,
    }
