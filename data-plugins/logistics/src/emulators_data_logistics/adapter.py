"""Adapt a private copy of the baseline world while retaining its linked references."""

from __future__ import annotations

import re
from dataclasses import fields, is_dataclass, replace
from datetime import datetime
from typing import Any

from emulators.world.generator import build_world
from emulators.world.model import World


def adapt(seed: str, anchor: datetime, config: dict[str, Any]) -> World:
    # The namespace also isolates all vendor IDs derived from world.seed.
    source = build_world(f"{seed}/data-plugin/{config['key']}", anchor)
    replacements: dict[str, str] = {
        source.org.legal_name: config["legal_name"],
        source.org.name: config["name"],
        source.org.domain: config["domain"],
        source.org.slug: config["slug"],
    }
    names = config["clients"]
    for i, client in enumerate(source.clients):
        name = names[i % len(names)]
        replacements[client.legal_name] = name + " Ltd."
        replacements[client.name] = name
        replacements[client.domain] = f"{config['key']}-client-{i + 1:02d}.example"
    for i, engagement in enumerate(source.engagements):
        replacements[engagement.name] = f"{config['engagement']} {i + 1:02d}"
    # Replace in one pass so new names are not themselves substituted.
    pattern = re.compile("|".join(re.escape(k) for k in sorted(replacements, key=len, reverse=True) if k))

    def convert(value: Any) -> Any:
        if isinstance(value, str):
            return pattern.sub(lambda match: replacements[match.group()], value)
        if isinstance(value, list):
            return [convert(item) for item in value]
        if isinstance(value, tuple):
            return tuple(convert(item) for item in value)
        if isinstance(value, dict):
            return {convert(k): convert(v) for k, v in value.items()}
        if is_dataclass(value) and not isinstance(value, type):
            return replace(
                value, **{field.name: convert(getattr(value, field.name)) for field in fields(value)}
            )
        return value

    world: World = convert(source)
    world._index = {}
    world.org = replace(world.org, industry=config["industry"])
    world.clients = [replace(client, industry=config["client_industry"]) for client in world.clients]
    world.engagements = [replace(e, service=config["service"]) for e in world.engagements]
    # Existing ledger IDs and amounts are retained, so accounting references stay coherent.
    world.documents = [
        replace(
            doc, paragraphs=(f"{config['document']} for {world.client(doc.client_id).name}.", *doc.paragraphs)
        )
        if doc.client_id
        else doc
        for doc in world.documents
    ]
    world.meetings = [
        replace(
            meeting,
            title=f"{config['meeting']}: {world.client(meeting.client_id).name}",
            description=f"{config['meeting_description']} {meeting.description}",
        )
        if meeting.client_id
        else meeting
        for meeting in world.meetings
    ]
    return world
