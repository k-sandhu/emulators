"""Deterministic seeding of Bitbucket workspace, groups, users, repos, commits, PRs, and issues."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from emulators.core.ids import stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.bitbucket import common as c

REPO_SPECS: list[dict[str, Any]] = [
    {
        "slug": "platform",
        "name": "platform",
        "description": "Core Halcyon Advisory internal platform and client portal API",
        "is_private": False,
        "language": "python",
        "project_key": "PLAT",
        "project_name": "Halcyon Platform",
        "group_permissions": {
            "administrators": "admin",
            "engineering": "write",
            "operations": "read",
        },
        "user_permissions": {},
        "files": {
            "README.md": (
                "# Halcyon Platform\n\n"
                "Core internal platform API and client engagement portal for Halcyon Advisory Group.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "halcyon-platform"\nversion = "2.1.0"\n'
                'requires-python = ">=3.11"\ndependencies = ["fastapi>=0.115", "httpx>=0.27"]\n'
            ),
            "bitbucket-pipelines.yml": (
                "image: python:3.12\npipelines:\n  default:\n    - step:\n"
                "        name: Test\n        script:\n          - pytest -q\n"
            ),
            "src/platform/api.py": (
                '"""Halcyon Platform HTTP API."""\n\n'
                "def health() -> dict[str, str]:\n"
                '    return {"status": "ok", "service": "platform"}\n'
            ),
            "src/platform/config.py": (
                '"""Platform configuration defaults."""\n\n'
                'DEFAULT_REGION = "ca-central-1"\n'
                "REQUEST_TIMEOUT = 30\n"
            ),
        },
        "develop_patch": {
            "src/platform/config.py": (
                '"""Platform configuration defaults."""\n\n'
                'DEFAULT_REGION = "ca-central-1"\n'
                "REQUEST_TIMEOUT = 45\n"
                "ENABLE_TRACING = True\n"
            ),
        },
        "feature_branch": {
            "name": "feat/audit-export-cursor",
            "author": "isabella.rossi",
            "message": "feat: add cursor pagination for engagement audit exports",
            "files": {
                "src/platform/pagination.py": (
                    '"""Cursor pagination helpers for large exports."""\n\n'
                    "def encode_cursor(offset: int) -> str:\n"
                    '    return f"cur_{offset}"\n'
                ),
            },
            "pr_title": "Add cursor pagination to engagement exports",
            "pr_description": "Prevents memory spikes when exporting multi-year client engagement ledgers.",
            "reviewers": ["arjun.mehta"],
            "comments": [
                ("arjun.mehta", "Looks solid — please verify cursor stability when rows are appended."),
            ],
        },
        "issues": [
            {
                "title": "Normalize export timestamps to UTC ISO-8601",
                "content": "CSV exports occasionally emit naive timestamps instead of +00:00 UTC.",
                "kind": "bug",
                "priority": "major",
                "state": "open",
                "reporter": "daniel.kowalski",
                "assignee": "isabella.rossi",
                "comments": [
                    ("isabella.rossi", "Reproduced on Toronto timezone exports; fix queued for next sprint."),
                ],
            },
            {
                "title": "Add workspace webhook replay tooling",
                "content": "Expose a CLI command to replay failed Bitbucket webhook deliveries.",
                "kind": "enhancement",
                "priority": "minor",
                "state": "new",
                "reporter": "arjun.mehta",
                "assignee": "liam.fitzgerald",
                "comments": [],
            },
        ],
    },
    {
        "slug": "clinical-lis",
        "name": "clinical-lis",
        "description": "HL7 v2 and FHIR R4 clinical laboratory information system integration",
        "is_private": False,
        "language": "python",
        "project_key": "CLIN",
        "project_name": "Clinical Operations",
        "group_permissions": {
            "administrators": "admin",
            "engineering": "write",
            "operations": "read",
        },
        "user_permissions": {},
        "files": {
            "README.md": (
                "# Clinical LIS Bridge\n\n"
                "Converts HL7 v2 ORU/ORM lab feeds into FHIR R4 DiagnosticReport bundles.\n"
            ),
            "src/lis/hl7.py": (
                '"""Minimal HL7 v2 segment splitter."""\n\n'
                "def parse_segments(raw: str) -> list[str]:\n"
                "    return [line.strip() for line in raw.splitlines() if line.strip()]\n"
            ),
        },
        "develop_patch": {
            "src/lis/hl7.py": (
                '"""Minimal HL7 v2 segment splitter with MSH header check."""\n\n'
                "def parse_segments(raw: str) -> list[str]:\n"
                "    lines = [line.strip() for line in raw.splitlines() if line.strip()]\n"
                "    return lines\n"
            ),
        },
        "feature_branch": {
            "name": "fix/fhir-retry-backoff",
            "author": "sarah.johansson",
            "message": "fix: exponential backoff for transient 503s from FHIR gateway",
            "files": {
                "src/lis/retry.py": (
                    '"""Exponential backoff helper."""\n\n'
                    "def retry_delay(attempt: int) -> float:\n"
                    "    return min(0.5 * (2**attempt), 30.0)\n"
                ),
            },
            "pr_title": "Add retry backoff for FHIR gateway 503 errors",
            "pr_description": "Avoids dropping lab result notifications during brief maintenance windows.",
            "reviewers": ["kwame.asante"],
            "comments": [],
        },
        "issues": [
            {
                "title": "Preserve multiline NTE pathology comments",
                "content": "Consecutive NTE segments should concatenate with newlines instead of overwriting.",
                "kind": "bug",
                "priority": "critical",
                "state": "open",
                "reporter": "isabella.rossi",
                "assignee": "sarah.johansson",
                "comments": [],
            },
        ],
    },
    {
        "slug": "wms-sync",
        "name": "wms-sync",
        "description": "Warehouse management and fulfillment inventory synchronization worker",
        "is_private": False,
        "language": "typescript",
        "project_key": "OPS",
        "project_name": "Supply Chain & Logistics",
        "group_permissions": {
            "administrators": "admin",
            "engineering": "write",
            "operations": "read",
        },
        "user_permissions": {},
        "files": {
            "README.md": "# WMS Sync\n\nReconciles warehouse stock levels across fulfillment centers.\n",
            "package.json": '{"name": "@halcyonadvisory/wms-sync", "version": "1.2.0"}\n',
            "src/reconcile.ts": (
                "export interface StockMove { sku: string; qty: number; }\n"
                "export function netQty(moves: StockMove[]): number {\n"
                "  return moves.reduce((sum, m) => sum + m.qty, 0);\n"
                "}\n"
            ),
        },
        "develop_patch": {
            "src/reconcile.ts": (
                "export interface StockMove { sku: string; warehouse: string; qty: number; }\n"
                "export function netQty(moves: StockMove[]): number {\n"
                "  return moves.reduce((sum, m) => sum + m.qty, 0);\n"
                "}\n"
            ),
        },
        "feature_branch": None,
        "issues": [
            {
                "title": "Support split-bin allocation for partial stock receipts",
                "content": "Allow one fulfillment order line to draw from multiple warehouse bins.",
                "kind": "enhancement",
                "priority": "major",
                "state": "open",
                "reporter": "maya.chen",
                "assignee": "isabella.rossi",
                "comments": [],
            },
        ],
    },
    {
        "slug": "dispatch-router",
        "name": "dispatch-router",
        "description": "Fleet dispatch route optimization and real-time stop telemetry service",
        "is_private": False,
        "language": "go",
        "project_key": "OPS",
        "project_name": "Supply Chain & Logistics",
        "group_permissions": {
            "administrators": "admin",
            "engineering": "write",
            "operations": "read",
        },
        "user_permissions": {},
        "files": {
            "README.md": "# Dispatch Router\n\nOptimizes last-mile delivery routes and ETAs.\n",
            "go.mod": "module bitbucket.org/halcyonadvisory/dispatch-router\n\ngo 1.22\n",
            "cmd/router/main.go": (
                'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("dispatch-router ready")\n}\n'
            ),
        },
        "develop_patch": {
            "cmd/router/main.go": (
                'package main\n\nimport "fmt"\n\n'
                'func main() {\n\tfmt.Println("dispatch-router v1.1 ready")\n}\n'
            ),
        },
        "feature_branch": None,
        "issues": [
            {
                "title": "Include depot timezone offset in ETA webhook payloads",
                "content": "Downstream fleet dashboards need explicit RFC3339 offsets per depot.",
                "kind": "task",
                "priority": "minor",
                "state": "resolved",
                "reporter": "liam.fitzgerald",
                "assignee": "arjun.mehta",
                "comments": [],
            },
        ],
    },
    {
        "slug": "compliance-vault",
        "name": "compliance-vault",
        "description": "Restricted SOC 2 Type II controls, security runbooks, and audit evidence vault",
        "is_private": True,
        "language": "markdown",
        "project_key": "COMP",
        "project_name": "Compliance & Security",
        "group_permissions": {
            "administrators": "admin",
            "compliance-restricted": "write",
        },
        "user_permissions": {
            "sofia.alvarez": "read",
        },
        "files": {
            "README.md": (
                "# Compliance Vault (Restricted)\n\n"
                "Confidential SOC 2 Type II evidence and security incident runbooks.\n"
                "Access is restricted to workspace administrators, the `compliance-restricted` group, "
                "and explicitly authorized auditors.\n"
            ),
            "policies/access-control.md": (
                "# Access Control Policy\n\n"
                "All private repositories enforce least-privilege group ACLs and quarterly reviews.\n"
            ),
            "controls/soc2-cc6.md": (
                "# CC6 Logical & Physical Access Controls\n\n"
                "MFA and hardware-backed credentials required for all production access.\n"
            ),
        },
        "develop_patch": {
            "controls/soc2-cc6.md": (
                "# CC6 Logical & Physical Access Controls\n\n"
                "MFA and hardware-backed credentials required for all production access.\n"
                "Quarterly access recertification logged in Bitbucket compliance-vault.\n"
            ),
        },
        "feature_branch": {
            "name": "sec/q4-evidence-update",
            "author": "kwame.asante",
            "message": "docs: add Q4 key rotation evidence checklist",
            "files": {
                "controls/key-rotation.md": (
                    "# Key Rotation Evidence (Q4)\n\n"
                    "- Signing keys rotated and verified.\n"
                    "- Webhook HMAC secrets audited.\n"
                ),
            },
            "pr_title": "Add Q4 cryptographic key rotation evidence",
            "pr_description": "Attaches Q4 key rotation checklist for external auditor review.",
            "reviewers": ["daniel.kowalski"],
            "comments": [
                ("daniel.kowalski", "Confirmed — aligns with our Q4 SOC 2 walkthrough."),
            ],
        },
        "issues": [
            {
                "title": "Complete Q4 privileged access recertification sign-off",
                "content": "Verify workspace administrator roster and compliance-restricted group membership.",
                "kind": "task",
                "priority": "critical",
                "state": "open",
                "reporter": "kwame.asante",
                "assignee": "daniel.kowalski",
                "comments": [
                    ("arjun.mehta", "Admin roster verified against directory records."),
                ],
            },
        ],
    },
]


def seed(ctx: ProviderContext) -> None:
    """Deterministically project ``ctx.world`` into Bitbucket Cloud workspaces, groups, and repos."""
    world = ctx.world
    org = world.org
    anchor = ctx.clock.now()
    created_base = c.stamp(ctx, anchor - timedelta(days=180))

    # 1. Users from active world employees
    users_by_username: dict[str, Record] = {}
    for idx, person in enumerate(world.active_employees):
        uname = person.username.lower()
        account_id = f"712020:{stable_hash('bb-acct', person.id, length=24)}"
        rec: Record = {
            "id": uname,
            "uuid": c.bb_uuid("user", person.id),
            "username": uname,
            "nickname": uname,
            "display_name": person.display_name,
            "account_id": account_id,
            "email": person.email,
            "created_on": c.stamp(ctx, anchor - timedelta(days=180 - idx)),
            "_person_id": person.id,
            "_department_id": person.department_id,
            "_is_admin": bool(person.is_admin),
            "_is_partner": bool(person.is_partner),
        }
        ctx.store["users"].put(rec)
        users_by_username[uname] = rec

    # 2. Workspace
    ws_slug = org.slug.lower()
    workspace: Record = {
        "id": ws_slug,
        "uuid": c.bb_uuid("workspace", ws_slug),
        "slug": ws_slug,
        "name": org.name,
        "is_private": False,
        "created_on": created_base,
    }
    ctx.store["workspaces"].put(workspace)

    # 3. Workspace groups mapped from world employees & departments
    dept_ids = {d.id for d in world.departments}
    admin_members = sorted(u["username"] for u in users_by_username.values() if u["_is_admin"])
    engineering_members = sorted(
        u["username"]
        for u in users_by_username.values()
        if u["_department_id"] == ("it" if "it" in dept_ids else None)
    )
    ops_depts = {"finance", "advisory", "people", "exec", "growth", "tax"} & dept_ids
    operations_members = sorted(
        u["username"] for u in users_by_username.values() if u["_department_id"] in ops_depts
    )
    compliance_candidates = [
        uname for uname in ("kwame.asante", "daniel.kowalski") if uname in users_by_username
    ]
    if not compliance_candidates:
        compliance_candidates = admin_members[:1]

    group_defs = [
        ("administrators", "Administrators", "admin", admin_members),
        ("engineering", "Engineering", "write", engineering_members),
        ("operations", "Operations", "read", operations_members),
        ("compliance-restricted", "Compliance Restricted", "write", sorted(compliance_candidates)),
    ]
    for slug, name, default_perm, members in group_defs:
        ctx.store["groups"].put(
            {
                "id": f"{ws_slug}:{slug}",
                "workspace_slug": ws_slug,
                "slug": slug,
                "name": name,
                "permission": default_perm,
                "members": members,
            }
        )

    # 4. Seed 5 repositories with branches, commits, files, PRs, issues, comments
    default_author = users_by_username.get(c.DEFAULT_ADMIN_USERNAME) or next(iter(users_by_username.values()))

    for r_idx, spec in enumerate(REPO_SPECS):
        slug = spec["slug"]
        repo_id = f"{ws_slug}/{slug}"
        repo_created = c.stamp(ctx, anchor - timedelta(days=120 - r_idx * 10))
        repo_updated = c.stamp(ctx, anchor - timedelta(days=5 - min(r_idx, 4)))

        repo: Record = {
            "id": repo_id,
            "uuid": c.bb_uuid("repo", repo_id),
            "workspace_slug": ws_slug,
            "slug": slug,
            "name": spec["name"],
            "description": spec["description"],
            "is_private": bool(spec["is_private"]),
            "scm": "git",
            "language": spec["language"],
            "has_issues": True,
            "has_wiki": False,
            "fork_policy": "no_public_forks" if spec["is_private"] else "allow_forks",
            "project_key": spec["project_key"],
            "project_name": spec["project_name"],
            "mainbranch": "main",
            "branches": {},
            "group_permissions": dict(spec["group_permissions"]),
            "user_permissions": dict(spec["user_permissions"]),
            "size": 0,
            "created_on": repo_created,
            "updated_on": repo_updated,
        }

        # Initial main commit
        base_tree: dict[str, str] = {}
        total_bytes = 0
        for path, text in spec["files"].items():
            raw = text.encode("utf-8")
            sha, _ = c.put_blob(ctx, raw)
            base_tree[path] = sha
            total_bytes += len(raw)

        c1 = c.create_commit(
            ctx,
            repo,
            tree=base_tree,
            parents=[],
            author=default_author,
            message=f"chore: initial scaffold for {slug}",
            timestamp=c.stamp(ctx, anchor - timedelta(days=60 - r_idx * 3)),
            seed_key="main-init",
        )
        # Second commit on main so commit history has depth
        readme_v2 = (spec["files"]["README.md"] + "\nManaged in Halcyon Bitbucket Cloud.\n").encode("utf-8")
        sha_readme, _ = c.put_blob(ctx, readme_v2)
        main_tree = dict(base_tree)
        main_tree["README.md"] = sha_readme
        c2 = c.create_commit(
            ctx,
            repo,
            tree=main_tree,
            parents=[c1["hash"]],
            author=default_author,
            message=f"docs: update {slug} README with workspace notes",
            timestamp=c.stamp(ctx, anchor - timedelta(days=20 - r_idx * 2)),
            seed_key="main-readme",
        )
        repo["branches"]["main"] = c2["hash"]

        # Develop branch commit
        dev_tree = dict(main_tree)
        for path, text in (spec.get("develop_patch") or {}).items():
            raw = text.encode("utf-8")
            sha, _ = c.put_blob(ctx, raw)
            dev_tree[path] = sha
            total_bytes += len(raw)
        dev_author = users_by_username.get("sarah.johansson", default_author)
        c_dev = c.create_commit(
            ctx,
            repo,
            tree=dev_tree,
            parents=[c2["hash"]],
            author=dev_author,
            message=f"feat: prepare {slug} develop branch updates",
            timestamp=c.stamp(ctx, anchor - timedelta(days=10 - r_idx)),
            seed_key="develop-tip",
        )
        repo["branches"]["develop"] = c_dev["hash"]

        # Optional feature branch + open PR
        feat = spec.get("feature_branch")
        if feat:
            feat_tree = dict(main_tree)
            for path, text in feat["files"].items():
                raw = text.encode("utf-8")
                sha, _ = c.put_blob(ctx, raw)
                feat_tree[path] = sha
                total_bytes += len(raw)
            feat_author = users_by_username.get(feat["author"], default_author)
            c_feat = c.create_commit(
                ctx,
                repo,
                tree=feat_tree,
                parents=[c2["hash"]],
                author=feat_author,
                message=feat["message"],
                timestamp=c.stamp(ctx, anchor - timedelta(days=3)),
                seed_key=f"feat-{feat['name']}",
            )
            repo["branches"][feat["name"]] = c_feat["hash"]

            pr_num = c.next_seq(ctx, f"pr_seq:{repo_id}")
            pr_created = c.stamp(ctx, anchor - timedelta(days=2))
            ctx.store["pullrequests"].put(
                {
                    "id": f"{repo_id}:{pr_num}",
                    "repo_id": repo_id,
                    "number": pr_num,
                    "title": feat["pr_title"],
                    "description": feat["pr_description"],
                    "state": "OPEN",
                    "author_username": feat_author["username"],
                    "source_branch": feat["name"],
                    "source_hash": c_feat["hash"],
                    "destination_branch": "main",
                    "destination_hash": c2["hash"],
                    "merge_commit": None,
                    "close_source_branch": False,
                    "closed_by": None,
                    "reason": "",
                    "reviewers": [r for r in feat.get("reviewers", []) if r in users_by_username],
                    "created_on": pr_created,
                    "updated_on": pr_created,
                }
            )
            for c_idx, (c_user, c_text) in enumerate(feat.get("comments", []), start=1):
                if c_user not in users_by_username:
                    continue
                cid = c.next_seq(ctx, f"pr_comment_seq:{repo_id}")
                ts = c.stamp(ctx, anchor - timedelta(days=1, hours=4 - c_idx))
                ctx.store["pr_comments"].put(
                    {
                        "id": f"{repo_id}:{pr_num}:{cid}",
                        "repo_id": repo_id,
                        "pr_number": pr_num,
                        "number": cid,
                        "author_username": c_user,
                        "content_raw": c_text,
                        "inline": None,
                        "parent_id": None,
                        "created_on": ts,
                        "updated_on": ts,
                    }
                )

        # Issues and issue comments
        for i_idx, ispec in enumerate(spec.get("issues", []), start=1):
            issue_num = c.next_seq(ctx, f"issue_seq:{repo_id}")
            its = c.stamp(ctx, anchor - timedelta(days=14 - i_idx * 2))
            reporter = (
                ispec["reporter"] if ispec["reporter"] in users_by_username else default_author["username"]
            )
            assignee = ispec.get("assignee")
            if assignee and assignee not in users_by_username:
                assignee = None
            ctx.store["issues"].put(
                {
                    "id": f"{repo_id}:{issue_num}",
                    "repo_id": repo_id,
                    "number": issue_num,
                    "title": ispec["title"],
                    "content_raw": ispec["content"],
                    "state": ispec["state"],
                    "kind": ispec["kind"],
                    "priority": ispec["priority"],
                    "reporter_username": reporter,
                    "assignee_username": assignee,
                    "votes": i_idx,
                    "watches": 2,
                    "created_on": its,
                    "updated_on": its,
                }
            )
            for cm_idx, (cm_user, cm_text) in enumerate(ispec.get("comments", []), start=1):
                if cm_user not in users_by_username:
                    continue
                cid = c.next_seq(ctx, f"issue_comment_seq:{repo_id}")
                cm_ts = c.stamp(ctx, anchor - timedelta(days=12 - i_idx * 2, hours=cm_idx))
                ctx.store["issue_comments"].put(
                    {
                        "id": f"{repo_id}:{issue_num}:{cid}",
                        "repo_id": repo_id,
                        "issue_number": issue_num,
                        "number": cid,
                        "author_username": cm_user,
                        "content_raw": cm_text,
                        "created_on": cm_ts,
                        "updated_on": cm_ts,
                    }
                )

        repo["size"] = max(1024, total_bytes)
        ctx.store["repos"].put(repo)
