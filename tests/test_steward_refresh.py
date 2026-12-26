# SPDX-License-Identifier: Apache-2.0
"""Read-only mocked GitHub transport, real public projection validation."""
from datetime import timedelta
from pathlib import Path
import base64
import io
import json
import tempfile
import unittest
import zipfile

from scripts import prepare_steward_refresh as pr


class Refresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "out"
        self.rev = "a" * 40
        self.projection = json.loads((pr.ROOT / pr.SNAPSHOT).read_bytes())
        self.now = pr.stamp(self.projection["audit"]["observed_at"]) + timedelta(days=1)
        self.projection.update(state="CURRENT", projected_at=self.now.isoformat())
        self.projection["audit"]["observed_at"] = self.now.isoformat()
        self.projection["freshness"]["valid_until"] = (self.now + timedelta(hours=2)).isoformat()
        self.projection["source"]["revision"] = self.rev
        self.run = {
            "id": 44, "run_attempt": 2, "status": "completed", "conclusion": "success",
            "head_branch": "main", "head_sha": self.rev, "path": pr.WORKFLOW,
            "run_started_at": (self.now - timedelta(seconds=10)).isoformat(),
            "event": "workflow_dispatch",
            "repository": {"full_name": pr.PRODUCER, "id": 3},
            "head_repository": {"full_name": pr.PRODUCER},
        }
        self.art = {
            "name": "steward-public-44-2", "id": 22, "expired": False,
            "created_at": self.now.isoformat(),
            "workflow_run": {"id": 44, "head_sha": self.rev, "head_branch": "main",
                             "repository_id": 3, "head_repository_id": 3},
        }
        self.remote = (pr.ROOT / "steward_public.py").read_bytes()
        self.pack()

    def pack(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../do-not-export", "ignored")
            z.writestr("nested/steward-public.json", "ignored")
            z.writestr(pr.SNAPSHOT, json.dumps(self.projection))
        self.data = buf.getvalue()
        self.art.update(size_in_bytes=len(self.data), digest="sha256:" + pr.sha(self.data))

    def read(self, path):
        if path == "actions/artifacts/22/zip":
            return self.data
        return json.dumps({
            "actions/runs/44": self.run,
            "git/ref/heads/main": {"object": {"sha": self.rev}},
            "actions/runs/44/artifacts?name=steward-public-44-2": {
                "total_count": 1, "artifacts": [self.art]},
            "contents/steward_public.py?ref=" + self.rev: {
                "type": "file", "encoding": "base64",
                "content": base64.b64encode(self.remote).decode()},
        }[path]).encode()

    def prepare(self):
        return pr.prepare(44, self.dest, read=self.read, clock=self.now)

    def denied(self, code):
        with self.assertRaisesRegex(pr.Rejected, code):
            self.prepare()
        self.assertFalse(self.dest.exists())

    def test_public_pair_only(self):
        result = self.prepare()
        self.assertEqual({p.name for p in self.dest.iterdir()}, {pr.LOCK, pr.SNAPSHOT})
        self.assertFalse((self.dest.parent / "do-not-export").exists())
        self.assertFalse(result["production_ready"])
        self.assertFalse(result["published"])
        self.assertEqual(result["source"], self.rev)
        lock = json.loads((self.dest / pr.LOCK).read_bytes())
        self.assertEqual(lock["projection_sha256"], pr.sha((self.dest / pr.SNAPSHOT).read_bytes()))
        self.assertEqual(lock["revision"], self.rev)
        with self.assertRaisesRegex(pr.Rejected, "DESTINATION_EXISTS"):
            self.prepare()

    def test_replaying_already_shipped_projection_is_rejected(self):
        self.now -= timedelta(days=1)
        self.projection["audit"]["observed_at"] = self.now.isoformat()
        self.projection["projected_at"] = self.now.isoformat()
        self.projection["freshness"]["valid_until"] = (self.now + timedelta(hours=2)).isoformat()
        self.run["run_started_at"] = (self.now - timedelta(seconds=10)).isoformat()
        self.art["created_at"] = self.now.isoformat()
        self.pack()
        self.denied("NON_ADVANCING_AUDIT")

    def test_duplicate_projection_rejected(self):
        import warnings
        buf = io.BytesIO(self.data)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(buf, "a") as z:
                z.writestr(pr.SNAPSHOT, b"{}")
        self.data = buf.getvalue()
        self.art.update(size_in_bytes=len(self.data), digest="sha256:" + pr.sha(self.data))
        self.denied("SINGLE_PUBLIC_FILE_REQUIRED")

    def test_wrong_producer(self):
        self.run["head_repository"]["full_name"] = "fork/project"
        self.denied("PRODUCER_RUN_UNTRUSTED")

    def test_failed_workflow(self):
        self.run["conclusion"] = "failure"
        self.denied("PRODUCER_RUN_UNTRUSTED")

    def test_changed_reader(self):
        self.remote += b"\n"
        self.denied("PRODUCER_READER_CHANGED_REVIEW_REQUIRED")

    def test_wrong_attempt(self):
        self.art["name"] = "steward-public-44-1"
        self.denied("ARTIFACT_BINDING_INVALID")

    def test_archive_digest(self):
        self.art["digest"] = "sha256:" + "a" * 64
        self.denied("ARCHIVE_PIN_MISMATCH")

    def test_archive_size(self):
        self.art["size_in_bytes"] = pr.MAX_ARCHIVE + 1
        self.denied("ARTIFACT_BINDING_INVALID")

    def test_expiry(self):
        self.now += timedelta(hours=3)
        self.denied("PROJECTION_INVALID_OR_EXPIRED")

    def test_no_unknown_fields(self):
        self.projection["other"] = 123
        self.pack()
        self.denied("PROJECTION_INVALID_OR_EXPIRED")

    def test_no_private_or_claimed_production(self):
        for key, value in (("scope", "PRIVATE"), ("production_ready", True)):
            old = self.projection[key]
            self.projection[key] = value
            self.pack()
            self.denied("PROJECTION_INVALID_OR_EXPIRED")
            self.projection[key] = old

    def test_outside_run(self):
        self.run["run_started_at"] = (self.now + timedelta(seconds=15)).isoformat()
        self.denied("EVIDENCE_OUTSIDE_RUN")


if __name__ == "__main__":
    unittest.main()
