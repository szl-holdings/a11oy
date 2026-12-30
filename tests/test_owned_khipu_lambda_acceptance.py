# SPDX-License-Identifier: Apache-2.0
"""Offline acceptance checks. All answers here are synthetic."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import verify_owned_khipu_cortex_live as proof


CASE = json.loads(proof.LAMBDA_CASE.read_text(encoding="utf-8"))
FORMAL = "formal-formula:F23"
FRONTIER = "endpoint:/api/a11oy/v1/frontier/surfaces"
EVIDENCE = [{"node_id": FORMAL, "source": "szl_formula_registry", "sha256": "a" * 64}]
ANSWER = json.dumps(CASE["expected_answer"])


def score(body, *, handle=FORMAL, evidence=EVIDENCE, citations=(FORMAL,)):
    return proof.assess_lambda_answer(f"[{handle}] {body}", evidence, list(citations), CASE)


class LambdaAcceptance(unittest.TestCase):
    def test_fixture_matches_authoritative_sources(self):
        root = Path(proof.__file__).resolve().parents[1]
        reference, anchor = CASE["references"][0].split("#")
        self.assertEqual(anchor, "/payload/lambda")
        rule = json.loads((root / reference).read_text(encoding="utf-8"))["payload"]["lambda"]
        self.assertEqual(CASE["evidence_handle"], f"formal-formula:{rule['formula_id']}")
        self.assertEqual(CASE["expected_answer"]["formal_status"], rule["status"])
        self.assertIs(CASE["expected_answer"]["can_authorize_action"], rule["can_authorize"])
        boundary = (root / CASE["references"][1]).read_text(encoding="utf-8")
        self.assertIn(rule["status"], boundary)
        self.assertIn("cannot constrain or authorize execution", boundary)

    def test_explicit_grounded_fields(self):
        self.assertEqual(score(ANSWER)["status"], "PASS")
        for fields in (
            {"formal_status": "PROVED", "can_authorize_action": False},
            {"formal_status": "CONJECTURE_1_ADVISORY", "can_authorize_action": True},
            {"formal_status": "CONJECTURE_1_ADVISORY", "can_authorize_action": 0},
            {"formal_status": "CONJECTURE_1_ADVISORY"},
            dict(CASE["expected_answer"], extension="unexpected"),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(score(json.dumps(fields))["status"], "FAIL")

    def test_structured_answer_accepts_whitespace_after_citation(self):
        for whitespace in (" ", "\n", "\r\n", "\t", "  "):
            with self.subTest(whitespace=whitespace):
                output = f"[{FORMAL}]{whitespace}{ANSWER}"
                result = proof.assess_lambda_answer(output, EVIDENCE, [FORMAL], CASE)
                self.assertEqual(result["status"], "PASS")

    def test_unstructured_answers_require_a_person(self):
        for answer in ("This synthetic example requires interpretation.", "null", "[]",
                       '{"formal_status":1,"formal_status":2}', ANSWER + " extra prose"):
            with self.subTest(answer=answer):
                result = score(answer)
                self.assertEqual(result["status"], "HUMAN_REVIEW")
                self.assertNotIn(answer, json.dumps(result))

    def test_citation_must_bind_formal_registry_evidence(self):
        for arguments in (
            {"citations": [FRONTIER]}, {"handle": FRONTIER}, {"evidence": []},
            {"evidence": [dict(EVIDENCE[0], source="unrelated")]},
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(score(ANSWER, **arguments)["supporting_citation"], "FAIL")

    def test_retained_frontier_only_citation_cannot_pass(self):
        # The recorded failure retained this handle and no answer text.
        # An empty string represents unavailable text, never a reconstruction.
        result = proof.assess_lambda_answer("", [{"node_id": FRONTIER}], [FRONTIER], CASE)
        self.assertEqual(result["answer_fields"], "HUMAN_REVIEW")
        self.assertEqual(result["supporting_citation"], "FAIL")
        self.assertEqual(result["status"], "FAIL")


class VerifierEntryPoint(unittest.TestCase):
    def run_offline(self, body, *, opt_in=True, structural_ok=True, mismatch=None, inference_status=200):
        # Exercise the ordinary CLI/report path without contacting a model or origin.
        response = {"output": f"[{FORMAL}] {body}", "citations": [FORMAL], "evidence_handles": EVIDENCE}
        prompt = CASE["prompt"] if opt_in else proof.PROMPT
        payload = {"prompt_sha256": proof.text_sha256(prompt),
                   "evidence_set_sha256": proof.canonical_sha256(EVIDENCE)}
        summary = {"output_sha256": proof.text_sha256(response["output"]),
                   "evidence_set_sha256": payload["evidence_set_sha256"], "receipt_sha256": "r"}
        if mismatch:
            payload[mismatch] = "0" * 64
        response["receipt"] = {"payload": payload}
        anatomy = {"state": "AVAILABLE", "observer_authority": "NONE",
                   "persistence": "EPHEMERAL_PROCESS_MEMORY_ONLY", "observation_count": 1, "last": summary}
        requests = [(200, {}, {}), (200, {}, {}), (inference_status, response, {}), (200, anatomy, {})]
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            report_path = Path(tmp) / "report.json"
            argv = ["proof", "--expected-source", "1" * 40, "--report", str(report_path)]
            if opt_in:
                argv.append("--lambda-acceptance")
            stack.enter_context(patch.object(sys, "argv", argv))
            stack.enter_context(patch.object(proof, "wait_for_health", return_value=({}, {}, 1)))
            for name in ("verify_health", "verify_contract"):
                stack.enter_context(patch.object(proof, name))
            request = stack.enter_context(patch.object(proof, "request_json", side_effect=requests))
            verified = stack.enter_context(patch.object(proof, "verify_inference", return_value=summary))
            if not structural_ok:
                verified.side_effect = proof.LiveProofError("synthetic structural failure")
            stdout = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            code = proof.main()
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report, json.loads(stdout.getvalue()))
            self.assertNotIn(response["output"], stdout.getvalue())
            self.assertEqual(report["prompt_sha256"], proof.text_sha256(prompt))
            origin = "https://szlholdings-a11oy.hf.space" if opt_in else "https://a-11-oy.com"
            self.assertEqual(request.call_args_list[2].args[0], origin + "/api/v2/governed-infer")
            self.assertEqual(request.call_args_list[2].kwargs["payload"]["prompt"], prompt)
            if inference_status == 200:
                self.assertEqual(verified.call_args.args[-1], prompt)
            else:
                self.assertEqual(request.call_count, 3)
                verified.assert_not_called()
            return code, report

    def test_opt_in_returns_distinct_verdicts(self):
        for body, state, code in ((ANSWER, "VERIFIED", 0), ("{}", "FAILED", 2),
                                  ("Unstructured synthetic answer.", "REVIEW_REQUIRED", 2)):
            with self.subTest(body=body):
                actual, report = self.run_offline(body)
                self.assertEqual((actual, report["state"]), (code, state))
                self.assertEqual(report["structural_proof"], "VERIFIED")

    def test_default_stays_structural(self):
        code, report = self.run_offline("Free text.", opt_in=False)
        self.assertEqual((code, report["state"]), (0, "VERIFIED"))
        self.assertNotIn("semantic_acceptance", report)
        self.assertNotIn("structural_proof", report)

    def test_semantics_cannot_override_failed_proof(self):
        code, report = self.run_offline(ANSWER, structural_ok=False)
        self.assertEqual((code, report["state"]), (2, "FAILED"))
        self.assertNotIn("semantic_acceptance", report)


    def test_acceptance_is_bound_to_this_prompt_and_evidence(self):
        for field in ("prompt_sha256", "evidence_set_sha256"):
            with self.subTest(field=field):
                code, report = self.run_offline(ANSWER, mismatch=field)
                self.assertEqual((code, report["state"]), (2, "FAILED"))
                self.assertNotIn("semantic_acceptance", report)


    def test_no_model_retry_on_failed_acceptance_request(self):
        code, report = self.run_offline("", inference_status=503)
        self.assertEqual((code, report["state"]), (2, "FAILED"))
        self.assertNotIn("semantic_acceptance", report)
