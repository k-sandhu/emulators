# Testing quotas and plan restrictions

Every provider supports one-shot fault injection. To exercise retry logic, send
`POST /_emulator/faults` on the provider with a body such as
`{"path":"/user","status":429,"times":1}` before the matching request. Check
`Retry-After` and retry. This controls the next response independently of the
actor's actual budget or subscription. Use a specific resource path to avoid
affecting other requests.

## Test real consumption

Run `uv run pytest tests/core/test_provider_limits.py -q` for runnable examples.
The following settings select synthetic plans before seeding. Environment
variables use the same keys with a provider prefix, for example
`EMULATORS_SHOPIFY_PLAN=basic`.

```python
from datetime import timedelta

from emulators.core.hub import EmulatorHub

hub = EmulatorHub(
    providers=["shopify", "github", "xero", "shipbob"],
    settings={
        "shopify": {"PLAN": "basic"},
        "github": {"ENTERPRISE_CLIENTS": "enterprise-test"},
        "xero": {"STARTER_CLIENTS": "starter"},
    },
)
hub.clock.freeze(hub.world.anchor)
# Make requests using httpx.AsyncClient(transport=hub.async_transport()).
hub.clock.advance(timedelta(seconds=60))
```

Mint distinct grants with `POST /_emulator/tokens` on the vendor host. For
example, use `{"user":"p018","client_id":"starter"}` and pass the returned
access token on the next API request. Change only one dimension per test.
Rotate the token, change the user, or change the application. Freeze time
while filling a bucket and advance the hub clock to test recovery.
The Shopify test also alternates between REST and an authenticated native MCP
call. An app that spent its last request on a tool remains throttled on REST.

| Provider | Local budget and identity | Exhaustion |
| --- | --- | --- |
| [GitHub REST](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) | Core requests share a user counter across tokens. The hourly ceiling is 5,000, or 15,000 for eligible app IDs configured in `ENTERPRISE_CLIENTS`. Anonymous requests share 60 per IP. [Search](https://docs.github.com/en/rest/search/search) has separate minute counters of 30 authenticated, 10 anonymous and 10 for code search. | 403 and `X-RateLimit-*` |
| [Shopify Admin REST](https://shopify.dev/docs/api/admin-rest/usage/rate-limits) | Per app and store. `PLAN=basic` allows a burst of 40 and restores two calls per second. The seeded default `shopify_plus` allows 400 and restores 20 per second. | 429 with fractional `Retry-After` and `X-Shopify-Shop-Api-Call-Limit` |
| [ShipBob](https://developer.shipbob.com/2026-07/rate-limit) | 150 per rolling 60 seconds per app and user. The static personal access token uses its own bucket. | 429 and rate limit headers |
| [Xero](https://developer.xero.com/documentation/guides/oauth2/limits/) | 60 per minute per app and tenant, 10,000 per minute per app. Daily app and tenant limits are 1,000 for IDs in `STARTER_CLIENTS`, 5,000 otherwise. | 429 and remaining quota headers |

## What can be inferred from a plan

The configured client lists are comma-separated local IDs. They stand in for
app eligibility and billing records. No live subscription, GitHub organization
approval or installation lookup takes place. These tests cover selected primary
budgets. They do not establish parity for secondary abuse controls, every
endpoint-specific limit, concurrent requests, GraphQL cost or paid features.

Other providers have individual checks. [Salesforce](../providers/salesforce.md)
tracks DailyApiRequests and supports the `set_api_usage` action for testing
403 REQUEST_LIMIT_EXCEEDED. [Twilio](../providers/twilio.md) tracks Verify
attempts and [Dropbox](../providers/dropbox.md) checks team licenses.
[HubSpot](../providers/hubspot.md) reports usage from the request journal.
For [Slack](../providers/slack.md), [Notion](../providers/notion.md) and
[Airtable](../providers/airtable.md), use an opt-in usage profile or injected throttling.

A plan or license field on a returned record alone
does not establish that a feature is gated. Test an allowed and denied action
with otherwise identical permissions before relying on a specific entitlement.
Consult the [provider notes](../coverage.md) for scope and known gaps.

## Select a usage profile

Use `EMULATORS_<PROVIDER>_USAGE_PLAN` or set `USAGE_PLAN` when building a hub.
These additional profiles are opt-in so tests can choose a plan without a
billing connection. Existing provider-specific limits such as Shopify REST
and GitHub core remain active independently. Unset profiles keep existing behavior.

```python
from emulators.core.hub import EmulatorHub

hub = EmulatorHub(
    providers=["asana", "slack"],
    settings={
        "asana": {"USAGE_PLAN": "free", "USAGE_CLIENTS": '{"qa-pro":"paid"}'},
        "slack": {"USAGE_PLAN": "unlisted"},
    },
)
hub.clock.freeze(hub.world.anchor)
```

`USAGE_CLIENTS` and `USAGE_USERS` are JSON maps from a synthetic grant's
client ID or provider user ID to the selected plan. A user assignment takes
precedence over a client assignment. Seeded static keys without an associated
grant use the configured default plan. Assignments must match the provider's
resolved IDs. For example, Asana uses user GIDs. Request headers cannot choose
a paid plan. The control plane is trusted local test infrastructure.

## Published limits available as profiles

These are deliberately scoped test scenarios. The table links each profile to
its source. Rolling windows approximate published ceilings. Real services
can use variable load, temporary burst tolerance, daily reset time zones,
resource costs, concurrency or contractual overrides. These variations require
separate fixtures. The limits here apply only to the indicated operations.

| Provider | `USAGE_PLAN` choices | Behavior under test |
|---|---|---|
| [Airtable](https://support.airtable.com/docs/managing-api-call-limits-in-airtable) | `standard` | Five record requests per base per second, 50 per user and a 30-second cooldown. Monthly allowances and grace periods remain separate. |
| [Alpaca](https://docs.alpaca.markets/docs/about-market-data-api) | `basic`, `algo_trader_plus` | 200 or 10,000 historical stock bar requests per minute. Basic rejects explicit SIP access to recent data. |
| [Alpha Vantage](https://www.alphavantage.co/premium/) | `free`, `premium` | Free allows 25 per rolling day. [Adjusted daily and full history](https://www.alphavantage.co/documentation/) require premium. Configure a custom budget for a contracted premium ceiling. |
| [Asana](https://developers.asana.com/docs/rate-limits) | `free`, `paid` | 150 or 1,500 requests per token per minute. [Task search](https://developers.asana.com/reference/searchtasksforworkspace) requires premium access and has a separate 60 per minute limit. |
| [Benchling](https://docs.benchling.com/docs/rate-limiting) | `standard` | 60 calls per 30 seconds for the tenant. |
| [Bitbucket](https://support.atlassian.com/bitbucket-cloud/docs/api-request-limits/) | `standard` | 1,000 repository calls per authenticated user per hour. |
| [Box](https://developer.box.com/guides/api-calls/permissions-and-errors/rate-limits) | `standard` | 1,000 calls and 240 uploads per user per minute. Search also has six per second and 60 per minute. |
| [Cin7 Core](https://help.core.cin7.com/hc/en-us/articles/9034464091023-API-Status-Codes) | `standard` | 60 requests per minute. Exceeding the limit produces 503. |
| [Clio Manage](https://docs.developers.clio.com/api-docs/clio-manage/rate-limits/) | `peak` | 50 per minute per app and user. |
| [EasyPost](https://docs.easypost.com/guides/rate-limiting-guide) | `standard` | Five per second across selected collection GETs. |
| [Figma](https://developers.figma.com/docs/rest-api/rate-limits/) | `starter`, `view`, `professional`, `organization`, `enterprise` | First two model the lower seat ceilings of 20 per UTC calendar month, five and ten per minute for API tiers 1–3. Others use Dev/Full ceilings on selected file, project, webhook and identity routes. |
| [GitLab](https://docs.gitlab.com/user/gitlab_com/rate_limits/) | `free`, `paid` | Free allows 100 per minute and 5,000 per hour. Paid uses the existing 2,000 per minute ceiling. Future paid plan limits are excluded. |
| [Google Sheets](https://developers.google.com/workspace/sheets/api/limits) | `sheets` | Separate GET and write-method windows of 300 per project and 60 per user and project per minute. One OAuth client represents a project. |
| [HubSpot](https://developers.hubspot.com/docs/developer-tooling/platform/usage-guidelines) | `free`, `starter`, `professional`, `enterprise` | Selected private-app endpoints use 100 or 190 per ten seconds, with 250,000, 625,000 or 1,000,000 daily. Search has a separate window. |
| [Intercom](https://developers.intercom.com/docs/references/rest-api/errors/rate-limiting) | `private`, `public` | Ten-second windows with private apps sharing the workspace allowance. |
| [Linear](https://linear.app/developers/rate-limiting) | `api_key`, `oauth` | 2,500 or 5,000 per hour and GraphQL `RATELIMITED` errors. |
| [Microsoft Graph](https://learn.microsoft.com/en-us/graph/throttling-limits) | `outlook` | 10,000 per 10 minutes for selected `/me` mailbox operations by client and user. |
| [Modern Treasury](https://docs.moderntreasury.com/platform/reference/rate-limits) | `production`, `sandbox` | Non-list calls allow 100 or 25 per second. Selected list routes allow 20 or five. |
| [Notion](https://developers.notion.com/reference/request-limits) | `standard` | Three calls per second per app. Uses a deterministic window for the published average. |
| [Onfleet](https://docs.onfleet.com/reference/throttling) | `standard` | 20 per second across the organization. |
| [Plaid](https://plaid.com/docs/errors/rate-limit-exceeded/) | `production`, `sandbox` | Per-Item balance queries allow five or 25 per minute and 30 or 1,500 per hour. Client ceiling of 1,200 per minute. |
| [Questrade](https://www.questrade.com/api/documentation/rate-limiting) | `standard` | Separate account and market-data counters per second and hour. |
| [QuickBooks](https://static.developer.intuit.com/output_html/qbo/docs/learn/limits-and-throttles.html) | `standard` | Realm, app and batch windows. Ten requests per second per app and realm and 500 per minute per realm. |
| [Samsara](https://developers.samsara.com/docs/rate-limits) | `standard` | 150 per access token per second. |
| [Slack](https://docs.slack.dev/reference/methods/conversations.history/) | `unlisted`, `marketplace`, `internal` | History and [replies](https://docs.slack.dev/reference/methods/conversations.replies/) have independent method budgets. Unlisted apps get one per minute and 15 items per page. Other profiles use 50 per minute. |
| [Stripe](https://docs.stripe.com/rate-limits) | `sandbox`, `live` | 25 or 100 per second globally, 25 per resource family and 20 for search. Emits a limiter reason. |
| [Trello](https://developer.atlassian.com/cloud/trello/guides/rest-api/rate-limits/) | `standard` | 300 calls per app and 100 per token in ten seconds, plus the members window. |
| [Wise](https://docs.wise.com/guides/developer) | `platform` | 100 per second and 1,000 per minute per partner. |
| [Zendesk](https://developer.zendesk.com/api-reference/introduction/rate-limits/) | `team`, `growth`, `professional`, `enterprise`, `enterprise_plus` | Selected Support API account ceilings of 200, 400, 400, 700 and 2,500 per minute. |
| [Zoom](https://developers.zoom.us/docs/api/rate-limits/) | `free`, `pro`, `business` | Single-user GETs use light ceilings of four, 30 and 80 per second. Free also has 6,000 per rolling day. |

## Custom account or partner policies on all 55 HTTP providers

Set `USAGE_POLICY` to a JSON string instead of `USAGE_PLAN`. This example is
a synthetic fixture that blocks writes for one client and meters reads and
writes for the others. Replace its values with the applicable contract.

```json
{
  "default": "standard",
  "clients": {"readonly-demo": "limited"},
  "plans": {
    "limited": {"deny": [{"methods": ["POST", "PATCH"], "paths": ["/v1/*"], "status": 403}]},
    "standard": {"budgets": [
      {"limit": 10, "seconds": 60, "by": "client_user", "paths": ["/v1/*"]},
      {"limit": 500, "seconds": 3600, "by": "account", "paths": ["/v1/*"]}
    ]}
  }
}
```

Matching uses case-sensitive shell globs on the path without the gateway
provider prefix or query string. `*` can span slashes. A rule may restrict
uppercase methods, exclude paths, or partition by a one-based path `segment`.
Budget ownership uses `account`, `client`, `user`, `client_user` or `credential`.
With static credentials, provide a separate hub per account when no provider
grant identifies the application. A provider instance represents one local
account. Native MCP operations consume the budgets of their underlying HTTP
calls. Raw SFTP, WebDAV extensions outside HTTP routing and other protocol
listeners are outside this policy layer.

Rules apply at HTTP admission before provider dispatch. Rejected requests do
not mutate records. Admitted requests can still fail validation or permission
checks and consume capacity. Use the provider's own authorization checks for
access control. The administrative plane is excluded. Injected failures take
precedence. Provider reset clears windows. Run `uv run pytest tests/core/test_usage_contracts.py tests/core/test_usage_plans.py tests/core/test_provider_limits.py`
for the authenticated provider matrix and focused checks.
