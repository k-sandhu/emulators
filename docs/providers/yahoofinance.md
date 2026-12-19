# Yahoo Finance

Use provider `yahoofinance` for deterministic synthetic OHLCV chart series, corporate events
(dividends and splits), volatility indices, and annual fundamentals timeseries. Intercept
`query1.finance.yahoo.com` or `query2.finance.yahoo.com` with the emulator transport, or use
the gateway prefix `/yahoofinance` or dedicated port `44173`. No price or financial metric is
a real market observation.

## Authentication and seed

All Yahoo Finance data endpoints are public and read-only; no API key, cookie, crumb, or
Bearer token is required.

Securities are seeded deterministically from the shared world organization and clients:

- `HAG` represents the world organization (`Halcyon Advisory Group`) at USD `100.00` on NYSE
  (`America/New_York`).
- `HAG001` through `HAG024` represent world clients at USD `100.00 + 2.50 * index` (starting
  at index `1`, e.g. `HAG001` at `102.50`).
- `.TO` listings (`HAG.TO`, `HAG001.TO`, ...) mirror each equity in CAD at `1.35x` USD on
  Toronto (`America/Toronto`, e.g. `HAG.TO` at CAD `135.00`).
- `.L` listings match the USD London holdings in [market files](marketfiles.md).
- Volatility indices `^VIX` (`18.50`) and `^VIX3M` (`21.25`) are seeded as `INDEX`
  instruments on Chicago Options (`America/Chicago`) with zero volume.

The latest trading day is the UTC world anchor date rolled back to a weekday (Monday–Friday).
The final weekday close and adjusted close match each symbol's seeded value.

## Endpoints

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/v8/finance/chart/{symbol}` | `interval` (`1m`–`1h`, `1d`, `5d`, `1wk`, `1mo`, `3mo`), `range` (`1d`–`10y`, `ytd`, `max`), `period1`/`period2` (Unix seconds), `events` (`div,splits`), `includeAdjustedClose` |
| GET | `/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}` | `type` (comma-separated `annual*`, `quarterly*`, or `trailing*` keys), optional `period1`/`period2` |
| POST | `/_emulator/actions/set_price` | Change one symbol's latest weekday closing price |
| POST | `/_emulator/mcp` | Native MCP tools include `get_chart`, `get_fundamentals_timeseries`, `get_market_overview`, `get_corporate_actions` and `set_simulated_price` |

Chart timestamps are sorted ascending Unix seconds. Daily and higher intervals include
`indicators.quote[0]` (OHLCV) and `indicators.adjclose[0].adjclose`. Intraday `1m` bars cover
regular market hours (`09:30`–`15:59` for New York and Toronto, `08:30`–`14:59` for CBOE,
`08:00`–`16:29` for London) and end
at the day's closing price.

## Actions and reset

POST `{"symbol": "HAG", "price": "115.25"}` to `/_emulator/actions/set_price` to move a
symbol's latest weekday close and `regularMarketPrice`. Historical bars remain deterministic.
`POST /_emulator/reset` restores the seeded prices.

## Known gaps

- Scoped to v8 chart (`/v8/finance/chart/{symbol}`) and fundamentals timeseries
  (`/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}`). Endpoints such as
  `/v10/finance/quoteSummary`, `/v7/finance/quote`, search/autocomplete, options chains,
  and screener APIs are not implemented.
- No Yahoo cookie/crumb handshake, live WebSocket streaming, pre/post-market intraday bars,
  real market holidays, or real vendor ticker symbols.
- `1m` intraday lookback is capped at 7 trading days (60 trading days for other intraday
  intervals); historical daily lookback is capped at 10 years before the anchor weekday.
- Fundamentals timeseries computes accounting-coherent annual/quarterly values from seeded
  world revenues; non-standard keys with valid `annual`/`quarterly`/`trailing` prefixes fall
  back to deterministic revenue-scaled series.
