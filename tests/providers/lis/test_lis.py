"""Comprehensive integration tests for the Clinical LIS provider."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pypdf
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from emulators.core.hub import EmulatorHub
from emulators.core.webhooks import hmac_sha256_hex
from emulators.providers.lis.mllp import lis_mllp_server
from emulators.testing.helpers import bearer, mint

API = "https://api.lis.halcyonadvisory.example"
FHIR = "https://fhir.lis.halcyonadvisory.example"
API_KEY_HEADER = {"X-API-Key": "lis_test_local"}


# ---------------------------------------------------------------------------
# Auth & RBAC Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_missing_invalid_expired_and_api_key(make_client):
    async with make_client("lis") as client:
        # Missing auth -> vendor 401
        r = await client.get(f"{API}/v1/orders")
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "UNAUTHORIZED"

        # Invalid API key -> 401
        r = await client.get(f"{API}/v1/orders", headers={"X-API-Key": "wrong_key"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "INVALID_API_KEY"

        # Default API key -> 200
        r = await client.get(f"{API}/v1/orders", headers=API_KEY_HEADER)
        assert r.status_code == 200
        assert r.json()["total"] == 30

        # Invalid bearer token -> 401
        r = await client.get(f"{API}/v1/orders", headers=bearer("not-a-valid-token"))
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "INVALID_TOKEN"

        # Expired token -> 401 TOKEN_EXPIRED
        tok = await mint(client, API, expires_in=30)
        assert (await client.get(f"{API}/v1/orders", headers=bearer(tok))).status_code == 200
        client.hub.clock.advance(timedelta(seconds=60))
        r = await client.get(f"{API}/v1/orders", headers=bearer(tok))
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_EXPIRED"


@pytest.mark.asyncio
async def test_custom_api_key_setting():
    hub = EmulatorHub(
        providers=["lis"],
        anchor="2026-10-16",
        settings={"lis": {"API_KEY": "custom_secret_lis_key"}},
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        assert (await client.get(f"{API}/v1/orders", headers=API_KEY_HEADER)).status_code == 401
        r = await client.get(f"{API}/v1/orders", headers={"X-API-Key": "custom_secret_lis_key"})
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_oauth2_flows_pkce_refresh_and_jwks(make_client):
    async with make_client("lis") as client:
        # Account picker when login_hint is omitted
        picker = await client.get(
            f"{API}/oauth2/authorize",
            params={
                "client_id": "lab-web",
                "redirect_uri": "https://app.example/callback",
                "response_type": "code",
            },
        )
        assert picker.status_code == 200
        assert "text/html" in picker.headers["content-type"]
        assert "Maya Chen" in picker.text

        # Authorization code + PKCE S256 + openid
        verifier = "my-super-secret-pkce-verifier-string-123456"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        authz = await client.get(
            f"{API}/oauth2/authorize",
            params={
                "client_id": "lab-web",
                "redirect_uri": "https://app.example/callback",
                "response_type": "code",
                "scope": "openid lab:read",
                "state": "xyz987",
                "nonce": "nonce-42",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": "maya.chen@halcyonadvisory.example",
            },
            follow_redirects=False,
        )
        assert authz.status_code == 302
        qs = parse_qs(urlsplit(authz.headers["location"]).query)
        assert qs["state"] == ["xyz987"]
        code = qs["code"][0]

        # Wrong PKCE verifier rejected
        bad = await client.post(
            f"{API}/oauth2/token",
            data={
                "grant_type": "authorization_code",
                "client_id": "lab-web",
                "redirect_uri": "https://app.example/callback",
                "code": code,
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_grant"

        # Re-issue code (previous wasn't revoked on failed PKCE, or issue fresh to be clean)
        tok_resp = await client.post(
            f"{API}/oauth2/token",
            data={
                "grant_type": "authorization_code",
                "client_id": "lab-web",
                "redirect_uri": "https://app.example/callback",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200
        tok_data = tok_resp.json()
        assert tok_data["token_type"] == "Bearer"
        assert tok_data["refresh_token"]
        assert tok_data["id_token"]

        # Verify id_token signature using /oauth2/jwks
        jwks = (await client.get(f"{API}/oauth2/jwks")).json()
        assert len(jwks["keys"]) == 1
        public_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwks["keys"][0]))
        claims = jwt.decode(
            tok_data["id_token"],
            public_key,
            algorithms=["RS256"],
            audience="lab-web",
        )
        assert claims["sub"] == "p018"
        assert claims["nonce"] == "nonce-42"

        # Refresh token grant
        refreshed = await client.post(
            f"{API}/oauth2/token",
            data={
                "grant_type": "refresh_token",
                "client_id": "lab-web",
                "refresh_token": tok_data["refresh_token"],
            },
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["access_token"] != tok_data["access_token"]

        # Client credentials grant -> full access
        cc = await client.post(
            f"{API}/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "analyzer-bridge",
                "client_secret": "bridge-secret",
                "scope": "lab:admin",
            },
        )
        assert cc.status_code == 200
        cc_tok = cc.json()["access_token"]
        inst = await client.get(f"{API}/v1/instruments", headers=bearer(cc_tok))
        assert inst.status_code == 200
        assert inst.json()["total"] == 3


@pytest.mark.asyncio
async def test_rbac_isolation_and_role_scopes(make_client):
    async with make_client("lis") as client:
        maya_tok = await mint(client, API, user="p018")
        admin_tok = await mint(client, API, user="p035")
        tech_tok = await mint(client, API, user="p018", scopes=["lab:tech"])

        # Maya can read her own patient record, not p001
        assert (await client.get(f"{API}/v1/patients/p018", headers=bearer(maya_tok))).status_code == 200
        assert (await client.get(f"{API}/v1/patients/p001", headers=bearer(maya_tok))).status_code == 403
        own_list = (await client.get(f"{API}/v1/patients", headers=bearer(maya_tok))).json()
        assert [p["mrn"] for p in own_list["data"]] == ["p018"]

        # Maya only sees orders where she is patient or ordering provider
        maya_orders = (await client.get(f"{API}/v1/orders", headers=bearer(maya_tok))).json()["data"]
        assert len(maya_orders) >= 4
        assert all(o["patient_mrn"] == "p018" or o["ordering_provider_id"] == "p018" for o in maya_orders)

        # Find an unrelated order (p001) and verify Maya gets 403
        all_orders = (await client.get(f"{API}/v1/orders", headers=bearer(admin_tok))).json()["data"]
        other_order = next(o for o in all_orders if o["patient_mrn"] == "p001")
        assert (
            await client.get(f"{API}/v1/orders/{other_order['id']}", headers=bearer(maya_tok))
        ).status_code == 403
        assert (
            await client.get(f"{API}/v1/orders/{other_order['id']}/results", headers=bearer(maya_tok))
        ).status_code == 403

        # Maya can create a STAT order for herself, but not for p001
        created = await client.post(
            f"{API}/v1/orders",
            headers=bearer(maya_tok),
            json={"patient_mrn": "p018", "panels": ["CBC"], "priority": "stat"},
        )
        assert created.status_code == 201
        new_oid = created.json()["id"]

        denied_create = await client.post(
            f"{API}/v1/orders",
            headers=bearer(maya_tok),
            json={"patient_mrn": "p001", "panels": ["CBC"], "priority": "routine"},
        )
        assert denied_create.status_code == 403

        # Maya cannot verify results, enter results, ingest HL7, or manage QC/instruments
        assert (
            await client.post(
                f"{API}/v1/orders/{new_oid}/results",
                headers=bearer(maya_tok),
                json={"results": [{"test_code": "6690-2", "value": 7.0}]},
            )
        ).status_code == 403
        assert (
            await client.post(f"{API}/v1/orders/{new_oid}/verify", headers=bearer(maya_tok), json={})
        ).status_code == 403
        assert (
            await client.post(
                f"{API}/v1/hl7/inbound",
                headers={**bearer(maya_tok), "Content-Type": "text/plain"},
                content="MSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016100000||ORM^O01|M1|P|2.5.1\r",
            )
        ).status_code == 403
        assert (await client.get(f"{API}/v1/instruments", headers=bearer(maya_tok))).status_code == 403
        assert (
            await client.post(
                f"{API}/v1/qc-runs",
                headers=bearer(maya_tok),
                json={"instrument_id": "inst-sysmex-xn1000", "test_code": "6690-2", "measured_value": 7.0},
            )
        ).status_code == 403

        # Delegated user with lab:tech scope and admin p035 both have full lab access
        assert (await client.get(f"{API}/v1/patients/p001", headers=bearer(tech_tok))).status_code == 200
        assert (await client.get(f"{API}/v1/instruments", headers=bearer(tech_tok))).status_code == 200
        assert (await client.get(f"{API}/v1/instruments", headers=bearer(admin_tok))).status_code == 200


# ---------------------------------------------------------------------------
# Compendium, Seeded Data, Orders, Specimens, Aliquots & Chain of Custody
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compendium_and_deterministic_seed(make_client):
    async with make_client("lis") as client:
        panels = (await client.get(f"{API}/v1/catalog/panels", headers=API_KEY_HEADER)).json()["data"]
        codes = {p["id"]: p["code"] for p in panels}
        assert codes == {
            "CBC": "58410-2",
            "CMP": "24323-8",
            "LIPID": "57698-3",
            "HBA1C": "4548-4",
            "TSH": "3016-3",
            "TROP_I": "10839-9",
            "PT_INR": "34714-6",
            "UA": "24356-8",
            "BLDCX": "600-7",
        }
        tests = (await client.get(f"{API}/v1/catalog/tests?limit=100", headers=API_KEY_HEADER)).json()["data"]
        potassium = next(t for t in tests if t["code"] == "2823-3")
        assert potassium["units"] == "mmol/L"
        assert potassium["ref_low"] == 3.5
        assert potassium["ref_high"] == 5.1
        assert potassium["crit_low"] == 2.5
        assert potassium["crit_high"] == 6.2
        assert potassium["specimen_type"] == "serum"
        assert potassium["turnaround_sla_minutes"] == 60

        facilities = (await client.get(f"{API}/v1/facilities", headers=API_KEY_HEADER)).json()["data"]
        assert {f["id"] for f in facilities} == {"toronto", "new_york", "chicago", "london"}

        accounts = (await client.get(f"{API}/v1/accounts?limit=50", headers=API_KEY_HEADER)).json()
        assert accounts["total"] == 24

        patients = (await client.get(f"{API}/v1/patients?limit=100", headers=API_KEY_HEADER)).json()
        assert patients["total"] == 45

        orders = (await client.get(f"{API}/v1/orders?limit=100", headers=API_KEY_HEADER)).json()["data"]
        assert len(orders) == 30
        statuses = {o["status"] for o in orders}
        assert statuses == {"ordered", "collected", "in_lab", "preliminary", "final", "amended", "cancelled"}
        priorities = {o["priority"] for o in orders}
        assert priorities == {"routine", "stat", "asap"}


@pytest.mark.asyncio
async def test_specimen_accessioning_aliquots_custody_and_rejection(make_client):
    async with make_client("lis") as client:
        # Create order
        created = (
            await client.post(
                f"{API}/v1/orders",
                headers=API_KEY_HEADER,
                json={
                    "patient_mrn": "p018",
                    "panels": ["CMP"],
                    "priority": "asap",
                    "icd10_codes": ["R53.83"],
                },
            )
        ).json()
        order_id = created["id"]
        spec_id = created["specimen_id"]
        assert created["accession_number"].startswith("ACC-2026-")
        assert created["specimen"]["barcode"].startswith("BC-2026-")

        # Receive/accession specimen
        rec = (
            await client.post(
                f"{API}/v1/specimens/{spec_id}/receive",
                headers=API_KEY_HEADER,
                json={"condition": "acceptable", "volume_ml": 5.0},
            )
        ).json()
        assert rec["status"] == "received"
        assert rec["received_at"] is not None
        assert set(rec["storage_location"]) == {"rack", "box", "slot"}
        order = (await client.get(f"{API}/v1/orders/{order_id}", headers=API_KEY_HEADER)).json()
        assert order["status"] == "in_lab"

        # Aliquot 1.5 mL
        aliquot_resp = await client.post(
            f"{API}/v1/specimens/{spec_id}/aliquots",
            headers=API_KEY_HEADER,
            json={"volume_ml": 1.5, "container": "cryovial"},
        )
        assert aliquot_resp.status_code == 201
        aliquot = aliquot_resp.json()
        assert aliquot["parent_specimen_id"] == spec_id
        assert aliquot["volume_ml"] == 1.5
        assert aliquot["barcode"] != rec["barcode"]

        # Parent volume decreased; over-volume aliquot fails with 400
        parent_after = (await client.get(f"{API}/v1/specimens/{spec_id}", headers=API_KEY_HEADER)).json()
        assert parent_after["volume_ml"] == 3.5
        assert aliquot["id"] in parent_after["aliquot_ids"]
        bad_aliquot = await client.post(
            f"{API}/v1/specimens/{spec_id}/aliquots",
            headers=API_KEY_HEADER,
            json={"volume_ml": 10.0},
        )
        assert bad_aliquot.status_code == 400

        # Chain of custody log
        custody = (await client.get(f"{API}/v1/specimens/{spec_id}/custody", headers=API_KEY_HEADER)).json()
        actions = [e["action"] for e in custody["custody_log"]]
        assert actions == ["created", "received", "aliquot_drawn"]

        # Specimen rejection
        rej = (
            await client.post(
                f"{API}/v1/specimens/{aliquot['id']}/reject",
                headers=API_KEY_HEADER,
                json={"condition": "hemolyzed", "reason": "Visible hemolysis after centrifugation"},
            )
        ).json()
        assert rej["status"] == "rejected"
        assert rej["condition"] == "hemolyzed"
        assert rej["rejection_reason"] == "Visible hemolysis after centrifugation"


# ---------------------------------------------------------------------------
# Results, Abnormal/Delta/Critical Flags, Verification, Amendments & PDF
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_results_flags_delta_critical_verify_amend_and_pdf(make_client):
    async with make_client("lis") as client:
        # Create a fresh CMP+CBC order for p018 (who has prior historical CBC & CMP seeded!)
        order = (
            await client.post(
                f"{API}/v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CMP", "CBC"], "priority": "stat"},
            )
        ).json()
        oid = order["id"]

        # Enter results:
        # - Na = 140.0 (N)
        # - Glucose = 185.0 (H + Delta check triggered vs p018's prior ~88 mg/dL!)
        # - K = 6.8 (HH critical panic threshold > 6.2 -> critical alert!)
        # - HGB = 6.2 (LL critical low < 7.0 -> critical alert!)
        entered = await client.post(
            f"{API}/v1/orders/{oid}/results",
            headers=API_KEY_HEADER,
            json={
                "results": [
                    {"test_code": "2951-2", "value": 140.0},
                    {"test_code": "2345-7", "value": 185.0},
                    {"test_code": "2823-3", "value": 6.8},
                    {"test_code": "718-7", "value": 6.2},
                ]
            },
        )
        assert entered.status_code == 201
        payload = entered.json()
        assert payload["status"] == "preliminary"
        by_code = {r["test_code"]: r for r in payload["results"]}
        assert by_code["2951-2"]["abnormal_flag"] == "N"
        assert by_code["2345-7"]["abnormal_flag"] == "H"
        assert by_code["2345-7"]["delta_flag"] is True
        assert by_code["2345-7"]["delta_percent"] > 50.0
        assert by_code["2345-7"]["prior_value"] is not None
        assert by_code["2823-3"]["abnormal_flag"] == "HH"
        assert by_code["2823-3"]["is_critical"] is True
        assert by_code["718-7"]["abnormal_flag"] == "LL"
        assert by_code["718-7"]["is_critical"] is True
        assert len(payload["critical_alerts"]) == 2

        # Acknowledge critical alert
        alert_id = payload["critical_alerts"][0]["id"]
        assert (
            await client.post(
                f"{API}/v1/critical-alerts/{alert_id}/acknowledge",
                headers=API_KEY_HEADER,
                json={"notes": "missing read_back_by"},
            )
        ).status_code == 400

        acked = (
            await client.post(
                f"{API}/v1/critical-alerts/{alert_id}/acknowledge",
                headers=API_KEY_HEADER,
                json={
                    "read_back_by": "Dr. Arjun Mehta (p035)",
                    "notes": "Critical K+ read back and confirmed",
                },
            )
        ).json()
        assert acked["status"] == "acknowledged"
        assert acked["read_back_by"] == "Dr. Arjun Mehta (p035)"
        assert acked["acknowledged_at"] is not None

        # Verify & release final results
        verified = (
            await client.post(
                f"{API}/v1/orders/{oid}/verify",
                headers=API_KEY_HEADER,
                json={"verified_by": "p035", "comments": "Pathologist reviewed critical K+ and HGB"},
            )
        ).json()
        assert verified["order"]["status"] == "final"
        assert verified["order"]["verified_by"] == "p035"
        assert all(r["status"] == "final" for r in verified["results"])

        # Cannot cancel a final order
        assert (
            await client.post(f"{API}/v1/orders/{oid}/cancel", headers=API_KEY_HEADER, json={})
        ).status_code == 409

        # Amend a result with audit trail
        amended = (
            await client.post(
                f"{API}/v1/orders/{oid}/amend",
                headers=API_KEY_HEADER,
                json={
                    "reason": "Repeat draw ruled out pseudohyperkalemia",
                    "results": [{"test_code": "2823-3", "value": 4.4}],
                },
            )
        ).json()
        assert amended["order"]["status"] == "amended"
        assert len(amended["order"]["amendment_history"]) == 1
        k_res = amended["results"][0]
        assert k_res["value"] == 4.4
        assert k_res["abnormal_flag"] == "N"
        assert k_res["amendment_history"][0]["previous_value"] == 6.8
        assert k_res["amendment_history"][0]["reason"] == "Repeat draw ruled out pseudohyperkalemia"

        # Download & parse real PDF lab report using pypdf
        pdf_resp = await client.get(f"{API}/v1/orders/{oid}/report.pdf", headers=API_KEY_HEADER)
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"] == "application/pdf"
        reader = pypdf.PdfReader(io.BytesIO(pdf_resp.content))
        assert len(reader.pages) >= 1
        full_text = " ".join((page.extract_text() or "").replace("\n", " ") for page in reader.pages)
        assert "Maya Chen" in full_text
        assert order["accession_number"] in full_text
        assert "185.0" in full_text
        assert "Repeat draw ruled out pseudohyperkalemia" in full_text


# ---------------------------------------------------------------------------
# Instruments & Westgard QC Rules
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_westgard_qc_rules(make_client):
    async with make_client("lis") as client:
        # Roche cobas c503 Glucose (2345-7) L2 target: mean=250.0, sd=6.0
        # 1. Within 2 SD (254.0 -> z=+0.667) -> pass
        r1 = (
            await client.post(
                f"{API}/v1/qc-runs",
                headers=API_KEY_HEADER,
                json={
                    "instrument_id": "inst-roche-c503",
                    "test_code": "2345-7",
                    "level": "L2",
                    "measured_value": 254.0,
                },
            )
        ).json()
        assert r1["qc_status"] == "pass"
        assert r1["westgard_rules"] == []

        # 2. Between 2 SD and 3 SD (264.0 -> z=+2.333) -> 1-2s warning
        client.hub.clock.advance(timedelta(minutes=5))
        r2 = (
            await client.post(
                f"{API}/v1/qc-runs",
                headers=API_KEY_HEADER,
                json={
                    "instrument_id": "inst-roche-c503",
                    "test_code": "2345-7",
                    "level": "L2",
                    "measured_value": 264.0,
                },
            )
        ).json()
        assert r2["qc_status"] == "warning"
        assert r2["westgard_rules"] == ["1-2s"]

        # 3. Second consecutive run >= +2 SD on same side (263.5 -> z=+2.25) -> 2-2s fail!
        client.hub.clock.advance(timedelta(minutes=5))
        r3 = (
            await client.post(
                f"{API}/v1/qc-runs",
                headers=API_KEY_HEADER,
                json={
                    "instrument_id": "inst-roche-c503",
                    "test_code": "2345-7",
                    "level": "L2",
                    "measured_value": 263.5,
                },
            )
        ).json()
        assert r3["qc_status"] == "fail"
        assert "2-2s" in r3["westgard_rules"]

        # 4. Single run >= 3 SD on fresh analyte (Sysmex PLT 777-3 L2: mean=75.0, sd=5.0 -> 92.0 -> z=+3.4) -> 1-3s fail!
        r4 = (
            await client.post(
                f"{API}/v1/qc-runs",
                headers=API_KEY_HEADER,
                json={
                    "instrument_id": "inst-sysmex-xn1000",
                    "test_code": "777-3",
                    "level": "L2",
                    "measured_value": 92.0,
                },
            )
        ).json()
        assert r4["qc_status"] == "fail"
        assert "1-3s" in r4["westgard_rules"]


# ---------------------------------------------------------------------------
# HL7v2 Integration & MLLP TCP Server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hl7_orm_oru_and_export(make_client):
    async with make_client("lis") as client:
        # 1. Inbound ORM^O01 (NW) as text/plain
        orm_nw = (
            "MSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016100000||ORM^O01|CTRL-ORM-101|P|2.5.1\r"
            "PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
            "ORC|NW|PLACER-9001||||||||||p035\r"
            "OBR|1|PLACER-9001||24323-8^CMP^LN|S\r"
            "DG1|1||E11.9^Type 2 diabetes^I10\r"
        )
        r = await client.post(
            f"{API}/v1/hl7/inbound",
            headers={**API_KEY_HEADER, "Content-Type": "text/plain"},
            content=orm_nw,
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ack_code"] == "AA"
        assert "MSA|AA|CTRL-ORM-101" in body["hl7_ack"]
        created_oid = body["order_id"]
        assert created_oid is not None

        # 2. Inbound ORU^R01 as JSON {"message": ...} with critical potassium value
        oru_in = (
            "MSH|^~\\&|ANALYZER|TOR|LIS|HALCYON|20261016103000||ORU^R01|CTRL-ORU-202|P|2.5.1\r"
            "PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
            f"OBR|1|PLACER-9001|{created_oid}|24323-8^CMP^LN\r"
            "OBX|1|NM|2823-3^Potassium^LN||6.7|mmol/L|3.5-5.1|HH|||P\r"
            "OBX|2|NM|2345-7^Glucose^LN||94.0|mg/dL|70-99|N|||P\r"
        )
        r2 = await client.post(
            f"{API}/v1/hl7/inbound",
            headers=API_KEY_HEADER,
            json={"message": oru_in},
        )
        assert r2.status_code == 200
        assert r2.json()["ack_code"] == "AA"
        assert "MSA|AA|CTRL-ORU-202" in r2.json()["hl7_ack"]

        # Verify critical alert was auto-created
        alerts = (
            await client.get(f"{API}/v1/critical-alerts?patient_mrn=p018", headers=API_KEY_HEADER)
        ).json()["data"]
        assert any(a["order_id"] == created_oid and a["test_code"] == "2823-3" for a in alerts)

        # 3. Export outbound ORU^R01
        oru_out = await client.get(f"{API}/v1/orders/{created_oid}/hl7/oru", headers=API_KEY_HEADER)
        assert oru_out.status_code == 200
        segs = [s for s in oru_out.text.split("\r") if s]
        prefixes = [s.split("|")[0] for s in segs]
        assert prefixes[:4] == ["MSH", "PID", "ORC", "OBR"]
        assert "OBX" in prefixes
        assert "NTE" in prefixes
        assert any("2823-3^Potassium^LN||6.7|mmol/L" in s for s in segs)

        # 4. Inbound ORM^O01 (CA) cancels order
        orm_ca = (
            "MSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016110000||ORM^O01|CTRL-CA-303|P|2.5.1\r"
            "PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
            f"ORC|CA|PLACER-9001|{created_oid}\r"
        )
        r3 = await client.post(
            f"{API}/v1/hl7/inbound",
            headers={**API_KEY_HEADER, "Content-Type": "text/plain"},
            content=orm_ca,
        )
        assert r3.status_code == 200
        assert r3.json()["ack_code"] == "AA"
        assert (await client.get(f"{API}/v1/orders/{created_oid}", headers=API_KEY_HEADER)).json()[
            "status"
        ] == "cancelled"

        # 5. Malformed HL7 returns AR
        bad = await client.post(
            f"{API}/v1/hl7/inbound",
            headers={**API_KEY_HEADER, "Content-Type": "text/plain"},
            content="NOT_HL7_DATA",
        )
        assert bad.status_code == 200
        assert bad.json()["ack_code"] == "AR"

        # 6. Audit log has inbound + outbound records
        audit = (await client.get(f"{API}/v1/hl7/messages", headers=API_KEY_HEADER)).json()["data"]
        assert any(m["direction"] == "inbound" and m["control_id"] == "CTRL-ORM-101" for m in audit)
        assert any(m["direction"] == "outbound" and m["order_id"] == created_oid for m in audit)


@pytest.mark.asyncio
async def test_mllp_tcp_server(make_hub):
    hub = make_hub("lis")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        token = await mint(client, API)

    async with lis_mllp_server(hub, token) as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        msg = (
            b"MSH|^~\\&|EMR|TOR|LIS|HALCYON|20261016120000||ORM^O01|MLLP-777|P|2.5.1\r"
            b"PID|1||p018^^^HALCYON^MRN||Chen^Maya\r"
            b"ORC|NW|PLC-MLLP-777||||||||||p035\r"
            b"OBR|1|PLC-MLLP-777||58410-2^CBC^LN|S\r"
        )
        writer.write(b"\x0b" + msg + b"\x1c\r")
        await writer.drain()
        raw_ack = await reader.readuntil(b"\x1c\r")
        assert raw_ack.startswith(b"\x0bMSH|")
        assert b"MSA|AA|MLLP-777" in raw_ack
        writer.close()
        await writer.wait_closed()

    # Confirm order was created in LIS store
    assert hub.context("lis").store["orders"].first(placer_order_number="PLC-MLLP-777") is not None


# ---------------------------------------------------------------------------
# FHIR R4 Lab Facade & OperationOutcome Errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fhir_r4_facade_and_operation_outcome(make_client):
    async with make_client("lis") as client:
        # CapabilityStatement (unauthenticated metadata endpoint)
        meta = await client.get(f"{FHIR}/fhir/R4/metadata")
        assert meta.status_code == 200
        assert "application/fhir+json" in meta.headers["content-type"]
        assert meta.json()["resourceType"] == "CapabilityStatement"
        assert meta.json()["fhirVersion"] == "4.0.1"

        # 401 on FHIR returns OperationOutcome
        unauth = await client.get(f"{FHIR}/fhir/R4/Patient")
        assert unauth.status_code == 401
        assert "application/fhir+json" in unauth.headers["content-type"]
        assert unauth.json()["resourceType"] == "OperationOutcome"

        # 404 on FHIR returns OperationOutcome
        not_found = await client.get(f"{FHIR}/fhir/R4/Patient/nonexistent", headers=API_KEY_HEADER)
        assert not_found.status_code == 404
        assert not_found.json()["resourceType"] == "OperationOutcome"

        # Patient read & search
        p_resp = await client.get(f"{FHIR}/fhir/R4/Patient/p018", headers=API_KEY_HEADER)
        assert p_resp.status_code == 200
        assert p_resp.json()["resourceType"] == "Patient"
        assert p_resp.json()["name"][0]["text"] == "Maya Chen"

        p_bundle = (await client.get(f"{FHIR}/fhir/R4/Patient?_count=10", headers=API_KEY_HEADER)).json()
        assert p_bundle["resourceType"] == "Bundle"
        assert p_bundle["type"] == "searchset"
        assert p_bundle["total"] == 45
        assert len(p_bundle["entry"]) == 10
        next_link = next(lk["url"] for lk in p_bundle["link"] if lk["relation"] == "next")
        assert next_link.startswith(f"{FHIR}/fhir/R4/Patient?")

        # POST ServiceRequest -> creates real LIS order
        sr_create = await client.post(
            f"{FHIR}/fhir/R4/ServiceRequest",
            headers=API_KEY_HEADER,
            json={
                "resourceType": "ServiceRequest",
                "status": "active",
                "intent": "order",
                "priority": "stat",
                "code": {"coding": [{"system": "http://loinc.org", "code": "10839-9"}]},
                "subject": {"reference": "Patient/p018"},
                "requester": {"reference": "Practitioner/p035"},
                "reasonCode": [
                    {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "R07.9"}]}
                ],
            },
        )
        assert sr_create.status_code == 201
        sr = sr_create.json()
        assert sr["resourceType"] == "ServiceRequest"
        assert sr["priority"] == "stat"
        assert (await client.get(f"{API}/v1/orders/{sr['id']}", headers=API_KEY_HEADER)).status_code == 200

        # Specimen search
        spec_bundle = (
            await client.get(f"{FHIR}/fhir/R4/Specimen?patient=p018", headers=API_KEY_HEADER)
        ).json()
        assert spec_bundle["total"] >= 4

        # Observation search with filters
        obs_bundle = (
            await client.get(
                f"{FHIR}/fhir/R4/Observation?patient=Patient/p018&code=6690-2&status=final&category=laboratory",
                headers=API_KEY_HEADER,
            )
        ).json()
        assert obs_bundle["total"] >= 1
        assert obs_bundle["entry"][0]["resource"]["code"]["coding"][0]["code"] == "6690-2"

        # DiagnosticReport search with _include=DiagnosticReport:result
        dr_bundle = (
            await client.get(
                f"{FHIR}/fhir/R4/DiagnosticReport?patient=p018&status=final&_include=DiagnosticReport:result",
                headers=API_KEY_HEADER,
            )
        ).json()
        assert dr_bundle["total"] >= 2
        modes = {e["search"]["mode"] for e in dr_bundle["entry"]}
        assert modes == {"match", "include"}
        inc_types = {
            e["resource"]["resourceType"] for e in dr_bundle["entry"] if e["search"]["mode"] == "include"
        }
        assert inc_types == {"Observation"}


# ---------------------------------------------------------------------------
# Webhooks, HMAC Signatures, Control-Plane Actions, Pagination, Faults & Reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhooks_and_hmac_signatures(make_client):
    received: list[tuple[dict[str, str], bytes]] = []

    async def sink(request: Request) -> JSONResponse:
        received.append((dict(request.headers), await request.body()))
        return JSONResponse({"ok": True})

    receiver = Starlette(routes=[Route("/lis-hook", sink, methods=["POST"])])

    async with make_client("lis") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)
        secret = "whsec_test_signing_key_123"
        sub = (
            await client.post(
                f"{API}/v1/webhooks",
                headers=API_KEY_HEADER,
                json={"url": "https://consumer.example/lis-hook", "secret": secret},
            )
        ).json()
        assert sub["id"].startswith("wh_")

        # Trigger full lifecycle events
        order = (
            await client.post(
                f"{API}/v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p018", "panels": ["CMP"]},
            )
        ).json()
        await client.post(
            f"{API}/v1/specimens/{order['specimen_id']}/receive", headers=API_KEY_HEADER, json={}
        )
        res = (
            await client.post(
                f"{API}/v1/orders/{order['id']}/results",
                headers=API_KEY_HEADER,
                json={"results": [{"test_code": "2823-3", "value": 6.9}]},
            )
        ).json()
        alert_id = res["critical_alerts"][0]["id"]
        await client.post(
            f"{API}/v1/critical-alerts/{alert_id}/acknowledge",
            headers=API_KEY_HEADER,
            json={"read_back_by": "p035"},
        )
        await client.post(f"{API}/v1/orders/{order['id']}/verify", headers=API_KEY_HEADER, json={})
        await client.post(
            f"{API}/v1/orders/{order['id']}/amend",
            headers=API_KEY_HEADER,
            json={"reason": "Re-tested", "results": [{"test_code": "2823-3", "value": 4.5}]},
        )

        # Verify all signatures and event types
        events_seen: set[str] = set()
        for hdrs, raw_body in received:
            sig_header = hdrs["x-lis-signature"]
            parts = dict(part.split("=", 1) for part in sig_header.split(","))
            expected = hmac_sha256_hex(secret, f"{parts['t']}.".encode() + raw_body)
            assert parts["v1"] == expected
            events_seen.add(json.loads(raw_body)["type"])

        assert {
            "order.created",
            "specimen.received",
            "result.preliminary",
            "critical_value.detected",
            "critical_value.acknowledged",
            "result.final",
            "result.amended",
        }.issubset(events_seen)

        # Delete webhook
        del_r = await client.delete(f"{API}/v1/webhooks/{sub['id']}", headers=API_KEY_HEADER)
        assert del_r.status_code == 204
        assert (await client.get(f"{API}/v1/webhooks", headers=API_KEY_HEADER)).json()["total"] == 0


@pytest.mark.asyncio
async def test_actions_pagination_faults_and_reset(make_client):
    async with make_client("lis") as client:
        # 1. Control-plane actions
        order = (
            await client.post(
                f"{API}/v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p001", "panels": ["CMP"]},
            )
        ).json()
        oid = order["id"]

        r = await client.post(f"{API}/_emulator/actions/receive_specimen", json={"order_id": oid})
        assert r.status_code == 200
        assert r.json()["status"] == "received"

        r = await client.post(
            f"{API}/_emulator/actions/post_instrument_result",
            json={"order_id": oid, "test_code": "2345-7", "value": 92.0},
        )
        assert r.status_code == 200
        assert r.json()["results"][0]["abnormal_flag"] == "N"

        r = await client.post(
            f"{API}/_emulator/actions/trigger_critical_value",
            json={"order_id": oid, "test_code": "2823-3"},
        )
        assert r.status_code == 200
        assert len(r.json()["critical_alerts"]) == 1
        assert r.json()["results"][0]["abnormal_flag"] == "HH"

        r = await client.post(f"{API}/_emulator/actions/verify_results", json={"order_id": oid})
        assert r.status_code == 200
        assert r.json()["order"]["status"] == "final"

        # Reject specimen action on a separate order
        order2 = (
            await client.post(
                f"{API}/v1/orders",
                headers=API_KEY_HEADER,
                json={"patient_mrn": "p002", "panels": ["CBC"]},
            )
        ).json()
        r = await client.post(
            f"{API}/_emulator/actions/reject_specimen",
            json={"order_id": order2["id"], "condition": "clotted", "reason": "Clot detected in EDTA tube"},
        )
        assert r.status_code == 200
        assert r.json()["status"] == "rejected"
        assert r.json()["condition"] == "clotted"

        # 2. Cursor pagination across /v1/patients (45 patients, limit=12)
        collected_mrns: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            params = {"limit": "12"}
            if cursor:
                params["cursor"] = cursor
            page = (await client.get(f"{API}/v1/patients", headers=API_KEY_HEADER, params=params)).json()
            pages += 1
            collected_mrns.extend(p["mrn"] for p in page["data"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            cursor = page["next_cursor"]
        assert pages == 4
        assert len(collected_mrns) == 45
        assert len(set(collected_mrns)) == 45

        # Invalid limit / cursor -> 400
        assert (await client.get(f"{API}/v1/patients?limit=999", headers=API_KEY_HEADER)).status_code == 400
        assert (await client.get(f"{API}/v1/patients?cursor=!!!", headers=API_KEY_HEADER)).status_code == 400

        # 3. Fault injection respects REST vs FHIR envelopes
        await client.post(f"{API}/_emulator/faults", json={"path": "/v1/orders", "status": 503, "times": 1})
        f_rest = await client.get(f"{API}/v1/orders", headers=API_KEY_HEADER)
        assert f_rest.status_code == 503
        assert "error" in f_rest.json()

        await client.post(
            f"{API}/_emulator/faults", json={"path": "/fhir/R4/Patient", "status": 503, "times": 1}
        )
        f_fhir = await client.get(f"{FHIR}/fhir/R4/Patient", headers=API_KEY_HEADER)
        assert f_fhir.status_code == 503
        assert "application/fhir+json" in f_fhir.headers["content-type"]
        assert f_fhir.json()["resourceType"] == "OperationOutcome"

        # 4. Reset restores seeded order count (30)
        assert (await client.get(f"{API}/v1/orders", headers=API_KEY_HEADER)).json()["total"] == 32
        reset = await client.post(f"{API}/_emulator/reset")
        assert reset.status_code == 200
        assert (await client.get(f"{API}/v1/orders", headers=API_KEY_HEADER)).json()["total"] == 30


@pytest.mark.asyncio
async def test_fhir_rbac_isolation_and_seed_determinism(make_client):
    async with make_client("lis") as client:
        maya_tok = await mint(client, API, user="p018")
        # Maya can read her own FHIR Patient, gets 403 OperationOutcome for p001
        assert (await client.get(f"{FHIR}/fhir/R4/Patient/p018", headers=bearer(maya_tok))).status_code == 200
        denied = await client.get(f"{FHIR}/fhir/R4/Patient/p001", headers=bearer(maya_tok))
        assert denied.status_code == 403
        assert denied.json()["resourceType"] == "OperationOutcome"

        # Maya cannot create a FHIR ServiceRequest for p001
        denied_sr = await client.post(
            f"{FHIR}/fhir/R4/ServiceRequest",
            headers=bearer(maya_tok),
            json={
                "resourceType": "ServiceRequest",
                "status": "active",
                "intent": "order",
                "code": {"coding": [{"system": "http://loinc.org", "code": "58410-2"}]},
                "subject": {"reference": "Patient/p001"},
            },
        )
        assert denied_sr.status_code == 403
        assert denied_sr.json()["resourceType"] == "OperationOutcome"

    # Seed determinism across independent hubs
    hub_a = EmulatorHub(providers=["lis"], anchor="2026-10-16")
    hub_b = EmulatorHub(providers=["lis"], anchor="2026-10-16")
    ids_a = [o["id"] for o in hub_a.context("lis").store["orders"].values()]
    ids_b = [o["id"] for o in hub_b.context("lis").store["orders"].values()]
    assert ids_a == ids_b
    assert len(ids_a) == 30
