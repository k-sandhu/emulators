# Canvas LMS

Use `canvas` for education and workplace learning integrations. The provider answers on
`https://canvas.instructure.com` and other `*.instructure.com` hosts through the emulator transport,
the gateway prefix `/canvas`, or local port `44135`. All hosts share one training account.

## Seed and access

Each Halcyon department has one course with two 20-point text assignments. Department heads teach
their own courses. The executive course (101) includes all active employees. Eleanor Whitfield
(`p001`, Canvas user 1) teaches it. Maya Chen (`p018`, `maya.chen@halcyonadvisory.example`, Canvas
user 18) studies in 101 and teaches Advisory (104). Each student's gradebook starts with an
unsubmitted entry per assignment. The control plane reset restores these entries.

Mint two delegated tokens with `POST /_emulator/tokens`, once with `{"user":"p018"}` and once
with `{"user":"p001"}`. Use `Authorization: Bearer <access_token>` on API requests. Active user
IDs, emails and numeric Canvas IDs work. App-only tokens cannot access the gradebook.

For [Canvas OAuth](https://developerdocs.instructure.com/services/canvas/oauth2/file.oauth_endpoints)
use developer key `1234` and test secret `canvas-test`. Request a code with `response_type=code`,
`client_id`, `redirect_uri`, optional `state`, space-separated `scope`, and emulator `login_hint`
(default `p001`). Exchange the code using form parameters `grant_type=authorization_code`,
`client_id`, `client_secret`, `code` and `redirect_uri`. Access tokens last one hour. Renew with
`grant_type=refresh_token`, the client credentials and the original refresh token.
An explicit scope list restricts routes, e.g. `url:GET|/api/v1/courses`.

## Endpoints

The table uses `C` for `/api/v1/courses/{course_id}` and `A` for `C/assignments/{assignment_id}`.

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/login/oauth2/auth` | Headless code and state redirect |
| POST | `/login/oauth2/token` | Code exchange and refresh |
| DELETE | `/login/oauth2/token` | Revoke the current access token and its associated refresh token |
| GET | `/api/v1/users/self`, `/api/v1/users/self/profile` | Current user |
| GET | `/api/v1/courses`, `C` | Own enrollments, list filter `enrollment_type` |
| GET | `C/users` | Instructor roster, `enrollment_type[]` |
| GET | `C/assignments`, `A` | List supports `search_term`, `published=true`. Students only see published assignments |
| POST | `C/assignments` | Instructor creates a draft or published assignment |
| PUT | `A` | Instructor edits or publishes an assignment |
| GET | `A/submissions` | Instructor gradebook, `workflow_state` filter |
| POST | `A/submissions` | Student submits or resubmits, returns 201 and Location |
| GET | `A/submissions/{user_id}` | Instructor or same student. Accepts `self` |
| PUT | `A/submissions/{user_id}` | Instructor sets points or percentage via `submission[posted_grade]` |

Follow absolute [Link pagination](https://developerdocs.instructure.com/services/canvas/basics/file.pagination)
links. Lists default to 10 items. The local `per_page` ceiling is 100. Query-string access tokens
are omitted from links.

## Example workflow

1. As Maya, POST `{"submission":{"submission_type":"online_text_entry","body":"Review complete"}}`
   to `/api/v1/courses/101/assignments/1001/submissions`.
2. As Eleanor, PUT `{"submission":{"posted_grade":"90%"}}` to
   `/api/v1/courses/101/assignments/1001/submissions/18`.
3. As Maya, GET `/api/v1/courses/101/assignments/1001/submissions/self` to read the 18-point
   grade. A new attempt makes `grade_matches_current_submission` false.

Nested JSON and bracketed form fields work for both [assignments](https://developerdocs.instructure.com/services/canvas/resources/assignments)
and [submissions](https://developerdocs.instructure.com/services/canvas/resources/submissions).

## Known gaps

No Canvas Live Events, webhook signatures or provider-specific actions. No LTI, SIS imports,
cross-account isolation, enrollment changes, file uploads, rubrics, full profile fields, bulk grading,
comment history or HTML sanitization. Use trusted synthetic text. Roster access is instructor-only.
Only point grading, numeric or percent input, and assignment types `none` and `online_text_entry`
are implemented. OAuth omits interactive consent, browser sessions and developer-key provisioning.
The HTTP tests use the local transport. No official Canvas SDK is bundled.
