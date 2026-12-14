# ShipBob WMS & Inventory

Provider `shipbob` emulates the ShipBob WMS & Inventory Management API (v1.0 and v2.0) and OAuth 2.0 / OIDC identity server.

## Hosts & Routing

| Host | Purpose |
|---|---|
| `api.shipbob.com` | Production WMS & Inventory REST API (v1.0 & v2.0) |
| `sandbox-api.shipbob.com` | Sandbox WMS & Inventory REST API (v1.0 & v2.0) |
| `auth.shipbob.com` | OAuth 2.0 / OIDC authorization, token, revocation, discovery & JWKS |

* Gateway path prefix: `/shipbob`
* Dedicated port: `44148`

## Authentication & Permissions

### Personal Access Token (PAT)
Send `Authorization: Bearer sb_pat_local` (override with `EMULATORS_SHIPBOB_API_KEY`). PAT tokens have full merchant access across channels `1001`–`1003` and default to channel `1001` when `shipbob_channel_id` is omitted.

### OAuth 2.0 & OIDC (`auth.shipbob.com`)
* Default client: `client_id="shipbob-test-client"`, `client_secret="shipbob-test-secret"` (lenient client registry by default).
* Discovery: `GET /.well-known/openid-configuration`, `GET /.well-known/jwks.json`.
* Authorization code + PKCE (`S256` / `plain`): `GET /connect/authorize` (pass `login_hint=<email|person_id>` such as `arjun.mehta@halcyonadvisory.example` for headless auto-consent, or omit for an account picker).
* Token exchange: `POST /connect/token` (`authorization_code`, `refresh_token`, `client_credentials`), returning RS256 JWT access tokens.
* Revocation: `POST /connect/revocation`.

### Control-Plane Tokens & Channel Isolation
* `POST /_emulator/tokens` accepts `user`, `scopes`, `app_only`, `client_id`, `expires_in`, and optional `channel_id`.
* **Scopes** (enforced whenever explicit scopes are present on the token): `channels_read`, `orders_read`, `orders_write`, `products_read`, `products_write`, `inventory_read`, `inventory_write`, `receiving_read`, `receiving_write`, `fulfillments_read`, `returns_read`, `returns_write`, `webhooks_read`, `webhooks_write`.
* **Channel header**: Pass `shipbob_channel_id` to target a specific channel; write operations reject read-only channels (`1003`) with `403`.
* **Delegated user isolation**: Non-admin employees (e.g. `user="p018"`) receive an isolated user-scoped channel (`2018`), cannot mutate merchant channel orders/WROs (`403`), and cannot run admin inventory adjustments/transfers/cycle counts without explicit `inventory_write` scope. Admin employees (`p035`, `p036`), app-only tokens, and PATs have full merchant access.

## Endpoints

All list endpoints support 1-based `Page` and `Limit` (1–250, default 50) query parameters, returning a `Next-Page` response header when more pages exist and `Total-Count`. Every API response sets `X-Request-Id`, `X-Rate-Limit-Limit` (`150`), and `X-Rate-Limit-Remaining`.

| Method | Path | Notes |
|---|---|---|
| GET | `/1.0/channel`, `/2.0/channel` | List channels (`1001`, `1002`, `1003` for merchant; user channel for delegated non-admin). |
| GET | `/1.0/fulfillment-center`, `/2.0/location` | List fulfillment centers with addresses, timezones, zones, and bin aisles (`A-01-01`, `B-02-04`, `C-01-01`). |
| GET, POST | `/1.0/product`, `/2.0/product` | List or create products (auto-creates linked inventory item; enforces unique `reference_id` and `sku` per channel). |
| GET, PUT | `/1.0/product/{product_id}`, `/2.0/product/{product_id}` | Retrieve or update product metadata, pricing, dimensions, and flags. |
| POST | `/1.0/product/batch` | Atomically create up to 100 products. |
| GET | `/1.0/inventory`, `/2.0/inventory-level` | List inventory items with aggregate quantities and per-FC bin/lot breakdowns. |
| GET | `/1.0/inventory/{inventory_id}`, `/2.0/inventory-level/{inventory_id}` | Retrieve single inventory item. |
| POST | `/2.0/inventory-level/{inventory_id}/adjust` | `add` / `subtract` / `set` stock at FC + bin + optional lot/expiration; writes immutable ledger entry and emits `inventory_level_updated`. |
| GET | `/2.0/inventory-level/{inventory_id}/ledger` | Immutable inventory movement audit ledger. |
| GET, POST | `/2.0/inventory-transfer` | List or initiate inter-FC transfer (`source_fc` -> `internal_transfer_quantity` -> `destination_fc`). |
| GET | `/2.0/inventory-transfer/{transfer_id}` | Retrieve inventory transfer. |
| POST | `/2.0/inventory-transfer/{transfer_id}/receive` | Receive in-transit stock into destination FC bins. |
| GET, POST | `/2.0/cycle-count` | List or open bin-level cycle counts comparing counted vs expected stock. |
| POST | `/2.0/cycle-count/{count_id}/reconcile` | Reconcile cycle-count variances and post ledger adjustments. |
| GET, POST | `/1.0/receiving`, `/2.0/receiving` | List or create Warehouse Receiving Orders (increments `awaiting_quantity`). |
| GET | `/1.0/receiving/{wro_id}`, `/2.0/receiving/{wro_id}` | Retrieve WRO with `inventory_quantities`, `boxes`, and `status_history`. |
| POST | `/1.0/receiving/{wro_id}/cancel`, `/2.0/receiving/{wro_id}/cancel` | Cancel open WRO and release `awaiting_quantity`. |
| GET | `/1.0/receiving/{wro_id}/box-labels`, `/2.0/receiving/{wro_id}/box-labels` | Download real, parser-valid PDF box labels (`application/pdf`). |
| GET, POST | `/1.0/order` | List or create orders (enforces unique `reference_id` per channel; allocates stock or flags `OutOfStock` exception). |
| GET | `/1.0/order/{order_id}` | Retrieve order with embedded shipments. |
| POST | `/1.0/order/{order_id}/cancel` | Cancel unshipped order and release committed/backordered inventory. |
| POST | `/1.0/order/estimate` | Calculate `Standard`, `Expedited`, and `Overnight` shipping quotes by weight and destination. |
| GET, POST | `/1.0/order/{order_id}/shipment/{shipment_id}[/cancel]` | Retrieve or cancel a specific shipment (`422` if already shipped/labelled). |
| GET | `/1.0/shipment`, `/1.0/shipment/{shipment_id}` | List or retrieve shipments. |
| GET | `/1.0/shipment/{shipment_id}/timeline`, `/logs` | Retrieve shipment lifecycle timeline and fulfillment logs. |
| GET, POST | `/1.0/return` | List or create RMA returns (`Restock`, `Quarantine`, `Dispose`). |
| GET, POST | `/1.0/return/{return_id}[/cancel]` | Retrieve or cancel an open return. |
| GET, POST, DELETE | `/1.0/webhook`, `/2.0/webhook` | Manage webhook subscriptions. |

## Seeded Data Summary

Seeded deterministically from *Halcyon Advisory Group* (`ctx.world`):

* **Channels**: `1001` (*Halcyon Direct Storefront*, write-enabled), `1002` (*Halcyon B2B Wholesale*, write-enabled), `1003` (*Read-Only Marketplace*, read-only).
* **Fulfillment Centers (`1`–`4`)**: Seeded from the 4 Halcyon offices — Toronto (`1`), New York (`2`), Chicago (`3`), and London (`4`).
* **Products & Inventory (`10001`–`10024` / `50001`–`50024`)**: 24 SKUs derived from the 24 world clients, including lot-tracked items (e.g. `50002`, `50003`), low-stock SKU (`50021`), bundles (`10022`, `10023`), and a digital product (`10024`).
* **Orders & Shipments (`20001`–`20020` / `60001`–`60020`)**: 20 client orders across `Processing` (8), `Completed` (8), `Exception` (2), and `OnHold` (2).
* **WROs (`3001`–`3004`)**: One each in `Awaiting`, `Arrived`, `Processing`, and `Completed`.
* **Returns (`4001`–`4003`)**, **Inventory Transfer (`7001`, `InTransit`)**, and **Cycle Count (`8001`, `PendingReconciliation`)**.

## Webhooks & Signature Scheme

Supported topics: `order_shipped`, `order_shipment_delivered`, `order_shipment_cancelled`, `order_shipment_on_hold`, `order_shipment_exception`, `shipment_packed`, `wro_completed`, `inventory_level_updated`, `return_completed`.

Every delivery includes:
* `shipbob-signature-sha256`: lowercase hex HMAC-SHA256 of the raw JSON body keyed with the subscription secret
* `shipbob-topic`: event topic name
* `shipbob-subscription-id`: subscription integer ID

## Control-Plane Actions (`POST /_emulator/actions/{name}`)

| Action | Payload | Effect |
|---|---|---|
| `arrive_wro` | `{"id": 3001}` | Transitions `Awaiting` WRO to `Arrived`. |
| `complete_wro` | `{"id": 3001, "received_quantities": {...}, "bin_code": "..."}` | Moves awaiting stock to on-hand + fulfillable; emits `wro_completed` & `inventory_level_updated`. |
| `pack_shipment` | `{"id": 60001, "package_type": "Box"}` | Marks shipment packed; emits `shipment_packed`. |
| `ship_shipment` | `{"id": 60001, "carrier": "UPS", "tracking_number": "..."}` | Decrements on-hand + committed, assigns tracking; emits `order_shipped` & `inventory_level_updated`. |
| `deliver_shipment` | `{"id": 60001}` | Marks shipped shipment delivered; emits `order_shipment_delivered`. |
| `hold_shipment` | `{"id": 60001, "reason": "..."}` | Places shipment on hold; emits `order_shipment_on_hold`. |
| `complete_return` | `{"id": 4001, "bin_code": "A-01-01"}` | Processes `Restock` / `Quarantine` / `Dispose`; emits `return_completed` (+ `inventory_level_updated` on restock). |
| `complete_transfer` | `{"id": 7001}` | Completes `InTransit` transfer into destination FC; emits `inventory_level_updated`. |

## Known Gaps

* Multi-shipment split fulfillment for a single order is simplified to one shipment per order (allocated to the best-stocked matching fulfillment center).
* Carrier label generation PDFs/ZPLs for outbound shipments, customs declarations, and ShipBob 2025-07 cursor-paginated versioned endpoints are not emulated.
* Billing/invoicing and storage-fee calculation endpoints are omitted.

## Compatibility notes

Authenticated API calls use a sliding 60-second window per application and user. The 151st call returns 429 with Retry-After. See [rate limits](../howto/rate-limits.md).
