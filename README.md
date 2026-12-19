# emulators

**High-fidelity local emulators for enterprise APIs, protocols, and MCP servers** — run realistic
integration tests, agent evaluations, and local development stacks against real vendor URLs,
authentication flows, permission boundaries, webhooks, and synthetic organizational data without
external accounts or credentials.

> Looking for the full list of supported services, protocols, and MCP servers? See
> **[System & MCP Coverage](docs/coverage.md)**.

## Why use `emulators`

- **Keep real vendor URLs unchanged.** Requests are routed by `Host` header (in-process `httpx`
  transport, Python SDK interceptors, or local HTTPS gateway with a self-signed CA and Docker DNS
  aliases). Path-prefix (`/stripe/...`) and dedicated per-provider ports are also supported.
- **One coherent synthetic organization.** Every emulator seeds deterministically from a shared
  fictional company (*Halcyon Advisory Group* — `halcyonadvisory.example`) or pluggable data packs,
  so the same people, clients, documents, orders, shipments, and tickets align across systems.
- **Wire-compatible protocols and auth.** Real OAuth 2.0 / OIDC / PKCE / JWKS, API keys, AWS SigV4,
  WebDAV RFC 4918, HL7v2 MLLP, SSH-2.0 / SFTP v3, GraphQL, signed webhooks, and strict per-user ACL
  enforcement.
- **Built-in MCP servers (`2025-03-26`).** Every emulated system exposes a Model Context Protocol
  server over **Streamable HTTP / SSE (HTTPS)** and **stdio**, explicitly tagged with official vs.
  custom parity metadata.
- **Modular subsets & optional data.** Load only the providers you need via `--providers` or
  `--profile`, build trimmed standalone subset packages (`emulators subset`), or switch between
  `full`, `minimal`, and `empty` seed modes with custom JSON data packs.
- **Deterministic test control plane.** Every provider exposes `/_emulator/{health,info,reset,state,requests,faults,tokens,webhooks,actions,seed,mcp,docs}`
  for instant snapshot resets, fault/latency injection, clock control, and event simulation.

## Quick start

### 1. Run locally (HTTP + HTTPS gateway)

```bash
uv sync
uv run emulators serve                            # gateway http://localhost:44080, https://localhost:44443
open http://localhost:44080/_emulator/ui
```

Run only a subset of systems using provider names or domain profiles:

```bash
uv run emulators profiles                         # see available domain profiles
uv run emulators serve --profile storage,logistics
uv run emulators serve --providers @healthcare,sftp --seed-mode minimal
```

For UI automation, run `uv run emulators serve --profile desktop --no-provider-ports`
and open the [application launcher](http://127.0.0.1:44080/_emulator/desktop). It includes
Drake, CCH Axcess, Bloomberg-style market screens and two keyboard-driven LIS terminals.
The [RDP guide](docs/howto/desktop.md) covers the optional xrdp desktop, latency, jitter
and disconnect tests. The [portfolio guide](docs/howto/portfolio.md) maps the
`portfolio` profile to the data collectors it supports.

Use the [native client guide](docs/howto/native-clients.md) to connect a TN5250
or TN3270 client to the LIS, or run Bloomberg Python SDK requests against the local hub.

### 2. Run in Docker with real vendor hostnames

```bash
docker compose up -d --build
```

Or generate a lean Compose stack for only the systems your app uses:

```bash
uv run python scripts/gen_compose.py --providers stripe,slack,github --output .emulators/compose.yml
docker compose -f .emulators/compose.yml up -d --build
```

See [Docker with real hostnames](docs/howto/docker-compose.md).

### 3. Use in Python tests (in-process — no server required)

Keep your application's real `https://` URLs and swap only the transport:

```python
import httpx
from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

hub = EmulatorHub(providers=["github"], anchor="2026-10-16")

async def test_list_repos():
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        token = await mint(client, "https://api.github.com", user="p035")
        resp = await client.get("https://api.github.com/orgs/halcyonadvisory/repos", headers=bearer(token))
        assert resp.status_code == 200
        assert resp.json()
```

For official vendor SDKs without a transport hook, use the `emulator_intercept` pytest fixture:

```python
def test_with_official_sdk(emulator_intercept):
    import stripe

    stripe.api_key = "sk_test_emulator"
    assert stripe.Customer.list(limit=3).data
```

See [Using `emulators` in Python tests](docs/howto/python-tests.md) and
[Webhooks, faults, simulations, and time](docs/howto/webhooks-faults-time.md).

### 4. Connect MCP clients (Remote HTTPS Streamable HTTP / SSE or stdio)

Every provider exposes an MCP `2025-03-26` server backed by its real emulated API:

```bash
# Discover all MCP servers and whether each matches an official vendor MCP server
uv run emulators mcp --list

# Run over stdio
uv run emulators mcp github
```

For HTTPS-only remote MCP clients (Streamable HTTP or SSE), connect to either:

- `https://<vendor-host>/_emulator/mcp`
- `https://mcp.<provider>.emulators.local/mcp` (advertised in `docker-compose.yml`)
- `http://localhost:44080/<provider>/_emulator/mcp`

Inspect the live catalog at `GET /_emulator/mcp`. See [Native MCP Servers](docs/providers/mcp-servers.md).

### 5. Install a subset or bring your own data

Build a standalone installable Python package containing only the emulators you need:

```bash
uv run emulators subset --profile warehouse,logistics --output ./dist/emulators-supply-chain
uv pip install ./dist/emulators-supply-chain
```

Control seeded data volume or overlay your own JSON fixtures:

```bash
uv run emulators serve --providers lis --seed-mode empty --data ./my-fixtures.json
uv run emulators data export --providers lis --output ./my-fixtures.json
uv run emulators data audit
```

See [Modular Subsets & Data Packs](docs/howto/subsets-and-data-packs.md).

## Documentation

- **[System & MCP Coverage](docs/coverage.md)** — full catalog of supported emulators, protocols, and official vs. custom MCP parity
- **[Architecture](docs/architecture.md)** — hub, routing modes, control plane, and synthetic world design
- **[Python tests](docs/howto/python-tests.md)** · **[Docker Compose](docs/howto/docker-compose.md)** · **[Webhooks, faults & time](docs/howto/webhooks-faults-time.md)** · **[Subsets & data packs](docs/howto/subsets-and-data-packs.md)**
- **[Provider references](docs/providers/README.md)** · **[Native MCP servers](docs/providers/mcp-servers.md)** · **[Pinned Node MCP packages](docs/providers/mcp.md)**
- **[Contributing & Agent Contract](AGENTS.md)**

## Development

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run python scripts/gen_compose.py
```

License: MIT.
