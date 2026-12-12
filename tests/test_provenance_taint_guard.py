import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unittest

from governance import provenance_taint_guard as ptg


SOURCE = "sensor-a"
GOOD_DIGEST = "a" * 64
REVOKED_DIGEST = "b" * 64
OTHER_DIGEST = "c" * 64


def make_entry(**overrides):
    entry = {
        "entry_id": "e1",
        "source": SOURCE,
        "digest": GOOD_DIGEST,
        "admission_status": "ADMITTED",
        "binding": True,
        "window": {"not_before_ms": 1000, "not_after_ms": 2000},
    }
    entry.update(overrides)
    return entry


def make_record(entries=None, **overrides):
    if entries is None:
        entries = [make_entry()]
    record = {
        "decision_id": "d1",
        "decided_at_ms": 1500,
        "provenance": entries,
    }
    record.update(overrides)
    return record


def make_guard(**kwargs):
    return ptg.ProvenanceTaintGuard(
        admitted_sources={SOURCE},
        revoked_digests={REVOKED_DIGEST},
        **kwargs
    )


class RaisingGuard:
    def evaluate_decision(self, record):
        raise RuntimeError("boom")


class NoneGuard:
    def evaluate_decision(self, record):
        return None


class RefusingGuard:
    def evaluate_decision(self, record):
        return object()


class ProvenanceTaintGuardTests(unittest.TestCase):
    def test_t01_all_clean_chain_verified(self):
        record = make_record(
            entries=[
                make_entry(entry_id="e1"),
                make_entry(entry_id="e2", digest=OTHER_DIGEST),
            ]
        )
        result = make_guard().evaluate_decision(record)
        self.assertEqual(result.outcome, "VERIFIED")
        self.assertTrue(result.guard_completed)
        self.assertEqual(result.reasons, [])
        self.assertEqual(len(result.entries), 2)
        for entry in result.entries:
            self.assertEqual(entry.verdict, ptg.TaintVerdict.CLEAN)
            self.assertEqual(entry.reasons, [])

    def test_t02_revoked_digest_tainted(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(digest=REVOKED_DIGEST)])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.TAINTED)
        self.assertIn("digest_revoked", result.entries[0].reasons)
        self.assertIn("provenance_taint_present", result.reasons)

    def test_t03_unknown_source(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(source="rogue-source")])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.UNKNOWN)
        self.assertIn("source_not_admitted", result.entries[0].reasons)

    def test_t04_pending_admission(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(admission_status="PENDING")])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.UNKNOWN)
        self.assertIn("admission_pending", result.entries[0].reasons)

    def test_t05_revoked_admission(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(admission_status="REVOKED")])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.TAINTED)
        self.assertIn("admission_revoked", result.entries[0].reasons)

    def test_t06_binding_false(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(binding=False)])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.TAINTED)
        self.assertIn("not_bound", result.entries[0].reasons)

    def test_t07_window_expired(self):
        record = make_record(decided_at_ms=2500)
        result = make_guard().evaluate_decision(record)
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertIn("window_expired", result.entries[0].reasons)
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.TAINTED)

    def test_t08_window_not_yet_open(self):
        record = make_record(decided_at_ms=500)
        result = make_guard().evaluate_decision(record)
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertIn("window_not_yet_open", result.entries[0].reasons)
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.TAINTED)

    def test_t09_window_malformed_missing_not_after(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(window={"not_before_ms": 1000})])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.UNKNOWN)
        self.assertIn("window_malformed", result.entries[0].reasons)

    def test_t10_missing_digest_field(self):
        entry = make_entry()
        del entry["digest"]
        result = make_guard().evaluate_decision(make_record(entries=[entry]))
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.UNKNOWN)
        self.assertIn("missing_field:digest", result.entries[0].reasons)

    def test_t11_uppercase_digest_malformed(self):
        result = make_guard().evaluate_decision(
            make_record(entries=[make_entry(digest="A" * 64)])
        )
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.TAINTED)
        self.assertIn("digest_malformed", result.entries[0].reasons)

    def test_t12_empty_provenance(self):
        result = make_guard().evaluate_decision(make_record(entries=[]))
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertIn("provenance_empty", result.reasons)
        self.assertEqual(result.entries, [])
        self.assertTrue(result.guard_completed)

    def test_t13_provenance_too_large(self):
        entries = [
            make_entry(entry_id="e1"),
            make_entry(entry_id="e2"),
            make_entry(entry_id="e3"),
        ]
        guard = make_guard(max_entries=2)
        result = guard.evaluate_decision(make_record(entries=entries))
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertIn("provenance_too_large", result.reasons)
        self.assertEqual(result.entries, [])

    def test_t14_record_not_dict_via_wrapper(self):
        self.assertEqual(ptg.verify_decision(None, make_guard(), now_ms=1500), "NOT_VERIFIED")
        self.assertEqual(ptg.verify_decision([], make_guard(), now_ms=1500), "NOT_VERIFIED")
        self.assertEqual(ptg.verify_decision("x", make_guard(), now_ms=1500), "NOT_VERIFIED")

    def test_t15_decided_at_in_future(self):
        result = make_guard().evaluate_decision(make_record(), now_ms=1400)
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertIn("decided_at_in_future", result.reasons)
        self.assertTrue(result.guard_completed)

    def test_t16_decided_at_not_int(self):
        for bad_value in ("1500", 1500.0, True, False, None):
            result = make_guard().evaluate_decision(
                make_record(decided_at_ms=bad_value)
            )
            self.assertEqual(result.outcome, "NOT_VERIFIED")
            self.assertIn("decided_at_ms_invalid", result.reasons)

    def test_t17_guard_raises_wrapper_fails_closed(self):
        self.assertEqual(
            ptg.verify_decision(make_record(), RaisingGuard(), now_ms=1500), "NOT_VERIFIED"
        )

    def test_t18_guard_returns_none(self):
        self.assertEqual(
            ptg.verify_decision(make_record(), NoneGuard(), now_ms=1500), "NOT_VERIFIED"
        )

    def test_t19_refusal_is_not_a_pass(self):
        self.assertEqual(
            ptg.verify_decision(make_record(), RefusingGuard(), now_ms=1500), "NOT_VERIFIED"
        )

        class GarbageOutcome:
            outcome = 12345

        class GarbageGuard:
            def evaluate_decision(self, record):
                return GarbageOutcome()

        self.assertEqual(
            ptg.verify_decision(make_record(), GarbageGuard(), now_ms=1500), "NOT_VERIFIED"
        )

    def test_t20_determinism(self):
        record = make_record(
            entries=[
                make_entry(entry_id="e1"),
                make_entry(entry_id="e2", digest=REVOKED_DIGEST),
            ]
        )
        guard = make_guard()
        first = guard.evaluate_decision(record)
        second = guard.evaluate_decision(record)
        self.assertEqual(first.outcome, second.outcome)
        self.assertEqual(first.reasons, second.reasons)
        self.assertEqual(first.guard_completed, second.guard_completed)
        self.assertEqual(first.entries, second.entries)
        self.assertEqual(
            [entry.reasons for entry in first.entries],
            [entry.reasons for entry in second.entries],
        )
        self.assertEqual(
            [entry.verdict for entry in first.entries],
            [entry.verdict for entry in second.entries],
        )

    def test_t21_entry_not_dict(self):
        result = make_guard().evaluate_decision(make_record(entries=["not-a-dict"]))
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.UNKNOWN)
        self.assertEqual(result.entries[0].entry_id, "<unknown>")
        self.assertIn("entry_not_object", result.entries[0].reasons)
        self.assertIn("provenance_taint_present", result.reasons)

    def test_t22_mixed_chain_full_audit_trail(self):
        record = make_record(
            entries=[
                make_entry(entry_id="clean-entry"),
                make_entry(entry_id="revoked-entry", digest=REVOKED_DIGEST),
            ]
        )
        result = make_guard().evaluate_decision(record)
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertEqual(len(result.entries), 2)
        self.assertEqual(
            [entry.entry_id for entry in result.entries],
            ["clean-entry", "revoked-entry"],
        )
        self.assertEqual(result.entries[0].verdict, ptg.TaintVerdict.CLEAN)
        self.assertEqual(result.entries[1].verdict, ptg.TaintVerdict.TAINTED)
        self.assertIn("digest_revoked", result.entries[1].reasons)
        self.assertIn("provenance_taint_present", result.reasons)

    def test_internal_exception_fails_closed(self):
        class HostileDict(dict):
            def get(self, key, default=None):
                raise ValueError("hostile record")

        result = make_guard().evaluate_decision(HostileDict())
        self.assertEqual(result.outcome, "NOT_VERIFIED")
        self.assertFalse(result.guard_completed)
        self.assertEqual(result.entries, [])
        self.assertEqual(result.reasons, ["guard_exception:ValueError"])

    def test_no_short_circuit_and_wrapper_pass(self):
        record = make_record(
            entries=[
                make_entry(entry_id="e1", digest=REVOKED_DIGEST),
                make_entry(entry_id="e2", source="rogue-source"),
            ]
        )
        result = make_guard().evaluate_decision(record)
        self.assertEqual(len(result.entries), 2)
        self.assertEqual(result.entries[1].verdict, ptg.TaintVerdict.UNKNOWN)
        self.assertEqual(ptg.verify_decision(make_record(), make_guard(), now_ms=1500), "VERIFIED")


if __name__ == '__main__': unittest.main()


class VerifyDecisionWrapperContractTests(unittest.TestCase):
    """Regression tests for the two codex review findings (LAP196 drain)."""

    def test_w1_now_ms_is_required(self):
        with self.assertRaises(TypeError):
            ptg.verify_decision(make_record(), make_guard())

    def test_w2_non_int_now_ms_fails_closed(self):
        for bad in ("1500", 1500.0, None, True):
            self.assertEqual(
                ptg.verify_decision(make_record(), make_guard(), now_ms=bad),
                "NOT_VERIFIED",
            )

    def test_w3_future_decision_rejected_via_wrapper(self):
        self.assertEqual(
            ptg.verify_decision(make_record(), make_guard(), now_ms=1400),
            "NOT_VERIFIED",
        )

    def test_w4_str_subclass_outcome_is_not_a_pass(self):
        class SneakyStr(str):
            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

        class SneakyGuard:
            def evaluate_decision(self, record, now_ms=None):
                return ptg.GuardResult(
                    outcome=SneakyStr("NOT_VERIFIED"),
                    entries=[],
                    reasons=[],
                    guard_completed=True,
                )

        self.assertEqual(
            ptg.verify_decision(make_record(), SneakyGuard(), now_ms=1500),
            "NOT_VERIFIED",
        )
