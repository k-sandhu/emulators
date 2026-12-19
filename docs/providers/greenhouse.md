# Greenhouse Recruiting (Harvest API v1 & Public Job Board API)

Provider `greenhouse` emulates the Greenhouse Recruiting Harvest API v1, the unauthenticated
Public Job Board API, HMAC-SHA256 signed webhooks, and a native MCP server seeded
deterministically from the shared Halcyon Advisory Group organisation.

## Hosts & Routing

| Setting | Value |
|---|---|
| Provider name | `greenhouse` |
| Hosts | `harvest.greenhouse.io`, `boards-api.greenhouse.io`, `app.greenhouse.io` |
| Gateway prefix | `/greenhouse` |
| Dedicated port | `44168` |
| Public job board token | `halcyonadvisory` |
| Error envelope | `{"message": "<summary>", "errors": [{"message": "<detail>", "field": "<field>"}]}` |

## Authentication, `On-Behalf-Of`, & Test Credentials

1. **Harvest API HTTP Basic (`harvest.greenhouse.io`)**:
   - Send `<harvest_api_key>:` via HTTP Basic Auth (`curl -u gh_harvest_halcyon_local:`).
   - Default admin key: `gh_harvest_halcyon_local` (authenticates as Site Admin `p035`, Arjun Mehta).
   - Override via environment variable `EMULATORS_GREENHOUSE_API_KEY`.
2. **Control-plane Bearer Tokens (`POST /_emulator/tokens`)**:
   - Mint a delegated Bearer token (`gh_tok_...`) for any active Halcyon employee by world ID or email:
     `{"user": "p006"}` or `{"user": "maya.chen@halcyonadvisory.example"}`, or `{"app_only": true}` for Site Admin access.
   - Missing, invalid, or expired Harvest credentials return HTTP `401` with `WWW-Authenticate: Basic realm="Greenhouse Harvest API"` and the Greenhouse error envelope.
3. **`On-Behalf-Of` Audit Header**:
   - All Harvest write endpoints (`POST`, `PATCH`, `DELETE`) accept Greenhouse's `On-Behalf-Of: <greenhouse_user_id>` header to audit who performed the change.
   - Supplying an unknown, disabled, or non-integer user ID returns HTTP `400` with `errors[0].field == "On-Behalf-Of"`.
   - A delegated non-admin can act only as themselves. The same rule applies to the author of a candidate note.
4. **Public Job Board API (`boards-api.greenhouse.io`)**:
   - All `/v1/boards/{board_token}/...` endpoints are publicly readable **without authentication** and expose only `open`, non-confidential jobs.

## Endpoints

### Harvest API v1 (Authenticated)

All list endpoints support `per_page` (default `100`, max `500`), 1-indexed `page`, timestamp filters (`created_after`, `created_before`, `updated_after`), and emit RFC 5988 `Link` headers (`rel="next"`, `rel="prev"`, `rel="last"`).

| Method | Path | Notes |
|---|---|---|
| `GET`, `POST` | `/v1/jobs` | List/create jobs (filter by `status`, `department_id`, `office_id`, `requisition_id`, `confidential`). Auto-creates 5 stages & openings. |
| `GET`, `PATCH` | `/v1/jobs/{id}` | Retrieve or update job metadata, status, confidentiality, or hiring team. |
| `GET` | `/v1/jobs/{id}/stages` | Ordered job stages (`Application Review`, `Recruiter Screen`, `Technical / Case Interview`, `Partner Panel`, `Offer`). |
| `GET` | `/v1/jobs/{id}/openings` | List job openings (optional `?status=open\|closed`). |
| `GET` | `/v1/jobs/{id}/hiring_team` | Return `hiring_managers`, `recruiters`, `coordinators`, and `sourcers`. |
| `GET`, `POST` | `/v1/candidates` | List/create candidates (optional nested `applications`, filter by `job_id`, `email`, `candidate_ids`). |
| `GET`, `PATCH` | `/v1/candidates/{id}` | Retrieve or update candidate profile, contact details, and tags. |
| `GET` | `/v1/candidates/{id}/activity_feed` | Candidate notes (private notes filtered by ACL), emails, and activities. |
| `POST` | `/v1/candidates/{id}/activity_feed/notes` | Add a `public`, `private`, or `admin_only` note (`body` or `message`). |
| `POST` | `/v1/candidates/{id}/attachments` | Upload attachment via JSON base64 (`content`) or `multipart/form-data`, persisted in `ctx.store.blobs`. |
| `GET` | `/v1/candidates/{id}/attachments/{attachment_id}` | Download real binary attachment bytes (e.g. parser-valid PDF resumes). |
| `GET`, `POST` | `/v1/applications` | List/create applications (also `POST /v1/candidates/{id}/applications`; filter by `job_id`, `candidate_id`, `status`, `stage_id`, `last_activity_after`). |
| `GET`, `PATCH` | `/v1/applications/{id}` | Retrieve or update application source, attribution, or custom fields. |
| `POST` | `/v1/applications/{id}/move` | Move active application (`{"from_stage_id", "to_stage_id"}`); validates optimistic `from_stage_id` (`422` on mismatch). |
| `POST` | `/v1/applications/{id}/advance` | Advance active application to the next stage by priority (`422` at final stage). |
| `POST` | `/v1/applications/{id}/reject` | Reject application with optional `rejection_reason_id` and `notes`. |
| `POST` | `/v1/applications/{id}/unreject` | Restore a rejected application to `active`. |
| `POST` | `/v1/applications/{id}/hire` | Mark application `hired`, close an open opening, accept unresolved offer, and dispatch `candidate_hired`. |
| `GET` | `/v1/applications/{id}/offers` | List offers for an application (Site Admin or job `hiring_team` only). |
| `GET` | `/v1/applications/{id}/scorecards` | List accessible scorecards for an application. |
| `GET`, `POST` | `/v1/scheduled_interviews` | List/schedule interviews (filter by `application_id`, `starts_after`, `starts_before`). |
| `GET`, `PATCH`, `DELETE` | `/v1/scheduled_interviews/{id}` | Retrieve, update, or cancel/delete a scheduled interview. |
| `GET` | `/v1/scorecards`, `/v1/scorecards/{id}` | List or inspect structured interview scorecards (`strong_yes`, `yes`, `no`, `definitely_not`). |
| `GET`, `POST` | `/v1/offers` | List/create offers; creating a new offer deprecates any prior `unresolved` offer and increments `version`. |
| `GET`, `PATCH` | `/v1/offers/{id}` | Retrieve or update offer terms/status. |
| `GET` | `/v1/departments`, `/v1/offices`, `/v1/users`, `/v1/users/{id}`, `/v1/sources`, `/v1/rejection_reasons`, `/v1/close_reasons` | Reference data seeded from `ctx.world`. |
| `GET`, `POST`, `DELETE` | `/v1/webhooks`, `/v1/webhooks/{id}` | Site Admin-only webhook subscription management. |

### Public Job Board API (Unauthenticated)

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/boards/{board_token}/jobs` | Open non-confidential jobs (`?content=true`, `?department_id=`, `?office_id=`). Returns `404` for unknown tokens. |
| `GET` | `/v1/boards/{board_token}/jobs/{id}` | Single public job including HTML `content`; returns `404` for confidential, closed, or draft jobs. |
| `GET` | `/v1/boards/{board_token}/departments` | Departments with nested open non-confidential jobs. |
| `GET` | `/v1/boards/{board_token}/offices` | Offices with nested departments and open non-confidential jobs. |

## Seeded Data & Fail-Closed ACL Model

Seeded deterministically from `ctx.world`:
- **Departments & Offices**: All 8 Halcyon departments and 4 offices (Toronto HQ, New York, Chicago, London).
- **Users**: All 45 active Halcyon employees (`site_admin=True` mirrors `person.is_admin`, i.e., `p035` and `p036`).
- **8 Jobs**: 5 open public roles (`Senior Audit Associate`, `Tax Manager`, `Data Analyst, Advisory`, `Senior Data Platform Engineer`, `Transaction Advisory Manager`), 1 confidential open executive search (`VP of Operations (Confidential Search)` — hiring team `p001`, `p002`, `p031`), 1 closed role (`Revenue Operations Specialist`), and 1 draft role (`Content Strategy Lead`).
- **16 Candidates & 21 Applications**: Fictional `.example` emails and `555-01XX` / UK `020 7946 0XXX` phone numbers, each with parser-valid PDF resumes stored in `ctx.store.blobs` (plus plain-text cover letters), spanning `active`, `rejected`, and `hired` statuses across all 5 stages. Two executive candidates apply exclusively to the confidential search.
- **Interviews, Scorecards & Offers**: Scheduled interviews (incorporating any `world.meetings` with `kind == "interview"` plus 14 Halcyon interviews), 12 scorecards covering all 4 recommendations (`strong_yes`, `yes`, `no`, `definitely_not`), and 5 offers (`unresolved`, `accepted`, `deprecated`).

### Fail-Closed RBAC Tiers

Creating an application for an existing candidate requires permission to manage both
the candidate and the job. Creating a candidate with an application also requires
permission to manage the job.

- **Site Admins** (`person.is_admin` or Harvest admin API key or `app_only` token): Full access to all jobs (including `confidential: true`), candidates, private notes, scorecards, offers, pipeline transitions, and webhooks.
- **Hiring Managers / Job Admins** (members of a job's `hiring_team`): Can read non-confidential jobs and confidential jobs where they are on `hiring_team`; can manage pipeline transitions and view/edit offers **only** on jobs where they are in `hiring_team`. Reading confidential jobs or offers on unrelated jobs returns `403`.
- **Interviewers**: Can read only the jobs they interview for, candidates/applications on those jobs, and their own scheduled interviews and scorecards. Private notes authored by others are hidden; accessing offers, confidential jobs, or hire/reject/move mutations returns `403`.
- **Basic Users**: Empty lists on jobs/candidates/applications/interviews/scorecards and `403` on offers, direct resource lookups, and mutations.

## Webhooks & Control-Plane Actions

- **Signed Webhooks**: Delivers `{"action": "<event>", "payload": {...}}` for `candidate_hired`, `candidate_stage_change`, `application_updated`, and `offer_created` via `ctx.webhooks.deliver(...)` with `Signature: sha256 <hmac_sha256_hex>`.
- **Control-Plane Actions** (`POST /_emulator/actions/<name>`):
  - `mint_token` — mint a delegated or `app_only` Harvest Bearer token.
  - `submit_application` — simulate an external career-site application (with auto-generated PDF resume if new candidate).
  - `submit_scorecard` — simulate an interviewer submitting a scorecard and linking it to the scheduled interview.
  - `accept_offer` — simulate a candidate accepting an unresolved offer (marks application `hired`, closes opening, dispatches `candidate_hired`).
  - `reject_application` — simulate rejecting an application.

## Native MCP Server

Registered at `/_emulator/mcp` (and `emulators mcp greenhouse`) with `server_name="greenhouse-mcp"`, `matches_official=False`, `official_status="custom-full"`, `official_reference=None`:

- **Tools (15)**: `list_jobs`, `get_job`, `list_job_stages`, `list_candidates`, `get_candidate`, `create_candidate`, `add_candidate_note`, `list_applications`, `move_application_stage`, `advance_application`, `reject_application`, `hire_application`, `list_scheduled_interviews`, `list_scorecards`, `list_offers`.
- **Resources (1)**: `greenhouse://pipeline`.
- **Prompts (1)**: `candidate_pipeline_review`.

All tools call the real Harvest HTTP API via `call.api_json(...)` and inherit the caller's delegated identity (`X-Emulator-User` or Bearer token) for full ACL enforcement.

## Known Gaps

- Harvest API v2/v3 endpoints, EEOC/demographic surveys, custom field definition CRUD, prospect pools, bulk export endpoints, and candidate merge endpoints are not implemented.
- Job Board `POST /v1/boards/{board_token}/jobs/{id}` public form submission endpoint is not implemented (use `POST /_emulator/actions/submit_application` or Harvest `POST /v1/candidates` + `POST /v1/applications`).
- Email delivery from `rejection_email` payloads on `/reject` is accepted syntactically without dispatching external mail.
