# AGENTS.md — contract for humans and coding agents

This file is the single source of truth for how work is done in this repo. `CLAUDE.md`
is only a pointer to it.

## What this repo is

High-fidelity local emulators of enterprise APIs, protocols, and MCP servers seeded from
a shared synthetic organization. Consumers run integration tests, local stacks, and agent
evaluations against them instead of real vendor accounts. **Wire compatibility is the
product.** If an official SDK, real protocol client (OpenSSH `sftp`, WebDAV, MLLP, AWS
SigV4, GraphQL), MCP client, or hand-written `httpx` client that works against the real
vendor does not work unchanged against the emulator, that is a bug.

See [docs/coverage.md](docs/coverage.md) for the full provider and MCP catalog.

## Commands

```bash
uv sync                                         # install (dev + sdk groups)
uv run pytest -q                                # full test suite
uv run pytest tests/providers/<name> -q         # one provider
uv run pytest tests/mcp -q                      # all native MCP servers
uv run ruff check . && uv run ruff format --check .
uv run emulators serve                          # gateway :44080, HTTPS :44443, per-provider ports
uv run emulators list                           # all discovered providers, ports, and hosts
uv run emulators mcp --list                     # all MCP servers and official parity status
uv run emulators data audit                     # seeded record counts per provider
uv run python scripts/gen_compose.py            # refresh docker-compose.yml after adding hosts/providers
```

## Repository layout

```
src/emulators/
  core/        hub, provider contract, store, auth (OAuth/JWT), webhooks, middleware
               (journal, faults), odata, clock, ids, errors, app factory, profiles,
               data_loader (seed modes & JSON packs), data_plugins, subset builder
  world/       shared synthetic organization (model.py, generator.py, data.py,
               content.py, operations.py) + real file generators (documents.py, media.py)
  providers/   one package per vendor exposing PROVIDER = <Provider subclass>();
               private shared engines prefixed with _ (_fhir, _vfs)
  mcp/         native MCP 2025-03-26 runtime (protocol.py, registry.py, stdio.py)
               and domain server specs under mcp/servers/
  testing/     in-process httpx transport, live server, interceptors, pytest plugin
tests/
  core/  world/  providers/<name>/  mcp/  sdk/  e2e/
docs/
  coverage.md  architecture.md  providers/<name>.md  providers/mcp-servers.md
  howto/  decisions/
docker/mcp/    pinned upstream Node MCP packages (notion, xero, twilio)
scripts/       gen_compose.py, docker_hostname_check.py
```

## Architecture at a glance

* `EmulatorHub` discovers `emulators.providers.*` (ignoring `_*` helpers), builds or loads
  one `World` (via `data_plugin`, `seed`, `anchor`, and `seed_mode`), gives each provider a
  `ProviderContext`, and calls `provider.seed(ctx)` once (unless `seed_mode="empty"`). The
  seeded store is snapshotted; `reset` restores it.
* Routing: requests are matched by **real vendor hostname** first (`Host: api.github.com`),
  then **remote MCP hostname** (`Host: mcp.<provider>.emulators.local`), then **path prefix**
  (`/<provider>/...`).
* Every provider app also serves the uniform control plane under `/_emulator/*`:
  `health`, `info`, `reset`, `state`, `snapshots`, `requests`, `faults`, `tokens`,
  `webhooks`, `actions`, `seed/{import,export}`, `mcp` (Streamable HTTP + SSE), `docs`.
* `World` models *Halcyon Advisory Group* (`halcyonadvisory.example`) across core corporate
  entities and operational domains (`world/operations.py`: lab panels/orders/results,
  warehouses/SKUs/stock/receipts/fulfillment orders, fleet depots/vehicles/drivers/stops/routes,
  storage mounts/SFTP partners/S3 buckets).

## Agent-enabled development workflow

This repository is structured for safe, high-throughput parallel development by humans and
multiple concurrent coding agents:

1. **Vertical lane isolation.** Every provider (`providers/<name>/`, `tests/providers/<name>/`,
   `docs/providers/<name>.md`) and every MCP server module (`mcp/servers/<domain>.py`) is
   self-contained so parallel agents never touch overlapping files.
2. **Coordinate shared surfaces centrally.** Only the coordinator (or a dedicated single task)
   edits `core/`, `world/`, `mcp/protocol.py`, `cli.py`, `scripts/gen_compose.py`,
   `docker-compose.yml`, `pyproject.toml`, `docs/coverage.md`, or runs `git`.
3. **Never import across providers.** Provider packages must never import another provider.
   Reusable multi-provider engines belong in `src/emulators/providers/_<engine>/` (such as
   `_fhir` and `_vfs`) or `src/emulators/core/`.
4. **Verify before reporting done.** Every task runs targeted `pytest`, `ruff check`, and
   `ruff format --check` on touched files, and tests real wire semantics (real hostnames,
   real auth, real error envelopes, fail-closed ACLs, and `reset`).
5. **Keep Compose & coverage docs in sync.** Whenever a provider or hostname is added,
   regenerate `docker-compose.yml` (`uv run python scripts/gen_compose.py`) and refresh
   `docs/coverage.md` and `docs/providers/mcp-servers.md`.

## Rules for provider & MCP authors

1. **Match the vendor exactly.** Paths, HTTP methods, query parameters, request/response
   bodies (JSON, XML, GraphQL, form-encoded, multipart), headers, status codes, casing,
   ID formats, timestamp formats, pagination, and error envelopes must match the vendor's
   public specification. Document deliberate gaps in `docs/providers/<name>.md` under
   **Known gaps**.
2. **Seed from `ctx.world`, deterministically.** Never invent disconnected people or
   companies. Derive stable IDs from world IDs (`stable_guid`, `stable_hash`) or `ctx.ids`
   in deterministic order. Keep seeding fast (< ~0.5s per provider; render binaries lazily).
3. **Fail-closed hierarchy & permissions.** Model org charts, teams, groups, folders,
   projects, and sharing ACLs. Enforce them strictly: unauthorized delegated users must get
   the vendor's 403/404, never leaked records.
4. **Auth like the vendor.** Implement OAuth/token/API-key/Basic/SigV4 endpoints with
   `ctx.tokens` and support `POST /_emulator/tokens`. Missing/invalid/expired credentials
   must return vendor-shaped 401/403.
5. **Absolute URLs** (next links, `self` links, download URLs) must come from
   `external_base(request)` or `url_for_host(request, ctx, real_host, path)` so host mode,
   prefix mode, and per-port mode all round-trip.
6. **Webhooks & actions.** Deliver webhooks via `ctx.webhooks.deliver(...)` with the
   vendor's real signature header/algorithm. Handshakes use `ctx.webhooks.request(...)`.
   Expose simulations via `@self.action("<name>")`.
7. **Binary content** lives in `ctx.store.blobs`. Use `emulators.world.documents.render(...)`
   and `emulators.world.media` so real parsers (`pypdf`, `python-docx`, `openpyxl`, etc.)
   accept every generated artifact.
8. **MCP server parity.** Every new provider should register an `McpServerSpec` under
   `src/emulators/mcp/servers/` whose tools call the provider's real HTTP API (never
   bypassing auth/journal/faults) and explicitly declare `matches_official`,
   `official_status` (`official-matched` | `official-local-mirror` | `custom-full`), and
   `official_reference`.
9. **Errors** use `EmulatorError(status, body)` with the vendor envelope; override
   `Provider.error_body` / `error_body_for` so 404s, validation errors, and injected faults
   match the vendor.
10. **No real secrets or PII.** All emails use `*.example`, phone numbers use fictional
    ranges (NANP `555-01XX`, UK `020 7946 0XXX` / `07700 900XXX`), and emulators never call
    real vendor APIs.

## Done means

* `uv run ruff check` and `uv run ruff format --check` are clean on all touched files;
* provider tests, MCP tests, and affected core/e2e/SDK tests pass;
* `docs/providers/<name>.md` is written (and `docker-compose.yml` / `docs/coverage.md`
  updated by the coordinator when adding providers or hosts);
* final report has four headings: **Changed / Verified / Deferred / Needs**.

## Style

`from __future__ import annotations`; full type hints; concise docstrings explaining *why*;
line length 110; snake_case modules; store records in the vendor's wire shape; no `print`
in library code; never log tokens or secrets.

## Git

Conventional Commits (`feat(github): …`, `fix(atlassian): …`, `docs: …`). Reference closed
issues (`Fixes #22`). Only the coordinator commits, merges, and pushes.
