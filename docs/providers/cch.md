# CCH Axcess Tax (`cch`)

Simulated local emulator modeled after **CCH Axcess Tax** Return Manager and Worksheet Tree Editor.

> **Simulated amounts only — no actual filing.** All tax rates, EINs (`00-XXXXXXX`), balances, and
> calculations are deterministic synthetic proxies for local testing and agent evaluation. Actual
> IRS or state e-filing is disabled (`POST /api/v1/returns/{return_id}/efile` always returns
> `422 SimulationOnly`).

- **Provider name:** `cch`
- **Host:** `cch.emulators.local`
- **Dedicated port:** `44171`
- **Desktop Workbench UI:** `GET /ui` (offline, self-contained, keyboard-friendly; `/ui/` redirects to `../ui`)
- **MCP server:** `cch-axcess-tax-mcp` (`custom-full`, 12 tools, 1 resource, 1 prompt)

## Seeded Data

Seeded deterministically from `ctx.world` (*Halcyon Advisory Group*):

- **Clients:** all 24 world client entities (`c001`–`c024`) with synthetic EINs (`00-0001001`–`00-0001024`).
- **Returns:** 24 TY2025 returns (`RET-2025-C001`–`RET-2025-C024`) plus 4 prior-year TY2024 reference
  returns (`RET-2024-C001`–`RET-2024-C004`), assigned across Tax preparers (`p014`–`p017`) and
  reviewers (`p012`–`p013`).
- **Notable seeded scenarios:**
  - `RET-2025-C001` (Northwind Logistics Inc., `1120`): `In Review`, 0 severe diagnostics (ready to approve/mark ready).
  - `RET-2025-C002` (Bluefin Seafood Co., `1120`): `In Progress`, 0 severe diagnostics (clean editable return).
  - `RET-2025-C003` (Cedar Ridge Dental Group PC, `1120-S`): `In Progress`, intentional severe `DIAG-101` (missing EIN).
  - `RET-2025-C004` (Pinnacle Robotics Corp., `1120`): `In Progress`, intentional severe `DIAG-112` (apportionment `108.5%`) and warning `DIAG-204`.
  - `RET-2025-C005` (Maple & Main Bakery Ltd., `1120`): `Ready for Filing` (locked simulated-ready state).

## Authentication & Fail-Closed ACL

All `/api/v1/*` routes require a valid `Authorization: Bearer <token>` issued via
`POST /_emulator/tokens` (returns `401` with `WWW-Authenticate: Bearer realm="CCH Axcess Tax"` otherwise).
Inactive/departed employees and unknown users are rejected.

| Role | Matching Halcyon Employees | Access |
|---|---|---|
| `admin` | `is_admin` or `exec` (`p001`, `p035`, `p036`) | View, edit, create, review, mark ready, reopen all returns |
| `partner` | `tax` partners (`p012`) | View, edit, create, review, mark ready, reopen all returns |
| `manager` | `tax` managers (`p013`) | View, edit, create, review, mark ready, reopen all returns |
| `preparer` | `tax` associates (`p014`–`p017`) | Assigned returns only (`403` on others); edit & submit review; cannot mark ready/reopen |
| `viewer` | Non-tax, non-exec employees (e.g. `p007`) | Fail-closed: `403` on unassigned returns, empty Return Manager |
| `service` | `app_only: true` tokens | Full service access |

**Segregation of duties:** a human actor who is the return's `preparer_id` cannot approve or mark
their own return ready (`422 SegregationOfDutiesViolation`).

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/ui` | Self-contained offline dense desktop workbench |
| `GET` | `/api/v1/me` | Authenticated user, role, and capabilities |
| `GET` | `/api/v1/schema/worksheets` | Worksheet tree schema & valid form types |
| `GET` | `/api/v1/clients`, `/api/v1/clients/{id}` | Accessible client entities |
| `GET` | `/api/v1/returns` | Filterable Return Manager list (`tax_year`, `form_type`, `status`, `client_id`, `search`, `only_errors`) |
| `POST` | `/api/v1/returns` | Create a new simulated return |
| `GET` | `/api/v1/returns/{id}` | Full return including worksheets, summary, diagnostics, schema |
| `GET` | `/api/v1/returns/{id}/worksheets/{ws_id}` | Single worksheet values & summary |
| `PUT/PATCH` | `/api/v1/returns/{id}/worksheets/{ws_id}` | Validate, persist, increment `version`, recompute totals & diagnostics |
| `POST` | `/api/v1/returns/{id}/calculate` | Force recalculation & log audit event |
| `GET` | `/api/v1/returns/{id}/diagnostics` | Diagnostics list, counts, and `ready_eligible` flag |
| `POST` | `/api/v1/returns/{id}/submit-review` | Transition to `In Review` |
| `POST` | `/api/v1/returns/{id}/review` | Reviewer decision (`approve` / `request_changes`) |
| `POST` | `/api/v1/returns/{id}/mark-ready` | Validate zero severe diagnostics + SoD, lock as `Ready for Filing` |
| `POST` | `/api/v1/returns/{id}/reopen` | Unlock return back to `In Progress` |
| `POST` | `/api/v1/returns/{id}/efile` | Always returns `422 SimulationOnly` (no actual filing) |
| `GET/POST` | `/api/v1/returns/{id}/notes` | List or append review notes |
| `GET` | `/api/v1/returns/{id}/audit` | Immutable audit trail |

Error envelope: `{"error": {"code": "...", "message": "...", "details": [...]}}`.

## Worksheet Tree & Simulated Calculation

Six worksheet nodes mirror CCH Axcess Tax sections:

1. `GS-1` (`general.basic_info`) — Legal name, synthetic EIN, form type, fiscal year end, address, inactive flag
2. `INC-1` (`income.gross_receipts`) — Gross receipts, returns/allowances, COGS, interest, dividends, capital gains, other income
3. `DED-1` (`deductions.operating`) — Officer compensation, salaries, repairs, bad debts, rents, taxes, interest, depreciation, advertising, pension, other
4. `CR-1` (`credits.estimated`) — Simulated R&D/SR&ED credit, other credits, estimated payments, prior overpayment, withholding
5. `ST-1` (`state.nexus`) — Primary filing state/province, apportionment %, additions/subtractions, state estimates
6. `RV-1` (`review.signoff`) — Preparer/reviewer notes, trial balance reconciled, organizer received, disclosure acknowledgement

All calculations use `Decimal` (`ROUND_HALF_UP`) with **simulated flat proxy rates**:
- Federal: `1120` = `21.0%`, `1120-S` = `0.0%` (pass-through), `1065` = `0.0%` (pass-through), `1040` = `24.0%`
- State/Province: flat proxy table (`IL` `9.5%`, `CA` `8.84%`, `NY` `6.5%`, `ON` `11.5%`, `TX` `0.0%`, `OH` `0.0%`, etc.; default `5.0%`)

## Diagnostics Catalog

- **Severe (`blocking: true`, prevents Mark Ready):** `DIAG-101` (EIN format), `DIAG-102` (legal name),
  `DIAG-103` (fiscal year end ISO date), `DIAG-104` (state code), `DIAG-105` (primary contact),
  `DIAG-106`–`DIAG-109` (negative receipts/returns/COGS or returns > receipts), `DIAG-110` (negative deduction),
  `DIAG-111` (negative credit/payment), `DIAG-112` (apportionment outside 0–100%), `DIAG-113` (filing state),
  `DIAG-114` (zero gross receipts without inactive flag), `DIAG-115` (missing preparer),
  `DIAG-116` (trial balance not reconciled).
- **Warning:** `DIAG-201` (simulated NOL), `DIAG-202` ($0 estimated payments with >$10k simulated federal tax),
  `DIAG-203` (empty preparer notes), `DIAG-204` (organizer not received).
- **Info:** `DIAG-301` (simulated-only notice).

## Desktop Workbench (`GET /ui`)

- Uses strictly relative `fetch('./...')` URLs so it operates identically under gateway prefix
  (`/cch/ui`), vendor host (`cch.emulators.local/ui`), and dedicated port (`127.0.0.1:44171/ui`).
- Auto-opens as `p001` via same-origin `POST ./_emulator/tokens` with bearer token held **in memory only**
  (never written to `localStorage`, `sessionStorage`, or cookies).
- Built with safe DOM APIs (`createElement` + `textContent`) and strict CSP (`default-src 'none'`).
- Keyboard shortcuts: `Ctrl+S` Save, `F9` Calculate, `Alt+M` Return Manager, `Alt+D` Diagnostics,
  `Alt+1`–`Alt+6` Worksheets, `↑`/`↓` + `Enter` Grid navigation, `Esc` Close dialog.

## MCP Server (`src/emulators/mcp/servers/cch.py`)

Custom MCP `2025-03-26` server (`cch-axcess-tax-mcp`, `official_status="custom-full"`) exposing
12 tools calling the real HTTP API: `cch_get_me`, `cch_list_clients`, `cch_list_returns`,
`cch_get_return`, `cch_get_diagnostics`, `cch_update_worksheet`, `cch_calculate_return`,
`cch_submit_for_review`, `cch_review_return`, `cch_mark_ready`, `cch_reopen_return`, `cch_add_note`.
Resource: `cch://returns`. Prompt: `tax_return_review`.

## Known Gaps / Simulated Subset

- **No actual tax filing:** IRS MeF / Modernized e-File, state electronic transmission, PTIN/EFIN validation,
  and acknowledgment receipts are intentionally absent; `POST .../efile` returns `422 SimulationOnly`.
- **Simplified flat proxy calculations:** real federal/state tax brackets, AMT, Sec. 163(j), Sec. 174,
  depreciation schedules (Form 4562), K-1 allocations, Schedule M-1/M-3 book-to-tax reconciliations,
  multi-state unitary combined reporting, and PDF form rendering are out of scope.
- **No CCH Open Integration Platform OAuth dance:** uses emulator Bearer tokens via `POST /_emulator/tokens`
  rather than Wolters Kluwer OAuth 2.0 / API subscription keys.
- **Single-state apportionment worksheet:** `ST-1` models one primary filing state/province per return.
- **No PDF print / client portal delivery / e-signature workflows.**
- **No webhooks emitted** on workflow transitions in this initial lane.
