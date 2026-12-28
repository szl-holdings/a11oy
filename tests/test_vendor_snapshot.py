"""Offline validation against a real, filtered Git upload-pack server."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_vendor_snapshot as snapshot  # noqa: E402
sys.path.pop(0)


class VendorSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.consumer = Path(temp.name) / "consumer"
        self.remote = Path(temp.name) / "upstream"
        self.remote.mkdir()
        (self.consumer / "scripts").mkdir(parents=True)
        shutil.copyfile(ROOT / "scripts/sync_from_monorepo.sh",
                        self.consumer / "scripts/sync_from_monorepo.sh")
        self.git("init", "--quiet")
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        (self.remote / "unused.txt").write_text("unneeded\n")
        self.first = self.commit("before")
        self.second = self.commit("after")
        for name, body in (("one.txt", "before"), ("two.txt", "after")):
            (self.consumer / name).write_text(body)
        self.manifest = {
            "monorepo": "szl-holdings/platform", "pin": self.first,
            "files": {"one.txt": {"source": "path with spaces.txt"},
                      "two.txt": {"source": "path with spaces.txt", "revision": self.second}},
        }
        self.save()
        remote = mock.patch.object(snapshot, "REMOTE", self.remote.as_uri())
        remote.start()
        self.addCleanup(remote.stop)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.remote), *args]).decode().strip()

    def commit(self, text):
        (self.remote / "path with spaces.txt").write_text(text)
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", text)
        return self.git("rev-parse", "HEAD")

    def save(self):
        (self.consumer / "vendor.manifest.json").write_text(json.dumps(self.manifest))

    def test_only_two_fetches_and_no_unrelated_blob(self):
        with tempfile.TemporaryDirectory() as repo, mock.patch.object(
                snapshot, "fetch", wraps=snapshot.fetch) as fetch:
            snapshot.populate(repo, snapshot.sources(self.manifest))
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(snapshot.git(repo, "show", self.first + ":path with spaces.txt"), b"before")
            self.assertEqual(snapshot.git(repo, "show", self.second + ":path with spaces.txt"), b"after")
            with self.assertRaises(subprocess.CalledProcessError):
                snapshot.git(repo, "cat-file", "-e", self.first + ":unused.txt")

    def test_original_strict_check_accepts_both_pins_and_rejects_drift(self):
        self.assertEqual(snapshot.check(self.consumer), 0)
        (self.consumer / "two.txt").write_text("wrong")
        self.assertEqual(snapshot.check(self.consumer), 1)

    def test_missing_header_still_fails(self):
        self.manifest["files"]["one.txt"]["header"] = True
        self.save()
        self.assertEqual(snapshot.check(self.consumer), 1)

    def test_missing_source_prevents_verification(self):
        self.manifest["files"]["one.txt"]["source"] = "gone"
        self.save()
        with self.assertRaisesRegex(ValueError, "incomplete source"):
            snapshot.check(self.consumer)

    def test_invalid_input_fails_before_fetch(self):
        for field, value in (("revision", "main"), ("source", "../outside"), ("source", "")):
            with self.subTest(field=field, value=value), mock.patch.object(snapshot, "fetch") as fetch:
                self.manifest["files"]["one.txt"] = {"source": "source", field: value}
                self.save()
                with self.assertRaises(ValueError):
                    snapshot.check(self.consumer)
                fetch.assert_not_called()

    def test_unapproved_remote_rejected(self):
        self.manifest["monorepo"] = "different/source"
        with self.assertRaises(ValueError):
            snapshot.sources(self.manifest)

    def test_retry_reuses_exact_object_set(self):
        error = subprocess.CalledProcessError(128, "git", stderr=b"HTTP 503 curl 22")
        with mock.patch.object(snapshot, "git", side_effect=[error, error, b""]) as git, \
                mock.patch.object(snapshot.time, "sleep") as sleep:
            snapshot.fetch("repo", {self.first})
            self.assertEqual(git.call_args_list, [git.call_args] * 3)
            self.assertEqual(sleep.call_args_list, [mock.call(1), mock.call(2)])

    def test_exhaustion_and_permanent_failures(self):
        for message, attempts in ((b"returned error: 429", 3), (b"HTTP 403", 1),
                                  (b"bad object", 1), (b"TLS error", 1)):
            error = subprocess.CalledProcessError(128, "git", stderr=message)
            with self.subTest(message=message), mock.patch.object(snapshot, "git", side_effect=error) as git, \
                    mock.patch.object(snapshot.time, "sleep"), self.assertRaises(subprocess.CalledProcessError):
                try:
                    snapshot.fetch("repo", {self.first})
                finally:
                    self.assertEqual(git.call_count, attempts)


if __name__ == "__main__":
    unittest.main()
