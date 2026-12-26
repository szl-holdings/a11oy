"""Exercise the sync CLI against real immutable Git objects, without network calls.

The Bash wrapper delegates to this exact embedded Python program. Running that
program directly makes these stdlib-only contract tests portable to Windows.
"""

import ast
import http.client
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error


ROOT = Path(__file__).resolve().parents[1]
WRAPPER = (ROOT / "scripts/sync_from_monorepo.sh").read_text(encoding="utf-8")
PROGRAM = WRAPPER.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


class VendorSyncContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="szl-vendor-contract-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.platform = self.root / "platform"
        self.platform.mkdir()
        self.consumer = self.root / "consumer"
        self.consumer.mkdir()
        self.git("init", "--quiet")
        self.git("config", "core.autocrlf", "false")
        self.git("config", "user.name", "Vendor fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.platform / "core.py").write_bytes(b"print('old')\n")
        (self.platform / "other.py").write_bytes(b"print('unrelated')\n")
        self.first = self.commit()
        (self.platform / "core.py").write_bytes(b"#!/usr/bin/env python3\nprint('new')\n")
        (self.platform / "other.py").write_bytes(b"print('unwanted rollforward')\n")
        self.second = self.commit()
        # Neither current HEAD nor dirty working-tree bytes are the source contract.
        (self.platform / "core.py").write_bytes(b"uncommitted bytes must never be vendored\n")
        self.manifest = {
            "monorepo": "szl-holdings/platform", "pin": self.first,
            "files": {
                "core.py": {"source": "core.py", "header": True, "revision": self.second},
                "other.py": {"source": "other.py", "header": True},
            },
        }
        self.save()

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.platform), *args], check=True,
            capture_output=True, timeout=30).stdout.decode().strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def save(self):
        (self.consumer / "vendor.manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf-8")

    def cli(self, *args, expected=0):
        env = dict(os.environ, PLATFORM_DIR=str(self.platform), PYTHONIOENCODING="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", PROGRAM, *args], cwd=self.consumer, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_per_entry_and_default_pins_use_commit_bytes_and_canonical_headers(self):
        self.cli("sync")
        core = (self.consumer / "core.py").read_text(encoding="utf-8")
        other = (self.consumer / "other.py").read_text(encoding="utf-8")
        self.assertTrue(core.startswith("#!/usr/bin/env python3\n# VENDORED FROM "))
        self.assertIn("@" + self.second + " — core.py", core)
        self.assertTrue(core.endswith("print('new')\n"))
        self.assertIn("@" + self.first + " — other.py", other)
        self.assertTrue(other.endswith("print('unrelated')\n"))
        self.cli("check", "--strict-headers")

    def test_target_sync_preserves_unrelated_bytes_and_manifest(self):
        other = self.consumer / "other.py"
        other.write_bytes(b"preserve this entry exactly\n")
        before = (self.consumer / "vendor.manifest.json").read_bytes()
        self.cli("sync", "--only", "core.py")
        self.assertEqual(other.read_bytes(), b"preserve this entry exactly\n")
        self.assertEqual((self.consumer / "vendor.manifest.json").read_bytes(), before)
        self.cli("check", "--strict-headers", expected=1)

    def test_repeated_selectors_sync_all_selected_entries(self):
        self.cli("sync", "--only", "core.py", "--only", "other.py", "--only", "core.py")
        self.cli("check", "--strict-headers")

    def test_check_cannot_be_narrowed_and_unknown_arguments_fail(self):
        self.cli("check", "--only", "core.py", expected=2)
        self.cli("sync", "--only", "missing.py", expected=2)
        self.cli("sync", "--skip-validation", expected=2)
        self.cli("check", "main", expected=2)
        self.assertFalse((self.consumer / "core.py").exists())

    def test_invalid_unselected_revision_is_rejected_before_any_write(self):
        for revision in ("main", "a" * 39, "A" * 40, None, 123):
            with self.subTest(revision=revision):
                self.manifest["files"]["other.py"]["revision"] = revision
                self.save()
                self.cli("sync", "--only", "core.py", expected=2)
                self.assertFalse((self.consumer / "core.py").exists())

    def test_default_pin_must_remain_immutable_with_overrides(self):
        self.manifest["pin"] = "main"
        self.save()
        self.cli("sync", "--only", "core.py", expected=2)
        self.assertFalse((self.consumer / "core.py").exists())

    def test_missing_commit_never_falls_back_to_worktree_or_network(self):
        self.manifest["files"]["core.py"]["revision"] = "0" * 40
        self.save()
        self.cli("sync", "--only", "core.py", expected=1)
        self.assertFalse((self.consumer / "core.py").exists())

    def test_missing_blob_never_falls_back_to_worktree(self):
        (self.platform / "untracked.py").write_bytes(b"working tree only\n")
        self.manifest["files"]["core.py"]["source"] = "untracked.py"
        self.save()
        self.cli("sync", "--only", "core.py", expected=1)
        self.assertFalse((self.consumer / "core.py").exists())

    def test_replacement_refs_cannot_substitute_declared_commit_bytes(self):
        self.git("replace", self.second, self.first)
        self.assertEqual(self.git("show", self.second + ":core.py"), "print('old')")
        self.cli("sync", "--only", "core.py")
        core = (self.consumer / "core.py").read_text(encoding="utf-8")
        self.assertIn("@" + self.second + " — core.py", core)
        self.assertTrue(core.endswith("print('new')\n"))
        self.assertNotIn("print('old')", core)

    def test_partial_clone_missing_blob_never_triggers_lazy_fetch(self):
        self.git("config", "uploadpack.allowFilter", "true")
        filtered = self.root / "filtered-platform"
        clone = subprocess.run(
            ["git", "clone", "--quiet", "--filter=blob:none", "--no-checkout", "--no-local",
             str(self.platform), str(filtered)], capture_output=True, text=True, timeout=30)
        self.assertEqual(clone.returncode, 0, clone.stderr)
        self.assertNotIn("filtering not recognized", clone.stderr)
        self.platform = filtered

        def blob_is_local():
            return subprocess.run(
                ["git", "--no-replace-objects", "-C", str(filtered), "cat-file", "-e",
                 self.second + ":core.py"], capture_output=True, timeout=30,
                env=dict(os.environ, GIT_NO_LAZY_FETCH="1")).returncode == 0

        self.assertFalse(blob_is_local())
        # The remote fixture is available and could supply the blob. The local
        # immutable lookup must refuse instead of silently contacting that remote.
        self.cli("sync", "--only", "core.py", expected=1)
        self.assertFalse(blob_is_local())
        self.assertFalse((self.consumer / "core.py").exists())

    def test_invalid_paths_and_header_type_fail_before_writes(self):
        for field, value in (("source", "../core.py"), ("source", "/core.py"),
                             ("source", "C:\\core.py"), ("header", "true")):
            with self.subTest(field=field, value=value):
                original = dict(self.manifest["files"]["other.py"])
                self.manifest["files"]["other.py"][field] = value
                self.save()
                self.cli("sync", "--only", "core.py", expected=2)
                self.assertFalse((self.consumer / "core.py").exists())
                self.manifest["files"]["other.py"] = original

    def test_strict_headers_still_reject_missing_and_malformed_headers(self):
        self.cli("sync")
        core = self.consumer / "core.py"
        core.write_bytes(b"#!/usr/bin/env python3\nprint('new')\n")
        self.cli("check")
        self.cli("check", "--strict-headers", expected=1)
        self.cli("sync", "--only", "core.py")
        core.write_bytes(core.read_bytes().replace(b"DO NOT EDIT HERE.", b"DO EDIT HERE."))
        self.cli("check", expected=1)



class VendorFetchTransportContract(unittest.TestCase):
    """Exercise the actual embedded fetch function without network or delays."""

    @classmethod
    def setUpClass(cls):
        tree = ast.parse(PROGRAM)
        nodes = [
            node for node in tree.body
            if isinstance(node, (ast.Import, ast.ImportFrom))
            or isinstance(node, ast.FunctionDef) and node.name == "fetch_source"
        ]
        namespace = {"MONO": "szl-holdings/platform"}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "<vendor-fetch>", "exec"),
             namespace)
        cls.fetch_source = staticmethod(namespace["fetch_source"])

    def setUp(self):
        self.pin = "a" * 40
        self.path = "folder/pinned file.py"
        self.url = (
            "https://raw.githubusercontent.com/szl-holdings/platform/"
            + self.pin + "/folder/pinned%20file.py"
        )
        self.environment = mock.patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.open_patch = mock.patch("urllib.request.urlopen")
        self.urlopen = self.open_patch.start()
        self.addCleanup(self.open_patch.stop)
        self.sleep_patch = mock.patch("time.sleep")
        self.sleep = self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)

    def http_error(self, code):
        body = io.BytesIO(b"unavailable response, not source bytes")
        error = urllib.error.HTTPError(self.url, code, "fixture", {}, body)
        return error, body

    def assert_requests(self, count):
        self.assertEqual(self.urlopen.call_count, count)
        for call in self.urlopen.call_args_list:
            self.assertEqual(call.args[0].full_url, self.url)
            self.assertEqual(call.kwargs["timeout"], 60)

    def test_success_returns_exact_bytes_without_retry(self):
        source = b"\x00immutable bytes\n"
        response = io.BytesIO(source)
        self.urlopen.return_value = response
        self.assertEqual(self.fetch_source(self.path, self.pin), source)
        self.assert_requests(1)
        self.sleep.assert_not_called()
        self.assertTrue(response.closed)

    def test_each_transient_http_status_recovers_and_closes_error(self):
        for code in (429, 500, 502, 503, 504):
            with self.subTest(code=code):
                self.urlopen.reset_mock()
                self.sleep.reset_mock()
                error, body = self.http_error(code)
                response = io.BytesIO(b"exact source\n")
                self.urlopen.side_effect = [error, response]

                def after_close(delay):
                    self.assertTrue(body.closed)

                self.sleep.side_effect = after_close
                self.assertEqual(self.fetch_source(self.path, self.pin), b"exact source\n")
                self.assert_requests(2)
                self.sleep.assert_called_once_with(1)
                self.assertTrue(response.closed)

    def test_third_attempt_uses_same_url_and_bounded_delays(self):
        first, first_body = self.http_error(503)
        second, second_body = self.http_error(429)
        self.urlopen.side_effect = [first, second, io.BytesIO(b"third attempt\n")]
        self.assertEqual(self.fetch_source(self.path, self.pin), b"third attempt\n")
        self.assert_requests(3)
        self.assertEqual(self.sleep.call_args_list, [mock.call(1), mock.call(2)])
        self.assertTrue(first_body.closed)
        self.assertTrue(second_body.closed)

    def test_exhaustion_raises_final_error_after_exactly_three_attempts(self):
        errors_and_bodies = [self.http_error(503) for _ in range(3)]
        self.urlopen.side_effect = [error for error, _ in errors_and_bodies]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.fetch_source(self.path, self.pin)
        self.assertIs(caught.exception, errors_and_bodies[-1][0])
        self.assert_requests(3)
        self.assertEqual(self.sleep.call_args_list, [mock.call(1), mock.call(2)])
        self.assertTrue(all(body.closed for _, body in errors_and_bodies))

    def test_permanent_http_errors_fail_without_retry(self):
        for code in (400, 401, 403, 404, 410, 418, 501):
            with self.subTest(code=code):
                self.urlopen.reset_mock()
                self.sleep.reset_mock()
                error, body = self.http_error(code)
                self.urlopen.side_effect = error
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.fetch_source(self.path, self.pin)
                self.assertIs(caught.exception, error)
                self.assert_requests(1)
                self.sleep.assert_not_called()
                self.assertTrue(body.closed)

    def test_tls_and_other_transport_errors_fail_without_retry(self):
        errors = [
            urllib.error.URLError(ssl.SSLCertVerificationError("fixture certificate")),
            urllib.error.URLError("fixture connection failure"),
            TimeoutError("fixture timeout"),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.urlopen.reset_mock()
                self.sleep.reset_mock()
                self.urlopen.side_effect = error
                with self.assertRaises(type(error)) as caught:
                    self.fetch_source(self.path, self.pin)
                self.assertIs(caught.exception, error)
                self.assert_requests(1)
                self.sleep.assert_not_called()

    def test_incomplete_response_cannot_be_accepted_or_retried(self):
        error = http.client.IncompleteRead(b"partial", 20)
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = error
        self.urlopen.return_value = response
        with self.assertRaises(http.client.IncompleteRead) as caught:
            self.fetch_source(self.path, self.pin)
        self.assertIs(caught.exception, error)
        self.assert_requests(1)
        self.sleep.assert_not_called()
        response.__exit__.assert_called_once()

    def test_local_git_failure_never_retries_or_uses_network(self):
        error = subprocess.CalledProcessError(128, ["git"])
        with mock.patch.dict(os.environ, {"PLATFORM_DIR": "/fixture/platform"}):
            with mock.patch("subprocess.run", side_effect=error) as git:
                with self.assertRaises(subprocess.CalledProcessError) as caught:
                    self.fetch_source(self.path, self.pin)
        self.assertIs(caught.exception, error)
        git.assert_called_once()
        self.assertIn("--no-replace-objects", git.call_args.args[0])
        self.assertEqual(git.call_args.kwargs["env"]["GIT_NO_LAZY_FETCH"], "1")
        self.urlopen.assert_not_called()
        self.sleep.assert_not_called()

if __name__ == "__main__":
    unittest.main()
