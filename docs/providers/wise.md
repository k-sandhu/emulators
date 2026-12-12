# Wise Platform

Provider `wise` runs local cross-currency transfer scenarios. Route `api.wise-sandbox.com`,
`api.wise.com`, `api.sandbox.transferwise.tech` or `api.transferwise.com` through the emulator
transport. The local gateway uses `/wise` and the dedicated port is `44143`.
These hosts share a store. No external money moves.

## Authentication and data

For the [personal token flow](https://docs.wise.com/guides/developer/auth-and-security/personal-api-token),
POST `{"user":"p001"}` to `/_emulator/tokens` and pass the returned Bearer token. Each active
employee has a private personal profile. Profile `30000001` belongs to Eleanor Whitfield.
It starts with 10,000.00 in each of USD, CAD, GBP and EUR. The four recipients are world client
contacts with synthetic IDs. The CAD recipient for this profile is `40000002`.

Use HTTP Basic `wise-local` / `wise-test` and form field `grant_type=client_credentials` for
an [application token](https://docs.wise.com/guides/developer/auth-and-security/client-credentials-token).
This token only works on illustrative quotes. Profile access requires a delegated token.

## Endpoints

Within the table, prepend `/2026Q4` to each path in the second column. The last column lists
the equivalent classic path.

| Method | Quarterly path | Classic path |
| --- | --- | --- |
| POST | `/oauth/token` | `/oauth/token` |
| GET | `/profiles`, `/profiles/{pid}` | `/v2/profiles`, `/v2/profiles/{pid}` |
| GET | `/profiles/{pid}/balances?types=STANDARD` | `/v4/profiles/{pid}/balances?types=STANDARD` |
| GET | `/profiles/{pid}/balances/{id}` | `/v4/profiles/{pid}/balances/{id}` |
| GET | `/accounts`, `/accounts/{id}` | `/v2/accounts`, `/v2/accounts/{id}` or v1 |
| POST | `/quotes` | `/v3/quotes` |
| POST | `/profiles/{pid}/quotes` | `/v3/profiles/{pid}/quotes` |
| GET, PATCH | `/profiles/{pid}/quotes/{uuid}` | `/v3/profiles/{pid}/quotes/{uuid}` |
| POST | `/transfers` | `/v1/transfers` |
| GET | `/transfers/{tid}` | `/v1/transfers/{tid}` |
| PUT | `/transfers/{tid}/cancel` | `/v1/transfers/{tid}/cancel` |
| POST | `/profiles/{pid}/transfers/{tid}/payments` | `/v3/profiles/{pid}/transfers/{tid}/payments` |

[Recipient lists](https://docs.wise.com/api-reference/recipient/recipientlist) accept `profileId`
or `profile`, `currency`, `size` (maximum 20) and `seekPosition`. Pass `seekPositionForNext`
from the response to page. The v1 list returns a plain array.

## Example transfer

1. POST `{"sourceCurrency":"USD","targetCurrency":"CAD","sourceAmount":101.10,"targetAccount":40000002}`
   to `/2026Q4/profiles/30000001/quotes`. The synthetic fee is 1.00 source unit and USD/CAD is 1.35.
   After rounding half up, the recipient gets CAD 135.14. Supply either `sourceAmount` or
   `targetAmount`. A [quote](https://docs.wise.com/api-reference/quote/quotecreate) lasts 30 minutes.
2. POST `{"targetAccount":40000002,"quoteUuid":"<quote id>","customerTransactionId":"64ed4512-8967-4620-b1d8-9ab03c1ed2e8"}`
   to `/2026Q4/transfers`. Reuse that transaction UUID for retries of the same
   [transfer](https://docs.wise.com/guides/product/send-money/transfers/standard-api-transfers).
3. POST `{"type":"BALANCE"}` to `/2026Q4/profiles/30000001/transfers/{tid}/payments`.
   A successful [payment](https://docs.wise.com/api-reference/transfer/transferfund) returns 201,
   debits USD 101.10 once and moves the transfer to `processing`.
4. On the sandbox host, GET `/v1/simulation/transfers/{tid}/{state}` successively for
   `funds_converted` and `outgoing_payment_sent`. To exercise a failure, follow with `bounced_back`
   and `funds_refunded`. The latter restores the original debit. Simulating `processing` directly
   on an awaiting transfer represents external funding and leaves local balances unchanged.

## Known gaps

Only preseeded recipients and personal profiles are supported. No recipient creation, real routing
details, international regulatory checks, mTLS, browser OAuth, SCA, JWT validation, webhooks or
custom control-plane actions. The [sandbox simulation API](https://docs.wise.com/api-reference/simulation)
drives status changes. Fees, rates, delivery times and refund timing are fixtures. Classic and quarterly
endpoints share a simplified response model. The repository has no Wise SDK dependency.
