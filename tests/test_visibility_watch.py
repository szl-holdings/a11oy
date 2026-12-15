import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import szl_visibility_watch as watch


def snapshot(models=(), datasets=(), spaces=()):
    return {
        "models": sorted(f"SZLHOLDINGS/{m}" for m in models),
        "datasets": sorted(f"SZLHOLDINGS/{d}" for d in datasets),
        "spaces": sorted(f"SZLHOLDINGS/{s}" for s in spaces),
    }


class DiffTest(unittest.TestCase):
    def test_reports_added_and_removed_per_surface(self):
        old = snapshot(models=["a", "b"], datasets=["c"], spaces=["d"])
        new = snapshot(models=["b", "c"], datasets=["c"], spaces=["d", "e"])
        changes = watch.diff_public(old, new)
        self.assertEqual(changes["models"], {"added": ["SZLHOLDINGS/c"], "removed": ["SZLHOLDINGS/a"]})
        self.assertNotIn("datasets", changes)
        self.assertEqual(changes["spaces"], {"added": ["SZLHOLDINGS/e"], "removed": []})

    def test_size_counts_both_directions(self):
        old = snapshot(models=["a", "b"], datasets=["c"])
        new = snapshot(models=["c"], datasets=["c", "d"])
        self.assertEqual(watch.change_size(watch.diff_public(old, new)), 4)

    def test_identical_snapshots_produce_no_change(self):
        same = snapshot(models=["a"], datasets=["b"], spaces=["c"])
        self.assertEqual(watch.diff_public(same, same), {})


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state.json"
        self.decision = self.root / "decision.json"
        self.receipts = self.root / "receipts"

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, current, threshold=5):
        def fake_fetch(org, surface):
            return current[surface]

        argv = ["--state", str(self.state), "--decision", str(self.decision),
                "--receipts", str(self.receipts), "--threshold", str(threshold)]
        with mock.patch.object(watch, "fetch_public", side_effect=fake_fetch):
            return watch.main(argv)

    def test_first_run_records_baseline(self):
        self.assertEqual(self.run_with(snapshot(models=["a"])), 0)
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["schema"], watch.SCHEMA_STATE)
        self.assertEqual(saved["public"]["models"], ["SZLHOLDINGS/a"])

    def test_unchanged_run_is_clean_and_keeps_state(self):
        self.run_with(snapshot(models=["a"]))
        before = self.state.stat().st_mtime
        self.assertEqual(self.run_with(snapshot(models=["a"])), 0)
        self.assertGreaterEqual(self.state.stat().st_mtime, before)

    def test_churn_under_threshold_is_accepted(self):
        self.run_with(snapshot(models=["a", "b"]))
        self.assertEqual(self.run_with(snapshot(models=["a", "b", "c"]), threshold=5), 0)
        saved = json.loads(self.state.read_text())
        self.assertIn("SZLHOLDINGS/c", saved["public"]["models"])

    def test_bulk_change_is_a_sweep_and_leaves_state_alone(self):
        self.run_with(snapshot(models=["a", "b", "c"], datasets=["d"]))
        swept = snapshot(models=["a"], datasets=[])
        self.assertEqual(self.run_with(swept, threshold=2), 3)
        saved = json.loads(self.state.read_text())
        self.assertIn("SZLHOLDINGS/b", saved["public"]["models"])

    def test_sweep_reports_again_after_being_seen_once(self):
        self.run_with(snapshot(models=["a", "b", "c"]))
        swept = snapshot(models=["a"])
        self.assertEqual(self.run_with(swept, threshold=2), 3)
        self.assertEqual(self.run_with(swept, threshold=2), 3)

    def test_fresh_decision_accepts_the_sweep(self):
        self.run_with(snapshot(models=["a", "b", "c"]))
        swept = snapshot(models=["a"])
        self.decision.write_text(json.dumps({
            "schema": watch.SCHEMA_DECISION, "at": "2026-12-15T00:00:00Z",
            "reason": "deliberate narrowing of the model ladder"}))
        os.utime(self.decision, (self.state.stat().st_mtime + 10,) * 2)
        self.assertEqual(self.run_with(swept, threshold=3), 0)
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["public"]["models"], ["SZLHOLDINGS/a"])

    def test_stale_decision_does_not_excuse_a_later_sweep(self):
        self.run_with(snapshot(models=["a", "b", "c"]))
        self.decision.write_text(json.dumps({
            "schema": watch.SCHEMA_DECISION, "at": "2026-12-15T00:00:00Z", "reason": "old"}))
        os.utime(self.decision, (self.state.stat().st_mtime - 60,) * 2)
        self.assertEqual(self.run_with(snapshot(models=["a"]), threshold=2), 3)

    def test_decision_without_a_reason_is_not_a_decision(self):
        self.run_with(snapshot(models=["a", "b", "c"]))
        self.decision.write_text(json.dumps({
            "schema": watch.SCHEMA_DECISION, "at": "2026-12-15T00:00:00Z", "reason": "   "}))
        os.utime(self.decision, (self.state.stat().st_mtime + 10,) * 2)
        self.assertEqual(self.run_with(snapshot(models=["a"]), threshold=2), 3)

    def test_unreadable_organisation_exits_two(self):
        argv = ["--state", str(self.state), "--decision", str(self.decision),
                "--receipts", str(self.receipts)]
        with mock.patch.object(watch, "fetch_public", side_effect=RuntimeError("no token")):
            self.assertEqual(watch.main(argv), 2)

    def test_every_run_writes_a_receipt(self):
        self.run_with(snapshot(models=["a"]))
        self.run_with(snapshot(models=["b", "c", "d"]), threshold=1)
        self.assertEqual(len(list(self.receipts.glob("watch_*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
