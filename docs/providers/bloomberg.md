# Bloomberg Terminal (Synthetic Desktop & Market Data API)

Use provider `bloomberg` via the emulator transport, the gateway prefix `/bloomberg` on
port `44080`, host routing on `bloomberg.emulators.local`, or dedicated port `44172`.
This is a **synthetic Bloomberg Terminal–inspired** offline desktop shell and HTTP API
seeded deterministically from the shared *Halcyon Advisory Group* world. Do not supply
real Bloomberg credentials or expect live market feeds.

## Desktop UI (`GET /ui`)

Open the self-contained amber-on-black terminal shell in any modern browser with zero
external network requests:

- Dedicated port: `http://127.0.0.1:44172/ui`
- Gateway prefix: `http://127.0.0.1:44080/bloomberg/ui`
- Host routing: `https://bloomberg.emulators.local/ui`

All UI requests use relative `./...` URLs so the exact same HTML bundle works across
gateway prefix, vendor hostname, and dedicated port deployments. On load, the shell
authenticates as the first active synthetic employee (`p001`) using same-origin
`POST ./_emulator/tokens` with `{"user": "p001"}` and holds the returned Bearer token in
in-memory JavaScript state only (never written to `localStorage`, `sessionStorage`,
cookies, or DOM text). Every data read and mutation goes through authenticated
`./v1/*` endpoints.

### Keyboard Controls

| Key | Action |
|---|---|
| `Enter` / `<GO>` | Execute the command line |
| `ArrowUp` / `ArrowDown` | Navigate the authenticated user's command history |
| `/` | Focus the command bar from anywhere |
| `Escape` | Clear the command bar or return focus to it |
| `F1` | `HELP` — command & keyboard reference |
| `F2` | `DES` — Security Description for the active security |
| `F3` | `GP` — Price Graph (SVG close line, SMA-10, volume bars) |
| `F4` | `HP` — Historical Prices daily OHLCV table |
| `F5` | `MON` — Personal Monitor Watchlist |
| `F6` | `HISTORY` — User command log |
| `F8` | Insert `US Equity ` yellow-key suffix into the command bar |

## Authentication & Delegated ACLs

All `/v1/*` routes enforce fail-closed delegated employee access:

- **Control-plane token minting:** `POST /_emulator/tokens` with `{"user": "p001"}` (or
  an active employee email/username, with optional `scopes` such as `["terminal:read"]`
  or `["terminal:read", "terminal:write"]`).
- **Refresh token exchange:** `POST /oauth2/token` with `grant_type=refresh_token` and
  the seeded test token `local-bloomberg-refresh` (single-use rotation, 7-day TTL).
- **Fail-closed checks:**
  - Missing, invalid, revoked, or expired Bearer tokens return `401`.
  - App-only tokens (`app_only: true`), external client contacts (`c001-1`), and
    departed/inactive employees (`p046`, `p047`) return `403`.
  - Explicit `scopes` restrict read vs write operations (`terminal:read` vs
    `terminal:write`).
  - Watchlists (`MON`) and command histories are strictly isolated per employee;
    requesting another user via `/v1/users/{user_id}/watchlist` or
    `/v1/users/{user_id}/history` returns `403`.

## Deterministic Seed & Ticker/Price Derivation

Securities are derived deterministically from `ctx.world.org` and `ctx.world.clients`
using the same USD ticker and last-price formula as the synthetic brokerage providers
(implemented independently with no cross-provider imports):

- `HAG US Equity` (`Halcyon Advisory Group`) — initial/last price `100.00` USD (NYSE).
- `HAG001 US Equity` .. `HAG024 US Equity` (synthetic world clients) — initial/last
  price `100.00 + i * 2.50` USD (`HAG001` = `102.50`, `HAG002` = `105.00`, ...,
  `HAG024` = `160.00`).
- Historical daily OHLCV bars (`GP` / `HP`) are generated lazily and deterministically
  for trading weekdays ending at the world anchor date, with the latest close equal to
  `last_price`.
- Each active employee receives a seeded 5-security `MON` watchlist (`HAG` plus 4
  deterministic client tickers) and 3 initial command history entries.
- `POST /_emulator/reset` restores watchlists, command histories, refresh tokens, and
  any simulated price overrides to the exact seeded snapshot.

## Endpoints

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/ui` | Self-contained offline amber-on-black desktop terminal HTML shell |
| `POST` | `/oauth2/token` | Rotate refresh token (`grant_type=refresh_token`) |
| `GET` | `/v1/session` | Authenticated employee profile, terminal time, default security |
| `GET` | `/v1/securities` | List/filter synthetic US Equity securities (`?q=`, `?industry=`, `?limit=`) |
| `GET` | `/v1/securities/{ticker}` | `DES` — Security Description, live quote, identifiers, fundamentals |
| `GET` | `/v1/securities/{ticker}/chart` | `GP` — Historical OHLCV series + SMA-10 (`?range=1M\|3M\|6M\|1Y` or `?days=`) |
| `GET` | `/v1/securities/{ticker}/history` | `HP` — Daily historical price table newest-first (`?days=1..252`) |
| `GET` | `/v1/watchlist` | Active employee's `MON` watchlist with live quote data |
| `POST` | `/v1/watchlist` | Add a security to active employee's `MON` watchlist (`{"ticker": "HAG005"}`) |
| `DELETE` | `/v1/watchlist/{ticker}` | Remove a security from active employee's `MON` watchlist |
| `GET` | `/v1/users/{user_id}/watchlist` | Delegated self-only watchlist lookup (`403` for other users) |
| `GET` | `/v1/history` | Active employee's command history (`?limit=1..100`) |
| `DELETE` | `/v1/history` | Clear active employee's command history |
| `GET` | `/v1/users/{user_id}/history` | Delegated self-only history lookup (`403` for other users) |
| `GET` | `/v1/help` | Offline command and keyboard shortcut reference (`?topic=`) |
| `POST` | `/v1/commands` | Execute Bloomberg command syntax and append to user history |

### Supported Command Grammar (`POST /v1/commands`)

- `<TICKER> US Equity DES` (or `<TICKER> DES`, `<TICKER> US Equity`, `DES`)
- `<TICKER> US Equity GP [1M|3M|6M|1Y|<days>]` (or `GP [range]`)
- `<TICKER> US Equity HP [<days>]` (or `HP [<days>]`)
- `MON`, `MON ADD <TICKER> [US Equity]`, `MON DEL <TICKER> [US Equity]`
- `SECF [query]` / `LIST [query]`
- `HISTORY` / `HIST`
- `HELP [mnemonic]`

## Control-Plane Actions

- `POST /_emulator/actions/set_price` with `{"ticker": "HAG", "price": 108.50}` updates
  the synthetic `last_price` (positive decimal up to `1000000`, max 2 decimals) and
  recomputes live bid/ask, day change, and the latest `GP`/`HP` bar close immediately.

## MCP Server (`bloomberg-mcp`)

Registered as `custom-full` (`matchesOfficial: false`) in
`src/emulators/mcp/servers/bloomberg.py`, exposing 10 tools (`list_securities`,
`get_security_description`, `get_price_chart`, `get_historical_prices`,
`get_watchlist`, `add_to_watchlist`, `remove_from_watchlist`, `run_terminal_command`,
`get_command_history`, `get_help`), 2 resources (`bloomberg://securities`,
`bloomberg://watchlist`), and 1 prompt (`equity_research_brief`) over authenticated
HTTP.

## Native Python SDK

The [offline BLPAPI session](../howto/native-clients.md#bloomberg-python-sdk)
uses Bloomberg's installed Python and C++ libraries for services, requests, events
and messages. Reference data, historical data and subscription reads use the same
HTTP security and history routes as the desktop, including delegated access checks,
the request journal, injected faults and price actions.

## Known gaps

This provider implements a focused, synthetic desktop terminal subset (`DES`, `GP`, `HP`,
`MON`, `SECF`, `HISTORY`, `HELP`) for US Equities only. Deliberate gaps include:

- **Session transport** uses a synchronous Python adapter. There is no Bloomberg
  Desktop API listener on port 8194, B-PIPE, Server API, or independent C++/Java transport.
- **No real-time tick streaming:** Quotes and charts are deterministic request/response
  snapshots (mutated only via `set_price`); no WebSockets or intraday tick streams.
- **US Equities only:** Only `US Equity` (`NYSE`, `USD`) listings for Halcyon and its
  synthetic clients are modeled. Fixed income (`Govt`/`Corp`), FX (`Curncy`), commodities
  (`Comdty`), indices, options, and non-US exchanges (`.TO`/`CN Equity`) are omitted.
- **No trading, messaging, or news functions:** Execution/EMSX/AIM, portfolio analytics
  (`PORT`), financial statements (`FA`), earnings (`EE`), news (`TOP`/`CN`), and IB chat
  / `MSG` are outside the simulated subset.
- **No webhooks:** No webhook subscriptions or outbound deliveries are emitted.
- **Synthetic fundamentals:** Market cap, P/E, EPS, dividend yield, beta, FIGI, ISIN,
  and CUSIP values are deterministic fictional figures derived from the synthetic world.
