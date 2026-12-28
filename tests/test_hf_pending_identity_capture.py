# SPDX-License-Identifier: Apache-2.0
"""Synthetic CLI checks for a single bounded retry of pending source identity."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_hf_configuration_handover import Clock, HF, M, SOURCE, WALL, sample


class BaselineCaptureTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def reported(self, **kwargs):
        value = sample(self.clock, **kwargs)
        value["series"]["runtime_source_identity"].update(
            marker_sha256="1" * 64, binding_sha256="2" * 64, scope="FINAL_APP_SOURCE_COPY_FILES",
            hardware_attestation=False, image_attestation=False, execution_authority=False)
        return value

    def pending(self, **kwargs):
        value = self.reported(**kwargs)
        value["series"]["runtime_source_identity"].update(
            status="BLOCKED", error="RUNTIME_IDENTITY_NOT_VERIFIED",
            source_revision=None, hf_revision=None, local_bytes_evidence="UNAVAILABLE",
            marker_sha256=None, binding_sha256=None)
        return value

    def capture(self, *steps):
        self.clock.elapsed = 0.0
        self.budgets = []
        queue = iter(steps)

        def read(budget):
            self.budgets.append(budget)
            return next(queue)()

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            with (patch.object(M, "read_sample", side_effect=read),
                  patch.object(M.time, "time", self.clock.wall),
                  patch.object(M.time, "monotonic", self.clock.now),
                  patch.object(M.time, "sleep", self.clock.sleep),
                  redirect_stdout(io.StringIO()) as output_stream):
                self.assertEqual(M.main(["capture", "--origin", M.ORIGIN, "--output", str(output)]), 0)
            self.summary = json.loads(output_stream.getvalue())
            result = json.loads(output.read_text())
        self.assertEqual(result["provider_writes"], 0)
        self.assertIs(result["execution_authority"], False)
        self.assertEqual(result["signature"], "UNSIGNED")
        return result

    def unavailable(self, reason, *steps):
        result = self.capture(*steps)
        self.assertEqual(result["status"], "BASELINE_UNAVAILABLE")
        self.assertEqual(result["reason"], reason)
        self.assertNotIn("observation", result)
        self.assertEqual(len(self.budgets), len(steps))

    def test_rejected_identity_diagnostics_are_finite_and_do_not_trigger_reads(self):
        for error, expected in (
            ("GITHUB_READ_RATE_LIMITED", "RATE_LIMITED"),
            ("ARTIFACT_DOWNLOAD_RATE_LIMITED", "RATE_LIMITED"),
            ("RUNTIME_ATTESTATION_REJECTED", "ATTESTATION_UNVERIFIED"),
            ("RUNTIME_BINDING_ARTIFACT_UNAVAILABLE", "SOURCE_UNAVAILABLE"),
            ("untrusted-detail", "BLOCKED_OTHER"),
            ({"text": "untrusted-detail"}, "INVALID_REPORT"),
        ):
            with self.subTest(expected=expected):
                value = self.pending()
                value["series"]["runtime_source_identity"]["error"] = error
                result = self.capture(lambda: value)
                self.assertEqual(self.budgets, [M.SAMPLE_SECONDS])
                self.assertEqual(result["status"], "BASELINE_UNAVAILABLE")
                self.assertEqual(result["reason"], "RUNTIME_IDENTITY_UNAVAILABLE")
                self.assertNotIn("observation", result)
                for output in (result, self.summary):
                    self.assertEqual(output["identity_diagnostic"], expected)
                    self.assertNotIn("untrusted-detail", json.dumps(output))
                    self.assertNotIn(value["series"]["runtime_boot_id"], json.dumps(output))
                    if isinstance(error, str):
                        self.assertNotIn(error, json.dumps(output))

    def test_only_final_identity_failure_is_classified(self):
        for error, expected in (
            ("GITHUB_READ_RATE_LIMITED", "RATE_LIMITED"),
            ("ARTIFACT_DOWNLOAD_TIMEOUT", "SOURCE_UNAVAILABLE"),
            ("RUNTIME_IDENTITY_NOT_VERIFIED", "PENDING"),
        ):
            with self.subTest(error=error):
                def second():
                    value = self.pending()
                    value["series"]["runtime_source_identity"]["error"] = error
                    return value

                result = self.capture(self.pending, second)
                self.assertEqual(self.budgets, [30, 20])
                self.assertEqual(result["identity_diagnostic"], expected)
                self.assertEqual(self.summary["identity_diagnostic"], expected)
                self.assertEqual(result["reason"], "RUNTIME_IDENTITY_UNAVAILABLE")
                self.assertNotIn("observation", result)

    def test_inconsistent_identity_cannot_report_a_provider_failure(self):
        for update, expected in (
            ({"status": "REPORTED"}, "REPORTED_INCONSISTENT"),
            ({"runtime_boot_id": "boot_" + "e" * 32}, "INVALID_REPORT"),
            ({"execution_authority": True}, "INVALID_REPORT"),
            ({"marker_sha256": "e" * 64}, "INVALID_REPORT"),
        ):
            with self.subTest(update=update):
                value = self.pending()
                value["series"]["runtime_source_identity"].update(
                    error="GITHUB_READ_RATE_LIMITED", **update)
                result = self.capture(lambda: value)
                self.assertEqual(result["identity_diagnostic"], expected)
                self.assertEqual(result["reason"], "RUNTIME_IDENTITY_UNAVAILABLE")
                self.assertEqual(len(self.budgets), 1)

    def test_success_and_storage_holds_keep_their_original_fields(self):
        for steps in ((self.reported,), (self.pending, self.reported)):
            result = self.capture(*steps)
            self.assertEqual(set(result), M.BASELINE_FIELDS)
            self.assertNotIn("identity_diagnostic", self.summary)

        def storage_alert():
            value = self.pending()
            value["storage"]["alert"] = True
            return value

        result = self.capture(storage_alert)
        self.assertEqual(result["reason"], "STORAGE_NOT_HEALTHY")
        self.assertNotIn("identity_diagnostic", result)
        self.assertNotIn("identity_diagnostic", self.summary)

    def test_reported_identity_reads_once(self):
        result = self.capture(self.reported)
        self.assertEqual(result["status"], "BASELINE_OBSERVED")
        self.assertEqual(self.budgets, [M.SAMPLE_SECONDS])

    def test_only_the_confirmed_sample_is_retained_within_the_original_budget(self):
        def first():
            self.clock.sleep(3)
            return self.pending()

        result = self.capture(first, self.reported)
        self.assertEqual(result["status"], "BASELINE_OBSERVED")
        self.assertEqual(self.budgets, [30, 17])
        self.assertEqual(result["observation"]["observed_at"], WALL + 13)
        M.canonical_baseline(result, now=self.clock.wall())

    def test_transport_recovery_is_bounded_to_one_new_sample(self):
        first = self.pending()
        first["series"]["runtime_source_identity"]["error"] = "GITHUB_READ_TIMEOUT"
        self.unavailable("RUNTIME_IDENTITY_UNAVAILABLE", lambda: first, self.pending)
        self.assertEqual(self.budgets, [30, 20])

    def test_never_resample_malformed_rejected_or_contradictory_identity(self):
        for change in ({"status": "REPORTED"}, {"error": "RUNTIME_ATTESTATION_REJECTED"},
                       {"error": "RUNTIME_GITHUB_READ_CREDENTIAL_REQUIRED"},
                       {"error": "GITHUB_READ_RATE_LIMITED"}, {"error": []},
                       {"source_revision": SOURCE}, {"hf_revision": HF},
                       {"method": None}, {"runtime_boot_id": "boot_" + "f" * 32},
                       {"marker_sha256": "e" * 64}, {"execution_authority": 0},
                       {"local_bytes_evidence": "MEASURED"}):
            with self.subTest(change=change):
                first = self.pending()
                first["series"]["runtime_source_identity"].update(change)
                self.unavailable("RUNTIME_IDENTITY_UNAVAILABLE", lambda: first)
        missing, mismatch = self.pending(), self.pending()
        missing["series"]["runtime_source_identity"].pop("binding_sha256")
        mismatch["head"]["source_revision"] = "e" * 40
        for first in (self.pending(state="RELEASED"), self.pending(claim="UNCLEAN_HANDOVER"), missing, mismatch):
            self.unavailable("RUNTIME_IDENTITY_UNAVAILABLE", lambda: first)

    def test_storage_and_provider_must_pass_on_both_reads(self):
        first = self.pending()
        first["storage"]["alert"] = True
        self.unavailable("STORAGE_NOT_HEALTHY", lambda: first)
        self.unavailable("HEARTBEAT_NOT_FRESH", self.pending,
                         lambda: self.reported(beat=self.clock.wall() - 60))

        def unsettled():
            value = self.reported()
            value["provider_after"]["runtime_sha"] = "e" * 40
            return value

        self.unavailable("PROVIDER_NOT_SETTLED", self.pending, unsettled)

    def test_never_join_different_owners_releases_or_observation_windows(self):
        def changed(field):
            value = self.reported()
            if field == "hf":
                value["provider"]["repository_sha"] = value["provider"]["runtime_sha"] = "e" * 40
                value["provider_after"] = dict(value["provider"])
                value["series"]["runtime_source_identity"]["hf_revision"] = "e" * 40
            elif field == "head_revision":
                value["head_revision"] = value["head_revision_after"] = "e" * 40
            elif field == "head_sha256":
                value["head_sha256"] = "e" * 64
            elif field == "started_at":
                value["started_at"] -= M.POLL_SECONDS + 1
            else:
                value["series"][field] = "e" * 40 if field == "source_revision" else "boot_" + "e" * 32
                value["series"]["runtime_source_identity"][field] = value["series"][field]
            return value

        for field in ("hf", "head_revision", "head_sha256", "started_at", "source_revision", "runtime_boot_id"):
            with self.subTest(field=field):
                self.unavailable("BASELINE_CHANGED_DURING_CAPTURE", self.pending, lambda: changed(field))
        for kwargs in ({"boot": 3}, {"epoch": 12}, {"claim": "FIRST_BOOT"}, {"state": "RELEASED"},
                       {"beat": WALL - 1}):
            with self.subTest(kwargs=kwargs):
                self.unavailable("BASELINE_CHANGED_DURING_CAPTURE", self.pending,
                                 lambda: self.reported(**kwargs))

    def test_confirmation_needs_complete_source_evidence_and_no_authority(self):
        def incomplete():
            value = self.reported()
            value["series"]["runtime_source_identity"].update(change)
            return value

        for change in ({"marker_sha256": None}, {"binding_sha256": "bad"},
                       {"error": "RUNTIME_ATTESTATION_REJECTED"}, {"execution_authority": True},
                       {"scope": "OTHER"}, {"local_bytes_evidence": "UNAVAILABLE"}):
            with self.subTest(change=change):
                self.unavailable("RUNTIME_IDENTITY_UNAVAILABLE", self.pending, incomplete)

    def test_no_late_result_no_extra_budget(self):
        def slow():
            self.clock.sleep(20)
            return self.pending()

        def late():
            self.clock.sleep(20)
            return self.reported()

        self.unavailable("READ_DEADLINE_EXHAUSTED", slow)
        self.unavailable("READ_DEADLINE_EXHAUSTED", self.pending, late)
        self.assertEqual(self.budgets, [30, 20])
