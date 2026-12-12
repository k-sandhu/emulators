---
name: Wire Fidelity / API Gap
about: Report a missing endpoint, wrong response shape, or auth/ACL mismatch in an existing emulator
title: "fix(<provider>): <short description>"
labels: ["bug", "wire-fidelity"]
---

## Provider & Endpoint
- **Provider:** `<name>`
- **Method & Path:** `GET /...`
- **Routing mode:** host / prefix / per-port / Docker

## Observed vs Expected
- **Observed:** (status code, response body, or error)
- **Expected (per vendor docs/SDK):** (exact status code, headers, payload shape)

## Acceptance Criteria
- [ ] Matches real vendor wire format and ACL behavior.
- [ ] Regression test added in `tests/providers/<name>/`.
- [ ] `docs/providers/<name>.md` updated if needed.
