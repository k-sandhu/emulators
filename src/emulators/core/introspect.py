"""Procedural runtime introspection engine for the Emulators Workbench UI.

Synthesizes collection schemas, inferred view archetypes (table, board, tree, timeline,
directory), proven cross-collection foreign keys, blob references, FastAPI route maps,
source locations, MCP tool specs, World browser views, and cross-provider entity tracing
directly from a live :class:`~emulators.core.hub.EmulatorHub` — with zero per-provider UI code.
"""

from __future__ import annotations

import base64
import dataclasses
import functools
import inspect
import json
import pkgutil
import re
import time
import tomllib
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi.routing import APIRoute
from starlette.routing import Mount, Route, WebSocketRoute

from emulators.core.data_loader import BUILTIN_DATA_PACKS
from emulators.core.profiles import PROFILES

if TYPE_CHECKING:
    from emulators.core.hub import EmulatorHub
    from emulators.core.provider import ProviderContext

# Domain grouping derived from the repo's coverage catalog; unknown/custom providers fall back to "Other".
CATEGORY_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Workspace & Productivity",
        (
            "microsoft",
            "google",
            "box",
            "dropbox",
            "notion",
            "atlassian",
            "asana",
            "trello",
            "airtable",
            "figma",
        ),
    ),
    ("Messaging & Meetings", ("slack", "zoom", "webex", "twilio", "meta")),
    (
        "Developer Tools & Support",
        ("github", "gitlab", "bitbucket", "linear", "pagerduty", "servicenow", "zendesk", "intercom"),
    ),
    ("CRM & Commerce", ("salesforce", "hubspot", "shopify")),
    ("Tax Preparation", ("drake", "cch")),
    (
        "Market Data",
        (
            "bloomberg",
            "yahoofinance",
            "eodhd",
            "nasdaq",
            "macrodata",
            "marketfiles",
            "cryptomarkets",
            "predictionmarkets",
        ),
    ),
    (
        "Finance & Payments",
        (
            "stripe",
            "quickbooks",
            "xero",
            "square",
            "plaid",
            "wise",
            "moderntreasury",
            "alpaca",
            "alphavantage",
            "questrade",
            "root",
        ),
    ),
    ("Healthcare & Life Sciences", ("epic", "cerner", "healthcare", "lis", "benchling")),
    ("Warehouse & Logistics", ("shipbob", "cin7", "onfleet", "samsara", "project44", "easypost", "amadeus")),
    ("Storage & File Transfer", ("filesystem", "sftp", "s3")),
    ("HR, Recruiting & Payroll", ("bamboohr", "greenhouse", "gusto", "checkr")),
    ("Legal & Education", ("clio", "canvas")),
)

_PROVIDER_CATEGORY: dict[str, str] = {prov: cat for cat, members in CATEGORY_MAP for prov in members}

_PROVIDER_PROFILES: dict[str, list[str]] = {}
for _prof_name, _prof_members in sorted(PROFILES.items()):
    for _m in _prof_members:
        _PROVIDER_PROFILES.setdefault(_m, []).append(_prof_name)

_ISO_DT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_PATH_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::[^}]+)?\}")
_FHIR_REF_RE = re.compile(r"^([A-Z][A-Za-z0-9]+)/([^/\s]+)$")

_TIMEZONE_PREFIXES: tuple[str, ...] = (
    "Africa/",
    "America/",
    "Antarctica/",
    "Arctic/",
    "Asia/",
    "Atlantic/",
    "Australia/",
    "Etc/",
    "Europe/",
    "Indian/",
    "Pacific/",
)
_MIME_PREFIXES: tuple[str, ...] = (
    "application/",
    "audio/",
    "font/",
    "image/",
    "message/",
    "model/",
    "multipart/",
    "text/",
    "video/",
)


def _looks_like_hierarchy_path(val: str) -> bool:
    if "/" not in val or len(val) >= 260:
        return False
    if "://" in val:
        return False
    if val.startswith(_TIMEZONE_PREFIXES) or val.startswith(_MIME_PREFIXES):
        return False
    return not re.match(r"^\d{1,4}/\d{1,2}(?:/\d{2,4})?$", val)


_TITLE_KEYS: tuple[str, ...] = (
    "title",
    "subject",
    "displayName",
    "display_name",
    "name",
    "Name",
    "full_name",
    "FullName",
    "CompanyName",
    "summary",
    "Summary",
    "identifier",
    "CaseNumber",
    "DocNumber",
    "number",
    "accession_number",
    "order_number",
    "sku",
    "filename",
    "file_name",
    "path",
    "key",
    "FullyQualifiedName",
    "email",
    "mail",
    "username",
    "login",
    "label",
    "MasterLabel",
    "text",
    "body",
)

_SUBTITLE_KEYS: tuple[str, ...] = (
    "email",
    "mail",
    "userPrincipalName",
    "description",
    "Description",
    "jobTitle",
    "job_title",
    "company",
    "companyName",
    "status",
    "Status",
    "state",
    "stage",
    "StageName",
    "type",
    "Type",
    "kind",
    "category",
    "object",
    "resourceType",
    "path",
    "key",
    "url",
    "html_url",
    "phone",
)

_STATUS_KEY_HINTS: set[str] = {
    "status",
    "state",
    "stage",
    "stagename",
    "priority",
    "prioritylabel",
    "severity",
    "kind",
    "type",
    "category",
    "clinicalstatus",
    "verificationstatus",
    "fulfillment_status",
    "financial_status",
    "subscription_status",
    "specimen_status",
    "docstatus",
    "role",
    "visibility",
    "direction",
    "mode",
    "rating",
    "resolution",
    "billing",
    "classification",
    "accounttype",
    "fstype",
}

_TIMESTAMP_KEY_HINTS: tuple[str, ...] = (
    "created_at",
    "createdat",
    "createddatetime",
    "created_time",
    "timecreated",
    "createddate",
    "created",
    "updated_at",
    "updatedat",
    "lastmodifieddatetime",
    "last_edited_time",
    "timelastmodified",
    "sent",
    "sentdatetime",
    "receiveddatetime",
    "ordered_at",
    "timestamp",
    "date",
    "txndate",
    "start",
    "starttime",
    "ts",
    "effectivedatetime",
    "recordeddate",
    "creation_date",
)

_PARENT_KEY_HINTS: set[str] = {
    "parent_id",
    "parentid",
    "parentfolderid",
    "parent_folder_id",
    "parent_ino",
    "parent_specimen_id",
    "parent",
    "reply_to_id",
    "manager_id",
    "thread_ts",
    "folder_id",
}

_PATH_KEY_HINTS: set[str] = {
    "path",
    "key",
    "full_path",
    "filepath",
    "file_path",
    "folder",
    "target",
    "fullyqualifiedname",
    "weburl",
}

_BODY_KEY_HINTS: set[str] = {
    "body",
    "text",
    "plain_body",
    "html_body",
    "description",
    "content",
    "message",
    "bodypreview",
    "clinical_notes",
    "notes",
    "memo",
    "patch",
    "snippet",
}

_CURRENCY_KEY_HINTS: set[str] = {
    "amount",
    "total",
    "totalamt",
    "total_price",
    "subtotal",
    "balance",
    "unit_price",
    "unit_amount",
    "price",
    "cost",
    "fee",
    "revenue",
    "annualrevenue",
    "monthly_amount",
    "amount_due",
    "amount_paid",
    "paid_amount",
    "rate",
}

_BOARD_COLLECTION_HINTS: set[str] = {
    "issues",
    "pulls",
    "pull_requests",
    "merge_requests",
    "tickets",
    "cases",
    "case",
    "opportunities",
    "opportunity",
    "deals",
    "leads",
    "lead",
    "tasks",
    "cards",
    "orders",
    "fulfillment_orders",
    "fulfillments",
    "incidents",
    "work_items",
    "stories",
    "workflows",
    "workflow_runs",
    "shipments",
    "invoices",
    "invoice",
    "bills",
    "bill",
    "subscriptions",
    "disputes",
    "specimens",
    "claims",
    "reports",
    "runs",
    "draft_orders",
    "conversions",
    "candidates",
    "applications",
    "time_off_requests",
    "offers",
    "goals",
    "jobs",
}

_TIMELINE_COLLECTION_HINTS: set[str] = {
    "messages",
    "emails",
    "mail",
    "threads",
    "events",
    "calendar_events",
    "meetings",
    "commits",
    "comments",
    "activities",
    "audit_logs",
    "logs",
    "hl7_messages",
    "critical_alerts",
    "alerts",
    "deliveries",
    "conversations",
    "calls",
    "chats",
    "chat_messages",
    "channel_messages",
    "notifications",
    "observations",
    "encounters",
    "transactions",
    "balance_transactions",
    "payments",
    "charges",
}

_DIRECTORY_COLLECTION_HINTS: set[str] = {
    "users",
    "people",
    "members",
    "employees",
    "contacts",
    "contact",
    "customers",
    "customer",
    "accounts",
    "account",
    "organizations",
    "orgs",
    "teams",
    "groups",
    "vendors",
    "vendor",
    "drivers",
    "vehicles",
    "workers",
    "admins",
    "patients",
    "patient",
    "practitioners",
    "practitioner",
    "hubs",
    "warehouses",
    "facilities",
    "instruments",
    "products",
    "bots",
}

WORLD_SECTIONS: tuple[str, ...] = (
    "offices",
    "departments",
    "people",
    "groups",
    "teams",
    "chats",
    "clients",
    "vendors",
    "engagements",
    "spaces",
    "documents",
    "meetings",
    "email_threads",
    "accounts",
    "items",
    "invoices",
    "payments",
    "bills",
    "deals",
    "leads",
    "cases",
    "products",
    "card_customers",
    "conversations",
    "lab_panels",
    "lab_instruments",
    "lab_orders",
    "lab_results",
    "warehouses",
    "inventory_skus",
    "stock_positions",
    "warehouse_receipts",
    "fulfillment_orders",
    "fleet_depots",
    "fleet_vehicles",
    "fleet_drivers",
    "dispatch_stops",
    "route_plans",
    "storage_mounts",
    "sftp_partners",
    "object_buckets",
)


def _pkg_root() -> Path:
    return Path(__file__).resolve().parents[1]  # src/emulators


def _repo_root() -> Path | None:
    candidate = _pkg_root().parents[1]
    if (candidate / "docs" / "providers").is_dir():
        return candidate
    return None


def provider_category(name: str) -> str:
    return _PROVIDER_CATEGORY.get(name, "Other")


def provider_profiles(name: str) -> list[str]:
    return list(_PROVIDER_PROFILES.get(name, []))


def to_jsonable(value: Any, *, max_depth: int = 8) -> Any:
    """Convert arbitrary runtime values (dataclasses, datetimes, bytes, sets) into safe JSON types."""
    if max_depth <= 0:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        preview = value[:120].decode("utf-8", errors="replace")
        return {"_type": "bytes", "size": len(value), "preview": preview}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        for f in dataclasses.fields(value):
            if f.name.startswith("_"):
                continue
            out[f.name] = to_jsonable(getattr(value, f.name), max_depth=max_depth - 1)
        return out
    if isinstance(value, dict):
        return {str(k): to_jsonable(v, max_depth=max_depth - 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v, max_depth=max_depth - 1) for v in value]
    return str(value)


def _humanize_label(key: str) -> str:
    if not key:
        return ""
    s = key.lstrip("_")
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = s.replace("_", " ").replace("-", " ").strip()
    return s[:1].upper() + s[1:] if s else key


def _stem(name: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower().strip("_")
    for suffix in ("_ids", "_id", "_ref", "_key", "_name", "_number", "_code", "_guid", "_sid", "_uid"):
        if s.endswith(suffix) and len(s) > len(suffix):
            s = s[: -len(suffix)]
            break
    if s.endswith("ies") and len(s) > 4:
        s = s[:-3] + "y"
    elif s.endswith("ses") and len(s) > 4:
        s = s[:-2]
    elif s.endswith("s") and len(s) > 3 and not s.endswith("ss"):
        s = s[:-1]
    return s


def _stems_match(field_name: str, collection_name: str) -> bool:
    fs = _stem(field_name)
    cs = _stem(collection_name)
    if not fs or not cs:
        return False
    if fs == cs:
        return True
    if cs.endswith(f"_{fs}") or fs.endswith(f"_{cs}"):
        return True
    # Common aliases: author/owner/creator/assignee -> users/members/people; parent -> self
    if fs in (
        "author",
        "owner",
        "creator",
        "assignee",
        "organizer",
        "sender",
        "actor",
        "reporter",
    ) and cs in (
        "user",
        "member",
        "person",
        "people",
        "employee",
        "admin",
    ):
        return True
    if fs in ("repo", "repository") and cs in ("repo", "repository"):
        return True
    if fs in ("org", "organization") and cs in ("org", "organization"):
        return True
    return fs in ("subject", "patient") and cs == "patient"


def _is_timestamp_value(key: str, val: Any) -> bool:
    if isinstance(val, str):
        if len(val) >= 10 and _ISO_DT_RE.match(val):
            return True
        if key.lower() in ("ts", "thread_ts", "event_ts") and re.match(r"^\d{10}(?:\.\d+)?$", val):
            return True
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        lk = key.lower()
        if any(hint in lk for hint in ("time", "created", "updated", "date", "_at", "_on", "exp", "ts")):
            if 1_000_000_000 <= val <= 2_500_000_000:  # Unix seconds ~2001-2049
                return True
            if 1_000_000_000_000 <= val <= 2_500_000_000_000:  # Unix ms
                return True
    return False


def _extract_ref_candidates(val: Any) -> list[tuple[str | None, str]]:
    """Extract ``(explicit_collection_hint, candidate_id)`` tuples from a record field value."""
    out: list[tuple[str | None, str]] = []
    if val is None or isinstance(val, bool):
        return out
    if isinstance(val, (str, int)):
        s = str(val)
        if not s or len(s) > 200:
            return out
        m = _FHIR_REF_RE.match(s)
        if m:
            out.append((m.group(1), m.group(2)))
        else:
            out.append((None, s))
        return out
    if isinstance(val, dict):
        if "reference" in val and isinstance(val["reference"], str):
            m = _FHIR_REF_RE.match(val["reference"])
            if m:
                out.append((m.group(1), m.group(2)))
        for sub_k in ("id", "Id", "value", "page_id", "database_id", "block_id", "key", "gid"):
            sub_v = val.get(sub_k)
            if isinstance(sub_v, (str, int)) and not isinstance(sub_v, bool):
                hint = None
                if sub_k == "page_id":
                    hint = "pages"
                elif sub_k == "database_id":
                    hint = "databases"
                elif sub_k == "block_id":
                    hint = "blocks"
                out.append((hint, str(sub_v)))
                break
        return out
    if isinstance(val, list) and len(val) <= 25:
        for item in val[:10]:
            if isinstance(item, (str, int)) and not isinstance(item, bool):
                s = str(item)
                if s and len(s) <= 200:
                    out.append((None, s))
            elif isinstance(item, dict):
                for sub_k in ("id", "Id", "value", "reference"):
                    sub_v = item.get(sub_k)
                    if isinstance(sub_v, (str, int)) and not isinstance(sub_v, bool):
                        if sub_k == "reference" and isinstance(sub_v, str):
                            m = _FHIR_REF_RE.match(sub_v)
                            if m:
                                out.append((m.group(1), m.group(2)))
                        else:
                            out.append((None, str(sub_v)))
                        break
    return out


def _detect_primary_id_field(items: list[tuple[str, Any]]) -> str:
    if not items:
        return "id"
    sample = items[:30]
    for candidate in ("id", "Id", "ID", "gid", "sid", "key", "uid", "ino"):
        matches = sum(1 for k, rec in sample if isinstance(rec, dict) and str(rec.get(candidate, "")) == k)
        if matches >= max(1, len(sample) // 2):
            return candidate
    for candidate in ("id", "Id", "ID", "gid", "sid"):
        if any(isinstance(rec, dict) and candidate in rec for _, rec in sample):
            return candidate
    return "_store_key"


def _scalar_preview(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (int, float, bool)):
        return str(val)
    if isinstance(val, dict):
        # Notion rich_text / title / FHIR name / QuickBooks ref helpers
        for k in ("plain_text", "name", "Name", "displayName", "title", "text", "value", "display", "email"):
            if k in val and isinstance(val[k], str) and val[k].strip():
                return val[k].strip()
        if "title" in val and isinstance(val["title"], list) and val["title"]:
            first = val["title"][0]
            if isinstance(first, dict) and isinstance(first.get("plain_text"), str):
                return first["plain_text"].strip()
    if isinstance(val, list) and val:
        first = val[0]
        if isinstance(first, dict):
            if isinstance(first.get("plain_text"), str):
                return "".join(x.get("plain_text", "") for x in val if isinstance(x, dict)).strip()
            if isinstance(first.get("text"), str):
                return first["text"].strip()
            if isinstance(first.get("family"), str):
                given = " ".join(first.get("given") or [])
                return f"{given} {first['family']}".strip()
    return ""


def _record_title_and_subtitle(
    key: str,
    rec: Any,
    title_field: str | None,
    subtitle_field: str | None,
) -> tuple[str, str]:
    if not isinstance(rec, dict):
        return key, str(rec)[:120]
    title = ""
    if title_field and title_field in rec:
        title = _scalar_preview(rec.get(title_field))
    if not title:
        # Handle first_name + last_name pairs cleanly
        fn = rec.get("first_name") or rec.get("firstName") or rec.get("givenName")
        ln = rec.get("last_name") or rec.get("lastName") or rec.get("surname")
        if isinstance(fn, str) and isinstance(ln, str) and (fn or ln):
            title = f"{fn} {ln}".strip()
    if not title:
        # Notion page properties.Name / properties.title
        props = rec.get("properties")
        if isinstance(props, dict):
            for pval in props.values():
                if isinstance(pval, dict) and pval.get("type") == "title":
                    t = _scalar_preview(pval.get("title"))
                    if t:
                        title = t
                        break
    if not title:
        for k in _TITLE_KEYS:
            if k in rec:
                cand = _scalar_preview(rec[k])
                if cand:
                    title = cand
                    break
    if not title:
        title = key
    if len(title) > 120:
        title = title[:117] + "…"

    subtitle = ""
    if subtitle_field and subtitle_field != title_field and subtitle_field in rec:
        subtitle = _scalar_preview(rec.get(subtitle_field))
    if not subtitle:
        for k in _SUBTITLE_KEYS:
            if k != title_field and k in rec:
                cand = _scalar_preview(rec[k])
                if cand and cand != title:
                    subtitle = cand
                    break
    if len(subtitle) > 140:
        subtitle = subtitle[:137] + "…"
    return title, subtitle


def _find_blobs_in_value(val: Any, blobs: Any, prefix: str = "", depth: int = 0) -> list[dict[str, Any]]:
    if depth > 4:
        return []
    found: list[dict[str, Any]] = []
    if isinstance(val, str):
        if len(val) == 64 and _HEX64_RE.match(val) and blobs.has(val):
            found.append({"field": prefix or "value", "sha256": val, "size": blobs.size(val)})
    elif isinstance(val, dict):
        for k, v in val.items():
            sub_prefix = f"{prefix}.{k}" if prefix else str(k)
            found.extend(_find_blobs_in_value(v, blobs, sub_prefix, depth + 1))
    elif isinstance(val, list):
        for idx, item in enumerate(val[:20]):
            sub_prefix = f"{prefix}[{idx}]"
            found.extend(_find_blobs_in_value(item, blobs, sub_prefix, depth + 1))
    return found


def sniff_blob(data: bytes) -> tuple[str, str]:
    """Return ``(media_type, preview_kind)`` for arbitrary blob bytes."""
    if data.startswith(b"%PDF-"):
        return "application/pdf", "pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "image"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "image"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "image"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WAVE":
        return "audio/wav", "audio"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4", "audio"
        return "video/mp4", "video"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(data)) as zf:
                names = set(zf.namelist())
                if any(n.startswith("word/") for n in names):
                    return (
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        "download",
                    )
                if any(n.startswith("xl/") for n in names):
                    return (
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        "download",
                    )
                if any(n.startswith("ppt/") for n in names):
                    return (
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                        "download",
                    )
        except Exception:
            pass
        return "application/zip", "download"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "application/octet-stream", "download"
    stripped = text.lstrip()
    if stripped.startswith("<svg"):
        return "image/svg+xml", "image"
    if stripped.startswith(("{", "[")):
        try:
            json.loads(stripped)
            return "application/json; charset=utf-8", "text"
        except ValueError:
            pass
    if stripped.startswith(("<?xml", "<")):
        return "application/xml; charset=utf-8", "text"
    if stripped.startswith("WEBVTT"):
        return "text/vtt; charset=utf-8", "text"
    return "text/plain; charset=utf-8", "text"


def _build_collection_key_index(ctx: ProviderContext) -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    with ctx.store.lock:
        for cname in ctx.store.names():
            if cname.startswith("_"):
                continue
            coll = ctx.store.collection(cname)
            if len(coll) > 0:
                index[cname] = set(coll.ids())
    return index


def _infer_fk_target(
    source_coll: str,
    field_name: str,
    id_field: str,
    sample_pairs: list[tuple[str, Any]],
    key_index: dict[str, set[str]],
) -> tuple[str | None, int]:
    """Return ``(target_collection, matched_record_count)`` if field holds proven FKs."""
    if field_name.startswith("_"):
        return None, 0
    is_primary_id = field_name == id_field
    best_target: str | None = None
    best_score: tuple[int, int, int] = (0, 0, 0)
    best_matches = 0
    total_non_empty = 0
    cand_per_rec: list[tuple[str, list[tuple[str | None, str]]]] = []
    for own_key, val in sample_pairs:
        cands = _extract_ref_candidates(val)
        if cands:
            total_non_empty += 1
            cand_per_rec.append((own_key, cands))
    if total_non_empty == 0:
        return None, 0

    for target_coll, target_keys in key_index.items():
        if is_primary_id and target_coll == source_coll:
            continue
        stem_hit = _stems_match(field_name, target_coll) or (
            target_coll == source_coll and field_name.lower() in _PARENT_KEY_HINTS
        )
        matched_records = 0
        non_trivial_matches = 0
        explicit_hint_matches = 0
        for own_key, cands in cand_per_rec:
            rec_hit = False
            for hint, token in cands:
                if hint is not None and hint != target_coll:
                    continue
                # A self-referential FK must point to a DIFFERENT record in the same collection,
                # never an alias of the record's own key (such as GitHub ``gh_id`` == ``id``).
                if target_coll == source_coll and token == own_key:
                    continue
                if token in target_keys:
                    # Guard against trivial short integer collisions like "0", "1", "2"
                    is_small_int = token.isdigit() and len(token) <= 2
                    if is_small_int and not stem_hit and hint is None:
                        continue
                    if len(token) < 2 and not stem_hit:
                        continue
                    rec_hit = True
                    if not is_small_int and len(token) >= 3:
                        non_trivial_matches += 1
                    if hint == target_coll:
                        explicit_hint_matches += 1
                    break
            if rec_hit:
                matched_records += 1
        if matched_records == 0:
            continue
        ratio = matched_records / total_non_empty
        if explicit_hint_matches > 0:
            pass
        elif stem_hit:
            if ratio < 0.2:
                continue
        else:
            if is_primary_id:
                continue
            if non_trivial_matches == 0 or ratio < 0.45:
                continue
        score = (1 if explicit_hint_matches else 0, 1 if stem_hit else 0, matched_records)
        if score > best_score:
            best_score = score
            best_target = target_coll
            best_matches = matched_records

    return best_target, best_matches


def analyze_collection(
    ctx: ProviderContext,
    coll_name: str,
    key_index: dict[str, set[str]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Procedurally infer a collection's schema, archetype, columns, facets, and FK edges."""
    if key_index is None:
        key_index = _build_collection_key_index(ctx)
    with ctx.store.lock:
        coll = ctx.store.collection(coll_name)
        all_items = coll.items()
    total_count = len(all_items)
    internal = coll_name.startswith("_")
    sample_items = all_items[:150]
    id_field = _detect_primary_id_field(sample_items)

    # Collect field observations paired with owning store keys
    dict_items = [(k, rec) for k, rec in sample_items if isinstance(rec, dict)]
    field_order: list[str] = []
    field_pairs: dict[str, list[tuple[str, Any]]] = {}
    for k, rec in dict_items:
        for fk, v in rec.items():
            if fk not in field_pairs:
                field_order.append(fk)
                field_pairs[fk] = []
            field_pairs[fk].append((k, v))

    fields_meta: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []
    fk_targets: dict[str, str] = {}
    blob_fields: list[str] = []

    sample_n = max(1, len(dict_items))
    for fname in field_order:
        pairs = field_pairs[fname]
        non_null_pairs = [(k, v) for k, v in pairs if v is not None and v != ""]
        non_null = [v for _, v in non_null_pairs]
        nullable = len(non_null) < len(dict_items)
        types_seen: set[str] = set()
        scalar_counts: Counter[str] = Counter()
        str_lengths: list[int] = []
        has_blob = False
        has_slash_path = 0
        email_hits = 0
        url_hits = 0
        dt_hits = 0

        for v in non_null:
            if isinstance(v, bool):
                types_seen.add("boolean")
                scalar_counts[str(v).lower()] += 1
            elif isinstance(v, (int, float)):
                types_seen.add("number")
                if _is_timestamp_value(fname, v):
                    dt_hits += 1
                else:
                    scalar_counts[str(v)] += 1
            elif isinstance(v, str):
                types_seen.add("string")
                str_lengths.append(len(v))
                if len(v) <= 80:
                    scalar_counts[v] += 1
                if len(v) == 64 and _HEX64_RE.match(v) and ctx.store.blobs.has(v):
                    has_blob = True
                if _is_timestamp_value(fname, v):
                    dt_hits += 1
                elif _EMAIL_RE.match(v):
                    email_hits += 1
                elif v.startswith(("http://", "https://")):
                    url_hits += 1
                if _looks_like_hierarchy_path(v):
                    has_slash_path += 1
            elif isinstance(v, list):
                types_seen.add("array")
                if not has_blob and _find_blobs_in_value(v, ctx.store.blobs, fname):
                    has_blob = True
            elif isinstance(v, dict):
                types_seen.add("object")
                if not has_blob and _find_blobs_in_value(v, ctx.store.blobs, fname):
                    has_blob = True

        if has_blob:
            blob_fields.append(fname)

        target_coll, fk_matches = (
            (None, 0)
            if internal or has_blob
            else _infer_fk_target(coll_name, fname, id_field, non_null_pairs, key_index)
        )
        if target_coll is not None:
            fk_targets[fname] = target_coll
            relations.append(
                {
                    "from_collection": coll_name,
                    "field": fname,
                    "to_collection": target_coll,
                    "match_count": fk_matches,
                    "self_ref": target_coll == coll_name,
                }
            )

        lf = fname.lower()
        distinct_n = len(scalar_counts)
        avg_len = (sum(str_lengths) / len(str_lengths)) if str_lengths else 0.0
        n_non_null = max(1, len(non_null))

        # Determine semantic kind
        if has_blob:
            kind = "blob"
        elif fname.startswith("_"):
            kind = "internal"
        elif target_coll is not None:
            kind = "fk"
        elif fname == id_field or lf in ("id", "gid", "sid", "uid", "uuid", "node_id", "sha"):
            kind = "id"
        elif types_seen == {"boolean"}:
            kind = "boolean"
        elif dt_hits >= max(1, int(n_non_null * 0.6)):
            kind = "datetime"
        elif email_hits >= max(1, int(n_non_null * 0.6)):
            kind = "email"
        elif url_hits >= max(1, int(n_non_null * 0.6)):
            kind = "url"
        elif "number" in types_seen and types_seen <= {"number"} and lf in _CURRENCY_KEY_HINTS:
            kind = "currency"
        elif types_seen == {"number"}:
            kind = "number"
        elif types_seen == {"array"}:
            kind = "array"
        elif types_seen == {"object"}:
            kind = "object"
        elif lf in _STATUS_KEY_HINTS and 1 <= distinct_n <= 15 and types_seen <= {"string", "number"}:
            kind = "status"
        elif (
            lf in _BODY_KEY_HINTS
            or avg_len > 95
            or any(isinstance(v, str) and "\n" in v for v in non_null[:15])
        ):
            kind = "longtext"
        elif (
            "string" in types_seen
            and types_seen <= {"string"}
            and 2 <= distinct_n <= 12
            and distinct_n <= max(2, int(sample_n * 0.65))
            and avg_len <= 32
        ):
            kind = "enum"
        else:
            kind = "string"

        sample_preview = [k for k, _ in scalar_counts.most_common(6)]
        fields_meta.append(
            {
                "key": fname,
                "label": _humanize_label(fname),
                "types": sorted(types_seen) or ["null"],
                "kind": kind,
                "nullable": nullable,
                "distinct_count": distinct_n,
                "sample_values": sample_preview,
                "target_collection": target_coll,
                "is_blob": has_blob,
                "internal": fname.startswith("_"),
                "_slash_ratio": has_slash_path / n_non_null,
                "_counts": scalar_counts,
            }
        )

    field_by_key = {f["key"]: f for f in fields_meta}

    # Pick key structural roles procedurally
    title_field: str | None = None
    for cand in _TITLE_KEYS:
        if cand in field_by_key and field_by_key[cand]["kind"] not in ("internal", "blob", "boolean"):
            title_field = cand
            break
    if title_field is None:
        for f in fields_meta:
            if not f["internal"] and f["kind"] in ("string", "email", "id"):
                title_field = f["key"]
                break

    subtitle_field: str | None = None
    for cand in _SUBTITLE_KEYS:
        if (
            cand != title_field
            and cand in field_by_key
            and field_by_key[cand]["kind"] not in ("internal", "blob", "array", "object")
        ):
            subtitle_field = cand
            break

    # Status field (prefer explicit status/state/stage/priority with 2..12 distinct values)
    status_field: str | None = None
    status_priority = ("status", "state", "stage", "stagename", "priority", "prioritylabel", "severity")
    for hint in status_priority:
        for f in fields_meta:
            if f["key"].lower() == hint and 1 <= f["distinct_count"] <= 12 and not f["internal"]:
                status_field = f["key"]
                break
        if status_field:
            break
    if status_field is None:
        for f in fields_meta:
            if f["kind"] == "status" and 2 <= f["distinct_count"] <= 10:
                status_field = f["key"]
                break
    if status_field is None:
        for f in fields_meta:
            if f["kind"] == "enum" and 2 <= f["distinct_count"] <= 8:
                status_field = f["key"]
                break

    # Timestamp field
    timestamp_field: str | None = None
    for hint in _TIMESTAMP_KEY_HINTS:
        for f in fields_meta:
            if f["key"].lower() == hint and f["kind"] == "datetime":
                timestamp_field = f["key"]
                break
        if timestamp_field:
            break
    if timestamp_field is None:
        for f in fields_meta:
            if f["kind"] == "datetime" and not f["internal"]:
                timestamp_field = f["key"]
                break

    # Parent field (self-referential FK with a hierarchical key name!)
    parent_field: str | None = None
    for rel in relations:
        if rel["self_ref"] and (
            rel["field"].lower() in _PARENT_KEY_HINTS
            or any(
                tok in rel["field"].lower()
                for tok in ("parent", "folder", "reply", "manager", "thread", "root", "super")
            )
        ):
            parent_field = rel["field"]
            break

    # Path field (explicit path/key/folder field whose values look like real hierarchical paths)
    path_field: str | None = None
    for f in fields_meta:
        if not f["internal"] and f["key"].lower() in _PATH_KEY_HINTS and f["_slash_ratio"] >= 0.25:
            path_field = f["key"]
            break

    body_field: str | None = None
    for f in fields_meta:
        if not f["internal"] and (f["key"].lower() in _BODY_KEY_HINTS or f["kind"] == "longtext"):
            body_field = f["key"]
            break

    email_field = next((f["key"] for f in fields_meta if f["kind"] == "email" and not f["internal"]), None)
    amount_field = next(
        (f["key"] for f in fields_meta if f["kind"] == "currency" and not f["internal"]), None
    )

    # Auto-rank table columns (5..7 highest-signal fields)
    def _col_priority(f: dict[str, Any]) -> tuple[int, int]:
        k = f["key"]
        if f["internal"]:
            return (99, 0)
        if k == title_field:
            return (0, 0)
        if k == status_field:
            return (1, 0)
        if k == path_field:
            return (2, 0)
        if k == email_field:
            return (3, 0)
        if k == amount_field:
            return (4, 0)
        if f["kind"] == "fk":
            return (5, 0)
        if f["kind"] in ("status", "enum"):
            return (6, 0)
        if k == timestamp_field:
            return (7, 0)
        if f["kind"] in ("boolean", "number", "currency"):
            return (8, 0)
        if k == id_field:
            return (9, 0)
        if f["kind"] in ("string", "url", "datetime"):
            return (10, 0)
        if f["kind"] == "blob":
            return (11, 0)
        if f["kind"] == "longtext":
            return (15, 0)
        return (20, 0)

    ranked_cols = sorted(
        [f for f in fields_meta if not f["internal"] and f["kind"] not in ("object", "array")],
        key=_col_priority,
    )[:7]
    if not ranked_cols:
        ranked_cols = [f for f in fields_meta if not f["internal"]][:6]
    columns = [
        {
            "key": f["key"],
            "label": f["label"],
            "kind": f["kind"],
            "target_collection": f["target_collection"],
        }
        for f in ranked_cols
    ]

    # Auto-facets (up to 4 filterable status/enum/boolean fields)
    facets: list[dict[str, Any]] = []
    for f in sorted(fields_meta, key=lambda x: (0 if x["key"] == status_field else 1, x["distinct_count"])):
        if f["internal"]:
            continue
        if f["kind"] in ("status", "enum", "boolean") and 2 <= f["distinct_count"] <= 12:
            facets.append(
                {
                    "key": f["key"],
                    "label": f["label"],
                    "kind": f["kind"],
                    "values": [{"value": v, "count": c} for v, c in f["_counts"].most_common(12)],
                }
            )
            if len(facets) >= 4:
                break

    # Procedural view archetype synthesis
    coll_lower = coll_name.lower()
    path_distinct = field_by_key[path_field]["distinct_count"] if path_field else 0
    can_tree = bool(parent_field or (path_field and path_distinct >= 2)) and total_count >= 1
    can_board = bool(
        status_field
        and field_by_key[status_field]["distinct_count"] >= 2
        and field_by_key[status_field]["distinct_count"] <= 10
        and total_count >= 2
    )
    has_start_end = any(k.lower() in ("start", "starttime", "start_time") for k in field_by_key) and any(
        k.lower() in ("end", "endtime", "end_time") for k in field_by_key
    )
    can_timeline = bool(
        timestamp_field
        and (body_field or has_start_end or coll_lower in _TIMELINE_COLLECTION_HINTS)
        and total_count >= 1
    )
    can_directory = bool(
        (email_field or coll_lower in _DIRECTORY_COLLECTION_HINTS)
        and title_field is not None
        and total_count >= 1
    )

    supported_views: list[str] = ["table"]
    if can_board:
        supported_views.append("board")
    if can_tree:
        supported_views.append("tree")
    if can_timeline:
        supported_views.append("timeline")
    if can_directory:
        supported_views.append("directory")
    supported_views.append("json")

    # Choose default primary view
    default_view = "table"
    if can_board and coll_lower in _BOARD_COLLECTION_HINTS:
        default_view = "board"
    elif can_tree and (
        coll_lower
        in (
            "vfs_inodes",
            "objects",
            "folders",
            "mail_folders",
            "contact_folders",
            "drive_items",
            "files",
            "pages",
            "blocks",
            "documents",
            "entries",
        )
        or (path_field is not None and path_distinct >= 3)
        or parent_field is not None
    ):
        default_view = "tree"
    elif can_timeline and (has_start_end or coll_lower in _TIMELINE_COLLECTION_HINTS):
        default_view = "timeline"
    elif can_directory and email_field and coll_lower in _DIRECTORY_COLLECTION_HINTS:
        default_view = "directory"

    # Strip private helper keys from fields_meta
    clean_fields = [{k: v for k, v in f.items() if not k.startswith("_")} for f in fields_meta]

    spec = {
        "name": coll_name,
        "label": _humanize_label(coll_name),
        "count": total_count,
        "internal": internal,
        "id_field": id_field,
        "title_field": title_field,
        "subtitle_field": subtitle_field,
        "status_field": status_field,
        "timestamp_field": timestamp_field,
        "parent_field": parent_field,
        "path_field": path_field,
        "body_field": body_field,
        "email_field": email_field,
        "amount_field": amount_field,
        "default_view": default_view,
        "supported_views": supported_views,
        "columns": columns,
        "facets": facets,
        "fields": clean_fields,
        "blob_fields": blob_fields,
        "fk_targets": fk_targets,
    }
    return spec, relations


def analyze_store(ctx: ProviderContext) -> dict[str, Any]:
    """Analyze all collections, proven relations, blobs, and store.meta for one provider."""
    key_index = _build_collection_key_index(ctx)
    collections: list[dict[str, Any]] = []
    all_relations: list[dict[str, Any]] = []
    for cname in ctx.store.names():
        spec, rels = analyze_collection(ctx, cname, key_index)
        collections.append(spec)
        all_relations.extend(rels)
    # Sort: non-internal first by count descending, then internal
    collections.sort(key=lambda c: (1 if c["internal"] else 0, -c["count"], c["name"]))
    meta_summary: dict[str, Any] = {}
    with ctx.store.lock:
        for mk, mv in sorted(ctx.store.meta.items()):
            jval = to_jsonable(mv, max_depth=4)
            serialized = json.dumps(jval, default=str)
            if len(serialized) > 4000:
                meta_summary[mk] = {
                    "_truncated": True,
                    "type": type(mv).__name__,
                    "size": len(mv) if hasattr(mv, "__len__") else len(serialized),
                    "preview": serialized[:600] + "…",
                }
            else:
                meta_summary[mk] = jval
    return {
        "collections": collections,
        "relations": all_relations,
        "meta": meta_summary,
        "blobs_count": len(ctx.store.blobs),
    }


def _iter_app_routes(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Recursively expand FastAPI ``_IncludedRouter``, ``Mount``, and regular routes."""
    for r in routes:
        if hasattr(r, "_get_effective_routes"):
            try:
                effective = r._get_effective_routes()
                if effective:
                    yield from _iter_app_routes(effective, prefix)
                    continue
            except Exception:
                pass
        if hasattr(r, "original_router") and hasattr(r, "include_context"):
            ic = r.include_context
            sub_prefix = prefix + getattr(ic, "prefix", "")
            yield from _iter_app_routes(r.original_router.routes, sub_prefix)
            continue
        if isinstance(r, Mount):
            sub_routes = getattr(r.app, "routes", None)
            if sub_routes:
                yield from _iter_app_routes(sub_routes, prefix + r.path)
            continue
        if isinstance(r, (APIRoute, Route, WebSocketRoute)):
            yield prefix + r.path, r


@functools.lru_cache(maxsize=4096)
def _source_location(fn: Any) -> tuple[str | None, int | None]:
    if fn is None:
        return None, None
    try:
        target = inspect.unwrap(fn)
        src_file = inspect.getsourcefile(target)
        _, start_line = inspect.getsourcelines(target)
        if not src_file:
            return None, None
        p = Path(src_file).resolve()
        pkg_parent = _pkg_root().parent  # src/
        if p.is_relative_to(pkg_parent):
            return p.relative_to(pkg_parent).as_posix(), start_line
        return p.name, start_line
    except Exception:
        return None, None


def _route_group(path: str, tags: list[str] | None = None) -> str:
    if tags:
        clean = [str(t) for t in tags if str(t) != "emulator control plane"]
        if clean:
            return clean[0]
    parts = [p for p in path.strip("/").split("/") if p and not p.startswith("{")]
    # Skip leading version prefixes like v1, v1.0, v2, api, beta, 2010-04-01
    filtered = [
        p
        for p in parts
        if not re.match(r"^(?:v\d+(?:\.\d+)?|beta|api|r4|rest|ExternalApi|20\d{2}-\d{2}-\d{2})$", p, re.I)
    ]
    if filtered:
        return "/".join(filtered[:2])
    return "/".join(parts[:2]) or "root"


def _sample_param_values(ctx: ProviderContext) -> dict[str, str]:
    """Build opportunistic real parameter values from ``ctx.world`` and ``ctx.store`` for Playground."""
    samples: dict[str, str] = {
        "org": ctx.world.org.slug,
        "owner": ctx.world.org.slug,
        "tenant": ctx.world.org.microsoft_tenant_id,
        "realm_id": ctx.world.org.quickbooks_realm_id,
        "realmid": ctx.world.org.quickbooks_realm_id,
        "account_sid": ctx.world.org.twilio_account_sid,
    }
    if ctx.world.active_employees:
        emp = ctx.world.active_employees[0]
        samples.update(
            {
                "username": emp.username.replace(".", "-"),
                "user": emp.id,
                "user_id": emp.id,
                "identifier": emp.email,
                "email": emp.email,
            }
        )
    with ctx.store.lock:
        for cname in ctx.store.names():
            if cname.startswith("_"):
                continue
            coll = ctx.store.collection(cname)
            ids = coll.ids()
            if not ids:
                continue
            first_id = ids[0]
            first_rec = coll.get(first_id)
            st = _stem(cname)
            samples.setdefault(f"{st}_id", first_id)
            samples.setdefault(f"{st}id", first_id)
            if isinstance(first_rec, dict):
                if cname in ("repos", "repositories") and isinstance(first_rec.get("name"), str):
                    samples["repo"] = first_rec["name"]
                    if isinstance(first_rec.get("owner"), dict) and isinstance(
                        first_rec["owner"].get("login"), str
                    ):
                        samples["owner"] = first_rec["owner"]["login"]
                if cname == "buckets" and isinstance(first_rec.get("name"), str):
                    samples["bucket"] = first_rec["name"]
                if cname in ("users", "members") and isinstance(first_rec.get("login"), str):
                    samples["username"] = first_rec["login"]
    return samples


def _fill_sample_path(path: str, samples: dict[str, str]) -> str:
    def _sub(match: re.Match[str]) -> str:
        pname = match.group(1)
        val = samples.get(pname) or samples.get(pname.lower())
        return val if val is not None else match.group(0)

    return _PATH_PARAM_RE.sub(_sub, path)


def extract_routes(app: Any, ctx: ProviderContext) -> list[dict[str, Any]]:
    """Extract all vendor HTTP/WebSocket routes with params, docstrings, and source locations."""
    samples = _sample_param_values(ctx)
    seen: set[tuple[tuple[str, ...], str]] = set()
    routes_out: list[dict[str, Any]] = []
    for path, r in _iter_app_routes(app.routes):
        if path.startswith("/_emulator") or path in (
            "/openapi.json",
            "/docs",
            "/docs/oauth2-redirect",
            "/redoc",
        ):
            continue
        if isinstance(r, WebSocketRoute):
            methods = ["WS"]
        else:
            raw_methods = sorted(m for m in (getattr(r, "methods", None) or set()) if m != "HEAD")
            methods = raw_methods or ["GET"]
        dedup_key = (tuple(methods), path)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        endpoint = getattr(r, "endpoint", None)
        doc = inspect.getdoc(endpoint) or ""
        summary = getattr(r, "summary", None) or (doc.splitlines()[0].strip() if doc else "")
        src_file, src_line = _source_location(endpoint)
        tags = list(getattr(r, "tags", None) or [])

        path_params: list[dict[str, Any]] = []
        query_params: list[dict[str, Any]] = []
        has_body = False
        if isinstance(r, APIRoute) and getattr(r, "dependant", None) is not None:
            dep = r.dependant
            for p in dep.path_params:
                path_params.append(
                    {"name": p.alias or p.name, "required": True, "sample": samples.get(p.name, "")}
                )
            for q in dep.query_params:
                field_info = getattr(q, "field_info", None)
                is_req = (
                    bool(field_info.is_required())
                    if field_info is not None and hasattr(field_info, "is_required")
                    else bool(getattr(q, "required", False))
                )
                raw_default = None if is_req else getattr(q, "default", None)
                if type(raw_default).__name__ == "PydanticUndefinedType":
                    raw_default = None
                query_params.append(
                    {"name": q.alias or q.name, "required": is_req, "default": to_jsonable(raw_default)}
                )
            has_body = bool(dep.body_params)
        else:
            for pname in _PATH_PARAM_RE.findall(path):
                path_params.append({"name": pname, "required": True, "sample": samples.get(pname, "")})

        routes_out.append(
            {
                "methods": methods,
                "path": path,
                "sample_path": _fill_sample_path(path, samples),
                "group": _route_group(path, tags),
                "name": getattr(endpoint, "__name__", ""),
                "summary": summary,
                "doc": doc,
                "source_file": src_file,
                "source_line": src_line,
                "path_params": path_params,
                "query_params": query_params,
                "has_body": has_body or any(m in ("POST", "PUT", "PATCH") for m in methods),
                "is_catchall": ":path}" in path,
            }
        )
    return routes_out


@functools.lru_cache(maxsize=128)
def _read_provider_docs(provider_name: str) -> dict[str, Any]:
    """Read ``docs/providers/<name>.md`` (and companion docs) if present in the repo checkout."""
    repo = _repo_root()
    if repo is None:
        return {"available": False, "files": [], "markdown": "", "known_gaps": "", "documented_endpoints": []}
    docs_dir = repo / "docs" / "providers"
    main_doc = docs_dir / f"{provider_name}.md"
    files_list: list[str] = []
    parts: list[str] = []
    if main_doc.is_file():
        files_list.append(main_doc.relative_to(repo).as_posix())
        parts.append(main_doc.read_text(encoding="utf-8"))
    for extra in sorted(docs_dir.glob(f"{provider_name}-*.md")):
        if extra.is_file():
            files_list.append(extra.relative_to(repo).as_posix())
            parts.append(extra.read_text(encoding="utf-8"))
    combined = "\n\n---\n\n".join(parts)

    # Extract Known gaps section if present
    known_gaps = ""
    gap_match = re.search(
        r"^##\s+(?:Known\s+gaps?|Gaps?|Limitations)\s*\n(.*?)(?=\n##\s+|\Z)", combined, re.I | re.M | re.S
    )
    if gap_match:
        known_gaps = gap_match.group(1).strip()

    # Extract markdown endpoint tables (useful for catch-all routers like stripe, slack, s3, meta, trello)
    doc_endpoints: list[dict[str, str]] = []
    for line in combined.splitlines():
        if not line.startswith("|") or "---" in line:
            continue
        cells = [c.strip().strip("`") for c in line.strip("|").split("|")]
        if len(cells) >= 2:
            first, second = cells[0], cells[1]
            if re.match(
                r"^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|WS|PROPFIND|MKCOL|COPY|MOVE)(?:[\s,/]+(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|WS|PROPFIND|MKCOL|COPY|MOVE))*$",
                first,
            ) and (second.startswith("/") or "." in second):
                doc_endpoints.append(
                    {
                        "methods": first,
                        "path": second,
                        "notes": cells[2] if len(cells) >= 3 else "",
                    }
                )

    return {
        "available": bool(files_list),
        "files": files_list,
        "markdown": combined,
        "known_gaps": known_gaps,
        "documented_endpoints": doc_endpoints[:250],
    }


def _provider_modules(provider_name: str, provider_obj: Any) -> list[dict[str, Any]]:
    """List Python source files implementing this provider."""
    try:
        mod = inspect.getmodule(type(provider_obj))
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            return []
        pkg_dir = Path(mod_file).resolve().parent
        pkg_parent = _pkg_root().parent  # src/
        if not pkg_dir.is_relative_to(_pkg_root() / "providers"):
            return []
        modules: list[dict[str, Any]] = []
        for py in sorted(pkg_dir.rglob("*.py")):
            if "__pycache__" in py.parts:
                continue
            text = py.read_text(encoding="utf-8", errors="replace")
            line_count = text.count("\n") + (1 if text else 0)
            first_doc = ""
            m = re.match(r'\s*(?:"""(.*?)"""|\'\'\'(.*?)\'\'\')', text, re.S)
            if m:
                raw_doc = (m.group(1) or m.group(2) or "").strip()
                first_doc = raw_doc.splitlines()[0].strip() if raw_doc else ""
            modules.append(
                {
                    "file": py.relative_to(pkg_parent).as_posix(),
                    "name": py.relative_to(pkg_dir).as_posix(),
                    "lines": line_count,
                    "doc": first_doc,
                }
            )
        return modules
    except Exception:
        return []


def _provider_actions(ctx: ProviderContext) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, fn in sorted(ctx.provider.actions.items()):
        doc = inspect.getdoc(fn) or ""
        src_file, src_line = _source_location(fn)
        out.append(
            {
                "name": name,
                "summary": doc.split("\n\n")[0].replace("\n", " ").strip() if doc else "",
                "doc": doc,
                "source_file": src_file,
                "source_line": src_line,
            }
        )
    return out


@functools.lru_cache(maxsize=1)
def _cached_mcp_specs() -> dict[str, Any]:
    from emulators.mcp.registry import discover_mcp_specs

    return discover_mcp_specs()


def _provider_mcp(name: str) -> dict[str, Any]:
    spec = _cached_mcp_specs().get(name)
    if spec is None:
        return {"available": False, "tools": [], "resources": [], "prompts": []}
    return {
        "available": True,
        **spec.metadata(),
        "instructions": spec.instructions,
        "tools": [t.to_wire() for t in spec.tools],
        "resources": [r.to_wire() for r in spec.resources],
        "prompts": [p.to_wire() for p in spec.prompts],
    }


def _world_summary(hub: EmulatorHub) -> dict[str, Any]:
    w = hub.world
    sections: dict[str, int] = {}
    for sec in WORLD_SECTIONS:
        val = getattr(w, sec, None)
        if isinstance(val, list) and len(val) > 0:
            sections[sec] = len(val)
    return {
        "org": to_jsonable(w.org),
        "employees_count": len(w.employees),
        "active_employees_count": len(w.active_employees),
        "external_people_count": len(w.external_people),
        "sections": sections,
    }


@functools.lru_cache(maxsize=1)
def _discovered_provider_names() -> list[str]:
    import emulators.providers as root

    return sorted(info.name for info in pkgutil.iter_modules(root.__path__) if not info.name.startswith("_"))


@functools.lru_cache(maxsize=1)
def _discover_repo_ecosystem() -> dict[str, Any]:
    """Scan installed entry points and in-repo optional plugin packages without importing them."""
    from emulators.core.data_plugins import list_data_plugins
    from emulators.topologies import installed as installed_topologies

    try:
        installed_data = list_data_plugins()
    except Exception:
        installed_data = ["halcyon"]
    try:
        installed_topo = sorted(installed_topologies().keys())
    except Exception:
        installed_topo = []

    repo = _repo_root()
    repo_packages: dict[str, list[dict[str, Any]]] = {
        "data_plugins": [],
        "topology_plugins": [],
        "integration_plugins": [],
        "legacy_plugins": [],
    }
    dir_map = (
        ("data-plugins", "data_plugins"),
        ("topology-plugins", "topology_plugins"),
        ("integration-plugins", "integration_plugins"),
        ("legacy-plugins", "legacy_plugins"),
    )
    if repo is not None:
        for folder, key in dir_map:
            base = repo / folder
            if not base.is_dir():
                continue
            for pkg_dir in sorted(p for p in base.iterdir() if p.is_dir()):
                pyproject = pkg_dir / "pyproject.toml"
                if not pyproject.is_file():
                    continue
                try:
                    parsed = tomllib.loads(pyproject.read_text(encoding="utf-8"))
                except Exception:
                    continue
                proj = parsed.get("project", {})
                eps = proj.get("entry-points", {})
                entry_names = sorted(
                    ep_name for grp in eps.values() if isinstance(grp, dict) for ep_name in grp
                )
                scripts = sorted((proj.get("scripts") or {}).keys())
                is_installed = False
                if key == "data_plugins":
                    is_installed = bool(entry_names) and all(n in installed_data for n in entry_names)
                elif key == "topology_plugins":
                    is_installed = bool(entry_names) and all(n in installed_topo for n in entry_names)
                repo_packages[key].append(
                    {
                        "id": pkg_dir.name,
                        "package": proj.get("name", pkg_dir.name),
                        "description": proj.get("description", ""),
                        "path": f"{folder}/{pkg_dir.name}",
                        "entries": entry_names,
                        "scripts": scripts,
                        "installed": is_installed,
                    }
                )

    mcp_sidecars: list[dict[str, Any]] = []
    if repo is not None:
        servers_json = repo / "docker" / "mcp" / "servers.json"
        if servers_json.is_file():
            try:
                raw = json.loads(servers_json.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for sname, cfg in sorted(raw.items()):
                        if isinstance(cfg, dict):
                            mcp_sidecars.append(
                                {
                                    "provider": sname,
                                    "package": cfg.get("package", ""),
                                    "version": cfg.get("version", ""),
                                }
                            )
            except Exception:
                pass

    return {
        "installed_data_plugins": installed_data,
        "installed_topologies": installed_topo,
        "repo_packages": repo_packages,
        "mcp_sidecars": mcp_sidecars,
    }


def build_hub_overview(hub: EmulatorHub, base_url: str) -> dict[str, Any]:
    """Fast hub-wide snapshot for the Workbench command center and sidebar."""
    mcp_specs = _cached_mcp_specs()
    docs_dir = (_repo_root() / "docs" / "providers") if _repo_root() else None
    discovered_names = _discovered_provider_names()
    ecosystem = _discover_repo_ecosystem()

    providers_list: list[dict[str, Any]] = []
    total_records_all = 0
    total_requests_all = 0
    total_faults_all = 0

    for name in sorted(hub.providers):
        provider = hub.providers[name]
        ctx = hub.contexts[name]
        public_colls: list[tuple[str, int]] = []
        internal_count = 0
        with ctx.store.lock:
            for cname in ctx.store.names():
                n = len(ctx.store.collection(cname))
                if cname.startswith("_"):
                    internal_count += 1
                else:
                    public_colls.append((cname, n))
        public_colls.sort(key=lambda item: (-item[1], item[0]))
        prov_records = sum(n for _, n in public_colls)
        req_count = len(ctx.journal.entries(limit=5000))
        fault_count = len(ctx.faults.list())
        webhook_count = len(ctx.webhooks.deliveries)
        snap_count = len(hub.snapshots.get(name, {}))
        spec = mcp_specs.get(name)

        total_records_all += prov_records
        total_requests_all += req_count
        total_faults_all += fault_count

        providers_list.append(
            {
                "name": name,
                "title": provider.title,
                "description": provider.description,
                "hosts": list(provider.hosts),
                "default_port": provider.default_port,
                "category": provider_category(name),
                "profiles": provider_profiles(name),
                "collection_count": len(public_colls),
                "internal_collection_count": internal_count,
                "total_records": prov_records,
                "top_collections": [{"name": c, "count": n} for c, n in public_colls[:4] if n > 0],
                "action_count": len(provider.actions),
                "request_count": req_count,
                "fault_count": fault_count,
                "webhook_count": webhook_count,
                "snapshot_count": snap_count,
                "blobs_count": len(ctx.store.blobs),
                "has_usage_policy": ctx.usage is not None,
                "has_docs": bool(docs_dir and (docs_dir / f"{name}.md").is_file()),
                "mcp": {
                    "available": spec is not None,
                    "server_name": spec.server_name if spec else None,
                    "official_status": spec.official_status if spec else None,
                    "matches_official": spec.matches_official if spec else False,
                    "tool_count": len(spec.tools) if spec else 0,
                },
            }
        )

    try:
        from emulators.topologies import installed as installed_topologies

        topologies = sorted(installed_topologies().keys())
    except Exception:
        topologies = []

    return {
        "seed": hub.seed,
        "seed_mode": hub.seed_mode,
        "data_plugin": hub.data_plugin,
        "anchor": hub.world.anchor.isoformat(),
        "clock": {"now": hub.clock.now().isoformat(), "frozen": hub.clock.frozen},
        "webhook_mode": hub.webhook_mode,
        "base_url": base_url.rstrip("/"),
        "totals": {
            "providers": len(providers_list),
            "discovered_providers": len(discovered_names),
            "unloaded_providers": sorted(set(discovered_names) - set(hub.providers)),
            "records": total_records_all,
            "requests": total_requests_all,
            "faults": total_faults_all,
            "mcp_servers": sum(1 for p in providers_list if p["mcp"]["available"]),
            "mcp_tools": sum(p["mcp"]["tool_count"] for p in providers_list),
            "mcp_official": sum(1 for p in providers_list if p["mcp"]["matches_official"]),
        },
        "categories": [cat for cat, _ in CATEGORY_MAP] + ["Other"],
        "profiles": {k: list(v) for k, v in sorted(PROFILES.items())},
        "data_packs": {k: v["description"] for k, v in sorted(BUILTIN_DATA_PACKS.items())},
        "topologies": topologies,
        "ecosystem": ecosystem,
        "world": _world_summary(hub),
        "providers": providers_list,
    }


def build_provider_blueprint(hub: EmulatorHub, name: str, base_url: str) -> dict[str, Any]:
    """Generate the complete procedural UI blueprint for one provider."""
    if name not in hub.contexts:
        raise KeyError(name)
    ctx = hub.contexts[name]
    app = hub.apps[name]
    raw_info = ctx.provider.info(ctx)
    data_model = analyze_store(ctx)
    routes = extract_routes(app, ctx)
    docs = _read_provider_docs(name)
    modules = _provider_modules(name, ctx.provider)
    actions = _provider_actions(ctx)
    mcp = _provider_mcp(name)

    usage_info: dict[str, Any] | None = None
    if ctx.usage is not None:
        usage_info = {
            "default": ctx.usage.policy.default,
            "plans": {
                pname: {
                    "budgets": len(plan.budgets),
                    "deny_rules": len(plan.deny),
                }
                for pname, plan in ctx.usage.policy.plans.items()
            },
        }

    return {
        "provider": {
            "name": name,
            "title": ctx.provider.title,
            "description": ctx.provider.description,
            "hosts": list(ctx.provider.hosts),
            "default_port": ctx.provider.default_port,
            "category": provider_category(name),
            "profiles": provider_profiles(name),
            "prefix_url": f"{base_url.rstrip('/')}/{name}",
            "mcp_host": f"mcp.{name}.emulators.local",
            "credentials": to_jsonable(raw_info.get("credentials", ctx.provider.credentials)),
            "settings_keys": sorted(ctx.settings.keys()),
            "usage": usage_info,
        },
        "data_model": data_model,
        "implementation": {
            "route_count": len(routes),
            "routes": routes,
            "actions": actions,
            "modules": modules,
            "docs": docs,
        },
        "mcp": mcp,
        "runtime": {
            "request_count": len(ctx.journal.entries(limit=5000)),
            "fault_count": len(ctx.faults.list()),
            "webhook_count": len(ctx.webhooks.deliveries),
            "snapshots": sorted(hub.snapshots.get(name, {}).keys()),
            "grants_count": len(ctx.store.collection("_grants")),
        },
    }


def _match_record_text(rec: Any, needle: str) -> bool:
    if isinstance(rec, str):
        return needle in rec.lower()
    if isinstance(rec, (int, float, bool)):
        return needle in str(rec).lower()
    if isinstance(rec, dict):
        return any(_match_record_text(v, needle) for v in rec.values())
    if isinstance(rec, list):
        return any(_match_record_text(item, needle) for item in rec)
    return False


def _sort_key_for_value(val: Any) -> tuple[int, Any]:
    if val is None:
        return (2, "")
    if isinstance(val, bool):
        return (0, int(val))
    if isinstance(val, (int, float)):
        return (0, float(val))
    if isinstance(val, str):
        return (1, val.lower())
    return (1, _scalar_preview(val).lower())


def query_collection(
    ctx: ProviderContext,
    coll_name: str,
    *,
    q: str = "",
    filters: dict[str, str] | None = None,
    sort: str | None = None,
    direction: str = "asc",
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """Query, filter, sort, paginate, and enrich records with outbound links & blob markers."""
    key_index = _build_collection_key_index(ctx)
    spec, _ = analyze_collection(ctx, coll_name, key_index)

    with ctx.store.lock:
        coll = ctx.store.collection(coll_name)
        all_items = coll.items()
        # Cache target titles for outbound FK chips
        target_titles: dict[tuple[str, str], str] = {}
        fk_targets: dict[str, str] = spec["fk_targets"]

    needle = q.strip().lower()
    active_filters = {k: str(v) for k, v in (filters or {}).items() if v is not None and str(v) != ""}

    matched: list[tuple[str, Any]] = []
    for k, rec in all_items:
        if active_filters:
            if not isinstance(rec, dict):
                continue
            ok = True
            for fk, fv in active_filters.items():
                rv = rec.get(fk)
                rv_str = str(rv).lower() if isinstance(rv, bool) else ("" if rv is None else str(rv))
                if rv_str != fv:
                    ok = False
                    break
            if not ok:
                continue
        if needle and needle not in k.lower() and not _match_record_text(rec, needle):
            continue
        matched.append((k, rec))

    if sort:
        reverse = direction.lower() == "desc"
        matched.sort(
            key=lambda pair: _sort_key_for_value(pair[1].get(sort) if isinstance(pair[1], dict) else pair[0]),
            reverse=reverse,
        )

    total_filtered = len(matched)
    page_limit = max(1, min(limit, 500))
    page_offset = max(0, offset)
    page = matched[page_offset : page_offset + page_limit]

    # Precompute title fields for any referenced collections
    target_title_field: dict[str, str | None] = {}
    for target_coll in set(fk_targets.values()):
        with ctx.store.lock:
            t_items = ctx.store.collection(target_coll).items()[:15]
        t_rec = next((r for _, r in t_items if isinstance(r, dict)), None)
        tf = next((cand for cand in _TITLE_KEYS if t_rec and cand in t_rec), None)
        target_title_field[target_coll] = tf

    enriched: list[dict[str, Any]] = []
    for k, rec in page:
        title, subtitle = _record_title_and_subtitle(k, rec, spec["title_field"], spec["subtitle_field"])
        links_out: list[dict[str, str]] = []
        if isinstance(rec, dict):
            for fkey, tcoll in fk_targets.items():
                if fkey not in rec:
                    continue
                tkeys = key_index.get(tcoll, set())
                for hint, tok in _extract_ref_candidates(rec[fkey]):
                    if hint is not None and hint != tcoll:
                        continue
                    if tok in tkeys:
                        cache_k = (tcoll, tok)
                        if cache_k not in target_titles:
                            trec = ctx.store.collection(tcoll).get(tok)
                            ttitle, _ = _record_title_and_subtitle(
                                tok, trec, target_title_field.get(tcoll), None
                            )
                            target_titles[cache_k] = ttitle
                        links_out.append(
                            {
                                "field": fkey,
                                "target_collection": tcoll,
                                "target_key": tok,
                                "target_title": target_titles[cache_k],
                            }
                        )
        blobs = _find_blobs_in_value(rec, ctx.store.blobs) if spec["blob_fields"] else []
        enriched.append(
            {
                "key": k,
                "title": title,
                "subtitle": subtitle,
                "record": to_jsonable(rec),
                "links_out": links_out,
                "blobs": blobs,
            }
        )

    return {
        "collection": coll_name,
        "total": len(all_items),
        "filtered": total_filtered,
        "offset": page_offset,
        "limit": page_limit,
        "spec": spec,
        "items": enriched,
    }


def get_record_detail(ctx: ProviderContext, coll_name: str, key: str) -> dict[str, Any] | None:
    """Fetch one record with full outbound links, inbound backlinks, blob previews, and World match."""
    with ctx.store.lock:
        rec = ctx.store.collection(coll_name).get(key)
    if rec is None:
        return None
    model = analyze_store(ctx)
    spec = next((c for c in model["collections"] if c["name"] == coll_name), None)
    spec_map = {c["name"]: c for c in model["collections"]}
    title, subtitle = _record_title_and_subtitle(
        key, rec, spec["title_field"] if spec else None, spec["subtitle_field"] if spec else None
    )

    # Outbound links
    links_out: list[dict[str, str]] = []
    if spec and isinstance(rec, dict):
        for fkey, tcoll in spec["fk_targets"].items():
            if fkey not in rec:
                continue
            tspec = spec_map.get(tcoll)
            for hint, tok in _extract_ref_candidates(rec[fkey]):
                if hint is not None and hint != tcoll:
                    continue
                trec = ctx.store.collection(tcoll).get(tok)
                if trec is not None:
                    ttitle, _ = _record_title_and_subtitle(
                        tok, trec, tspec["title_field"] if tspec else None, None
                    )
                    links_out.append(
                        {
                            "field": fkey,
                            "target_collection": tcoll,
                            "target_key": tok,
                            "target_title": ttitle,
                        }
                    )

    # Inbound backlinks from proven relations pointing into this collection
    links_in: list[dict[str, Any]] = []
    for rel in model["relations"]:
        if rel["to_collection"] != coll_name:
            continue
        src_coll = rel["from_collection"]
        src_field = rel["field"]
        src_spec = spec_map.get(src_coll)
        hits: list[dict[str, str]] = []
        with ctx.store.lock:
            src_items = ctx.store.collection(src_coll).items()
        for sk, srec in src_items:
            if src_coll == coll_name and sk == key:
                continue
            if not isinstance(srec, dict) or src_field not in srec:
                continue
            for hint, tok in _extract_ref_candidates(srec[src_field]):
                if hint is not None and hint != coll_name:
                    continue
                if tok == key:
                    stitle, _ = _record_title_and_subtitle(
                        sk, srec, src_spec["title_field"] if src_spec else None, None
                    )
                    hits.append({"key": sk, "title": stitle})
                    break
            if len(hits) >= 40:
                break
        if hits:
            links_in.append(
                {
                    "source_collection": src_coll,
                    "field": src_field,
                    "count": len(hits),
                    "records": hits,
                }
            )

    # Blobs anywhere in the record (including nested structures)
    blobs = _find_blobs_in_value(rec, ctx.store.blobs)
    for b in blobs:
        try:
            raw = ctx.store.blobs.get(b["sha256"])
            mtype, pkind = sniff_blob(raw)
            b["media_type"] = mtype
            b["preview_kind"] = pkind
        except KeyError:
            b["media_type"] = "application/octet-stream"
            b["preview_kind"] = "download"

    # Match against World entities (by email or person/client/document id)
    world_links: list[dict[str, str]] = []
    if isinstance(rec, dict):
        w = ctx.world
        seen_w: set[tuple[str, str]] = set()
        for v in rec.values():
            if not isinstance(v, str) or len(v) > 120:
                continue
            if "@" in v:
                p = w.person_by_email(v)
                if p and ("people", p.id) not in seen_w:
                    seen_w.add(("people", p.id))
                    world_links.append(
                        {"section": "people", "id": p.id, "title": p.display_name, "subtitle": p.email}
                    )
            for sec, lookup_fn, label_attr in (
                ("people", w.person, "display_name"),
                ("clients", w.client, "name"),
                ("engagements", w.engagement, "name"),
                ("documents", w.document, "name"),
            ):
                if (sec, v) in seen_w:
                    continue
                try:
                    entity = lookup_fn(v)
                    seen_w.add((sec, v))
                    world_links.append(
                        {
                            "section": sec,
                            "id": v,
                            "title": str(getattr(entity, label_attr, v)),
                            "subtitle": sec,
                        }
                    )
                except KeyError:
                    pass

    return {
        "collection": coll_name,
        "key": key,
        "title": title,
        "subtitle": subtitle,
        "record": to_jsonable(rec),
        "spec": spec,
        "links_out": links_out,
        "links_in": links_in,
        "blobs": blobs,
        "world_links": world_links,
    }


def upsert_record(
    ctx: ProviderContext,
    coll_name: str,
    record: dict[str, Any],
    *,
    key: str | None = None,
) -> dict[str, Any]:
    """Insert or replace a record by explicit store key or inferred primary key."""
    store_key = key
    if not store_key:
        for cand in ("id", "Id", "ID", "gid", "sid", "key", "uid", "name"):
            if cand in record and record[cand] not in (None, ""):
                store_key = str(record[cand])
                break
    if not store_key:
        store_key = ctx.ids.hex(8)
        record = {"id": store_key, **record}
    with ctx.store.lock:
        ctx.store.collection(coll_name).put_as(store_key, record)
    return {"collection": coll_name, "key": store_key, "record": to_jsonable(record)}


def delete_record(ctx: ProviderContext, coll_name: str, key: str) -> bool:
    with ctx.store.lock:
        return ctx.store.collection(coll_name).delete(key) is not None


def browse_world(
    hub: EmulatorHub,
    *,
    section: str | None = None,
    q: str = "",
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """Browse the shared synthetic World organization and its entities."""
    w = hub.world
    if not section:
        return {
            **_world_summary(hub),
            "offices": to_jsonable(w.offices),
            "departments": to_jsonable(w.departments),
        }
    if section not in WORLD_SECTIONS:
        raise KeyError(section)
    raw_items = getattr(w, section, [])
    serialized = [to_jsonable(item) for item in raw_items]
    needle = q.strip().lower()
    if needle:
        serialized = [item for item in serialized if _match_record_text(item, needle)]
    total = len(serialized)
    page_limit = max(1, min(limit, 300))
    page_offset = max(0, offset)
    return {
        "section": section,
        "label": _humanize_label(section),
        "total": len(raw_items),
        "filtered": total,
        "offset": page_offset,
        "limit": page_limit,
        "items": serialized[page_offset : page_offset + page_limit],
    }


def list_world_people(hub: EmulatorHub) -> list[dict[str, Any]]:
    """Lightweight people directory for user-impersonation and token-minting pickers."""
    return [
        {
            "id": p.id,
            "display_name": p.display_name,
            "email": p.email,
            "username": p.username,
            "job_title": p.job_title,
            "department_id": p.department_id,
            "is_admin": p.is_admin,
            "is_external": p.is_external,
            "active": p.active,
        }
        for p in hub.world.people
    ]


def _find_match_snippet(rec: Any, needle: str, prefix: str = "") -> tuple[str, str] | None:
    if isinstance(rec, str):
        idx = rec.lower().find(needle)
        if idx >= 0:
            start = max(0, idx - 30)
            end = min(len(rec), idx + len(needle) + 50)
            return prefix or "value", rec[start:end]
        return None
    if isinstance(rec, (int, float, bool)):
        s = str(rec)
        if needle in s.lower():
            return prefix or "value", s
        return None
    if isinstance(rec, dict):
        for k, v in rec.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            hit = _find_match_snippet(v, needle, sub)
            if hit:
                return hit
    elif isinstance(rec, list):
        for idx, item in enumerate(rec[:15]):
            hit = _find_match_snippet(item, needle, f"{prefix}[{idx}]")
            if hit:
                return hit
    return None


def search_hub(
    hub: EmulatorHub,
    query: str,
    *,
    providers: list[str] | None = None,
    include_internal: bool = False,
    limit_per_provider: int = 8,
) -> dict[str, Any]:
    """Trace an entity or search query across the shared World and every loaded provider."""
    needle = query.strip().lower()
    if not needle:
        return {"query": query, "world_hits": [], "provider_hits": [], "total_hits": 0}

    # 1. Search World
    world_hits: list[dict[str, Any]] = []
    for sec in WORLD_SECTIONS:
        items = getattr(hub.world, sec, [])
        for item in items:
            j = to_jsonable(item, max_depth=3)
            hit = _find_match_snippet(j, needle)
            if hit:
                eid = str(j.get("id") or j.get("client_id") or j.get("name") or "")
                title, subtitle = _record_title_and_subtitle(eid, j, None, None)
                world_hits.append(
                    {
                        "section": sec,
                        "id": eid,
                        "title": title,
                        "subtitle": subtitle,
                        "matched_field": hit[0],
                        "snippet": hit[1],
                    }
                )
                if len(world_hits) >= 25:
                    break
        if len(world_hits) >= 25:
            break

    # 2. Search across providers
    wanted = set(providers) if providers else None
    provider_hits: list[dict[str, Any]] = []
    total_provider_hits = 0

    for pname in sorted(hub.contexts):
        if wanted is not None and pname not in wanted:
            continue
        ctx = hub.contexts[pname]
        hits: list[dict[str, Any]] = []
        with ctx.store.lock:
            cnames = ctx.store.names()
        for cname in cnames:
            if not include_internal and cname.startswith("_"):
                continue
            with ctx.store.lock:
                items = ctx.store.collection(cname).items()
            for k, rec in items:
                hit = ("_key", k) if needle in k.lower() else _find_match_snippet(rec, needle)
                if hit:
                    title, subtitle = _record_title_and_subtitle(k, rec, None, None)
                    hits.append(
                        {
                            "collection": cname,
                            "key": k,
                            "title": title,
                            "subtitle": subtitle,
                            "matched_field": hit[0],
                            "snippet": hit[1],
                        }
                    )
                    if len(hits) >= limit_per_provider:
                        break
            if len(hits) >= limit_per_provider:
                break
        if hits:
            total_provider_hits += len(hits)
            provider_hits.append(
                {
                    "provider": pname,
                    "title": ctx.provider.title,
                    "category": provider_category(pname),
                    "count": len(hits),
                    "hits": hits,
                }
            )

    return {
        "query": query,
        "world_hits": world_hits,
        "provider_hits": provider_hits,
        "total_hits": len(world_hits) + total_provider_hits,
    }


def aggregate_traffic(
    hub: EmulatorHub,
    *,
    provider: str | None = None,
    method: str | None = None,
    status_class: str | None = None,
    fault_only: bool = False,
    q: str = "",
    limit: int = 200,
) -> dict[str, Any]:
    """Aggregate request journals across all providers (or one provider), newest first."""
    entries: list[dict[str, Any]] = []
    for pname, ctx in hub.contexts.items():
        if provider and pname != provider:
            continue
        for e in ctx.journal.entries(method=method, limit=500):
            if fault_only and not e.get("fault"):
                continue
            if status_class and str(e.get("status", ""))[:1] != status_class:
                continue
            if q:
                ql = q.lower()
                if (
                    ql not in str(e.get("path", "")).lower()
                    and ql not in str(e.get("host", "")).lower()
                    and ql not in str(e.get("query", "")).lower()
                    and ql not in pname.lower()
                ):
                    continue
            entries.append(e)
    entries.sort(key=lambda e: (e.get("time", ""), e.get("seq", 0)), reverse=True)
    page_limit = max(1, min(limit, 500))
    return {
        "count": len(entries),
        "requests": entries[:page_limit],
        "stats": {
            "ok": sum(1 for e in entries if 200 <= (e.get("status") or 0) < 300),
            "redirect": sum(1 for e in entries if 300 <= (e.get("status") or 0) < 400),
            "client_err": sum(1 for e in entries if 400 <= (e.get("status") or 0) < 500),
            "server_err": sum(1 for e in entries if (e.get("status") or 0) >= 500),
            "faults": sum(1 for e in entries if e.get("fault")),
        },
    }


def read_source_snippet(rel_file: str, line: int = 1, context: int = 35) -> dict[str, Any]:
    """Read a safe, read-only snippet from a Python source file inside ``src/emulators/``."""
    pkg_parent = _pkg_root().parent.resolve()  # src/
    pkg_root = _pkg_root().resolve()  # src/emulators/
    target = (pkg_parent / rel_file).resolve()
    if not target.is_relative_to(pkg_root) or target.suffix != ".py" or not target.is_file():
        raise PermissionError(f"Source file not accessible: {rel_file}")
    all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, line - 6)
    end = min(len(all_lines), start + max(10, min(context, 120)) - 1)
    return {
        "file": target.relative_to(pkg_parent).as_posix(),
        "focus_line": line,
        "start_line": start,
        "end_line": end,
        "total_lines": len(all_lines),
        "lines": [{"num": i, "text": all_lines[i - 1]} for i in range(start, end + 1)],
    }


async def run_playground_request(
    hub: EmulatorHub,
    provider_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Execute a live HTTP request against a provider via host-routing or prefix-routing."""
    if provider_name not in hub.contexts:
        raise KeyError(provider_name)
    ctx = hub.contexts[provider_name]
    method = str(payload.get("method", "GET")).upper()
    raw_path = str(payload.get("path", "/"))
    if not raw_path.startswith("/"):
        raw_path = "/" + raw_path
    mode = str(payload.get("mode", "host"))  # "host" | "prefix"
    headers = {str(k): str(v) for k, v in (payload.get("headers") or {}).items() if str(k).strip()}
    query = {str(k): str(v) for k, v in (payload.get("query") or {}).items() if str(k).strip()}
    body = payload.get("body")
    auth_mode = str(payload.get("auth_mode", "none"))  # "none" | "mint_user" | "mint_app" | "bearer"
    auth_user = payload.get("auth_user")
    auth_token = payload.get("auth_token")

    # Choose concrete vendor host
    host = str(payload.get("host") or "").strip()
    if not host:
        for h in ctx.provider.hosts:
            if "*" not in h:
                host = h
                break
        if not host and ctx.provider.hosts:
            host = ctx.provider.hosts[0].replace("*", ctx.world.org.slug)
    host = host or "localhost"

    minted_token: str | None = None
    mint_error: str | None = None
    transport = hub.async_transport() if mode == "host" else httpx.ASGITransport(app=hub.gateway)
    base_url = f"https://{host}" if mode == "host" else f"http://localhost:44080/{provider_name}"

    started = time.perf_counter()
    async with httpx.AsyncClient(transport=transport, base_url=base_url, timeout=30.0) as client:
        if auth_mode in ("mint_user", "mint_app") and not any(k.lower() == "authorization" for k in headers):
            tok_payload: dict[str, Any] = {"app_only": auth_mode == "mint_app"}
            if auth_mode == "mint_user" and auth_user:
                tok_payload["user"] = auth_user
            tok_resp = await client.post("/_emulator/tokens", json=tok_payload)
            if tok_resp.status_code < 400:
                tok_data = tok_resp.json()
                minted_token = tok_data.get("access_token") or tok_data.get("token")
                if minted_token:
                    headers["Authorization"] = f"Bearer {minted_token}"
            else:
                mint_error = f"Token mint failed (HTTP {tok_resp.status_code}): {tok_resp.text[:200]}"
        elif auth_mode == "bearer" and auth_token and not any(k.lower() == "authorization" for k in headers):
            headers["Authorization"] = f"Bearer {auth_token}"

        req_kwargs: dict[str, Any] = {"params": query or None, "headers": headers}
        if body not in (None, "") and method not in ("GET", "HEAD"):
            if isinstance(body, (dict, list)):
                req_kwargs["json"] = body
            elif isinstance(body, str):
                ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
                if "json" in ctype or (not ctype and body.lstrip().startswith(("{", "["))):
                    try:
                        req_kwargs["json"] = json.loads(body)
                    except ValueError:
                        req_kwargs["content"] = body.encode("utf-8")
                else:
                    req_kwargs["content"] = body.encode("utf-8")

        resp = await client.request(method, raw_path, **req_kwargs)
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

    ctype = resp.headers.get("content-type", "")
    resp_body: Any
    body_kind = "text"
    if not resp.content:
        resp_body = None
        body_kind = "empty"
    elif "json" in ctype:
        try:
            resp_body = resp.json()
            body_kind = "json"
        except ValueError:
            resp_body = resp.text[:65536]
    else:
        try:
            text = resp.content[:65536].decode("utf-8")
            try:
                resp_body = json.loads(text)
                body_kind = "json"
            except ValueError:
                resp_body = text
                body_kind = "xml" if "xml" in ctype or text.lstrip().startswith("<") else "text"
        except UnicodeDecodeError:
            body_kind = "binary"
            resp_body = {
                "size": len(resp.content),
                "content_type": ctype,
                "base64_preview": base64.b64encode(resp.content[:2048]).decode(),
            }

    return {
        "request": {
            "method": method,
            "url": f"{base_url}{raw_path}",
            "mode": mode,
            "host": host,
            "minted_token_used": bool(minted_token),
            "mint_error": mint_error,
        },
        "status": resp.status_code,
        "duration_ms": elapsed_ms,
        "headers": dict(resp.headers),
        "content_type": ctype,
        "body_kind": body_kind,
        "body": resp_body,
    }
