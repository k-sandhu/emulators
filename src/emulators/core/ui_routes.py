"""Starlette routes serving the procedural Emulators Workbench UI and its introspection API."""

from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from emulators.core import introspect
from emulators.core.data_loader import BUILTIN_DATA_PACKS, apply_data_pack

if TYPE_CHECKING:
    from emulators.core.hub import EmulatorHub

_MEDIA_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}


def _int_param(request: Request, name: str, default: int, *, minimum: int = 0, maximum: int = 1000) -> int:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(minimum, min(val, maximum))


def _bool_param(request: Request, name: str) -> bool:
    return request.query_params.get(name, "").lower() in ("1", "true", "yes")


def ui_routes(hub: EmulatorHub) -> list[Route]:
    """Build all ``/_emulator/ui`` and ``/_emulator/ui/api/*`` routes for ``hub``."""
    ui_root = files("emulators.core").joinpath("ui")
    # Resolve only the flat set of packaged assets. Request data is a lookup
    # key, never a filesystem path on the host.
    assets = {
        item.name: item
        for item in ui_root.joinpath("assets").iterdir()
        if item.is_file()
        and not (isinstance(item, Path) and item.is_symlink())
        and Path(item.name).suffix in _MEDIA_TYPES
    }

    async def index_html(_request: Request) -> Response:
        content = ui_root.joinpath("index.html").read_text(encoding="utf-8")
        return HTMLResponse(content, headers={"Cache-Control": "no-cache"})

    async def desktop(_request: Request) -> Response:
        from emulators.core.profiles import PROFILES

        enabled = [name for name in PROFILES["desktop"] if name in hub.providers]
        page = ui_root.joinpath("desktop.html").read_text(encoding="utf-8")
        return HTMLResponse(
            page.replace("__PROVIDERS__", json.dumps(enabled)), headers={"Cache-Control": "no-cache"}
        )

    async def asset(request: Request) -> Response:
        target = assets.get(request.path_params.get("asset_path", ""))
        if target is None:
            return JSONResponse({"error": "asset not found"}, status_code=404)
        try:
            data = target.read_bytes()
        except OSError:
            return JSONResponse({"error": "asset not found"}, status_code=404)
        return Response(
            data,
            media_type=_MEDIA_TYPES[Path(target.name).suffix],
            headers={"Cache-Control": "no-cache"},
        )

    async def api_overview(request: Request) -> JSONResponse:
        base = str(request.base_url).rstrip("/")
        return JSONResponse(introspect.build_hub_overview(hub, base))

    async def api_world(request: Request) -> JSONResponse:
        section = request.query_params.get("section") or None
        q = request.query_params.get("q", "")
        offset = _int_param(request, "offset", 0, minimum=0, maximum=100_000)
        limit = _int_param(request, "limit", 100, minimum=1, maximum=300)
        try:
            return JSONResponse(
                introspect.browse_world(hub, section=section, q=q, offset=offset, limit=limit)
            )
        except KeyError:
            return JSONResponse({"error": f"unknown world section {section!r}"}, status_code=404)

    async def api_world_people(_request: Request) -> JSONResponse:
        return JSONResponse({"people": introspect.list_world_people(hub)})

    async def api_search(request: Request) -> JSONResponse:
        q = request.query_params.get("q", "")
        raw_provs = request.query_params.get("providers", "").strip()
        providers = [p.strip() for p in raw_provs.split(",") if p.strip()] if raw_provs else None
        include_internal = _bool_param(request, "include_internal")
        limit = _int_param(request, "limit", 8, minimum=1, maximum=50)
        return JSONResponse(
            introspect.search_hub(
                hub,
                q,
                providers=providers,
                include_internal=include_internal,
                limit_per_provider=limit,
            )
        )

    async def api_traffic(request: Request) -> JSONResponse:
        provider = request.query_params.get("provider") or None
        method = request.query_params.get("method") or None
        status_class = request.query_params.get("status_class") or None
        fault_only = _bool_param(request, "fault_only")
        q = request.query_params.get("q", "")
        limit = _int_param(request, "limit", 200, minimum=1, maximum=500)
        return JSONResponse(
            introspect.aggregate_traffic(
                hub,
                provider=provider,
                method=method,
                status_class=status_class,
                fault_only=fault_only,
                q=q,
                limit=limit,
            )
        )

    async def api_source(request: Request) -> JSONResponse:
        rel_file = request.query_params.get("file", "")
        line = _int_param(request, "line", 1, minimum=1, maximum=100_000)
        context = _int_param(request, "context", 40, minimum=10, maximum=120)
        if not rel_file:
            return JSONResponse({"error": "file query parameter is required"}, status_code=400)
        try:
            return JSONResponse(introspect.read_source_snippet(rel_file, line=line, context=context))
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)

    async def api_apply_pack(request: Request) -> JSONResponse:
        pack_name = request.path_params["pack_name"]
        if pack_name not in BUILTIN_DATA_PACKS:
            return JSONResponse({"error": f"unknown data pack {pack_name!r}"}, status_code=404)
        replace = _bool_param(request, "replace")
        summary = apply_data_pack(hub, BUILTIN_DATA_PACKS[pack_name], replace=replace)
        return JSONResponse({"status": "applied", "pack": pack_name, "providers": summary})

    async def api_blueprint(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        if name not in hub.contexts:
            return JSONResponse({"error": f"unknown provider {name!r}"}, status_code=404)
        base = str(request.base_url).rstrip("/")
        return JSONResponse(introspect.build_provider_blueprint(hub, name, base))

    async def api_collection(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        coll_name = request.path_params["collection"]
        if name not in hub.contexts:
            return JSONResponse({"error": f"unknown provider {name!r}"}, status_code=404)
        ctx = hub.contexts[name]
        q = request.query_params.get("q", "")
        sort = request.query_params.get("sort") or None
        direction = request.query_params.get("dir", "asc")
        offset = _int_param(request, "offset", 0, minimum=0, maximum=100_000)
        limit = _int_param(request, "limit", 100, minimum=1, maximum=500)
        filters: dict[str, str] = {}
        raw_filters = request.query_params.get("filters")
        if raw_filters:
            try:
                parsed = json.loads(raw_filters)
                if isinstance(parsed, dict):
                    filters = {str(k): str(v) for k, v in parsed.items()}
            except ValueError:
                return JSONResponse({"error": "invalid filters JSON"}, status_code=400)
        return JSONResponse(
            introspect.query_collection(
                ctx,
                coll_name,
                q=q,
                filters=filters,
                sort=sort,
                direction=direction,
                offset=offset,
                limit=limit,
            )
        )

    async def api_record(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        coll_name = request.path_params["collection"]
        if name not in hub.contexts:
            return JSONResponse({"error": f"unknown provider {name!r}"}, status_code=404)
        ctx = hub.contexts[name]
        if request.method == "GET":
            key = request.query_params.get("key")
            if not key:
                return JSONResponse({"error": "key query parameter is required"}, status_code=400)
            detail = introspect.get_record_detail(ctx, coll_name, key)
            if detail is None:
                return JSONResponse({"error": "record not found"}, status_code=404)
            return JSONResponse(detail)
        if request.method == "PUT":
            try:
                body: dict[str, Any] = await request.json()
            except ValueError:
                return JSONResponse({"error": "invalid JSON body"}, status_code=400)
            if not isinstance(body, dict):
                return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
            record = body.get("record") if "record" in body and isinstance(body["record"], dict) else body
            key = body.get("key") or request.query_params.get("key")
            return JSONResponse(introspect.upsert_record(ctx, coll_name, dict(record), key=key))
        if request.method == "DELETE":
            key = request.query_params.get("key")
            if not key:
                return JSONResponse({"error": "key query parameter is required"}, status_code=400)
            return JSONResponse({"deleted": introspect.delete_record(ctx, coll_name, key)})
        return JSONResponse({"error": "method not allowed"}, status_code=405)

    async def api_blob(request: Request) -> Response:
        name = request.path_params["name"]
        sha256 = request.path_params["sha256"]
        if name not in hub.contexts:
            return JSONResponse({"error": f"unknown provider {name!r}"}, status_code=404)
        ctx = hub.contexts[name]
        if not ctx.store.blobs.has(sha256):
            return JSONResponse({"error": "blob not found"}, status_code=404)
        data = ctx.store.blobs.get(sha256)
        media_type, _ = introspect.sniff_blob(data)
        headers: dict[str, str] = {"Cache-Control": "public, max-age=3600"}
        if _bool_param(request, "download"):
            headers["Content-Disposition"] = f'attachment; filename="{sha256[:12]}.bin"'
        return Response(data, media_type=media_type, headers=headers)

    async def api_playground(request: Request) -> JSONResponse:
        name = request.path_params["name"]
        if name not in hub.contexts:
            return JSONResponse({"error": f"unknown provider {name!r}"}, status_code=404)
        try:
            payload = await request.json()
        except ValueError:
            return JSONResponse({"error": "invalid JSON payload"}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "payload must be a JSON object"}, status_code=400)
        return JSONResponse(await introspect.run_playground_request(hub, name, payload))

    return [
        Route("/_emulator/desktop", desktop),
        Route("/_emulator/ui", index_html),
        Route("/_emulator/ui/", index_html),
        Route("/_emulator/ui/assets/{asset_path:path}", asset),
        Route("/_emulator/ui/api/overview", api_overview),
        Route("/_emulator/ui/api/world", api_world),
        Route("/_emulator/ui/api/world/people", api_world_people),
        Route("/_emulator/ui/api/search", api_search),
        Route("/_emulator/ui/api/traffic", api_traffic),
        Route("/_emulator/ui/api/source", api_source),
        Route("/_emulator/ui/api/data-packs/{pack_name}/apply", api_apply_pack, methods=["POST"]),
        Route("/_emulator/ui/api/providers/{name}/blueprint", api_blueprint),
        Route("/_emulator/ui/api/providers/{name}/collections/{collection}", api_collection),
        Route(
            "/_emulator/ui/api/providers/{name}/collections/{collection}/record",
            api_record,
            methods=["GET", "PUT", "DELETE"],
        ),
        Route("/_emulator/ui/api/providers/{name}/blobs/{sha256}", api_blob),
        Route("/_emulator/ui/api/providers/{name}/playground", api_playground, methods=["POST"]),
    ]
