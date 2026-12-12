# Modular Subsets, Optional Seed Modes, and Custom Data Packs

With **50 emulated providers**, most integration suites only need a small slice of the platform and want flexible control over seeded data volume.

## 1. Selecting a Subset at Runtime (Profiles & `@profile` Tokens)

Providers are imported and seeded lazily — unselected providers are never imported or allocated.

List built-in domain profiles:

```bash
uv run emulators profiles
```

Run only the domains you need:

```bash
# By profile name
uv run emulators serve --profile warehouse,logistics

# Mixing @profile tokens and individual providers
uv run emulators serve --providers @healthcare,sftp,s3

# Via environment variables
EMULATORS_PROFILES=devtools uv run emulators serve
```

In Python:

```python
from emulators.core.hub import EmulatorHub

hub = EmulatorHub(profiles=["storage", "warehouse"])
# or
hub = EmulatorHub(providers=["@clinical", "sftp"])
```

Available profiles: `workspace`, `storage`, `crm`, `finance`, `messaging`, `productivity`, `healthcare` / `clinical`, `warehouse` / `inventory`, `logistics`, `supply_chain`, `devtools`, `support`, `legal_edu_hr`, and `operations`.

## 2. Installing Only a Subset of Emulators

For minimal containers, CI runners, or consumer repos that only want a few emulators installed, generate a standalone installable Python package containing **only** the selected providers (plus any required shared private helpers such as `_vfs` for `filesystem`/`sftp` or `_fhir` for `epic`/`cerner`):

```bash
uv run emulators subset --profile logistics,storage --output ./dist/emulators-logistics --name emulators-logistics
uv pip install ./dist/emulators-logistics
```

Add `--no-mcp` to omit the native MCP server modules.

## 3. Optional Seed Modes (`full` | `minimal` | `empty`)

Shipping organizational data (*Halcyon Advisory Group*) is enabled by default (`seed_mode="full"`), so users never have to create fixtures by hand. When tests prefer a smaller footprint or a blank slate:

```bash
uv run emulators serve --providers shipbob,onfleet --seed-mode minimal
uv run emulators serve --providers shipbob,onfleet --seed-mode empty
```

```python
hub = EmulatorHub(providers=["shipbob"], seed_mode="empty")
```

Inspect exact seeded record counts per provider:

```bash
uv run emulators data audit --anchor 2026-10-16
```

## 4. Built-In Data Packs & User JSON Fixtures

Overlay optional built-in data packs or your own JSON fixture files at startup (re-snapshotted so `POST /_emulator/reset` preserves them!):

```bash
uv run emulators data packs
uv run emulators serve --providers lis --data-pack clinical-stat-surge
uv run emulators serve --providers shipbob --seed-mode empty --data ./my-fixtures.json
```

Export any running or seeded state into a portable JSON pack you can commit to your test repo:

```bash
uv run emulators data export --providers lis,shipbob --output ./my-fixtures.json
```

Or import/export live over HTTP via the control plane:

- `GET /_emulator/seed/export` (hub-wide) or `GET /<provider>/_emulator/seed/export`
- `POST /_emulator/seed/import` (hub-wide) or `POST /<provider>/_emulator/seed/import?replace=true`
- `GET /_emulator/profiles` and `GET /_emulator/data-packs`
