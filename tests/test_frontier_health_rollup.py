"""Health rollup consumes the manifest's operational evidence, not source access."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import szl_frontier_manifest as manifest


@pytest.fixture
def runtime_app():
    return FastAPI()


@pytest.fixture
def signal(runtime_app):
    # Isolate the production helper from serve.py's unrelated startup integrations.
    # Its real manifest import remains intact and each test supplies the real producer.
    path = Path(__file__).resolve().parents[1] / "serve.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    node = next(row for row in tree.body if isinstance(row, ast.FunctionDef)
                and row.name == "_frontier_liveness_signal")
    scope = {"app": runtime_app}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), scope)
    return scope["_frontier_liveness_signal"]


def tile(name, ready=True, **extra):
    value = {"name": name, "category": "test", "status": "OK", "label": "MEASURED",
             "ok": True, "provenance": {"kind": "test evidence"},
             "operational_evidence": {"predicate": "observed operating capability",
                                      "satisfied": ready, "reasons": [] if ready else ["stopped"]}}
    value.update(extra)
    return value


def producer(monkeypatch, *tiles, composite=None):
    monkeypatch.setattr(manifest, "_TILE_SPECS", [
        (lambda value=value: value, value["name"], "test", {}) for value in tiles])
    monkeypatch.setattr(manifest, "_concept_tile_inference_provenance",
                        lambda: composite if composite is not None else tile("composite"))
    observed = manifest._build_manifest()
    monkeypatch.setattr(manifest, "build_manifest", lambda app: observed)
    return observed


def test_readable_stopped_and_modeled_sources_are_not_live(signal, monkeypatch):
    observed = producer(monkeypatch, tile("operator", ready=False, running=False),
                        tile("orbital", label="MODELED"), tile("running"))
    assert observed["summary"]["degraded_tiles"] == []
    result = signal()
    assert result["status"] == "degraded"
    assert result["endpoints_total"] == 4
    assert result["endpoints_live"] == 2
    assert result["endpoints_degraded"] == 2
    assert result["degraded_tiles"] == ["operator", "orbital"]
    assert result["all_sources_live"] is False
    assert result["source_reachability"]["all_sources_reachable"] is True
    assert result["operational_readiness"] == observed["summary"]["operational_readiness"]


def test_positive_operational_evidence_remains_ok(signal, monkeypatch):
    producer(monkeypatch, tile("running"))
    result = signal()
    assert result["status"] == "ok"
    assert result["endpoints_live"] == result["endpoints_total"] == 2
    assert result["endpoints_degraded"] == 0
    assert result["all_sources_live"] is True


def test_unminted_composite_preserves_blocker_reasons(signal, monkeypatch):
    producer(monkeypatch, tile("running"), composite=tile("composite", ready=False,
             status="UNAVAILABLE (unminted)", label="UNAVAILABLE", on_artifact_minted=False))
    result = signal()
    assert result["status"] == "degraded"
    assert result["endpoints_live"] == 1
    assert result["degraded_tiles"] == ["composite"]
    assert "artifact_not_minted" in result["operational_readiness"]["blocked_tiles"][0]["reasons"]


@pytest.mark.parametrize("mutation", [
    lambda summary: summary.pop("operational_readiness"),
    lambda summary: summary.update(tiles=99),
    lambda summary: summary.update(tiles=True),
    lambda summary: summary["operational_readiness"].update(ready="true"),
    lambda summary: summary["operational_readiness"].update(ready=False),
])
def test_missing_or_inconsistent_readiness_is_unavailable(signal, monkeypatch, mutation):
    observed = producer(monkeypatch, tile("running"))
    mutation(observed["summary"])
    result = signal()
    assert result["status"] == "unavailable"
    assert result["endpoints_live"] is None


@pytest.fixture
def health_route(runtime_app, signal):
    """Run the actual health handler with bounded, explicitly simulated dependencies."""
    path = Path(__file__).resolve().parents[1] / "serve.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    node = next(row for row in tree.body if isinstance(row, ast.AsyncFunctionDef)
                and row.name == "healthz")

    async def dependency():
        return {"status": "ok", "backend_alive": True, "checked_at": 999.0}

    scope = {
        "app": runtime_app, "JSONResponse": JSONResponse,
        "_healthz_dep_ping": dependency,
        "_ledger_storage_signal": lambda: {"status": "available"},
        "_signer_availability_signal": lambda: {"status": "ABSENT"},
        "_frontier_liveness_signal": signal,
        "_sovereign_health_signal": lambda: {},
        "_brain_health_signal": lambda: {},
        "_preflight_signal": lambda: {"overall": "DEGRADED"},
        "sys": SimpleNamespace(modules={}),
        "_hz_time": SimpleNamespace(time=lambda: 1000.0),
        "_A11OY_START_TIME": 900.0, "_gates_list": [],
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), scope)
    return TestClient(runtime_app), scope


def test_healthy_service_discloses_blocked_capabilities(health_route, monkeypatch):
    producer(monkeypatch, tile("operator", ready=False, running=False))
    client, _ = health_route
    response = client.get("/api/a11oy/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["scope"] == "SERVICE_HEALTH"
    readiness = body["operational_readiness"]
    assert readiness["ready"] is False
    assert readiness["status"] == "NOT_READY"
    assert readiness["service_blockers"] == []
    assert readiness["frontier"] == body["rollup"]["frontier"]["operational_readiness"]
    assert readiness["frontier"]["blocked_tiles"][0]["name"] == "operator"


def test_service_fault_blocks_otherwise_ready_capabilities(health_route, monkeypatch):
    producer(monkeypatch, tile("running"))
    client, scope = health_route
    scope["_ledger_storage_signal"] = lambda: {"status": "unavailable"}
    body = client.get("/api/a11oy/healthz").json()
    assert body["rollup"]["frontier"]["operational_readiness"]["ready"] is True
    assert body["status"] == "degraded"
    assert body["operational_readiness"]["ready"] is False
    assert body["operational_readiness"]["service_blockers"] == ["storage-unavailable"]
    assert body["operational_readiness"]["status"] == "NOT_READY"
    assert body["operational_readiness"]["frontier"]["blocked_tiles"] == []


def test_unknown_capability_evidence_never_becomes_ready(health_route):
    client, scope = health_route
    scope["_frontier_liveness_signal"] = lambda: {"status": "unavailable"}
    body = client.get("/api/a11oy/healthz").json()
    assert body["operational_readiness"]["ready"] is False
    assert body["operational_readiness"]["status"] == "UNAVAILABLE"
    assert body["operational_readiness"]["frontier"] is None


@pytest.mark.parametrize("dependency", [
    {"status": "unreachable", "backend_alive": False},
    {"status": "degraded", "backend_alive": False},
    {"status": "unknown", "backend_alive": None},
    {"status": "ok", "backend_alive": "true"},
])
def test_missing_backend_evidence_blocks_operational_readiness(
    health_route, monkeypatch, dependency,
):
    producer(monkeypatch, tile("running"))
    client, scope = health_route

    async def unavailable_dependency():
        return dependency

    scope["_healthz_dep_ping"] = unavailable_dependency
    response = client.get("/api/a11oy/healthz")
    assert response.status_code == 200  # Preserve service diagnostics during a fault.
    body = response.json()
    assert body["status"] == "degraded"
    assert body["operational_readiness"]["ready"] is False
    assert body["operational_readiness"]["service_blockers"] == ["node-backend-unavailable"]


def test_known_ready_capabilities_and_service_can_report_ready(health_route, monkeypatch):
    producer(monkeypatch, tile("running"))
    client, _ = health_route
    body = client.get("/api/a11oy/healthz").json()
    assert body["operational_readiness"]["ready"] is True
    assert body["operational_readiness"]["status"] == "READY"


class DeterministicCache:
    """SIMULATED TTL cache makes composition reuse independent of test timing."""

    def __init__(self, ttl):
        self.ttl = ttl
        self.value = None
        self.compositions = 0

    def get_or_compute(self, producer):
        if self.value is None:
            self.value = producer()
            self.compositions += 1
        return self.value

    def invalidate(self):
        self.value = None


@pytest.fixture
def governance_observation(runtime_app, monkeypatch):
    """SIMULATED app observation; readiness comes from the real tile producer."""
    info = {
        "signer_health": {"observed_this_process": True, "ready": True,
                          "identity": "simulated-test-key"},
        "receipt_verification": {"observed_this_process": True,
                                 "cryptographically_verified": True,
                                 "signature_count": 1,
                                 "method": "ECDSA-P256-SHA256 DSSE PAE"},
    }
    reads = []
    runtime_app.state.szl_restraint_info_reader = lambda: reads.append(True) or info
    runtime_app.state.szl_frontier_manifest_cache = DeterministicCache(manifest._MANIFEST_TTL)
    monkeypatch.setattr(manifest, "_TILE_SPECS", [
        (manifest._tile_governance, "Governance / restraint", "governance", {})])
    monkeypatch.setattr(manifest, "_concept_tile_inference_provenance",
                        lambda: tile("composite"))
    return info, reads, runtime_app.state.szl_frontier_manifest_cache


def test_manifest_composition_is_reused_while_app_observation_is_unchanged(
        signal, governance_observation):
    _, reads, cache = governance_observation

    first = signal()
    second = signal()

    assert first == second
    assert first["all_sources_live"] is True
    assert cache.compositions == 1
    assert len(reads) >= 2, "each health read must recheck the current app observation"


@pytest.mark.parametrize("gate", ["qualified", "signer_unready", "unverified", "placeholder"])
def test_rollup_reads_registered_app_and_keeps_signature_gates(
        signal, governance_observation, gate):
    """SIMULATED observations exercise the real app-aware governance producer."""
    info, reads, _ = governance_observation
    if gate == "signer_unready":
        info["signer_health"]["ready"] = False
    elif gate == "unverified":
        info["receipt_verification"]["cryptographically_verified"] = False
    elif gate == "placeholder":
        info["receipt_verification"]["method"] = "DSSE_PLACEHOLDER"
    result = signal()

    assert reads, "health must read the restraint implementation registered on this app"
    assert result["status"] == ("ok" if gate == "qualified" else "degraded")
    assert result["all_sources_live"] is (gate == "qualified")
    assert result["degraded_tiles"] == ([] if gate == "qualified" else ["Governance / restraint"])


@pytest.mark.parametrize("change", ["signer_unready", "unverified", "placeholder",
                                    "identity_rotation"])
def test_health_rechecks_app_observation_before_reusing_composition(
        signal, governance_observation, change):
    """SIMULATED loss or rotation must invalidate without waiting for the TTL."""
    info, _, cache = governance_observation
    assert signal()["all_sources_live"] is True
    assert signal()["all_sources_live"] is True
    assert cache.compositions == 1

    if change == "signer_unready":
        info["signer_health"]["ready"] = False
    elif change == "unverified":
        info["receipt_verification"]["cryptographically_verified"] = False
    elif change == "placeholder":
        info["receipt_verification"]["method"] = "DSSE_PLACEHOLDER"
    else:
        # This fixture supplies a newly qualified observation under another key;
        # it does not keep an old receipt ready after a real runtime key rotation.
        info["signer_health"]["identity"] = "simulated-rotated-key"

    result = signal()

    assert cache.compositions == 2
    still_qualified = change == "identity_rotation"
    assert result["status"] == ("ok" if still_qualified else "degraded")
    assert result["all_sources_live"] is still_qualified
    assert result["degraded_tiles"] == ([] if still_qualified else ["Governance / restraint"])
    governance = next(row for row in cache.value["capabilities"]
                      if row["category"] == "governance")
    assert governance["signer_health"]["signer_identity"] == info["signer_health"]["identity"]
    assert signal() == result
    assert cache.compositions == 2


def test_by_design_tile_is_reported_outside_live_and_blocked(signal, monkeypatch):
    orbital = tile("orbital", ready=False, label="MODELED",
                   operational_evidence={"predicate": "on-orbit hardware reachable",
                                         "satisfied": False,
                                         "reasons": ["hardware_not_present"],
                                         "runtime_satisfiable": False,
                                         "expectation": "no on-orbit hardware by design"})
    observed = producer(monkeypatch, tile("running"), orbital)
    result = signal()

    assert result["status"] == "ok"
    assert result["endpoints_total"] == 3
    assert result["endpoints_live"] == 2
    assert result["endpoints_degraded"] == 0
    assert result["degraded_tiles"] == []
    assert result["operational_readiness"] == observed["summary"]["operational_readiness"]
    nrv = result["operational_readiness"]["not_runtime_verifiable"]
    assert [row["name"] for row in nrv] == ["orbital"]
    assert nrv[0]["expectation"] == "no on-orbit hardware by design"


@pytest.mark.parametrize("mutation", [
    lambda readiness: readiness.update(not_runtime_verifiable="not-a-list"),
    lambda readiness: readiness.update(not_runtime_verifiable=[{"name": ""}]),
    lambda readiness: readiness.update(not_runtime_verifiable=[
        {"name": "orbital"}, {"name": "running"}]),
])
def test_malformed_or_mismatched_not_runtime_verifiable_fails_closed(
        signal, monkeypatch, mutation):
    orbital = tile("orbital", ready=False, label="MODELED",
                   operational_evidence={"predicate": "on-orbit hardware reachable",
                                         "satisfied": False,
                                         "reasons": ["hardware_not_present"],
                                         "runtime_satisfiable": False,
                                         "expectation": "no on-orbit hardware by design"})
    observed = producer(monkeypatch, tile("running"), orbital)
    mutation(observed["summary"]["operational_readiness"])
    result = signal()

    assert result["status"] == "unavailable"
    assert result["endpoints_live"] is None


@pytest.mark.parametrize("mutation", [
    lambda r: r.pop("not_runtime_verifiable"),
    lambda r: r.update(not_runtime_verifiable=None),
    lambda r: r.update(not_runtime_verifiable={}),
    lambda r: r.update(ready_tiles=["running", "running"]),
    lambda r: r.update(ready_tiles=["running", "unobserved"]),
    lambda r: r.update(ready_tiles=["running"], not_runtime_verifiable=[{"name": "composite"}]),
    lambda r: r.update(state="NOT_READY"),
])
def test_inconsistent_partition_cannot_report_ready(signal, monkeypatch, mutation):
    observed = producer(monkeypatch, tile("running"))
    mutation(observed["summary"]["operational_readiness"])
    assert signal()["status"] == "unavailable"


def test_blocked_capability_cannot_be_reclassified_as_exempt(signal, monkeypatch):
    observed = producer(monkeypatch, tile("stopped", ready=False))
    readiness = observed["summary"]["operational_readiness"]
    readiness.update(ready=True, state="READY", blocked_tiles=[],
                     not_runtime_verifiable=[{"name": "stopped"}])
    assert signal()["status"] == "unavailable"


def test_duplicate_card_and_matching_duplicate_name_fail_closed(signal, monkeypatch):
    producer(monkeypatch, tile("running"), tile("running"))
    assert signal()["status"] == "unavailable"


def test_summary_can_list_the_same_ready_capabilities_in_another_order(signal, monkeypatch):
    observed = producer(monkeypatch, tile("running"))
    observed["summary"]["operational_readiness"]["ready_tiles"].reverse()
    assert signal()["status"] == "ok"


def test_health_deadline_is_shared_and_preserves_independent_observations(
        health_route, monkeypatch):
    import threading
    import szl_backend_hardening as bh

    client, scope = health_route
    release = threading.Event()
    entered = threading.Event()
    calls = []

    def cold_frontier():
        calls.append("frontier")
        entered.set()
        assert release.wait(5)
        return {"status": "ok", "operational_readiness": {"ready": True}}

    monkeypatch.setattr(bh, "HEALTH_PROBE_BUDGET_S", 0.2)
    scope["_frontier_liveness_signal"] = cold_frontier
    scope["_sovereign_health_signal"] = lambda: {"label": "observed"}
    scope["_brain_health_signal"] = lambda: {"pulse_ok": True}
    with client:
        try:
            for _ in range(2):
                response = client.get("/api/a11oy/healthz")
                assert entered.is_set()
                assert response.status_code == 200
                body = response.json()
                assert body["operational_readiness"]["ready"] is False
                assert body["operational_readiness"]["status"] == "UNAVAILABLE"
                assert "frontier-probe-unavailable" in body["degraded_reasons"]
                assert body["operational_readiness"]["frontier"] is None
                assert body["operational_readiness"]["service_blockers"] == body["degraded_reasons"]
                assert body["rollup"]["frontier"]["error"] == "HEALTH_PROBE_DEADLINE"
                assert body["rollup"]["sovereign"] == {"label": "observed"}
                assert body["rollup"]["brain"] == {"pulse_ok": True}
            assert calls == ["frontier"]
        finally:
            release.set()


def test_health_waiter_cancellation_never_duplicates_probe_or_reuses_completed_result():
    import asyncio
    import threading
    import szl_backend_hardening as bh

    async def scenario():
        app = FastAPI()
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def probe():
            calls.append(1)
            entered.set()
            assert release.wait(5)
            return {"sample": len(calls)}

        async def dep():
            return {"status": "ok"}

        async def read():
            return await bh.health_probe_snapshot(app, dep, probe, dict, dict)

        first = asyncio.create_task(read())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            others = [asyncio.create_task(read()) for _ in range(24)]
            await asyncio.sleep(0)
        finally:
            release.set()
        for snapshot in await asyncio.gather(*others):
            assert snapshot[1] == {"sample": 1}
        assert len(calls) == 1
        assert (await read())[1] == {"sample": 2}

    asyncio.run(scenario())


def test_health_deadline_preserves_storage_block_and_redacts_errors(health_route, monkeypatch):
    import asyncio
    import szl_backend_hardening as bh

    client, scope = health_route

    async def slow():
        await asyncio.sleep(5)

    def failed():
        raise ValueError("sensitive probe details")

    monkeypatch.setattr(bh, "HEALTH_PROBE_BUDGET_S", 0.15)
    scope["sys"].modules["gdw_runtime"] = SimpleNamespace(
        storage_block=lambda: {"reason": "TEST_BLOCK"})
    scope["_healthz_dep_ping"] = slow
    scope["_frontier_liveness_signal"] = failed
    scope["_sovereign_health_signal"] = failed
    scope["_brain_health_signal"] = failed
    with client:
        response = client.get("/api/a11oy/healthz")
    body = response.json()
    assert response.status_code == 503
    assert body["operational_readiness"]["ready"] is False
    assert "gdw-storage-blocked" in body["degraded_reasons"]
    assert "node-backend-unavailable" in body["degraded_reasons"]
    assert "sovereign-probe-unavailable" in body["degraded_reasons"]
    assert "brain-probe-unavailable" in body["degraded_reasons"]
    assert body["rollup"]["sovereign"]["reachable"] is False
    assert body["rollup"]["brain"]["pulse_ok"] is False
    assert body["rollup"]["frontier"]["error"] == "HEALTH_PROBE_FAILED"
    assert "sensitive probe details" not in response.text

def test_slow_storage_read_is_shared_and_cannot_block_unrelated_liveness(health_route, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    import szl_backend_hardening as bh

    client, scope = health_route
    entered, release = threading.Event(), threading.Event()
    calls = []

    def cold_storage():
        calls.append(1)
        entered.set()
        release.wait(3)
        return {"status": "available"}

    async def heartbeat():
        return {"progress": True}

    scope["app"].add_api_route("/probe-test/heartbeat", heartbeat)
    scope["_ledger_storage_signal"] = cold_storage
    monkeypatch.setattr(bh, "HEALTH_PROBE_BUDGET_S", 0.2)
    with client, ThreadPoolExecutor(max_workers=3) as workers:
        first = workers.submit(client.get, "/api/a11oy/healthz")
        try:
            assert entered.wait(1)
            heartbeat_reply = workers.submit(client.get, "/probe-test/heartbeat")
            assert heartbeat_reply.result(timeout=1).json() == {"progress": True}
            second = workers.submit(client.get, "/api/a11oy/healthz")
            for future in (first, second):
                body = future.result(timeout=1).json()
                assert body["status"] == "degraded"
                assert "storage-unavailable" in body["degraded_reasons"]
                assert body["storage"]["error"] == "HEALTH_PROBE_DEADLINE"
            assert calls == [1]
        finally:
            release.set()


_MISSING = {"status": "unavailable", "endpoints_total": None, "endpoints_live": None,
            "error": "HEALTH_PROBE_DEADLINE"}


def _not_ready(seconds_ago=0.0, **changes):
    from datetime import datetime, timedelta, timezone

    composed = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    value = {"status": "degraded", "endpoints_total": 3, "endpoints_live": 1,
             "composed_at": composed.isoformat().replace("+00:00", "Z"),
             "operational_readiness": {
                 "ready": False, "state": "NOT_READY", "ready_tiles": ["ledger"],
                 "blocked_tiles": [{"name": "operator", "ready": False},
                                   {"name": "governance", "ready": False}]}}
    value.update(changes)
    return value


def _read_during_refresh(*completed):
    """Complete each given frontier read in turn, then return one that misses the deadline."""
    import asyncio
    import threading

    import szl_backend_hardening as bh

    async def scenario():
        app = FastAPI()
        release = threading.Event()
        pending = list(completed)

        def probe():
            if pending:
                value = pending.pop(0)
                if isinstance(value, Exception):
                    raise value
                return value
            assert release.wait(5)
            return {"status": "ok", "operational_readiness": {"ready": True}}

        async def dep():
            return {"status": "ok"}

        async def read():
            return (await bh.health_probe_snapshot(app, dep, probe, dict, dict))[1]

        try:
            for _ in completed:
                await read()
            return await read()
        finally:
            release.set()

    return asyncio.run(scenario())


@pytest.fixture
def short_budget(monkeypatch):
    import szl_backend_hardening as bh

    monkeypatch.setattr(bh, "HEALTH_PROBE_BUDGET_S", 0.2)
    return bh


def test_missing_frontier_read_stays_missing_and_adds_only_last_known_blocked_tiles(
        short_budget):
    during_refresh = _read_during_refresh(_not_ready())
    last_known = during_refresh.pop("last_known")
    assert during_refresh == _MISSING
    assert last_known["scope"] == "DIAGNOSTIC_ONLY"
    assert last_known["readiness_asserted"] is False
    assert last_known["blocked_tiles"] == ["operator", "governance"]
    assert 0 <= last_known["age_seconds"] <= last_known["max_age_seconds"] == 90.0
    assert set(last_known) == {"scope", "readiness_asserted", "blocked_tiles",
                               "composed_at", "age_seconds", "max_age_seconds"}
    assert "ledger" not in str(last_known)


@pytest.mark.parametrize("changes", [
    {"status": "ok", "operational_readiness": {"ready": True, "state": "READY"}},
    {"operational_readiness": {"ready": True, "blocked_tiles": [{"name": "x"}]}},
    {"operational_readiness": {"ready": False, "blocked_tiles": []}},
    {"operational_readiness": {"ready": False, "blocked_tiles": [{"name": ""}]}},
    {"operational_readiness": {"ready": False, "blocked_tiles": ["operator"]}},
    {"operational_readiness": {"ready": False}},
    {"composed_at": None},
    {"composed_at": "not a time"},
    {"composed_at": "2026-12-28T00:00:00"},
    {"status": "unavailable"},
])
def test_ready_or_unusable_read_is_never_remembered(changes, short_budget):
    # Fixtures are built here, not at collection, so their age is never the reason.
    assert "last_known" in _read_during_refresh(_not_ready())
    assert _read_during_refresh(_not_ready(**changes)) == _MISSING


def test_real_signal_from_a_real_manifest_is_remembered_by_tile_name(
        signal, monkeypatch, short_budget):
    observed = producer(monkeypatch, tile("operator", ready=False, running=False),
                        tile("running"))
    result = signal()
    assert result["composed_at"] == observed["timestamp_utc"]
    last_known = _read_during_refresh(result)["last_known"]
    assert last_known["blocked_tiles"] == [
        row["name"] for row in observed["summary"]["operational_readiness"]["blocked_tiles"]]
    assert "running" not in last_known["blocked_tiles"]


@pytest.mark.parametrize("failure", [ValueError("sensitive probe details"), "not a dict",
                                     {"status": "unavailable", "error": "ValueError: x"}])
def test_failed_read_clears_what_was_remembered(failure, short_budget):
    assert "last_known" in _read_during_refresh(_not_ready())
    assert _read_during_refresh(_not_ready(), failure) == _MISSING


def test_age_is_measured_from_composition_and_a_cached_reread_does_not_reset_it(short_budget):
    cached = _not_ready(seconds_ago=60)
    age = _read_during_refresh(cached, dict(cached))["last_known"]["age_seconds"]
    assert 60 <= age < 70


@pytest.mark.parametrize("seconds_ago", [91, 3600, -30])
def test_old_or_future_dated_composition_is_not_shown(seconds_ago, short_budget):
    assert _read_during_refresh(_not_ready(seconds_ago=seconds_ago)) == _MISSING


def test_health_route_still_reports_the_missing_probe_with_last_known_beside_it(
        health_route, short_budget):
    import threading

    client, scope = health_route
    release = threading.Event()
    values = [_not_ready()]

    def frontier():
        if values:
            return values.pop()
        assert release.wait(5)
        return {"status": "ok", "operational_readiness": {"ready": True}}

    scope["_frontier_liveness_signal"] = frontier
    with client:
        try:
            assert client.get("/api/a11oy/healthz").json()["degraded_reasons"] == []
            body = client.get("/api/a11oy/healthz").json()
        finally:
            release.set()
    assert body["status"] == "degraded"
    assert body["degraded_reasons"] == ["frontier-probe-unavailable"]
    assert body["operational_readiness"] == {
        "scope": "FRONTIER_CAPABILITIES_AND_SERVICE_HEALTH", "ready": False,
        "status": "UNAVAILABLE", "service_blockers": ["frontier-probe-unavailable"],
        "frontier": None}
    assert body["rollup"]["frontier"]["error"] == "HEALTH_PROBE_DEADLINE"
    assert body["rollup"]["frontier"]["last_known"]["blocked_tiles"] == ["operator", "governance"]


def test_unreadable_composition_stamp_clears_without_failing_the_read(short_budget):
    import asyncio

    class Unprintable:
        def __str__(self):
            raise RuntimeError("sensitive")

    async def scenario():
        app = FastAPI()
        values = [_not_ready(), _not_ready(composed_at=Unprintable())]
        expected = values[1]

        async def dep():
            return {"status": "ok"}

        async def read():
            return (await short_budget.health_probe_snapshot(
                app, dep, lambda: values.pop(0), dict, dict))[1]

        await read()
        assert getattr(app.state, short_budget._HEALTH_LAST_KNOWN_ATTR) is not None
        assert await read() is expected
        assert getattr(app.state, short_budget._HEALTH_LAST_KNOWN_ATTR) is None

    asyncio.run(scenario())


def test_cancelled_frontier_read_clears_what_was_remembered(short_budget):
    import asyncio
    import threading

    async def scenario():
        app = FastAPI()
        release = threading.Event()
        values = [_not_ready()]

        def probe():
            if values:
                return values.pop()
            assert release.wait(5)
            return {"status": "ok"}

        async def dep():
            return {"status": "ok"}

        async def read():
            return (await short_budget.health_probe_snapshot(app, dep, probe, dict, dict))[1]

        try:
            await read()
            assert "last_known" in await read()
            key = (asyncio.get_running_loop(), id(app), "frontier")
            in_flight = short_budget._HEALTH_FLIGHTS[key]
            in_flight.cancel()
            await asyncio.wait([in_flight])
            assert in_flight.cancelled()
            assert getattr(app.state, short_budget._HEALTH_LAST_KNOWN_ATTR) is None
            assert await read() == _MISSING
        finally:
            release.set()

    asyncio.run(scenario())
