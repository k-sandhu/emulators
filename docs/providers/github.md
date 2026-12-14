# GitHub REST API v3

Provider `github` emulates the GitHub REST API v3 (`api.github.com`), OAuth 2.0 web endpoints (`github.com`), and release upload URLs (`uploads.github.com`) via the emulator transport, gateway prefix `/github`, or dedicated port `44157`.

## Hosts & Headers

| Host | Role |
|---|---|
| `api.github.com` | REST API v3 endpoints |
| `github.com` | OAuth 2.0 (`/login/oauth/authorize`, `/login/oauth/access_token`) and HTML links |
| `uploads.github.com` | Release asset `upload_url` templates |

All REST API responses include:

* `X-GitHub-Api-Version: 2022-11-28`
* `X-RateLimit-Limit: 5000`, `X-RateLimit-Remaining`, `X-RateLimit-Used`, `X-RateLimit-Reset`, `X-RateLimit-Resource`
* `Link` pagination headers (`rel="next"`, `rel="last"`, `rel="prev"`, `rel="first"`) built from `external_base(request)` when results span multiple pages
* GitHub error envelopes: `{"message": "...", "documentation_url": "https://docs.github.com/rest", "status": "<http_status>"}`

## Authentication & Test Credentials

| Method | Usage | Identity |
|---|---|---|
| Personal Access Token (PAT) | `Authorization: Bearer ghp_halcyon_local` or `Authorization: token ghp_halcyon_local` (override with `EMULATORS_GITHUB_TOKEN`) | `arjun-mehta` (`p035`, org admin) |
| OAuth 2.0 | `GET https://github.com/login/oauth/authorize` (pass `login_hint=<login\|email\|person_id>` or use the account picker, PKCE supported) → `POST https://github.com/login/oauth/access_token` | Delegated employee (`gho_...` token) |
| Control plane token mint | `POST /_emulator/tokens` with `{"user": "p018"}` (accepts world person ID, email, or GitHub login) | Delegated employee (`gho_...` token) |

Missing auth on `/user`, `/user/repos`, and write routes returns `401 Requires authentication`. Invalid or expired tokens always return `401 Bad credentials`. Private repositories return `404 Not Found` to delegated users who are neither org admins nor explicit repository members, and are omitted from org/user repo listings and search results for unauthorized callers.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `/login/oauth/authorize` | Account picker HTML or 302 redirect with `code` (PKCE S256/plain supported) |
| POST | `/login/oauth/access_token` | Exchanges `code` (or `refresh_token`); returns JSON with `Accept: application/json` or form-encoded by default |
| GET | `/user` | Authenticated user profile (`arjun-mehta` for PAT, delegated user for OAuth/minted tokens) |
| GET | `/users/{username}` | Public user profile for any seeded employee |
| GET | `/users/{username}/repos` | Visible repositories owned by `{username}` |
| GET | `/orgs/{org}` | Organization metadata (`halcyonadvisory`) |
| GET, POST | `/orgs/{org}/repos` | List visible org repos (`type`, `sort`, `direction`, pagination) or create a new org repo (`201`) |
| GET | `/orgs/{org}/members` | Paginated org members (`role=all\|admin\|member`) |
| GET, POST | `/user/repos` | List repos accessible to the caller or create a user-owned repo (`201`) |
| GET, PATCH, DELETE | `/repos/{owner}/{repo}` | Read, update metadata/topics/default branch, or delete (`204`) a repository |
| GET | `/repos/{owner}/{repo}/contents` | List root directory entries for `?ref=` |
| GET, PUT, DELETE | `/repos/{owner}/{repo}/contents/{path}` | Read directory/file (base64 + real git blob SHA-1), create (`201`), update (`200`), or delete (`200`) with `sha` optimistic concurrency (`409 Conflict` if stale) |
| GET | `/repos/{owner}/{repo}/branches` | List branches with tip commit SHA and protection status |
| GET | `/repos/{owner}/{repo}/branches/{branch}` | Detailed branch info with full tip commit |
| GET | `/repos/{owner}/{repo}/git/ref/heads/{branch}` | Branch git ref object |
| POST | `/repos/{owner}/{repo}/git/refs` | Create a new branch (`ref: "refs/heads/<name>"`, `sha`) |
| PATCH, DELETE | `/repos/{owner}/{repo}/git/refs/heads/{branch}` | Update or delete a non-default branch ref |
| GET | `/repos/{owner}/{repo}/commits` | Commit history walked from `?sha=` with `author`, `path`, `since`, `until` filters |
| GET | `/repos/{owner}/{repo}/commits/{sha}` | Commit details with `stats` and changed `files` diffs |
| GET, POST | `/repos/{owner}/{repo}/issues` | List issues and PRs (`state`, `labels`, `assignee`, `creator`, `milestone`, `sort`, `direction`) or open an issue (`201`) |
| GET, PATCH | `/repos/{owner}/{repo}/issues/{issue_number}` | Read or update issue title, body, state, labels, assignees, milestone |
| GET, POST | `/repos/{owner}/{repo}/issues/{issue_number}/comments` | List or create issue/PR comments (`201`) |
| GET, POST | `/repos/{owner}/{repo}/labels` | List or create repository labels (`201`; case-insensitive uniqueness) |
| GET, POST | `/repos/{owner}/{repo}/milestones` | List or create milestones (`201`) |
| GET, POST | `/repos/{owner}/{repo}/pulls` | List or open pull requests (`201`) between existing branches |
| GET, PATCH | `/repos/{owner}/{repo}/pulls/{pull_number}` | Read or update a pull request |
| GET | `/repos/{owner}/{repo}/pulls/{pull_number}/files` | Unified diffs (`additions`, `deletions`, `changes`, `patch`) for PR files |
| GET, POST | `/repos/{owner}/{repo}/pulls/{pull_number}/reviews` | List or submit reviews (`APPROVE`, `REQUEST_CHANGES`, `COMMENT`, or `PENDING`) |
| PUT | `/repos/{owner}/{repo}/pulls/{pull_number}/merge` | Merge PR (`merge`, `squash`, or `rebase`) into base branch, set `merged=true`, emit `pull_request` + `push` webhooks (`409` on stale SHA or conflict, `405` if already merged/closed) |
| GET | `/repos/{owner}/{repo}/actions/workflows` | List repository workflows |
| POST | `/repos/{owner}/{repo}/actions/workflows/{id}/dispatches` | Trigger a `workflow_dispatch` run (`204`; `{id}` accepts numeric ID or filename e.g. `ci.yml`) |
| GET | `/repos/{owner}/{repo}/actions/runs` | List workflow runs (`actor`, `branch`, `event`, `status`) |
| GET, POST | `/repos/{owner}/{repo}/releases` | List or create releases (`201`), plus `GET .../releases/latest` and `GET .../releases/tags/{tag}` |
| GET | `/search/repositories` | Search visible repos (`org:`, `user:`, `language:`, `is:private\|public`, `topic:`, free text) |
| GET | `/search/issues` | Search visible issues/PRs (`repo:`, `org:`, `is:issue\|pr\|open\|closed\|merged`, `label:`, `author:`, `assignee:`) |
| GET | `/search/code` | Search default-branch file paths and UTF-8 contents across visible repos (`repo:`, `org:`, `filename:`, `path:`, `extension:`) |
| GET, POST, DELETE | `/repos/{owner}/{repo}/hooks` | Manage repository webhooks (masked secrets in responses); `POST .../hooks/{id}/pings` delivers a `ping` event |

## Seeded Data

Seeded deterministically from `ctx.world` (Halcyon Advisory Group):

* **Organization**: `halcyonadvisory` (`Halcyon Advisory Group`, `tech@halcyonadvisory.example`)
* **Users**: All 45 active employees with `login = person.username.replace(".", "-")`, e.g.:
  * `arjun-mehta` (`p035`, `arjun.mehta@halcyonadvisory.example`, org admin, default PAT user)
  * `sarah-johansson` (`p036`, org admin)
  * `eleanor-whitfield` (`p001`, org admin)
  * `maya-chen` (`p018`, `maya.chen@halcyonadvisory.example`, org member — no access to `compliance-docs`)
  * `kwame-asante` (`p037`, org member with explicit access to `compliance-docs`)
* **Repositories** (under `halcyonadvisory`, each with `main` and `develop` branches, commits, `README.md`, `pyproject.toml`, `.github/workflows/ci.yml`, 8 labels, 2 milestones, issues, and Actions runs):
  * `halcyon-platform` (public, Python) — open PR `#4` on `feat/rate-limit-metrics`, `CI` & `Release` workflows, `v1.0.0` release
  * `clinical-lis-bridge` (public, Python) — open PR `#2` on `fix/hl7-retry-backoff`, `v1.0.0` release
  * `wms-fulfillment-sync` (public, TypeScript) — `v1.0.0` release
  * `dispatch-router` (public, Go) — `v1.0.0` release
  * `compliance-docs` (private, Markdown) — restricted to org admins plus `kwame-asante` and `daniel-kowalski`

## Webhooks & Signature Scheme

Repository webhooks created via `POST /repos/{owner}/{repo}/hooks` are delivered through `ctx.webhooks.deliver(...)` for matching events (`push`, `issues`, `issue_comment`, `pull_request`, `pull_request_review`, `workflow_run`, `release`, `ping`, or wildcard `*`).

Headers sent on every delivery:

* `X-GitHub-Event`: event name
* `X-GitHub-Delivery`: UUID v4 delivery identifier
* `X-GitHub-Hook-ID`: numeric hook ID
* `X-Hub-Signature-256`: `sha256=<lowercase HMAC-SHA256 hex digest of exact UTF-8 JSON body keyed with the hook secret>` (when a secret is configured)

## Simulator Actions

* `POST /_emulator/actions/push_commit` — push file additions/modifications/deletions (`{"repo": "halcyonadvisory/halcyon-platform", "branch": "main", "author": "maya-chen", "message": "...", "files": {"path": "text"}}`, `null` value deletes a file), update branch HEAD and open PRs, and emit a signed `push` webhook.
* `POST /_emulator/actions/complete_workflow_run` — transition a workflow run (`{"run_id": 1000006, "conclusion": "success"}`) to `completed` and emit a signed `workflow_run` webhook.
* `POST /_emulator/tokens` (`mint_token`) — mint a `gho_...` delegated or app-only token without an OAuth redirect.

## Known Gaps

* No GraphQL API (`/graphql`), Git Smart HTTP clone/push protocol, or GitHub App JWT installation token exchange.
* No binary release asset uploads on `uploads.github.com`, commit statuses/check runs, PR inline line comments, teams API, or fine-grained PAT scope enforcement beyond private repository membership.
* Primary limits are enforced [per user or IP and resource](../howto/rate-limits.md). Secondary limits and installation scaling are outside this model.
