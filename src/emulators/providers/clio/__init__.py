"""Clio Manage v4 legal practice management."""

from __future__ import annotations

from fastapi import FastAPI, Request, Response

from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from . import auth, hooks, records
from .http import DEFAULT, ERRORS, FIELDS, body, error, fields, listing, single

BASE = "/api/v4"


def register_reads(app: FastAPI, ctx: ProviderContext, kind: str) -> None:
    """Both extensionless and .json links occur in Clio clients."""
    path = BASE + "/" + kind

    @app.get(path + ".json", name=f"list_{kind}_json")
    @app.get(path, name=f"list_{kind}")
    async def index(request: Request) -> Record:
        actor = auth.current(ctx, request)
        selection = fields(kind, request.query_params.get("fields", DEFAULT))
        return listing(ctx, request, kind, records.filtered(ctx, actor, kind, request), selection)

    @app.get(path + "/{id}.json", name=f"get_{kind}_json")
    @app.get(path + "/{id:int}", name=f"get_{kind}")
    async def get(request: Request, id: int) -> Response:
        actor = auth.current(ctx, request)
        selection = fields(kind, request.query_params.get("fields", DEFAULT))
        return single(ctx, request, kind, records.lookup(ctx, actor, kind, str(id)), selection)


class Clio(Provider):
    name = "clio"
    title = "Clio Manage"
    hosts = ("app.clio.com", "ca.app.clio.com", "eu.app.clio.com", "au.app.clio.com")
    default_port = 44136
    description = "Manage legal matters, find clients and record billable time."
    credentials = {"account_owner": "p001", "client_id": "clio-test", "client_secret": "clio-test-secret"}

    def seed(self, ctx: ProviderContext) -> None:
        records.seed(ctx)

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"error": {"type": ERRORS.get(status, code), "message": message}}

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        auth.install(app, ctx)
        hooks.install(app, ctx)

        @app.get(BASE + "/users/who_am_i.json")
        @app.get(BASE + "/users/who_am_i")
        async def who_am_i(request: Request) -> Response:
            actor = auth.current(ctx, request)
            selection = fields("users", request.query_params.get("fields", "id,etag,name"))
            user = records.lookup(ctx, actor, "users", str(int(actor.id[1:])))
            return single(ctx, request, "users", user, selection)

        for kind in FIELDS:
            register_reads(app, ctx, kind)

        @app.post(BASE + "/matters.json", status_code=201)
        @app.post(BASE + "/matters", status_code=201)
        async def create_matter(request: Request) -> Response:
            actor = auth.current(ctx, request)
            selection = fields("matters", request.query_params.get("fields", DEFAULT))
            row = records.matter(ctx, actor, await body(request))
            await hooks.notify(ctx, "matter", "created", row)
            return single(ctx, request, "matters", row, selection)

        @app.patch(BASE + "/matters/{id}.json")
        @app.patch(BASE + "/matters/{id:int}")
        async def update_matter(request: Request, id: int) -> Response:
            actor = auth.current(ctx, request)
            selection = fields("matters", request.query_params.get("fields", DEFAULT))
            data = await body(request)
            with ctx.store.lock:
                old = records.lookup(ctx, actor, "matters", str(id))
                if request.headers.get("if-match") not in (None, "*", old["etag"]):
                    raise error(412, "The record has changed.")
                row = records.matter(ctx, actor, data, old)
            await hooks.notify(ctx, "matter", "updated", row)
            if row["status"] != old["status"]:
                await hooks.notify(ctx, "matter", hooks.TRANSITIONS[row["status"]], row)
            return single(ctx, request, "matters", row, selection)

        @app.delete(BASE + "/matters/{id}.json", status_code=204)
        @app.delete(BASE + "/matters/{id:int}", status_code=204)
        async def delete_matter(request: Request, id: int) -> Response:
            actor = auth.current(ctx, request)
            matter = records.lookup(ctx, actor, "matters", str(id))
            ctx.store["matters"].delete(str(id))
            for row in ctx.store["activities"].where(matter={"id": id}):
                ctx.store["activities"].delete(str(row["id"]))
            await hooks.notify(ctx, "matter", "deleted", matter)
            return Response(status_code=204)

        @app.post(BASE + "/activities.json", status_code=201)
        @app.post(BASE + "/activities", status_code=201)
        async def create_activity(request: Request) -> Response:
            actor = auth.current(ctx, request)
            selection = fields("activities", request.query_params.get("fields", DEFAULT))
            row = records.time_entry(ctx, actor, await body(request))
            await hooks.notify(ctx, "activity", "created", row)
            return single(ctx, request, "activities", row, selection)


PROVIDER = Clio()
