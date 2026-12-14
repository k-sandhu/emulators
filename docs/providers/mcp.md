# Official MCP servers and local compatibility

Research checked **2026-10-22**. A vendor having an MCP server does not mean its
REST API, a community MCP wrapper, and its hosted MCP server share the same tools.
The package version, `initialize.serverInfo.version`, negotiated protocol version,
API version, launch configuration, and granted permissions are separate inputs.

## Available local servers

These optional containers execute the vendor's published package unchanged. The
launcher obtains fictional credentials from the local control plane; Docker DNS
and the local CA route the package's normal HTTPS requests to the API emulator.
The Python API container does not install Node or MCP dependencies.

| Provider | Exact npm package | MCP server identity | Captured tools | Transport/configuration |
| --- | --- | --- | ---: | --- |
| Notion | `@notionhq/notion-mcp-server@2.5.2` | `Notion API`, `1.0.0` | 24 | stdio, default package tools |
| Xero | `@xeroapi/xero-mcp-server@0.0.17` | `Xero MCP Server`, `1.0.0` | 51 | stdio, Custom Connection credentials |
| Twilio Labs | `@twilio-alpha/mcp@0.7.0` | `twilio-server`, `0.0.1` | 197 | stdio, `--services twilio_api_v2010` |

The captured protocol negotiation requests and returns `2025-03-26`. Other versions
are handled by the actual upstream package; they are not claimed as independently
tested. Twilio's instructions and descriptions include the seeded account SID.
The checked-in fixture uses `__TWILIO_ACCOUNT_SID__`, and the test normalizes the
live value before comparing the full contract. The fixtures record seed
`emulators` and anchor `2026-10-16`.

Each `docker/mcp/<provider>/` directory contains:

- `package.json` and `package-lock.json`: exact package and transitive dependencies,
  including registry tarball integrity hashes; builds use `npm ci --ignore-scripts`.
- `contract.json`: complete observed `initialize` and `tools/list` responses,
  preserving descriptions, schemas, capabilities, annotations, and execution fields.
- `upstream.json`: source, package version, reported server version, tool count,
  launch arguments, tested Node version, and canonical JSON SHA-256 hashes.
- `LICENSE.upstream`: the upstream MIT license covering the captured definitions.

No renamed tools, fabricated versions, or generic replacement schemas are added.
The container runtime is pinned to Node `22.22.0` and its multi-platform image digest;
native tests ran on Node `22.17.0`.
End-to-end workflows exercise every advertised tool against the local APIs:
24 Notion, 51 Xero, and 197 Twilio tools. They assert that the exercised tool names
equal the complete live `tools/list` response, with persisted-state readbacks and
API status checks. This is endpoint coverage, not a claim that every optional vendor
feature is reproduced; provider-specific limitations remain documented.

The launcher sets Notion's supported `OPENAPI_MCP_HEADERS` configuration to a
synthetic bearer token and `Notion-Version: 2026-03-11`. This also supplies the
version header on comments, where the pinned package omits a default. The package,
advertised schemas, and captured server identity are unchanged.

Two defects in the pinned upstream packages affect the results:

- Xero `list-items` passes its `page` argument into `xero-node`'s `unitdp` argument.
  Use `page: 2` (or `4`) to obtain items; this controls decimal precision, not
  pagination. Other page values produce the real API's validation error. The
  end-to-end test uses `2` and leaves the official package unchanged.
- All 32 Twilio delete tools perform their HTTP deletion successfully (`204`),
  then the upstream HTTP helper calls `response.json()` on the empty response.
  The resulting JSON-RPC error is `-32603`, with message
  `An error occurred while making the request`. Tests explicitly assert this
  upstream failure and verify the actual `DELETE` returned `204` in the journal.
  Changing the API to return JSON would break Twilio wire compatibility.

Thus 240 tools return normal MCP results in the workflows, and 32 exercise the
documented upstream delete failure. Successful MCP results for those deletes and
correct Xero item argument handling require an upstream fix and a separately reviewed pin
upgrade. Evidence is in the locked packages' `dist/handlers/list-xero-items.handler.js`
(Xero) and `@twilio-alpha/openapi-mcp-server/build/utils/http.js` (Twilio).

## Run a selected stack

```bash
uv run python scripts/gen_compose.py --mcp notion,xero,twilio --publish none --output .emulators/mcp-compose.yml --mcp-client-config .emulators/mcp-client.json
docker compose -f .emulators/mcp-compose.yml --profile mcp build
docker compose -f .emulators/mcp-compose.yml up -d emulators
```

Use the generated `mcpServers` entries in an MCP client supporting stdio. Each entry
invokes `docker compose run --rm --no-deps -T mcp-<provider>`. The API container must
already be healthy. MCP containers start only when the client connects, have no
published ports, and share API state with the selected emulator. Only the requested
provider packages are imported and seeded. Use `--mcp notion` for a single service.

The MCP network is `emulators-vendors-mcp` and is internal: unknown upstream hosts
cannot reach real vendor services. The CA volume is mounted read-only in MCP
containers. Network and volume names can be overridden with `EMULATORS_NETWORK`
and `EMULATORS_CERTS_VOLUME`; use a fresh internal network for MCP. Webhook receivers
for this stack must join the same network. No real credentials are needed.

Use `--publish gateway` to publish just the API gateways on loopback. MCP remains
stdio. To stop the selected stack:

```bash
docker compose -f .emulators/mcp-compose.yml down
```

## Vendor inventory

"Pending" means no local hosted-server emulation is registered. Hosted contracts
remain pending by request because authenticated, sanitized wire captures are not
available. A date or URL path such as `/v1` is not substituted for a server build
version. Documentation-only MCP servers are not counted as service-data servers.

| Repository provider | Verified vendor offering | Local status |
| --- | --- | --- |
| `microsoft` | [Microsoft-hosted Agent 365 MCP servers](https://learn.microsoft.com/en-us/microsoft-agent-365/add-mcp-tools-developer-experiences) | Pending; select the relevant Microsoft 365 server and permission profile |
| `google` | [Workspace product-specific remote servers](https://developers.google.com/workspace/guides/configure-mcp-servers), in developer preview | Pending; separate Gmail, Drive, Docs, Sheets, Calendar, and other contracts; do not assume Meet support |
| `box` | [Hosted Box MCP](https://developer.box.com/guides/box-mcp) | Pending; the legacy self-hosted community project is deprecated |
| `dropbox` | [Dropbox remote MCP](https://help.dropbox.com/integrations/connect-dropbox-mcp-server) | Pending |
| `salesforce` | [Salesforce Hosted MCP Servers](https://developer.salesforce.com/docs/platform/hosted-mcp-servers/guide/hosted-mcp-servers-overview.html) | Pending; org configuration determines available tools |
| `zoom` | [Zoom product-specific MCP servers](https://developers.zoom.us/docs/mcp/servers/) | Pending; product and transport must be captured separately |
| `slack` | [Slack-hosted MCP](https://docs.slack.dev/ai/slack-mcp-server/) | Pending; not the old community Slack MCP server |
| `twilio` | [Twilio Labs alpha](https://help.twilio.com/articles/43750712673819) | Local package added; experimental and not supported by Twilio Support |
| `meta` | [Meta announces WhatsApp Business Tools MCP](https://developers.meta.com/blog/?trk=article-ssr-frontend-pulse_little-text-block) | Pending; announcement verified, precise contract not captured; Messenger coverage not established |
| `stripe` | [Stripe hosted MCP](https://docs.stripe.com/mcp) | Pending; `@stripe/mcp@0.3.3` is a relay to `https://mcp.stripe.com`, not an independent local tool implementation |
| `quickbooks` | [Official QuickBooks connector for Claude](https://quickbooks.intuit.com/learn-support/en-us/help-article/accounting-bookkeeping/use-quickbooks-connector-claude/L3YBlo6Ht_US_en_US) | Pending; connector confirmed, public MCP endpoint/version/schema contract not verified |
| `xero` | [Xero's published local MCP server](https://github.com/XeroAPI/xero-mcp-server) | Added at `0.0.17` |
| `hubspot` | [HubSpot remote CRM MCP and local developer MCP](https://developers.hubspot.com/ai-tools/mcp) | Remote CRM contract pending; local developer tooling is a different surface |
| `webex` | [Webex MCP servers](https://developer.webex.com/mcp/docs/webex-mcp-server-overview) | Pending |
| `notion` | [Hosted Notion MCP](https://developers.notion.com/guides/mcp/overview) and [published local server](https://github.com/makenotion/notion-mcp-server) | Local `2.5.2` added; hosted tools remain pending |
| `atlassian` | [Atlassian MCP v1/v2](https://support.atlassian.com/atlassian-ai-gateway/docs/get-started-with-the-atlassian-remote-mcp-server/) | Pending; capture v1 and v2 independently |
| `asana` | [Asana MCP and Command MCP](https://developers.asana.com/docs/mcp-server) | Pending; these are distinct tool surfaces |
| `trello` | [Trello MCP](https://support.atlassian.com/trello/docs/troubleshoot-trello-mcp-connection-errors/) | Pending; Trello data is separate from Atlassian Rovo MCP |
| `airtable` | [Airtable MCP](https://support.airtable.com/articles/9897799762-using-the-airtable-mcp-server) | Pending |

## Contract verification and upgrades

Install optional test dependencies separately from Python:

```bash
npm ci --prefix docker/mcp/notion --ignore-scripts --no-audit --no-fund
npm ci --prefix docker/mcp/xero --ignore-scripts --no-audit --no-fund
npm ci --prefix docker/mcp/twilio --ignore-scripts --no-audit --no-fund
uv run pytest tests/test_mcp_packages.py tests/test_compose.py -q
uv run pytest tests/providers/notion/test_mcp.py tests/providers/xero/test_mcp.py tests/providers/twilio/test_mcp.py -q
```

The tests launch the original Node executables, compare their entire advertised
contracts to the recorded fixtures, and exercise read/write round trips through
the real local HTTPS gateway. The test transport rejects non-emulator destinations.
They skip the executable checks when Node or the optional packages are absent;
the static contract and package integrity checks still run.

For an intentional upgrade, update `servers.json` and the provider's package pin,
regenerate its npm lockfile, inspect the upstream release/source, then set
`EMULATORS_UPDATE_MCP_CONTRACTS=1` for the MCP test run. This rewrites the contract
and provenance together. Review all changes and rerun with that variable unset.
Never refresh fixtures automatically in CI or use floating `latest` versions.

For a hosted target, obtain sanitized captures of `initialize`, every page of
`tools/list`, advertised resource/prompt methods, representative successful and
failed tool calls, HTTP headers/framing, and authentication discovery. Record the
endpoint, capture date, permissions, feature flags, and actual `serverInfo` before
implementing a versioned local contract. Do not store tokens or real customer data.

## Known gaps

- Hosted-server emulation is pending for the entries above. No generic `/mcp` route
  or fake hosted version is exposed for them.
- The local Notion package differs from hosted Notion MCP. Page moves, markdown,
  and data-source template enumeration are implemented locally; see the Notion
  page for supported markdown constructs and remaining API gaps.
- The Xero tools use Payroll **NZ** 2.0. Their employee, leave, and timesheet routes
  are implemented; payroll calculation and other regional payroll APIs are outside
  this profile. The upstream `list-items` defect above remains.
- Twilio's selected 2010 API profile includes stateful SIP, conference, queue,
  address, application, and call subresources. Media transport and external carrier
  services are not run. The upstream delete defect above remains. Other Twilio
  services require a separate upstream launch profile and fixture.
- Docker Compose configuration is validated without a daemon. A live image build
  and container-network smoke test still require an available Docker engine.

## Native mirror checks

The native catalogs use the versioned snapshots under `docker/mcp`. Run
`uv run python scripts/gen_mirror_schemas.py` when updating a pinned package, followed by
`uv run pytest tests/mcp/test_mcp_wire.py tests/mcp/test_pinned_workflows.py`.
These compare all 272 tool definitions and exercise the Notion, Twilio and Xero API workflows.
Use the pinned Node packages to check their exact text output. Xero's native adapter returns
structured accounting results. The Node package formats them as text. Native Twilio callers
supply AccountSid when required. A successful Twilio delete still produces the upstream
empty-response parsing error after the REST delete. Notion database queries now use
`API-query-data-source` with a data source ID.

The other 20 upstream-referenced servers provide selected local operations. Hosted tool
permissions and release-dependent schemas are outside that guarantee. Shopify supports selected
Admin GraphQL reads and writes through a local adapter. The S3 command adapter parses local bucket and object list
operations only. It never starts a subprocess. Stripe and Square accept only provider-relative
paths, and Stripe method discovery covers the native catalog. The Plaid diagnostic operation
uses a local Item access token. It cannot inspect a hosted Dashboard account.
