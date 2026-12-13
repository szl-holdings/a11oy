# SPDX-License-Identifier: Apache-2.0
"""Collector diagnostic reason codes: fixture-only, no network, no secrets.

Transport tests use in-process HTTP fixtures.
"""
import importlib.util, io, json, os, sys, tempfile, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PINS = json.dumps({"schema": "szl.execution-authority-pins/v1", "approval_public_pem": "fixture-a",
                   "approval_key_id": "fixture-approval", "runtime_public_pem": "fixture-r",
                   "runtime_key_id": "fixture-runtime"})


def load():
    spec = importlib.util.spec_from_file_location("collector_reason_test", ROOT / ".github/scripts/collect_execution_readiness.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CollectorReasonCodes(unittest.TestCase):
    def setUp(self):
        self.c = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "never-created"

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, runtime_sha, boot, nonce, env):
        argv = ["collector", "--source-sha", "a" * 40, "--runtime-sha", runtime_sha, "--boot-id", boot,
                "--run-nonce", nonce, "--out-dir", str(self.out)]
        err = io.StringIO()
        with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ, env, clear=True), redirect_stderr(err):
            code = self.c.main()
        self.assertFalse(self.out.exists())
        result = json.loads(err.getvalue().strip().splitlines()[-1])
        self.assertEqual(code, 2)
        self.assertIs(result["collected"], False)
        self.assertIs(result["execution_authorized"], False)
        self.assertEqual(set(result), {"collected", "error", "execution_authorized"})
        return result

    def test_unset_context_code_unchanged(self):
        out = self.run_main("", "", "", {})
        self.assertEqual(out, {"collected": False, "error": "EXECUTION_CONTEXT_REQUIRED", "execution_authorized": False})

    def test_missing_pins_code_unchanged(self):
        out = self.run_main("b" * 40, "boot", "c" * 64, {})
        self.assertEqual(out["error"], "INDEPENDENT_AUTHORITY_PINS_REQUIRED")

    def test_malformed_pins_is_named_not_masked(self):
        out = self.run_main("b" * 40, "boot", "c" * 64, {"A11OY_EXECUTION_AUTHORITY_PINS_JSON": "{"})
        self.assertEqual(out["error"], "INVALID_JSON")

    def test_gate_revision_rejection_is_named_not_masked(self):
        out = self.run_main("not-a-revision", "boot", "c" * 64, {"A11OY_EXECUTION_AUTHORITY_PINS_JSON": PINS})
        self.assertEqual(out["error"], "EXACT_EXECUTION_REVISIONS_REQUIRED")

    def test_reason_never_echoes_a_secret_value(self):
        secret = "FIXTURE_TENANT_VALUE"
        for exc in (self.c.CollectionBlocked(secret), self.c.gate.CombinedEvidenceError(secret),
                    self.c.gate.acceptance.EvidenceError(secret)):
            self.assertEqual(self.c._safe_reason(exc, ("", secret)), "EXECUTION_EXPORT_COLLECTION_UNAVAILABLE")

    def test_free_text_and_uncoded_errors_stay_masked(self):
        self.assertEqual(self.c._safe_reason(self.c.CollectionBlocked("lower case detail")), "EXECUTION_EXPORT_COLLECTION_UNAVAILABLE")
        self.assertEqual(self.c._safe_reason(RuntimeError("UPPER_CASE_TEXT")), "EXECUTION_EXPORT_COLLECTION_UNAVAILABLE")
        self.assertEqual(self.c._safe_reason(ImportError("x")), "EXECUTION_EXPORT_CLIENT_IMPORT_FAILED")

    def test_response_codes_remain_scoped_to_authenticated_exports(self):
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        cases = (
            (export_url, True, 401, "EXPORT_ACCESS_DENIED"),
            (export_url, True, 403, "EXPORT_ACCESS_DENIED"),
            (export_url, True, 404, "EXPORT_NOT_FOUND"),
            (export_url, True, 302, "READ_RESPONSE_UNAVAILABLE"),
            (export_url, True, 500, "READ_RESPONSE_UNAVAILABLE"),
            (export_url, False, 404, "READ_RESPONSE_UNAVAILABLE"),
            (self.c.HF_INFO, False, 404, "READ_RESPONSE_UNAVAILABLE"),
        )
        for url, authenticated, status, reason in cases:
            with self.subTest(authenticated=authenticated, status=status, reason=reason):
                requests = []

                def handler(request):
                    requests.append(request)
                    return self.c.httpx.Response(status, text="fixture-private-body")

                options = {"authorization": "fixture-auth", "tenant": "fixture-tenant"} if authenticated else {}
                with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
                    with self.assertRaises(self.c.CollectionBlocked) as caught:
                        self.c.fetch_json(client, url, **options)
                self.assertEqual([request.method for request in requests], ["GET"])
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual(self.c._safe_reason(caught.exception, ("fixture-auth", "fixture-tenant")), reason)

    def test_export_unavailable_conflict_is_named_and_fails_closed(self):
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        def handler(request):
            return self.c.httpx.Response(409, json={"status": "BLOCKED", "error": "OBSERVATION_EXPORT_UNAVAILABLE"})
        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with self.assertRaises(self.c.CollectionBlocked) as caught:
                self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
        self.assertEqual(str(caught.exception), "OBSERVATION_EXPORT_UNAVAILABLE")
        self.assertEqual(self.c._safe_reason(caught.exception, ("fixture-auth", "fixture-tenant")), "OBSERVATION_EXPORT_UNAVAILABLE")

    def test_other_export_conflicts_remain_generic(self):
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        def handler(request):
            return self.c.httpx.Response(409, json={"status": "BLOCKED", "error": "OTHER_CONFLICT"})
        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with self.assertRaises(self.c.CollectionBlocked) as caught:
                self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
        self.assertEqual(str(caught.exception), "READ_RESPONSE_UNAVAILABLE")

    def test_bracket_movement_has_fixed_classes_without_releasing_state(self):
        base = {
            "source_revision": "a" * 40,
            "runtime_revision": "b" * 40,
            "runtime_boot_id": "DO_NOT_REPORT_BOOT",
            "storage_epoch": 7,
            "storage_sequence": 11,
            "store_snapshots": {"series_a": "DO_NOT_REPORT_HASH"},
            "series_store_id": "DO_NOT_REPORT_INSTANCE",
            "series_chain_head": "c" * 64,
            "series_receipt_count": 10,
            "series_last_sequence": 10,
        }
        self.assertIsNone(self.c.bracket_drift_reason(base, dict(base)))
        for field, new_value, expected in (
            ("runtime_boot_id", "DO_NOT_REPORT_OTHER_BOOT",
             "BRACKET_RUNTIME_IDENTITY_CHANGED"),
            ("storage_epoch", 8, "BRACKET_STORAGE_FENCE_CHANGED"),
            ("storage_sequence", 12, "BRACKET_STORAGE_CHECKPOINT_CHANGED"),
            ("series_receipt_count", 11, "BRACKET_STORAGE_CHECKPOINT_CHANGED"),
            ("series_chain_head", "d" * 64, "BRACKET_STORAGE_CHECKPOINT_CHANGED"),
            ("store_snapshots", {"series_a": "DO_NOT_REPORT_OTHER_HASH"},
             "BRACKET_STORE_SNAPSHOTS_CHANGED"),
        ):
            with self.subTest(field=field):
                moved = dict(base, **{field: new_value})
                code = self.c.bracket_drift_reason(base, moved)
                self.assertEqual(code, expected)
                self.assertTrue(code.isupper())
                self.assertNotIn("DO_NOT_REPORT", code)
                self.assertEqual(
                    self.c._safe_reason(self.c.CollectionBlocked(code), ("DO_NOT_REPORT",)),
                    code,
                )

    def test_multiple_or_unrecognized_bracket_changes_fail_closed(self):
        before = {
            "source_revision": "a" * 40,
            "runtime_revision": "b" * 40,
            "runtime_boot_id": "boot",
            "storage_epoch": 7,
            "storage_sequence": 11,
            "store_snapshots": {"series_a": "0000"},
            "series_store_id": "store",
            "series_chain_head": "c" * 64,
            "series_receipt_count": 10,
            "series_last_sequence": 10,
        }
        after = dict(before, storage_sequence=12, storage_epoch=9)
        self.assertEqual(self.c.bracket_drift_reason(before, after),
                         "SOURCE_RUNTIME_OR_STORAGE_CHANGED")
        self.assertEqual(self.c.bracket_drift_reason(before, {"extra": "untrusted"}),
                         "SOURCE_RUNTIME_OR_STORAGE_CHANGED")
        self.assertEqual(self.c.bracket_drift_reason(before, None),
                         "SOURCE_RUNTIME_OR_STORAGE_CHANGED")

    def test_serving_wait_returns_once_the_fixed_routes_answer(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] <= 3:
                return self.c.httpx.Response(503, text="<html>restarting</html>")
            return self.c.httpx.Response(200, json={"runtime": {"stage": "RUNNING"}})

        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with mock.patch.object(self.c, "SERVING_POLL_SECONDS", 0):
                self.c.wait_until_serving(client)
        self.assertGreaterEqual(calls["n"], 5)

    def test_serving_wait_fails_closed_when_the_runtime_never_returns(self):
        def handler(request):
            return self.c.httpx.Response(503, text="<html>restarting</html>")

        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with mock.patch.object(self.c, "SERVING_WAIT_SECONDS", 0):
                with self.assertRaises(self.c.CollectionBlocked) as caught:
                    self.c.wait_until_serving(client)
        self.assertEqual(str(caught.exception), "READ_RESPONSE_UNAVAILABLE")

    def test_serving_wait_names_a_non_running_stage_without_reading_routes(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return self.c.httpx.Response(200, json={"runtime": {"stage": "APP_STARTING"}})

        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with mock.patch.object(self.c, "SERVING_WAIT_SECONDS", 0):
                with self.assertRaises(self.c.CollectionBlocked) as caught:
                    self.c.wait_until_serving(client)
        self.assertEqual(str(caught.exception), "RUNTIME_STAGE_NOT_RUNNING")
        self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
