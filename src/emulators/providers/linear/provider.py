"""Linear provider registration."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext

from .routes import register
from .seed import seed


class LinearProvider(Provider):
    name = "linear"
    title = "Linear"
    hosts = ("api.linear.app", "linear.app")
    default_port = 44121
    description = "Linear GraphQL viewer, teams, issues, issue mutations and comments."
    credentials = {
        "api_key": "Authorization: lin_api_<world-person-id>",
        "oauth": "Bearer token minted with a world employee user",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register(app, ctx)

    def error_body(self, status: int, code: str, message: str) -> Any:
        return {"errors": [{"message": message, "extensions": {"code": code or "INTERNAL_SERVER_ERROR"}}]}

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        return {"WWW-Authenticate": "Bearer"} if status == 401 else {}
