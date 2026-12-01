# Company fixture catalog

This optional package adds five fictional company profiles. The same
deterministic generator grows the existing linked world to each size and
varies the work across industries.

| Data plugin | Company | Active staff | Customers and prospects | Generated work |
| --- | --- | ---: | ---: | --- |
| `birchline-advisory` | Birchline Advisory Partners | 65 | 44 | Controls reviews, document-heavy engagements, and Teams meetings |
| `harbor-freight-small` | Harbor Route Freight | 60 | 40 | Delivery planning, invoice runs, and exception cases |
| `harbor-freight-regional` | Harbor Route Freight | 160 | 110 | A larger version of the same freight operation |
| `meridian-software-growth` | Meridian Workflow Software | 140 | 85 | Customer onboarding, renewals, and software integrations |
| `meridian-software-enterprise` | Meridian Workflow Software | 320 | 220 | Higher customer, staff, and billing volume |

The core emulator continues to provide Halcyon Advisory Group as its default.
The profiles preserve the reference records required by existing providers and
add new staff, group memberships, personal spaces, clients, contacts,
engagements, CRM deals, support cases, files, meetings, invoices, and payments.
Staff department weights, office distribution, team sizes, meeting platform,
case frequency, document mix, and invoice volume differ by profile. Some original reference records and
provider-specific labels retain the advisory theme.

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

Create another `CompanyProfile` in the optional package and register a named
factory in its `emulators.data_plugins` entry points. The generator uses the
profile's population targets and weights to produce records at startup. Each
fact uses IDs of people, customers, items, and engagements from the same world.
There is no large snapshot to maintain.

The starting template sets the current minimum size. See
[the data plugin author contract](data-plugins.md) for the input and output
interface and examples of separately authored data packs.
