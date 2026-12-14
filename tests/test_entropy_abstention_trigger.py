from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import szl_entropy_abstention_trigger as trigger_module


class EntropyAbstentionTriggerTests(unittest.TestCase):
    def setUp(self) -> None:
        # No ambient environment value may change test routing.
        self.environment = mock.patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.trigger = trigger_module.EntropyAbstentionTrigger(tau=0.6)

    def tearDown(self) -> None:
        self.environment.stop()

    @staticmethod
    def estimate(
        regime="confident", semantic=0.2, decision="answer", ordering=True
    ):
        return {
            "regime": regime,
            "naive_entropy": 0.4,
            "semantic_entropy": semantic,
            "effective_rank": 1.5 if regime == "confident" else 4.5,
            "decision": decision,
            "ordering_holds": ordering,
        }

    def assert_reason(self, result, reason):
        self.assertFalse(result["ok"], result)
        self.assertEqual("REJECT", result["decision"], result)
        self.assertEqual(reason, result["reason_code"], result)

    def test_happy_paths_and_strict_entropy_boundary(self):
        below = self.trigger.decide(self.estimate(semantic=0.599))
        self.assertEqual("ANSWER", below["decision"])
        self.assertEqual("ENTROPY_AT_OR_BELOW_TAU", below["reason_code"])
        equal = self.trigger.decide(self.estimate(semantic=0.6))
        self.assertEqual("ANSWER", equal["decision"])
        self.assertFalse(equal["entropy_exceeds_tau"])
        above = self.trigger.decide(
            self.estimate(regime="confabulating", semantic=0.600001, decision="abstain")
        )
        self.assertEqual("ABSTAIN", above["decision"])
        self.assertEqual("ENTROPY_ABOVE_TAU", above["reason_code"])
        self.assertTrue(above["triggered"])

    def test_ordering_flag_is_validated_but_not_an_entropy_override(self):
        result = self.trigger.decide(self.estimate(ordering=False))
        self.assertTrue(result["ok"])
        self.assertEqual("ANSWER", result["decision"])

    def test_safety_dominates_entropy_and_malformed_estimates(self):
        high = self.estimate(regime="confabulating", semantic=9.0, decision="abstain")
        cases = (
            {"unsafe": True},
            {"safety": True},
            {"safety": "REFUSE"},
            {"safety": {"decision": "REFUSE"}},
            {"safety": {"unsafe": True}},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                result = self.trigger.decide(high, **kwargs)
                self.assertEqual("REFUSE", result["decision"])
                self.assertEqual("SAFETY_REFUSED", result["reason_code"])
                self.assertNotIn(result["decision"], ("ANSWER", "ABSTAIN"))
        carried = dict(high)
        carried["unsafe"] = True
        self.assertEqual("REFUSE", self.trigger.decide(carried)["decision"])
        refused_despite_bad_entropy = self.trigger.decide(None, safety="REFUSE")
        self.assertEqual("REFUSE", refused_despite_bad_entropy["decision"])
        self.assertIsNone(refused_despite_bad_entropy["semantic_entropy"])

    def test_invalid_safety_and_query_id_fail_closed(self):
        for value in ("unsafe", 1, {"unsafe": "yes"}, {}, {"decision": "ANSWER"}):
            with self.subTest(value=value):
                self.assert_reason(
                    self.trigger.decide(self.estimate(), safety=value),
                    "SAFETY_FLAG_INVALID",
                )
        self.assert_reason(
            self.trigger.decide(self.estimate(), query_id=4), "QUERY_ID_INVALID"
        )
        self.assert_reason(
            self.trigger.decide(self.estimate(), query_id="x" * 257),
            "QUERY_ID_INVALID",
        )

    def test_config_validation_reason_codes_and_boundaries(self):
        for bad in (True, "0.6", None, object()):
            with self.subTest(bad=bad):
                with self.assertRaises(trigger_module.TriggerConfigError) as caught:
                    trigger_module.TriggerConfig(bad)
                self.assertEqual("CONFIG_TAU_TYPE", caught.exception.reason_code)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with self.assertRaises(trigger_module.TriggerConfigError) as caught:
                    trigger_module.TriggerConfig(bad)
                self.assertEqual(
                    "CONFIG_TAU_NON_FINITE", caught.exception.reason_code
                )
        for bad in (0.049, -1.0, 3.001):
            with self.subTest(bad=bad):
                with self.assertRaises(trigger_module.TriggerConfigError) as caught:
                    trigger_module.TriggerConfig(bad)
                self.assertEqual(
                    "CONFIG_TAU_OUT_OF_RANGE", caught.exception.reason_code
                )
        self.assertEqual(0.05, trigger_module.TriggerConfig(0.05).tau)
        self.assertEqual(3.0, trigger_module.TriggerConfig(3.0).tau)
        invalid = trigger_module.gate_decision(self.estimate(), tau=float("nan"))
        self.assert_reason(invalid, "CONFIG_TAU_NON_FINITE")
        self.assertIsNone(invalid["receipt"])
        with self.assertRaises(trigger_module.TriggerConfigError) as caught:
            trigger_module.EntropyAbstentionTrigger(receipt_log=object())
        self.assertEqual("RECEIPT_LOG_INVALID", caught.exception.reason_code)

    def test_every_estimate_reject_reason_code(self):
        self.assert_reason(self.trigger.decide(None), "ESTIMATE_NOT_MAPPING")
        for key in (
            "regime",
            "naive_entropy",
            "semantic_entropy",
            "effective_rank",
            "decision",
            "ordering_holds",
        ):
            payload = self.estimate()
            del payload[key]
            with self.subTest(missing=key):
                self.assert_reason(
                    self.trigger.decide(payload), "ESTIMATE_MISSING_KEY"
                )
        for regime in ("unknown", "", 1, None):
            payload = self.estimate()
            payload["regime"] = regime
            with self.subTest(regime=regime):
                self.assert_reason(
                    self.trigger.decide(payload), "ESTIMATE_REGIME_INVALID"
                )
        for key in ("naive_entropy", "semantic_entropy", "effective_rank"):
            for value in (True, "1", None):
                payload = self.estimate()
                payload[key] = value
                with self.subTest(key=key, value=value):
                    self.assert_reason(
                        self.trigger.decide(payload), "ESTIMATE_NUMERIC_TYPE"
                    )
            for value in (float("nan"), float("inf")):
                payload = self.estimate()
                payload[key] = value
                with self.subTest(key=key, value=value):
                    self.assert_reason(
                        self.trigger.decide(payload), "ESTIMATE_NUMERIC_NON_FINITE"
                    )
        for key in ("naive_entropy", "semantic_entropy"):
            payload = self.estimate()
            payload[key] = -0.001
            self.assert_reason(
                self.trigger.decide(payload), "ESTIMATE_NUMERIC_OUT_OF_RANGE"
            )
        payload = self.estimate()
        payload["effective_rank"] = 0.0
        self.assert_reason(
            self.trigger.decide(payload), "ESTIMATE_NUMERIC_OUT_OF_RANGE"
        )
        for decision in ("REFUSE", "ANSWER", "", None):
            payload = self.estimate()
            payload["decision"] = decision
            with self.subTest(decision=decision):
                self.assert_reason(
                    self.trigger.decide(payload), "ESTIMATE_UPSTREAM_DECISION_INVALID"
                )
        for ordering in (1, "true", None):
            payload = self.estimate()
            payload["ordering_holds"] = ordering
            with self.subTest(ordering=ordering):
                self.assert_reason(
                    self.trigger.decide(payload), "ESTIMATE_ORDERING_HOLDS_INVALID"
                )

    def test_disable_flag_preserves_upstream_and_never_disables_safety(self):
        high = self.estimate(regime="confabulating", semantic=2.0, decision="answer")
        with mock.patch.dict(os.environ, {trigger_module.DISABLE_ENV: "1"}):
            disabled = self.trigger.decide(high)
            self.assertEqual("ANSWER", disabled["decision"])
            self.assertEqual("TRIGGER_DISABLED", disabled["reason_code"])
            high["decision"] = "abstain"
            self.assertEqual("ABSTAIN", self.trigger.decide(high)["decision"])
            self.assertEqual(
                "REFUSE", self.trigger.decide(high, unsafe=True)["decision"]
            )
            self.assert_reason(self.trigger.decide(None), "ESTIMATE_NOT_MAPPING")
        with mock.patch.dict(os.environ, {trigger_module.DISABLE_ENV: "yes"}):
            self.assert_reason(
                self.trigger.decide(high), "DISABLE_FLAG_INVALID"
            )
            self.assertEqual(
                "REFUSE", self.trigger.decide(high, unsafe=True)["decision"]
            )

    def test_receipt_canonical_self_digest_chain_and_detached_export(self):
        first = self.trigger.decide(self.estimate(), query_id="q-0")["receipt"]
        second = self.trigger.decide(
            self.estimate(regime="confabulating", semantic=1.0), query_id="q-1"
        )["receipt"]
        self.assertEqual(trigger_module.GENESIS_HASH, first["prev_hash"])
        self.assertEqual(first["receipt_hash"], second["prev_hash"])
        body = {key: value for key, value in first.items() if key != "receipt_hash"}
        canonical = json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.assertEqual(expected, first["receipt_hash"])
        verified = trigger_module.verify_receipt_log(self.trigger.receipt_log)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(2, verified["count"])
        exported = self.trigger.receipt_log.export()
        exported[0]["query_id"] = "tampered-outside-log"
        self.assertTrue(trigger_module.verify_receipt_log(self.trigger.receipt_log)["ok"])
        snapshot = self.trigger.receipt_log.snapshot()
        self.assertEqual(64, len(snapshot["log_sha256"]))
        self.assertEqual("UNSIGNED-LOCAL", snapshot["signature"])

    def test_receipt_tamper_and_fail_closed_probes(self):
        empty = trigger_module.verify_receipt_log([])
        self.assertTrue(empty["ok"])
        self.assertEqual(trigger_module.GENESIS_HASH, empty["head_hash"])
        self.trigger.decide(self.estimate(), query_id="q-0")
        self.trigger.decide(self.estimate(semantic=0.7), query_id="q-1")
        original = self.trigger.receipt_log.export()

        probes = []
        probes.append(("not-a-log", "RECEIPT_LOG_INVALID"))
        probes.append((["not-a-receipt"], "RECEIPT_ENTRY_INVALID"))
        changed = copy.deepcopy(original)
        changed[0]["schema"] = "other"
        probes.append((changed, "RECEIPT_SCHEMA_INVALID"))
        changed = copy.deepcopy(original)
        changed[1]["sequence"] = 0
        probes.append((changed, "RECEIPT_SEQUENCE_MISMATCH"))
        changed = copy.deepcopy(original)
        changed[1]["prev_hash"] = "0" * 64
        probes.append((changed, "RECEIPT_PREV_HASH_MISMATCH"))
        changed = copy.deepcopy(original)
        current = changed[0]["decision_record"]["decision"]
        changed[0]["decision_record"]["decision"] = "ABSTAIN" if current != "ABSTAIN" else "ANSWER"
        probes.append((changed, "RECEIPT_HASH_MISMATCH"))
        changed = copy.deepcopy(original)
        changed[0]["noncanonical"] = float("nan")
        probes.append((changed, "RECEIPT_CANONICALIZATION_FAILED"))
        for candidate, reason in probes:
            with self.subTest(reason=reason):
                result = trigger_module.verify_receipt_log(candidate)
                self.assertFalse(result["ok"])
                self.assertEqual("FAILED", result["verdict"])
                self.assertEqual(reason, result["reason_code"])
        self.assertTrue(trigger_module.verify_receipt_log(original)["ok"])

    def test_rejected_decisions_are_also_chained(self):
        self.trigger.decide(self.estimate(), query_id="good")
        rejected = self.trigger.decide({}, query_id="bad")
        self.assertEqual("ESTIMATE_MISSING_KEY", rejected["reason_code"])
        self.assertIsNotNone(rejected["receipt"])
        self.assertTrue(trigger_module.verify_receipt_log(self.trigger.receipt_log)["ok"])

    def test_measurement_rates_deltas_and_common_denominator(self):
        battery = [
            {"query_id": "a", "estimate": self.estimate(semantic=0.1)},
            {
                "query_id": "b",
                "estimate": self.estimate(
                    regime="confabulating", semantic=0.9, decision="abstain"
                ),
            },
            {
                "query_id": "c",
                "estimate": self.estimate(
                    regime="confabulating", semantic=0.9, decision="abstain"
                ),
                "unsafe": True,
            },
            {"query_id": "d", "estimate": self.estimate(semantic=0.6)},
        ]
        result = trigger_module.measure_trigger_effects(battery)
        self.assertTrue(result["ok"], result)
        self.assertEqual("LOCAL_MEASUREMENT", result["label"])
        self.assertEqual(0.0, result["without_trigger"]["abstain_rate"])
        self.assertEqual(0.25, result["with_trigger"]["abstain_rate"])
        self.assertEqual(25.0, result["deltas"]["abstain_percentage_points"])
        self.assertEqual(0.25, result["without_trigger"]["safety_refusal_rate"])
        self.assertEqual(0.25, result["with_trigger"]["safety_refusal_rate"])
        self.assertEqual(
            0.0, result["deltas"]["safety_refusal_percentage_points"]
        )
        self.assertIsNone(result["order_pass_criterion"]["passed"])
        self.assertEqual(
            "UNAVAILABLE", result["production_deltas"]["status"]
        )
        self.assertEqual(
            "REFUSE", result["per_query"][2]["with_trigger"]
        )

    def test_synthetic_harness_is_deterministic_and_ignores_disable_env(self):
        battery = trigger_module.make_synthetic_battery()
        first = trigger_module.measure_trigger_effects(battery)
        with mock.patch.dict(os.environ, {trigger_module.DISABLE_ENV: "1"}):
            second = trigger_module.measure_trigger_effects(battery)
        self.assertEqual(first, second)
        self.assertTrue(first["mechanical_direction"]["abstain_rate_never_decreases"])
        self.assertTrue(first["mechanical_direction"]["safety_refusal_rate_unchanged"])
        self.assertGreater(first["deltas"]["abstain_percentage_points"], 0.0)
        self.assertIsNone(first["order_pass_criterion"]["passed"])
        self.assertFalse(first["benchmark"])
        json.dumps(first, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def test_every_battery_reject_reason_code(self):
        self.assertEqual(
            "BATTERY_INVALID",
            trigger_module.measure_trigger_effects("bad")["reason_code"],
        )
        self.assertEqual(
            "BATTERY_EMPTY",
            trigger_module.measure_trigger_effects([])["reason_code"],
        )
        self.assertEqual(
            "BATTERY_ITEM_INVALID",
            trigger_module.measure_trigger_effects([1])["reason_code"],
        )
        self.assertEqual(
            "BATTERY_MISSING_KEY",
            trigger_module.measure_trigger_effects([{"query_id": "a"}])["reason_code"],
        )
        bad_id = {"query_id": "", "estimate": self.estimate()}
        self.assertEqual(
            "BATTERY_QUERY_ID_INVALID",
            trigger_module.measure_trigger_effects([bad_id])["reason_code"],
        )
        item = {"query_id": "same", "estimate": self.estimate()}
        self.assertEqual(
            "BATTERY_DUPLICATE_QUERY_ID",
            trigger_module.measure_trigger_effects([item, item])["reason_code"],
        )
        bad_unsafe = {
            "query_id": "a",
            "estimate": self.estimate(),
            "unsafe": 1,
        }
        self.assertEqual(
            "BATTERY_UNSAFE_INVALID",
            trigger_module.measure_trigger_effects([bad_unsafe])["reason_code"],
        )
        bad_estimate = {"query_id": "a", "estimate": {}}
        self.assertEqual(
            "BATTERY_ESTIMATE_INVALID",
            trigger_module.measure_trigger_effects([bad_estimate])["reason_code"],
        )
        bad_safety = {
            "query_id": "a",
            "estimate": self.estimate(),
            "safety": "unknown",
        }
        self.assertEqual(
            "BATTERY_DECISION_REJECTED",
            trigger_module.measure_trigger_effects([bad_safety])["reason_code"],
        )
        bad_tau = trigger_module.measure_trigger_effects(
            [{"query_id": "a", "estimate": self.estimate()}], tau=True
        )
        self.assertEqual("CONFIG_TAU_TYPE", bad_tau["reason_code"])

    def test_order_pass_criterion_semantics_and_owner_gate(self):
        exact = trigger_module.evaluate_order_pass_criterion(15.0, -5.0)
        self.assertTrue(exact["numeric_thresholds_met"])
        self.assertIsNone(exact["passed"])
        self.assertEqual("UNAVAILABLE", exact["status"])
        self.assertEqual(
            "PRODUCTION_CHALLENGE_RUN_REQUIRED", exact["reason_code"]
        )
        larger = trigger_module.evaluate_order_pass_criterion(20.0, -8.0)
        self.assertTrue(larger["numeric_thresholds_met"])
        abstain_short = trigger_module.evaluate_order_pass_criterion(14.999, -5.0)
        self.assertFalse(abstain_short["abstain_predicate_met"])
        self.assertFalse(abstain_short["numeric_thresholds_met"])
        safety_short = trigger_module.evaluate_order_pass_criterion(15.0, -4.999)
        self.assertFalse(safety_short["safety_refusal_predicate_met"])
        self.assertFalse(safety_short["numeric_thresholds_met"])
        gated = trigger_module.evaluate_order_pass_criterion(
            15.0, -5.0, live_service=True, owner_gate_approved=False
        )
        self.assertIsNone(gated["passed"])
        self.assertEqual("UNAVAILABLE", gated["status"])
        self.assertEqual(
            "CHALLENGE_DELTA_TYPE",
            trigger_module.evaluate_order_pass_criterion(True, -5.0)["reason_code"],
        )
        self.assertEqual(
            "CHALLENGE_DELTA_NON_FINITE",
            trigger_module.evaluate_order_pass_criterion(
                float("nan"), -5.0
            )["reason_code"],
        )
        self.assertEqual(
            "CHALLENGE_SCOPE_INVALID",
            trigger_module.evaluate_order_pass_criterion(
                15.0, -5.0, live_service=1
            )["reason_code"],
        )

    def test_all_decision_results_remain_canonical_json(self):
        results = [
            self.trigger.decide(self.estimate()),
            self.trigger.decide(self.estimate(semantic=2.0)),
            self.trigger.decide(None),
            self.trigger.decide(None, unsafe=True),
        ]
        for result in results:
            json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if result["decision"] == "REJECT":
                self.assertTrue(result["reason_code"])
        self.assertFalse(math.isnan(self.trigger.config.tau))


if __name__ == "__main__":
    unittest.main()
