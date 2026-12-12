"""Deterministic seeding of GitHub org, users, repos, git history, issues, PRs, Actions and releases."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.github import common as c

DEFAULT_LABELS: list[tuple[str, str, str, bool]] = [
    ("bug", "d73a4a", "Something isn't working", True),
    ("documentation", "0075ca", "Improvements or additions to documentation", True),
    ("enhancement", "a2eeef", "New feature or request", True),
    ("good first issue", "7057ff", "Good for newcomers", True),
    ("help wanted", "008672", "Extra attention is needed", True),
    ("priority: high", "b60205", "Urgent issue requiring immediate attention", False),
    ("security", "ee0701", "Security vulnerability or hardening item", False),
    ("wontfix", "ffffff", "This will not be worked on", True),
]

CI_WORKFLOW_YAML = """name: CI
on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main]
  workflow_dispatch:
    inputs:
      environment:
        description: Target environment
        default: staging
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Run checks
        run: echo "checks passed"
"""

RELEASE_WORKFLOW_YAML = """name: Release
on:
  push:
    tags: ["v*"]
  workflow_dispatch:
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Build release artifacts
        run: echo "release built"
"""

REPO_SPECS: list[dict[str, Any]] = [
    {
        "name": "halcyon-platform",
        "description": "Core Halcyon Advisory internal data platform and client portal API",
        "private": False,
        "language": "Python",
        "topics": ["python", "fastapi", "platform", "halcyon"],
        "stars": 18,
        "forks": 4,
        "files": {
            "README.md": (
                "# Halcyon Platform\n\n"
                "Core internal data platform and client engagement portal for Halcyon Advisory Group.\n\n"
                "## Quickstart\n\n```bash\nuv sync\nuv run pytest\n```\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "halcyon-platform"\nversion = "1.0.0"\n'
                'requires-python = ">=3.11"\ndependencies = ["fastapi>=0.115", "httpx>=0.27"]\n'
            ),
            ".github/workflows/ci.yml": CI_WORKFLOW_YAML,
            ".github/workflows/release.yml": RELEASE_WORKFLOW_YAML,
            "src/halcyon/api.py": (
                '"""Halcyon Platform HTTP entrypoint."""\n\n'
                "def health() -> dict[str, str]:\n"
                '    return {"status": "ok", "service": "halcyon-platform"}\n'
            ),
            "src/halcyon/config.py": (
                '"""Runtime configuration defaults."""\n\n'
                'DEFAULT_REGION = "ca-central-1"\n'
                "REQUEST_TIMEOUT_SECONDS = 30\n"
            ),
        },
        "develop_patch": {
            "src/halcyon/config.py": (
                '"""Runtime configuration defaults."""\n\n'
                'DEFAULT_REGION = "ca-central-1"\n'
                "REQUEST_TIMEOUT_SECONDS = 45\n"
                "ENABLE_TELEMETRY = True\n"
            ),
        },
        "feature_branch": {
            "name": "feat/rate-limit-metrics",
            "author": "isabella-rossi",
            "message": "feat: emit Prometheus counters for API rate limits",
            "files": {
                "src/halcyon/metrics.py": (
                    '"""Rate-limit telemetry helpers."""\n\n'
                    "def record_rate_limit(endpoint: str, remaining: int) -> dict[str, object]:\n"
                    '    return {"endpoint": endpoint, "remaining": remaining}\n'
                ),
            },
            "pr_title": "Add rate-limit telemetry metrics",
            "pr_body": "Exports remaining rate-limit quota counters for observability dashboards.",
            "reviewer": "arjun-mehta",
        },
        "issues": [
            {
                "title": "Add pagination cursor support for client engagement exports",
                "body": "Large engagement listings currently fetch all rows in memory. Support cursor-based pagination.",
                "author": "maya-chen",
                "assignees": ["isabella-rossi"],
                "labels": ["enhancement", "priority: high"],
                "state": "open",
                "milestone": 2,
                "comments": [
                    ("arjun-mehta", "Agreed — let's align the pagination contract with our REST guidelines."),
                ],
            },
            {
                "title": "Fix timezone normalization on audit report export timestamps",
                "body": "Exported CSV timestamps show naive local time instead of UTC ISO-8601.",
                "author": "daniel-kowalski",
                "assignees": ["sarah-johansson"],
                "labels": ["bug"],
                "state": "open",
                "milestone": 2,
                "comments": [],
            },
            {
                "title": "Document local emulator bootstrap procedure",
                "body": "Add onboarding steps for new advisory engineers running integration tests locally.",
                "author": "arjun-mehta",
                "assignees": ["liam-fitzgerald"],
                "labels": ["documentation", "good first issue"],
                "state": "closed",
                "milestone": 1,
                "comments": [
                    ("liam-fitzgerald", "Added quickstart commands to README.md."),
                ],
            },
        ],
    },
    {
        "name": "clinical-lis-bridge",
        "description": "HL7/FHIR bridge for clinical laboratory information systems",
        "private": False,
        "language": "Python",
        "topics": ["healthcare", "hl7", "fhir", "lis"],
        "stars": 11,
        "forks": 2,
        "files": {
            "README.md": (
                "# Clinical LIS Bridge\n\n"
                "Translates HL7 v2 ORU/ORM feeds into FHIR R4 DiagnosticReport resources.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "clinical-lis-bridge"\nversion = "1.0.0"\n'
                'requires-python = ">=3.11"\ndependencies = ["pydantic>=2.7", "httpx>=0.27"]\n'
            ),
            ".github/workflows/ci.yml": CI_WORKFLOW_YAML,
            "src/bridge/parser.py": (
                '"""HL7 segment parser."""\n\n'
                "def split_segments(payload: str) -> list[str]:\n"
                "    return [line for line in payload.splitlines() if line.strip()]\n"
            ),
        },
        "develop_patch": {
            "src/bridge/parser.py": (
                '"""HL7 segment parser with MSH validation."""\n\n'
                "def split_segments(payload: str) -> list[str]:\n"
                "    segments = [line.strip() for line in payload.splitlines() if line.strip()]\n"
                "    return segments\n"
            ),
        },
        "feature_branch": {
            "name": "fix/hl7-retry-backoff",
            "author": "sarah-johansson",
            "message": "fix: add exponential backoff on transient FHIR upstream 503s",
            "files": {
                "src/bridge/retry.py": (
                    '"""Retry backoff policy for FHIR delivery."""\n\n'
                    "def backoff_seconds(attempt: int) -> float:\n"
                    "    return min(0.5 * (2 ** attempt), 30.0)\n"
                ),
            },
            "pr_title": "Add exponential backoff for upstream FHIR 503 responses",
            "pr_body": "Prevents dropped lab orders during brief upstream maintenance windows.",
            "reviewer": "kwame-asante",
        },
        "issues": [
            {
                "title": "Handle multi-line NTE note segments in ORU^R01 messages",
                "body": "Pathology comments split across multiple NTE segments are truncated after the first line.",
                "author": "isabella-rossi",
                "assignees": ["arjun-mehta"],
                "labels": ["bug", "priority: high"],
                "state": "open",
                "milestone": 2,
                "comments": [],
            },
        ],
    },
    {
        "name": "wms-fulfillment-sync",
        "description": "Warehouse management and fulfillment inventory synchronization service",
        "private": False,
        "language": "TypeScript",
        "topics": ["wms", "inventory", "typescript", "logistics"],
        "stars": 9,
        "forks": 1,
        "files": {
            "README.md": (
                "# WMS Fulfillment Sync\n\n"
                "Reconciles warehouse stock positions with ERP and fulfillment orders.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "wms-fulfillment-sync-tools"\nversion = "1.0.0"\n'
                'description = "Verification scripts for WMS sync"\n'
            ),
            "package.json": (
                '{"name": "@halcyonadvisory/wms-fulfillment-sync", "version": "1.0.0", "private": false}\n'
            ),
            ".github/workflows/ci.yml": CI_WORKFLOW_YAML,
            "src/sync.ts": (
                "export interface StockDelta { sku: string; delta: number; }\n"
                "export function netQuantity(deltas: StockDelta[]): number {\n"
                "  return deltas.reduce((acc, item) => acc + item.delta, 0);\n"
                "}\n"
            ),
        },
        "develop_patch": {
            "src/sync.ts": (
                "export interface StockDelta { sku: string; warehouseId: string; delta: number; }\n"
                "export function netQuantity(deltas: StockDelta[]): number {\n"
                "  return deltas.reduce((acc, item) => acc + item.delta, 0);\n"
                "}\n"
            ),
        },
        "feature_branch": None,
        "issues": [
            {
                "title": "Support partial lot allocation on backordered SKUs",
                "body": "Allow splitting a single fulfillment order line across two warehouse bins.",
                "author": "diego-ramirez",
                "assignees": ["isabella-rossi"],
                "labels": ["enhancement"],
                "state": "open",
                "milestone": 2,
                "comments": [],
            },
        ],
    },
    {
        "name": "dispatch-router",
        "description": "Fleet route optimization and dispatch scheduling engine",
        "private": False,
        "language": "Go",
        "topics": ["go", "fleet", "routing", "dispatch"],
        "stars": 14,
        "forks": 3,
        "files": {
            "README.md": (
                "# Dispatch Router\n\n"
                "Computes multi-stop fleet route plans with delivery window constraints.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "dispatch-router-bench"\nversion = "1.0.0"\n'
                'description = "Route benchmark harness"\n'
            ),
            "go.mod": "module github.com/halcyonadvisory/dispatch-router\n\ngo 1.22\n",
            ".github/workflows/ci.yml": CI_WORKFLOW_YAML,
            "cmd/router/main.go": (
                'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("dispatch-router ready")\n}\n'
            ),
        },
        "develop_patch": {
            "cmd/router/main.go": (
                'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("dispatch-router v1.1-dev")\n}\n'
            ),
        },
        "feature_branch": None,
        "issues": [
            {
                "title": "Respect driver HOS rest window constraints on overnight routes",
                "body": "Long-haul dispatch plans should insert mandatory rest stops after 11 driving hours.",
                "author": "benjamin-adler",
                "assignees": ["arjun-mehta"],
                "labels": ["enhancement", "help wanted"],
                "state": "open",
                "milestone": 2,
                "comments": [],
            },
        ],
    },
    {
        "name": "compliance-docs",
        "description": "Internal SOC 2, PCAOB, and security compliance policies and audit runbooks",
        "private": True,
        "language": "Markdown",
        "topics": ["compliance", "soc2", "security", "internal"],
        "stars": 5,
        "forks": 0,
        "members": [
            "arjun-mehta",
            "sarah-johansson",
            "eleanor-whitfield",
            "kwame-asante",
            "daniel-kowalski",
        ],
        "files": {
            "README.md": (
                "# Compliance Documentation (Confidential)\n\n"
                "Restricted repository containing Halcyon Advisory Group SOC 2 Type II controls, "
                "incident response playbooks, and PCAOB audit checklists.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "compliance-docs-linter"\nversion = "1.0.0"\n'
                'description = "Policy markdown verification"\n'
            ),
            ".github/workflows/ci.yml": CI_WORKFLOW_YAML,
            "policies/access-control.md": (
                "# Access Control Policy\n\n"
                "1. All production repositories require MFA and signed commits.\n"
                "2. Quarterly access reviews are led by the Security Analyst and Director of Technology.\n"
            ),
        },
        "develop_patch": {
            "policies/access-control.md": (
                "# Access Control Policy\n\n"
                "1. All production repositories require MFA and signed commits.\n"
                "2. Quarterly access reviews are led by the Security Analyst and Director of Technology.\n"
                "3. Privileged tokens expire after 90 days.\n"
            ),
        },
        "feature_branch": None,
        "issues": [
            {
                "title": "Complete Q4 SOC 2 access review attestation",
                "body": "Verify private repository memberships against active IT and Audit personnel.",
                "author": "kwame-asante",
                "assignees": ["arjun-mehta", "daniel-kowalski"],
                "labels": ["security", "priority: high"],
                "state": "open",
                "milestone": 2,
                "comments": [
                    ("arjun-mehta", "Started audit of GitHub org admins and private repo collaborators."),
                ],
            },
        ],
    },
]


def seed(ctx: ProviderContext) -> None:
    world = ctx.world
    anchor = world.anchor
    created_base = anchor - timedelta(days=365)

    # 1. Organization
    org_id = 500001
    org_record: Record = {
        "id": c.ORG_LOGIN,
        "gh_id": org_id,
        "node_id": c.node_id("012:Organization", org_id),
        "login": c.ORG_LOGIN,
        "name": world.org.name,
        "description": f"{world.org.industry} — engineering and advisory repositories.",
        "blog": world.org.website,
        "location": f"{world.org.address.city}, {world.org.address.state}",
        "email": f"tech@{world.org.domain}",
        "created_at": isoformat_z(created_base),
        "updated_at": isoformat_z(anchor - timedelta(days=2)),
    }
    ctx.store["orgs"].put(org_record)

    # 2. Users from active_employees
    offices = {o.id: o for o in world.offices}
    org_admin_ids = {"p001", "p035", "p036"}
    for idx, person in enumerate(world.active_employees, start=1):
        login = c.login_for_username(person.username)
        numeric_id = 100000 + int(person.id[1:]) if person.id[1:].isdigit() else 100000 + idx
        office = offices.get(person.office_id or "")
        location = f"{office.address.city}, {office.address.state}" if office else "Toronto, ON"
        is_admin = person.is_admin or person.id in org_admin_ids
        ctx.store["users"].put(
            {
                "id": login,
                "gh_id": numeric_id,
                "node_id": c.node_id("04:User", numeric_id),
                "login": login,
                "name": person.display_name,
                "email": person.email,
                "company": f"@{c.ORG_LOGIN}",
                "blog": world.org.website,
                "location": location,
                "bio": person.job_title,
                "type": "User",
                "followers": 3 + (idx % 12),
                "following": 4 + (idx % 9),
                "created_at": isoformat_z(created_base + timedelta(days=idx)),
                "updated_at": isoformat_z(anchor - timedelta(days=idx % 14)),
                "_person_id": person.id,
                "_org_role": "admin" if is_admin else "member",
            }
        )

    arjun = ctx.store["users"].get("arjun-mehta")
    assert arjun is not None

    # Initialize deterministic monotonic sequences
    ctx.store.meta.update(
        {
            "rate_limit_used": 0,
            "next_repo_id": 200000,
            "next_issue_id": 300000,
            "next_comment_id": 400000,
            "next_label_id": 500000,
            "next_milestone_id": 600000,
            "next_pr_id": 700000,
            "next_review_id": 800000,
            "next_workflow_id": 900000,
            "next_run_id": 1000000,
            "next_release_id": 1100000,
            "next_hook_id": 1200000,
        }
    )

    # 3. Repositories, git commits, branches, labels, milestones, issues, PRs, Actions, Releases
    for r_idx, spec in enumerate(REPO_SPECS, start=1):
        repo_gh_id = c.next_seq(ctx, "next_repo_id")
        repo_name = spec["name"]
        repo_key = f"{c.ORG_LOGIN}/{repo_name}"
        repo_created = anchor - timedelta(days=180 - r_idx * 10)
        repo_pushed = anchor - timedelta(days=r_idx)

        repo_record: Record = {
            "id": repo_key,
            "gh_id": repo_gh_id,
            "node_id": c.node_id("010:Repository", repo_gh_id),
            "name": repo_name,
            "owner_login": c.ORG_LOGIN,
            "owner_type": "Organization",
            "private": bool(spec["private"]),
            "description": spec["description"],
            "language": spec["language"],
            "topics": list(spec["topics"]),
            "homepage": world.org.website,
            "default_branch": "main",
            "stargazers_count": spec["stars"],
            "forks_count": spec["forks"],
            "size": 256 + r_idx * 64,
            "has_issues": True,
            "has_projects": True,
            "has_wiki": True,
            "archived": False,
            "created_at": isoformat_z(repo_created),
            "updated_at": isoformat_z(repo_pushed),
            "pushed_at": isoformat_z(repo_pushed),
            "branches": {},
            "protected_branches": ["main"],
            "members": list(spec.get("members", [])),
            "next_number": 0,
            "next_milestone_number": 0,
            "next_run_number": 0,
        }
        ctx.store["repos"].put(repo_record)

        # Initial commit on main (README + pyproject)
        base_tree: dict[str, str] = {}
        files: dict[str, str] = spec["files"]
        initial_paths = [p for p in ("README.md", "pyproject.toml") if p in files]
        for path in initial_paths:
            sha, _ = c.put_blob(ctx, files[path].encode("utf-8"))
            base_tree[path] = sha
        c1 = c.create_commit(
            ctx,
            repo_record,
            tree=base_tree,
            parents=[],
            author=arjun,
            message=f"chore: initialize {repo_name} repository",
            timestamp=isoformat_z(repo_created),
        )

        # Second commit on main (remaining source & workflow files)
        full_main_tree = dict(base_tree)
        for path, content in files.items():
            if path not in full_main_tree:
                sha, _ = c.put_blob(ctx, content.encode("utf-8"))
                full_main_tree[path] = sha
        committer_2 = ctx.store["users"].get("isabella-rossi") or arjun
        c2 = c.create_commit(
            ctx,
            repo_record,
            tree=full_main_tree,
            parents=[c1["sha"]],
            author=committer_2,
            message=f"feat: add core {repo_name} implementation and CI workflow",
            timestamp=isoformat_z(repo_created + timedelta(days=14)),
        )
        repo_record["branches"]["main"] = c2["sha"]

        # Develop branch commit
        dev_tree = dict(full_main_tree)
        for path, content in spec["develop_patch"].items():
            sha, _ = c.put_blob(ctx, content.encode("utf-8"))
            dev_tree[path] = sha
        c_dev = c.create_commit(
            ctx,
            repo_record,
            tree=dev_tree,
            parents=[c2["sha"]],
            author=arjun,
            message=f"chore: prepare {repo_name} v1.1 development defaults",
            timestamp=isoformat_z(anchor - timedelta(days=7 + r_idx)),
        )
        repo_record["branches"]["develop"] = c_dev["sha"]

        # Labels
        for name, color, desc, is_default in DEFAULT_LABELS:
            lid = c.next_seq(ctx, "next_label_id")
            ctx.store["labels"].put(
                {
                    "id": f"{repo_key}:{name.lower()}",
                    "repo_id": repo_key,
                    "gh_id": lid,
                    "node_id": c.node_id("05:Label", lid),
                    "name": name,
                    "color": color,
                    "description": desc,
                    "default": is_default,
                }
            )

        # Milestones
        for ms_title, ms_state, ms_desc, due_offset in (
            ("v1.0.0", "closed", "Initial production release", -30),
            ("v1.1.0", "open", "Q4 reliability and API improvements", 30),
        ):
            repo_record["next_milestone_number"] += 1
            ms_num = repo_record["next_milestone_number"]
            ms_id = c.next_seq(ctx, "next_milestone_id")
            ctx.store["milestones"].put(
                {
                    "id": f"{repo_key}:{ms_num}",
                    "repo_id": repo_key,
                    "gh_id": ms_id,
                    "node_id": c.node_id("09:Milestone", ms_id),
                    "number": ms_num,
                    "title": ms_title,
                    "state": ms_state,
                    "description": ms_desc,
                    "creator_login": arjun["login"],
                    "created_at": isoformat_z(repo_created + timedelta(days=5)),
                    "updated_at": isoformat_z(anchor - timedelta(days=5)),
                    "closed_at": isoformat_z(anchor - timedelta(days=25)) if ms_state == "closed" else None,
                    "due_on": isoformat_z(anchor + timedelta(days=due_offset)),
                }
            )

        # Seeded Issues & Comments
        for i_idx, issue_spec in enumerate(spec["issues"], start=1):
            repo_record["next_number"] += 1
            num = repo_record["next_number"]
            issue_gh_id = c.next_seq(ctx, "next_issue_id")
            created_ts = isoformat_z(anchor - timedelta(days=20 - i_idx * 3))
            closed_ts = isoformat_z(anchor - timedelta(days=10)) if issue_spec["state"] == "closed" else None
            ctx.store["issues"].put(
                {
                    "id": f"{repo_key}:{num}",
                    "repo_id": repo_key,
                    "gh_id": issue_gh_id,
                    "node_id": c.node_id("05:Issue", issue_gh_id),
                    "number": num,
                    "title": issue_spec["title"],
                    "body": issue_spec["body"],
                    "state": issue_spec["state"],
                    "state_reason": "completed" if issue_spec["state"] == "closed" else None,
                    "user_login": issue_spec["author"],
                    "assignee_logins": list(issue_spec["assignees"]),
                    "labels": list(issue_spec["labels"]),
                    "milestone_number": issue_spec.get("milestone"),
                    "created_at": created_ts,
                    "updated_at": closed_ts or created_ts,
                    "closed_at": closed_ts,
                }
            )
            for c_idx, (c_author, c_body) in enumerate(issue_spec["comments"], start=1):
                cid = c.next_seq(ctx, "next_comment_id")
                c_ts = isoformat_z(anchor - timedelta(days=15 - c_idx))
                ctx.store["comments"].put(
                    {
                        "id": str(cid),
                        "gh_id": cid,
                        "node_id": c.node_id("012:IssueComment", cid),
                        "repo_id": repo_key,
                        "issue_number": num,
                        "user_login": c_author,
                        "body": c_body,
                        "created_at": c_ts,
                        "updated_at": c_ts,
                    }
                )

        # Seeded Feature Branch, Pull Request & Review
        feat = spec.get("feature_branch")
        if feat is not None:
            feat_author = ctx.store["users"].get(feat["author"]) or arjun
            feat_tree = dict(full_main_tree)
            for path, content in feat["files"].items():
                sha, _ = c.put_blob(ctx, content.encode("utf-8"))
                feat_tree[path] = sha
            c_feat = c.create_commit(
                ctx,
                repo_record,
                tree=feat_tree,
                parents=[c2["sha"]],
                author=feat_author,
                message=feat["message"],
                timestamp=isoformat_z(anchor - timedelta(days=3)),
            )
            repo_record["branches"][feat["name"]] = c_feat["sha"]

            repo_record["next_number"] += 1
            pr_num = repo_record["next_number"]
            pr_gh_id = c.next_seq(ctx, "next_pr_id")
            pr_created = isoformat_z(anchor - timedelta(days=2))
            ctx.store["pulls"].put(
                {
                    "id": f"{repo_key}:{pr_num}",
                    "repo_id": repo_key,
                    "gh_id": pr_gh_id,
                    "node_id": c.node_id("011:PullRequest", pr_gh_id),
                    "number": pr_num,
                    "title": feat["pr_title"],
                    "body": feat["pr_body"],
                    "state": "open",
                    "draft": False,
                    "user_login": feat_author["login"],
                    "assignee_logins": [feat_author["login"]],
                    "labels": ["enhancement"],
                    "head_ref": feat["name"],
                    "head_sha": c_feat["sha"],
                    "base_ref": "main",
                    "base_sha": c2["sha"],
                    "merge_base_sha": c2["sha"],
                    "merged": False,
                    "merged_at": None,
                    "merged_by_login": None,
                    "merge_commit_sha": None,
                    "frozen_files": None,
                    "created_at": pr_created,
                    "updated_at": pr_created,
                    "closed_at": None,
                }
            )
            rev_id = c.next_seq(ctx, "next_review_id")
            ctx.store["reviews"].put(
                {
                    "id": str(rev_id),
                    "gh_id": rev_id,
                    "node_id": c.node_id("017:PullRequestReview", rev_id),
                    "repo_id": repo_key,
                    "pull_number": pr_num,
                    "user_login": feat["reviewer"],
                    "body": "Looks clean — ready to merge once CI is green.",
                    "state": "APPROVED",
                    "commit_id": c_feat["sha"],
                    "submitted_at": isoformat_z(anchor - timedelta(days=1)),
                }
            )

        # Actions Workflows & Runs
        wf_specs = [("CI", ".github/workflows/ci.yml")]
        if ".github/workflows/release.yml" in files:
            wf_specs.append(("Release", ".github/workflows/release.yml"))
        for wf_name, wf_path in wf_specs:
            wf_id = c.next_seq(ctx, "next_workflow_id")
            ctx.store["workflows"].put(
                {
                    "id": str(wf_id),
                    "gh_id": wf_id,
                    "node_id": c.node_id("08:Workflow", wf_id),
                    "repo_id": repo_key,
                    "name": wf_name,
                    "path": wf_path,
                    "state": "active",
                    "created_at": isoformat_z(repo_created + timedelta(days=14)),
                    "updated_at": isoformat_z(repo_pushed),
                }
            )
            if wf_name == "CI":
                repo_record["next_run_number"] += 1
                run_id = c.next_seq(ctx, "next_run_id")
                run_ts = isoformat_z(anchor - timedelta(days=1, hours=r_idx))
                ctx.store["workflow_runs"].put(
                    {
                        "id": str(run_id),
                        "gh_id": run_id,
                        "node_id": c.node_id("011:WorkflowRun", run_id),
                        "repo_id": repo_key,
                        "workflow_id": wf_id,
                        "name": wf_name,
                        "path": wf_path,
                        "display_title": c2["message"],
                        "run_number": repo_record["next_run_number"],
                        "event": "push",
                        "status": "completed",
                        "conclusion": "success",
                        "head_branch": "main",
                        "head_sha": c2["sha"],
                        "actor_login": arjun["login"],
                        "created_at": run_ts,
                        "updated_at": run_ts,
                        "run_started_at": run_ts,
                        "inputs": {},
                    }
                )

        # Releases (seed v1.0.0 on public repos)
        if not spec["private"]:
            rel_id = c.next_seq(ctx, "next_release_id")
            rel_ts = isoformat_z(anchor - timedelta(days=25 - r_idx))
            ctx.store["releases"].put(
                {
                    "id": str(rel_id),
                    "gh_id": rel_id,
                    "node_id": c.node_id("07:Release", rel_id),
                    "repo_id": repo_key,
                    "tag_name": "v1.0.0",
                    "target_commitish": "main",
                    "name": f"{repo_name} v1.0.0",
                    "body": f"Initial stable release of {repo_name}.",
                    "draft": False,
                    "prerelease": False,
                    "author_login": arjun["login"],
                    "created_at": rel_ts,
                    "published_at": rel_ts,
                }
            )
