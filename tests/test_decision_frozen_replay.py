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


class FrozenReplayRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        try:
            from starlette.applications import Starlette
        except ModuleNotFoundError as exc:
            if exc.name != "starlette":
                raise
            self.skipTest("Starlette is needed for route tests")
        self.app = Starlette()
        surface.register(self.app, ns="a11oy")

    async def post(self, query, payload):
        messages = []

        async def receive():
            return {"type": "http.request", "body": json.dumps(payload).encode()}

        async def send(message):
            messages.append(message)

        await self.app({
            "type": "http", "http_version": "1.1", "scheme": "http",
            "method": "POST", "path": "/api/a11oy/v1/decision/vessels/replay",
            "query_string": query, "headers": [],
        }, receive, send)
        return messages[0]["status"], json.loads(messages[1]["body"])

    async def test_duplicate_id_rejected_before_loading_kernel(self):
        with patch.object(surface, "_load_kernel", side_effect=FileNotFoundError) as loader:
            status, _ = await self.post(b"eval_id=first&eval_id=second", {})
            self.assertEqual(status, 400)
            loader.assert_not_called()

    async def test_missing_kernel_returns_redacted_503(self):
        path = surface.VERTICALS_DIR / "vessels/evals/VESSELS-E-ABSTAIN.json"
        case = json.loads(path.read_text(encoding="utf-8"))
        payload = {"input": case["payload"], "receipt": {}}
        with patch.object(surface, "load_vertical", return_value={"cases": [case]}):
            for error in (FileNotFoundError("private path"), ImportError("private module")):
                with self.subTest(error=type(error).__name__):
                    with patch.object(surface, "_load_kernel", side_effect=error):
                        response = await self.post(b"eval_id=VESSELS-E-ABSTAIN", payload)
                        self.assertEqual(response, (503, {"error": "frozen replay unavailable"}))
