"""ServiceNow table metadata, choice display labels, timestamp formatting, and error helpers."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from emulators.core.clock import utc
from emulators.core.errors import EmulatorError

# Tables exposed by /api/now/table/{table} and /api/now/stats/{table}.
KNOWN_TABLES: tuple[str, ...] = (
    "sys_user",
    "sys_user_group",
    "sys_user_grmember",
    "cmn_department",
    "user_criteria",
    "kb_knowledge_base",
    "kb_knowledge",
    "incident",
    "change_request",
    "sys_journal_field",
)

# Display field used when formatting reference fields with sysparm_display_value=true|all.
TABLE_DISPLAY_FIELD: dict[str, str] = {
    "sys_user": "name",
    "sys_user_group": "name",
    "sys_user_grmember": "sys_id",
    "cmn_department": "name",
    "user_criteria": "name",
    "kb_knowledge_base": "title",
    "kb_knowledge": "number",
    "incident": "number",
    "change_request": "number",
    "sys_journal_field": "sys_id",
}

# Reference fields per table: field_name -> target_table.
REFERENCE_FIELDS: dict[str, dict[str, str]] = {
    "sys_user": {
        "department": "cmn_department",
        "manager": "sys_user",
    },
    "sys_user_group": {
        "manager": "sys_user",
    },
    "sys_user_grmember": {
        "user": "sys_user",
        "group": "sys_user_group",
    },
    "cmn_department": {
        "dept_head": "sys_user",
        "parent": "cmn_department",
    },
    "user_criteria": {},
    "kb_knowledge_base": {
        "owner": "sys_user",
    },
    "kb_knowledge": {
        "kb_knowledge_base": "kb_knowledge_base",
        "author": "sys_user",
    },
    "incident": {
        "caller_id": "sys_user",
        "opened_by": "sys_user",
        "assigned_to": "sys_user",
        "assignment_group": "sys_user_group",
    },
    "change_request": {
        "requested_by": "sys_user",
        "opened_by": "sys_user",
        "assigned_to": "sys_user",
        "assignment_group": "sys_user_group",
    },
    "sys_journal_field": {},
}

# Choice field labels used when sysparm_display_value=true|all.
CHOICE_LABELS: dict[str, dict[str, dict[str, str]]] = {
    "incident": {
        "state": {
            "1": "New",
            "2": "In Progress",
            "3": "On Hold",
            "6": "Resolved",
            "7": "Closed",
            "8": "Canceled",
        },
        "priority": {
            "1": "1 - Critical",
            "2": "2 - High",
            "3": "3 - Moderate",
            "4": "4 - Low",
            "5": "5 - Planning",
        },
        "impact": {
            "1": "1 - High",
            "2": "2 - Medium",
            "3": "3 - Low",
        },
        "urgency": {
            "1": "1 - High",
            "2": "2 - Medium",
            "3": "3 - Low",
        },
    },
    "change_request": {
        "state": {
            "-5": "New",
            "-4": "Assess",
            "-3": "Authorize",
            "-2": "Scheduled",
            "-1": "Implement",
            "0": "Review",
            "3": "Closed",
            "4": "Canceled",
        },
        "risk": {
            "2": "High",
            "3": "Moderate",
            "4": "Low",
        },
        "impact": {
            "1": "1 - High",
            "2": "2 - Medium",
            "3": "3 - Low",
        },
        "priority": {
            "1": "1 - Critical",
            "2": "2 - High",
            "3": "3 - Moderate",
            "4": "4 - Low",
        },
        "type": {
            "normal": "Normal",
            "standard": "Standard",
            "emergency": "Emergency",
        },
    },
    "kb_knowledge": {
        "workflow_state": {
            "draft": "Draft",
            "review": "Review",
            "published": "Published",
            "retired": "Retired",
        },
    },
}

# Auto-number prefixes for tables that mint human-readable numbers.
NUMBER_PREFIXES: dict[str, tuple[str, int]] = {
    "incident": ("INC", 7),
    "change_request": ("CHG", 7),
    "kb_knowledge": ("KB", 7),
}


def sn_datetime(dt: datetime) -> str:
    """Format a datetime in ServiceNow's UTC wire format: ``YYYY-MM-DD HH:MM:SS``."""
    return utc(dt).strftime("%Y-%m-%d %H:%M:%S")


def sn_error_body(message: str, detail: str = "") -> dict[str, Any]:
    """Build ServiceNow's standard REST error envelope."""
    return {
        "error": {
            "message": message,
            "detail": detail or message,
        },
        "status": "failure",
    }


def sn_error(
    status: int,
    message: str,
    detail: str = "",
    *,
    headers: dict[str, str] | None = None,
) -> EmulatorError:
    """Raise a ServiceNow-formatted HTTP error."""
    return EmulatorError(status, sn_error_body(message, detail), headers=headers)


def normalize_bool_str(value: Any, *, default: str = "true") -> str:
    """Normalize a boolean or string value into ServiceNow's ``"true"`` / ``"false"``."""
    if value is None:
        return default
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return "true"
    if text in ("false", "0", "no"):
        return "false"
    return default
