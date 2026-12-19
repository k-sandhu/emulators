# Provider Reference

See [System & MCP Coverage](../coverage.md) for the full domain matrix, [Native MCP Servers](mcp-servers.md)
for all 68 built-in MCP 2025-03-26 servers, and the [official MCP inventory](mcp.md) for pinned upstream
Node MCP packages.

One page per emulator: hostnames, auth flows and test credentials, endpoint tables, seeded data
with concrete IDs, webhooks and their signature scheme, `/_emulator/actions/*` simulations, and
known gaps. Live credentials and seeded IDs for the current seed are always available at
`GET https://<vendor host>/_emulator/info` (or `uv run emulators info <provider>`).

| Domain | Provider (`name`, port) | Reference |
|---|---|---|
| Workspace, Productivity & Collaboration | Microsoft Graph & identity platform (`microsoft`, 44101) | [microsoft.md](microsoft.md) · [files/teams](microsoft-graph-files-teams.md) |
| Workspace, Productivity & Collaboration | Google identity & Workspace APIs (`google`, 44102) | [google.md](google.md) · [gmail/cal/meet](google-gmail-calendar-meet.md) |
| Workspace, Productivity & Collaboration | Slack (`slack`, 44107) | [slack.md](slack.md) |
| Workspace, Productivity & Collaboration | Zoom (`zoom`, 44106) | [zoom.md](zoom.md) |
| Workspace, Productivity & Collaboration | Webex (`webex`, 44114) | [webex.md](webex.md) |
| Workspace, Productivity & Collaboration | Box Content Cloud (`box`, 44103) | [box.md](box.md) |
| Workspace, Productivity & Collaboration | Dropbox API v2 (incl. Dropbox Business) (`dropbox`, 44104) | [dropbox.md](dropbox.md) |
| Workspace, Productivity & Collaboration | Notion (`notion`, 44115) | [notion.md](notion.md) |
| Workspace, Productivity & Collaboration | Atlassian Cloud (`atlassian`, 44116) | [atlassian.md](atlassian.md) |
| Workspace, Productivity & Collaboration | Asana (`asana`, 44117) | [asana.md](asana.md) |
| Workspace, Productivity & Collaboration | Trello (`trello`, 44118) | [trello.md](trello.md) |
| Workspace, Productivity & Collaboration | Airtable (`airtable`, 44119) | [airtable.md](airtable.md) |
| Workspace, Productivity & Collaboration | Figma REST API v1 (`figma`, 44166) | [figma.md](figma.md) |
| Developer Tools, Incident Response & Customer Support | GitHub REST API (`github`, 44157) | [github.md](github.md) |
| Developer Tools, Incident Response & Customer Support | GitLab REST API v4 (`gitlab`, 44162) | [gitlab.md](gitlab.md) |
| Developer Tools, Incident Response & Customer Support | Bitbucket Cloud REST API 2.0 (`bitbucket`, 44163) | [bitbucket.md](bitbucket.md) |
| Developer Tools, Incident Response & Customer Support | Linear (`linear`, 44121) | [linear.md](linear.md) |
| Developer Tools, Incident Response & Customer Support | PagerDuty Incident Management (`pagerduty`, 44161) | [pagerduty.md](pagerduty.md) |
| Developer Tools, Incident Response & Customer Support | ServiceNow ITSM & Knowledge Base (`servicenow`, 44164) | [servicenow.md](servicenow.md) |
| Developer Tools, Incident Response & Customer Support | Zendesk Support (`zendesk`, 44120) | [zendesk.md](zendesk.md) |
| Developer Tools, Incident Response & Customer Support | Intercom Customer Messaging & Help Center (`intercom`, 44165) | [intercom.md](intercom.md) |
| CRM, Communications & Commerce | Salesforce (`salesforce`, 44105) | [salesforce.md](salesforce.md) |
| CRM, Communications & Commerce | HubSpot CRM (`hubspot`, 44113) | [hubspot.md](hubspot.md) |
| CRM, Communications & Commerce | Twilio (`twilio`, 44108) | [twilio.md](twilio.md) |
| CRM, Communications & Commerce | Meta (WhatsApp + Messenger) (`meta`, 44109) | [meta.md](meta.md) |
| CRM, Communications & Commerce | Shopify Admin API (`shopify`, 44159) | [shopify.md](shopify.md) |
| Payments, Accounting & Financial Services | Stripe (`stripe`, 44110) | [stripe.md](stripe.md) |
| Payments, Accounting & Financial Services | QuickBooks Online (`quickbooks`, 44111) | [quickbooks.md](quickbooks.md) |
| Payments, Accounting & Financial Services | Xero (`xero`, 44112) | [xero.md](xero.md) |
| Payments, Accounting & Financial Services | Square (`square`, 44140) | [square.md](square.md) |
| Payments, Accounting & Financial Services | Plaid (`plaid`, 44142) | [plaid.md](plaid.md) |
| Payments, Accounting & Financial Services | Wise Platform (`wise`, 44143) | [wise.md](wise.md) |
| Payments, Accounting & Financial Services | Modern Treasury (`moderntreasury`, 44146) | [moderntreasury.md](moderntreasury.md) |
| Payments, Accounting & Financial Services | Alpaca Paper Trading and Market Data (`alpaca`, 44141) | [alpaca.md](alpaca.md) |
| Payments, Accounting & Financial Services | Questrade (`questrade`, 44145) | [questrade.md](questrade.md) |
| Payments, Accounting & Financial Services | Alpha Vantage (`alphavantage`, 44144) | [alphavantage.md](alphavantage.md) |
| Desktop workflows | Drake Tax (Individual 1040) (`drake`, 44170) | [drake.md](drake.md) |
| Desktop workflows | CCH Axcess Tax (`cch`, 44171) | [cch.md](cch.md) |
| Desktop workflows | Bloomberg Terminal (`bloomberg`, 44172) | [bloomberg.md](bloomberg.md) |
| Portfolio data | Yahoo Finance (`yahoofinance`, 44173) | [yahoofinance.md](yahoofinance.md) |
| Portfolio data | Nasdaq (`nasdaq`, 44174) | [nasdaq.md](nasdaq.md) |
| Portfolio data | Macro Data (Bank of Canada & FRED) (`macrodata`, 44175) | [macrodata.md](macrodata.md) |
| Portfolio data | Market Reference Files (`marketfiles`, 44176) | [marketfiles.md](marketfiles.md) |
| Portfolio data | Crypto Markets (Binance Spot & Deribit Options) (`cryptomarkets`, 44177) | [cryptomarkets.md](cryptomarkets.md) |
| Portfolio data | Prediction Markets (`predictionmarkets`, 44178) | [predictionmarkets.md](predictionmarkets.md) |
| Portfolio data | EODHD (`eodhd`, 44179) | [eodhd.md](eodhd.md) |
| Healthcare, Clinical LIS & Life Sciences | Epic on FHIR (`epic`, 44131) | [epic.md](epic.md) |
| Healthcare, Clinical LIS & Life Sciences | Oracle Health Millennium (Cerner) FHIR R4 (`cerner`, 44132) | [cerner.md](cerner.md) |
| Healthcare, Clinical LIS & Life Sciences | Google Cloud Healthcare API (`healthcare`, 44137) | [healthcare.md](healthcare.md) |
| Healthcare, Clinical LIS & Life Sciences | Clinical LIS (Laboratory Information System) (`lis`, 44147) | [lis.md](lis.md) |
| Healthcare, Clinical LIS & Life Sciences | Benchling LIMS (`benchling`, 44152) | [benchling.md](benchling.md) |
| Warehouse, Inventory, Fleet & Logistics | ShipBob WMS & Inventory (`shipbob`, 44148) | [shipbob.md](shipbob.md) |
| Warehouse, Inventory, Fleet & Logistics | Cin7 Core (DEAR Inventory) (`cin7`, 44153) | [cin7.md](cin7.md) |
| Warehouse, Inventory, Fleet & Logistics | Onfleet Dispatch & Routing (`onfleet`, 44149) | [onfleet.md](onfleet.md) |
| Warehouse, Inventory, Fleet & Logistics | Samsara Fleet & Dispatch (`samsara`, 44154) | [samsara.md](samsara.md) |
| Warehouse, Inventory, Fleet & Logistics | Project44 Multimodal TMS & Visibility (`project44`, 44155) | [project44.md](project44.md) |
| Warehouse, Inventory, Fleet & Logistics | EasyPost (`easypost`, 44138) | [easypost.md](easypost.md) |
| Warehouse, Inventory, Fleet & Logistics | Amadeus Self-Service (`amadeus`, 44139) | [amadeus.md](amadeus.md) |
| Storage, POSIX Filesystems & File Transfer | Virtual POSIX Filesystem & WebDAV (`filesystem`, 44150) | [filesystem.md](filesystem.md) |
| Storage, POSIX Filesystems & File Transfer | SFTP Server & SFTPGo API (`sftp`, 44151) | [sftp.md](sftp.md) |
| Storage, POSIX Filesystems & File Transfer | Amazon S3 / MinIO Object Storage (`s3`, 44156) | [s3.md](s3.md) |
| HR, Recruiting & Payroll | BambooHR (`bamboohr`, 44167) | [bamboohr.md](bamboohr.md) |
| HR, Recruiting & Payroll | Greenhouse Recruiting (Harvest API v1) (`greenhouse`, 44168) | [greenhouse.md](greenhouse.md) |
| HR, Recruiting & Payroll | Gusto Payroll & HR API v1 (`gusto`, 44169) | [gusto.md](gusto.md) |
| HR, Recruiting & Payroll | Checkr (`checkr`, 44134) | [checkr.md](checkr.md) |
| Legal, Insurance & Education | Clio Manage (`clio`, 44136) | [clio.md](clio.md) |
| Legal, Insurance & Education | Root Platform (`root`, 44133) | [root.md](root.md) |
| Legal, Insurance & Education | Canvas LMS (`canvas`, 44135) | [canvas.md](canvas.md) |

All providers are seeded from the same synthetic organization (see
[architecture](../architecture.md)), share one clock, and expose the same control plane
(`/_emulator/{health,info,reset,state,snapshots,requests,faults,tokens,webhooks,actions,seed/import,seed/export,mcp,docs}`).
