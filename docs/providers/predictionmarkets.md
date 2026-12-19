# Prediction Markets

Use provider `predictionmarkets` for deterministic, public, read-only synthetic prediction markets
in the Polymarket Gamma and Kalshi Trade API v2 dialects. Intercept `gamma-api.polymarket.com`
or `external-api.kalshi.com` with the emulator transport, or use the gateway prefix
`/predictionmarkets` or dedicated port `44178`. No quote, volume, or question is a live market
observation.

## Authentication and seed

All endpoints are public and read-only; no API key or bearer token is required.

Data is seeded deterministically from `ctx.world.anchor` (UTC date rolled back to the nearest
weekday), `ctx.world.org`, and `ctx.world.clients`.

- Halcyon uses synthetic ticker `HAG` with reference price USD `$100.00`.
- World clients use `HAG001`, `HAG002`, ... with reference price `$100 + 2.50 * index` starting
  at `1`.
- Probabilities, bids, asks, volumes, and liquidity are derived from `stable_hash` and remain
  identical across Friday/Saturday/Sunday anchors of the same week.

## Endpoints

### Polymarket Gamma (`gamma-api.polymarket.com`)

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/markets` | Filter by `tag_id`, `closed`, `active`; sort by `order` (`volume24hr`, `volumeNum`, `liquidityNum`, `endDate`, `updatedAt`, `id`) and `ascending`; page with `limit` (1–500) and `offset` (>=0). Returns a JSON array. |
| GET | `/markets/{id}` | Retrieve one market object by ID, or HTTP 404 `{"error": "Market not found."}`. |

Each Polymarket market includes `active`, `closed`, `acceptingOrders`, JSON-encoded strings
`outcomes` (`["Yes", "No"]`) and `outcomePrices`, `bestBid`, `bestAsk`, `endDate`, `id`,
`question`, `slug`, `events` (with tag metadata such as `id: "604"`), `volume24hr`, `volumeNum`,
`liquidityNum`, and `updatedAt`.

### Kalshi Trade API v2 (`external-api.kalshi.com`)

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/trade-api/v2/markets` | Filter by `status` (`open`/`active`/`closed`), `series_ticker` (e.g. `KXFED`, `KXHAG`), `event_ticker`, and comma-separated `tickers`; page with `limit` (1–1000) and opaque `cursor`. Returns `{"markets": [...], "cursor": "..."}`. |
| GET | `/trade-api/v2/markets/{ticker}` | Retrieve `{"market": {...}}` by ticker (case-insensitive), or HTTP 404 `{"error": {"code": "not_found", "message": "Market not found."}}`. |

Each Kalshi row is a binary market containing `ticker`, `title`, `event_ticker`, `series_ticker`,
`market_type`, `status`, `close_time`, `yes_bid_dollars`, `yes_ask_dollars`, `last_price_dollars`,
`volume_fp`, `volume_24h_fp`, `liquidity_dollars`, `rules_primary`, and `updated_time`.

`KXFED` contains six open binary markets and one closed market. `KXHAG` contains open binary
markets for `HAG` and every seeded world client.

## MCP server

`src/emulators/mcp/servers/predictionmarkets.py` registers a `custom-full` MCP server
(`predictionmarkets-mcp`) whose tools call the provider's HTTP API:

- `polymarket_list_markets`
- `polymarket_get_market`
- `kalshi_list_markets`
- `kalshi_get_market`
- `market_overview`

Resource `predictionmarkets://markets/overview` returns top open Polymarket tag `604` markets and
open Kalshi `KXFED` markets.

## Known gaps

- Read-only subset only: no trading, order books, trades, candles, CLOB APIs, authentication, or
  webhooks.
- Polymarket supports `/markets` and `/markets/{id}` only (no `/events`, `/tags`, `/series`, or
  full-text search).
- Kalshi supports `/trade-api/v2/markets` and `/trade-api/v2/markets/{ticker}` only (no order
  book depth, series/event endpoints, settlements, or authenticated portfolio routes).
- Exchange holidays and intraday price moves are not modeled; quotes are anchored to the rolled-back
  UTC weekday.
- Reset restores the seeded store snapshot via `POST /_emulator/reset`.
