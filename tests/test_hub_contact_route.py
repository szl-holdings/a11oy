# SPDX-License-Identifier: Apache-2.0
"""Fail-closed tests for the source-owned public contact entrypoint.

These tests do not send mail, submit payments, change Cloudflare rules, or
assert that a live deployment, mailbox delivery, or conversion succeeded.
"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import szl_hub


ROOT = Path(__file__).resolve().parents[1]
CONTACT_PAGE = ROOT / "pages" / "contact.html"


def client() -> TestClient:
    app = FastAPI(docs_url=None, redoc_url=None)
    szl_hub.register(app)
    return TestClient(app, follow_redirects=False)


class ContactRouteTests(unittest.TestCase):
    def test_contact_serves_html_without_redirect(self) -> None:
        with patch.object(szl_hub, "PAGES_DIR", ROOT / "pages"):
            response = client().get("/contact")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("mailto:hello@a-11-oy.com", response.text)
        self.assertIn("https://a11oy.net/contact/", response.text)

    def test_missing_contact_asset_fails_closed(self) -> None:
        with TemporaryDirectory(prefix="szl-contact-missing-") as dirname:
            with patch.object(szl_hub, "PAGES_DIR", Path(dirname)):
                response = client().get("/contact")
        self.assertEqual(response.status_code, 404)
        self.assertIn("page not found", response.text)

    def test_hub_manifest_does_not_claim_live_delivery(self) -> None:
        matches = [tab for tab in szl_hub.TABS if tab["route"] == "/contact"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "AMBER")
        self.assertIn("delivery", matches[0]["purpose"].lower())
        self.assertIn("contact", szl_hub.register.__doc__.lower())

    def test_contacts_are_source_approved_and_no_tracking_or_payment(self) -> None:
        html = CONTACT_PAGE.read_text(encoding="utf-8").lower()
        self.assertIn('<link rel="canonical" href="https://a-11-oy.com/contact">', html)
        self.assertIn("mailto:hello@a-11-oy.com", html)
        self.assertIn("mailto:contact@szlholdings.com", html)
        self.assertIn("https://a11oy.net/contact/", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<form", html)
        self.assertNotIn("<iframe", html)
        self.assertNotIn("sk_live_", html)

    def test_existing_pricing_route_remains_registered(self) -> None:
        app = FastAPI(docs_url=None, redoc_url=None)
        szl_hub.register(app)
        registered = [route.path for route in app.routes]
        self.assertEqual(registered.count("/pricing"), 1)
        self.assertEqual(registered.count("/contact"), 1)


if __name__ == "__main__":
    unittest.main()
