"""Zendesk Support provider registration and vendor error envelope."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext

from .routes import register
from .seed import seed


class ZendeskProvider(Provider):
    name = "zendesk"
    title = "Zendesk Support"
    hosts = ("halcyon.zendesk.com", "*.zendesk.com", "zendesk.com")
    default_port = 44120
    description = "Zendesk Support tickets, users, organizations, comments and cursor exports."
    credentials = {
        "api_token": "Basic base64(<agent email>/token:zendesk-dev-token)",
        "bearer": "Use POST /_emulator/tokens with a world employee or contact email",
        "subdomain": "halcyon",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register(app, ctx)

    def error_body(self, status: int, code: str, message: str) -> Any:
        if status == 401:
            return {"error": "Couldn't authenticate you", "description": message}
        if status == 404:
            return {"error": "RecordNotFound", "description": message}
        return {"error": code or "InvalidInput", "description": message}

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        return {"WWW-Authenticate": 'Basic realm="Zendesk API"'} if status == 401 else {}
