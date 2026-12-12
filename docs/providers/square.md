# Square retail POS

Use provider `square` to test catalog lookup and inventory synchronization on
`connect.squareupsandbox.com` or `connect.squareup.com` through the emulator transport.
Local alternatives are gateway prefix `/square` and port `44140`. Both hosts share one
synthetic merchant and stock ledger.

## Seed and authentication

Each Halcyon office is a retail location. Each department publishes a paperback field guide with
one tracked variation. The Audit & Assurance guide has SKU `HAG-AUDIT`, variation
`OJD4R754M7RP5O7GZP3EVYIA25` and 21 copies at Toronto location `YQL2EHJXONQXB`. Money amounts
are integer minor units. Counts are decimal strings. Reset restores the opening quantities.

POST `{}` to `/_emulator/tokens` for seller-wide access, or `{"user":"p001","scopes":["ITEMS_READ"]}`
for an employee with a limited grant. Pass the returned access token as a Bearer token.
Only active Halcyon employees can use delegated tokens.

The [Square OAuth flow](https://developer.squareup.com/reference/square/oauth-api/authorize) accepts
test application ID `sandbox-sq0idb-local` and secret `local-test`. Request a code with
`client_id`, `redirect_uri`, `state`, and space-separated `scope`. Optional emulator `login_hint`
defaults to `p001`. Exchange the code with JSON `grant_type=authorization_code`, `client_id`,
`client_secret`, `code` and `redirect_uri`. Access lasts 30 days or one day for `short_lived=true`.
Use `grant_type=refresh_token`, client credentials and `refresh_token` to renew. Request all
four permissions listed below to run the entire workflow.

## Endpoints

| Method | Path | Permission and behavior |
| --- | --- | --- |
| GET | `/oauth2/authorize` | Headless authorization and state redirect |
| POST | `/oauth2/token` | Code exchange, S256 verifier, refresh |
| GET | `/v2/locations` | `MERCHANT_PROFILE_READ` returns all locations |
| GET | `/v2/catalog/list` | `ITEMS_READ` with comma-separated `types` |
| GET | `/v2/catalog/object/{object_id}` | `ITEMS_READ` for an item or variation |
| POST | `/v2/catalog/search` | `ITEMS_READ` with `object_types`, text or exact query |
| POST | `/v2/catalog/search-catalog-items` | `ITEMS_READ` with text, location, product and stock filters |
| GET | `/v2/inventory/{catalog_object_id}` | `INVENTORY_READ` with comma-separated `location_ids` |
| POST | `/v2/inventory/counts/batch-retrieve` | `INVENTORY_READ` with variation, location, state and update-time filters |
| POST | `/v2/inventory/changes/batch-create` | `INVENTORY_WRITE` for up to 100 adjustments and physical counts |

Repeat a paginated query with the returned `cursor`. Item search defaults to 100 items and
batch count retrieval to 1,000 records. [Item search](https://developer.squareup.com/reference/square/catalog-api/search-catalog-items)
accepts `{"text_filter":"HAG-AUDIT"}`. Read the variation ID from the returned item's
`item_data.variations[0].id`.

## Example inventory workflow

POST the following to [BatchChangeInventory](https://developer.squareup.com/reference/square/inventory-api/batch-change-inventory)
after replacing the example timestamp with an RFC 3339 instant within the preceding 24 hours
of the emulator clock.

```json
{
  "idempotency_key": "93d81515-0988-4c1b-b5d7-cc32667b20d1",
  "changes": [{
    "type": "ADJUSTMENT",
    "adjustment": {
      "catalog_object_id": "OJD4R754M7RP5O7GZP3EVYIA25",
      "location_id": "YQL2EHJXONQXB",
      "from_state": "IN_STOCK",
      "to_state": "SOLD",
      "quantity": "2",
      "occurred_at": "2026-12-11T12:00:00Z"
    }
  }]
}
```

The opening 21 copies become 19. Repeating the same request returns the saved response.
A changed request needs a new key. A `PHYSICAL_COUNT` uses a `physical_count` object with
`state` in place of the two transition fields. Counts and adjustments replay in occurrence
order even when received out of order. Use `stock_levels` with `OUT` or `LOW` to locate
depleted stock or stock with up to five remaining copies.

## Known gaps

No provider-specific actions, webhooks or signatures, payment processing, orders, catalog writes,
custom attributes, inter-location transfers, seller isolation or API version negotiation.
Only `IN_STOCK` and `WASTE` have tracked counts. The inventory model uses a single currency,
one SKU per item and unrestricted location access for authorized sellers. OAuth omits interactive
consent and production client registration. Tests run over HTTP. The repository has no Square SDK dependency.
