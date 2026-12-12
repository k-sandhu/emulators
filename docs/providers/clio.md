# Clio Manage

This legal practice management emulator serves the [Clio Manage v4 API](https://docs.developers.clio.com/clio-manage/api-reference/)
on `app.clio.com`, `ca.app.clio.com`, `eu.app.clio.com` and `au.app.clio.com` via the emulator
transport. For local testing use the gateway prefix `/clio` or port `44136`.

## Seed and access

Active employees become users. World clients become company contacts, including Northwind Logistics
(contact 1). Each engagement becomes a legal matter numbered from 1001, linked to its client and
responsible attorney. World engagement teams and client owners can see their matters. The creator
and assigned attorney can see a newly created matter. User 1 (`p001`) and world administrators
see every matter. Time entries inherit matter visibility. Users and company contacts are firm-wide.

Mint a delegated token with `POST /_emulator/tokens` and `{"user":"p018"}` for Maya Chen
(`maya.chen@halcyonadvisory.example`, user 18). Send `Authorization: Bearer <access_token>`.
App-only, inactive and expired credentials return 401. Control-plane tokens work across regions.

For [Clio OAuth](https://docs.developers.clio.com/api-docs/clio-manage/authorization/), use test
credentials `clio-test` and `clio-test-secret`. Request `response_type=code` with `client_id`,
`redirect_uri`, optional `state` and emulator `login_hint` (default `p001`). POST form fields
`client_id`, `client_secret`, `grant_type=authorization_code`, `code` and `redirect_uri` to the
same region. Renew a 30-day access token with `grant_type=refresh_token`, `refresh_token` and
the client credentials. OAuth access and refresh tokens are region-bound.

## Endpoints

All `/api/v4` paths below also accept the `.json` suffix.

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/oauth/authorize` | Headless code redirect |
| POST | `/oauth/token` | Authorization code or refresh token |
| POST | `/oauth/deauthorize` | Revoke current token, form field `token` |
| GET | `/api/v4/users/who_am_i` | Authenticated user's ID, ETag and name |
| GET | `/api/v4/users`, `/api/v4/users/{id}` | Firm directory |
| GET | `/api/v4/contacts`, `/api/v4/contacts/{id}` | Company lookup, `query` and `type` |
| GET, POST | `/api/v4/matters` | List or create. Filter by `status`, `client_id`, `responsible_attorney_id`, `billable`, `query` |
| GET, PATCH, DELETE | `/api/v4/matters/{id}` | Read, update, or remove a matter and local time entries |
| GET, POST | `/api/v4/activities` | List or log time, `matter_id`, `user_id`, `type` |
| GET | `/api/v4/activities/{id}` | Read one entry |
| GET, POST | `/api/v4/webhooks` | List own subscriptions or register an HTTPS callback |
| GET, DELETE | `/api/v4/webhooks/{id}` | Read or remove own subscription |

Responses use a `data` envelope. Most default to `id,etag`.
Use [fields](https://docs.developers.clio.com/api-docs/clio-manage/fields/) such as
`fields=id,description,status,client{id,name}` on reads and writes. Unknown fields return 400.
Follow [meta.paging.next](https://docs.developers.clio.com/api-docs/clio-manage/paging/) with
`order=id(asc)` for cursors or supply `offset` for offset pagination. The default and maximum
limit is 200. Individual reads accept `If-None-Match` and `If-Modified-Since`. Use the quoted
[ETag](https://docs.developers.clio.com/api-docs/clio-manage/etags/) as `If-Match` on PATCH to
detect conflicts via 412.

## Example workflow

1. POST `{"data":{"client":{"id":1},"description":"Engagement review","status":"pending"}}`
   to `/api/v4/matters.json?fields=id,etag,status`.
2. PATCH the returned matter ID with `{"data":{"status":"open"}}`. Status input uses lower case.
   The response uses `Open`, `Pending` or `Closed`.
3. POST the following to `/api/v4/activities.json?fields=id,total,matter{description}`, replacing
   1001 with the new ID. The 90-minute entry totals 300 at an hourly rate of 200.

```json
{"data":{"type":"TimeEntry","matter":{"id":1001},"quantity":5400,"price":200,"date":"2026-10-12"}}
```

## Webhooks and actions

POST `{"data":{"model":"matter","fields":"id,status","events":["matter_closed"],"url":"https://listener.example/events"}}`
with a configured local test transport. Echo the incoming `X-Hook-Secret` header in a 200 response.
Subsequent callbacks carry `data`, `meta.event` and `meta.webhook_id`. Verify `X-Hook-Signature`
as a hexadecimal HMAC-SHA256 over the raw body with the shared secret. Matter creation, updates,
deletion and status transitions, plus time entry creation, trigger events visible to the subscriber.
Subscriptions default to three days with a 31-day maximum. Use `/_emulator/webhooks` to inspect
deliveries. No custom simulation actions are needed.

## Known gaps

Regions share one synthetic firm's data. App permissions, group ACLs, billing rules, rate tables,
contact writes, custom fields, tasks, document management and most filters or orderings are omitted.
Time entries require a visible matter, explicit date, quantity in seconds and price. Only immediate
webhook confirmation is supported. Subscription edits, delayed activation, field-change filtering,
production retries and 410 handling are omitted. No official Clio SDK is bundled.
