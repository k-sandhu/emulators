# EODHD

Use provider `eodhd` for deterministic, read-only end-of-day equity history and bulk market
snapshots. Intercept `eodhd.com` with the emulator transport, or use the gateway prefix
`/eodhd` or dedicated port `44179`. No outbound network calls are made and no price is a real
market observation.

## Authentication and seed

Every data endpoint requires the `api_token` query parameter validated against `ctx.tokens`:

- Mint a token via `POST /_emulator/tokens` (recommended for tests and MCP).
- A seeded local synthetic token (`local-eodhd-token`) is also listed in `GET /_emulator/info`
  and restored on reset.
- Missing, empty, invalid, expired, or Bearer-only requests return HTTP `401` with
  `{"message": "Unauthenticated."}`.

Synthetic issuers derive deterministically from `ctx.world`:

- `HAG`: `ctx.world.org.name`, anchor USD close `100.00`.
- `HAG001`, `HAG002`, ...: `ctx.world.clients` (1-indexed), anchor USD close `100.00 + 2.50 * index`.

Each issuer is listed across three exchanges:

| Market | Currency | Synthetic FX multiplier | `HAG` anchor close | `HAG001` anchor close |
| --- | --- | --- | --- | --- |
| `US` | USD | `1.00` | `100.0` | `102.5` |
| `TO` | CAD | `1.35` | `135.0` | `138.38` |
| `LSE` | GBP | `0.79` | `79.0` | `80.98` |

The latest trading day is the UTC date of `ctx.world.anchor`, rolled back to Friday if it falls
on Saturday or Sunday. Older weekday bars are generated lazily from `stable_hash(symbol, date)`.

## Endpoints

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/api/eod/{symbol}` | `api_token` (required), `fmt=json`, `period=d`, `order=a\|d`, optional inclusive `from` and `to` (`YYYY-MM-DD`). Returns JSON array of `{date, open, high, low, close, adjusted_close, volume}`. Defaults to the latest 100 weekdays ending at `to` (or anchor day). |
| GET | `/api/eod-bulk-last-day/{market}` | `api_token` (required), `fmt=json`, optional `date` (`YYYY-MM-DD`, defaults to anchor day). Markets: `US`, `TO`, `LSE`. Returns JSON array with the same OHLCV fields plus `code` and `exchange_short_name`. |

Non-trading (weekend) or future dates return `[]`. Reversed `from > to` ranges return `[]`.
`to` values after the anchor trading day are clamped to the anchor day. Unknown tickers or
exchanges return HTTP `404` (`{"message": "..."}`); invalid format, period, order, dates, or
ranges exceeding 3,660 calendar days return HTTP `400`.

## MCP server

`src/emulators/mcp/servers/eodhd.py` registers a `custom-full` MCP server (`eodhd-mcp`) whose
tools call the provider's HTTP endpoints with a minted `api_token`:

- `get_eod_history`
- `get_bulk_eod`
- `get_latest_close`
- `compare_listings`
- `summarize_market`
- `get_period_summary`

It also exposes resource `eodhd://markets/us/latest` and prompt `eodhd_market_brief`.

## Known gaps

- Read-only; no write endpoints, webhooks, or custom actions.
- Only `fmt=json`, `period=d`, and exchanges `US`, `TO`, `LSE` are supported (no CSV, weekly, or
  monthly aggregation).
- `adjusted_close` always equals `close` (no splits, dividends, or corporate actions).
- Weekends are excluded, but exchange-specific market holidays are not modeled.
- Bulk `symbols`, `filter`, and `type` query parameters are not implemented.
- Fundamentals, intraday, real-time, search, news, options, and WebSocket APIs are outside scope.
- Date ranges on `/api/eod/{symbol}` are capped at 3,660 calendar days.
- No live vendor calls or official EODHD SDK/MCP parity (`custom-full`).
