# SPDX-License-Identifier: Apache-2.0
"""Regression guard: the atelier republish source must be a pinned commit.

CWE-494 (Download of Code Without Integrity Check): atelier-hub-publish.yml
republishes the contents of the szl-holdings/szl-atelier checkout to the
governed HF Space under the org token. Checking out a moving ref (default
branch) means every dispatch publishes whatever that branch holds at that
moment — a compromise of or push to szl-atelier would flow straight into
the HF estate. The checkout must pin a full 40-hex commit SHA; bumping the
pin is a deliberate, reviewed change.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "atelier-hub-publish.yml"

FULL_SHA = re.compile(r"^\s{10}ref: ([0-9a-f]{40})\s*$", re.MULTILINE)


class AtelierSourceIsPinned(unittest.TestCase):
    def test_szl_atelier_checkout_pins_a_full_commit_sha(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        block = text.split("repository: szl-holdings/szl-atelier", 1)[1]
        head = block.split("- name:", 1)[0]
        pins = FULL_SHA.findall(head)
        self.assertEqual(
            1, len(pins),
            "the szl-atelier checkout must pin exactly one full 40-hex commit "
            "SHA (CWE-494: a moving ref republishes unreviewed upstream "
            "content to the governed HF Space under the org token)",
        )

    def test_untrusted_checkout_step_has_no_persisted_credentials(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        block = text.split("repository: szl-holdings/szl-atelier", 1)[1]
        head = block.split("- name:", 1)[0]
        self.assertIn("persist-credentials: false", head)


if __name__ == "__main__":
    unittest.main(verbosity=2)
