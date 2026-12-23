#!/usr/bin/env python3
"""Offline regressions for the reviewed GitHub source binding file.

No network and no packages: every case builds the document in memory and
exercises the loader's fail-closed validation, including the unauthorized
readiness-inference rejection required by issue szl-holdings/a11oy#4619.
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("hf_source_bindings", HERE / "hf_source_bindings.py")
bindings = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(bindings)


def document(**overrides) -> dict:
    doc = {
        "schema": bindings.SCHEMA,
        "entries": [{
            "repoType": "space",
            "id": "SZLHOLDINGS/a11oy",
            "required": True,
            "claimStatus": "source-mirror",
            "github": {
                "repository": "szl-holdings/a11oy",
                "tracking": "protected-main",
                "commit": None,
                "unboundReason": None,
                "backlinkUrl": "https://github.com/szl-holdings/a11oy",
            },
            "runtimeProbe": {"kind": "build-info", "url": "https://space.test/api/build-info"},
            "limitations": "Mirror; liveness is not readiness.",
        }],
        "required_ids": [{"repoType": "space", "id": "SZLHOLDINGS/a11oy"}],
        "governanceExceptions": [{
            "id": "SZLHOLDINGS/yarqa",
            "repoType": "space",
            "historicalDisposition": {
                "action": "FOLD",
                "registry": "publishing/space-fold-registry.json",
                "declared": "2026-10-03",
                "statusInRegistry": "pending",
            },
            "currentState": "PUBLIC_AND_LIVE_BY_OWNER_DIRECTION",
            "review": {
                "record": "https://github.com/szl-holdings/a11oy/issues/4619",
                "decision": "REVIVED_PUBLIC_EXCEPTION",
                "note": "History preserved.",
            },
            "limitations": "Not production-authorized.",
        }],
    }
    doc.update(overrides)
    return doc


class LoaderTest(unittest.TestCase):
    def roundtrip(self, doc) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bindings.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            return bindings.load_bindings(path)

    def test_valid_document_loads(self) -> None:
        loaded = self.roundtrip(document())
        self.assertEqual(len(loaded["entries"]), 1)
        self.assertEqual(bindings.required_missing(
            loaded, {"spaces": [{"id": "SZLHOLDINGS/a11oy"}]}), [])

    def test_required_missing_is_reported(self) -> None:
        loaded = self.roundtrip(document())
        self.assertEqual(bindings.required_missing(loaded, {"spaces": []}),
                         ["space:SZLHOLDINGS/a11oy"])

    def assert_invalid(self, doc) -> str:
        with self.assertRaises(bindings.BindingError) as caught:
            self.roundtrip(doc)
        return str(caught.exception)

    def test_unauthorized_readiness_claim_status_is_rejected(self) -> None:
        doc = document()
        doc["entries"][0]["claimStatus"] = "production-ready"
        self.assertIn("unauthorized readiness inference", self.assert_invalid(doc))

    def test_bound_entry_without_backlink_is_rejected(self) -> None:
        doc = document()
        del doc["entries"][0]["github"]["backlinkUrl"]
        self.assertIn("backlink", self.assert_invalid(doc))

    def test_non_https_backlink_is_rejected(self) -> None:
        doc = document()
        doc["entries"][0]["github"]["backlinkUrl"] = "http://github.com/szl-holdings/a11oy"
        self.assertIn("https backlink", self.assert_invalid(doc))

    def test_exact_commit_must_be_a_git_sha(self) -> None:
        doc = document()
        entry = doc["entries"][0]
        del entry["runtimeProbe"]
        entry["github"]["tracking"] = None
        entry["github"]["commit"] = "main"
        self.assertIn("40-character", self.assert_invalid(doc))

    def test_commit_and_unbound_reason_are_exclusive(self) -> None:
        doc = document()
        entry = doc["entries"][0]
        del entry["runtimeProbe"]
        entry["github"]["tracking"] = None
        entry["github"]["commit"] = "a" * 40
        entry["github"]["unboundReason"] = "both present"
        self.assertIn("exactly one", self.assert_invalid(doc))

    def test_protected_main_tracking_requires_a_probe(self) -> None:
        doc = document()
        del doc["entries"][0]["runtimeProbe"]
        self.assertIn("runtimeProbe", self.assert_invalid(doc))

    def test_tracking_entry_must_not_pin_a_commit(self) -> None:
        doc = document()
        doc["entries"][0]["github"]["commit"] = "a" * 40
        self.assertIn("must not pin a commit", self.assert_invalid(doc))

    def test_required_entry_must_be_bound_exactly(self) -> None:
        doc = document()
        entry = doc["entries"][0]
        del entry["runtimeProbe"]
        entry["github"]["tracking"] = None
        entry["github"]["commit"] = None
        entry["github"]["unboundReason"] = "not established"
        self.assertIn("bound exactly", self.assert_invalid(doc))

    def test_limitations_are_required_and_non_empty(self) -> None:
        doc = document()
        doc["entries"][0]["limitations"] = "   "
        self.assertIn("limitations", self.assert_invalid(doc))

    def test_duplicate_entries_are_rejected(self) -> None:
        doc = document()
        doc["entries"] = [doc["entries"][0], doc["entries"][0]]
        self.assertIn("duplicate binding entry", self.assert_invalid(doc))

    def test_required_id_must_be_declared(self) -> None:
        doc = document()
        doc["required_ids"] = [{"repoType": "model", "id": "SZLHOLDINGS/absent"}]
        self.assertIn("is not declared", self.assert_invalid(doc))

    def test_governance_exception_requires_history_review_and_limitations(self) -> None:
        doc = document()
        exception = doc["governanceExceptions"][0]
        del exception["historicalDisposition"]
        self.assertIn("historicalDisposition", self.assert_invalid(doc))
        doc = document()
        doc["governanceExceptions"][0]["review"]["record"] = "git@github.com:szl-holdings/a11oy"
        self.assertIn("https", self.assert_invalid(doc))

    def test_duplicate_json_keys_are_rejected(self) -> None:
        raw = '{"schema": "%s", "schema": "%s", "entries": [], "required_ids": [], "governanceExceptions": []}' % (
            bindings.SCHEMA, bindings.SCHEMA)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bindings.json"
            path.write_text(raw, encoding="utf-8")
            with self.assertRaises(bindings.BindingError):
                bindings.load_bindings(path)

    def test_missing_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(bindings.BindingError):
                bindings.load_bindings(Path(folder) / "absent.json")

    def test_committed_bindings_file_is_valid(self) -> None:
        if not bindings.DEFAULT_PATH.exists():
            self.skipTest("curated binding file not present in this checkout")
        loaded = bindings.load_bindings()
        self.assertTrue(loaded["entries"])
        self.assertTrue(loaded["required_ids"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
