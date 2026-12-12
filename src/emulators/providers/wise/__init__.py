"""Wise Platform profile, recipient and quote endpoints."""

from __future__ import annotations

from fastapi import FastAPI, Request

from emulators.core.auth import OAuthError, basic_credentials, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_guid
from emulators.core.provider import Provider, ProviderContext
from emulators.core.store import Record

from . import transfers
from .common import FX, QUARTER, body, envelope, fail, owned, profile, public_balance, quote

RAILS = {
    "GBP": ("sort_code", "GB", "SortCode"),
    "USD": ("aba", "US", "Aba"),
    "CAD": ("canadian", "CA", "Canadian"),
    "EUR": ("iban", "DE", "Iban"),
}


def account(row: Record) -> Record:
    _, country, rail = RAILS[row["currency"]]
    return {
        "id": row["id"],
        "profileId": row["profile"],
        "creatorId": row["user"],
        "name": {"fullName": row["accountHolderName"]},
        "currency": row["currency"],
        "country": country,
        "type": rail,
        "legalEntityType": "PERSON",
        "active": True,
        "details": row["details"],
        "ownedByCustomer": False,
        "isInternal": False,
    }


class Wise(Provider):
    name = "wise"
    title = "Wise Platform"
    hosts = ("api.wise.com", "api.wise-sandbox.com", "api.transferwise.com", "api.sandbox.transferwise.tech")
    default_port = 44143
    description = (
        "Synthetic cross-currency quotes, personal profiles, funded transfers and sandbox status changes."
    )
    credentials = {"user": "p001", "client_id": "wise-local", "client_secret": "wise-test"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return envelope(status, code, message)

    def seed(self, ctx: ProviderContext) -> None:
        for employee in ctx.world.active_employees:
            uid = 41000000 + int(employee.id[1:])
            pid = 30000000 + int(employee.id[1:])
            ctx.store["profiles"].put_as(
                employee.id,
                {
                    "id": pid,
                    "userId": uid,
                    "type": "PERSONAL",
                    "publicId": stable_guid("wise", employee.id),
                    "firstName": employee.first_name,
                    "lastName": employee.last_name,
                    "fullName": employee.display_name,
                    "contactDetails": {"email": employee.email},
                },
            )
            for currency in FX:
                ctx.store["balances"].put(
                    {
                        "id": ctx.ids.sequence("balance", 200001),
                        "currency": currency,
                        "profile": pid,
                        "type": "STANDARD",
                        "cents": 1000000,
                    }
                )
                contact = ctx.world.person(ctx.world.clients[list(FX).index(currency)].primary_contact_id)
                ctx.store["accounts"].put(
                    {
                        "id": ctx.ids.sequence("recipient", 40000001),
                        "profile": pid,
                        "user": uid,
                        "accountHolderName": contact.display_name,
                        "type": RAILS[currency][0],
                        "currency": currency,
                        "ownedByCustomer": False,
                        "details": {"legalType": "PRIVATE", "email": contact.email},
                    }
                )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        transfers.install(app, ctx)

        @app.post(QUARTER + "/oauth/token")
        @app.post("/oauth/token")
        async def token(request: Request) -> Record:
            form = await request.form()
            if form.get("grant_type") != "client_credentials":
                raise EmulatorError(400, {"error": "unsupported_grant_type"})
            credentials = basic_credentials(request)
            if not credentials:
                raise EmulatorError(401, {"error": "invalid_client"})
            try:
                client = ctx.tokens.authenticate_client(*credentials)
            except OAuthError as exc:
                raise EmulatorError(exc.status, {"error": exc.error}) from exc
            grant = ctx.tokens.issue_access(client_id=client["id"], app_only=True, user_id=None)
            return {"access_token": grant.token, "token_type": "bearer", "expires_in": 3600}

        @app.post(QUARTER + "/quotes")
        @app.post("/v3/quotes")
        async def preview(request: Request) -> Record:
            if not ctx.tokens.resolve(bearer_token(request)):
                raise fail("invalid_token", "Invalid token.", 401)
            return quote(ctx, await body(request))

        @app.get(QUARTER + "/profiles")
        @app.get("/v2/profiles")
        async def profiles(request: Request) -> list[Record]:
            return [profile(ctx, request)]

        @app.get(QUARTER + "/profiles/{pid}")
        @app.get("/v2/profiles/{pid}")
        async def get_profile(request: Request, pid: int) -> Record:
            return profile(ctx, request, pid)

        @app.get(QUARTER + "/profiles/{pid}/balances")
        @app.get("/v4/profiles/{pid}/balances")
        async def balances(request: Request, pid: int, types: str) -> list[Record]:
            profile(ctx, request, pid)
            requested = set(types.split(","))
            if not requested <= {"STANDARD", "SAVINGS"}:
                raise fail("invalid.request", "Invalid balance types.", 400)
            return [
                public_balance(r) for r in ctx.store["balances"].where(profile=pid) if r["type"] in requested
            ]

        @app.get(QUARTER + "/profiles/{pid}/balances/{bid}")
        @app.get("/v4/profiles/{pid}/balances/{bid}")
        async def get_balance(request: Request, pid: int, bid: int) -> Record:
            profile(ctx, request, pid)
            return public_balance(owned(ctx, "balances", bid, pid))

        @app.get(QUARTER + "/accounts")
        @app.get("/v2/accounts")
        @app.get("/v1/accounts")
        async def recipients(
            request: Request,
            profileId: int | None = None,
            currency: str | None = None,
            size: int = 20,
            seekPosition: int = 0,
        ) -> Record | list[Record]:
            pid = profile(ctx, request, profileId)["id"]
            q = request.query_params
            if q.get("profile", str(pid)) != str(pid):
                raise fail("profile.not-found", "Profile not found.", 404)
            rows = [
                a
                for a in ctx.store["accounts"].where(profile=pid)
                if not currency or a["currency"] == currency
            ]
            if q.get("active") == "false" or q.get("ownedByCustomer") == "true":
                rows = []
            if request.url.path.endswith("/v1/accounts"):
                return rows
            if size < 1 or size > 20:
                raise fail("invalid.request", "Expected size between 1 and 20.", 400)
            descending = q.get("sort") == "id,desc"
            rows.sort(key=lambda r: r["id"], reverse=descending)
            if seekPosition:
                rows = [
                    r for r in rows if (r["id"] <= seekPosition if descending else r["id"] >= seekPosition)
                ]
            return {
                "content": [account(r) for r in rows[:size]],
                "size": size,
                "seekPositionForNext": rows[size]["id"] if len(rows) > size else None,
                "seekPositionForCurrent": rows[0]["id"] if rows else None,
                "sort": {"empty": False, "sorted": True, "unsorted": False},
            }

        @app.get(QUARTER + "/accounts/{rid}")
        @app.get("/v2/accounts/{rid}")
        @app.get("/v1/accounts/{rid}")
        async def recipient(request: Request, rid: int) -> Record:
            row = owned(ctx, "accounts", rid, profile(ctx, request)["id"])
            return row if "/v1/accounts/" in request.url.path else account(row)

        @app.post(QUARTER + "/profiles/{pid}/quotes")
        @app.post("/v3/profiles/{pid}/quotes")
        async def price(request: Request, pid: int) -> Record:
            owner = profile(ctx, request, pid)
            return quote(ctx, await body(request), owner)

        @app.get(QUARTER + "/profiles/{pid}/quotes/{qid}")
        @app.get("/v3/profiles/{pid}/quotes/{qid}")
        async def get_quote(request: Request, pid: int, qid: str) -> Record:
            profile(ctx, request, pid)
            return owned(ctx, "quotes", qid, pid)

        @app.patch(QUARTER + "/profiles/{pid}/quotes/{qid}")
        @app.patch("/v3/profiles/{pid}/quotes/{qid}")
        async def update_quote(request: Request, pid: int, qid: str) -> Record:
            profile(ctx, request, pid)
            data = await body(request)
            with ctx.store.lock:
                row = owned(ctx, "quotes", qid, pid)
                if ctx.store["transfers"].first(quoteUuid=qid):
                    raise fail("quote.used", "Quote already used.", 409)
                target = owned(ctx, "accounts", data.get("targetAccount"), pid)
                if target["currency"] != row["targetCurrency"]:
                    raise fail("INVALID_RECIPIENT", "Incompatible target currency.")
                row["targetAccount"] = target["id"]
                return row


PROVIDER = Wise()
