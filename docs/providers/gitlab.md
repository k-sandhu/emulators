# GitLab REST API v4

Provider `gitlab` emulates the GitLab REST API v4 (`/api/v4/*`), OAuth 2.0 endpoints (`/oauth/*`), webhooks (`X-Gitlab-Token` / `X-Gitlab-Event`), and a native MCP server (`/_emulator/mcp`) via the emulator transport, gateway prefix `/gitlab`, or dedicated port `44162`.

## Hosts & Headers

| Host | Role |
|---|---|
| `gitlab.com` | REST API v4 (`/api/v4/*`), OAuth 2.0 (`/oauth/*`), and `web_url` links |
| `api.gitlab.com` | Alias host serving the same REST API v4 and OAuth endpoints |

All paginated list endpoints return GitLab pagination headers:

* `X-Page`, `X-Per-Page` (default `20`, max `100`), `X-Total`, `X-Total-Pages`, `X-Next-Page`, `X-Prev-Page`
* `Link` (`rel="next"`, `rel="prev"`, `rel="first"`, `rel="last"`) built from `external_base(request)`

Error responses use the GitLab REST v4 envelope `{"message": "..."}` (and RFC 6749 `{"error": "...", "error_description": "..."}` on `/oauth/*`).

## Authentication & Test Credentials

| Method | Usage | Identity |
|---|---|---|
| Personal Access Token (PAT) | `PRIVATE-TOKEN: glpat_halcyon_local` or `Authorization: Bearer glpat_halcyon_local` (override via `EMULATORS_GITLAB_TOKEN`) | `arjun.mehta` (`p035`, user `135`, admin) |
| OAuth 2.0 + PKCE | `GET https://gitlab.com/oauth/authorize` (`login_hint=<username\|email\|person_id>` or interactive picker, PKCE S256/plain) → `POST https://gitlab.com/oauth/token` (`authorization_code`, `refresh_token`, `client_credentials`) + `POST https://gitlab.com/oauth/revoke` | Delegated employee (`gloas_...` access token, `glrt_...` refresh token) |
| Control plane token mint | `POST /_emulator/tokens` with `{"user": "p018"}` (accepts world person ID, username, email, or numeric user ID) | Delegated employee (`gloas_...` token) |

Missing, revoked, or invalid credentials on authenticated endpoints return `401 {"message": "401 Unauthorized"}`.

## Visibility & Role ACL Model (Fail Closed)

Groups and projects enforce GitLab visibilities (`public`, `internal`, `private`) and standard numeric access levels (`10` Guest, `20` Reporter, `30` Developer, `40` Maintainer, `50` Owner), inheriting the highest level from parent groups:

* **`public`**: readable by anyone (including unauthenticated callers).
* **`internal`**: readable by any authenticated user; hidden (`404`) from unauthenticated callers.
* **`private`**: strictly fail-closed; non-members receive `404` on group/project lookups and every nested endpoint (members, branches, tree, files, raw blobs, commits, issues, MRs, notes, discussions, wikis, hooks) and never see private items in `/api/v4/groups`, `/api/v4/projects`, or `/api/v4/search`.
* **Role enforcement**:
  * `10` (Guest): can view private project metadata and read/create issues & issue notes, but receives `403 Forbidden` on private repository trees/files/commits/branches, merge requests, wikis, and hooks.
  * `20` (Reporter): can read repository code, merge requests, and wikis, and comment on issues/MRs; receives `403 Forbidden` on creating/merging MRs, editing/deleting wikis, or managing hooks.
  * `30` (Developer): can create branches/files, open/update/merge MRs, and create/update/delete wikis.
  * `40` (Maintainer) / `50` (Owner): full project management including webhooks (`/hooks`) and creating subgroups.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `/oauth/authorize` | Account picker HTML or `302` redirect with `code` (PKCE S256/plain) |
| POST | `/oauth/token` | Exchanges `authorization_code`, `refresh_token`, or `client_credentials` |
| POST | `/oauth/revoke` | Revokes an access or refresh token (`200 {}`) |
| GET | `/api/v4/user` | Authenticated user profile (`401` if unauthenticated) |
| GET | `/api/v4/users` | Paginated user directory (`username`, `search`, `active`) |
| GET | `/api/v4/users/{id}` | User profile by numeric ID or username |
| GET, POST | `/api/v4/groups` | List visible groups (`search`, `visibility`, `min_access_level`, `owned`) or create group (`201`) |
| GET | `/api/v4/groups/{id}` | Group details + visible projects (accepts numeric ID or URL-encoded `full_path`) |
| GET | `/api/v4/groups/{id}/members` | Direct group members with `access_level` |
| GET | `/api/v4/groups/{id}/members/all` | Direct + inherited ancestor group members |
| GET | `/api/v4/groups/{id}/projects` | Visible projects in group (`include_subgroups`, `search`, `visibility`) |
| GET, POST | `/api/v4/projects` | List visible projects (`search`, `visibility`, `membership`, `owned`, `min_access_level`) or create project (`201`) |
| GET | `/api/v4/projects/{id}` | Project details (accepts numeric ID or URL-encoded `namespace%2Fpath`) |
| GET | `/api/v4/projects/{id}/members` | Direct project members |
| GET | `/api/v4/projects/{id}/members/all` | Direct + inherited group members (max `access_level`) |
| GET, POST | `/api/v4/projects/{id}/repository/branches` | List branches (`search`) or create branch (`201`, Developer+) |
| GET | `/api/v4/projects/{id}/repository/branches/{branch}` | Single branch detail |
| GET | `/api/v4/projects/{id}/repository/tree` | Repository directory/blob listing (`ref`, `path`, `recursive`) |
| GET, POST, PUT | `/api/v4/projects/{id}/repository/files/{file_path}` | Base64 JSON file metadata (`?ref=`) or create/update file (`Push Hook`) |
| GET | `/api/v4/projects/{id}/repository/files/{file_path}/raw` | Raw file bytes + `X-Gitlab-Blob-Id`, `X-Gitlab-Commit-Id`, `X-Gitlab-Content-Sha256`, `X-Gitlab-Ref`, `X-Gitlab-Size` |
| GET | `/api/v4/projects/{id}/repository/commits` | Commit history walked from `ref_name` (`path`, `author`, `since`, `until`) |
| GET | `/api/v4/projects/{id}/repository/commits/{sha}` | Single commit detail |
| GET, POST | `/api/v4/projects/{id}/issues` | List (`state`, `labels`, `author_username`, `assignee_username`, `search`, `iids[]`) or create (`201`, `Issue Hook`) |
| GET, PUT | `/api/v4/projects/{id}/issues/{iid}` | Read or update issue (`state_event=close\|reopen`, `labels`, `add_labels`, `remove_labels`, `assignee_ids`) |
| GET, POST | `/api/v4/projects/{id}/issues/{iid}/notes` | List or create issue notes (`201`, `Note Hook`) |
| GET, POST | `/api/v4/projects/{id}/issues/{iid}/discussions` | List or start threaded issue discussions (`POST .../discussions/{discussion_id}/notes` to reply) |
| GET, POST | `/api/v4/projects/{id}/merge_requests` | List (`state`, `source_branch`, `target_branch`, `labels`, `search`) or open MR (`201`, Developer+, `Merge Request Hook`) |
| GET, PUT | `/api/v4/projects/{id}/merge_requests/{iid}` | Read or update MR (`state_event=close\|reopen`, `target_branch`, `labels`, `assignee_ids`, `reviewer_ids`) |
| PUT | `/api/v4/projects/{id}/merge_requests/{iid}/merge` | Merge open MR (`sha` check -> `409`, closed/merged -> `405`, optional `squash` & `should_remove_source_branch`, emits `Merge Request Hook` + `Push Hook`) |
| GET, POST | `/api/v4/projects/{id}/merge_requests/{iid}/notes` | List or create MR notes (`201`, `Note Hook`) |
| GET, POST | `/api/v4/projects/{id}/merge_requests/{iid}/discussions` | List or start threaded MR discussions (`POST .../discussions/{discussion_id}/notes` to reply) |
| GET, POST | `/api/v4/projects/{id}/wikis` | List wiki pages (`with_content=true`) or create page (`201`, Developer+, `Wiki Page Hook`) |
| GET, PUT, DELETE | `/api/v4/projects/{id}/wikis/{slug}` | Read, update, or delete (`204`) a wiki page |
| GET, POST, DELETE | `/api/v4/projects/{id}/hooks` | Manage project webhooks (Maintainer+ `40`; `token` is stored for delivery and never echoed back) |
| GET | `/api/v4/search` | Global ACL-filtered search (`scope=projects\|issues\|merge_requests\|blobs&search=...`); also `/api/v4/projects/{id}/search` |

## Seeded Data

Seeded deterministically from `ctx.world` (Halcyon Advisory Group):

* **Users** (`id=101..145`): All 45 active employees (`username = person.username`), including:
  * `arjun.mehta` (`id=135`, `p035`, `arjun.mehta@halcyonadvisory.example`, Owner `50` on `halcyon`, `it`, `compliance-private`)
  * `kwame.asante` (`id=137`, `p037`, Maintainer `40` on `compliance-private`)
  * `daniel.kowalski` (`id=104`, `p004`, Developer `30` on `compliance-private`)
  * `eleanor.whitfield` (`id=101`, `p001`, Reporter `20` on `compliance-private`)
  * `sofia.alvarez` (`id=105`, `p005`, Guest `10` on `compliance-private`)
  * `maya.chen` (`id=118`, `p018`, Developer `30` on `halcyon`, **not** a member of `compliance-private`)
* **Groups**:
  * `halcyon` (`id=10`, `public`) — Halcyon Engineering
  * Department groups (`id=11..18`, `internal`): `exec`, `audit`, `tax`, `advisory`, `finance`, `people`, `it`, `growth`
  * `compliance-private` (`id=19`, `private`) — restricted to `p035`, `p037`, `p004`, `p001`, `p005`
* **Projects** (`id=1001..1006`):
  * `1001` `halcyon/platform` (`public`) — branches `main`, `develop`, `feat/rate-limit-metrics`, 3 issues, 2 MRs, 2 wikis (`home`, `architecture/overview`)
  * `1002` `halcyon/clinical-lis` (`public`) — branches `main`, `fix/hl7-retry`, 2 issues, 1 MR, 2 wikis
  * `1003` `halcyon/wms-sync` (`internal`) — branches `main`, `feat/lot-allocation`, 2 issues, 1 MR, 1 wiki
  * `1004` `halcyon/dispatch` (`internal`) — branches `main`, `develop`, 2 issues, 1 MR, 1 wiki
  * `1005` `compliance-private/audit-vault` (`private`) — branches `main`, `feat/soc2-evidence`, 2 issues, 1 MR, 2 wikis (`home`, `incident-response`)
  * `1006` `it/infra-terraform` (`internal`) — branches `main`, `feat/vpc-endpoints`, 1 issue, 1 MR, 1 wiki

## Webhooks & Headers

Project hooks registered via `POST /api/v4/projects/{id}/hooks` deliver through `ctx.webhooks.deliver(...)` for enabled event flags (`push_events`, `issues_events`, `merge_requests_events`, `note_events`, `wiki_page_events`) with:

* `X-Gitlab-Event`: `Push Hook`, `Issue Hook`, `Merge Request Hook`, `Note Hook`, or `Wiki Page Hook`
* `X-Gitlab-Token`: configured hook secret token (omitted when unset)
* `X-Gitlab-Event-UUID`: event delivery identifier
* `X-Gitlab-Instance`: GitLab instance base URL

## Simulator Actions

* `POST /_emulator/actions/push_commit` — push file additions/modifications/deletions (`{"project": "halcyon/platform", "branch": "main", "author": "p038", "message": "...", "files": {"path": "text"}}`), update open MR head SHAs, and emit `Push Hook`.
* `POST /_emulator/tokens` (`mint_token`) — mint a delegated or app-only `gloas_...` access token.

## Native MCP Server

Available at `GET|POST /_emulator/mcp` (or `https://mcp.gitlab.emulators.local/mcp`), registered in `src/emulators/mcp/servers/gitlab.py` with `matchesOfficial=false` and `officialStatus="custom-full"`. Exposes 12 tools (`get_current_user`, `list_groups`, `list_projects`, `get_project_tree`, `get_file_contents`, `list_issues`, `create_issue`, `list_merge_requests`, `create_merge_request`, `merge_merge_request`, `list_wiki_pages`, `search_gitlab`), 1 custom resource (`gitlab://projects`), and 1 prompt (`review_project_activity`).

## Known Gaps

* No GraphQL API (`/api/graphql`), Git Smart HTTP clone/push protocol, or CI/CD runner pipeline execution jobs.
* No per-token OAuth scope enforcement beyond user identity and project/group ACLs.
* No inline diff line position anchors on MR discussions or binary attachment uploads on wikis/notes.
