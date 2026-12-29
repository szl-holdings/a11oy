# SPDX-License-Identifier: Apache-2.0
"""Assemble a release-train snapshot from GitHub for a merge_group event.

Read-only: REST GETs and a GraphQL query, never mutations. API failures leave the corresponding
fact unknown, and unknown facts make admission fail closed.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Any

from .queue_membership import read_membership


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
    snap["snapshot_confirmed"] = False
    try:
        membership = read_membership(api, repo, target_branch, mg.get("base_sha"), mg.get("head_sha"), token)
        tip = membership["target_base_sha"]
        snap["target_base_sha"] = tip
        snap["membership"] = membership
        base_sha, head_sha = mg.get("base_sha"), mg.get("head_sha")
        _git("fetch", "--no-tags", "origin", f"+refs/heads/{target_branch}:refs/remotes/origin/{target_branch}")
        snap["head_descends_from_base"] = _is_ancestor(base_sha, head_sha)
        snap["base_descends_from_target_tip"] = base_sha == tip or _is_ancestor(tip, base_sha)
        snap["base_is_queue_commit"] = membership["base_is_queue_commit"]
        if snap["head_descends_from_base"] is not True:
            raise ValueError("group ancestry unavailable")
        observed = []
        for member in membership["members"]:
            n = member["number"]
            pr = _get(f"{api}/repos/{repo}/pulls/{n}", token)
            head = pr["head"]["sha"]
            if head != member["head_sha"] or not _is_ancestor(head, member["queue_head_sha"]):
                raise ValueError(f"pr_{n}_not_bound_to_queue_head")
            reviews = _reviews(api, repo, n, token)
            checks = _checks(api, repo, head, token)
            observed.append((n, pr, reviews, checks))
        group_checks = _checks(api, repo, head_sha, token)
        # Independently timed API reads must agree before evidence is admitted.
        for n, pr, reviews, checks in observed:
            again = _get(f"{api}/repos/{repo}/pulls/{n}", token)
            def binding(row):
                return (row.get("state"), row.get("draft"), row.get("updated_at"),
                        (row.get("head") or {}).get("sha"), (row.get("base") or {}).get("ref"))
            if binding(again) != binding(pr):
                raise ValueError(f"pr_{n}_changed_during_snapshot")
            if _reviews(api, repo, n, token) != reviews or _checks(api, repo, pr["head"]["sha"], token) != checks:
                raise ValueError(f"pr_{n}_evidence_changed_during_snapshot")
        if _checks(api, repo, head_sha, token) != group_checks:
            raise ValueError("group_checks_changed_during_snapshot")
        if read_membership(api, repo, target_branch, base_sha, head_sha, token) != membership:
            raise ValueError("queue_changed_during_snapshot")
        snap["batch"] = [{
            "number": n, "state": pr.get("state"), "draft": pr.get("draft"),
            "author": (pr.get("user") or {}).get("login"), "head_sha": pr["head"]["sha"],
            "base_ref": (pr.get("base") or {}).get("ref"),
            "reviews": [{"user": (r.get("user") or {}).get("login"), "state": r.get("state"),
                         "commit_id": r.get("commit_id")} for r in reviews],
            "checks": checks,
        } for n, pr, reviews, checks in observed]
        snap["merge_group_checks"] = group_checks
        snap["snapshot_confirmed"] = True
    except Exception as exc:  # noqa: BLE001
        snap["errors"].append(f"snapshot_unavailable:{type(exc).__name__}:{str(exc)[:160]}")
        snap["batch"] = None
        snap["merge_group_checks"] = []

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
