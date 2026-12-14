"""Builds the FastAPI app for one provider: vendor routes + the ``/_emulator`` control plane.

Control plane (same on every provider, also reachable through the gateway at
``/_emulator/<provider>/...``):

=========================================  ==================================================
``GET  /_emulator/health``                 liveness
``GET  /_emulator/info``                   hosts, test credentials, actions, collection sizes
``POST /_emulator/reset``                  restore the seeded state (fast, snapshot based)
``GET  /_emulator/state``                  collection names and sizes
``GET  /_emulator/state/{collection}``     dump records (``?id=`` for one)
``PUT  /_emulator/state/{collection}``     upsert a record (test setup)
``DELETE /_emulator/state/{collection}/{id}``
``POST /_emulator/snapshots``              save state under a name; ``POST .../{name}/restore``
``GET|DELETE /_emulator/requests``         request journal (``?method=&path=&since=``)
``GET|POST|DELETE /_emulator/faults``      fault injection rules
``POST /_emulator/tokens``                 mint an access token for a user or the app
``GET  /_emulator/webhooks``               delivery journal; ``POST .../flush`` in manual mode
``POST /_emulator/actions/{name}``         provider-specific simulations
``GET  /_emulator/docs``                   OpenAPI UI of everything the emulator implements
=========================================  ==================================================
"""

from __future__ import annotations

import asyncio
import inspect
import secrets
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Body, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from emulators.core.errors import EmulatorError
from emulators.core.middleware import EmulatorMiddleware, FaultRule
from emulators.core.provider import ProviderContext, remember_request
from emulators.core.usage import Usage


def _render_error(exc: EmulatorError) -> Response:
    if isinstance(exc.body, (bytes, str)):
        return Response(exc.body, status_code=exc.status, headers=exc.headers, media_type=exc.media_type)
    return JSONResponse(exc.body, status_code=exc.status, headers=exc.headers, media_type=exc.media_type)


def build_provider_app(ctx: ProviderContext) -> Any:
    provider = ctx.provider
    app = FastAPI(
        title=f"{provider.title} emulator",
        description=provider.description,
        docs_url="/_emulator/docs",
        openapi_url="/_emulator/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
    )
    app.state.ctx = ctx

    @app.exception_handler(EmulatorError)
    async def _emulator_error(_: Request, exc: EmulatorError) -> Response:
        return _render_error(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
        errors = exc.errors()
        first = errors[0] if errors else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p not in ("body", "query"))
        message = f"Invalid request: {where} {first.get('msg', '')}".strip()
        return JSONResponse(
            provider.error_body_for(request.scope, 400, "BadRequest", message),
            status_code=400,
            headers=provider.error_headers_for(request.scope, 400),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        scope = request.scope
        if exc.status_code == 404:
            body = provider.error_body_for(
                scope, 404, "NotFound", "Resource not found for the segment requested."
            )
        elif exc.status_code == 405:
            body = provider.error_body_for(
                scope, 405, "MethodNotAllowed", "The HTTP method is not allowed on this resource."
            )
        else:
            body = provider.error_body_for(scope, exc.status_code, "Error", str(exc.detail))
        headers = {
            **provider.error_headers_for(scope, exc.status_code),
            **(getattr(exc, "headers", None) or {}),
        }
        return JSONResponse(body, status_code=exc.status_code, headers=headers)

    @app.middleware("http")
    async def _remember(request: Request, call_next: Any) -> Response:
        remember_request(ctx, request)
        return await call_next(request)

    ctx.usage = Usage.configured(ctx)
    app.include_router(admin_router(ctx))
    provider.build(app, ctx)
    app.add_middleware(
        EmulatorMiddleware,
        provider=ctx.name,
        journal=ctx.journal,
        faults=ctx.faults,
        clock=ctx.clock,
        fault_response=provider.fault_response,
        usage_check=ctx.usage.check if ctx.usage else None,
    )
    return app


def admin_router(ctx: ProviderContext) -> APIRouter:
    router = APIRouter(prefix="/_emulator", tags=["emulator control plane"])

    @router.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "provider": ctx.name, "time": ctx.clock.now().isoformat()}

    @router.get("/info")
    async def info() -> dict[str, Any]:
        return ctx.provider.info(ctx)

    @router.post("/reset")
    async def reset() -> dict[str, Any]:
        ctx.hub.reset(ctx.name)
        return {"status": "reset", "provider": ctx.name}

    @router.get("/state")
    async def state() -> dict[str, Any]:
        return {name: len(ctx.store.collection(name)) for name in ctx.store.names()}

    @router.get("/state/{collection}")
    async def dump(collection: str, id: str | None = None, limit: int = 1000) -> Any:
        coll = ctx.store.collection(collection)
        if id is not None:
            record = coll.get(id)
            if record is None:
                raise HTTPException(404)
            return record
        return {"collection": collection, "count": len(coll), "records": coll.values()[:limit]}

    @router.put("/state/{collection}")
    async def upsert(collection: str, record: dict[str, Any] = Body(...)) -> Any:
        if "id" not in record:
            raise EmulatorError(400, {"error": "record needs an 'id'"})
        return ctx.store.collection(collection).put(record)

    @router.delete("/state/{collection}/{record_id}")
    async def delete(collection: str, record_id: str) -> dict[str, Any]:
        return {"deleted": ctx.store.collection(collection).delete(record_id) is not None}

    @router.post("/snapshots")
    async def save_snapshot(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        name = payload.get("name") or f"snap-{len(ctx.hub.snapshots.get(ctx.name, {})) + 1}"
        ctx.hub.snapshots.setdefault(ctx.name, {})[name] = ctx.store.snapshot()
        return {"name": name}

    @router.post("/snapshots/{name}/restore")
    async def restore_snapshot(name: str) -> dict[str, Any]:
        snap = ctx.hub.snapshots.get(ctx.name, {}).get(name)
        if snap is None:
            raise HTTPException(404)
        ctx.store.restore(snap)
        return {"restored": name}

    @router.get("/requests")
    async def requests(
        method: str | None = None, path: str | None = None, since: int = 0, limit: int = 500
    ) -> dict[str, Any]:
        entries = ctx.journal.entries(method=method, path=path, since=since, limit=limit)
        return {"count": len(entries), "requests": entries}

    @router.delete("/requests")
    async def clear_requests() -> dict[str, Any]:
        ctx.journal.clear()
        return {"cleared": True}

    @router.get("/faults")
    async def faults() -> dict[str, Any]:
        return {"faults": ctx.faults.list()}

    @router.post("/faults")
    async def add_fault(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        allowed = set(inspect.signature(FaultRule).parameters) - {"id", "hits"}
        rule = ctx.faults.add(FaultRule(**{k: v for k, v in payload.items() if k in allowed}))
        return {"id": rule.id}

    @router.delete("/faults")
    async def clear_faults() -> dict[str, Any]:
        ctx.faults.clear()
        return {"cleared": True}

    @router.delete("/faults/{fault_id}")
    async def remove_fault(fault_id: str) -> dict[str, Any]:
        return {"removed": ctx.faults.remove(fault_id)}

    @router.post("/tokens")
    async def mint_token(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        """Mint an access token without an OAuth dance.

        ``{"user": "<id|email>", "scopes": [...], "client_id": "...", "app_only": false,
        "expires_in": 3600}`` — providers may override via a ``mint_token`` action.
        """
        handler = ctx.provider.actions.get("mint_token")
        if handler is not None:
            result = handler(ctx, payload)
            return await result if inspect.isawaitable(result) else result
        user = payload.get("user")
        grant = ctx.tokens.issue_access(
            client_id=payload.get("client_id", "emulator-client"),
            user_id=user,
            scopes=payload.get("scopes", []),
            ttl=timedelta(seconds=int(payload.get("expires_in", 3600))),
            app_only=bool(payload.get("app_only", user is None)),
        )
        return {
            "access_token": grant.token,
            "token_type": "Bearer",
            "expires_in": int(payload.get("expires_in", 3600)),
        }

    @router.get("/webhooks")
    async def webhooks(event_type: str | None = None, status: str | None = None) -> dict[str, Any]:
        records = [
            r
            for r in ctx.webhooks.deliveries
            if (event_type is None or r["event_type"] == event_type)
            and (status is None or r["status"] == status)
        ]
        return {"count": len(records), "deliveries": records}

    @router.post("/webhooks/flush")
    async def flush() -> dict[str, Any]:
        flushed = await ctx.webhooks.flush()
        await ctx.webhooks.drain()
        return {"flushed": len(flushed)}

    @router.delete("/webhooks")
    async def clear_webhooks() -> dict[str, Any]:
        ctx.webhooks.deliveries.clear()
        return {"cleared": True}

    @router.get("/actions")
    async def list_actions() -> dict[str, Any]:
        return {
            name: (inspect.getdoc(fn) or "").split("\n\n")[0]
            for name, fn in sorted(ctx.provider.actions.items())
        }

    @router.post("/actions/{name}")
    async def run_action(name: str, payload: dict[str, Any] = Body(default={})) -> Any:
        handler = ctx.provider.actions.get(name)
        if handler is None:
            raise EmulatorError(
                404, {"error": f"unknown action '{name}'", "actions": sorted(ctx.provider.actions)}
            )
        result = handler(ctx, payload)
        if inspect.isawaitable(result):
            result = await result
        return result

    @router.post("/seed/import")
    async def seed_import(payload: dict[str, Any] = Body(...), replace: bool = False) -> dict[str, Any]:
        """Import or overlay custom JSON records into this provider's store."""
        from emulators.core.data_loader import import_provider_data

        try:
            return import_provider_data(ctx, payload, replace=replace)
        except ValueError as exc:
            raise EmulatorError(400, {"error": str(exc)}) from exc

    @router.get("/seed/export")
    async def seed_export(include_internal: bool = False) -> dict[str, Any]:
        """Export this provider's current state as a reusable JSON data pack."""
        from emulators.core.data_loader import export_provider_data

        return export_provider_data(ctx, include_internal=include_internal)

    # A legacy SSE session is local to this provider app and bound to its opening identity.
    streams: dict[str, tuple[str | None, asyncio.Queue[str | None]]] = {}

    def _resolve_mcp_user(request: Request) -> str | None:
        from urllib.parse import urlsplit

        from emulators.core.auth import bearer_token
        from emulators.core.provider import external_base

        origin = request.headers.get("origin")
        base = urlsplit(external_base(request))
        if origin is not None and origin != f"{base.scheme}://{base.netloc}":
            raise EmulatorError(403, {"error": "invalid_origin"})
        explicit = request.headers.get("x-emulator-user")
        if "authorization" not in request.headers:
            return explicit or None
        token = bearer_token(request)
        grant = ctx.tokens.resolve(token)
        if grant is None or len(request.headers.getlist("authorization")) != 1:
            raise EmulatorError(
                401, {"error": "invalid_token"}, headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}
            )
        if explicit and explicit != grant.user_id:
            raise EmulatorError(403, {"error": "identity_mismatch"})
        return grant.user_id

    @router.get("/mcp")
    async def mcp_info(request: Request) -> Response:
        """Describe this provider's MCP server, or open an SSE endpoint event for SSE MCP clients."""
        user = _resolve_mcp_user(request)

        from emulators.core.provider import external_base
        from emulators.mcp.registry import get_mcp_spec

        spec = get_mcp_spec(ctx.name)
        if spec is None:
            return JSONResponse({"available": False, "provider": ctx.name}, status_code=404)
        accept = request.headers.get("accept", "")
        if "text/event-stream" in accept:
            if "mcp-session-id" in request.headers or "mcp-protocol-version" in request.headers:
                # Streamable HTTP responses are delivered on POST, no server-initiated events.
                return Response(status_code=405, headers={"Allow": "POST, DELETE"})
            session_id = secrets.token_hex(24)
            endpoint = f"{external_base(request)}/_emulator/mcp?session_id={session_id}"
            queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=64)

            async def events() -> AsyncIterator[str]:
                streams[session_id] = (user, queue)
                try:
                    yield f"event: endpoint\ndata: {endpoint}\n\n"
                    while (message := await queue.get()) is not None:
                        yield message
                finally:
                    streams.pop(session_id, None)

            return StreamingResponse(
                events(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        return JSONResponse(
            {
                "available": True,
                "transports": ["streamable_http", "sse", "stdio"],
                "endpoint": f"{external_base(request)}/_emulator/mcp",
                **spec.metadata(),
                "tools": [t.name for t in spec.tools],
            }
        )

    @router.delete("/mcp")
    async def mcp_close_session(request: Request) -> Response:
        """Terminate a Streamable HTTP MCP session (RFC/MCP 2025-03-26)."""
        user = _resolve_mcp_user(request)
        if session_id := request.query_params.get("session_id"):
            if session_id not in streams or streams[session_id][0] != user:
                return Response(status_code=404)
            _, queue = streams.pop(session_id)
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
        return Response(status_code=204)

    @router.post("/mcp")
    async def mcp_rpc(request: Request) -> Response:
        """Streamable HTTP (JSON or SSE-framed) JSON-RPC 2.0 endpoint for this provider's MCP server."""
        import json

        from emulators.core.auth import bearer_token
        from emulators.mcp.registry import build_mcp_server

        user = _resolve_mcp_user(request)
        queue = None
        if "session_id" in request.query_params:
            stream = streams.get(request.query_params["session_id"])
            if stream is None or stream[0] != user:
                return Response(status_code=404)
            queue = stream[1]
            if queue.full():
                return Response(status_code=503)

        try:
            body = await request.json()
        except ValueError:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error."}},
                status_code=400,
            )
        session_id = request.headers.get("mcp-session-id") or secrets.token_hex(24)
        wants_sse = "text/event-stream" in request.headers.get("accept", "") and (
            "application/json" not in request.headers.get("accept", "")
            or request.query_params.get("stream") in ("1", "true")
        )
        try:
            server = build_mcp_server(ctx.name, ctx.hub, ctx, user=user)
            server.call_ctx.access_token = bearer_token(request)
        except KeyError as exc:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32601, "message": str(exc)}},
                status_code=404,
            )
        headers = {"Mcp-Session-Id": session_id, "MCP-Protocol-Version": "2025-03-26"}
        try:
            reply = await server.handle_payload(body)
            if reply is None:
                return Response(status_code=202, headers=headers)
            if queue is not None or wants_sse:
                replies = reply if isinstance(reply, list) else [reply]
                frames = "".join(f"event: message\ndata: {json.dumps(r)}\n\n" for r in replies)
                if queue is not None:
                    if queue.full():
                        return Response(status_code=503)
                    queue.put_nowait(frames)
                    return Response(status_code=202)
                return Response(content=frames, media_type="text/event-stream", headers=headers)
            return JSONResponse(reply, headers=headers)
        finally:
            await server.aclose()

    return router
