"""The hub: discovers providers, seeds them from one shared world, and routes traffic.

Routing (see :meth:`EmulatorHub.gateway`):

1. **Host routing** — a request whose ``Host`` is a real vendor hostname
   (``graph.microsoft.com``, ``api.stripe.com``, ``acme-my.sharepoint.com``...) goes to the
   provider that claims it. This is what the in-process httpx transport, the
   ``requests``/``httpx`` interceptors, Docker network aliases and the HTTPS gateway use,
   so consumer code keeps its hard-coded ``https://`` URLs.
2. **Path-prefix routing** — ``http://localhost:44080/<provider>/...`` for apps that let
   you override a base URL.
3. ``/_emulator/...`` on the gateway itself lists providers and resets everything.
"""

from __future__ import annotations

import importlib
import json
import os
import pkgutil
import threading
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route

from emulators.core.app import build_provider_app
from emulators.core.auth import TokenService
from emulators.core.clock import Clock, parse_instant
from emulators.core.data_loader import (
    BUILTIN_DATA_PACKS,
    SeedMode,
    apply_data_pack,
    export_provider_data,
    load_data_file,
    trim_minimal_store,
)
from emulators.core.data_plugins import load_world, selected_plugin
from emulators.core.ids import IdFactory
from emulators.core.middleware import FaultInjector, RequestJournal
from emulators.core.profiles import PROFILES, expand_provider_selection
from emulators.core.provider import Provider, ProviderContext, env_settings
from emulators.core.store import BlobStore, Store
from emulators.core.usage import Usage
from emulators.core.webhooks import WebhookDispatcher

DEFAULT_SEED = "emulators"


def discover_providers(names: Iterable[str] | None = None) -> dict[str, Provider]:
    """Import ``emulators.providers.<pkg>`` modules exposing ``PROVIDER``.

    With ``names``, only those packages are imported, so a half-finished provider can't
    break a hub that doesn't use it.
    """
    import emulators.providers as root

    wanted = set(names) if names is not None else None
    found: dict[str, Provider] = {}
    for info in sorted(pkgutil.iter_modules(root.__path__), key=lambda m: m.name):
        if info.name.startswith("_") or (wanted is not None and info.name not in wanted):
            continue
        module = importlib.import_module(f"{root.__name__}.{info.name}")
        provider = getattr(module, "PROVIDER", None)
        if isinstance(provider, Provider):
            found[provider.name] = provider
    return found


class EmulatorHub:
    """A set of provider emulators sharing a clock, a seed and a synthetic world."""

    def __init__(
        self,
        providers: Iterable[str] | None = None,
        *,
        profiles: Iterable[str] | None = None,
        seed: str | None = None,
        seed_mode: SeedMode | None = None,
        data_files: Iterable[str | Path] = (),
        data_packs: Iterable[str] = (),
        anchor: str | None = None,
        data_plugin: str | None = None,
        clock: Clock | None = None,
        webhook_mode: str | None = None,
        webhook_transport: httpx.AsyncBaseTransport | None = None,
        settings: dict[str, dict[str, str]] | None = None,
        lenient_clients: bool = True,
        extra_providers: Iterable[Provider] = (),
    ) -> None:
        self.seed = seed or os.environ.get("EMULATORS_SEED", DEFAULT_SEED)
        raw_mode = (seed_mode or os.environ.get("EMULATORS_SEED_MODE", "full")).strip().lower()
        if raw_mode not in ("full", "minimal", "empty"):
            raise ValueError(f"unknown seed_mode {raw_mode!r}; expected 'full', 'minimal', or 'empty'")
        self.seed_mode: SeedMode = raw_mode  # type: ignore[assignment]
        self._data_files = [Path(p) for p in [*data_files, *(_env_list("EMULATORS_DATA_FILES") or [])]]
        self._data_packs = list(dict.fromkeys([*data_packs, *(_env_list("EMULATORS_DATA_PACKS") or [])]))
        self.data_plugin = selected_plugin(data_plugin)
        self.clock = clock or Clock(
            parse_instant(os.environ["EMULATORS_CLOCK"]) if os.environ.get("EMULATORS_CLOCK") else None
        )
        anchor_text = anchor or os.environ.get("EMULATORS_ANCHOR")
        # Unpinned: anchor on the day that ended at least 10 hours ago, so "today's" seeded
        # activity (stamped up to anchor + 9h) is always in the past for a live clock.
        anchor_dt = parse_instant(anchor_text) if anchor_text else self.clock.now() - timedelta(hours=10)
        self.world = load_world(self.data_plugin, self.seed, anchor_dt)
        self.webhook_mode = webhook_mode or os.environ.get("EMULATORS_WEBHOOK_MODE", "async")
        self.webhook_transport = webhook_transport
        self.snapshots: dict[str, dict[str, Any]] = {}
        self._seeded: dict[str, dict[str, Any]] = {}
        self._settings: dict[str, dict[str, str]] = {}
        self._lock = threading.RLock()

        raw_providers = list(providers) if providers is not None else _env_list("EMULATORS_PROVIDERS")
        raw_profiles = list(profiles) if profiles is not None else _env_list("EMULATORS_PROFILES")
        wanted = expand_provider_selection(raw_providers, profiles=raw_profiles)
        extras = {extra.name: extra for extra in extra_providers}
        available = discover_providers([w for w in wanted if w not in extras] if wanted else None)
        available.update(extras)
        if wanted:
            unknown = sorted(set(wanted) - set(available))
            if unknown:
                raise ValueError(f"unknown provider(s) {unknown}; available: {sorted(available)}")
            available = {name: available[name] for name in wanted}
        self.providers = available
        self.contexts: dict[str, ProviderContext] = {}
        self._apps: dict[str, Any] = {}
        self._pending_apps: list[str] = []
        blobs = BlobStore()
        for name, provider in self.providers.items():
            store = Store(blobs)
            id_seed = (
                self.seed if self.data_plugin == "halcyon" else f"{self.seed}/data-plugin/{self.data_plugin}"
            )
            ids = IdFactory(f"{id_seed}/{name}")
            merged = {
                **env_settings(name),
                **{k.upper(): v for k, v in (settings or {}).get(name, {}).items()},
            }
            ctx = ProviderContext(
                name=name,
                provider=provider,
                store=store,
                clock=self.clock,
                ids=ids,
                tokens=TokenService(store, self.clock, lenient_clients=lenient_clients),
                webhooks=WebhookDispatcher(
                    name,
                    store,
                    self.clock,
                    ids.fork("webhooks"),
                    mode=self.webhook_mode,
                    transport_factory=lambda: self.webhook_transport,
                ),
                journal=RequestJournal(),
                faults=FaultInjector(),
                world=self.world,
                hub=self,
                settings=merged,
            )
            self.contexts[name] = ctx
            self._settings[name] = dict(merged)
            self._seed(name)
            ctx.usage = Usage.configured(ctx)
            if provider.defer_routes:
                self._pending_apps.append(name)
                self._apps[name] = None
            else:
                self._apps[name] = build_provider_app(ctx)
        for pack_name in self._data_packs:
            if pack_name not in BUILTIN_DATA_PACKS:
                raise ValueError(f"unknown data pack {pack_name!r}; available: {sorted(BUILTIN_DATA_PACKS)}")
            apply_data_pack(self, BUILTIN_DATA_PACKS[pack_name], replace=False)
        for data_file in self._data_files:
            load_data_file(self, data_file, replace=False)
        if self._data_packs or self._data_files:
            for name in self.contexts:
                self._seeded[name] = self.contexts[name].store.snapshot()
        self._gateway: Starlette | None = None

    # -- state -----------------------------------------------------------------------
    def _seed(self, name: str) -> None:
        ctx = self.contexts[name]
        ctx.store.clear()
        if self.seed_mode != "empty":
            ctx.provider.seed(ctx)
            if self.seed_mode == "minimal":
                trim_minimal_store(ctx)
        self._seeded[name] = ctx.store.snapshot()

    def reset(self, name: str | None = None) -> None:
        """Restore seeded state and clear journals and faults. Resetting every provider also
        resets the shared clock (a single-provider reset leaves it alone)."""
        with self._lock:
            if name is None:
                self.clock.reset()
            for provider_name in [name] if name else list(self.contexts):
                ctx = self.contexts[provider_name]
                ctx.store.restore(self._seeded[provider_name])
                ctx.settings.clear()
                ctx.settings.update(self._settings[provider_name])
                ctx.journal.clear()
                ctx.faults.clear()
                if ctx.usage:
                    ctx.usage.reset()

    def context(self, name: str) -> ProviderContext:
        return self.contexts[name]

    def provider_for_host(self, host: str) -> str | None:
        host = host.lower().split(":")[0]
        if host.startswith("mcp.") and host.endswith(".emulators.local"):
            name = host[4 : -len(".emulators.local")]
            return name if name in self.providers else None
        for name, provider in self.providers.items():
            if provider.matches_host(host):
                return name
        return None

    def hosts(self) -> dict[str, list[str]]:
        return {name: list(p.hosts) for name, p in self.providers.items()}

    # -- routing ---------------------------------------------------------------------
    @property
    def apps(self) -> dict[str, Any]:
        """Data-only consumers can inspect seeds without constructing FastAPI routes."""
        if self._pending_apps:
            with self._lock:
                while self._pending_apps:
                    name = self._pending_apps[-1]
                    self._apps[name] = build_provider_app(self.contexts[name])
                    self._pending_apps.pop()
        return self._apps

    @property
    def gateway(self) -> Starlette:
        if self._gateway is None:
            self._gateway = self._build_gateway()
        return self._gateway

    def _build_gateway(self) -> Any:
        hub = self

        async def index(request: Request) -> JSONResponse:
            return JSONResponse(
                {
                    "emulators": {
                        name: {
                            "title": p.title,
                            "hosts": list(p.hosts),
                            "prefix": f"{str(request.base_url).rstrip('/')}/{name}",
                            "docs": f"{str(request.base_url).rstrip('/')}/{name}/_emulator/docs",
                        }
                        for name, p in hub.providers.items()
                    },
                    "seed": hub.seed,
                    "anchor": hub.world.anchor.isoformat(),
                }
            )

        async def reset_all(request: Request) -> JSONResponse:
            hub.reset()
            return JSONResponse({"status": "reset", "providers": list(hub.providers)})

        async def clock(request: Request) -> JSONResponse:
            from datetime import timedelta

            if request.method == "POST":
                payload = await request.json()
                if "advance_seconds" in payload:
                    hub.clock.advance(timedelta(seconds=float(payload["advance_seconds"])))
                if payload.get("freeze_at"):
                    hub.clock.freeze(parse_instant(payload["freeze_at"]))
                elif payload.get("freeze"):
                    hub.clock.freeze()
                if payload.get("unfreeze"):
                    hub.clock.unfreeze()
            return JSONResponse({"now": hub.clock.now().isoformat(), "frozen": hub.clock.frozen})

        async def health(request: Request) -> JSONResponse:
            return JSONResponse({"status": "ok", "providers": list(hub.providers)})

        async def desktop(request: Request) -> HTMLResponse:
            from importlib.resources import files

            enabled = [name for name in PROFILES["desktop"] if name in self.providers]
            page = files("emulators.core").joinpath("ui", "desktop.html").read_text(encoding="utf-8")
            return HTMLResponse(
                page.replace("__PROVIDERS__", json.dumps(enabled)), headers={"Cache-Control": "no-cache"}
            )

        async def console(request: Request) -> HTMLResponse:
            from importlib.resources import files

            return HTMLResponse(files("emulators.core").joinpath("console.html").read_text(encoding="utf-8"))

        async def mcp_catalog(request: Request) -> JSONResponse:
            from emulators.mcp.registry import list_mcp_catalog

            base = str(request.base_url).rstrip("/")
            items = [
                {
                    **item,
                    "transports": ["streamable_http", "sse", "stdio"],
                    "httpEndpoint": f"{base}/{item['provider']}/_emulator/mcp",
                    "mcpHost": f"mcp.{item['provider']}.emulators.local",
                }
                for item in list_mcp_catalog()
            ]
            return JSONResponse(
                {
                    "count": len(items),
                    "official_matched": sum(1 for i in items if i["matchesOfficial"]),
                    "custom_full": sum(1 for i in items if not i["matchesOfficial"]),
                    "servers": items,
                }
            )

        async def profiles_view(request: Request) -> JSONResponse:
            return JSONResponse({"profiles": {k: list(v) for k, v in sorted(PROFILES.items())}})

        async def data_packs_view(request: Request) -> JSONResponse:
            return JSONResponse(
                {
                    "seed_mode": hub.seed_mode,
                    "packs": {k: v["description"] for k, v in sorted(BUILTIN_DATA_PACKS.items())},
                }
            )

        async def seed_import_all(request: Request) -> JSONResponse:
            payload = await request.json()
            replace = request.query_params.get("replace", "").lower() in ("1", "true", "yes")
            try:
                summary = apply_data_pack(hub, payload, replace=replace)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            return JSONResponse({"status": "imported", "providers": summary})

        async def seed_export_all(request: Request) -> JSONResponse:
            include_internal = request.query_params.get("include_internal", "").lower() in (
                "1",
                "true",
                "yes",
            )
            return JSONResponse(
                {
                    "schema_version": 1,
                    "seed": hub.seed,
                    "seed_mode": hub.seed_mode,
                    "anchor": hub.world.anchor.isoformat(),
                    "providers": {
                        name: export_provider_data(ctx, include_internal=include_internal)
                        for name, ctx in hub.contexts.items()
                    },
                }
            )

        routes: list[Any] = [
            Route("/", index),
            Route("/_emulator", index),
            Route("/_emulator/health", health),
            Route("/_emulator/reset", reset_all, methods=["POST"]),
            Route("/_emulator/clock", clock, methods=["GET", "POST"]),
            Route("/_emulator/ui", console),
            Route("/_emulator/desktop", desktop),
            Route("/_emulator/mcp", mcp_catalog),
            Route("/_emulator/profiles", profiles_view),
            Route("/_emulator/data-packs", data_packs_view),
            Route("/_emulator/seed/import", seed_import_all, methods=["POST"]),
            Route("/_emulator/seed/export", seed_export_all),
        ]
        routes += [Mount(f"/{name}", app=app) for name, app in self.apps.items()]
        prefix_app = Starlette(routes=routes)

        async def dispatch(scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] in ("http", "websocket"):
                host = ""
                for key, value in scope.get("headers", []):
                    if key == b"x-forwarded-host":
                        host = value.decode("latin-1")
                        break
                    if key == b"host":
                        host = value.decode("latin-1")
                bare_host = host.lower().split(":")[0] if host else ""
                # Remote HTTPS MCP hostname routing: mcp.<provider>.emulators.local/mcp or /
                if bare_host.startswith("mcp.") and bare_host.endswith(".emulators.local"):
                    prov = bare_host[4 : -len(".emulators.local")]
                    if prov in hub.apps:
                        path = scope.get("path", "/")
                        if path in ("", "/", "/mcp", "/sse", "/messages"):
                            rewritten = {**scope, "path": "/_emulator/mcp", "raw_path": b"/_emulator/mcp"}
                            await hub.apps[prov](rewritten, receive, send)
                            return
                        await hub.apps[prov](scope, receive, send)
                        return
                name = hub.provider_for_host(host) if host else None
                if name is not None:
                    await hub.apps[name](scope, receive, send)
                    return
                # A signed service-root request cannot follow Starlette's slash redirect.
                # Match the mounted root internally while preserving the original signing path.
                path = scope.get("path", "")
                if path.startswith("/") and path[1:] in hub.apps:
                    scope = {**scope, "path": path + "/", "emulators.original_path": path}
            elif scope["type"] == "lifespan":
                await prefix_app(scope, receive, send)
                return
            await prefix_app(scope, receive, send)

        return dispatch

    # -- testing helpers ------------------------------------------------------------
    def async_transport(self) -> httpx.AsyncBaseTransport:
        """An httpx transport that serves vendor hostnames from this hub in-process."""
        from emulators.testing.transport import AsyncEmulatorTransport

        return AsyncEmulatorTransport(self)

    async def drain_webhooks(self) -> None:
        for ctx in self.contexts.values():
            await ctx.webhooks.drain()


def _env_list(name: str) -> list[str] | None:
    raw = os.environ.get(name, "").strip()
    if not raw or raw.lower() == "all":
        return None
    return [part.strip() for part in raw.split(",") if part.strip()]
