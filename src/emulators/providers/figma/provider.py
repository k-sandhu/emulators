"""Figma REST API v1 provider definition and emulator actions."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from emulators.core.provider import Provider, ProviderContext
from emulators.providers.figma import common as c
from emulators.providers.figma.auth import mint_token, register_auth_routes
from emulators.providers.figma.routes import VALID_WEBHOOK_EVENTS, dispatch_webhooks, register_api_routes
from emulators.providers.figma.seed import seed_figma


class Figma(Provider):
    """High-fidelity local emulator for the Figma REST API v1 and Webhooks v2."""

    name = "figma"
    title = "Figma REST API v1"
    default_port = 44166
    hosts = ("api.figma.com", "www.figma.com")
    description = (
        "Figma REST API v1 for teams, projects, design file node trees, threaded comments, "
        "file versions, OAuth 2.0, and Webhooks v2 with fail-closed ACL enforcement."
    )
    credentials = {
        "personal_access_token": c.DEFAULT_PAT,
        "header": "X-Figma-Token",
        "env_override": "EMULATORS_FIGMA_TOKEN",
        "oauth_client_id": "figma-halcyon-app",
        "oauth_client_secret": "figma-halcyon-secret",
    }

    def error_body(self, status: int, code: str, message: str) -> dict[str, Any]:
        del code  # Figma's wire envelope uses {"status": <int>, "err": <str>}
        return {"status": status, "err": message}

    def seed(self, ctx: ProviderContext) -> None:
        seed_figma(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_auth_routes(app, ctx)
        register_api_routes(app, ctx)


PROVIDER = Figma()


@PROVIDER.action("mint_token")
def _mint_token_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Mint a Figma Bearer OAuth token for a Halcyon employee."""
    return mint_token(ctx, payload)


@PROVIDER.action("trigger_webhook")
async def _trigger_webhook_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Simulate a Figma Webhooks v2 event delivery (e.g. FILE_UPDATE, FILE_VERSION_UPDATE)."""
    event_type = str(payload.get("event_type") or "FILE_UPDATE")
    if event_type not in VALID_WEBHOOK_EVENTS:
        raise c.figma_error(400, f"Invalid event_type '{event_type}'")

    team_id = payload.get("team_id")
    extra: dict[str, Any] = {}
    file_key = payload.get("file_key")
    if file_key:
        file_rec = ctx.store["files"].get(str(file_key))
        if file_rec is None:
            raise c.figma_error(404, f"File '{file_key}' not found")
        project = ctx.store["projects"].get(file_rec["project_id"])
        if project is None:
            raise c.figma_error(404, "Project not found")
        team_id = team_id or project["team_id"]
        extra["file_key"] = file_rec["key"]
        extra["file_name"] = file_rec["name"]
    if not team_id:
        raise c.figma_error(400, "team_id or file_key is required")

    deliveries = await dispatch_webhooks(
        ctx, team_id=str(team_id), event_type=event_type, extra_payload=extra
    )
    return {"event_type": event_type, "team_id": str(team_id), "delivered": len(deliveries)}
