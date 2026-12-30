"""Network-free contract tests of the deployed script with synthetic API replies."""
from pathlib import Path
import textwrap
import unittest
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[1] / ".github/workflows/solo-main-checks.yml"


def read_workflow():
    return SOURCE.read_text(encoding="utf-8")


class SoloMainChecks(unittest.TestCase):
    def setUp(self):
        workflow = read_workflow()
        code = workflow.split("python3 -I -B - <<'PY'\n", 1)[1].rsplit("\n          PY", 1)[0]
        self.ctx = {"__name__": "synthetic"}
        exec(compile(textwrap.dedent(code), "solo-main-checks.yml", "exec"), self.ctx)
        self.ctx["api"] = Mock(side_effect=self.read)
        self.send = self.ctx["dispatch"] = Mock()
        repo = {"full_name": "szl-holdings/a11oy", "id": 1225834126}
        self.sha = "a" * 40
        self.event = {"repository": repo, "workflow_run": {
            "head_repository": dict(repo), "workflow_id": 432342093,
            "path": ".github/workflows/solo-green-merge.yml", "event": "push",
            "head_branch": "solo/test", "head_sha": "b" * 40, "conclusion": "success",
        }}
        self.pr = {"merged": True, "merge_commit_sha": self.sha,
                   "user": {"login": "stephenlutar2-hash"},
                   "merged_by": {"login": "github-actions[bot]"},
                   "head": {"repo": dict(repo), "ref": "solo/test", "sha": "b" * 40},
                   "base": {"repo": dict(repo), "ref": "main"}}
        self.links = [{"number": 7}]
        self.heads = [self.sha] * 3
        self.pages = {}

    def read(self, path):
        if path == "commits/" + self.sha + "/pulls?per_page=2":
            return self.links
        if path == "pulls/7":
            return self.pr
        if path == "git/ref/heads/main":
            return {"object": {"sha": self.heads.pop(0)}}
        self.assertIn("/runs?branch=main&head_sha=" + self.sha + "&per_page=1", path)
        return self.pages.get(path.split("/")[2], {"total_count": 0, "workflow_runs": []})

    def check(self):
        return self.ctx["reconcile"](self.event, self.sha)

    def test_only_three_fixed_checks(self):
        self.assertEqual(self.check(), "REQUESTS_CHECKED")
        self.assertEqual([c.args[0] for c in self.send.call_args_list],
                         ["sbom.yml", "trivy.yml", "gitleaks.yml"])

    def test_failed_or_pending_run_is_not_replayed(self):
        self.event["workflow_run"]["event"] = "pull_request"
        for name, outcome in (("gitleaks.yml", None), ("trivy.yml", "failure")):
            self.pages[name] = {"total_count": 1, "workflow_runs": [
                {"head_sha": self.sha, "head_branch": "main", "conclusion": outcome}]}
        self.check()
        self.send.assert_called_once_with("sbom.yml")

    def test_main_changes_between_requests(self):
        self.heads[1] = "c" * 40
        self.assertEqual(self.check(), "SUPERSEDED")
        self.send.assert_called_once_with("sbom.yml")

    def test_no_ambiguous_association(self):
        self.links.append({"number": 8})
        self.assertEqual(self.check(), "NO_UNIQUE_MERGE")
        self.send.assert_not_called()

    def test_refuse_unrelated_completion(self):
        for obj, key, bad in ((self.pr["head"], "sha", "d" * 40),
                              (self.pr["user"], "login", "other"),
                              (self.pr["merged_by"], "login", "other"),
                              (self.pr["base"], "ref", "release"),
                              (self.pr, "merged", False),
                              (self.pr, "merge_commit_sha", "e" * 40)):
            with self.subTest(key=key):
                original, obj[key] = obj[key], bad
                self.assertEqual(self.check(), "UNRELATED_COMPLETION")
                obj[key] = original
        self.send.assert_not_called()

    def test_no_untrusted_event(self):
        run = self.event["workflow_run"]
        for key, value in (("head_repository", {"full_name": "fork/repo"}),
                           ("head_branch", "ordinary"), ("workflow_id", 1),
                           ("event", "schedule"), ("conclusion", "failure")):
            original, run[key] = run[key], value
            self.assertEqual(self.check(), "INELIGIBLE")
            run[key] = original
        self.ctx["api"].assert_not_called()
        self.send.assert_not_called()

    def test_partial_or_unbound_inventory(self):
        for row in ([], [{"head_sha": "d" * 40, "head_branch": "main"}]):
            self.pages["sbom.yml"] = {"total_count": 1, "workflow_runs": row}
            with self.assertRaises(ValueError):
                self.check()
        self.send.assert_not_called()

    def test_no_checkout_or_branch_code(self):
        workflow = read_workflow()
        self.assertNotIn("uses:", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("permissions: {}", workflow)
        self.assertNotIn("${{", workflow.split("run: |", 1)[1])


if __name__ == "__main__":
    unittest.main()
