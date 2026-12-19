# Desktop workflows over HTTP and RDP

## Open the desktop

```sh
uv run emulators serve --profile desktop --no-provider-ports
```

Open [Applications](http://127.0.0.1:44080/_emulator/desktop) or select **Desktops** in
the Workbench. Press a number to open a workspace. **Applications** switches back to the
launcher without unloading the current screen. The same URLs work in browser automation.
For example, use `/_emulator/desktop#5250` to start at the lab. For a single document
without an outer frame, go directly to the route in the table.

| Key | Application | Direct gateway route | First exercise |
|---|---|---|---|
| 1 | [Drake Tax](../providers/drake.md) | `/drake/ui` | Select an individual return, enter screen code `W2`, edit wages, save and calculate. |
| 2 | [CCH Axcess Tax](../providers/cch.md) | `/cch/ui` | Open an entity return, edit a worksheet, review diagnostics and submit for independent review. |
| 3 | [IBM i / AS/400 LIS](../providers/lis.md) | `/lis/ui?mode=5250` | Sign on with the local key `lis_test_local`. Enter option `5` beside an accession to inspect it. |
| 4 | [z/OS LIS](../providers/lis.md) | `/lis/ui?mode=3270` | Use PF2 for lookup or PF4 for results. Both terminals use the same LIS orders and specimens. |
| 5 | [Bloomberg Terminal](../providers/bloomberg.md) | `/bloomberg/ui` | Enter `HAG US Equity GP` for a chart, then `HP` or `MON ADD HAG001`. |

The tax and market desktops open with a delegated synthetic identity. The LIS test key
grants lab access. Use only synthetic inputs. UI requests pass through the provider
routes, including permissions, request history, faults and reset. Reload a workspace
after resetting its provider to discard cached forms and obtain a new test token.

## Connect through Remote Desktop

Run the standalone Compose stack **instead of the local server** on the same HTTP port.
It builds the gateway with both the desktop and [portfolio](portfolio.md) profiles
and runs Firefox in a Linux Xorg session behind [xrdp](https://manpages.debian.org/bookworm/xrdp/xrdp.ini.5.en.html).
Both published ports bind to loopback. Use a disposable password for the local
container account. Keep the same shell open for later Compose commands.

```powershell
$env:RDP_PASSWORD = Read-Host 'Temporary local RDP password' -MaskInput
docker compose -f compose.desktop.yml up --build -d --wait
mstsc.exe /v:127.0.0.1:43389
```

On Linux or macOS, export `RDP_PASSWORD` in your shell and run the same Compose command.
Connect with a client supporting RDP over TLS, such as FreeRDP. Use **deskuser** and
the password you supplied. Choose **Xorg** if prompted. The container creates a local
self-signed certificate at startup. To check its fingerprint in the container, run
`docker compose -f compose.desktop.yml exec desktop openssl x509 -in /run/xrdp/desktop.crt -noout -fingerprint -sha256`.
The default desktop is a single operator session. Reconnect as the same user with the
same display size and color depth to resume it. Closing Firefox ends the session.

### Exercise the connection

The relay passes encrypted RDP traffic in both directions. It delays chunks in order
without decoding keyboard input or video. Set these environment variables before
`docker compose -f compose.desktop.yml up -d --wait`. Changing the relay settings
recreates the desktop container and starts a fresh browser session. The gateway keeps
its saved data while it stays up.

| Variable | Default | Effect |
|---|---:|---|
| `RDP_LATENCY_MS` | 40 | One-way delay. A keystroke and screen response incur roughly twice this delay plus processing. |
| `RDP_JITTER_MS` | 10 | Random variation in either direction per chunk. The resulting delay is at least zero. |
| `RDP_DISCONNECT_MS` | 0 | Drop each connection after this many milliseconds, including negotiation time. Zero disables the timer. |
| `RDP_PORT` | 43389 | Host RDP port. |
| `DESKTOP_HTTP_PORT` | 44080 | Host browser and API port. |

For an immediate interruption during a save or lookup, run the following in the
Compose shell. The relay closes current connections and continues listening. The
application and xrdp session remain running.

```sh
docker compose -f compose.desktop.yml kill -s SIGUSR1 desktop
```

Compare the screen after reconnect with the directly served application and
`/<provider>/_emulator/requests`. Combine this with `/<provider>/_emulator/faults` to
separate transport delays from API failures.

### Check and stop

The optional probe signs in through a real FreeRDP client, waits for the launcher,
presses 1 and writes a screenshot. Run on a fresh desktop at the default delays,
without a concurrent operator. Use a binary-safe shell such as PowerShell 7.4+ or Bash.

```sh
docker compose -f compose.desktop.yml build probe
docker compose -f compose.desktop.yml run --rm -T --no-deps probe > desktop.png
docker compose -f compose.desktop.yml down
```

Removing the stack discards in-memory provider data. Clear the temporary variable
afterwards with `Remove-Item Env:RDP_PASSWORD` in PowerShell or `unset RDP_PASSWORD` in Bash.

## Direct client connections

See [Native clients](native-clients.md) for TN5250 and TN3270 Telnet sockets and
the Bloomberg Python SDK adapter. Each terminal uses its own interactive session.
RDP remains available for testing browser workflows with transport delays.

## Scope

These are local workflow simulations. The tax engines use illustrative calculations
and cannot transmit filings. The lab application runs locally without an IBM host.
The market screen uses synthetic data and a command subset.
RDP is a real remote session displaying the browser applications. No proprietary
Windows binaries are installed. Drive and clipboard forwarding are disabled.
