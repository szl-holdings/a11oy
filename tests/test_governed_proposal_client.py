#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Ensure the proposal client reaches the served Ask view and exercise behavior."""
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


class ConsoleAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "link"):
            attr = "src" if tag == "script" else "href"
            self.references.append((tag, dict(attrs).get(attr) or ""))


class GovernedProposalClientTests(unittest.TestCase):
    def test_assets_reach_the_canonical_console(self):
        html = (ROOT / "pages/console.html").read_text(encoding="utf-8")
        serve = (ROOT / "serve.py").read_text(encoding="utf-8")
        docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertTrue('f = PAGES_DIR / "console.html"' in serve or 'f=PAGES_DIR/"console.html"' in serve)
        self.assertIn('app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR))', serve)
        self.assertIn("COPY console/ static/aup.html ./static/", docker)
        assets = ConsoleAssets()
        assets.feed(html)
        assets.close()
        for tag, name in (("script", "szl-governed-proposal.js"), ("link", "szl-governed-proposal.css")):
            with self.subTest(asset=name):
                # A stable URL can keep serving the previous release after the Space changes.
                digest = sha256((ROOT / "console/assets" / name).read_bytes()).hexdigest()
                path = f"/assets/{name}"
                refs = [
                    (kind, url) for kind, url in assets.references
                    if urlsplit(url).path == path
                ]
                self.assertEqual(refs, [(tag, f"{path}?v={digest}")])
        ask = html[html.index("V.ask={"):html.index("/* =============== demo", html.index("V.ask={"))]
        self.assertLess(ask.index("window.SZLGovernedProposal.mount(c)"), ask.index("await window._gdwDraftPlane(draft,'ask')"))
        self.assertIn("c.appendChild(draft)", ask)
        self.assertNotIn("_gdwDraftPlane(c,'ask')", ask)
        self.assertIn("c.isConnected", ask)

    def test_behaviors_against_actual_worker_contract(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node is required to verify the served proposal client.")
        result = subprocess.run(
            [node, "--test", str(ROOT / "tests/test_governed_proposal_client.mjs")],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
