# Local legacy exchange profiles

The optional `emulators-legacy-exchange` wheel generates and decodes two fictional file
profiles. It uses only the Python standard library and does not connect to an IBM i system,
freight network, or any external service. Files are deterministic examples; they are not a
simulation of IBM i, Db2, DRDA, or an entire X12 implementation.

Build and install the package separately into the same environment as your tools:

```bash
uv sync
uv build --wheel legacy-plugins/exchange --out-dir dist/legacy
uv pip install --no-deps dist/legacy/emulators_legacy_exchange-0.1.0-py3-none-any.whl
uv run --no-sync emulators-legacy generate ibmi invoices.fixed
uv run --no-sync emulators-legacy decode ibmi invoices.fixed > invoices.ndjson
uv run --no-sync emulators-legacy generate x12 shipment.edi
uv run --no-sync emulators-legacy decode x12 shipment.edi > shipments.ndjson
```

Use `--no-sync` after installing the optional wheel so that a later project sync does not remove
it as an undeclared dependency. The CLI decodes the whole file before writing any output and exits
with a nonzero status on invalid input. Every NDJSON line is a JSON object with exactly
`source`, `entity`, `source_id`, and `payload`; `source` is `ibmi` or `x12`. Amounts are decimal
strings rather than floating point numbers. The warehouse consumer can load the NDJSON output;
this package neither installs nor starts a warehouse.

## IBM i-style fixed columns

The profile is inspired by the fixed-record seam of IBM i import/export commands. IBM documents
[`DTAFMT(*FIXED)`](https://www.ibm.com/docs/en/i/7.4.0?topic=ssw_ibm_i_74%2Fcl%2Fcpytoimpf.html)
and notes that fixed import requires a field definition; see also IBM's
[fixed-format field definition guidance](https://www.ibm.com/support/pages/cpyfrmimpf-creating-field-definition-file).
The layout below is **fictional and local to this package**, not an IBM field-definition file or
an assertion of general CPYTOIMPF compatibility.

A record is exactly 80 bytes before its optional record terminator. Default encoding is CCSID 37
(`cp037`, EBCDIC); `--encoding ascii` selects single-byte ASCII. Default `--terminator none`
concatenates records; `--terminator lf` or `--terminator crlf` encodes those characters in the
chosen encoding after every record, including the last. Decoder options must match the file.
Characters in names are restricted to printable ASCII so both encodings round-trip. Fields are
space-padded; keys are 1–12 uppercase ASCII letters or digits.

| Byte positions (1-based) | Width | Invoice (`I`) | Customer (`C`) |
| --- | ---: | --- | --- |
| 1 | 1 | `I` | `C` |
| 2–13 | 12 | Invoice key | Customer key |
| 14–25 | 12 | Customer key | Blank |
| 26–33 | 8 | Invoice date, `YYYYMMDD` | Blank |
| 34–45 | 12 | `+` or `-`, then 11 digits of cents | Blank |
| 46–48 | 3 | Uppercase currency code | Blank |
| 49–80 | 32 | Customer name | Customer name |

The fixture contains one customer, a positive invoice, and a negative invoice. Parsed customer
payloads contain `name`; invoice payloads contain `customer_id`, ISO `date`, decimal-string
`amount`, `currency`, and `customer_name`. Keys are the `source_id`. The maximum absolute amount
is `999999999.99`; negative zero and malformed, over-width, or truncated records are rejected.

## X12 214 shipment-status subset

[X12's public overview](https://x12.org/node/4214) identifies 214 as a transportation carrier
shipment-status message. This package uses a self-authored, deliberately narrow sample profile;
it is not a licensed implementation guide, a conformance validator, or a claim of support for
arbitrary 214 transactions.

The supported ASCII interchange contains exactly one ISA/GS/ST transaction in the sequence
`ISA`, `GS`, `ST`, `B10`, `AT7`, `MS1`, `SE`, `GE`, `IEA`. The 106-byte ISA header identifies
its element separator, component separator, and segment terminator. The decoder accepts distinct
printable ASCII punctuation separators and optional CR/LF after segments. It validates the
transaction control ID and segment count, group control ID and transaction count, interchange
control ID and group count, fixed ISA widths, supported segment sequence, and the bounded fields.
Only status values `X1`, `AF`, `D1` and reasons `NS`, `A1` are accepted in this profile; these
are profile restrictions, not the full set of X12 codes. Dates and times must be valid. There is
one status and one location per interchange; multiple transactions or other segment variants are
rejected.

The emitted `shipment_status` payload contains `shipment_id`, `tracking_id`, `carrier`, `status`,
`reason`, `date`, `time`, `timezone`, `city`, `state`, and `country`. Its stable source ID is
`shipment_id:YYYYMMDDHHMM:status`. This intentionally identifies a status for a shipment at a
minute, not a universal carrier event identity; use another profile if that key is insufficient.
