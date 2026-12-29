# SPDX-License-Identifier: Apache-2.0
"""Only fresh reachability snapshots may be served during a background sweep."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import szl_backend_hardening as bh


@pytest.fixture
def pool(monkeypatch):
    cache = bh.TTLCache(ttl=45)
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(bh, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(bh, "_FABRIC_CACHE", cache)
    monkeypatch.setattr(bh, "DEFAULT_FABRIC_NODES", [{"name": "public"}])
    monkeypatch.setattr(bh, "rented_gpu_nodes", lambda: ([], []))
    return cache, clock


def test_concurrent_reads_trigger_one_sweep_and_hard_expiry_waits(pool, monkeypatch):
    cache, clock = pool
    started, release, joined = threading.Event(), threading.Event(), threading.Event()
    calls = []

    class Flight(bh.Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    def probe(nodes, timeout, retries):
        calls.append(len(calls))
        if len(calls) == 2:
            started.set()
            assert release.wait(5)
        return {"reachable": len(calls) == 1}

    monkeypatch.setattr(bh, "Future", Flight)
    monkeypatch.setattr(bh, "_probe_fabric_uncached", probe)
    first = bh.probe_fabric_pool()
    assert first["reachable"] is True
    clock.now = 20
    assert bh.probe_fabric_pool() is first and not started.is_set()
    clock.now = 44
    with ThreadPoolExecutor(max_workers=8) as readers:
        try:
            batch = [readers.submit(bh.probe_fabric_pool) for _ in range(24)]
            assert started.wait(2)
            assert all(f.result(timeout=2) is first for f in batch)
            assert len(calls) == 2
            clock.now = 45
            assert cache.peek() is None
            late = readers.submit(bh.probe_fabric_pool)
            assert joined.wait(2)
            assert not late.done()
        finally:
            release.set()
        assert late.result(timeout=2)["reachable"] is False
    assert len(calls) == 2
    assert cache.peek() is not first


def test_invalidated_refresh_cannot_restore_old_positive(pool, monkeypatch):
    cache, clock = pool
    entered, release = threading.Event(), threading.Event()
    cache.get_or_compute(lambda: {"reachable": True})
    clock.now = 44

    def blocked():
        entered.set()
        assert release.wait(5)
        return {"reachable": True}

    cache.refresh_default_if_due(blocked, lead=10)
    try:
        assert entered.wait(2)
        flight = cache._inflight["_"]
        cache.invalidate()
    finally:
        release.set()
    assert flight.result(timeout=2)[0] is False
    assert cache.peek() is None
    assert cache.get_or_compute(lambda: {"reachable": False})["reachable"] is False


def test_failure_cannot_extend_lifetime_or_spin(pool, monkeypatch):
    cache, clock = pool
    calls = []
    failed = threading.Event()
    monkeypatch.setattr(bh, "_stderr", lambda msg: failed.set())

    def fail():
        calls.append(1)
        raise OSError("offline fixture")

    first = cache.get_or_compute(lambda: {"reachable": True})
    clock.now = 44
    cache.refresh_default_if_due(fail, lead=10)
    assert failed.wait(2)
    for _ in range(30):
        cache.refresh_default_if_due(fail, lead=10)
        assert cache.peek() is first
    assert calls == [1]
    clock.now = 45
    assert cache.peek() is None
    assert cache.get_or_compute(lambda: {"reachable": False})["reachable"] is False


@pytest.mark.parametrize("error", [OSError, RuntimeError])
def test_thread_admission_failure_releases_slot(pool, monkeypatch, error):
    cache, clock = pool
    cache.get_or_compute(lambda: "fresh")
    clock.now = 44
    with monkeypatch.context() as patch:
        def unavailable(self):
            raise error("no worker")
        patch.setattr(threading.Thread, "start", unavailable)
        cache.refresh_default_if_due(lambda: "never", lead=10)
    assert cache.peek() == "fresh" and not cache._inflight
    clock.now = 45
    assert cache.get_or_compute(lambda: "current") == "current"


def test_private_inventory_cannot_consume_or_replace_public_observation(pool, monkeypatch):
    cache, clock = pool
    monkeypatch.setattr(bh, "_probe_fabric_uncached",
                        lambda nodes, *args: {"source": nodes[0]["name"]})
    first = bh.probe_fabric_pool()
    custom = [{"name": "custom"}]
    assert bh.probe_fabric_pool(nodes=custom)["source"] == "custom"
    assert bh.probe_fabric_pool(nodes=custom, force=True)["source"] == "custom"
    assert bh.probe_fabric_pool() is first and first["source"] == "public"
    assert cache.peek() is first
    assert bh.probe_fabric_pool(nodes=custom, cache=cache)["source"] == "custom"
    assert bh.probe_fabric_pool(timeout=0.01, ttl=1200, cache=cache) is not first
    assert bh.probe_fabric_pool(retries=0, force=True, ttl=600) is not first
    assert cache.peek() is first and cache.ttl == 45
    dedicated = bh.TTLCache()
    private = bh.probe_fabric_pool(nodes=custom, cache=dedicated)
    assert bh.probe_fabric_pool(nodes=custom, cache=dedicated) is private
    assert bh.probe_fabric_pool(nodes=[{"name": "other"}], cache=dedicated)["source"] == "other"
    assert bh.probe_fabric_pool(cache=dedicated)["source"] == "public"


def test_open_breaker_never_substitutes_public_inventory_for_custom_request(pool, monkeypatch):
    import szl_resilience as resilience

    cache, _ = pool
    cache.get_or_compute(lambda: {"source": "public", "reachable": True})

    def open_circuit(fn, fallback, **kwargs):
        return fallback(**kwargs)

    monkeypatch.setattr(resilience.FABRIC_BREAKER, "call", open_circuit)
    assert resilience.protected_probe_fabric_pool()["source"] == "public"
    for options in ({"nodes": [{"name": "private"}]}, {"force": True},
                    {"cache": bh.TTLCache()}, {"ttl": 999}, {"retries": 0}):
        result = resilience.protected_probe_fabric_pool(**options)
        assert result["status"] == "degraded" and result["breaker_open"]
        assert "source" not in result and "reachable" not in result


def test_early_hint_skips_absent_expired_and_rotated_samples(pool, monkeypatch):
    cache, clock = pool
    calls = []
    monkeypatch.setattr(bh, "blackwell_pin", lambda: None)

    def probe(nodes, timeout, retries):
        calls.append(1)
        return {"reachable": True}

    monkeypatch.setattr(bh, "_probe_fabric_uncached", probe)
    bh.refresh_fabric_if_due(None)
    assert cache.peek() is None and not calls and not cache._inflight
    bh.probe_fabric_pool()
    clock.now = 36
    monkeypatch.setattr(bh, "blackwell_pin", lambda: ("changed", "digest", 1))
    bh.refresh_fabric_if_due(None)
    assert len(calls) == 1 and not cache._inflight and not cache._refresh_started
    clock.now = 45
    monkeypatch.setattr(bh, "blackwell_pin", lambda: None)
    bh.refresh_fabric_if_due(None)
    assert len(calls) == 1 and not cache._inflight and cache.peek() is None


@pytest.mark.parametrize("pin", [None, ("fixture", "digest", 1)])
def test_manifest_cache_hits_refresh_inventory_before_a_cold_deadline(pool, monkeypatch, pin):
    import szl_frontier_manifest as manifest

    cache, clock = pool
    key = bh.fabric_cache_key(pin)
    app = SimpleNamespace(state=SimpleNamespace())
    started, release = threading.Event(), threading.Event()
    calls = []
    monkeypatch.setattr(bh, "blackwell_pin", lambda: pin)
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})
    monkeypatch.setattr(manifest, "_build_manifest", lambda app: {
        "capabilities": [], "reachable": bh.probe_fabric_pool()["reachable"]
    })

    def probe(nodes, timeout, retries):
        calls.append([n.get("_inventory_pin") for n in nodes])
        if len(calls) == 2:
            started.set()
            assert release.wait(5)
        return {"reachable": len(calls) == 1}

    monkeypatch.setattr(bh, "_probe_fabric_uncached", probe)
    # Prime the inventory at t=0, then the 20s manifest at t=29. Without the
    # hint the next composition at t=50 would have to do a cold fabric sweep.
    first = bh.probe_fabric_pool()
    clock.now = 29
    snapshot = manifest.build_manifest(app)
    assert snapshot["reachable"] is True
    clock.now = 36
    with ThreadPoolExecutor(max_workers=4) as readers:
        try:
            batch = [readers.submit(manifest.build_manifest, app) for _ in range(12)]
            assert started.wait(2)
            assert all(f.result(timeout=2) is snapshot for f in batch)
            assert cache.peek(key) is first
            assert len(calls) == 2 and calls[0] == calls[1]
            assert calls[1][-1] == pin
            flight = cache._inflight[key]
        finally:
            release.set()
        assert flight.result(timeout=2)[0] is True
    clock.now = 50
    assert manifest.build_manifest(app)["reachable"] is False
    assert len(calls) == 2


def test_refresh_hint_failure_does_not_retry_or_extend_manifest(pool, monkeypatch):
    import szl_frontier_manifest as manifest

    _, clock = pool
    app = SimpleNamespace(state=SimpleNamespace())
    calls = []
    monkeypatch.setattr(bh, "blackwell_pin", lambda: None)
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})

    def compose(app):
        calls.append(1)
        return {"capabilities": [], "sequence": len(calls)}

    def unavailable(pin):
        raise RuntimeError("no refresh capacity")

    monkeypatch.setattr(manifest, "_build_manifest", compose)
    monkeypatch.setattr(bh, "refresh_fabric_if_due", unavailable)
    first = manifest.build_manifest(app)
    clock.now = 19
    assert manifest.build_manifest(app) is first
    clock.now = 20
    assert manifest.build_manifest(app)["sequence"] == 2
    assert len(calls) == 2

@pytest.mark.parametrize("broken_peek", [False, True])
def test_optional_peek_cannot_disable_manifest_reuse(pool, monkeypatch, broken_peek):
    import szl_frontier_manifest as manifest

    class Cache:
        value = None

        def get_or_compute(self, producer):
            if self.value is None:
                self.value = producer()
            return self.value

        def invalidate(self):
            self.value = None

    def unavailable():
        raise RuntimeError("optional lookup unavailable")

    cache = Cache()
    if broken_peek:
        cache.peek = unavailable
    app = SimpleNamespace(state=SimpleNamespace(szl_frontier_manifest_cache=cache))
    monkeypatch.setattr(bh, "blackwell_pin", lambda: None)
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})
    monkeypatch.setattr(manifest, "_build_manifest", lambda app: {"capabilities": []})
    initial = manifest.build_manifest(app)
    assert initial is cache.value
    assert manifest.build_manifest(app) is initial
