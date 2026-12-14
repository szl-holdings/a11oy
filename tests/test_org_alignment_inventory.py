"""Offline regressions for the visibility inventory and shrink-only baseline."""
import json
import os
import re
import subprocess
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
M = runpy.run_path(str(ROOT / "tools/audit_org_alignment.py"))
POLICY = json.loads((ROOT / "ops/org_alignment_policy.json").read_text(encoding="utf-8"))


def hf(name, private=False, surface="hf:model"):
    return {"surface": surface, "name": "SZLHOLDINGS/" + name, "private": private}


class InventoryTests(unittest.TestCase):
    def test_visibility_is_not_guessed(self):
        for bad in (None, 0, "false"):
            with self.assertRaises(ValueError):
                M["validate_rows"]([hf("fixture", bad)])


    def test_raw_hub_listing_requires_boolean(self):
        class Response:
            status_code = 200
            headers = {}
            def __init__(self, rows):
                self.rows = rows
            def json(self):
                return self.rows
        parse = M["parse_hub_listing"]
        good = [{"id": "SZLHOLDINGS/fixture", "private": False}]
        self.assertEqual(parse(Response(good), "models", authenticated=True), good)
        for value in ("false", 0, None, "true"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse(Response([{"id": "SZLHOLDINGS/fixture", "private": value}]),
                      "models", authenticated=True)
        with self.assertRaises(ValueError):
            parse(Response([{"id": "SZLHOLDINGS/fixture"}]), "models", authenticated=True)
        with self.assertRaises(ValueError):
            parse(Response({"error": "fixture"}), "models", authenticated=False)
        page = Response(good)
        page.headers = {"Link": '<https://example.invalid/page2>; rel="next"'}
        with self.assertRaises(ValueError):
            parse(page, "models", authenticated=True)

    def test_public_evidence_policy_records_license_requirement(self):
        tier = POLICY["surfaces"]["hf"]["tiers"]["public_evidence"]
        self.assertIn("license", tier["requirements"])
        self.assertIn("receipt", tier["requirements"])

    def test_duplicates_and_foreign_owner_refused(self):
        with self.assertRaises(ValueError):
            M["validate_rows"]([hf("fixture"), hf("FIXTURE")])
        with self.assertRaises(ValueError):
            M["validate_rows"]([{"surface":"hf:model","name":"another/fixture","private":False}])

    def test_partial_live_scope_refused(self):
        with self.assertRaises(ValueError):
            M["validate_rows"]([hf("fixture")], M["HF_SURFACES"])

    def test_new_public_not_inherited(self):
        report = M["audit"]([hf("synthetic-new-fixture")], POLICY, {})
        self.assertEqual(report["exposed_but_unclaimed"], 1)

    def test_explicit_private_cannot_be_grandfathered(self):
        rules = {"schema":"fixture", "surfaces":{"hf":{"default_tier":"private","tiers":{"public":{"match":["^released$"]},"private":{"match":["^candidate$"]}}}}}
        row = hf("candidate")
        baseline = {M["identity"](row["surface"],row["name"]): row}
        self.assertEqual(M["audit"]([row],rules,baseline)["exposed_but_unclaimed"],1)

    def test_baseline_only_shrinks_and_keeps_unobserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.txt"
            path.write_text("# fixture\nhf:model|SZLHOLDINGS/old\nhf:model|SZLHOLDINGS/unobserved\n", encoding="utf-8")
            rows = [hf("old",True),hf("new"),hf("data",True,"hf:dataset"),hf("space",True,"hf:space")]
            self.assertEqual(M["write_baseline"](rows,path),1)
            self.assertEqual(set(M["load_baseline"](path)),{"hf:model|szlholdings/unobserved"})
            before = path.read_bytes()
            self.assertEqual(M["write_baseline"](rows,path),1)
            self.assertEqual(path.read_bytes(),before)

    def test_repository_baseline_parses(self):
        M["load_baseline"](ROOT / "ops/hf_published_baseline.txt")

    def test_direct_expansion_is_rejected(self):
        with self.assertRaises(ValueError):
            M["require_subset"]({"old": {}}, {"old": {}, "new": {}})
        M["require_subset"]({"old": {}, "other": {}}, {"old": {}})

    @unittest.skipUnless(os.environ.get("ALIGNMENT_BASE_SHA"), "PR base comparison is CI-only")
    def test_pr_does_not_expand_existing_baseline(self):
        base = os.environ["ALIGNMENT_BASE_SHA"]
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            self.fail("invalid base commit")
        rel = "ops/hf_published_baseline.txt"
        base_root = Path(os.environ.get("ALIGNMENT_BASE_REPO", str(ROOT)))
        actual = subprocess.check_output(
            ["git", "-C", str(base_root), "rev-parse", "HEAD"], text=True
        ).strip()
        self.assertEqual(actual, base, "checked-out base must match the event's exact SHA")
        entry = subprocess.check_output(["git", "-C", str(base_root), "ls-tree", base, "--", rel])
        if not entry:
            # The initial baseline requires normal PR review; subsequent PRs may only shrink.
            return
        original = subprocess.check_output(["git", "-C", str(base_root), "show", f"{base}:{rel}"])
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "baseline.txt"
            previous.write_bytes(original)
            M["require_subset"](M["load_baseline"](previous),
                                M["load_baseline"](ROOT / rel))

    def test_baseline_missing_or_duplicate_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.txt"
            with self.assertRaises(SystemExit):
                M["load_baseline"](path)
            path.write_text("hf:model|SZLHOLDINGS/x\nhf:model|SZLHOLDINGS/X\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                M["load_baseline"](path)


if __name__ == "__main__":
    unittest.main()
