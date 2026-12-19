# Clinical LIS (Laboratory Information System)

Provider `lis` emulates a clinical Laboratory Information System for *Halcyon Advisory Group*
with LOINC-coded test compendiums, order/requisition management, specimen accessioning and
aliquoting, result entry with abnormal/delta/critical-value detection, pathologist verification
and amendments, parser-valid PDF lab reports, Westgard QC rules, HL7v2 (`ORM^O01`/`ORU^R01`)
and loopback MLLP over TCP, plus a FHIR R4 laboratory facade.

## Hosts and ports

| Mode | Address |
|---|---|
| Host-routed | `api.lis.halcyonadvisory.example`, `lis.halcyonadvisory.example`, `fhir.lis.halcyonadvisory.example` |
| Gateway prefix | `http://localhost:44080/lis/...` |
| Dedicated port | `44147` |

## Authentication and RBAC

Three authentication mechanisms are supported:

1. **API Key**: Send `X-API-Key: lis_test_local` (override with `EMULATORS_LIS_API_KEY`). Grants full lab access.
2. **OAuth 2.0 / OIDC**:
   - `GET /oauth2/authorize` — authorization code flow with optional PKCE (`S256` or `plain`). Pass `login_hint=<email|id>` for headless redirect, or omit it to render an account picker.
   - `POST /oauth2/token` — supports `client_credentials`, `authorization_code` (with PKCE), and `refresh_token`. Issues RS256-signed `id_token` when `openid` is in scope.
   - `GET /oauth2/jwks` — RSA public key set for verifying `id_token` signatures.
3. **Control-plane token minting**: `POST /_emulator/tokens` with `{"user": "p018", "scopes": [...]}` or `{}` for an app-only token.

### Role-based access control

| Caller | Access |
|---|---|
| `X-API-Key`, app-only tokens, admins (`person.is_admin`, e.g. `p035` `arjun.mehta@halcyonadvisory.example`), or tokens with `lab:admin`, `lab:tech`, or `lab:pathologist` scopes | Full laboratory access (all patients, orders, specimens, results, verification, amendments, HL7 ingestion, QC/instruments, webhooks). |
| Delegated non-admin employees (e.g. `p018` `maya.chen@halcyonadvisory.example`) | Can read their own patient record (`mrn == person.id`), read orders/results/reports where they are the patient or ordering provider, and create routine/stat/asap orders for themselves (or with `lab:order` / `orders:write` scope). Receives `403` when reading other patients' records, verifying/amending results, ingesting HL7, or managing QC/instruments/webhooks. |
| Missing, invalid, or expired credentials | `401` (`{"error": {"code": ..., "message": ...}}` on `/v1/*`, FHIR `OperationOutcome` on `/fhir/R4/*`). |

## Seeded data (anchor `2026-10-16`)

All data is derived deterministically from `ctx.world`:

- **Compendium**: 9 LOINC-coded panels (`CBC` `58410-2`, `CMP` `24323-8`, `LIPID` `57698-3`, `HBA1C` `4548-4`, `TSH` `3016-3`, `TROP_I` `10839-9`, `PT_INR` `34714-6`, `UA` `24356-8`, `BLDCX` `600-7`) covering 30 analytes with units, reference ranges, critical panic thresholds, specimen types, containers, and turnaround SLAs.
- **Patients**: 45 active employees (`p001`–`p045`, e.g. `p018` Maya Chen `maya.chen@halcyonadvisory.example`, `p035` Arjun Mehta `arjun.mehta@halcyonadvisory.example`), using `mrn = person.id` to match `epic`, `cerner`, and `healthcare`.
- **Facilities & Referring Accounts**: 4 lab facilities from world offices (`toronto`, `new_york`, `chicago`, `london`) and 24 referring accounts from world clients (`c001`–`c024`).
- **Orders & Specimens**: 30 seeded orders (`ACC-2026-000001`–`ACC-2026-000030`) spanning all statuses (`ordered`, `collected`, `in_lab`, `preliminary`, `final`, `amended`, `cancelled`) and priorities (`routine`, `stat`, `asap`). Examples:
  - `ord-9bfbec352c74` (`ACC-2026-000001`, `spec-d2817de132f3`, `BC-2026-000001`): `p018` final CBC
  - `ord-7d2cacccc339` (`ACC-2026-000002`): `p018` final CMP (enables delta checks on new CMP results for `p018`)
  - `ord-b7a753c8d5b5`: `p004` STAT Troponin I (`0.85 ng/mL`, `HH`) with acknowledged critical alert `crit-c9b0c5f19f82`
  - `ord-e580f4faddf9`: `p010` STAT CMP with Potassium `6.6 mmol/L` (`HH`) and open critical alert `crit-17b244a8dda5`
- **Instruments & QC**: `inst-sysmex-xn1000` (Sysmex XN-1000), `inst-roche-c503` (Roche cobas c503), and `inst-siemens-atellica` (Siemens Atellica IM) with mean/SD QC targets and 6 passing baseline QC runs.

## REST API endpoints (`/v1/*`)

List endpoints use cursor pagination (`limit` 1–100, default 25; `cursor`, `next_cursor`, `has_more`, `total`).

| Method | Path | Description |
|---|---|---|
| GET | `/v1/catalog/panels`, `/v1/catalog/panels/{ref}` | List/read LOINC panels (filter by `department`, `specimen_type`). |
| GET | `/v1/catalog/tests`, `/v1/catalog/tests/{ref}` | List/read analytes with units, reference & critical panic ranges. |
| GET | `/v1/facilities`, `/v1/facilities/{id}` | Lab facilities seeded from world offices. |
| GET | `/v1/accounts`, `/v1/accounts/{id}` | Referring client accounts (lab staff only). |
| GET | `/v1/patients`, `/v1/patients/{mrn}` | Patient directory (`mrn == person.id`, RBAC-enforced). |
| GET, POST | `/v1/orders` | List or create lab orders/requisitions with auto-generated accession & specimen. |
| GET | `/v1/orders/{id}` | Retrieve an order. |
| POST, DELETE | `/v1/orders/{id}/cancel`, `/v1/orders/{id}` | Cancel a non-final order (`409` if already verified). |
| GET | `/v1/specimens`, `/v1/specimens/{id}` | List or inspect specimens, barcodes, storage locations (`rack`/`box`/`slot`). |
| GET | `/v1/specimens/{id}/custody` | Chronological chain-of-custody audit log. |
| POST | `/v1/specimens/{id}/receive` | Accession specimen into lab (`in_lab`), assigns storage slot, emits webhook. |
| POST | `/v1/specimens/{id}/reject` | Reject specimen (`hemolyzed`, `lipemic`, `qns`, `clotted`), emits webhook. |
| POST | `/v1/specimens/{id}/aliquots` | Aliquot child specimen, decrementing parent `volume_ml`. |
| GET | `/v1/results`, `/v1/results/{id}`, `/v1/orders/{id}/results` | Query analyte results (`patient_mrn`, `order_id`, `test_code`, `abnormal_flag`, `status`). |
| POST | `/v1/orders/{id}/results` | Enter analyte results; auto-computes `N`/`L`/`H`/`LL`/`HH`, delta check vs patient's prior result, and creates critical value alerts on panic values. |
| POST | `/v1/orders/{id}/verify` | Pathologist/tech verification & release (`final`), emits `result.final`. |
| POST | `/v1/orders/{id}/amend` | Amend verified results with required `reason` and full `amendment_history` (`amended`), emits `result.amended`. |
| GET | `/v1/orders/{id}/report.pdf` | Renders a valid `application/pdf` lab report via `emulators.world.documents.make_pdf`. |
| GET | `/v1/critical-alerts`, `/v1/critical-alerts/{id}` | List/read critical panic alerts (`status=open\|acknowledged`). |
| POST | `/v1/critical-alerts/{id}/acknowledge` | Acknowledge critical value with required `read_back_by` clinician & optional `notes`. |
| GET | `/v1/instruments`, `/v1/instruments/{id}` | List/read lab analyzers and QC target mean/SD configurations. |
| GET, POST | `/v1/qc-runs` | List or post QC runs; evaluates Westgard rules (`1-2s` warning, `1-3s` fail, `2-2s` fail across consecutive runs). |
| POST | `/v1/hl7/inbound` | Ingest raw HL7v2 (`text/plain` or JSON `{"message": "..."}`); handles `ORM^O01` (`NW`/`CA`) and `ORU^R01`, returns HL7 `ACK` (`AA`/`AE`/`AR`). |
| GET | `/v1/orders/{id}/hl7/oru` | Export spec-valid `\r`-delimited `ORU^R01` (`MSH`, `PID`, `ORC`, `OBR`, `OBX`, `NTE`). |
| GET | `/v1/hl7/messages` | Audit log of inbound and outbound HL7v2 messages. |
| GET, POST, DELETE | `/v1/webhooks`, `/v1/webhooks/{id}` | Manage signed webhook subscriptions. |

## HL7v2 and MLLP over TCP

An opt-in loopback MLLP TCP server routes `\x0b...\x1c\r`-framed HL7v2 messages through `POST /v1/hl7/inbound`:

```python
import asyncio
import httpx
from emulators.core.hub import EmulatorHub
from emulators.providers.lis.mllp import lis_mllp_server
from emulators.testing.helpers import mint

hub = EmulatorHub(providers=["lis"])
async with httpx.AsyncClient(transport=hub.async_transport()) as client:
    token = await mint(client, "https://api.lis.halcyonadvisory.example")

async with lis_mllp_server(hub, token) as port:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"\x0bMSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016120000||ORM^O01|MLLP-1|P|2.5.1\r"
        b"PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
        b"ORC|NW|PLC-MLLP-1||||||||||p035\r"
        b"OBR|1|PLC-MLLP-1||58410-2^CBC^LN|S\r\x1c\r"
    )
    await writer.drain()
    ack = await reader.readuntil(b"\x1c\r")
    assert b"MSA|AA|MLLP-1" in ack
    writer.close()
    await writer.wait_closed()
```

## FHIR R4 Lab Facade (`/fhir/R4/*`)

Responses use `Content-Type: application/fhir+json`, standard `Bundle` (`searchset`, `total`, `link` with `self`/`next` via `external_base(request)`), and `OperationOutcome` for all errors and injected faults.

| Method | Path | Notes |
|---|---|---|
| GET | `/fhir/R4/metadata` | `CapabilityStatement` (FHIR 4.0.1) with OAuth URIs. |
| GET | `/fhir/R4/Patient`, `/fhir/R4/Patient/{id}` | Search by `identifier`, `name`. |
| GET, POST | `/fhir/R4/ServiceRequest`, `/fhir/R4/ServiceRequest/{id}` | Search by `patient`, `status`; `POST` creates a live LIS order. |
| GET | `/fhir/R4/Specimen`, `/fhir/R4/Specimen/{id}` | Search by `patient`, `accession`. |
| GET | `/fhir/R4/Observation`, `/fhir/R4/Observation/{id}` | Search by `patient`, `code`, `status`, `category`. |
| GET | `/fhir/R4/DiagnosticReport`, `/fhir/R4/DiagnosticReport/{id}` | Search by `patient`, `status`, `_include=DiagnosticReport:result`. |

## Webhooks and signature scheme

Subscribable events: `order.created`, `order.cancelled`, `specimen.received`, `specimen.rejected`,
`result.preliminary`, `result.final`, `result.amended`, `critical_value.detected`,
`critical_value.acknowledged` (or `*`).

Each delivery carries:
- `X-LIS-Event`: event type string
- `X-LIS-Signature`: `t=<unix_ts>,v1=<hmac_sha256_hex>` where the digest is computed as
  `HMAC-SHA256(secret, f"{unix_ts}.{raw_body}")`

## Green-screen terminal UI (`GET /ui`)

A self-contained, offline HTML workstation ([terminal.html](../../src/emulators/providers/lis/terminal.html))
is served at `GET /ui` (works in host-routed, dedicated-port, and `/lis/ui` gateway-prefix modes).
It calls existing relative `./v1/...` endpoints with an in-memory `X-API-Key` header (never persisted
to `localStorage`/`sessionStorage`).

- **Modes**: Select via `?mode=5250` (default, IBM i AS/400 style) or `?mode=3270` (z/OS TSO/ISPF
  style), or switch live with the header toggle, `MODE 3270` / `MODE 5250` command, `F6` (5250), or
  `PF9` (3270). The two modes use visibly distinct palettes, command-line placement (bottom `===>`
  on 5250 vs top `Command ===>` on 3270), row option codes (`5/2/3/4` vs `S/R/C/V`), and function-key
  bars (`F1`–`F12` vs double-bordered `PF1`–`PF12` plus `ENTER`/`CLEAR`/`PA1`/`PA2`).
- **Workflows**: Sign On (validated against `./v1/orders` with `X-API-Key`, e.g. `lis_test_local`),
  cursor-paged Worklist (`limit`/`cursor`, status/priority/MRN filters), Lookup Accession (`ACC-...`,
  `ord-...`, or `spec-...`), Order Detail (with patient, specimen, and chain-of-custody log), Results
  viewing & entry (`POST ./v1/orders/{id}/results` with LOINC datalist from `./v1/catalog/tests`),
  Specimen Receive (`POST ./v1/specimens/{id}/receive`), Verify Order (`POST ./v1/orders/{id}/verify`),
  and Sign Off.
- **Keyboard & accessibility**: Real `F1`–`F12`, `PageUp`/`PageDown`, `Escape`, and `Enter` bindings
  paired with clickable buttons, strict `Content-Security-Policy` (`default-src 'none'; connect-src 'self'`),
  safe DOM creation (no `innerHTML`), skip link, ARIA live status/alert bar, explicit text badges
  alongside color flags, `:focus-visible` outlines, and `prefers-reduced-motion` support.

| Key | 5250 (`?mode=5250`) | 3270 (`?mode=3270`) |
|---|---|---|
| F1 / PF1 | Help | Help |
| F2 / PF2 | Worklist | Lookup Accession |
| F3 / PF3 | Exit / Sign Off | End |
| F4 / PF4 | Lookup Accession | Results |
| F5 / PF5 | Refresh | Receive Specimen |
| F6 / PF6 | Switch to 3270 | Verify Order |
| F7 / PF7 | Page Up | Up (Page Up) |
| F8 / PF8 | Page Down | Down (Page Down) |
| F9 / PF9 | Verify Order | Switch to 5250 |
| F10 / PF10 | Receive Specimen | Refresh |
| F11 / PF11 | Results | Sign Off |
| F12 / PF12 | Cancel / Back | Cancel / Back |

## Control-plane actions (`/_emulator/actions/{name}`)

| Action | Payload | Effect |
|---|---|---|
| `receive_specimen` | `{"specimen_id" \| "order_id", "condition"?, "volume_ml"?}` | Accessions specimen and advances order to `in_lab`. |
| `reject_specimen` | `{"specimen_id" \| "order_id", "condition"?, "reason"?}` | Marks specimen rejected (`hemolyzed`/`lipemic`/`qns`/`clotted`). |
| `post_instrument_result` | `{"order_id", "results": [...] \| ("test_code", "value"), "instrument_id"?}` | Posts preliminary analyte results with flag/delta/critical evaluation. |
| `verify_results` | `{"order_id", "verifier_id"?, "comments"?}` | Verifies and releases final results (`result.final` webhook). |
| `trigger_critical_value` | `{"order_id", "test_code"?, "value"?, "instrument_id"?}` | Posts a panic value crossing critical thresholds and triggers `critical_value.detected`. |

## Native terminal clients

Enable [native TN5250 and TN3270 listeners](../howto/native-clients.md#lis-terminals)
to use the same orders, results, custody records and actions as the browser. The
listeners use loopback only and are off by default. Each connection signs in with
its own synthetic LIS API key. Display, navigation and entry use a single 60-character
input field on a 24 by 80 CP037 screen.

## Known gaps

- Terminal support covers basic TN3270 and TN5250 display sessions. Extended
  TN3270E, printer sessions, host OS commands, TLS and automatic sign-on are omitted.

- Single synthetic tenant (*Halcyon Advisory Group*); no multi-lab billing/CPT claims, reflex-test auto-ordering, or send-out reference lab routing.
- HL7v2 parser covers `ORM^O01` (`NW`/`CA`) and `ORU^R01` with standard delimiters (`|^~\&`); no `QBP`/`RSP` query messages, repeating field escape decoding, or TLS on the loopback MLLP listener.
- Westgard QC evaluates `1-2s`, `1-3s`, and `2-2s` multirules (`R-4s`, `4-1s`, and `10x` rules are omitted).
- FHIR R4 facade projects live LIS state for `Patient`, `ServiceRequest`, `Specimen`, `Observation`, and `DiagnosticReport`; PATCH/PUT updates, `$everything`, and SMART launch contexts are not implemented.
- The `GET /ui` green-screen terminal authenticates with `X-API-Key` only (no OAuth flow) and covers worklist, accession lookup, order detail, result entry, specimen receive, and verification; specimen reject/aliquot, result amendments, critical-alert read-back acknowledgement, QC runs, HL7v2 consoles, and inline PDF preview remain REST-only.
