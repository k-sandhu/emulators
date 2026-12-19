# Alpaca paper trading and stock data

Enable `alpaca` on port 44141 or use `http://localhost:44080/alpaca`. The provider intercepts
`paper-api.alpaca.markets` for account and order operations and `data.alpaca.markets` for market data.
The hosts `app.alpaca.markets` and `api.alpaca.markets` serve OAuth only. Requests to live trading
paths on the latter host return 404. Use the local gateway or the intercepted client for every test.

## Authentication and account isolation

The [paper trading headers](https://docs.alpaca.markets/us/v1.1/reference/authentication-2)
for the first synthetic account are `APCA-API-KEY-ID: PK-TEST-p001` and
`APCA-API-SECRET-KEY: paper-secret-p001`. Substitute another active employee ID in both values for
another account. For example, `p018` is Maya Chen in the default world.

For [OAuth](https://docs.alpaca.markets/us/docs/using-oauth2-and-trading-api), use a test client ID,
`env=paper`, `response_type=code`, an HTTP(S) redirect URI and optional `state`. The emulator accepts
`login_hint=p018` or an employee email, defaulting to the first employee. Redeem the single-use code
with form fields `grant_type=authorization_code`, `code`, `client_id`, test `client_secret` and
`redirect_uri`. OAuth defaults to read access. Request `scope=trading` for orders and liquidation.

The control plane also issues bearer tokens via `POST /_emulator/tokens`. Pass `{"user":"p001"}`
for unrestricted paper operations within that account or set explicit scopes. App-only test tokens
select the first account. Orders, positions and fills stay isolated even for matching client order IDs.

## Seed and accounting

Each active employee starts with USD 98,000 cash and ten AAPL shares at a cost of USD 200 each.
Initial equity is USD 100,000. Synthetic ticker fixtures include AAPL, MSFT, SPY, TSLA and NVDA.
The paper exchange also lists HAG and HAG001 through HAG024 for the world organization
and its clients. Opening prices match [Alpha Vantage](alphavantage.md) and
[Questrade](questrade.md). [Plaid](plaid.md) holds the first three client securities.
All prices and executions are local test data. Updates stay within each provider.

[Orders](https://docs.alpaca.markets/us/docs/orders-at-alpaca) reserve cash or shares immediately.
A marketable buy executes at the ask and a sell at the bid. Positions use a
[weighted average cost](https://docs.alpaca.markets/us/v1.4.2/docs/position-average-entry-price-calculation).
The midpoint marks open positions. Fills update cash, holdings, P/L, available quantities, activities
and daily portfolio values. Trading quantities and prices use decimal strings. Market data and
portfolio time series use JSON numbers.

## Endpoints

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `app.alpaca.markets/oauth/authorize` | Redirect with authorization code and state |
| POST | `api.alpaca.markets/oauth/token` | Exchange code for a bearer token |
| GET | `/v2/account` | Cash, equity, market value and available buying power |
| GET | `/v2/account/portfolio/history` | Daily valuation, profit and loss. Use `timeframe=1D` and `period=7D` or `1M` |
| GET | `/v2/account/activities`, `/v2/account/activities/FILL` | Executions, newest first. Use `page_size` up to 100 and last activity ID as `page_token` |
| GET | `/v2/assets`, `/v2/assets/{symbol_or_id}` | Active synthetic US equities and ETF |
| GET | `/v2/positions`, `/v2/positions/{symbol_or_id}` | Open holdings and their valuation |
| DELETE | `/v2/positions/{symbol_or_id}` | Sell all, a `qty`, or a `percentage` |
| POST | `/v2/orders` | Simple market and limit quantity orders, day or GTC. Fractional shares require day |
| GET | `/v2/orders` | [Order filters](https://docs.alpaca.markets/us/reference/getallorders-1) include status, direction, side, symbols, after and until. Defaults to 50 open orders, max 500 |
| GET | `/v2/orders/{id}`, `/v2/orders:by_client_order_id` | Retrieve by order ID or `client_order_id` query |
| PATCH | `/v2/orders/{id}` | Replace an unfilled limit order and link both order IDs |
| DELETE | `/v2/orders/{id}`, `/v2/orders` | Cancel one (204) or all open orders (207) |
| GET | `/v2/stocks/quotes/latest`, `/v2/stocks/{symbol}/quotes/latest` | Bid, ask, sizes and timestamp on the data host (accepts `feed` in `iex`, `sip`, `otc`) |
| GET | `/v2/stocks/bars/latest`, `/v2/stocks/{symbol}/bars/latest` | Latest synthetic minute bar on the data host (accepts `feed`) |
| GET | `/v2/stocks/bars`, `/v2/stocks/{symbol}/bars` | [Historical OHLCV](https://docs.alpaca.markets/us/reference/stockbars) with timeframe, `adjustment`, `feed`, `asof` (or `-`), inclusive start and end, sort and opaque page token |
| GET | `/v1beta1/options/snapshots/{symbol}` | Deterministic synthetic option chain snapshots keyed by compact OCC symbol (e.g. `HAG261120C00100000`) on the data host with `feed` (`indicative`, `opra`), `limit` (default 100, max 1000) and `page_token` |

For multi-symbol data, pass `symbols=AAPL,MSFT`. The bar limit applies across symbols (default
1,000 and max 10,000). Daily bar timestamps are UTC RFC3339 aligned to midnight
`America/New_York`. Option snapshots return `latestQuote`, `latestTrade`, `dailyBar`,
`impliedVolatility` and Black-Scholes `greeks` (`delta`, `theta`, `gamma`, `rho`, `vega`)
for two monthly third-Friday expirations and five strikes around the current mark. Pass
`next_page_token` back as `page_token` with the same query.

## Actions and webhooks

Submit a resting order with `POST /v2/orders` and this JSON body.

```json
{"symbol":"MSFT","qty":"4","side":"buy","type":"limit","limit_price":"390","time_in_force":"day"}
```

1. Post `{"order_id":"<returned id>","qty":"1.5","price":"389"}` to
   `/_emulator/actions/fill_order` to simulate a partial fill. Quantity defaults to all remaining
   shares and price to the limit. The action rejects worse-than-limit fills.
2. Post `{"symbol":"MSFT","bid":"387.98","ask":"388"}` to `/_emulator/actions/set_quote`.
   This updates the shared quote and fills crossing orders across accounts. The example finishes at
   an average of 388.375 with four shares and a cost basis of 1,553.50.
3. Call `POST /_emulator/reset` to restore every paper account and price fixture.

No webhook signatures, streaming or event delivery. Poll orders and fill activities.
The optional official SDK test runs with
`uv run --frozen --with alpaca-py python -m pytest tests/sdk/test_alpaca_sdk.py -q`.

## Known gaps

- Cash-only long US equities. No margin, short sales, regulatory checks, settlement, fees, crypto,
  options, order legs, notional orders or corporate actions. Day orders stay open until acted upon.
  Replacing a partially filled order is unsupported. Some broker-specific error subcodes are simplified.
- Synthetic fills have no venue latency, market calendar or volume constraints. Position cost uses
  weighted averages across days. Daily portfolio history carries forward closing equity, uses UTC
  dates, caps at 365 days, approximates months as 30 days and includes today's snapshot.
- Data fixtures cover 21 weekdays of daily bars and 60 one-minute bars on the last seeded weekday.
  Without a start date, queries use that last session. Latest bars follow the simulated mark.
  Stock `feed` (`iex`, `sip`, `otc`), `adjustment` (`raw`, `split`, `dividend`, `spin-off`, `all`)
  and `asof` (date/instant or `-`) are validated and bound to page tokens, but feed differences,
  corporate-action adjustments and historical quote replay are omitted.
- Option snapshots are a read-only synthetic subset priced with constant-rate Black-Scholes off
  the equity mark (two monthly expirations, five strikes, call and put). Options trading,
  historical option bars/trades, contract filters (`type`, expiration/strike bounds), `prevDailyBar`,
  multi-symbol option snapshots and OPRA entitlement gating are omitted.
- OAuth login is headless and supports paper accounts only. The public client registration workflow,
  dashboard, live trading and Broker API are outside this provider.

## Compatibility notes

The paper account configuration endpoint and get_account_config report the long-only cash configuration. Positions include asset_marginable from the corresponding asset.

## Limit scenarios

See the [usage profile table](../howto/rate-limits.md) for the optional `USAGE_PLAN`
settings, supported operations and assumptions for this provider.
