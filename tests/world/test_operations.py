"""Determinism and referential-integrity tests for shared operational world datasets."""

from __future__ import annotations

from datetime import UTC, datetime

from emulators.world.generator import build_world


def test_operational_world_is_deterministic() -> None:
    anchor = datetime(2026, 10, 16, tzinfo=UTC)
    w1 = build_world("emulators", anchor)
    w2 = build_world("emulators", anchor)
    assert w1.lab_orders == w2.lab_orders
    assert w1.lab_results == w2.lab_results
    assert w1.warehouses == w2.warehouses
    assert w1.inventory_skus == w2.inventory_skus
    assert w1.stock_positions == w2.stock_positions
    assert w1.warehouse_receipts == w2.warehouse_receipts
    assert w1.fulfillment_orders == w2.fulfillment_orders
    assert w1.fleet_depots == w2.fleet_depots
    assert w1.fleet_vehicles == w2.fleet_vehicles
    assert w1.fleet_drivers == w2.fleet_drivers
    assert w1.dispatch_stops == w2.dispatch_stops
    assert w1.route_plans == w2.route_plans
    assert w1.storage_mounts == w2.storage_mounts
    assert w1.sftp_partners == w2.sftp_partners
    assert w1.object_buckets == w2.object_buckets


def test_operational_world_referential_integrity() -> None:
    w = build_world("emulators", datetime(2026, 10, 16, tzinfo=UTC))
    active_ids = {p.id for p in w.active_employees}
    office_ids = {o.id for o in w.offices}
    client_ids = {c.id for c in w.clients}
    vendor_ids = {v.id for v in w.vendors}

    # Lab integrity
    assert len(w.lab_panels) == 6
    assert len(w.lab_instruments) == 3
    assert len(w.lab_orders) == 28
    assert len(w.lab_results) >= 50
    panel_codes = {p.code for p in w.lab_panels}
    inst_ids = {i.id for i in w.lab_instruments}
    order_ids = {o.id for o in w.lab_orders}
    for order in w.lab_orders:
        assert order.patient_id in active_ids
        assert order.ordering_provider_id in active_ids
        assert order.facility_office_id in office_ids
        assert order.referring_client_id in client_ids
        assert all(code in panel_codes for code in order.panel_codes)
    # Maya Chen and Arjun Mehta have seeded clinical orders
    patient_set = {o.patient_id for o in w.lab_orders}
    assert {"p018", "p035", "p001"}.issubset(patient_set)
    flags = {r.flag for r in w.lab_results}
    assert "N" in flags and ("HH" in flags or "LL" in flags)
    for res in w.lab_results:
        assert res.order_id in order_ids
        assert res.patient_id in active_ids
        assert res.instrument_id in inst_ids

    # Warehouse & inventory integrity
    assert len(w.warehouses) == len(w.offices)
    wh_ids = {wh.id for wh in w.warehouses}
    sku_ids = {s.id for s in w.inventory_skus}
    assert len(w.inventory_skus) == 24
    assert len(w.stock_positions) == len(w.warehouses) * len(w.inventory_skus)
    for sku in w.inventory_skus:
        assert sku.vendor_id in vendor_ids
        assert sku.unit_price > sku.unit_cost > 0
    for pos in w.stock_positions:
        assert pos.warehouse_id in wh_ids
        assert pos.sku_id in sku_ids
        assert pos.fulfillable == max(0, pos.on_hand - pos.committed)
    for wro in w.warehouse_receipts:
        assert wro.warehouse_id in wh_ids
        assert wro.vendor_id in vendor_ids
        assert wro.lines
        assert all(line.sku_id in sku_ids for line in wro.lines)
    for fo in w.fulfillment_orders:
        assert fo.warehouse_id in wh_ids
        assert fo.client_id in client_ids
        assert fo.lines
        assert all(line.sku_id in sku_ids for line in fo.lines)

    # Fleet & dispatch integrity
    depot_ids = {d.id for d in w.fleet_depots}
    veh_ids = {v.id for v in w.fleet_vehicles}
    drv_ids = {d.id for d in w.fleet_drivers}
    stop_ids = {s.id for s in w.dispatch_stops}
    assert len(w.fleet_depots) == len(w.warehouses)
    assert len(w.fleet_vehicles) == 12
    assert len(w.fleet_drivers) == 12
    assert len(w.dispatch_stops) == 24
    for v in w.fleet_vehicles:
        assert v.depot_id in depot_ids
        assert len(v.vin) == 17
    for d in w.fleet_drivers:
        assert d.person_id in active_ids
        assert d.depot_id in depot_ids
        assert d.vehicle_id in veh_ids
    for stop in w.dispatch_stops:
        assert stop.depot_id in depot_ids
        assert stop.client_id in client_ids
        if stop.driver_id is not None:
            assert stop.driver_id in drv_ids
    for plan in w.route_plans:
        assert plan.depot_id in depot_ids
        assert plan.driver_id in drv_ids
        assert plan.vehicle_id in veh_ids
        assert all(sid in stop_ids for sid in plan.stop_ids)

    # Storage & SFTP & S3 integrity
    assert {m.target for m in w.storage_mounts} >= {
        "/",
        "/tmp",
        "/mnt/world",
        "/mnt/archive",
        "/mnt/workspace",
    }
    assert len(w.sftp_partners) >= 3
    assert len(w.object_buckets) == 5
    assert "halcyon-documents" in {b.name for b in w.object_buckets}
