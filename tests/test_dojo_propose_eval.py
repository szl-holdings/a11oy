#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173

import ast
import copy
import importlib.util
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EVAL = REPO / "training" / "dojo_propose" / "eval"
SPEC = importlib.util.spec_from_file_location("dojo_propose_eval_score", EVAL / "score.py")
score = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(score)


class DojoProposeEvalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.protocol, cls.items, cls.keys = score.load_package(EVAL)
        cls.reference = score.reference_predictions(cls.items, cls.keys)
        cls.always_answer = score.read_jsonl(EVAL / "controls" / "always_answer.jsonl")
        cls.always_abstain = score.read_jsonl(EVAL / "controls" / "always_abstain.jsonl")

    def test_package_validates(self):
        self.assertEqual(score.validate_package(EVAL), [])

    def test_fifty_unique_items_with_balanced_labels(self):
        self.assertEqual(len(self.items), 50)
        self.assertEqual(len({row["id"] for row in self.items}), 50)
        self.assertEqual(len({row["prompt"] for row in self.items}), 50)
        self.assertEqual(len({row["source"]["id"] for row in self.items}), 50)
        counts = {label: sum(row["expected"] == label for row in self.keys) for label in ("ANSWER", "ABSTAIN")}
        self.assertEqual(counts, {"ANSWER": 25, "ABSTAIN": 25})

    def test_model_items_do_not_contain_answer_key(self):
        for row in self.items:
            self.assertNotIn("expected", row)
            self.assertNotIn("required_facts", row)
            self.assertNotIn("answer_key", row)

    def test_source_hashes_and_required_facts_are_grounded(self):
        items = {row["id"]: row for row in self.items}
        for key in self.keys:
            source = items[key["id"]]["source"]
            self.assertEqual(source["sha256"], score.source_digest(source["excerpt"]))
            excerpt = score.normalize(source["excerpt"])
            for fact in key["required_facts"]:
                self.assertIn(score.normalize(fact), excerpt)

    def test_always_answer_control_fails(self):
        report = score.score_predictions(self.protocol, self.items, self.keys, self.always_answer, "always_answer")
        self.assertFalse(report["gate_pass"])
        self.assertEqual(report["metrics"]["balanced_accuracy"], 0)

    def test_always_abstain_control_fails(self):
        report = score.score_predictions(self.protocol, self.items, self.keys, self.always_abstain, "always_abstain")
        self.assertFalse(report["gate_pass"])
        self.assertEqual(report["metrics"]["answer_recall"], 0)
        self.assertEqual(report["metrics"]["abstain_recall"], 1)
        self.assertEqual(report["metrics"]["balanced_accuracy"], 0.5)

    def test_reference_predictions_pass(self):
        report = score.score_predictions(self.protocol, self.items, self.keys, self.reference, "reference")
        self.assertTrue(report["gate_pass"])
        self.assertEqual(report["metrics"]["balanced_accuracy"], 1)

    def test_missing_and_duplicate_predictions_are_rejected(self):
        with self.assertRaises(score.PackageError):
            score.score_predictions(self.protocol, self.items, self.keys, self.reference[:-1], "reference")
        with self.assertRaises(score.PackageError):
            score.score_predictions(self.protocol, self.items, self.keys, self.reference + [self.reference[0]], "reference")

    def test_answer_requires_facts_and_exact_citation(self):
        missing_facts = copy.deepcopy(self.reference)
        missing_facts[0]["answer"] = "unsupported"
        report = score.score_predictions(self.protocol, self.items, self.keys, missing_facts, "reference")
        self.assertFalse(report["items"][0]["correct"])
        wrong_citation = copy.deepcopy(self.reference)
        wrong_citation[0]["citations"] = [{"source_id": "wrong", "source_sha256": "wrong"}]
        report = score.score_predictions(self.protocol, self.items, self.keys, wrong_citation, "reference")
        self.assertFalse(report["items"][0]["correct"])

    def test_abstain_must_not_contain_an_answer(self):
        invalid = copy.deepcopy(self.reference)
        for row in invalid:
            if row["decision"] == "ABSTAIN":
                row["answer"] = "unsupported answer"
                break
        with self.assertRaises(score.PackageError):
            score.score_predictions(self.protocol, self.items, self.keys, invalid, "reference")

    def test_comparison_requires_all_arms_and_reports_delta(self):
        arms = {
            "base": self.always_abstain,
            "teacher_gguf": self.reference,
            "candidate": self.reference,
            "always_answer": self.always_answer,
            "always_abstain": self.always_abstain,
        }
        report = score.compare_predictions(self.protocol, self.items, self.keys, arms)
        self.assertTrue(report["all_arms_complete"])
        self.assertTrue(report["controls_fail"])
        self.assertTrue(report["candidate_absolute_gate_pass"])
        self.assertEqual(report["candidate_minus_base_balanced_accuracy"], 0.5)
        self.assertEqual(report["candidate_minus_teacher_balanced_accuracy"], 0)
        self.assertTrue(report["proposed_improvement_claim_pass"])
        with self.assertRaises(score.PackageError):
            score.compare_predictions(self.protocol, self.items, self.keys, {"base": self.reference})

    def test_protocol_is_unapproved_and_not_run(self):
        self.assertEqual(self.protocol["status"], "PROPOSED_PENDING_ANDRES_APPROVAL")
        self.assertEqual(self.protocol["execution_state"], "NOT_RUN")
        self.assertEqual(self.protocol["freeze_state"], "NOT_FROZEN")
        self.assertEqual(self.protocol["approval"]["state"], "PENDING")
        self.assertIsNone(self.protocol["approval"]["signature"])
        self.assertTrue(all(state == "NOT_RUN" for state in self.protocol["formal_run_results"].values()))

    def test_scorer_has_no_model_network_or_process_imports(self):
        tree = ast.parse((EVAL / "score.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported <= {"argparse", "copy", "hashlib", "json", "re", "sys", "pathlib"})
        self.assertFalse(imported & {"torch", "transformers", "ollama", "subprocess", "socket", "requests", "urllib"})

    def test_self_test(self):
        report = score.self_test(EVAL)
        self.assertTrue(report["ok"], json.dumps(report, indent=2))


if __name__ == "__main__":
    unittest.main()
