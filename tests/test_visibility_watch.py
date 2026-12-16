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
        self.assertEqual(len(list(self.receipts.glob("watch_*.json"))), 1)
        self.run_with(snapshot(models=["a"]))
        self.assertEqual(len(list(self.receipts.glob("watch_*.json"))), 2)
        self.run_with(snapshot(models=["b", "c", "d"]), threshold=1)
        results = sorted(json.loads(p.read_text())["result"] for p in self.receipts.glob("watch_*.json"))
        self.assertEqual(len(results), 3)
        self.assertEqual(results, ["BASELINE_RECORDED", "SWEEP_DETECTED", "UNCHANGED"])

    def test_state_recorded_for_another_organisation_is_refused(self):
        self.run_with(snapshot(models=["a"]))
        argv = ["--org", "OTHERORG", "--state", str(self.state), "--decision", str(self.decision),
                "--receipts", str(self.receipts)]
        with mock.patch.object(watch, "fetch_public", return_value=[]):
            self.assertEqual(watch.main(argv), 2)
        self.assertEqual(json.loads(self.state.read_text())["org"], "SZLHOLDINGS")



class FakeResponse:
    def __init__(self, rows, next_url=None):
        self._rows = rows
        self.links = {"next": {"url": next_url}} if next_url else {}

    def raise_for_status(self):
        return None

    def json(self):
        return self._rows


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "timeout": timeout})
        return self.pages[len(self.calls) - 1]


class FetchPublicTest(unittest.TestCase):
    def fetch(self, pages):
        session = FakeSession(pages)
        fake_utils = mock.MagicMock()
        fake_utils.get_session.return_value = session
        modules = {"huggingface_hub": mock.MagicMock(), "huggingface_hub.utils": fake_utils}
        with mock.patch.dict("sys.modules", modules), mock.patch.dict(os.environ, {"HF_TOKEN": "x"}):
            return watch.fetch_public("SZLHOLDINGS", "models"), session

    def test_follows_pagination_to_the_last_page(self):
        pages = [
            FakeResponse([{"id": "O/a", "private": False}, {"id": "O/b", "private": True}], "https://huggingface.co/api/models?cursor=next"),
            FakeResponse([{"id": "O/c", "private": False}]),
        ]
        names, session = self.fetch(pages)
        self.assertEqual(names, ["O/a", "O/c"])
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[1]["url"], "https://huggingface.co/api/models?cursor=next")

    def test_rejects_untrusted_pagination_before_second_request(self):
        for url in ("https://example.invalid/api/models", "http://huggingface.co/api/models",
                    "https://huggingface.co/api/spaces", "https://huggingface.co:444/api/models",
                    "https://huggingface.co@example.invalid/api/models",
                    "https://huggingface.co/api/models#fragment"):
            with self.subTest(url=url):
                session = FakeSession([FakeResponse([], url)])
                fake_utils = mock.MagicMock()
                fake_utils.get_session.return_value = session
                modules = {"huggingface_hub": mock.MagicMock(), "huggingface_hub.utils": fake_utils}
                with mock.patch.dict("sys.modules", modules), mock.patch.dict(os.environ, {"HF_TOKEN": "x"}):
                    with self.assertRaises(ValueError):
                        watch.fetch_public("SZLHOLDINGS", "models")
                self.assertEqual(len(session.calls), 1)

    def test_every_request_is_bounded_by_a_timeout(self):
        _, session = self.fetch([FakeResponse([])])
        self.assertTrue(all(call["timeout"] == watch.REQUEST_TIMEOUT_SECONDS for call in session.calls))

    def test_row_without_an_explicit_private_flag_is_refused(self):
        with self.assertRaises(ValueError):
            self.fetch([FakeResponse([{"id": "O/a"}])])

    def test_non_array_listing_is_refused(self):
        with self.assertRaises(ValueError):
            self.fetch([FakeResponse({"error": "x"})])

    def test_endless_pagination_is_refused_not_truncated(self):
        pages = [FakeResponse([{"id": f"O/{i}", "private": False}], "https://huggingface.co/api/models?cursor=next")
                 for i in range(watch.MAX_PAGES)]
        with self.assertRaises(RuntimeError):
            self.fetch(pages)


if __name__ == "__main__":
    unittest.main()
