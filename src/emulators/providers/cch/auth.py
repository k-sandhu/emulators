"""Bearer authentication and fail-closed delegated ACL helpers for CCH Axcess Tax."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.world.model import Person

AUTH_HEADER = {"WWW-Authenticate": 'Bearer realm="CCH Axcess Tax"'}


def cch_error(
    status: int,
    code: str,
    message: str,
    *,
    details: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    payload: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        payload["details"] = details
    return EmulatorError(status, {"error": payload}, headers=headers)


@dataclass(frozen=True, slots=True)
class Actor:
    """Resolved authenticated principal and derived CCH role."""

    id: str
    email: str
    display_name: str
    department_id: str | None
    job_title: str
    role: str  # "admin" | "partner" | "manager" | "preparer" | "viewer" | "service"
    is_service: bool = False

    @property
    def can_view_all(self) -> bool:
        return self.role in ("admin", "partner", "manager", "service")

    @property
    def can_review(self) -> bool:
        return self.role in ("admin", "partner", "manager", "service")

    @property
    def can_mark_ready(self) -> bool:
        return self.role in ("admin", "partner", "manager", "service")

    @property
    def can_create_return(self) -> bool:
        return self.role in ("admin", "partner", "manager", "preparer", "service")

    def to_wire(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "display_name": self.display_name,
            "department_id": self.department_id,
            "job_title": self.job_title,
            "role": self.role,
            "is_service": self.is_service,
            "capabilities": {
                "view_all": self.can_view_all,
                "edit_assigned": self.role != "viewer",
                "submit_review": self.role != "viewer",
                "review": self.can_review,
                "mark_ready": self.can_mark_ready,
                "reopen": self.can_mark_ready,
                "create_return": self.can_create_return,
            },
        }


def resolve_world_person(ctx: ProviderContext, identifier: str) -> Person | None:
    """Resolve an employee by world person id (e.g. ``p001``) or email."""
    needle = identifier.strip()
    if not needle:
        return None
    for person in ctx.world.employees:
        if person.id.lower() == needle.lower() or person.email.lower() == needle.lower():
            return person
    return None


def classify_role(person: Person) -> str:
    """Map a Halcyon employee to a fail-closed CCH Axcess Tax role."""
    if person.is_admin or person.department_id == "exec":
        return "admin"
    if person.department_id == "tax":
        if person.is_partner:
            return "partner"
        if "manager" in person.job_title.lower():
            return "manager"
        return "preparer"
    return "viewer"


def actor_from_person(person: Person) -> Actor:
    return Actor(
        id=person.id,
        email=person.email,
        display_name=person.display_name,
        department_id=person.department_id,
        job_title=person.job_title,
        role=classify_role(person),
        is_service=False,
    )


def require_actor(ctx: ProviderContext, request: Request) -> Actor:
    """Validate Bearer token and resolve the active delegated or service actor."""
    token = bearer_token(request)
    if not token:
        raise cch_error(
            401,
            "Unauthorized",
            "Missing Bearer access token.",
            headers=AUTH_HEADER,
        )
    grant = ctx.tokens.resolve(token)
    if grant is None:
        raise cch_error(
            401,
            "Unauthorized",
            "Access token is invalid, expired, or revoked.",
            headers=AUTH_HEADER,
        )
    if grant.app_only or not grant.user_id:
        return Actor(
            id="service:cch",
            email="service@halcyonadvisory.example",
            display_name="CCH Automation Service",
            department_id="it",
            job_title="Service Principal",
            role="service",
            is_service=True,
        )
    person = resolve_world_person(ctx, grant.user_id)
    if person is None or not person.active:
        raise cch_error(
            401,
            "Unauthorized",
            "Token principal is unknown or inactive.",
            headers=AUTH_HEADER,
        )
    return actor_from_person(person)


def can_view_return(actor: Actor, record: dict[str, Any]) -> bool:
    if actor.can_view_all:
        return True
    if actor.role == "preparer":
        return actor.id in set(record.get("assigned_user_ids") or ())
    return False


def can_edit_return(actor: Actor, record: dict[str, Any]) -> bool:
    if actor.can_view_all:
        return True
    if actor.role == "preparer":
        return actor.id in set(record.get("assigned_user_ids") or ())
    return False


def require_can_view(actor: Actor, record: dict[str, Any]) -> None:
    if not can_view_return(actor, record):
        raise cch_error(
            403,
            "Forbidden",
            f"User '{actor.id}' is not authorized to access return '{record['id']}'.",
        )


def require_can_edit(actor: Actor, record: dict[str, Any]) -> None:
    if not can_edit_return(actor, record):
        raise cch_error(
            403,
            "Forbidden",
            f"User '{actor.id}' is not authorized to modify return '{record['id']}'.",
        )


def require_can_review(actor: Actor, record: dict[str, Any]) -> None:
    if not actor.can_review:
        raise cch_error(
            403,
            "Forbidden",
            f"Role '{actor.role}' cannot review or approve return '{record['id']}'.",
        )


def can_view_client(actor: Actor, client_id: str, returns: list[dict[str, Any]]) -> bool:
    if actor.can_view_all:
        return True
    if actor.role == "preparer":
        return any(r.get("client_id") == client_id and can_view_return(actor, r) for r in returns)
    return False
