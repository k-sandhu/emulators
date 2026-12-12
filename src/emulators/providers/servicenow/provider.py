"""ServiceNow ITSM & Knowledge Base provider registration."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext

from .routes import register
from .schema import sn_error_body
from .seed import seed


class ServiceNow(Provider):
    name = "servicenow"
    title = "ServiceNow ITSM & Knowledge Base"
    default_port = 44164
    hosts = ("halcyonadvisory.service-now.com", "*.service-now.com")
    description = (
        "ServiceNow REST Table API, Stats API, ITSM incidents & change requests, "
        "and Knowledge Base with user-criteria ACL enforcement."
    )
    credentials = {
        "instance": "halcyonadvisory.service-now.com",
        "basic_admin": "admin:admin (override via EMULATORS_SERVICENOW_ADMIN_PASSWORD)",
        "basic_employee": "<user_name>:halcyon (e.g. maya.chen:halcyon)",
        "oauth_client_id": "servicenow-emulator-client",
        "oauth_client_secret": "servicenow-emulator-secret",
        "oauth_authorize": "/oauth_auth.do",
        "oauth_token": "/oauth_token.do",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register(app, ctx)

    def error_body(self, status: int, code: str, message: str) -> Any:
        return sn_error_body(message, code or message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        return {"WWW-Authenticate": 'Basic realm="ServiceNow"'} if status == 401 else {}
