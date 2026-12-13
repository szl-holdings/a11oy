from __future__ import annotations

import copy
import hashlib
import json
import os
import unittest
from unittest import mock

from szl_abstention_circuit_breaker import (
    ABSTAIN_THRESHOLD,
    DISABLE_ENV,
    GENESIS_SHA256,
    LOG_CHAIN_MISMATCH,
    LOG_DIGEST_MISMATCH,
    LOG_ENTRY_INVALID,
    LOG_FAILURE_REASON_CODES,
    LOG_HASH_MISMATCH,
    LOG_SCHEMA_INVALID,
    LOG_SEMANTICS_INVALID,
    OUTCOME_LABELS,
    REASON_DISABLED,
    REASON_HOLD,
    REASON_OUTCOME_INVALID,
    REASON_PASS,
    REASON_RESET,
    REASON_THRESHOLD,
    REJECT_REASON_CODES,
    STATE_CLOSED,
    STATE_DISABLED,
    STATE_OPEN,
    AbstentionCircuitBreaker,
)


def digest_without_self(value):
    body = {key: item for key, item in value.items() if key != "sha256"}
    encoded = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def resign_entry(entry):
    entry["sha256"] = digest_without_self(entry)


class AbstentionCircuitBreakerTests(unittest.TestCase):
    def make_breaker(self, disabled_marker=None):
        with mock.patch.dict(os.environ, {}, clear=True):
            if disabled_marker is not None:
                os.environ[DISABLE_ENV] = disabled_marker
            return AbstentionCircuitBreaker()

    def assert_valid_log(self, breaker, final_state=None):
        report = AbstentionCircuitBreaker.verify_log(
            json.loads(breaker.export_log_json())
        )
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["reason_code"], "LOG_VERIFIED")
        if final_state is not None:
            self.assertEqual(report["final_state"], final_state)
        return report

    def test_closed_pass_and_all_known_outcomes(self):
        breaker = self.make_breaker()
        check = breaker.before_step()
        self.assertTrue(check["allow"])
        self.assertFalse(check["halt"])
        self.assertEqual(check["reason_code"], REASON_PASS)
        self.assertEqual(check["state"], STATE_CLOSED)
        self.assertEqual(ABSTAIN_THRESHOLD, 2)
        self.assertEqual(set(OUTCOME_LABELS), {"ABSTAIN", "ANSWER", "ERROR"})

        self.assertEqual(breaker.status()["counters"]["consecutive_abstentions"], 0)

    def test_single_abstain_boundary_and_non_abstain_reset(self):
        for non_abstain in ("ANSWER", "ERROR"):
            with self.subTest(non_abstain=non_abstain):
                breaker = self.make_breaker()
                first = breaker.observe("ABSTAIN")
                self.assertTrue(first["allow"])
                self.assertFalse(first["halt"])
                self.assertEqual(first["state"], STATE_CLOSED)
                self.assertEqual(
                    first["counters"]["consecutive_abstentions"], 1
                )
                reset = breaker.observe(non_abstain)
                self.assertTrue(reset["allow"])
                self.assertEqual(reset["state"], STATE_CLOSED)
                self.assertEqual(
                    reset["counters"]["consecutive_abstentions"], 0
                )
                self.assertEqual(reset["counters"]["observed"], 2)
                self.assertEqual(reset["counters"]["abstentions"], 1)
                self.assertEqual(reset["counters"]["non_abstentions"], 1)
                self.assertEqual(reset["counters"]["trips"], 0)
                self.assert_valid_log(breaker, STATE_CLOSED)

    def test_exact_threshold_opens_and_open_calls_hold(self):
        breaker = self.make_breaker()
        first = breaker.observe("ABSTAIN")
        self.assertEqual(first["decision"], "PASS")
        self.assertEqual(first["counters"]["consecutive_abstentions"], 1)

        second = breaker.observe("ABSTAIN")
        self.assertEqual(second["previous_state"], STATE_CLOSED)
        self.assertEqual(second["state"], STATE_OPEN)
        self.assertEqual(second["decision"], "OPEN")
        self.assertEqual(second["reason_code"], REASON_THRESHOLD)
        self.assertFalse(second["allow"])
        self.assertTrue(second["halt"])
        self.assertEqual(second["counters"]["consecutive_abstentions"], 2)
        self.assertEqual(second["counters"]["trips"], 1)

        holds = [
            breaker.before_step(),
            breaker.observe("ANSWER"),
            breaker.observe("not-a-known-outcome"),
        ]
        for hold in holds:
            self.assertEqual(hold["state"], STATE_OPEN)
            self.assertEqual(hold["previous_state"], STATE_OPEN)
            self.assertEqual(hold["decision"], "HOLD")
            self.assertEqual(hold["reason_code"], REASON_HOLD)
            self.assertFalse(hold["allow"])
            self.assertTrue(hold["halt"])
            self.assertIsNone(hold["outcome"])
            self.assertEqual(hold["counters"]["observed"], 2)
            self.assertEqual(hold["counters"]["abstentions"], 2)
            self.assertEqual(hold["counters"]["non_abstentions"], 0)
            self.assertEqual(hold["counters"]["consecutive_abstentions"], 2)
        self.assertEqual(holds[-1]["counters"]["holds"], 3)
        self.assertEqual(holds[-1]["counters"]["invalid_outcomes"], 0)
        self.assert_valid_log(breaker, STATE_OPEN)

    def test_invalid_outcomes_are_strict_and_rejected(self):
        invalid_values = [
            None,
            "",
            "abstain",
            "Abstain",
            " ABSTAIN",
            "ABSTAIN ",
            "OK",
            "UNKNOWN",
            1,
            True,
            b"ABSTAIN",
            ["ABSTAIN"],
            {"outcome": "ABSTAIN"},
        ]
        breaker = self.make_breaker()
        for index, value in enumerate(invalid_values, start=1):
            with self.subTest(value=repr(value)):
                receipt = breaker.observe(value)
                self.assertEqual(receipt["reason_code"], REASON_OUTCOME_INVALID)
                self.assertEqual(receipt["decision"], "REJECT")
                self.assertEqual(receipt["state"], STATE_CLOSED)
                self.assertFalse(receipt["allow"])
                self.assertFalse(receipt["halt"])
                self.assertIsNone(receipt["outcome"])
                self.assertEqual(receipt["counters"]["invalid_outcomes"], index)
                self.assertEqual(receipt["counters"]["observed"], 0)
                self.assertEqual(
                    receipt["counters"]["consecutive_abstentions"], 0
                )
        self.assert_valid_log(breaker, STATE_CLOSED)

    def test_invalid_observation_does_not_reset_or_advance_streak(self):
        breaker = self.make_breaker()
        breaker.observe("ABSTAIN")
        rejected = breaker.observe("not-known")
        self.assertEqual(rejected["reason_code"], REASON_OUTCOME_INVALID)
        self.assertEqual(rejected["counters"]["consecutive_abstentions"], 1)
        self.assertEqual(rejected["counters"]["observed"], 1)
        opened = breaker.observe("ABSTAIN")
        self.assertEqual(opened["state"], STATE_OPEN)
        self.assertEqual(opened["reason_code"], REASON_THRESHOLD)
        self.assertEqual(opened["counters"]["observed"], 2)
        self.assertEqual(opened["counters"]["invalid_outcomes"], 1)

    def test_order_pass_criterion_is_exact(self):
        breaker = self.make_breaker()
        stream = ["ABSTAIN", "ANSWER"] * 20
        for outcome in stream:
            receipt = breaker.observe(outcome)
            self.assertEqual(receipt["state"], STATE_CLOSED)
            self.assertTrue(receipt["allow"])
            expected = 1 if outcome == "ABSTAIN" else 0
            self.assertEqual(
                receipt["counters"]["consecutive_abstentions"], expected
            )
        self.assertEqual(breaker.status()["counters"]["trips"], 0)

        # Admission checks between observations do not disturb stream order.
        ordered = self.make_breaker()
        ordered.observe("ABSTAIN")
        self.assertTrue(ordered.before_step()["allow"])
        opened = ordered.observe("ABSTAIN")
        self.assertEqual(opened["state"], STATE_OPEN)

        # A non-ABSTAIN outcome at the boundary prevents the trip.
        interrupted = self.make_breaker()
        interrupted.observe("ABSTAIN")
        interrupted.observe("ERROR")
        self.assertEqual(
            interrupted.observe("ABSTAIN")["counters"]["consecutive_abstentions"],
            1,
        )
        self.assertEqual(interrupted.status()["state"], STATE_CLOSED)

    def test_explicit_reset_receipts_and_preserves_lifetime_counters(self):
        breaker = self.make_breaker()
        breaker.observe("ABSTAIN")
        breaker.observe("ABSTAIN")
        breaker.before_step()
        reset = breaker.reset()
        self.assertEqual(reset["operation"], "RESET")
        self.assertEqual(reset["previous_state"], STATE_OPEN)
        self.assertEqual(reset["state"], STATE_CLOSED)
        self.assertEqual(reset["reason_code"], REASON_RESET)
        self.assertTrue(reset["allow"])
        self.assertFalse(reset["halt"])
        self.assertEqual(reset["counters"]["consecutive_abstentions"], 0)
        self.assertEqual(reset["counters"]["resets"], 1)
        self.assertEqual(reset["counters"]["observed"], 2)
        self.assertEqual(reset["counters"]["abstentions"], 2)
        self.assertEqual(reset["counters"]["trips"], 1)
        self.assertEqual(reset["counters"]["holds"], 1)
        self.assertEqual(breaker.status()["log_length"], 4)

        after = breaker.observe("ABSTAIN")
        self.assertEqual(after["state"], STATE_CLOSED)
        self.assertEqual(after["counters"]["consecutive_abstentions"], 1)
        self.assertEqual(after["counters"]["trips"], 1)
        self.assert_valid_log(breaker, STATE_CLOSED)

    def test_disable_flag_is_explicit_and_every_operation_is_inert(self):
        # Presence, including an empty value, is the documented disable signal.
        breaker = self.make_breaker(disabled_marker="")
        receipts = [
            breaker.before_step(),
            breaker.observe("ABSTAIN"),
            breaker.observe("not-validated-while-disabled"),
            breaker.reset(),
        ]
        for receipt in receipts:
            self.assertEqual(receipt["state"], STATE_DISABLED)
            self.assertEqual(receipt["decision"], "DISABLED")
            self.assertEqual(receipt["reason_code"], REASON_DISABLED)
            self.assertTrue(receipt["allow"])
            self.assertFalse(receipt["halt"])
            self.assertIsNone(receipt["outcome"])
            self.assertTrue(all(value == 0 for value in receipt["counters"].values()))
        status = breaker.status()
        self.assertEqual(status["state"], STATE_DISABLED)
        self.assertEqual(status["reason_code"], REASON_DISABLED)
        self.assertTrue(status["disabled"])
        self.assertEqual(status["log_length"], 4)
        self.assertEqual(breaker.counters(), status)
        exported = breaker.export_log()
        self.assertEqual(exported["initial_state"], STATE_DISABLED)
        report = self.assert_valid_log(breaker, STATE_DISABLED)
        self.assertTrue(all(value == 0 for value in report["counters"].values()))

    def test_environment_is_checked_once_at_construction(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            enabled = AbstentionCircuitBreaker()
            os.environ[DISABLE_ENV] = "1"
            self.assertEqual(enabled.status()["state"], STATE_CLOSED)

            disabled = AbstentionCircuitBreaker()
            self.assertEqual(disabled.status()["state"], STATE_DISABLED)
            del os.environ[DISABLE_ENV]
            self.assertEqual(disabled.status()["state"], STATE_DISABLED)
            self.assertEqual(
                disabled.observe("ABSTAIN")["reason_code"], REASON_DISABLED
            )
            self.assertEqual(enabled.observe("ABSTAIN")["state"], STATE_CLOSED)

            new_enabled = AbstentionCircuitBreaker()
            self.assertEqual(new_enabled.status()["state"], STATE_CLOSED)

    def test_canonical_log_genesis_digests_and_determinism(self):
        first = self.make_breaker()
        second = self.make_breaker()
        for breaker in (first, second):
            breaker.before_step()
            breaker.observe("ABSTAIN")
            breaker.observe("ERROR")
            breaker.observe("ABSTAIN")
            breaker.observe("ABSTAIN")
            breaker.before_step()
            breaker.reset()

        encoded = first.export_log_json()
        self.assertEqual(encoded, second.export_log_json())
        encoded.encode("ascii")
        decoded = json.loads(encoded)
        self.assertEqual(
            encoded,
            json.dumps(
                decoded,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
                ensure_ascii=True,
            ),
        )
        self.assertEqual(decoded["genesis_sha256"], GENESIS_SHA256)
        self.assertEqual(decoded["sha256"], digest_without_self(decoded))
        previous = GENESIS_SHA256
        for index, entry in enumerate(decoded["entries"]):
            self.assertEqual(entry["sequence"], index)
            self.assertEqual(entry["previous_sha256"], previous)
            self.assertEqual(entry["sha256"], digest_without_self(entry))
            previous = entry["sha256"]
        self.assertEqual(first.status()["head_sha256"], previous)
        self.assert_valid_log(first, STATE_CLOSED)

    def test_exported_and_returned_objects_cannot_mutate_internal_log(self):
        breaker = self.make_breaker()
        receipt = breaker.observe("ABSTAIN")
        receipt["state"] = STATE_OPEN
        receipt["counters"]["observed"] = 999
        self.assertEqual(breaker.status()["state"], STATE_CLOSED)
        self.assertEqual(breaker.status()["counters"]["observed"], 1)

        counters = breaker.counters()
        counters["counters"]["observed"] = 888
        self.assertEqual(breaker.status()["counters"]["observed"], 1)

        exported = breaker.export_log()
        exported["entries"][0]["state"] = STATE_OPEN
        self.assert_valid_log(breaker, STATE_CLOSED)

    def test_offline_verify_empty_log(self):
        breaker = self.make_breaker()
        log = copy.deepcopy(breaker.export_log())
        report = AbstentionCircuitBreaker.verify_log(log)
        self.assertTrue(report["ok"])
        self.assertEqual(report["entry_count"], 0)
        self.assertEqual(report["final_state"], STATE_CLOSED)
        self.assertEqual(report["head_sha256"], GENESIS_SHA256)

    def test_verify_rejects_schema_and_entry_shape(self):
        for bad_log in (None, [], {}, {"schema": "wrong"}):
            with self.subTest(bad_log=bad_log):
                report = AbstentionCircuitBreaker.verify_log(bad_log)
                self.assertFalse(report["ok"])
                self.assertEqual(report["reason_code"], LOG_SCHEMA_INVALID)
                self.assertEqual(report["final_state"], "UNAVAILABLE")

        breaker = self.make_breaker()
        breaker.observe("ANSWER")
        bad_sequence = breaker.export_log()
        bad_sequence["entries"][0]["sequence"] = True
        report = AbstentionCircuitBreaker.verify_log(bad_sequence)
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason_code"], LOG_ENTRY_INVALID)
        self.assertEqual(report["entry_index"], 0)

        missing_field = breaker.export_log()
        del missing_field["entries"][0]["allow"]
        report = AbstentionCircuitBreaker.verify_log(missing_field)
        self.assertEqual(report["reason_code"], LOG_ENTRY_INVALID)

    def test_verify_rejects_entry_hash_tamper(self):
        breaker = self.make_breaker()
        breaker.observe("ABSTAIN")
        log = breaker.export_log()
        log["entries"][0]["reason_code"] = REASON_HOLD
        report = AbstentionCircuitBreaker.verify_log(log)
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason_code"], LOG_HASH_MISMATCH)
        self.assertEqual(report["entry_index"], 0)
        self.assertEqual(report["verified_entries"], 0)

    def test_verify_rejects_self_consistent_chain_tamper(self):
        breaker = self.make_breaker()
        breaker.before_step()
        breaker.before_step()
        log = breaker.export_log()
        log["entries"][1]["previous_sha256"] = "f" * 64
        resign_entry(log["entries"][1])
        report = AbstentionCircuitBreaker.verify_log(log)
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason_code"], LOG_CHAIN_MISMATCH)
        self.assertEqual(report["entry_index"], 1)
        self.assertEqual(report["verified_entries"], 1)

    def test_verify_rejects_resigned_semantic_tamper(self):
        breaker = self.make_breaker()
        breaker.observe("ABSTAIN")
        log = breaker.export_log()
        log["entries"][0]["decision"] = "HOLD"
        resign_entry(log["entries"][0])
        report = AbstentionCircuitBreaker.verify_log(log)
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason_code"], LOG_SEMANTICS_INVALID)
        self.assertEqual(report["entry_index"], 0)

    def test_verify_rejects_envelope_digest_tamper(self):
        breaker = self.make_breaker()
        breaker.observe("ANSWER")
        log = breaker.export_log()
        log["sha256"] = "0" * 64
        report = AbstentionCircuitBreaker.verify_log(log)
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason_code"], LOG_DIGEST_MISMATCH)
        self.assertEqual(report["verified_entries"], 1)
        self.assertEqual(report["final_state"], "UNAVAILABLE")

    def test_all_reject_and_log_failure_reason_codes_are_exercised(self):
        # This guard keeps the test suite aligned with the public reason-code
        # sets if a future additive change introduces another failure mode.
        self.assertEqual(
            REJECT_REASON_CODES,
            {REASON_OUTCOME_INVALID, REASON_THRESHOLD, REASON_HOLD},
        )
        self.assertEqual(
            LOG_FAILURE_REASON_CODES,
            {
                LOG_SCHEMA_INVALID,
                LOG_ENTRY_INVALID,
                LOG_HASH_MISMATCH,
                LOG_CHAIN_MISMATCH,
                LOG_SEMANTICS_INVALID,
                LOG_DIGEST_MISMATCH,
            },
        )


if __name__ == "__main__":
    unittest.main()
