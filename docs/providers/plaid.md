# Plaid banking and investments

Provider `plaid` routes `sandbox.plaid.com` and `production.plaid.com` to a single local sandbox.
The prefix is `/plaid`, port `44142`. Use JSON POST requests with `PLAID-CLIENT-ID: plaid-test-client`
and `PLAID-SECRET: plaid-test-secret` headers or matching `client_id` and `secret` body fields.
Send `access_token` in the body for Item calls. For tests, `POST /_emulator/tokens` creates an isolated
Item with a temporary Bearer token and optional `scopes` drawn from `transactions` and `investments`.

## Seed and consent

Each new Item has its own ledger. The Transactions product projects Halcyon's operating bank
account, client payments and paid bills. Inflows have negative amounts. The Investments product
starts with USD 25,000 in brokerage cash and books three purchases of fictional equities derived
from the first three world clients. `HAG001` begins at 20 units with total cost basis USD 806.00,
including a USD 1.00 fee. Cash plus positions at the fixture close prices equals current account value.
Use `/accounts/get` for the Item's account IDs and `/investments/holdings/get` for security IDs.

For a sandbox session, send this JSON to `/sandbox/public_token/create` with the client headers.

```json
{"institution_id":"ins_109508","initial_products":["transactions","investments"]}
```

Exchange the returned `public_token` once through `/item/public_token/exchange`. The
`access_token` is scoped to that Item. Save `item_id` for simulations. A transaction-only
Item has no access to brokerage data.

For a consent scenario, call [Link](https://plaid.com/docs/api/link/) with
`client_name`, `language`, `country_codes`, `products` and `user.client_user_id` (for example,
`p001`). POST `/_emulator/actions/complete_link` with the returned `link_token` and
`consent` set to true or false. Approval supplies the public token. Rejection consumes the
Link session. After a login reset, create a Link token with the existing `access_token` and
complete it to restore access without exchanging another token.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| POST | `/link/token/create` | Four-hour new session or 30-minute update session. |
| POST | `/sandbox/public_token/create` | Sandbox shortcut with optional `options.webhook`. |
| POST | `/item/public_token/exchange` | Public tokens expire after 30 minutes. |
| POST | `/item/get`, `/item/remove` | Inspect product consent and login errors, or unlink the Item. |
| POST | `/sandbox/item/reset_login` | Simulate `ITEM_LOGIN_REQUIRED`. |
| POST | `/accounts/get`, `/accounts/balance/get` | Optional `options.account_ids`. |
| POST | `/transactions/sync` | Optional `cursor`, `count` (default 100, maximum 500), `options.account_id`. |
| POST | `/sandbox/transactions/create` | Add 1–10 posted transactions with `description`, `amount`, `date_transacted`, `date_posted`, optional `account_id`. |
| POST | `/investments/holdings/get` | Investment accounts, positions and securities. |
| POST | `/investments/transactions/get` | Inclusive `start_date` and `end_date`, optional `options.account_ids`, `options.count` (100, maximum 500), `options.offset` (0). |
| POST | `/webhook_verification_key/get` | Supply `key_id` from the webhook JWT header. |

Follow [Transactions Sync](https://plaid.com/docs/api/products/transactions/) with `next_cursor`
until `has_more` is false. Start with `cursor: "now"` to skip past changes. Cursors are
specific to an Item and its optional account filter. If data changes during pagination,
restart from the original cursor. [Investments](https://plaid.com/docs/api/products/investments/)
uses date and offset pagination separately.

## Actions and webhooks

* `POST /_emulator/actions/change_transaction` takes `item_id`, `transaction_id` and
  either a replacement `amount` or `remove: true`. The next sync reports the delta.
* `POST /_emulator/actions/investment_trade` accepts `item_id`, `security_id`, signed
  whole-unit `quantity`, optional `price` and `fees`. A positive quantity buys and a
  negative quantity sells. The simulation rejects overdrafts and short sales. It updates
  cash, average cost basis and positions, keeping market close prices fixed.

Set `webhook` on Link creation or `options.webhook` on sandbox creation for transaction
`SYNC_UPDATES_AVAILABLE`, Item `ERROR` and holdings and investment transaction
`DEFAULT_UPDATE` events. Verify the ES256 JWT in `Plaid-Verification`, including `iat`
and `request_body_sha256` over the original bytes, using the public JWK.
See [Plaid webhook verification](https://plaid.com/docs/api/webhooks/webhook-verification/).

## Tests

The [HTTP scenarios](../../tests/providers/plaid/test_plaid.py) exercise consent and recovery,
incremental sync, webhook verification and portfolio accounting. Run the optional official SDK test
using `uv run --frozen --with plaid-python==48.2.0 python -m pytest -q tests/sdk/test_plaid_sdk.py`.

## Known gaps

* Local consent actions replace browser Link. Institution-specific login, OAuth, additional products,
  hosted Link and custom Sandbox user overrides are outside this subset.
* One checking and one brokerage account per fully enabled Item. History comes from the local
  world, independent of `days_requested`. Pending transactions, merchant enrichment, FX, fractional
  shares, tax lots, live pricing and settlement delays are omitted.
* The simulator records synthetic fills only. No transfer, order routing or real institution
  connection occurs. Optional response fields, webhook types and validation are partial.

## Compatibility notes

Balances include nullable margin loan amounts. Sync returns the location and payment metadata fields even where the synthetic transaction has no value. Unavailable security attributes are null.

## Limit scenarios

See the [usage profile table](../howto/rate-limits.md) for the optional `USAGE_PLAN`
settings, supported operations and assumptions for this provider.
