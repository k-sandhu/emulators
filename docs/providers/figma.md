# Figma REST API v1

Provider `figma` emulates the Figma REST API v1, OAuth 2.0, Webhooks v2, and an official-matched
native MCP server for the shared Halcyon Advisory Group organisation.

## Hosts & Routing

| Setting | Value |
|---|---|
| Provider name | `figma` |
| Hosts | `api.figma.com`, `www.figma.com` |
| Gateway prefix | `/figma` |
| Dedicated port | `44166` |
| Error envelope | `{"status": <int>, "err": "<message>"}` |

## Authentication & Test Credentials

Three authentication modes are supported, all returning HTTP `403` with
`{"status": 403, "err": "Invalid token"}` when credentials are missing, expired, or invalid:

1. **Personal Access Token (`X-Figma-Token`)**:
   - Default token: `figd_halcyon_local` (authenticates as `p035` Arjun Mehta, Director of Technology, admin).
   - Override via environment variable `EMULATORS_FIGMA_TOKEN`.
2. **OAuth 2.0 (`www.figma.com/oauth` & `api.figma.com/v1/oauth/*`)**:
   - Pre-registered client: `client_id="figma-halcyon-app"`, `client_secret="figma-halcyon-secret"` (lenient mode also auto-registers arbitrary clients).
   - `GET https://www.figma.com/oauth` supports `login_hint=<email|p001|user_id>` for headless redirects and PKCE (`S256` / `plain`); without `login_hint`, serves an HTML account picker.
   - Exchanges authorization codes on `POST /v1/oauth/token` and `POST /api/oauth/token` (HTTP Basic or form/JSON body).
   - Refreshes access tokens on `POST /v1/oauth/refresh` and `POST /api/oauth/refresh`.
3. **Control-plane Bearer tokens (`POST /_emulator/tokens`)**:
   - Mint a user-scoped Bearer token (`figu_...`) for any active Halcyon employee:
     `{"user": "p018"}` or `{"user": "maya.chen@halcyonadvisory.example"}`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| `GET` | `/oauth` | OAuth 2.0 authorize (`www.figma.com`), supports `login_hint` and PKCE (`S256`/`plain`). |
| `POST` | `/v1/oauth/token`, `/api/oauth/token` | Exchange authorization code or refresh token for `figu_` / `figr_` tokens. |
| `POST` | `/v1/oauth/refresh`, `/api/oauth/refresh` | Refresh an OAuth access token from a `figr_` refresh token. |
| `GET` | `/v1/me` | Current user profile (`id`, `handle`, `email`, `img_url`). |
| `GET` | `/v1/teams/{team_id}/projects` | List accessible projects in a team (filtered by project ACL; `403` for non-members). |
| `GET` | `/v1/projects/{project_id}/files` | List accessible files in a project (filtered by file ACL; `403` if unauthorized). |
| `GET` | `/v1/files/{file_key}` | Full design file document tree (`DOCUMENT` → `CANVAS` → `FRAME` → `TEXT`/`COMPONENT`/`VECTOR`), `components`, `styles`. Supports `?depth=`, `?ids=`, `?version=`. |
| `GET` | `/v1/files/{file_key}/nodes` | Targeted node lookup (`?ids=1:2,1:3`, optional `?depth=`). Unknown IDs map to `null`. |
| `GET` | `/v1/files/{file_key}/meta` | File metadata (`folder_name`, `creator`, `last_touched_by`, `link_access`, `url`). |
| `GET` | `/v1/files/{file_key}/thumbnail` | Returns a 1x1 PNG thumbnail image for the file. |
| `GET` | `/v1/images/{file_key}` | Returns image URLs for requested `?ids=...`. |
| `GET` | `/v1/files/{file_key}/comments` | List threaded comments with `client_meta`, `parent_id`, `order_id`, and `resolved_at`. |
| `POST` | `/v1/files/{file_key}/comments` | Post a root comment or reply (`comment_id`) with optional `client_meta`. Dispatches `FILE_COMMENT` webhooks. |
| `DELETE` | `/v1/files/{file_key}/comments/{comment_id}` | Delete a comment (author or admin only; cascades direct replies). |
| `GET` | `/v1/files/{file_key}/versions` | File version history (newest first; supports `page_size`, `before`, `after`). |
| `GET` | `/v2/webhooks` | List webhooks (filtered by `team_id` or accessible teams). |
| `GET` | `/v2/webhooks/{webhook_id}` | Retrieve one webhook subscription. |
| `POST` | `/v2/webhooks` | Register a Webhooks v2 subscription with `passcode`; delivers initial `PING` event if `ACTIVE`. |
| `PUT` | `/v2/webhooks/{webhook_id}` | Update webhook `event_type`, `endpoint`, `passcode`, `status`, or `description`. |
| `DELETE` | `/v2/webhooks/{webhook_id}` | Delete a webhook subscription. |

## Seeded Data & ACL Model

Seeded deterministically from `ctx.world` (45 active Halcyon employees):

- **3 Teams**:
  1. `Halcyon Design Systems` — admins (`p035`, `p036`), `growth`, `it`, `advisory`, and CEO (`p001`).
  2. `Client Portals` — admins, `advisory`, `audit`, `p040`, `p041`, `p001`.
  3. `Executive Confidential` — admins, `exec` (`p001`, `p002`, `p003`), `p018`, `p040`.
- **6 Projects**:
  - `Core UI Foundations`, `Marketing & Brand Kit` (under `Halcyon Design Systems`)
  - `Northwind Logistics Portal`, `Audit & Tax Workspaces` (`view_only: true`) (under `Client Portals`)
  - `Board & Partner Decks` and **restricted** `Executive Brand Redesign` (`member_ids`: admins + `p001` + `p040` only) (under `Executive Confidential`)
- **10 Design Files**:
  - Each file includes realistic multi-page `DOCUMENT -> CANVAS -> FRAME -> TEXT / COMPONENT / VECTOR` node trees, component definitions, styles, 3 versions, and threaded comments.
  - `FY2026 Annual Strategy Deck` carries file-level `restricted_members` (admins + `p001` + `p002` only) to test file ACL enforcement independently of project membership.

All team, project, file, comment, version, and webhook routes **fail closed** with HTTP `403` when the authenticated user lacks membership at any level of the hierarchy.

## Webhooks & Actions

- **Signature / verification scheme**: Figma Webhooks v2 embeds the webhook's `passcode` directly inside every JSON event payload (`{"event_type": ..., "passcode": "<passcode>", "timestamp": ..., "webhook_id": ...}`), matching real Figma behavior.
- **Control-plane actions**:
  - `POST /_emulator/actions/mint_token` — mints a Figma `figu_` Bearer token for any Halcyon user.
  - `POST /_emulator/actions/trigger_webhook` — dispatches a simulated Webhooks v2 event (`{"event_type": "FILE_UPDATE", "file_key": "..."}` or `team_id`).

## Native MCP Server

Registered at `/_emulator/mcp` (and `emulators mcp figma`) with `matches_official=True`, `official_status="official-matched"`, and reference `https://developers.figma.com/docs/figma-mcp-server/`:

- **Tools (10)** include `whoami`, `get_design_context`, `get_me`, `list_team_projects`, `list_project_files`, `get_file`, `get_file_nodes`, `get_file_comments`, `post_file_comment`, `get_file_versions`.
- **Resources (1)**: `figma://teams` (plus standard emulator info and MCP compatibility resources).
- **Prompts (1)**: `design_review`.

## Known Gaps

- Read-only node trees: Figma's REST API itself is read-only for document geometry (mutations happen via the Plugin API); document nodes can still be modified for test setup via `PUT /_emulator/state/files`.
- Image exports (`/v1/images/{file_key}`) return URLs pointing to the 1x1 placeholder PNG thumbnail rather than rasterizing vector geometry.
- Variables API (`/v1/files/{key}/variables`), Dev Mode annotations, comment reactions CRUD, and team component/style library publish endpoints are not implemented.

## Compatibility notes

Team webhooks include context, context_id and plan_api_id. Canvas nodes include prototypeDevice. At the depth boundary, containers retain an empty children array. The native design context tool returns node metadata without generating component code.

## Limit scenarios

See the [usage profile table](../howto/rate-limits.md) for the optional `USAGE_PLAN`
settings, supported operations and assumptions for this provider.
