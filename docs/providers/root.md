# Root Platform insurance

Provider `root` serves `sandbox.uk.rootplatform.com`, `api.uk.rootplatform.com`,
`sandbox.rootplatform.com` and `api.rootplatform.com`. The gateway prefix is `/root` and
the dedicated port is `44133`. All routes share one local sandbox.

Start the local insurance and health systems together from the repository root.

```powershell
uv run emulators serve --providers epic,cerner,healthcare,checkr,root --no-provider-ports
```

The [HL7v2 adapter](healthcare.md) is optional. For an in-process check without a server,
run `uv run pytest tests/providers/root tests/providers/checkr tests/providers/healthcare -q`.

Use HTTP Basic with username `root_test_key` and an empty password. Access tokens minted by
`POST /_emulator/tokens` also work as Basic usernames or Bearer tokens. App-only tokens can issue
policies. Delegated employee tokens can read only that employee's records and exclude `restricted_data`.

## Seed and products

Each active employee is an individual policyholder. Eleanor Whitfield (`p001`) has passport
`TESTP001`, email `eleanor.whitfield@halcyonadvisory.example`, and policyholder ID
`6eb54ca1-c3cc-4629-a6a1-d22629f3d300`. Her `app_data.employee_id` matches Checkr's `custom_id`
and `app_data.patient_id` matches the FHIR patient ID. Supply these fields for newly created
policyholders when relevant. The seed starts without applications or policies.

Two synthetic product modules demonstrate Root's [policy issuing workflow](https://docs.rootplatform.com/docs/policy-issuing).
Each accepts an integer `sum_assured` in GBP minor units from 1 to 1,000,000,000. The monthly test
premium is the sum divided by 1,000, rounded up with a minimum of 100. The formula and evidence rules
are local fixtures. No financial or clinical decision is inferred from a person's attributes.

## Endpoints

Paths below use `/v1/insurance`. Send JSON. Lists return arrays with `page` starting at 1
and `page_size` defaulting to 30, maximum 100. See [Root authentication and pagination](https://docs.rootplatform.com/reference/getting-started-1).

| Method | Path | Notes |
|---|---|---|
| POST | `/quotes` | Example `{"type":"halcyon_life","sum_assured":1000000}`. Returns a one-element quote array. Quotes expire in seven days. |
| GET, POST | `/policyholders` | Filter by `id_number`. Create using `first_name`, `last_name` and `id` with `type`, `country`, `number`. |
| GET | `/policyholders/{id}` | Supports `include=policies`. |
| POST | `/applications` | Send `quote_package_id`, `policyholder_id` and `billing_day` from 1 to 31. |
| GET | `/applications` | Filter by comma-separated `status` or `application_number`. |
| GET | `/applications/{id}` | Optional `include=policy;policyholder;quote_package`. |
| POST | `/policies` | Send `application_id` after approval. Retry with the same `idempotency_key` query parameter to avoid duplicate issuance. |
| GET | `/policies`, `/policies/{id}`, `/policyholders/{id}/policies` | List, retrieve or follow the ownership relationship. |

## Evidence and review actions

An application starts with `status=pending` and `module.underwriting_status=awaiting_evidence`.
Use the test control plane to simulate the manual steps of the product workflow.

1. Collect the applicant's evidence using the appropriate provider.
   * For `halcyon_life`, search [Epic](epic.md) or [Cerner](cerner.md) for
     `DocumentReference?patient={app_data.patient_id}`. Use a current resource from
     `entry[].resource` with a matching patient subject and a URL or inline attachment.
   * For `halcyon_motor`, follow [Checkr](checkr.md) to complete a motor report. Fetch the
     candidate again after ordering so `report_ids` includes the report. Email, employee ID
     when configured, candidate ID and report membership must match.
2. POST `/_emulator/actions/record_evidence` with `application_id`, `consent: true` and
   `evidence` containing the FHIR resource or completed Checkr report. Motor applications also
   require the Checkr `candidate` object. The application moves to `referred`. Its
   `restricted_data` retains a reference and receipt time, plus the motor result when present.
3. POST `/_emulator/actions/underwrite` with `application_id` and `decision` set to `approved`
   or `declined`. A decline cancels the application. Approval allows issue through
   `POST /v1/insurance/policies`, changing the application status to `issued`.

[HTTP scenarios](../../tests/providers/root/test_underwriting.py) cover both paths and evidence rejection.

### Try a life application locally

With the gateway running, the following example reads a synthetic chart after simulated
consent, submits the matching evidence and records a manual test decision. Replace
`approved` with `declined` to exercise cancellation. The code uses local URLs throughout.

```python
import httpx

gateway = "http://127.0.0.1:44080"
with (
    httpx.Client(base_url=gateway + "/root", auth=("root_test_key", "")) as insurer,
    httpx.Client(base_url=gateway + "/epic") as emr,
):
    api = "/v1/insurance"
    actions = "/_emulator/actions"
    holder = insurer.get(api + "/policyholders?id_number=TESTP001").raise_for_status().json()[0]
    quote = insurer.post(
        api + "/quotes", json={"type": "halcyon_life", "sum_assured": 1000000}
    ).raise_for_status().json()[0]
    application = insurer.post(api + "/applications", json={
        "policyholder_id": holder["policyholder_id"],
        "quote_package_id": quote["quote_package_id"],
        "billing_day": 10,
    }).raise_for_status().json()
    ref = {"application_id": application["application_id"]}
    patient = holder["app_data"]
    consent = True  # Synthetic test fixture
    token = emr.post("/_emulator/tokens", json={
        "user": patient["employee_id"], "scopes": ["patient/DocumentReference.s"]
    }).raise_for_status().json()["access_token"]
    bundle = emr.get(
        "/interconnect-fhir-oauth/api/FHIR/R4/DocumentReference",
        params={"patient": patient["patient_id"]},
        headers={"Authorization": f"Bearer {token}"},
    ).raise_for_status().json()
    evidence = bundle["entry"][0]["resource"]
    insurer.post(actions + "/record_evidence", json={
        **ref, "consent": consent, "evidence": evidence
    }).raise_for_status()
    decision = "approved"
    insurer.post(actions + "/underwrite", json={**ref, "decision": decision}).raise_for_status()
    if decision == "approved":
        policy = insurer.post(api + "/policies", params={
            "idempotency_key": ref["application_id"]
        }, json=ref).raise_for_status().json()
        assert policy["status"] == "active"
```

## Webhooks

Set `EMULATORS_ROOT_WEBHOOK_URL` to a test receiver for `policy_issued` events.
Verify `X-Hook-Signature-256` as a lowercase hex HMAC-SHA256 over the exact body using
`EMULATORS_ROOT_WEBHOOK_SECRET` or the test default `root_test_webhook`.
See [Root webhook verification](https://docs.rootplatform.com/reference/webhooks).

## Known gaps

* The two local modules model new individual policies only. Company accounts, payments, claims,
  renewals, requoting, policy PDFs, customer messaging and other product definitions are outside this subset.
* Review actions trust the supplied test objects and consent flag. They check links but do not
  authenticate external evidence or validate signatures. Use synthetic records only.
* Regional environments share data. Response fields, filters, identity validation, permissions
  and webhook subscriptions are partial. Only the modern SHA256 webhook header is emitted.
  Idempotency records persist until reset.
