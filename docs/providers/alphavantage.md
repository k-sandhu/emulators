# Alpha Vantage

Use provider `alphavantage` for synthetic quotes, FX and daily history. Intercept
`www.alphavantage.co` or `alphavantage.co` with the emulator transport, or use the gateway
prefix `/alphavantage` or dedicated port `44144`. No price is a real market observation.

## Authentication and seed

Use query parameter `apikey=demo` or configure `EMULATORS_ALPHAVANTAGE_API_KEY` with a test
value. A token from `POST /_emulator/tokens` is also accepted as the API key. Data is common
to all key holders. Missing and invalid keys return an HTTP 200 `Information` envelope.

Halcyon uses `HAG`. World clients use `HAG001` through `HAG024`, with `.TRT` for their Toronto
listings. For example, Northwind Logistics starts at USD 102.5000 for `HAG001` and CAD 138.3800
for `HAG001.TRT`. One synthetic USD equals CAD 1.35, EUR 0.92 or GBP 0.79. Equity prices and
volumes use string values in JSON.

## Endpoints

Every data request uses the [Alpha Vantage query API](https://www.alphavantage.co/documentation/).
For example, GET `/query?function=GLOBAL_QUOTE&symbol=HAG001&apikey=demo`.

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/query?function=SYMBOL_SEARCH` | `keywords` matches ticker or name, up to ten matches |
| GET | `/query?function=GLOBAL_QUOTE` | `symbol` returns latest OHLC, volume and change |
| GET | `/query?function=TIME_SERIES_DAILY` | `symbol`, optional `outputsize=compact` (100 weekdays) or `full` (252) |
| GET | `/query?function=TIME_SERIES_DAILY_ADJUSTED` | Same history with adjusted close, dividend and split fields |
| GET | `/query?function=CURRENCY_EXCHANGE_RATE` | `from_currency` and `to_currency` for USD, CAD, EUR or GBP |
| POST | `/_emulator/actions/set_price` | Change one listing's most recent closing price |

The equity functions support `datatype=csv`. The default is JSON. Daily data is ordered newest
first, ending on the last weekday on or before the world anchor. There is no cursor pagination.

## Actions and known gaps

POST `{"symbol":"HAG001","price":"110.1250"}` to `/_emulator/actions/set_price` to test a price
change. The quote and latest daily bar update together. Other listings and older bars stay fixed.
Reset restores the seed.

No webhooks or signatures, intraday streaming, actual exchange holidays, real symbols, subscription
limits or corporate actions. Full history is capped at 252 synthetic trading days. Adjusted closes
match closes. The repository has no Alpha Vantage SDK dependency.

## Limit scenarios

See the [usage profile table](../howto/rate-limits.md) for the optional `USAGE_PLAN`
settings, supported operations and assumptions for this provider.
