"""Webhook subscriptions and HMAC-SHA256 signed event delivery for filesystem mutations."""

from __future__ import annotations

import json
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.webhooks import hmac_sha256_hex

WEBHOOKS_COLLECTION = "fs_webhooks"

VALID_WEBHOOK_EVENTS: frozenset[str] = frozenset(
    {
        "fs.created",
        "fs.modified",
        "fs.deleted",
        "fs.renamed",
        "fs.mounted",
        "fs.unmounted",
        "fs.quota_exceeded",
    }
)


async def emit_fs_event(
    ctx: ProviderContext,
    event_type: str,
    data: dict[str, Any],
    *,
    actor: str,
) -> None:
    """Deliver a filesystem event to all matching webhook subscriptions."""
    subs = ctx.store.collection(WEBHOOKS_COLLECTION).values()
    if not subs:
        return

    path_str = str(data.get("path") or data.get("target") or data.get("dst") or "")
    for sub in subs:
        events = sub.get("events") or []
        if "*" not in events and event_type not in events:
            continue
        prefix = sub.get("path_prefix")
        if prefix and path_str and not (path_str == prefix or path_str.startswith(prefix.rstrip("/") + "/")):
            continue

        delivery_event_id = ctx.ids.prefixed("fsevt", 16)
        payload = {
            "id": delivery_event_id,
            "type": event_type,
            "timestamp": isoformat_z(ctx.clock.now()),
            "actor": actor,
            "data": data,
        }
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        secret = str(sub.get("secret") or "")

        def _sign(raw_body: bytes, _attempt: int, _secret: str = secret) -> dict[str, str]:
            sig = hmac_sha256_hex(_secret, raw_body)
            return {"X-FS-Signature": f"sha256={sig}"}

        await ctx.webhooks.deliver(
            str(sub["url"]),
            body,
            headers={
                "X-FS-Event": event_type,
                "X-FS-Event-Id": delivery_event_id,
                "X-FS-Webhook-Id": str(sub["id"]),
            },
            event_type=event_type,
            sign=_sign,
            metadata={"webhook_id": sub["id"], "event_id": delivery_event_id},
        )
