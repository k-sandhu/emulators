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
[Airtable](../providers/airtable.md), use injected throttling.

A plan or license field on a returned record alone
does not establish that a feature is gated. Test an allowed and denied action
with otherwise identical permissions before relying on a specific entitlement.
Consult the [provider notes](../coverage.md) for scope and known gaps.
