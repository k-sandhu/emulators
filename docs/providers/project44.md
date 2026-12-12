# Project44 Multimodal TMS & Visibility

Provider `project44` emulates the Project44 Movement / Visibility REST API v4 (`/api/v4/...`) on
`na12.api.project44.com`, `eu12.api.project44.com`, and `api.project44.com` via the emulator
transport, gateway prefix `/project44`, or dedicated port `44155`.

## Authentication and RBAC

* **OAuth 2.0 Client Credentials**: `POST /api/v4/oauth2/token` (`application/x-www-form-urlencoded`,
  `grant_type=client_credentials`) accepting `client_id` / `client_secret` via form fields or HTTP
  Basic header. Default credentials: `p44_client_local` / `p44_secret_local` (overridable via
  `EMULATORS_PROJECT44_CLIENT_ID` and `EMULATORS_PROJECT44_CLIENT_SECRET`). Returns a `Bearer`
  access token (`expires_in: 3600`).
* **HTTP Basic Auth**: Direct API calls with `p44_client_local:p44_secret_local` grant full tenant
  administrator access.
* **Control-plane Bearer tokens** (`POST /_emulator/tokens`):
  * App-only tokens (`{"app_only": true}`) and admin employees (`p035` Arjun Mehta,
    `arjun.mehta@halcyonadvisory.example`; `p036` Sarah Johansson): full tenant access across all
    shipments, quotes, dock appointments, and webhook administration.
  * Delegated employees (e.g., `p018` Maya Chen, `maya.chen@halcyonadvisory.example`, New York
    office): can view and manage shipments, rate quotes, and dock appointments belonging to their
    assigned clients (`client.owner_id == person.id`) or office warehouses (`wh-02` New York), plus
    records they create. Receive `403` on out-of-scope resources, on deleting shipments
    (`DELETE /api/v4/shipments/{id}`), and on all webhook administration endpoints
    (`/api/v4/webhooks`).
* Missing, invalid, or expired credentials return `401` with the Project44 v4 error envelope:
  `{"httpStatusCode": <int>, "httpMessage": <str>, "errorMessage": <str>, "errors": [...], "supportReferenceId": <uuid>}`.

## Seeded data

Seeded deterministically from `ctx.world` (*Halcyon Advisory Group*):

* **Multimodal Shipments (20)**: Mapped 1-to-1 from `ctx.world.fulfillment_orders` (`fo-0001`..`fo-0020`)
  using stable UUIDs (`stable_guid("project44", "shipment", fo.id)`), preserving `order_number`
  (`ORDER`), `reference_id` (`CUSTOMER_REFERENCE`), `tracking_number` (`PRO`), generated
  `BILL_OF_LADING` (`BOL-FO-0001`..`BOL-FO-0020`), origin warehouse stops (`wh-01` Toronto, `wh-02`
  New York, `wh-03` Chicago, `wh-04` London), and destination client stops with GPS coordinates from
  `ctx.world.dispatch_stops`.
  * Covers all 5 modes: `TL`, `LTL`, `PARCEL`, `OCEAN` (includes `CONTAINER_ID`), and `AIR`.
  * Example seeded shipment (`fo-0001`, Toronto FC → Northwind Logistics): `ORDER` `HAG-2026-1001`,
    `BILL_OF_LADING` `BOL-FO-0001`, `PRO` `1Z999AA10000000001`.
* **Tracking Events**: Seeded milestone histories (`DISPATCHED`, `ARRIVED_AT_PICKUP`,
  `DEPARTED_PICKUP`, `IN_TRANSIT`, `DELAYED_TRAFFIC`, `ARRIVED_AT_DELIVERY`, `DELIVERED`) matching
  each order's lifecycle, with precomputed `latestStatusUpdate` and `predictedEta`.
* **Dock Appointments (8)**: 2 seeded slots per warehouse (`DOCK-01`, `DOCK-02`) across `wh-01`..`wh-04`,
  linked to seeded shipments.
* **LTL Rate Quotes (4)**: 1 deterministic seeded quote per warehouse (`wh-01`..`wh-04`) to sample
  clients (`c001`..`c004`).

## Endpoints

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/v4/oauth2/token` | Form-encoded OAuth 2.0 `client_credentials` token endpoint |
| GET | `/api/v4/shipments` | Paginated (`page`, `size`), filter by `mode`, `status`, `carrierScac`, `warehouseId`, `clientId`, `identifierType`/`identifierValue`, `billOfLading`, `orderNumber`, `proNumber`, `containerId` |
| POST | `/api/v4/shipments` | Create multimodal shipment (`TL`, `LTL`, `PARCEL`, `OCEAN`, `AIR`) with stops, identifiers, equipment, attributes, initial `predictedEta` |
| GET, PUT, DELETE | `/api/v4/shipments/{id}` | Read, update (recalculates ETA), or delete shipment (`DELETE` requires admin/app-only/Basic) |
| GET | `/api/v4/shipments/{id}/tracking` | Full tracking view with stops, `latestStatusUpdate`, `predictedEta`, and ordered events |
| GET | `/api/v4/shipments/{id}/eta` | Current `predictedEta` with `delayRisk` (`ON_TIME`, `AT_RISK`, `LATE`), `delayMinutes`, `distanceRemainingKm`, and latest GPS position |
| GET, POST | `/api/v4/shipments/{id}/events` | List paginated telemetry events or append carrier milestone/GPS/exception event (recomputes ETA & delay risk) |
| POST | `/api/v4/ltl/quotes/rates/query` | Multi-carrier LTL/TL rate quote (`FEDX`, `ODFL`, `XPO`, `SAIA`) using weight, NMFC `freightClass` (`50..500`), `packagingType`, and `accessorialServices` |
| GET | `/api/v4/ltl/quotes/rates`, `/api/v4/ltl/quotes/rates/{quote_id}` | List or retrieve stored rate quotes (RBAC-scoped) |
| GET, POST | `/api/v4/appointments` | List or schedule warehouse dock appointments (`DOCK-01`..`DOCK-08`) with `409 Conflict` overlap detection |
| GET, PATCH, DELETE | `/api/v4/appointments/{id}` | Retrieve, reschedule, transition status (`SCHEDULED` → `CHECKED_IN` → `IN_PROGRESS` → `CHECKED_OUT`/`COMPLETED` or `CANCELLED`), or delete appointment |
| GET, POST | `/api/v4/webhooks` | List or register webhook subscriptions (admin/app-only/Basic only) |
| GET, DELETE | `/api/v4/webhooks/{id}` | Retrieve or remove webhook subscription (admin/app-only/Basic only) |

Pagination across list endpoints uses 0-based `page` (default `0`) and `size` (`1..100`, default
`25`) returning `{"results": [...], "totalCount": N, "page": P, "size": S, "hasMore": bool}`.

## Webhooks and signature scheme

Supported event types: `SHIPMENT_STATUS_UPDATE`, `SHIPMENT_ETA_UPDATE`, `SHIPMENT_EXCEPTION`,
`SHIPMENT_DELIVERED`, and `APPOINTMENT_UPDATED`.

Deliveries are sent through `ctx.webhooks.deliver(...)` with:
* `X-P44-Signature`: lowercase hex HMAC-SHA256 of the raw JSON request body keyed with the
  subscription's `secret`.
* `X-P44-Event-Type`: event type string.
* `X-P44-Delivery-Id`: unique UUID for the delivery attempt.

## Control-plane actions

Invoke via `POST /_emulator/actions/<name>`:

* `post_milestone`: `{"shipmentId": "...", "eventType": "IN_TRANSIT", "geoCoordinates": {"latitude": ..., "longitude": ...}, "description": "..."}` — records a carrier milestone/GPS telemetry update, recalculates `predictedEta` and `delayRisk`, and fires status/ETA webhooks.
* `trigger_delay`: `{"shipmentId": "...", "eventType": "DELAYED_TRAFFIC" | "CUSTOMS_HOLD", "delayMinutes": 180}` — transitions shipment to `EXCEPTION`, shifts `predictedEta` forward, updates `delayRisk` (`AT_RISK`/`LATE`), and emits `SHIPMENT_EXCEPTION`, `SHIPMENT_ETA_UPDATE`, and `SHIPMENT_STATUS_UPDATE` webhooks.
* `deliver_shipment`: `{"shipmentId": "...", "signedBy": "..."}` — records `DELIVERED` at destination coordinates, zeroes `distanceRemainingKm`, and emits `SHIPMENT_DELIVERED` and `SHIPMENT_STATUS_UPDATE` webhooks.

## Known gaps

* ETA recalculation and LTL rate distance estimates use great-circle haversine distances and
  per-mode average speeds rather than live road-network routing, ELD telemetry feeds, or carrier
  tariff tables.
* Ocean vessel schedules, AIS feeds, multi-leg intermodal container transshipments, and carrier
  dispatch/BOL PDF generation are not emulated.
* No official Project44 Python SDK is installed in the repo's `sdk` dependency group; contract
  verification runs over HTTP in [tests/providers/project44/](../../tests/providers/project44/).
