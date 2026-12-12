"""Tests for Onfleet auto-assign, dispatch, route plans, 2-opt optimizer, webhooks, actions, and faults."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import httpx

BASE = "https://onfleet.com"
AUTH = ("onfleet_test_key_local", "")


def _dest(lng: float, lat: float, city: str = "Toronto") -> dict[str, Any]:
    return {
        "address": {
            "number": "10",
            "street": "Front Street",
            "city": city,
            "state": "ON",
            "postalCode": "M5J 1E6",
            "country": "Canada",
        },
        "location": [lng, lat],
    }


async def test_auto_assign_distance_load_and_capacity(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        to_team = next(t for t in teams if "Toronto" in t["name"])

        # Create a dedicated fresh team with two on-duty workers at distinct known locations & capacities
        t_team = (await c.post(f"{BASE}/api/v2/teams", json={"name": "AutoAssign Squad"})).json()
        w_west = (
            await c.post(
                f"{BASE}/api/v2/workers",
                json={
                    "name": "West Driver",
                    "phone": "+14165550131",
                    "teams": [t_team["id"]],
                    "onDuty": True,
                    "capacity": 5,
                    "location": [-79.50, 43.65],
                    "vehicle": {"type": "CAR"},
                },
            )
        ).json()
        w_east = (
            await c.post(
                f"{BASE}/api/v2/workers",
                json={
                    "name": "East Driver",
                    "phone": "+14165550132",
                    "teams": [t_team["id"]],
                    "onDuty": True,
                    "capacity": 5,
                    "location": [-79.25, 43.65],
                    "vehicle": {"type": "CAR"},
                },
            )
        ).json()

        # Distance mode: task near West Driver goes to West Driver; oversized task stays unassigned
        t_west = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={"destination": _dest(-79.49, 43.65), "quantity": 3},
            )
        ).json()
        t_east = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={"destination": _dest(-79.26, 43.65), "quantity": 3},
            )
        ).json()
        t_heavy = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={"destination": _dest(-79.49, 43.65), "quantity": 10},
            )
        ).json()

        res = (
            await c.post(
                f"{BASE}/api/v2/tasks/autoAssign",
                json={
                    "tasks": [t_west["id"], t_east["id"], t_heavy["id"]],
                    "options": {"mode": "distance", "team": t_team["id"], "maxAssignedTaskCount": 2},
                },
            )
        ).json()
        assert res["assignedTasksCount"] == 2
        assert res["assignedTasks"][t_west["id"]] == w_west["id"]
        assert res["assignedTasks"][t_east["id"]] == w_east["id"]
        assert res["unassignedTasks"] == [t_heavy["id"]]

        # Load mode with maxAssignedTaskCount=1 keeps extra tasks unassigned when full
        t_extra = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={"destination": _dest(-79.49, 43.65), "quantity": 1},
            )
        ).json()
        res_capped = (
            await c.post(
                f"{BASE}/api/v2/tasks/autoAssign",
                json={
                    "tasks": [t_extra["id"]],
                    "options": {"mode": "load", "team": t_team["id"], "maxAssignedTaskCount": 1},
                },
            )
        ).json()
        assert res_capped["assignedTasksCount"] == 0
        assert res_capped["unassignedTasks"] == [t_extra["id"]]

        # Inline autoAssign on POST /tasks using load mode
        inline_t = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={
                    "destination": _dest(-79.38, 43.65),
                    "quantity": 1,
                    "autoAssign": {"mode": "load", "team": to_team["id"]},
                },
            )
        ).json()
        assert inline_t["state"] == 1
        assert inline_t["worker"] in to_team["workers"]


async def test_team_estimate_and_auto_dispatch(make_client: Any) -> None:
    events: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(200, text=req.url.params.get("check", ""))
        events.append(json.loads(req.content))
        return httpx.Response(200)

    async with make_client("onfleet", auth=AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(handler)
        for trig in (9, 16):
            assert (
                await c.post(
                    f"{BASE}/api/v2/webhooks",
                    json={"url": "https://dispatch.halcyon.example/hook", "trigger": trig},
                )
            ).status_code == 200

        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        to_team = next(t for t in teams if "Toronto" in t["name"])

        # Delivery estimate with pickup + dropoff
        est = (
            await c.post(
                f"{BASE}/api/v2/teams/{to_team['id']}/estimate",
                json={
                    "pickupLocation": [-79.385, 43.650],
                    "dropoffLocation": [-79.370, 43.655],
                    "serviceTime": 180,
                },
            )
        ).json()
        assert est["workerId"] in to_team["workers"]
        assert est["dropoffTime"] > est["pickupTime"]
        assert est["distanceMeters"] > 0
        assert len(est["steps"]) == 2

        # Queue 3 unassigned tasks in Toronto team container and run auto-dispatch
        t_ids = []
        for lng, lat in ((-79.390, 43.648), (-79.375, 43.652), (-79.382, 43.660)):
            t = (
                await c.post(
                    f"{BASE}/api/v2/tasks",
                    json={
                        "destination": _dest(lng, lat),
                        "quantity": 1,
                        "container": {"type": "TEAM", "team": to_team["id"]},
                    },
                )
            ).json()
            t_ids.append(t["id"])

        dispatch = (
            await c.post(
                f"{BASE}/api/v2/teams/{to_team['id']}/dispatch",
                json={"maxTasksPerRoute": 10},
            )
        ).json()
        assert dispatch["team"] == to_team["id"]
        assert dispatch["assignedTasksCount"] >= 3
        assert len(dispatch["routes"]) >= 1
        dispatched_ids = {tid for r in dispatch["routes"] for tid in r["tasks"]}
        assert set(t_ids).issubset(dispatched_ids)

        # Verify taskAssigned (9) and autoDispatchJobCompleted (16) webhooks fired
        trigs = [e["triggerId"] for e in events]
        assert 9 in trigs
        assert 16 in trigs


async def test_route_plans_and_2opt_optimizer(make_client: Any) -> None:
    events: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(200, text=req.url.params.get("check", ""))
        events.append(json.loads(req.content))
        return httpx.Response(200)

    async with make_client("onfleet", auth=AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(handler)
        for trig in (29, 30, 31, 32):
            assert (
                await c.post(
                    f"{BASE}/api/v2/webhooks",
                    json={"url": "https://routes.halcyon.example/hook", "trigger": trig},
                )
            ).status_code == 200

        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        ny_team = next(t for t in teams if "New York" in t["name"])
        ny_worker = ny_team["workers"][2]

        # Build a deliberately zig-zagging set of 5 stops in Manhattan so 2-opt strictly improves it
        zigzag_coords = [
            [-73.985, 40.790],  # far north
            [-73.985, 40.710],  # far south
            [-73.985, 40.770],  # mid-north
            [-73.985, 40.730],  # mid-south
            [-73.985, 40.750],  # center
        ]
        stop_ids = []
        for lng, lat in zigzag_coords:
            t = (
                await c.post(
                    f"{BASE}/api/v2/tasks",
                    json={"destination": _dest(lng, lat, city="New York"), "serviceTime": 120},
                )
            ).json()
            stop_ids.append(t["id"])

        # Create route plan
        plan = (
            await c.post(
                f"{BASE}/api/v2/routePlans",
                json={
                    "name": "Manhattan Sweep",
                    "team": ny_team["id"],
                    "worker": ny_worker,
                    "tasks": stop_ids[:3],
                    "vehicleType": "CAR",
                },
            )
        ).json()
        assert plan["state"] == "pending"
        assert len(plan["tasks"]) == 3
        assert plan["taskStates"] == [1, 1, 1]
        assert plan["totalDistanceMeters"] > 0

        # Add remaining 2 stops via POST /routePlans/{id}/tasks
        plan_upd = (
            await c.post(
                f"{BASE}/api/v2/routePlans/{plan['id']}/tasks",
                json={"tasks": stop_ids[3:]},
            )
        ).json()
        assert len(plan_upd["tasks"]) == 5

        # Run 2-opt route optimizer from southern Manhattan origin and apply to plan
        opt = (
            await c.post(
                f"{BASE}/api/v2/optimize",
                json={
                    "routePlan": plan["id"],
                    "origin": [-73.985, 40.705],
                    "vehicleType": "CAR",
                    "apply": True,
                },
            )
        ).json()
        assert opt["totalDistanceMeters"] < opt["originalDistanceMeters"]
        assert opt["distanceSavedMeters"] > 5000.0
        # Optimal order from south (40.705) should progress monotonically north!
        lats = [s["location"][1] for s in opt["stops"]]
        assert lats == sorted(lats)
        assert all(s["estimatedDepartureTime"] > s["estimatedArrivalTime"] for s in opt["stops"])

        # Verify plan was reordered in place
        plan_after = (await c.get(f"{BASE}/api/v2/routePlans/{plan['id']}")).json()
        assert plan_after["tasks"] == opt["tasks"]

        # Update & delete route plan
        renamed = (
            await c.put(f"{BASE}/api/v2/routePlans/{plan['id']}", json={"name": "Manhattan Optimized"})
        ).json()
        assert renamed["name"] == "Manhattan Optimized"
        assert (await c.delete(f"{BASE}/api/v2/routePlans/{plan['id']}")).status_code == 200

        trigs = [e["triggerId"] for e in events]
        assert 29 in trigs and 32 in trigs


async def test_webhook_handshake_hmac_sha512_and_actions(make_client: Any) -> None:
    deliveries: list[tuple[str, bytes, dict[str, Any]]] = []
    fail_handshake = False

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            if fail_handshake:
                return httpx.Response(200, text="wrong-challenge")
            return httpx.Response(200, text=req.url.params.get("check", ""))
        sig = req.headers.get("X-Onfleet-Signature", "")
        deliveries.append((sig, req.content, json.loads(req.content)))
        return httpx.Response(200)

    async with make_client("onfleet", auth=AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(handler)
        secret_hex = (await c.get(f"{BASE}/api/v2/webhooks/secret")).json()["secret"]
        assert len(secret_hex) == 128

        # Failed GET ?check= handshake must return 400
        fail_handshake = True
        bad_hook = await c.post(
            f"{BASE}/api/v2/webhooks",
            json={"url": "https://events.halcyon.example/onfleet", "trigger": 0},
        )
        assert bad_hook.status_code == 400
        fail_handshake = False

        # Subscribe to taskStarted(0), taskEta(1, threshold=300), taskArrival(2),
        # taskCompleted(3), taskFailed(4), workerDuty(5)
        hook_ids = []
        for trig in (0, 1, 2, 3, 4, 5):
            payload: dict[str, Any] = {"url": "https://events.halcyon.example/onfleet", "trigger": trig}
            if trig == 1:
                payload["threshold"] = 300
            r = await c.post(f"{BASE}/api/v2/webhooks", json=payload)
            assert r.status_code == 200
            hook_ids.append(r.json()["id"])

        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        to_team = next(t for t in teams if "Toronto" in t["name"])
        idle_worker = to_team["workers"][2]  # initially offDuty, no activeTask

        # Action: set_worker_duty -> trigger 5
        duty_res = (
            await c.post(
                f"{BASE}/_emulator/actions/set_worker_duty",
                json={"workerId": idle_worker, "onDuty": True},
            )
        ).json()
        assert duty_res["onDuty"] is True

        # Create 2 tasks assigned to idle_worker
        t_ok = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={
                    "destination": _dest(-79.3800, 43.6500),
                    "container": {"type": "WORKER", "worker": idle_worker},
                },
            )
        ).json()
        t_fail = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={
                    "destination": _dest(-79.3820, 43.6520),
                    "container": {"type": "WORKER", "worker": idle_worker},
                },
            )
        ).json()

        # Move worker far enough away (>5km) before starting task
        await c.post(
            f"{BASE}/_emulator/actions/update_worker_location",
            json={"workerId": idle_worker, "location": [-79.4500, 43.6500]},
        )

        # Action: start_task -> state 2, ETA set, trigger 0
        started = (await c.post(f"{BASE}/_emulator/actions/start_task", json={"taskId": t_ok["id"]})).json()
        assert started["state"] == 2
        assert isinstance(started["eta"], int) and started["eta"] > 1_000_000_000_000

        # Action: update_worker_location close to destination (ETA <= 300s) -> trigger 1 (taskEta)
        gps = (
            await c.post(
                f"{BASE}/_emulator/actions/update_worker_location",
                json={"workerId": idle_worker, "location": [-79.3805, 43.6500]},
            )
        ).json()
        assert gps["etaSeconds"] <= 300

        # Action: arrive_task -> trigger 2
        arrived = (await c.post(f"{BASE}/_emulator/actions/arrive_task", json={"taskId": t_ok["id"]})).json()
        assert any(ev["name"] == "arrival" for ev in arrived["completionDetails"]["events"])

        # Action: complete_task with POD -> state 3, trigger 3, analytics incremented
        completed = (
            await c.post(
                f"{BASE}/_emulator/actions/complete_task",
                json={
                    "taskId": t_ok["id"],
                    "notes": "Left with concierge",
                    "signatureUploadId": "sig_upload_01",
                    "photoUploadIds": ["photo_01"],
                },
            )
        ).json()
        assert completed["state"] == 3
        assert completed["completionDetails"]["signatureUploadId"] == "sig_upload_01"
        assert completed["completionDetails"]["photoUploadIds"] == ["photo_01"]

        # Action: fail_task -> state 3 with success=False, trigger 4
        failed = (
            await c.post(
                f"{BASE}/_emulator/actions/fail_task",
                json={
                    "taskId": t_fail["id"],
                    "notes": "Recipient unavailable",
                    "failureReason": "UNABLE_TO_LOCATE",
                },
            )
        ).json()
        assert failed["state"] == 3
        assert failed["completionDetails"]["success"] is False
        assert failed["completionDetails"]["failureReason"] == "UNABLE_TO_LOCATE"

        # Verify worker analytics advanced
        w_after = (await c.get(f"{BASE}/api/v2/workers/{idle_worker}")).json()
        assert w_after["analytics"]["events"]["completed"] == 1
        assert w_after["analytics"]["events"]["failed"] == 1
        assert w_after["activeTask"] is None

        # Verify every single webhook delivery has valid HMAC-SHA512 X-Onfleet-Signature
        assert len(deliveries) == 6
        seen_triggers = set()
        for sig, raw_body, parsed in deliveries:
            expected_sig = hmac.new(bytes.fromhex(secret_hex), raw_body, hashlib.sha512).hexdigest()
            assert sig == expected_sig
            seen_triggers.add(parsed["triggerId"])
        assert seen_triggers == {0, 1, 2, 3, 4, 5}

        # Deleting a webhook stops deliveries for that trigger
        assert (await c.delete(f"{BASE}/api/v2/webhooks/{hook_ids[5]}")).status_code == 200
        await c.post(
            f"{BASE}/_emulator/actions/set_worker_duty",
            json={"workerId": idle_worker, "onDuty": False},
        )
        assert len(deliveries) == 6


async def test_fault_injection_and_reset(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        # Inject a 429 fault and verify Onfleet error envelope + Retry-After header
        fault = await c.post(
            f"{BASE}/_emulator/faults",
            json={"path": "/api/v2/teams", "status": 429, "times": 1},
        )
        assert fault.status_code == 200

        r_fault = await c.get(f"{BASE}/api/v2/teams")
        assert r_fault.status_code == 429
        assert "Retry-After" in r_fault.headers
        body = r_fault.json()
        assert body["code"] == "TooManyRequests"
        assert body["message"]["error"] == 2300

        # Mutate state then reset
        created = (await c.post(f"{BASE}/api/v2/teams", json={"name": "Temporary Fleet"})).json()
        assert (await c.get(f"{BASE}/api/v2/teams/{created['id']}")).status_code == 200

        assert (await c.post(f"{BASE}/_emulator/reset")).status_code == 200
        assert (await c.get(f"{BASE}/api/v2/teams/{created['id']}")).status_code == 404
        assert len((await c.get(f"{BASE}/api/v2/teams")).json()) == 4
