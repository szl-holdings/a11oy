#!/usr/bin/env python3
"""Pin refresh and fresh pin read fail closed and advance only attested pins.

Reviewed rulings: SZL-KIMI-LAP119-HFSYNC-PIN-ORDERING (ruling A) and
SZL-KIMI-LAP119-RUNNONCE-DEVIATION (ruling A): the two measurable execution
pins advance only from a bracket-stable live runtime that proves the
attested source SHA, the run nonce is never written automatically, and the
handoff fresh-read accepts only safe repository configuration values.
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".github" / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


advance = load("advance_execution_pins")
reader = load("read_execution_pins")

SHA = "b" * 40
OTHER_SHA = "c" * 40
BOOT = "boot_fixture_0"
# The Space repository commit is a derived publish: it never equals the
# GitHub source SHA. Fixtures mirror the live contract (space/runtime carry
# the derived Space SHA; build_revision carries the attested source SHA).
HF_SHA = "a" * 40


def sample(stage="RUNNING", space_sha=HF_SHA, runtime_sha=None,
           build_revision=SHA, boot_id=BOOT):
    return {
        "space_sha": space_sha,
        "runtime_sha": runtime_sha or space_sha,
        "runtime_stage": stage,
        "build_revision": build_revision,
        "boot_id": boot_id,
    }


class FakeGitHub:
    """In-memory Actions variables API with injectable failures."""

    def __init__(self, variables=None):
        self.variables = dict(variables or {})
        self.calls = []
        self.fail_on = None
        self.corrupt_read = False

    def __call__(self, token, repository, method, path, body=None):
        self.calls.append((method, path))
        if self.fail_on == (method, path):
            return 500, {}
        if method == "GET":
            name = path.rsplit("/", 1)[1]
            if name in self.variables:
                value = self.variables[name]
                if self.corrupt_read:
                    return 200, {"name": name, "value": value + "corrupted"}
                return 200, {"name": name, "value": value}
            return 404, {}
        if method == "PATCH":
            name = path.rsplit("/", 1)[1]
            if name not in self.variables:
                return 404, {}
            self.variables[name] = body["value"]
            return 204, {}
        if method == "POST":
            self.variables[body["name"]] = body["value"]
            return 201, {}
        return 400, {}


class AdvanceExecutionPinsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.receipt = str(Path(tmp.name) / "receipt.json")
        self.output = str(Path(tmp.name) / "output.txt")
        self.github = FakeGitHub({"A11OY_EXECUTION_HF_REVISION": OTHER_SHA,
                                  "A11OY_EXECUTION_BOOT_ID": "boot_prior"})
        self.args = ["--repository", "szl-holdings/a11oy",
                     "--expected-sha", SHA,
                     "--space", "SZLHOLDINGS/a11oy",
                     "--origin", "https://example.invalid",
                     "--receipt", self.receipt,
                     "--github-output", self.output,
                     "--bracket-delay", "0",
                     "--budget-seconds", "2"]

    def run_main(self, measured=None, measure=None, env=None):
        with mock.patch.dict(os.environ, env or {"GITHUB_TOKEN": "token"}, clear=False), \
                mock.patch.object(advance, "measure", measure or (lambda *a, **k: measured)), \
                mock.patch.object(advance, "api_request", self.github), \
                redirect_stdout(io.StringIO()) as captured:
            rc = advance.main(self.args)
        return rc, captured.getvalue()

    def receipt_json(self):
        return json.loads(Path(self.receipt).read_text(encoding="utf-8"))

    def test_green_path_writes_exactly_the_two_measurable_pins(self):
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 0)
        self.assertIn("PIN_REFRESH_GREEN", stdout)
        receipt = self.receipt_json()
        self.assertEqual(receipt["outcome"], "PIN_REFRESH_GREEN")
        self.assertEqual(self.github.variables["A11OY_EXECUTION_HF_REVISION"], HF_SHA)
        self.assertEqual(self.github.variables["A11OY_EXECUTION_BOOT_ID"], BOOT)
        output = Path(self.output).read_text(encoding="utf-8")
        self.assertIn("pins_refreshed=true", output)
        self.assertIn("hf_revision=" + HF_SHA, output)
        self.assertIn("boot_id=" + BOOT, output)

    def test_missing_credential_fails_closed(self):
        rc, stdout = self.run_main(measured=sample(), env={"GITHUB_TOKEN": ""})
        self.assertEqual(rc, 3)
        self.assertIn("PIN_CREDENTIAL_MISSING", stdout)
        self.assertEqual(self.receipt_json()["outcome"], "PIN_CREDENTIAL_MISSING")

    def test_runtime_not_running_fails_closed(self):
        rc, stdout = self.run_main(measured=sample(stage="BUILDING"))
        self.assertEqual(rc, 3)
        self.assertIn("PIN_RUNTIME_NOT_RUNNING", stdout)
        self.assertEqual(self.github.calls, [])

    def test_unstable_bracket_fails_closed(self):
        counter = {"n": 0}

        def flip(*args, **kwargs):
            counter["n"] += 1
            return sample(runtime_sha=SHA if counter["n"] % 2 else OTHER_SHA)

        self.args[self.args.index("--budget-seconds") + 1] = "0.05"
        rc, stdout = self.run_main(measure=flip)
        self.assertEqual(rc, 3)
        self.assertIn("PIN_BRACKET_UNSTABLE", stdout)
        self.assertEqual(self.github.calls, [])

    def test_unproven_revision_fails_closed(self):
        rc, stdout = self.run_main(measured=sample(runtime_sha=OTHER_SHA))
        self.assertEqual(rc, 3)
        self.assertIn("PIN_ATTESTED_REVISION_MISMATCH", stdout)
        self.assertEqual(self.github.calls, [])

    def test_unproven_source_revision_fails_closed(self):
        rc, stdout = self.run_main(measured=sample(build_revision=OTHER_SHA))
        self.assertEqual(rc, 3)
        self.assertIn("PIN_ATTESTED_REVISION_MISMATCH", stdout)
        self.assertEqual(self.github.calls, [])

    def test_stale_space_head_fails_closed(self):
        rc, stdout = self.run_main(measured=sample(space_sha=OTHER_SHA, runtime_sha=HF_SHA))
        self.assertEqual(rc, 3)
        self.assertIn("PIN_ATTESTED_REVISION_MISMATCH", stdout)
        self.assertEqual(self.github.calls, [])

    def test_derived_space_publish_proves_source_and_advances(self):
        # The live green path: derived Space SHA, attested source SHA.
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 0)
        self.assertIn("PIN_REFRESH_GREEN", stdout)
        self.assertEqual(self.github.variables["A11OY_EXECUTION_HF_REVISION"], HF_SHA)

    def test_missing_boot_id_fails_closed(self):
        rc, stdout = self.run_main(measured=sample(boot_id=None))
        self.assertEqual(rc, 3)
        self.assertIn("PIN_BOOT_ID_MISSING", stdout)
        self.assertEqual(self.github.calls, [])

    def test_denied_read_is_distinct_from_a_failed_write(self):
        self.github = mock.Mock(return_value=(403, {"message": "private-detail"}))
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 3)
        self.assertEqual(self.github.call_count, 1)
        receipt = self.receipt_json()
        self.assertEqual(receipt["failed_operation"], {
            "phase": "read_prior", "variable": advance.PIN_VARIABLES[0], "http_status": 403})
        self.assertNotIn("rollback", receipt)
        self.assertNotIn("private-detail", json.dumps(receipt) + stdout)
        self.assertIn('"http_status": 403', stdout)
        self.assertNotIn(BOOT, stdout)
        self.assertNotIn(HF_SHA, stdout)
        self.assertFalse(Path(self.output).exists())

    def test_failed_creation_preserves_status_and_unknown_previous_state(self):
        self.github = FakeGitHub()
        self.github.fail_on = ("POST", "/actions/variables")
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 3)
        self.assertEqual(self.receipt_json()["failed_operation"], {
            "phase": "create", "variable": advance.PIN_VARIABLES[0], "http_status": 500})
        self.assertEqual(self.receipt_json()["rollback"], [])
        self.assertNotIn("PIN_REFRESH_GREEN", stdout)
        self.assertFalse(Path(self.output).exists())

    def test_failed_verification_keeps_both_primary_and_restore_diagnoses(self):
        self.github = mock.Mock(side_effect=[
            (200, {"value": "prior-revision"}), (200, {"value": "prior-boot"}),
            (204, {}), (204, {}), (429, {"message": "private-detail"}),
            (503, {}), (204, {}),
        ])
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 3)
        receipt = self.receipt_json()
        self.assertEqual(receipt["failed_operation"], {
            "phase": "verify", "variable": advance.PIN_VARIABLES[0], "http_status": 429})
        first, second = receipt["rollback"]
        self.assertFalse(first["restored"])
        self.assertEqual(first["operation"]["phase"], "update")
        self.assertEqual(first["operation"]["http_status"], 503)
        self.assertTrue(second["restored"])
        for value in ("prior-boot", "prior-revision", "private-detail", "token"):
            self.assertNotIn(value, stdout + json.dumps(receipt))
        self.assertEqual(self.github.call_count, 7)
        self.assertFalse(Path(self.output).exists())

    def test_write_failure_rolls_back_and_fails_closed(self):
        self.github.fail_on = ("PATCH", "/actions/variables/A11OY_EXECUTION_BOOT_ID")
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 3)
        self.assertIn("PIN_VARIABLE_WRITE_FAILED", stdout)
        receipt = self.receipt_json()
        self.assertEqual(receipt["outcome"], "PIN_VARIABLE_WRITE_FAILED")
        self.assertEqual(receipt["failed_operation"], {
            "phase": "update", "variable": advance.PIN_VARIABLES[1], "http_status": 500})
        self.assertEqual(receipt["rollback"],
                         [{"name": "A11OY_EXECUTION_HF_REVISION", "restored": True}])
        self.assertEqual(self.github.variables["A11OY_EXECUTION_HF_REVISION"], OTHER_SHA)
        self.assertEqual(self.github.variables["A11OY_EXECUTION_BOOT_ID"], "boot_prior")

    def test_verify_mismatch_fails_closed(self):
        self.github.corrupt_read = True
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 3)
        self.assertIn("PIN_VERIFY_MISMATCH", stdout)
        self.assertEqual(self.receipt_json()["outcome"], "PIN_VERIFY_MISMATCH")


class MetadataReadTests(unittest.TestCase):
    def test_optional_read_credential_is_scoped_to_canonical_metadata(self):
        for value in ("", "read-fixture"):
            seen = []

            def opened(request, timeout):
                seen.append(request)
                response = io.BytesIO(b"{}")
                response.geturl = lambda: request.full_url
                return response

            with self.subTest(configured=bool(value)), mock.patch.dict(
                    os.environ, {"HF_SPACE_METADATA_TOKEN": value,
                                 "GITHUB_TOKEN": "writer-fixture",
                                 "HF_TOKEN": "publisher-fixture"}, clear=True), \
                    mock.patch.object(advance.urllib.request, "urlopen", opened):
                advance.measure("SZLHOLDINGS/a11oy", "https://example.invalid", 3)
                advance.fetch_json(advance.HF_METADATA_URL + "-other", 3)
                self.assertEqual(len(seen), 4)
                self.assertEqual(seen[0].get_header("Authorization"),
                                 "Bearer " + value if value else None)
                self.assertNotIn("Authorization", seen[0].headers)
                for request in seen[1:]:
                    self.assertFalse(request.has_header("Authorization"))

    def test_metadata_denial_is_terminal_and_never_reaches_writer(self):
        for code in (401, 403):
            denied = urllib.error.HTTPError(advance.HF_METADATA_URL, code,
                                            "private response", {}, None)
            with self.subTest(code=code), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.dict(os.environ, {"GITHUB_TOKEN": "writer-fixture",
                                                 "HF_SPACE_METADATA_TOKEN": "read-fixture"}, clear=True), \
                    mock.patch.object(advance.urllib.request, "urlopen", side_effect=denied) as read, \
                    mock.patch.object(advance, "api_request") as writer, \
                    redirect_stdout(io.StringIO()) as output:
                receipt = Path(tmp) / "refresh.json"
                rc = advance.main(["--repository", "szl-holdings/a11oy",
                                   "--expected-sha", SHA, "--space", "SZLHOLDINGS/a11oy",
                                   "--origin", "https://example.invalid",
                                   "--receipt", str(receipt), "--budget-seconds", "1"])
                self.assertEqual(rc, 3)
                self.assertEqual(json.loads(receipt.read_text())["outcome"], "PIN_HF_METADATA_DENIED")
                for private in ("writer-fixture", "read-fixture", "private response"):
                    self.assertNotIn(private, receipt.read_text() + output.getvalue())
                read.assert_called_once()
                writer.assert_not_called()

    def test_redirect_does_not_receive_credentials_or_establish_identity(self):
        def redirected(request, timeout):
            target = "https://example.invalid/metadata"
            follow = advance.urllib.request.HTTPRedirectHandler().redirect_request(
                request, None, 302, "redirect", {}, target)
            self.assertFalse(follow.has_header("Authorization"))
            response = io.BytesIO(b"{}")
            response.geturl = lambda: target
            return response

        with mock.patch.dict(os.environ, {"HF_SPACE_METADATA_TOKEN": "read-fixture"}), \
                mock.patch.object(advance.urllib.request, "urlopen", redirected), \
                self.assertRaisesRegex(advance.PinRefreshFailure, "PIN_HF_METADATA_REDIRECT"):
            advance.fetch_json(advance.HF_METADATA_URL, 3)

    def test_pin_writer_only_uses_the_inventory_read_secret_for_metadata(self):
        workflow = (ROOT / ".github/workflows/hf-sync.yml").read_text(encoding="utf-8")
        job = workflow.split("\n  execution-pin-refresh:", 1)[1].split("\n  execution-handoff:", 1)[0]
        secrets = [line.strip() for line in job.splitlines() if "secrets." in line]
        self.assertEqual(secrets, ["GITHUB_TOKEN: ${{ secrets.SZL_ORG_PAT }}",
                                   "HF_SPACE_METADATA_TOKEN: ${{ secrets.HF_INVENTORY_READ_TOKEN }}"])


class ReadExecutionPinsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.envfile = str(Path(tmp.name) / "github_env")

    class FakeResponse:
        def __init__(self, payload, status=200):
            self.payload = payload
            self.status = status

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def run_reader(self, names="A11OY_EXECUTION_HF_REVISION,A11OY_EXECUTION_BOOT_ID,A11OY_EXECUTION_RUN_NONCE"):
        argv = ["--repository", "szl-holdings/a11oy",
                "--names", names,
                "--github-env", self.envfile]
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "token"}, clear=False), \
                redirect_stdout(io.StringIO()) as captured:
            rc = reader.main(argv)
        return rc, captured.getvalue()

    def test_green_read_writes_safe_assignments(self):
        variables = {"A11OY_EXECUTION_HF_REVISION": SHA,
                     "A11OY_EXECUTION_BOOT_ID": BOOT,
                     "A11OY_EXECUTION_RUN_NONCE": "d" * 64}
        values = iter(variables.items())

        def fake_urlopen(request, timeout=None):
            name = request.full_url.rsplit("/", 1)[1]
            return self.FakeResponse({"name": name, "value": variables[name]})

        with mock.patch.object(reader.urllib.request, "urlopen", fake_urlopen):
            rc, stdout = self.run_reader()
        self.assertEqual(rc, 0)
        self.assertIn("PIN_READ_GREEN 3", stdout)
        content = Path(self.envfile).read_text(encoding="utf-8")
        self.assertIn("A11OY_EXECUTION_HF_REVISION=" + SHA, content)
        self.assertIn("A11OY_EXECUTION_BOOT_ID=" + BOOT, content)
        self.assertIn("A11OY_EXECUTION_RUN_NONCE=" + "d" * 64, content)

    def test_missing_variable_fails_closed(self):
        def raise_404(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

        with mock.patch.object(reader.urllib.request, "urlopen", raise_404):
            rc, stdout = self.run_reader()
        self.assertEqual(rc, 3)
        self.assertIn("PIN_VARIABLE_MISSING", stdout)
        self.assertFalse(Path(self.envfile).exists())

    def test_restart_batch_discards_partial_values_and_does_not_mix_revisions(self):
        observed = []
        def get(request, timeout):
            name = request.full_url.rsplit("/", 1)[1]
            observed.append(name)
            self.assertFalse(Path(self.envfile).exists())
            if len(observed) == 2:
                raise urllib.error.HTTPError("private", 503, "private", {}, None)
            return self.FakeResponse({"name": name, "value": "new" if len(observed) > 2 else "old"})

        with mock.patch.object(reader.urllib.request, "urlopen", get), \
                mock.patch.object(reader.time, "sleep") as pause, \
                mock.patch.object(reader.sys, "stderr", new_callable=io.StringIO) as err:
            rc, _ = self.run_reader("ONE,TWO,THREE")
        self.assertEqual(rc, 0)
        self.assertEqual(observed, ["ONE", "TWO", "ONE", "TWO", "THREE"])
        pause.assert_called_once_with(1.0)
        self.assertNotIn("private", err.getvalue())
        self.assertEqual(Path(self.envfile).read_text(), "ONE=new\nTWO=new\nTHREE=new\n")

    def test_denial_late_in_batch_preserves_existing_environment(self):
        Path(self.envfile).write_text("OTHER=prior\n")
        for keys in (["ONE"], ["ONE", "TWO"]):
            steps = [self.FakeResponse({"name": name, "value": "test"}) for name in keys]
            steps.append(urllib.error.HTTPError("private", 403, "private", {}, None))
            with mock.patch.object(reader.urllib.request, "urlopen", side_effect=steps) as get:
                rc, out = self.run_reader("ONE,TWO,THREE")
            self.assertEqual((rc, get.call_count), (3, len(steps)))
            self.assertEqual(out, "PIN_VARIABLE_READ_FAILED HTTP_403\n")
            self.assertEqual(Path(self.envfile).read_text(), "OTHER=prior\n")

    def test_batch_rejects_ambiguous_names_and_invalid_budgets(self):
        for names, budget in ((["A", "A"], 1), (["A", ""], 1), (["A"], float("nan")),
                              (["A"], 0), (["A"], float("inf"))):
            with mock.patch.object(reader.urllib.request, "urlopen") as get:
                with self.assertRaisesRegex(reader.PinReadFailure, "PIN_VARIABLE_INVALID"):
                    reader.read_batch("test", "test/test", names, budget)
                get.assert_not_called()

    def test_batch_rejects_success_after_deadline(self):
        with mock.patch.object(reader.time, "monotonic", side_effect=[0, 1, 31]), \
                mock.patch.object(reader.urllib.request, "urlopen",
                                  return_value=self.FakeResponse({"name": "ONE", "value": "late"})):
            rc, out = self.run_reader("ONE")
        self.assertEqual(rc, 3)
        self.assertEqual(out, "PIN_VARIABLE_READ_FAILED DEADLINE\n")
        self.assertFalse(Path(self.envfile).exists())

    def test_retry_is_bounded_and_shares_the_request_deadline(self):
        name = "A11OY_EXECUTION_HF_REVISION"
        fault = urllib.error.HTTPError("https://example.org", 503, "internal", {}, None)
        with (
            mock.patch.object(reader.time, "monotonic", side_effect=[0, 0, 1, 2, 3]),
            mock.patch.object(reader.time, "sleep") as pause,
            mock.patch.object(reader.urllib.request, "urlopen", side_effect=[
                fault, self.FakeResponse({"name": name, "value": SHA}),
            ]) as get,
        ):
            rc, stdout = self.run_reader(names=name)
        self.assertEqual(rc, 0)
        self.assertEqual(stdout, "PIN_READ_GREEN 1\n")
        self.assertEqual([call.kwargs["timeout"] for call in get.call_args_list], [30, 28])
        pause.assert_called_once_with(1.0)

    def test_no_retry_for_denial_rate_limit_or_server_backoff(self):
        for status, headers in [(401, {}), (403, {}), (429, {}), (503, {"Retry-After": "60"})]:
            error = urllib.error.HTTPError("https://example.org", status, "private", headers, None)
            with self.subTest(status=status), mock.patch.object(
                reader.urllib.request, "urlopen", side_effect=error
            ) as get:
                rc, stdout = self.run_reader()
                self.assertEqual(rc, 3)
                self.assertEqual(stdout, f"PIN_VARIABLE_READ_FAILED HTTP_{status}\n")
                self.assertEqual(get.call_count, 1)
                self.assertFalse(Path(self.envfile).exists())

    def test_timeout_never_emits_a_partial_environment(self):
        ok = self.FakeResponse({"name": "A11OY_EXECUTION_HF_REVISION", "value": SHA})
        with mock.patch.object(reader.time, "sleep"), mock.patch.object(
            reader.urllib.request, "urlopen", side_effect=[ok, TimeoutError(), TimeoutError()]
        ) as get:
            rc, stdout = self.run_reader()
        self.assertEqual(get.call_count, 3)
        self.assertEqual(rc, 3)
        self.assertEqual(stdout, "PIN_VARIABLE_READ_FAILED TIMEOUT\n")
        self.assertFalse(Path(self.envfile).exists())

    def test_expired_request_cannot_retry_or_write(self):
        with (
            mock.patch.object(reader.time, "monotonic", side_effect=[0, 1, 31]),
            mock.patch.object(reader.time, "sleep") as pause,
            mock.patch.object(reader.urllib.request, "urlopen", side_effect=TimeoutError()) as get,
        ):
            rc, stdout = self.run_reader(names="A11OY_EXECUTION_HF_REVISION")
        self.assertEqual(rc, 3)
        self.assertEqual(stdout, "PIN_VARIABLE_READ_FAILED TIMEOUT\n")
        pause.assert_not_called()
        self.assertEqual(get.call_count, 1)
        self.assertFalse(Path(self.envfile).exists())

    def test_invalid_name_cannot_reach_the_api(self):
        with mock.patch.object(reader.urllib.request, "urlopen") as get:
            rc, stdout = self.run_reader(names="BAD=NAME")
        self.assertEqual(rc, 3)
        self.assertEqual(stdout, "PIN_VARIABLE_INVALID\n")
        get.assert_not_called()
        self.assertFalse(Path(self.envfile).exists())

    def test_wrong_binding_and_malformed_responses_stay_terminal(self):
        name = "A11OY_EXECUTION_HF_REVISION"
        for payload in ([], {"name": "other", "value": SHA}, {"name": name, "value": SHA + "\n"}):
            with self.subTest(payload=payload), mock.patch.object(
                reader.urllib.request, "urlopen", return_value=self.FakeResponse(payload)
            ) as get:
                rc, stdout = self.run_reader()
                self.assertEqual(rc, 3)
                self.assertEqual(stdout, "PIN_VARIABLE_INVALID\n")
                self.assertEqual(get.call_count, 1)
                self.assertFalse(Path(self.envfile).exists())

    def test_injected_value_fails_closed(self):
        def fake_urlopen(request, timeout=None):
            return self.FakeResponse({"name": "x", "value": "safe\ninjected=true"})

        with mock.patch.object(reader.urllib.request, "urlopen", fake_urlopen):
            rc, stdout = self.run_reader(names="A11OY_EXECUTION_HF_REVISION")
        self.assertEqual(rc, 3)
        self.assertIn("PIN_VARIABLE_INVALID", stdout)
        self.assertFalse(Path(self.envfile).exists())



class DeadlineMeasurementTests(unittest.TestCase):
    def scenario(self, durations, delay, expected_calls, should_pass,
                 *, budget=5.0, timeout=30.0, stages=None):
        now = [0.0]
        calls = []
        sleeps = []
        readings = iter(durations)
        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds
        def measure_fn(space, origin, request_timeout):
            calls.append(request_timeout)
            try:
                now[0] += next(readings)
            except StopIteration:
                # Ensure a faulty implementation cannot loop indefinitely.
                now[0] += budget
            stage = stages[len(calls)-1] if stages and len(calls) <= len(stages) else "RUNNING"
            return sample(stage=stage)
        with mock.patch.object(advance.time, "monotonic", lambda: now[0]), \
                mock.patch.object(advance.time, "sleep", sleep):
            if should_pass:
                self.assertEqual(advance.bracketed_measure("space", "origin", timeout,
                    delay, budget, measure_fn), sample())
            else:
                with self.assertRaises(advance.PinRefreshFailure):
                    advance.bracketed_measure("space", "origin", timeout,
                        delay, budget, measure_fn)
        self.assertEqual(len(calls), expected_calls)
        self.assertTrue(all(0 < t <= min(timeout, budget) for t in calls))
        self.assertTrue(all(0 <= t <= budget for t in sleeps))
        return calls, sleeps

    def test_stable_within_budget(self):
        calls, _ = self.scenario([1, 1], 1, 2, True)
        self.assertEqual(calls, [5.0, 3.0])

    def test_first_read_past_deadline_never_issues_second(self):
        self.scenario([6], 1, 1, False)

    def test_second_read_past_deadline_rejected(self):
        self.scenario([1, 5], 1, 2, False)

    def test_exact_deadline_rejected(self):
        self.scenario([1, 3], 1, 2, False)

    def test_delay_cannot_cross_budget(self):
        _, sleeps = self.scenario([1], 10, 1, False)
        self.assertLessEqual(sum(sleeps), 4.0)

    def test_nonrunning_retry_cannot_sleep_beyond_budget(self):
        _, sleeps = self.scenario([4], 10, 1, False, stages=["BUILDING"])
        self.assertLessEqual(sum(sleeps), 1.0)

    def test_timeout_never_exceeds_requested_timeout(self):
        calls, _ = self.scenario([1, 1], 1, 2, True, timeout=2)
        self.assertEqual(calls, [2, 2])


if __name__ == "__main__":
    unittest.main()
