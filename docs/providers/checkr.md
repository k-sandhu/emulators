# Checkr motor vehicle evidence

Provider `checkr` handles `api.checkr.com` and `api.checkr-staging.com` in one local sandbox.
The gateway prefix is `/checkr` and the dedicated port is `44134`.
Use HTTP Basic with username `checkr_test_key` and an empty password.
Access tokens minted through `POST /_emulator/tokens` work as Basic usernames or Bearer tokens.
App-only tokens can access all records and configure webhooks. Delegated employee tokens see
their own candidates, evidence and reports.

## Seed

Each active employee has a candidate record including a synthetic licence number. For example,
`custom_id=p001` selects `eleanor.whitfield@halcyonadvisory.example` with candidate ID
`720af8fa84e9776e56242362`. The test account offers one package with slug `motor_vehicle_report`.
Reports and consents start empty.

## Endpoints

Paths are relative to `/v1`. Lists use `page` starting at 1 and `per_page` defaulting to 25
with a local limit of 100. Follow `next_href` and `previous_href` until null.

| Method | Path | Notes |
|---|---|---|
| GET | `/packages`, `/packages/{id}` | Discover the package and screening type. |
| GET, POST | `/candidates` | Filter by `email` or `custom_id`. JSON or URL-encoded creation requires an email and returns 201. |
| GET | `/candidates/{id}` | Includes `report_ids`. |
| GET, POST | `/candidates/{id}/documents` | List or upload multipart `type=consent` and a PDF `file`. |
| GET | `/documents/{id}` | Metadata with authenticated local `download_uri` for the stored PDF. |
| POST | `/reports` | Send `candidate_id`, `package` and a nonempty array of the candidate's `consent_document_ids`. |
| GET | `/reports` | Filter by `candidate_id`, `status`, `result` or `package`. |
| GET | `/reports/{id}` | Optional `include=motor_vehicle_report,documents`. |
| GET | `/motor_vehicle_reports/{id}` | Flat license fields by default. Send `Accept: application/vnd.checkr.multimvr+json` for nested `license_reports`. |
| GET, POST | `/webhooks` | Register up to two HTTPS targets with `webhook_url` and optional Boolean `include_object`. |
| GET, DELETE | `/webhooks/{id}` | Retrieve or remove a subscription. |

## Action and evidence workflow

Find a seeded candidate or create one with `first_name`, `last_name`, `email`, `dob`,
`driver_license_number` and `driver_license_state`. Upload a synthetic
[consent document](https://docs.checkr.com/apis/openapi/documents/uploaddocument)
and pass its ID when [ordering the report](https://docs.checkr.com/apis/openapi/reports/createreport).
The report starts pending. POST `/_emulator/actions/complete_report` with
`{"report_id":"<id>","result":"clear"}` for a valid licence, or choose `consider`
for an expired licence. The report and screening both become complete. Fetch the report and
updated candidate for the [Root motor underwriting workflow](root.md).

## Webhooks

`candidate.created`, `report.created` and `report.completed` carry the related record in
`data.object` or its ID, object type and URI when `include_object` is false.
Check `X-Checkr-Signature` against the lowercase hex HMAC-SHA256 of the exact body using
the test API key. See [Checkr webhook verification](https://docs.checkr.com/apis/webhooks).

## Known gaps

This models direct U.S. motor screening only. Hosted invitations, additional screening types,
partner OAuth, international workflows, adjudication, detailed licence validation, SNS and
webhook URLs with embedded credentials are outside this subset. The test uses one licence and
two synthetic outcomes. Consent validation checks ownership, MIME type and PDF header only.
Downloads require API authentication. No external screening, messaging or verification occurs.
Use fictional data exclusively.
