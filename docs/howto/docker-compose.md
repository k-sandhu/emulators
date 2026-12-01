# Run the emulators next to your stack with real hostnames

Our services hard-code `https://graph.microsoft.com`, `https://api.zoom.us` and friends and refuse
non-HTTPS URLs. In Docker you can keep those URLs: the emulator container joins a shared network
under every vendor hostname (network aliases) and serves HTTPS with a certificate from a local CA.

```bash
docker compose -f docker-compose.yml up -d --build      # in this repo
```

This starts `emulators` on the `emulators-vendors` network with aliases for every vendor host,
listening on 443 (HTTPS) and 80 (HTTP) inside the network, and publishes the gateway on
`localhost:44080` / `localhost:44443`, bound only to loopback. Dedicated provider listeners and
published provider ports are disabled by default. The CA lives in the
`emulators-certs` volume.

## Run only the services you need

Generate a selected stack to restrict imports, seeded state, listeners, and DNS aliases together:

```bash
uv run python scripts/gen_compose.py --providers stripe,slack --output .emulators/selected-compose.yml
docker compose -f .emulators/selected-compose.yml up -d --build
```

This imports and seeds only Stripe and Slack. The gateway does not route other providers.
Generated files use JSON syntax, which is valid Compose YAML, and absolute build contexts so
they can be used from another working directory. Unknown or empty selections fail explicitly.

| Option | Listening and published ports |
| --- | --- |
| `--publish gateway` (default) | HTTP/HTTPS gateways only; no provider listeners |
| `--publish none` | Container-network gateways only; no ports published to the host |
| `--publish providers` | Gateways plus dedicated ports for the selected providers only |
| `--http-only` | Skip HTTPS, certificate generation, and the certificate volume |

For a small HTTP-only test stack:

```bash
uv run python scripts/gen_compose.py --providers stripe --http-only --output .emulators/stripe-compose.yml
docker compose -f .emulators/stripe-compose.yml up -d --build
```

Or run the existing image directly, using prefix routing at `http://localhost:44080/stripe`:

```bash
docker run --rm -e EMULATORS_PROVIDERS=stripe -p 127.0.0.1:44080:44080 emulators:local serve --no-https --no-provider-ports
```

`EMULATORS_PROVIDERS=stripe,slack` also works with the default Compose file and only loads those
providers, but its static alias list still includes every vendor. Use the generator when the
network should advertise only the chosen vendors. The default image includes all API source
packages; selection reduces imports, seeding, and listeners rather than changing image size.

For official, pinned MCP packages, see the [MCP inventory and setup](../providers/mcp.md).
`--mcp notion,xero,twilio` adds optional stdio containers, selects their API providers, and uses
an internal network named `emulators-vendors-mcp`. API-only stacks do not install or run MCP.

## Connect another application

In your project's compose file:

```yaml
services:
  api:
    environment:
      SSL_CERT_FILE: /emulator-certs/ca-bundle.pem        # Python ssl / httpx
      REQUESTS_CA_BUNDLE: /emulator-certs/ca-bundle.pem   # requests
      NODE_EXTRA_CA_CERTS: /emulator-certs/ca.pem         # Node
    volumes:
      - emulators-certs:/emulator-certs:ro
    networks: [default, emulators-vendors]

volumes:
  emulators-certs:
    external: true
networks:
  emulators-vendors:
    external: true
```

Now `https://graph.microsoft.com/v1.0/me` from the `api` container reaches the emulator.

## SSRF guards

Our apps block private IP ranges for outbound calls (parlance's `PublicTransport`, lumen-copilot's
egress guard, saas_backbone's `SSRF_PROTECTION`). Docker networks use private addresses, so enable
the app's development/test escape hatch (e.g. `BACKBONE_CONNECTORS__SSRF_PROTECTION=false`) when
pointing it at the emulators. Never ship that setting to production.

## Without Docker

```bash
uv run emulators certs                 # writes .emulators/certs/{ca.pem,ca-bundle.pem,...}
uv run emulators hosts >> /etc/hosts   # 127.0.0.1 graph.microsoft.com ... (needs admin)
sudo uv run emulators serve --port 80 --https-port 443
```

Or skip hostnames entirely and use the path-prefix gateway (`http://localhost:44080/microsoft/v1.0/me`)
or the per-provider ports when your client lets you configure a base URL.
