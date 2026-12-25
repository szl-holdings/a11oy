"""Synthetic SQLite/HEAD fault injection; no network or production state."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import a11oy_state_store as state_store
from gdw_durable_storage import ParentConflict, StorageBlocked, canonical


class Clock:
    def __init__(self):
        self.now = 1700000000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeHead:
    """Read-back CAS storing only synthetic bytes."""
    def __init__(self):
        self.history = {"0": None}
        self.revision = "0"
        self.fail = False

    def observe(self):
        return state_store.Observation(self.revision, self.history[self.revision])

    def read_at(self, revision):
        return self.history[revision]

    def submit(self, parent, body, operation_id):
        if self.fail:
            raise StorageBlocked("STATE_HEAD_OUTCOME_UNCERTAIN")
        if parent != self.revision:
            raise ParentConflict()
        self.revision = str(int(parent) + 1)
        self.history[self.revision] = body
        return self.revision


class FakeObjects(state_store.LocalDirObjectStore):
    def __init__(self, root):
        super().__init__(root)
        self.uploads = 0
        self.fail_unfenced_head = False

    def put_file(self, local, remote):
        super().put_file(local, remote)
        self.uploads += 1

    def put_bytes(self, remote, data):
        if self.fail_unfenced_head and remote == state_store.UNFENCED_HEAD_PATH:
            raise StorageBlocked("OBJECT_UNAVAILABLE")
        super().put_bytes(remote, data)


class RecoveryTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.clock = Clock()
        self.objects = FakeObjects(self.root / "synthetic-objects")
        self.head = FakeHead()
        self.spec = state_store.STORES[0]

    def make_store(self, name, *, fenced=True):
        settings = state_store.Settings(
            root=self.root / name, bucket="SYNTHETIC", dataset="SYNTHETIC",
            legacy_root=self.root / "empty-legacy")
        store = state_store.StateStore(settings=settings, objects=self.objects,
            head_backend=self.head if fenced else None, specs=(self.spec,),
            environ={}, clock=self.clock, monotonic=self.clock,
            sleep=self.clock.advance, local_root_check=lambda p: p)
        self.addCleanup(store._close_watchers)
        store.boot()
        return store

    def marker(self, store, value):
        path = store.local_path("gdw")
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS markers (name TEXT PRIMARY KEY)")
            db.execute("INSERT INTO markers VALUES (?)", (value,))

    def read_markers(self, store):
        with sqlite3.connect(store.local_path("gdw")) as db:
            return [row[0] for row in db.execute("SELECT name FROM markers ORDER BY name")]

    def snapshot(self, store, value):
        self.marker(store, value)
        store.snapshot_once(force=True)
        return store.status()["stores"]["gdw"]

    def head_entry(self):
        return state_store.parse_head(self.head.observe().body)["snapshots"]["gdw"]

    def test_unchanged_old_object_does_not_become_new_or_trigger_alert(self):
        store = self.make_store("local-1")
        original = self.snapshot(store, "one")
        self.assertEqual(original["snapshot_object_age_s"], 0)
        self.assertIsNone(original["restored_snapshot_object_age_s"])
        revision, uploads = self.head.revision, self.objects.uploads
        self.clock.advance(1200)
        self.assertEqual(store.snapshot_once(), {})
        status = store.status()
        observed = status["stores"]["gdw"]
        self.assertEqual(self.head.revision, revision)
        self.assertEqual(self.objects.uploads, uploads)
        self.assertEqual(observed["snapshot_object_age_s"], 1200)
        self.assertEqual(observed["local_coverage_progress_age_s"], 0)
        self.assertEqual(observed["last_snapshot_age_s"], 0)
        self.assertIsNone(observed["pending_dirty_age_s"])
        self.assertFalse(status["alert"])

    def test_actual_restore_keeps_old_object_and_distinct_local_clock(self):
        first = self.make_store("local-1")
        self.snapshot(first, "one")
        self.clock.advance(500)
        second = self.make_store("local-2")
        observed = second.status()["stores"]["gdw"]
        self.assertEqual(self.read_markers(second), ["one"])
        self.assertEqual(observed["snapshot_object_age_s"], 500)
        self.assertEqual(observed["restored_snapshot_object_age_s"], 500)
        self.assertEqual(observed["local_coverage_progress_age_s"], 0)
        self.assertEqual(second.claim_kind, state_store.CLAIM_UNCLEAN)
        self.assertEqual(observed["last_snapshot_age_s"], 0)

    def test_clean_restore_reports_verified_age_after_replica_clock_catches_up(self):
        first = self.make_store("clock-ahead")
        self.snapshot(first, "one")
        first.close()
        self.clock.advance(-5)
        second = self.make_store("clock-behind")
        self.assertEqual(second.claim_kind, state_store.CLAIM_CLEAN)
        self.assertEqual(self.read_markers(second), ["one"])
        observed = second.status()["stores"]["gdw"]
        self.assertIsNone(observed["snapshot_object_age_s"])
        self.assertIsNone(observed["restored_snapshot_object_age_s"])
        self.clock.advance(10)
        observed = second.status()["stores"]["gdw"]
        self.assertEqual(observed["snapshot_object_age_s"], 5)
        self.assertEqual(observed["restored_snapshot_object_age_s"], 5)

    def test_real_capture_with_failed_head_publish_cannot_advance_committed_time(self):
        store = self.make_store("local-1")
        self.snapshot(store, "one")
        revision, uploads = self.head.revision, self.objects.uploads
        self.clock.advance(100)
        self.head.fail = True
        self.snapshot(store, "two")
        self.clock.advance(10)
        observed = store.status()
        per_store = observed["stores"]["gdw"]
        self.assertGreater(self.objects.uploads, uploads)
        self.assertEqual(self.head.revision, revision)
        self.assertEqual(per_store["snapshot_object_age_s"], 110)
        self.assertEqual(per_store["pending_dirty_age_s"], 10)
        self.assertEqual(per_store["unsnapshotted_change_age_s"], 10)
        self.assertEqual(observed["pending_publish"], ["gdw"])
        self.head.fail = False
        store.snapshot_once(force=True)
        per_store = store.status()["stores"]["gdw"]
        self.assertEqual(per_store["snapshot_object_age_s"], 10)
        self.assertIsNone(per_store["pending_dirty_age_s"])

    def test_history_fallback_reports_selected_verified_restore_not_rejected_head(self):
        first = self.make_store("local-1")
        self.snapshot(first, "one")
        self.clock.advance(100)
        self.snapshot(first, "two")
        rejected = self.head_entry()["path"]
        self.objects._path(rejected).unlink()
        self.clock.advance(500)
        second = self.make_store("local-2")
        observed = second.status()["stores"]["gdw"]
        self.assertEqual(self.read_markers(second), ["one"])
        self.assertEqual(self.head_entry()["path"], rejected)
        self.assertEqual(observed["snapshot_object_age_s"], 500)
        self.assertEqual(observed["restored_snapshot_object_age_s"], 600)
        self.assertIsNone(second.stores["gdw"].entry)
        self.assertEqual(observed["local_coverage_progress_age_s"], 0)

    def test_unfenced_failed_head_is_unknown_even_if_in_memory_entry_is_new(self):
        store = self.make_store("local-1", fenced=False)
        self.objects.fail_unfenced_head = True
        per_store = self.snapshot(store, "one")
        self.assertIsNotNone(store.stores["gdw"].entry)
        self.assertIsNone(per_store["snapshot_object_age_s"])
        self.assertIsNone(per_store["restored_snapshot_object_age_s"])
        self.assertEqual(per_store["local_coverage_progress_age_s"], 0)
        self.assertIn("unfenced-head", store.status()["active_errors"])

    def test_invalid_and_future_timestamps_are_unknown_not_zero(self):
        store = self.make_store("local-1")
        self.snapshot(store, "one")
        historic = self.head.observe()
        for invalid in ("", "not-a-date", "2023-11-14T22:13:21Z", "2023-11-14T22:13:20.000Z"):
            with self.subTest(invalid=invalid):
                changed = json.loads(historic.body)
                changed["snapshots"]["gdw"]["taken_at"] = invalid
                store.head = state_store.Observation(historic.revision, canonical(changed))
                self.assertIsNone(store.status()["stores"]["gdw"]["snapshot_object_age_s"])
        store.head = historic
        self.clock.advance(-1)
        per_store = store.status()["stores"]["gdw"]
        self.assertIsNone(per_store["snapshot_object_age_s"])
        self.assertIsNone(per_store["local_coverage_progress_age_s"])
        self.assertEqual(per_store["last_snapshot_age_s"], -1)
        for invalid in (None, False, "0", float("nan"), float("inf"), 10**1000):
            self.assertIsNone(state_store._telemetry_age(self.clock(), invalid))
        self.assertIsNone(state_store._snapshot_taken_at({"taken_at": "2023-11-14T22:13:20Z"}))

    def test_manifestless_adoption_does_not_promote_synthetic_restore_time(self):
        first = self.make_store("local-1", fenced=False)
        self.snapshot(first, "one")
        self.clock.advance(500)
        second = self.make_store("local-2", fenced=False)
        self.assertEqual(self.read_markers(second), ["one"])
        self.assertEqual(second.stores["gdw"].origin, state_store.ORIGIN_ADOPTED)
        self.assertIsNone(second.status()["stores"]["gdw"]["restored_snapshot_object_age_s"])
        self.assertIsNone(second.status()["stores"]["gdw"]["snapshot_object_age_s"])


if __name__ == "__main__":
    unittest.main()
