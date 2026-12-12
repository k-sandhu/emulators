# Google Cloud Healthcare HL7v2

Use provider `healthcare` with intercepted host `healthcare.googleapis.com`, gateway prefix
`/healthcare` or port 44137. The default store is
`projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main`.
Set `EMULATORS_HEALTHCARE_STORE` to a different full store name before constructing the hub.

## Seed and access

The default store has 45 synthetic ADT^A01 messages. PID-3 carries the world employee ID as
an MRN. For example, `p018` identifies Maya Chen across [Epic](epic.md), [Oracle Health](cerner.md)
and the HL7 store. These are independent stores. A message never silently updates a clinical record.

POST `{}` to `/_emulator/tokens` on the provider and send the returned Bearer token.
App tokens and synthetic administrators can write and read all records. Other delegated
users can only read messages whose identifiers all match their own MRN.
When the [Google provider](google.md) is loaded, its OAuth tokens also work with the
`https://www.googleapis.com/auth/cloud-healthcare` or `https://www.googleapis.com/auth/cloud-platform`
scope. Local healthcare tokens with an explicit scope list need one of these as well.

## Endpoints

Paths start with `/v1/{store}`. See Google's [HL7v2 methods](https://docs.cloud.google.com/healthcare-api/docs/reference/rest/v1/projects.locations.datasets.hl7V2Stores.messages)
and the [official Python SDK example](../../tests/sdk/test_healthcare_sdk.py).

| Method | Path | Behaviour |
|---|---|---|
| POST | `/messages:ingest` | Send `{"message":{"data":"<base64>","labels":{"priority":"high"}}}`. Returns `message` and Base64 `hl7Ack`. Malformed HL7 yields a rejection without a stored message. |
| POST | `/messages` | Same body, returns the stored message alone. Invalid messages return 400. |
| GET | `/messages` | Defaults to BASIC. Use `pageSize` (100 by default, up to 1000), `pageToken`, `orderBy=send_time desc` and `filter`. |
| GET | `/messages/{id}` | Defaults to FULL. RAW_ONLY and PARSED_ONLY select the corresponding representation. BASIC returns the name. |
| DELETE | `/messages/{id}` | Removes a message and returns an empty JSON object. |

Try `filter=message_type = "ADT" AND PatientId("p018", "MRN")` with `view=FULL`.
Equality tests on `send_facility` and `labels."priority"` also work. The stored raw bytes
are immutable. Resubmitting identical bytes returns the original record.

## HL7 over TCP

An opt-in [MLLP adapter](https://docs.cloud.google.com/healthcare-api/docs/concepts/hl7v2)
accepts connections on loopback for the duration of an async context. Use a synthetic
app token minted on the same hub. This example runs inside an async test.

```python
import asyncio
import httpx
from emulators.core.hub import EmulatorHub
from emulators.providers.healthcare.mllp import mllp_server
from emulators.testing.helpers import mint

hub = EmulatorHub(providers=["healthcare"])
async with httpx.AsyncClient(transport=hub.async_transport()) as client:
    token = await mint(client, "https://healthcare.googleapis.com")
async with mllp_server(hub, token) as port:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"\x0bMSH|^~\\&|EMR|TOR|LAB|HQ|20261016090000||ADT^A01|A42|T|2.5\r"
                 b"PID|1||p018^^^^MRN\r\x1c\r")
    await writer.drain()
    assert b"MSA|AA|A42" in await reader.readuntil(b"\x1c\r")
    writer.close()
    await writer.wait_closed()
```

The adapter submits frames through the hub in process. A valid frame gets AA, a rejected
message gets AR, and an HTTP failure gets AE. Reset revokes the local adapter token.
The gateway does not start a TCP listener automatically.

## Webhooks and actions

No vendor webhooks, signatures or custom control actions. Use the normal journal, faults and reset.

## Known gaps

One preconfigured store. UTF-8 and standard separators only. Header checks and generic segment
parsing cover a subset of HL7v2, without schema validation, field escape processing, patching,
advanced date filters or Pub/Sub forwarding. The adapter accepts inbound frames up to 4 MiB,
without TLS or authentication of TCP peers. Store permissions, content hashes and negative
acknowledgement details are local approximations. Use synthetic data only.
