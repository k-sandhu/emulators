# Company fixture catalog

This optional package ships ten fictional company profiles across eight industries.
One deterministic generator builds the records from the profile, seed, and anchor date.

| Data plugin | Company | Active staff | Customers and prospects | Generated work |
| --- | --- | ---: | ---: | --- |
| `birchline-advisory` | Birchline Advisory Partners | 65 | 44 | Controls reviews, document-heavy engagements, and Teams meetings |
| `harbor-freight-small` | Harbor Route Freight | 60 | 40 | Delivery planning, invoice runs, and exception cases |
| `harbor-freight-regional` | Harbor Route Freight | 160 | 110 | A larger version of the same freight operation |
| `meridian-software-growth` | Meridian Workflow Software | 140 | 85 | Customer onboarding, renewals, and software integrations |
| `meridian-software-enterprise` | Meridian Workflow Software | 320 | 220 | Higher customer, staff, and billing volume |
| `copperleaf-retail` | Copperleaf Market Group | 245 | 185 | Stock replenishment, promotional settlements, and returns |
| `foundry-manufacturing` | North Foundry Components | 480 | 260 | Production schedules, supplier quality, and a year of billing activity |
| `lakeshore-health-admin` | Lakeshore Health Operations | 210 | 120 | Vendor, supply, and facilities administration |
| `riverspan-college` | Riverspan College Services | 115 | 72 | Campus procurement, term readiness, and access rollouts |
| `juniper-nonprofit` | Juniper Community Initiative | 50 | 35 | Grant milestones, volunteer planning, and partner reporting |

The core emulator continues to provide Halcyon Advisory Group as its default.
The profiles preserve the reference records required by existing providers and
add new staff, group memberships, personal spaces, clients, contacts,
engagements, CRM deals, support cases, files, meetings, invoices, and payments.
Staff department weights, office distribution, team sizes, meeting platform,
activity date range, case frequency, document mix, and invoice volume differ
by profile. Some original reference records and provider-specific labels
retain the advisory theme. The healthcare and education profiles cover
administrative workflows using fictional contacts.

## Install and select

```bash
uv sync --locked
uv build --wheel data-plugins/company-fixtures --out-dir dist/fixtures
uv pip install --no-deps dist/fixtures/emulators_data_company_fixtures-0.1.0-py3-none-any.whl
uv run --no-sync emulators data-plugins
uv run --no-sync emulators world --data-plugin harbor-freight-regional --seed demo --anchor 2026-10-16
uv run --no-sync emulators serve --data-plugin harbor-freight-regional --seed demo --anchor 2026-10-16 --providers google,quickbooks,hubspot
```

Version and install the wheel independently of the core emulator. Select
providers separately so a test only pays to initialize the APIs it uses.
The same profile, seed, and anchor reproduce records and IDs. Different
profiles have separate seeded tenant identities even when the company name
is the same.

## Add a profile

Copy an entry in [profiles.toml](../data-plugins/company-fixtures/src/emulators_company_fixtures/profiles.toml).
Change the profile key, headcount, account count, department weights, and
workflows. Register a bound factory in the package's `emulators.data_plugins`
entry points. The generator uses those parameters to link people, customers,
items, and engagements at startup.

For your own plugin wheel, `parse_profiles(toml_text)` and
`build_company(profile, seed, anchor)` are available from
`emulators_company_fixtures`. You can ship your own profile TOML with the wheel
and have its entry point call the same generator.

The starting template sets the current minimum size. See
[the data plugin author contract](data-plugins.md) for the input and output
interface and examples of separately authored data packs.
