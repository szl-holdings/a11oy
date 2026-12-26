from datetime import date
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


WORKFLOW = Path(".github/workflows/trivy.yml")
IGNORE_CONFIG = Path(".github/grype-gate-ignore.yaml")
IGNORE_REVIEW_BY = re.compile(r"^#\s*review-by:\s*(\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE)


def _grype_gate_block() -> str:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("- name: Scan with Grype (fail build on HIGH/CRITICAL)")
    end = workflow.index("- name: Upload Grype SARIF", start)
    return workflow[start:end]


class GrypeGateContractTests(unittest.TestCase):
    def test_grype_gate_cannot_swallow_scanner_failure(self) -> None:
        block = _grype_gate_block()
        self.assertNotIn("continue-on-error", block)

    def test_grype_gate_fails_on_high_and_critical_findings(self) -> None:
        block = _grype_gate_block()
        self.assertIn("fail-build: true", block)
        self.assertIn("severity-cutoff: high", block)

    def test_grype_gate_uses_supported_db_and_sarif_inputs(self) -> None:
        block = _grype_gate_block()
        self.assertNotIn("update-db:", block)
        self.assertIn("cache-db: true", block)
        self.assertIn("output-file: grype-results.sarif", block)
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("sarif_file: grype-results.sarif", workflow)

    def test_grype_action_is_pinned_to_an_immutable_revision(self) -> None:
        block = _grype_gate_block()
        action_line = next(
            line for line in block.splitlines() if "uses: anchore/scan-action@" in line
        )
        revision = action_line.split("@", 1)[1].split()[0]
        self.assertEqual(len(revision), 40)
        self.assertTrue(all(character in "0123456789abcdef" for character in revision))


class GrypeGateAllowlistContractTests(unittest.TestCase):
    """The gate allowlist must stay evidence-linked, package-scoped, and self-expiring."""

    def test_gate_loads_the_allowlist_config(self) -> None:
        block = _grype_gate_block()
        self.assertIn("config: .github/grype-gate-ignore.yaml", block)

    def _ignore_body(self) -> str:
        raw = IGNORE_CONFIG.read_text(encoding="utf-8")
        self.assertIn("\nignore:", raw, "allowlist config missing an ignore section")
        return raw.split("\nignore:", 1)[1]

    def _entries(self) -> list:
        body_lines = [
            line
            for line in self._ignore_body().splitlines()
            if not line.lstrip().startswith("#")
        ]
        body = "\n".join(body_lines)
        return [
            chunk for chunk in body.split("  - vulnerability:") if chunk.strip()
        ]

    def test_allowlist_entries_are_package_scoped_with_reasons(self) -> None:
        entries = self._entries()
        self.assertGreaterEqual(len(entries), 1, "allowlist unexpectedly empty")
        for entry in entries:
            self.assertRegex(
                entry,
                r"(?m)^      name:\s*\S+",
                "entry is not package-scoped: " + entry[:80],
            )
            self.assertRegex(
                entry,
                r"(?m)^    reason:\s*\S+",
                "entry lacks an evidence reason: " + entry[:80],
            )

    def test_allowlist_review_window_has_not_elapsed(self) -> None:
        match = IGNORE_REVIEW_BY.search(IGNORE_CONFIG.read_text(encoding="utf-8"))
        self.assertIsNotNone(
            match, "allowlist config missing a '# review-by: YYYY-MM-DD' window"
        )
        review_by = date.fromisoformat(match.group(1))
        self.assertGreaterEqual(
            review_by,
            date.today(),
            "allowlist review window elapsed: re-review or remove the ignores",
        )


class RetiredTrainingBoxTests(unittest.TestCase):
    def test_no_installable_legacy_dependencies_or_transformers_waiver(self) -> None:
        root = Path(__file__).resolve().parents[1]
        raw = (root / "training/box/requirements-box.txt").read_text(encoding="utf-8")
        self.assertIn("RETIRED", raw)
        self.assertIn("482f2f08660903fe1f11d5d0783ff986dccd4182", raw)
        self.assertFalse([line for line in raw.splitlines()
                          if line.strip() and not line.lstrip().startswith("#")])
        ignore = (root / IGNORE_CONFIG).read_text(encoding="utf-8")
        self.assertNotRegex(ignore, r"(?m)^\s*-\s*vulnerability:\s*GHSA-p9cj-vqc4-6qf6\s*$")

    def test_all_legacy_cli_modes_refuse_before_gpu_import_or_output(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for script in ("train_sft.py", "train_orpo.py", "export_gguf.py"):
            for flags in ([], ["--help"], ["--eval-only"], ["--modelfile-only"]):
                with self.subTest(script=script, flags=flags), tempfile.TemporaryDirectory() as cwd:
                    result = subprocess.run(
                        [sys.executable, "-I", "-S", "-B",
                         str(root / "training/box" / script), *flags],
                        cwd=cwd, text=True, capture_output=True, timeout=10,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("LEGACY_BOX_RETIRED", result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(list(Path(cwd).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
