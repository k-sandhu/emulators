"""Figma REST API v1 and Webhooks v2 route handlers."""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext, external_base, url_for_host
from emulators.core.store import Record
from emulators.providers.figma import common as c

VALID_WEBHOOK_EVENTS = {
    "PING",
    "FILE_UPDATE",
    "FILE_DELETE",
    "FILE_VERSION_UPDATE",
    "LIBRARY_PUBLISH",
    "FILE_COMMENT",
    "DEV_MODE_STATUS_UPDATE",
}
VALID_WEBHOOK_STATUSES = {"ACTIVE", "PAUSED"}

# Valid 1x1 transparent PNG returned by /v1/files/{key}/thumbnail.
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _parse_depth(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise c.figma_error(400, "Invalid depth parameter") from exc
    if value <= 0:
        raise c.figma_error(400, "depth must be a positive integer")
    return value


def _parse_ids(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _format_comment(request: Request, ctx: ProviderContext, rec: Record) -> dict[str, Any]:
    author = c.resolve_user(ctx, rec["user_world_id"])
    user_obj = (
        c.user_summary(request, ctx, author)
        if author is not None
        else {"id": "0", "handle": "Unknown", "img_url": ""}
    )
    return {
        "id": rec["id"],
        "file_key": rec["file_key"],
        "parent_id": rec.get("parent_id", ""),
        "user": user_obj,
        "created_at": rec["created_at"],
        "resolved_at": rec.get("resolved_at"),
        "message": rec["message"],
        "client_meta": rec.get("client_meta"),
        "order_id": rec.get("order_id"),
        "reactions": rec.get("reactions", []),
    }


def _format_version(request: Request, ctx: ProviderContext, rec: Record) -> dict[str, Any]:
    author = c.resolve_user(ctx, rec["user_world_id"])
    user_obj = (
        c.user_summary(request, ctx, author)
        if author is not None
        else {"id": "0", "handle": "Unknown", "img_url": ""}
    )
    return {
        "id": rec["id"],
        "created_at": rec["created_at"],
        "label": rec.get("label"),
        "description": rec.get("description"),
        "user": user_obj,
        "thumbnail_url": c.thumbnail_url(request, ctx, rec["file_key"]),
    }


def _validate_endpoint(endpoint: Any) -> str:
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise c.figma_error(400, "endpoint is required")
    parsed = urlsplit(endpoint.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise c.figma_error(400, "endpoint must be a valid http or https URL")
    return endpoint.strip()


async def dispatch_webhooks(
    ctx: ProviderContext,
    *,
    team_id: str,
    event_type: str,
    extra_payload: dict[str, Any] | None = None,
    webhook_id: str | None = None,
) -> list[dict[str, Any]]:
    """Deliver Figma Webhooks v2 events with passcode verification in the JSON payload."""
    deliveries: list[dict[str, Any]] = []
    now = isoformat_z(ctx.clock.now())
    hooks = ctx.store["webhooks"].where(team_id=team_id)
    for hook in hooks:
        if webhook_id is not None and hook["id"] != webhook_id:
            continue
        if hook.get("status") != "ACTIVE":
            continue
        if event_type != "PING" and hook.get("event_type") != event_type:
            continue
        payload: dict[str, Any] = {
            "event_type": event_type,
            "passcode": hook["passcode"],
            "timestamp": now,
            "webhook_id": hook["id"],
            **(extra_payload or {}),
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        record = await ctx.webhooks.deliver(
            hook["endpoint"],
            body,
            headers={"X-Figma-Webhook-Id": hook["id"]},
            event_type=event_type,
        )
        deliveries.append(record)
    return deliveries


def register_api_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register all Figma REST API v1 and Webhooks v2 routes."""

    # -- Current user ---------------------------------------------------------------
    @app.get("/v1/me")
    async def get_me(request: Request) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        return c.user_profile(request, ctx, user)

    # -- Teams & Projects -----------------------------------------------------------
    @app.get("/v1/teams/{team_id}/projects")
    async def list_team_projects(request: Request, team_id: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        team = c.require_team_access(ctx, user, team_id)
        projects = [
            {"id": p["id"], "name": p["name"]}
            for p in ctx.store["projects"].where(team_id=team_id)
            if c.can_access_project(user, p, team)
        ]
        return {"name": team["name"], "projects": projects}

    @app.get("/v1/projects/{project_id}/files")
    async def list_project_files(
        request: Request, project_id: str, branch_data: bool = False
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        project, team = c.require_project_access(ctx, user, project_id)
        files: list[dict[str, Any]] = []
        for f in ctx.store["files"].where(project_id=project_id):
            if not c.can_access_file(user, f, project, team):
                continue
            entry: dict[str, Any] = {
                "key": f["key"],
                "name": f["name"],
                "thumbnail_url": c.thumbnail_url(request, ctx, f["key"]),
                "last_modified": f["last_modified"],
            }
            if branch_data:
                entry["branches"] = []
            files.append(entry)
        return {"name": project["name"], "files": files}

    # -- Design Files, Nodes, Metadata & Images -------------------------------------
    @app.get("/v1/files/{file_key}")
    async def get_file(
        request: Request,
        file_key: str,
        depth: str | None = None,
        ids: str | None = None,
        version: str | None = None,
        geometry: str | None = None,
    ) -> dict[str, Any]:
        del geometry  # accepted for wire compatibility
        user = c.authenticate(request, ctx)
        file_rec, project, _team = c.require_file_access(ctx, user, file_key)
        parsed_depth = _parse_depth(depth)

        active_version = file_rec["version"]
        if version is not None:
            ver = ctx.store["versions"].get(version)
            if ver is None or ver.get("file_key") != file_key:
                raise c.figma_error(404, f"Version '{version}' not found")
            active_version = ver["id"]

        document = file_rec["document"]
        requested_ids = _parse_ids(ids)
        if requested_ids:
            filtered = c.filter_tree_by_ids(document, set(requested_ids))
            if filtered is None:
                document = {**{k: v for k, v in document.items() if k != "children"}, "children": []}
            else:
                document = filtered
        pruned_doc = c.prune_node(document, parsed_depth)

        return {
            "name": file_rec["name"],
            "role": c.file_role(user, file_rec, project),
            "lastModified": file_rec["last_modified"],
            "editorType": file_rec["editor_type"],
            "thumbnailUrl": c.thumbnail_url(request, ctx, file_key),
            "version": active_version,
            "document": pruned_doc,
            "components": file_rec["components"],
            "componentSets": file_rec["component_sets"],
            "schemaVersion": file_rec["schema_version"],
            "styles": file_rec["styles"],
        }

    @app.get("/v1/files/{file_key}/nodes")
    async def get_file_nodes(
        request: Request,
        file_key: str,
        ids: str | None = None,
        depth: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        file_rec, project, _team = c.require_file_access(ctx, user, file_key)
        requested_ids = _parse_ids(ids)
        if not requested_ids:
            raise c.figma_error(400, "ids query parameter is required")
        parsed_depth = _parse_depth(depth)

        active_version = file_rec["version"]
        if version is not None:
            ver = ctx.store["versions"].get(version)
            if ver is None or ver.get("file_key") != file_key:
                raise c.figma_error(404, f"Version '{version}' not found")
            active_version = ver["id"]

        node_index = c.index_nodes(file_rec["document"])
        nodes_out: dict[str, Any] = {}
        for nid in requested_ids:
            node = node_index.get(nid)
            if node is None:
                nodes_out[nid] = None
                continue
            pruned = c.prune_node(node, parsed_depth)
            subtree_ids = c.collect_node_ids(pruned)
            sub_components = {cid: comp for cid, comp in file_rec["components"].items() if cid in subtree_ids}
            nodes_out[nid] = {
                "document": pruned,
                "components": sub_components,
                "componentSets": {},
                "schemaVersion": file_rec["schema_version"],
                "styles": file_rec["styles"],
            }

        return {
            "name": file_rec["name"],
            "role": c.file_role(user, file_rec, project),
            "lastModified": file_rec["last_modified"],
            "editorType": file_rec["editor_type"],
            "thumbnailUrl": c.thumbnail_url(request, ctx, file_key),
            "version": active_version,
            "nodes": nodes_out,
        }

    @app.get("/v1/files/{file_key}/meta")
    async def get_file_meta(request: Request, file_key: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        file_rec, project, _team = c.require_file_access(ctx, user, file_key)
        creator = c.resolve_user(ctx, file_rec["owner_world_id"])
        editor = c.resolve_user(ctx, file_rec["last_touched_by_world_id"])
        slug = file_rec["name"].replace(" ", "-")
        return {
            "file": {
                "name": file_rec["name"],
                "folder_name": project["name"],
                "last_touched_at": file_rec["last_modified"],
                "creator": c.user_summary(request, ctx, creator) if creator else None,
                "last_touched_by": c.user_summary(request, ctx, editor) if editor else None,
                "thumbnail_url": c.thumbnail_url(request, ctx, file_key),
                "editorType": file_rec["editor_type"],
                "version": file_rec["version"],
                "role": c.file_role(user, file_rec, project),
                "link_access": "inherit" if file_rec.get("restricted_members") is None else "restricted",
                "url": url_for_host(request, ctx, "www.figma.com", f"/design/{file_key}/{slug}"),
            }
        }

    @app.get("/v1/files/{file_key}/thumbnail")
    async def get_file_thumbnail(request: Request, file_key: str) -> Response:
        user = c.authenticate(request, ctx)
        c.require_file_access(ctx, user, file_key)
        return Response(content=_TINY_PNG, media_type="image/png")

    @app.get("/v1/images/{file_key}")
    async def get_images(
        request: Request,
        file_key: str,
        ids: str | None = None,
        format: str = "png",
        scale: float = 1.0,
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        file_rec, _project, _team = c.require_file_access(ctx, user, file_key)
        requested_ids = _parse_ids(ids)
        if not requested_ids:
            raise c.figma_error(400, "ids query parameter is required")
        node_index = c.index_nodes(file_rec["document"])
        images = {
            nid: (
                url_for_host(
                    request,
                    ctx,
                    "api.figma.com",
                    f"/v1/files/{file_key}/thumbnail?node={nid}&format={format}&scale={scale}",
                )
                if nid in node_index
                else None
            )
            for nid in requested_ids
        }
        return {"err": None, "images": images}

    # -- Threaded Comments ----------------------------------------------------------
    @app.get("/v1/files/{file_key}/comments")
    async def list_comments(request: Request, file_key: str, as_md: bool = False) -> dict[str, Any]:
        del as_md  # plain text & markdown share identical representation in seeded comments
        user = c.authenticate(request, ctx)
        c.require_file_access(ctx, user, file_key)
        rows = sorted(
            ctx.store["comments"].where(file_key=file_key),
            key=lambda r: (r["created_at"], r["id"]),
        )
        return {"comments": [_format_comment(request, ctx, row) for row in rows]}

    @app.post("/v1/files/{file_key}/comments")
    async def post_comment(
        request: Request, file_key: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        file_rec, _project, team = c.require_file_access(ctx, user, file_key)

        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            raise c.figma_error(400, "message is required")

        parent_id = str(body.get("comment_id") or body.get("parent_id") or "").strip()
        if parent_id:
            parent = ctx.store["comments"].get(parent_id)
            if parent is None or parent.get("file_key") != file_key:
                raise c.figma_error(404, f"Parent comment '{parent_id}' not found")

        client_meta = body.get("client_meta")
        if client_meta is not None and not isinstance(client_meta, dict):
            raise c.figma_error(400, "client_meta must be an object")

        with ctx.store.lock:
            existing_roots = [
                r for r in ctx.store["comments"].where(file_key=file_key) if not r.get("parent_id")
            ]
            order_id = None if parent_id else str(len(existing_roots) + 1)
            cid = str(ctx.ids.sequence("comment", start=900_000_000_001))
            now_iso = isoformat_z(ctx.clock.now())
            rec = ctx.store["comments"].put(
                {
                    "id": cid,
                    "file_key": file_key,
                    "parent_id": parent_id,
                    "user_world_id": user["world_id"],
                    "created_at": now_iso,
                    "resolved_at": None,
                    "message": message.strip(),
                    "client_meta": client_meta,
                    "order_id": order_id,
                    "reactions": [],
                }
            )

        await dispatch_webhooks(
            ctx,
            team_id=team["id"],
            event_type="FILE_COMMENT",
            extra_payload={
                "file_key": file_key,
                "file_name": file_rec["name"],
                "comment": [{"text": rec["message"]}],
                "comment_id": rec["id"],
                "created_at": rec["created_at"],
                "triggered_by": {"id": user["id"], "handle": user["handle"]},
            },
        )
        return _format_comment(request, ctx, rec)

    @app.delete("/v1/files/{file_key}/comments/{comment_id}")
    async def delete_comment(request: Request, file_key: str, comment_id: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        c.require_file_access(ctx, user, file_key)
        comment = ctx.store["comments"].get(comment_id)
        if comment is None or comment.get("file_key") != file_key:
            raise c.figma_error(404, "Comment not found")
        if comment["user_world_id"] != user["world_id"] and not user.get("is_admin"):
            raise c.figma_error(403, "Only the comment author or an admin can delete this comment")
        with ctx.store.lock:
            ctx.store["comments"].delete(comment_id)
            # Cascade-delete direct replies when removing a root thread.
            for reply in ctx.store["comments"].where(file_key=file_key, parent_id=comment_id):
                ctx.store["comments"].delete(reply["id"])
        return {"error": False, "status": 200, "i18n": None}

    # -- File Versions --------------------------------------------------------------
    @app.get("/v1/files/{file_key}/versions")
    async def list_versions(
        request: Request,
        file_key: str,
        page_size: int = 30,
        before: int | None = None,
        after: int | None = None,
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        c.require_file_access(ctx, user, file_key)
        if page_size < 1 or page_size > 50:
            raise c.figma_error(400, "page_size must be between 1 and 50")

        rows = sorted(
            ctx.store["versions"].where(file_key=file_key),
            key=lambda r: (r["created_at"], r["id"]),
            reverse=True,
        )
        start = 0
        if before is not None:
            for idx, row in enumerate(rows):
                if int(row["id"]) < before:
                    start = idx
                    break
            else:
                start = len(rows)
        elif after is not None:
            rows = [row for row in rows if int(row["id"]) > after]

        page = rows[start : start + page_size]
        pagination: dict[str, str] = {}
        base = f"{external_base(request)}/v1/files/{file_key}/versions"
        if start + page_size < len(rows) and page:
            pagination["next_page"] = (
                f"{base}?{urlencode({'page_size': page_size, 'before': page[-1]['id']})}"
            )
        if start > 0 and page:
            pagination["prev_page"] = f"{base}?{urlencode({'page_size': page_size, 'after': page[0]['id']})}"
        return {
            "versions": [_format_version(request, ctx, v) for v in page],
            "pagination": pagination,
        }

    # -- Webhooks v2 ----------------------------------------------------------------
    @app.get("/v2/webhooks")
    async def list_webhooks(
        request: Request,
        team_id: str | None = None,
        context: str | None = None,
        context_id: str | None = None,
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        effective_team = team_id or (context_id if context == "team" else None)
        if effective_team:
            c.require_team_access(ctx, user, effective_team)
            hooks = ctx.store["webhooks"].where(team_id=effective_team)
            return {"webhooks": hooks}

        accessible_teams = {t["id"] for t in ctx.store["teams"] if c.can_access_team(user, t)}
        hooks = [h for h in ctx.store["webhooks"] if h.get("team_id") in accessible_teams]
        return {"webhooks": hooks}

    @app.get("/v2/webhooks/{webhook_id}")
    async def get_webhook(request: Request, webhook_id: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise c.figma_error(404, "Webhook not found")
        c.require_team_access(ctx, user, hook["team_id"])
        return hook

    @app.post("/v2/webhooks")
    async def create_webhook(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        event_type = body.get("event_type")
        if not isinstance(event_type, str) or event_type not in VALID_WEBHOOK_EVENTS:
            raise c.figma_error(400, f"Invalid event_type '{event_type}'")

        team_id = body.get("team_id") or (body.get("context_id") if body.get("context") == "team" else None)
        if not isinstance(team_id, str) or not team_id.strip():
            raise c.figma_error(400, "team_id is required")
        c.require_team_access(ctx, user, team_id.strip())

        endpoint = _validate_endpoint(body.get("endpoint"))
        passcode = body.get("passcode")
        if not isinstance(passcode, str) or not passcode.strip():
            raise c.figma_error(400, "passcode is required")

        status = str(body.get("status") or "ACTIVE").upper()
        if status not in VALID_WEBHOOK_STATUSES:
            raise c.figma_error(400, f"Invalid status '{status}'")

        description = str(body.get("description") or "")
        wid = str(ctx.ids.sequence("webhook", start=500_001))
        hook = ctx.store["webhooks"].put(
            {
                "id": wid,
                "team_id": team_id.strip(),
                "context": "team",
                "context_id": team_id.strip(),
                "plan_api_id": team_id.strip(),
                "event_type": event_type,
                "client_id": None,
                "endpoint": endpoint,
                "passcode": passcode,
                "status": status,
                "description": description,
                "protocol_version": "2",
            }
        )
        if status == "ACTIVE":
            await dispatch_webhooks(ctx, team_id=hook["team_id"], event_type="PING", webhook_id=wid)
        return hook

    @app.put("/v2/webhooks/{webhook_id}")
    async def update_webhook(
        request: Request, webhook_id: str, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise c.figma_error(404, "Webhook not found")
        c.require_team_access(ctx, user, hook["team_id"])

        updates: dict[str, Any] = {}
        if "event_type" in body:
            if body["event_type"] not in VALID_WEBHOOK_EVENTS:
                raise c.figma_error(400, f"Invalid event_type '{body['event_type']}'")
            updates["event_type"] = body["event_type"]
        if "endpoint" in body:
            updates["endpoint"] = _validate_endpoint(body["endpoint"])
        if "passcode" in body:
            if not isinstance(body["passcode"], str) or not body["passcode"].strip():
                raise c.figma_error(400, "passcode must be a non-empty string")
            updates["passcode"] = body["passcode"]
        if "status" in body:
            status = str(body["status"]).upper()
            if status not in VALID_WEBHOOK_STATUSES:
                raise c.figma_error(400, f"Invalid status '{status}'")
            updates["status"] = status
        if "description" in body:
            updates["description"] = str(body["description"] or "")

        return ctx.store["webhooks"].update(webhook_id, **updates)

    @app.delete("/v2/webhooks/{webhook_id}")
    async def delete_webhook(request: Request, webhook_id: str) -> dict[str, Any]:
        user = c.authenticate(request, ctx)
        hook = ctx.store["webhooks"].get(webhook_id)
        if hook is None:
            raise c.figma_error(404, "Webhook not found")
        c.require_team_access(ctx, user, hook["team_id"])
        ctx.store["webhooks"].delete(webhook_id)
        return hook
