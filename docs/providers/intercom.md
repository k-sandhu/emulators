# Intercom Customer Messaging & Help Center

High-fidelity local emulator for the **Intercom REST API v2.11** seeded from the shared
*Halcyon Advisory Group* synthetic world, plus a native MCP 2025-03-26 server.

## Hosts & Routing

- **Vendor hosts**: `api.intercom.io`, `app.intercom.com`
- **Dedicated port**: `44165`
- **Gateway prefix**: `/intercom`
- **API version header**: `Intercom-Version: 2.11` (echoed on responses)

## Authentication & Permissions

1. **Workspace Bearer Access Token**:
   - Default token: `dG9rOmhhbGN5b246bG9jYWw=` (override via `EMULATORS_INTERCOM_TOKEN`).
   - Resolves to workspace admin **Arjun Mehta** (`arjun.mehta@halcyonadvisory.example`, `p035`, `is_admin=true`) with full workspace visibility.
2. **OAuth 2.0**:
   - Authorize: `GET https://app.intercom.com/oauth` (pass `login_hint=<email|world_id>` for headless redirect with `code` and `state`; omit for account picker HTML).
   - Token exchange: `POST https://api.intercom.io/auth/eagle/token` (form-encoded or JSON; returns `{"type": "token", "token": "...", "access_token": "...", "token_type": "Bearer"}`).
   - Default client credentials: `client_id="intercom-local-client"`, `client_secret="intercom-local-secret"` (lenient client registration enabled).
3. **Control-plane token minting**:
   - `POST https://api.intercom.io/_emulator/tokens` with `{"user": "p018"}` (delegated team-scoped admin) or `{"app_only": true}` (workspace admin).

### Team Inbox ACL Scoping

- **Workspace admins** (`is_admin=true`: `p001` Eleanor Whitfield, `p035` Arjun Mehta, `p036` Sarah Johansson, or app-only/default token) can view, search, update, and reply to **all** conversations and tickets.
- **Delegated team-scoped admins** (for example `p018` Maya Chen in **Client Support**, `is_admin=false`) can only list, search, view, and reply to **unassigned** records or records assigned to their own team(s) / themselves. Direct access to conversations or tickets in restricted teams (such as **VIP Executive Desk** `501003` or **Technical Escalations** `501002`) returns `403` with Intercom's `error.list` envelope.

## Implemented Endpoints

| Method | Path | Notes |
|---|---|---|
| `GET` | `/oauth` | OAuth 2.0 authorization (`app.intercom.com`; supports `login_hint` & PKCE) |
| `POST` | `/auth/eagle/token` | OAuth 2.0 authorization code exchange (`api.intercom.io`) |
| `GET` | `/me` | Authenticated admin profile + workspace `app` object |
| `GET` | `/admins`, `/admins/{id}` | Workspace admins (`admin.list` / `admin`) |
| `GET` | `/teams`, `/teams/{id}` | Inbox teams (`team.list` / `team`) |
| `GET`, `POST` | `/contacts` | Cursor-paginated list & create (`user` / `lead`) |
| `GET`, `PUT`, `DELETE` | `/contacts/{id}` | Read, update (merges `custom_attributes`), delete |
| `POST` | `/contacts/search` | Search contacts with Intercom query AST |
| `GET`, `POST` | `/conversations` | Team-scoped cursor-paginated list & create |
| `GET`, `PUT` | `/conversations/{id}` | Team-scoped detail (includes `conversation_parts`, supports `?display_as=plaintext`) & update |
| `POST` | `/conversations/{id}/reply` | Add `comment`, internal `note`, `close`, `open`, `assignment`, or `snoozed` part |
| `POST` | `/conversations/search` | Team-scoped search (`AND`/`OR`, `updated_at` `>`/`>=`/`<`/`<=`, `state`, `team_assignee_id`, `contacts.id`) |
| `GET`, `POST` | `/help_center/collections` | List & create Help Center collections |
| `GET`, `PUT`, `DELETE` | `/help_center/collections/{id}` | Read, update, delete Help Center collection |
| `GET`, `POST` | `/articles` | Cursor-paginated list & create articles |
| `GET`, `PUT`, `DELETE` | `/articles/{id}` | Read, update, delete article |
| `GET` | `/articles/search` | Full-text `phrase` and `state` (`published`/`draft`/`all`) search with highlights |
| `GET`, `POST` | `/tickets` | Team-scoped cursor-paginated list & create |
| `GET`, `PUT` | `/tickets/{id}` | Team-scoped read & update (`ticket_attributes`, `state`/`ticket_state_id`, `assignment`) |
| `POST` | `/tickets/search` | Team-scoped search with `updated_at` incremental filtering and `AND`/`OR` queries |
| `GET`, `POST`, `DELETE` | `/_intercom/webhooks` (`/subscriptions`) | Manage webhook notification subscriptions |

## Seeded Data Summary

- **Admins (45)**: All active Halcyon employees (`500001`–`500045`).
  - `500001` — Eleanor Whitfield (`eleanor.whitfield@halcyonadvisory.example`, `is_admin=true`)
  - `500018` — Maya Chen (`maya.chen@halcyonadvisory.example`, `is_admin=false`, `Client Support` team)
  - `500035` — Arjun Mehta (`arjun.mehta@halcyonadvisory.example`, `is_admin=true`, default token admin)
  - `500037` — Kwame Asante (`kwame.asante@halcyonadvisory.example`, `Technical Escalations` & `VIP Executive Desk`)
- **Teams (3)**:
  - `501001` — `Client Support`
  - `501002` — `Technical Escalations`
  - `501003` — `VIP Executive Desk` (restricted security/executive inbox)
- **Contacts (104)**: 86 client contacts (`role: "user"`) + 18 leads (`role: "lead"`), with stable 24-hex Intercom IDs.
- **Conversations (18)**: `100001`–`100018`, each seeded with customer source messages, admin replies, and internal `note` parts:
  - `100001`–`100008`: `Client Support` (`501001`)
  - `100009`–`100011`: Unassigned
  - `100012`–`100015`: `Technical Escalations` (`501002`)
  - `100016`–`100018`: `VIP Executive Desk` (`501003`, restricted)
- **Help Center**: 4 collections (`700001`–`700004`) and 12 articles (`800001`–`800012`; 11 `published`, 1 `draft`).
- **Tickets (10)**: `900001`–`900010` projected from `ctx.world.cases` across `Client Support`, unassigned, `Technical Escalations`, and `VIP Executive Desk`.

## Webhooks & Signatures

Register subscriptions via `POST /_intercom/webhooks` (or `POST /subscriptions`) with `url`, optional `topics` (defaults to `["*"]`), and optional `secret`.

Delivered `notification_event` payloads include:
- `X-Hub-Signature`: `sha1=<hmac-sha1-hex>`
- `X-Hub-Signature-256`: `sha256=<hmac-sha256-hex>`
- `X-Intercom-Topic`: event topic (e.g. `conversation.user.created`, `conversation.admin.replied`, `conversation.admin.noted`, `conversation.admin.closed`, `conversation.user.replied`, `contact.created`, `ticket.created`, `ticket.state.updated`)

## Control-Plane Actions

- `POST /_emulator/actions/inbound_conversation` — simulates a customer-initiated conversation and delivers `conversation.user.created`.
- `POST /_emulator/actions/customer_reply` — simulates a customer reply to an existing `conversation_id` and delivers `conversation.user.replied`.

## Native MCP Server

Available at `GET|POST /_emulator/mcp` (`officialStatus: "custom-full"`, `matchesOfficial: false`):
- **Tools (10)**: `get_me`, `list_admins`, `list_teams`, `list_contacts`, `list_conversations`, `get_conversation`, `search_conversations`, `reply_conversation`, `list_articles`, `list_tickets`
- **Resource (1)**: `emulators://intercom/inbox-summary`
- **Prompt (1)**: `intercom_conversation_triage`

## Known Gaps

- Companies (`/companies`), Tags (`/tags`), Segments (`/segments`), Data Events (`/events`), and Data Export jobs (`/export/*`) are not implemented.
- Conversation attachments are stored as URL references rather than binary uploads.
- Multi-locale Help Center translation management beyond the default `en` locale is simplified.

## Compatibility notes

The 2.11 responses include pagination size, article conversation counts, conversation participants and topics, and ticket type metadata. Conversation creation returns the initial user message and conversation_id.
