---
name: New Emulator Provider
about: Request a new SaaS, protocol, or operational system emulator
title: "feat(providers): add <vendor> emulator"
labels: ["enhancement", "provider"]
---

## Context
Why is this emulator needed and which integration or agent workflow depends on it?

## Vendor & Wire Contract
- **Provider name:** `<snake_case>`
- **Real hostnames:** `api.example.com`, ...
- **Auth flows:** OAuth 2.0 / API key / Basic / SigV4 / `POST /_emulator/tokens`
- **Core endpoints & pagination:**
  - `GET /...`
  - `POST /...`
- **Permissions / ACL model:** (delegated user vs admin / app-only, fail-closed rules)
- **Webhooks & signatures (if applicable):**
- **MCP server parity:** Official vendor MCP URL/package (if one exists) or `custom-full`

## Acceptance Criteria
- [ ] Seeded deterministically from `ctx.world` (Halcyon Advisory Group).
- [ ] Enforces per-user/team/project read & write ACLs (fail closed).
- [ ] Native MCP server registered in `src/emulators/mcp/servers/` with official parity metadata.
- [ ] Provider tests, MCP tests, and `docs/providers/<name>.md` added.
- [ ] `docker-compose.yml` refreshed via `uv run python scripts/gen_compose.py`.
