"""Generate a Compose stack with only the requested providers, aliases, and listeners."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from emulators.core.hub import discover_providers
from emulators.core.tls import concrete_hosts

ROOT = Path(__file__).resolve().parents[1]
MCP_ROOT = ROOT / "docker" / "mcp"


def names(value: str) -> list[str]:
    """Reject empty selections rather than accidentally starting every provider."""
    result = list(dict.fromkeys(part.strip() for part in value.split(",")))
    if not result or any(not part for part in result):
        raise argparse.ArgumentTypeError("provide a comma-separated list without empty names")
    return result


def compose(
    selected: list[str] | None = None,
    *,
    publish: str = "gateway",
    https: bool = True,
    mcp: list[str] | None = None,
) -> dict[str, Any]:
    """Keep selection identical across imports, listeners, DNS aliases, and MCP sidecars."""
    mcp = mcp or []
    catalog = json.loads((MCP_ROOT / "servers.json").read_text(encoding="utf-8"))
    unsupported = sorted(set(mcp) - set(catalog))
    if unsupported:
        raise ValueError(f"No pinned local MCP server for: {', '.join(unsupported)}")
    if mcp and not https:
        raise ValueError("MCP sidecars require HTTPS for unchanged vendor API URLs")
    if publish not in {"gateway", "providers", "none"}:
        raise ValueError(f"Unknown publishing mode: {publish}")
    wanted = list(dict.fromkeys([*(selected or []), *mcp])) if selected is not None or mcp else None
    if wanted == []:
        raise ValueError("Select at least one provider")
    providers = discover_providers(wanted)
    unknown = sorted(set(wanted or []) - set(providers))
    if unknown:
        raise ValueError(f"Unknown providers: {', '.join(unknown)}")
    vendor_hosts = {host for provider in providers.values() for host in provider.hosts}
    mcp_hosts = {f"mcp.{name}.emulators.local" for name in providers}
    aliases = concrete_hosts(sorted(vendor_hosts | mcp_hosts))
    environment = {
        "EMULATORS_PORT": "80",
        "EMULATORS_HTTPS_PORT": "443" if https else "0",
        "EMULATORS_PROVIDER_PORTS": "1" if publish == "providers" else "0",
        "EMULATORS_PROVIDERS": ",".join(providers) if wanted else "${EMULATORS_PROVIDERS:-}",
        "EMULATORS_ANCHOR": "${EMULATORS_ANCHOR:-}",
        "EMULATORS_SEED": "${EMULATORS_SEED:-emulators}",
        "EMULATORS_WEBHOOK_MODE": "${EMULATORS_WEBHOOK_MODE:-async}",
    }
    service: dict[str, Any] = {
        "build": {"context": str(ROOT)},
        "image": "emulators:local",
        "command": ["serve", "--provider-ports" if publish == "providers" else "--no-provider-ports"],
        "environment": environment,
        "sysctls": {"net.ipv4.ip_unprivileged_port_start": 0},
        "healthcheck": {
            "test": [
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request.urlopen('http://127.0.0.1:80/_emulator/health', timeout=3)",
            ],
            "interval": "10s",
            "timeout": "3s",
            "retries": 10,
            "start_period": "20s",
        },
        "networks": {"vendors": {"aliases": aliases}},
    }
    if publish != "none":
        service["ports"] = ["127.0.0.1:${EMULATORS_HTTP_HOST_PORT:-44080}:80"]
        if https:
            service["ports"].append("127.0.0.1:${EMULATORS_HTTPS_HOST_PORT:-44443}:443")
        if publish == "providers":
            service["ports"].extend(
                f"127.0.0.1:{port}:{port}"
                for port in sorted(p.default_port for p in providers.values() if p.default_port)
            )
    result: dict[str, Any] = {
        "name": "emulators",
        "services": {"emulators": service},
        "networks": {"vendors": {"name": "${EMULATORS_NETWORK:-emulators-vendors}"}},
    }
    if https:
        service["volumes"] = ["certs:/certs"]
        result["volumes"] = {"certs": {"name": "${EMULATORS_CERTS_VOLUME:-emulators-certs}"}}
    if mcp:
        result["networks"]["vendors"]["internal"] = True
        result["networks"]["vendors"]["name"] = "${EMULATORS_NETWORK:-emulators-vendors-mcp}"
    for name in mcp:
        pin = catalog[name]
        result["services"][f"mcp-{name}"] = {
            "profiles": ["mcp"],
            "build": {"context": str(ROOT), "dockerfile": "Dockerfile.mcp", "args": {"MCP_PROVIDER": name}},
            "image": f"emulators-mcp-{name}:{pin['version']}",
            "environment": {"MCP_PROVIDER": name, "NODE_EXTRA_CA_CERTS": "/certs/ca.pem"},
            "depends_on": {"emulators": {"condition": "service_healthy"}},
            "volumes": ["certs:/certs:ro"],
            "networks": ["vendors"],
            "stdin_open": True,
            "init": True,
        }
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--providers", type=names, help="only import, seed, and advertise these providers")
    parser.add_argument("--publish", choices=["gateway", "providers", "none"], default="gateway")
    parser.add_argument("--http-only", action="store_true", help="skip TLS and certificate generation")
    parser.add_argument(
        "--mcp", type=names, default=[], help="pinned local MCP sidecars; selects their providers too"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "docker-compose.yml")
    parser.add_argument("--mcp-client-config", type=Path, help="also write a stdio MCP client JSON config")
    args = parser.parse_args(argv)
    try:
        config = compose(args.providers, publish=args.publish, https=not args.http_only, mcp=args.mcp)
    except ValueError as exc:
        parser.error(str(exc))
    if args.output.resolve() == ROOT / "docker-compose.yml":
        for service in config["services"].values():
            service["build"]["context"] = "."
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    if args.mcp_client_config:
        clients = {
            name: {
                "command": "docker",
                "args": [
                    "compose",
                    "-f",
                    str(args.output.resolve()),
                    "run",
                    "--rm",
                    "--no-deps",
                    "-T",
                    f"mcp-{name}",
                ],
            }
            for name in args.mcp
        }
        args.mcp_client_config.parent.mkdir(parents=True, exist_ok=True)
        args.mcp_client_config.write_text(
            json.dumps({"mcpServers": clients}, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
