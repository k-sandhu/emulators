"""SharePoint site discovery and document-library/custom-list projections."""

from __future__ import annotations

import copy
import math
import re
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.ids import stable_guid
from emulators.core.provider import ProviderContext
from emulators.providers.microsoft import common
from emulators.providers.microsoft import drive_model as dm

SITES = "ms_sites"
LISTS = "ms_lists"
LIST_ITEMS = "ms_list_items"
COLUMNS = "ms_list_columns"
SUPPORTED_COLUMN_FACETS = (
    "text",
    "number",
    "dateTime",
    "choice",
    "personOrGroup",
    "boolean",
    "currency",
    "hyperlink",
)


def seed(ctx: ProviderContext) -> None:
    root_id = dm.site_id(ctx)
    ctx.store[SITES].put(
        {
            "id": root_id,
            "name": ctx.world.org.slug,
            "displayName": ctx.world.org.name,
            "webUrl": "https://" + dm.HOST,
            "createdDateTime": isoformat_z(ctx.world.anchor - timedelta(days=365)),
            "lastModifiedDateTime": isoformat_z(ctx.world.anchor),
            "description": "Halcyon Advisory Group intranet",
            "siteCollection": {"hostname": dm.HOST},
            "root": {},
            "_space": None,
        }
    )
    for space in ctx.world.spaces:
        if space.kind != "team":
            continue
        sid = dm.site_id(ctx, space.id)
        site = ctx.store[SITES].put(
            {
                "id": sid,
                "name": space.slug,
                "displayName": space.name,
                "webUrl": f"https://{dm.HOST}/sites/{space.slug}",
                "description": space.description,
                "createdDateTime": isoformat_z(ctx.world.anchor - timedelta(days=365)),
                "lastModifiedDateTime": isoformat_z(ctx.world.anchor),
                "siteCollection": {"hostname": dm.HOST},
                "_space": space.id,
            }
        )
        lid = stable_guid(ctx.world.seed, "list", space.id, "documents")
        ctx.store[LISTS].put(
            {
                "id": lid,
                "name": "Documents",
                "displayName": "Documents",
                "description": space.description,
                "webUrl": site["webUrl"] + "/Shared%20Documents/Forms/AllItems.aspx",
                "createdDateTime": site["createdDateTime"],
                "lastModifiedDateTime": site["lastModifiedDateTime"],
                "list": {"contentTypesEnabled": False, "hidden": False, "template": "documentLibrary"},
                "_site": sid,
                "_drive": dm.drive_id(ctx, space.id),
            }
        )
        for index, item in enumerate(
            (i for i in ctx.store[dm.ITEMS].where(_drive=dm.drive_id(ctx, space.id)) if "root" not in i), 1
        ):
            item["_list_item"] = str(index)
        add_columns(
            ctx,
            lid,
            ["Title", "FileLeafRef", "FileRef", "Created", "Modified", "AuthorLookupId", "EditorLookupId"],
        )
        if space.id == "clients":
            lid = stable_guid(ctx.world.seed, "list", space.id, "engagement-tracker")
            ctx.store[LISTS].put(
                {
                    "id": lid,
                    "name": "EngagementTracker",
                    "displayName": "Engagement Tracker",
                    "description": "Client engagement delivery tracker",
                    "webUrl": site["webUrl"] + "/Lists/EngagementTracker/AllItems.aspx",
                    "createdDateTime": site["createdDateTime"],
                    "lastModifiedDateTime": site["lastModifiedDateTime"],
                    "list": {"contentTypesEnabled": False, "hidden": False, "template": "genericList"},
                    "_site": sid,
                }
            )
            add_columns(
                ctx,
                lid,
                ["Title", "Client", "Service", "Status", "StartDate", "EndDate", "BudgetHours", "Lead"],
            )
            for index, engagement in enumerate(ctx.world.engagements, 1):
                ctx.store[LIST_ITEMS].put_as(
                    f"{lid}/{index}",
                    {
                        "id": str(index),
                        "_list": lid,
                        "createdDateTime": site["createdDateTime"],
                        "lastModifiedDateTime": site["lastModifiedDateTime"],
                        "eTag": f'"{stable_guid(lid, index)},1"',
                        "webUrl": site["webUrl"] + f"/Lists/EngagementTracker/DispForm.aspx?ID={index}",
                        "fields": {
                            "id": str(index),
                            "Title": engagement.name,
                            "Client": ctx.world.client(engagement.client_id).name,
                            "Service": engagement.service,
                            "Status": engagement.status,
                            "StartDate": engagement.start.isoformat() + "T00:00:00Z",
                            "EndDate": engagement.end.isoformat() + "T00:00:00Z",
                            "BudgetHours": engagement.budget_hours,
                            "Lead": ctx.world.person(engagement.lead_id).display_name,
                        },
                    },
                )


def add_columns(ctx: ProviderContext, lid: str, names: list[str]) -> None:
    for name in names:
        record: dict[str, Any] = {
            "id": stable_guid(lid, "column", name),
            "name": name,
            "displayName": name,
            "columnGroup": "Custom Columns",
            "description": "",
            "hidden": False,
            "readOnly": name in ("Created", "Modified", "FileRef"),
            "required": name == "Title",
            "indexed": False,
            "_list": lid,
        }
        if name == "BudgetHours":
            record["number"] = {"decimalPlaces": "none", "displayAs": "number"}
        elif name in ("StartDate", "EndDate", "Created", "Modified"):
            record["dateTime"] = {"displayAs": "default", "format": "dateTime"}
        else:
            record["text"] = {"allowMultipleLines": False, "maxLength": 255}
        ctx.store[COLUMNS].put(record)


def _column_record(ctx: ProviderContext, lid: str, payload: Any) -> dict[str, Any]:
    """Validate one Graph column definition before a list mutation is persisted."""
    if not isinstance(payload, dict):
        raise common.graph_error(400, "invalidRequest", "Each column must be an object.")
    name = payload.get("name") or payload.get("displayName")
    facets = [key for key in SUPPORTED_COLUMN_FACETS if key in payload]
    if not isinstance(name, str) or not name.strip() or len(facets) != 1:
        raise common.graph_error(
            400, "invalidRequest", "A column name and exactly one supported type are required."
        )
    if not isinstance(payload[facets[0]], dict):
        raise common.graph_error(400, "invalidRequest", f"Column facet '{facets[0]}' must be an object.")
    facet = copy.deepcopy(payload[facets[0]])
    if facets[0] == "text":
        if "maxLength" in facet and (
            not isinstance(facet["maxLength"], int)
            or isinstance(facet["maxLength"], bool)
            or facet["maxLength"] <= 0
        ):
            raise common.graph_error(400, "invalidRequest", "text.maxLength must be a positive integer.")
        if "allowMultipleLines" in facet and not isinstance(facet["allowMultipleLines"], bool):
            raise common.graph_error(400, "invalidRequest", "text.allowMultipleLines must be boolean.")
        facet.setdefault("allowMultipleLines", False)
        facet.setdefault("maxLength", 255)
    return {
        "id": stable_guid(ctx.world.seed, "runtime-column", lid, name),
        "name": name,
        "displayName": payload.get("displayName", name),
        "columnGroup": payload.get("columnGroup", "Custom Columns"),
        "description": payload.get("description", ""),
        "hidden": bool(payload.get("hidden", False)),
        "readOnly": False,
        "required": bool(payload.get("required", False)),
        "indexed": bool(payload.get("indexed", False)),
        "_list": lid,
        facets[0]: facet,
    }


def _require_list_manage(p: common.Principal) -> None:
    """Require the least-privileged delegated scope documented for list mutations."""
    scopes = {scope.removeprefix("https://graph.microsoft.com/") for scope in p.scopes}
    if "Sites.Manage.All" not in scopes:
        raise common.access_denied("Sites.Manage.All is required for list mutations.")


def require_site(
    ctx: ProviderContext, sid: str, p: common.Principal, *, write: bool = False
) -> dict[str, Any]:
    site = ctx.store[SITES].get(dm.site_id(ctx) if sid in ("root", dm.HOST) else sid)
    if site is None:
        raise common.item_not_found()
    if site["_space"]:
        drive = dm.drive_for_site(ctx, site["id"])
        dm.require_item(ctx, drive["id"], drive["_root"], p, write=write)
    elif p.delegated and (not p.person_id or ctx.world.person(p.person_id).is_external):
        raise common.item_not_found()
    elif write and p.delegated:
        person = ctx.world.person(p.person_id) if p.person_id else None
        if not person or not person.is_admin:
            raise common.access_denied()
    return site


def visible(ctx: ProviderContext, site: dict[str, Any], p: common.Principal) -> bool:
    if p.app_only:
        return True
    if not site["_space"]:
        return bool(p.person_id and not ctx.world.person(p.person_id).is_external)
    drive = dm.drive_for_site(ctx, site["id"])
    return dm.role_for(ctx, dm.root_item(ctx, drive), p) is not None


def library_items(ctx: ProviderContext, listing: dict[str, Any], p: common.Principal) -> list[dict[str, Any]]:
    records = []
    for item in ctx.store[dm.ITEMS].where(_drive=listing["_drive"]):
        if "root" in item or item.get("_deleted") or not dm.role_for(ctx, item, p):
            continue
        if "_list_item" not in item:
            item["_list_item"] = str(
                max(
                    (
                        int(i.get("_list_item", "0"))
                        for i in ctx.store[dm.ITEMS].where(_drive=listing["_drive"])
                    ),
                    default=0,
                )
                + 1
            )
        records.append(
            {
                "id": item["_list_item"],
                "createdDateTime": item["createdDateTime"],
                "lastModifiedDateTime": item["lastModifiedDateTime"],
                "createdBy": item["createdBy"],
                "lastModifiedBy": item["lastModifiedBy"],
                "webUrl": item["webUrl"],
                "eTag": item["eTag"],
                "_drive_item": item["id"],
                "fields": {
                    "id": item["_list_item"],
                    "Title": item.get("_fields", {}).get("Title", item["name"]),
                    "FileLeafRef": item["name"],
                    "FileRef": "/sites/"
                    + ctx.world.space(ctx.store[dm.DRIVES].get(item["_drive"])["_space"]).slug
                    + "/Shared Documents/"
                    + item["_path"],
                    "Created": item["createdDateTime"],
                    "Modified": item["lastModifiedDateTime"],
                    **item.get("_fields", {}),
                },
            }
        )
    return records


def list_wire(request: Request, ctx: ProviderContext, item: dict[str, Any]) -> dict[str, Any]:
    record = dm.public(item)
    expand = request.query_params.get("$expand", request.query_params.get("expand", ""))
    if "fields" not in expand:
        record.pop("fields", None)
    elif "fields" in record and (match := re.search(r"fields\(\$?select=([^)]*)\)", expand)):
        names = {n.strip() for n in match.group(1).split(",")} | {"id"}
        record["fields"] = {k: v for k, v in record["fields"].items() if k in names}
    if "driveItem" in expand and item.get("_drive_item"):
        record["driveItem"] = dm.wire_item(request, ctx, ctx.store[dm.ITEMS].get(item["_drive_item"]))
    return record


async def list_dispatch(
    request: Request, ctx: ProviderContext, site: dict[str, Any], tail: str, p: common.Principal
) -> Any:
    parts = tail.strip("/").split("/")
    listings = ctx.store[LISTS].where(_site=site["id"])
    if not tail:
        if request.method == "GET":
            return dm.collection(request, listings, context="Collection(list)")
        if request.method == "POST":
            if p.app_only:
                raise common.graph_error(
                    405, "methodNotAllowed", "The HTTP method is not allowed on this resource."
                )
            _require_list_manage(p)
            require_site(ctx, site["id"], p, write=True)
            payload = await dm.json_body(request)
            listings = ctx.store[LISTS].where(_site=site["id"])
            name = payload.get("displayName")
            definition = payload.get("list", {})
            if not isinstance(name, str) or not name.strip() or not isinstance(definition, dict):
                raise common.graph_error(400, "invalidRequest", "displayName and list are required.")
            template = definition.get("template", "genericList")
            if template != "genericList":
                raise common.graph_error(
                    400, "invalidRequest", "Only the genericList template is supported for new lists."
                )
            inline_columns = payload.get("columns", [])
            if not isinstance(inline_columns, list):
                raise common.graph_error(400, "invalidRequest", "columns must be an array.")
            if any(existing["name"].casefold() == name.casefold() for existing in listings):
                raise common.graph_error(409, "nameAlreadyExists", "A list with this name already exists.")
            list_id = stable_guid(ctx.world.seed, "runtime-list", site["id"], name)
            column_records = [_column_record(ctx, list_id, {"name": "Title", "text": {}, "required": True})]
            seen_columns = {"title"}
            for column_payload in inline_columns:
                column = _column_record(ctx, list_id, column_payload)
                column_key = column["name"].casefold()
                if column_key in seen_columns:
                    raise common.graph_error(
                        409, "nameAlreadyExists", "A column with this name already exists."
                    )
                seen_columns.add(column_key)
                column_records.append(column)
            timestamp = isoformat_z(ctx.clock.now())
            listing = {
                "id": list_id,
                "name": name,
                "displayName": name,
                "description": payload.get("description", ""),
                "webUrl": site["webUrl"] + "/Lists/" + name.replace(" ", "") + "/AllItems.aspx",
                "createdDateTime": timestamp,
                "lastModifiedDateTime": timestamp,
                "list": {
                    "contentTypesEnabled": bool(definition.get("contentTypesEnabled", False)),
                    "hidden": bool(definition.get("hidden", False)),
                    "template": template,
                },
                "_site": site["id"],
            }
            ctx.store[LISTS].put(listing)
            for column in column_records:
                ctx.store[COLUMNS].put(column)
            return JSONResponse(dm.public(listing), status_code=201)
        raise common.graph_error(405, "methodNotAllowed", "The HTTP method is not allowed on this resource.")
    listing = next((r for r in listings if r["id"] == parts[0] or r["name"] == parts[0]), None)
    if listing is None:
        raise common.item_not_found()
    if len(parts) == 1 and request.method == "GET":
        record = dm.public(listing)
        if "columns" in request.query_params.get("$expand", ""):
            record["columns"] = [dm.public(c) for c in ctx.store[COLUMNS].where(_list=listing["id"])]
        return dm.single(request, record, "list")
    if len(parts) == 1:
        raise common.graph_error(405, "methodNotAllowed", "The HTTP method is not allowed on this resource.")
    if len(parts) > 1 and parts[1] == "columns" and request.method == "POST" and len(parts) == 2:
        _require_list_manage(p)
        require_site(ctx, site["id"], p, write=True)
        payload = await dm.json_body(request)
        if ctx.store[LISTS].get(listing["id"]) is not listing:
            raise common.item_not_found()
        column = _column_record(ctx, listing["id"], payload)
        name = column["name"]
        columns = ctx.store[COLUMNS].where(_list=listing["id"])
        if any(column["name"].casefold() == name.casefold() for column in columns):
            raise common.graph_error(409, "nameAlreadyExists", "A column with this name already exists.")
        ctx.store[COLUMNS].put(column)
        return JSONResponse(dm.public(column), status_code=201)
    if len(parts) > 1 and parts[1] == "columns" and request.method == "GET":
        columns = ctx.store[COLUMNS].where(_list=listing["id"])
        if len(parts) == 2:
            return dm.collection(request, columns, context="Collection(columnDefinition)")
        column = next((c for c in columns if c["id"] == parts[2] or c["name"] == parts[2]), None)
        if column:
            return dm.single(request, column, "columnDefinition")
        raise common.item_not_found()
    if len(parts) < 2 or parts[1] != "items":
        raise common.item_not_found()
    records = (
        library_items(ctx, listing, p)
        if listing.get("_drive")
        else ctx.store[LIST_ITEMS].where(_list=listing["id"])
    )
    if len(parts) == 2:
        if request.method == "GET":
            result = dm.collection(
                request,
                records,
                context="Collection(listItem)",
                search_fields=("fields/Title",),
            )
            sources = {r["id"]: r for r in records}
            result["value"] = [
                list_wire(request, ctx, {**r, "_drive_item": sources[r["id"]].get("_drive_item")})
                for r in result["value"]
            ]
            return result
        if request.method == "POST":
            require_site(ctx, site["id"], p, write=True)
            if listing.get("_drive"):
                raise common.graph_error(
                    400, "invalidRequest", "Use the drive API to create document-library items."
                )
            payload = await dm.json_body(request)
            fields = payload.get("fields")
            if not isinstance(fields, dict) or not fields.get("Title"):
                raise common.graph_error(400, "invalidRequest", "fields.Title is required.")
            validate_fields(ctx, listing, fields)
            counter = "ms_list_next:" + listing["id"]
            last = max(ctx.store.meta.get(counter, 0), max((int(r["id"]) for r in records), default=0))
            iid = str(last + 1)
            ctx.store.meta[counter] = last + 1
            timestamp = isoformat_z(ctx.clock.now())
            item = {
                "id": iid,
                "_list": listing["id"],
                "createdDateTime": timestamp,
                "lastModifiedDateTime": timestamp,
                "fields": {"id": iid, **fields},
                "eTag": f'"{stable_guid(listing["id"], iid)},1"',
                "webUrl": listing["webUrl"].replace("AllItems.aspx", f"DispForm.aspx?ID={iid}"),
            }
            ctx.store[LIST_ITEMS].put_as(listing["id"] + "/" + iid, item)
            await common.publish_change(
                ctx, f"sites/{site['id']}/lists/{listing['id']}", "updated", dm.public(item)
            )
            return JSONResponse(dm.public(item), status_code=201)
    if len(parts) < 3:
        raise common.graph_error(405, "methodNotAllowed", "The HTTP method is not allowed on this resource.")
    item = next((r for r in records if r["id"] == parts[2]), None)
    if item is None:
        raise common.item_not_found()
    op = "/".join(parts[3:])
    if request.method == "GET":
        if op == "fields":
            return common.single_response(request, item["fields"], context="fieldValueSet")
        if op == "driveItem" and item.get("_drive_item"):
            return dm.single(
                request, dm.wire_item(request, ctx, ctx.store[dm.ITEMS].get(item["_drive_item"])), "driveItem"
            )
        if not op:
            return dm.single(request, list_wire(request, ctx, item), "listItem")
    if request.method == "PATCH" and op in ("", "fields"):
        require_site(ctx, site["id"], p, write=True)
        payload = await dm.json_body(request)
        fields = payload if op else payload.get("fields", {})
        validate_fields(ctx, listing, fields)
        if request.headers.get("if-match") not in (None, "*", item["eTag"]):
            raise common.graph_error(412, "preconditionFailed", "The item has changed.")
        item["fields"].update(fields)
        item["lastModifiedDateTime"] = isoformat_z(ctx.clock.now())
        if listing.get("_drive"):
            source = dm.require_item(ctx, listing["_drive"], item["_drive_item"], p, write=True)
            source.setdefault("_fields", {}).update(fields)
            await dm.changed(ctx, source)
        else:
            revision = int(item["eTag"].rstrip('"').rsplit(",", 1)[1]) + 1
            item["eTag"] = f'"{stable_guid(listing["id"], item["id"])},{revision}"'
            await common.publish_change(
                ctx, f"sites/{site['id']}/lists/{listing['id']}", "updated", dm.public(item)
            )
        return item["fields"] if op else dm.public(item)
    if request.method == "DELETE" and not op:
        require_site(ctx, site["id"], p, write=True)
        if listing.get("_drive"):
            from emulators.providers.microsoft.drive import delete_item

            await delete_item(ctx, ctx.store[dm.ITEMS].get(item["_drive_item"]), p)
        else:
            ctx.store[LIST_ITEMS].delete(listing["id"] + "/" + item["id"])
        return Response(status_code=204)
    raise common.graph_error(405, "methodNotAllowed", "The HTTP method is not allowed on this resource.")


def validate_fields(ctx: ProviderContext, listing: dict[str, Any], fields: Any) -> None:
    if not isinstance(fields, dict):
        raise common.graph_error(400, "invalidRequest", "fields must be an object.")
    columns = {c["name"]: c for c in ctx.store[COLUMNS].where(_list=listing["id"])}
    for name, value in fields.items():
        if name not in columns or columns[name]["readOnly"] or name in ("FileLeafRef", "id"):
            raise common.graph_error(400, "invalidRequest", f"Field '{name}' is not writable.")
        if "number" in columns[name] and (not isinstance(value, (float, int)) or isinstance(value, bool)):
            raise common.graph_error(400, "invalidRequest", f"Field '{name}' must be numeric.")
        if "text" in columns[name] and value is not None and not isinstance(value, str):
            raise common.graph_error(400, "invalidRequest", f"Field '{name}' must be a string.")
        if (
            "text" in columns[name]
            and isinstance(value, str)
            and len(value) > columns[name]["text"]["maxLength"]
        ):
            raise common.graph_error(400, "invalidRequest", f"Field '{name}' exceeds its maximum length.")
        if "number" in columns[name] and isinstance(value, float) and not math.isfinite(value):
            raise common.graph_error(400, "invalidRequest", f"Field '{name}' must be finite.")
        if "dateTime" in columns[name] and value is not None:
            try:
                parse_instant(value)
            except (ValueError, AttributeError, TypeError):
                raise common.graph_error(
                    400, "invalidRequest", f"Field '{name}' must be a timestamp."
                ) from None


def _without(request: Request, name: str) -> Request:
    """The same request with one query parameter removed."""
    scope = dict(request.scope)
    kept = [(key, value) for key, value in request.query_params.multi_items() if key != name]
    scope["query_string"] = urlencode(kept).encode()
    return Request(scope)


def register(app: FastAPI, ctx: ProviderContext) -> None:
    def router() -> APIRouter:
        routes = APIRouter()

        @routes.get("/groups/{gid}/sites/root")
        async def group_site(request: Request, gid: str) -> dict[str, Any]:
            p = common.principal(request, ctx)
            drive = dm.drive_for_group(ctx, gid)
            return dm.single(request, require_site(ctx, drive["_site"], p), "site")

        @routes.get("/sites")
        async def sites(request: Request) -> dict[str, Any]:
            p = common.principal(request, ctx)
            search = request.query_params.get("search", "*").strip().strip('"').casefold() or "*"
            records = [
                s
                for s in ctx.store[SITES]
                if visible(ctx, s, p)
                and (
                    search == "*"
                    or search in f"{s['displayName']} {s['name']} {s.get('description') or ''}".casefold()
                )
            ]
            # `search` is this route's own keyword parameter, not OData `$search`: the keyword has
            # been applied above, so it must not be applied again as a display-name search.
            return dm.collection(_without(request, "search"), records, context="Collection(site)")

        async def followed(request: Request, identifier: str = "me") -> dict[str, Any]:
            p = common.principal(request, ctx)
            if identifier != "me" and not p.app_only and identifier != p.user_id:
                raise common.access_denied()
            if identifier == "me":
                common.me_user_id(p)
                reader = p
            else:
                reader = common.Principal(
                    identifier, dm.person_id(ctx, identifier), False, p.client_id, p.scopes
                )
            records = [
                s
                for s in ctx.store[SITES]
                if s["_space"]
                and dm.role_for(ctx, dm.root_item(ctx, dm.drive_for_site(ctx, s["id"])), reader)
            ]
            return dm.collection(request, records, context="sites")

        routes.add_api_route("/me/followedSites", followed, methods=["GET"])
        routes.add_api_route("/users/{identifier}/followedSites", followed, methods=["GET"])

        @routes.api_route("/sites/{tail:path}", methods=dm.METHODS)
        async def site_route(request: Request, tail: str) -> Any:
            p = common.principal(request, ctx)
            if ":" in tail:
                match = re.match(r"^([^:]+):/(?:sites/)?([^/:]*):?(?:/(.*))?$", tail)
                if not match or match.group(1).casefold() != dm.HOST:
                    raise common.item_not_found()
                slug = match.group(2)
                site = (
                    next((s for s in ctx.store[SITES] if s["name"].casefold() == slug.casefold()), None)
                    if slug
                    else ctx.store[SITES].get(dm.site_id(ctx))
                )
                if not site:
                    raise common.item_not_found()
                sid, op = site["id"], match.group(3) or ""
            else:
                sid, _, op = tail.partition("/")
            site = require_site(ctx, sid, p)
            if not op and request.method == "GET":
                return dm.single(request, site, "site")
            if op == "sites" and request.method == "GET":
                return dm.collection(request, [], context="Collection(site)")
            if op == "drives" and request.method == "GET":
                records = [
                    d for d in ctx.store[dm.DRIVES].where(_site=site["id"]) if dm.can_see_drive(ctx, d, p)
                ]
                return dm.collection(request, records, context="Collection(drive)")
            if op == "permissions" and request.method == "GET":
                if not p.app_only and "Sites.FullControl.All" not in p.scopes:
                    raise common.access_denied("This API requires application permissions.")
                return dm.collection(request, [], context="Collection(permission)")
            if op == "lists" or op.startswith("lists/"):
                return await list_dispatch(request, ctx, site, op.removeprefix("lists").lstrip("/"), p)
            raise common.item_not_found()

        return routes

    for version in common.GRAPH_VERSIONS:
        app.include_router(router(), prefix="/" + version, tags=["SharePoint sites / lists"])
