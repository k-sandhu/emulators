# Oracle Health Millennium (Cerner)

Use provider `cerner` on port 44132. The FHIR hosts are `fhir-ehr.cerner.com` and
`fhir-ehr-code.cerner.com`. OAuth discovery points to `authorization.cerner.com`.
The sandbox tenant is `ec2458f2-1e24-41c8-b71b-0e701af7583d`. The local gateway base is
`http://localhost:44080/cerner/r4/ec2458f2-1e24-41c8-b71b-0e701af7583d`.
Use synthetic credentials and data through the local gateway or in-process transport.

## Authentication and seed

Discover endpoints through [Oracle's SMART configuration flow](https://docs.oracle.com/en/industries/health/millennium-platform-apis/fhir-authorization-framework/).
The standalone authorization code flow accepts S256 PKCE, `login_hint=p001`, an HTTP(S) redirect URI and
`scope=launch/patient patient/*.rs openid fhirUser offline_access`. The token response includes a patient ID,
signed ID token and refresh token for those scopes. The default login is the first active employee.
Use a form-encoded client credentials grant with test client `emulator-client` and scope
`system/*.rs system/DocumentReference.c` for reads and document creation. The default client registry
accepts synthetic Basic credentials. The control plane can also mint tokens for a user or the app.
Unscoped control-plane grants permit all implemented operations within that context.

The default seed mirrors [Epic](epic.md) for all 45 active employees. Each has a patient, encounter,
two vital signs, a laboratory observation, report, progress note and generated summary. Both systems share
stable patient and encounter IDs. MRN `p001` is `eleanor.whitfield@halcyonadvisory.example`,
Patient `8fe44063-a138-4718-a378-d9eafe2031eb`. Delegated grants can only see their own chart.
App-only tokens use `system/` scopes. Reading a Binary requires both Binary and DocumentReference read
permission.

## Endpoints

FHIR routes start at `/r4/{tenant}`. OAuth routes start at
`/tenants/{tenant}/protocols/oauth2/profiles/smart-v1`, except the signing key path at the host root.

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/Condition`, `/AllergyIntolerance` | Search by patient, clinical-status, verification-status, category or code. MRN p001 has an active problem and food allergy. |
| GET | `/personas/provider/authorize` | Standalone OAuth authorization |
| POST | `/token` | Authorization code, refresh token or client credentials |
| GET | `/jwk` | Public signing keys |
| GET | `/.well-known/smart-configuration`, `/metadata` | SMART discovery and R4 capabilities |
| GET | `/Patient` | Search by MRN (`identifier`), name, family, given, birthdate or `_id` |
| GET | `/Encounter`, `/Observation`, `/DiagnosticReport` | Search by patient, subject or `_id`. Supports date, category, code, status and encounter filters where applicable |
| GET | `/DocumentReference` | Search notes and imported documents by patient, type or ID |
| GET | `/DocumentReference/$docref` | [Generated CCD](https://docs.oracle.com/en/industries/health/millennium-platform-apis/mfrap/op-documentreference-docref-get.html) for `patient={id}` and `type=http://loinc.org%7C34133-9` |
| GET | `/Binary/$autogen-ccd-if` | Request the summary using the exact attachment URL and `Accept: application/xml` |
| POST | `/DocumentReference` | [Create a clinical document](https://docs.oracle.com/en/industries/health/millennium-platform-apis/mfrap/op-documentreference-post.html) with system authorization |
| GET | `/{resourceType}/{id}` | Read one listed resource, including Binary. Use the attachment MIME type or `application/fhir+json` for Base64 |

Search returns a Bundle with opaque `-pageContext` and `-pageDirection` parameters on next links.
Document pages default to 10 and cap at 100. Observation pages default to 50 and cap at 200.
Errors return an OperationOutcome.

## Import clinical evidence

Use [the tested exchange example](../../tests/providers/cerner/test_cerner.py) to retrieve an Epic
summary and submit it to Millennium. Set the resource type to `DocumentReference`, status to `current`,
docStatus to `final` or `amended`, and include a LOINC type, subject, one matching `context.encounter`
and a timezone-aware `context.period.end`. Send one `content[].attachment` with Base64 `data` and
`contentType` of `application/xml;charset=utf-8` for XML. PDF and selected UTF-8 text formats work too.
The 201 response carries an ETag and Location. Read the Location, then follow the absolute attachment URL.
This stores a copy in the destination chart. The two stores and access tokens stay independent.

## Webhooks and actions

No webhook events, signatures or vendor actions. Use `POST /_emulator/tokens` and
`POST /_emulator/reset` at the host root. Reset removes imported documents and grants.

## Known gaps

- One secured sandbox tenant and a limited R4 JSON search/read surface. The CCD is a static,
  abbreviated XML fixture with structured measurements. No C-CDA validation, date-limited generation,
  clinical reconciliation, transaction Bundles, other writes, subscriptions or bulk export.
- UUIDs replace some local numeric IDs. Search parameters outside the supported subset are ignored.
  All resources except documents use the observation paging limits.
- Only system writes with LOINC types are modeled. No practitioner validation or proprietary code sets.
  Both user and patient scopes use the selected patient's access boundary. There is no interactive
  consent or EHR launch. Lenient mode can identify a backend client by an unverified assertion subject.
