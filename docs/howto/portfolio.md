# Portfolio collector compatibility

Run the portfolio profile alone or together with the desktop. Use a fixed weekday
anchor for deterministic snapshots and a matching clock for freshness-sensitive tests.

```sh
uv run emulators serve --profile portfolio,desktop --anchor 2026-10-16 --no-provider-ports
```

The mapping below follows the Personal Portfolio Management project's broker and
quantitative data collectors. Only synthetic issuers and prices are seeded. Start with
`HAG` for the US listing, `HAG.TO` for Toronto, or `HAG.L` for the London holding.
Use the emulator gateway or strict in-process transport for tests. Keep production
credentials, broker token storage, holdings and historical caches separate.

| Consumer modules under `src/ppm` | Provider | Supported input |
|---|---|---|
| `brokers/questrade`, `quant/qt_rest`, `quant/qt_collect` | [Questrade](../providers/questrade.md) | Refresh, accounts, positions, balances, activity, listings, spot quotes, option IDs and batched contract quotes |
| `quant/collect`, `warehouse`, `statements`, `annual`, `quote_check` | [Yahoo Finance](../providers/yahoofinance.md) | Chart OHLCV, adjusted closes, volatility indices and fundamentals timeseries |
| `quant/collect`, `background`, `briefs`, `annual` | [Nasdaq](../providers/nasdaq.md) | Directories, screener, option chains, short interest, summaries, earnings and statements |
| `quant/collect`, `macro_inputs` | [Macro data](../providers/macrodata.md) | Bank of Canada FXUSDCAD and TB.CDN.90D.MID, FRED DTB3 |
| `quant/collect`, `international`, `attention` | [Market files](../providers/marketfiles.md) | Cboe option volumes, FINRA daily short volume, iShares holdings, ApeWisdom mentions |
| `quant/crypto`, `quote_check` | [Crypto markets](../providers/cryptomarkets.md) | Binance pairs, daily bars and trades, Deribit BTC/ETH inverse options and index snapshots |
| `quant/predictions` | [Prediction markets](../providers/predictionmarkets.md) | Polymarket Gamma and Kalshi market lists, paging, binary prices and close times |
| `quant/alpaca_daily`, `quant/alpaca_options` | [Alpaca](../providers/alpaca.md) | Daily stock bars, paginated options snapshots, quotes and Greeks |
| `quant/eodhd_daily`, `quant/exchange_close` | [EODHD](../providers/eodhd.md) | Daily OHLCV and bulk closing prices by exchange, including `HAG.US` and `HAG.TO` |
| Other market experiments | [Alpha Vantage](../providers/alphavantage.md) | Existing quote and symbol search endpoints |

### Reproduce a collection

1. Fetch `/marketfiles/us/options/market_statistics/symbol_data/csv/`. Group volume by
   symbol. Check `Last-Modified` against the selected trading date.
2. Read `/yahoofinance/v8/finance/chart/HAG?range=5y&interval=1d&events=div,splits`.
   Compare the last close with `data.lastTrade` from
   `/nasdaq/api/quote/HAG/option-chain?assetclass=stocks&fromdate=2026-10-30&todate=2027-01-17&limit=5000`.
3. Mint a delegated token with `POST /questrade/_emulator/tokens` and JSON
   `{"user":"p001","scopes":["read_md"]}`. Use its bearer token to fetch
   `/questrade/v1/symbols?names=HAG` and `/questrade/v1/symbols/800000/options`.
   Take `callSymbolId` and `putSymbolId` from a strike and POST the IDs in an
   `ids` array to `/questrade/v1/markets/quotes/options`.
4. Exercise the same joins with `uv run pytest tests/e2e/test_desktop_portfolio.py -q`.

### Limits

The profile covers selected public requests and broker reads. Wealthsimple uses file
imports in the source project. The full yfinance client session, live
social feeds, real exchange holidays, trading and end-to-end scheduled collection are
outside this profile. The PPM broker collector validates the real Questrade API host.
Use host routing and an isolated synthetic token store for that flow. Provider price
actions are local to the provider, so reset after scenarios that intentionally move
one price. Use `EMULATORS_CRYPTOMARKETS_LIVE_QUOTES=1` for Deribit consumers checking
observation timestamps against the hub clock. This changes timestamps only.
