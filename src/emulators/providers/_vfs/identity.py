"""Deterministic POSIX UID/GID mapping derived from the shared synthetic world."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from emulators.world.model import Person, World


@dataclass(frozen=True, slots=True)
class PosixIdentity:
    """POSIX user identity used for permission evaluation and file ownership."""

    uid: int
    gid: int
    username: str
    groupname: str
    groups: frozenset[int]
    is_root: bool = False
    person_id: str | None = None
    umask: int = 0o022


ROOT_IDENTITY = PosixIdentity(
    uid=0,
    gid=0,
    username="root",
    groupname="root",
    groups=frozenset({0}),
    is_root=True,
    person_id=None,
    umask=0o022,
)


def world_directory(
    world: World,
) -> tuple[dict[str, PosixIdentity], dict[int, str], dict[int, tuple[str, list[str]]]]:
    """Build deterministic POSIX users and groups from ``world``.

    Returns ``(by_key, uid_to_name, gid_to_info)`` where ``by_key`` indexes identities by
    ``person.id``, ``person.username``, and ``person.email`` (plus ``"root"``).
    """
    gid_to_info: dict[int, tuple[str, list[str]]] = {
        0: ("root", ["root"]),
        100: ("staff", []),
    }
    dept_gids: dict[str, int] = {}
    for idx, dept in enumerate(world.departments, start=1):
        gid = 2000 + idx
        dept_gids[dept.id] = gid
        gid_to_info[gid] = (dept.id, [])

    group_gids: dict[str, int] = {}
    for idx, grp in enumerate(world.groups, start=1):
        gid = 3000 + idx
        slug = grp.email.split("@")[0].replace(".", "-")
        group_gids[grp.id] = gid
        gid_to_info[gid] = (slug, [])

    person_extra_gids: dict[str, set[int]] = {}
    for grp in world.groups:
        gid = group_gids[grp.id]
        for pid in grp.member_ids:
            person_extra_gids.setdefault(pid, set()).add(gid)

    by_key: dict[str, PosixIdentity] = {"root": ROOT_IDENTITY, "admin": ROOT_IDENTITY}
    uid_to_name: dict[int, str] = {0: "root"}

    for idx, person in enumerate(world.employees, start=1):
        uid = 1000 + idx
        primary_gid = dept_gids.get(person.department_id or "", 100)
        primary_gname = gid_to_info[primary_gid][0]
        extra = set(person_extra_gids.get(person.id, set()))
        extra.add(primary_gid)
        extra.add(100)
        if person.is_admin:
            extra.add(0)
        ident = PosixIdentity(
            uid=uid,
            gid=primary_gid,
            username=person.username,
            groupname=primary_gname,
            groups=frozenset(extra),
            is_root=person.is_admin,
            person_id=person.id,
        )
        uid_to_name[uid] = person.username
        gid_to_info[100][1].append(person.username)
        gid_to_info[primary_gid][1].append(person.username)
        for gid in extra:
            if gid not in (100, primary_gid) and person.username not in gid_to_info[gid][1]:
                gid_to_info[gid][1].append(person.username)
        by_key[person.id] = ident
        by_key[person.username] = ident
        by_key[person.email.lower()] = ident

    return by_key, uid_to_name, gid_to_info


def identity_for_person(world: World, person: Person) -> PosixIdentity:
    by_key, _, _ = world_directory(world)
    return by_key[person.id]


def resolve_identity(world: World, identifier: str | None, *, app_only: bool = False) -> PosixIdentity | None:
    """Resolve a user id, username, email, or app-only grant into a :class:`PosixIdentity`."""
    if app_only or identifier in (None, "root", "admin"):
        return ROOT_IDENTITY
    by_key, _, _ = world_directory(world)
    return by_key.get(identifier) or by_key.get(identifier.lower())
