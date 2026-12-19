# Macro Data (Bank of Canada & FRED)

Use provider `macrodata` for deterministic synthetic macroeconomic time series matching
the public Bank of Canada Valet JSON API and FRED `DTB3` HTML/CSV endpoints. Intercept
`www.bankofcanada.ca` or `fred.stlouisfed.org` with the emulator transport, or use the
gateway prefix `/macrodata` or dedicated port `44175`. No observation is real market data
and no live network call is ever made.

## Authentication and seed

All vendor endpoints are public and read-only; no API key, OAuth token, or cookie is
required.

The latest observation date is derived from `ctx.world.anchor` converted to UTC and rolled
back to the most recent weekday (Mon–Fri). History covers 6 calendar years of weekday
dates (over 5 full years) ending on that day. Series values are computed causally from the
series metadata and calendar date alone, so overlapping dates return identical values
regardless of requested `start_date`, `end_date`, `recent`, or future query bounds.

Seeded store collections:

* `series` — metadata and base levels for `FXUSDCAD` (`1.3500`, 4 decimals),
  `TB.CDN.90D.MID` (`3.85`, 2 decimals), and `DTB3` (`4.25`, 2 decimals).
* `securities` — synthetic USD equity reference entries derived from the shared world:
  `HAG` (`ctx.world.org.name`, `$100.00`) and `HAG001`.. (`ctx.world.clients`,
  `$100.00 + $2.50 * index` starting at `1`).

## Endpoints

Host routing enforces vendor separation (`www.bankofcanada.ca` serves only Valet routes;
`fred.stlouisfed.org` serves only FRED routes). Gateway prefix `/macrodata/...` and port
`44175` serve both sets.

| Host | Method | Path | Parameters and behavior |
| --- | --- | --- | --- |
| `www.bankofcanada.ca` | GET | `/valet/observations/{series}/json` | `series` is `FXUSDCAD` or `TB.CDN.90D.MID`. Optional `start_date`, `end_date` (`YYYY-MM-DD`), `recent` (positive int; cannot mix with dates), `order_dir` (`asc` default or `desc`). Returns `terms`, `seriesDetail`, and `observations` (`[{"d": "YYYY-MM-DD", "<series>": {"v": "..."}}]`). |
| `fred.stlouisfed.org` | GET | `/data/DTB3` | HTML page with `<td>DTB3</td>`, `3-Month Treasury Bill Secondary Market Rate, Discount Basis`, and a `<pre>` block of `#YYYY-MM-DD| value` lines. Optional `cosd`/`coed` (or `start_date`/`end_date`) ISO date bounds. |
| `fred.stlouisfed.org` | GET | `/graph/fredgraph.csv` | Required `id=DTB3`; optional `cosd`/`coed` ISO date bounds. Returns CSV with header `observation_date,DTB3`. |

Values in `/data/DTB3` and `/graph/fredgraph.csv?id=DTB3` match identically on every date.
Validation errors on Bank of Canada routes return the Valet envelope
`{"message": "...", "docs": "https://www.bankofcanada.ca/valet/docs"}` with HTTP
`400`/`404`. FRED routes return `{"error": {"code": "...", "message": "..."}}`.

## Control plane and reset

Standard `/_emulator/*` endpoints apply. Mutating `series` or `securities` via
`/_emulator/state/{collection}` or adding rules via `/_emulator/faults` takes effect
immediately; `POST /_emulator/reset` restores the seeded state and clears faults and the
request journal.

## MCP server

Registered as `macrodata` (`macrodata-mcp`, status `custom-full`, `matches_official=False`)
in `src/emulators/mcp/servers/macrodata.py`. All tools call the emulated HTTP endpoints:

* `get_boc_observations` — Bank of Canada Valet JSON observations (`FXUSDCAD`, `TB.CDN.90D.MID`).
* `get_fred_csv` — FRED CSV observations (`DTB3`).
* `get_fred_data` — FRED HTML page (`DTB3`).
* `latest_rates` returns all three series and `bill_spread` compares matched observations.
* Resource `macrodata://rates/latest` and prompt `macrodata_rate_snapshot`.

## Known gaps

* Public read-only subset only: no webhooks, signatures, custom provider actions, or auth.
* Only `FXUSDCAD`, `TB.CDN.90D.MID`, and `DTB3` are modeled; no other Valet series, series
  groups, CSV/XML Valet formats, FRED API (`/fred/series/*`), or market/holiday calendars.
* Weekdays exclude weekends only (Canadian and US statutory holidays still emit rows).
* Synthetic tickers (`HAG`, `HAG001`..) are seeded in `securities` for cross-provider
  alignment but are not exposed as Valet/FRED series.
* FRED HTML `/data/DTB3` omits full site chrome/charts and serves only the summary metadata
  table plus `#YYYY-MM-DD| value` lines inside `<pre>`.
