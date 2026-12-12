# EasyPost parcel tracking

Provider `easypost` handles `api.easypost.com` via the emulator transport, gateway prefix
`/easypost` or port 44138. Use HTTP Basic username `EZTK_local` and an empty password, or the
same key as a Bearer token with the Python SDK. Override with `EMULATORS_EASYPOST_API_KEY`.
Tokens from `POST /_emulator/tokens` also work. App tokens share the seeded test account.
Delegated employee tokens receive separate, initially empty accounts.

## Seed and endpoints

Each of the 24 world clients has an in-transit tracker with origin and destination scans.
Try tracking code `9400000000000000000001` or create a test-mode parcel with
`{"tracker":{"tracking_code":"EZ2000000002","carrier":"USPS"}}`.

| Method | Path | Behaviour |
|---|---|---|
| POST | `/v2/trackers` | [Test codes](https://docs.easypost.com/docs/trackers) EZ1000000001 through EZ7000000007. Reuses a tracker for the same account, carrier, code and `options.is_return` within three months. |
| GET | `/v2/trackers` | Newest first. Filter by carrier, tracking_code, start_datetime or end_datetime. Use before_id or after_id, page_size 1–100 (default 20) and has_more. |
| GET, DELETE | `/v2/trackers/{id}` | Retrieve scan history or stop tracking. |
| POST | `/v2/webhooks` | Send `{"webhook":{"url":"https://shipping.example/events","webhook_secret":"local"}}` with a configured test receiver. |
| GET | `/v2/webhooks` | List subscriptions for the account. |
| DELETE | `/v2/webhooks/{id}` | Remove a subscription. |

## Webhooks and actions

The first creation emits `tracker.created`. POST `{"id":"<tracker id>","status":"delivered"}`
to `/_emulator/actions/scan` to append a scan and deliver `tracker.updated` with the previous
status and a full tracker in `result`. For a configured secret the [webhook](https://docs.easypost.com/docs/webhooks)
header `X-Hmac-Signature` is `hmac-sha256-hex=` followed by the lowercase hex digest of
HMAC-SHA256 over the exact JSON bytes, keyed with the NFKD-normalized UTF-8 secret.

## Known gaps

Standalone test trackers only. No label purchases, live carrier requests, batch tracking,
proof-of-delivery images, hosted public pages, fees or custom webhook headers. Auto-detection
uses UPS for 1Z and otherwise USPS. Ordinary codes start unknown. Scan details, dates,
error codes and carrier validation are simplified. See [HTTP tests](../../tests/providers/easypost/test_tracking.py)
and the [optional SDK test](../../tests/sdk/test_easypost_sdk.py).
