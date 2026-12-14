# Linear

The emulator claims `api.linear.app` and `linear.app` and uses dedicated port
**44121**. It implements the official GraphQL POST envelope at `/graphql` and the
shared `/linear` prefix route.

Send personal API keys as the documented raw `Authorization: lin_api_<world-person-id>`
header. OAuth-style grants from `POST /_emulator/tokens` use
`Authorization: Bearer <token>`. Private teams are visible only
to members; public teams and their issues are visible to all employee members.

## Supported GraphQL operations

Queries: `viewer`, `team`, `teams`, `issue`, and `issues` with `first`/`after` and
basic team/title filters. Mutations: `issueCreate`, `issueUpdate`, and `commentCreate`.
Aliases, variables, nested selection sets, connection `nodes/pageInfo`, and GraphQL
error `extensions.code` are preserved. The seeded data uses world employees, teams,
and support cases as Linear members, teams, and issues.

Unsupported operations return HTTP 200 with `errors` and
`extensions.code = GRAPHQL_VALIDATION_FAILED`; schema introspection, webhooks,
cycles, projects, labels, and full Linear OAuth browser flows are intentionally not
implemented. Reset is deterministic through the normal emulator control plane.

Reference: [Linear GraphQL API](https://linear.app/developers/graphql?noRedirect=1).

## Compatibility notes

The native list_issues tool passes completedAt to GraphQL before pagination. A timestamp applies a lower bound. The filter also accepts gt, gte, lt, lte and eq. Seeded completed issues use the source case closure time.
