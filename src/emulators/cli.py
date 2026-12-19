"""``emulators`` command line.

emulators serve                    # HTTP gateway :44080, HTTPS gateway :44443, per-provider ports
emulators serve --providers microsoft,zoom --no-provider-ports
emulators list                     # providers, ports and hostnames
emulators hosts --ip 127.0.0.1     # hosts-file lines for hostname routing
emulators certs --dir ./certs      # local CA + server certificate for the HTTPS gateway
emulators info stripe              # test credentials, actions, seeded collection sizes
emulators world people             # the synthetic organisation, for test authors
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

DEFAULT_PORT = 44080
DEFAULT_HTTPS_PORT = 44443


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    # Kubernetes service links can inject transport URLs into port variables.
    if not value or value.startswith(("tcp://", "udp://", "sctp://")):
        return default
    return int(value)


def _hub(args: argparse.Namespace) -> Any:
    from emulators.core.hub import EmulatorHub

    providers = [p.strip() for p in args.providers.split(",")] if getattr(args, "providers", None) else None
    profiles = [p.strip() for p in args.profile.split(",")] if getattr(args, "profile", None) else None
    data_files = list(getattr(args, "data", None) or [])
    data_packs = [p.strip() for p in args.data_pack.split(",")] if getattr(args, "data_pack", None) else []
    if getattr(args, "topology", None):
        from emulators.topologies import load

        providers = list(dict.fromkeys(binding.provider for binding in load(args.topology).providers))
    return EmulatorHub(
        providers=providers,
        profiles=profiles,
        seed=getattr(args, "seed", None),
        seed_mode=getattr(args, "seed_mode", None),
        data_files=data_files,
        data_packs=data_packs,
        anchor=getattr(args, "anchor", None),
        data_plugin=getattr(args, "data_plugin", None),
        webhook_mode=getattr(args, "webhook_mode", None),
    )


def cmd_topologies(args: argparse.Namespace) -> int:
    from emulators.topologies import installed, load

    if args.id:
        descriptor = asdict(load(args.id))
        if args.json:
            print(json.dumps(descriptor, indent=2, ensure_ascii=False))
        else:
            print(f"{descriptor['id']}: {descriptor['title']}")
            for binding in descriptor["providers"]:
                print(f"  {binding['role']}: {binding['provider']}")
            for edge in descriptor["edges"]:
                print(f"  {edge['source']} -> {edge['destination']}: {edge['trigger']} ({edge['contract']})")
    else:
        for name in installed():
            print(name)
    return 0


def _all_hosts(hub: Any) -> list[str]:
    vendor_hosts = {h for provider in hub.providers.values() for h in provider.hosts}
    mcp_hosts = {f"mcp.{name}.emulators.local" for name in hub.providers}
    return sorted(vendor_hosts | mcp_hosts)


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from emulators.core.tls import concrete_hosts, ensure_certs

    hub = _hub(args)

    terminals = {"3270": args.tn3270_port, "5250": args.tn5250_port}
    enabled = {mode: port for mode, port in terminals.items() if port is not None}
    if enabled and "lis" not in hub.providers:
        raise SystemExit(
            "Native terminals require the lis provider (use --providers lis or --profile desktop)"
        )
    ports = [port for port in enabled.values() if port != 0]
    if any(port < 1 or port > 65535 for port in ports) or len(ports) != len(set(ports)):
        raise SystemExit("Use distinct TCP ports from 1 to 65535 or 0 for automatic assignment")
    http_ports = {args.port, args.https_port}
    if args.provider_ports:
        http_ports.update(p.default_port for p in hub.providers.values())
    if http_ports.intersection(ports):
        raise SystemExit("Terminal ports must be distinct from the HTTP and HTTPS listeners")

    class Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):  # type: ignore[override]
            yield

    servers: list[Server] = []
    lines: list[str] = []

    def add(app: Any, port: int, label: str, **ssl: Any) -> None:
        config = uvicorn.Config(
            app,
            host=args.host,
            port=port,
            log_level=args.log_level,
            lifespan="off",
            access_log=args.access_log,
            proxy_headers=False,
            **ssl,
        )
        servers.append(Server(config))
        scheme = "https" if ssl else "http"
        lines.append(
            f"  {label:<22} {scheme}://{'localhost' if args.host in ('0.0.0.0', '::') else args.host}:{port}"
        )

    add(hub.gateway, args.port, "gateway (http)")
    if args.https_port:
        cert_dir = Path(args.certs_dir)
        paths = ensure_certs(cert_dir, [*_all_hosts(hub), *concrete_hosts(_all_hosts(hub))])
        add(
            hub.gateway,
            args.https_port,
            "gateway (https)",
            ssl_certfile=str(paths.server_cert),
            ssl_keyfile=str(paths.server_key),
        )
        lines.append(f"  {'CA bundle':<22} {paths.ca_bundle}")
    if args.provider_ports:
        for name, provider in hub.providers.items():
            if provider.default_port:
                add(hub.apps[name], provider.default_port, name)

    print(
        f"emulators — seed={hub.seed!r} anchor={hub.world.anchor.date()} providers={','.join(hub.providers)}"
    )
    print("\n".join(lines))
    host_display = "localhost" if args.host in ("0.0.0.0", "::") else args.host
    print(f"  {'workbench UI':<22} http://{host_display}:{args.port}/_emulator/ui")
    print("  control plane          GET /_emulator  ·  POST /_emulator/reset  ·  /<provider>/_emulator/docs")
    sys.stdout.flush()

    async def run() -> None:
        async with contextlib.AsyncExitStack() as stack:
            if enabled:
                from emulators.providers.lis.native import lis_terminal_server

                for mode, port in enabled.items():
                    bound = await stack.enter_async_context(lis_terminal_server(hub, mode, port=port))
                    print(f"  LIS TN{mode}             127.0.0.1:{bound}", flush=True)
            await asyncio.gather(*(s.serve() for s in servers))

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        for s in servers:
            s.should_exit = True
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    from emulators.core.hub import discover_providers
    from emulators.core.profiles import expand_provider_selection

    profiles = [p.strip() for p in args.profile.split(",")] if getattr(args, "profile", None) else None
    selected = expand_provider_selection(profiles=profiles)
    providers = discover_providers(selected)
    width = max((len(n) for n in providers), default=8)
    for name, provider in providers.items():
        print(f"{name:<{width}}  :{provider.default_port:<6} {provider.title}")
        print(f"{'':<{width}}          hosts: {', '.join(provider.hosts)}")
    return 0


def cmd_profiles(args: argparse.Namespace) -> int:
    from emulators.core.profiles import PROFILES

    for name, members in sorted(PROFILES.items()):
        print(f"@{name:<16} ({len(members):>2})  {', '.join(members)}")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from emulators.mcp.registry import list_mcp_catalog
    from emulators.mcp.stdio import run_stdio_sync

    if args.list or not args.provider:
        catalog = list_mcp_catalog()
        if args.json:
            print(json.dumps(catalog, indent=2))
            return 0
        width = max((len(c["provider"]) for c in catalog), default=10)
        for item in catalog:
            tag = "OFFICIAL-MATCH" if item["matchesOfficial"] else "CUSTOM-FULL   "
            print(f"{item['provider']:<{width}}  [{tag}]  tools={item['toolCount']:<3}  {item['serverName']}")
        return 0
    return run_stdio_sync(
        args.provider,
        seed=args.seed,
        anchor=args.anchor,
        user=args.user,
        remote_url=args.url,
    )


def cmd_data(args: argparse.Namespace) -> int:
    from emulators.core.data_loader import BUILTIN_DATA_PACKS, export_provider_data

    if args.data_cmd == "packs":
        for name, pack in sorted(BUILTIN_DATA_PACKS.items()):
            print(f"{name:<24} {pack['description']}")
        return 0
    hub = _hub(args)
    if args.data_cmd == "export":
        payload = {
            "schema_version": 1,
            "seed": hub.seed,
            "seed_mode": hub.seed_mode,
            "anchor": hub.world.anchor.isoformat(),
            "providers": {name: export_provider_data(ctx) for name, ctx in hub.contexts.items()},
        }
        text = json.dumps(payload, indent=2, default=str)
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
            print(f"Exported {len(hub.contexts)} provider(s) to {args.output}")
        else:
            print(text)
        return 0
    if args.data_cmd == "audit":
        rows = []
        for name, ctx in sorted(hub.contexts.items()):
            colls = {
                c: len(ctx.store.collection(c))
                for c in ctx.store.names()
                if not c.startswith("_") and len(ctx.store.collection(c))
            }
            total = sum(colls.values())
            rows.append({"provider": name, "total_records": total, "collections": colls})
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                summary = ", ".join(f"{k}={v}" for k, v in list(r["collections"].items())[:6])
                print(f"{r['provider']:<16} total={r['total_records']:<5}  {summary}")
        return 0
    return 0


def cmd_subset(args: argparse.Namespace) -> int:
    from emulators.core.subset import build_subset_package

    providers = [p.strip() for p in args.providers.split(",")] if args.providers else None
    profiles = [p.strip() for p in args.profile.split(",")] if args.profile else None
    result = build_subset_package(
        providers=providers,
        profiles=profiles,
        output_dir=args.output,
        package_name=args.name,
        include_mcp=not args.no_mcp,
    )
    print(json.dumps(result, indent=2))
    return 0


def cmd_hosts(args: argparse.Namespace) -> int:
    from emulators.core.hub import discover_providers
    from emulators.core.tls import concrete_hosts

    hosts = concrete_hosts(sorted({h for p in discover_providers().values() for h in p.hosts}))
    print("# emulators — add to /etc/hosts or C:\\Windows\\System32\\drivers\\etc\\hosts")
    for host in hosts:
        print(f"{args.ip}\t{host}")
    return 0


def cmd_certs(args: argparse.Namespace) -> int:
    from emulators.core.hub import discover_providers
    from emulators.core.tls import concrete_hosts, ensure_certs

    patterns = sorted({h for p in discover_providers().values() for h in p.hosts})
    paths = ensure_certs(Path(args.dir), [*patterns, *concrete_hosts(patterns)])
    print(f"CA certificate     {paths.ca_cert}")
    print(f"server certificate {paths.server_cert}")
    print(f"CA bundle          {paths.ca_bundle}   (system roots + emulator CA)")
    print("\nTrust it in clients, e.g.:")
    print(f"  export SSL_CERT_FILE={paths.ca_bundle}")
    print(f"  export REQUESTS_CA_BUNDLE={paths.ca_bundle}")
    print(f"  export NODE_EXTRA_CA_CERTS={paths.ca_cert}")
    return 0


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return {k: _jsonable(v) for k, v in asdict(value).items()}  # type: ignore[arg-type]
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def cmd_info(args: argparse.Namespace) -> int:
    hub = _hub(
        argparse.Namespace(
            providers=args.provider, seed=None, anchor=None, webhook_mode=None, data_plugin=args.data_plugin
        )
    )
    info = {name: ctx.provider.info(ctx) for name, ctx in hub.contexts.items()}
    print(json.dumps(info, indent=2, default=str))
    return 0


def cmd_world(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from emulators.core.clock import parse_instant
    from emulators.core.data_plugins import load_world, selected_plugin

    anchor = parse_instant(args.anchor) if args.anchor else datetime.now(UTC)
    world = load_world(
        selected_plugin(args.data_plugin), args.seed or os.environ.get("EMULATORS_SEED", "emulators"), anchor
    )
    section = args.section
    if section is None:
        print(f"{world.org.name} ({world.org.domain}) — seed {world.seed!r}, anchor {world.anchor.date()}")
        for name in (
            "people",
            "groups",
            "teams",
            "clients",
            "vendors",
            "engagements",
            "spaces",
            "documents",
            "meetings",
            "email_threads",
            "invoices",
            "bills",
            "deals",
            "leads",
            "conversations",
        ):
            print(f"  {name:<14} {len(getattr(world, name))}")
        print("\nids: " + json.dumps(_jsonable(world.org), indent=2))
        return 0
    items = getattr(world, section, None)
    if items is None:
        print(f"unknown section {section!r}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(_jsonable(items), indent=2, default=str))
    elif section == "people":
        for p in items:
            kind = "external" if p.is_external else ("departed" if not p.active else p.department_id)
            print(f"{p.id:<8} {p.display_name:<24} {p.email:<46} {p.job_title:<40} {kind}")
    else:
        for item in items:
            label = (
                getattr(item, "name", None) or getattr(item, "title", None) or getattr(item, "subject", "")
            )
            print(f"{item.id:<12} {label}")
    return 0


def cmd_data_plugins(args: argparse.Namespace) -> int:
    from emulators.core.data_plugins import list_data_plugins

    for name in list_data_plugins():
        print(name)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="emulators", description="High-fidelity SaaS API emulators.")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the emulators")
    selection = serve.add_mutually_exclusive_group()
    selection.add_argument(
        "--providers",
        default=None,
        help="comma-separated provider names or @profile tokens (default: EMULATORS_PROVIDERS or all)",
    )
    selection.add_argument("--topology", default=None, help="installed topology id")
    selection.add_argument(
        "--profile",
        default=None,
        help="comma-separated profile names (e.g. logistics,storage,healthcare)",
    )
    serve.add_argument(
        "--seed-mode",
        choices=["full", "minimal", "empty"],
        default=os.environ.get("EMULATORS_SEED_MODE", "full"),
        help="initial data volume: full (default), minimal, or empty",
    )
    serve.add_argument(
        "--data",
        action="append",
        default=[],
        help="JSON data-pack file to overlay on startup (repeatable)",
    )
    serve.add_argument(
        "--data-pack",
        default=os.environ.get("EMULATORS_DATA_PACKS"),
        help="comma-separated built-in optional data packs",
    )
    serve.add_argument("--host", default=os.environ.get("EMULATORS_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=_env_int("EMULATORS_PORT", DEFAULT_PORT))
    serve.add_argument(
        "--https-port",
        type=int,
        default=_env_int("EMULATORS_HTTPS_PORT", DEFAULT_HTTPS_PORT),
        help="0 disables the HTTPS gateway",
    )
    serve.add_argument("--no-https", dest="https_port", action="store_const", const=0)
    serve.add_argument(
        "--provider-ports",
        dest="provider_ports",
        action="store_true",
        default=os.environ.get("EMULATORS_PROVIDER_PORTS", "1") != "0",
    )
    serve.add_argument("--no-provider-ports", dest="provider_ports", action="store_false")
    for mode in ("3270", "5250"):
        serve.add_argument(
            f"--tn{mode}-port",
            type=int,
            metavar="PORT",
            help=f"Enable the native LIS TN{mode} listener on loopback (0 picks a free port)",
        )
    serve.add_argument("--certs-dir", default=os.environ.get("EMULATORS_CERTS_DIR", ".emulators/certs"))
    serve.add_argument("--seed", default=None)
    serve.add_argument("--anchor", default=None, help="world anchor date, e.g. 2026-10-01")
    serve.add_argument("--data-plugin", default=None, help="installed synthetic data pack (default: halcyon)")
    serve.add_argument("--webhook-mode", choices=["async", "sync", "manual"], default=None)
    serve.add_argument("--log-level", default=os.environ.get("EMULATORS_LOG_LEVEL", "warning"))
    serve.add_argument("--access-log", action="store_true")
    serve.set_defaults(func=cmd_serve)

    lst = sub.add_parser("list", help="list providers")
    lst.add_argument("--profile", default=None, help="filter by profile name(s)")
    lst.set_defaults(func=cmd_list)
    sub.add_parser("profiles", help="list named provider subset profiles").set_defaults(func=cmd_profiles)
    sub.add_parser("data-plugins", help="list installed data packs").set_defaults(func=cmd_data_plugins)

    mcp_p = sub.add_parser("mcp", help="run a provider MCP stdio server or list MCP servers")
    mcp_p.add_argument("provider", nargs="?", default=None)
    mcp_p.add_argument("--list", action="store_true", help="list all registered MCP servers")
    mcp_p.add_argument("--json", action="store_true")
    mcp_p.add_argument("--seed", default=None)
    mcp_p.add_argument("--anchor", default=os.environ.get("EMULATORS_ANCHOR"))
    mcp_p.add_argument("--user", default=None, help="optional delegated world user id/email")
    mcp_p.add_argument("--url", default=None, help="target an already-running emulator gateway URL")
    mcp_p.set_defaults(func=cmd_mcp)

    data_p = sub.add_parser("data", help="inspect, export, and audit emulator seed data")
    data_sub = data_p.add_subparsers(dest="data_cmd", required=True)
    data_sub.add_parser("packs", help="list built-in optional data packs").set_defaults(func=cmd_data)
    data_exp = data_sub.add_parser("export", help="export seeded state as a portable JSON data pack")
    data_exp.add_argument("--providers", default=None)
    data_exp.add_argument("--profile", default=None)
    data_exp.add_argument("--seed", default=None)
    data_exp.add_argument("--seed-mode", choices=["full", "minimal", "empty"], default="full")
    data_exp.add_argument("--anchor", default=os.environ.get("EMULATORS_ANCHOR"))
    data_exp.add_argument("--output", "-o", default=None)
    data_exp.set_defaults(func=cmd_data)
    data_aud = data_sub.add_parser("audit", help="audit seeded collection sizes per provider")
    data_aud.add_argument("--providers", default=None)
    data_aud.add_argument("--profile", default=None)
    data_aud.add_argument("--seed", default=None)
    data_aud.add_argument("--seed-mode", choices=["full", "minimal", "empty"], default="full")
    data_aud.add_argument("--anchor", default=os.environ.get("EMULATORS_ANCHOR"))
    data_aud.add_argument("--json", action="store_true")
    data_aud.set_defaults(func=cmd_data)

    sub_p = sub.add_parser("subset", help="build a standalone installable package with only chosen providers")
    sub_p.add_argument("--providers", default=None, help="comma-separated provider names or @profiles")
    sub_p.add_argument("--profile", default=None, help="comma-separated profile names")
    sub_p.add_argument("--output", "-o", required=True, help="output directory for the subset package")
    sub_p.add_argument("--name", default="emulators", help="distribution name in generated pyproject.toml")
    sub_p.add_argument("--no-mcp", action="store_true", help="omit MCP server modules from subset package")
    sub_p.set_defaults(func=cmd_subset)
    topologies = sub.add_parser("topologies", help="list or inspect installed topology descriptors")
    topologies.add_argument("id", nargs="?")
    topologies.add_argument("--json", action="store_true")
    topologies.set_defaults(func=cmd_topologies)

    hosts = sub.add_parser("hosts", help="print hosts-file lines")
    hosts.add_argument("--ip", default="127.0.0.1")
    hosts.set_defaults(func=cmd_hosts)

    certs = sub.add_parser("certs", help="create the local CA and gateway certificate")
    certs.add_argument("--dir", default=os.environ.get("EMULATORS_CERTS_DIR", ".emulators/certs"))
    certs.set_defaults(func=cmd_certs)

    info = sub.add_parser("info", help="credentials, actions and seeded data per provider")
    info.add_argument("provider", nargs="?", default=None)
    info.add_argument("--data-plugin", default=None)
    info.set_defaults(func=cmd_info)

    world = sub.add_parser("world", help="inspect the synthetic organisation")
    world.add_argument("section", nargs="?", default=None, help="people, clients, meetings, documents, ...")
    world.add_argument("--json", action="store_true")
    world.add_argument("--seed", default=None)
    world.add_argument("--anchor", default=os.environ.get("EMULATORS_ANCHOR"))
    world.add_argument("--data-plugin", default=None)
    world.set_defaults(func=cmd_world)
    return parser


def main(argv: list[str] | None = None) -> int:
    from emulators.core.data_plugins import DataPluginError
    from emulators.topologies import TopologyError

    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (DataPluginError, TopologyError) as exc:
        print(f"emulators: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
