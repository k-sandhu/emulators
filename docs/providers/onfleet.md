# Onfleet Dispatch & Routing

Provider `onfleet` emulates the Onfleet Logistics Planning & Dispatching REST API v2 on
`onfleet.com` and `api.onfleet.com` via the emulator transport, gateway prefix `/onfleet`,
or dedicated port `44149`.

## Authentication and RBAC

* **HTTP Basic API Key**: username `onfleet_test_key_local` with an empty password (override
  with `EMULATORS_ONFLEET_API_KEY`). Grants full organization administrator access.
* **Control-plane Bearer tokens** (`POST /_emulator/tokens`):
  * App-only tokens (`{"app_only": true}`) and super-admin employees (`p035` Arjun Mehta,
    `p036` Sarah Johansson): full organization access.
  * Standard dispatchers (delegated team managers: `p004`/`p006` Toronto, `p005`/`p018` New
    York, `p012`/`p021` Chicago, `p022` London): scoped to their assigned team(s) for tasks,
    workers, containers, dispatch, and route plans; receive `403` on organization-level admin
    CRUD (`admins`, `hubs`, `teams`, `webhooks`) or other teams' resources.
* Missing, invalid, or expired credentials return `401` with the Onfleet error envelope:
  `{"code": ..., "message": {"error": <int>, "message": ..., "cause": ..., "request": ...}}`.

## Seeded data

Seeded deterministically from `ctx.world` (*Halcyon Advisory Group*):

* **Organization**: `Halcyon Advisory Group` (`W1M2y0yzcuAiqaTvupcejMYC`, `dispatch@halcyonadvisory.example`).
* **Hubs (4 depots)**:
  * Toronto (HQ) Depot (`5APTwUuicuAOEIxoundVo5R3`, `[-79.3802, 43.6476]`)
  * New York Depot (`GFX3nF5DbXfpBG75TbbgGiZx`, `[-73.9857, 40.7484]`)
  * Chicago Depot (`TWPilM4yMGrSCvZ90tjA7713`, `[-87.6359, 41.8789]`)
  * London Depot (`EC3WX3ATmt5wa1cFiapuE0SL`, `[-0.0803, 51.5145]`)
* **Teams (4 regional fleets)**:
  * Toronto Metro Fleet (`wFJo7He216z1qO3B1B2OqIdM`)
  * New York Dispatch (`6sLfrtjs7ydwSDsWFtJp92P7`)
  * Chicago Freight (`Nj9xVya2m9FcT7aD5M24i2tN`)
  * London Courier Ops (`2a7lRZUaDBO8eZ21FuxFHXFU`)
* **Administrators (9)**: 2 `super` (`arjun.mehta@halcyonadvisory.example`,
  `sarah.johansson@halcyonadvisory.example`) and 7 `standard` regional dispatch managers
  (e.g. `daniel.kowalski@halcyonadvisory.example`, `sofia.alvarez@halcyonadvisory.example`).
* **Workers (12 drivers)**: 3 active employees per regional team (2 on duty, 1 off duty) with
  `CAR`/`TRUCK`/`MOTORCYCLE`/`BICYCLE` vehicles, capacities, `[lng, lat]` locations near their
  hub, schedules, and analytics.
* **Recipients & Destinations**: all 24 world clients and their primary contacts with fictional
  `555-01XX` / `+442079460XXX` phone numbers and city-local `[lng, lat]` coordinates.
* **Tasks (24)**: distributed across states `0` (Unassigned, 6), `1` (Assigned, 8), `2`
  (Active, 4), and `3` (Completed, 6), including linked `pickupTask` → dependent dropoff pairs
  (e.g. `CXlhYPhIrSWl2UgPFu1CkNff` / `cc9d063b` → `b2cgFCRJ4n2qSYpkEXZdouS8` / `d903253c`).
* **Route Plans (2)**: Toronto active route and New York pending route.

IDs are 24-character alphanumeric strings, task `shortId` values are 8-character lowercase hex,
timestamps are Unix epoch milliseconds, and coordinates are GeoJSON `[longitude, latitude]`.

## Endpoints

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/v2/auth/test` | Returns `Hello organization 'Halcyon Advisory Group' with key '<key>'.` |
| GET | `/api/v2/organization`, `/api/v2/organizations/{id}` | Organization profile |
| GET, POST | `/api/v2/admins` | List or create super/standard administrators |
| PUT, DELETE | `/api/v2/admins/{id}` | Update or delete administrator (super-admin only) |
| GET, POST, PUT | `/api/v2/hubs`, `/api/v2/hubs/{id}` | Depot CRUD with `[lng, lat]` coordinates |
| GET, POST, PUT, DELETE | `/api/v2/teams`, `/api/v2/teams/{id}` | Regional dispatch team CRUD |
| GET | `/api/v2/teams/{id}/tasks` | Unassigned tasks queued on team container |
| POST | `/api/v2/teams/{id}/estimate` | Delivery ETA & distance estimate from nearest on-duty driver |
| POST | `/api/v2/teams/{id}/dispatch` | Capacity-, window-, and distance-aware auto-dispatch |
| GET, POST, PUT, DELETE | `/api/v2/workers`, `/api/v2/workers/{id}` | Driver & vehicle CRUD (`teams`, `states`, `phones` filters) |
| GET | `/api/v2/workers/location` | Haversine radius search (`longitude`, `latitude`, `radius` meters) |
| GET | `/api/v2/workers/{id}/tasks` | Worker's ordered assigned/active tasks |
| GET, POST | `/api/v2/workers/{id}/schedule` | Shift schedule entries (`[startMs, endMs]`) |
| PUT | `/api/v2/workers/{id}/metadata` | Replace worker metadata array |
| GET, POST | `/api/v2/destinations`, `/api/v2/destinations/{id}` | Structured or unparsed address with deterministic geocoding |
| GET, POST, PUT | `/api/v2/recipients`, `/api/v2/recipients/{id}` | Recipient CRUD (phone-based upsert on inline task creation) |
| GET | `/api/v2/recipients/name/{name}`, `/phone/{phone}` | Case-insensitive name and normalized phone lookup |
| POST | `/api/v2/tasks` | Create task (inline or ID dest/recipient, dependencies, requirements, barcodes, `container`, `autoAssign`) |
| GET | `/api/v2/tasks/all` | Required `from` (ms), optional `to`, `state` (`0,1,2,3`), `worker`, `lastId` cursor pagination (64/page) |
| GET, PUT, DELETE | `/api/v2/tasks/{id}`, `/api/v2/tasks/shortId/{shortId}` | Read, update (blocks completed), delete (blocks active/completed) |
| POST | `/api/v2/tasks/batch` | Synchronous batch up to 50 tasks |
| POST, GET | `/api/v2/tasks/batch-async`, `/tasks/batch/{jobId}` | Async batch returning `202` + pollable job status |
| POST | `/api/v2/tasks/{id}/clone` | Clone as unassigned task (emits trigger 13 & 6) |
| POST | `/api/v2/tasks/{id}/complete` | Force complete/fail (enforces pickup→dropoff dependency order) |
| POST | `/api/v2/tasks/autoAssign` | `distance` or `load` assignment respecting `maxAssignedTaskCount` & `capacity` |
| POST | `/api/v2/tasks/metadata` | Query tasks matching all metadata filters |
| GET, PUT | `/api/v2/containers/{type}/{id}` | `organizations`/`teams`/`workers` queues: replace `[...]`, insert `[idx, ...]`, append `[-1, ...]` |
| GET, POST, PUT, DELETE | `/api/v2/routePlans`, `/api/v2/routePlans/{id}` | Route plan CRUD with `taskStates`, distance & duration metrics |
| POST, PUT | `/api/v2/routePlans/{id}/tasks` | Append/insert (`POST`) or replace (`PUT`) route plan tasks |
| POST | `/api/v2/optimize` | Nearest-neighbor + 2-opt haversine optimizer with stop ETAs and optional `apply` |
| GET | `/api/v2/webhooks/secret` | Returns 128-char hex organization webhook signing secret |
| GET, POST, DELETE | `/api/v2/webhooks`, `/api/v2/webhooks/{id}` | Webhook subscriptions with `GET ?check=<challenge>` handshake |

## Webhooks and signature scheme

Creating a webhook sends `GET <url>?check=<challenge>` via `ctx.webhooks.request(...)` and
requires HTTP `200` with body equal to `<challenge>` (`400` otherwise). Supported triggers:
`0` (`taskStarted`), `1` (`taskEta`, with `threshold` seconds), `2` (`taskArrival`),
`3` (`taskCompleted`), `4` (`taskFailed`), `5` (`workerDuty`), `6` (`taskCreated`),
`7` (`taskUpdated`), `8` (`taskDeleted`), `9` (`taskAssigned`), `10` (`taskUnassigned`),
`13` (`taskCloned`), `14` (`workerCreated`), `15` (`workerDeleted`),
`16` (`autoDispatchJobCompleted`), `29` (`routePlanCreated`), `30` (`routePlanStarted`),
`31` (`routePlanCompleted`), and `32` (`routePlanUpdated`).

Each delivery includes `X-Onfleet-Signature`, computed as the lowercase hex HMAC-SHA512 digest
of the raw JSON request body keyed with the **hex-decoded** organization secret from
`GET /api/v2/webhooks/secret` (`hmac.new(bytes.fromhex(secret), body, hashlib.sha512).hexdigest()`).

## Control-plane actions

Invoke via `POST /_emulator/actions/<name>`:

* `start_task`: `{"taskId": "..."}` — transitions state `1 → 2`, sets worker `activeTask`,
  computes ETA (epoch ms), emits trigger `0` (and `30` if a route plan starts).
* `arrive_task`: `{"taskId": "...", "location": [lng, lat]}` — logs arrival on an active task,
  emits trigger `2`.
* `complete_task`: `{"taskId": "...", "notes": "...", "signatureUploadId": "...", "photoUploadIds": [...]}`
  — enforces dependencies, transitions to state `3` with POD, updates worker analytics, emits
  trigger `3` (and `31` if a route plan finishes).
* `fail_task`: `{"taskId": "...", "notes": "...", "failureReason": "..."}` — transitions to
  state `3` with `success=False`, updates worker analytics, emits trigger `4`.
* `update_worker_location`: `{"workerId": "...", "location": [lng, lat]}` — updates worker GPS
  and `timeLastSeen`, recomputes active task ETA, and fires trigger `1` (`taskEta`) when
  remaining seconds drop to or below the webhook `threshold`.
* `set_worker_duty`: `{"workerId": "...", "onDuty": true}` — toggles worker duty status and
  emits trigger `5`.

## Known gaps

* Routing, ETAs, and 2-opt optimization use great-circle haversine distances and per-vehicle
  average speeds rather than live road-network graphs or traffic feeds.
* No hosted `/track/{shortId}` HTML tracking page, SMS/push delivery, delegatee cross-org task
  sharing, proof-of-delivery binary image uploads, or GraphQL/SDK-specific extensions.
* No `pyonfleet` SDK dependency is installed in the repo's `sdk` group; contract verification
  runs over HTTP in [tests/providers/onfleet/](../../tests/providers/onfleet/).
