# Cin7 Core (DEAR Inventory)

Provider `cin7` emulates the Cin7 Core (formerly DEAR Inventory) External API v2 (`/ExternalApi/v2/...`) for warehouse management, inventory availability, stock adjustments and transfers, purchase receiving, sales fulfillment (pick/pack/ship), and HMAC-signed webhooks.

## Hosts & Routing

| Host | Purpose |
|---|---|
| `inventory.dearsystems.com` | Primary Cin7 Core / DEAR Inventory External API v2 host |
| `api.cin7.com` | Alternate Cin7 API host (identical routes) |

* Gateway path prefix: `/cin7`
* Dedicated port: `44153`

## Authentication & Permissions

### DEAR API Key Headers
Send both headers on every request:
* `api-auth-accountid`: `halcyon-cin7-acct` (override via `EMULATORS_CIN7_ACCOUNT_ID`)
* `api-auth-applicationkey`: `cin7_app_key_local` (override via `EMULATORS_CIN7_APP_KEY`)

Valid header credentials grant full admin access.

### Control-Plane Bearer Tokens (`POST /_emulator/tokens`)
Send `Authorization: Bearer <token>`:
* **App-only** (`{"app_only": true}`) and **admin employees** (e.g. `p035`, `arjun.mehta@halcyonadvisory.example`): full read/write access across all endpoints.
* **Delegated non-admin employees** (e.g. `p018`, `maya.chen@halcyonadvisory.example`):
  * Read (`GET`) access across all endpoints.
  * Can create `DRAFT` sales (`POST /ExternalApi/v2/sale`, `POST /ExternalApi/v2/sale/order` with `Status="DRAFT"`) and `DRAFT` stock transfers (`POST /ExternalApi/v2/stocktransfer` with `Status="DRAFT"`).
  * Receive `403` on stock adjustments, posting/completing stocktakes, authorizing sales, transitioning/completing stock transfers, fulfillment pick/pack/ship, purchase mutations, catalog mutations, and webhook admin changes.

### Error Envelope & Pagination
* **Errors**: Returned as a JSON array matching DEAR v2: `[{"ErrorCode": <int>, "Exception": "<message>"}]` (including 400, 401, 403, 404, and injected faults).
* **Pagination**: All list endpoints accept 1-based `Page` (default `1`) and `Limit` (`1`–`1000`, default `100`), returning `{"Total": N, "Page": P, "<CollectionKey>": [...]}`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET, POST, PUT | `/ExternalApi/v2/ref/location` | List (`LocationList`), create, or update warehouses and nested `Bins`. |
| GET, POST, PUT | `/ExternalApi/v2/product` | List (`Products`), create, or update SKUs with PascalCase DEAR fields (`CostingMethod`, `AverageCost`, `PriceTier1`, `MinimumBeforeReorder`, `BatchSerialNumberRequired`). |
| GET | `/ExternalApi/v2/ref/productavailability` | List (`ProductAvailabilityList`) real-time `OnHand`, `Allocated`, `Available`, `OnOrder`, `StockOnHand`, `InTransit` per SKU/Location/Bin/Batch. Filterable by `ID`, `SKU`, `Name`, `Location`, `Bin`, `Batch`, `Page`, `Limit`. |
| GET, POST, PUT | `/ExternalApi/v2/stockadjustment` | List (`StockAdjustmentList`) or fetch by `?TaskID=`; create/update `DRAFT` or `COMPLETED` adjustments (`ExistingStockLines`, `NewStockLines`, or `Lines`). Completing updates stock and writes audit transactions. Alias: `GET /ExternalApi/v2/stockAdjustmentList`. |
| GET, POST, PUT | `/ExternalApi/v2/stocktake` | List (`StockTakeList`) or fetch by `?TaskID=`; post/complete bin-level stocktakes and reconcile variances. Alias: `GET /ExternalApi/v2/stockTakeList`. |
| GET, POST, PUT | `/ExternalApi/v2/stocktransfer` | List (`StockTransferList`) or fetch by `?TaskID=`; lifecycle `DRAFT` -> `ORDERED` -> `IN TRANSIT` (decrements source `Available`, increments destination `InTransit`) -> `COMPLETED` (decrements source `OnHand` & dest `InTransit`, increments dest `OnHand` & `Available`), or `VOIDED`. Alias: `GET /ExternalApi/v2/stockTransferList`. |
| GET, POST | `/ExternalApi/v2/purchase` | List (`PurchaseList`) or fetch by `?ID=`; create purchase tasks. Alias: `GET /ExternalApi/v2/purchaseList`. |
| GET, POST | `/ExternalApi/v2/purchase/order` | Retrieve or save/authorise purchase order lines (`AUTHORISED` increments `OnOrder`). |
| GET, POST | `/ExternalApi/v2/purchase/stock` | Retrieve or receive stock lines (supports partial & full receiving; updates `OnHand`/`Available` and decrements `OnOrder`). |
| GET, POST | `/ExternalApi/v2/sale` | List (`SaleList`) or fetch by `?ID=`; create sale tasks. Alias: `GET /ExternalApi/v2/saleList`. |
| GET, POST | `/ExternalApi/v2/sale/order` | Retrieve or save/authorise sale order lines (`AUTHORISED` allocates stock: `Allocated += qty`, `Available -= qty`). |
| GET, POST | `/ExternalApi/v2/sale/fulfilment/pick` | Retrieve or record pick lines (requires authorised order). |
| GET, POST | `/ExternalApi/v2/sale/fulfilment/pack` | Retrieve or record pack lines into boxes (requires authorised pick). |
| GET, POST | `/ExternalApi/v2/sale/fulfilment/ship` | Retrieve or authorise shipment (requires authorised pack; decrements `OnHand` & `Allocated`, records carrier & tracking). |
| GET, POST, PUT, DELETE | `/ExternalApi/v2/webhooks` | Manage webhook subscriptions (`DELETE` accepts `?ID=<guid>` or `/ExternalApi/v2/webhooks/{id}`). |

## Seeded Data Summary

Deterministically projected from *Halcyon Advisory Group* (`ctx.world`):

* **Locations (`4`)**: 1-to-1 from `ctx.world.warehouses` — `Toronto (HQ) Fulfillment Center`, `New York Fulfillment Center`, `Chicago Fulfillment Center`, `London Fulfillment Center` — each populated with its nested `Bins` derived from `ctx.world.stock_positions`.
* **Products (`24`)**: 1-to-1 from `ctx.world.inventory_skus` (e.g. `HAG-KIT-001` *Diagnostic Specimen Collection Kit*, `HAG-SCN-010` *Rugged 2D Barcode Hand Scanner*, `HAG-LOG-011` *Bluetooth Cold-Chain Temp Logger*).
* **Product Availability (`96`)**: 1-to-1 from `ctx.world.stock_positions` (4 warehouses × 24 SKUs) with exact `OnHand`, `Allocated`, `Available`, `OnOrder`, `StockOnHand`, `InTransit`, `Bin`, `Batch`, and `ExpiryDate`.
* **Purchase Orders (`8`)**: Seeded from `ctx.world.warehouse_receipts` (`PO-2026-0001` through `PO-2026-0008` across `ORDERED`, `RECEIVING`, `COMPLETED`, `VOIDED`).
* **Sales Orders (`20`)**: Seeded from `ctx.world.fulfillment_orders` (`HAG-2026-1001` through `HAG-2026-1020` across `ORDERED`, `COMPLETED`, `BACKORDERED`, `DRAFT`, `VOIDED`).
* **Stock Transfers (`1`)**: Seeded `DRAFT` transfer `ST-00001` from Toronto to New York for `HAG-KIT-001`.

## Webhooks & Signature Scheme

Supported topics:
* `Sale/OrderAuthorised`
* `Sale/ShipmentAuthorised`
* `Purchase/StockReceived`
* `Stock/AvailableStockLevelChanged`
* `StockTransfer/Completed`

Every delivery includes:
* `X-DEAR-Signature`: lowercase hex HMAC-SHA256 of the raw JSON body bytes, keyed with the subscription's `Secret` (falling back to `EMULATORS_CIN7_WEBHOOK_SECRET` or the account's `api-auth-applicationkey`).
* `X-DEAR-Event`: the topic name.

## Control-Plane Actions (`POST /_emulator/actions/{name}`)

| Action | Payload | Effect |
|---|---|---|
| `receive_purchase` | `{"id": "<purchase-guid-or-po-number>", "lines"?: [...], "bin"?: "..."}` | Receives remaining (or specified) lines on a purchase, updates `OnHand`/`Available`/`OnOrder`, and emits `Purchase/StockReceived` & `Stock/AvailableStockLevelChanged`. |
| `ship_sale` | `{"id": "<sale-guid-or-order-number>", "carrier"?: "UPS", "tracking_number"?: "..."}` | Auto-authorizes (if draft), picks, packs, and ships a sale, decrementing `OnHand` & `Allocated`, and emits `Sale/ShipmentAuthorised` & `Stock/AvailableStockLevelChanged`. |
| `complete_transfer` | `{"id": "<transfer-guid-or-ST-number>"}` | Completes a stock transfer into destination `OnHand`/`Available` and emits `StockTransfer/Completed` & `Stock/AvailableStockLevelChanged`. |

## Known Gaps

* Financial/accounting sub-resources (purchase/sale invoices, credit notes, payments, journals, and landed-cost distribution) are not emulated.
* Assemblies/BOM production orders, product families/variants, and multi-fulfilment split shipments per sale are simplified to single-fulfilment stock flows.
* Rate-limit headers (`X-Rate-Limit-*`) and legacy XML payloads are omitted; JSON is used exclusively.
