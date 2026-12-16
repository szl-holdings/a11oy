#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Open / update / close ONE GitHub issue for the smoke monitor (label smoke-alert).

* Uses only the workflow GITHUB_TOKEN (issues: write) through the preinstalled gh CLI.
* Dedupes by exact title: one open issue at a time. Repeats do not create new issues.
* Comments only when the failing set changes or a reminder is due (default 6 h),
  so a 15-minute schedule does not produce 96 comments a day.
* Closes the issue with a recovery comment when every check passes again.
* Never sets assignees, never requests reviewers, and strips '@' from all text so no
  mention can be produced from endpoint-supplied strings.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

TITLE = "[SMOKE ALERT] a11oy public journey monitor failing"
LABEL = "smoke-alert"
MARKER_RE = re.compile(r"<!-- smoke-monitor sig=([0-9a-f]*) notified=([0-9TZ:-]+) -->")
DEFAULT_REMINDER_HOURS = 6.0


def sanitize(text: str) -> str:
    """No mentions, ever: remove the @ character from anything we publish."""
    return str(text).replace("@", "(at)")


def marker(sig: str, now: datetime) -> str:
    return "<!-- smoke-monitor sig=%s notified=%s -->" % (sig, now.strftime("%Y-%m-%dT%H:%M:%SZ"))


def last_marker(issue: dict):
    """Return (sig, notified_dt) from the newest marker in body + comments, or (None, None)."""
    texts = [issue.get("body") or ""] + [c.get("body") or "" for c in issue.get("comments") or []]
    found = None
    for t in texts:
        for m in MARKER_RE.finditer(t):
            found = m
    if not found:
        return None, None
    return found.group(1), datetime.strptime(found.group(2), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def plan(report: dict, issue: dict | None, now: datetime, reminder_hours: float = DEFAULT_REMINDER_HOURS) -> dict:
    """Pure decision. action in: none | open | comment | recover."""
    failing = report.get("overall") == "FAIL"
    if failing and issue is None:
        return {"action": "open", "reason": "failures and no open smoke-alert issue"}
    if failing:
        sig, notified = last_marker(issue)
        if sig != report.get("signature"):
            return {"action": "comment", "reason": "failing set changed"}
        if notified is None or now - notified >= timedelta(hours=reminder_hours):
            return {"action": "comment", "reason": "reminder due (%gh)" % reminder_hours}
        return {"action": "none", "reason": "same failures, reminder not yet due"}
    if issue is not None:
        return {"action": "recover", "reason": "all checks passing; closing"}
    return {"action": "none", "reason": "healthy and no open issue"}


def render_failures(report: dict) -> str:
    rows = ["| check | detail |", "|---|---|"]
    for f in report.get("failures", []):
        rows.append("| %s | %s |" % (sanitize(f["name"]), sanitize(f["message"]).replace("|", "/")))
    return "\n".join(rows)


def render_body(report: dict, run_url: str, now: datetime, heading: str) -> str:
    warns = report.get("warnings", [])
    parts = [
        "**%s**" % heading,
        "",
        "Checked at %s UTC. Failing checks (%d):" % (report.get("checked_at", "?"), len(report.get("failures", []))),
        "",
        render_failures(report),
    ]
    if warns:
        parts += ["", "Warnings (not paging): " + "; ".join(sanitize(w["name"]) for w in warns)]
    parts += [
        "",
        "Run: " + sanitize(run_url),
        "",
        "Automated by the Synthetic Smoke Monitor workflow. One issue is kept open while checks fail; "
        "it comments when the failing set changes or every few hours, and closes itself on recovery. "
        "This is reachability and freshness monitoring, not a readiness attestation.",
        "",
        marker(report.get("signature", ""), now),
    ]
    return "\n".join(parts)


def _gh(args: list[str], stdin: str | None = None) -> str:
    proc = subprocess.run(["gh"] + args, input=stdin, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError("gh %s failed: %s" % (" ".join(args[:3]), proc.stderr.strip()[:300]))
    return proc.stdout


def find_open_issue(repo: str) -> dict | None:
    """Exact-title match among ALL open issues, labelled or not (one alert issue).

    If the match lacks the smoke-alert label (label creation failed earlier, or a
    person opened it by hand), the label is added so later runs stay consistent.
    """
    rows = json.loads(_gh(["issue", "list", "--repo", repo, "--state", "open", "--limit", "100",
                           "--search", 'in:title "%s"' % TITLE, "--json", "number,title,labels"]))
    matches = sorted((r for r in rows if r.get("title") == TITLE), key=lambda r: r["number"])
    if not matches:
        return None
    row = matches[0]
    if LABEL not in {(lab or {}).get("name") for lab in row.get("labels") or []}:
        ensure_label(repo)
        _gh(["issue", "edit", str(row["number"]), "--repo", repo, "--add-label", LABEL])
    return json.loads(_gh(["issue", "view", str(row["number"]), "--repo", repo,
                           "--json", "number,body,comments"]))


def ensure_label(repo: str) -> None:
    try:
        _gh(["label", "create", LABEL, "--repo", repo, "--color", "ededed",
             "--description", "Automated smoke monitor alert"])
    except RuntimeError:
        pass  # already exists (or no permission to create; issue create will say so)


def apply(action: str, report: dict, issue: dict | None, repo: str, run_url: str, now: datetime) -> str:
    if action == "open":
        ensure_label(repo)
        body = render_body(report, run_url, now, "Smoke monitor is failing")
        out = _gh(["issue", "create", "--repo", repo, "--title", TITLE, "--label", LABEL, "--body-file", "-"], body)
        return out.strip()
    num = str(issue["number"])
    if action == "comment":
        body = render_body(report, run_url, now, "Still failing / changed")
        _gh(["issue", "comment", num, "--repo", repo, "--body-file", "-"], body)
        return "commented on #" + num
    if action == "recover":
        body = "**Recovered.** All smoke checks passed at %s UTC. Closing.\n\nRun: %s\n\n%s" % (
            report.get("checked_at", "?"), sanitize(run_url), marker("", now))
        _gh(["issue", "comment", num, "--repo", repo, "--body-file", "-"], body)
        _gh(["issue", "close", num, "--repo", repo, "--reason", "completed"])
        return "closed #" + num
    return "no-op"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", required=True)
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--run-url", default="")
    ap.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT", ""), help="file to append action=... notify=...")
    ap.add_argument("--reminder-hours", type=float, default=DEFAULT_REMINDER_HOURS)
    ap.add_argument("--dry-run", action="store_true", help="print the plan, touch nothing")
    args = ap.parse_args(argv)
    with open(args.report, encoding="utf-8") as fh:
        report = json.load(fh)
    now = datetime.now(timezone.utc)
    issue = None if args.dry_run else find_open_issue(args.repo)
    decision = plan(report, issue, now, args.reminder_hours)
    print("plan: %s (%s)%s" % (decision["action"], decision["reason"], " [dry-run]" if args.dry_run else ""))
    result = "dry-run"
    if not args.dry_run:
        result = apply(decision["action"], report, issue, args.repo, args.run_url, now)
        print("result:", result)
    notify = decision["action"] in ("open", "comment", "recover") and not args.dry_run
    if args.output:
        with open(args.output, "a", encoding="utf-8") as fh:
            fh.write("action=%s\nnotify=%s\n" % (decision["action"], "true" if notify else "false"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
