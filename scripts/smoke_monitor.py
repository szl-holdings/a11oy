#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Synthetic smoke monitor for the a11oy public journey (stdlib only, no secrets).

Checks (all GET, no redirects followed, honest User-Agent):
  * 6 flagship hf.space probes (legacy group: fails only if >= 3 of 6 are down)
  * https://a-11-oy.com/                       -> HTTP 200
  * https://a-11-oy.com/verify                 -> HTTP 200
  * https://a-11-oy.com/api/a11oy/healthz      -> HTTP 200 and consistent service and frontier readiness
  * https://a-11-oy.com/api/a11oy/v1/ledger    -> newest Khipu receipt younger than SMOKE_LEDGER_MAX_AGE_HOURS

Transport problems (non-200, timeouts, challenges) are retried; content verdicts
(not-ready body, stale ledger) are not retried because retrying cannot change them.
One exception: when healthz reports only capability probes that missed its short
deadline, the body holds no verdict yet. It is read once more after
SMOKE_RETRY_DELAY, and that second read must meet every normal condition.
This is reachability + freshness monitoring, not a readiness attestation.

Environment (all optional):
  SMOKE_LEDGER_MAX_AGE_HOURS  positive finite hours, default 24
  SMOKE_CHALLENGE_POLICY      fail (default) | warn   - Cloudflare bot challenge seen by the monitor
  SMOKE_ATTEMPTS              default 3
  SMOKE_RETRY_DELAY           seconds between attempts, default 10
  SMOKE_TIMEOUT               per-request seconds, default 30
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

FUTURE_SKEW_TOLERANCE_MINUTES = 10
UA = "szl-smoke-monitor/2 (+https://github.com/szl-holdings/a11oy)"
MAX_BYTES = 1_000_000
PRODUCT = "https://a-11-oy.com"

# (name, url, kind, group)
HF_CHECKS = [
    ("a11oy /", "https://szlholdings-a11oy.hf.space/", "page", "hf"),
    ("a11oy readyz", "https://szlholdings-a11oy.hf.space/api/a11oy/readyz", "page", "hf"),
    ("a11oy console", "https://szlholdings-a11oy.hf.space/console", "page", "hf"),
    ("killinchu /", "https://szlholdings-killinchu.hf.space/", "page", "hf"),
    ("killinchu /elite", "https://szlholdings-killinchu.hf.space/elite", "page", "hf"),
    ("creator anatomy health", "https://szlholdings-anatomy.hf.space/healthz", "page", "hf"),
]
JOURNEY_CHECKS = [
    ("a-11-oy.com /", PRODUCT + "/", "page", "journey"),
    ("a-11-oy.com /verify", PRODUCT + "/verify", "page", "journey"),
    ("a11oy healthz (operational readiness)", PRODUCT + "/api/a11oy/healthz", "healthz", "journey"),
    ("khipu ledger freshness", PRODUCT + "/api/a11oy/v1/ledger", "ledger", "journey"),
]
HF_HARD_FAIL_AT = 3


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401
        return None


def fetch(url: str, timeout: float) -> dict:
    """One GET. Never raises; returns status/headers/body/error."""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    started = time.monotonic()
    out = {"status": None, "headers": {}, "body": b"", "error": None}
    try:
        with opener.open(req, timeout=timeout) as resp:
            out["status"] = resp.status
            out["headers"] = {k.lower(): v for k, v in resp.headers.items()}
            out["body"] = resp.read(MAX_BYTES)
    except urllib.error.HTTPError as exc:
        out["status"] = exc.code
        out["headers"] = {k.lower(): v for k, v in exc.headers.items()}
        try:
            out["body"] = exc.read(MAX_BYTES)
        except Exception:  # noqa: BLE001
            out["body"] = b""
        finally:
            exc.close()
    except Exception as exc:  # noqa: BLE001  (timeouts, DNS, TLS ...)
        out["error"] = type(exc).__name__ + ": " + str(exc)[:160]
    out["elapsed"] = round(time.monotonic() - started, 2)
    return out


def is_challenge(resp: dict) -> bool:
    """Cloudflare managed challenge / bot gate served to a non-browser client."""
    if resp.get("status") not in (403, 429, 503):
        return False
    h = resp.get("headers") or {}
    if "challenge" in (h.get("cf-mitigated") or "").lower():
        return True
    return b"just a moment" in (resp.get("body") or b"")[:4096].lower()


def fetch_with_retries(url: str, timeout: float, attempts: int, delay: float, sleep=time.sleep) -> dict:
    resp = {}
    for n in range(1, attempts + 1):
        resp = fetch(url, timeout)
        resp["attempts"] = n
        if resp.get("status") == 200:
            return resp
        if n < attempts:
            sleep(delay)
    return resp


def _result(name, url, group, status, message, **extra):
    r = {"name": name, "url": url, "group": group, "status": status, "message": message}
    r.update(extra)
    return r


def _http_problem(resp: dict, cfg: dict):
    """Return (status, message) for a non-200 response, or None when it is a 200."""
    if resp.get("error"):
        return "FAIL", "unreachable after %d attempt(s): %s" % (resp.get("attempts", 1), resp["error"])
    if resp.get("status") == 200:
        return None
    if is_challenge(resp):
        sev = "WARN" if cfg["challenge_policy"] == "warn" else "FAIL"
        return sev, (
            "UNVERIFIED: Cloudflare bot challenge (HTTP %s) - the monitor cannot see this endpoint, "
            "which is NOT an outage verdict. Needs a Cloudflare WAF skip for the monitor (owner: Amaru / Stephen)."
            % resp.get("status")
        )
    return "FAIL", "HTTP %s (sustained over %d attempt(s))" % (resp.get("status"), resp.get("attempts", 1))


def parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        # A legal offset can move a year-1 or year-9999 value outside UTC's range.
        return None


# Public codes from serve.healthz and tile names from szl_frontier_manifest.
# Unknown values still block readiness. They never become CI/issue/webhook text.
_SERVICE_CODES = frozenset({
    "node-backend-unavailable", "storage-unavailable", "signer-probe-unavailable",
    "frontier-probe-unavailable", "sovereign-probe-unavailable", "brain-probe-unavailable",
    "preflight-unavailable", "gdw-storage-blocked",
})
_FRONTIER_NAMES = frozenset({
    "Energy operator", "Tamper-evident energy ledger", "Energy provenance chain",
    "Signed UDS bundle", "Orbital compute tier", "Sovereign compute fabric",
    "Governance / restraint", "Composite inference-provenance receipt",
})


# healthz gives these probes a short deadline while a cold sweep keeps running,
# so they can mean "not measured yet". Signer and storage faults are excluded.
_DEADLINE_CODES = frozenset({
    "frontier-probe-unavailable", "sovereign-probe-unavailable", "brain-probe-unavailable",
})


def cold_probe_codes(resp: dict) -> list[str]:
    """Return the service blockers if they are all probe deadlines, else an empty list."""
    if resp.get("status") != 200:
        return []
    try:
        body = json.loads(resp.get("body", b""))
        readiness = body["operational_readiness"]
        codes = readiness["service_blockers"]
        frontier = readiness["frontier"]
        rollup = body["rollup"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return []
    if (not isinstance(codes, list) or not 1 <= len(codes) <= len(_DEADLINE_CODES)
            or not all(isinstance(c, str) and c in _DEADLINE_CODES for c in codes)
            or len(set(codes)) != len(codes) or not isinstance(rollup, dict)
            or body.get("status") != "degraded" or body.get("degraded_reasons") != codes
            or readiness.get("ready") is not False):
        return []
    # The public blocker labels cover both deadlines and actual probe failures.
    # Compare the whole set to the underlying observations before a second read.
    deadlines = set()
    for name in ("frontier", "sovereign", "brain"):
        probe = rollup.get(name)
        if not isinstance(probe, dict):
            return []
        if probe.get("error") == "HEALTH_PROBE_DEADLINE":
            deadlines.add(name + "-probe-unavailable")
        elif probe.get("error") is not None:
            return []
    if deadlines != set(codes):
        return []
    if "frontier-probe-unavailable" in deadlines:
        # A deadline has no completed capability report.
        return codes if frontier is None and readiness.get("status") == "UNAVAILABLE" else []
    if (readiness.get("status") == "NOT_READY" and isinstance(frontier, dict)
            and frontier.get("state") == "READY" and frontier.get("ready") is True
            and frontier.get("blocked_tiles") == []):
        return codes
    return []


def _blocker_detail(readiness: dict) -> str:
    """Describe each available source independently, including partial health snapshots."""
    services = readiness.get("service_blockers")
    frontier = readiness.get("frontier")
    blocked = frontier.get("blocked_tiles") if isinstance(frontier, dict) else None
    parts = []
    if not isinstance(services, list):
        parts.append("service evidence unavailable")
    elif services:
        names = [s if isinstance(s, str) and s in _SERVICE_CODES else "unknown service blocker"
                 for s in services[:8]]
        parts.append("service blocked by " + ", ".join(names) + (" ..." if len(services) > 8 else ""))
    if not isinstance(blocked, list):
        parts.append("frontier evidence unavailable")
    elif blocked:
        labels = (t.get("name") if isinstance(t, dict) else None for t in blocked[:8])
        names = [s if isinstance(s, str) and s in _FRONTIER_NAMES else "unknown frontier blocker"
                 for s in labels]
        parts.append("frontier blocked by " + ", ".join(names) + (" ..." if len(blocked) > 8 else ""))
    return ". ".join(parts)


def evaluate_healthz(body: dict) -> tuple[str, str]:
    if not isinstance(body, dict):
        return "FAIL", "healthz body is not a JSON object"
    readiness = body.get("operational_readiness")
    if not isinstance(readiness, dict):
        return "FAIL", "healthz has no operational_readiness object"
    # Mirror the readiness portion of szl_runtime_observation._healthz.
    # A stale top-level flag must never clear an incident on its own.
    if body.get("status") != "ok":
        detail = _blocker_detail(readiness)
        return "FAIL", "service status is not ok" + (". " + detail if detail else "")
    # Readiness requires both lists explicitly empty, independently of how
    # the diagnostics are formatted or which public names are recognized.
    frontier = readiness.get("frontier")
    if (readiness.get("service_blockers") != [] or not isinstance(frontier, dict)
            or frontier.get("blocked_tiles") != []):
        return "FAIL", "operational_readiness NOT_READY. " + _blocker_detail(readiness)

    if readiness.get("ready") is not True or readiness.get("status") != "READY":
        return "FAIL", "operational_readiness NOT_READY"
    if frontier.get("ready") is not True or frontier.get("state") != "READY":
        return "FAIL", "frontier NOT_READY"
    tiles = frontier.get("ready_tiles")
    if not isinstance(tiles, list) or not tiles or not all(isinstance(t, str) and t.strip() for t in tiles):
        return "FAIL", "missing or invalid frontier.ready_tiles"
    return "PASS", "operational_readiness READY"


def evaluate_ledger(body: dict, now: datetime, max_age_hours: float | None) -> tuple[str, str, dict]:
    if max_age_hours is None or not math.isfinite(max_age_hours) or max_age_hours <= 0:
        return "FAIL", "SMOKE_LEDGER_MAX_AGE_HOURS must be a positive finite number", {}
    if not isinstance(body, dict) or not isinstance(body.get("receipts"), list):
        return "FAIL", "ledger body has no receipts list", {}
    stamps = []
    for rec in body["receipts"]:
        if isinstance(rec, dict):
            for key in ("ts_utc", "ts", "timestamp", "created_at"):
                dt = parse_ts(rec.get(key))
                if dt:
                    stamps.append(dt)
                    break
    if not stamps:
        return "FAIL", "ledger returned no receipt with a parseable timestamp (count=%s)" % len(body["receipts"]), {}
    newest = max(stamps)
    age_h = (now - newest).total_seconds() / 3600.0
    detail = {"newest_receipt_utc": newest.isoformat(), "age_hours": round(age_h, 1), "max_age_hours": max_age_hours}
    if newest - now > timedelta(minutes=FUTURE_SKEW_TOLERANCE_MINUTES):
        return (
            "FAIL",
            "newest Khipu receipt is dated %.1f min in the future (%s UTC) - clock skew or bad timestamp; "
            "freshness cannot be trusted" % ((newest - now).total_seconds() / 60.0, newest.strftime("%Y-%m-%d %H:%M")),
            detail,
        )
    if age_h > max_age_hours:
        return (
            "FAIL",
            "newest Khipu receipt is %.1f h old (%s UTC), threshold %g h - no new receipts"
            % (age_h, newest.strftime("%Y-%m-%d %H:%M"), max_age_hours),
            detail,
        )
    return "PASS", "newest receipt %.1f h old (threshold %g h)" % (age_h, max_age_hours), detail


def evaluate(spec, resp: dict, cfg: dict, now: datetime) -> dict:
    name, url, kind, group = spec
    problem = _http_problem(resp, cfg)
    if problem:
        message = problem[1]
        # A boot-time storage block intentionally returns 503 with health JSON.
        # Preserve the transport verdict even if that body claims readiness.
        if kind == "healthz" and resp.get("status") == 503 and not is_challenge(resp):
            try:
                body = json.loads(resp.get("body", b""))
            except (ValueError, TypeError, RecursionError):
                body = None
            readiness = body.get("operational_readiness") if isinstance(body, dict) else None
            if isinstance(readiness, dict) and (detail := _blocker_detail(readiness)):
                message += ". " + detail
        return _result(name, url, group, problem[0], message, http=resp.get("status"))
    if kind == "page":
        return _result(name, url, group, "PASS", "HTTP 200 in %ss" % resp.get("elapsed"), http=200)
    try:
        body = json.loads(resp["body"].decode("utf-8", "replace"))
    except ValueError:
        return _result(name, url, group, "FAIL", "HTTP 200 but body is not JSON (SPA shell?)", http=200)
    if kind == "healthz":
        status, msg = evaluate_healthz(body)
        return _result(name, url, group, status, msg, http=200)
    if kind == "ledger":
        status, msg, detail = evaluate_ledger(body, now, cfg["ledger_max_age_hours"])
        return _result(name, url, group, status, msg, http=200, **detail)
    return _result(name, url, group, "FAIL", "unknown check kind " + kind)


def apply_space_group_rule(results: list[dict]) -> None:
    hf = [r for r in results if r["group"] == "hf"]
    down = [r for r in hf if r["status"] == "FAIL"]
    if 0 < len(down) < HF_HARD_FAIL_AT:
        for r in down:
            r["status"] = "WARN"
            r["message"] += " (transient/probe miss: only %d/%d hf.space probes down)" % (len(down), len(hf))


def signature(failures: list[dict]) -> str:
    key = "|".join(sorted(f["name"] for f in failures))
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def build_report(results: list[dict], now: datetime) -> dict:
    failures = [r for r in results if r["status"] == "FAIL"]
    warnings = [r for r in results if r["status"] == "WARN"]
    return {
        "schema": "szl.a11oy.smoke-report/v1",
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall": "FAIL" if failures else "PASS",
        "signature": signature(failures) if failures else "",
        "failures": failures,
        "warnings": warnings,
        "results": results,
    }


def render_markdown(report: dict) -> str:
    lines = ["### Synthetic smoke monitor: " + report["overall"], "", "checked_at: `%s`" % report["checked_at"], "",
             "| check | result | detail |", "|---|---|---|"]
    for r in report["results"]:
        lines.append("| %s | %s | %s |" % (r["name"], r["status"], r["message"].replace("|", "/")))
    return "\n".join(lines) + "\n"


def run(cfg: dict, now: datetime | None = None, fetcher=fetch_with_retries, sleep=time.sleep) -> dict:
    now = now or datetime.now(timezone.utc)
    specs = HF_CHECKS + JOURNEY_CHECKS

    def one(spec):
        resp = fetcher(spec[1], cfg["timeout"], cfg["attempts"], cfg["retry_delay"])
        cold = cold_probe_codes(resp) if spec[2] == "healthz" else []
        if not cold:
            return evaluate(spec, resp, cfg, now)
        sleep(cfg["retry_delay"])
        result = evaluate(spec, fetcher(spec[1], cfg["timeout"], 1, 0), cfg, now)
        # Only full READY evidence clears the miss. A challenge that policy would
        # soften to WARN is not evidence, so it stays a failure here.
        result["status"] = "WARN" if result["status"] == "PASS" else "FAIL"
        result["message"] += " (second read; first read: " + ", ".join(cold) + ")"
        return result

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(one, specs))
    apply_space_group_rule(results)
    return build_report(results, now)


def config_from_env(env=os.environ) -> dict:
    policy = (env.get("SMOKE_CHALLENGE_POLICY") or "fail").strip().lower()
    try:
        ledger_max_age_hours = float(env.get("SMOKE_LEDGER_MAX_AGE_HOURS") or 24)
    except (ValueError, OverflowError):
        # Let the ledger check fail in the report without losing the other probes.
        ledger_max_age_hours = None
    return {
        "ledger_max_age_hours": ledger_max_age_hours,
        "challenge_policy": policy if policy in ("fail", "warn") else "fail",
        "attempts": max(1, int(env.get("SMOKE_ATTEMPTS") or 3)),
        "retry_delay": float(env.get("SMOKE_RETRY_DELAY") or 10),
        "timeout": float(env.get("SMOKE_TIMEOUT") or 30),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", default="smoke-report.json", help="where to write the JSON report")
    ap.add_argument("--report-only", action="store_true", help="always exit 0 (used for PR/dry runs)")
    args = ap.parse_args(argv)
    cfg = config_from_env()
    report = run(cfg)
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True)
    md = render_markdown(report)
    print(md)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(md)
    for r in report["failures"]:
        print("::error title=%s::%s" % (r["name"], r["message"]))
    for r in report["warnings"]:
        print("::warning title=%s::%s" % (r["name"], r["message"]))
    print("overall=%s failures=%d warnings=%d" % (report["overall"], len(report["failures"]), len(report["warnings"])))
    if args.report_only:
        return 0
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
