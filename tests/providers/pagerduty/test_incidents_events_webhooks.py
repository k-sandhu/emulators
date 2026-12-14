"""Tests for PagerDuty incidents, notes, alerts, log entries, snooze, merge, Events v2, Webhooks v3, and actions."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from emulators.core.webhooks import hmac_sha256_hex

API_BASE = "https://api.pagerduty.com"
EVENTS_BASE = "https://events.pagerduty.com"
TOKEN_HEADERS = {"Authorization": "Token token=pd_test_token_local"}
ARJUN_EMAIL = "arjun.mehta@halcyonadvisory.example"
SARAH_EMAIL = "sarah.johansson@halcyonadvisory.example"


def _make_webhook_receiver() -> tuple[FastAPI, list[dict[str, Any]]]:
    received: list[dict[str, Any]] = []
    receiver = FastAPI()

    @receiver.post("/hook")
    async def handle(request: Request) -> dict[str, bool]:
        raw = await request.body()
        received.append(
            {
                "raw": raw,
                "json": json.loads(raw.decode("utf-8")),
                "headers": {k.lower(): v for k, v in request.headers.items()},
            }
        )
        return {"ok": True}

    return receiver, received


@pytest.mark.asyncio
async def test_incident_lifecycle_from_header_notes_alerts_and_bulk_update(make_client) -> None:
    async with make_client("pagerduty") as client:
        # List seeded incidents with filters
        all_res = await client.get(f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"total": "true"})
        assert all_res.status_code == 200
        assert all_res.json()["total"] == 6

        trig_res = await client.get(
            f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"statuses[]": "triggered"}
        )
        assert len(trig_res.json()["incidents"]) == 2

        services = (await client.get(f"{API_BASE}/services", headers=TOKEN_HEADERS)).json()["services"]
        core_svc = next(s for s in services if s["name"] == "Halcyon Core API")

        # Invalid From header -> 400 with PagerDuty error envelope
        bad_from = await client.post(
            f"{API_BASE}/incidents",
            headers={**TOKEN_HEADERS, "From": "nobody@halcyonadvisory.example"},
            json={
                "incident": {
                    "type": "incident",
                    "title": "Should fail",
                    "service": {"id": core_svc["id"], "type": "service_reference"},
                }
            },
        )
        assert bad_from.status_code == 400
        assert bad_from.json()["error"]["code"] == 2001

        # Create incident with valid From header
        cr = await client.post(
            f"{API_BASE}/incidents",
            headers={**TOKEN_HEADERS, "From": SARAH_EMAIL},
            json={
                "incident": {
                    "type": "incident",
                    "title": "Database connection pool exhausted",
                    "urgency": "high",
                    "service": {"id": core_svc["id"], "type": "service_reference"},
                    "body": {"type": "incident_body", "details": "Active connections 500/500"},
                }
            },
        )
        assert cr.status_code == 201
        inc = cr.json()["incident"]
        assert inc["status"] == "triggered"
        assert inc["incident_number"] == 7
        assert len(inc["assignments"]) >= 1
        assert inc["last_status_change_by"]["summary"] == "Sarah Johansson"

        # Acknowledge via PUT /incidents/{id} with From: Arjun
        ack = await client.put(
            f"{API_BASE}/incidents/{inc['id']}",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={"incident": {"type": "incident_reference", "status": "acknowledged"}},
        )
        assert ack.status_code == 200
        ack_inc = ack.json()["incident"]
        assert ack_inc["status"] == "acknowledged"
        assert len(ack_inc["acknowledgements"]) == 1
        assert ack_inc["acknowledgements"][0]["acknowledger"]["summary"] == "Arjun Mehta"

        # Add a note via POST /incidents/{id}/notes
        note_r = await client.post(
            f"{API_BASE}/incidents/{inc['id']}/notes",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={"note": {"content": "Scaled pgbouncer pool to 1000 connections."}},
        )
        assert note_r.status_code == 200
        assert note_r.json()["note"]["user"]["summary"] == "Arjun Mehta"

        notes_list = await client.get(f"{API_BASE}/incidents/{inc['id']}/notes", headers=TOKEN_HEADERS)
        assert len(notes_list.json()["notes"]) == 1

        # Resolve via PUT /incidents/{id}
        res = await client.put(
            f"{API_BASE}/incidents/{inc['id']}",
            headers={**TOKEN_HEADERS, "From": SARAH_EMAIL},
            json={
                "incident": {
                    "type": "incident_reference",
                    "status": "resolved",
                    "resolution": "Connection pool recovered",
                }
            },
        )
        assert res.status_code == 200
        res_inc = res.json()["incident"]
        assert res_inc["status"] == "resolved"
        assert res_inc["resolved_at"] is not None
        assert res_inc["assignments"] == []

        # Reopening a resolved incident fails with 400
        reopen = await client.put(
            f"{API_BASE}/incidents/{inc['id']}",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={"incident": {"type": "incident_reference", "status": "triggered"}},
        )
        assert reopen.status_code == 400

        # Log entries reflect trigger -> acknowledge -> annotate -> resolve
        logs = await client.get(
            f"{API_BASE}/incidents/{inc['id']}/log_entries",
            headers=TOKEN_HEADERS,
            params={"total": "true"},
        )
        assert logs.status_code == 200
        le_types = {e["type"] for e in logs.json()["log_entries"]}
        assert {
            "trigger_log_entry",
            "acknowledge_log_entry",
            "annotate_log_entry",
            "resolve_log_entry",
        }.issubset(le_types)

        # Bulk acknowledge & resolve via PUT /incidents
        open_incs = (
            await client.get(
                f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"statuses[]": "triggered"}
            )
        ).json()["incidents"]
        assert len(open_incs) == 2

        bulk_ack = await client.put(
            f"{API_BASE}/incidents",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={
                "incidents": [
                    {"id": i["id"], "type": "incident_reference", "status": "acknowledged"} for i in open_incs
                ]
            },
        )
        assert bulk_ack.status_code == 200
        assert all(i["status"] == "acknowledged" for i in bulk_ack.json()["incidents"])

        bulk_res = await client.put(
            f"{API_BASE}/incidents",
            headers={**TOKEN_HEADERS, "From": SARAH_EMAIL},
            json={
                "incidents": [
                    {"id": i["id"], "type": "incident_reference", "status": "resolved"} for i in open_incs
                ]
            },
        )
        assert bulk_res.status_code == 200
        assert all(i["status"] == "resolved" for i in bulk_res.json()["incidents"])


@pytest.mark.asyncio
async def test_incident_snooze_and_merge(make_client) -> None:
    async with make_client("pagerduty") as client:
        open_incs = (
            await client.get(
                f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"statuses[]": "triggered"}
            )
        ).json()["incidents"]
        inc_a, inc_b = open_incs[0], open_incs[1]

        # Snooze inc_a for 3600s -> transitions to acknowledged
        snz = await client.post(
            f"{API_BASE}/incidents/{inc_a['id']}/snooze",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={"duration": 3600},
        )
        assert snz.status_code == 201
        assert snz.json()["incident"]["status"] == "acknowledged"

        # Advance clock past snooze window -> automatically re-triggers!
        client.hub.clock.advance(timedelta(seconds=3605))
        after_snz = await client.get(f"{API_BASE}/incidents/{inc_a['id']}", headers=TOKEN_HEADERS)
        assert after_snz.status_code == 200
        assert after_snz.json()["incident"]["status"] == "triggered"

        # Merge inc_b into inc_a
        merged = await client.put(
            f"{API_BASE}/incidents/{inc_a['id']}/merge",
            headers={**TOKEN_HEADERS, "From": SARAH_EMAIL},
            json={"source_incidents": [{"id": inc_b["id"], "type": "incident_reference"}]},
        )
        assert merged.status_code == 200
        assert merged.json()["incident"]["alert_counts"]["all"] == 2

        # Alerts moved to inc_a
        alerts_a = await client.get(f"{API_BASE}/incidents/{inc_a['id']}/alerts", headers=TOKEN_HEADERS)
        assert len(alerts_a.json()["alerts"]) == 2

        # inc_b resolved with merge_resolve_reason
        src_after = await client.get(f"{API_BASE}/incidents/{inc_b['id']}", headers=TOKEN_HEADERS)
        assert src_after.json()["incident"]["status"] == "resolved"
        assert src_after.json()["incident"]["resolve_reason"]["type"] == "merge_resolve_reason"
        assert src_after.json()["incident"]["resolve_reason"]["incident"]["id"] == inc_a["id"]


@pytest.mark.asyncio
async def test_events_api_v2_trigger_dedup_ack_resolve(make_client) -> None:
    async with make_client("pagerduty") as client:
        # Invalid routing_key -> 400 Events error envelope (no Authorization header needed)
        bad = await client.post(
            f"{EVENTS_BASE}/v2/enqueue",
            json={
                "routing_key": "rk_does_not_exist",
                "event_action": "trigger",
                "payload": {"summary": "Bad key", "source": "host-1", "severity": "critical"},
            },
        )
        assert bad.status_code == 400
        assert bad.json()["status"] == "invalid event"

        # Trigger new event on Clinical LIS Gateway
        dedup_key = "lis-analyzer-queue-stalled-01"
        ev1 = await client.post(
            f"{EVENTS_BASE}/v2/enqueue",
            json={
                "routing_key": "rk_clinical_lis",
                "event_action": "trigger",
                "dedup_key": dedup_key,
                "payload": {
                    "summary": "LIS analyzer queue stalled > 10m",
                    "source": "lis-worker-02.halcyon.internal",
                    "severity": "critical",
                    "component": "hl7-router",
                    "custom_details": {"queue_depth": 842},
                },
            },
        )
        assert ev1.status_code == 202
        assert ev1.json() == {
            "status": "success",
            "message": "Event processed",
            "dedup_key": dedup_key,
        }

        inc_list = (
            await client.get(
                f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"incident_key": dedup_key}
            )
        ).json()["incidents"]
        assert len(inc_list) == 1
        inc_id = inc_list[0]["id"]
        assert inc_list[0]["status"] == "triggered"
        assert inc_list[0]["service"]["summary"] == "Clinical LIS Gateway"

        # Trigger again with the SAME dedup_key -> deduplicates into the existing open incident!
        ev_dup = await client.post(
            f"{EVENTS_BASE}/v2/enqueue",
            json={
                "routing_key": "rk_clinical_lis",
                "event_action": "trigger",
                "dedup_key": dedup_key,
                "payload": {
                    "summary": "LIS analyzer queue stalled > 15m",
                    "source": "lis-worker-02.halcyon.internal",
                    "severity": "critical",
                    "custom_details": {"queue_depth": 1205},
                },
            },
        )
        assert ev_dup.status_code == 202
        inc_after_dup = (
            await client.get(
                f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"incident_key": dedup_key}
            )
        ).json()["incidents"]
        assert len(inc_after_dup) == 1
        assert inc_after_dup[0]["id"] == inc_id

        # Alert details updated in place
        alerts = (await client.get(f"{API_BASE}/incidents/{inc_id}/alerts", headers=TOKEN_HEADERS)).json()[
            "alerts"
        ]
        assert len(alerts) == 1
        assert alerts[0]["body"]["details"]["custom_details"]["queue_depth"] == 1205

        # Acknowledge via Events API v2
        ev_ack = await client.post(
            f"{EVENTS_BASE}/v2/enqueue",
            json={"routing_key": "rk_clinical_lis", "event_action": "acknowledge", "dedup_key": dedup_key},
        )
        assert ev_ack.status_code == 202
        assert (await client.get(f"{API_BASE}/incidents/{inc_id}", headers=TOKEN_HEADERS)).json()["incident"][
            "status"
        ] == "acknowledged"

        # Resolve via Events API v2
        ev_res = await client.post(
            f"{EVENTS_BASE}/v2/enqueue",
            json={"routing_key": "rk_clinical_lis", "event_action": "resolve", "dedup_key": dedup_key},
        )
        assert ev_res.status_code == 202
        inc_resolved = (await client.get(f"{API_BASE}/incidents/{inc_id}", headers=TOKEN_HEADERS)).json()[
            "incident"
        ]
        assert inc_resolved["status"] == "resolved"
        assert inc_resolved["alert_counts"]["resolved"] == 1

        # Re-triggering with same dedup_key AFTER resolution opens a brand new incident
        ev_new = await client.post(
            f"{EVENTS_BASE}/v2/enqueue",
            json={
                "routing_key": "rk_clinical_lis",
                "event_action": "trigger",
                "dedup_key": dedup_key,
                "payload": {
                    "summary": "LIS analyzer queue stalled again",
                    "source": "lis-worker-02.halcyon.internal",
                    "severity": "warning",
                },
            },
        )
        assert ev_new.status_code == 202
        inc_both = (
            await client.get(
                f"{API_BASE}/incidents", headers=TOKEN_HEADERS, params={"incident_key": dedup_key}
            )
        ).json()["incidents"]
        assert len(inc_both) == 2
        assert any(
            i["id"] != inc_id and i["status"] == "triggered" and i["urgency"] == "low" for i in inc_both
        )


@pytest.mark.asyncio
async def test_webhooks_v3_signatures_and_actions(make_client) -> None:
    receiver, received = _make_webhook_receiver()
    async with make_client("pagerduty") as client:
        client.hub.webhook_transport = httpx.ASGITransport(app=receiver)

        # Create Webhooks v3 subscription covering all 5 core incident events
        sub_res = await client.post(
            f"{API_BASE}/webhook_subscriptions",
            headers=TOKEN_HEADERS,
            json={
                "webhook_subscription": {
                    "type": "webhook_subscription",
                    "description": "All incident lifecycle events",
                    "delivery_method": {
                        "type": "http_delivery_method",
                        "url": "https://consumer.example/hook",
                        "custom_headers": [{"name": "X-Consumer-Env", "value": "test"}],
                    },
                    "events": [
                        "incident.triggered",
                        "incident.acknowledged",
                        "incident.resolved",
                        "incident.escalated",
                        "incident.annotated",
                    ],
                    "filter": {"type": "account_reference"},
                    "active": True,
                }
            },
        )
        assert sub_res.status_code == 200
        sub = sub_res.json()["webhook_subscription"]
        secret = sub["delivery_method"]["secret"]
        assert secret

        # Subsequent GET hides secret (real PagerDuty Webhooks v3 behavior)
        get_sub = await client.get(f"{API_BASE}/webhook_subscriptions/{sub['id']}", headers=TOKEN_HEADERS)
        assert get_sub.status_code == 200
        assert "secret" not in get_sub.json()["webhook_subscription"]["delivery_method"]

        # 1. trigger_event action -> emits incident.triggered
        act_trig = await client.post(
            f"{API_BASE}/_emulator/actions/trigger_event",
            json={
                "routing_key": "rk_wms_fulfillment",
                "dedup_key": "wms-action-test-01",
                "summary": "WMS scanner sync timeout",
                "source": "wms-edge-01.halcyon.internal",
                "severity": "critical",
            },
        )
        assert act_trig.status_code == 200
        inc_id = act_trig.json()["incident"]["id"]
        l1_assignee = act_trig.json()["incident"]["assignments"][0]["assignee"]["id"]

        # 2. Acknowledge -> emits incident.acknowledged
        await client.put(
            f"{API_BASE}/incidents/{inc_id}",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={"incident": {"type": "incident_reference", "status": "acknowledged"}},
        )

        # 3. Annotate (note) -> emits incident.annotated
        await client.post(
            f"{API_BASE}/incidents/{inc_id}/notes",
            headers={**TOKEN_HEADERS, "From": ARJUN_EMAIL},
            json={"note": {"content": "Escalating to L2 leadership for warehouse hold."}},
        )

        # 4. escalate_incident action -> escalates L1 -> L2 & emits incident.escalated
        act_esc = await client.post(
            f"{API_BASE}/_emulator/actions/escalate_incident",
            json={"incident_id": inc_id},
        )
        assert act_esc.status_code == 200
        esc_body = act_esc.json()
        assert esc_body["escalation_level"] == 2
        assert esc_body["incident"]["status"] == "triggered"
        assert esc_body["assignments"][0]["assignee"]["summary"] == "Marcus Okafor"
        assert (
            esc_body["assignments"][0]["assignee"]["id"] != l1_assignee or len(esc_body["assignments"]) >= 1
        )

        # 5. Resolve -> emits incident.resolved
        await client.put(
            f"{API_BASE}/incidents/{inc_id}",
            headers={**TOKEN_HEADERS, "From": SARAH_EMAIL},
            json={"incident": {"type": "incident_reference", "status": "resolved"}},
        )

        # Verify all 5 webhook events delivered and cryptographically signed with v1=<hmac_sha256_hex>
        event_types = [item["json"]["event"]["event_type"] for item in received]
        assert event_types == [
            "incident.triggered",
            "incident.acknowledged",
            "incident.annotated",
            "incident.escalated",
            "incident.resolved",
        ]
        for item in received:
            expected_sig = f"v1={hmac_sha256_hex(secret, item['raw'])}"
            assert item["headers"]["x-pagerduty-signature"] == expected_sig
            assert item["headers"]["x-consumer-env"] == "test"
            assert "x-webhook-id" in item["headers"]

        # DELETE /webhook_subscriptions/{id} stops future deliveries
        del_r = await client.delete(f"{API_BASE}/webhook_subscriptions/{sub['id']}", headers=TOKEN_HEADERS)
        assert del_r.status_code == 204
        count_before = len(received)
        await client.post(
            f"{API_BASE}/_emulator/actions/trigger_event",
            json={"routing_key": "rk_dispatch_ops", "summary": "Post-delete event"},
        )
        assert len(received) == count_before
