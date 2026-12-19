# Gusto Payroll & HR API v1

Provider `gusto` emulates the Gusto Payroll & HR API v1, OAuth 2.0 (with PKCE and rotating
refresh tokens), verified HMAC-SHA256 webhooks, and a native MCP server seeded from the
shared Halcyon Advisory Group organisation.

## Hosts & Routing

| Setting | Value |
|---|---|
| Provider name | `gusto` |
| Hosts | `api.gusto.com`, `api.gusto-demo.com` |
| Gateway prefix | `/gusto` |
| Dedicated port | `44169` |
| Version header | `X-Gusto-API-Version` (echoes client value; defaults to `2025-06-15`) |
| Error envelope | `{"errors": [{"error_key": "...", "category": "...", "message": "..."}]}` (OAuth `/oauth/token` uses `{"error": "...", "error_description": "..."}`) |

## Authentication & Test Credentials

Three authentication modes are supported, all returning HTTP `401` with `WWW-Authenticate: Bearer`
and Gusto's error envelope when credentials are missing, expired, or invalid:

1. **Default sandbox Bearer token**:
   - `Authorization: Bearer gusto_halcyon_local` (authenticates as `p025` Victoria Hale, CFO & primary payroll admin).
   - Override via environment variable `EMULATORS_GUSTO_TOKEN`.
2. **OAuth 2.0 (`/oauth/authorize`, `/oauth/token`)**:
   - Pre-registered client: `client_id="gusto-halcyon-app"`, `client_secret="gusto-halcyon-secret"` (lenient mode also auto-registers arbitrary clients).
   - `GET /oauth/authorize` supports `login_hint=<world_id|email|employee_uuid>` for headless redirects and PKCE (`S256` / `plain`); without `login_hint`, serves an HTML account picker.
   - `POST /oauth/token` supports `grant_type=authorization_code`, `refresh_token` (with single-use refresh token rotation), and `system_access` / `client_credentials`.
3. **Control-plane Bearer tokens (`POST /_emulator/tokens`)**:
   - Mint a delegated user token (`{"user": "p018"}` or `{"user": "maya.chen@halcyonadvisory.example"}`) or an app-only Payroll Admin token (`{"app_only": true}`).
   - Inspect any active token with `GET /v1/token_info`.

## Fail-Closed RBAC

Resource requests must satisfy both the grant's scopes and the caller's role.
For example, a payroll admin with only `companies:read` cannot submit payroll.
Submission requires `payrolls:run`. Terminated employees cannot use delegated grants.

- **Payroll Admins** (`person.is_admin`, `finance` or `exec` department, `app_only: true`, or default sandbox token): full read/write access across company, locations, departments, all employees, jobs, compensations, onboarding, terminations, pay schedules, payrolls, contractors, company benefits, time-off policies, and webhook subscriptions.
- **Regular Employees**: can read `GET /v1/token_info`, company summary, locations, departments, and **their own** employee record, jobs, compensations, onboarding status, and terminations. Requests for other employees' records/compensations, employee mutations, payrolls, pay schedules, contractors, benefits, time-off policies, and webhook subscriptions fail closed with HTTP `403`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| `GET` | `/oauth/authorize` | OAuth 2.0 authorize with PKCE (`S256`/`plain`) and `login_hint` or HTML picker. |
| `POST` | `/oauth/token` | Exchange authorization code, rotating refresh token, or `system_access`. |
| `GET` | `/v1/token_info` | Active grant `scope`, `resource` (`Company`), and `resource_owner` (`CompanyAdmin` / `Employee` / `System`). |
| `GET` | `/v1/companies/{company_id}` | Company profile, EIN, signatory, primary payroll admin, and embedded `locations`. |
| `GET`, `POST` | `/v1/companies/{company_id}/locations` | List (`page`/`per`) and create office locations. |
| `GET`, `POST` | `/v1/companies/{company_id}/departments` | List and create company departments. |
| `GET`, `PUT`, `DELETE` | `/v1/departments/{department_uuid}` | Manage departments (enforces optimistic concurrency `version`). |
| `GET`, `POST` | `/v1/companies/{company_id}/employees` | List (`page`, `per`, `terminated`, `include=all_compensations`) and create employees. |
| `GET`, `PUT`, `DELETE` | `/v1/employees/{employee_id}` | Read, update (requires `version`; `409` on mismatch), and delete unpaid employees. |
| `GET`, `POST` | `/v1/employees/{employee_id}/jobs` | List and create employee jobs. |
| `GET`, `PUT`, `DELETE` | `/v1/jobs/{job_id}` | Read, update (requires `version`), and delete jobs. |
| `GET`, `POST` | `/v1/jobs/{job_id}/compensations` | List and create job compensations (updates job `current_compensation_uuid`). |
| `GET`, `PUT` | `/v1/compensations/{compensation_id}` | Read and update compensations (requires `version`; syncs active job rate). |
| `GET`, `PUT` | `/v1/employees/{employee_id}/onboarding_status` | Inspect onboarding steps and transition onboarding status. |
| `GET`, `POST` | `/v1/employees/{employee_id}/terminations` | List terminations and terminate an employee (`employee.terminated` webhook). |
| `GET` | `/v1/companies/{company_id}/pay_schedules` | List company pay schedules. |
| `GET` | `/v1/companies/{company_id}/payrolls` | List payrolls (`?processed=true\|false&start_date=&end_date=&include=totals`). |
| `GET`, `PUT` | `/v1/companies/{company_id}/payrolls/{payroll_id}` | Fetch or edit hours/bonuses/memos on unprocessed payrolls (`422` if already processed). |
| `PUT` | `/v1/companies/{company_id}/payrolls/{payroll_id}/calculate` | Deterministically recompute gross pay, net pay, employee taxes, employer taxes, and totals. |
| `PUT` | `/v1/companies/{company_id}/payrolls/{payroll_id}/submit` | Finalize payroll (`processed: true`, sets `processed_date`, emits `payroll.processed`). |
| `GET`, `POST` | `/v1/companies/{company_id}/contractors` | List (`page`/`per`) and create `Individual` or `Business` contractors. |
| `GET`, `PUT` | `/v1/contractors/{contractor_id}` | Read and update contractors (requires `version`). |
| `GET`, `POST` | `/v1/companies/{company_id}/company_benefits` | List and create company benefits. |
| `GET` | `/v1/companies/{company_id}/time_off_policies` | List company time-off policies. |
| `GET`, `POST` | `/v1/webhook_subscriptions` | List and create subscriptions (sends `{"verification_token": "..."}` handshake). |
| `GET`, `PUT`, `DELETE` | `/v1/webhook_subscriptions/{uuid}` | Manage webhook subscription types and lifecycle. |
| `PUT` | `/v1/webhook_subscriptions/{uuid}/verify` | Verify a pending subscription with its `verification_token`. |
| `GET` | `/v1/webhook_subscriptions/{uuid}/request_verification_token` | Re-send the `verification_token` handshake POST. |

## Seeded Data

Seeded deterministically from `ctx.world` anchored to `ctx.world.anchor`:

- **1 Company**: *Halcyon Advisory Group* (EIN `00-0000042`), primary signatory `p001` Eleanor Whitfield, primary payroll admin `p025` Victoria Hale.
- **4 Locations** from `world.offices` (Toronto HQ, New York, Chicago, London) and **8 Departments** from `world.departments`.
- **47 Employees** (all `ctx.world.employees`: 45 active, 2 terminated `p046` & `p047` with termination records; `p044` & `p045` in `admin_onboarding_incomplete`, remaining 43 active employees in `onboarding_completed`), each with a primary job and compensation (salaried `Exempt`/`Owner` and hourly `Nonexempt`).
- **2 Pay Schedules**: *Bi-weekly Salaried* (`Every other week`) and *Semi-monthly Advisory* (`Twice per month`).
- **5 Payrolls**: 4 historical `processed: true` runs and 1 current `processed: false` run with full `employee_compensations` and deterministic `totals`.
- **7 Contractors** derived from service `world.vendors`, **4 Company Benefits** (Medical, Dental, Vision, 401k), **2 Time-Off Policies** (Paid Time Off, Sick Leave), and **1 pending Webhook Subscription**.

## Webhooks & Actions

- **Verification & signing**: Creating a subscription via `POST /v1/webhook_subscriptions` POSTs `{"verification_token": "<secret>"}` to the target URL via `ctx.webhooks.request(...)`. Calling `PUT /v1/webhook_subscriptions/{uuid}/verify` activates delivery. Events are delivered via `ctx.webhooks.deliver(...)` signed with `X-Gusto-Webhook-Signature` (HMAC-SHA256 hex digest of raw body keyed by `verification_token`).
- **Control-plane actions**:
  - `POST /_emulator/actions/mint_token` — mint a Gusto Bearer access token.
  - `POST /_emulator/actions/run_payroll` — calculate and submit an unprocessed payroll run (`payroll.processed`).
  - `POST /_emulator/actions/complete_onboarding` — complete employee onboarding (`employee.updated`).
  - `POST /_emulator/actions/terminate_employee` — terminate an employee (`employee.terminated`).

## Native MCP Server

Registered at `/_emulator/mcp` (and `emulators mcp gusto`) as `gusto-mcp` with `matches_official=False`, `official_status="custom-full"`, and `official_reference=None`:

- **Tools (13)**: `get_company`, `list_employees`, `get_employee`, `create_employee`, `list_employee_jobs`, `get_employee_onboarding_status`, `list_pay_schedules`, `list_payrolls`, `get_payroll`, `calculate_payroll`, `submit_payroll`, `list_contractors`, `list_company_benefits`.
- **Resources (1)**: `gusto://company`.
- **Prompts (1)**: `payroll_review`.

## Known Gaps

- Tax calculation uses fixed deterministic federal/state/FICA/FUTA/SUTA rates rather than jurisdiction-specific W-4 brackets, annual wage base caps, or local/municipal taxes.
- Off-cycle payroll creation (`POST /v1/companies/{company_id}/payrolls`), payroll cancellation (`PUT .../cancel`), contractor payments, garnishments CRUD, W-2/1099 PDF form generation, bank account micro-deposits, and employee-level benefit enrollment CRUD are not implemented.
- `PUT /v1/companies/{company_id}/payrolls/{payroll_id}/calculate` computes synchronously and returns HTTP `200` with the calculated payroll body (rather than asynchronous `202` polling).
