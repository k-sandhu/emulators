# Modern Treasury

Provider `moderntreasury` emulates `app.moderntreasury.com` on the in-process transport,
local port 44146 or gateway prefix `/moderntreasury`. All operations are local test mode
with `live_mode=false`. Use HTTP Basic with organization ID `org-local` and API key
`mt_test_local`. Organization-wide tokens from `POST /_emulator/tokens` also work as Bearer
tokens. Delegated grants cannot use the organization API.

## Seed and endpoints

The Operating and Reserve internal accounts each open with 10,000,000 USD cents.
The default 24 world clients become counterparties with verified synthetic external
accounts. For example, filter by `external_id=c001` to retrieve Northwind Logistics.
No routing or bank account numbers are required.

| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/internal_accounts`, `/api/internal_accounts/{id}` | Internal accounts with current available and ledger balances |
| GET | `/api/counterparties`, `/api/counterparties/{id}` | Includes the linked external account under accounts |
| GET | `/api/external_accounts`, `/api/external_accounts/{id}` | Select a target by counterparty_id |
| POST | `/api/payment_orders` | Create an ACH, wire or book payment in pending status |
| GET | `/api/payment_orders`, `/api/payment_orders/{id}` | Find by external_id, status, direction, type, originating_account_id or receiving_account_id |
| PATCH | `/api/payment_orders/{id}` | Cancel a pending order with `{"status":"cancelled"}` |
| GET | `/api/transactions`, `/api/transactions/{id}` | Posted transactions. Filter by internal_account_id |

[List results](https://docs.moderntreasury.com/platform/reference/pagination) are arrays.
Pass `per_page` from 1 to 100 (default 25). Repeat the query using the `X-After-Cursor`
header as `after_cursor` until the header is absent.

## Sending a test payment

1. Read both internal account IDs. Submit a [book transfer](https://docs.moderntreasury.com/platform/reference/create-payment-order-examples)
   using `{"type":"book","direction":"credit","amount":1250,"originating_account_id":"<source>","receiving_account_id":"<target>"}`.
   Amounts are integer cents. An [Idempotency-Key](https://docs.moderntreasury.com/platform/reference/idempotent-requests)
   of at most 180 characters replays the original creation response for 24 hours.
2. POST `{"id":"<order id>","status":"processing"}` to `/_emulator/actions/advance_payment`.
   Repeat with `sent`, then `completed`. To simulate a bank failure, use `failed` before completion.
3. A completed book transfer creates a debit and a credit, updates balances and links both
   transaction IDs to the reconciled payment. An external payment creates only the internal entry.
   Insufficient funds cause failure without partial posting. Reset restores the opening balances.

## Webhooks

Set `EMULATORS_MODERNTREASURY_WEBHOOK_URL` to a test receiver. The [payment order events](https://docs.moderntreasury.com/platform/reference/payment-orders)
include `begin_processing`, `finish_processing`, `completed`, `failed` and `cancelled`.
Verify [X-Signature](https://docs.moderntreasury.com/platform/reference/webhooks) using a hex
HMAC-SHA256 of the exact body keyed by `EMULATORS_MODERNTREASURY_WEBHOOK_SECRET` or
`mt_webhook_local`. The [SDK test](../../tests/sdk/test_moderntreasury_sdk.py) uses the optional
`modern-treasury` package.

## Known gaps

The payment lifecycle and validation errors are simplified. Settlement is driven by actions,
regardless of effective date. No bank connectivity, account creation, approvals, failed order
redrafts, returns, foreign exchange, pending balance holds or independent ledger endpoints.
Only the configured organization can be exercised. Book payments support credits only.
