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

    def current_export(self):
        return {"schema": "szl.execution-observation-export/v1", "bundle": {"fixture": True},
                "storage_acknowledgment": {"entry": {"label": "series_a"}},
                "archive_only": False, "publication_eligible": False,
                "execution_authorized": False, "passive_probe_modified": False}

    def test_export_claims_require_literal_false_before_bundle_verification(self):
        for name in ("publication_eligible", "execution_authorized", "passive_probe_modified"):
            for value in (True, 0, None, "false"):
                with self.subTest(name=name, value=value), mock.patch.object(
                        self.c.gate, "validate_execution") as verify:
                    export = self.current_export()
                    export[name] = value
                    with self.assertRaisesRegex(self.c.CollectionBlocked, "^NATIVE_EXPORT_CLAIMS_INVALID$"):
                        self.c.validate_current_export(export, mock.Mock())
                    verify.assert_not_called()

    def test_export_acknowledgment_must_be_an_object(self):
        for ack in (None, [], "confirmed", True):
            with self.subTest(ack=ack), mock.patch.object(self.c.gate, "validate_execution") as verify:
                export = self.current_export()
                export["storage_acknowledgment"] = ack
                with self.assertRaisesRegex(self.c.CollectionBlocked, "^INVALID_COMPLETED_EXPORT$"):
                    self.c.validate_current_export(export, mock.Mock())
                verify.assert_not_called()

    def test_native_export_cannot_inject_nested_authority(self):
        for section in ("storage_acknowledgment", "bundle"):
            for field in ("execution_authorized", "publication_eligible"):
                with self.subTest(section=section, field=field), mock.patch.object(
                        self.c.gate, "validate_execution") as verify:
                    export = self.current_export()
                    export[section] = {"extra": [{"nested": {field: True}}]}
                    with self.assertRaisesRegex(self.c.CollectionBlocked, "^NATIVE_EXPORT_CLAIMS_INVALID$"):
                        self.c.validate_current_export(export, mock.Mock())
                    verify.assert_not_called()

    def test_valid_wrapper_still_requires_independent_bundle_verification(self):
        export = self.current_export()
        context = mock.Mock()
        with mock.patch.object(self.c.gate, "validate_execution",
                               side_effect=self.c.gate.CombinedEvidenceError("FIXTURE_REFUSED")) as verify:
            with self.assertRaisesRegex(self.c.gate.CombinedEvidenceError, "^FIXTURE_REFUSED$"):
                self.c.validate_current_export(export, context)
            verify.assert_called_once_with(export["bundle"], context, source=context.source_revision, now=None)

    def test_series_a_bracket_distinguishes_failures_without_exposing_values(self):
        ctx = mock.Mock(source_revision="a" * 40, runtime_revision="b" * 40,
                        runtime_boot_id="boot")
        hf = {"id": "SZLHOLDINGS/a11oy", "sdk": "docker", "private": False,
              "sha": ctx.runtime_revision, "runtime": {"stage": "RUNNING", "sha": ctx.runtime_revision}}
        build = {"build": {"revision": ctx.source_revision}}
        storage = {"epoch": 1, "lease": {"sequence": 2}, "stores": {}}
        series = {"schema": "szl.series-a-status/v1", "state": "OBSERVED", "terminal": True,
                  "critical_failures": [], "source_revision": ctx.source_revision,
                  "runtime_boot_id": ctx.runtime_boot_id,
                  "signing_key_source": "persistent:env:SZL_COSIGN_PRIVATE_PEM",
                  "database": "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3"}
        store = {"instance_id": "store_" + "d" * 32, "created_at": "2026-12-01T00:00:00Z",
                 "persistence_required": True, "required_mount": "/data",
                 "mount_verified": True, "journal_mode": "DELETE", "receipt_count": 3,
                 "last_receipt_sequence": 3, "chain_head": "e" * 64}
        validator = self.c._relock()

        def run(fields, items):
            payload = {**series, "storage": {**store, **items}, **fields}
            with (mock.patch.object(self.c, "fetch_json", side_effect=[hf, build, payload, storage]),
                  mock.patch.object(validator, "validate_state_store_status")):
                return self.c.bracket(None, ctx)

        self.assertEqual(run({}, {})["series_receipt_count"], 3)
        for fields, items, reason in (
            ({"terminal": False}, {}, "SERIES_A_ESTATE_UNAVAILABLE"),
            ({"state": "PENDING"}, {}, "SERIES_A_ESTATE_UNAVAILABLE"),
            ({"critical_failures": ["private detail"]}, {}, "SERIES_A_ESTATE_UNAVAILABLE"),
            ({"critical_failures": None}, {}, "SERIES_A_ESTATE_UNAVAILABLE"),
            ({"database": "/private/path"}, {}, "SERIES_A_PERSISTENCE_UNAVAILABLE"),
            ({}, {"mount_verified": False}, "SERIES_A_PERSISTENCE_UNAVAILABLE"),
            ({}, {"journal_mode": "WAL"}, "SERIES_A_PERSISTENCE_UNAVAILABLE"),
            ({}, {"receipt_count": "3"}, "SERIES_A_STORE_IDENTITY_REQUIRED"),
            ({}, {"receipt_count": True}, "SERIES_A_STORE_IDENTITY_REQUIRED"),
            ({}, {"receipt_count": 0}, "SERIES_A_STORE_IDENTITY_REQUIRED"),
            ({}, {"last_receipt_sequence": 2}, "SERIES_A_STORE_IDENTITY_REQUIRED"),
            ({}, {"chain_head": "private detail"}, "SERIES_A_CHAIN_HEAD_INVALID"),
            ({"signing_key_source": "unknown"}, {"chain_head": None}, "PROCESS_IDENTITY_MISMATCH"),
            ({"state": "PENDING"}, {"mount_verified": False}, "SERIES_A_PERSISTENCE_UNAVAILABLE"),
            ({"terminal": False, "state": "BLOCKED", "critical_failures": ["github_inventory_unavailable"]},
             {}, "SERIES_A_ESTATE_UNAVAILABLE"),
        ):
            with self.subTest(reason=reason), self.assertRaises(self.c.CollectionBlocked) as caught:
                run(fields, items)
            self.assertEqual(self.c._safe_reason(caught.exception), reason)
            self.assertNotIn(reason, self.c.SERVING_RETRY_CODES)
        for exc in (RuntimeError("private detail"), validator.SeriesAStatusError("UNKNOWN_PROVIDER_TEXT")):
            with (mock.patch.object(validator, "validate_route", side_effect=exc),
                  self.assertRaises(self.c.CollectionBlocked) as caught):
                run({}, {})
            self.assertEqual(self.c._safe_reason(caught.exception), "SERIES_A_VALIDATION_UNAVAILABLE")

    def test_series_a_mixed_failures_preserve_validation_order(self):
        ctx = mock.Mock(source_revision="a" * 40, runtime_revision="b" * 40,
                        runtime_boot_id="boot")
        hf = {"id": "SZLHOLDINGS/a11oy", "sdk": "docker", "private": False,
              "sha": ctx.runtime_revision, "runtime": {"stage": "RUNNING", "sha": ctx.runtime_revision}}
        build = {"build": {"revision": ctx.source_revision}}
        storage = {"epoch": 1, "lease": {"sequence": 2}, "stores": {}}
        series = {"schema": "szl.series-a-status/v1", "state": "OBSERVED", "terminal": True,
                  "critical_failures": [], "source_revision": ctx.source_revision,
                  "runtime_boot_id": ctx.runtime_boot_id,
                  "signing_key_source": "persistent:env:SZL_COSIGN_PRIVATE_PEM",
                  "database": "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3"}
        store = {"instance_id": "store_" + "d" * 32, "created_at": "2026-12-01T00:00:00Z",
                 "persistence_required": True, "required_mount": "/data",
                 "mount_verified": True, "journal_mode": "DELETE", "receipt_count": 3,
                 "last_receipt_sequence": 3, "chain_head": "e" * 64}
        validator = self.c._relock()
        cases = (
            ({}, {"mount_verified": False, "receipt_count": True}, "SERIES_A_PERSISTENCE_UNAVAILABLE"),
            ({}, {"created_at": None, "chain_head": None}, "SERIES_A_STORE_IDENTITY_REQUIRED"),
            ({"terminal": False, "state": "BLOCKED", "critical_failures": ["github_inventory_unavailable"]},
             {"receipt_count": True}, "SERIES_A_STORE_IDENTITY_REQUIRED"),
            ({"state": "BLOCKED", "critical_failures": ["github_inventory_unavailable"]},
             {"chain_head": None}, "SERIES_A_CHAIN_HEAD_INVALID"),
            ({"terminal": False, "state": "BLOCKED", "critical_failures": ["github_inventory_unavailable"]},
             {}, "SERIES_A_ESTATE_UNAVAILABLE"),
        )
        for fields, items, reason in cases:
            payload = {**series, "storage": {**store, **items}, **fields}
            with (self.subTest(reason=reason),
                  mock.patch.object(self.c, "fetch_json", side_effect=[hf, build, payload, storage]) as fetch,
                  mock.patch.object(validator, "validate_state_store_status"),
                  self.assertRaises(self.c.CollectionBlocked) as caught):
                self.c.bracket(None, ctx)
            self.assertEqual(str(caught.exception), reason)
            self.assertNotIn(reason, self.c.SERVING_RETRY_CODES)
            self.assertEqual(fetch.call_count, 4)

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

    def test_hf_metadata_token_is_scoped_to_hf_metadata_route(self):
        requests = []

        def handler(request):
            requests.append(request)
            return self.c.httpx.Response(200, json={"id": "SZLHOLDINGS/a11oy"})

        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            result = self.c.fetch_json(client, self.c.HF_INFO, hf_token="fixture-hf-read")

        self.assertEqual(result, {"id": "SZLHOLDINGS/a11oy"})
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].headers["authorization"], "Bearer fixture-hf-read")
        self.assertNotIn("x-a11oy-tenant", requests[0].headers)

    def test_metadata_denial_distinguishes_anonymous_and_authenticated_reads(self):
        for status in (401, 403):
            for token, expected in ((None, "HF_METADATA_CREDENTIALS_REQUIRED"),
                                    ("fixture-read", "HF_METADATA_ACCESS_DENIED")):
                with self.subTest(status=status, expected=expected):
                    handler = mock.Mock(return_value=self.c.httpx.Response(status, text="private"))
                    with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
                        with self.assertRaises(self.c.CollectionBlocked) as caught:
                            self.c.fetch_json(client, self.c.HF_INFO, hf_token=token)
                    self.assertEqual(str(caught.exception), expected)
                    self.assertNotIn(expected, self.c.SERVING_RETRY_CODES)
                    handler.assert_called_once()

    def test_metadata_reader_never_reaches_app_or_export_routes(self):
        requests = []

        def handler(request):
            requests.append(request)
            return self.c.httpx.Response(200, json={})

        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            self.c.fetch_json(client, self.c.HF_INFO)
            self.c.fetch_json(client, self.c.ORIGIN + "/api/build-info", hf_token="fixture-read")
            self.c.fetch_json(client, self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64,
                              authorization="fixture-admin", tenant="fixture-tenant", hf_token="fixture-read")
        self.assertEqual(len(requests), 3)
        for request in requests[:2]:
            self.assertNotIn("authorization", request.headers)
        self.assertEqual(requests[2].headers["authorization"], "Bearer fixture-admin")
        self.assertEqual(requests[2].headers["x-a11oy-tenant"], "fixture-tenant")

    def test_metadata_reader_rejects_header_injection_and_redirects(self):
        requests = []

        def handler(request):
            requests.append(request)
            return self.c.httpx.Response(302, headers={"Location": self.c.ORIGIN + "/api/build-info"})

        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler), follow_redirects=True) as client:
            for token in ("", "fixture\rread", "fixture\nread"):
                with self.assertRaisesRegex(self.c.CollectionBlocked, "HF_METADATA_CREDENTIALS_REQUIRED"):
                    self.c.fetch_json(client, self.c.HF_INFO, hf_token=token)
            self.assertEqual(requests, [])
            with self.assertRaisesRegex(self.c.CollectionBlocked, "READ_RESPONSE_UNAVAILABLE"):
                self.c.fetch_json(client, self.c.HF_INFO, hf_token="fixture-read")
            self.assertEqual(len(requests), 1)

    def test_failure_summary_is_static_and_preserves_the_cli_refusal(self):
        summary = Path(self.tmp.name) / "summary.md"
        env = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": str(summary),
               "A11OY_EXECUTION_AUTHORITY_PINS_JSON": PINS,
               "A11OY_CODE_ADMIN_KEY": "fixture-operator", "A11OY_CODE_TENANT": "fixture-tenant",
               "HF_METADATA_TOKEN": "FIXTURE_HF_SECRET"}
        fallback = "Review the collector error"
        for reason, expected in (
            ("EXISTING_EXPORT_CREDENTIALS_REQUIRED", "before the export request"),
            ("OPERATOR_REQUIRED", "tenant and export remain unconfirmed"),
            ("TENANT_REQUIRED", "before looking up the export"),
            ("OPERATOR_BINDING_CHANGED", "operator reference changed"),
            ("EXPORT_ACCESS_DENIED", "does not identify the failed access check"),
            ("EXPORT_NOT_FOUND", "does not establish whether an export exists"),
            ("OBSERVATION_EXPORT_UNAVAILABLE", "no retained export"),
            ("EXPORT_RATE_LIMITED", "Wait for capacity"),
            ("UNRECOGNIZED_FIXTURE_CODE", fallback),
            ("FIXTURE_HF_SECRET", fallback),
            ("raw exception\n## injected", fallback),
        ):
            with self.subTest(reason=reason), mock.patch.object(
                    self.c, "collect", side_effect=self.c.CollectionBlocked(reason)) as collect:
                summary.write_text("prior summary\n", encoding="utf-8")
                result = self.run_main("b" * 40, "fixture-boot", "c" * 64, env)
                collect.assert_called_once()
                if reason in self.c._HANDOFF:
                    self.assertEqual(result["error"], reason)
                body = summary.read_text(encoding="utf-8")
                self.assertTrue(body.startswith("prior summary\n"))
                self.assertIn(expected, body)
                self.assertIn("Do not replay the execution", body)
                for private in (reason, "fixture-operator", "fixture-tenant", "FIXTURE_HF_SECRET",
                                "fixture-boot", "c" * 64, "fixture-approval", "## injected"):
                    self.assertNotIn(private, body)

    def test_summary_is_optional_and_write_failure_preserves_exit_code(self):
        target = Path(self.tmp.name) / "summary.md"
        target.write_text("unchanged", encoding="utf-8")
        env = {"GITHUB_STEP_SUMMARY": str(target)}
        result = self.run_main("", "", "", env)
        self.assertEqual(result["error"], "EXECUTION_CONTEXT_REQUIRED")
        self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")
        env["GITHUB_ACTIONS"] = "true"
        with mock.patch.object(Path, "open", side_effect=OSError("fixture write failure")) as write:
            result = self.run_main("", "", "", env)
        write.assert_called_once()
        self.assertEqual(result["error"], "EXECUTION_CONTEXT_REQUIRED")
        self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")

    def test_metadata_reader_is_passed_and_redacted_by_cli(self):
        secret = "FIXTURE_HF_SECRET"
        with mock.patch.object(self.c, "collect", side_effect=self.c.CollectionBlocked(secret)) as collect:
            out = self.run_main("b" * 40, "boot", "c" * 64,
                                {"A11OY_EXECUTION_AUTHORITY_PINS_JSON": PINS, "HF_METADATA_TOKEN": secret})
        self.assertEqual(collect.call_args.kwargs["hf_token"], secret)
        self.assertEqual(out["error"], "EXECUTION_EXPORT_COLLECTION_UNAVAILABLE")

    def test_export_unavailable_conflict_is_named_and_fails_closed(self):
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        def handler(request):
            return self.c.httpx.Response(409, json={"status": "BLOCKED", "error": "OBSERVATION_EXPORT_UNAVAILABLE"})
        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with self.assertRaises(self.c.CollectionBlocked) as caught:
                self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
        self.assertEqual(str(caught.exception), "OBSERVATION_EXPORT_UNAVAILABLE")
        self.assertEqual(self.c._safe_reason(caught.exception, ("fixture-auth", "fixture-tenant")), "OBSERVATION_EXPORT_UNAVAILABLE")

    def test_operator_required_conflict_is_named_and_fails_closed(self):
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        def handler(request):
            return self.c.httpx.Response(409, json={"status": "BLOCKED", "error": "OPERATOR_REQUIRED"})
        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with self.assertRaises(self.c.CollectionBlocked) as caught:
                self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
        self.assertEqual(str(caught.exception), "OPERATOR_REQUIRED")
        self.assertEqual(self.c._safe_reason(caught.exception, ("fixture-auth", "fixture-tenant")), "OPERATOR_REQUIRED")

    def test_other_export_conflicts_remain_generic(self):
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        def handler(request):
            return self.c.httpx.Response(409, json={"status": "BLOCKED", "error": "OTHER_CONFLICT"})
        with self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client:
            with self.assertRaises(self.c.CollectionBlocked) as caught:
                self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
        self.assertEqual(str(caught.exception), "EXPORT_CONFLICT")

    def test_authenticated_export_conflicts_never_enter_the_boot_wait(self):
        for reason in (
            "OPERATOR_REQUIRED", "TENANT_REQUIRED", "OPERATOR_BINDING_CHANGED",
            "OBSERVATION_EXPORT_UNAVAILABLE", "OBSERVATION_CHALLENGE_EXPIRED",
            "OBSERVATION_CANCELLED", "RUNTIME_IDENTITY_CHANGED", "STATE_MANAGER_REPLACED",
            "UNTRUSTED_PROVIDER_DETAIL", ["invalid"],
        ):
            with self.subTest(reason=reason):
                calls = []

                def handler(request):
                    calls.append(request.method)
                    return self.c.httpx.Response(409, json={"status": "BLOCKED", "error": reason})

                context = mock.Mock(run_nonce="a" * 64, source_revision="b" * 40)
                expected = ("EXPORT_CONFLICT" if reason in ("UNTRUSTED_PROVIDER_DETAIL", ["invalid"])
                            else reason)
                with (
                    self.c.httpx.Client(transport=self.c.httpx.MockTransport(handler)) as client,
                    mock.patch.object(self.c.gate, "_context"),
                    mock.patch.object(self.c.gate, "canonical_matrix"),
                    mock.patch.object(self.c, "bracket", return_value={}),
                    mock.patch.object(self.c.time, "sleep", side_effect=AssertionError("retry")),
                    self.assertRaises(self.c.CollectionBlocked) as caught,
                ):
                    self.c.collect(client, context, operator_token="fixture-auth", tenant="fixture-tenant")
                self.assertEqual(calls, ["GET"])
                self.assertEqual(str(caught.exception), expected)
                self.assertEqual(self.c._safe_reason(caught.exception), expected)

    def test_interrupted_conflict_diagnostic_never_retries_the_export(self):
        httpx = self.c.httpx
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        for failure in (httpx.RemoteProtocolError, httpx.ReadError, httpx.ReadTimeout):
            with self.subTest(failure=failure.__name__):
                calls = []

                class Interrupted(httpx.SyncByteStream):
                    def __iter__(self):
                        yield b"{"
                        raise failure("fixture-private-detail")

                def handler(request):
                    calls.append(request.method)
                    return httpx.Response(409, stream=Interrupted(), headers={
                        "Content-Type": "application/json", "Content-Length": "25"})

                with (
                    httpx.Client(transport=httpx.MockTransport(handler)) as client,
                    mock.patch.object(self.c.time, "sleep") as sleep,
                    self.assertRaises(self.c.CollectionBlocked) as caught,
                ):
                    self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
                self.assertEqual(calls, ["GET"])
                sleep.assert_not_called()
                self.assertEqual(str(caught.exception), "EXPORT_CONFLICT")

    def test_export_transport_failure_before_response_remains_retryable(self):
        httpx = self.c.httpx
        export_url = self.c.ORIGIN + self.c.EXPORT_PREFIX + "a" * 64
        calls = []

        def handler(request):
            calls.append(request.method)
            if len(calls) == 1:
                raise httpx.ConnectError("fixture-private-detail")
            return httpx.Response(409, json={"error": "OPERATOR_REQUIRED"})

        with (
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
            mock.patch.object(self.c.time, "sleep") as sleep,
            self.assertRaises(self.c.CollectionBlocked) as caught,
        ):
            self.c.fetch_json(client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
        self.assertEqual(calls, ["GET", "GET"])
        sleep.assert_called_once_with(0.5)
        self.assertEqual(str(caught.exception), "OPERATOR_REQUIRED")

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

    def test_only_not_yet_served_codes_are_waited_on(self):
        self.assertEqual(set(self.c.SERVING_RETRY_CODES),
                         {"READ_RESPONSE_UNAVAILABLE", "READ_JSON_REQUIRED",
                          "RUNTIME_STAGE_NOT_RUNNING"})
        for code in ("EXISTING_EXPORT_CREDENTIALS_REQUIRED", "EXPORT_ACCESS_DENIED",
                     "OBSERVATION_EXPORT_UNAVAILABLE", "READ_TRANSPORT_OR_BODY_UNAVAILABLE",
                     "FENCED_STORAGE_UNAVAILABLE", "PROCESS_IDENTITY_MISMATCH",
                     "SOURCE_RUNTIME_OR_STORAGE_CHANGED"):
            self.assertNotIn(code, self.c.SERVING_RETRY_CODES)

    def test_serving_wait_window_is_bounded(self):
        self.assertGreater(self.c.SERVING_WAIT_SECONDS, 0)
        self.assertLessEqual(self.c.SERVING_WAIT_SECONDS, 600)
        self.assertGreater(self.c.SERVING_POLL_SECONDS, 0)
        self.assertLess(self.c.SERVING_POLL_SECONDS, self.c.SERVING_WAIT_SECONDS)

    def test_collect_waits_on_a_not_yet_served_code_and_reraises_a_refusal(self):
        calls = {"n": 0}

        def flaky(client, context, *, operator_token, tenant, hf_token=None, now=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise self.c.CollectionBlocked("RUNTIME_STAGE_NOT_RUNNING")
            return "evidence", "report"

        with mock.patch.object(self.c, "_collect_once", flaky):
            with mock.patch.object(self.c, "SERVING_POLL_SECONDS", 0):
                self.assertEqual(self.c.collect(None, None, operator_token="t", tenant="n"),
                                 ("evidence", "report"))
        self.assertEqual(calls["n"], 2)

    def test_collect_does_not_wait_on_a_verified_refusal(self):
        calls = {"n": 0}

        def refusing(client, context, *, operator_token, tenant, hf_token=None, now=None):
            calls["n"] += 1
            raise self.c.CollectionBlocked("FENCED_STORAGE_UNAVAILABLE")

        with mock.patch.object(self.c, "_collect_once", refusing):
            with mock.patch.object(self.c, "SERVING_POLL_SECONDS", 0):
                with self.assertRaises(self.c.CollectionBlocked) as caught:
                    self.c.collect(None, None, operator_token="t", tenant="n")
        self.assertEqual(str(caught.exception), "FENCED_STORAGE_UNAVAILABLE")
        self.assertEqual(calls["n"], 1)

    def test_collect_gives_up_after_the_bounded_window(self):
        def never(client, context, *, operator_token, tenant, hf_token=None, now=None):
            raise self.c.CollectionBlocked("READ_RESPONSE_UNAVAILABLE")

        with mock.patch.object(self.c, "_collect_once", never):
            with mock.patch.object(self.c, "SERVING_WAIT_SECONDS", 0):
                with self.assertRaises(self.c.CollectionBlocked) as caught:
                    self.c.collect(None, None, operator_token="t", tenant="n")
        self.assertEqual(str(caught.exception), "READ_RESPONSE_UNAVAILABLE")


class ExecutionBindingTimes(unittest.TestCase):
    """Use only fixture metadata. No credential reads or network requests."""

    def setUp(self):
        from tools import check_execution_binding_times as times
        self.times = times
        self.left = "2024-01-01T00:00:00Z"
        self.right = "2023-12-31T19:00:00.000000-05:00"
        self.pages = [{"total_count": 2, "secrets": [{"name": name, "updated_at": self.left}]}
                      for name in times.FIELDS.values()]
        self.rows = [{"key": name, "updated_at": self.right} for name in times.FIELDS.values()]

    def report(self):
        result = self.times.diagnose(self.pages, self.rows)
        self.assertIs(result["execution_authorized"], False)
        self.assertIs(result["binding_verified"], False)
        self.assertEqual(result["export_lookup"], "NOT_REQUESTED")
        return result["order"]

    def test_independent_ordering(self):
        self.assertEqual(self.report(), {"operator": "SAME_TIMESTAMP", "tenant": "SAME_TIMESTAMP"})
        self.rows[0]["updated_at"] = "2023-12-31T23:59:59Z"
        self.rows[1]["updated_at"] = "2024-01-01T00:00:00.000001+00:00"
        self.assertEqual(self.report(), {"operator": "GITHUB_NEWER", "tenant": "SPACE_NEWER"})

    def test_unusable_dates_are_unknown(self):
        for bad in (None, True, {}, "2024-02-30T00:00:00Z", "2024-01-01T00:00:00",
                    "2024-01-01T00:00:00.1234567Z", "2024-01-01T00:00:00-00:00",
                    "2024-01-01T00:00:00+00:61", self.left + "\n", "0001-01-01T00:00:00+01:00"):
            with self.subTest(value=bad):
                self.rows[0]["updated_at"] = bad
                self.assertEqual(self.report()["operator"], "TIMESTAMP_UNAVAILABLE")

    def test_missing_is_distinct_from_unreadable(self):
        self.rows.pop()
        self.assertEqual(self.report()["tenant"], "NOT_LISTED_IN_SPACE")
        self.pages.pop(0)
        self.pages[0]["total_count"] = 1
        self.assertEqual(self.report()["operator"], "NOT_LISTED_IN_GITHUB")
        self.rows = []
        self.assertEqual(self.report()["operator"], "NOT_LISTED_IN_EITHER")
        self.rows = None
        self.assertEqual(self.report()["operator"], "INVENTORY_UNAVAILABLE")

    def test_changed_count_partial_and_duplicate_pages(self):
        first, last = self.pages
        for pages in ([], [first], [first, first], [first, dict(last, total_count=3)],
                      [dict(first, total_count=True)], None, [{}], [None]):
            self.pages = pages
            self.assertEqual(set(self.report().values()), {"INVENTORY_UNAVAILABLE"})

    def test_duplicate_and_malformed_space_rows(self):
        first, last = self.rows
        for rows in ([first, first], [last, {}], [None], {}, [dict(first, key=3)]):
            self.rows = rows
            self.assertEqual(self.report()["operator"], "INVENTORY_UNAVAILABLE")

    def test_cli_prevents_data_and_error_echo(self):
        t = self.times
        self.rows[0]["description"] = "private fixture"
        valid = json.dumps(self.rows).encode()
        for second in (valid, b'[{"key":"a","key":"b"}]', b'not json',
                       t.subprocess.TimeoutExpired("private fixture", 30), FileNotFoundError()):
            def reply(raw):
                return raw if isinstance(raw, Exception) else mock.Mock(stdout=raw)
            outputs = [reply(json.dumps(self.pages).encode()), reply(second)]
            with mock.patch.object(t.shutil, "which", side_effect=["gh", "hf.cmd"]), \
                    mock.patch.object(t.subprocess, "run", side_effect=outputs) as run, \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                status = t.main()
            self.assertEqual(status, 0 if second == valid else 2)
            self.assertFalse(json.loads(out.getvalue())["binding_verified"])
            self.assertNotIn("private fixture", out.getvalue())
            self.assertNotIn(self.left, out.getvalue())
            self.assertEqual(run.call_args_list[0].args[0], t.GITHUB)
            self.assertEqual(run.call_args_list[1].args[0], ("hf.cmd", *t.SPACE[1:]))
            for call in run.call_args_list:
                self.assertEqual(call.kwargs["stderr"], t.subprocess.DEVNULL)
                self.assertEqual(call.kwargs["timeout"], 30)
                self.assertFalse(call.kwargs.get("shell", False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
