#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline self-test for smoke_monitor.py / smoke_alert.py (no network except a loopback server)."""
import json
import os
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import smoke_alert as alert  # noqa: E402
import smoke_monitor as mon  # noqa: E402

NOW = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
CFG = {"ledger_max_age_hours": 24.0, "challenge_policy": "fail", "attempts": 3, "retry_delay": 0, "timeout": 5}
HEALTHY = {"status": "ok", "operational_readiness": {
    "ready": True, "status": "READY", "service_blockers": [],
    "frontier": {"state": "READY", "ready": True, "ready_tiles": ["Energy operator"], "blocked_tiles": []}}}
NOT_READY = {"status": "ok", "operational_readiness": {
    "ready": False, "status": "NOT_READY", "service_blockers": [],
    "frontier": {"blocked_tiles": [{"name": "Energy operator"}, {"name": "Governance / restraint"}]}}}


def resp(status=200, body=b"", headers=None, error=None, attempts=1):
    return {"status": status, "body": body, "headers": headers or {}, "error": error, "attempts": attempts, "elapsed": 0.1}


def jbody(obj):
    return json.dumps(obj).encode()


class Evaluate(unittest.TestCase):
    def test_healthz_ready_passes(self):
        self.assertEqual(mon.evaluate_healthz(HEALTHY)[0], "PASS")

    def test_healthz_not_ready_fails_with_clear_message(self):
        status, msg = mon.evaluate_healthz(NOT_READY)
        self.assertEqual(status, "FAIL")
        self.assertIn("NOT_READY", msg)
        self.assertIn("Energy operator", msg)

    def test_healthz_missing_readiness_fails(self):
        self.assertEqual(mon.evaluate_healthz({"status": "ok"})[0], "FAIL")

    def test_healthz_conflicting_rollup_or_bad_service_blockers_fail(self):
        for change in ({"ready": 1}, {"status": "NOT_READY"}, {"status": None},
                       {"service_blockers": ["storage"]}, {"service_blockers": [None]},
                       {"service_blockers": False}, {"service_blockers": {}},
                       {"frontier": None}, {"frontier": []}):
            with self.subTest(change=change):
                readiness = {**HEALTHY["operational_readiness"], **change}
                body = dict(HEALTHY, operational_readiness=readiness)
                self.assertEqual(mon.evaluate_healthz(body)[0], "FAIL")

    def test_healthz_frontier_needs_positive_consistent_evidence(self):
        for change in ({"ready": False}, {"ready": 1}, {"state": "NOT_READY"},
                       {"blocked_tiles": [{"name": "Energy operator"}]}, {"blocked_tiles": [{}]},
                       {"blocked_tiles": 0}, {"blocked_tiles": None}, {"blocked_tiles": [None]},
                       {"ready_tiles": []}, {"ready_tiles": "ok"}, {"ready_tiles": [None]},
                       {"ready_tiles": ["ok", " "]}):
            with self.subTest(change=change):
                readiness = HEALTHY["operational_readiness"]
                frontier = {**readiness["frontier"], **change}
                body = dict(HEALTHY, operational_readiness=dict(readiness, frontier=frontier))
                self.assertEqual(mon.evaluate_healthz(body)[0], "FAIL")

    def test_healthz_missing_evidence_fails(self):
        ready = HEALTHY["operational_readiness"]
        for key in ("status", "ready", "frontier", "service_blockers"):
            with self.subTest(key=key):
                partial = {k: v for k, v in ready.items() if k != key}
                self.assertEqual(mon.evaluate_healthz(dict(HEALTHY, operational_readiness=partial))[0], "FAIL")
        for key in ("ready", "state", "blocked_tiles", "ready_tiles"):
            with self.subTest(frontier_key=key):
                partial = {k: v for k, v in ready["frontier"].items() if k != key}
                body = dict(HEALTHY, operational_readiness=dict(ready, frontier=partial))
                self.assertEqual(mon.evaluate_healthz(body)[0], "FAIL")

    def test_healthz_malformed_blockers_keep_the_alert_open(self):
        ready = dict(HEALTHY["operational_readiness"], service_blockers=[{}, "broken\nstore"] * 10)
        spec = ("h", "https://x/h", "healthz", "journey")
        result = mon.evaluate(spec, resp(200, jbody(dict(HEALTHY, operational_readiness=ready))), CFG, NOW)
        self.assertNotIn("\n", result["message"])
        self.assertNotIn("broken", result["message"])
        self.assertIn("unknown service blocker", result["message"])
        self.assertTrue(result["message"].endswith("..."))
        report = mon.build_report([result], NOW)
        self.assertEqual(report["overall"], "FAIL")
        self.assertEqual(alert.plan(report, None, NOW)["action"], "open")

    def test_degraded_health_reports_service_and_capability_failures_together(self):
        readiness = dict(NOT_READY["operational_readiness"], service_blockers=["storage-unavailable"])
        payload = {"status": "degraded", "operational_readiness": readiness}
        status, detail = mon.evaluate_healthz(payload)
        self.assertEqual(status, "FAIL")
        self.assertIn("storage-unavailable", detail)
        self.assertIn("Energy operator", detail)
        self.assertIn("Governance / restraint", detail)

    def test_unavailable_frontier_keeps_service_diagnosis(self):
        for frontier in (None, {}, {"blocked_tiles": "invalid"}):
            with self.subTest(frontier=frontier):
                readiness = dict(ready=False, status="UNAVAILABLE", frontier=frontier,
                                 service_blockers=["frontier-probe-unavailable"])
                status, detail = mon.evaluate_healthz({"status": "degraded", "operational_readiness": readiness})
                self.assertEqual(status, "FAIL")
                self.assertIn("frontier-probe-unavailable", detail)
                self.assertIn("frontier evidence unavailable", detail)

    def test_unknown_fields_never_escape_into_the_report(self):
        untrusted = "@operator|private\n::warning::unreviewed"
        readiness = dict(ready=False, status="NOT_READY", service_blockers=[untrusted, []],
                         frontier={"blocked_tiles": [{"name": untrusted}, {"name": {}},
                                                       {"name": "Energy operator", "reasons": [untrusted]}]})
        for state in ("ok", "degraded"):
            payload = {"status": state, "operational_readiness": readiness}
            result = mon.evaluate(("h", "https://x/h", "healthz", "journey"), resp(200, jbody(payload)), CFG, NOW)
            report = mon.build_report([result], NOW)
            self.assertEqual(report["overall"], "FAIL")
            self.assertIn("Energy operator", result["message"])
            self.assertIn("unknown frontier blocker", result["message"])
            for rendered in (json.dumps(report), mon.render_markdown(report), alert.render_failures(report)):
                self.assertNotIn("private", rendered)
                self.assertNotIn("unreviewed", rendered)

    def test_service_degradation_cannot_be_overruled_by_green_or_incomplete_evidence(self):
        for state in ("degraded", None, "unknown", 1):
            status, detail = mon.evaluate_healthz(dict(HEALTHY, status=state))
            self.assertEqual(status, "FAIL")
            self.assertIn("service status is not ok", detail)

    def test_http_503_retains_storage_diagnosis_without_accepting_body_as_success(self):
        spec = ("h", "https://x/h", "healthz", "journey")
        blocked = dict(HEALTHY["operational_readiness"], service_blockers=["gdw-storage-blocked"])
        result = mon.evaluate(spec, resp(503, jbody(dict(HEALTHY, operational_readiness=blocked))), CFG, NOW)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("HTTP 503", result["message"])
        self.assertIn("gdw-storage-blocked", result["message"])
        for raw in (jbody(HEALTHY), b"<html>no service</html>", b"null"):
            out = mon.evaluate(spec, resp(503, raw), CFG, NOW)
            self.assertEqual(out["status"], "FAIL")
            self.assertNotIn("READY", out["message"])
        challenge = resp(503, jbody(dict(HEALTHY, operational_readiness=blocked)), {"cf-mitigated": "challenge"})
        out = mon.evaluate(spec, challenge, dict(CFG, challenge_policy="warn"), NOW)
        self.assertEqual(out["status"], "WARN")
        self.assertNotIn("gdw-storage-blocked", out["message"])

    def test_ledger_fresh_and_stale(self):
        fresh = {"receipts": [{"ts_utc": (NOW - timedelta(hours=2)).isoformat()}]}
        stale = {"receipts": [{"ts_utc": "2026-12-05T08:38:17.398586+00:00"}, {"ts_utc": "2026-12-04T00:00:00+00:00"}]}
        self.assertEqual(mon.evaluate_ledger(fresh, NOW, 24)[0], "PASS")
        status, msg, detail = mon.evaluate_ledger(stale, NOW, 24)
        self.assertEqual(status, "FAIL")
        self.assertIn("threshold 24 h", msg)
        self.assertGreater(detail["age_hours"], 200)

    def test_ledger_threshold_is_configurable(self):
        body = {"receipts": [{"ts_utc": (NOW - timedelta(hours=30)).isoformat()}]}
        self.assertEqual(mon.evaluate_ledger(body, NOW, 24)[0], "FAIL")
        self.assertEqual(mon.evaluate_ledger(body, NOW, 48)[0], "PASS")

    def test_ledger_invalid_age_limit_fails_in_the_report(self):
        def fetcher(url, *args):
            if url.endswith("/v1/ledger"):
                return resp(200, jbody({"receipts": [{"ts_utc": "2025-12-15T12:00:00Z"}]}))
            return resp(200, jbody(HEALTHY))

        for raw in ("nan", "inf", "-inf", "1e999", "0", "-1", "invalid"):
            with self.subTest(raw=raw):
                cfg = mon.config_from_env({"SMOKE_LEDGER_MAX_AGE_HOURS": raw})
                report = mon.run(cfg, NOW, fetcher)
                self.assertEqual(report["overall"], "FAIL")
                self.assertEqual(len(report["failures"]), 1)
                self.assertIn("SMOKE_LEDGER_MAX_AGE_HOURS", report["failures"][0]["message"])
                self.assertEqual(len(report["results"]), len(mon.JOURNEY_CHECKS) + len(mon.HF_CHECKS))
                json.dumps(report, allow_nan=False)

    def test_ledger_age_limit_defaults_and_inclusive_boundary(self):
        for env in ({}, {"SMOKE_LEDGER_MAX_AGE_HOURS": ""}):
            self.assertEqual(mon.config_from_env(env)["ledger_max_age_hours"], 24)
        limit = mon.config_from_env({"SMOKE_LEDGER_MAX_AGE_HOURS": "0.5"})["ledger_max_age_hours"]
        for age, expected in ((1800, "PASS"), (1801, "FAIL")):
            row = {"ts": (NOW - timedelta(seconds=age)).isoformat()}
            self.assertEqual(mon.evaluate_ledger({"receipts": [row]}, NOW, limit)[0], expected)

    def test_ledger_utc_overflow_is_unparseable_and_aliases_still_work(self):
        for stamp in ("0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"):
            with self.subTest(stamp=stamp):
                row = {"ts_utc": stamp}
                body = {"receipts": [row], "count": "untrusted"}
                status, message, _ = mon.evaluate_ledger(body, NOW, 24)
                self.assertEqual(status, "FAIL")
                self.assertIn("count=1", message)
                row["created_at"] = NOW.isoformat()
                self.assertEqual(mon.evaluate_ledger(body, NOW, 24)[0], "PASS")
        self.assertEqual(mon.parse_ts("2026-12-15T04:00:00+01:00"), NOW)

    def test_ledger_future_dated_fails_closed(self):
        far = {"receipts": [{"ts_utc": (NOW + timedelta(minutes=11)).isoformat()}]}
        status, msg, _ = mon.evaluate_ledger(far, NOW, 24)
        self.assertEqual(status, "FAIL")
        self.assertIn("clock skew or bad timestamp", msg)
        mixed = {"receipts": [{"ts_utc": (NOW - timedelta(hours=1)).isoformat()},
                              {"ts_utc": "2027-06-01T00:00:00+00:00"}]}
        self.assertEqual(mon.evaluate_ledger(mixed, NOW, 24)[0], "FAIL")

    def test_ledger_small_future_skew_tolerated(self):
        near = {"receipts": [{"ts_utc": (NOW + timedelta(minutes=9)).isoformat()}]}
        self.assertEqual(mon.evaluate_ledger(near, NOW, 24)[0], "PASS")

    def test_ledger_empty_or_unparseable_fails(self):
        self.assertEqual(mon.evaluate_ledger({"receipts": []}, NOW, 24)[0], "FAIL")
        self.assertEqual(mon.evaluate_ledger({"receipts": [{"ts_utc": "nope"}]}, NOW, 24)[0], "FAIL")
        self.assertEqual(mon.evaluate_ledger({}, NOW, 24)[0], "FAIL")

    def test_page_200_pass_and_5xx_fail(self):
        spec = ("p", "https://x/", "page", "journey")
        self.assertEqual(mon.evaluate(spec, resp(200), CFG, NOW)["status"], "PASS")
        self.assertEqual(mon.evaluate(spec, resp(502, attempts=3), CFG, NOW)["status"], "FAIL")
        self.assertEqual(mon.evaluate(spec, resp(None, error="TimeoutError: x", attempts=3), CFG, NOW)["status"], "FAIL")

    def test_challenge_is_distinct_and_policy_controlled(self):
        spec = ("p", "https://x/", "page", "journey")
        r = resp(403, b"<title>Just a moment...</title>", {"cf-mitigated": "challenge"})
        out = mon.evaluate(spec, r, CFG, NOW)
        self.assertEqual(out["status"], "FAIL")
        self.assertIn("UNVERIFIED", out["message"])
        self.assertEqual(mon.evaluate(spec, r, dict(CFG, challenge_policy="warn"), NOW)["status"], "WARN")
        plain403 = resp(403, b"forbidden")
        self.assertNotIn("UNVERIFIED", mon.evaluate(spec, plain403, CFG, NOW)["message"])

    def test_non_json_healthz_fails(self):
        spec = ("h", "https://x/h", "healthz", "journey")
        self.assertEqual(mon.evaluate(spec, resp(200, b"<html>spa</html>"), CFG, NOW)["status"], "FAIL")

    def test_space_group_rule(self):
        mk = lambda s: {"name": "n", "group": "hf", "status": s, "message": "m"}
        two = [mk("FAIL"), mk("FAIL"), mk("PASS")]
        mon.apply_space_group_rule(two)
        self.assertEqual([r["status"] for r in two], ["WARN", "WARN", "PASS"])
        three = [mk("FAIL")] * 3 + [mk("PASS")]
        three = [dict(r) for r in three]
        mon.apply_space_group_rule(three)
        self.assertEqual([r["status"] for r in three[:3]], ["FAIL"] * 3)

    def test_run_builds_report_with_signature(self):
        def fetcher(url, timeout, attempts, delay):
            if url.endswith("/healthz") and "a-11-oy.com" in url:
                return resp(200, jbody(NOT_READY))
            if url.endswith("/v1/ledger"):
                return resp(200, jbody({"receipts": [{"ts_utc": "2026-12-05T08:38:17+00:00"}]}))
            return resp(200)
        rep = mon.run(CFG, NOW, fetcher)
        self.assertEqual(rep["overall"], "FAIL")
        self.assertEqual(len(rep["failures"]), 2)
        self.assertEqual(len(rep["results"]), 10)
        self.assertEqual(len(rep["signature"]), 12)


class ColdProbeReread(unittest.TestCase):
    """A probe deadline is re-read once. It never becomes a pass without READY evidence."""

    HEALTHZ = "https://a-11-oy.com/api/a11oy/healthz"

    def cold(self, *codes):
        rollup = {name: ({"error": "HEALTH_PROBE_DEADLINE"}
                         if name + "-probe-unavailable" in codes else {})
                  for name in ("frontier", "sovereign", "brain")}
        pending = "frontier-probe-unavailable" in codes
        return resp(body=jbody({
            "status": "degraded", "rollup": rollup, "degraded_reasons": list(codes),
            "operational_readiness": {
                "ready": False, "status": "UNAVAILABLE" if pending else "NOT_READY",
                "service_blockers": list(codes),
                "frontier": None if pending else {
                    "state": "READY", "ready": True, "ready_tiles": ["x"], "blocked_tiles": []}}}))

    def not_ready(self):
        return resp(body=jbody({"status": "ok", "operational_readiness": {
            "ready": False, "status": "NOT_READY", "service_blockers": [],
            "frontier": {"state": "NOT_READY", "ready": False, "ready_tiles": [],
                         "blocked_tiles": [{"name": "Energy operator"}]}}}))

    def ready(self):
        return resp(body=jbody({"status": "ok", "operational_readiness": {
            "ready": True, "status": "READY", "service_blockers": [],
            "frontier": {"state": "READY", "ready": True, "ready_tiles": ["x"], "blocked_tiles": []}}}))

    def observe(self, *reads, policy="fail"):
        calls, sleeps, queue = [], [], list(reads)
        now = datetime(2026, 12, 28, tzinfo=timezone.utc)

        def fetcher(url, timeout, attempts, delay):
            if url == self.HEALTHZ:
                calls.append(attempts)
                return queue.pop(0)
            if url.endswith("/ledger"):
                return resp(body=jbody({"receipts": [{"ts_utc": now.isoformat()}]}))
            return resp()

        report = mon.run({"timeout": 1, "attempts": 3, "retry_delay": 10, "challenge_policy": policy,
                          "ledger_max_age_hours": 24}, now, fetcher, sleeps.append)
        row = next(r for r in report["results"] if r["url"] == self.HEALTHZ)
        return report, row, calls, sleeps

    def test_deadline_then_not_ready_fails_and_names_the_real_blocker(self):
        report, row, calls, sleeps = self.observe(self.cold("frontier-probe-unavailable"), self.not_ready())
        self.assertEqual((report["overall"], row["status"]), ("FAIL", "FAIL"))
        self.assertIn("Energy operator", row["message"])
        self.assertIn("first read: frontier-probe-unavailable", row["message"])
        self.assertEqual((calls, sleeps), ([3, 1], [10]))

    def test_deadline_twice_fails(self):
        cold = self.cold("sovereign-probe-unavailable")
        report, row, calls, _ = self.observe(cold, cold)
        self.assertEqual((report["overall"], row["status"], len(calls)), ("FAIL", "FAIL", 2))

    def test_deadline_then_ready_is_reported_as_a_warning(self):
        report, row, _, _ = self.observe(self.cold("frontier-probe-unavailable"), self.ready())
        self.assertEqual((report["overall"], row["status"]), ("PASS", "WARN"))
        self.assertEqual(report["warnings"], [row])

    def test_failed_second_read_never_clears_or_softens_the_first(self):
        for second in (resp(status=None, error="timeout"), resp(status=503), resp(body=b"<html>"),
                       resp(status=403, headers={"cf-mitigated": "challenge"})):
            report, row, _, _ = self.observe(self.cold("frontier-probe-unavailable"), second, policy="warn")
            self.assertEqual((report["overall"], row["status"]), ("FAIL", "FAIL"))

    def test_mixed_failures_and_incomplete_evidence_cannot_be_cleared_by_ready(self):
        for issue in ("failed", "missing", "malformed", "unlisted", "blocked", "inconsistent"):
            with self.subTest(issue=issue):
                first = self.cold("sovereign-probe-unavailable", "brain-probe-unavailable")
                body = json.loads(first["body"])
                if issue == "failed":
                    body["rollup"]["brain"]["error"] = "HEALTH_PROBE_FAILED"
                elif issue == "missing":
                    body.pop("rollup")
                elif issue == "malformed":
                    body["rollup"]["brain"] = None
                elif issue == "unlisted":
                    body["rollup"]["frontier"]["error"] = "HEALTH_PROBE_FAILED"
                elif issue == "blocked":
                    body["operational_readiness"]["frontier"]["blocked_tiles"] = ["Energy operator"]
                else:
                    body["degraded_reasons"].append("storage-unavailable")
                first["body"] = jbody(body)
                report, row, calls, sleeps = self.observe(first, self.ready())
                self.assertEqual((report["overall"], row["status"], calls, sleeps),
                                 ("FAIL", "FAIL", [3], []))

    def test_completed_frontier_must_be_ready_before_retrying_other_deadlines(self):
        first = self.cold("brain-probe-unavailable")
        _, row, calls, _ = self.observe(first, self.ready())
        self.assertEqual((row["status"], calls), ("WARN", [3, 1]))
        body = json.loads(first["body"])
        body["operational_readiness"]["frontier"]["ready"] = False
        first["body"] = jbody(body)
        _, row, calls, _ = self.observe(first, self.ready())
        self.assertEqual((row["status"], calls), ("FAIL", [3]))

    def test_frontier_failure_and_duplicate_deadlines_fail_without_retry(self):
        first = self.cold("frontier-probe-unavailable")
        body = json.loads(first["body"])
        body["rollup"]["frontier"]["error"] = "HEALTH_PROBE_FAILED"
        first["body"] = jbody(body)
        for sample in (first, self.cold("brain-probe-unavailable", "brain-probe-unavailable")):
            _, row, calls, _ = self.observe(sample, self.ready())
            self.assertEqual((row["status"], calls), ("FAIL", [3]))

    def test_real_faults_and_final_verdicts_are_not_reread(self):
        for first in (self.not_ready(), self.cold("storage-unavailable"), self.cold("signer-probe-unavailable"),
                      self.cold("frontier-probe-unavailable", "storage-unavailable"), self.cold(),
                      self.cold({"x": 1}), resp(status=503), resp(body=b"[]"), resp(body=b"<html>")):
            _, row, calls, sleeps = self.observe(first)
            self.assertEqual((row["status"], len(calls), sleeps), ("FAIL", 1, []))
        _, row, calls, _ = self.observe(self.ready())
        self.assertEqual((row["status"], len(calls)), ("PASS", 1))


class Handler(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):  # noqa: N802
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
        elif self.path == "/flaky":
            Handler.hits += 1
            self.send_response(200 if Handler.hits >= 3 else 503)
            self.end_headers()
            self.wfile.write(b"x")
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class Network(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Handler)
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_redirect_not_followed(self):
        self.assertEqual(mon.fetch(self.base + "/redir", 5)["status"], 302)

    def test_retry_recovers_flake(self):
        Handler.hits = 0
        out = mon.fetch_with_retries(self.base + "/flaky", 5, 3, 0, sleep=lambda s: None)
        self.assertEqual((out["status"], out["attempts"]), (200, 3))

    def test_unreachable_reports_error(self):
        out = mon.fetch_with_retries("http://127.0.0.1:1/", 2, 2, 0, sleep=lambda s: None)
        self.assertIsNone(out["status"])
        self.assertTrue(out["error"])
        self.assertEqual(out["attempts"], 2)


class AlertPlan(unittest.TestCase):
    FAIL = {"overall": "FAIL", "signature": "aaaaaaaaaaaa", "checked_at": "2026-12-15T03:00:00Z",
            "failures": [{"name": "a11oy healthz", "message": "NOT_READY @carlota"}], "warnings": []}
    OK = {"overall": "PASS", "signature": "", "failures": [], "warnings": []}

    def issue(self, sig, hours_ago):
        ts = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"number": 7, "body": "<!-- smoke-monitor sig=%s notified=%s -->" % (sig, ts), "comments": []}

    def test_open_when_failing_and_no_issue(self):
        self.assertEqual(alert.plan(self.FAIL, None, NOW)["action"], "open")

    def test_quiet_on_repeat(self):
        self.assertEqual(alert.plan(self.FAIL, self.issue("aaaaaaaaaaaa", 1), NOW)["action"], "none")

    def test_reminder_after_threshold(self):
        self.assertEqual(alert.plan(self.FAIL, self.issue("aaaaaaaaaaaa", 7), NOW)["action"], "comment")

    def test_comment_when_failing_set_changes(self):
        self.assertEqual(alert.plan(self.FAIL, self.issue("bbbbbbbbbbbb", 0.1), NOW)["action"], "comment")

    def test_latest_comment_marker_wins(self):
        iss = self.issue("bbbbbbbbbbbb", 30)
        iss["comments"] = [{"body": alert.marker("aaaaaaaaaaaa", NOW - timedelta(hours=1))}]
        self.assertEqual(alert.plan(self.FAIL, iss, NOW)["action"], "none")

    def test_recover_closes_and_healthy_is_noop(self):
        self.assertEqual(alert.plan(self.OK, self.issue("aaaaaaaaaaaa", 1), NOW)["action"], "recover")
        self.assertEqual(alert.plan(self.OK, None, NOW)["action"], "none")

    def test_no_mentions_in_rendered_text(self):
        body = alert.render_body(self.FAIL, "https://github.com/x/y/actions/runs/1", NOW, "h")
        self.assertNotIn("@", body)
        self.assertIn("smoke-monitor sig=aaaaaaaaaaaa", body)

    def _with_gh(self, responses):
        calls = []

        def fake(args, stdin=None):
            calls.append(args)
            return responses.get(args[1], "")
        orig = alert._gh
        alert._gh = fake
        return calls, orig

    def test_find_matches_exact_title_without_label_and_adds_label(self):
        rows = [{"number": 9, "title": alert.TITLE + " (old)", "labels": []},
                {"number": 5, "title": alert.TITLE, "labels": [{"name": "incident"}]}]
        calls, orig = self._with_gh({"list": json.dumps(rows), "view": json.dumps({"number": 5, "body": "", "comments": []})})
        try:
            issue = alert.find_open_issue("o/r")
        finally:
            alert._gh = orig
        self.assertEqual(issue["number"], 5)
        listing = calls[0]
        self.assertNotIn("--label", listing)
        self.assertIn("--search", listing)
        self.assertIn(["issue", "edit", "5", "--repo", "o/r", "--add-label", alert.LABEL], calls)

    def test_find_labelled_issue_is_not_relabelled(self):
        rows = [{"number": 5, "title": alert.TITLE, "labels": [{"name": alert.LABEL}]}]
        calls, orig = self._with_gh({"list": json.dumps(rows), "view": json.dumps({"number": 5, "body": "", "comments": []})})
        try:
            alert.find_open_issue("o/r")
        finally:
            alert._gh = orig
        self.assertFalse(any(c[1] == "edit" for c in calls))

    def test_find_returns_none_without_exact_title(self):
        rows = [{"number": 9, "title": "[SMOKE ALERT] something else", "labels": [{"name": alert.LABEL}]}]
        calls, orig = self._with_gh({"list": json.dumps(rows)})
        try:
            self.assertIsNone(alert.find_open_issue("o/r"))
        finally:
            alert._gh = orig

    def test_apply_never_passes_assignee_or_reviewer(self):
        calls = []
        orig = alert._gh
        alert._gh = lambda args, stdin=None: calls.append(args) or "https://example/issues/1"
        try:
            alert.apply("open", self.FAIL, None, "o/r", "u", NOW)
        finally:
            alert._gh = orig
        flat = " ".join(" ".join(c) for c in calls)
        for banned in ("--assignee", "--reviewer", "--add-assignee"):
            self.assertNotIn(banned, flat)


if __name__ == "__main__":
    unittest.main(verbosity=1)
