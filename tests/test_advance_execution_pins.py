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

    def test_write_failure_rolls_back_and_fails_closed(self):
        self.github.fail_on = ("PATCH", "/actions/variables/A11OY_EXECUTION_BOOT_ID")
        rc, stdout = self.run_main(measured=sample())
        self.assertEqual(rc, 3)
        self.assertIn("PIN_VARIABLE_WRITE_FAILED", stdout)
        receipt = self.receipt_json()
        self.assertEqual(receipt["outcome"], "PIN_VARIABLE_WRITE_FAILED")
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

    def test_quota_wait_restarts_complete_group(self):
        limited = urllib.error.HTTPError("https://api.github.com/", 403, "private", {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1020", "Retry-After": "6"}, None)
        sequence = [self.FakeResponse({"name": "A", "value": "old"}), limited,
                    self.FakeResponse({"name": "A", "value": "current"}),
                    self.FakeResponse({"name": "B", "value": "new"})]
        with mock.patch.object(reader.urllib.request, "urlopen", side_effect=sequence) as get, \
                mock.patch.object(reader.time, "time", return_value=1000.5), \
                mock.patch.object(reader.time, "sleep") as wait:
            rc, stdout = self.run_reader(names="A,B")
        self.assertEqual(rc, 0)
        self.assertEqual(get.call_count, 4)
        wait.assert_called_once_with(21)
        self.assertEqual(Path(self.envfile).read_text(), "A=current\nB=new\n")
        self.assertNotIn("private", stdout)
        self.assertNotIn("Authorization", get.call_args.args[0].headers)

    def test_permanent_or_long_wait_never_retries(self):
        for status, hdr, code in (
            (403, {}, "PIN_READER_DENIED"), (401, {}, "PIN_READER_DENIED"),
            (403, {"X-RateLimit-Remaining": "0"}, "PIN_READER_RATE_LIMITED"),
            (429, {"Retry-After": "3610"}, "PIN_READER_RATE_LIMITED"),
            (429, {"Retry-After": "not-numeric"}, "PIN_READER_RATE_LIMITED"),
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999",
                   "Retry-After": "2"}, "PIN_READER_RATE_LIMITED"),
        ):
            error = urllib.error.HTTPError("https://api.github.com/", status, "private", hdr, None)
            with self.subTest(status=status, hdr=hdr), \
                    mock.patch.object(reader.urllib.request, "urlopen", side_effect=error) as get, \
                    mock.patch.object(reader.time, "sleep") as wait:
                rc, stdout = self.run_reader()
                self.assertEqual(rc, 3)
                self.assertEqual(stdout.strip(), code)
                self.assertFalse(Path(self.envfile).exists())
                get.assert_called_once()
                wait.assert_not_called()

    def test_retry_is_bounded_and_no_partial_assignment(self):
        for status, hdr, seconds in ((429, {}, 60), (503, {"Retry-After": "9"}, 9),
                                     (502, {}, 3)):
            failures = [urllib.error.HTTPError("https://api.github.com/", status, "private",
                                               hdr, None) for _ in range(2)]
            with self.subTest(status=status), \
                    mock.patch.object(reader.urllib.request, "urlopen", side_effect=failures) as get, \
                    mock.patch.object(reader.time, "sleep") as wait:
                rc, stdout = self.run_reader()
                self.assertEqual(rc, 3)
                self.assertEqual(get.call_count, 2)
                wait.assert_called_once_with(seconds)
                self.assertFalse(Path(self.envfile).exists())
                self.assertNotIn("private", stdout)

    def test_invalid_response_or_assignment_never_persists(self):
        for payload in ([], {"name": "A", "value": "tail\n"}, {"name": "B", "value": "good"}):
            with mock.patch.object(reader.urllib.request, "urlopen",
                                   return_value=self.FakeResponse(payload)):
                rc, stdout = self.run_reader("A")
                self.assertEqual((rc, stdout.strip()), (3, "PIN_VARIABLE_INVALID"))
                self.assertFalse(Path(self.envfile).exists())
        for names in ("X=Y", "", "A,A", "A\nB"):
            with mock.patch.object(reader.urllib.request, "urlopen") as get:
                self.assertEqual(self.run_reader(names)[0], 3)
                get.assert_not_called()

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
