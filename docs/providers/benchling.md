# Benchling LIMS (REST API v2)

Provider `benchling` emulates the Benchling REST API v2 (`/api/v2/*`) for laboratory inventory, sample registration, DNA sequences, assay results, ELN notebook entries, workflow tasks, async bulk tasks, and events/webhooks.

## Hosts & routing

| Mode | Address |
|---|---|
| Host-routed | `https://api.benchling.com`, `https://halcyonadvisory.benchling.com`, `https://<tenant>.benchling.com` |
| Gateway prefix | `http://localhost:44080/benchling/api/v2/...` |
| Dedicated port | `http://localhost:44152/api/v2/...` |

## Authentication & RBAC

| Mechanism | Details |
|---|---|
| HTTP Basic (API key) | Username `sk_benchling_local` (override with `EMULATORS_BENCHLING_API_KEY`), empty password `""`. Grants full tenant access. |
| OAuth 2.0 `client_credentials` | `POST /api/v2/token` (form-encoded `grant_type=client_credentials`, `client_id` & `client_secret` via form body or Basic header). Issues app-only `Bearer` tokens (`bch_...`) with full tenant access. |
| Control-plane tokens | `POST /_emulator/tokens` with `{"app_only": true}` or `{"user": "p035"}` / `{"user": "p018"}`. |

### Project & folder permissions

- **Full tenant access**: API key, OAuth 2.0 `client_credentials` / app-only tokens, and admin users (`p035` `arjun.mehta@halcyonadvisory.example`, `p036` `sarah.johansson@halcyonadvisory.example`) can read and write all projects, including the restricted `Admin QC & Regulatory` project, and manage webhooks.
- **Delegated employees** (e.g. `p018` `maya.chen@halcyonadvisory.example`, New York office):
  - Can **read** all shared office projects and their folders, entities, containers, assay results, entries, and workflow tasks.
  - Can **write** only inside projects/folders where they are a member or creator (e.g. `New York Clinical Lab` or newly created projects/folders). Writing into another office's shared project returns `403 forbidden`.
  - Cannot **read or write** restricted/admin projects (`Admin QC & Regulatory`) or manage webhooks (`403 forbidden`).

Errors use Benchling's error envelope: `{"error": {"type": "...", "message": "...", "userMessage": "..."}}`.

## Seeded data summary

Seeded deterministically from `ctx.world.offices` and `ctx.world.lab_*` (reconcilable 1-to-1 with the `lis` emulator):

- **Projects (5)**: 4 shared clinical lab projects (one per office: Toronto HQ, New York, Chicago, London) plus 1 restricted admin project (`Admin QC & Regulatory`).
- **Folders (17)**: `Hematology`, `Chemistry`, `Immunoassay`, and `Molecular & DNA` under each office project, plus `Restricted QC Specimens` under `Admin QC & Regulatory`.
- **Schemas**:
  - Entity schemas (`ts_...`) derived from `ctx.world.lab_panels` categories (`Hematology Specimen`, `Chemistry Specimen`, `Immunoassay Specimen`).
  - Assay result schemas (`assaysch_...`) derived 1-to-1 from the 6 LOINC panels in `ctx.world.lab_panels`.
  - Container schemas (`conTS_...`) derived from unique panel containers (`EDTA Lavender Top`, `SST Gold Top`, `Lithium Heparin Green Top`, plus `Cryo Aliquot Tube 2mL`).
- **Custom entities (29)**: 28 specimen entities seeded from `ctx.world.lab_orders` (`lo-0001`..`lo-0028`) linking `accession_number` (e.g. `ACC-2026-000001`), `patient_mrn` (e.g. `p018`, `p035`, `p001`), and `order_id`, plus 1 restricted admin QC entity (`QC-ADMIN-0001`).
- **DNA sequences (3)**: Reference QC amplicons/plasmids (`DNA0001`..`DNA0003`) with computed `length`, `gcContent`, and automatic `gc_content` annotation.
- **Boxes & containers**: 8x12 (96-position, `A1`..`H12`) cryo boxes seeded from each unique `(storage_rack, storage_box)` in `ctx.world.lab_orders`, containing 28 specimen containers placed at their exact `storage_slot` with `volume` (`mL`) and `contents`.
- **Assay results**: Seeded 1-to-1 from `ctx.world.lab_results` with matching `accession_number`, LOINC `analyte_code`, `value`, `unit`, `flag`, and `instrument_id`.
- **Notebook entries (11)** & **Workflow tasks (28)**: Seeded from lab orders and instruments.

## Endpoints

All list endpoints support Benchling pagination with `pageSize` (1–100, default 50) and opaque `nextToken` cursor (`""` on the last page).

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/v2/token` | OAuth 2.0 `client_credentials` token endpoint |
| `GET`, `POST` | `/api/v2/projects` | List visible projects or create a project |
| `GET` | `/api/v2/projects/{id}` | Retrieve project (`403` if restricted) |
| `GET`, `POST` | `/api/v2/folders` | List visible folders (`projectId`, `parentFolderId`, `name`) or create folder |
| `GET`, `PATCH` | `/api/v2/folders/{id}` | Retrieve or rename/move folder |
| `GET` | `/api/v2/entity-schemas`, `/api/v2/entity-schemas/{id}` | List or retrieve entity schemas |
| `GET` | `/api/v2/assay-result-schemas`, `/api/v2/assay-result-schemas/{id}` | List or retrieve assay result schemas (`panelCode` filter) |
| `GET` | `/api/v2/container-schemas`, `/api/v2/container-schemas/{id}` | List or retrieve container schemas |
| `GET`, `POST` | `/api/v2/custom-entities` | List (`folderId`, `projectId`, `schemaId`, `accessionNumber`, `patientMrn`, `orderId`, `archiveReason`) or create |
| `GET`, `PATCH` | `/api/v2/custom-entities/{id}` | Retrieve or update custom entity |
| `POST` | `/api/v2/custom-entities:archive` | Archive custom entities with `reason` |
| `POST` | `/api/v2/custom-entities:unarchive` | Unarchive custom entities |
| `GET`, `POST` | `/api/v2/dna-sequences` | List or create DNA sequences (validates IUPAC `ATGCNRYKMSWBDHV`, computes `length` & GC annotation) |
| `GET`, `PATCH` | `/api/v2/dna-sequences/{id}` | Retrieve or update DNA sequence (recomputes length & GC on base edit) |
| `GET`, `POST` | `/api/v2/boxes` | List or create grid boxes (`rows`x`columns`, default 8x12, returns `fields` and `positions` map) |
| `GET`, `PATCH` | `/api/v2/boxes/{id}` | Retrieve or update box |
| `GET`, `POST` | `/api/v2/containers` | List or create containers (enforces box bounds `400` and grid collision `409`) |
| `GET`, `PATCH` | `/api/v2/containers/{id}` | Retrieve, update, or relocate container across boxes |
| `POST` | `/api/v2/containers:checkout` | Check out containers (frees box slot, records `checkoutRecord`) |
| `POST` | `/api/v2/containers:checkin` | Check in containers (restores previous slot or places at specified box/position) |
| `POST` | `/api/v2/containers:transfer` | Transfer volume (`nL`/`uL`/`mL`/`L`) & `contents`/concentrations; rejects insufficient volume (`400`) |
| `POST` | `/api/v2/containers:bulk-create` | Async bulk container creation (`202` with `taskId`; validates intra-batch collisions `409`) |
| `GET`, `POST` | `/api/v2/assay-results` | List (`schemaId`, `entityIds`, `analyteCode`, `flag`, `accessionNumber`) or create (batch or single) |
| `GET` | `/api/v2/assay-results/{id}` | Retrieve assay result |
| `POST` | `/api/v2/assay-results:archive` | Archive assay results |
| `GET`, `POST` | `/api/v2/entries` | List or create ELN notebook entries |
| `GET`, `PATCH` | `/api/v2/entries/{id}` | Retrieve or update notebook entry (`days`/`notes`, `fields`, `reviewRecord`) |
| `GET`, `POST` | `/api/v2/workflow-tasks` | List (`status`, `assigneeId`, `projectId`) or create workflow tasks (`TODO`, `IN_PROGRESS`, `COMPLETED`, `FAILED`) |
| `GET`, `PATCH` | `/api/v2/workflow-tasks/{id}` | Retrieve or transition workflow task state |
| `GET` | `/api/v2/tasks/{task_id}` | Poll async task status (`SUCCEEDED` with `response`) |
| `GET` | `/api/v2/events` | Event API feed (`eventTypes`, `startingAfter`, `createdAt.gte`, `pageSize`, `nextToken`) |
| `GET`, `POST`, `DELETE` | `/api/v2/webhooks`, `/api/v2/webhooks/{id}` | Manage webhook subscriptions (admin/app/API key only) |

## Webhooks & signature scheme

Events are recorded in `GET /api/v2/events` and delivered to matching active webhooks registered via `POST /api/v2/webhooks`.

- Payload: compact JSON event object `{"id", "eventType", "createdAt", "tenantId", "message"}`.
- Headers:
  - `X-Benchling-Signature`: lowercase hex HMAC-SHA256 digest of the exact JSON request body bytes keyed with the subscription secret.
  - `X-Benchling-Event-Type`: event type string (e.g. `v2.assayResult.created`, `v2.workflowTask.completed`).
  - `X-Benchling-Event-Id`: event ID (`evt_...`).

## Control-plane actions (`POST /_emulator/actions/<name>`)

| Action | Payload | Behaviour |
|---|---|---|
| `complete_workflow_task` | `{"workflowTaskId": "wft_...", "outputs": [...]}` | Marks task `COMPLETED`, sets `completedAt`, emits `v2.workflowTask.completed`. |
| `record_assay_result` | `{"orderId": "lo-0001", "panelCode": "58410-2", "analyteCode": "6690-2", "analyteName": "WBC", "value": 8.2, "unit": "10^3/uL", "flag": "N", "instrumentId": "inst-hem-01"}` | Records a new assay result linked to the order's entity/project and emits `v2.assayResult.created`. |
| `expire_container` | `{"containerId": "con_...", "reason": "Expired"}` | Marks container expired & archived, prevents further transfers, and emits `v2.container.expired`. |

## Known gaps

- AA sequences, RNA sequences, oligos, mixtures, plates (distinct from boxes), locations hierarchy, and Benchling Registry auto-naming templates are not modeled; custom entities and 96-well boxes cover the core clinical/LIMS workflows.
- Async tasks (`POST /api/v2/containers:bulk-create`) execute synchronously before returning `202` with a `SUCCEEDED` task record rather than simulating delayed `RUNNING` ticks.
- Full Benchling query-filter DSL (`schemaFields.<name>`) is simplified to dedicated query parameters (`accessionNumber`, `patientMrn`, `orderId`, `analyteCode`, `flag`, `instrumentId`).
