"""Benchling LIMS REST API v2 emulator provider."""

from __future__ import annotations

import copy
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from .auth import (
    DEFAULT_API_KEY,
    Principal,
    authenticate,
    benchling_error,
    can_read_project,
    can_read_resource,
    find_employee,
    format_error_body,
    mount_oauth,
    require_admin,
    require_read_project,
    require_read_resource,
    require_write_project,
    require_write_resource,
    user_summary,
)
from .engine import (
    WORKFLOW_TASK_STATES,
    check_box_slot_available,
    emit_event,
    execute_transfer,
    field_value,
    make_field,
    matches_archive_reason,
    merge_fields,
    normalize_contents,
    normalize_fields,
    paginate,
    parse_volume,
    place_container_in_box,
    remove_container_from_box,
    sync_box_counts,
    validate_and_analyze_dna,
)
from .seed import seed_benchling


def _resolve_folder_and_project(
    ctx: ProviderContext,
    folder_id: str | None,
    project_id: str | None,
    *,
    require_folder: bool = False,
) -> tuple[str | None, str | None]:
    if folder_id:
        folder = ctx.store["folders"].get(folder_id)
        if folder is None:
            raise benchling_error(404, "not_found", f"Folder '{folder_id}' not found.")
        resolved_project = str(folder["projectId"])
        if project_id and project_id != resolved_project:
            raise benchling_error(
                400,
                "invalid_request_error",
                f"Folder '{folder_id}' belongs to project '{resolved_project}', not '{project_id}'.",
            )
        return folder_id, resolved_project
    if require_folder:
        raise benchling_error(400, "invalid_request_error", "'folderId' is required.")
    if project_id:
        if ctx.store["projects"].get(project_id) is None:
            raise benchling_error(404, "not_found", f"Project '{project_id}' not found.")
        return None, project_id
    return None, None


def _resolve_user_summary(ctx: ProviderContext, user_ref: str | None, fallback: Principal) -> Record:
    if user_ref:
        person = find_employee(ctx, user_ref)
        if person is not None:
            return user_summary(person)
        return {"id": str(user_ref), "handle": str(user_ref), "name": str(user_ref)}
    return fallback.as_creator()


def _build_container_record(
    ctx: ProviderContext,
    principal: Principal,
    spec: Record,
    *,
    seen_slots: set[tuple[str, str]] | None = None,
    seen_barcodes: set[str] | None = None,
) -> tuple[Record, tuple[str, str] | None]:
    """Validate a container creation spec and build the record without mutating boxes yet."""
    name = str(spec.get("name") or "").strip()
    if not name:
        raise benchling_error(400, "invalid_request_error", "Container 'name' is required.")

    schema_id = spec.get("schemaId")
    schema_obj: Record | None = None
    if schema_id:
        schema = ctx.store["container_schemas"].get(str(schema_id))
        if schema is None:
            raise benchling_error(404, "not_found", f"Container schema '{schema_id}' not found.")
        schema_obj = {"id": schema["id"], "name": schema["name"]}
    else:
        first_schema = next(iter(ctx.store["container_schemas"].values()), None)
        if first_schema is not None:
            schema_obj = {"id": first_schema["id"], "name": first_schema["name"]}

    parent_box_id = spec.get("parentStorageId")
    raw_pos = spec.get("position") or spec.get("gridPosition") or spec.get("coordinate")
    project_id = str(spec["projectId"]) if spec.get("projectId") else None
    box_placement: tuple[str, str] | None = None

    if parent_box_id:
        box = ctx.store["boxes"].get(str(parent_box_id))
        if box is None:
            raise benchling_error(404, "not_found", f"Box '{parent_box_id}' not found.")
        target_project = project_id or box.get("projectId")
        require_write_project(ctx, principal, str(target_project) if target_project else None)
        project_id = str(target_project) if target_project else None
        if raw_pos is None:
            raise benchling_error(
                400,
                "invalid_request_error",
                "Grid 'position' is required when placing a container into a box.",
            )
        _, norm_pos = check_box_slot_available(ctx, box["id"], raw_pos)
        slot_key = (box["id"], norm_pos)
        if seen_slots is not None:
            if slot_key in seen_slots:
                raise benchling_error(
                    409,
                    "conflict",
                    f"Duplicate box placement for '{box['id']}' position '{norm_pos}' in batch.",
                )
            seen_slots.add(slot_key)
        box_placement = slot_key
    elif project_id:
        if ctx.store["projects"].get(project_id) is None:
            raise benchling_error(404, "not_found", f"Project '{project_id}' not found.")
        require_write_project(ctx, principal, project_id)

    barcode = str(spec["barcode"]).strip() if spec.get("barcode") else ctx.ids.prefixed("BC", 10, sep="-")
    if seen_barcodes is not None and barcode in seen_barcodes:
        raise benchling_error(409, "conflict", f"Duplicate container barcode '{barcode}' in batch.")
    if any(c.get("barcode") == barcode for c in ctx.store["containers"].values()):
        raise benchling_error(409, "conflict", f"Container barcode '{barcode}' already exists.")
    if seen_barcodes is not None:
        seen_barcodes.add(barcode)

    volume = parse_volume(spec.get("volume"), required=False, allow_zero=True)
    contents = normalize_contents(spec.get("contents"))
    fields = normalize_fields(spec.get("fields"))
    now_iso = isoformat_z(ctx.clock.now())
    cid = ctx.ids.prefixed("con", 12)

    record: Record = {
        "id": cid,
        "name": name,
        "barcode": barcode,
        "schema": schema_obj,
        "parentStorageId": box_placement[0] if box_placement else None,
        "position": box_placement[1] if box_placement else None,
        "projectId": project_id,
        "volume": volume,
        "contents": contents,
        "fields": fields,
        "checkoutRecord": None,
        "expired": False,
        "expiresAt": None,
        "archiveRecord": None,
        "creator": principal.as_creator(),
        "createdAt": now_iso,
        "modifiedAt": now_iso,
    }
    return record, box_placement


def _create_assay_result_record(
    ctx: ProviderContext,
    principal: Principal,
    item: Record,
) -> Record:
    schema_id = item.get("schemaId")
    if not schema_id:
        raise benchling_error(400, "invalid_request_error", "Assay result 'schemaId' is required.")
    schema = ctx.store["assay_result_schemas"].get(str(schema_id))
    if schema is None:
        raise benchling_error(404, "not_found", f"Assay result schema '{schema_id}' not found.")

    project_id = str(item["projectId"]) if item.get("projectId") else None
    entity_id = str(item["entityId"]) if item.get("entityId") else None
    if entity_id:
        entity = ctx.store["custom_entities"].get(entity_id)
        if entity is None:
            raise benchling_error(404, "not_found", f"Custom entity '{entity_id}' not found.")
        if not project_id:
            project_id = entity.get("projectId")

    if project_id:
        if ctx.store["projects"].get(project_id) is None:
            raise benchling_error(404, "not_found", f"Project '{project_id}' not found.")
        require_write_project(ctx, principal, project_id)

    fields = normalize_fields(item.get("fields"))
    now_iso = isoformat_z(ctx.clock.now())
    arid = ctx.ids.prefixed("asr", 12)
    record: Record = {
        "id": arid,
        "schema": {"id": schema["id"], "name": schema["name"]},
        "projectId": project_id,
        "entityId": entity_id,
        "fields": fields,
        "archiveRecord": None,
        "creator": principal.as_creator(),
        "createdAt": now_iso,
        "modifiedAt": now_iso,
    }
    return ctx.store["assay_results"].put(record)


def _normalize_days(raw_days: Any, raw_notes: Any, ctx: ProviderContext) -> list[Record]:
    if raw_days is not None:
        if not isinstance(raw_days, list):
            raise benchling_error(400, "invalid_request_error", "'days' must be a list.")
        return copy.deepcopy(raw_days)
    if raw_notes is not None:
        today = ctx.clock.now().date().isoformat()
        if isinstance(raw_notes, str):
            notes_list = [{"id": ctx.ids.prefixed("nt", 10), "type": "text", "text": raw_notes}]
        elif isinstance(raw_notes, list):
            notes_list = [
                n
                if isinstance(n, dict)
                else {"id": ctx.ids.prefixed("nt", 10), "type": "text", "text": str(n)}
                for n in raw_notes
            ]
        else:
            raise benchling_error(400, "invalid_request_error", "'notes' must be a string or list.")
        return [{"date": today, "notes": notes_list}]
    return []


class Benchling(Provider):
    name = "benchling"
    defer_routes = True
    title = "Benchling LIMS"
    default_port = 44152
    hosts = ("api.benchling.com", "halcyonadvisory.benchling.com", "*.benchling.com")
    description = (
        "Benchling LIMS REST API v2 emulator with projects, folders, schemas, custom entities, "
        "DNA sequences, 96-well boxes, containers & transfers, assay results, notebook entries, "
        "workflow tasks, async tasks, event feed, and HMAC-SHA256 webhooks."
    )
    credentials = {
        "api_key": DEFAULT_API_KEY,
        "auth": "HTTP Basic (API key as username, empty password) or OAuth 2.0 Bearer token",
        "oauth_token_url": "/api/v2/token",
        "admin_user": "arjun.mehta@halcyonadvisory.example",
        "delegated_user": "maya.chen@halcyonadvisory.example",
    }

    def seed(self, ctx: ProviderContext) -> None:
        seed_benchling(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return format_error_body(status, code, message)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        mount_oauth(app, ctx)

        # ------------------------------------------------------------------
        # Projects
        # ------------------------------------------------------------------
        @app.get("/api/v2/projects")
        async def list_projects(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [p for p in ctx.store["projects"].values() if can_read_project(ctx, principal, p["id"])]
            if name := q.get("name"):
                items = [p for p in items if name.lower() in p["name"].lower()]
            items = [p for p in items if matches_archive_reason(p, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"projects": page, "nextToken": next_token}

        @app.post("/api/v2/projects", status_code=201)
        async def create_project(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            name = str(body.get("name") or "").strip()
            if not name:
                raise benchling_error(400, "invalid_request_error", "Project 'name' is required.")
            visibility = str(body.get("visibility") or "shared").lower()
            if visibility not in ("shared", "restricted"):
                raise benchling_error(
                    400, "invalid_request_error", "Project 'visibility' must be 'shared' or 'restricted'."
                )
            owner_summary = _resolve_user_summary(ctx, body.get("ownerId"), principal)
            now_iso = isoformat_z(ctx.clock.now())
            pid = ctx.ids.prefixed("src", 10)
            tenant_host = f"https://{ctx.world.org.slug}.benchling.com"
            project: Record = {
                "id": pid,
                "name": name,
                "owner": owner_summary,
                "officeId": body.get("officeId"),
                "archiveRecord": None,
                "createdAt": now_iso,
                "modifiedAt": now_iso,
                "webURL": f"{tenant_host}/projects/{pid}",
            }
            member_ids = {owner_summary["id"]}
            if principal.person_id:
                member_ids.add(principal.person_id)
            if isinstance(body.get("memberIds"), list):
                member_ids.update(str(m) for m in body["memberIds"])
            ctx.store["projects"].put(project)
            ctx.store["_acls"].put(
                {
                    "id": pid,
                    "visibility": visibility,
                    "owner_id": owner_summary["id"],
                    "member_ids": sorted(member_ids),
                }
            )
            await emit_event(ctx, "v2.project.created", {"projectId": pid, "name": name})
            return project

        @app.get("/api/v2/projects/{project_id}")
        async def get_project(request: Request, project_id: str) -> Record:
            principal = authenticate(request, ctx)
            project = ctx.store["projects"].get(project_id)
            if project is None:
                raise benchling_error(404, "not_found", f"Project '{project_id}' not found.")
            require_read_project(ctx, principal, project_id)
            return project

        # ------------------------------------------------------------------
        # Folders
        # ------------------------------------------------------------------
        @app.get("/api/v2/folders")
        async def list_folders(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [
                f
                for f in ctx.store["folders"].values()
                if can_read_project(ctx, principal, f.get("projectId"))
            ]
            if pid := q.get("projectId"):
                items = [f for f in items if f.get("projectId") == pid]
            if parent_id := q.get("parentFolderId"):
                items = [f for f in items if f.get("parentFolderId") == parent_id]
            if name := q.get("name"):
                items = [f for f in items if name.lower() in f["name"].lower()]
            items = [f for f in items if matches_archive_reason(f, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"folders": page, "nextToken": next_token}

        @app.post("/api/v2/folders", status_code=201)
        async def create_folder(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            name = str(body.get("name") or "").strip()
            if not name:
                raise benchling_error(400, "invalid_request_error", "Folder 'name' is required.")
            parent_folder_id = body.get("parentFolderId")
            project_id = body.get("projectId")
            if parent_folder_id:
                parent = ctx.store["folders"].get(str(parent_folder_id))
                if parent is None:
                    raise benchling_error(404, "not_found", f"Parent folder '{parent_folder_id}' not found.")
                project_id = parent["projectId"]
            elif project_id:
                if ctx.store["projects"].get(str(project_id)) is None:
                    raise benchling_error(404, "not_found", f"Project '{project_id}' not found.")
            else:
                raise benchling_error(
                    400, "invalid_request_error", "Provide either 'projectId' or 'parentFolderId'."
                )
            require_write_project(
                ctx,
                principal,
                str(project_id),
                folder_id=str(parent_folder_id) if parent_folder_id else None,
            )
            now_iso = isoformat_z(ctx.clock.now())
            fid = ctx.ids.prefixed("lib", 10)
            folder: Record = {
                "id": fid,
                "name": name,
                "projectId": str(project_id),
                "parentFolderId": str(parent_folder_id) if parent_folder_id else None,
                "archiveRecord": None,
                "createdAt": now_iso,
                "modifiedAt": now_iso,
                "creator": principal.as_creator(),
            }
            ctx.store["folders"].put(folder)
            if principal.person_id:
                ctx.store["_acls"].put(
                    {
                        "id": fid,
                        "visibility": "shared",
                        "owner_id": principal.person_id,
                        "member_ids": [principal.person_id],
                    }
                )
            await emit_event(ctx, "v2.folder.created", {"folderId": fid, "projectId": str(project_id)})
            return folder

        @app.get("/api/v2/folders/{folder_id}")
        async def get_folder(request: Request, folder_id: str) -> Record:
            principal = authenticate(request, ctx)
            folder = ctx.store["folders"].get(folder_id)
            if folder is None:
                raise benchling_error(404, "not_found", f"Folder '{folder_id}' not found.")
            require_read_project(ctx, principal, folder.get("projectId"))
            return folder

        @app.patch("/api/v2/folders/{folder_id}")
        async def patch_folder(request: Request, folder_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            folder = ctx.store["folders"].get(folder_id)
            if folder is None:
                raise benchling_error(404, "not_found", f"Folder '{folder_id}' not found.")
            require_write_resource(ctx, principal, folder)
            if "name" in body:
                name = str(body["name"] or "").strip()
                if not name:
                    raise benchling_error(400, "invalid_request_error", "Folder 'name' cannot be empty.")
                folder["name"] = name
            if "parentFolderId" in body:
                new_parent = body["parentFolderId"]
                if new_parent is not None:
                    parent = ctx.store["folders"].get(str(new_parent))
                    if parent is None:
                        raise benchling_error(404, "not_found", f"Parent folder '{new_parent}' not found.")
                    require_write_project(ctx, principal, parent["projectId"], folder_id=parent["id"])
                    folder["projectId"] = parent["projectId"]
                    folder["parentFolderId"] = parent["id"]
                else:
                    folder["parentFolderId"] = None
            folder["modifiedAt"] = isoformat_z(ctx.clock.now())
            return folder

        # ------------------------------------------------------------------
        # Schemas (entity, assay result, container)
        # ------------------------------------------------------------------
        @app.get("/api/v2/entity-schemas")
        async def list_entity_schemas(request: Request) -> Record:
            authenticate(request, ctx)
            q = request.query_params
            items = ctx.store["entity_schemas"].values()
            if name := q.get("name"):
                items = [s for s in items if name.lower() in s["name"].lower()]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"entitySchemas": page, "nextToken": next_token}

        @app.get("/api/v2/entity-schemas/{schema_id}")
        async def get_entity_schema(request: Request, schema_id: str) -> Record:
            authenticate(request, ctx)
            schema = ctx.store["entity_schemas"].get(schema_id)
            if schema is None:
                raise benchling_error(404, "not_found", f"Entity schema '{schema_id}' not found.")
            return schema

        @app.get("/api/v2/assay-result-schemas")
        async def list_assay_result_schemas(request: Request) -> Record:
            authenticate(request, ctx)
            q = request.query_params
            items = ctx.store["assay_result_schemas"].values()
            if name := q.get("name"):
                items = [s for s in items if name.lower() in s["name"].lower()]
            if panel_code := q.get("panelCode"):
                items = [s for s in items if s.get("panelCode") == panel_code]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"assayResultSchemas": page, "nextToken": next_token}

        @app.get("/api/v2/assay-result-schemas/{schema_id}")
        async def get_assay_result_schema(request: Request, schema_id: str) -> Record:
            authenticate(request, ctx)
            schema = ctx.store["assay_result_schemas"].get(schema_id)
            if schema is None:
                raise benchling_error(404, "not_found", f"Assay result schema '{schema_id}' not found.")
            return schema

        @app.get("/api/v2/container-schemas")
        async def list_container_schemas(request: Request) -> Record:
            authenticate(request, ctx)
            q = request.query_params
            items = ctx.store["container_schemas"].values()
            if name := q.get("name"):
                items = [s for s in items if name.lower() in s["name"].lower()]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"containerSchemas": page, "nextToken": next_token}

        @app.get("/api/v2/container-schemas/{schema_id}")
        async def get_container_schema(request: Request, schema_id: str) -> Record:
            authenticate(request, ctx)
            schema = ctx.store["container_schemas"].get(schema_id)
            if schema is None:
                raise benchling_error(404, "not_found", f"Container schema '{schema_id}' not found.")
            return schema

        # ------------------------------------------------------------------
        # Custom Entities
        # ------------------------------------------------------------------
        @app.get("/api/v2/custom-entities")
        async def list_custom_entities(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [e for e in ctx.store["custom_entities"].values() if can_read_resource(ctx, principal, e)]
            if folder_id := q.get("folderId"):
                items = [e for e in items if e.get("folderId") == folder_id]
            if project_id := q.get("projectId"):
                items = [e for e in items if e.get("projectId") == project_id]
            if schema_id := q.get("schemaId"):
                items = [e for e in items if (e.get("schema") or {}).get("id") == schema_id]
            if name := q.get("name"):
                items = [e for e in items if name.lower() in e["name"].lower()]
            if reg_id := q.get("entityRegistryId"):
                items = [e for e in items if e.get("entityRegistryId") == reg_id]
            if acc := q.get("accessionNumber"):
                items = [e for e in items if field_value(e, "accession_number") == acc]
            if mrn := q.get("patientMrn"):
                items = [e for e in items if field_value(e, "patient_mrn") == mrn]
            if oid := q.get("orderId"):
                items = [e for e in items if field_value(e, "order_id") == oid]
            items = [e for e in items if matches_archive_reason(e, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"customEntities": page, "nextToken": next_token}

        @app.post("/api/v2/custom-entities", status_code=201)
        async def create_custom_entity(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            name = str(body.get("name") or "").strip()
            if not name:
                raise benchling_error(400, "invalid_request_error", "Custom entity 'name' is required.")

            folder_id, project_id = _resolve_folder_and_project(
                ctx,
                body.get("folderId"),
                body.get("projectId"),
                require_folder=True,
            )
            require_write_project(ctx, principal, project_id, folder_id=folder_id)

            schema_obj: Record | None = None
            if schema_id := body.get("schemaId"):
                schema = ctx.store["entity_schemas"].get(str(schema_id))
                if schema is None:
                    raise benchling_error(404, "not_found", f"Entity schema '{schema_id}' not found.")
                schema_obj = {"id": schema["id"], "name": schema["name"]}
            else:
                first_es = next(iter(ctx.store["entity_schemas"].values()), None)
                if first_es is not None:
                    schema_obj = {"id": first_es["id"], "name": first_es["name"]}

            fields = normalize_fields(body.get("fields"))
            now_iso = isoformat_z(ctx.clock.now())
            eid = ctx.ids.prefixed("bfi", 12)
            tenant_host = f"https://{ctx.world.org.slug}.benchling.com"
            entity: Record = {
                "id": eid,
                "name": name,
                "entityRegistryId": body.get("entityRegistryId"),
                "folderId": folder_id,
                "projectId": project_id,
                "schema": schema_obj,
                "aliases": [str(a) for a in (body.get("aliases") or [])],
                "fields": fields,
                "customFields": dict(body.get("customFields") or {}),
                "archiveRecord": None,
                "creator": principal.as_creator(),
                "authorIds": [str(a) for a in (body.get("authorIds") or [principal.as_creator()["id"]])],
                "createdAt": now_iso,
                "modifiedAt": now_iso,
                "webURL": f"{tenant_host}/entities/{eid}",
            }
            ctx.store["custom_entities"].put(entity)
            await emit_event(
                ctx,
                "v2.customEntity.created",
                {"customEntityId": eid, "name": name, "projectId": project_id, "folderId": folder_id},
            )
            return entity

        @app.post("/api/v2/custom-entities:archive")
        async def archive_custom_entities(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            ids = body.get("customEntityIds")
            if not isinstance(ids, list) or not ids:
                raise benchling_error(
                    400, "invalid_request_error", "'customEntityIds' must be a non-empty list."
                )
            reason = str(body.get("reason") or "Other").strip() or "Other"
            targets: list[Record] = []
            for eid in ids:
                entity = ctx.store["custom_entities"].get(str(eid))
                if entity is None:
                    raise benchling_error(404, "not_found", f"Custom entity '{eid}' not found.")
                require_write_resource(ctx, principal, entity)
                targets.append(entity)
            now_iso = isoformat_z(ctx.clock.now())
            for entity in targets:
                entity["archiveRecord"] = {"reason": reason}
                entity["modifiedAt"] = now_iso
            archived_ids = [e["id"] for e in targets]
            await emit_event(
                ctx,
                "v2.customEntity.archived",
                {"customEntityIds": archived_ids, "reason": reason},
            )
            return {"customEntityIds": archived_ids}

        @app.post("/api/v2/custom-entities:unarchive")
        async def unarchive_custom_entities(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            ids = body.get("customEntityIds")
            if not isinstance(ids, list) or not ids:
                raise benchling_error(
                    400, "invalid_request_error", "'customEntityIds' must be a non-empty list."
                )
            targets: list[Record] = []
            for eid in ids:
                entity = ctx.store["custom_entities"].get(str(eid))
                if entity is None:
                    raise benchling_error(404, "not_found", f"Custom entity '{eid}' not found.")
                require_write_resource(ctx, principal, entity)
                targets.append(entity)
            now_iso = isoformat_z(ctx.clock.now())
            for entity in targets:
                entity["archiveRecord"] = None
                entity["modifiedAt"] = now_iso
            unarchived_ids = [e["id"] for e in targets]
            await emit_event(
                ctx,
                "v2.customEntity.unarchived",
                {"customEntityIds": unarchived_ids},
            )
            return {"customEntityIds": unarchived_ids}

        @app.get("/api/v2/custom-entities/{entity_id}")
        async def get_custom_entity(request: Request, entity_id: str) -> Record:
            principal = authenticate(request, ctx)
            entity = ctx.store["custom_entities"].get(entity_id)
            if entity is None:
                raise benchling_error(404, "not_found", f"Custom entity '{entity_id}' not found.")
            require_read_resource(ctx, principal, entity)
            return entity

        @app.patch("/api/v2/custom-entities/{entity_id}")
        async def patch_custom_entity(request: Request, entity_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            entity = ctx.store["custom_entities"].get(entity_id)
            if entity is None:
                raise benchling_error(404, "not_found", f"Custom entity '{entity_id}' not found.")
            require_write_resource(ctx, principal, entity)
            if "folderId" in body and body["folderId"] is not None:
                new_fid, new_pid = _resolve_folder_and_project(ctx, str(body["folderId"]), None)
                require_write_project(ctx, principal, new_pid, folder_id=new_fid)
                entity["folderId"] = new_fid
                entity["projectId"] = new_pid
            if "name" in body:
                name = str(body["name"] or "").strip()
                if not name:
                    raise benchling_error(
                        400, "invalid_request_error", "Custom entity 'name' cannot be empty."
                    )
                entity["name"] = name
            if "fields" in body:
                entity["fields"] = merge_fields(entity.get("fields") or {}, body["fields"])
            if "aliases" in body and isinstance(body["aliases"], list):
                entity["aliases"] = [str(a) for a in body["aliases"]]
            if "customFields" in body and isinstance(body["customFields"], dict):
                entity["customFields"] = {**(entity.get("customFields") or {}), **body["customFields"]}
            if "entityRegistryId" in body:
                entity["entityRegistryId"] = body["entityRegistryId"]
            if "authorIds" in body and isinstance(body["authorIds"], list):
                entity["authorIds"] = [str(a) for a in body["authorIds"]]
            entity["modifiedAt"] = isoformat_z(ctx.clock.now())
            await emit_event(ctx, "v2.customEntity.updated", {"customEntityId": entity_id})
            return entity

        # ------------------------------------------------------------------
        # DNA Sequences
        # ------------------------------------------------------------------
        @app.get("/api/v2/dna-sequences")
        async def list_dna_sequences(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [s for s in ctx.store["dna_sequences"].values() if can_read_resource(ctx, principal, s)]
            if folder_id := q.get("folderId"):
                items = [s for s in items if s.get("folderId") == folder_id]
            if project_id := q.get("projectId"):
                items = [s for s in items if s.get("projectId") == project_id]
            if name := q.get("name"):
                items = [s for s in items if name.lower() in s["name"].lower()]
            if reg_id := q.get("entityRegistryId"):
                items = [s for s in items if s.get("entityRegistryId") == reg_id]
            items = [s for s in items if matches_archive_reason(s, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"dnaSequences": page, "nextToken": next_token}

        @app.post("/api/v2/dna-sequences", status_code=201)
        async def create_dna_sequence(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            name = str(body.get("name") or "").strip()
            if not name:
                raise benchling_error(400, "invalid_request_error", "DNA sequence 'name' is required.")
            folder_id, project_id = _resolve_folder_and_project(
                ctx, body.get("folderId"), body.get("projectId"), require_folder=False
            )
            if folder_id or project_id:
                require_write_project(ctx, principal, project_id, folder_id=folder_id)

            bases, length, gc_pct, annotations = validate_and_analyze_dna(
                body.get("bases"), body.get("annotations")
            )
            is_circular = body.get("isCircular", False)
            if not isinstance(is_circular, bool):
                raise benchling_error(400, "invalid_request_error", "'isCircular' must be a boolean.")

            now_iso = isoformat_z(ctx.clock.now())
            seq_id = ctx.ids.prefixed("seq", 12)
            tenant_host = f"https://{ctx.world.org.slug}.benchling.com"
            seq: Record = {
                "id": seq_id,
                "name": name,
                "bases": bases,
                "length": length,
                "gcContent": gc_pct,
                "isCircular": is_circular,
                "entityRegistryId": body.get("entityRegistryId"),
                "folderId": folder_id,
                "projectId": project_id,
                "schema": None,
                "annotations": annotations,
                "aliases": [str(a) for a in (body.get("aliases") or [])],
                "fields": normalize_fields(body.get("fields")),
                "customFields": dict(body.get("customFields") or {}),
                "archiveRecord": None,
                "creator": principal.as_creator(),
                "authorIds": [str(a) for a in (body.get("authorIds") or [principal.as_creator()["id"]])],
                "createdAt": now_iso,
                "modifiedAt": now_iso,
                "webURL": f"{tenant_host}/dna-sequences/{seq_id}",
            }
            ctx.store["dna_sequences"].put(seq)
            await emit_event(
                ctx,
                "v2.dnaSequence.created",
                {"dnaSequenceId": seq_id, "name": name, "length": length, "gcContent": gc_pct},
            )
            return seq

        @app.get("/api/v2/dna-sequences/{sequence_id}")
        async def get_dna_sequence(request: Request, sequence_id: str) -> Record:
            principal = authenticate(request, ctx)
            seq = ctx.store["dna_sequences"].get(sequence_id)
            if seq is None:
                raise benchling_error(404, "not_found", f"DNA sequence '{sequence_id}' not found.")
            require_read_resource(ctx, principal, seq)
            return seq

        @app.patch("/api/v2/dna-sequences/{sequence_id}")
        async def patch_dna_sequence(request: Request, sequence_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            seq = ctx.store["dna_sequences"].get(sequence_id)
            if seq is None:
                raise benchling_error(404, "not_found", f"DNA sequence '{sequence_id}' not found.")
            require_write_resource(ctx, principal, seq)
            if "folderId" in body and body["folderId"] is not None:
                new_fid, new_pid = _resolve_folder_and_project(ctx, str(body["folderId"]), None)
                require_write_project(ctx, principal, new_pid, folder_id=new_fid)
                seq["folderId"] = new_fid
                seq["projectId"] = new_pid
            if "name" in body:
                name = str(body["name"] or "").strip()
                if not name:
                    raise benchling_error(
                        400, "invalid_request_error", "DNA sequence 'name' cannot be empty."
                    )
                seq["name"] = name
            if "isCircular" in body:
                if not isinstance(body["isCircular"], bool):
                    raise benchling_error(400, "invalid_request_error", "'isCircular' must be a boolean.")
                seq["isCircular"] = body["isCircular"]
            if "bases" in body or "annotations" in body:
                target_bases = body["bases"] if "bases" in body else seq["bases"]
                target_ann = body["annotations"] if "annotations" in body else seq.get("annotations")
                bases, length, gc_pct, annotations = validate_and_analyze_dna(target_bases, target_ann)
                seq["bases"] = bases
                seq["length"] = length
                seq["gcContent"] = gc_pct
                seq["annotations"] = annotations
            if "entityRegistryId" in body:
                seq["entityRegistryId"] = body["entityRegistryId"]
            if "fields" in body:
                seq["fields"] = merge_fields(seq.get("fields") or {}, body["fields"])
            if "aliases" in body and isinstance(body["aliases"], list):
                seq["aliases"] = [str(a) for a in body["aliases"]]
            seq["modifiedAt"] = isoformat_z(ctx.clock.now())
            await emit_event(ctx, "v2.dnaSequence.updated", {"dnaSequenceId": sequence_id})
            return seq

        # ------------------------------------------------------------------
        # Boxes (96-well / custom grid storage)
        # ------------------------------------------------------------------
        @app.get("/api/v2/boxes")
        async def list_boxes(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [b for b in ctx.store["boxes"].values() if can_read_resource(ctx, principal, b)]
            if project_id := q.get("projectId"):
                items = [b for b in items if b.get("projectId") == project_id]
            if name := q.get("name"):
                items = [b for b in items if name.lower() in b["name"].lower()]
            if barcode := q.get("barcode"):
                items = [b for b in items if b.get("barcode") == barcode]
            items = [b for b in items if matches_archive_reason(b, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"boxes": page, "nextToken": next_token}

        @app.post("/api/v2/boxes", status_code=201)
        async def create_box(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            name = str(body.get("name") or "").strip()
            if not name:
                raise benchling_error(400, "invalid_request_error", "Box 'name' is required.")
            project_id = str(body["projectId"]) if body.get("projectId") else None
            if project_id:
                if ctx.store["projects"].get(project_id) is None:
                    raise benchling_error(404, "not_found", f"Project '{project_id}' not found.")
                require_write_project(ctx, principal, project_id)

            size = body.get("size") if isinstance(body.get("size"), dict) else {}
            try:
                rows = int(body.get("rows", size.get("rows", 8)))
                columns = int(body.get("columns", size.get("columns", 12)))
            except (TypeError, ValueError) as exc:
                raise benchling_error(
                    400, "invalid_request_error", "'rows' and 'columns' must be integers."
                ) from exc
            if not (1 <= rows <= 26) or not (1 <= columns <= 24):
                raise benchling_error(
                    400, "invalid_request_error", "Box grid dimensions must be rows 1..26 and columns 1..24."
                )

            barcode = (
                str(body["barcode"]).strip() if body.get("barcode") else ctx.ids.prefixed("BOX", 8, sep="-")
            )
            if any(b.get("barcode") == barcode for b in ctx.store["boxes"].values()):
                raise benchling_error(409, "conflict", f"Box barcode '{barcode}' already exists.")

            now_iso = isoformat_z(ctx.clock.now())
            box_id = ctx.ids.prefixed("box", 10)
            box: Record = {
                "id": box_id,
                "name": name,
                "barcode": barcode,
                "projectId": project_id,
                "parentStorageId": body.get("parentStorageId"),
                "rows": rows,
                "columns": columns,
                "size": {"rows": rows, "columns": columns},
                "emptyPositions": rows * columns,
                "filledPositions": 0,
                "positions": {},
                "fields": normalize_fields(body.get("fields")),
                "archiveRecord": None,
                "creator": principal.as_creator(),
                "createdAt": now_iso,
                "modifiedAt": now_iso,
            }
            ctx.store["boxes"].put(box)
            await emit_event(ctx, "v2.box.created", {"boxId": box_id, "name": name, "barcode": barcode})
            return box

        @app.get("/api/v2/boxes/{box_id}")
        async def get_box(request: Request, box_id: str) -> Record:
            principal = authenticate(request, ctx)
            box = ctx.store["boxes"].get(box_id)
            if box is None:
                raise benchling_error(404, "not_found", f"Box '{box_id}' not found.")
            require_read_resource(ctx, principal, box)
            return box

        @app.patch("/api/v2/boxes/{box_id}")
        async def patch_box(request: Request, box_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            box = ctx.store["boxes"].get(box_id)
            if box is None:
                raise benchling_error(404, "not_found", f"Box '{box_id}' not found.")
            require_write_resource(ctx, principal, box)
            if "name" in body:
                name = str(body["name"] or "").strip()
                if not name:
                    raise benchling_error(400, "invalid_request_error", "Box 'name' cannot be empty.")
                box["name"] = name
            if body.get("barcode"):
                new_bc = str(body["barcode"]).strip()
                if any(b["id"] != box_id and b.get("barcode") == new_bc for b in ctx.store["boxes"].values()):
                    raise benchling_error(409, "conflict", f"Box barcode '{new_bc}' already exists.")
                box["barcode"] = new_bc
            if "parentStorageId" in body:
                box["parentStorageId"] = body["parentStorageId"]
            if "fields" in body:
                box["fields"] = merge_fields(box.get("fields") or {}, body["fields"])
            box["modifiedAt"] = isoformat_z(ctx.clock.now())
            await emit_event(ctx, "v2.box.updated", {"boxId": box_id})
            return box

        # ------------------------------------------------------------------
        # Containers (CRUD, checkout, checkin, transfer, bulk-create)
        # ------------------------------------------------------------------
        @app.get("/api/v2/containers")
        async def list_containers(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [c for c in ctx.store["containers"].values() if can_read_resource(ctx, principal, c)]
            if parent_id := q.get("parentStorageId"):
                items = [c for c in items if c.get("parentStorageId") == parent_id]
            if project_id := q.get("projectId"):
                items = [c for c in items if c.get("projectId") == project_id]
            if schema_id := q.get("schemaId"):
                items = [c for c in items if (c.get("schema") or {}).get("id") == schema_id]
            if barcode := q.get("barcode"):
                items = [c for c in items if c.get("barcode") == barcode]
            if name := q.get("name"):
                items = [c for c in items if name.lower() in c["name"].lower()]
            if entity_id := q.get("entityId"):
                items = [c for c in items if any(x["entityId"] == entity_id for x in c.get("contents") or [])]
            if checkout_status := q.get("checkoutStatus"):
                want = checkout_status.upper()
                if want == "CHECKED_OUT":
                    items = [c for c in items if c.get("checkoutRecord") is not None]
                elif want == "AVAILABLE":
                    items = [c for c in items if c.get("checkoutRecord") is None]
            items = [c for c in items if matches_archive_reason(c, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"containers": page, "nextToken": next_token}

        @app.post("/api/v2/containers", status_code=201)
        async def create_container(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            with ctx.store.lock:
                record, placement = _build_container_record(ctx, principal, body)
                ctx.store["containers"].put(record)
                if placement is not None:
                    box = ctx.store["boxes"].get(placement[0])
                    assert box is not None
                    box["positions"][placement[1]] = record["id"]
                    sync_box_counts(box)
            await emit_event(
                ctx,
                "v2.container.created",
                {
                    "containerId": record["id"],
                    "barcode": record["barcode"],
                    "parentStorageId": record["parentStorageId"],
                },
            )
            return record

        @app.post("/api/v2/containers:bulk-create", status_code=202)
        async def bulk_create_containers(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            specs = body.get("containers")
            if not isinstance(specs, list) or not specs:
                raise benchling_error(400, "invalid_request_error", "'containers' must be a non-empty list.")
            with ctx.store.lock:
                seen_slots: set[tuple[str, str]] = set()
                seen_barcodes: set[str] = set()
                prepared: list[tuple[Record, tuple[str, str] | None]] = []
                for spec in specs:
                    if not isinstance(spec, dict):
                        raise benchling_error(
                            400, "invalid_request_error", "Each container spec must be an object."
                        )
                    prepared.append(
                        _build_container_record(
                            ctx,
                            principal,
                            spec,
                            seen_slots=seen_slots,
                            seen_barcodes=seen_barcodes,
                        )
                    )
                created: list[Record] = []
                for record, placement in prepared:
                    ctx.store["containers"].put(record)
                    if placement is not None:
                        box = ctx.store["boxes"].get(placement[0])
                        assert box is not None
                        box["positions"][placement[1]] = record["id"]
                        sync_box_counts(box)
                    created.append(record)

                task_id = ctx.ids.prefixed("tsk", 16)
                ctx.store["tasks"].put(
                    {
                        "id": task_id,
                        "status": "SUCCEEDED",
                        "message": f"Created {len(created)} containers.",
                        "response": {"containers": copy.deepcopy(created)},
                        "errors": [],
                        "createdAt": isoformat_z(ctx.clock.now()),
                    }
                )
            await emit_event(
                ctx,
                "v2.container.bulkCreated",
                {"taskId": task_id, "containerIds": [c["id"] for c in created]},
            )
            return {"taskId": task_id}

        @app.post("/api/v2/containers:checkout")
        async def checkout_containers(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            raw_ids = body.get("containerIds")
            if raw_ids is None and body.get("containerId"):
                raw_ids = [body["containerId"]]
            if not isinstance(raw_ids, list) or not raw_ids:
                raise benchling_error(
                    400, "invalid_request_error", "'containerIds' must be a non-empty list."
                )
            assignee = _resolve_user_summary(ctx, body.get("assigneeId"), principal)
            comment = str(body.get("comment") or "")
            targets: list[Record] = []
            for cid in raw_ids:
                con = ctx.store["containers"].get(str(cid))
                if con is None:
                    raise benchling_error(404, "not_found", f"Container '{cid}' not found.")
                require_write_resource(ctx, principal, con)
                if con.get("checkoutRecord") is not None:
                    raise benchling_error(
                        400,
                        "invalid_request_error",
                        f"Container '{cid}' is already checked out.",
                    )
                targets.append(con)

            now_iso = isoformat_z(ctx.clock.now())
            with ctx.store.lock:
                for con in targets:
                    if con.get("parentStorageId"):
                        ctx.store["_container_storage"].put(
                            {
                                "id": con["id"],
                                "parentStorageId": con["parentStorageId"],
                                "position": con.get("position"),
                            }
                        )
                    remove_container_from_box(ctx, con)
                    con["parentStorageId"] = None
                    con["position"] = None
                    con["checkoutRecord"] = {
                        "status": "CHECKED_OUT",
                        "assignee": assignee,
                        "comment": comment,
                        "checkedOutAt": now_iso,
                    }
                    con["modifiedAt"] = now_iso

            await emit_event(
                ctx,
                "v2.container.checkedOut",
                {"containerIds": [c["id"] for c in targets], "assigneeId": assignee["id"]},
            )
            return {"containers": targets}

        @app.post("/api/v2/containers:checkin")
        async def checkin_containers(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            items_in: list[Record] = []
            if isinstance(body.get("containers"), list) and body["containers"]:
                items_in = list(body["containers"])
            else:
                raw_ids = body.get("containerIds")
                if raw_ids is None and body.get("containerId"):
                    raw_ids = [body["containerId"]]
                if not isinstance(raw_ids, list) or not raw_ids:
                    raise benchling_error(
                        400,
                        "invalid_request_error",
                        "Provide 'containers' or 'containerIds' to check in.",
                    )
                for cid in raw_ids:
                    items_in.append(
                        {
                            "containerId": cid,
                            "parentStorageId": body.get("parentStorageId"),
                            "position": body.get("position"),
                        }
                    )

            resolved: list[tuple[Record, str | None, str | None]] = []
            for entry in items_in:
                if not isinstance(entry, dict) or not entry.get("containerId"):
                    raise benchling_error(
                        400, "invalid_request_error", "Each check-in entry requires 'containerId'."
                    )
                cid = str(entry["containerId"])
                con = ctx.store["containers"].get(cid)
                if con is None:
                    raise benchling_error(404, "not_found", f"Container '{cid}' not found.")
                require_write_resource(ctx, principal, con)
                target_box = entry.get("parentStorageId")
                target_pos = entry.get("position") or entry.get("gridPosition")
                if not target_box:
                    prev = ctx.store["_container_storage"].get(cid)
                    if prev:
                        target_box = prev.get("parentStorageId")
                        target_pos = prev.get("position")
                if target_box:
                    if not target_pos:
                        raise benchling_error(
                            400,
                            "invalid_request_error",
                            f"Grid 'position' is required when checking container '{cid}' into box '{target_box}'.",
                        )
                    box, norm_pos = check_box_slot_available(
                        ctx, str(target_box), target_pos, ignore_container_id=cid
                    )
                    require_write_project(ctx, principal, box.get("projectId"))
                    resolved.append((con, box["id"], norm_pos))
                else:
                    resolved.append((con, None, None))

            now_iso = isoformat_z(ctx.clock.now())
            updated: list[Record] = []
            with ctx.store.lock:
                for con, box_id, pos in resolved:
                    if box_id and pos:
                        place_container_in_box(ctx, con, box_id, pos)
                    con["checkoutRecord"] = None
                    con["modifiedAt"] = now_iso
                    ctx.store["_container_storage"].delete(con["id"])
                    updated.append(con)

            await emit_event(
                ctx,
                "v2.container.checkedIn",
                {"containerIds": [c["id"] for c in updated]},
            )
            return {"containers": updated}

        @app.post("/api/v2/containers:transfer")
        async def transfer_containers(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            single_mode = False
            if isinstance(body.get("transfers"), list) and body["transfers"]:
                raw_transfers = body["transfers"]
            elif body.get("sourceContainerId") and body.get("destinationContainerId"):
                raw_transfers = [body]
                single_mode = True
            else:
                raise benchling_error(
                    400,
                    "invalid_request_error",
                    "Provide 'transfers' list or 'sourceContainerId' and 'destinationContainerId'.",
                )

            results: list[Record] = []
            touched: list[Record] = []
            with ctx.store.lock:
                for item in raw_transfers:
                    if not isinstance(item, dict):
                        raise benchling_error(
                            400, "invalid_request_error", "Each transfer must be an object."
                        )
                    src_id = str(item.get("sourceContainerId") or "")
                    dst_id = str(item.get("destinationContainerId") or "")
                    source = ctx.store["containers"].get(src_id)
                    if source is None:
                        raise benchling_error(404, "not_found", f"Source container '{src_id}' not found.")
                    destination = ctx.store["containers"].get(dst_id)
                    if destination is None:
                        raise benchling_error(
                            404, "not_found", f"Destination container '{dst_id}' not found."
                        )
                    require_write_resource(ctx, principal, source)
                    require_write_resource(ctx, principal, destination)

                    vol = parse_volume(
                        item.get("transferVolume") or item.get("volume"),
                        required=True,
                        allow_zero=False,
                    )
                    assert vol is not None
                    final_conc = item.get("finalConcentration")
                    if final_conc is not None and (
                        not isinstance(final_conc, dict)
                        or "value" not in final_conc
                        or "units" not in final_conc
                    ):
                        raise benchling_error(
                            400,
                            "invalid_request_error",
                            "'finalConcentration' must be '{value, units}'.",
                        )
                    conc_obj = (
                        {"value": float(final_conc["value"]), "units": str(final_conc["units"])}
                        if final_conc is not None
                        else None
                    )
                    summary = execute_transfer(
                        ctx,
                        source=source,
                        destination=destination,
                        transfer_volume=vol,
                        source_entity_id=str(item["sourceEntityId"]) if item.get("sourceEntityId") else None,
                        final_concentration=conc_obj,
                    )
                    results.append(summary)
                    touched = [source, destination]

            await emit_event(ctx, "v2.container.transferred", {"transfers": results})
            if single_mode:
                return {
                    "transfers": results,
                    "sourceContainer": touched[0],
                    "destinationContainer": touched[1],
                }
            return {"transfers": results}

        @app.get("/api/v2/containers/{container_id}")
        async def get_container(request: Request, container_id: str) -> Record:
            principal = authenticate(request, ctx)
            con = ctx.store["containers"].get(container_id)
            if con is None:
                raise benchling_error(404, "not_found", f"Container '{container_id}' not found.")
            require_read_resource(ctx, principal, con)
            return con

        @app.patch("/api/v2/containers/{container_id}")
        async def patch_container(request: Request, container_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            con = ctx.store["containers"].get(container_id)
            if con is None:
                raise benchling_error(404, "not_found", f"Container '{container_id}' not found.")
            require_write_resource(ctx, principal, con)
            with ctx.store.lock:
                if "name" in body:
                    name = str(body["name"] or "").strip()
                    if not name:
                        raise benchling_error(
                            400, "invalid_request_error", "Container 'name' cannot be empty."
                        )
                    con["name"] = name
                if body.get("barcode"):
                    bc = str(body["barcode"]).strip()
                    if any(
                        c["id"] != container_id and c.get("barcode") == bc
                        for c in ctx.store["containers"].values()
                    ):
                        raise benchling_error(409, "conflict", f"Container barcode '{bc}' already exists.")
                    con["barcode"] = bc
                if "volume" in body:
                    con["volume"] = parse_volume(body["volume"], required=False, allow_zero=True)
                if "contents" in body:
                    con["contents"] = normalize_contents(body["contents"])
                if "fields" in body:
                    con["fields"] = merge_fields(con.get("fields") or {}, body["fields"])
                if "parentStorageId" in body or "position" in body or "gridPosition" in body:
                    target_box = body.get("parentStorageId", con.get("parentStorageId"))
                    target_pos = body.get("position") or body.get("gridPosition") or con.get("position")
                    if target_box is None:
                        remove_container_from_box(ctx, con)
                        con["parentStorageId"] = None
                        con["position"] = None
                    else:
                        if not target_pos:
                            raise benchling_error(
                                400,
                                "invalid_request_error",
                                "Grid 'position' is required when moving container into a box.",
                            )
                        box = ctx.store["boxes"].get(str(target_box))
                        if box is None:
                            raise benchling_error(404, "not_found", f"Box '{target_box}' not found.")
                        require_write_project(ctx, principal, box.get("projectId"))
                        place_container_in_box(ctx, con, box["id"], target_pos)
                con["modifiedAt"] = isoformat_z(ctx.clock.now())
            await emit_event(ctx, "v2.container.updated", {"containerId": container_id})
            return con

        # ------------------------------------------------------------------
        # Assay Results
        # ------------------------------------------------------------------
        @app.get("/api/v2/assay-results")
        async def list_assay_results(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [r for r in ctx.store["assay_results"].values() if can_read_resource(ctx, principal, r)]
            if schema_id := q.get("schemaId"):
                items = [r for r in items if (r.get("schema") or {}).get("id") == schema_id]
            if project_id := q.get("projectId"):
                items = [r for r in items if r.get("projectId") == project_id]
            if entity_ids_raw := q.get("entityIds"):
                wanted = {x.strip() for x in entity_ids_raw.split(",") if x.strip()}
                items = [r for r in items if r.get("entityId") in wanted]
            if entity_id := q.get("entityId"):
                items = [r for r in items if r.get("entityId") == entity_id]
            if order_id := q.get("orderId"):
                items = [r for r in items if field_value(r, "order_id") == order_id]
            if acc := q.get("accessionNumber"):
                items = [r for r in items if field_value(r, "accession_number") == acc]
            if analyte := q.get("analyteCode"):
                items = [r for r in items if field_value(r, "analyte_code") == analyte]
            if flag := q.get("flag"):
                items = [r for r in items if field_value(r, "flag") == flag]
            if inst_id := q.get("instrumentId"):
                items = [r for r in items if field_value(r, "instrument_id") == inst_id]
            items = [r for r in items if matches_archive_reason(r, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"assayResults": page, "nextToken": next_token}

        @app.post("/api/v2/assay-results", status_code=201)
        async def create_assay_results(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            if isinstance(body.get("assayResults"), list):
                items_in = body["assayResults"]
                if not items_in:
                    raise benchling_error(
                        400, "invalid_request_error", "'assayResults' must be a non-empty list."
                    )
                created = [_create_assay_result_record(ctx, principal, item) for item in items_in]
                for rec in created:
                    await emit_event(
                        ctx,
                        "v2.assayResult.created",
                        {
                            "assayResultId": rec["id"],
                            "schemaId": rec["schema"]["id"],
                            "entityId": rec.get("entityId"),
                        },
                    )
                return {"assayResults": created}
            created_one = _create_assay_result_record(ctx, principal, body)
            await emit_event(
                ctx,
                "v2.assayResult.created",
                {
                    "assayResultId": created_one["id"],
                    "schemaId": created_one["schema"]["id"],
                    "entityId": created_one.get("entityId"),
                },
            )
            return created_one

        @app.post("/api/v2/assay-results:archive")
        async def archive_assay_results(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            ids = body.get("assayResultIds")
            if not isinstance(ids, list) or not ids:
                raise benchling_error(
                    400, "invalid_request_error", "'assayResultIds' must be a non-empty list."
                )
            reason = str(body.get("reason") or "Made in error").strip() or "Made in error"
            targets: list[Record] = []
            for arid in ids:
                res = ctx.store["assay_results"].get(str(arid))
                if res is None:
                    raise benchling_error(404, "not_found", f"Assay result '{arid}' not found.")
                require_write_resource(ctx, principal, res)
                targets.append(res)
            now_iso = isoformat_z(ctx.clock.now())
            for res in targets:
                res["archiveRecord"] = {"reason": reason}
                res["modifiedAt"] = now_iso
            archived_ids = [r["id"] for r in targets]
            await emit_event(
                ctx,
                "v2.assayResult.archived",
                {"assayResultIds": archived_ids, "reason": reason},
            )
            return {"assayResultIds": archived_ids}

        @app.get("/api/v2/assay-results/{result_id}")
        async def get_assay_result(request: Request, result_id: str) -> Record:
            principal = authenticate(request, ctx)
            res = ctx.store["assay_results"].get(result_id)
            if res is None:
                raise benchling_error(404, "not_found", f"Assay result '{result_id}' not found.")
            require_read_resource(ctx, principal, res)
            return res

        # ------------------------------------------------------------------
        # Notebook Entries
        # ------------------------------------------------------------------
        @app.get("/api/v2/entries")
        async def list_entries(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [e for e in ctx.store["entries"].values() if can_read_resource(ctx, principal, e)]
            if folder_id := q.get("folderId"):
                items = [e for e in items if e.get("folderId") == folder_id]
            if project_id := q.get("projectId"):
                items = [e for e in items if e.get("projectId") == project_id]
            if name := q.get("name"):
                items = [e for e in items if name.lower() in e["name"].lower()]
            if author_ids := q.get("authorIds"):
                wanted = {a.strip() for a in author_ids.split(",") if a.strip()}
                items = [e for e in items if any(a["id"] in wanted for a in e.get("authors") or [])]
            items = [e for e in items if matches_archive_reason(e, q.get("archiveReason"))]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"entries": page, "nextToken": next_token}

        @app.post("/api/v2/entries", status_code=201)
        async def create_entry(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            name = str(body.get("name") or "").strip()
            if not name:
                raise benchling_error(400, "invalid_request_error", "Entry 'name' is required.")
            folder_id, project_id = _resolve_folder_and_project(
                ctx, body.get("folderId"), body.get("projectId"), require_folder=True
            )
            require_write_project(ctx, principal, project_id, folder_id=folder_id)

            raw_authors = body.get("authorIds")
            if isinstance(raw_authors, list) and raw_authors:
                authors = [_resolve_user_summary(ctx, str(aid), principal) for aid in raw_authors]
            else:
                authors = [principal.as_creator()]

            now = ctx.clock.now()
            now_iso = isoformat_z(now)
            ent_id = ctx.ids.prefixed("etr", 12)
            seq_no = ctx.ids.sequence("entry_display", start=100)
            tenant_host = f"https://{ctx.world.org.slug}.benchling.com"
            entry: Record = {
                "id": ent_id,
                "displayId": f"EXP{now.year % 100:02d}{seq_no:05d}",
                "name": name,
                "folderId": folder_id,
                "projectId": project_id,
                "authors": authors,
                "days": _normalize_days(body.get("days"), body.get("notes"), ctx),
                "fields": normalize_fields(body.get("fields")),
                "reviewRecord": body.get("reviewRecord") or {"status": "IN_PROGRESS"},
                "archiveRecord": None,
                "creator": principal.as_creator(),
                "createdAt": now_iso,
                "modifiedAt": now_iso,
                "webURL": f"{tenant_host}/entries/{ent_id}",
            }
            ctx.store["entries"].put(entry)
            await emit_event(
                ctx,
                "v2.entry.created",
                {"entryId": ent_id, "displayId": entry["displayId"], "projectId": project_id},
            )
            return entry

        @app.get("/api/v2/entries/{entry_id}")
        async def get_entry(request: Request, entry_id: str) -> Record:
            principal = authenticate(request, ctx)
            entry = ctx.store["entries"].get(entry_id)
            if entry is None:
                raise benchling_error(404, "not_found", f"Entry '{entry_id}' not found.")
            require_read_resource(ctx, principal, entry)
            return entry

        @app.patch("/api/v2/entries/{entry_id}")
        async def patch_entry(request: Request, entry_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            entry = ctx.store["entries"].get(entry_id)
            if entry is None:
                raise benchling_error(404, "not_found", f"Entry '{entry_id}' not found.")
            require_write_resource(ctx, principal, entry)
            if "folderId" in body and body["folderId"] is not None:
                new_fid, new_pid = _resolve_folder_and_project(ctx, str(body["folderId"]), None)
                require_write_project(ctx, principal, new_pid, folder_id=new_fid)
                entry["folderId"] = new_fid
                entry["projectId"] = new_pid
            if "name" in body:
                name = str(body["name"] or "").strip()
                if not name:
                    raise benchling_error(400, "invalid_request_error", "Entry 'name' cannot be empty.")
                entry["name"] = name
            if "fields" in body:
                entry["fields"] = merge_fields(entry.get("fields") or {}, body["fields"])
            if "days" in body or "notes" in body:
                entry["days"] = _normalize_days(body.get("days"), body.get("notes"), ctx)
            if "authorIds" in body and isinstance(body["authorIds"], list):
                entry["authors"] = [
                    _resolve_user_summary(ctx, str(aid), principal) for aid in body["authorIds"]
                ]
            if "reviewRecord" in body and isinstance(body["reviewRecord"], dict):
                entry["reviewRecord"] = body["reviewRecord"]
            entry["modifiedAt"] = isoformat_z(ctx.clock.now())
            await emit_event(ctx, "v2.entry.updated", {"entryId": entry_id})
            return entry

        # ------------------------------------------------------------------
        # Workflow Tasks
        # ------------------------------------------------------------------
        @app.get("/api/v2/workflow-tasks")
        async def list_workflow_tasks(request: Request) -> Record:
            principal = authenticate(request, ctx)
            q = request.query_params
            items = [t for t in ctx.store["workflow_tasks"].values() if can_read_resource(ctx, principal, t)]
            if status := q.get("status"):
                items = [t for t in items if t["status"] == status.upper()]
            if assignee_id := q.get("assigneeId"):
                items = [t for t in items if (t.get("assignee") or {}).get("id") == assignee_id]
            if project_id := q.get("projectId"):
                items = [t for t in items if t.get("projectId") == project_id]
            if folder_id := q.get("folderId"):
                items = [t for t in items if t.get("folderId") == folder_id]
            if order_id := q.get("orderId"):
                items = [t for t in items if field_value(t, "order_id") == order_id]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"workflowTasks": page, "nextToken": next_token}

        @app.post("/api/v2/workflow-tasks", status_code=201)
        async def create_workflow_task(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            status = str(body.get("status") or "TODO").upper()
            if status not in WORKFLOW_TASK_STATES:
                raise benchling_error(
                    400,
                    "invalid_request_error",
                    f"Invalid workflow task status '{status}'. Valid states: {', '.join(sorted(WORKFLOW_TASK_STATES))}.",
                )
            folder_id, project_id = _resolve_folder_and_project(
                ctx, body.get("folderId"), body.get("projectId"), require_folder=False
            )
            if folder_id or project_id:
                require_write_project(ctx, principal, project_id, folder_id=folder_id)

            now = ctx.clock.now()
            now_iso = isoformat_z(now)
            wt_id = ctx.ids.prefixed("wft", 12)
            seq_no = ctx.ids.sequence("workflow_task_display", start=100)
            assignee = _resolve_user_summary(ctx, body.get("assigneeId"), principal)
            name = str(body.get("name") or f"Workflow Task WF-{seq_no:04d}").strip()
            task: Record = {
                "id": wt_id,
                "displayId": f"WF-{seq_no:04d}",
                "name": name,
                "status": status,
                "projectId": project_id,
                "folderId": folder_id,
                "assignee": assignee,
                "scheduledOn": str(body.get("scheduledOn") or now.date().isoformat()),
                "completedAt": now_iso if status == "COMPLETED" else None,
                "fields": normalize_fields(body.get("fields")),
                "outputs": list(body.get("outputs") or []),
                "archiveRecord": None,
                "creator": principal.as_creator(),
                "createdAt": now_iso,
                "modifiedAt": now_iso,
            }
            ctx.store["workflow_tasks"].put(task)
            await emit_event(
                ctx,
                "v2.workflowTask.created",
                {"workflowTaskId": wt_id, "status": status, "projectId": project_id},
            )
            return task

        @app.get("/api/v2/workflow-tasks/{task_id}")
        async def get_workflow_task(request: Request, task_id: str) -> Record:
            principal = authenticate(request, ctx)
            task = ctx.store["workflow_tasks"].get(task_id)
            if task is None:
                raise benchling_error(404, "not_found", f"Workflow task '{task_id}' not found.")
            require_read_resource(ctx, principal, task)
            return task

        @app.patch("/api/v2/workflow-tasks/{task_id}")
        async def patch_workflow_task(request: Request, task_id: str, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            task = ctx.store["workflow_tasks"].get(task_id)
            if task is None:
                raise benchling_error(404, "not_found", f"Workflow task '{task_id}' not found.")
            require_write_resource(ctx, principal, task)
            prev_status = task["status"]
            if "status" in body:
                new_status = str(body["status"]).upper()
                if new_status not in WORKFLOW_TASK_STATES:
                    raise benchling_error(
                        400,
                        "invalid_request_error",
                        f"Invalid workflow task status '{new_status}'. "
                        f"Valid states: {', '.join(sorted(WORKFLOW_TASK_STATES))}.",
                    )
                task["status"] = new_status
                if new_status == "COMPLETED" and not task.get("completedAt"):
                    task["completedAt"] = isoformat_z(ctx.clock.now())
            if "name" in body and str(body["name"]).strip():
                task["name"] = str(body["name"]).strip()
            if "assigneeId" in body:
                task["assignee"] = _resolve_user_summary(ctx, body["assigneeId"], principal)
            if "scheduledOn" in body:
                task["scheduledOn"] = str(body["scheduledOn"])
            if "fields" in body:
                task["fields"] = merge_fields(task.get("fields") or {}, body["fields"])
            if "outputs" in body and isinstance(body["outputs"], list):
                task["outputs"] = list(body["outputs"])
            task["modifiedAt"] = isoformat_z(ctx.clock.now())
            event_type = (
                "v2.workflowTask.completed"
                if task["status"] == "COMPLETED" and prev_status != "COMPLETED"
                else "v2.workflowTask.updated"
            )
            await emit_event(ctx, event_type, {"workflowTaskId": task_id, "status": task["status"]})
            return task

        # ------------------------------------------------------------------
        # Async Tasks
        # ------------------------------------------------------------------
        @app.get("/api/v2/tasks/{task_id}")
        async def get_async_task(request: Request, task_id: str) -> Record:
            authenticate(request, ctx)
            task = ctx.store["tasks"].get(task_id)
            if task is None:
                raise benchling_error(404, "not_found", f"Async task '{task_id}' not found.")
            return task

        # ------------------------------------------------------------------
        # Events API & Webhooks
        # ------------------------------------------------------------------
        @app.get("/api/v2/events")
        async def list_events(request: Request) -> Record:
            authenticate(request, ctx)
            q = request.query_params
            items = ctx.store["events"].values()
            if event_types_raw := q.get("eventTypes"):
                wanted = {t.strip() for t in event_types_raw.split(",") if t.strip()}
                items = [e for e in items if e["eventType"] in wanted]
            if starting_after := q.get("startingAfter"):
                ids = [e["id"] for e in items]
                if starting_after not in ids:
                    raise benchling_error(
                        400, "invalid_request_error", f"Unknown startingAfter event '{starting_after}'."
                    )
                items = items[ids.index(starting_after) + 1 :]
            if created_gte := q.get("createdAt.gte"):
                try:
                    cutoff = parse_instant(created_gte)
                except ValueError as exc:
                    raise benchling_error(
                        400, "invalid_request_error", "Invalid 'createdAt.gte' timestamp."
                    ) from exc
                items = [e for e in items if parse_instant(e["createdAt"]) >= cutoff]
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"events": page, "nextToken": next_token}

        @app.get("/api/v2/webhooks")
        async def list_webhooks(request: Request) -> Record:
            principal = authenticate(request, ctx)
            require_admin(principal, "list webhooks")
            q = request.query_params
            items = ctx.store["webhooks"].values()
            page, next_token = paginate(items, page_size_raw=q.get("pageSize"), next_token=q.get("nextToken"))
            return {"webhooks": page, "nextToken": next_token}

        @app.post("/api/v2/webhooks", status_code=201)
        async def create_webhook(request: Request, body: Record = Body(...)) -> Record:
            principal = authenticate(request, ctx)
            require_admin(principal, "create webhooks")
            url = body.get("url")
            if not isinstance(url, str):
                raise benchling_error(400, "invalid_request_error", "Webhook 'url' is required.")
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise benchling_error(
                    400, "invalid_request_error", "Webhook 'url' must use http or https with a hostname."
                )
            event_types = body.get("eventTypes") or ["*"]
            if not isinstance(event_types, list) or not event_types:
                raise benchling_error(
                    400, "invalid_request_error", "'eventTypes' must be a non-empty list of event types."
                )
            secret = str(body.get("secret") or ctx.ids.prefixed("whsec", 24))
            wid = ctx.ids.prefixed("whk", 12)
            hook: Record = {
                "id": wid,
                "url": url,
                "eventTypes": [str(e) for e in event_types],
                "active": bool(body.get("active", True)),
                "createdAt": isoformat_z(ctx.clock.now()),
            }
            ctx.store["webhooks"].put(hook)
            ctx.store["_webhook_secrets"].put({"id": wid, "secret": secret})
            return {**hook, "secret": secret}

        @app.delete("/api/v2/webhooks/{webhook_id}", status_code=204)
        async def delete_webhook(request: Request, webhook_id: str) -> Response:
            principal = authenticate(request, ctx)
            require_admin(principal, "delete webhooks")
            if ctx.store["webhooks"].delete(webhook_id) is None:
                raise benchling_error(404, "not_found", f"Webhook '{webhook_id}' not found.")
            ctx.store["_webhook_secrets"].delete(webhook_id)
            return Response(status_code=204)


PROVIDER = Benchling()


# ---------------------------------------------------------------------------
# Control-plane actions (POST /_emulator/actions/<name>)
# ---------------------------------------------------------------------------


@PROVIDER.action("complete_workflow_task")
async def action_complete_workflow_task(ctx: ProviderContext, payload: Record) -> Record:
    """Transition a workflow task to COMPLETED and emit ``v2.workflowTask.completed``."""
    task_id = str(payload.get("workflowTaskId") or payload.get("id") or payload.get("taskId") or "")
    task = ctx.store["workflow_tasks"].get(task_id)
    if task is None:
        raise benchling_error(404, "not_found", f"Workflow task '{task_id}' not found.")
    now_iso = isoformat_z(ctx.clock.now())
    task["status"] = "COMPLETED"
    task["completedAt"] = now_iso
    task["modifiedAt"] = now_iso
    if isinstance(payload.get("outputs"), list):
        task["outputs"] = list(payload["outputs"])
    await emit_event(
        ctx,
        "v2.workflowTask.completed",
        {"workflowTaskId": task["id"], "displayId": task["displayId"], "status": "COMPLETED"},
    )
    return task


@PROVIDER.action("record_assay_result")
async def action_record_assay_result(ctx: ProviderContext, payload: Record) -> Record:
    """Record a new assay result (reconciling order/entity metadata) and emit ``v2.assayResult.created``."""
    schema: Record | None = None
    if sid := payload.get("schemaId"):
        schema = ctx.store["assay_result_schemas"].get(str(sid))
    elif panel_code := payload.get("panelCode"):
        schema = ctx.store["assay_result_schemas"].first(panelCode=str(panel_code))
    if schema is None:
        schema = next(iter(ctx.store["assay_result_schemas"].values()), None)
    if schema is None:
        raise benchling_error(404, "not_found", "No assay result schema available.")

    entity_id = str(payload["entityId"]) if payload.get("entityId") else None
    project_id = str(payload["projectId"]) if payload.get("projectId") else None
    order_id = str(payload["orderId"]) if payload.get("orderId") else None
    accession = str(payload.get("accessionNumber") or "")
    patient_mrn = str(payload.get("patientMrn") or "")

    if order_id and not entity_id:
        for ent in ctx.store["custom_entities"].values():
            if field_value(ent, "order_id") == order_id:
                entity_id = ent["id"]
                project_id = project_id or ent.get("projectId")
                accession = accession or str(field_value(ent, "accession_number") or "")
                patient_mrn = patient_mrn or str(field_value(ent, "patient_mrn") or "")
                break
    elif entity_id:
        ent = ctx.store["custom_entities"].get(entity_id)
        if ent is not None:
            project_id = project_id or ent.get("projectId")
            order_id = order_id or str(field_value(ent, "order_id") or "")
            accession = accession or str(field_value(ent, "accession_number") or "")
            patient_mrn = patient_mrn or str(field_value(ent, "patient_mrn") or "")

    fields = normalize_fields(payload.get("fields"))
    for key, val in (
        ("order_id", order_id),
        ("accession_number", accession),
        ("patient_mrn", patient_mrn),
        ("analyte_code", payload.get("analyteCode")),
        ("analyte_name", payload.get("analyteName")),
        ("value", payload.get("value")),
        ("unit", payload.get("unit")),
        ("flag", payload.get("flag", "N")),
        ("instrument_id", payload.get("instrumentId")),
        ("status", payload.get("status", "final")),
    ):
        if val is not None and val != "" and key not in fields:
            fields[key] = make_field(val)

    now_iso = isoformat_z(ctx.clock.now())
    arid = ctx.ids.prefixed("asr", 12)
    record: Record = {
        "id": arid,
        "schema": {"id": schema["id"], "name": schema["name"]},
        "projectId": project_id,
        "entityId": entity_id,
        "fields": fields,
        "archiveRecord": None,
        "creator": {"id": "api_key:system", "handle": "api_key", "name": "Benchling Automation"},
        "createdAt": now_iso,
        "modifiedAt": now_iso,
    }
    ctx.store["assay_results"].put(record)
    await emit_event(
        ctx,
        "v2.assayResult.created",
        {
            "assayResultId": arid,
            "schemaId": schema["id"],
            "entityId": entity_id,
            "orderId": order_id,
        },
    )
    return record


@PROVIDER.action("expire_container")
async def action_expire_container(ctx: ProviderContext, payload: Record) -> Record:
    """Mark a container expired & archived, and emit ``v2.container.expired``."""
    cid = str(payload.get("containerId") or payload.get("id") or "")
    con = ctx.store["containers"].get(cid)
    if con is None:
        raise benchling_error(404, "not_found", f"Container '{cid}' not found.")
    now_iso = isoformat_z(ctx.clock.now())
    reason = str(payload.get("reason") or "Expired")
    con["expired"] = True
    con["expiresAt"] = now_iso
    con["archiveRecord"] = {"reason": reason}
    con["modifiedAt"] = now_iso
    await emit_event(
        ctx,
        "v2.container.expired",
        {"containerId": cid, "barcode": con.get("barcode"), "reason": reason},
    )
    return con
