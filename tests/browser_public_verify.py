#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline browser regression. Run with Python Playwright and an installed browser."""

import json
import os
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://verify-fixture.invalid"
LOCAL = {ORIGIN + "/verify": ROOT / "web/verify-receipt.html"}
for asset in ("szl-flow.css", "szl-flow.js", "szl-holo-v2.css", "szl-holo-v2.js", "szl-spectral-v2.css"):
    LOCAL[ORIGIN + "/assets/" + asset] = ROOT / "console/assets" / asset


class VerifyBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        engine = os.environ.get("VERIFY_BROWSER", "chromium")
        cls.browser = getattr(pw, engine).launch(headless=True, timeout=90000)
        cls.addClassCleanup(cls.browser.close)
        print(engine, cls.browser.version, flush=True)

    def setUp(self):
        self.context = self.browser.new_context(reduced_motion="reduce", service_workers="block")
        self.addCleanup(self.context.close)
        self.unexpected, self.errors = [], []
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def route(self, route):
        request = route.request
        if request.method == "GET" and request.url in LOCAL:
            return route.fulfill(path=LOCAL[request.url])
        self.unexpected.append((request.method, request.url))
        return route.abort()

    def tearDown(self):
        self.assertEqual(self.unexpected, [])
        self.assertEqual(self.errors, [])

    def check_layout(self):
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        buttons = self.page.locator("main button:visible")
        for rect in buttons.evaluate_all("buttons => buttons.map(b => b.getBoundingClientRect().toJSON())"):
            self.assertGreaterEqual(rect["height"], 44)
            self.assertGreaterEqual(rect["x"], 0)
            self.assertLessEqual(rect["x"] + rect["width"], self.page.viewport_size["width"])

    def test_keyboard_comparison_and_isolation(self):
        page = self.page
        for width in (320, 375, 768, 1024, 1440):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 820})
                page.goto(ORIGIN + "/verify")
                self.check_layout()
                page.locator("#env").fill("personal input")
                page.locator("#rid").fill("only for runtime")
                page.get_by_role("button", name="Check sample offline").press("Enter")
                verdict = page.locator("#verdict")
                expect(verdict).to_have_text("PARTIAL")
                expect(verdict).to_be_focused()
                expect(page.locator("#sourceLabel")).to_contain_text("Sample")
                expect(page.locator("#resultScope")).to_contain_text("1 of 5")
                result = json.loads(page.locator("#raw").text_content())
                self.assertEqual(result["evidence"]["evidenceClass"], "SAMPLE")
                page.locator("#sampleDetails summary").press("Enter")
                expect(page.locator("#sampleData")).to_contain_text("szl-receipt-v1-test-only")
                self.check_layout()
                page.get_by_role("button", name="Change one byte and recheck").press("Enter")
                expect(verdict).to_have_text("FAIL")
                expect(page.locator("#resultScope")).to_contain_text("MISMATCH")
                page.get_by_role("button", name="Recheck original sample").press("Enter")
                expect(verdict).to_have_text("PARTIAL")
                page.get_by_role("button", name="Return to my receipt").press("Enter")
                expect(page.locator("#result")).to_be_hidden()
                expect(page.locator("#env")).to_be_focused()
                expect(page.locator("#env")).to_have_value("personal input")
                expect(page.locator("#rid")).to_have_value("only for runtime")
                print(f"keyboard, isolation and reflow passed at {width}px", flush=True)

    def test_without_webcrypto_no_result(self):
        self.page.add_init_script("Object.defineProperty(window, 'crypto', {value: undefined})")
        self.page.goto(ORIGIN + "/verify")
        button = self.page.get_by_role("button", name="Check sample offline")
        button.press("Enter")
        expect(self.page.locator("#sampleStatus")).to_contain_text("UNAVAILABLE")
        expect(self.page.locator("#result")).to_be_hidden()
        expect(button).to_be_enabled()
        expect(button).to_be_focused()


if __name__ == "__main__":
    unittest.main(verbosity=2)
