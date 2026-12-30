# SPDX-License-Identifier: Apache-2.0
"""Only explicit pre-publish supersession may omit the delivery probe."""
from contextlib import chdir
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import model_pretraining_publication as publication

ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = "a" * 40, "b" * 40


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.run_meta = {
            "name": "Sync and Relock Canonical Hugging Face Space",
            "path": ".github/workflows/hf-sync.yml", "id": 120, "run_attempt": 2,
            "head_branch": "main", "head_sha": OLD, "event": "workflow_run",
            "head_repository": {"full_name": "szl-holdings/a11oy"}, "conclusion": "success",
        }
        job = {
            "workflow_name": self.run_meta["name"], "head_branch": "main",
            "run_id": 120, "run_attempt": 2, "head_sha": OLD, "status": "completed",
        }
        self.page = {"total_count": 3, "jobs": [
            dict(job, name=publication.ADMISSION, conclusion="success",
                 steps=[{"name": publication.OWNERSHIP, "conclusion": "success"}]),
            dict(job, name=publication.PREFLIGHT, conclusion="success",
                 steps=[{"name": publication.NOTICE, "conclusion": "success"}]),
            dict(job, name=publication.DEPLOY, conclusion="skipped"),
        ]}

    def test_admission_and_preflight_supersession(self):
        with patch.object(subprocess, "run") as api:
            api.return_value.stdout = json.dumps(self.page)
            self.assertEqual(publication.classify(self.run_meta, NEW), "preflight")
            self.assertEqual(api.call_args.args[0], [
                "gh", "api", "repos/szl-holdings/a11oy/actions/runs/120/attempts/2/jobs?per_page=100"
            ])
            self.page["jobs"][1] = dict(self.page["jobs"][1], conclusion="skipped", steps=[])
            api.return_value.stdout = json.dumps(self.page)
            self.assertEqual(
                publication.classify(dict(self.run_meta, event="push"), NEW), "source-admission"
            )

    def test_no_exemption_for_current_source_manual_or_untrusted_context(self):
        with patch.object(subprocess, "run") as api:
            self.assertIsNone(publication.classify(self.run_meta, OLD))
            for change in ({"head_repository": {"full_name": "someone/else"}},
                           {"head_branch": "dev"}, {"event": "workflow_dispatch"},
                           {"event": "pull_request"}, {"head_sha": "short"},
                           {"conclusion": "failure"}, {"run_attempt": True},
                           {"id": "120"}, {"path": ".github/workflows/other.yml"}):
                with self.subTest(change=change):
                    self.assertIsNone(publication.classify(dict(self.run_meta, **change), NEW))
            api.assert_not_called()

    def test_attempt_integrity_and_deployment_evidence(self):
        for change in ({"run_id": 119}, {"run_attempt": 1}, {"head_sha": NEW},
                       {"head_branch": "next"}, {"workflow_name": "other"},
                       {"status": "queued"}, {"conclusion": "success"},
                       {"name": publication.DEPLOY + " / deploy"}):
            with self.subTest(change=change):
                page = deepcopy(self.page)
                page["jobs"][2].update(change)
                self.assertIsNone(publication.supersession(self.run_meta, page))
        for extra in (self.page["jobs"][2], dict(self.page["jobs"][2], name="other",
                      conclusion="success"), dict(self.page["jobs"][2], name=publication.DEPLOY + " / bind")):
            page = deepcopy(self.page)
            page["jobs"].append(extra)
            page["total_count"] += 1
            self.assertIsNone(publication.supersession(self.run_meta, page))
        self.assertIsNone(publication.supersession(self.run_meta, dict(self.page, total_count=4)))

    def test_unproven_ownership_keeps_live_verification(self):
        self.page["jobs"][0]["steps"] = []
        self.assertIsNone(publication.supersession(self.run_meta, self.page))

    def test_closed_window_is_not_supersession(self):
        self.page["jobs"][1]["steps"][0]["conclusion"] = "skipped"
        self.assertIsNone(publication.supersession(self.run_meta, self.page))

    def test_only_proven_supersession_emits_a_distinct_non_live_report(self):
        with TemporaryDirectory() as folder, chdir(folder), patch.dict(os.environ, {
            "GITHUB_EVENT_PATH": "event.json", "GITHUB_OUTPUT": "out", "SURFACE": "product"
        }), patch.object(subprocess, "check_output", return_value=NEW), \
                patch.object(subprocess, "run") as api:
            Path("event.json").write_text(json.dumps({"workflow_run": self.run_meta}))
            artifact = Path("artifacts/model-pretraining/live-product.json")
            api.side_effect = subprocess.TimeoutExpired(["gh"], 15)
            publication.main()
            self.assertFalse(Path("out").exists())
            api.side_effect = None
            api.return_value.stdout = "invalid"
            publication.main()
            self.assertFalse(artifact.exists())
            self.assertFalse(Path("out").exists())
            api.return_value.stdout = json.dumps(self.page)
            publication.main()
            self.assertEqual(Path("out").read_text(), "superseded=true\n")
            report = json.loads(artifact.read_text())
            self.assertEqual(report["state"], "SUPERSEDED_BEFORE_DEPLOY")
            self.assertFalse(report["liveChecked"])
            self.assertFalse(report["trainingAllowed"])

    def test_ancestry_first_and_no_token_on_live_probe(self):
        workflow = (ROOT / ".github/workflows/hf-tooling-product.yml").read_text()
        job = workflow.split("  published-model-readback:", 1)[1]
        self.assertLess(job.index("git merge-base --is-ancestor"), job.index("id: publication"))
        self.assertIn("if: github.event_name == 'workflow_run'", job)
        self.assertIn("if: steps.publication.outputs.superseded != 'true'", job)
        self.assertNotIn("GH_TOKEN", job.split("- name: Check served source", 1)[1])
        self.assertIn("surface: [canonical, product]", job)
        self.assertEqual(workflow.count("'scripts/model_pretraining_publication.py'"), 2)
