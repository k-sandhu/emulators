# Crypto Markets (Binance Spot & Deribit Options)

Use provider `cryptomarkets` for deterministic synthetic crypto spot and inverse options market
data. Intercept `api.binance.com`, `data-api.binance.vision`, or `www.deribit.com` with the
emulator transport, or reach the provider via the gateway prefix `/cryptomarkets` or dedicated
port `44177`. All endpoints are public read-only and require no authentication. No price is a
live market observation.

## Seed and anchor behavior

Seed data is derived deterministically from `ctx.world`:

- Binance daily candles include weekends through the UTC anchor day. Deribit snapshots
  default to 08:00 UTC on that day. Set `EMULATORS_CRYPTOMARKETS_LIVE_QUOTES=1` to stamp
  book observations and JSON-RPC responses with the hub clock. Prices remain synthetic.
- **Crypto pairs**: `BTCUSDT` and `ETHUSDT` are seeded deterministically from `ctx.world.seed` and
  `ctx.world.org.slug`.
- **Synthetic world tickers**: `HAGUSDT` (`ctx.world.org.name`, USD `$100.00`) and
  `HAG001USDT`..`HAG024USDT` (`ctx.world.clients`, `$100.00 + $2.50 * index` starting at `1`) are
  also listed on the Binance Spot surface.
- **Deribit inverse options**: Matched call/put pairs for `BTC` and `ETH` across five strikes
  around ATM and two expirations (`+17` days and `+70` days from the anchor day at `08:00:00Z`),
  priced with Black-76 in inverse coin units (`instrument_type: "reversed"`, `contract_size: 1`,
  `base_currency == quote_currency == settlement_currency == coin`, `counter_currency: "USD"`).

## Endpoints

### Binance Spot (`api.binance.com`, `data-api.binance.vision`)

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/api/v3/exchangeInfo` | Optional `permissions` (e.g. `SPOT`), `showPermissionSets`, `symbol`, or `symbols` JSON array |
| GET | `/api/v3/klines` | `symbol`, `interval` (e.g. `1d`, `1h`), optional `limit` (default 500, max 1000), `startTime`, `endTime` |
| GET | `/api/v3/aggTrades` | `symbol`, optional `limit` (default 500, max 1000), `fromId`, `startTime`, `endTime` |

Errors return Binance's `{"code": <int>, "msg": "..."}` envelope (HTTP 400/404).

### Deribit Public JSON-RPC (`www.deribit.com`)

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/api/v2/public/get_instruments` | `currency` (`BTC`, `ETH`, `any`), optional `kind` (`option`), `expired` (`false`) |
| GET | `/api/v2/public/get_book_summary_by_currency` | `currency` (`BTC`, `ETH`), optional `kind` (`option`) |
| GET | `/api/v2/public/get_index_price` | `index_name` (`btc_usd`, `eth_usd`) |

Responses use Deribit's JSON-RPC 2.0 envelope (`jsonrpc`, `testnet: false`, `usIn`, `usOut` in
microseconds, `usDiff`, `result`). Invalid parameters return HTTP 400 with `error.code = -32602`.

### Control plane and MCP

- `POST /_emulator/actions/set_price`: body `{"symbol": "BTCUSDT", "price": "74500.00"}` updates
  the spot price and reprices matching Deribit index and option books. `POST /_emulator/reset`
  restores the seeded snapshot.
- Native MCP (`cryptomarkets-mcp`, `custom-full`) is mounted at `/_emulator/mcp` with tools
  `binance_exchange_info`, `binance_klines`, `binance_agg_trades`, `deribit_get_instruments`,
  `deribit_get_book_summary`, `deribit_get_index_price`, and `set_simulated_price`.

## Known gaps

- Read-only public market data only; private/signed Binance trading endpoints, API-key headers,
  and Deribit authenticated/orderbook-depth/WebSocket streams are not emulated.
- Deribit instruments cover active inverse BTC and ETH options only (no futures, perpetuals,
  linear USDC options, combo instruments, or expired contract archives).
- Binance kline/trade history is generated synthetically from deterministic formulas rather than
  replaying historical order books or exchange maintenance windows.
- Deribit JSON-RPC POST (`/api/v2`) batch/subscription methods are omitted; HTTP GET public
  endpoints are provided.
