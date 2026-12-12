"""Microsoft Search API: ``POST /search/query``.

One request searches the caller's files (OneDrive and every SharePoint library they can
read), sites, drives, their own mailbox and calendar, or the directory's people, with a
KQL query string. Results are security-trimmed with the same rules the resource routes
use, so a hit can always be opened with the ids it carries.

The query language is the subset of KQL a client is likely to send: free-text words
(whole-word, prefix with ``*``), quoted phrases, ``AND``/``OR``/``NOT`` (and ``-term``),
and property restrictions such as ``filetype:xlsx`` or ``subject:"board pack"``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, FastAPI, Request

from emulators.core.provider import ProviderContext
from emulators.providers.microsoft import common, sites
from emulators.providers.microsoft import drive_model as dm

FILE_TYPES = ("driveItem", "listItem", "site", "drive", "list", "externalItem")
#: Entity types that Microsoft Search only answers on their own.
SOLO_TYPES = ("message", "event", "chatMessage", "person", "bookmark", "acronym", "qna")
ENTITY_TYPES = (*FILE_TYPES, *SOLO_TYPES)
DEFAULT_SIZE = 25
MAX_SIZE = {"message": 25, "event": 25}
MAX_FILE_SIZE = 1000

_WORD = re.compile(r"[0-9a-z]+")
_TOKEN = re.compile(
    r"""\s*(?:
        (?P<paren>[()])
      | (?P<neg>-)?(?:(?P<prop>[A-Za-z][A-Za-z0-9]*)\s*(?P<op>:|=|<>|>=|<=|>|<))?
        (?:"(?P<phrase>[^"]*)"|(?P<word>[^\s()"]+))
    )""",
    re.VERBOSE,
)

Record = dict[str, Any]
Matcher = Callable[["Doc"], bool]


def words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


@dataclass
class Doc:
    """One searchable thing: the record to return and the text and properties to match on."""

    kind: str
    record: Record
    title: str
    body: str = ""
    props: dict[str, str] = field(default_factory=dict)
    modified: str = ""
    _title_words: list[str] | None = None
    _body_words: list[str] | None = None

    @property
    def title_words(self) -> list[str]:
        if self._title_words is None:
            self._title_words = words(self.title)
        return self._title_words

    @property
    def body_words(self) -> list[str]:
        if self._body_words is None:
            self._body_words = words(self.body)
        return self._body_words


# -- query language -------------------------------------------------------------------------


@dataclass
class Query:
    match: Matcher
    terms: list[str]  # free-text terms, for searchTerms, ranking and summaries


def _has(haystack: list[str], needle: list[str], prefix: bool) -> bool:
    """``needle`` words appear consecutively; the last may be a prefix; plurals match."""
    if not needle:
        return True
    last = len(needle) - 1
    for start in range(len(haystack) - last):
        for offset, want in enumerate(needle):
            got = haystack[start + offset]
            if got == want or (offset == last and prefix and got.startswith(want)):
                continue
            if offset == last and (got == want + "s" or want == got + "s"):
                continue
            break
        else:
            return True
    return False


def _text_matcher(text: str) -> Matcher:
    prefix = text.endswith("*")
    needle = words(text)
    return lambda doc: _has(doc.title_words, needle, prefix) or _has(doc.body_words, needle, prefix)


#: KQL managed properties, mapped to the property name a :class:`Doc` carries.
_PROPERTIES = {
    "filetype": "filetype",
    "fileextension": "filetype",
    "filename": "filename",
    "title": "title",
    "path": "path",
    "site": "path",
    "author": "author",
    "createdby": "author",
    "modifiedby": "editor",
    "editor": "editor",
    "subject": "subject",
    "from": "from",
    "to": "to",
    "participants": "participants",
    "hasattachment": "hasattachment",
    "hasattachments": "hasattachment",
    "isdocument": "isdocument",
    "isread": "isread",
    "contentclass": "contentclass",
}
_EXACT = {"filetype", "hasattachment", "isdocument", "isread"}


def _property_matcher(name: str, value: str) -> Matcher | None:
    prop = _PROPERTIES.get(name.casefold())
    if prop is None or prop == "contentclass":
        # An unknown or unmodelled property restricts nothing, as an unmapped one would.
        return None
    want = value.casefold().strip().lstrip(".") if prop == "filetype" else value.casefold().strip()
    if prop in _EXACT:
        return lambda doc: doc.props.get(prop, "") == want
    if prop == "path":
        want = want.rstrip("/")
        return lambda doc: doc.props.get("path", "").startswith(want)
    prefix = want.endswith("*")
    needle = words(want)
    return lambda doc: _has(words(doc.props.get(prop, "")), needle, prefix)


def parse(text: str) -> Query:
    """KQL: space is AND, ``OR`` joins its neighbours, ``NOT`` or ``-`` excludes the next term."""
    groups: list[list[Matcher]] = []  # AND of OR-groups
    excluded: list[Matcher] = []
    terms: list[str] = []
    join_or = negate = False
    for found in _TOKEN.finditer(text):
        if found.group("paren"):
            continue
        phrase, word = found.group("phrase"), found.group("word")
        prop = found.group("prop")
        if prop is None and phrase is None and word in ("AND", "OR", "NOT"):
            join_or = word == "OR" or (join_or and word != "AND")
            negate = negate or word == "NOT"
            continue
        value = phrase if phrase is not None else (word or "")
        if prop is not None and found.group("op") in (":", "="):
            matcher = _property_matcher(prop, value)
        elif prop is not None:
            matcher = None  # range restrictions (dates, sizes) are not applied
        else:
            matcher = _text_matcher(value) if words(value) else None
            if matcher and not (negate or found.group("neg")):
                terms.append(value.rstrip("*"))
        if matcher is None:
            join_or = negate = False
            continue
        if negate or found.group("neg"):
            excluded.append(matcher)
        elif join_or and groups:
            groups[-1].append(matcher)
        else:
            groups.append([matcher])
        join_or = negate = False

    def match(doc: Doc) -> bool:
        return all(any(m(doc) for m in group) for group in groups) and not any(m(doc) for m in excluded)

    return Query(match, terms)


def _score(doc: Doc, terms: list[str]) -> int:
    score = 0
    for term in terms:
        needle = words(term)
        if _has(doc.title_words, needle, False):
            score += 10
        score += min(sum(1 for word in doc.body_words if word in needle), 5)
    return score


def _summary(doc: Doc, terms: list[str]) -> str:
    """A snippet around the first matching word, hits wrapped in ``<c0>`` as Search does."""
    source = doc.body or doc.title
    wanted = {word for term in terms for word in words(term)}
    pieces = re.split(r"(?<=[.!?])\s+|\n+", source)
    chosen = next((p for p in pieces if wanted & set(words(p))), pieces[0] if pieces else "")
    chosen = chosen.strip()[:240]

    def mark(found: re.Match[str]) -> str:
        return f"<c0>{found.group(0)}</c0>" if found.group(0).casefold() in wanted else found.group(0)

    marked = re.sub(r"[0-9A-Za-z]+", mark, chosen) if wanted else chosen
    return marked + (" <ddd/>" if len(source.strip()) > len(chosen) else "")


# -- what can be searched ---------------------------------------------------------------------


def _name(identity: dict[str, Any] | None) -> str:
    return str(((identity or {}).get("user") or {}).get("displayName") or "")


def _files(request: Request, ctx: ProviderContext, p: common.Principal, as_list_items: bool) -> list[Doc]:
    docs = []
    for item in ctx.store[dm.ITEMS]:
        if "file" not in item or item.get("_deleted") or not dm.role_for(ctx, item, p):
            continue
        document = ctx.world.document(item["_doc"]) if item.get("_doc") else None
        cells = (str(cell) for row in (document.table or ()) for cell in row) if document else ()
        body = "\n".join([*(document.paragraphs if document else ()), " ".join(cells)])
        extension = item["name"].rsplit(".", 1)[-1].casefold() if "." in item["name"] else ""
        props = {
            "filetype": extension,
            "filename": item["name"],
            "title": (document.title if document else "") or item["name"],
            "path": str(item.get("webUrl") or "").casefold(),
            "author": _name(item.get("createdBy")),
            "editor": _name(item.get("lastModifiedBy")),
            "isdocument": "true",
        }
        title = f"{item['name']} {props['title']} {item.get('description') or ''}"
        record = _list_item(item) if as_list_items else _drive_item(request, ctx, item)
        kind = "listItem" if as_list_items else "driveItem"
        docs.append(Doc(kind, record, title, body, props, item.get("lastModifiedDateTime") or ""))
    return docs


def _drive_item(request: Request, ctx: ProviderContext, item: Record) -> Record:
    wire = dm.wire_item(request, ctx, item)
    keep = ("id", "name", "size", "webUrl", "createdDateTime", "lastModifiedDateTime", "createdBy")
    keep += ("lastModifiedBy", "fileSystemInfo", "file")
    record = {key: wire[key] for key in keep if key in wire}
    parent = wire.get("parentReference") or {}
    record["parentReference"] = {k: parent[k] for k in ("driveId", "id", "siteId", "path") if k in parent}
    return record


def _list_item(item: Record) -> Record:
    parent = item.get("parentReference") or {}
    record = {
        "id": str(item.get("_list_item") or item["id"]),
        "createdDateTime": item.get("createdDateTime"),
        "lastModifiedDateTime": item.get("lastModifiedDateTime"),
        "webUrl": item.get("webUrl"),
        "createdBy": item.get("createdBy"),
        "lastModifiedBy": item.get("lastModifiedBy"),
        "parentReference": {k: parent[k] for k in ("siteId",) if k in parent},
        "fields": {"title": item["name"]},
    }
    return {key: value for key, value in record.items() if value is not None}


def _sites(ctx: ProviderContext, p: common.Principal) -> list[Doc]:
    docs = []
    for site in ctx.store[sites.SITES]:
        if not sites.visible(ctx, site, p):
            continue
        record = dm.public(site)
        title = f"{site.get('displayName') or ''} {site.get('name') or ''}"
        props = {
            "title": str(site.get("displayName") or ""),
            "path": str(site.get("webUrl") or "").casefold(),
        }
        docs.append(
            Doc(
                "site",
                record,
                title,
                str(site.get("description") or ""),
                props,
                site.get("lastModifiedDateTime") or "",
            )
        )
    return docs


def _drives(ctx: ProviderContext, p: common.Principal) -> list[Doc]:
    return [
        Doc(
            "drive",
            dm.public(drive),
            str(drive.get("name") or ""),
            str(drive.get("description") or ""),
            {"title": str(drive.get("name") or ""), "path": str(drive.get("webUrl") or "").casefold()},
            drive.get("lastModifiedDateTime") or "",
        )
        for drive in ctx.store[dm.DRIVES]
        if dm.can_see_drive(ctx, drive, p)
    ]


def _addresses(recipients: list[dict[str, Any]] | None) -> str:
    parts = []
    for recipient in recipients or []:
        address = recipient.get("emailAddress") or {}
        parts.append(f"{address.get('name') or ''} {address.get('address') or ''}")
    return " ".join(parts)


def _html_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value)).strip()


_MESSAGE_FIELDS = (
    "id",
    "createdDateTime",
    "lastModifiedDateTime",
    "receivedDateTime",
    "sentDateTime",
    "hasAttachments",
    "internetMessageId",
    "subject",
    "bodyPreview",
    "importance",
    "parentFolderId",
    "conversationId",
    "isRead",
    "isDraft",
    "webLink",
    "replyTo",
    "sender",
    "from",
    "toRecipients",
    "ccRecipients",
)
_EVENT_FIELDS = (
    "id",
    "createdDateTime",
    "lastModifiedDateTime",
    "subject",
    "bodyPreview",
    "start",
    "end",
    "location",
    "isAllDay",
    "isCancelled",
    "hasAttachments",
    "iCalUId",
    "organizer",
    "attendees",
    "webLink",
    "type",
)


def _messages(ctx: ProviderContext, p: common.Principal) -> list[Doc]:
    docs = []
    for message in ctx.store["mail_messages"].where(_owner=common.me_user_id(p)):
        sender = _addresses([message.get("from") or {}])
        to = _addresses([*(message.get("toRecipients") or []), *(message.get("ccRecipients") or [])])
        content = _html_text(
            str((message.get("body") or {}).get("content") or message.get("bodyPreview") or "")
        )
        props = {
            "subject": str(message.get("subject") or ""),
            "title": str(message.get("subject") or ""),
            "from": sender,
            "to": to,
            "participants": f"{sender} {to}",
            "hasattachment": str(bool(message.get("hasAttachments"))).casefold(),
            "isread": str(bool(message.get("isRead"))).casefold(),
        }
        record = {key: message[key] for key in _MESSAGE_FIELDS if key in message}
        body = f"{content}\n{sender} {to}"
        docs.append(
            Doc("message", record, props["subject"], body, props, message.get("receivedDateTime") or "")
        )
    return docs


def _events(ctx: ProviderContext, p: common.Principal) -> list[Doc]:
    docs = []
    for event in ctx.store["calendar_events"].where(_owner=common.me_user_id(p)):
        if event.get("type") == "seriesMaster":
            continue
        people = _addresses([*(event.get("attendees") or []), event.get("organizer") or {}])
        place = str((event.get("location") or {}).get("displayName") or "")
        props = {
            "subject": str(event.get("subject") or ""),
            "title": str(event.get("subject") or ""),
            "participants": people,
            "from": _addresses([event.get("organizer") or {}]),
            "hasattachment": str(bool(event.get("hasAttachments"))).casefold(),
        }
        body = f"{event.get('bodyPreview') or ''}\n{place}\n{people}"
        record = {key: event[key] for key in _EVENT_FIELDS if key in event}
        docs.append(
            Doc(
                "event",
                record,
                props["subject"],
                body,
                props,
                (event.get("start") or {}).get("dateTime") or "",
            )
        )
    return docs


def person_record(user: Record) -> Record:
    """A directory user in the shape of the ``person`` resource."""
    phones = [{"type": "business", "number": number} for number in user.get("businessPhones") or []]
    if user.get("mobilePhone"):
        phones.append({"type": "mobile", "number": user["mobilePhone"]})
    guest = user.get("userType") == "Guest"
    return {
        "id": user["id"],
        "displayName": user.get("displayName"),
        "givenName": user.get("givenName"),
        "surname": user.get("surname"),
        "birthday": "",
        "personNotes": "",
        "isFavorite": False,
        "jobTitle": user.get("jobTitle"),
        "companyName": user.get("companyName"),
        "yomiCompany": "",
        "department": user.get("department"),
        "officeLocation": user.get("officeLocation"),
        "profession": "",
        "userPrincipalName": user.get("userPrincipalName"),
        "imAddress": f"sip:{user['mail'].casefold()}" if user.get("mail") and not guest else None,
        "scoredEmailAddresses": (
            [{"address": user["mail"], "relevanceScore": 0.0, "selectionLikelihood": "notSpecified"}]
            if user.get("mail")
            else []
        ),
        "phones": phones,
        "postalAddresses": [],
        "websites": [],
        "personType": {"class": "Person", "subclass": "Guest" if guest else "OrganizationUser"},
    }


def _people(ctx: ProviderContext) -> list[Doc]:
    docs = []
    for user in ctx.store["users"]:
        if user.get("accountEnabled") is False:
            continue
        title = f"{user.get('displayName') or ''} {user.get('mail') or ''}"
        body = (
            f"{user.get('jobTitle') or ''} {user.get('department') or ''} {user.get('officeLocation') or ''}"
        )
        docs.append(Doc("person", person_record(user), title, body, {"title": title}))
    return docs


# -- the endpoint -------------------------------------------------------------------------------


def _invalid(message: str) -> Exception:
    return common.graph_error(400, "BadRequest", f"SearchRequest Invalid ({message})")


def _integer(value: Any, name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _invalid(f"{name} must be a non-negative integer.")
    return value


def run(request: Request, ctx: ProviderContext, p: common.Principal, search: Any) -> Record:
    """Answer one ``searchRequest`` with one ``searchResponse``."""
    if not isinstance(search, dict):
        raise _invalid("A search request must be an object.")
    kinds = search.get("entityTypes")
    if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) for k in kinds):
        raise _invalid("entityTypes is required.")
    unknown = [k for k in kinds if k not in ENTITY_TYPES]
    if unknown:
        raise _invalid(f"Unknown entity type: {unknown[0]}.")
    if len(kinds) > 1 and any(k in SOLO_TYPES for k in kinds):
        raise _invalid(f"Entity types combination not supported: {', '.join(kinds)}.")
    text = (search.get("query") or {}).get("queryString") if isinstance(search.get("query"), dict) else None
    if not isinstance(text, str) or not text.strip():
        raise _invalid("query.queryString is required.")
    if p.app_only:
        if any(k in SOLO_TYPES for k in kinds):
            raise _invalid(f"Entity type {kinds[0]} is not supported with application permissions.")
        if not search.get("region"):
            raise _invalid("Region is required when request with application permission.")
    start = _integer(search.get("from"), "from", 0)
    size = min(_integer(search.get("size"), "size", DEFAULT_SIZE), MAX_SIZE.get(kinds[0], MAX_FILE_SIZE))

    docs: list[Doc] = []
    if "driveItem" in kinds or "listItem" in kinds:
        docs += _files(request, ctx, p, as_list_items="driveItem" not in kinds)
    if "site" in kinds:
        docs += _sites(ctx, p)
    if "drive" in kinds:
        docs += _drives(ctx, p)
    if "message" in kinds:
        docs += _messages(ctx, p)
    if "event" in kinds:
        docs += _events(ctx, p)
    if "person" in kinds:
        docs += _people(ctx)

    query = parse(text)
    found = [doc for doc in docs if query.match(doc)]
    found.sort(key=lambda doc: doc.modified, reverse=True)
    found.sort(key=lambda doc: _score(doc, query.terms), reverse=True)
    window = found[start : start + size]
    hits = [
        {
            "hitId": doc.record["id"],
            "rank": start + index + 1,
            "summary": _summary(doc, query.terms),
            "resource": {"@odata.type": f"#microsoft.graph.{doc.kind}", **doc.record},
        }
        for index, doc in enumerate(window)
    ]
    container: Record = {"total": len(found), "moreResultsAvailable": start + len(window) < len(found)}
    if hits:
        container = {"hits": hits, **container}
    return {"searchTerms": [term.casefold() for term in query.terms], "hitsContainers": [container]}


def register(app: FastAPI, ctx: ProviderContext) -> None:
    def router() -> APIRouter:
        routes = APIRouter()

        @routes.post("/search/query")
        async def query(request: Request) -> Record:
            p = common.principal(request, ctx)
            payload = await common.json_body(request)
            requests = payload.get("requests")
            if not isinstance(requests, list) or not requests:
                raise _invalid("requests is required.")
            context = "Collection(microsoft.graph.searchResponse)"
            return {
                "value": [run(request, ctx, p, search) for search in requests],
                "@odata.context": common.context_url(request, context),
            }

        return routes

    for version in common.GRAPH_VERSIONS:
        app.include_router(router(), prefix="/" + version, tags=["Microsoft Search"])
