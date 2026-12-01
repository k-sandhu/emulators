# Local lake and warehouse integration

The optional `emulators-local-warehouse` wheel extracts Stripe PaymentIntents and
QuickBooks Online invoices from a **running local gateway**, writes a versioned
JSON Lines capture, and loads SQLite tables for local analysis. It is independent
of the emulator core and does not connect to vendor services or require real keys.

```shell
uv build --wheel integration-plugins/local-warehouse --out-dir ./dist
uv pip install dist/emulators_local_warehouse-0.1.0-py3-none-any.whl
emulators serve --providers stripe,quickbooks --no-https --no-provider-ports
```

In another shell, using the same gateway and the default seeded QuickBooks realm:

```shell
emulators-warehouse refresh --base http://127.0.0.1:44080 --lake ./lake --database ./warehouse.db
emulators-warehouse query --database ./warehouse.db --sql "SELECT currency, COUNT(*) AS n, SUM(amount_minor) AS minor FROM stripe_payment_intents GROUP BY currency"
emulators-warehouse query --database ./warehouse.db --sql "SELECT source_id, currency, total_decimal FROM quickbooks_invoices LIMIT 10"
```

Only HTTP loopback hosts (`localhost` or literal loopback addresses) are accepted.
The gateway's `/stripe` and `/quickbooks` prefixes are used; the QuickBooks token is
minted from its local control plane and Stripe uses the emulator's documented test
key. `--realm` selects a different synthetic realm and `--page-size` (1–100) controls
both paginated source reads. Redirects and system proxy settings are disabled.
Never point this tool at live credentials or services.

## Capture, load and import

`extract` accepts the same base, realm, page-size and lake arguments as `refresh` and
creates a unique, immutable `capture-<uuid>.ndjson` only after all source pages have
been retrieved. `load CAPTURE --database ./warehouse.db` replays a capture; `refresh`
performs extraction, capture and load. Each line uses the common envelope:

```json
{"source":"ibmi","entity":"shipment","source_id":"S123","payload":{"status":"ready"}}
```

To import existing JSON Lines in this envelope, run:

```shell
emulators-warehouse ingest external.ndjson --lake ./lake --database ./warehouse.db
```

Arbitrary sources such as IBM i or X12 land in `raw_records`; this is not a parser
for native EBCDIC, RPG data areas or X12 interchange syntax. Stripe uses source
`stripe:<account-id>` and entity `payment_intent`; QuickBooks uses `quickbooks:<realm>` and
`invoice` to prevent collisions between realms. JSON numeric precision is preserved;
each line must be an object with exactly the four envelope fields and an object
payload. Duplicate keys in JSON and conflicting duplicate source IDs are rejected.
Identical duplicates are counted once. Loading is transactional: malformed input,
normalization failures or SQLite errors do not partially update tables or runs.
`refresh` publishes the capture before loading it, so a valid capture can remain
in the lake if a subsequent warehouse load fails; it can be retried with `load`.

`runs` stores capture path, SHA-256, timestamp and distinct record count;
`run_sources` gives distinct counts per source/entity. `raw_records` contains the
latest observed payload and its last load run. Replaying a capture creates a new
run but upserts by `(source, entity, source_id)`, leaving one current row per key.
Stripe and QuickBooks projection rows carry the source and last run for provenance.
These are full paginated reads, not change-data capture: absent records are not
deleted and there is no high-water mark. Concurrent source changes during pagination
can affect consistency; use a quiescent emulator when a consistent snapshot matters.

`stripe_payment_intents.amount_minor` and `amount_received_minor` are signed 64-bit
integers in the row's `currency`; always group by currency before summing. QuickBooks
stores `total_decimal` and `balance_decimal` as exact decimal text, plus each value's
unscaled integer and scale. These numbers are not converted to a presumed two-decimal
currency or aggregated across currencies. Unsupported precision is rejected rather
than rounded. Raw and normalized data are retained locally; protect the lake and
database as appropriate for the synthetic data you choose to import.

`query` opens SQLite with `mode=ro` and an authorizer allowing SELECT/read operations;
it rejects writes, ATTACH, PRAGMA and extension loading. It accepts a single SQL
statement and is intended for trusted local analysis, not as a multi-user SQL service.
Extraction and ingestion currently hold records in memory. The lake is local NDJSON;
object storage, Parquet, cloud warehouses, incremental ingestion and production ETL
orchestration are future integration targets and are not implemented here.
