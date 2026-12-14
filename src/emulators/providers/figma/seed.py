"""Deterministic Figma seeding projected from the shared Halcyon world."""

from __future__ import annotations

import string
from datetime import datetime, timedelta
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext

_BASE62 = string.digits + string.ascii_uppercase + string.ascii_lowercase


def _numeric_id(namespace: str, key: str, base: int) -> str:
    offset = int(stable_hash(namespace, key, length=12), 16) % 900_000_000_000
    return str(base + offset)


def _file_key(slug: str) -> str:
    """Deterministic 22-character alphanumeric Figma file key."""
    hex_digest = stable_hash("figma-file-key", slug, length=44)
    val = int(hex_digest, 16)
    chars: list[str] = []
    for _ in range(22):
        val, rem = divmod(val, 62)
        chars.append(_BASE62[rem])
    return "".join(chars)


def _solid_fill(r: float, g: float, b: float, a: float = 1.0) -> dict[str, Any]:
    return {"blendMode": "NORMAL", "type": "SOLID", "color": {"r": r, "g": g, "b": b, "a": a}}


def _text_node(
    node_id: str,
    name: str,
    characters: str,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    font_size: float = 16.0,
    font_weight: int = 400,
    font_family: str = "Inter",
) -> dict[str, Any]:
    postscript = f"{font_family}-{'SemiBold' if font_weight >= 600 else 'Regular'}"
    return {
        "id": node_id,
        "name": name,
        "type": "TEXT",
        "visible": True,
        "scrollBehavior": "SCROLLS",
        "blendMode": "PASS_THROUGH",
        "absoluteBoundingBox": {"x": x, "y": y, "width": width, "height": height},
        "absoluteRenderBounds": {"x": x, "y": y, "width": width, "height": height},
        "constraints": {"vertical": "TOP", "horizontal": "LEFT"},
        "fills": [_solid_fill(0.09, 0.11, 0.16)],
        "strokes": [],
        "strokeWeight": 1.0,
        "strokeAlign": "OUTSIDE",
        "effects": [],
        "characters": characters,
        "style": {
            "fontFamily": font_family,
            "fontPostScriptName": postscript,
            "fontWeight": font_weight,
            "fontSize": font_size,
            "textAlignHorizontal": "LEFT",
            "textAlignVertical": "TOP",
            "letterSpacing": -0.4 if font_size >= 24.0 else 0.0,
            "lineHeightPx": round(font_size * 1.35, 1),
            "lineHeightPercent": 135.0,
            "lineHeightUnit": "PIXELS",
        },
    }


def _vector_node(node_id: str, name: str, *, x: float, y: float, size: float = 24.0) -> dict[str, Any]:
    return {
        "id": node_id,
        "name": name,
        "type": "VECTOR",
        "visible": True,
        "scrollBehavior": "SCROLLS",
        "blendMode": "PASS_THROUGH",
        "absoluteBoundingBox": {"x": x, "y": y, "width": size, "height": size},
        "absoluteRenderBounds": {"x": x, "y": y, "width": size, "height": size},
        "constraints": {"vertical": "TOP", "horizontal": "LEFT"},
        "fills": [_solid_fill(0.11, 0.24, 0.48)],
        "strokes": [],
        "strokeWeight": 1.5,
        "strokeAlign": "CENTER",
        "effects": [],
    }


def _component_node(
    node_id: str,
    name: str,
    label: str,
    *,
    x: float,
    y: float,
    width: float = 180.0,
    height: float = 44.0,
    child_text_id: str,
    child_icon_id: str,
) -> dict[str, Any]:
    return {
        "id": node_id,
        "name": name,
        "type": "COMPONENT",
        "visible": True,
        "scrollBehavior": "SCROLLS",
        "blendMode": "PASS_THROUGH",
        "absoluteBoundingBox": {"x": x, "y": y, "width": width, "height": height},
        "absoluteRenderBounds": {"x": x, "y": y, "width": width, "height": height},
        "constraints": {"vertical": "TOP", "horizontal": "LEFT"},
        "clipsContent": True,
        "background": [_solid_fill(0.11, 0.24, 0.48)],
        "fills": [_solid_fill(0.11, 0.24, 0.48)],
        "strokes": [],
        "strokeWeight": 1.0,
        "strokeAlign": "INSIDE",
        "cornerRadius": 8.0,
        "effects": [],
        "children": [
            _text_node(
                child_text_id,
                f"{name} / Label",
                label,
                x=x + 16.0,
                y=y + 12.0,
                width=width - 52.0,
                height=20.0,
                font_size=14.0,
                font_weight=600,
            ),
            _vector_node(child_icon_id, f"{name} / Icon", x=x + width - 32.0, y=y + 10.0, size=20.0),
        ],
    }


def _build_document(
    file_slug: str,
    pages_spec: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Construct an authentic Figma DOCUMENT -> CANVAS -> FRAME -> TEXT/COMPONENT/VECTOR tree."""
    canvases: list[dict[str, Any]] = []
    components: dict[str, dict[str, Any]] = {}

    for page_idx, page in enumerate(pages_spec, start=1):
        canvas_id = f"0:{page_idx}"
        frames: list[dict[str, Any]] = []
        base_prefix = page_idx
        node_seq = 1

        for frame_idx, frame in enumerate(page["frames"]):
            node_seq += 1
            frame_id = f"{base_prefix}:{node_seq}"
            fx = float(frame_idx * 1520)
            fw = float(frame.get("width", 1440.0))
            fh = float(frame.get("height", 900.0))

            node_seq += 1
            title_id = f"{base_prefix}:{node_seq}"
            node_seq += 1
            body_id = f"{base_prefix}:{node_seq}"
            node_seq += 1
            comp_id = f"{base_prefix}:{node_seq}"
            node_seq += 1
            comp_label_id = f"{base_prefix}:{node_seq}"
            node_seq += 1
            comp_icon_id = f"{base_prefix}:{node_seq}"
            node_seq += 1
            vec_id = f"{base_prefix}:{node_seq}"

            comp_name = frame["component"]
            components[comp_id] = {
                "key": stable_hash("figma-comp", file_slug, comp_id, length=40),
                "name": comp_name,
                "description": frame["component_desc"],
                "remote": False,
                "documentationLinks": [],
            }

            frames.append(
                {
                    "id": frame_id,
                    "name": frame["name"],
                    "type": "FRAME",
                    "visible": True,
                    "scrollBehavior": "SCROLLS",
                    "blendMode": "PASS_THROUGH",
                    "absoluteBoundingBox": {"x": fx, "y": 0.0, "width": fw, "height": fh},
                    "absoluteRenderBounds": {"x": fx, "y": 0.0, "width": fw, "height": fh},
                    "constraints": {"vertical": "TOP", "horizontal": "LEFT"},
                    "clipsContent": True,
                    "background": [_solid_fill(1.0, 1.0, 1.0)],
                    "fills": [_solid_fill(1.0, 1.0, 1.0)],
                    "strokes": [],
                    "strokeWeight": 1.0,
                    "strokeAlign": "INSIDE",
                    "effects": [],
                    "children": [
                        _text_node(
                            title_id,
                            "Heading",
                            frame["heading"],
                            x=fx + 64.0,
                            y=48.0,
                            width=min(fw - 128.0, 720.0),
                            height=48.0,
                            font_size=32.0,
                            font_weight=600,
                        ),
                        _text_node(
                            body_id,
                            "Body Copy",
                            frame["body"],
                            x=fx + 64.0,
                            y=112.0,
                            width=min(fw - 128.0, 680.0),
                            height=72.0,
                            font_size=16.0,
                            font_weight=400,
                        ),
                        _component_node(
                            comp_id,
                            comp_name,
                            frame["cta"],
                            x=fx + 64.0,
                            y=208.0,
                            child_text_id=comp_label_id,
                            child_icon_id=comp_icon_id,
                        ),
                        _vector_node(
                            vec_id,
                            frame["vector_name"],
                            x=fx + fw - 96.0,
                            y=48.0,
                            size=32.0,
                        ),
                    ],
                }
            )

        canvases.append(
            {
                "id": canvas_id,
                "name": page["name"],
                "type": "CANVAS",
                "prototypeDevice": {"type": "NONE", "rotation": "NONE"},
                "scrollBehavior": "SCROLLS",
                "backgroundColor": {"r": 0.96, "g": 0.96, "b": 0.97, "a": 1.0},
                "prototypeStartNodeID": frames[0]["id"] if frames else None,
                "flowStartingPoints": (
                    [{"nodeId": frames[0]["id"], "name": f"{page['name']} Flow"}] if frames else []
                ),
                "children": frames,
            }
        )

    document = {
        "id": "0:0",
        "name": "Document",
        "type": "DOCUMENT",
        "scrollBehavior": "SCROLLS",
        "children": canvases,
    }
    styles = {
        "S:1": {
            "key": stable_hash("figma-style", file_slug, "primary-navy", length=40),
            "name": "Brand / Primary Navy",
            "styleType": "FILL",
            "remote": False,
            "description": "Halcyon Advisory primary navy brand color.",
        },
        "S:2": {
            "key": stable_hash("figma-style", file_slug, "heading-lg", length=40),
            "name": "Typography / Heading LG",
            "styleType": "TEXT",
            "remote": False,
            "description": "Inter SemiBold 32px / 43.2px.",
        },
    }
    return document, components, styles


def seed_figma(ctx: ProviderContext) -> None:
    """Populate users, teams, projects, design files, comments, and versions from ``ctx.world``."""
    world = ctx.world
    anchor: datetime = world.anchor

    # 1. Users from active Halcyon employees.
    users_by_world: dict[str, dict[str, Any]] = {}
    for person in world.active_employees:
        uid = _numeric_id("figma-user", person.id, 1_000_000_000_000_000_000)
        rec = {
            "id": uid,
            "world_id": person.id,
            "handle": person.display_name,
            "email": person.email,
            "username": person.username,
            "department_id": person.department_id,
            "is_admin": person.is_admin,
            "is_partner": person.is_partner,
        }
        ctx.store["users"].put(rec)
        users_by_world[person.id] = rec

    admin_ids = sorted(p.id for p in world.active_employees if p.is_admin)
    by_dept: dict[str, list[str]] = {}
    for p in world.active_employees:
        if p.department_id:
            by_dept.setdefault(p.department_id, []).append(p.id)

    def _dedup(*groups: list[str]) -> list[str]:
        seen: dict[str, None] = {}
        for g in groups:
            for item in g:
                if item in users_by_world:
                    seen.setdefault(item, None)
        return list(seen)

    # 2. Three Teams derived from org & departments.
    design_team_id = _numeric_id("figma-team", "halcyon-design-systems", 1_100_000_000_000_000_000)
    portals_team_id = _numeric_id("figma-team", "client-portals", 1_100_000_000_000_000_000)
    exec_team_id = _numeric_id("figma-team", "executive-confidential", 1_100_000_000_000_000_000)

    teams = [
        {
            "id": design_team_id,
            "name": "Halcyon Design Systems",
            "slug": "halcyon-design-systems",
            "description": f"Core UI foundations and brand kits for {world.org.name}.",
            "member_ids": _dedup(
                admin_ids,
                by_dept.get("growth", []),
                by_dept.get("it", []),
                by_dept.get("advisory", []),
                ["p001"],
            ),
        },
        {
            "id": portals_team_id,
            "name": "Client Portals",
            "slug": "client-portals",
            "description": "Client-facing advisory dashboards, audit workspaces, and onboarding flows.",
            "member_ids": _dedup(
                admin_ids,
                by_dept.get("advisory", []),
                by_dept.get("audit", []),
                ["p040", "p041", "p001"],
            ),
        },
        {
            "id": exec_team_id,
            "name": "Executive Confidential",
            "slug": "executive-confidential",
            "description": "Board presentations, strategic rebrand, and leadership-only assets.",
            "member_ids": _dedup(admin_ids, by_dept.get("exec", []), ["p018", "p040"]),
        },
    ]
    for team in teams:
        ctx.store["teams"].put(team)

    # 3. Six Projects across the 3 teams (including restricted Executive Brand Redesign).
    primary_client = world.clients[0].name if world.clients else "Northwind Logistics"
    p_core_id = _numeric_id("figma-project", "core-ui-foundations", 1_200_000_000_000_000_000)
    p_brand_id = _numeric_id("figma-project", "marketing-brand-kit", 1_200_000_000_000_000_000)
    p_northwind_id = _numeric_id("figma-project", "northwind-portal", 1_200_000_000_000_000_000)
    p_audit_id = _numeric_id("figma-project", "audit-tax-workspaces", 1_200_000_000_000_000_000)
    p_board_id = _numeric_id("figma-project", "board-partner-decks", 1_200_000_000_000_000_000)
    p_rebrand_id = _numeric_id("figma-project", "executive-brand-redesign", 1_200_000_000_000_000_000)

    projects = [
        {
            "id": p_core_id,
            "team_id": design_team_id,
            "name": "Core UI Foundations",
            "view_only": False,
            "member_ids": None,  # inherits team ACL
        },
        {
            "id": p_brand_id,
            "team_id": design_team_id,
            "name": "Marketing & Brand Kit",
            "view_only": False,
            "member_ids": None,
        },
        {
            "id": p_northwind_id,
            "team_id": portals_team_id,
            "name": f"{primary_client} Portal",
            "view_only": False,
            "member_ids": None,
        },
        {
            "id": p_audit_id,
            "team_id": portals_team_id,
            "name": "Audit & Tax Workspaces",
            "view_only": True,
            "member_ids": None,
        },
        {
            "id": p_board_id,
            "team_id": exec_team_id,
            "name": "Board & Partner Decks",
            "view_only": False,
            "member_ids": None,
        },
        {
            "id": p_rebrand_id,
            "team_id": exec_team_id,
            "name": "Executive Brand Redesign",
            "view_only": False,
            # Restricted project: ONLY admins + CEO (p001) + BD Director (p040).
            # Excludes p002, p003, p018 even though they belong to Executive Confidential.
            "member_ids": _dedup(admin_ids, ["p001", "p040"]),
        },
    ]
    for project in projects:
        ctx.store["projects"].put(project)

    # 4. Ten Design Files with rich node trees, comments, and version history.
    file_specs: list[dict[str, Any]] = [
        {
            "slug": "halcyon-design-tokens-v2",
            "name": "Halcyon Design Tokens v2",
            "project_id": p_core_id,
            "owner": "p041",
            "days_ago": 1,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Colors & Typography",
                    "frames": [
                        {
                            "name": "Palette / Brand",
                            "heading": f"{world.org.name} Design Tokens",
                            "body": "Primary Navy #1C3D7A, Slate 900 #171C29, Surface Mist #F5F6F8.",
                            "component": "TokenSwatch / Primary",
                            "component_desc": "Color token swatch card with WCAG AA contrast badge.",
                            "cta": "Copy CSS Variable",
                            "vector_name": "Icon / Palette",
                        },
                        {
                            "name": "Type Scale / Inter",
                            "heading": "Typography Scale — Inter",
                            "body": "Display 32/40, Heading 24/32, Body 16/24, Caption 12/16.",
                            "component": "TypeSpecimen / Row",
                            "component_desc": "Reusable typography specimen row.",
                            "cta": "Inspect Token",
                            "vector_name": "Icon / Type",
                        },
                    ],
                },
                {
                    "name": "Spacing & Elevation",
                    "frames": [
                        {
                            "name": "Grid / 8pt System",
                            "heading": "8pt Spatial Grid & Shadows",
                            "body": "Spacing scale 4, 8, 12, 16, 24, 32, 48, 64px across viewports.",
                            "component": "ElevationCard / Level2",
                            "component_desc": "Standard card elevation shadow preset.",
                            "cta": "Apply Preset",
                            "vector_name": "Icon / Grid",
                        }
                    ],
                },
            ],
            "comments": [
                (
                    "p040",
                    "1:4",
                    "Please verify the Primary Navy contrast meets WCAG AA on Surface Mist.",
                    False,
                    [("p041", "Confirmed 9.4:1 contrast ratio; documented in the Palette frame.")],
                ),
                (
                    "p035",
                    "1:3",
                    "Synced token JSON export with the frontend build pipeline.",
                    True,
                    [],
                ),
            ],
        },
        {
            "slug": "component-library-web",
            "name": "Component Library — Web",
            "project_id": p_core_id,
            "owner": "p041",
            "days_ago": 2,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Navigation",
                    "frames": [
                        {
                            "name": "TopNav / Desktop 1440",
                            "heading": "Global Navigation Bar",
                            "body": "Workspace switcher, global search trigger, and profile menu.",
                            "component": "Button / Primary",
                            "component_desc": "Primary action CTA button for web applications.",
                            "cta": "Create Engagement",
                            "vector_name": "Icon / Menu",
                        }
                    ],
                },
                {
                    "name": "Data Tables",
                    "frames": [
                        {
                            "name": "Table / Financial Ledger",
                            "heading": "Sortable Data Table",
                            "body": "Sticky headers, tabular numerals, bulk selection, and CSV export.",
                            "component": "Badge / Status",
                            "component_desc": "Semantic status pill for Active, Pending, and Overdue states.",
                            "cta": "Filter Rows",
                            "vector_name": "Icon / Filter",
                        }
                    ],
                },
            ],
            "comments": [
                (
                    "p018",
                    "1:4",
                    "Can we add a compact density variant for advisory tables?",
                    False,
                    [("p041", "Added 36px row-height variant to the Data Tables page.")],
                )
            ],
        },
        {
            "slug": "halcyon-corporate-website",
            "name": "Halcyon Corporate Website",
            "project_id": p_brand_id,
            "owner": "p044",
            "days_ago": 3,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Home & Hero",
                    "frames": [
                        {
                            "name": "Desktop / 1440 — Hero",
                            "heading": "Clarity for Complex Financial Decisions",
                            "body": f"{world.org.name} advises mid-market leaders across audit, tax, and transactions.",
                            "component": "HeroCTA / Consultation",
                            "component_desc": "Primary consultation scheduling button.",
                            "cta": "Schedule a Briefing",
                            "vector_name": "Logo / HalcyonMark",
                        },
                        {
                            "name": "Mobile / 390 — Hero",
                            "width": 390.0,
                            "height": 844.0,
                            "heading": "Advisory Built for Growth",
                            "body": "Audit, tax, and fractional CFO expertise in Toronto, New York, Chicago, and London.",
                            "component": "MobileCTA / FullWidth",
                            "component_desc": "Full-width mobile hero CTA.",
                            "cta": "Contact Us",
                            "vector_name": "Logo / HalcyonMarkMobile",
                        },
                    ],
                }
            ],
            "comments": [
                (
                    "p040",
                    "1:3",
                    "Headline approved by Managing Partner for Q4 launch.",
                    True,
                    [],
                )
            ],
        },
        {
            "slug": "q4-thought-leadership-templates",
            "name": "Q4 Thought Leadership Templates",
            "project_id": p_brand_id,
            "owner": "p045",
            "days_ago": 4,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Whitepaper Cover",
                    "frames": [
                        {
                            "name": "Cover / Letter 8.5x11",
                            "width": 816.0,
                            "height": 1056.0,
                            "heading": "FY2026 Cross-Border Tax Outlook",
                            "body": "Prepared by Halcyon Advisory Group Tax & Transaction Practice.",
                            "component": "CoverBadge / Edition",
                            "component_desc": "Publication quarter and practice area badge.",
                            "cta": "Download Report",
                            "vector_name": "Graphic / AccentBars",
                        }
                    ],
                }
            ],
            "comments": [],
        },
        {
            "slug": "northwind-supply-chain-dashboard",
            "name": f"{primary_client} Supply Chain Dashboard",
            "project_id": p_northwind_id,
            "owner": "p018",
            "days_ago": 2,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Executive KPI View",
                    "frames": [
                        {
                            "name": "Dashboard / Overview",
                            "heading": f"{primary_client} — Working Capital & Fleet KPIs",
                            "body": "Live variance tracking across 4 regional hubs, DSO trend, and margin bridge.",
                            "component": "KPICard / Metric",
                            "component_desc": "Executive KPI tile with delta sparkline.",
                            "cta": "Export Board Pack",
                            "vector_name": "Icon / TrendUp",
                        }
                    ],
                },
                {
                    "name": "Alerts & SLAs",
                    "frames": [
                        {
                            "name": "Alerts / Exception Queue",
                            "heading": "Carrier SLA Exceptions",
                            "body": "Highlight delayed shipments exceeding 24-hour customs threshold.",
                            "component": "AlertBanner / Warning",
                            "component_desc": "Inline warning banner for operational alerts.",
                            "cta": "Acknowledge",
                            "vector_name": "Icon / AlertTriangle",
                        }
                    ],
                },
            ],
            "comments": [
                (
                    "p019",
                    "1:3",
                    "Client CFO asked to surface DSO directly next to Cash Conversion Cycle.",
                    False,
                    [("p018", "Moved DSO into slot 2 of the top KPI grid.")],
                )
            ],
        },
        {
            "slug": "client-onboarding-flow",
            "name": "Client Onboarding Flow",
            "project_id": p_northwind_id,
            "owner": "p020",
            "days_ago": 5,
            "restricted_members": None,
            "pages": [
                {
                    "name": "SSO & Invite",
                    "frames": [
                        {
                            "name": "Step 1 / Workspace Invite",
                            "heading": "Welcome to Your Halcyon Client Portal",
                            "body": "Sign in with Microsoft Entra ID or Google Workspace to review engagement deliverables.",
                            "component": "SSOButton / Enterprise",
                            "component_desc": "Federated SSO sign-in button.",
                            "cta": "Continue with SSO",
                            "vector_name": "Icon / ShieldLock",
                        }
                    ],
                }
            ],
            "comments": [],
        },
        {
            "slug": "fy2026-audit-evidence-hub",
            "name": "FY2026 Audit Evidence Hub",
            "project_id": p_audit_id,
            "owner": "p004",
            "days_ago": 3,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Workpaper Index",
                    "frames": [
                        {
                            "name": "PBC / Request Tracker",
                            "heading": "Prepared-by-Client Evidence Tracker",
                            "body": "Track open PBC requests, sampling approvals, and partner sign-off status.",
                            "component": "SignOffPill / Partner",
                            "component_desc": "Audit workpaper review status indicator.",
                            "cta": "Request Evidence",
                            "vector_name": "Icon / CheckCircle",
                        }
                    ],
                }
            ],
            "comments": [
                (
                    "p005",
                    "1:4",
                    "View-only reviewers should still see the partner sign-off timestamp.",
                    False,
                    [],
                )
            ],
        },
        {
            "slug": "tax-compliance-calendar-ui",
            "name": "Tax Compliance Calendar UI",
            "project_id": p_audit_id,
            "owner": "p005",
            "days_ago": 6,
            "restricted_members": None,
            "pages": [
                {
                    "name": "Filing Timeline",
                    "frames": [
                        {
                            "name": "Calendar / Quarterly Deadlines",
                            "heading": "Multi-Jurisdiction Tax Filing Schedule",
                            "body": "Federal, state, provincial, and UK statutory deadlines with automated reminders.",
                            "component": "DeadlineChip / Statutory",
                            "component_desc": "Date chip with jurisdiction flag.",
                            "cta": "Add Filing",
                            "vector_name": "Icon / Calendar",
                        }
                    ],
                }
            ],
            "comments": [],
        },
        {
            "slug": "fy2026-annual-strategy-deck",
            "name": "FY2026 Annual Strategy Deck",
            "project_id": p_board_id,
            "owner": "p001",
            "days_ago": 1,
            # File-level ACL restriction inside Board & Partner Decks:
            # Only admins + CEO (p001) + COO (p002) may view; excludes p003, p018, p040.
            "restricted_members": _dedup(admin_ids, ["p001", "p002"]),
            "pages": [
                {
                    "name": "Executive Summary",
                    "frames": [
                        {
                            "name": "Slide 01 / FY2026 Priorities",
                            "width": 1920.0,
                            "height": 1080.0,
                            "heading": "Halcyon FY2026 Partner Strategy",
                            "body": "Confidential revenue targets, London office expansion, and AI practice investments.",
                            "component": "SlideHeader / Confidential",
                            "component_desc": "Board slide header with confidential watermark.",
                            "cta": "View Financial Appendix",
                            "vector_name": "Logo / HalcyonMonogram",
                        }
                    ],
                }
            ],
            "comments": [
                (
                    "p002",
                    "1:3",
                    "Updated London headcount projection prior to Friday board packet lock.",
                    False,
                    [],
                )
            ],
        },
        {
            "slug": "halcyon-2027-rebrand-concept",
            "name": "Halcyon 2027 Rebrand Concept",
            "project_id": p_rebrand_id,
            "owner": "p040",
            "days_ago": 1,
            "restricted_members": None,  # inherits restricted project ACL (admins + p001 + p040)
            "pages": [
                {
                    "name": "Identity Exploration",
                    "frames": [
                        {
                            "name": "Concept A / Geometric Wordmark",
                            "width": 1920.0,
                            "height": 1080.0,
                            "heading": "Halcyon 2027 — Precision & Trust",
                            "body": "Confidential brand architecture exploration for executive steering committee.",
                            "component": "BrandLockup / Horizontal",
                            "component_desc": "Proposed 2027 horizontal wordmark lockup.",
                            "cta": "Compare Concepts",
                            "vector_name": "Logo / ConceptA",
                        }
                    ],
                },
                {
                    "name": "Launch Keynote",
                    "frames": [
                        {
                            "name": "Keynote / Reveal Slide",
                            "width": 1920.0,
                            "height": 1080.0,
                            "heading": "Introducing the New Halcyon",
                            "body": "Embargoed until Q1 2027 all-hands announcement.",
                            "component": "KeynoteTile / Embargo",
                            "component_desc": "Embargoed keynote cover component.",
                            "cta": "Preview Motion",
                            "vector_name": "Graphic / Emblem",
                        }
                    ],
                },
            ],
            "comments": [
                (
                    "p001",
                    "1:3",
                    "Concept A strikes the right institutional balance. Keep restricted to steering committee.",
                    False,
                    [("p040", "Acknowledged — access remains limited to executive rebrand members.")],
                )
            ],
        },
    ]

    comment_counter = 1
    for idx, spec in enumerate(file_specs, start=1):
        fkey = _file_key(spec["slug"])
        modified_at = anchor - timedelta(days=spec["days_ago"], hours=idx % 6)
        document, components, styles = _build_document(spec["slug"], spec["pages"])

        # Build 3 deterministic versions per file (newest first when queried).
        versions: list[dict[str, Any]] = []
        v_base = 2_148_900_000 + idx * 100
        version_labels = [
            ("Initial Draft", "Initial Figma canvas structure and frames."),
            ("Design Review Pass", "Incorporated stakeholder feedback and updated components."),
            ("Release Candidate", "Finalized typography tokens and layout spacing."),
        ]
        for v_idx, (label, desc) in enumerate(version_labels, start=1):
            v_id = str(v_base + v_idx)
            v_time = modified_at - timedelta(days=(3 - v_idx) * 2)
            v_author = users_by_world.get(spec["owner"]) or users_by_world["p035"]
            versions.append(
                {
                    "id": v_id,
                    "file_key": fkey,
                    "created_at": isoformat_z(v_time),
                    "label": label,
                    "description": desc,
                    "user_world_id": v_author["world_id"],
                }
            )
        latest_version = versions[-1]["id"]

        ctx.store["files"].put(
            {
                "id": fkey,
                "key": fkey,
                "slug": spec["slug"],
                "name": spec["name"],
                "project_id": spec["project_id"],
                "owner_world_id": spec["owner"],
                "last_touched_by_world_id": spec["owner"],
                "last_modified": isoformat_z(modified_at),
                "version": latest_version,
                "editor_type": "figma",
                "schema_version": 0,
                "restricted_members": spec["restricted_members"],
                "document": document,
                "components": components,
                "component_sets": {},
                "styles": styles,
            }
        )
        for ver in versions:
            ctx.store["versions"].put(ver)

        for order_num, (author_wid, node_id, message, resolved, replies) in enumerate(
            spec["comments"], start=1
        ):
            root_id = str(800_000_000_000 + comment_counter)
            comment_counter += 1
            created = modified_at - timedelta(hours=4)
            ctx.store["comments"].put(
                {
                    "id": root_id,
                    "file_key": fkey,
                    "parent_id": "",
                    "user_world_id": author_wid,
                    "created_at": isoformat_z(created),
                    "resolved_at": isoformat_z(created + timedelta(hours=2)) if resolved else None,
                    "message": message,
                    "client_meta": {
                        "node_id": node_id,
                        "node_offset": {"x": 24.0, "y": 16.0},
                    },
                    "order_id": str(order_num),
                    "reactions": [],
                }
            )
            for r_idx, (reply_wid, reply_msg) in enumerate(replies, start=1):
                reply_id = str(800_000_000_000 + comment_counter)
                comment_counter += 1
                ctx.store["comments"].put(
                    {
                        "id": reply_id,
                        "file_key": fkey,
                        "parent_id": root_id,
                        "user_world_id": reply_wid,
                        "created_at": isoformat_z(created + timedelta(minutes=30 * r_idx)),
                        "resolved_at": None,
                        "message": reply_msg,
                        "client_meta": None,
                        "order_id": None,
                        "reactions": [],
                    }
                )

    # Register default OAuth client (lenient mode still accepts arbitrary clients).
    ctx.tokens.register_client(
        "figma-halcyon-app",
        "figma-halcyon-secret",
        name="Halcyon Figma Integration",
    )
