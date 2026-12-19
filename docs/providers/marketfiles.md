# Market Reference Files

Use provider `marketfiles` for deterministic, public read-only market reference files and
social sentiment rankings. Intercept `www.cboe.com`, `cdn.finra.org`, `www.ishares.com`, or
`apewisdom.io` with the emulator transport, or use the gateway prefix `/marketfiles` or
dedicated port `44176`. No data is a real market observation.

## Authentication and seed

All endpoints are public read-only and require no authentication.

Synthetic issuers come from `ctx.world`: `HAG` represents `ctx.world.org.name` at USD
`100.00`, and each client `c001`, `c002`, ... maps to `HAG001`, `HAG002`, ... at USD
`100.00 + 2.50 * index`. The effective reference date (`as_of_date`) is the UTC date of
`ctx.world.anchor`, rolled back to Friday when the anchor falls on a weekend.

Volumes, share quantities, mentions, and upvotes are derived deterministically via
`stable_hash` and stored in the `securities` collection (so control-plane mutations via
`PUT /_emulator/state/securities` are reflected immediately and restored by
`POST /_emulator/reset`).

## Endpoints

| Method | Host | Path | Response |
| --- | --- | --- | --- |
| GET | `www.cboe.com` | `/us/options/market_statistics/symbol_data/csv/` | `text/csv` (`Symbol,Call/Put,Volume`) with RFC 7231 `Last-Modified` for anchor weekday |
| GET | `cdn.finra.org` | `/equity/regsho/daily/CNMSshvol{YYYYMMDD}.txt` | `text/plain` pipe-delimited `Date\|Symbol\|ShortVolume\|ShortExemptVolume\|TotalVolume\|Market` with `Last-Modified`; prior weekdays generate deterministic history; weekends, future dates, and malformed filenames return `404` |
| GET | `www.ishares.com` | `/us/products/239594/ishares-msci-acwi-ex-u-s-etf/latest-holdings.csv` | `text/csv` with line 1 fund name, line 2 `Holdings as of,"%b %d, %Y"`, line 3 header (`Ticker,Name,Sector,Asset Class,...`), `Asset Class=Equity`, `Exchange=London Stock Exchange`, `Weight (%)` summing to `100.00`, and `Last-Modified` |
| GET | `apewisdom.io` | `/api/v1.0/filter/{board}/page/{page}` | `application/json` with `count`, `pages`, `current_page`, and `results[]` (`rank`, `ticker`, `name`, `mentions`, `upvotes`, `rank_24h_ago`, `mentions_24h_ago`); unknown board returns `404`, `page < 1` returns `400`, pages beyond `pages` return `results: []` |

Supported ApeWisdom boards: `all`, `all-stocks`, `all-crypto`, `wallstreetbets`, `stocks`,
`investing`, `options`, `pennystocks`, `spac`, `superstonk`, and `4chan`.

## MCP server

The `custom-full` server `marketfiles-mcp` calls the emulated endpoints through five read-only tools.
`get_cboe_symbol_data`, `get_finra_short_volume`, `get_ishares_holdings` and
`get_apewisdom_filter` fetch the individual sources. `symbol_volumes` combines Cboe and FINRA.

## Known gaps

- No market holiday calendar: only Saturdays and Sundays are treated as non-trading days.
- Cboe CSV divides synthetic volume between calls and puts. Exchange filtering is omitted.
- FINRA Reg SHO files omit the trailing record-count line so strict pipe-delimited parsers
  work without special-casing a 1-column footer.
- iShares holdings omit the real BlackRock multi-line disclaimer/footer block, use a fixed
  `London Stock Exchange` value, and report all issuers in `USD` with `FX Rate=1.00` to stay
  consistent with the `100 + 2.50 * index` synthetic USD price model.
- ApeWisdom uses `page_size=10` (real API uses `100`) so pagination is exercised with the
  25 seeded issuers, returns JSON integers for numeric counters (real API occasionally
  encodes them as strings), and reuses the Halcyon issuer universe for `all-crypto`.
- No webhooks, write operations, or official vendor SDK packages apply to these public
  read-only feeds.
