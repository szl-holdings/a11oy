# SPDX-License-Identifier: Apache-2.0
"""Exercise the actual sample kernel without network or provider credentials."""
import json
import unittest
from unittest.mock import patch

import a11oy_decision_integrity as surface


class FrozenReplayTests(unittest.TestCase):
    def setUp(self):
        path = surface.VERTICALS_DIR / "vessels/evals/VESSELS-E-ABSTAIN.json"
        self.case = json.loads(path.read_text(encoding="utf-8"))
        self.seed = self.case["payload"]
        self.kernel = surface._load_kernel()
        self.receipt = self.kernel.evaluate(self.seed)["receipt"]

    def replay(self, desk="vessels", key="VESSELS-E-ABSTAIN", **changes):
        envelope = {"input": self.seed, "receipt": self.receipt, **changes}
        with patch.object(surface, "load_vertical", return_value={"cases": [self.case]}):
            return surface.replay_frozen_case(desk, key, envelope)

    def test_abstention_and_browser_number_roundtrip(self):
        self.assertEqual(self.receipt["state"], "ABSTAINED")
        result = self.replay(input={**self.seed, "used_fuel": 2.0})
        self.assertTrue(result["matches"])
        self.assertEqual(result["computed"], self.receipt["digest"])
        self.assertEqual(result["formula_authority"], "NONE")

    def test_rejects_wrong_case_and_desk(self):
        self.assertFalse(self.replay(key="missing")["matches"])
        self.assertFalse(self.replay(desk="terra")["matches"])
        self.assertFalse(self.replay(desk="../")["matches"])

    def test_input_binding(self):
        for change in ({"prior_approval": 0}, {"evidence": []}, {"case_id": "other"}):
            self.assertFalse(self.replay(input={**self.seed, **change})["matches"])

    def test_self_consistency_is_insufficient(self):
        other = self.kernel.evaluate({**self.seed, "case_id": "other"})["receipt"]
        self.assertTrue(self.kernel.replay_receipt(other)["hold"])
        for bad in (other, {}, None, {**self.receipt, "digest": "0" * 64}):
            self.assertFalse(self.replay(receipt=bad)["matches"])
