# Native clients

## LIS terminals

Start the shared laboratory with both optional listeners. These ports are independent
of the HTTP provider ports. Omitting a flag disables that listener, and port `0`
requests an available port printed at startup.

```sh
uv run emulators serve --providers lis --anchor 2026-10-16 --no-provider-ports --tn5250-port 45250 --tn3270-port 43270
```

Use a local 24 by 80 terminal with US English CCSID 37. For example, run either
[tn5250](https://tn5250.github.io/) or a 3270 client from the x3270 family.

```sh
tn5250 env.TERM=IBM-3179-2 127.0.0.1:45250
c3270 -model 2 -charset cp037 127.0.0.1:43270
```

The sockets bind to IPv4 loopback even when the HTTP gateway listens on another
address. Telnet is plaintext. Use only synthetic data and the local key
`lis_test_local`. Enter it at the hidden prompt. Press Enter, type
`ACC-2026-000001` on the worklist, and press Enter again. The detail screen
includes the specimen, patient and custody log. Use F1 for the commands on the
current screen. The application requests confirmation before writing results,
receiving specimens or verifying orders.

Put the target ID before any free text, for example `RCV ACC-2026-000001 notes="tube check"`.
Quote notes or comments that include numbers or other IDs. The panel rejects ambiguous
targets and incomplete quotes before showing a confirmation.

| Task | TN5250 | TN3270 |
|---|---|---|
| Inspect the first worklist item | `5 1` | `S 1` |
| Display results | F11 | PF4 |
| Previous or next page | F7 or F8 | PF7 or PF8 |
| Return to the prior screen | F12 | PF12 |
| Sign off | `SIGNOFF` | PF11 |

For an automated client, start `s3270 -model 2 -charset cp037 127.0.0.1:43270`
and issue these actions on stdin. Check each response through the terminating
`ok` or `error` line.

```text
Wait(5,InputField)
String("lis_test_local")
Enter()
Wait(5,Unlock)
Ascii()
String("ACC-2026-000001")
Enter()
Ascii()
Disconnect()
Quit()
```

An in-process test can use `async with lis_terminal_server(hub, "5250") as port`
from `emulators.providers.lis.native`. Each connection has a private command
buffer and signs in independently. The default limits are 32 connections per
listener and 15 minutes of inactivity. Disconnecting discards the operator's
pending confirmation. Committed updates remain in the shared LIS store. Use
`/lis/_emulator/requests` to inspect activity from either protocol.

The listeners negotiate terminal type, binary mode and end-of-record framing.
They implement [RFC 1205](https://www.rfc-editor.org/rfc/rfc1205) display records
and [basic TN3270](https://www.rfc-editor.org/rfc/rfc1576), including read-modified
fields and attention keys. Clients offering TN3270E must allow basic fallback.
Switching the panel layout inside the LIS leaves the negotiated protocol unchanged.

## Bloomberg Python SDK

Install Bloomberg's optional SDK from its [API Library](https://professional.bloomberg.com/support/api-library/).
The commands below use an isolated extra dependency for the test run. No Bloomberg
binary is bundled with the emulator.

```sh
uv run --frozen --with blpapi==3.26.11.1 --index https://blpapi.bloomberg.com/repository/releases/python/simple/ python -m pytest tests/sdk/test_blp_schema.py tests/sdk/test_bloomberg_sdk.py -q
```

Inject `LocalSession` at the point where a synchronous Python application constructs
its session. The SDK owns the service, request, correlation ID, event, message and
element objects. The adapter creates events with
[Bloomberg TestUtil](https://bloomberg.github.io/blpapi-docs/python/3.26.10/test.html)
and passes requests through the in-process hub. It never contacts a Bloomberg host.

```python
import blpapi
from emulators.core.hub import EmulatorHub
from emulators.providers.bloomberg.blpapi import LocalSession

hub = EmulatorHub(providers=["bloomberg"], anchor="2026-10-16")
grant = hub.context("bloomberg").tokens.issue_access(client_id="demo", user_id="p001")
session = LocalSession(hub, grant.token)
assert session.start()
try:
    assert session.openService("//blp/refdata")
    service = session.getService("//blp/refdata")
    request = service.createRequest("ReferenceDataRequest")
    request.append("securities", "HAG US Equity")
    request.append("fields", "PX_LAST")
    cid = session.sendRequest(request)
    while True:
        event = session.nextEvent(1000)
        if event.eventType() == blpapi.Event.TIMEOUT:
            raise TimeoutError("No response")
        if event.eventType() == blpapi.Event.RESPONSE:
            message = next(iter(event))
            assert message.correlationId() == cid
            assert message.toPy()["securityData"][0]["fieldData"]["PX_LAST"] == 100.0
            break
finally:
    session.stop()
```

Use `HistoricalDataRequest` with `startDate` and `endDate` formatted as YYYYMMDD.
The emulator uses up to 252 synthetic trading days and supports daily, weekly and
monthly sampling. For multiple securities, consume partial events through the final
response. Unknown securities and fields produce per-security errors or field exceptions.

Open `//blp/mktdata` and pass a native `blpapi.SubscriptionList` to `subscribe`.
Use explicit correlation IDs. Try `LAST_PRICE`, `BID` and `ASK`. A first image is
queued immediately. A background worker polls for changes every 250 ms by default.
Apply the provider's `set_price` action to exercise updates. Transient server and
rate-limit responses are retried up to three times. Call `stop()` to close the worker.
`tryNextEvent` only drains queued events. Use `unsubscribe` with the same IDs.

This integration provides a synchronous, in-process Python session. A client that
requires a TCP server at localhost port 8194, a live Terminal login, asynchronous
callbacks or a different language binding needs a separate transport.
