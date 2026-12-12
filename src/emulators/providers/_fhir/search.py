"""Filter synthetic charts using common FHIR R4 search parameters."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable
from datetime import timedelta
from urllib.parse import urlencode

from starlette.datastructures import QueryParams

from emulators.core.clock import parse_instant
from emulators.core.provider import ProviderContext

from .records import Record
from .smart import failure


def subject(record: Record) -> str:
    if record["resourceType"] == "Patient":
        return "Patient/" + record["id"]
    if record["resourceType"] == "Binary":
        return record["_patient"]
    if record["resourceType"] == "AllergyIntolerance":
        return record["patient"]["reference"]
    return record["subject"]["reference"]


def date_match(actual: str, query: str) -> bool:
    prefix = query[:2] if query[:2].isalpha() else "eq"
    value = query[2:] if query[:2].isalpha() else query
    try:
        instant = parse_instant(actual)
        start = parse_instant(value + {4: "-01-01", 7: "-01"}.get(len(value), ""))
        if len(value) == 4:
            end = start.replace(year=start.year + 1)
        elif len(value) == 7:
            end = start + timedelta(days=monthrange(start.year, start.month)[1])
        else:
            end = start + (timedelta(days=1) if len(value) == 10 else timedelta(seconds=1))
        return {
            "eq": start <= instant < end,
            "ne": not start <= instant < end,
            "gt": instant >= end,
            "ge": instant >= start,
            "lt": instant < start,
            "le": instant < end,
        }[prefix]
    except (KeyError, ValueError, OverflowError) as exc:
        raise failure(400, "Invalid date search.") from exc


def token_matches(coding: Record, query: str) -> bool:
    system, sep, code = query.rpartition("|")
    return (not sep or system == coding.get("system", "")) and (not code or code == coding.get("code"))


def matches(record: Record, key: str, value: str) -> bool:
    if key == "_id":
        return record["id"] == value
    if key in ("patient", "subject", "subject:Patient"):
        return subject(record) == (value if "/" in value else "Patient/" + value)
    if key == "encounter":
        links = record.get("context", {}).get("encounter", [record.get("encounter", {})])
        return any(e.get("reference") == value or e.get("reference") == "Encounter/" + value for e in links)
    if key == "identifier":
        return any(
            token_matches({"system": ident.get("system"), "code": ident["value"]}, value)
            for ident in record.get("identifier", [])
        )
    if key in ("status", "gender"):
        return record.get(key) == value
    if key == "contenttype":
        return any(item["attachment"]["contentType"] == value for item in record.get("content", []))
    if key == "birthdate":
        return "birthDate" in record and date_match(record["birthDate"], value)
    if key == "date":
        date = record.get("effectiveDateTime") or record.get("date") or record.get("period", {}).get("start")
        return bool(date) and date_match(date, value)
    if key in ("type", "code", "category", "clinical-status", "verification-status"):
        field = {"clinical-status": "clinicalStatus", "verification-status": "verificationStatus"}.get(
            key, key
        )
        items = record.get(field, [])
        if isinstance(items, str):
            return value == items
        if isinstance(items, dict):
            items = [items]
        return any(
            item == value
            if isinstance(item, str)
            else any(token_matches(c, value) for c in item.get("coding", []))
            for item in items
        )
    name_field = key.removesuffix(":exact")
    if name_field in ("name", "given", "family"):
        for name in record.get("name", []):
            fields = {
                "given": name["given"],
                "family": [name["family"]],
                "name": [name["text"], name["family"], *name["given"]],
            }
            if key.endswith(":exact"):
                return value in fields[name_field]
            if any(item.casefold().startswith(value.casefold()) for item in fields[name_field]):
                return True
        return False
    return True  # FHIR lenient handling of unknown parameters.


def search(
    ctx: ProviderContext,
    kind: str,
    url: str,
    query: QueryParams,
    restriction: str | None,
    render: Callable[[Record], Record],
    *,
    page_key: str,
    limits: tuple[int, int],
    operation: str = "",
    eligible: Callable[[Record, str], bool],
) -> Record:
    pages = ctx.store.collection("_pages")
    offset = 0
    if page_key in query:
        page = pages.get(query[page_key])
        if (
            not page
            or page["kind"] != kind
            or page["subject"] != restriction
            or page["operation"] != operation
        ):
            raise failure(400, "Invalid page context.")
        query = QueryParams(page["query"])
        offset = page["offset"]
    if kind == "Patient":
        if not any(
            query.get(key)
            for key in (
                "_id",
                "name",
                "given",
                "family",
                "identifier",
                "birthdate",
                "name:exact",
                "given:exact",
                "family:exact",
            )
        ):
            raise failure(400, "Patient search requires a demographic or identifier parameter.")
    elif not any(query.get(key) for key in ("patient", "subject", "subject:Patient", "_id")):
        raise failure(400, "Specify a patient, subject, or _id.")
    if operation and (
        not query.get("patient")
        or any(len(t.split("|")) != 2 or not all(t.split("|")) for t in query.get("type", "").split(","))
    ):
        raise failure(400, "$docref requires patient and type with a system and code.")
    try:
        size = int(query["_count"]) if "_count" in query else limits[0]
        if size < 1:
            raise ValueError
    except ValueError as exc:
        raise failure(400, "Expected positive integer _count.") from exc
    size = min(size, limits[1])
    records = [
        record
        for record in ctx.store.collection(kind)
        if (not restriction or subject(record) == restriction) and eligible(record, operation)
    ]
    for key, values in query.multi_items():
        if not values:
            raise failure(400, "Empty search parameter.")
        records = [r for r in records if any(matches(r, key, value) for value in values.split(","))]
    path = f"{url}/{kind}{operation}"
    links = [{"relation": "self", "url": f"{path}?{query}"}]
    bundle: Record = {
        "resourceType": "Bundle",
        "id": ctx.ids.guid(),
        "type": "searchset",
        "total": len(records),
        "link": links,
    }
    if query.get("_summary") == "count":
        return bundle
    if offset + size < len(records):
        token = ctx.ids.hex(32).upper()
        paging = {page_key: token}
        if page_key == "-pageContext":
            paging["-pageDirection"] = "NEXT"
            params = [*query.multi_items(), *paging.items()]
        else:
            params = list(paging.items())
        pages.put(
            {
                "id": token,
                "query": str(query),
                "offset": offset + size,
                "subject": restriction,
                "kind": kind,
                "operation": operation,
            }
        )
        links.append({"relation": "next", "url": f"{path}?{urlencode(params)}"})
    if records[offset : offset + size]:
        bundle["entry"] = [
            {"fullUrl": f"{url}/{kind}/{r['id']}", "resource": render(r), "search": {"mode": "match"}}
            for r in records[offset : offset + size]
        ]
    return bundle
