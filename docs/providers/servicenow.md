# ServiceNow ITSM & Knowledge Base

High-fidelity local emulator of the ServiceNow REST Table API (`/api/now/table/{table}`),
Aggregate Stats API (`/api/now/stats/{table}`), OAuth 2.0 endpoints, and a native MCP 2025-03-26
server for Halcyon Advisory Group.

## Hosts and routing

* **Provider name:** `servicenow`
* **Dedicated port:** `44164`
* **Real vendor hostnames:** `halcyonadvisory.service-now.com`, `*.service-now.com`
* **Prefix mode:** `http://localhost:44080/servicenow`

All pagination `Link` headers, `Location` headers, and reference field `link` URLs use
`external_base(request)` so they work unchanged in host mode, prefix mode, and dedicated-port mode.

## Authentication and test credentials

| Mechanism | Credentials / Endpoint | Notes |
| --- | --- | --- |
| HTTP Basic (admin) | `admin:admin` | Override password via `EMULATORS_SERVICENOW_ADMIN_PASSWORD` |
| HTTP Basic (employee) | `<user_name>:halcyon` (e.g. `maya.chen:halcyon`) | Override via `EMULATORS_SERVICENOW_USER_PASSWORD`; inactive employees get `401` |
| OAuth 2.0 Authorize | `GET /oauth_auth.do` | Supports PKCE (`S256` / `plain`), `state`, and `login_hint=<user_name\|email\|p018>` (renders account picker HTML if omitted) |
| OAuth 2.0 Token | `POST /oauth_token.do` | Supports `authorization_code`, `password`, `client_credentials`, and rotating `refresh_token` (`servicenow-emulator-client` / `servicenow-emulator-secret`; lenient clients accepted) |
| Control plane | `POST /_emulator/tokens` | Mint delegated (`{"user": "p018"}`) or app-only (`{"app_only": true}`) Bearer tokens |

### Role, group, and KB user-criteria ACLs

* **`admin`, `itil`, and `app_only` principals** (e.g., `admin`, `arjun.mehta`, `sarah.johansson`, `kwame.asante`, `liam.fitzgerald`) see all incidents, change requests, directory tables, journal entries (`work_notes` + `comments`), and all Knowledge Base articles (including drafts and restricted KBs).
* **Standard employees** (`snc_internal`, e.g. `p018` Maya Chen, `p031` Olivia Grant, `p040` Natalie Cho):
  * `incident`: only incidents where they are `caller_id`, `opened_by`, or `assigned_to`. Other incidents are excluded from lists/`X-Total-Count`/stats and return `403` on direct `GET`/`PATCH`/`PUT`/`DELETE`.
  * `kb_knowledge` & `kb_knowledge_base`: fail-closed evaluation of `can_read_user_criteria` (group membership, department, or role) plus `workflow_state=published`. Direct `GET` on restricted Security/HR KB articles or drafts returns `403`.
  * `sys_journal_field`: only `element=comments` on records they can read (`work_notes` hidden; direct `GET` returns `403`).

## Endpoints

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/oauth_auth.do` | OAuth 2.0 authorization endpoint with PKCE & `login_hint` |
| `POST` | `/oauth_token.do` | OAuth 2.0 token endpoint (`authorization_code`, `password`, `client_credentials`, `refresh_token`) |
| `GET` | `/api/now/table/{table}` | Query table with `sysparm_query`, `sysparm_limit`, `sysparm_offset`, `sysparm_fields`, `sysparm_display_value` (`false`/`true`/`all`), `sysparm_exclude_reference_link`; returns `X-Total-Count` and RFC 5988 `Link` headers |
| `POST` | `/api/now/table/{table}` | Create record (`201 Created` + `Location` header; auto-numbers `INC`, `CHG`, `KB`; appends `sys_journal_field` entries) |
| `GET` | `/api/now/table/{table}/{sys_id}` | Fetch single record (enforces fail-closed ACLs) |
| `PATCH`, `PUT` | `/api/now/table/{table}/{sys_id}` | Partial update (updates `sys_updated_on`, appends `sys_journal_field` on `comments`/`work_notes`, auto-sets `active=false` on Close) |
| `DELETE` | `/api/now/table/{table}/{sys_id}` | Delete record (`204 No Content`; privileged only) |
| `GET` | `/api/now/stats/{table}` | Aggregate API (`sysparm_query`, `sysparm_count`, `sysparm_group_by`, `sysparm_avg_fields`, `sysparm_min_fields`, `sysparm_max_fields`, `sysparm_sum_fields`) |

### Encoded query engine (`sysparm_query`)

Supports `^` (AND), `^OR`, `^NQ`, `ORDERBY<field>`, `ORDERBYDESC<field>`, dot-walking references
(`assignment_group.name=Security Operations`, `caller_id.user_name=maya.chen`),
`javascript:gs.dateGenerate('YYYY-MM-DD','HH:MM:SS')`, and operators:
`=`, `!=`, `<`, `<=`, `>`, `>=`, `LIKE`, `NOT LIKE`, `CONTAINS`, `DOES NOT CONTAIN`, `STARTSWITH`, `ENDSWITH`, `IN`, `NOT IN`, `ISEMPTY`, `ISNOTEMPTY`.

Example incremental sync query:
```text
active=true^priority<=2^sys_updated_on>=2026-10-10 00:00:00^ORDERBYDESCsys_updated_on
```

## Seeded data summary

All records use deterministic 32-character hex `sys_id`s seeded from Halcyon Advisory Group (`ctx.world`):

| Table | Count | Highlights |
| --- | --- | --- |
| `sys_user` | 48 | `admin` + 45 active employees (`maya.chen`, `arjun.mehta`, `kwame.asante`, `olivia.grant`, …) + 2 inactive employees (`paul.henderson`, `yuki.tanaka`) |
| `cmn_department` | 8 | All Halcyon departments (`exec`, `audit`, `tax`, `advisory`, `finance`, `people`, `it`, `growth`) |
| `sys_user_group` | 11 | 8 department groups + `IT Service Desk`, `Security Operations`, `Change Advisory Board` |
| `sys_user_grmember` | 58 | Group memberships linking `user` <-> `group` |
| `user_criteria` | 4 | `All Active Employees`, `Finance, Audit & Advisory Staff`, `Security Operations & Administrators`, `People & Culture Confidential` |
| `kb_knowledge_base` | 4 | `IT Knowledge Base`, `Finance & Audit KB`, `Security Restricted KB`, `HR Confidential KB` |
| `kb_knowledge` | 18 | `KB0010001`..`KB0010018` across IT (7 published + 1 draft), Finance & Audit (4), Security Restricted (4), HR Confidential (2) |
| `incident` | 20 | `INC0010001`..`INC0010020` across states `1..7` and priorities `1..5` (`INC0010001` & `INC0010008` belong to `p018` Maya Chen) |
| `change_request` | 10 | `CHG0030001`..`CHG0030010` across `normal`, `standard`, and `emergency` types |
| `sys_journal_field` | 48 | Seeded `work_notes` and `comments` entries linked to incidents and change requests |

## Native MCP server

Reachable via Streamable HTTP / SSE at `/_emulator/mcp` or stdio via `uv run emulators mcp servicenow`:

* **Official status:** `custom-full` (`matches_official=False`)
* **Tools (10):** `query_table`, `list_incidents`, `get_incident`, `create_incident`, `update_incident`, `list_change_requests`, `create_change_request`, `search_knowledge_base`, `list_users`, `list_groups`
* **Resource (1):** `emulators://servicenow/itsm-overview`
* **Prompt (1):** `servicenow_incident_triage`

Pass `X-Emulator-User: p018` (or a delegated Bearer token) to `/_emulator/mcp` to exercise user-scoped ACL enforcement through MCP tools.

## Webhooks and actions

* No ServiceNow-specific webhook emitters or custom control-plane actions are required; standard `/_emulator/*` endpoints (`reset`, `faults`, `tokens`, `state`, `snapshots`, `requests`, `mcp`) are active.

## Known gaps

* ServiceNow Attachment API (`/api/now/attachment`), Import Set API, Service Catalog API, CMDB CI relationship tables, and server-side GlideRecord business rule scripting are not implemented.
* `sysparm_query` supports common encoded operators, `^OR`, `^NQ`, `ORDERBY`/`ORDERBYDESC`, single-hop/multi-hop dot-walking, and `gs.dateGenerate(...)`, but does not execute arbitrary JavaScript GlideSystem expressions (`RELATIVE`, `SAMEAS`, `NSAMEAS`).
* Error responses use ServiceNow's standard `{"error": {"message", "detail"}, "status": "failure"}` JSON envelope; XML content negotiation (`Accept: application/xml`) is not supported.
