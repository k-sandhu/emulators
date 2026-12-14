# PagerDuty Incident Management

Provider `pagerduty` emulates the PagerDuty REST API v2, Events API v2, and Webhooks v3 on
`api.pagerduty.com` and `events.pagerduty.com` via the emulator transport, gateway prefix
`/pagerduty`, or dedicated port `44161`.

## Authentication and Permissions

* **REST API v2 (`api.pagerduty.com`)**:
  * PagerDuty token scheme: `Authorization: Token token=pd_test_token_local` (override with
    `EMULATORS_PAGERDUTY_API_KEY`). Grants full account-level admin privileges.
  * OAuth / control-plane bearer token: `Authorization: Bearer <token>` minted via
    `POST /_emulator/tokens` (supports `user` by world person id like `"p035"`, PagerDuty user
    id, or email; `app_only: true`; and `scopes`).
  * **RBAC**:
    * Account API key, `app_only` tokens, and admin/owner users (`p001` Eleanor Whitfield,
      `p035` Arjun Mehta, `p036` Sarah Johansson) have full read/write access across all
      resources including teams, services, escalation policies, and webhook subscriptions.
    * Standard delegated users (e.g. `p039` Liam Fitzgerald) can read all directory/incident
      resources and manage incidents, notes, snooze, and merge, and receive `403` on admin-only
      endpoints (`POST /teams`, `POST /escalation_policies`, `POST/PUT /services`,
      `POST/DELETE /webhook_subscriptions`).
    * Read-only scoped tokens (`scopes: ["read_only"]`) receive `403` on all write requests.
  * **`From` header**: Write operations on incidents (`POST /incidents`, `PUT /incidents`,
    `PUT /incidents/{id}`, `POST /incidents/{id}/notes`, `POST /incidents/{id}/snooze`,
    `PUT /incidents/{id}/merge`) accept `From: <user_email>`, validate the email against seeded
    users (`400` if unknown), and record that user as the actor on acknowledgements, notes,
    status changes, and log entries. When omitted, falls back to the delegated token user or
    default admin (`arjun.mehta@halcyonadvisory.example`).
* **Events API v2 (`events.pagerduty.com` / `POST /v2/enqueue`)**:
  * No `Authorization` header required. Authenticated via `routing_key` in the JSON body,
    matched against each service's Events API v2 `integration_key`.
* **Error envelopes**:
  * REST API v2: `{"error": {"message": "...", "code": <int>, "errors": [...]}}` (e.g. `2001`
    invalid input, `2006` unauthorized, `2010` forbidden, `2100` not found).
  * Events API v2: `{"status": "invalid event", "message": "...", "errors": [...]}`.

## Seeded Data

Seeded deterministically (< 0.05s) from `ctx.world` (*Halcyon Advisory Group*):

* **Users (45)**: All `ctx.world.active_employees` with PagerDuty `P...` IDs, emails, time
  zones, roles (`owner`, `admin`, `manager`, `user`), team references, contact methods, and
  notification rules (e.g. `arjun.mehta@halcyonadvisory.example` admin,
  `sarah.johansson@halcyonadvisory.example` admin, `maya.chen@halcyonadvisory.example` manager).
* **Teams (8)**: All `ctx.world.departments` (`Executive Office`, `Audit & Assurance`, `Tax`,
  `Advisory`, `Finance & Operations`, `People & Culture`, `Technology`,
  `Business Development & Marketing`) with parent hierarchy and member linkage.
* **Schedules (4)**: Weekly rotating schedules computed dynamically against `ctx.clock`:
  * `Platform & Core SRE Primary` (`p035`..`p039`)
  * `Clinical & Data Systems On-Call` (`p038`, `p024`, `p036`, `p037`)
  * `Operations & Fulfillment On-Call` (`p002`, `p026`, `p029`, `p039`)
  * `Executive & Incident Command` (`p035`, `p002`, `p018`, `p001`)
* **Escalation Policies (4)**: Each with L1 and L2 escalation rules:
  * `Platform & Core Infrastructure`
  * `Clinical LIS Escalation`
  * `Warehouse & Fulfillment Escalation`
  * `Logistics & Storage Escalation`
* **Services (5)**: Operational services, each provisioned with an Events API v2 integration key:

| Service | Routing Key (`integration_key`) | Escalation Policy |
| --- | --- | --- |
| `Halcyon Core API` | `rk_halcyon_platform` | `Platform & Core Infrastructure` |
| `Clinical LIS Gateway` | `rk_clinical_lis` | `Clinical LIS Escalation` |
| `WMS Inventory Engine` | `rk_wms_fulfillment` | `Warehouse & Fulfillment Escalation` |
| `Logistics Dispatch Router` | `rk_dispatch_ops` | `Logistics & Storage Escalation` |
| `SFTP & Storage Cluster` | `rk_sftp_storage` | `Logistics & Storage Escalation` |

* **Incidents (6)**: Seeded across all 5 services (`#1`..`#6`: 2 `triggered`, 2 `acknowledged`,
  2 `resolved`) with linked alerts, notes, and log entries.

## Endpoints

All list endpoints support PagerDuty pagination: `limit` (`1..100`, default `25`), `offset`
(default `0`), `total=true` (returns integer count; otherwise `null`), and `more: bool`.

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/users` | List users (`query`, `team_ids[]`) |
| GET | `/users/me` | Current user from delegated token, `From` header, or default admin |
| GET | `/users/{id}` | Retrieve a user |
| GET, POST | `/teams` | List (`query`) or create a team (admin write) |
| GET | `/teams/{id}` | Retrieve a team |
| GET | `/teams/{id}/members` | List team members |
| GET, POST | `/escalation_policies` | List (`query`, `user_ids[]`, `team_ids[]`) or create policy (admin write) |
| GET | `/escalation_policies/{id}` | Retrieve an escalation policy |
| GET | `/schedules` | List schedules (`query`) |
| GET | `/schedules/{id}` | Retrieve schedule with dynamically rendered entries (`since`, `until`, `time_zone`) |
| GET | `/oncalls` | Compute on-calls against `ctx.clock` (`schedule_ids[]`, `escalation_policy_ids[]`, `user_ids[]`, `since`, `until`, `earliest`) |
| GET, POST | `/services` | List (`query`, `team_ids[]`) or create a service with an Events v2 integration key (admin write) |
| GET, PUT | `/services/{id}` | Retrieve or update a service (admin write) |
| GET, POST, PUT | `/incidents` | List (`statuses[]`, `service_ids[]`, `team_ids[]`, `user_ids[]`, `urgencies[]`, `incident_key`, `since`, `until`, `sort_by`), create, or bulk-update incidents |
| GET, PUT | `/incidents/{id}` | Retrieve or update an incident (`triggered` -> `acknowledged` -> `resolved`, urgency, escalation_level, assignments) |
| GET, POST | `/incidents/{id}/notes` | List or add incident notes (emits `incident.annotated`) |
| GET | `/incidents/{id}/alerts` | List incident alerts (`statuses[]`) |
| GET | `/incidents/{id}/log_entries` | List incident audit log entries (`is_overview`, `since`, `until`) |
| POST | `/incidents/{id}/snooze` | Snooze an open incident for `duration` seconds; automatically re-triggers when `ctx.clock` passes the snooze deadline |
| PUT | `/incidents/{id}/merge` | Merge open `source_incidents` into target incident, moving alerts and resolving sources |
| POST | `/v2/enqueue` | Events API v2 (`trigger` with `dedup_key` deduplication, `acknowledge`, `resolve`) returning `202 Accepted` |
| GET, POST | `/webhook_subscriptions` | List or create Webhooks v3 subscriptions (admin write; `secret` returned on creation only) |
| GET, DELETE | `/webhook_subscriptions/{id}` | Retrieve or delete a Webhooks v3 subscription (admin write) |

## Webhooks v3 and Signature Scheme

Supported events:
`incident.triggered`, `incident.acknowledged`, `incident.resolved`, `incident.escalated`,
`incident.annotated` (plus optional `incident.reassigned`, `incident.merged`,
`incident.priority_updated`, `incident.reopened`).

Subscriptions support account-wide (`account_reference`), service-scoped (`service_reference`),
and team-scoped (`team_reference`) filters as well as `custom_headers`.

Each delivery is signed with real PagerDuty Webhooks v3 HMAC-SHA256:
* `X-PagerDuty-Signature: v1=<hmac_sha256_hex>` computed as
  `hmac.new(secret.encode(), raw_body_bytes, hashlib.sha256).hexdigest()`
* `X-Webhook-Id: <event_uuid>`

## Control-Plane Actions

Invoke via `POST /_emulator/actions/<name>`:

* `trigger_event`: Simulates an Events API v2 enqueue (`routing_key` or `service_id`,
  `event_action` defaulting to `"trigger"`, `dedup_key`, `summary`, `source`, `severity`,
  `custom_details`). Returns the Events v2 response alongside the resulting `incident` and `alert`.
* `escalate_incident`: Escalates an open incident (`incident_id`, optional `escalation_level`)
  to the next rule in its escalation policy, reassigns it to that level's current on-call
  responder(s), appends an `escalate_log_entry`, and emits `incident.escalated`.

## Known Gaps

* No PagerDuty OAuth 2.0 interactive consent/token endpoints (`/oauth/authorize`, `/oauth/token`);
  use `Token token=...` or mint Bearer tokens via `POST /_emulator/tokens`.
* No schedule override creation (`POST /schedules/{id}/overrides`), maintenance windows,
  event orchestrations/rulesets, response plays, priorities CRUD, or Change Events API (`/v2/change/enqueue`).
* No official PagerDuty SDK contract test in `tests/sdk/` (no PagerDuty SDK package is installed
  in the repository's `sdk` dependency group).
* Auto-resolve timeout and acknowledgement timeout timers are stored on services but do not
  fire asynchronously in the background (snooze expiration is evaluated lazily against `ctx.clock`).

## Compatibility notes

Creating a note or webhook subscription returns 200. Snoozing returns 201. The incident list tool accepts query_model and the note tool also accepts add_note_to_incident.
