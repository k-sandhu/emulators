# Nasdaq

Use provider `nasdaq` for public, read-only synthetic US equity quotes, option chains, short
interest, earnings schedules, company financials, stock screener results, and Nasdaq Trader
symbol directory files. Intercept `api.nasdaq.com` and `www.nasdaqtrader.com` with the
emulator transport, or use the gateway prefix `/nasdaq` on port `44080` or dedicated port
`44174`. No market price, option quote, or fundamental figure is a real market observation.

## Authentication and seed

All endpoints are public and read-only; no API key, OAuth token, or cookie is required.

The reference market date is the UTC `world.anchor` date rolled back to the nearest weekday
(for example, Saturday `2026-12-19` rolls back to Friday `2026-12-18`).

Halcyon Advisory Group is seeded as `HAG` at USD `100.00`. World clients are seeded as
`HAG001` through `HAG024` at `$100.00 + $2.50 * index` (starting at `1`, so `HAG001` starts at
USD `102.50`), matching the base USD prices used in [Alpha Vantage](alphavantage.md) and
[Questrade](questrade.md). `HAG` and the first 18 client tickers (`HAG001`–`HAG018`) are listed
on NASDAQ (`nasdaqlisted.txt`), and the remaining 6 (`HAG019`–`HAG024`) appear in
`otherlisted.txt` (NYSE).

## Endpoints

JSON endpoints on `api.nasdaq.com` return the Nasdaq `{"data": ..., "message": ..., "status": {"rCode": ...}}`
envelope. Symbol directory files on `www.nasdaqtrader.com` return `text/plain` pipe-delimited
records with the standard `File Creation Time:` trailer.

| Method | Host | Path | Behavior |
| --- | --- | --- | --- |
| GET | `api.nasdaq.com` | `/api/quote/{symbol}/option-chain` | Option chain (`assetclass`, `fromdate`, `todate`, `limit`, `offset`) with `data.lastTrade`, `data.totalRecord`, `%B %d, %Y` `expirygroup` headers, compact OCC call `drillDownURL`, and call/put bid, ask, volume, and open interest |
| GET | `api.nasdaq.com` | `/api/quote/{symbol}/summary` | Quote summary (`data.symbol`, `data.summaryData[key].value`, `data.bidask`) |
| GET | `api.nasdaq.com` | `/api/quote/{symbol}/short-interest` | 12 semi-monthly settlement dates (`MM/DD/YYYY`), short interest, average daily share volume, and days to cover |
| GET | `api.nasdaq.com` | `/api/calendar/earnings` | Earnings schedule (`?date=YYYY-MM-DD`, defaults to anchor weekday) with `data.asOf` and `data.rows` |
| GET | `api.nasdaq.com` | `/api/company/{symbol}/financials` | Annual (`frequency=1`) or quarterly (`frequency=2`) income statement, balance sheet, cash flow, and ratio tables |
| GET | `api.nasdaq.com` | `/api/screener/stocks` | Stock screener (`download`, `limit`, `offset`, `exchange`, `sector`, `country`) |
| GET | `www.nasdaqtrader.com` | `/dynamic/SymDir/nasdaqlisted.txt` | Pipe-delimited NASDAQ-listed symbol directory |
| GET | `www.nasdaqtrader.com` | `/dynamic/SymDir/otherlisted.txt` | Pipe-delimited non-NASDAQ symbol directory |
| POST | `api.nasdaq.com` | `/_emulator/actions/set_price` | Update one synthetic listing's spot price (`{"symbol": "HAG", "price": "125.00"}`) |

## MCP server

The custom native MCP server (`nasdaq-mcp`, `official_status="custom-full"`) is served at
`/_emulator/mcp` and `https://mcp.nasdaq.emulators.local/mcp`. It exposes `get_option_chain`,
`get_quote_summary`, `get_short_interest`, `get_earnings_calendar`, `get_company_financials`,
`screen_stocks`, and `get_symbol_directory`, all calling the emulated HTTP routes directly.

## Actions and reset

POST `{"symbol": "HAG", "price": "125.00"}` to `/_emulator/actions/set_price` to shift a
ticker's spot price across the option chain, quote summary, and stock screener. Calling
`POST /_emulator/reset` restores the seeded prices and clears the request journal and faults.

## Known gaps

* Only the PPM-scoped public endpoints listed above are implemented; intraday charts,
  historical OHLC tables, news feeds, insider/institutional ownership, dividend history,
  real-time websockets, and IPO/split calendars are not modeled.
* No real market symbols, exchange holiday calendars, corporate action adjustments, or
  Nasdaq browser anti-bot header/cookie checks are simulated.
* Option chain prices are generated synthetically via a deterministic Black-Scholes model
  around 7 strikes per expiration with compact OCC call symbols in `drillDownURL`; Greeks and
  separate call-only/put-only filters (`callput`, `money`, `type`, `excode`) are not filtered.
* No webhooks or authentication/entitlement tiers are modeled.
