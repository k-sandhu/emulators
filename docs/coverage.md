# System & MCP Coverage

Complete catalog of every emulated enterprise API, protocol server, and native Model Context Protocol
(MCP `2025-03-26`) server included in this repository.

- **Emulated systems:** 68 providers (all seeded deterministically from one shared synthetic organization)
- **Native MCP servers:** 68 servers exposing **897 tools** over Streamable HTTP, SSE (`https://mcp.<provider>.emulators.local/mcp`), and stdio
- **Official MCP parity:** 23 `official-matched` / `official-local-mirror`, 45 `custom-full`
- **Pinned upstream Node MCP sidecars:** `notion`, `xero`, `twilio` (see [docs/providers/mcp.md](providers/mcp.md))

Run `uv run emulators list` or `uv run emulators mcp --list` to inspect the live catalog from the CLI,
or see [docs/howto/subsets-and-data-packs.md](howto/subsets-and-data-packs.md) to run only the providers
you need.

## Domain Profiles (`--profile` / `@profile`)

| Profile | Providers |
|---|---|
| `workspace` | `microsoft`, `google`, `box`, `dropbox` |
| `storage` | `filesystem`, `sftp`, `s3`, `box`, `dropbox` |
| `desktop` | `drake`, `cch`, `lis`, `bloomberg` |
| `portfolio` | `questrade`, `alpaca`, `alphavantage`, `bloomberg`, `yahoofinance`, `eodhd`, `nasdaq`, `macrodata`, `marketfiles`, `cryptomarkets`, `predictionmarkets` |
| `crm` | `salesforce`, `hubspot`, `zendesk` |
| `finance` | `stripe`, `quickbooks`, `xero`, `square`, `plaid`, `wise`, `moderntreasury`, `alpaca`, `alphavantage`, `questrade`, `root` |
| `messaging` | `slack`, `twilio`, `meta`, `zoom`, `webex` |
| `productivity` | `notion`, `atlassian`, `asana`, `trello`, `airtable` |
| `healthcare` | `epic`, `cerner`, `healthcare`, `lis`, `benchling` |
| `clinical` | `epic`, `cerner`, `healthcare`, `lis`, `benchling` |
| `warehouse` | `shipbob`, `cin7`, `shopify` |
| `inventory` | `shipbob`, `cin7`, `shopify` |
| `logistics` | `onfleet`, `samsara`, `project44`, `easypost` |
| `supply_chain` | `shipbob`, `cin7`, `shopify`, `onfleet`, `samsara`, `project44`, `easypost` |
| `devtools` | `github`, `gitlab`, `bitbucket`, `linear`, `pagerduty`, `atlassian`, `slack` |
| `support` | `zendesk`, `servicenow`, `intercom`, `pagerduty`, `slack`, `twilio` |
| `design` | `figma`, `notion`, `box`, `google` |
| `hr` | `bamboohr`, `greenhouse`, `gusto`, `checkr` |
| `recruiting` | `greenhouse`, `checkr`, `bamboohr` |
| `legal_edu_hr` | `clio`, `canvas`, `checkr`, `bamboohr`, `greenhouse`, `gusto`, `amadeus` |
| `operations` | `lis`, `benchling`, `shipbob`, `cin7`, `onfleet`, `samsara`, `project44`, `filesystem`, `sftp`, `s3` |

## Emulated Systems by Domain

### Workspace, Productivity & Collaboration

Identity, email, calendar, cloud drives, chat, meetings, wikis, design, and project tracking.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `microsoft` — Microsoft Graph & identity platform | 44101 | `graph.microsoft.com`, `outlook.office.com`, `login.microsoftonline.com` (+3) | `mcp.microsoft.emulators.local` | `official-matched` (12) | [microsoft.md](providers/microsoft.md) · [files/teams](providers/microsoft-graph-files-teams.md) |
| `google` — Google identity & Workspace APIs | 44102 | `accounts.google.com`, `oauth2.googleapis.com`, `openidconnect.googleapis.com` (+14) | `mcp.google.emulators.local` | `official-matched` (12) | [google.md](providers/google.md) · [gmail/cal/meet](providers/google-gmail-calendar-meet.md) |
| `slack` — Slack | 44107 | `slack.com`, `*.slack.com`, `hooks.slack.com` (+2) | `mcp.slack.emulators.local` | `official-matched` (12) | [slack.md](providers/slack.md) |
| `zoom` — Zoom | 44106 | `zoom.us`, `api.zoom.us`, `*.zoom.us` (+2) | `mcp.zoom.emulators.local` | `custom-full` (7) | [zoom.md](providers/zoom.md) |
| `webex` — Webex | 44114 | `webexapis.com`, `api.ciscospark.com`, `*.webex.com` | `mcp.webex.emulators.local` | `custom-full` (8) | [webex.md](providers/webex.md) |
| `box` — Box Content Cloud | 44103 | `api.box.com`, `upload.box.com`, `account.box.com` (+6) | `mcp.box.emulators.local` | `official-matched` (10) | [box.md](providers/box.md) |
| `dropbox` — Dropbox API v2 (incl. Dropbox Business) | 44104 | `api.dropboxapi.com`, `content.dropboxapi.com`, `notify.dropboxapi.com` (+4) | `mcp.dropbox.emulators.local` | `custom-full` (8) | [dropbox.md](providers/dropbox.md) |
| `notion` — Notion | 44115 | `api.notion.com`, `www.notion.so`, `file.notion.so` (+1) | `mcp.notion.emulators.local` | `official-local-mirror` (24) | [notion.md](providers/notion.md) |
| `atlassian` — Atlassian Cloud | 44116 | `auth.atlassian.com`, `api.atlassian.com`, `halcyonadvisory.atlassian.net` (+1) | `mcp.atlassian.emulators.local` | `official-matched` (10) | [atlassian.md](providers/atlassian.md) |
| `asana` — Asana | 44117 | `app.asana.com` | `mcp.asana.emulators.local` | `official-matched` (14) | [asana.md](providers/asana.md) |
| `trello` — Trello | 44118 | `api.trello.com`, `trello.com`, `www.trello.com` | `mcp.trello.emulators.local` | `custom-full` (8) | [trello.md](providers/trello.md) |
| `airtable` — Airtable | 44119 | `api.airtable.com`, `content.airtable.com`, `v5.airtableusercontent.com` (+1) | `mcp.airtable.emulators.local` | `custom-full` (7) | [airtable.md](providers/airtable.md) |
| `figma` — Figma REST API v1 | 44166 | `api.figma.com`, `www.figma.com` | `mcp.figma.emulators.local` | `official-matched` (10) | [figma.md](providers/figma.md) |

### Developer Tools, Incident Response & Customer Support

Git hosting, issue tracking, ITSM/KB, customer messaging, support desks, and on-call paging.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `github` — GitHub REST API | 44157 | `api.github.com`, `github.com`, `uploads.github.com` | `mcp.github.emulators.local` | `official-matched` (18) | [github.md](providers/github.md) |
| `gitlab` — GitLab REST API v4 | 44162 | `gitlab.com`, `api.gitlab.com` | `mcp.gitlab.emulators.local` | `custom-full` (12) | [gitlab.md](providers/gitlab.md) |
| `bitbucket` — Bitbucket Cloud REST API 2.0 | 44163 | `bitbucket.org`, `api.bitbucket.org` | `mcp.bitbucket.emulators.local` | `custom-full` (10) | [bitbucket.md](providers/bitbucket.md) |
| `linear` — Linear | 44121 | `api.linear.app`, `linear.app` | `mcp.linear.emulators.local` | `official-matched` (9) | [linear.md](providers/linear.md) |
| `pagerduty` — PagerDuty Incident Management | 44161 | `api.pagerduty.com`, `events.pagerduty.com` | `mcp.pagerduty.emulators.local` | `official-matched` (13) | [pagerduty.md](providers/pagerduty.md) |
| `servicenow` — ServiceNow ITSM & Knowledge Base | 44164 | `halcyonadvisory.service-now.com`, `*.service-now.com` | `mcp.servicenow.emulators.local` | `custom-full` (10) | [servicenow.md](providers/servicenow.md) |
| `zendesk` — Zendesk Support | 44120 | `halcyon.zendesk.com`, `*.zendesk.com`, `zendesk.com` | `mcp.zendesk.emulators.local` | `custom-full` (12) | [zendesk.md](providers/zendesk.md) |
| `intercom` — Intercom Customer Messaging & Help Center | 44165 | `api.intercom.io`, `app.intercom.com` | `mcp.intercom.emulators.local` | `custom-full` (10) | [intercom.md](providers/intercom.md) |

### CRM, Communications & Commerce

Sales CRM, omnichannel SMS/voice/WhatsApp/Messenger, and e-commerce storefront/order management.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `salesforce` — Salesforce | 44105 | `login.salesforce.com`, `test.salesforce.com`, `halcyonadvisory.my.salesforce.com` (+3) | `mcp.salesforce.emulators.local` | `official-matched` (8) | [salesforce.md](providers/salesforce.md) |
| `hubspot` — HubSpot CRM | 44113 | `api.hubapi.com`, `app.hubspot.com`, `api.hubspot.com` | `mcp.hubspot.emulators.local` | `official-matched` (10) | [hubspot.md](providers/hubspot.md) |
| `twilio` — Twilio | 44108 | `api.twilio.com`, `messaging.twilio.com`, `verify.twilio.com` (+4) | `mcp.twilio.emulators.local` | `official-local-mirror` (197) | [twilio.md](providers/twilio.md) |
| `meta` — Meta (WhatsApp + Messenger) | 44109 | `graph.facebook.com`, `www.facebook.com`, `facebook.com` (+4) | `mcp.meta.emulators.local` | `custom-full` (6) | [meta.md](providers/meta.md) |
| `shopify` — Shopify Admin API | 44159 | `halcyonadvisory.myshopify.com`, `*.myshopify.com` | `mcp.shopify.emulators.local` | `official-matched` (13) | [shopify.md](providers/shopify.md) |

### Payments, Accounting & Financial Services

Card processing, accounting ledgers, open banking, brokerage/trading, FX transfers, and payment ops.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `stripe` — Stripe | 44110 | `api.stripe.com`, `files.stripe.com`, `uploads.stripe.com` (+5) | `mcp.stripe.emulators.local` | `official-matched` (15) | [stripe.md](providers/stripe.md) |
| `quickbooks` — QuickBooks Online | 44111 | `quickbooks.api.intuit.com`, `sandbox-quickbooks.api.intuit.com`, `appcenter.intuit.com` (+6) | `mcp.quickbooks.emulators.local` | `custom-full` (10) | [quickbooks.md](providers/quickbooks.md) |
| `xero` — Xero | 44112 | `api.xero.com`, `identity.xero.com`, `login.xero.com` (+1) | `mcp.xero.emulators.local` | `official-local-mirror` (51) | [xero.md](providers/xero.md) |
| `square` — Square | 44140 | `connect.squareup.com`, `connect.squareupsandbox.com` | `mcp.square.emulators.local` | `official-matched` (9) | [square.md](providers/square.md) |
| `plaid` — Plaid | 44142 | `sandbox.plaid.com`, `production.plaid.com` | `mcp.plaid.emulators.local` | `official-matched` (10) | [plaid.md](providers/plaid.md) |
| `wise` — Wise Platform | 44143 | `api.wise.com`, `api.wise-sandbox.com`, `api.transferwise.com` (+1) | `mcp.wise.emulators.local` | `custom-full` (9) | [wise.md](providers/wise.md) |
| `moderntreasury` — Modern Treasury | 44146 | `app.moderntreasury.com` | `mcp.moderntreasury.emulators.local` | `custom-full` (9) | [moderntreasury.md](providers/moderntreasury.md) |
| `alpaca` — Alpaca Paper Trading and Market Data | 44141 | `paper-api.alpaca.markets`, `data.alpaca.markets`, `app.alpaca.markets` (+1) | `mcp.alpaca.emulators.local` | `official-matched` (11) | [alpaca.md](providers/alpaca.md) |
| `questrade` — Questrade | 44145 | `login.questrade.com`, `practicelogin.questrade.com`, `api01.iq.questrade.com` (+3) | `mcp.questrade.emulators.local` | `custom-full` (10) | [questrade.md](providers/questrade.md) |
| `alphavantage` — Alpha Vantage | 44144 | `www.alphavantage.co`, `alphavantage.co` | `mcp.alphavantage.emulators.local` | `official-matched` (11) | [alphavantage.md](providers/alphavantage.md) |

### Desktop workflows and portfolio data

Use the [desktop launcher and RDP guide](howto/desktop.md) for the tax workstations,
market terminal and 5250/3270 screens backed by the existing LIS. See the
[portfolio collector map](howto/portfolio.md) for the HTTP request sequence.

| Provider | Port | Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `drake` — Drake Tax (Individual 1040) | 44170 | `drake.emulators.local` | `mcp.drake.emulators.local` | `custom-full` (11) | [drake.md](providers/drake.md) |
| `cch` — CCH Axcess Tax | 44171 | `cch.emulators.local` | `mcp.cch.emulators.local` | `custom-full` (12) | [cch.md](providers/cch.md) |
| `bloomberg` — Bloomberg Terminal | 44172 | `bloomberg.emulators.local` | `mcp.bloomberg.emulators.local` | `custom-full` (10) | [bloomberg.md](providers/bloomberg.md) |
| `yahoofinance` — Yahoo Finance | 44173 | `query1.finance.yahoo.com`, `query2.finance.yahoo.com` | `mcp.yahoofinance.emulators.local` | `custom-full` (5) | [yahoofinance.md](providers/yahoofinance.md) |
| `nasdaq` — Nasdaq | 44174 | `api.nasdaq.com`, `www.nasdaqtrader.com` | `mcp.nasdaq.emulators.local` | `custom-full` (7) | [nasdaq.md](providers/nasdaq.md) |
| `macrodata` — Macro Data (Bank of Canada & FRED) | 44175 | `www.bankofcanada.ca`, `fred.stlouisfed.org` | `mcp.macrodata.emulators.local` | `custom-full` (5) | [macrodata.md](providers/macrodata.md) |
| `marketfiles` — Market Reference Files | 44176 | `www.cboe.com`, `cdn.finra.org`, `www.ishares.com`, `apewisdom.io` | `mcp.marketfiles.emulators.local` | `custom-full` (5) | [marketfiles.md](providers/marketfiles.md) |
| `cryptomarkets` — Crypto Markets (Binance Spot & Deribit Options) | 44177 | `api.binance.com`, `data-api.binance.vision`, `www.deribit.com` | `mcp.cryptomarkets.emulators.local` | `custom-full` (7) | [cryptomarkets.md](providers/cryptomarkets.md) |
| `predictionmarkets` — Prediction Markets | 44178 | `gamma-api.polymarket.com`, `external-api.kalshi.com` | `mcp.predictionmarkets.emulators.local` | `custom-full` (5) | [predictionmarkets.md](providers/predictionmarkets.md) |
| `eodhd` — EODHD | 44179 | `eodhd.com` | `mcp.eodhd.emulators.local` | `custom-full` (6) | [eodhd.md](providers/eodhd.md) |

### Healthcare, Clinical LIS & Life Sciences

EHR/FHIR R4, clinical lab ordering/HL7 MLLP/Westgard QC, and R&D LIMS registries & ELN.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `epic` — Epic on FHIR | 44131 | `fhir.epic.com` | `mcp.epic.emulators.local` | `custom-full` (8) | [epic.md](providers/epic.md) |
| `cerner` — Oracle Health Millennium (Cerner) FHIR R4 | 44132 | `fhir-ehr.cerner.com`, `authorization.cerner.com`, `fhir-ehr-code.cerner.com` | `mcp.cerner.emulators.local` | `custom-full` (7) | [cerner.md](providers/cerner.md) |
| `healthcare` — Google Cloud Healthcare API | 44137 | `healthcare.googleapis.com` | `mcp.healthcare.emulators.local` | `custom-full` (5) | [healthcare.md](providers/healthcare.md) |
| `lis` — Clinical LIS (Laboratory Information System) | 44147 | `api.lis.halcyonadvisory.example`, `lis.halcyonadvisory.example`, `fhir.lis.halcyonadvisory.example` | `mcp.lis.emulators.local` | `custom-full` (12) | [lis.md](providers/lis.md) |
| `benchling` — Benchling LIMS | 44152 | `api.benchling.com`, `halcyonadvisory.benchling.com`, `*.benchling.com` | `mcp.benchling.emulators.local` | `custom-full` (11) | [benchling.md](providers/benchling.md) |

### Warehouse, Inventory, Fleet & Logistics

3PL WMS, ERP inventory, last-mile dispatch, fleet telematics, freight visibility, shipping, and travel.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `shipbob` — ShipBob WMS & Inventory | 44148 | `api.shipbob.com`, `sandbox-api.shipbob.com`, `auth.shipbob.com` | `mcp.shipbob.emulators.local` | `custom-full` (10) | [shipbob.md](providers/shipbob.md) |
| `cin7` — Cin7 Core (DEAR Inventory) | 44153 | `inventory.dearsystems.com`, `api.cin7.com` | `mcp.cin7.emulators.local` | `custom-full` (8) | [cin7.md](providers/cin7.md) |
| `onfleet` — Onfleet Dispatch & Routing | 44149 | `onfleet.com`, `api.onfleet.com` | `mcp.onfleet.emulators.local` | `custom-full` (10) | [onfleet.md](providers/onfleet.md) |
| `samsara` — Samsara Fleet & Dispatch | 44154 | `api.samsara.com`, `api.eu.samsara.com` | `mcp.samsara.emulators.local` | `custom-full` (8) | [samsara.md](providers/samsara.md) |
| `project44` — Project44 Multimodal TMS & Visibility | 44155 | `na12.api.project44.com`, `eu12.api.project44.com`, `api.project44.com` | `mcp.project44.emulators.local` | `custom-full` (7) | [project44.md](providers/project44.md) |
| `easypost` — EasyPost | 44138 | `api.easypost.com` | `mcp.easypost.emulators.local` | `custom-full` (5) | [easypost.md](providers/easypost.md) |
| `amadeus` — Amadeus Self-Service | 44139 | `test.api.amadeus.com`, `api.amadeus.com` | `mcp.amadeus.emulators.local` | `custom-full` (7) | [amadeus.md](providers/amadeus.md) |

### Storage, POSIX Filesystems & File Transfer

Virtual POSIX filesystem with WebDAV + mount table, real SSH-2.0/SFTP v3 TCP server, and AWS S3 SigV4.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `filesystem` — Virtual POSIX Filesystem & WebDAV | 44150 | `fs.halcyonadvisory.example`, `webdav.halcyonadvisory.example` | `mcp.filesystem.emulators.local` | `official-matched` (16) | [filesystem.md](providers/filesystem.md) |
| `sftp` — SFTP Server & SFTPGo API | 44151 | `sftp.halcyonadvisory.example`, `api.sftp.halcyonadvisory.example` | `mcp.sftp.emulators.local` | `custom-full` (10) | [sftp.md](providers/sftp.md) |
| `s3` — Amazon S3 / MinIO Object Storage | 44156 | `s3.amazonaws.com`, `*.s3.amazonaws.com`, `s3.us-east-1.amazonaws.com` (+2) | `mcp.s3.emulators.local` | `official-matched` (11) | [s3.md](providers/s3.md) |

### HR, Recruiting & Payroll

Core HRIS directories, org charts, PTO/time-off, ATS recruiting pipelines, job boards, payroll runs, benefits, and background screening.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `bamboohr` — BambooHR | 44167 | `api.bamboohr.com`, `halcyonadvisory.bamboohr.com`, `*.bamboohr.com` | `mcp.bamboohr.emulators.local` | `custom-full` (12) | [bamboohr.md](providers/bamboohr.md) |
| `greenhouse` — Greenhouse Recruiting (Harvest API v1) | 44168 | `harvest.greenhouse.io`, `boards-api.greenhouse.io`, `app.greenhouse.io` | `mcp.greenhouse.emulators.local` | `custom-full` (15) | [greenhouse.md](providers/greenhouse.md) |
| `gusto` — Gusto Payroll & HR API v1 | 44169 | `api.gusto.com`, `api.gusto-demo.com` | `mcp.gusto.emulators.local` | `custom-full` (13) | [gusto.md](providers/gusto.md) |
| `checkr` — Checkr | 44134 | `api.checkr.com`, `api.checkr-staging.com` | `mcp.checkr.emulators.local` | `custom-full` (8) | [checkr.md](providers/checkr.md) |

### Legal, Insurance & Education

Legal practice management, insurance policy/claims, and LMS courses.

| Provider | Port | Vendor Hosts | Remote MCP Host | MCP Parity (Tools) | Reference |
|---|---:|---|---|---|---|
| `clio` — Clio Manage | 44136 | `app.clio.com`, `ca.app.clio.com`, `eu.app.clio.com` (+1) | `mcp.clio.emulators.local` | `custom-full` (8) | [clio.md](providers/clio.md) |
| `root` — Root Platform | 44133 | `sandbox.uk.rootplatform.com`, `api.uk.rootplatform.com`, `sandbox.rootplatform.com` (+1) | `mcp.root.emulators.local` | `custom-full` (10) | [root.md](providers/root.md) |
| `canvas` — Canvas LMS | 44135 | `*.instructure.com` | `mcp.canvas.emulators.local` | `custom-full` (8) | [canvas.md](providers/canvas.md) |

## Related Guides

- [Native MCP server parity matrix](providers/mcp-servers.md)
- [Pinned upstream Node MCP sidecars](providers/mcp.md)
- [Modular subsets & optional data packs](howto/subsets-and-data-packs.md)
- [Architecture & shared synthetic world](architecture.md)
- [Docker Compose real-hostname setup](howto/docker-compose.md)
