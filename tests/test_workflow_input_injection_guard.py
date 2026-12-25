# SPDX-License-Identifier: Apache-2.0
"""Regression guard: workflow_dispatch inputs must reach bash only via env.

CWE-78: interpolating ${{ inputs.* }} into a run: script lets a dispatch
caller break out of quoting and execute arbitrary bash inside a step
whose environment carries the repository's Hugging Face write tokens
(retire-vessels-space.yml --confirm/--dry_run, hf-corpus-repair.yml
--expect/apply/confirm). The estate convention (commit-lint.yml) is to
pass inputs through the step's env mapping and read them as shell
variables. These tests fail any direct interpolation inside run blocks
of the covered workflows.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

COVERED_WORKFLOWS = [
    ".github/workflows/retire-vessels-space.yml",
    ".github/workflows/hf-corpus-repair.yml",
]

# Matches ${{ inputs.<name> }} (and the legacy github.event.inputs form)
# appearing ANYWHERE inside a run: block's script body. Occurrences inside
# the step's env: mapping are safe and are stripped before scanning.
INTERPOLATION = re.compile(
    r"\$\{\{\s*(inputs|github\.event\.inputs)\.[A-Za-z0-9_.-]+\s*\}\}"
)


def run_block_violations(workflow_text: str) -> list[str]:
    """Return the interpolated lines found inside run: script bodies."""
    lines = workflow_text.splitlines()
    violations: list[str] = []
    i = 0
    while i < len(lines):
        run = re.match(
            r"^( *(?:- +)?)run:\s*(?:[|>][+-]?)?\s*(?:#.*)?$", lines[i]
        )
        if not run:
            i += 1
            continue
        indent = len(run.group(1))
        i += 1
        while i < len(lines):
            stripped = lines[i].strip()
            line_indent = len(lines[i]) - len(lines[i].lstrip())
            if not stripped or line_indent > indent:
                if INTERPOLATION.search(stripped):
                    violations.append(lines[i].strip())
                i += 1
                continue
            break
    return violations


class DispatchInputsReachBashOnlyViaEnv(unittest.TestCase):
    def test_detects_literal_and_folded_scripts_but_ignores_sibling_env(self) -> None:
        for marker in ("|", "|-", "|+", ">", ">-", ">+"):
            with self.subTest(marker=marker):
                script = "echo '${{ inputs.confirm }}'"
                legacy = "echo '${{ github.event.inputs.expect }}'"
                workflow = (
                    "steps:\n"
                    "  - name: Check dispatch arguments\n"
                    "    env:\n"
                    "      SAFE: ${{ inputs.confirm }}\n"
                    f"    run: {marker}\n"
                    f"      {script}\n"
                    f"  - run: {marker} # next step\n"
                    f"      {legacy}\n"
                    "    env:\n"
                    "      SAFE: ${{ inputs.expect }}\n"
                )
                self.assertEqual([script, legacy], run_block_violations(workflow))

    def test_covered_workflows_interpolate_no_inputs_into_run_bodies(self) -> None:
        for relpath in COVERED_WORKFLOWS:
            with self.subTest(workflow=relpath):
                text = (ROOT / relpath).read_text(encoding="utf-8")
                self.assertEqual(
                    [], run_block_violations(text),
                    f"{relpath}: dispatch inputs interpolated into a bash run "
                    "block (CWE-78); pass them through the step env instead",
                )

    def test_covered_workflows_still_wire_the_inputs_through_env(self) -> None:
        expected = {
            ".github/workflows/retire-vessels-space.yml":
                ("RETIRE_CONFIRM: ${{ inputs.confirm }}",
                 "RETIRE_DRY_RUN: ${{ inputs.dry_run }}"),
            ".github/workflows/hf-corpus-repair.yml":
                ("REPAIR_EXPECT: ${{ inputs.expect }}",
                 "REPAIR_APPLY: ${{ inputs.apply }}",
                 "REPAIR_CONFIRM: ${{ inputs.confirm }}"),
        }
        for relpath, wirings in expected.items():
            with self.subTest(workflow=relpath):
                text = (ROOT / relpath).read_text(encoding="utf-8")
                for wiring in wirings:
                    self.assertIn(wiring, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
