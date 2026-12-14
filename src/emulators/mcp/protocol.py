"""MCP 2025-03-26 JSON-RPC 2.0 server runtime: tools, resources, prompts, and schema validation."""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import httpx

if TYPE_CHECKING:
    from emulators.core.hub import EmulatorHub
    from emulators.core.provider import ProviderContext

PROTOCOL_VERSION = "2025-03-26"
OfficialStatus = Literal["official-matched", "official-local-mirror", "custom-full"]

ToolHandler = Callable[["McpCallContext", dict[str, Any]], Awaitable[Any] | Any]
ResourceReader = Callable[["McpCallContext"], Awaitable[str | bytes] | str | bytes]
PromptRenderer = Callable[
    ["McpCallContext", dict[str, str]], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]
]


class McpError(Exception):
    """Structured JSON-RPC 2.0 error."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


@dataclass(slots=True)
class McpTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    annotations: dict[str, Any] | None = None
    execution: dict[str, Any] | None = None

    def to_wire(self) -> dict[str, Any]:
        schema = dict(self.input_schema)
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        entry: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": schema,
        }
        if self.annotations is not None:
            entry["annotations"] = self.annotations
        if self.execution is not None:
            entry["execution"] = self.execution
        return entry


@dataclass(slots=True)
class McpResource:
    uri: str
    name: str
    description: str
    mime_type: str = "application/json"
    reader: ResourceReader | None = None

    def to_wire(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


@dataclass(slots=True)
class McpPromptArgument:
    name: str
    description: str
    required: bool = False

    def to_wire(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "required": self.required}


@dataclass(slots=True)
class McpPrompt:
    name: str
    description: str
    arguments: list[McpPromptArgument] = field(default_factory=list)
    renderer: PromptRenderer | None = None

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "arguments": [a.to_wire() for a in self.arguments],
        }


@dataclass(slots=True)
class McpServerSpec:
    """Declarative specification for one provider's MCP server, with explicit official parity metadata."""

    provider: str
    server_name: str
    server_version: str
    matches_official: bool
    official_status: OfficialStatus
    official_reference: str | None
    official_notes: str
    tools: list[McpTool] = field(default_factory=list)
    resources: list[McpResource] = field(default_factory=list)
    prompts: list[McpPrompt] = field(default_factory=list)
    instructions: str = ""

    @property
    def verification_scope(self) -> str:
        """A catalog reference alone does not verify every hosted tool."""
        if not self.matches_official:
            return "custom"
        return (
            "pinned-tool-definitions"
            if self.official_status == "official-local-mirror"
            else "selected-operations"
        )

    def metadata(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "serverName": self.server_name,
            "serverVersion": self.server_version,
            "matchesOfficial": self.matches_official,
            "officialStatus": self.official_status,
            "verificationScope": self.verification_scope,
            "officialReference": self.official_reference,
            "officialNotes": self.official_notes,
            "toolCount": len(self.tools),
            "resourceCount": len(self.resources),
            "promptCount": len(self.prompts),
        }


class McpCallContext:
    """Runtime helper passed to MCP tool/resource handlers to call the provider's real HTTP API."""

    def __init__(
        self,
        hub: EmulatorHub,
        ctx: ProviderContext,
        *,
        user: str | None = None,
        remote_base_url: str | None = None,
    ) -> None:
        self.hub = hub
        self.ctx = ctx
        self.provider = ctx.name
        self.user = user
        self.remote_base_url = remote_base_url.rstrip("/") if remote_base_url else None
        self._client: httpx.AsyncClient | None = None
        self.access_token: str | None = None
        self._cached_tokens: dict[str, str] = {}

    async def client(self) -> httpx.AsyncClient:
        if self._client is None:
            if self.remote_base_url:
                self._client = httpx.AsyncClient(base_url=self.remote_base_url, timeout=30.0)
            else:
                self._client = httpx.AsyncClient(transport=self.hub.async_transport(), timeout=30.0)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def primary_host(self) -> str:
        for host in self.ctx.provider.hosts:
            if "*" not in host:
                return host
        return self.ctx.provider.hosts[0].replace("*", self.ctx.world.org.slug)

    def url(self, path: str, *, host: str | None = None) -> str:
        if path.startswith(("http://", "https://")):
            return path
        clean = path if path.startswith("/") else "/" + path
        if self.remote_base_url:
            return f"{self.remote_base_url}/{self.provider}{clean}"
        target_host = host or self.primary_host()
        return f"https://{target_host}{clean}"

    async def bearer_token(
        self,
        *,
        user: str | None = None,
        scopes: list[str] | None = None,
        app_only: bool | None = None,
        host: str | None = None,
    ) -> str:
        if self.access_token:
            # Keep the original scopes, lifetime and principal during nested requests.
            return self.access_token
        effective_user = user if user is not None else self.user
        effective_app_only = (effective_user is None) if app_only is None else app_only
        cache_key = f"{effective_user}|{effective_app_only}|{','.join(scopes or [])}|{host or ''}"
        if cache_key in self._cached_tokens:
            return self._cached_tokens[cache_key]
        payload: dict[str, Any] = {"app_only": effective_app_only}
        if effective_user is not None:
            payload["user"] = effective_user
        if scopes:
            payload["scopes"] = scopes
        cli = await self.client()
        resp = await cli.post(self.url("/_emulator/tokens", host=host), json=payload)
        resp.raise_for_status()
        data = resp.json()
        tok = data.get("access_token") or data.get("token") or ""
        if tok:
            self._cached_tokens[cache_key] = tok
        return tok

    async def request(
        self,
        method: str,
        path: str,
        *,
        host: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        auth: tuple[str, str] | None = None,
        use_bearer: bool = False,
        user: str | None = None,
        scopes: list[str] | None = None,
        app_only: bool | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if use_bearer and "Authorization" not in req_headers and "authorization" not in req_headers:
            tok = await self.bearer_token(user=user, scopes=scopes, app_only=app_only, host=host)
            req_headers["Authorization"] = f"Bearer {tok}"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        cli = await self.client()
        return await cli.request(
            method.upper(),
            self.url(path, host=host),
            params=clean_params or None,
            json=json_body,
            data=data,
            content=content,
            headers=req_headers,
            auth=auth,
        )

    async def api_json(
        self,
        method: str,
        path: str,
        *,
        host: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        auth: tuple[str, str] | None = None,
        use_bearer: bool = False,
        user: str | None = None,
        scopes: list[str] | None = None,
        app_only: bool | None = None,
    ) -> Any:
        resp = await self.request(
            method,
            path,
            host=host,
            params=params,
            json_body=json_body,
            data=data,
            content=content,
            headers=headers,
            auth=auth,
            use_bearer=use_bearer,
            user=user,
            scopes=scopes,
            app_only=app_only,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} on {method.upper()} {path}: {resp.text[:600]}")
        if not resp.content:
            return {"ok": True, "status": resp.status_code}
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype:
            return resp.json()
        try:
            return resp.json()
        except ValueError:
            return {"status": resp.status_code, "content_type": ctype, "text": resp.text}


def _validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    from jsonschema import Draft202012Validator

    error = next(Draft202012Validator(schema).iter_errors(arguments), None)
    if error is not None:
        # A validation message may contain secrets from the rejected input.
        path = ".".join(map(str, error.absolute_path)) or "arguments"
        raise McpError(-32602, f"Invalid {path} ({error.validator}).")


def _encode_tool_result(value: Any) -> dict[str, Any]:
    if (
        isinstance(value, dict)
        and "content" in value
        and "isError" in value
        and isinstance(value["content"], list)
    ):
        return value
    if isinstance(value, str):
        text = value
    elif isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = json.dumps(value, indent=2, default=str, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": False}


class McpServer:
    """JSON-RPC 2.0 MCP 2025-03-26 request dispatcher bound to one :class:`McpServerSpec`."""

    def __init__(
        self,
        spec: McpServerSpec,
        hub: EmulatorHub,
        ctx: ProviderContext,
        *,
        user: str | None = None,
        remote_base_url: str | None = None,
    ) -> None:
        self.spec = spec
        self.call_ctx = McpCallContext(hub, ctx, user=user, remote_base_url=remote_base_url)
        self._tools = {t.name: t for t in spec.tools}
        self._resources = self._build_resources()
        self._prompts = {p.name: p for p in spec.prompts}

    def _build_resources(self) -> dict[str, McpResource]:
        provider = self.spec.provider
        defaults = [
            McpResource(
                uri=f"emulators://{provider}/info",
                name=f"{provider} emulator info",
                description="Hosts, credentials, seeded collection counts, and control-plane actions.",
                mime_type="application/json",
                reader=lambda c: json.dumps(c.ctx.provider.info(c.ctx), indent=2, default=str),
            ),
            McpResource(
                uri=f"emulators://{provider}/mcp-compatibility",
                name=f"{provider} MCP official parity metadata",
                description="Whether this MCP server matches an official vendor MCP server or is custom.",
                mime_type="application/json",
                reader=lambda _c: json.dumps(self.spec.metadata(), indent=2),
            ),
        ]
        all_res = {r.uri: r for r in defaults}
        for r in self.spec.resources:
            all_res[r.uri] = r
        return all_res

    async def aclose(self) -> None:
        await self.call_ctx.aclose()

    async def handle_payload(self, payload: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Both transports accept JSON-RPC batches and omit replies to notifications."""
        if not isinstance(payload, list) or not payload:
            return await self.handle_message(payload)
        replies = []
        for item in payload:
            reply = await self.handle_message(item)
            if reply is not None:
                replies.append(reply)
        return replies or None

    async def handle_message(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification; returns ``None`` for notifications."""
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request."},
            }
        method = payload.get("method")
        req_id = payload.get("id")
        is_notification = "id" not in payload
        if not isinstance(method, str):
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Missing method."},
            }
        params = payload.get("params", {})
        if not isinstance(params, dict):
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Params must be a JSON object."},
            }

        try:
            result = await self._dispatch(method, params)
        except McpError as exc:
            if is_notification:
                return None
            err: dict[str, Any] = {"code": exc.code, "message": exc.message}
            if exc.data is not None:
                err["data"] = exc.data
            return {"jsonrpc": "2.0", "id": req_id, "error": err}
        except Exception as exc:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    async def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize":
            out: dict[str, Any] = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {
                    "name": self.spec.server_name,
                    "version": self.spec.server_version,
                    "provider": self.spec.provider,
                    "matchesOfficial": self.spec.matches_official,
                    "officialStatus": self.spec.official_status,
                    "verificationScope": self.spec.verification_scope,
                    "officialReference": self.spec.official_reference,
                },
            }
            if self.spec.instructions:
                out["instructions"] = self.spec.instructions
            return out

        if method in ("notifications/initialized", "notifications/cancelled"):
            return {}

        if method == "ping":
            return {}

        if method == "tools/list":
            return {"tools": [t.to_wire() for t in self.spec.tools]}

        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or name not in self._tools:
                raise McpError(-32602, f"Unknown tool '{name}'.")
            if not isinstance(arguments, dict):
                raise McpError(-32602, "Tool arguments must be an object.")
            tool = self._tools[name]
            _validate_arguments(tool.input_schema, arguments)
            try:
                raw = tool.handler(self.call_ctx, arguments)
                if inspect.isawaitable(raw):
                    raw = await raw
                return _encode_tool_result(raw)
            except McpError:
                raise
            except Exception as exc:
                return {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                }

        if method == "resources/list":
            return {"resources": [r.to_wire() for r in self._resources.values()]}

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or uri not in self._resources:
                raise McpError(-32602, f"Unknown resource URI '{uri}'.")
            res = self._resources[uri]
            if res.reader is None:
                raise McpError(-32603, f"Resource '{uri}' has no reader.")
            val = res.reader(self.call_ctx)
            if inspect.isawaitable(val):
                val = await val
            text = val.decode("utf-8", errors="replace") if isinstance(val, bytes) else str(val)
            return {"contents": [{"uri": res.uri, "mimeType": res.mime_type, "text": text}]}

        if method == "prompts/list":
            return {"prompts": [p.to_wire() for p in self.spec.prompts]}

        if method == "prompts/get":
            name = params.get("name")
            if not isinstance(name, str) or name not in self._prompts:
                raise McpError(-32602, f"Unknown prompt '{name}'.")
            prompt = self._prompts[name]
            args = {str(k): str(v) for k, v in (params.get("arguments") or {}).items()}
            if prompt.renderer is None:
                return {"description": prompt.description, "messages": []}
            msgs = prompt.renderer(self.call_ctx, args)
            if inspect.isawaitable(msgs):
                msgs = await msgs
            return {"description": prompt.description, "messages": msgs}

        raise McpError(-32601, f"Method '{method}' not found.")
