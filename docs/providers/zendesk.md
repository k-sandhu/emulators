# Zendesk Support

The emulator claims `*.zendesk.com` and uses dedicated port **44120**. The shared
world is presented as a tenant at `halcyon.zendesk.com`; prefix routing is also
available at `/zendesk`.

Authentication accepts Zendesk-style Basic credentials (`email/token` with the
password `zendesk-dev-token`) and bearer grants minted by `POST /_emulator/tokens`.
Employee users are agents; client contacts are end users. Agent tokens can see and
edit all tenant tickets through the Tickets API. End users use the Requests API and
can see only their own request and public comments; another user's request is hidden.

## Implemented endpoints

| Method | Path | Notes |
|---|---|---|
| GET/POST | `/api/v2/tickets.json` | Cursor list (`page[size]`, `page[after]`) and create |
| GET/PUT | `/api/v2/tickets/{id}.json` | Read/update; update supports `ticket.comment` |
| GET | `/api/v2/tickets/{id}/comments.json` | Agent-only, includes internal notes |
| GET | `/api/v2/requests/{id}.json` | Requester-only, end-user field allowlist |
| GET | `/api/v2/requests/{id}/comments.json` | Requester-only public comments |
| GET | `/api/v2/users.json`, `/api/v2/users/{id}.json` | Cursor list and fetch |
| GET | `/api/v2/organizations.json`, `/api/v2/organizations/{id}.json` | Cursor list and fetch |
| GET | `/api/v2/incremental/tickets/cursor.json` | Stable cursor export with `end_of_stream` |

Tickets are seeded from `World.cases`, users from all employees and client contacts,
and organizations from clients. IDs are stable hashes of world IDs. Reset restores
the same records and visibility. The implementation deliberately omits admin-center,
search, attachments, audit events, and offset pagination.

References: [Tickets](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/),
[Ticket comments](https://developer.zendesk.com/api-reference/ticketing/tickets/ticket_comments/),
and [cursor incremental exports](https://developer.zendesk.com/api-reference/ticketing/ticket-management/incremental_exports/).
Initial incremental exports require `start_time`; subsequent pages use `after_cursor`.
