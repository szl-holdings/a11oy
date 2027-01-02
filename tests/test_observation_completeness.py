#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline schema fixtures for execution-observation completeness blocks.

No network, no keys, no live runtime, no store. The fixtures prove four
contract properties of szl_observation_completeness.py: a bounded process
tree is accepted as evidence, secret values are rejected instead of being
recorded, omissions against producer-declared counts are reported, and
tampered blocks are refused. Nothing here admits a release or authorizes
execution.
"""

import hashlib
import json
import unittest

import szl_observation_completeness as oc
from tools.execution_acceptance import EvidenceError, canonical

AT = "2026-12-25T00:00:00Z"
LATER = "2026-12-25T00:00:01Z"


def touch(reference="operator-bearer-token", access="read", at=AT):
    return {"credential_reference": reference, "access": access, "at": at}


def process(pid, parent=None, argv=("python", "-m", "pytest", "-q"),
            exit_code=0, started=AT, completed=LATER):
    return {"pid": pid, "parent_pid": parent, "argv": list(argv),
            "exit_code": exit_code, "started_at": started, "completed_at": completed}


def block(touches=(), processes=()):
    return {"schema": oc.SCHEMA,
            "credential_touches": list(touches),
            "child_processes": list(processes)}


class Contract(unittest.TestCase):

    def code(self, fn, *args, **kwargs):
        with self.assertRaises(EvidenceError) as caught:
            fn(*args, **kwargs)
        return str(caught.exception)


class ProcessTreeFixture(Contract):
    """A bounded, acyclic tree of tool-call child processes is accepted."""

    def test_three_level_tree_is_valid_evidence(self):
        root, worker, helper = process(100), process(101, 100), process(103, 101)
        watcher = process(102, 100)
        evidence = block(processes=[root, worker, watcher, helper])
        oc.validate(evidence)
        report = oc.evaluate(
            {"credential_touches": 0, "child_processes": 4}, evidence)
        self.assertEqual(report["status"], "REPORTED")
        self.assertEqual(report["child_processes"], 4)
        self.assertEqual(report["credential_touches"], 0)

    def test_forest_with_multiple_roots_is_valid(self):
        evidence = block(processes=[process(10), process(11), process(20),
                                    process(21, 20)])
        oc.validate(evidence)

    def test_canonical_digest_is_key_order_stable_and_list_order_bound(self):
        first = block(processes=[process(1), process(2, 1)])
        # Canonical form sorts keys, so key insertion order cannot change it.
        reordered = {"child_processes": [dict(reversed(list(node.items())))
                                         for node in first["child_processes"]],
                     "credential_touches": [],
                     "schema": oc.SCHEMA}
        self.assertEqual(oc.digest_of(first), oc.digest_of(reordered))
        # List order is evidence: a different tree order must bind differently.
        other = block(processes=[process(2, 1), process(1)])
        self.assertNotEqual(oc.digest_of(first), oc.digest_of(other))
        expected = hashlib.sha256(canonical(first)).hexdigest()
        self.assertEqual(oc.digest_of(first), expected)

    def test_touches_and_processes_to_pass_evaluation(self):
        evidence = block(touches=[touch(access="verify"),
                                  touch(access="use", at=LATER)],
                         processes=[process(50), process(51, 50)])
        report = oc.evaluate(
            {"credential_touches": 2, "child_processes": 2}, evidence)
        self.assertEqual(report["status"], "REPORTED")
        self.assertEqual(report["omissions"], [])
        self.assertEqual(report["undeclared_events"], [])


class RedactionFixture(Contract):
    """Secret values are rejected; only reference names are recorded."""

    def test_jwt_value_is_rejected(self):
        # Structurally a JWT (eyJ + three dot-separated base64url segments)
        # but deliberately low-entropy synthetic segments: the fixture proves
        # the validator rejects JWT structure without carrying a realistic
        # token value through the source tree.
        token = "eyJ00000000.00000000.00000000"
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch(token)])),
            "SECRET_VALUE_REJECTED")

    def test_bearer_header_value_is_rejected(self):
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch("Bearer abcdef0123456789")])),
            "SECRET_VALUE_REJECTED")

    def test_known_token_prefixes_are_rejected(self):
        for name in ("ghp_" + "a1" * 16, "hf_" + "b2" * 16, "sk-" + "c3" * 16,
                     "xoxb-" + "d4" * 16):
            self.assertEqual(
                self.code(oc.validate, block(touches=[touch(name)])),
                "SECRET_VALUE_REJECTED")

    def test_high_entropy_run_is_rejected(self):
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch("deadbeef" * 6)])),
            "SECRET_VALUE_REJECTED")

    def test_pem_private_key_is_rejected(self):
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch(
                "-----BEGIN RSA PRIVATE KEY-----")])),
            "SECRET_VALUE_REJECTED")

    def test_reference_names_are_kept_as_metadata(self):
        evidence = block(touches=[touch("operator-bearer-token"),
                                  touch("hf-inference-key", "use"),
                                  touch("tenant-header", "verify")])
        oc.validate(evidence)

    def test_argv_carrying_a_token_is_rejected(self):
        leaked = "requests.get(headers={'X-Key': 'ghp_" + "e5" * 16 + "'})"
        node = process(1, argv=["python", "-c", leaked])
        self.assertEqual(
            self.code(oc.validate, block(processes=[node])),
            "SECRET_VALUE_REJECTED")

    def test_argv_with_long_entropy_is_rejected(self):
        node = process(1, argv=["tool", "deadbeef" * 6])
        self.assertEqual(
            self.code(oc.validate, block(processes=[node])),
            "SECRET_VALUE_REJECTED")

    def test_plain_argv_is_kept(self):
        node = process(7, argv=["python", "-m", "compileall", "-q", "src/"])
        oc.validate(block(processes=[node]))


class OmissionFixture(Contract):
    """Missing or surplus evidence against declared counts is reported."""

    def test_missing_touches_and_processes_are_omissions(self):
        report = oc.evaluate(
            {"credential_touches": 2, "child_processes": 1}, block())
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertEqual(report["omissions"], [
            {"evidence": "credential_touches", "declared": 2, "provided": 0},
            {"evidence": "child_processes", "declared": 1, "provided": 0}])

    def test_partial_omission_reports_actual_counts(self):
        evidence = block(touches=[touch()], processes=[process(1), process(2, 1)])
        report = oc.evaluate(
            {"credential_touches": 2, "child_processes": 2}, evidence)
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertEqual(report["omissions"], [
            {"evidence": "credential_touches", "declared": 2, "provided": 1}])

    def test_undeclared_surplus_evidence_is_a_mismatch(self):
        evidence = block(touches=[touch()], processes=[process(1)])
        report = oc.evaluate(
            {"credential_touches": 0, "child_processes": 0}, evidence)
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertEqual(report["undeclared_events"], [
            {"evidence": "credential_touches", "declared": 0, "provided": 1},
            {"evidence": "child_processes", "declared": 0, "provided": 1}])

    def test_evaluation_grants_no_authority(self):
        evidence = block(touches=[touch()], processes=[process(1)])
        report = oc.evaluate(
            {"credential_touches": 1, "child_processes": 1}, evidence)
        self.assertFalse(report["publication_eligible"])
        self.assertFalse(report["execution_authorized"])
        self.assertTrue(report["limitation"])

    def test_declared_counts_must_be_exact_and_non_negative(self):
        self.assertEqual(
            self.code(oc.evaluate, {"credential_touches": -1, "child_processes": 0},
                      block()),
            "DECLARED_COUNT_INVALID")
        self.assertEqual(
            self.code(oc.evaluate, {"child_processes": 0}, block()),
            "INVALID_DECLARED_COUNTS")
        self.assertEqual(
            self.code(oc.evaluate, {"credential_touches": True, "child_processes": 0},
                      block()),
            "DECLARED_COUNT_INVALID")


class TamperFixture(Contract):
    """Structurally tampered blocks are refused with exact codes."""

    def test_duplicate_pid_is_rejected(self):
        self.assertEqual(
            self.code(oc.validate,
                      block(processes=[process(1), process(1, 1)])),
            "DUPLICATE_PID")

    def test_unknown_parent_is_rejected(self):
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(2, 999)])),
            "UNKNOWN_PARENT_PID")

    def test_dangling_ancestor_reports_unknown_parent_not_cycle(self):
        nodes = [process(3, 2), process(2, 999)]
        self.assertEqual(self.code(oc.validate, block(processes=nodes)),
                         "UNKNOWN_PARENT_PID")

    def test_parent_cycle_is_rejected(self):
        self.assertEqual(
            self.code(oc.validate,
                      block(processes=[process(1, 2), process(2, 1)])),
            "PROCESS_TREE_CYCLE")

    def test_excess_depth_is_rejected(self):
        nodes = [process(1)] + [process(index, index - 1)
                                for index in range(2, 11)]
        self.assertEqual(self.code(oc.validate, block(processes=nodes)),
                         "TREE_DEPTH_EXCEEDED")

    def test_exit_code_and_pid_ranges_are_enforced(self):
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(1, exit_code=256)])),
            "EXIT_CODE_INVALID")
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(0)])),
            "PID_INVALID")
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(-5)])),
            "PID_INVALID")

    def test_argv_is_bounded_and_injection_free(self):
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(1, argv=[])])),
            "ARGV_INVALID")
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(1, argv=["a" * 1025])])),
            "ARGV_ITEM_INVALID")
        self.assertEqual(
            self.code(oc.validate,
                      block(processes=[process(1, argv=["ok\x00bad"])])),
            "ARGV_ITEM_INVALID")
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(1, argv=["a"] * 33)])),
            "ARGV_INVALID")

    def test_process_time_order_is_enforced(self):
        node = process(1, started=LATER, completed=AT)
        self.assertEqual(self.code(oc.validate, block(processes=[node])),
                         "PROCESS_TIME_INVALID")

    def test_duplicate_touch_is_rejected_but_repeats_at_other_moments_pass(self):
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch(), touch()])),
            "DUPLICATE_CREDENTIAL_TOUCH")
        oc.validate(block(touches=[touch(), touch(at=LATER)]))

    def test_access_kind_is_closed(self):
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch(access="write")])),
            "ACCESS_KIND_INVALID")

    def test_utc_moments_are_required(self):
        self.assertEqual(
            self.code(oc.validate,
                      block(touches=[touch(at="2026-12-25T00:00:00+00:00")])),
            "UTC_TIME_REQUIRED")

    def test_exact_field_sets_are_enforced(self):
        entry = touch()
        entry["value"] = "secret-should-not-be-here"
        self.assertEqual(
            self.code(oc.validate, block(touches=[entry])),
            "INVALID_CREDENTIAL_TOUCH")
        node = process(1)
        node["cwd"] = "/root"
        self.assertEqual(
            self.code(oc.validate, block(processes=[node])),
            "INVALID_CHILD_PROCESS")
        extra = block()
        extra["notes"] = "extra field"
        self.assertEqual(self.code(oc.validate, extra),
                         "INVALID_COMPLETENESS_BLOCK")

    def test_schema_mismatch_and_bounds_are_enforced(self):
        self.assertEqual(self.code(oc.validate, {"schema": "other/v1",
                                                 "credential_touches": [],
                                                 "child_processes": []}),
                         "COMPLETENESS_SCHEMA_MISMATCH")
        self.assertEqual(
            self.code(oc.validate, block(touches=[touch(at=f"2026-12-25T00:{index:02d}:00Z")
                                                  for index in range(33)])),
            "TOO_MANY_CREDENTIAL_TOUCHES")
        self.assertEqual(
            self.code(oc.validate, block(processes=[process(index)
                                                   for index in range(1, 66)])),
            "TOO_MANY_CHILD_PROCESSES")

    def test_non_dict_blocks_are_refused(self):
        for bad in (None, [], "block", 7,
                    {"schema": oc.SCHEMA, "credential_touches": []}):
            self.assertEqual(self.code(oc.validate, bad),
                             "INVALID_COMPLETENESS_BLOCK")

    def test_json_round_trip_keeps_validation_outcome(self):
        evidence = block(touches=[touch(access="verify")],
                         processes=[process(1), process(2, 1)])
        encoded = json.loads(json.dumps(evidence))
        self.assertEqual(oc.digest_of(encoded), oc.digest_of(evidence))


if __name__ == "__main__":
    unittest.main()
