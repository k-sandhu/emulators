# Questrade portfolio and market data

Use provider `questrade` with the emulator transport or the gateway prefix `/questrade`
on port 44080. Its dedicated port is 44145. Authentication hosts are
`login.questrade.com` and `practicelogin.questrade.com`. API hosts match
`api*.iq.questrade.com` and `api*.iq.practice.questrade.com`. Both environments share one
synthetic read-only brokerage. Do not supply real credentials.

## Run the finance sandbox

Start just the six financial services on the local gateway.

```powershell
uv run emulators serve --providers questrade,alpaca,alphavantage,plaid,wise,moderntreasury --no-provider-ports
```

Use the gateway paths below with test credentials. For programs that use vendor URLs,
run them through the repo's interceptor or in-process transport.

| Provider | Local prefix | Workflow |
|---|---|---|
| Questrade | `/questrade` | Read Canadian and US holdings, cash and activity |
| [Alpaca](alpaca.md) | `/alpaca` | Place paper orders and simulate fills |
| [Alpha Vantage](alphavantage.md) | `/alphavantage` | Retrieve quotes, exchange rates and daily history |
| [Plaid](plaid.md) | `/plaid` | Link an account, sync transactions and retrieve investments |
| [Wise](wise.md) | `/wise` | Quote a currency conversion and simulate a transfer |
| [Modern Treasury](moderntreasury.md) | `/moderntreasury` | Create an order, simulate settlement and reconcile bank entries |

The [cross-provider valuation test](../../tests/providers/questrade/test_cross_market.py) takes
each Plaid holding, finds its ticker, resolves the Questrade symbol ID and checks the valuation
against three pricing sources. Run it without a separate server using
`uv run pytest tests/providers/questrade/test_cross_market.py -q`.
The providers keep separate accounts and transactions. A fill in Alpaca does not move cash
in Wise or update a Plaid holding.

## Authentication

Exchange test refresh token `local-questrade-refresh` for the first employee's account.
Send a URL-encoded POST with `grant_type=refresh_token` and `refresh_token` to
`/oauth2/token`. The [token response](https://www.questrade.com/api/documentation/security)
includes a Bearer access token lasting 1,800 seconds, a replacement refresh token and
`api_server`. Append `v1/accounts` to that server URL. Each refresh token is single-use
and valid for seven days. Reset restores the original test token.

For other clients, POST `{"user":"p018","scopes":["read_acc","read_md"]}` to
`/_emulator/tokens`. Explicit scopes restrict access. App-only grants cannot access
portfolios. A different user's account number returns error 1018.

## Seed

Every active employee has a Margin and a TFSA account. Eleanor Whitfield (`p001`) has
accounts `71000001` and `71000002`. Each includes cash in CAD and USD, two equity
positions and a deposit two days before the anchor. HAG (`800000`) and HAG.TO (`800001`) represent Halcyon. HAG001 to HAG024 represent the
client firms. Prices are fictional. The USD/CAD conversion factor is 1.35. Seed prices match
[Alpha Vantage](alphavantage.md) with Questrade's .TO suffix in place of .TRT. Each USD
stock (`hasOptions: true`) also seeds deterministic American-style monthly OPRA option chains
(three 3rd-Friday expiries after the world anchor, five $5-increment strikes around spot,
multiplier 100) with synthetic Black-Scholes quotes and Greeks derived from the shared world.
CAD `.TO` stocks do not carry options. Quote changes remain local to each provider.

## Endpoints

| Method | Path | Behaviour |
|---|---|---|
| POST, GET | `/oauth2/token` | Rotate a refresh token. Prefer form POST. |
| POST | `/oauth2/revoke` | Revoke the supplied token |
| GET | `/v1/time` | Server time with Toronto offset |
| GET | `/v1/accounts` | [Accounts](https://www.questrade.com/api/documentation/rest-operations/account-calls/accounts) and userId |
| GET | `/v1/accounts/{number}/positions` | Open lots, average entry price, market value, open and closed P&L |
| GET | `/v1/accounts/{number}/balances` | [Per-currency and combined balances](https://www.questrade.com/api/documentation/rest-operations/account-calls/accounts-id-balances), current and start of day |
| GET | `/v1/accounts/{number}/activities` | Required ISO startTime and endTime. Use [windows up to 31 days](https://www.questrade.com/api/documentation/rest-operations/account-calls/accounts-id-activities) |
| GET | `/v1/symbols/search` | Symbol or description word prefix (accepts `read_md` or `read_acc`, optional `offset`) |
| GET | `/v1/symbols`, `/v1/symbols/{id}` | Resolve one ID or a comma-separated `ids` or `names` batch (accepts `read_md` or `read_acc`) |
| GET | `/v1/symbols/{id}/options` | Option chain per expiry, root, and strike for a symbol. Requires `read_md` |
| GET | `/v1/markets` | Seeded listing venues (`NYSE`, `OPRA`, `TSX`) and market hours. Requires `read_md` |
| GET | `/v1/markets/quotes`, `/v1/markets/quotes/{id}` | One equity quote or a comma-separated `ids` batch. Requires `read_md` |
| POST | `/v1/markets/quotes/options` | Batch option quotes and Greeks for 1–100 distinct positive integer `ids`. Requires `read_md` |

The local MCP tools `get_option_chain` and `get_option_quotes` call these same
endpoints. Supply an underlying `symbol_id` to the first, then pass contract
IDs from the returned strikes as `ids` to the second.

## Actions and webhooks

POST `{"number":"71000001","amount":100.01,"currency":"CAD"}` to
`/_emulator/actions/deposit` to adjust cash and append an activity. POST
`{"symbolId":800001,"price":141.25}` to `/_emulator/actions/set_quote` to revalue
every position in that security (and reprice seeded option contracts when moving a USD
underlying). Actions use major currency units with up to two decimal places. Neither
action modifies start-of-day values. No webhook subscriptions or signatures.

## Known gaps

The module implements the refresh-token path only. No interactive consent, order entry,
executions, streaming quotes, strategy quotes, historical candles, or entitlement delays.
`POST /v1/markets/quotes/options` supports explicit `ids` (1–100 distinct positive ints)
and does not implement server-side `filters` expansion; option chains are seeded for USD
stocks only (CAD `.TO` equities return empty `options`). Option Greeks use a synthetic
Black-Scholes approximation. Symbol details and activity types are partial. Buying power
and maintenance excess equal available cash. Start-of-day balances are seed snapshots and
do not roll over automatically.

## Account and market data budgets

The [markets operation](https://www.questrade.com/api/documentation/rest-operations/market-calls/markets)
lists the synthetic TSX, NYSE, and OPRA venues with Toronto-local session times. Weekends
roll forward to Monday. Holidays, exchange-specific exceptions and paid data feeds remain
unmodeled. Use [the standard profile](../howto/rate-limits.md) for separate per-second
and per-hour account and market-data windows (market-data budgets cover `/v1/markets*`
and `/v1/symbols*`, including option chains and option quotes).
