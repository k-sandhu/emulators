# Samsara Fleet & Dispatch

Provider `samsara` emulates the Samsara Fleet, Telematics & Dispatch REST API on
`api.samsara.com` and `api.eu.samsara.com` via the emulator transport, gateway prefix
`/samsara`, or dedicated port `44154`.

## Authentication and RBAC

* **Bearer API Token**: `Authorization: Bearer samsara_api_local` (override with
  `EMULATORS_SAMSARA_API_KEY`). Grants full organization fleet administrator access.
* **OAuth 2.0**:
  * `GET /oauth2/authorize` — headless-friendly with `login_hint=<person_id|email>` (or renders
    an interactive account picker when omitted).
  * `POST /oauth2/token` — supports `client_credentials` (app-only, full fleet access),
    `authorization_code` (with optional PKCE), and `refresh_token` grants via form-encoded or
    JSON bodies (HTTP Basic or body `client_id`/`client_secret`).
  * `POST /oauth2/revoke` — revokes an issued access or refresh token.
* **Control-plane tokens** (`POST /_emulator/tokens`):
  * App-only tokens (`{"app_only": true}`) and admin employees (`p035` Arjun Mehta,
    `p036` Sarah Johansson): full fleet read/write access across all depots, vehicles, drivers,
    addresses, routes, HOS records, and webhooks.
  * Delegated non-admin employees (e.g. `p018` Maya Chen, `maya.chen@halcyonadvisory.example`,
    New York office / `dep-02`): scoped to their office/depot tag for reading vehicles,
    drivers, locations, telematics stats, HOS clocks/logs, and managing routes within their
    depot; receive `403` when reading/modifying other depots' resources or modifying vehicles,
    drivers, or webhooks.
* Errors return the Samsara envelope: `{"message": "...", "requestId": "<uuid>"}`.

## Seeded data

Seeded deterministically (< 0.05s) from `ctx.world` (*Halcyon Advisory Group*):

* **Depot Tags (4)**: one per `ctx.world.fleet_depots` (`dep-01` Toronto (HQ) Dispatch Hub,
  `dep-02` New York Dispatch Hub, `dep-03` Chicago Dispatch Hub, `dep-04` London Dispatch Hub).
* **Vehicles (12)**: projected 1-to-1 from `ctx.world.fleet_vehicles` (`veh-001` .. `veh-012`,
  e.g. `TOR-VAN-01`, plate `HAG-101`, `Ford E-Transit Cargo`) with deterministic 15-digit
  numeric Samsara IDs, `externalIds: {"worldVehicleId": ..., "depotId": ...}`, depot tags,
  gateway serials, `staticAssignedDriver`, and initial GPS/odometer/fuel/engine telematics.
* **Drivers (12)**: projected 1-to-1 from `ctx.world.fleet_drivers` + `ctx.world.person(d.person_id)`
  (`drv-001` .. `drv-012`, e.g. `eleanor.whitfield`, `CDL-TO-50001`) with `eldSettings`,
  `staticAssignedVehicle`, depot tags, and HOS clocks/logs derived from
  `hos_driving_remaining_min` and `hos_shift_remaining_min`.
* **Addresses & Geofences (28)**: 4 fleet depot yards (250 m circular geofence) plus all 24
  world clients (150 m circular geofence).
* **Dispatch Routes (4)**: projected from `ctx.world.route_plans` (`rp-001` .. `rp-004`) and
  `ctx.world.dispatch_stops` (`stp-0001` .. `stp-0024`), including stop states, windows,
  `singleUseLocation`, `address` references, ETAs, and initial `routeCreated` audit log entries.

Single-resource endpoints (`/fleet/vehicles/{id}`, `/fleet/drivers/{id}`, `/addresses/{id}`,
`/fleet/routes/{id}`) accept both native 15-digit Samsara IDs and Samsara's
`externalIdKey:externalIdValue` syntax (for example `worldVehicleId:veh-001` or
`worldDriverId:drv-001`).

## Endpoints

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/oauth2/authorize` | OAuth 2.0 authorization endpoint (`login_hint` supported) |
| POST | `/oauth2/token` | OAuth 2.0 `client_credentials`, `authorization_code`, `refresh_token` |
| POST | `/oauth2/revoke` | Revoke an OAuth access or refresh token |
| GET | `/tags` | List depot/office tags (cursor-paginated) |
| GET | `/fleet/vehicles` | List vehicles (`limit` 1..512, `after`, `tagIds`, `createdAfterTime`, `updatedAfterTime`) |
| GET, PATCH | `/fleet/vehicles/{id}` | Retrieve or update vehicle metadata, tags, odometer, or `staticAssignedDriverId` (admin write) |
| GET | `/fleet/vehicles/locations` | Current GPS snapshot (`latitude`, `longitude`, `heading`, `speed`, `reverseGeo`, `time`) |
| GET | `/fleet/vehicles/locations/feed` | Incremental cursor feed (`after` returns only location updates since cursor) |
| GET | `/fleet/vehicles/stats` | Required `types=` (`gps`, `obdOdometerMeters`, `fuelPercents`, `engineStates`, `gpsOdometerMeters`, `faultCodes`) |
| GET, POST | `/fleet/drivers` | List (`driverActivationStatus`, `tagIds`) or create driver (admin write; initializes HOS) |
| GET, PATCH | `/fleet/drivers/{id}` | Retrieve or update driver profile, activation status, or `staticAssignedVehicleId` (admin write) |
| GET | `/fleet/hos/clocks` | Current duty status and remaining drive/shift/cycle/break clocks in milliseconds |
| GET | `/fleet/hos/logs` | Driver HOS duty segments (`driverIds`, `tagIds`, `startTime`, `endTime`) |
| GET, POST | `/addresses` | List or create circular (`circle`) or polygon (`polygon.vertices`) geofenced addresses |
| GET, PATCH, DELETE | `/addresses/{id}` | Retrieve, update, or delete an address/geofence |
| GET, POST | `/fleet/routes` | List (`startTime`, `endTime`, `tagIds`) or create dispatch routes with stops |
| GET, PATCH, DELETE | `/fleet/routes/{id}` | Retrieve, update, or delete a dispatch route (depot-scoped for non-admins) |
| GET | `/fleet/routes/audit-logs/feed` | Incremental cursor feed of route create/update/stop/delete audit events |
| GET, POST | `/webhooks` | List or create webhook subscriptions with base64 `secretKey` (admin only) |
| GET, PATCH, DELETE | `/webhooks/{id}` | Retrieve, update, or delete a webhook subscription (admin only) |

All list and feed endpoints return the Samsara cursor envelope:
`{"data": [...], "pagination": {"endCursor": "...", "hasNextPage": <bool>}}` with `limit`
(`1..512`, default `100`) and `after`.

## Webhooks and signature scheme

Supported event types:
`RouteStopArrival`, `RouteStopDeparture`, `RouteStopETA`, `GeofenceEntry`, `GeofenceExit`,
`VehicleFault`, and `DriverDutyStatusChanged`.

Each delivery includes:
* `X-Samsara-Timestamp`: Unix epoch seconds as a decimal string.
* `X-Samsara-Signature`: `v1=<hmac_sha256_hex>` computed over `f"v1:{timestamp}:{raw_body}"`
  keyed with the **base64-decoded** webhook `secretKey`
  (`hmac.new(base64.b64decode(secretKey), f"v1:{ts}:".encode() + body, hashlib.sha256).hexdigest()`).
* Any configured `customHeaders` on the webhook subscription.

## Control-plane actions

Invoke via `POST /_emulator/actions/<name>`:

* `move_vehicle`: `{"vehicleId": "...", "latitude": 43.68, "longitude": -79.62, "speed": 45, "fuelPercent": 75, "engineState": "On", "faultCode": "P0420"}` — updates GPS, odometer, fuel, and engine state, appends to `/fleet/vehicles/locations/feed`, evaluates all circular and polygon geofences (emitting `GeofenceEntry` / `GeofenceExit`), recomputes active route stop ETA (emitting `RouteStopETA`), and optionally emits `VehicleFault`.
* `arrive_stop`: `{"routeId": "...", "stopId": "..."}` — transitions stop to `arrived`, records `actualArrivalTime` (and `actualRouteStartTime`), appends `stopArrived` audit log, and emits `RouteStopArrival`.
* `depart_stop`: `{"routeId": "...", "stopId": "...", "state": "departed"}` — transitions stop to `departed` (or `completed` / `skipped`), records `actualDepartureTime`, advances the next `scheduled` stop to `enRoute` with fresh ETA, records `actualRouteEndTime` once all stops finish, appends `stopDeparted` audit log, and emits `RouteStopDeparture`.
* `change_duty_status`: `{"driverId": "...", "hosStatusType": "sleeperBed", "remark": "..."}` — updates `currentDutyStatus` (`driving`, `onDuty`, `sleeperBed`, `offDuty`), closes the prior HOS log segment and opens a new one, and emits `DriverDutyStatusChanged`.

## Known gaps

* No historical telematics query endpoints (`/fleet/vehicles/stats/history`,
  `/fleet/vehicles/locations/history`), camera media/safety events, DVIRs, trailers/assets,
  IFTA reports, or tachometer/tachograph EU-specific feeds.
* No Samsara SDK contract test (no official Python SDK package in the `sdk` dependency group).
* Distance/ETA estimation uses straight-line haversine distance rather than road-network routing.
* HOS remaining clocks do not auto-decrement in real time with `ctx.clock` ticks; pass explicit
  remaining-ms overrides to `change_duty_status` when testing HOS countdown edge cases.
