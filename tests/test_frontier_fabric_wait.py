# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""One slow GPU node must not hide the evidence of every other capability."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import szl_backend_hardening as bh
import szl_frontier_manifest as manifest

POOL = {
    "nodes": [{"name": "service-host", "kind": "cpu", "reachable": True}],
    "counts": {"nodes_total": 1, "nodes_reachable": 1,
               "gpu_nodes_reachable": 0, "sovereign_gpu_nodes_reachable": 0},
}
FABRIC = "Sovereign compute fabric"


def _sibling():
    return {"name": "sibling", "category": "test", "status": "OK", "ok": True,
            "label": manifest.MEASURED, "provenance": {"kind": "test evidence"}}


def _wait_until(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def sweep(monkeypatch):
    """A sweep that blocks until released, plus an app with its own cache."""
    state = SimpleNamespace(calls=0, release=threading.Event(), entered=threading.Event(),
                            result=POOL, app=SimpleNamespace(state=SimpleNamespace()))

    def probe():
        state.calls += 1
        state.entered.set()
        assert state.release.wait(5)
        if isinstance(state.result, Exception):
            raise state.result
        return state.result

    monkeypatch.setattr(bh, "probe_fabric_pool", probe)
    monkeypatch.setattr(manifest, "_FABRIC_WAIT_S", 0.1)
    monkeypatch.setattr(manifest, "_FABRIC_FLIGHTS", {})
    monkeypatch.setattr(manifest, "_TILE_SPECS", [
        (_sibling, "sibling", "test", {}),
        (manifest._tile_compute_fabric, FABRIC, "compute", {}),
    ])
    yield state
    state.release.set()
    _wait_until(lambda: not manifest._FABRIC_FLIGHTS)


def _cards(snapshot):
    return {tile["name"]: tile for tile in snapshot["capabilities"]}


def _finish(state):
    state.release.set()
    _wait_until(lambda: not manifest._FABRIC_FLIGHTS)


def test_slow_sweep_reports_pending_and_keeps_sibling_evidence(sweep):
    started = time.monotonic()
    snapshot = manifest.build_manifest(sweep.app)
    assert time.monotonic() - started < 2
    cards = _cards(snapshot)
    assert cards["sibling"]["status"] == "OK"
    fabric = cards[FABRIC]
    assert fabric["error"] == manifest._FABRIC_PENDING
    assert fabric["label"] == manifest.UNAVAILABLE and fabric["ok"] is False
    assert fabric["operational_readiness"]["ready"] is False
    assert not {"nodes_reachable", "nodes", "inference_evidence"} & set(fabric)
    assert snapshot["summary"]["operational_readiness"]["ready"] is False


def test_pending_snapshot_is_reused_during_the_sweep_and_replaced_after_it(sweep, monkeypatch):
    builds = []
    real = manifest._build_manifest
    monkeypatch.setattr(manifest, "_build_manifest",
                        lambda app=None: builds.append(1) or real(app))
    pending = manifest.build_manifest(sweep.app)
    for _ in range(5):
        assert manifest.build_manifest(sweep.app) is pending
    assert len(builds) == 1 and sweep.calls == 1
    _finish(sweep)
    fresh = manifest.build_manifest(sweep.app)
    assert "error" not in _cards(fresh)[FABRIC]
    assert manifest.build_manifest(sweep.app) is fresh
    assert len(builds) == 2


def test_a_second_slow_sweep_does_not_recompose_on_every_read(sweep, monkeypatch):
    builds = []
    real = manifest._build_manifest
    monkeypatch.setattr(manifest, "_build_manifest",
                        lambda app=None: builds.append(1) or real(app))
    manifest.build_manifest(sweep.app)
    _finish(sweep)
    sweep.release.clear()
    for _ in range(4):
        assert _cards(manifest.build_manifest(sweep.app))[FABRIC]["error"] == manifest._FABRIC_PENDING
    assert len(builds) == 2 and sweep.calls == 2


def test_concurrent_readers_share_one_sweep(sweep):
    with ThreadPoolExecutor(max_workers=20) as readers:
        waits = [readers.submit(manifest._bounded_fabric_pool) for _ in range(20)]
        for wait in waits:
            with pytest.raises(manifest._FabricPending):
                wait.result(timeout=5)
    assert sweep.calls == 1


def test_waiting_reader_gets_the_sweep_that_finishes_in_time(sweep, monkeypatch):
    monkeypatch.setattr(manifest, "_FABRIC_WAIT_S", 5)
    with ThreadPoolExecutor(max_workers=1) as readers:
        wait = readers.submit(manifest._bounded_fabric_pool)
        assert sweep.entered.wait(5)
        sweep.release.set()
        assert wait.result(timeout=5) is POOL


def test_sweep_failure_is_reported_and_releases_the_slot(sweep):
    sweep.result = OSError("offline fixture")
    sweep.release.set()
    fabric = _cards(manifest.build_manifest(sweep.app))[FABRIC]
    assert fabric["error"] == "offline fixture" and fabric["ok"] is False
    _wait_until(lambda: not manifest._FABRIC_FLIGHTS)
    sweep.result = POOL
    assert manifest._bounded_fabric_pool() is POOL


def test_thread_start_failure_releases_the_slot(sweep, monkeypatch):
    with monkeypatch.context() as patch:
        def unavailable(self):
            raise RuntimeError("no worker")
        patch.setattr(threading.Thread, "start", unavailable)
        with pytest.raises(RuntimeError, match="no worker"):
            manifest._bounded_fabric_pool()
    assert not manifest._FABRIC_FLIGHTS
    sweep.release.set()
    assert manifest._bounded_fabric_pool() is POOL


def test_a_flight_never_answers_for_another_inventory(sweep, monkeypatch):
    pin = SimpleNamespace(value="old")
    monkeypatch.setattr(manifest, "_manifest_pin", lambda: pin.value)
    with pytest.raises(manifest._FabricPending):
        manifest._bounded_fabric_pool()
    pin.value = "new"
    with pytest.raises(manifest._FabricPending):
        manifest._bounded_fabric_pool()
    assert sweep.calls == 2


def test_finished_sweep_is_not_a_second_cache(sweep):
    sweep.release.set()
    assert manifest._bounded_fabric_pool() is POOL
    _wait_until(lambda: not manifest._FABRIC_FLIGHTS)
    sweep.result = {**POOL, "cached_at": "later"}
    assert manifest._bounded_fabric_pool() is sweep.result


def test_a_sweep_that_times_out_itself_is_not_reported_as_still_running(sweep):
    sweep.result = manifest.FutureTimeout("probe timed out")
    sweep.release.set()
    fabric = _cards(manifest.build_manifest(sweep.app))[FABRIC]
    assert fabric["error"] == "probe timed out"


def test_a_late_reader_does_not_discard_a_replacement_snapshot(sweep, monkeypatch):
    """A reader holding the old pending page must keep the page another reader built."""
    builds = []
    real_build, real_landed = manifest._build_manifest, manifest._fabric_sweep_landed
    monkeypatch.setattr(manifest, "_build_manifest",
                        lambda app=None: builds.append(1) or real_build(app))
    manifest.build_manifest(sweep.app)
    _finish(sweep)
    replacement = []

    def landed(snapshot):
        verdict = real_landed(snapshot)
        if not replacement:
            replacement.append(None)
            replacement[0] = manifest.build_manifest(sweep.app)
        return verdict

    monkeypatch.setattr(manifest, "_fabric_sweep_landed", landed)
    assert manifest.build_manifest(sweep.app) is replacement[0]
    assert len(builds) == 2


def test_shared_isolation_does_not_create_monkeypatch_for_every_test(request):
    """Creating it early reorders teardown and leaks environment between test files."""
    assert "_isolated_frontier_fabric_flights" in request.fixturenames
    assert "monkeypatch" not in request.fixturenames
