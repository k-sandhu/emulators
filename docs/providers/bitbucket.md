# Bitbucket Cloud REST API 2.0

Provider `bitbucket` emulates the Bitbucket Cloud REST API 2.0 (`api.bitbucket.org`) and OAuth 2.0 web endpoints (`bitbucket.org`) via the emulator transport, gateway prefix `/bitbucket`, or dedicated port `44163`.

## Hosts & Wire Format

| Host | Role |
|---|---|
| `api.bitbucket.org` | REST API 2.0 (`/2.0/...`) |
| `bitbucket.org` | OAuth 2.0 (`/site/oauth2/authorize`, `/site/oauth2/access_token`) and web HTML links |

All API responses follow Bitbucket Cloud REST API 2.0 conventions:

* Error envelope: `{"type": "error", "error": {"message": "..."}}`
* Pagination envelope: `{"pagelen": N, "page": P, "size": total, "values": [...], "next": "...", "previous": "..."}` with `next`/`previous` built from `external_base(request)`
* Brace-wrapped UUIDs (`{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}`) and UTC ISO-8601 timestamps (`+00:00`)

## Authentication & Test Credentials

| Method | Usage | Identity |
|---|---|---|
| HTTP Basic App Password | `Authorization: Basic base64("<username>:bb_app_local")` (default `arjun.mehta:bb_app_local`; any active employee username works; override password via `EMULATORS_BITBUCKET_APP_PASSWORD`) | Matching active employee |
| OAuth 2.0 + PKCE | `GET https://bitbucket.org/site/oauth2/authorize` (pass `login_hint=<username\|email\|person_id>` or use the account picker; PKCE S256/plain supported) → `POST https://bitbucket.org/site/oauth2/access_token` (`authorization_code`, `refresh_token`, `client_credentials`) | Delegated employee (`bb_oauth_...`) |
| Control plane token mint | `POST /_emulator/tokens` with `{"user": "maya.chen"}` (accepts username, email, person ID, or UUID) | Delegated employee (`bb_oauth_...`) |

Missing, invalid, or expired credentials on `GET /2.0/user`, workspace membership/permission endpoints, and write endpoints return `401`.

### Workspace Groups & Repository ACLs (Fail-Closed)

Private repositories enforce fail-closed access control:

* Visible only to workspace admins (`is_admin`), explicitly granted users (`read`/`write`/`admin`), or members of authorized workspace groups (`read`/`write`/`admin`).
* Unauthorized or unauthenticated callers receive `403` on direct repository, branch, commit, source, pull request, issue, and comment endpoints, and private repositories are omitted from repository listings and workspace permission reports.
* Write operations require `write` or `admin` permission; webhook management requires `admin`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `/site/oauth2/authorize` | Account picker HTML or `302` redirect with `code` (PKCE S256/plain supported) |
| POST | `/site/oauth2/access_token` | Exchanges `authorization_code`, `refresh_token`, or `client_credentials` (HTTP Basic or form/JSON client credentials) |
| GET | `/2.0/user` | Authenticated user profile (`401` on missing/invalid auth) |
| GET | `/2.0/users/{selected_user}` | User profile lookup by username, UUID, email, or account ID |
| GET | `/2.0/workspaces` | Paginated workspaces accessible to caller (`role` filter supported) |
| GET | `/2.0/workspaces/{workspace}` | Workspace details (`halcyonadvisory`) |
| GET | `/2.0/workspaces/{workspace}/members` | Paginated workspace memberships with workspace `groups` |
| GET | `/2.0/workspaces/{workspace}/permissions/repositories` | Paginated effective repository permissions (fail-closed for non-admins; `q` filter supported) |
| GET, POST | `/2.0/repositories/{workspace}` | List visible repositories (`q`, `role`, `sort`, pagination) or create a repository (`201`) |
| GET, POST | `/2.0/repositories/{workspace}/{repo_slug}` | Read repository metadata (`403`/`404` on ACL denial/missing) or create by slug (`201`) |
| GET | `/2.0/repositories/{workspace}/{repo_slug}/refs/branches` | Paginated branch list with tip commits |
| GET | `/2.0/repositories/{workspace}/{repo_slug}/commits` | Paginated commit history (`include`, `exclude`, `path`, plus `/commits/{revision}`) |
| GET | `/2.0/repositories/{workspace}/{repo_slug}/src` | Paginated root directory listing at default branch (or `?at=`) |
| GET | `/2.0/repositories/{workspace}/{repo_slug}/src/{commit}/{path}` | Raw file bytes for files (or metadata JSON with `?format=meta`), OR paginated directory listing JSON for directories |
| GET, POST | `/2.0/repositories/{workspace}/{repo_slug}/pullrequests` | List pull requests (defaults to `state=OPEN`; supports `ALL`/comma-separated states) or create PR (`201`) |
| GET, PUT | `/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}` | Read or update PR title, description, destination, reviewers, or state |
| POST | `/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}/merge` | Merge an open PR (`merge_commit`, `squash`, `fast_forward`), advance destination branch, emit `pullrequest:fulfilled` and `repo:push` webhooks |
| GET, POST | `/2.0/repositories/{workspace}/{repo_slug}/pullrequests/{pr_id}/comments` | List or create PR comments (`201`) |
| GET, POST | `/2.0/repositories/{workspace}/{repo_slug}/issues` | List issues (`state`, `kind`, `priority`, `q`) or create an issue (`201`) |
| GET, PUT | `/2.0/repositories/{workspace}/{repo_slug}/issues/{issue_id}` | Read or update issue fields |
| GET, POST | `/2.0/repositories/{workspace}/{repo_slug}/issues/{issue_id}/comments` | List or create issue comments (`201`) |
| GET, POST, DELETE | `/2.0/repositories/{workspace}/{repo_slug}/hooks` | Manage repository webhooks (`DELETE .../hooks/{hook_uid}` returns `204`) |

## Seeded Data

Deterministically seeded from `ctx.world` (*Halcyon Advisory Group*):

* **Workspace**: `halcyonadvisory` (`Halcyon Advisory Group`)
* **Users**: All 45 active employees using `person.username` (e.g. `arjun.mehta`, `sarah.johansson`, `kwame.asante`, `isabella.rossi`, `daniel.kowalski`, `sofia.alvarez`, `maya.chen`)
* **Workspace Groups**:
  * `administrators` (`admin`): `arjun.mehta` (`p035`), `sarah.johansson` (`p036`)
  * `engineering` (`write`): Technology (`it`) department employees
  * `operations` (`read`): Finance, Advisory, People, Executive, Growth, and Tax department employees
  * `compliance-restricted` (`write`): `kwame.asante` (`p037`), `daniel.kowalski` (`p004`)
* **Repositories** (each seeded with `main` and `develop` branches, commits, source files, issues, and comments):
  * `platform` (public, Python) — open PR `#1` on `feat/audit-export-cursor`, 2 issues
  * `clinical-lis` (public, Python) — open PR `#1` on `fix/fhir-retry-backoff`, 1 issue
  * `wms-sync` (public, TypeScript) — 1 issue
  * `dispatch-router` (public, Go) — 1 resolved issue
  * `compliance-vault` (private, Markdown) — restricted to `administrators` (`admin`), `compliance-restricted` (`write`), and explicit user `sofia.alvarez` (`read`); open PR `#1` on `sec/q4-evidence-update`, 1 issue

## Webhooks & Signature Scheme

Repository webhooks created via `POST /2.0/repositories/{workspace}/{repo_slug}/hooks` are delivered through `ctx.webhooks.deliver(...)` for subscribed events (`repo:push`, `pullrequest:created`, `pullrequest:updated`, `pullrequest:rejected`, `pullrequest:fulfilled`, `pullrequest:comment_created`, `issue:created`, `issue:updated`, `issue:comment_created`, or wildcard `*`).

Headers sent on every delivery:

* `X-Event-Key`: Bitbucket event key (e.g. `pullrequest:fulfilled`, `repo:push`)
* `X-Hook-UUID`: Webhook subscription UUID
* `X-Request-UUID`: Unique delivery UUID
* `X-Attempt-Number`: Delivery attempt count
* `User-Agent`: `Bitbucket-Webhooks/2.0`
* `X-Hub-Signature`: `sha256=<lowercase HMAC-SHA256 hex digest of UTF-8 JSON body keyed with hook secret>` (when a secret is configured)

## Simulator Actions

* `POST /_emulator/tokens` (`mint_token`) — mint a `bb_oauth_...` delegated or app-only Bearer token.
* `POST /_emulator/actions/push_commit` — push file updates/deletions to a branch (`{"repo": "halcyonadvisory/platform", "branch": "main", "author": "arjun.mehta", "message": "...", "files": {"path": "content"}}`) and emit a signed `repo:push` webhook.

## Native MCP Server

Exposed at `/_emulator/mcp` (`src/emulators/mcp/servers/bitbucket.py`, `matches_official=False`, `official_status="custom-full"`):

* **Tools (10)**: `get_me`, `list_workspaces`, `list_repositories`, `get_source`, `list_branches`, `list_commits`, `list_pull_requests`, `create_pull_request`, `list_issues`, `create_issue`
* **Resources (1)**: `emulators://bitbucket/workspace/halcyonadvisory`
* **Prompts (1)**: `review_pull_request`

## Known Gaps

* No Bitbucket Pipelines execution API, Git Smart HTTP clone/push protocol, deployment environments, branch restrictions API, or pull request diff/approve/decline convenience sub-endpoints (PR state transitions are supported via `PUT .../pullrequests/{pr_id}` and `POST .../merge`).
* No `POST /2.0/repositories/{workspace}/{repo_slug}/src` multipart file-commit endpoint (use the `/_emulator/actions/push_commit` simulator action to add or edit files).
* Workspace-level group management endpoints (`1.0/groups`) are not exposed; group membership is reflected in `GET /2.0/workspaces/{workspace}/members` and enforced across all repository ACL checks.
