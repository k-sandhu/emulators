# BambooHR

Provider `bamboohr` emulates the BambooHR HRIS REST API v1, OAuth 2.0, HMAC-SHA256 signed webhooks,
and a full-coverage native MCP server seeded deterministically from the shared Halcyon Advisory Group
world.

## Hosts & Routing

| Setting | Value |
|---|---|
| Provider name | `bamboohr` |
| Hosts | `api.bamboohr.com`, `halcyonadvisory.bamboohr.com`, `*.bamboohr.com` |
| Primary URL base | `/api/gateway.php/{company}/v1/...` (`company=halcyonadvisory`) |
| Convenience alias | `/v1/...` (defaults company slug to the world org slug) |
| Gateway prefix | `/bamboohr` |
| Dedicated port | `44167` |
| Error header & body | `X-BambooHR-Error-Message` + JSON (`{"status", "message", "errors"}`) or XML (`Accept: application/xml`) |

## Authentication & Test Credentials

Both HTTP Basic API keys and OAuth 2.0 Bearer tokens are supported. Missing, invalid, expired,
revoked, or inactive-employee credentials fail closed with HTTP `401`, `WWW-Authenticate`, and
`X-BambooHR-Error-Message`:

1. **HTTP Basic Auth (`<api_key>:x`)**:
   - **HR Admin API key**: `bhr_halcyon_admin_local` (authenticates as `p031` Olivia Grant, Head of People & Culture; overrideable via `EMULATORS_BAMBOOHR_API_KEY`).
   - **Manager API key**: `bhr_halcyon_manager_local` (`p005` Sofia Alvarez, Senior Audit Manager; overrideable via `EMULATORS_BAMBOOHR_MANAGER_API_KEY`).
   - **Employee API key**: `bhr_halcyon_employee_local` (`p007` Aisha Bello, Senior Audit Associate; overrideable via `EMULATORS_BAMBOOHR_EMPLOYEE_API_KEY`).
2. **OAuth 2.0 (`/authorize.php` & `/token.php`)**:
   - Pre-registered client: `client_id="bamboohr-halcyon-app"`, `client_secret="bamboohr-halcyon-secret"` (lenient mode also auto-registers arbitrary clients).
   - `GET /authorize.php` supports `login_hint` (email, world person ID, numeric BambooHR ID, or username), `request=authorize` or `response_type=code`, and PKCE (`S256` / `plain`); without `login_hint` it serves an HTML account picker.
   - `POST /token.php` supports `authorization_code`, `refresh_token`, and `client_credentials` (app-only HR Admin).
3. **Control-plane tokens (`POST /_emulator/tokens`)**:
   - Accepts `{"user": "<world_id | email | employee_id | username>"}` or `{"app_only": true}` to mint a `bhr_at_...` Bearer token.

## Endpoints

| Method | Path (under `/api/gateway.php/{company}/v1`) | Notes |
|---|---|---|
| `GET` | `/authorize.php` (root) | OAuth 2.0 authorization endpoint with PKCE and account picker. |
| `POST` | `/token.php` (root) | OAuth 2.0 token exchange (`authorization_code`, `refresh_token`, `client_credentials`). |
| `GET` | `/employees/directory` | Active company directory (`{"fields", "employees"}`); excludes inactive staff and sensitive fields. |
| `GET` | `/employees/{employee_id}` | Fetch requested `?fields=...` (supports `0` for current authenticated user; fail-closed field RBAC). |
| `POST` | `/employees/` | Create an employee (HR Admin only); returns `201` with round-trippable `Location` header. |
| `POST` | `/employees/{employee_id}` | Update employee fields (HR Admin or self-service subset); syncs tabular history and fires webhooks. |
| `GET` | `/employees/changed` | Incremental change feed (`?since=<iso>&type=inserted\|updated\|deleted`). |
| `GET`, `POST` | `/employees/{employee_id}/tables/{table}` | Read or append rows in `jobInfo`, `compensation`, `employmentStatus`, `emergencyContacts`. |
| `GET` | `/meta/time_off/types` | Time-off policy types (`Vacation`, `Sick`, `Personal`, `Parental`). |
| `GET` | `/time_off/requests` | Filter by `start`, `end`, `employeeId`, `status`, `type`, `action` (fail-closed ACL). |
| `PUT` | `/employees/{employee_id}/time_off/request` | Submit a time-off request (self or HR Admin; non-admins cannot self-approve). |
| `PUT` | `/time_off/requests/{request_id}/status` | Transition request to `approved`, `denied`, or `canceled` (manager/HR Admin ACL; fires webhooks). |
| `GET` | `/time_off/whos_out` | Approved out-of-office calendar entries for a date window. |
| `POST` | `/employees/{employee_id}/time_off/calculator` | Projected PTO balances by type as of `{"end": "YYYY-MM-DD"}`. |
| `GET` | `/employees/{employee_id}/files/view` | Grouped employee document categories and file metadata (hides unshared HR confidential files from non-admins). |
| `GET` | `/employees/{employee_id}/files/{file_id}` | Download real PDF/TXT bytes from `ctx.store.blobs`. |
| `GET` | `/meta/fields`, `/meta/lists` | BambooHR field catalog and live list-field options. |
| `POST` | `/reports/custom` | Ad-hoc custom reports (`?format=json\|csv\|xml`); blocks non-admins from requesting restricted fields. |
| `GET`, `POST` | `/webhooks` | List or register webhook subscriptions (HR Admin only; `POST` returns `privateKey`). |
| `GET`, `PUT`, `DELETE` | `/webhooks/{webhook_id}` | Inspect, update, or remove a webhook subscription (HR Admin only). |
| `GET` | `/webhooks/monitor_fields` | List monitorable field aliases for webhook triggers. |

## Seeded Data & Fail-Closed RBAC Model

Seeded deterministically from `ctx.world`:

- **`employees` (47)**: All 47 Halcyon employees (45 `Active` + 2 departed `Inactive` with `terminationDate`: Paul Henderson `p046` and Yuki Tanaka `p047`) with stable 3-digit numeric IDs (`"101"`–`"147"`) preserving the full org chart via `supervisorId`.
- **Tabular sub-records**: `job_info`, `compensations`, `employment_status`, and `emergency_contacts` linked by `employeeId`.
- **Time off**: 4 `time_off_types` (`Vacation`, `Sick`, `Personal`, `Parental`) and 23 `time_off_requests` anchored to `ctx.world.anchor` across `approved` (past, overlapping anchor for Who's Out, and upcoming), `requested`, `denied`, and `canceled`.
- **`goals` (12)**: Performance/OKR goals aligned to Halcyon departments and managers.
- **`employee_files`**: Parser-valid PDF offer letters, TXT onboarding checklists, and HR-confidential compensation memos (`shareWithEmployee: "no"`) stored in `ctx.store.blobs`.
- **`webhooks` (1)**: A paused baseline payroll sync webhook subscription.

### Access Control Roles

Department transfers update the employee's role on subsequent requests, including
transfers entered through the job history table. Only HR admins can access photos
and time-off records of inactive employees.

- **HR Admins** (`person.is_admin`, `people` or `exec` department, default admin API key, or `app_only` token): full read/write across all employees, sensitive fields, tables, files, custom reports, PTO approvals, and webhooks.
- **Managers** (employees with active direct reports): directory, own full profile/tables/files/PTO, and direct reports' `jobInfo`, `employmentStatus`, `compensation` (read-only), and PTO requests/approvals; denied (`403`) on SSNs, unrelated employees' compensation/tables/PTO, approving non-reports' or own PTO, restricted org-wide reports, and webhooks.
- **Regular Employees**: directory, own full profile/tables/shared files/PTO, self-service contact updates, and submitting/canceling own PTO; denied (`403`) on other employees' compensation/tables/sensitive fields/files/PTO, mutating other employees, escalating own restricted fields, approving PTO, restricted reports, and webhooks.

## Webhooks & Control-Plane Actions

- **Webhook signing**: Delivered via `ctx.webhooks.deliver(...)` with `X-BambooHR-Timestamp` and `X-BambooHR-Signature` computed as `HMAC-SHA256(privateKey, payload_bytes + timestamp_utf8).hexdigest()`.
- **Actions (`POST /_emulator/actions/<name>`)**:
  - `hire_employee` — hire a new employee with initial tabular history rows and webhook dispatch.
  - `terminate_employee` — mark employee `Inactive`, append a `Terminated` status row, revoke active tokens, and fire webhooks.
  - `submit_time_off` — create a new time-off request for an employee.
  - `approve_time_off` — approve, deny, or cancel a time-off request and fire webhooks.
  - `mint_token` — powers `POST /_emulator/tokens`.

## Native MCP Server

Registered at `/_emulator/mcp` (and `emulators mcp bamboohr`) with `server_name="bamboohr-mcp"`,
`matches_official=False`, `official_status="custom-full"`, and `official_reference=None`:

- **Tools (12)**: `get_employee_directory`, `get_employee`, `create_employee`, `update_employee`, `get_employee_table`, `list_time_off_requests`, `request_time_off`, `update_time_off_status`, `get_whos_out`, `run_custom_report`, `list_webhooks`, `list_meta_fields`.
- **Resources (1)**: `bamboohr://directory`.
- **Prompts (1)**: `pto_review_queue`.
- Every tool calls the provider's real HTTP API over `api.bamboohr.com` and enforces caller RBAC when `X-Emulator-User` or a Bearer token is supplied.

## Known Gaps

- Applicant Tracking (ATS / `/applicant_tracking/*`), Benefits enrollments, Time Tracking (clock-in/out timesheets), and Training record endpoints are not implemented.
- File uploads (`POST /employees/{id}/files/`) and company-wide file folders (`/files/view`) are not implemented; seeded employee files can be augmented via `PUT /_emulator/state/employee_files`.
- Standard pre-built BambooHR report IDs (`GET /reports/{id}`) are not implemented; use `POST /reports/custom` for dynamic reporting.
- Employee photo endpoints return a valid 1x1 PNG placeholder rather than per-person portrait images.
