# Native MCP Servers (All 68 Providers)

Every emulated provider exposes a **Model Context Protocol (`2025-03-26`)** server over:

- **Streamable HTTP** (`POST /<provider>/_emulator/mcp` or `https://mcp.<provider>.emulators.local/mcp`)
- **Server-Sent Events (SSE)** (`GET /<provider>/_emulator/mcp` or `https://mcp.<provider>.emulators.local/sse` with `Accept: text/event-stream`, plus SSE-framed `POST` responses)
- **stdio** (`uv run emulators mcp <provider>`)

Native tools call the local provider APIs. An absent Authorization header selects the local test
identity. A supplied grant must be valid for the provider. Expired, revoked and unknown credentials
return HTTP 401. A conflicting X-Emulator-User header or foreign Origin returns 403.

Both stdio and HTTP accept JSON-RPC batches. A legacy SSE client keeps its GET connection open
and posts to the URL in the endpoint event. The server sends replies on that connection.
The strict in-process transport recognizes the same MCP hostnames as the live gateway.

The catalog labels identify the upstream reference for each adapter. They do not certify coverage
of all hosted tools or exact response formatting. See [what is tested](mcp.md) and
[quota behavior](../howto/rate-limits.md).

- **Total MCP servers:** 68 (covering 100% of discovered providers)
- **Total MCP tools:** 897
- **Official-matched / Official-local-mirror:** 23
- **Custom-full (excluded from official comparison):** 45

See also the [system coverage catalog](../coverage.md), the [pinned upstream Node MCP packages](mcp.md)
(`notion`, `xero`, `twilio`), and the [modular subsets & optional data packs guide](../howto/subsets-and-data-packs.md).

## Usage

```bash
uv run emulators mcp --list                               # table of all MCP servers and parity status
uv run emulators mcp github                               # stdio JSON-RPC 2.0 server (in-process hub)
uv run emulators mcp stripe --url http://127.0.0.1:44080  # stdio against an already-running gateway
```

Remote HTTPS Streamable HTTP / SSE access (using the gateway or Docker Compose network `emulators-vendors`):

```bash
curl -X POST https://mcp.github.emulators.local/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Authorization: Bearer <token-from-/_emulator/tokens>' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Each server reports `matchesOfficial`, `officialStatus`, and `officialReference` directly in
`initialize.serverInfo` and via resource `emulators://<provider>/mcp-compatibility`.

## Official Parity & Compatibility Matrix

| Provider | Server Name | Parity Status | Matches Official? | Tools | Official Reference | Notes |
|---|---|---|---|---:|---|---|
| `airtable` | airtable-mcp | `custom-full` | No | 7 | None (no official vendor MCP) | Custom full-featured MCP server for the Airtable Web API v0. |
| `alpaca` | alpaca-mcp | `official-matched` | Yes | 11 | https://github.com/alpacahq/alpaca-mcp-server | Matches official alpaca-mcp-server tool names and parameters for paper trading (paper-api.alpaca.markets) and market data (data.alpaca.markets). Market clock endpoint is outside the emulated subset. |
| `alphavantage` | alphavantage-mcp | `official-matched` | Yes | 11 | https://mcp.alphavantage.co (Alpha Vantage MCP) | Matches Alpha Vantage MCP query tool names for all emulated query functions (GLOBAL_QUOTE, TIME_SERIES_DAILY, TIME_SERIES_DAILY_ADJUSTED, SYMBOL_SEARCH, CURRENCY_EXCHANGE_RATE) plus the local set_price simulation control action. TIME_SERIES_INTRADAY and OVERVIEW are outside the emulated subset. |
| `amadeus` | amadeus-travel-mcp | `custom-full` | No | 7 | None (no official vendor MCP) | Custom full-coverage MCP server over Amadeus Self-Service flight offers search & pricing, route availability management, plus Halcyon office location/hotel/order helpers. |
| `asana` | asana-mcp | `official-matched` | Yes | 14 | https://developers.asana.com/docs/mcp-server (Asana MCP) | Matches the official Asana MCP server tool surface over the emulated Asana REST API v1.0. |
| `atlassian` | atlassian-rovo-mcp | `official-matched` | Yes | 10 | Atlassian Rovo MCP Server (Jira + Confluence) | Matches the Atlassian Rovo MCP Server tool surface across Jira Software REST v3 and Confluence Cloud REST v2/v1. |
| `bamboohr` | bamboohr-mcp | `custom-full` | No | 12 | None (no official vendor MCP) | Custom full-coverage MCP server over the BambooHR REST v1 API (employee directory, profile CRUD, tabular job/comp tables, PTO requests/approvals, who's out, custom reports, metadata, and webhooks) with HR/Manager/Employee RBAC. |
| `benchling` | emulators-benchling | `custom-full` | No | 11 | None (no official vendor MCP) | Benchling does not publish an official public MCP server; this custom server exposes Benchling REST API v2 endpoints for projects, custom entities, DNA sequences, 96-well boxes, containers/transfers, assay results, and workflow tasks. |
| `bitbucket` | bitbucket-cloud-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom MCP server for the Bitbucket Cloud REST API 2.0 emulator covering workspaces, repositories, source browsing, branches, commits, pull requests, and issues. |
| `bloomberg` | bloomberg-mcp | `custom-full` | No | 10 | None | Security lookup, commands, charts and watchlists. |
| `box` | box-mcp | `official-matched` | Yes | 10 | https://developer.box.com/guides/box-mcp (Box MCP) | Matches Box MCP core identity, folder browsing, search, file info, folder creation, comments, and collaboration inspection tools over Box Content API v2.0. |
| `canvas` | canvas-lms-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-coverage MCP server for Canvas LMS REST v1 courses, rosters/enrollments, assignments, student text submissions, and instructor grading. |
| `cch` | cch-axcess-tax-mcp | `custom-full` | No | 12 | None | Entity returns, worksheets and reviewer workflow. |
| `cerner` | emulators-cerner | `custom-full` | No | 7 | None (no official vendor MCP) | Oracle Health Millennium (Cerner) does not publish an official public MCP server; this custom server exposes FHIR R4 chart search, $docref/$autogen-ccd-if CCD generation, and system-authorized DocumentReference creation tools. |
| `checkr` | checkr-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-coverage MCP server for Checkr v1 candidates, packages, consent + report ordering, report retrieval, and emulator completion actions. |
| `cin7` | cin7-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-coverage MCP server for Cin7 Core / DEAR External API v2 (locations, products, product availability, stock adjustments, stock transfers, purchases, sales). |
| `clio` | clio-manage-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-coverage MCP server over Clio Manage v4 REST endpoints (users, contacts, matters, activities/time entries, and matter billing summaries). |
| `cryptomarkets` | cryptomarkets-mcp | `custom-full` | No | 7 | None | Binance spot and Deribit inverse options. |
| `drake` | drake-mcp | `custom-full` | No | 11 | None | Individual returns, W-2 entry, diagnostics and review. |
| `dropbox` | dropbox-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-coverage MCP server driving Dropbox API v2 RPC and content upload/download endpoints with delegated user tokens. |
| `easypost` | easypost-mcp | `custom-full` | No | 5 | None (no official vendor MCP) | Custom full-coverage MCP server for EasyPost Parcel Tracking REST API v2 (list, create, retrieve, and delete trackers, plus webhook inspection). |
| `eodhd` | eodhd-mcp | `custom-full` | No | 6 | None | End-of-day history and bulk exchange snapshots. |
| `epic` | emulators-epic | `custom-full` | No | 8 | None (no official vendor MCP) | Epic Systems does not publish an official public MCP server; this custom server exposes SMART on FHIR R4 discovery and read-only clinical chart search tools. |
| `figma` | figma-mcp-server | `official-matched` | Yes | 10 | https://developers.figma.com/docs/figma-mcp-server/ (Figma Official MCP Server) | Matches Figma Official MCP Server design-inspection workflows over the local Figma REST API v1 emulator (user profile, team projects, project files, full and depth-bounded document trees, targeted node extraction, threaded comments, and versions). |
| `filesystem` | filesystem-mcp | `official-matched` | Yes | 16 | https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem (@modelcontextprotocol/server-filesystem) | Implements all 11 official @modelcontextprotocol/server-filesystem tools (read_file, read_multiple_files, write_file, edit_file, create_directory, list_directory, directory_tree, move_file, search_files, get_file_info, list_allowed_directories) with matching names, input schemas, and behavior, plus 4 virtual POSIX mount-management extensions (list_mounts, mount_volume, unmount_volume, disk_usage) backed by the /v1 REST API. |
| `github` | github-mcp-server | `official-matched` | Yes | 18 | https://github.com/github/github-mcp-server (GitHub Official MCP Server) | Matches official github/github-mcp-server tool names and schemas against the local GitHub REST API v3 (api.github.com). |
| `gitlab` | gitlab-mcp | `custom-full` | No | 12 | None (no official vendor MCP) | Custom full-featured GitLab MCP server aligned with community GitLab MCP conventions and backed directly by the emulated GitLab REST API v4 (/api/v4/*) with full visibility and role ACL enforcement. |
| `google` | google-workspace-mcp | `official-matched` | Yes | 12 | Google Workspace MCP (Drive, Gmail, Calendar, Docs, Directory) | Matches Google Workspace MCP tools across Drive v3, Gmail v1, Calendar v3, and Admin Directory v1 using delegated OAuth tokens. |
| `greenhouse` | greenhouse-mcp | `custom-full` | No | 15 | None (no official vendor MCP) | Custom full-coverage MCP server over Greenhouse Recruiting Harvest API v1 (jobs, stages, candidates, applications pipeline move/advance/reject/hire, interviews, scorecards, and offers) with role-based ACLs. |
| `gusto` | gusto-mcp | `custom-full` | No | 13 | None (no official vendor MCP) | Custom full-coverage MCP server over Gusto Payroll & HR API v1 (companies, employees, jobs, onboarding, pay schedules, payroll calculation/submission, contractors, and benefits) with payroll admin/employee RBAC. |
| `healthcare` | emulators-healthcare | `custom-full` | No | 5 | None (no official vendor MCP) | Google Cloud Healthcare HL7v2 API does not publish an official public MCP server; this custom server exposes HL7v2 message listing, retrieval, ingestion with AA/AR ACKs, creation, and deletion. |
| `hubspot` | hubspot-crm-mcp | `official-matched` | Yes | 10 | https://developers.hubspot.com/ai-tools/mcp (HubSpot CRM MCP) | Matches HubSpot CRM MCP object CRUD, search, v4 associations, pipelines, and owners tools against CRM v3 / v4 endpoints. |
| `intercom` | intercom-emulator | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server driving the emulated Intercom REST API v2.11. |
| `linear` | linear-mcp-server | `official-matched` | Yes | 9 | https://linear.app/docs/mcp (Linear Official MCP Server) | Matches official Linear MCP Server tool names and parameters, executing GraphQL queries and mutations against POST /graphql on api.linear.app. |
| `lis` | emulators-lis | `custom-full` | No | 12 | None (no official vendor MCP) | No official public vendor MCP server exists for this multi-vendor Clinical LIS API; this custom server exposes full compendium, order/specimen, result verification, critical alert, Westgard QC, and HL7v2 workflows. |
| `macrodata` | macrodata-mcp | `custom-full` | No | 5 | None | Bank of Canada Valet and FRED observations. |
| `marketfiles` | marketfiles-mcp | `custom-full` | No | 5 | None | Cboe, FINRA, iShares and ApeWisdom feeds. |
| `meta` | meta-mcp | `custom-full` | No | 6 | None (no official vendor MCP) | Custom full-featured MCP server for Meta Graph API v21.0 (WhatsApp Cloud API + Messenger). |
| `microsoft` | microsoft-graph-mcp | `official-matched` | Yes | 12 | Microsoft Agent 365 / Microsoft Graph MCP (Mail, Calendar, OneDrive, Teams, Directory) | Matches Microsoft Graph MCP tool surface across Entra Directory, Outlook Mail & Calendar, OneDrive, and Microsoft Teams using delegated Graph v1.0 endpoints. |
| `moderntreasury` | moderntreasury-mcp | `custom-full` | No | 9 | None (no official vendor MCP) | Custom full-coverage MCP server backed by Modern Treasury internal accounts, counterparties, external accounts, payment orders, transactions, and settlement actions. Counterparty creation, ledger accounts, and expected payments are outside the emulated subset. |
| `nasdaq` | nasdaq-mcp | `custom-full` | No | 7 | None | Equity and options tables, company data, earnings and listings. |
| `notion` | notion-mcp | `official-local-mirror` | Yes | 24 | https://github.com/makenotion/notion-mcp-server (@notionhq/notion-mcp-server@2.5.2) | Local Python mirror of @notionhq/notion-mcp-server@2.5.2 tool names and payloads using Notion-Version 2026-03-11 and the seeded internal integration token. |
| `onfleet` | onfleet-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server for Onfleet REST API v2 (auth test, hubs, teams, workers, geospatial lookup, tasks, auto-dispatch, 2-opt route optimization, route plans). |
| `pagerduty` | pagerduty-mcp-server | `official-matched` | Yes | 13 | https://github.com/PagerDuty/pagerduty-mcp-server (PagerDuty Official MCP Server) | Matches official PagerDuty/pagerduty-mcp-server tool names and schemas against the local PagerDuty REST API v2 (api.pagerduty.com) and Events API v2 (events.pagerduty.com). |
| `plaid` | plaid-mcp | `official-matched` | Yes | 10 | Plaid MCP (dashboard/sandbox link, accounts, balances, transactions, investments) | Matches Plaid MCP sandbox link, item, accounts, balances, transactions sync/creation, and investments holdings/transactions against local Plaid REST routes. Identity product is outside the emulated subset. |
| `predictionmarkets` | predictionmarkets-mcp | `custom-full` | No | 5 | None | Polymarket Gamma and Kalshi public markets. |
| `project44` | project44-mcp | `custom-full` | No | 7 | None (no official vendor MCP) | Custom full-coverage MCP server for Project44 Movement / Visibility REST API v4 (multimodal shipments, tracking, predicted ETAs, telemetry events, LTL rate quotes, dock appointments). |
| `questrade` | questrade-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server backed by Questrade v1 accounts, balances, positions, activities, symbols, market quotes, option chains and quotes, server time, and the deposit simulation action. Order entry/reading endpoints are outside the read-only Questrade brokerage subset. |
| `quickbooks` | quickbooks-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server backed by the QuickBooks Online Accounting API v3 (CompanyInfo, Query Language, Customer/Invoice CRUD, Accounts, Vendors, Bills, and Reports). |
| `root` | root-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server backed by Root Platform /v1/insurance policyholders, quotes, applications, evidence/underwriting review actions, and policy issuance. Claims endpoints are outside the emulated Root insurance subset. |
| `s3` | aws-s3-mcp | `official-matched` | Yes | 11 | AWS S3 MCP Server (awslabs/mcp S3 tools) | Matches AWS S3 MCP server tool semantics (list_buckets, create_bucket, list_objects, get_object, put_object, delete_object, copy_object, head_object, list_object_versions, presign_url) backed by real AWS4-HMAC-SHA256 SigV4 signing against the emulated S3 XML API. |
| `salesforce` | salesforce-crm-mcp | `official-matched` | Yes | 8 | Salesforce Hosted MCP / CRM MCP (SOQL, SOSL, SObjects) | Matches Salesforce CRM MCP core capabilities (SOQL, SOSL, sObject CRUD, describe, and describeGlobal) over REST API v62.0 with full role-hierarchy sharing enforcement. |
| `samsara` | samsara-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-coverage MCP server for Samsara Fleet, Telematics & Dispatch API (vehicles, GPS locations, telematics stats, drivers, HOS clocks, addresses/geofences, dispatch routes). |
| `servicenow` | servicenow-mcp-server | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server driving the emulated ServiceNow REST Table API (/api/now/table/{table}) and Stats API (/api/now/stats/{table}) with ACL enforcement. |
| `sftp` | sftp-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server for the SFTPGo v2 Admin and WebClient API (status, host keys, users, virtual folders, user file transfers, and audit events). |
| `shipbob` | shipbob-mcp | `custom-full` | No | 10 | None (no official vendor MCP) | Custom full-coverage MCP server for the ShipBob WMS & Inventory API v1.0/v2.0 (channels, fulfillment centers, products, inventory adjustments, WROs, orders, and shipping estimates). |
| `shopify` | shopify-admin-mcp | `official-matched` | Yes | 13 | Shopify Admin MCP Server (products, inventory, orders, fulfillments, customers) | Admin REST workflows plus shop and product GraphQL operations. The admin_graphql tool is a local adapter. Hosted tool schemas remain unverified. |
| `slack` | slack-mcp | `official-matched` | Yes | 12 | https://docs.slack.dev/ai/slack-mcp-server/ (Slack MCP) | Matches the official Slack MCP server tool surface (channels, messaging, threads, reactions, history, users, and search) over the emulated Slack Web API. |
| `square` | square-mcp | `official-matched` | Yes | 9 | https://developer.squareup.com/docs/mcp (square-mcp-server) | Matches official Square MCP patterns for all emulated Square API domains (Locations, Catalog, and Inventory). Payments, Customers, Orders, and Invoices are outside the Square retail inventory emulator subset. |
| `stripe` | stripe-mcp | `official-matched` | Yes | 15 | https://docs.stripe.com/mcp (@stripe/agent-toolkit) | Matches official @stripe/agent-toolkit tool names and parameters against the local Stripe test-mode REST API (/v1/*). |
| `trello` | trello-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-featured MCP server for the Trello REST API v1. |
| `twilio` | twilio-mcp | `official-local-mirror` | Yes | 197 | https://github.com/twilio-labs/mcp (@twilio-alpha/mcp@0.7.0) | Local Python mirror of @twilio-alpha/mcp@0.7.0 (TwilioApiV2010 operations) calling the emulated Twilio 2010-04-01 REST API with HTTP Basic auth and form encoding. |
| `webex` | webex-mcp | `custom-full` | No | 8 | None (no official vendor MCP) | Custom full-featured MCP server for the Webex REST API v1. |
| `wise` | wise-mcp | `custom-full` | No | 9 | None (no official vendor MCP) | Custom full-coverage MCP server backed by Wise Platform quarterly (/2026Q4) profiles, balances, recipients, FX quotes, and balance-funded transfers. |
| `xero` | xero-mcp-server | `official-local-mirror` | Yes | 51 | https://github.com/XeroAPI/xero-mcp-server (@xeroapi/xero-mcp-server@0.0.17) | Native Python mirror of @xeroapi/xero-mcp-server@0.0.17 hyphenated tool names and schemas backed directly by Xero Accounting API 2.0. The pinned upstream Node MCP server container is also packaged in docker/mcp/xero. |
| `yahoofinance` | yahoofinance-mcp | `custom-full` | No | 5 | None | Price history, corporate actions and financial statements. |
| `zendesk` | zendesk-support-mcp | `custom-full` | No | 12 | None (no official vendor MCP) | Custom full-featured MCP server for the Zendesk Support REST API v2 covering organizations, users, tickets, comments, end-user requests, and cursor incremental exports. |
| `zoom` | zoom-mcp | `custom-full` | No | 7 | None (no official vendor MCP) | Custom full-featured MCP server for the Zoom REST API v2. |

## Reading coverage flags

`verificationScope` in server metadata and initialization distinguishes
`pinned-tool-definitions`, `selected-operations` and `custom`. A server with a vendor
reference can expose additional local operations and omit vendor features. See
[the pinned package and workflow checks](mcp.md) for versions and known differences.
