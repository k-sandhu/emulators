"""ServiceNow encoded query parser (``sysparm_query``), sorting, and display-value serialization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from emulators.core.clock import parse_instant
from emulators.core.provider import ProviderContext

from .schema import CHOICE_LABELS, REFERENCE_FIELDS, TABLE_DISPLAY_FIELD

# Order matters: longer / multi-word operators must match before shorter prefixes.
_OPERATORS: tuple[str, ...] = (
    "DOES NOT CONTAIN",
    "ISNOTEMPTY",
    "STARTSWITH",
    "ENDSWITH",
    "NOT LIKE",
    "CONTAINS",
    "ISEMPTY",
    "NOT IN",
    "LIKE",
    "IN",
    "!=",
    "<=",
    ">=",
    "=",
    "<",
    ">",
)

_CLAUSE_RE = re.compile(
    r"^(?P<field>[a-z0-9_.]+)"
    r"(?P<op>DOES NOT CONTAIN|ISNOTEMPTY|STARTSWITH|ENDSWITH|NOT LIKE|CONTAINS|ISEMPTY|NOT IN|LIKE|IN|!=|<=|>=|=|<|>)"
    r"(?P<value>.*)$"
)

_DATE_GEN_RE = re.compile(
    r"^javascript:gs\.dateGenerate\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Clause:
    field: str
    op: str
    value: str


@dataclass(frozen=True, slots=True)
class OrderSpec:
    field: str
    descending: bool


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """Disjunction (``^NQ``) of conjunctions (``^``) of OR-groups (``^OR``), plus ORDERBY specs."""

    nq_groups: tuple[tuple[tuple[Clause, ...], ...], ...]
    order_by: tuple[OrderSpec, ...]


def _normalize_query_value(value: str) -> str:
    """Unwrap ``javascript:gs.dateGenerate('YYYY-MM-DD','HH:MM:SS')`` if present."""
    match = _DATE_GEN_RE.match(value.strip())
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return value


def parse_encoded_query(raw: str | None) -> ParsedQuery:
    """Parse a ServiceNow ``sysparm_query`` string into predicates and sort directives."""
    if not raw or not raw.strip():
        return ParsedQuery(nq_groups=(), order_by=())

    order_specs: list[OrderSpec] = []
    nq_parts = raw.split("^NQ")
    nq_groups: list[tuple[tuple[Clause, ...], ...]] = []

    for part in nq_parts:
        tokens = [t for t in part.split("^") if t]
        and_groups: list[list[Clause]] = []
        for token in tokens:
            if token == "EQ":
                continue
            if token.startswith("ORDERBYDESC"):
                field = token[len("ORDERBYDESC") :].strip()
                if field:
                    order_specs.append(OrderSpec(field=field, descending=True))
                continue
            if token.startswith("ORDERBY"):
                field = token[len("ORDERBY") :].strip()
                if field:
                    order_specs.append(OrderSpec(field=field, descending=False))
                continue

            is_or = False
            expr = token
            if expr.startswith("OR") and len(expr) > 2:
                candidate = expr[2:]
                if _CLAUSE_RE.match(candidate):
                    is_or = True
                    expr = candidate

            match = _CLAUSE_RE.match(expr)
            if not match:
                continue
            clause = Clause(
                field=match.group("field"),
                op=match.group("op"),
                value=_normalize_query_value(match.group("value")),
            )
            if is_or and and_groups:
                and_groups[-1].append(clause)
            else:
                and_groups.append([clause])

        if and_groups:
            nq_groups.append(tuple(tuple(g) for g in and_groups))

    return ParsedQuery(nq_groups=tuple(nq_groups), order_by=tuple(order_specs))


def _resolve_field_value(ctx: ProviderContext, table: str, record: dict[str, Any], field_path: str) -> Any:
    """Resolve direct field or dot-walked reference field (e.g. ``caller_id.user_name``)."""
    if "." not in field_path:
        return record.get(field_path, "")

    parts = field_path.split(".")
    cur_table = table
    cur_rec: dict[str, Any] | None = record
    for idx, part in enumerate(parts):
        if cur_rec is None:
            return ""
        val = cur_rec.get(part, "")
        if idx == len(parts) - 1:
            return val
        ref_table = REFERENCE_FIELDS.get(cur_table, {}).get(part)
        if not ref_table or not val:
            return ""
        cur_rec = ctx.store[ref_table].get(str(val))
        cur_table = ref_table
    return ""


def _parse_number(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_datetime(val: Any) -> datetime | None:
    text = str(val).strip()
    if len(text) < 10:
        return None
    if not (text[4:5] == "-" and text[7:8] == "-"):
        return None
    try:
        return parse_instant(text.replace(" ", "T"))
    except ValueError:
        return None


def _compare_values(left: Any, right: str) -> int:
    """Compare two values numerically, chronologically, or lexicographically."""
    l_dt = _parse_datetime(left)
    r_dt = _parse_datetime(right)
    if l_dt is not None and r_dt is not None:
        if l_dt < r_dt:
            return -1
        if l_dt > r_dt:
            return 1
        return 0

    l_num = _parse_number(left)
    r_num = _parse_number(right)
    if l_num is not None and r_num is not None:
        if l_num < r_num:
            return -1
        if l_num > r_num:
            return 1
        return 0

    l_str = str(left).strip().lower()
    r_str = str(right).strip().lower()
    if l_str < r_str:
        return -1
    if l_str > r_str:
        return 1
    return 0


def _match_like(haystack: str, needle: str) -> bool:
    """ServiceNow LIKE performs case-insensitive substring matching (plus optional ``%`` wildcards)."""
    h = haystack.lower()
    n = needle.lower()
    if "%" in n:
        pattern = ".*".join(re.escape(part) for part in n.split("%"))
        return re.search(pattern, h) is not None
    return n in h


def _eval_clause(ctx: ProviderContext, table: str, record: dict[str, Any], clause: Clause) -> bool:
    raw_val = _resolve_field_value(ctx, table, record, clause.field)
    val_str = "" if raw_val is None else str(raw_val)
    op = clause.op
    target = clause.value

    if op == "ISEMPTY":
        return val_str.strip() == ""
    if op == "ISNOTEMPTY":
        return val_str.strip() != ""
    if op == "=":
        return _compare_values(val_str, target) == 0
    if op == "!=":
        return _compare_values(val_str, target) != 0
    if op == "<":
        return _compare_values(val_str, target) < 0
    if op == "<=":
        return _compare_values(val_str, target) <= 0
    if op == ">":
        return _compare_values(val_str, target) > 0
    if op == ">=":
        return _compare_values(val_str, target) >= 0
    if op in ("LIKE", "CONTAINS"):
        return _match_like(val_str, target)
    if op in ("NOT LIKE", "DOES NOT CONTAIN"):
        return not _match_like(val_str, target)
    if op == "STARTSWITH":
        return val_str.lower().startswith(target.lower())
    if op == "ENDSWITH":
        return val_str.lower().endswith(target.lower())
    if op == "IN":
        items = [item.strip().lower() for item in target.split(",") if item.strip()]
        return val_str.strip().lower() in items
    if op == "NOT IN":
        items = [item.strip().lower() for item in target.split(",") if item.strip()]
        return val_str.strip().lower() not in items
    return False


def matches_query(ctx: ProviderContext, table: str, record: dict[str, Any], parsed: ParsedQuery) -> bool:
    """Return True if ``record`` satisfies all parsed query predicates."""
    if not parsed.nq_groups:
        return True
    for and_groups in parsed.nq_groups:
        if all(
            any(_eval_clause(ctx, table, record, clause) for clause in or_group) for or_group in and_groups
        ):
            return True
    return False


def _sort_key_value(val: Any) -> tuple[int, float | str]:
    num = _parse_number(val)
    if num is not None:
        return (0, num)
    return (1, str(val or "").lower())


def sort_records(
    ctx: ProviderContext,
    table: str,
    records: list[dict[str, Any]],
    order_by: tuple[OrderSpec, ...],
) -> list[dict[str, Any]]:
    """Apply multi-key ServiceNow ORDERBY / ORDERBYDESC stably."""
    if not order_by:
        return records
    result = list(records)
    # Apply from last sort key to first (Python's Timsort is stable).
    for spec in reversed(order_by):
        result.sort(
            key=lambda r, f=spec.field: _sort_key_value(_resolve_field_value(ctx, table, r, f)),
            reverse=spec.descending,
        )
    return result


def display_value_for(ctx: ProviderContext, table: str, field: str, raw_val: Any) -> str:
    """Compute the human-readable ServiceNow display value for a single field."""
    val_str = "" if raw_val is None else str(raw_val)
    if not val_str:
        return ""
    ref_table = REFERENCE_FIELDS.get(table, {}).get(field)
    if ref_table:
        target = ctx.store[ref_table].get(val_str)
        if target is not None:
            disp_field = TABLE_DISPLAY_FIELD.get(ref_table, "name")
            return str(target.get(disp_field) or val_str)
        return val_str
    table_choices = CHOICE_LABELS.get(table, {})
    if field in table_choices:
        return table_choices[field].get(val_str, val_str)
    return val_str


def serialize_record(
    ctx: ProviderContext,
    table: str,
    record: dict[str, Any],
    *,
    base_url: str,
    display_value: str = "false",
    exclude_reference_link: bool = False,
    fields: list[str] | None = None,
) -> dict[str, Any]:
    """Serialize a stored record to ServiceNow's wire shape."""
    dv_mode = (display_value or "false").strip().lower()
    refs = REFERENCE_FIELDS.get(table, {})
    wanted = set(fields) if fields else None
    out: dict[str, Any] = {}

    for key, raw_val in record.items():
        if key.startswith("_"):
            continue
        if wanted is not None and key not in wanted:
            continue
        val_str = "" if raw_val is None else str(raw_val)
        ref_table = refs.get(key)

        if dv_mode == "all":
            disp = display_value_for(ctx, table, key, val_str)
            entry: dict[str, Any] = {"display_value": disp, "value": val_str}
            if ref_table and val_str and not exclude_reference_link:
                entry["link"] = f"{base_url}/api/now/table/{ref_table}/{val_str}"
            out[key] = entry
        elif dv_mode == "true":
            out[key] = display_value_for(ctx, table, key, val_str)
        else:
            if ref_table and val_str and not exclude_reference_link:
                out[key] = {
                    "link": f"{base_url}/api/now/table/{ref_table}/{val_str}",
                    "value": val_str,
                }
            else:
                out[key] = val_str

    return out
