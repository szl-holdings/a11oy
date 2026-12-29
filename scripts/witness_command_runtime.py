#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify /command against the eight public responses seen in the same load."""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.witness_command_release import InlineScripts, ORIGIN, require_revision

BUILD = "/api/build-info"
HEALTH = "/api/a11oy/healthz"
PATHS = (BUILD, HEALTH, "/api/a11oy/v1/llm/sovereign/health", "/api/a11oy/v1/energy/operator/status",
         "/api/a11oy/v1/ledger", "/api/a11oy/v1/signing-status",
         "/api/a11oy/v1/brain/command", "/api/a11oy/v1/command-centre/inventory")
ASSETS = ("/assets/szl-flow.css", "/assets/szl-holo-v2.css",
          "/assets/szl-flow.js", "/assets/szl-holo-v2.js")
ALLOWED = {ORIGIN + path: path for path in (*PATHS, *ASSETS, "/command")}
LIMIT = 2_000_000


def accepted(status, mime, body):
    return (
        type(status) is int and 200 <= status < 300
        and isinstance(mime, str) and mime.split(";", 1)[0].strip().lower() == "application/json"
        and isinstance(body, dict)
    )


def response_object(response, raw):
    if len(raw) > LIMIT:
        raise ValueError("BODY_TOO_LARGE")
    data = json.loads(raw.decode("utf-8"))
    if not accepted(response.status, response.headers.get("content-type"), data):
        raise ValueError("INVALID_READ")
    return data


def check(rows, text, responses, revision):
    paths = [row["path"] for row in rows]
    if paths != list(PATHS) or len(paths) != len(set(paths)):
        raise ValueError("WRONG_SOURCE_ROWS")
    if set(responses) != set(PATHS):
        raise ValueError("INCOMPLETE_RESPONSE_SET")
    if not text.startswith(f"{len(responses)} of {len(PATHS)} sources returned a JSON object "):
        raise ValueError("WRONG_RESPONSE_COUNT")
    require_revision(responses[BUILD], revision)
    if revision not in rows[0]["detail"]:
        raise ValueError("RENDERED_REVISION_MISMATCH")
    health = responses[HEALTH].get("operational_readiness")
    if not isinstance(health, dict):
        raise ValueError("MISSING_HEALTH")
    verdict = health.get("status")
    if verdict not in ("READY", "NOT_READY", "UNAVAILABLE") or rows[1]["label"] != verdict:
        raise ValueError("WRONG_HEALTH_VERDICT")
    codes = health.get("service_blockers")
    if not isinstance(codes, list) or not all(isinstance(c, str) and c.strip() for c in codes):
        raise ValueError("MISSING_BLOCKER_LIST")
    parts = rows[1]["detail"].split(" \u00b7 ")
    expected = [f"{len(codes)} service blocker" + ("" if len(codes) == 1 else "s")]
    if codes:
        names = [c.strip() for c in codes[:8]]
        if len(codes) > 8:
            names.append(f"+{len(codes) - 8} more")
        expected.append(", ".join(names))
    if parts[1:1 + len(expected)] != expected:
        raise ValueError("WRONG_SERVICE_BLOCKERS")
    model, operator = responses[PATHS[2]], responses[PATHS[3]]
    if not isinstance(model.get("state"), str) or not model["state"] or rows[2]["label"] != model["state"]:
        raise ValueError("WRONG_INFERENCE_STATE")
    lifecycle = operator.get("lifecycle_state")
    if lifecycle not in ("STARTING", "RUNNING", "STOPPING", "STOPPED") or rows[3]["label"] != lifecycle:
        raise ValueError("WRONG_OPERATOR_STATE")
    for record, index, keys in (
        (model, 2, (("endpoint_reachable", "Endpoint reachable"), ("model_ready", "model ready"),
                    ("operational", "operational"), ("inference_receipted", "receipt confirmed"))),
        (operator, 3, (("running", "Running"), ("stub_mode", "simulation"), ("window_fresh", "fresh window"))),
    ):
        segments = rows[index]["detail"].split(" \u00b7 ")
        for key, caption in keys:
            value = record.get(key)
            shown = str(value).lower() if isinstance(value, bool) else "NOT SUPPLIED"
            if f"{caption} {shown}" not in segments:
                raise ValueError("WRONG_RUNTIME_FIELD")
    return {"read_count": len(responses), "service_blocker_count": len(codes),
            "reported_readiness": verdict}


def sample(page, responses, revision):
    body = page.locator("#observed-body")
    body.locator("tr th").first.wait_for(timeout=16000)
    rows = body.locator("tr").evaluate_all("""items => items.map(row => ({
      path: row.querySelector('th .obs-src').textContent,
      label: row.querySelector('.obs-label').textContent,
      detail: row.cells[2].firstChild.textContent
    }))""")
    return check(rows, page.locator("#observed-status").text_content(), responses, revision)


def observe(browser, revision, report):
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    responses, faults = {}, []
    page.on("pageerror", lambda _: faults.append("PAGE_ERROR"))
    context.route_web_socket("**/*", lambda socket: socket.close())
    local = (ROOT / "pages/command-center.html").read_text(encoding="utf-8")
    scripts = InlineScripts(local).scripts

    def guard(route):
        request = route.request
        path = ALLOWED.get(request.url)
        if request.method != "GET":
            faults.append("UNEXPECTED_METHOD")
            return route.abort()
        if not path:
            # The edge adds widgets. No widget, analytics or off-origin request is relayed.
            report["excluded_gets"] += 1
            if request.resource_type in ("xhr", "fetch") and request.url.startswith(ORIGIN + "/api/"):
                faults.append("UNEXPECTED_API")
            return route.abort()
        try:
            res = route.fetch(max_redirects=0, timeout=15000)
            if res.status != 200:
                raise ValueError("PUBLIC_GET_FAILED")
            raw = res.body()
            if len(raw) > LIMIT:
                raise ValueError("BODY_TOO_LARGE")
            if path == "/command":
                received = InlineScripts(raw.decode("utf-8")).scripts
                if not scripts or any(script not in received for script in scripts):
                    raise ValueError("SCRIPT_MISMATCH")
                report["html_sha256"] = hashlib.sha256(raw).hexdigest()
            if path in PATHS:
                if path in responses:
                    raise ValueError("DUPLICATE_READ")
                responses[path] = response_object(res, raw)
            route.fulfill(response=res, body=raw)
        except Exception as exc:
            faults.append(error_code(exc))
            route.abort()

    def source():
        res = context.request.get(ORIGIN + BUILD, max_redirects=0, timeout=15000)
        data = response_object(res, res.body())
        require_revision(data, revision)
        return data["build"]["revision"]

    try:
        context.route("**/*", guard)
        report["before"] = source()
        try:
            page.goto(ORIGIN + "/command", wait_until="domcontentloaded", timeout=30000)
            report.update(sample(page, responses, revision))
        except Exception:
            if faults:
                raise ValueError(faults[0]) from None
            raise
        for width in (1280, 390, 320):
            page.set_viewport_size({"width": width, "height": 840})
            if page.locator(".obs-scroll").evaluate("e => e.scrollWidth > e.clientWidth"):
                raise ValueError("OBSERVATION_OVERFLOW")
            report["widths"].append(width)
        report["after"] = source()
        if faults:
            raise ValueError(faults[0])
    finally:
        context.close()


def error_code(exc):
    return str(exc) if re.fullmatch(r"[A-Z_]{3,64}", str(exc)) else "RUNTIME_CHECK_FAILED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-source", required=True)
    parser.add_argument("--output", type=Path, default=Path("command-runtime-evidence"))
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.expected_source):
        parser.error("A full lowercase revision is required")
    args.output.mkdir(parents=True, exist_ok=False)
    report = {"state": "FAIL", "expected": args.expected_source, "production_ready": False,
              "scope": "Public /command display and reported status only", "excluded_gets": 0, "widths": []}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                observe(browser, args.expected_source, report)
            finally:
                browser.close()
        report["state"] = "PASS"
    except Exception as exc:
        report["error"] = error_code(exc)
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    encoded = json.dumps(report, indent=2)
    (args.output / "runtime.json").write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return int(report["state"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
