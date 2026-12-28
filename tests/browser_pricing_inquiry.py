#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline pricing checks. Use PRICING_BROWSER=msedge for installed Microsoft Edge."""

import os
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://pricing-fixture.invalid"
URL = ORIGIN + "/pricing"
FILES = {URL: ROOT / "pages/pricing.html"}
for asset in ("pricing-inquiry.js", "szl-flow.js", "szl-flow.css",
              "szl-holo-v2.css", "szl-holo-v2.js", "szl-spectral-v2.css"):
    FILES[ORIGIN + "/assets/" + asset] = ROOT / "console/assets" / asset


class PricingBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        channel = os.getenv("PRICING_BROWSER")
        cls.browser = pw.chromium.launch(channel=channel, chromium_sandbox=True)
        cls.addClassCleanup(cls.browser.close)
        print(channel or "chromium", cls.browser.version)

    def open_page(self, scripts=True):
        ctx = self.browser.new_context(java_script_enabled=scripts, service_workers="block",
                                       reduced_motion="reduce")
        self.addCleanup(ctx.close)
        self.errors = []

        def route(request_route):
            request = request_route.request
            if request.method == "GET" and request.url in FILES:
                return request_route.fulfill(path=FILES[request.url])
            self.errors.append((request.method, request.url))
            return request_route.abort()

        ctx.route("**/*", route)
        page = ctx.new_page()
        page.set_default_timeout(3500)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.goto(URL)
        self.assertEqual(self.errors, [])
        self.addCleanup(self.assertEqual, self.errors, [])
        return page

    def prepare(self, page, message="Budget & scope?\nIncludes #1 + 50%\n<script>text</script>"):
        page.locator('[name="name"]').fill("Renée 山")
        page.locator('[name="email"]').fill("a+b@example.com")
        page.locator('[name="workflow"]').fill(message)
        page.get_by_role("button", name="Prepare email draft").press("Enter")
        expect(page.locator("#inquiry-draft")).to_be_focused()

    def check_cleared(self, page):
        expect(page.locator("#inquiry-preview")).to_be_hidden()
        expect(page.locator("#inquiry-draft")).to_have_value("")
        self.assertIsNone(page.locator("#inquiry-mail").get_attribute("href"))

    def test_all_five_entry_points_and_encoding(self):
        page = self.open_page()
        expect(page.locator("#inquiry-address")).to_have_text("stephen@szlholdings.com")
        actions = page.locator('a[href="#pilot-request"]')
        expect(actions).to_have_count(5)
        pilot = "Governed Evidence Pilot request"
        for i, subject in enumerate((pilot, "Team inquiry", pilot, "Enterprise inquiry", pilot)):
            actions.nth(i).press("Enter")
            self.check_cleared(page)
            select = page.locator("select[name=subject]")
            expect(select).to_be_focused()
            expect(select).to_have_value(subject)
            self.prepare(page)
            url = urlsplit(page.locator("#inquiry-mail").get_attribute("href"))
            self.assertEqual((url.scheme, url.path, url.fragment), ("mailto", "stephen@szlholdings.com", ""))
            query = parse_qs(url.query, strict_parsing=True)
            self.assertEqual(set(query), {"subject", "body"})
            self.assertEqual(query["subject"], [subject])
            self.assertEqual(query["body"], [
                "Name: Renée 山\r\nWork email: a+b@example.com\r\n\r\n"
                "Budget & scope?\r\nIncludes #1 + 50%\r\n<script>text</script>"
            ])
            draft = page.locator("#inquiry-draft")
            self.assertIn("Subject: " + subject + "\n\n", draft.input_value())
            self.assertTrue(draft.evaluate("e => e.readOnly"))
            self.assertEqual(page.url, URL)

    def test_invalid_inputs_edits_reset_and_restore(self):
        page = self.open_page()
        submit = page.get_by_role("button", name="Prepare email draft")
        submit.click()
        self.check_cleared(page)
        plan = page.locator("select[name=subject]")
        plan.select_option("Team inquiry")
        self.prepare(page)
        plan.select_option("Enterprise inquiry")
        self.check_cleared(page)
        submit.click()
        page.locator('[name="organization"]').fill("New company")
        self.check_cleared(page)
        submit.click()
        self.assertIn("New company", page.locator("#inquiry-draft").input_value())
        page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))")
        self.check_cleared(page)
        submit.click()
        page.get_by_role("button", name="Clear form").click()
        self.check_cleared(page)
        expect(plan).to_have_value("")

    def test_complete_manual_fallback_and_reflow(self):
        page = self.open_page()
        page.locator('[data-plan="team"]').click()
        message = "提案 & " * 500 + "complete"
        self.prepare(page, message)
        expect(page.locator("#inquiry-mail")).to_be_hidden()
        self.assertIsNone(page.locator("#inquiry-mail").get_attribute("href"))
        draft = page.locator("#inquiry-draft")
        self.assertTrue(draft.input_value().endswith(message))
        page.get_by_role("button", name="Select draft").press("Enter")
        self.assertTrue(draft.evaluate("e => e.selectionStart === 0 && e.selectionEnd === e.value.length"))
        for width in (320, 375, 768, 1440):
            page.set_viewport_size({"width": width, "height": 800})
            rects = page.locator("#pilot-request :is(input,select,textarea,button):visible").evaluate_all(
                "els => els.map(e => e.getBoundingClientRect().toJSON())")
            self.assertGreaterEqual(len(rects), 8)
            for box in rects:
                self.assertGreaterEqual(box["left"], 0)
                self.assertLessEqual(box["right"], width)
                self.assertGreaterEqual(box["height"], 44)

    def test_no_script_direct_links(self):
        page = self.open_page(scripts=False)
        expect(page.locator("#pilot-request form")).to_be_hidden()
        expect(page.locator("#inquiry-direct")).to_be_visible()
        direct = page.locator("#inquiry-direct a").evaluate_all("links => links.map(a => a.href)")
        self.assertEqual([parse_qs(urlsplit(link).query)["subject"][0] for link in direct],
                         ["Team inquiry", "Governed Evidence Pilot request", "Enterprise inquiry"])
        self.assertTrue(all(link.startswith("mailto:stephen@szlholdings.com?") for link in direct))


if __name__ == "__main__":
    unittest.main()
