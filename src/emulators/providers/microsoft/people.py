"""People API: ``GET /me/people`` and ``GET /users/{id}/people``.

Graph returns the people most relevant to a user, ordered by how much they communicate
and collaborate. Here relevance is the number of messages exchanged with the person in the
user's mailbox, then a shared department, so the order is deterministic and follows the
seeded mail. Everyone in the directory is reachable with ``$search``.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import APIRouter, FastAPI, Request

from emulators.core.provider import ProviderContext
from emulators.providers.microsoft import common
from emulators.providers.microsoft import directory_support as s
from emulators.providers.microsoft.search import person_record

DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 1000


def _correspondence(ctx: ProviderContext, uid: str) -> Counter[str]:
    """Messages in the user's mailbox per address on them."""
    seen: Counter[str] = Counter()
    for message in ctx.store["mail_messages"].where(_owner=uid):
        people = [message.get("from") or {}, *(message.get("toRecipients") or [])]
        people += message.get("ccRecipients") or []
        for address in {str((p.get("emailAddress") or {}).get("address") or "").casefold() for p in people}:
            if address:
                seen[address] += 1
    return seen


def relevant_people(ctx: ProviderContext, owner: dict[str, Any]) -> list[dict[str, Any]]:
    seen = _correspondence(ctx, owner["id"])
    ranked = []
    for user in ctx.store["users"]:
        if user["id"] == owner["id"] or user.get("accountEnabled") is False:
            continue
        mail = str(user.get("mail") or "").casefold()
        same_team = bool(user.get("department")) and user.get("department") == owner.get("department")
        score = seen.get(mail, 0) * 2.0 + (1.0 if same_team else 0.0)
        record = person_record(user)
        for address in record["scoredEmailAddresses"]:
            address["relevanceScore"] = score
        ranked.append((score, str(user.get("displayName") or ""), record))
    ranked.sort(key=lambda entry: (-entry[0], entry[1]))
    return [record for _, _, record in ranked]


def register(app: FastAPI, ctx: ProviderContext) -> None:
    def router() -> APIRouter:
        routes = APIRouter()

        async def people(request: Request, identifier: str = "me") -> dict[str, Any]:
            p = common.principal(request, ctx)
            owner = s.user(ctx, common.me_user_id(p) if identifier == "me" else identifier)
            return s.collection(
                request,
                relevant_people(ctx, owner),
                f"users('{owner['id']}')/people",
                size=DEFAULT_PAGE_SIZE,
                maximum=MAX_PAGE_SIZE,
                search=("displayName", "givenName", "surname", "userPrincipalName", "jobTitle", "department"),
            )

        routes.add_api_route("/me/people", people, methods=["GET"])
        routes.add_api_route("/users/{identifier}/people", people, methods=["GET"])
        return routes

    for version in common.GRAPH_VERSIONS:
        app.include_router(router(), prefix="/" + version, tags=["People"])
