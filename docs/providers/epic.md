# Epic on FHIR

Use provider `epic` on port 44131. The [Epic sandbox](https://fhir.epic.com/Documentation?docId=epiconfhirrequestprocess&section=custreq)
host is `fhir.epic.com`. Its FHIR base path is `/interconnect-fhir-oauth/api/FHIR/R4`.
In prefix mode use `http://localhost:44080/epic/interconnect-fhir-oauth/api/FHIR/R4`.
Use only the in-process transport, a local gateway or an intercepted client with synthetic credentials.

## Seed and authentication

Each active employee has a synthetic patient chart. The default seed has 45 patients, each with one
ambulatory encounter, height, weight, a laboratory observation, a linked DiagnosticReport and an XML summary.
The medical record number is the world person ID. For example, Eleanor Whitfield has MRN `p001`, email
`eleanor.whitfield@halcyonadvisory.example` and FHIR ID `8fe44063-a138-4718-a378-d9eafe2031eb`.
The ID comes from `stable_guid("patient", person.id)` in both EMRs.
The first chart includes a synthetic active problem and food allergy. Other charts exercise
empty problem lists and explicit negative allergy histories. The [HL7v2 example](../../tests/providers/healthcare/test_messages.py)
matches an admission to this chart by MRN. [SMART Python client tests](../../tests/sdk/test_epic_sdk.py)
can be run with `uv run --frozen --with fhirclient python -m pytest tests/sdk/test_epic_sdk.py`.

The [SMART scopes](https://www.hl7.org/fhir/smart-app-launch/scopes-and-launch-context.html) `patient/*.rs`
or `patient/*.read` permit search and read on the current chart. Resource-specific scopes and separate
`.r` and `.s` rights work too. Delegated `user/` grants have the same patient boundary here.
Use form-encoded `grant_type=client_credentials`, `client_id=emulator-client` and `scope=system/*.rs`
for cross-chart tests. The default lenient client registry accepts test credentials.
For a standalone launch, use a test HTTPS redirect URI, `response_type=code`, `state`, an optional S256
PKCE challenge and `login_hint=p001` or the patient's email. The first active employee is the default.
Ask for `openid fhirUser` for a signed ID token and `offline_access` for a refresh token.
Control-plane tokens without explicit scopes have full access within the selected patient or system context.

## Endpoints

OAuth paths start at the host. Other paths start at the FHIR base.

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/interconnect-fhir-oauth/oauth2/authorize` | Standalone code flow |
| POST | `/interconnect-fhir-oauth/oauth2/token` | Authorization code, refresh or system token |
| GET | `/interconnect-fhir-oauth/api/epic/2019/Security/Open/PublicKeys/530005/OIDC` | Public signing keys |
| GET | `/.well-known/smart-configuration`, `/metadata` | SMART discovery and R4 CapabilityStatement |
| GET | `/Patient` | Search by MRN, `_id`, family, given, name, birthdate. Optional gender filter |
| GET | `/Condition`, `/AllergyIntolerance` | Search synthetic problems and allergies by patient, clinical-status, verification-status, code and category |
| GET | `/Encounter`, `/Observation`, `/DiagnosticReport` | Search by patient, subject or `_id`. Date, code, category, encounter and status filters where applicable |
| GET | `/DocumentReference` | [Generated CDA summary](https://fhir.epic.com/Specifications?api=10502) for a patient, LOINC 34133-9 |
| GET | `/{resourceType}/{id}` | Read a listed resource, including Binary |
| GET | `/Binary/{id}` | Raw XML or a [FHIR Binary](https://hl7.org/fhir/R4/binary.html) with Base64 data for `Accept: application/fhir+json` |

Search results are FHIR JSON Bundles. Follow the next link with its opaque `sessionID` unchanged.
Use `_count` for smaller pages or `_summary=count` for the total. The default limit is 1,000.
Bad requests and access failures return OperationOutcome.

## Download an exchange document

This snippet uses the repository's in-process transport. The attachment reference is relative to the
FHIR base. The [Cerner test](../../tests/providers/cerner/test_cerner.py) then uploads the same XML to
another EMR using independent authorization.

```python
import httpx
from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

async def fetch_summary() -> bytes:
    hub = EmulatorHub(providers=["epic"])
    host = "https://fhir.epic.com"
    base = host + "/interconnect-fhir-oauth/api/FHIR/R4"
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        client.headers.update(bearer(await mint(client, host, user="p001")))
        patients = await client.get(base + "/Patient", params={"identifier": "p001"})
        pid = patients.json()["entry"][0]["resource"]["id"]
        docs = await client.get(base + "/DocumentReference", params={"patient": pid})
        attachment = docs.json()["entry"][0]["resource"]["content"][0]["attachment"]
        response = await client.get(base + "/" + attachment["url"], headers={"Accept": "application/xml"})
        response.raise_for_status()
        return response.content
```

## Webhooks and actions

No webhook events, signatures or vendor actions. Use `POST /_emulator/tokens` and
`POST /_emulator/reset` on the provider host for setup and teardown.

## Known gaps

- Read-only R4 JSON subset. No order entry, writes, bulk export, subscriptions or full search expression support.
  Unknown search parameters are ignored and demographic matching is simpler than production.
- Compact CDA fixture using CCD template identifiers and structured measurements. It omits required
  C-CDA sections and has no conformance certification. It reflects seed time only.
- Stable UUIDs replace opaque local identifiers. Standalone login has no interactive consent, clinician
  hierarchy or EHR launch. Lenient backend JWT identification reads the subject without signature
  verification. Never send production assertions or patient data.
