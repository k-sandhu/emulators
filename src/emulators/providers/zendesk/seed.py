"""Deterministically project world people, clients and support cases into Zendesk."""

from __future__ import annotations

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext


def _id(kind: str, value: str) -> int:
    return int(stable_hash("zendesk", kind, value, length=12), 16) % 900_000_000 + 100_000_000


def _url(ctx: ProviderContext, path: str) -> str:
    base = ctx.last_external_base or f"https://{ctx.world.org.slug}.zendesk.com"
    return base.rstrip("/") + path


def seed(ctx: ProviderContext) -> None:
    world = ctx.world
    for person in world.people:
        role = "end-user" if person.is_external else "agent"
        user_id = _id("user", person.id)
        ctx.store["users"].put(
            {
                "id": user_id,
                "url": _url(ctx, f"/api/v2/users/{user_id}.json"),
                "name": person.display_name,
                "email": person.email,
                "created_at": isoformat_z(world.anchor),
                "updated_at": isoformat_z(world.anchor),
                "time_zone": person.timezone,
                "iana_time_zone": person.timezone,
                "phone": person.phone_business or person.phone_mobile,
                "shared_phone_number": False,
                "photo": None,
                "locale_id": 1,
                "locale": person.locale,
                "organization_id": _id("org", person.company_id) if person.company_id else None,
                "role": role,
                "verified": True,
                "active": person.active,
                "alias": None,
                "details": person.job_title,
                "notes": "",
                "custom_role_id": None,
                "moderator": person.is_admin,
                "ticket_restriction": None,
                "only_private_comments": False,
                "suspended": not person.active,
                "tags": [],
                "_world": person.id,
            },
        )
    for client in world.clients:
        org_id = _id("org", client.id)
        ctx.store["organizations"].put(
            {
                "id": org_id,
                "url": _url(ctx, f"/api/v2/organizations/{org_id}.json"),
                "name": client.name,
                "shared_tickets": False,
                "shared_comments": False,
                "external_id": client.id,
                "created_at": isoformat_z(world.anchor),
                "updated_at": isoformat_z(world.anchor),
                "domain_names": [client.domain],
                "details": client.description,
                "notes": "",
                "group_id": None,
                "tags": [client.industry.lower().replace(" ", "-")],
                "_world": client.id,
            },
        )
    for case in world.cases:
        ticket_id = _id("ticket", case.id)
        requester_id = _id("user", case.contact_id)
        assignee_id = _id("user", case.owner_id)
        created = isoformat_z(case.created)
        ticket = {
            "id": ticket_id,
            "url": _url(ctx, f"/api/v2/tickets/{ticket_id}.json"),
            "external_id": case.number,
            "via": {"channel": case.origin.lower(), "source": {"from": {}, "to": {}, "rel": None}},
            "created_at": created,
            "updated_at": created,
            "generated_timestamp": int(case.created.timestamp()),
            "type": "incident",
            "subject": case.subject,
            "raw_subject": case.subject,
            "description": case.description,
            "priority": case.priority.lower(),
            "status": {"Working": "open", "Escalated": "pending"}.get(case.status, case.status.lower()),
            "requester_id": requester_id,
            "submitter_id": requester_id,
            "assignee_id": assignee_id,
            "group_id": None,
            "organization_id": _id("org", case.client_id),
            "collaborator_ids": [],
            "follower_ids": [],
            "tags": ["halcyon", case.origin.lower()],
            "custom_fields": [],
            "satisfaction_rating": None,
            "sharing_agreement_ids": [],
            "problem_id": None,
            "has_incidents": False,
            "is_public": True,
            "_world": case.id,
        }
        ctx.store["tickets"].put(ticket)
        ctx.store["comments"].put(
            {
                "id": _id("comment", case.id + ":public"),
                "ticket_id": ticket_id,
                "author_id": requester_id,
                "body": case.description,
                "html_body": f"<p>{case.description}</p>",
                "plain_body": case.description,
                "public": True,
                "created_at": created,
                "_world": case.id + ":public",
            },
        )
        ctx.store["comments"].put(
            {
                "id": _id("comment", case.id + ":private"),
                "ticket_id": ticket_id,
                "author_id": assignee_id,
                "body": "Internal triage note for the support team.",
                "html_body": "<p>Internal triage note for the support team.</p>",
                "plain_body": "Internal triage note for the support team.",
                "public": False,
                "created_at": created,
                "_world": case.id + ":private",
            },
        )
    ctx.store.meta.update(cursor_version=1)
