# Shopify Admin API

Provider `shopify` emulates the Shopify Admin REST API (`2024-10`) and OAuth 2.0 app authorization flow for *Halcyon Advisory Group*.

## Hosts & Routing

| Host | Purpose |
|---|---|
| `halcyonadvisory.myshopify.com` | Primary store Admin REST API (`2024-10`) & OAuth 2.0 |
| `*.myshopify.com` | Wildcard store hostname routing to the same emulated shop |

* Gateway path prefix: `/shopify`
* Dedicated port: `44159`

## Authentication & Permissions

### Admin Access Token (`X-Shopify-Access-Token`)
Send `X-Shopify-Access-Token: shpat_halcyon_local` (overridable via `EMULATORS_SHOPIFY_ACCESS_TOKEN`), or `Authorization: Bearer shpat_halcyon_local`. Admin tokens have full read/write access across all scopes.

### OAuth 2.0 (`/admin/oauth/*`)
* Default app client: `client_id="shopify-test-client"`, `client_secret="shopify-test-secret"` (lenient client registry by default).
* Authorization: `GET /admin/oauth/authorize` (`client_id`, `scope`, `redirect_uri`, `state`, optional `grant_options[]=per-user`, optional `login_hint=<email|person_id>` such as `arjun.mehta@halcyonadvisory.example` for headless auto-consent; omit `login_hint` for an account picker). Redirects with Shopify's signed `hmac` query parameter.
* Token exchange: `POST /admin/oauth/access_token` (accepts JSON or form-encoded `client_id`, `client_secret`, `code`). Offline grants return `shpat_*`; online `per-user` grants return `shpua_*` with `associated_user` and `expires_in`.

### Control-Plane Tokens & RBAC (`POST /_emulator/tokens`)
* Accepts `user` (world employee ID or email), `scopes` (list or comma-separated Shopify scopes), `app_only`, `client_id`, and `expires_in`.
* **RBAC**: Admin employees (`p035`, `p036`), app-only tokens, and the static admin token have full access unless restricted by explicit `scopes`. Delegated non-admin employees (e.g. `p018`) are **read-only by default** (`403` on writes) unless explicit `write_*` scopes are granted.
* **Scopes**: `read_products`, `write_products`, `read_inventory`, `write_inventory`, `read_locations`, `read_customers`, `write_customers`, `read_orders`, `write_orders`, `read_draft_orders`, `write_draft_orders`, `read_fulfillments`, `write_fulfillments`, `read_webhooks`, `write_webhooks`. Write scopes imply their matching read scope (and `write_orders` implies fulfillment scopes).

### Response Headers & Error Envelope
* Authenticated Admin REST calls use a [per-app, per-store leaky bucket](../howto/rate-limits.md). The seeded Plus store permits a burst of 400 calls. Basic stores permit 40.
* List endpoints support Shopify cursor pagination via `limit` (1–250, default 50) and `page_info`, emitting RFC 5988 `Link` headers (`rel="next"` / `rel="previous"`).
* Errors return Shopify's `{"errors": ...}` envelope (`{"errors": "Not Found"}` for `404`, field-map dicts for `422`, message strings for `400`/`401`/`403`/`429`).

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `/admin/oauth/authorize` | OAuth 2.0 authorization (account picker or headless `login_hint`, HMAC-signed redirect). |
| POST | `/admin/oauth/access_token` | Exchange authorization code for offline (`shpat_`) or online (`shpua_`) token. |
| GET | `/admin/api/2024-10/shop.json` | Store profile (`Halcyon Advisory Group`, currency `USD`). |
| GET | `/admin/api/2024-10/locations.json` | List fulfillment locations (1-to-1 with `ctx.world.warehouses`). |
| GET | `/admin/api/2024-10/locations/count.json` | Count locations. |
| GET | `/admin/api/2024-10/locations/{id}.json` | Retrieve a single location. |
| GET, POST | `/admin/api/2024-10/products.json` | List (cursor-paginated, filterable) or create product + variants + inventory items (`products/create`). |
| GET | `/admin/api/2024-10/products/count.json` | Count products matching filters. |
| GET, PUT, DELETE | `/admin/api/2024-10/products/{id}.json` | Retrieve, update (`products/update`), or delete (`products/delete`) a product. |
| GET | `/admin/api/2024-10/inventory_levels.json` | List inventory levels (filter by `inventory_item_ids`, `location_ids`, `updated_at_min`). |
| POST | `/admin/api/2024-10/inventory_levels/adjust.json` | Adjust `available` by `available_adjustment` (`inventory_levels/update`). |
| POST | `/admin/api/2024-10/inventory_levels/set.json` | Set exact `available` quantity (`inventory_levels/update`). |
| GET, POST | `/admin/api/2024-10/customers.json` | List or create customer (enforces unique `email`). |
| GET | `/admin/api/2024-10/customers/count.json` | Count customers. |
| GET | `/admin/api/2024-10/customers/search.json` | Search customers by plain text or `field:value` query (`email:`, `first_name:`, `country:`, `tag:`, `company:`). |
| GET, PUT, DELETE | `/admin/api/2024-10/customers/{id}.json` | Retrieve, update, or delete a customer. |
| GET, POST | `/admin/api/2024-10/orders.json` | List (default `status=open`; supports `closed`, `cancelled`, `any`) or create order (decrements inventory; emits `orders/create`). |
| GET | `/admin/api/2024-10/orders/count.json` | Count orders matching filters. |
| GET, PUT | `/admin/api/2024-10/orders/{id}.json` | Retrieve or update order metadata (`note`, `tags`, addresses). |
| POST | `/admin/api/2024-10/orders/{id}/cancel.json` | Cancel order, restore inventory (unless `restock: false`), emit `orders/cancelled`. |
| POST | `/admin/api/2024-10/orders/{id}/close.json` | Archive/close an order (`closed_at`). |
| POST | `/admin/api/2024-10/orders/{id}/open.json` | Re-open a closed order. |
| GET, POST | `/admin/api/2024-10/orders/{id}/fulfillments.json` | List or create partial/full fulfillments (emits `orders/fulfilled` when fully fulfilled). |
| GET | `/admin/api/2024-10/orders/{id}/fulfillments/{fid}.json` | Retrieve a fulfillment. |
| POST | `/admin/api/2024-10/orders/{id}/fulfillments/{fid}/cancel.json` | Cancel a fulfillment and restore line-item `fulfillable_quantity`. |
| GET, POST | `/admin/api/2024-10/draft_orders.json` | List or create draft orders. |
| GET | `/admin/api/2024-10/draft_orders/count.json` | Count draft orders. |
| GET, PUT, DELETE | `/admin/api/2024-10/draft_orders/{id}.json` | Retrieve, update, or delete a draft order. |
| PUT | `/admin/api/2024-10/draft_orders/{id}/complete.json` | Complete draft order into a real order (supports `?payment_pending=true`). |
| GET, POST | `/admin/api/2024-10/webhooks.json` | List or register webhook subscriptions (rejects duplicate `topic` + `address`). |
| GET | `/admin/api/2024-10/webhooks/count.json` | Count webhooks. |
| GET, PUT, DELETE | `/admin/api/2024-10/webhooks/{id}.json` | Retrieve, update, or delete a webhook subscription. |

## Seeded Data Summary

Deterministically projected from *Halcyon Advisory Group* (`ctx.world`):

* **Shop (`60000001`)**: `Halcyon Advisory Group`, `halcyonadvisory.myshopify.com`, currency `USD`, primary location `61000001`.
* **Locations (`61000001`–`61000004`)**: 4 locations 1-to-1 with `ctx.world.warehouses` (Toronto, New York, Chicago, London fulfillment centers).
* **Products & Variants (`71000001`–`71000024` / `41000001`–`41000024` / `42000001`–`42000024`)**: 24 products 1-to-1 with `ctx.world.inventory_skus` (e.g. `HAG-KIT-001` at `$29.00`, barcode `BC0000000001`).
* **Inventory Levels (96 records)**: 1-to-1 with `ctx.world.stock_positions` (`available` seeded from `pos.fulfillable`).
* **Customers (`63000001`–`63000024`)**: 24 customers from `ctx.world.clients` and their primary contacts (e.g. `christopher.ingram@northwindlogistics.example`).
* **Orders (`51000001`–`51000020`, `#1001`–`#1020`)**: 20 orders 1-to-1 with `ctx.world.fulfillment_orders`, including embedded fulfillments for `Completed` orders.
* **Draft Orders (`81000001`–`81000002`, `#D1`–`#D2`)**: 2 open draft orders ready for completion.

## Webhooks & Signature Scheme

Core topics: `orders/create`, `orders/cancelled`, `orders/fulfilled`, `products/create`, `products/update`, `inventory_levels/update` (plus `orders/updated`, `products/delete`, `customers/create`, `customers/update`, `draft_orders/create`, `draft_orders/update`, `refunds/create`).

Every webhook delivery includes:
* `X-Shopify-Hmac-Sha256`: **base64-encoded** HMAC-SHA256 digest of the raw JSON body signed with `EMULATORS_SHOPIFY_WEBHOOK_SECRET` (default `shpss_halcyon_webhook_secret`)
* `X-Shopify-Topic`: webhook topic name
* `X-Shopify-Shop-Domain`: `halcyonadvisory.myshopify.com`
* `X-Shopify-API-Version`: `2024-10`
* `X-Shopify-Webhook-Id` and `X-Shopify-Triggered-At`

## Control-Plane Actions (`POST /_emulator/actions/{name}`)

| Action | Payload | Effect |
|---|---|---|
| `fulfill_order` | `{"order_id": 51000001, "tracking_company": "DHL", "tracking_number": "..."}` | Creates a fulfillment on the order, updates `fulfillment_status`, and emits `orders/fulfilled`. |
| `refund_order` | `{"order_id": 51000001, "amount": "25.00", "restock": true, "reason": "..."}` | Appends a refund transaction, updates `financial_status` (`partially_refunded` / `refunded`), optionally restocks inventory (`inventory_levels/update`), and emits `refunds/create`. |

## Known Gaps

* GraphQL coverage is limited to shop, product, products, productCreate and productUpdate. Storefront and other Admin GraphQL operations remain unsupported.
* Multi-currency presentment prices (`price_set` / `shop_money` / `presentment_money`), Shopify Payments payout/dispute endpoints, FulfillmentOrder resource endpoints (`/fulfillment_orders.json`), and Metafields endpoints are omitted.
* Bulk operations, gift cards, discount codes/price rules, and script tags/themes are not emulated.

## Admin GraphQL

Send a POST to `/admin/api/2026-10/graphql.json` with a query, optional variables and operationName.
Use the same app or delegated credentials as REST. The [products query](https://shopify.dev/docs/api/admin-graphql/latest/queries/products)
supports forward pagination with first and after. Product creation and update share REST
records, permissions and webhook dispatch. The local MCP `admin_graphql` adapter sends the
same HTTP requests. Its tool name is local pending a published hosted catalog.

Set `PLAN` to `basic`, `advanced`, `shopify_plus` or `enterprise`. The [app and store GraphQL budget](https://shopify.dev/docs/apps/build/apis/graphql-admin/rate-limits)
is separate from REST. The local estimator uses one point for shop or product, ten for a
mutation, and two plus requested nodes for a product connection. Unused nodes are refunded.
Field-specific costs, plan-specific product variant limits and version fall-forward behavior
are outside this subset. The API version in the path does not select a different schema.
