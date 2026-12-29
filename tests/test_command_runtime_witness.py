# SPDX-License-Identifier: Apache-2.0
"""Offline tests for the opt-in /command release check."""
import unittest
from types import SimpleNamespace

from scripts.witness_command_runtime import (
    ALLOWED, BUILD, HEALTH, ORIGIN, PATHS, accepted, check, error_code, response_object,
)


class RuntimeWitnessTests(unittest.TestCase):
    def setUp(self):
        self.rev = "a" * 40
        self.rows = [{"path": p, "label": "UNAVAILABLE", "detail": ""} for p in PATHS]
        self.rows[0]["detail"] = "revision " + self.rev
        self.rows[1]["detail"] = "Service degraded \u00b7 1 service blocker \u00b7 test-code \u00b7 blocked frontier tiles NOT SUPPLIED"
        self.data = {p: {} for p in PATHS}
        self.data[BUILD] = {"status": "OBSERVED", "build": {"revision": self.rev}, "receipt_minted": False}
        self.health = {"status": "UNAVAILABLE", "service_blockers": ["test-code"], "frontier": None}
        self.data[HEALTH] = {"operational_readiness": self.health}
        self.data[PATHS[2]] = {"state": "UNVERIFIED", "endpoint_reachable": True,
                               "model_ready": False, "operational": False, "inference_receipted": False}
        self.data[PATHS[3]] = {"lifecycle_state": "STOPPED", "running": False,
                               "stub_mode": False, "window_fresh": False}
        self.rows[2] = {"path": PATHS[2], "label": "UNVERIFIED",
                        "detail": "Endpoint reachable true \u00b7 model ready false \u00b7 operational false \u00b7 receipt confirmed false"}
        self.rows[3] = {"path": PATHS[3], "label": "STOPPED",
                        "detail": "Running false \u00b7 simulation false \u00b7 fresh window false"}
        self.summary = "8 of 8 sources returned a JSON object \u00b7 timestamp"

    def validate(self):
        return check(self.rows, self.summary, self.data, self.rev)

    def test_http_json_contract(self):
        self.assertTrue(accepted(200, "APPLICATION/JSON ; charset=utf-8", {}))
        for status, mime, body in ((503, "application/json", {}), (200, "application/jsonx", {}),
                                   (200, "text/plain", {}), (200, None, {}), (200, "application/json", []),
                                   (200.5, "application/json", {}), (200, "application/json", None)):
            self.assertFalse(accepted(status, mime, body))
        res = SimpleNamespace(status=200, headers={"content-type": "application/json"})
        for raw in (b"[]", b"null", b"{", b" " * 2_000_001):
            with self.assertRaises(ValueError):
                response_object(res, raw)

    def test_unavailable_is_a_valid_verdict_and_count_is_independent(self):
        self.assertEqual(self.validate()["reported_readiness"], "UNAVAILABLE")
        self.summary = self.summary.replace("8 of", "7 of")
        with self.assertRaisesRegex(ValueError, "WRONG_RESPONSE_COUNT"):
            self.validate()

    def test_duplicate_reordered_or_missing_sources(self):
        rows = self.rows
        for changed in (rows[:-1], rows[::-1], rows[:-1] + [rows[0]]):
            self.rows = changed
            with self.assertRaisesRegex(ValueError, "WRONG_SOURCE_ROWS"):
                self.validate()
        self.rows = rows
        del self.data[PATHS[-1]]
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_RESPONSE_SET"):
            self.validate()

    def test_display_must_match_same_response(self):
        for key, value in (("status", "READY"), ("service_blockers", ["test"]),
                           ("service_blockers", None), ("service_blockers", [])):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.data[HEALTH] = {"operational_readiness": {**self.health, key: value}}
                self.validate()

    def test_revision_checked_in_response_and_page(self):
        self.rows[0]["detail"] = "b" * 40
        with self.assertRaisesRegex(ValueError, "RENDERED_REVISION_MISMATCH"):
            self.validate()
        self.data[BUILD]["receipt_minted"] = True
        with self.assertRaisesRegex(ValueError, "LIVE_SOURCE_REVISION_NOT_MATCHED"):
            self.validate()

    def test_reachability_cannot_substitute_for_verified_generation(self):
        self.data[PATHS[2]]["inference_receipted"] = True
        with self.assertRaisesRegex(ValueError, "WRONG_RUNTIME_FIELD"):
            self.validate()
        self.data[PATHS[2]]["inference_receipted"] = False
        self.rows[3]["label"] = "RUNNING"
        with self.assertRaisesRegex(ValueError, "WRONG_OPERATOR_STATE"):
            self.validate()

    def test_public_scope_and_error_redaction(self):
        self.assertNotIn(ORIGIN + BUILD + "?extra=1", ALLOWED)
        self.assertTrue(all(url == ORIGIN + path for url, path in ALLOWED.items()))
        self.assertEqual(error_code(RuntimeError("sensitive response")), "RUNTIME_CHECK_FAILED")
