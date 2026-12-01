# Industry reference architectures

Each reference company uses a subset of the emulator catalog. A **data pack**
describes the fictional organization and its records. A **topology** describes
which applications the company runs, which application owns each type of
record, and where connectors move data. The same industry pack can be used
with more than one topology.

| Reference company | Integration pattern | Systems started |
| --- | --- | --- |
| Small advisory firm | Meeting artifacts fan out to a project folder and a notification channel | Zoom, Google, Slack |
| Regional freight broker | A shipment record coordinates proof of delivery, customer notifications, and billing | Airtable, Google, Twilio, QuickBooks |
| B2B software vendor | Billing events update CRM and accounting, with an independent exception channel | Stripe, HubSpot, Xero, Slack |

The commands below start the listed API emulators. Connectors in the diagrams
are components of the reference applications. An experiment can drive them
through an SDK, a webhook receiver, or a test client. The base emulator gateway
does not start a connector process when it starts a provider.

## Small advisory firm

Zoom owns meeting and recording IDs. Google Drive holds client-folder ACLs and
the archived transcript. Slack carries the notification and a link to the
transcript.

```mermaid
flowchart LR
    Z["Zoom"] -->|Transcript completed| A["Engagement archive connector"]
    A -->|Download transcript| Z
    A -->|Write WebVTT into engagement folder| D["Google Drive"]
    A -->|Post archive link after upload| S["Slack"]
```

```bash
uv run emulators serve --providers zoom,google,slack --no-provider-ports
```

- Use the Zoom recording file ID as the archive key. Replay a completion event
  and assert that the connector returns the same Drive file ID.
- Remove a staff member's access to the engagement folder. Verify that they
  can still see the Slack message and that Drive denies the file download.
- A Microsoft-first firm could choose Teams for meetings and notifications
  and SharePoint for the archive. The Microsoft provider would replace the
  three providers in this example. That topology would use Graph meeting
  artifact and permission operations.

## Regional freight broker

Airtable owns operational shipment state. Drive stores proof-of-delivery
documents. Twilio delivers shipment notifications. QuickBooks Online owns
customer balances and booked invoices.

```mermaid
flowchart LR
    O["Airtable shipments"] -->|Delivery milestone| F["Delivery connector"]
    F -->|Store proof of delivery| D["Google Drive"]
    F -->|Notify recipient| T["Twilio"]
    F -->|Create freight invoice| Q["QuickBooks Online"]
    T -->|Delivery status callback| O
```

```bash
uv run emulators serve --providers airtable,google,twilio,quickbooks --no-provider-ports
```

- Model one delivered shipment and one failed delivery. Verify that only the
  delivered shipment can produce an invoice and a proof-of-delivery file.
- Keep customer and invoice references on the shipment. On retry after an
  accounting timeout, look up the existing invoice by the connector's
  business reference before creating another one.
- A carrier that deals with shippers through a CRM could choose Salesforce
  for shipper accounts and Xero for invoices. Add the CRM only if the carrier
  actually needs customer synchronization. Define who owns the shipper record
  before allowing updates in both directions.

## B2B software vendor

Stripe owns subscription and payment state. HubSpot owns commercial accounts
and customer-success workflows. Xero owns ledger entries. Slack carries
operational exceptions.

```mermaid
flowchart LR
    B["Stripe"] -->|Invoice or refund event| Q["Billing event processor"]
    Q -->|Update plan and renewal fields| H["HubSpot"]
    Q -->|Post or reconcile accounting entry| X["Xero"]
    Q -->|Notify after repeated failure| S["Slack"]
```

```bash
uv run emulators serve --providers stripe,hubspot,xero,slack --no-provider-ports
```

- Record the Stripe event ID before processing and track completion per
  destination. Retry the failed accounting write without repeating a CRM
  write that already succeeded.
- Exercise payment failure, refund, stale event delivery, and an unmapped
  customer with the emulator's events and fault controls.
- A small vendor could omit the CRM and route exceptions to its own
  operations dashboard. A company migrating ledgers could add a second
  ledger in a separate topology, with one authoritative posting system and
  a read-only reconciliation connector.

## Shape of a topology plugin

A topology package can declare one or more named graphs with the following
information:

| Field | Purpose |
| --- | --- |
| Provider bindings | Maps application roles such as billing or CRM to installed emulator providers |
| Connector edges | Names the source, destination, trigger, and contract for each integration |
| Record ownership | Identifies the authority for data shared across providers |
| Optional systems | Lists additions that are enabled only when selected |
| Scenarios | Defines input events and assertions for the chosen graph |

Keep the **topology graph** and the **connector implementation** independently
selectable. For example, a subscription-to-ledger topology can reference a
Stripe-to-Xero connector in one variant and a Stripe-to-QuickBooks connector
in another. Validate that each selected connector has all its required
providers before starting an experiment. Reserve dual writes for explicit
migration scenarios with reconciliation checks.

The examples above can use [HTTP test clients](python-tests.md) and
[webhook and fault controls](webhooks-faults-time.md) today.
