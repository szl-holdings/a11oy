"""Regression guard for the Scorecard Token-Permissions class of findings.

Every workflow must declare an explicit top-level ``permissions:`` block so the
GITHUB_TOKEN defaults to least privilege. Jobs may still declare the write
scopes they genuinely need at job level (merge automation, release publishing,
workflow dispatch); this contract pins only the top-level default.

Regression context: Scorecard code-scanning alert #1655 flagged
``release-sign.yml`` with "no topLevel permission defined" — the only workflow
in the repository without one (verified across all 265 workflow files).
"""
from __future__ import annotations

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


class WorkflowTopLevelPermissionsTests(unittest.TestCase):
    def test_every_workflow_declares_top_level_permissions(self):
        paths = sorted(WORKFLOWS.glob("*.yml"))
        self.assertTrue(paths, "workflow directory must not be empty")
        missing = []
        for path in paths:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or "permissions" not in doc:
                missing.append(path.name)
        self.assertEqual(
            missing,
            [],
            f"workflows without a top-level permissions block: {missing}",
        )

    def test_release_sign_keeps_read_all_default_and_required_job_writes(self):
        doc = yaml.safe_load((WORKFLOWS / "release-sign.yml").read_text(encoding="utf-8"))
        self.assertEqual(doc["permissions"], "read-all")
        job_permissions = doc["jobs"]["release"]["permissions"]
        self.assertEqual(job_permissions.get("contents"), "write")
        self.assertEqual(job_permissions.get("id-token"), "write")


if __name__ == "__main__":
    unittest.main(verbosity=2)
