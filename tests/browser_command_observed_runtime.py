"""Offline browser regression for the /command observed-runtime readback (draft).

Serves pages/command-center.html from the checkout and answers the eight read-only
API routes from captured public fixtures (tests/fixtures/command_observed/).
No live network request is made. Run with SZL_TEST_BROWSER=chromium|firefox|webkit.
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).resolve().parent / "fixtures" / "command_observed"
ORIGIN = "https://command.fixture.invalid"
ROUTES = {
    "/api/build-info": "api_build-info.json",
    "/api/a11oy/healthz": "api_a11oy_healthz.json",
    "/api/a11oy/v1/llm/sovereign/health": "api_a11oy_v1_llm_sovereign_health.json",
    "/api/a11oy/v1/energy/operator/status": "api_a11oy_v1_energy_operator_status.json",
    "/api/a11oy/v1/ledger": "api_a11oy_v1_ledger.json",
    "/api/a11oy/v1/signing-status": "api_a11oy_v1_signing-status.json",
    "/api/a11oy/v1/brain/command": "api_a11oy_v1_brain_command.json",
    "/api/a11oy/v1/command-centre/inventory": "api_a11oy_v1_command-centre_inventory.json",
}
PAYLOAD = '<img src="x" onerror="window.__obsInjected=1"><b>literal</b>'


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class ObservedRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        engine = os.environ.get("SZL_TEST_BROWSER", "chromium")
        kwargs = {}
        if engine == "chromium" and os.environ.get("SZL_TEST_CHROMIUM_EXECUTABLE"):
            kwargs["executable_path"] = os.environ["SZL_TEST_CHROMIUM_EXECUTABLE"]
        if engine == "msedge":
            engine = "chromium"
            kwargs["channel"] = "msedge"
        cls.browser = getattr(cls.pw, engine).launch(headless=True, **kwargs)
        cls.engine_version = cls.browser.version

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.overrides = {}
        self.methods = []
        self.errors = []
        self.external = []
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.route("**/*", self.route)

    def tearDown(self):
        self.context.close()

    def route(self, route):
        req = route.request
        url = req.url
        if not url.startswith(ORIGIN):
            self.external.append(url)
            if "ouroboros-cycle" in url:
                route.fulfill(status=404, body="{}", content_type="application/json")
            else:
                route.fulfill(status=200, body="", content_type="text/plain")
            return
        path = url[len(ORIGIN):].split("?")[0].split("#")[0]
        if path in ROUTES:
            self.methods.append((req.method, path))
            if path in self.overrides:
                status, body, ctype = self.overrides[path]
                route.fulfill(status=status, body=body, content_type=ctype)
                return
            route.fulfill(status=200, body=(FIX / ROUTES[path]).read_text(encoding="utf-8"), content_type="application/json")
            return
        if path == "/command" or path.startswith("/command/"):
            route.fulfill(status=200, body=(ROOT / "pages" / "command-center.html").read_text(encoding="utf-8"), content_type="text/html; charset=utf-8")
            return
        route.fulfill(status=404, body="", content_type="text/plain")

    def open(self, path="/command"):
        self.page.goto(ORIGIN + path, wait_until="domcontentloaded")
        self.page.wait_for_selector("#observed-runtime")
        self.page.wait_for_function("document.querySelector('#observed-body tr th') !== null")

    def row(self, label):
        return self.page.locator("#observed-body tr", has=self.page.locator("th", has_text=label))

    def test_runtime_release_check_in_chromium_without_network(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import sys

        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.pop, 0)
        from scripts.witness_command_runtime import ORIGIN as public_origin, observe
        from playwright.sync_api import APIRequestContext, Route

        def response(url):
            path = url.removeprefix(public_origin)
            mime, raw = "application/json", b""
            if path in ROUTES:
                raw = (FIX / ROUTES[path]).read_bytes()
            elif path == "/command":
                mime, raw = "text/html; charset=utf-8", (ROOT / "pages/command-center.html").read_bytes()
            elif path.endswith(".css"):
                mime = "text/css"
            elif path.endswith(".js"):
                mime = "text/javascript"
            else:
                raise AssertionError("unexpected path")
            return SimpleNamespace(status=200, headers={"content-type": mime}, body=lambda: raw)

        original = Route.fulfill

        def fulfill(route, *, response, body):
            return original(route, status=response.status, headers=response.headers, body=body)

        report = {"widths": [], "excluded_gets": 0}
        revision = fixture(ROUTES["/api/build-info"])["build"]["revision"]
        with patch.object(APIRequestContext, "get", lambda _, url, **kw: response(url)), \
             patch.object(Route, "fetch", lambda route, **kw: response(route.request.url)), \
             patch.object(Route, "fulfill", fulfill):
            observe(self.browser, revision, report)
        self.assertEqual(report["read_count"], len(ROUTES))
        self.assertEqual(report["reported_readiness"], "NOT_READY")
        self.assertEqual(report["before"], report["after"])
        self.assertEqual(report["widths"], [1280, 390, 320])

    def test_home_shows_reported_labels_from_live_fixtures(self):
        self.open()
        self.assertEqual(self.row("Operational readiness").locator(".obs-label").text_content(), "NOT_READY")
        self.assertEqual(self.row("Public Hub inventory").locator(".obs-label").text_content(), "STALE_SNAPSHOT")
        self.assertEqual(self.row("Brain command view").locator(".obs-label").text_content(), "MODELED")
        self.assertIn("e618056e", self.row("Deployed source revision").text_content())
        self.assertIn("WINDOW_VERIFIED", self.row("Receipt ledger").text_content())
        self.assertEqual(sorted(path for method, path in self.methods), sorted(ROUTES))
        self.assertIn("8 of 8", self.page.locator("#observed-status").text_content())
        self.assertTrue(all(m == "GET" for m, _ in self.methods), self.methods)
        self.assertEqual(self.errors, [])

    def set_health(self, status, blockers, frontier):
        body = {"status": "degraded", "operational_readiness": {
            "status": status, "ready": False, "service_blockers": blockers, "frontier": frontier}}
        self.overrides["/api/a11oy/healthz"] = (200, json.dumps(body), "application/json")

    def test_unavailable_verdict_counts_as_read_then_503_clears_the_evidence(self):
        self.set_health("UNAVAILABLE", ["frontier-probe-unavailable"], None)
        self.open()
        health = self.row("Operational readiness")
        status = self.page.locator("#observed-status")
        self.assertIn("8 of 8", status.text_content())
        self.assertEqual(health.locator(".obs-label").text_content(), "UNAVAILABLE")
        self.assertIn("frontier-probe-unavailable", health.text_content())
        self.assertIn("blocked frontier tiles NOT SUPPLIED", health.text_content())
        self.overrides["/api/a11oy/healthz"] = (503, '{"status":"ok"}', "application/json")
        self.page.locator("#observed-refresh").click()
        self.page.wait_for_function("document.querySelector('#observed-status').textContent.includes('7 of 8')")
        self.assertEqual(health.locator(".obs-label").text_content(), "UNAVAILABLE")
        self.assertIn("HTTP 503", health.text_content())
        self.assertNotIn("frontier-probe-unavailable", health.text_content())

    def test_service_blocker_survives_empty_frontier_blockers(self):
        self.set_health("NOT_READY", ["storage-unavailable"], {"ready": True, "blocked_tiles": []})
        self.open()
        health = self.row("Operational readiness")
        self.assertEqual(health.locator(".obs-label").text_content(), "NOT_READY")
        self.assertIn("1 service blocker", health.text_content())
        self.assertIn("storage-unavailable", health.text_content())
        self.assertIn("0 blocked frontier tiles", health.text_content())
        self.assertIn("8 of 8", self.page.locator("#observed-status").text_content())

    def test_blocked_capabilities_expose_bounded_reasons_as_text(self):
        self.set_health("NOT_READY", [PAYLOAD], {"blocked_tiles": [
            {"name": "Energy operator", "reasons": ["operator_stopped", PAYLOAD] + ["reason"] * 8},
            None, {"name": "Unknown", "reasons": {}}]})
        self.open()
        health = self.row("Operational readiness")
        self.assertIn("3 blocked frontier tiles", health.text_content())
        self.assertIn("Energy operator", health.text_content())
        health.locator("summary").click()
        self.assertTrue(health.locator("li").is_visible())
        self.assertIn("operator_stopped", health.locator("li").text_content())
        self.assertIn(PAYLOAD, health.locator("li").text_content())
        self.assertIn("+2 more", health.locator("li").text_content())
        self.assertEqual(health.locator("img").count(), 0)
        self.assertEqual(self.errors, [])

    def test_non_health_unavailable_label_does_not_reduce_read_count(self):
        self.overrides["/api/a11oy/v1/command-centre/inventory"] = (
            200, '{"state":"UNAVAILABLE"}', "application/json")
        self.open()
        self.assertEqual(self.row("Public Hub inventory").locator(".obs-label").text_content(), "UNAVAILABLE")
        self.assertIn("8 of 8", self.page.locator("#observed-status").text_content())

    def test_census_marks_static_list_and_shows_inventory(self):
        self.open("/command/census")
        self.assertIn("static location list", self.page.locator("#main").text_content())
        self.assertIn("models 139", self.row("Public Hub inventory").text_content())

    def test_failed_sources_render_unavailable_without_inference(self):
        self.overrides["/api/a11oy/healthz"] = (503, '{"operational_readiness":{"status":"READY"}}', "application/json")
        self.overrides["/api/a11oy/v1/ledger"] = (200, "<html>not json</html>", "text/html")
        self.overrides["/api/a11oy/v1/brain/command"] = (200, "[1,2]", "application/json")
        self.open()
        for label in ("Operational readiness", "Receipt ledger", "Brain command view"):
            self.assertEqual(self.row(label).locator(".obs-label").text_content(), "UNAVAILABLE", label)
        self.assertNotIn("READY", self.row("Operational readiness").locator(".obs-label").text_content().replace("NOT_READY", ""))
        self.assertIn("5 of 8", self.page.locator("#observed-status").text_content())

    def test_missing_fields_are_not_supplied_not_green(self):
        self.overrides["/api/a11oy/healthz"] = (200, "{}", "application/json")
        self.open()
        self.assertEqual(self.row("Operational readiness").locator(".obs-label").text_content(), "NOT SUPPLIED")

    def test_endpoint_strings_are_rendered_as_text(self):
        body = fixture("api_a11oy_v1_command-centre_inventory.json")
        body["state"] = PAYLOAD
        self.overrides["/api/a11oy/v1/command-centre/inventory"] = (200, json.dumps(body), "application/json")
        self.open()
        self.assertEqual(self.row("Public Hub inventory").locator(".obs-label").text_content(), PAYLOAD)
        self.assertEqual(self.page.locator("#observed-runtime img").count(), 0)
        self.assertIsNone(self.page.evaluate("window.__obsInjected || null"))

    def test_refresh_refetches_and_mobile_menu_reports_expanded(self):
        self.open()
        before = len(self.methods)
        self.page.locator("#observed-refresh").click()
        self.page.wait_for_function("document.querySelector('#observed-body tr th') !== null")
        self.assertEqual(len(self.methods) - before, len(ROUTES))
        self.page.set_viewport_size({"width": 375, "height": 812})
        menu = self.page.locator(".menu")
        self.assertEqual(menu.get_attribute("aria-expanded"), "false")
        menu.click()
        self.assertEqual(menu.get_attribute("aria-expanded"), "true")
        self.assertEqual(menu.get_attribute("aria-controls"), "mob-nav")

    def test_model_and_operator_readback(self):
        self.open()
        model = self.row("Model inference")
        self.assertEqual(model.locator(".obs-label").text_content(), "UNAVAILABLE")
        self.assertIn("receipt confirmed false", model.text_content())
        operator = self.row("Energy operator")
        self.assertEqual(operator.locator(".obs-label").text_content(), "STOPPED")
        self.assertIn("measured jobs in window 0", operator.text_content())
        self.assertIn("fresh window false", operator.text_content())

    def test_reachable_does_not_imply_generation_or_receipt(self):
        self.overrides["/api/a11oy/v1/llm/sovereign/health"] = (
            200, json.dumps({"state":"UNKNOWN", "endpoint_reachable":True, "model_ready":False,
                             "operational":False, "inference_receipted":False, "url":PAYLOAD}), "application/json")
        self.overrides["/api/a11oy/v1/energy/operator/status"] = (
            200, json.dumps({"lifecycle_state":"RUNNING", "running":True, "window_fresh":False,
                             "window_measured_jobs":3, "jobs_done":4}), "application/json")
        self.open()
        model = self.row("Model inference").text_content()
        self.assertIn("Endpoint reachable true", model)
        self.assertIn("model ready false", model)
        self.assertIn("operational false", model)
        self.assertIn("receipt confirmed false", model)
        self.assertNotIn(PAYLOAD, model)
        self.assertIn("fresh window false", self.row("Energy operator").text_content())

    def test_reject_malformed_fields_and_failed_model(self):
        self.overrides["/api/a11oy/v1/llm/sovereign/health"] = (503, '{"state":"READY"}', "application/json")
        self.overrides["/api/a11oy/v1/energy/operator/status"] = (
            200, '{"lifecycle_state":"READY","running":"true","jobs_done":-1,"window_measured_jobs":true}', "application/json")
        self.open()
        self.assertIn("7 of 8", self.page.locator("#observed-status").text_content())
        self.assertEqual(self.row("Model inference").locator(".obs-label").text_content(), "UNAVAILABLE")
        operator = self.row("Energy operator").text_content()
        for k in ("Running", "completed jobs", "measured jobs in window"):
            self.assertIn(k + " NOT SUPPLIED", operator)
        self.assertNotIn("READY", operator)

    def test_expiry_hides_old_evidence_until_refresh(self):
        self.page.clock.install()
        self.open()
        before = len(self.methods)
        self.page.clock.fast_forward(61000)
        self.assertEqual(self.page.locator("#observed-body .obs-label").all_text_contents(), ["STALE"] * len(ROUTES))
        self.assertEqual(len(self.methods), before)
        self.assertNotIn("completed jobs", self.row("Energy operator").text_content())
        self.page.locator("#observed-refresh").click()
        self.page.wait_for_function("document.querySelector('#observed-body tr th') !== null")
        self.assertEqual(self.row("Energy operator").locator(".obs-label").text_content(), "STOPPED")
        self.assertEqual(self.errors, [])

    def test_no_horizontal_overflow_at_320(self):
        self.page.set_viewport_size({"width": 320, "height": 720})
        self.open()
        width = self.page.evaluate("document.documentElement.scrollWidth")
        self.assertLessEqual(width, 320)
        self.assertEqual(self.page.get_by_role("table", name="Reported state per source").count(), 1)
        self.assertEqual(self.page.locator("#observed-body").get_by_role("rowheader").count(), len(ROUTES))
        self.assertTrue(self.page.locator(".obs-scroll").evaluate("e => e.scrollWidth <= e.clientWidth"))
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.assertTrue(self.page.locator(".obs-label").evaluate_all(
            "els => els.every(e => e.offsetHeight < parseFloat(getComputedStyle(e).lineHeight) * 2)"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
