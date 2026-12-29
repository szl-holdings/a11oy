# SPDX-License-Identifier: Apache-2.0
"""Synthetic clock and status fixtures for host-window expiry. No GPU or network."""
from datetime import datetime, timedelta, timezone
import sys
from types import SimpleNamespace

import pytest

import szl_frontier_manifest as manifest


@pytest.fixture
def clock(monkeypatch):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = SimpleNamespace(now=start, start=start, calls=0)
    monkeypatch.setattr(manifest, "_now_iso", lambda: clock.now.isoformat())

    def status():
        clock.calls += 1
        age = (clock.now - start).total_seconds() + 29
        return {
            "running": True, "stub_mode": False, "node_status": {"fixture": "computing"},
            "jobs_done": 1, "window_measured_jobs": 1, "window_joules_measured_total": 7.5,
            "window_age_s": age, "window_max_age_s": 30.0, "window_fresh": age <= 30,
            "last_window_measured_at": (start - timedelta(seconds=29)).isoformat(),
            "measured_jobs": 0, "joules_measured_label": "UNAVAILABLE",
            "joules_measured_total": 0.0,
        }

    monkeypatch.setitem(sys.modules, "szl_energy_operator", SimpleNamespace(handle_status=status))
    monkeypatch.setattr(manifest, "_TILE_SPECS", [
        (manifest._tile_energy_operator, "Energy operator", "energy", {}),
    ])
    monkeypatch.setattr(manifest, "_concept_tile_inference_provenance", lambda: {
        "name": "fixture", "category": "test", "label": manifest.MEASURED,
        "status": "OK", "ok": True, "provenance": {},
        "operational_evidence": {"predicate": "fixture", "satisfied": True, "reasons": []},
    })
    monkeypatch.setattr(manifest._manifest_cache, "_cache", None, raising=False)
    return clock


def test_expiry_recomposes_before_cache_ttl_and_never_attributes_energy(clock):
    first = manifest.build_manifest()["capabilities"][0]
    assert first["operational_readiness"]["ready"] is True
    assert first["joules_measured_total"] is None
    assert first["window_joules_measured_total"] == 7.5
    assert first["window_expires_at"] == (clock.start + timedelta(seconds=1)).isoformat()
    clock.now += timedelta(milliseconds=900)
    assert manifest.build_manifest()["capabilities"][0]["operational_readiness"]["ready"] is True
    assert clock.calls == 1
    clock.now += timedelta(milliseconds=100)
    expired = manifest.build_manifest()
    assert clock.calls == 2
    assert expired["capabilities"][0]["operational_readiness"]["ready"] is False
    assert expired["summary"]["operational_readiness"]["ready"] is False
    assert first["operational_readiness"]["ready"] is True


def test_clock_rollback_fails_closed(clock):
    assert manifest.build_manifest()["capabilities"][0]["operational_readiness"]["ready"]
    clock.now -= timedelta(seconds=30)
    assert not manifest.build_manifest()["capabilities"][0]["operational_readiness"]["ready"]


def test_slow_manifest_cannot_publish_an_expired_window(clock, monkeypatch):
    original = manifest._concept_tile_inference_provenance

    def slow():
        clock.now += timedelta(seconds=2)
        return original()

    monkeypatch.setattr(manifest, "_concept_tile_inference_provenance", slow)
    tile = manifest.build_manifest()["capabilities"][0]
    assert tile["operational_readiness"]["ready"] is False
    assert "measured_energy_window_stale" in tile["operational_readiness"]["reasons"]


@pytest.mark.parametrize("field, invalid", [
    ("window_age_s", None), ("window_max_age_s", True), ("window_max_age_s", -1),
    ("last_window_measured_at", "invalid"), ("last_window_measured_at", "2026-01-01T00:00:00"),
])
def test_invalid_deadline_cannot_be_credited(field, invalid, clock):
    status = sys.modules["szl_energy_operator"].handle_status()
    status[field] = invalid
    assert manifest._window_expiry(status, clock.now.isoformat()) is None


def test_window_expiry_absolute_time_bound():
    last_measured = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    observed_at = last_measured + timedelta(seconds=30)
    status = {
        "last_window_measured_at": last_measured.isoformat(),
        "window_max_age_s": 60,
        "window_age_s": 10,
    }
    result = manifest._window_expiry(status, observed_at.isoformat())
    expected = last_measured + timedelta(seconds=60)
    assert datetime.fromisoformat(result) == expected

    observed_at = last_measured + timedelta(seconds=50)
    status["window_age_s"] = 5
    result = manifest._window_expiry(status, observed_at.isoformat())
    assert datetime.fromisoformat(result) == expected


def test_meter_deadline_crossed_during_final_pin_read_fails_closed(clock, monkeypatch):
    # A slow final inventory read can outlast a previously fresh window.
    def read_pin():
        if clock.calls:
            clock.now = clock.start + timedelta(seconds=1)
        return None

    monkeypatch.setattr(manifest, "_manifest_pin", read_pin)
    with pytest.raises(RuntimeError, match="energy evidence outside freshness window"):
        manifest.build_manifest()
