"""Tests for Onfleet tasks, dependencies, batching, pagination, metadata, and containers."""

from __future__ import annotations

import json
from typing import Any

import httpx

BASE = "https://onfleet.com"
AUTH = ("onfleet_test_key_local", "")


def _sample_dest(
    lng: float = -79.381, lat: float = 43.650, street: str = "100 King Street West"
) -> dict[str, Any]:
    return {
        "address": {
            "number": street.split(" ", 1)[0],
            "street": street.split(" ", 1)[1],
            "city": "Toronto",
            "state": "ON",
            "postalCode": "M5X 1A9",
            "country": "Canada",
        },
        "location": [lng, lat],
    }


async def test_task_crud_shortid_clone_and_guards(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        # Create task with inline destination & recipient, requirements, barcodes, metadata
        created = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={
                    "destination": _sample_dest(),
                    "recipients": [{"name": "Alex Mercer", "phone": "+14165550181"}],
                    "notes": "Fragile medical parcel",
                    "quantity": 3,
                    "serviceTime": 240,
                    "requirements": {"signature": True, "photo": True, "notes": False, "minimumAge": 21},
                    "barcodes": [{"data": "PKG-9001", "blockCompletion": True}],
                    "metadata": [{"name": "tier", "type": "string", "value": "vip"}],
                },
            )
        ).json()
        assert created["state"] == 0
        assert len(created["id"]) == 24
        assert len(created["shortId"]) == 8
        assert created["trackingURL"] == f"{BASE}/track/{created['shortId']}"
        assert created["requirements"]["minimumAge"] == 21
        assert created["barcodes"]["required"][0]["data"] == "PKG-9001"

        # Lookup by ID and shortId
        assert (await c.get(f"{BASE}/api/v2/tasks/{created['id']}")).json()["id"] == created["id"]
        by_short = (await c.get(f"{BASE}/api/v2/tasks/shortId/{created['shortId']}")).json()
        assert by_short["id"] == created["id"]

        # Update task
        updated = (
            await c.put(
                f"{BASE}/api/v2/tasks/{created['id']}",
                json={"notes": "Deliver to side entrance", "quantity": 4},
            )
        ).json()
        assert updated["notes"] == "Deliver to side entrance"
        assert updated["quantity"] == 4

        # Query by metadata
        meta_hits = (
            await c.post(
                f"{BASE}/api/v2/tasks/metadata",
                json=[{"name": "tier", "type": "string", "value": "vip"}],
            )
        ).json()
        assert [t["id"] for t in meta_hits] == [created["id"]]

        # Clone task
        cloned = (
            await c.post(
                f"{BASE}/api/v2/tasks/{created['id']}/clone",
                json={"overrides": {"notes": "Cloned redelivery"}},
            )
        ).json()
        assert cloned["id"] != created["id"]
        assert cloned["shortId"] != created["shortId"]
        assert cloned["state"] == 0
        assert cloned["notes"] == "Cloned redelivery"

        # Delete unassigned task succeeds
        assert (await c.delete(f"{BASE}/api/v2/tasks/{cloned['id']}")).status_code == 200
        assert (await c.get(f"{BASE}/api/v2/tasks/{cloned['id']}")).status_code == 404

        # Cannot delete active (state 2) or completed (state 3) tasks -> 412
        all_tasks = (await c.get(f"{BASE}/api/v2/tasks/all", params={"from": 0})).json()["tasks"]
        active_task = next(t for t in all_tasks if t["state"] == 2)
        done_task = next(t for t in all_tasks if t["state"] == 3)
        assert (await c.delete(f"{BASE}/api/v2/tasks/{active_task['id']}")).status_code == 412
        assert (await c.delete(f"{BASE}/api/v2/tasks/{done_task['id']}")).status_code == 412
        assert (
            await c.put(f"{BASE}/api/v2/tasks/{done_task['id']}", json={"notes": "no"})
        ).status_code == 412


async def test_task_dependencies_and_force_complete(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        pickup = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={"destination": _sample_dest(-79.38, 43.65), "pickupTask": True, "notes": "Pickup"},
            )
        ).json()
        dropoff = (
            await c.post(
                f"{BASE}/api/v2/tasks",
                json={
                    "destination": _sample_dest(-79.39, 43.66),
                    "pickupTask": False,
                    "dependencies": [pickup["id"]],
                    "notes": "Dropoff",
                },
            )
        ).json()

        # Completing dropoff before pickup must fail (412 PreconditionFailed)
        blocked = await c.post(
            f"{BASE}/api/v2/tasks/{dropoff['id']}/complete",
            json={"completionDetails": {"success": True, "notes": "Too early"}},
        )
        assert blocked.status_code == 412

        # Complete pickup first, then dropoff succeeds
        p_done = (
            await c.post(
                f"{BASE}/api/v2/tasks/{pickup['id']}/complete",
                json={"completionDetails": {"success": True, "notes": "Picked up"}},
            )
        ).json()
        assert p_done["state"] == 3
        assert p_done["completionDetails"]["success"] is True

        d_done = (
            await c.post(
                f"{BASE}/api/v2/tasks/{dropoff['id']}/complete",
                json={"completionDetails": {"success": True, "notes": "Delivered"}},
            )
        ).json()
        assert d_done["state"] == 3
        assert d_done["completionDetails"]["notes"] == "Delivered"
        assert isinstance(d_done["completionDetails"]["time"], int)


async def test_batch_async_batch_and_lastid_pagination(make_client: Any) -> None:
    async with make_client("onfleet", auth=AUTH) as c:
        # Missing required `from` query param -> 400
        assert (await c.get(f"{BASE}/api/v2/tasks/all")).status_code == 400

        # Sync batch > 50 rejected
        too_many = [{"destination": _sample_dest()} for _ in range(51)]
        assert (await c.post(f"{BASE}/api/v2/tasks/batch", json={"tasks": too_many})).status_code == 400

        # Sync batch of 45 tasks
        sync_batch = (
            await c.post(
                f"{BASE}/api/v2/tasks/batch",
                json={
                    "tasks": [{"destination": _sample_dest(-79.38 + i * 0.0005, 43.65)} for i in range(45)]
                },
            )
        ).json()
        assert len(sync_batch["tasks"]) == 45

        # Async batch of 10 tasks -> 202 + job polling
        async_resp = await c.post(
            f"{BASE}/api/v2/tasks/batch-async",
            json={"tasks": [{"destination": _sample_dest(-79.37, 43.65 + i * 0.0005)} for i in range(10)]},
        )
        assert async_resp.status_code == 202
        job_id = async_resp.json()["jobId"]
        job = (await c.get(f"{BASE}/api/v2/tasks/batch/{job_id}")).json()
        assert job["status"] == "succeeded"
        assert job["tasksReceived"] == 10
        assert job["tasksCreated"] == 10
        assert len(job["tasks"]) == 10

        # Total tasks = 24 seeded + 45 sync + 10 async = 79 -> spans 2 pages of 64 via lastId
        page1 = (await c.get(f"{BASE}/api/v2/tasks/all", params={"from": 0})).json()
        assert len(page1["tasks"]) == 64
        assert "lastId" in page1
        assert page1["lastId"] == page1["tasks"][-1]["id"]

        page2 = (
            await c.get(f"{BASE}/api/v2/tasks/all", params={"from": 0, "lastId": page1["lastId"]})
        ).json()
        assert len(page2["tasks"]) == 15
        assert "lastId" not in page2

        # State filtering (comma-separated 2,3)
        active_and_done = (
            await c.get(f"{BASE}/api/v2/tasks/all", params={"from": 0, "state": "2,3"})
        ).json()["tasks"]
        assert len(active_and_done) == 10  # 4 active + 6 completed seeded
        assert all(t["state"] in (2, 3) for t in active_and_done)


async def test_container_operations_and_assignment_webhooks(make_client: Any) -> None:
    events: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(200, text=req.url.params.get("check", ""))
        events.append(json.loads(req.content))
        return httpx.Response(200)

    async with make_client("onfleet", auth=AUTH) as c:
        c.hub.webhook_transport = httpx.MockTransport(handler)
        # Register taskAssigned (9) and taskUnassigned (10) webhooks
        for trig in (9, 10):
            r = await c.post(
                f"{BASE}/api/v2/webhooks",
                json={"url": "https://hooks.halcyon.example/onfleet", "trigger": trig},
            )
            assert r.status_code == 200

        org_id = (await c.get(f"{BASE}/api/v2/organization")).json()["id"]
        teams = (await c.get(f"{BASE}/api/v2/teams")).json()
        to_team = next(t for t in teams if "Toronto" in t["name"])
        worker_a = to_team["workers"][1]  # idle/assigned worker (not active)
        worker_b = to_team["workers"][2]

        t1 = (await c.post(f"{BASE}/api/v2/tasks", json={"destination": _sample_dest()})).json()
        t2 = (await c.post(f"{BASE}/api/v2/tasks", json={"destination": _sample_dest()})).json()
        t3 = (await c.post(f"{BASE}/api/v2/tasks", json={"destination": _sample_dest()})).json()

        # Append t1 to worker_b via [-1, tid]
        cont_b = (
            await c.put(f"{BASE}/api/v2/containers/workers/{worker_b}", json={"tasks": [-1, t1["id"]]})
        ).json()
        assert t1["id"] in cont_b["tasks"]
        t1_now = (await c.get(f"{BASE}/api/v2/tasks/{t1['id']}")).json()
        assert t1_now["state"] == 1
        assert t1_now["worker"] == worker_b
        assert t1_now["container"] == {"type": "WORKER", "worker": worker_b}

        # Insert t2 at index 0 of worker_b via [0, tid]
        cont_b2 = (
            await c.put(f"{BASE}/api/v2/containers/workers/{worker_b}", json={"tasks": [0, t2["id"]]})
        ).json()
        assert cont_b2["tasks"][0] == t2["id"]
        assert cont_b2["tasks"][1] == t1["id"]

        # Move t1 from worker_b to worker_a (emits taskUnassigned + taskAssigned)
        await c.put(f"{BASE}/api/v2/containers/workers/{worker_a}", json={"tasks": [-1, t1["id"]]})
        cont_b_after = (await c.get(f"{BASE}/api/v2/containers/workers/{worker_b}")).json()
        assert t1["id"] not in cont_b_after["tasks"]
        assert (await c.get(f"{BASE}/api/v2/tasks/{t1['id']}")).json()["worker"] == worker_a

        # Move t2 back to team container -> state drops back to 0 (unassigned)
        await c.put(f"{BASE}/api/v2/containers/teams/{to_team['id']}", json={"tasks": [-1, t2["id"]]})
        t2_now = (await c.get(f"{BASE}/api/v2/tasks/{t2['id']}")).json()
        assert t2_now["state"] == 0
        assert t2_now["worker"] is None
        assert t2_now["container"] == {"type": "TEAM", "team": to_team["id"]}

        # Full replacement on worker_b with [t3]
        rep = (await c.put(f"{BASE}/api/v2/containers/workers/{worker_b}", json={"tasks": [t3["id"]]})).json()
        assert rep["tasks"] == [t3["id"]]

        # Org container readable
        org_cont = (await c.get(f"{BASE}/api/v2/containers/organizations/{org_id}")).json()
        assert org_cont["type"] == "ORGANIZATION"

        # Verify taskAssigned (9) and taskUnassigned (10) webhook events fired
        trigger_ids = [e["triggerId"] for e in events]
        assert 9 in trigger_ids
        assert 10 in trigger_ids
