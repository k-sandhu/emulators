# Drake Tax (Individual 1040 Desktop Emulator)

Provider `drake` emulates a Drake Tax style Individual Form 1040 desktop preparation workflow,
serving a self-contained offline keyboard-friendly desktop UI at `GET /ui`, an authenticated
JSON REST API (`/api/v1/*`), and a native MCP server (`drake-mcp`) seeded deterministically
from the shared Halcyon Advisory Group synthetic organization.

> **Disclaimer — Simulated Local Testing Only:** This emulator models a simplified Individual
> Form 1040 workflow for local integration testing and agent evaluation. It does **not**
> perform official IRS tax calculations, transmit or e-file returns, or provide tax advice.
> All SSNs (`900-XX-XXXX`) and EINs (`00-XXXXXXX`) are synthetic test identifiers.

## Hosts & Routing

| Setting | Value |
|---|---|
| Provider name | `drake` |
| Host | `drake.emulators.local` |
| Gateway prefix | `/drake` |
| Dedicated port | `44170` |
| Desktop UI | `GET /ui` (uses relative `fetch('./...')` so gateway prefix, host, and dedicated port all work identically) |
| Error envelope | `{"error": {"code": "...", "message": "...", "status": 4xx, "details": [...]}}` |

## Authentication & Delegated ACL

All data endpoints (`/api/v1/*`) require a valid `Authorization: Bearer <token>` header and
return HTTP `401` with `WWW-Authenticate: Bearer` when credentials are missing, invalid, or
expired.

1. **Desktop UI Auto-Open (`POST ./_emulator/tokens`)**:
   - `GET /ui` serves a static offline shell containing only non-secret bootstrap metadata
     (`defaultUser` = first active synthetic employee `p001`, and `taxYear`). No taxpayer
     data or tokens are embedded in HTML.
   - On load, the shell mints a delegated token via same-origin `POST ./_emulator/tokens`
     with `{"user": "<id|email|username>"}` and stores the Bearer token **in JS memory only**
     (never in `localStorage`, `sessionStorage`, or cookies).
   - Preparers can switch active identity in the top-right selector to test delegated ACLs.
2. **Default Sandbox Bearer Token**:
   - `Authorization: Bearer drake_halcyon_local` (authenticates as the first active synthetic
     employee `p001`, overridable via `EMULATORS_DRAKE_TOKEN`).

### Fail-Closed Role Model

| Role | Matching Halcyon Employees | Access |
|---|---|---|
| `tax_admin` | First active employee (`p001`), IT admins (`p035`, `p036`), Tax Partner/Managers (`p012`, `p013`), `app_only` tokens | Full read/write/calculate/review-ready/reopen across all returns. |
| `tax_preparer` | Tax associates (`p014`, `p015`, `p016`, `p017`) | Scoped to returns where they are the assigned preparer, reviewer, or explicitly shared. Other returns fail closed with HTTP `403`. |
| `unauthorized` | Non-tax employees (`p007`, `p018`, etc.) | `GET /api/v1/session` reports `role: "unauthorized"`; all `/api/v1/returns*` routes fail closed with HTTP `403`. |
| `disabled` | Inactive/departed employees (`p046`, `p047`) | All endpoints fail closed with HTTP `403` (`account_disabled`). |

## Simulated Subset & Endpoints

### Numbered Drake Screen Codes

| Screen Code | Aliases | Category | Editable | Purpose |
|---|---|---|---|---|
| `1` | `DEMO`, `01`, `NAME` | General | Yes | Taxpayer demographics, filing status (`1`–`5`), spouse info, address, notes. |
| `2` | `DEP`, `02`, `DEPENDENTS` | General | Yes | Dependents table and simulated Child Tax Credit eligibility. |
| `W2` | `10`, `W-2`, `WAGES` | Income | Yes | Multi-employer Form W-2 wage & tax statements (Boxes b, c, 1–6, 12, 15–17). |
| `12` | `INT`, `DIV`, `1099` | Income | Yes | Simulated 1099-INT taxable interest & 1099-DIV ordinary/qualified dividends. |
| `20` | `DED`, `SCHA`, `ADJ` | Deductions | Yes | Standard vs itemized election, IRA/HSA/educator adjustments, SALT ($10k cap), mortgage, charity, estimated payments. |
| `90` | `CALC`, `1040`, `VIEW` | Calculation | Read-only | Simulated Form 1040 summary lines (`1a` through `37`), payroll totals, effective/marginal rates. |
| `95` | `DIAG`, `EF`, `MSG`, `NOTES` | Calculation | Read-only | Drake-style EF blocking errors (`EF-*`), warnings (`WRN-*`), and notes (`INF-*`). |
| `99` | `REV`, `REVIEW`, `READY` | Review | Read-only | Review readiness checklist, sign-off status, and disabled local e-file indicator. |

### REST Endpoints

| Method | Path | Notes |
|---|---|---|
| `GET` | `/ui` | Self-contained offline Drake Tax 1040 desktop UI (`GET /ui/` redirects `307` to `../ui`). |
| `GET` | `/api/v1/session` | Active actor identity, role, screen catalog, filing statuses, and preparer directory. |
| `GET` | `/api/v1/screens` | Numbered screen code catalog. |
| `GET`, `POST` | `/api/v1/returns` | List visible returns (`?q=&status=&filing_status=&tax_year=`) or create a new 1040 return. |
| `GET`, `DELETE` | `/api/v1/returns/{return_id}` | Open full return (screens, calculation, diagnostics, audit log) or delete unlocked return. |
| `GET`, `PUT` | `/api/v1/returns/{return_id}/screens/{code}` | Read any screen code/alias or save edits to editable screens (`409` if `review_ready` locked or version mismatch; `422` on invalid input). |
| `GET`, `POST` | `/api/v1/returns/{return_id}/w2` | List or add Form W-2 records. |
| `PUT`, `DELETE` | `/api/v1/returns/{return_id}/w2/{w2_id}` | Update or remove a specific Form W-2 record. |
| `POST` | `/api/v1/returns/{return_id}/calculate` | Run deterministic simulated 1040 calculation and refresh diagnostics (`dirty = false`). |
| `GET` | `/api/v1/returns/{return_id}/diagnostics` | Diagnostics list, severity counts, and `can_mark_review_ready` flag. |
| `POST` | `/api/v1/returns/{return_id}/review-ready` | Mark clean, up-to-date return `review_ready` and lock edits (`422` if `dirty` or blocking `EF-*` errors exist). |
| `POST` | `/api/v1/returns/{return_id}/reopen` | Reopen a `review_ready` or `calculated` return to `in_progress` to allow further edits. |

### Control-Plane Actions

- `POST /_emulator/tokens` (`mint_token`) — mint a delegated Bearer token for a synthetic employee (`{"user": "p001"}`) or app-only admin (`{"app_only": true}`).
- `POST /_emulator/actions/calculate_return` — calculate a return by `return_id`.
- `POST /_emulator/actions/mark_review_ready` — calculate and mark a clean return `review_ready`.

## Seeded Data

Seeded deterministically from `ctx.world` for `tax_year = ctx.world.anchor.year - 1` (`2025` for
default anchor `2026-10-16`):

- **10 Individual 1040 Returns** (`DRK-2025-001` through `DRK-2025-010`) derived from US client
  contacts and employers in `ctx.world.clients`, assigned across Tax Associates (`p014`–`p017`)
  and Tax Manager (`p013`):
  - `DRK-2025-001` (`p014`): Single, 1 W-2, `calculated`.
  - `DRK-2025-002` (`p014`): MFJ, 2 W-2s, 2 dependents, itemized deductions, `review_ready`.
  - `DRK-2025-003` (`p014`): Head of Household, missing DOB on Screen 1 triggering blocking diagnostic `EF-0103`.
  - `DRK-2025-005` (`p015`): MFJ, 2 W-2s, seeded with `dirty: true` requiring recalculation.
  - Remaining returns cover Single, MFJ, MFS, and HOH scenarios with varied wage, dividend, and withholding profiles.
- **Preparer Directory** derived from `ctx.world.active_employees` with synthetic PTINs and roles.

## Native MCP Server

Registered in `src/emulators/mcp/servers/drake.py` (`SPECS = {"drake": DRAKE_SPEC}`) with
`matches_official=False`, `official_status="custom-full"`, and `official_reference=None`:

- **Tools (11)**: `list_returns`, `get_return`, `create_return`, `get_screen`,
  `update_demographics`, `add_w2`, `update_screen`, `calculate_return`, `get_diagnostics`,
  `mark_review_ready`, `reopen_return`.
- **Resources (1)**: `drake://returns`.
- **Prompts (1)**: `prepare_1040_review`.

All tools call the provider's real HTTP API on `drake.emulators.local` so delegated ACLs
(`X-Emulator-User` or Bearer token), validation, request journaling, and faults apply.

## Known Gaps

- **No actual IRS/state filing or transmission**: E-file XML (MeF), acknowledgment polling, bank
  routing/direct-deposit transmission, and IRS/state gateway calls are intentionally omitted and
  disabled.
- **Simplified simulated tax engine only**: Federal calculation uses simplified 2025-style
  ordinary progressive brackets, fixed standard deductions, a $10,000 SALT cap, and a simplified
  non-refundable Child Tax Credit with phaseout. Preferential capital-gains/qualified-dividend
  rates, AMT, NIIT, QBI (Section 199A), EITC, Additional Child Tax Credit, self-employment tax,
  Schedules C/D/E/F, and state income tax returns are not modeled.
- **Business returns & additional forms omitted**: Only Individual Form 1040 is modeled; 1120,
  1120-S, 1065, 1041, 990, 1099-NEC/MISC/B/R, K-1s, prior-year carryforwards, PDF form
  rendering, and e-signature packets are not implemented.
- **Desktop shell scope**: `GET /ui` is an offline browser-based recreation of Drake Tax's
  keyboard-driven dense desktop layout (shortcuts: `Alt+G` Screen Jump, `Ctrl+S` Save,
  `Ctrl+V` Calculate/View, `F6` Diagnostics, `Alt+N` New Return, `Alt+R` Refresh) rather than
  a native Win32/RDP binary.
