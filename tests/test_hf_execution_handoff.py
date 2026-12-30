#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline negative tests. Fixture keys confer no production authority."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "hf_execution_handoff", ROOT / ".github/scripts/admit_execution_handoff.py")
HANDOFF = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HANDOFF)


class ExecutionHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pins = {"schema": "szl.execution-authority-pins/v1"}
        for role in ("approval", "runtime"):
            public = ec.generate_private_key(ec.SECP256R1()).public_key()
            pins[role + "_public_pem"] = public.public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
            normalized = pins[role + "_public_pem"].encode().strip()
            pins[role + "_key_id"] = hashlib.sha256(normalized).hexdigest()
        cls.env = {
            "GITHUB_EVENT_NAME": "workflow_dispatch", "VERIFY_CURRENT_DEPLOYMENT": "true",
            "OPEN_DEPLOY_WINDOW": "false", "PUBLISH_VERTICAL_FLAGSHIPS": "false",
            "A11OY_EXECUTION_HF_REVISION": "b" * 40, "A11OY_EXECUTION_BOOT_ID": "fixture-boot",
            "A11OY_EXECUTION_RUN_NONCE": "c" * 64,
            "A11OY_EXECUTION_AUTHORITY_PINS_JSON": json.dumps(pins),
        }
        cls.pins = pins

    def context(self, **changes):
        return HANDOFF.independent_context("a" * 40, {**self.env, **changes})

    def test_verification_requires_manual_and_no_mutation_flags(self):
        self.assertTrue(HANDOFF.validate_invocation(self.env))
        for change in ({"GITHUB_EVENT_NAME": "push"}, {"OPEN_DEPLOY_WINDOW": "true"},
                       {"PUBLISH_VERTICAL_FLAGSHIPS": "true"}, {"VERTICAL_PLAN_JSON": "{}"},
                       {"VERIFY_CURRENT_DEPLOYMENT": "True"}):
            with self.subTest(change=change), self.assertRaises(HANDOFF.HandoffBlocked):
                HANDOFF.validate_invocation({**self.env, **change})
        self.assertFalse(HANDOFF.validate_invocation({"GITHUB_EVENT_NAME": "push"}))

    def test_vertical_dispatch_preflight_rejects_invalid_or_missing_plan(self):
        source = "a" * 40
        valid = json.dumps({"complete": True, "approved": True,
                            "expected_source_revision": source})
        manual = {"GITHUB_EVENT_NAME": "workflow_dispatch",
                  "VERIFY_CURRENT_DEPLOYMENT": "false",
                  "OPEN_DEPLOY_WINDOW": "true",
                  "PUBLISH_VERTICAL_FLAGSHIPS": "true", "GITHUB_SHA": source}
        cases = [
            ({}, "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": ""}, "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": "{}"}, "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": json.dumps({"complete": True, "approved": False,
                 "expected_source_revision": source})}, "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": json.dumps({"complete": True, "approved": True,
                 "expected_source_revision": "b" * 40})}, "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": '{"complete":true,"complete":true,"approved":true}'},
             "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": '{"complete":true,"approved":true,"n":NaN}'},
             "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": " " * 70000}, "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": valid, "GITHUB_SHA": "c" * 40},
             "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED"),
            ({"VERTICAL_PLAN_JSON": valid, "GITHUB_EVENT_NAME": "push"},
             "VERTICAL_MANUAL_DISPATCH_REQUIRED"),
        ]
        with mock.patch.object(HANDOFF, "collector") as network:
            for delta, code in cases:
                with self.subTest(delta=delta):
                    with self.assertRaisesRegex(HANDOFF.HandoffBlocked, code):
                        HANDOFF.validate_invocation({**manual, **delta})
            network.assert_not_called()

    def test_rejected_vertical_invocation_exits_before_credentials_or_provider(self):
        source = "a" * 40
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_SHA": source,
               "VERIFY_CURRENT_DEPLOYMENT": "false", "OPEN_DEPLOY_WINDOW": "true",
               "PUBLISH_VERTICAL_FLAGSHIPS": "true", "VERTICAL_PLAN_JSON": ""}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(HANDOFF, "collector") as network, \
                redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(HANDOFF.main(["--validate-invocation"]), 2)
        report = json.loads(stderr.getvalue())
        self.assertEqual(report["stage"], "INVOCATION")
        self.assertEqual(report["error"], "VERTICAL_PLAN_INCOMPLETE_OR_UNAPPROVED")
        self.assertFalse(report["execution_authorized"])
        self.assertFalse(report["provider_state_changed"])
        network.assert_not_called()

    def test_complete_exact_source_vertical_plan_admitted_without_execution(self):
        source = "a" * 40
        plan = json.dumps({"complete": True, "approved": True,
                           "expected_source_revision": source})
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_SHA": source, "VERIFY_CURRENT_DEPLOYMENT": "false",
               "OPEN_DEPLOY_WINDOW": "true", "PUBLISH_VERTICAL_FLAGSHIPS": "true",
               "VERTICAL_PLAN_JSON": plan}
        with mock.patch.object(HANDOFF, "collector") as network, redirect_stdout(io.StringIO()) as output:
            self.assertFalse(HANDOFF.validate_invocation(env))
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(HANDOFF.main(["--validate-invocation"]), 0)
            network.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()),
                         {"invocation_valid": True, "execution_authorized": False})

    def test_plan_must_not_hide_in_product_only_dispatch(self):
        source = "a" * 40
        valid = json.dumps({"complete": True, "approved": True,
                            "expected_source_revision": source})
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_SHA": source,
               "VERIFY_CURRENT_DEPLOYMENT": "false", "OPEN_DEPLOY_WINDOW": "true",
               "PUBLISH_VERTICAL_FLAGSHIPS": "false", "VERTICAL_PLAN_JSON": valid}
        with self.assertRaisesRegex(HANDOFF.HandoffBlocked, "VERTICAL_PLAN_WITHOUT_REQUEST"):
            HANDOFF.validate_invocation(env)
        self.assertFalse(HANDOFF.validate_invocation(
            {**env, "VERTICAL_PLAN_JSON": ""}))
        self.assertFalse(HANDOFF.validate_invocation({"GITHUB_EVENT_NAME": "push"}))

    def test_each_independent_context_field_is_required_before_network(self):
        with mock.patch.object(HANDOFF, "admit") as network:
            for field in ("HF_REVISION", "BOOT_ID", "RUN_NONCE"):
                for missing in ("", " "):
                    with self.subTest(field=field, missing=missing):
                        with self.assertRaisesRegex(HANDOFF.HandoffBlocked, "EXECUTION_CONTEXT_REQUIRED"):
                            self.context(**{"A11OY_EXECUTION_" + field: missing})
            network.assert_not_called()

    def test_run_2164_missing_context_retains_names_without_values(self):
        names = HANDOFF.CONTEXT_VARIABLES
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, failure, github = (root / name for name in
                                       ("handoff.json", "handoff-failure.json", "outputs.txt"))
            summary = root / "summary.md"
            env = {**self.env, **{name: "" for name in names},
                   "A11OY_CODE_ADMIN_KEY": "private-credential-value"}
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(HANDOFF, "collector") as collector, \
                    redirect_stderr(stderr):
                result = HANDOFF.main([
                    "--source-sha", "a" * 40, "--output", str(output),
                    "--failure-output", str(failure), "--github-output", str(github),
                ])
            self.assertEqual(result, 2)
            self.assertFalse(output.exists())
            self.assertFalse(github.exists())
            collector.assert_not_called()
            report = json.loads(failure.read_bytes())
            self.assertEqual(report, {
                "schema": "szl.execution-handoff-failure/v1",
                "source_revision": "a" * 40,
                "stage": "CONTEXT_CONFIGURATION",
                "error": "EXECUTION_CONTEXT_REQUIRED",
                "context_frozen": False,
                "execution_authorized": False,
                "export_collected": False,
                "provider_state_changed": False,
                "missing_variables": list(names),
            })
            self.assertEqual(json.loads(stderr.getvalue()), report)
            self.assertNotIn("private-credential-value", failure.read_text())

            with mock.patch.dict(os.environ, {
                "HANDOFF_OWNER_BEFORE_OUTCOME": "success",
                "HANDOFF_CONTEXT_OUTCOME": "failure",
                "HANDOFF_OWNER_AFTER_OUTCOME": "skipped",
            }, clear=True), redirect_stdout(io.StringIO()):
                result = HANDOFF.main([
                    "--record-workflow-failure", "--source-sha", "a" * 40,
                    "--failure-output", str(failure), "--summary-output", str(summary),
                ])
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(failure.read_bytes()), report)
            summary_text = summary.read_text(encoding="utf-8")
            self.assertIn("independently admitted context is missing", summary_text)
            for name in names:
                self.assertIn(name, summary_text)
            self.assertIn("cannot select these values", summary_text)

    def test_pin_failure_receipt_retains_only_a_fixed_reader_reason(self):
        env = {"HANDOFF_OWNER_BEFORE_OUTCOME": "success", "HANDOFF_PINS_OUTCOME": "failure",
               "HANDOFF_CONTEXT_OUTCOME": "skipped", "HANDOFF_OWNER_AFTER_OUTCOME": "skipped"}
        cases = (
            (b"PIN_VARIABLE_READ_FAILED\n", "PIN_VARIABLE_READ_FAILED"),
            (b"PIN_VARIABLE_READ_FAILED HTTP_403\n", "PIN_VARIABLE_READ_FAILED_HTTP_403"),
            (b"PIN_VARIABLE_READ_FAILED TRANSPORT\n", "PIN_VARIABLE_READ_FAILED_TRANSPORT"),
            (b"PIN_VARIABLE_MISSING\n", "PIN_VARIABLE_MISSING"),
            (b"PIN_CREDENTIAL_MISSING\n", "PIN_CREDENTIAL_MISSING"),
            (b"PIN_VARIABLE_INVALID\n", "PIN_VARIABLE_INVALID"),
            (b"PIN_VARIABLE_READ_FAILED HTTP_999\n", "PIN_READ_UNAVAILABLE"),
            (b"PIN_VARIABLE_READ_FAILED HTTP_403\nFIXTURE_SECRET\n", "PIN_READ_UNAVAILABLE"),
            (b"PIN_VARIABLE_READ_FAILED FIXTURE_SECRET\n", "PIN_READ_UNAVAILABLE"),
            (b"PIN_READ_GREEN 3\n", "PIN_READ_UNAVAILABLE"),
            (b"\xff" * 512, "PIN_READ_UNAVAILABLE"),
            (None, "PIN_READ_UNAVAILABLE"),
        )
        for data, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                failure, summary, result = root / "failure.json", root / "summary", root / "result"
                if data is not None:
                    result.write_bytes(data)
                with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out:
                    rc = HANDOFF.main([
                        "--record-workflow-failure", "--source-sha", "a" * 40,
                        "--failure-output", str(failure), "--summary-output", str(summary),
                        "--pin-result", str(result),
                    ])
                self.assertEqual(rc, 0)
                report = HANDOFF.read_failure(failure)
                self.assertEqual(report["stage"], "EXECUTION_PIN_READ")
                self.assertEqual(report["error"], expected)
                self.assertIn(expected, summary.read_text())
                self.assertFalse(report["execution_authorized"])
                self.assertFalse(report["context_frozen"])
                self.assertNotIn("FIXTURE_SECRET", failure.read_text() + summary.read_text() + out.getvalue())

    def test_metadata_denial_stops_before_retry(self):
        read = HANDOFF.collector()
        for code in ("HF_METADATA_CREDENTIALS_REQUIRED", "HF_METADATA_ACCESS_DENIED"):
            def refused(*args, **kwargs):
                raise read.CollectionBlocked(code)
            report, bracket, sleeper = self._run_runtime_failure(refused)
            self.assertEqual(report["error"], code)
            bracket.assert_called_once()
            sleeper.assert_not_called()

    def test_run_2162_supersession_retains_distinct_failure_and_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            failure, summary = root / "handoff-failure.json", root / "summary.md"
            env = {
                "HANDOFF_OWNER_BEFORE_OUTCOME": "failure",
                "HANDOFF_OWNER_BEFORE_STATUS": "SUPERSEDED_BY_NEWER_MAIN",
                "HANDOFF_CONTEXT_OUTCOME": "skipped",
                "HANDOFF_OWNER_AFTER_OUTCOME": "skipped",
            }
            with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()):
                result = HANDOFF.main([
                    "--record-workflow-failure", "--source-sha", "a" * 40,
                    "--failure-output", str(failure), "--summary-output", str(summary),
                ])
            self.assertEqual(result, 0)
            report = json.loads(failure.read_bytes())
            self.assertEqual(report["stage"], "SOURCE_OWNERSHIP_BEFORE")
            self.assertEqual(report["error"], "SUPERSEDED_BY_NEWER_MAIN")
            self.assertFalse(report["provider_state_changed"])
            summary_text = summary.read_text(encoding="utf-8")
            self.assertIn("SUPERSEDED_BY_NEWER_MAIN", summary_text)
            self.assertIn("newer protected main", summary_text)
            self.assertNotIn("complete the approved bounded execution", summary_text)

    def test_exact_context_and_independent_public_pins_are_required(self):
        changes = [
            {"A11OY_EXECUTION_HF_REVISION": "main"},
            {"A11OY_EXECUTION_RUN_NONCE": "c" * 64 + "\ninjected=true"},
            {"A11OY_EXECUTION_AUTHORITY_PINS_JSON": "{}"},
            {"A11OY_EXECUTION_AUTHORITY_PINS_JSON": "{}" * 9000},
            {"A11OY_EXECUTION_AUTHORITY_PINS_JSON": '{"schema":1,"schema":2}'},
            {"A11OY_EXECUTION_AUTHORITY_FILE": "untrusted.json"},
            {"A11OY_EXECUTION_AUTHORITY_FILE": ""},
        ]
        same_key = dict(self.pins, approval_public_pem=self.pins["runtime_public_pem"],
                        approval_key_id=self.pins["runtime_key_id"])
        changes.append({"A11OY_EXECUTION_AUTHORITY_PINS_JSON": json.dumps(same_key)})
        for change in changes:
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                self.context(**change)
        with self.assertRaises(ValueError):
            HANDOFF.independent_context("main", self.env)

    def test_two_identity_bound_readbacks_must_match(self):
        context, pins = self.context()
        snapshot = {"storage_epoch": 1, "store_ids": ["fixture"]}
        with mock.patch.object(HANDOFF.collector(), "bracket", side_effect=[snapshot, snapshot]) as read:
            report = HANDOFF.admit(object(), context, pins)
        self.assertEqual(read.call_count, 2)
        self.assertFalse(report["execution_authorized"])
        self.assertFalse(report["export_collected"])
        self.assertFalse(report["provider_state_changed"])
        self.assertEqual(report["source_revision"], context.source_revision)
        with mock.patch.object(HANDOFF.collector(), "bracket",
                               side_effect=[snapshot, {"storage_epoch": 2}] * HANDOFF.BRACKET_ROUNDS) as read:
            with self.assertRaisesRegex(HANDOFF.HandoffBlocked, "SOURCE_RUNTIME_OR_STORAGE_CHANGED"):
                HANDOFF.admit(object(), context, pins)
        self.assertEqual(read.call_count, 2 * HANDOFF.BRACKET_ROUNDS)

    def test_transient_flush_between_brackets_still_admits_stable_store(self):
        context, pins = self.context()
        stable = {"storage_epoch": 1, "store_ids": ["fixture"]}
        transient = {"storage_epoch": 2, "store_ids": ["fixture"]}
        with mock.patch.object(HANDOFF.collector(), "bracket",
                               side_effect=[transient, stable, stable, stable]) as read:
            report = HANDOFF.admit(object(), context, pins)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(report["bracket"], stable)
        self.assertFalse(report["execution_authorized"])
        self.assertFalse(report["provider_state_changed"])

    def test_invalid_context_retains_fixed_reason_without_values_or_network(self):
        cases = [
            ({"A11OY_EXECUTION_RUN_NONCE": "c" * 32}, "RUN_NONCE_REQUIRED"),
            ({"A11OY_EXECUTION_RUN_NONCE": "private-input-value"}, "RUN_NONCE_REQUIRED"),
            ({"A11OY_EXECUTION_HF_REVISION": "main"}, "EXACT_EXECUTION_REVISIONS_REQUIRED"),
            ({"A11OY_EXECUTION_BOOT_ID": " fixture-boot"}, "RUNTIME_BOOT_REQUIRED"),
        ]
        for pins, expected in (
            (dict(self.pins, approval_key_id=self.pins["runtime_key_id"]),
             "SEPARATE_APPROVAL_AUTHORITY_REQUIRED"),
            (dict(self.pins, approval_key_id="short"), "PUBLIC_KEY_PIN_REQUIRED"),
            (dict(self.pins, approval_public_pem="not a public key"), "INVALID_PUBLIC_KEY"),
            (dict(self.pins, approval_key_id="f" * 64), "PUBLIC_KEY_PIN_MISMATCH"),
        ):
            cases.append(({"A11OY_EXECUTION_AUTHORITY_PINS_JSON": json.dumps(pins)}, expected))
        for changes, expected in cases:
            with self.subTest(reason=expected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, failure, github = (root / name for name in
                                           ("handoff.json", "failure.json", "outputs.txt"))
                stderr = io.StringIO()
                with mock.patch.dict(os.environ, {**self.env, **changes}, clear=True), \
                        mock.patch.object(HANDOFF, "admit") as network, redirect_stderr(stderr):
                    result = HANDOFF.main([
                        "--source-sha", "a" * 40, "--output", str(output),
                        "--failure-output", str(failure), "--github-output", str(github),
                    ])
                self.assertEqual(result, 2)
                network.assert_not_called()
                self.assertFalse(output.exists())
                self.assertFalse(github.exists())
                report = json.loads(failure.read_bytes())
                self.assertEqual(report["stage"], "CONTEXT_CONFIGURATION")
                self.assertEqual(report["error"], expected)
                self.assertFalse(report["context_frozen"])
                self.assertFalse(report["execution_authorized"])
                self.assertFalse(report["provider_state_changed"])
                self.assertEqual(json.loads(stderr.getvalue()), report)
                self.assertNotIn("private-input-value", failure.read_text())
                self.assertNotIn("PUBLIC KEY", failure.read_text())

    def test_frozen_outputs_ignore_later_environment_changes(self):
        context, pins = self.context()
        with mock.patch.dict(os.environ, {"A11OY_EXECUTION_HF_REVISION": "d" * 40}):
            outputs = dict(line.split("=", 1) for line in HANDOFF.frozen_outputs(context, pins).splitlines())
        self.assertEqual(outputs["hf_revision"], "b" * 40)
        self.assertEqual(outputs["run_nonce"], "c" * 64)
        self.assertEqual(json.loads(outputs["authority_pins"]), pins)
        self.assertEqual(len(outputs), 4)

    def test_context_reason_classifier_never_echoes_unknown_or_untyped_errors(self):
        gate = HANDOFF.collector().gate
        errors = (
            gate.CombinedEvidenceError("private-input-value"),
            gate.acceptance.EvidenceError("UNKNOWN_PROVIDER_CODE"),
            gate.CombinedEvidenceError("RUN_NONCE_REQUIRED\nprivate-input-value"),
            ValueError("RUN_NONCE_REQUIRED"),
        )
        for error in errors:
            with self.subTest(kind=type(error).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                failure, output, github = (root / name for name in
                                           ("failure.json", "handoff.json", "outputs.txt"))
                stderr = io.StringIO()
                with mock.patch.dict(os.environ, self.env, clear=True), \
                        mock.patch.object(gate, "_context", side_effect=error), \
                        mock.patch.object(HANDOFF, "admit") as network, redirect_stderr(stderr):
                    result = HANDOFF.main([
                        "--source-sha", "a" * 40, "--output", str(output),
                        "--failure-output", str(failure), "--github-output", str(github),
                    ])
                self.assertEqual(result, 2)
                network.assert_not_called()
                self.assertFalse(output.exists())
                self.assertFalse(github.exists())
                report = json.loads(failure.read_bytes())
                self.assertEqual(report["error"], "EXECUTION_HANDOFF_UNAVAILABLE")
                self.assertEqual(json.loads(stderr.getvalue()), report)
                self.assertNotIn("private-input-value", failure.read_text())
                self.assertNotIn("UNKNOWN_PROVIDER_CODE", failure.read_text())

    def test_failed_admission_emits_no_outputs_or_provider_exception(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "handoff.json"
            failure = Path(directory) / "handoff-failure.json"
            github = Path(directory) / "outputs.txt"
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, self.env, clear=True), \
                    mock.patch.object(HANDOFF, "admit", side_effect=RuntimeError("private-provider-data")), \
                    redirect_stderr(stderr):
                result = HANDOFF.main([
                    "--source-sha", "a" * 40, "--output", str(output),
                    "--failure-output", str(failure), "--github-output", str(github),
                ])
            self.assertEqual(result, 2)
            self.assertFalse(output.exists())
            self.assertFalse(github.exists())
            self.assertNotIn("private-provider-data", stderr.getvalue())
            self.assertIn("EXECUTION_HANDOFF_UNAVAILABLE", stderr.getvalue())
            report = json.loads(failure.read_bytes())
            self.assertEqual(report["stage"], "RUNTIME_READBACK")
            self.assertEqual(report["error"], "EXECUTION_HANDOFF_UNAVAILABLE")
            self.assertNotIn("private-provider-data", failure.read_text())

            summary = Path(directory) / "summary.md"
            with mock.patch.dict(os.environ, {
                "HANDOFF_OWNER_BEFORE_OUTCOME": "success",
                "HANDOFF_CONTEXT_OUTCOME": "failure",
                "HANDOFF_OWNER_AFTER_OUTCOME": "skipped",
            }, clear=True), redirect_stdout(io.StringIO()):
                result = HANDOFF.main([
                    "--record-workflow-failure", "--source-sha", "a" * 40,
                    "--failure-output", str(failure), "--summary-output", str(summary),
                ])
            self.assertEqual(result, 0)
            self.assertIn("RUNTIME_READBACK", summary.read_text())
            self.assertIn("EXECUTION_HANDOFF_UNAVAILABLE", summary.read_text())

    def test_successful_cli_emits_only_validated_frozen_public_context(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "handoff.json"
            failure = Path(directory) / "handoff-failure.json"
            github = Path(directory) / "outputs.txt"
            with mock.patch.dict(os.environ, self.env, clear=True), \
                    mock.patch.object(HANDOFF, "admit", return_value={"execution_authorized": False}) as read, \
                    redirect_stdout(io.StringIO()):
                result = HANDOFF.main([
                    "--source-sha", "a" * 40, "--output", str(output),
                    "--failure-output", str(failure), "--github-output", str(github),
                ])
            self.assertEqual(result, 0)
            self.assertEqual(read.call_count, 1)
            self.assertFalse(failure.exists())
            self.assertEqual(json.loads(output.read_bytes()), {"execution_authorized": False})
            values = dict(line.split("=", 1) for line in github.read_text().splitlines())
            self.assertEqual(values["hf_revision"], self.env["A11OY_EXECUTION_HF_REVISION"])
            self.assertEqual(values["run_nonce"], self.env["A11OY_EXECUTION_RUN_NONCE"])
            self.assertEqual(json.loads(values["authority_pins"]), self.pins)

    def test_existing_report_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "handoff.json"
            output.write_bytes(b"preserve")
            failure = Path(directory) / "handoff-failure.json"
            github = Path(directory) / "outputs.txt"
            with mock.patch.dict(os.environ, self.env, clear=True), \
                    mock.patch.object(HANDOFF, "admit", return_value={"fixture": True}), \
                    redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                result = HANDOFF.main([
                    "--source-sha", "a" * 40, "--output", str(output),
                    "--failure-output", str(failure), "--github-output", str(github),
                ])
            self.assertEqual(result, 2)
            self.assertEqual(output.read_bytes(), b"preserve")
            self.assertFalse(github.exists())
            self.assertEqual(json.loads(failure.read_bytes())["stage"], "OUTPUT_PUBLICATION")

    def test_existing_failure_report_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, failure, github = (root / name for name in
                                       ("handoff.json", "handoff-failure.json", "outputs.txt"))
            failure.write_bytes(b"preserve-failure")
            with mock.patch.dict(os.environ, {**self.env, "A11OY_EXECUTION_BOOT_ID": ""}, clear=True), \
                    mock.patch.object(HANDOFF, "collector") as collector, \
                    redirect_stderr(io.StringIO()):
                result = HANDOFF.main([
                    "--source-sha", "a" * 40, "--output", str(output),
                    "--failure-output", str(failure), "--github-output", str(github),
                ])
            self.assertEqual(result, 2)
            self.assertEqual(failure.read_bytes(), b"preserve-failure")
            self.assertFalse(output.exists())
            self.assertFalse(github.exists())
            collector.assert_not_called()


    def _run_runtime_failure(self, raise_error):
        read = HANDOFF.collector()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, failure, github = (root / name for name in
                                       ("handoff.json", "failure.json", "outputs.txt"))
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, self.env, clear=True),
                mock.patch("httpx.Client"),
                mock.patch.object(HANDOFF.time, "sleep") as sleeper,
                mock.patch.object(read, "bracket", side_effect=raise_error) as bracket,
                redirect_stderr(stderr),
            ):
                result = HANDOFF.main([
                    "--source-sha", "a" * 40, "--output", str(output),
                    "--failure-output", str(failure), "--github-output", str(github),
                ])
            self.assertEqual(result, 2)
            self.assertFalse(output.exists())
            self.assertFalse(github.exists())
            report = json.loads(failure.read_bytes())
            self.assertEqual(json.loads(stderr.getvalue()), report)
            self.assertEqual(report["stage"], "RUNTIME_READBACK")
            self.assertFalse(report["context_frozen"])
            self.assertFalse(report["execution_authorized"])
            self.assertFalse(report["export_collected"])
            self.assertFalse(report["provider_state_changed"])
            return report, bracket, sleeper

    def test_typed_runtime_failures_retry_then_fail_closed_with_fixed_codes(self):
        read = HANDOFF.collector()
        codes = (
            "HF_IDENTITY_MISMATCH", "RUNTIME_REVISION_MISMATCH",
            "RUNTIME_INTERNAL_REVISION_MISMATCH", "RUNTIME_STAGE_NOT_RUNNING",
            "SOURCE_IDENTITY_MISMATCH", "PROCESS_IDENTITY_MISMATCH",
            "FENCED_STORAGE_UNAVAILABLE", "SERIES_A_PERSISTENCE_UNAVAILABLE",
            "SERIES_A_GITHUB_INVENTORY_UNAVAILABLE", "SERIES_A_HF_INVENTORY_UNAVAILABLE",
            "SERIES_A_SINGLETON_FAILED", "SERIES_A_ESTATE_UNAVAILABLE",
            "SERIES_A_IDENTITY_UNAVAILABLE", "SERIES_A_CHAIN_HEAD_INVALID",
            "SERIES_A_VALIDATION_UNAVAILABLE",
            "SERIES_A_STORE_IDENTITY_REQUIRED", "READ_RESPONSE_UNAVAILABLE",
            "READ_JSON_REQUIRED", "READ_ENCODING_INVALID", "READ_SIZE_INVALID",
            "READ_DEADLINE_EXCEEDED", "READ_SIZE_MISMATCH", "READ_BODY_REQUIRED",
            "READ_OBJECT_REQUIRED", "READ_TRANSPORT_OR_BODY_UNAVAILABLE",
        )
        for code in codes:
            with self.subTest(code=code):
                def raise_code(*args, **kwargs):
                    raise read.CollectionBlocked(code)
                report, bracket, sleeper = self._run_runtime_failure(raise_code)
                self.assertEqual(report["error"], code)
                self.assertEqual(bracket.call_count, HANDOFF.TRANSIENT_RETRY_MAX)
                self.assertLessEqual(sum(call.args[0] for call in sleeper.call_args_list),
                                     HANDOFF.READBACK_RETRY_BUDGET_S)
                for call in sleeper.call_args_list:
                    self.assertLessEqual(call.args[0], HANDOFF.TRANSIENT_RETRY_DELAY_MAX_S)

    def test_transient_identity_mismatch_retries_until_readback_stabilises(self):
        context, pins = self.context()
        stable = {"storage_epoch": 1, "store_ids": ["fixture"]}
        read = HANDOFF.collector()
        with (
            mock.patch.object(HANDOFF.time, "sleep") as sleeper,
            mock.patch.object(HANDOFF.collector(), "bracket",
                              side_effect=[read.CollectionBlocked("HF_IDENTITY_MISMATCH")] * 3
                                          + [stable, stable]) as bracket,
        ):
            report = HANDOFF.admit(object(), context, pins)
        self.assertEqual(bracket.call_count, 5)
        self.assertEqual(report["bracket"], stable)
        self.assertFalse(report["execution_authorized"])
        self.assertFalse(report["export_collected"])
        self.assertFalse(report["provider_state_changed"])
        sleeper.assert_called()

    def test_revision_flip_stabilizes_after_105_seconds_without_faking_readiness(self):
        # Offline clock: old five-transient bound would reject this sixth retry.
        context, pins = self.context()
        read = HANDOFF.collector()
        stable = {"storage_epoch": 9, "store_ids": ["fixture"]}
        clock = [0.0]

        def advance(seconds):
            self.assertGreaterEqual(seconds, 0)
            clock[0] += seconds

        with (
            mock.patch.object(HANDOFF.time, "monotonic", side_effect=lambda: clock[0]),
            mock.patch.object(HANDOFF.time, "sleep", side_effect=advance),
            mock.patch.object(read, "bracket", side_effect=[
                read.CollectionBlocked("RUNTIME_REVISION_MISMATCH") for _ in range(6)
            ] + [stable, stable]) as bracket,
        ):
            report = HANDOFF.admit(object(), context, pins)
        self.assertEqual(clock[0], 105.0)
        self.assertEqual(bracket.call_count, 8)
        self.assertEqual(report["bracket"], stable)
        self.assertFalse(report["execution_authorized"])
        self.assertFalse(report["provider_state_changed"])
        self.assertFalse(report["export_collected"])

    def test_runtime_readback_deadline_always_fails_closed(self):
        context, pins = self.context()
        read = HANDOFF.collector()
        clock = [0.0]

        def advance(seconds):
            self.assertGreaterEqual(seconds, 0)
            clock[0] += seconds

        with (
            mock.patch.object(HANDOFF.time, "monotonic", side_effect=lambda: clock[0]),
            mock.patch.object(HANDOFF.time, "sleep", side_effect=advance),
            mock.patch.object(read, "bracket", side_effect=
                read.CollectionBlocked("RUNTIME_REVISION_MISMATCH")) as bracket,
        ):
            with self.assertRaisesRegex(HANDOFF.HandoffBlocked, "RUNTIME_REVISION_MISMATCH"):
                HANDOFF.admit(object(), context, pins)
        self.assertEqual(clock[0], HANDOFF.READBACK_RETRY_BUDGET_S)
        self.assertLessEqual(bracket.call_count, HANDOFF.TRANSIENT_RETRY_MAX)

    def test_persistent_identity_mismatch_fails_closed_after_bounded_backoff(self):
        context, pins = self.context()
        read = HANDOFF.collector()

        def raise_code(*args, **kwargs):
            raise read.CollectionBlocked("HF_IDENTITY_MISMATCH")
        with (
            mock.patch.object(HANDOFF.time, "sleep") as sleeper,
            mock.patch.object(HANDOFF.collector(), "bracket", side_effect=raise_code) as bracket,
        ):
            with self.assertRaisesRegex(HANDOFF.HandoffBlocked, "HF_IDENTITY_MISMATCH"):
                HANDOFF.admit(object(), context, pins)
        self.assertEqual(bracket.call_count, HANDOFF.TRANSIENT_RETRY_MAX)
        self.assertLessEqual(sum(call.args[0] for call in sleeper.call_args_list),
                             HANDOFF.READBACK_RETRY_BUDGET_S)

    def test_unknown_or_untyped_runtime_errors_fail_immediately_without_diagnostics(self):
        read = HANDOFF.collector()
        errors = (
            read.CollectionBlocked("UNKNOWN_PROVIDER_CODE"),
            read.CollectionBlocked("HF_IDENTITY_MISMATCH private-input-value"),
            read.CollectionBlocked("HF_IDENTITY_MISMATCH\nprivate-input-value"),
            read.CollectionBlocked("private-input-value"),
            ValueError("HF_IDENTITY_MISMATCH"),
            RuntimeError("READ_RESPONSE_UNAVAILABLE"),
        )
        for error in errors:
            with self.subTest(kind=type(error).__name__):
                def raise_error(*args, **kwargs):
                    raise error
                report, bracket, sleeper = self._run_runtime_failure(raise_error)
                self.assertEqual(report["error"], "EXECUTION_HANDOFF_UNAVAILABLE")
                self.assertEqual(bracket.call_count, 1)
                sleeper.assert_not_called()
                self.assertNotIn("private-input-value", json.dumps(report))
                self.assertNotIn("UNKNOWN_PROVIDER_CODE", json.dumps(report))

    def test_identity_mismatch_summary_preserves_independent_context_boundary(self):
        report = HANDOFF.failure_report("a" * 40, "HF_IDENTITY_MISMATCH", "RUNTIME_READBACK")
        text = HANDOFF.summary(report)
        self.assertIn("HF_IDENTITY_MISMATCH", text)
        self.assertIn("independently admitted", text)
        self.assertIn("Do not copy", text)
        self.assertIn("no execution authority", text)



if __name__ == "__main__":
    unittest.main()
