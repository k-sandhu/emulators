"""Intercom REST API v2.11 emulator for Halcyon Advisory Group."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, Response

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from .auth import register_auth
from .common import (
    API_VERSION,
    DEFAULT_TOKEN,
    dispatch_webhook,
    error,
    intercom_error_body,
)
from .routes import create_inbound_conversation, register_routes
from .seed import seed


class Intercom(Provider):
    name = "intercom"
    title = "Intercom Customer Messaging & Help Center"
    default_port = 44165
    hosts = ("api.intercom.io", "app.intercom.com")
    description = (
        "Intercom REST API v2.11: OAuth, admins, team inbox scoping, contacts, "
        "conversations, Help Center, tickets, and signed webhooks."
    )
    credentials = {
        "access_token": DEFAULT_TOKEN,
        "env_override": "EMULATORS_INTERCOM_TOKEN",
        "oauth_authorize": "https://app.intercom.com/oauth",
        "oauth_token": "https://api.intercom.io/auth/eagle/token",
        "client_id": "intercom-local-client",
        "client_secret": "intercom-local-secret",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.middleware("http")
        async def _intercom_headers(request: Request, call_next: Any) -> Response:
            response: Response = await call_next(request)
            if not request.url.path.startswith("/_emulator"):
                version = request.headers.get("intercom-version") or API_VERSION
                response.headers.setdefault("Intercom-Version", version)
                response.headers.setdefault("X-RateLimit-Limit", "1000")
                response.headers.setdefault("X-RateLimit-Remaining", "999")
            return response

        register_auth(app, ctx)
        register_routes(app, ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return intercom_error_body(status, code, message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        headers = {"Intercom-Version": API_VERSION}
        if status == 401:
            headers["WWW-Authenticate"] = 'Bearer realm="Intercom API"'
        return headers


PROVIDER = Intercom()


@PROVIDER.action("inbound_conversation")
async def inbound_conversation(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate a customer opening a new conversation and trigger a webhook."""
    conv = create_inbound_conversation(ctx, payload)
    await dispatch_webhook(ctx, "conversation.user.created", conv)
    return conv


@PROVIDER.action("customer_reply")
async def customer_reply(ctx: ProviderContext, payload: Record) -> Record:
    """Simulate a customer replying to an existing conversation and trigger a webhook."""
    conv_id = str(payload.get("conversation_id") or "")
    conv = ctx.store.collection("conversations").get(conv_id)
    if conv is None:
        raise error(404, "not_found", "Conversation Not Found")
    text = str(payload.get("body") or "Thanks for the quick response!")
    html_body = text if text.lstrip().startswith("<") else f"<p>{text}</p>"
    now = max(ctx.clock.timestamp(), int(conv["updated_at"]) + 1)
    first_contacts = (conv.get("contacts") or {}).get("contacts") or []
    contact = ctx.store.collection("contacts").get(first_contacts[0]["id"]) if first_contacts else None
    author = {
        "id": contact["id"] if contact else "unknown",
        "type": contact.get("role", "user") if contact else "user",
        "name": contact.get("name") if contact else "Customer",
        "email": contact.get("email") if contact else None,
    }
    parts = conv["conversation_parts"]["conversation_parts"]
    part = {
        "type": "conversation_part",
        "id": f"{conv['id']}{len(parts) + 1:02d}",
        "part_type": "comment",
        "body": html_body,
        "created_at": now,
        "updated_at": now,
        "notified_at": now,
        "assigned_to": None,
        "author": author,
        "attachments": [],
        "external_id": None,
        "redacted": False,
    }
    parts.append(part)
    conv["conversation_parts"]["total_count"] = len(parts)
    conv["updated_at"] = now
    conv["open"] = True
    conv["state"] = "open"
    conv["read"] = False
    await dispatch_webhook(ctx, "conversation.user.replied", conv)
    return conv
