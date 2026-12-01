# Selectable topology descriptors

A topology describes which provider emulators a fictional company uses, the roles they play,
and the directed integration contracts between those roles. Selecting one starts exactly its
providers. Select a [company fixture](../company-fixtures.md) separately to control
the fictional organization and records available in those providers.

The optional reference package is a separate Python distribution; it is not included in the base
wheel. Build and install it into the same environment as `emulators`:

```bash
uv sync
uv build --wheel topology-plugins/reference --out-dir dist/topologies
uv pip install --no-deps dist/topologies/emulators_reference_topologies-0.1.0-py3-none-any.whl
uv run --no-sync emulators topologies
uv run --no-sync emulators topologies regional-freight --json
uv run --no-sync emulators serve --topology regional-freight --no-provider-ports
```

With both wheels installed, run the freight topology against a repeatable regional freight dataset:

```bash
uv run --no-sync emulators serve --topology regional-freight --data-plugin harbor-freight-regional --seed demo --anchor 2026-10-16 --no-provider-ports
```

`--no-sync` keeps the separately installed package in the environment. An ordinary `uv run`
synchronization can remove packages not declared in the main project's lock. The reference wheel
contains `professional-services` (Zoom, Google, Slack), `regional-freight` (Airtable, Google,
Twilio, QuickBooks), and `b2b-saas` (Stripe, HubSpot, Xero, Slack), and `microsoft-advisory` (Microsoft Graph for meetings, storage, and notifications). `--topology` and an explicit
`--providers` are mutually exclusive. If neither is given, `EMULATORS_PROVIDERS` continues to
select providers, or all providers start when the environment variable is absent. An explicit
`--topology` takes precedence over that environment default.

Names are discovered from the `emulators.topologies` entry-point metadata without importing any
plugin code. Inspecting or selecting a name loads only that plugin's descriptor. Duplicate names,
unknown providers, repeated roles, malformed descriptors, and connector endpoints
that do not refer to a bound role fail before the server starts. Installing packages and selecting
a plugin is a trust decision: inspecting or selecting it executes its Python entry point.

A plugin entry point returns an `emulators.topologies.Topology` (or is a zero-argument factory
returning one). It contains an ID matching the entry-point name, a title, a nonempty tuple of
unique-role `ProviderBinding(role, provider)` records, and a tuple of
`ConnectorEdge(source, destination, trigger, contract)` records whose endpoints are binding roles.
Multiple roles can bind to the same provider; startup deduplicates providers while preserving their first occurrence. See `topology-plugins/reference` for separately buildable examples. The graph and its contracts are
metadata: selecting a topology starts no connectors, deploys no application, and makes no external
API calls. Executable connectors, validation of scenarios or record ownership, optional graph
variants, and automatic coordination with industry data packs are future work.
