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
