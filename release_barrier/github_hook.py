# SPDX-License-Identifier: Apache-2.0
"""Assemble a release-train snapshot from GitHub for a merge_group event.

Read-only: uses GET requests only. Any API failure leaves the corresponding
fact unknown, and unknown facts make admission fail closed.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any

QUEUE_REF = re.compile(r"^refs/heads/gh-readonly-queue/(?P<base>.+)/pr-(?P<pr>\d+)-(?P<sha>[0-9a-f]{40})$")


def _get(url: str, token: str) -> Any:
    req = urllib.request.Request(url, method="GET", headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "szl-p1-release-train",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _is_ancestor(a: str, b: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b]).returncode == 0


def _reviews(api: str, repo: str, number: int, token: str) -> list[dict[str, Any]]:
    """Keep review order across pages. Never return a partial approval history."""
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        rows = _get(f"{api}/repos/{repo}/pulls/{number}/reviews?per_page=100&page={page}", token)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("invalid review page")
        out.extend(rows)
        if len(rows) < 100:
            return out
        page += 1


def _checks(api: str, repo: str, sha: str, token: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        data = _get(f"{api}/repos/{repo}/commits/{sha}/check-runs?per_page=100&page={page}&filter=all", token)
        runs = data.get("check_runs", [])
        for c in runs:
            out.append({"name": c.get("name"), "head_sha": c.get("head_sha"), "status": c.get("status"),
                        "conclusion": c.get("conclusion"), "completed_at": c.get("completed_at"),
                        "started_at": c.get("started_at"), "suite_id": (c.get("check_suite") or {}).get("id")})
        if len(runs) < 100:
            return out
        page += 1


def build_merge_group_snapshot(event: dict[str, Any], *, repo: str, token: str, target_branch: str = "main",
                              api: str = "https://api.github.com") -> dict[str, Any]:
    mg = event.get("merge_group") or {}
    snap: dict[str, Any] = {
        "target_branch": target_branch,
        "merge_group": {k: mg.get(k) for k in ("head_ref", "head_sha", "base_ref", "base_sha")},
        "checked_out_sha": _git("rev-parse", "HEAD"),
        "batch": None,
        "merge_group_checks": [],
        "errors": [],
    }
    try:
        tip = _get(f"{api}/repos/{repo}/git/ref/heads/{target_branch}", token)["object"]["sha"]
        snap["target_base_sha"] = tip
    except Exception as exc:  # noqa: BLE001
        snap["errors"].append(f"target_base_unavailable:{type(exc).__name__}")
        tip = None
    base_sha, head_sha = mg.get("base_sha"), mg.get("head_sha")
    try:
        _git("fetch", "--no-tags", "origin", f"+refs/heads/{target_branch}:refs/remotes/origin/{target_branch}")
        snap["head_descends_from_base"] = _is_ancestor(base_sha, head_sha)
        if tip:
            snap["base_descends_from_target_tip"] = base_sha == tip or _is_ancestor(tip, base_sha)
        # A stacked queue base is itself a merge of queued PRs: it has more than one parent
        # or is reachable from the queue head but is not the target tip.
        snap["base_is_queue_commit"] = bool(tip and base_sha != tip and _is_ancestor(tip, base_sha)
                                            and _is_ancestor(base_sha, head_sha))
    except Exception as exc:  # noqa: BLE001
        snap["errors"].append(f"ancestry_unavailable:{type(exc).__name__}")

    # Batch membership: commits in base..head; each non-merge commit maps to the PR that introduced it,
    # and merge commits (merge method "merge") name the PR in their subject.
    numbers: list[int] = []
    try:
        subjects = _git("log", "--format=%s", f"{base_sha}..{head_sha}").splitlines()
        for s in subjects:
            m = re.search(r"\(#(\d+)\)\s*$", s) or re.match(r"Merge pull request #(\d+) ", s)
            if m and int(m.group(1)) not in numbers:
                numbers.append(int(m.group(1)))
        q = QUEUE_REF.match(str(mg.get("head_ref") or ""))
        if q and int(q.group("pr")) not in numbers:
            numbers.append(int(q.group("pr")))
    except Exception as exc:  # noqa: BLE001
        snap["errors"].append(f"batch_commits_unavailable:{type(exc).__name__}")
    batch = []
    for n in numbers:
        try:
            pr = _get(f"{api}/repos/{repo}/pulls/{n}", token)
            reviews = _reviews(api, repo, n, token)
            head = pr["head"]["sha"]
            batch.append({
                "number": n,
                "state": pr.get("state"),
                "draft": pr.get("draft"),
                "author": (pr.get("user") or {}).get("login"),
                "head_sha": head,
                "base_ref": (pr.get("base") or {}).get("ref"),
                "reviews": [{"user": (r.get("user") or {}).get("login"), "state": r.get("state"),
                             "commit_id": r.get("commit_id")} for r in reviews],
                "checks": _checks(api, repo, head, token),
            })
        except Exception as exc:  # noqa: BLE001
            snap["errors"].append(f"pr_{n}_unavailable:{type(exc).__name__}")
    if numbers and len(batch) == len(numbers):
        snap["batch"] = batch
    try:
        snap["merge_group_checks"] = _checks(api, repo, head_sha, token)
    except Exception as exc:  # noqa: BLE001
        snap["errors"].append(f"merge_group_checks_unavailable:{type(exc).__name__}")
    return snap


def from_environment(event_path: str | None = None) -> dict[str, Any]:
    event_path = event_path or os.environ["GITHUB_EVENT_PATH"]
    with open(event_path, encoding="utf-8") as fh:
        event = json.load(fh)
    return build_merge_group_snapshot(
        event,
        repo=os.environ["GITHUB_REPOSITORY"],
        token=os.environ["GITHUB_TOKEN"],
        target_branch=os.environ.get("P1_TARGET_BRANCH", "main"),
        api=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
    )
