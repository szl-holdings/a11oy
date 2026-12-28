# SPDX-License-Identifier: Apache-2.0
"""Release train admission for batched, independently approved PRs.

Evaluates a merge group (GitHub's synthetic queue commit built on the real
target base) or a pull request. It never merges, approves, or deploys.

Rules (all fail closed):

* The merge group must target the real target branch and be built on the
  current target-base tip, or on an earlier queue commit that itself descends
  from that tip. A group built on an older base is stale.
* The checked-out commit must be the merge-group head, and that head must
  descend from the merge-group base.
* Every batched PR must be independently approved, and the approval must be
  bound to the PR's exact current head SHA (exact-head).
* Every batched PR must be green on its exact head for every required
  per-workflow check. Checks are evaluated one workflow at a time and reported
  individually; there is no aggregate that can hide a missing, skipped,
  cancelled, or failed check.
* The merge-group commit must itself carry every required per-workflow check.
"""
from __future__ import annotations

import re
from typing import Any

SHA_RE = re.compile(r"^[0-9a-f]{40}$")

# Required status checks on main (rulesets series-a-default-branch and
# wave4-main-status-checks), mapped to the workflow that produces each.
REQUIRED_CHECKS: dict[str, str] = {
    "Frontier model admission + HF estate honesty (pytest, offline)": ".github/workflows/tests.yml",
    "Proof-to-Discovery engine (pytest, offline)": ".github/workflows/tests.yml",
    "Product, GitHub, Hub, and proof topology": ".github/workflows/public-estate-contract.yml",
    "Protected base matches immutable HF repository": ".github/workflows/hf-module-drift.yml",
    "Banned-token scan (Doctrine v7 \u00a71)": ".github/workflows/doctrine-grep.yml",
    "overclaim / Governed surfaces are honest (Theorem U citation rule)": ".github/workflows/overclaim-guard.yml",
    "trusted-contract": ".github/workflows/wave4-trusted-contract-pr-v1.yml",
}

PASSING = frozenset({"success"})
NOT_GREEN = {
    "failure": "FAILED",
    "timed_out": "FAILED",
    "action_required": "FAILED",
    "startup_failure": "FAILED",
    "cancelled": "CANCELLED",
    "skipped": "SKIPPED",
    "neutral": "NEUTRAL",
    "stale": "STALE",
}


def _sha(v: Any) -> bool:
    return isinstance(v, str) and bool(SHA_RE.match(v))


def evaluate_checks(checks: Any, head_sha: str, required: dict[str, str] | None = None,
                    *, merge_group: bool = False) -> list[dict[str, Any]]:
    """Return one row per required check, keeping each workflow's result separate."""
    required = REQUIRED_CHECKS if required is None else required
    rows: list[dict[str, Any]] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for c in checks or []:
        if isinstance(c, dict) and isinstance(c.get("name"), str):
            by_name.setdefault(c["name"], []).append(c)
    for name, workflow in required.items():
        found = by_name.get(name, [])
        row: dict[str, Any] = {"check": name, "workflow": workflow, "head_sha": head_sha}
        if not found:
            row.update(result="MISSING", green=False)
            rows.append(row)
            continue
        exact = [c for c in found if c.get("head_sha") == head_sha]
        if not exact:
            row.update(result="NOT_EXACT_HEAD", green=False,
                       observed_heads=sorted({str(c.get("head_sha")) for c in found}))
            rows.append(row)
            continue
        # Queued jobs may have neither timestamp. A completed sibling cannot clear them.
        if any(c.get("status") != "completed" or not c.get("conclusion") for c in exact):
            row.update(result="PENDING", green=False)
            rows.append(row)
            continue
        exact.sort(key=lambda c: (str(c.get("completed_at") or c.get("started_at") or ""),
                                  c["conclusion"] not in PASSING))
        latest = exact[-1]
        if merge_group:
            # Native and companion workflows can emit the same context on the queue SHA.
            # Allow a rerun within a suite, but require each suite's latest result to pass.
            suites = {c.get("suite_id") or ("unknown", i): c for i, c in enumerate(exact)}
            latest = next((c for c in suites.values() if c["conclusion"] not in PASSING), latest)
        concl = latest["conclusion"]
        if concl in PASSING:
            row.update(result="GREEN", green=True)
        else:
            row.update(result=NOT_GREEN.get(str(concl), "NOT_GREEN"), green=False, conclusion=concl)
        rows.append(row)
    return rows


def evaluate_pr(pr: dict[str, Any], required: dict[str, str] | None = None) -> dict[str, Any]:
    reasons: list[str] = []
    head = pr.get("head_sha")
    if not _sha(head):
        reasons.append("BAD_HEAD_SHA")
    if pr.get("state", "open") != "open":
        reasons.append("PR_NOT_OPEN")
    if pr.get("draft") is True:
        reasons.append("PR_IS_DRAFT")
    latest: dict[str, dict[str, Any]] = {}
    for rv in pr.get("reviews") or []:
        if not isinstance(rv, dict):
            continue
        user = str(rv.get("user") or "")
        if rv.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user] = rv
    approved_exact = sorted(
        u for u, rv in latest.items()
        if rv.get("state") == "APPROVED" and rv.get("commit_id") == head and u and u != pr.get("author")
    )
    self_approved_only = not approved_exact and any(
        rv.get("state") == "APPROVED" and u == pr.get("author") for u, rv in latest.items()
    )
    if any(rv.get("state") == "CHANGES_REQUESTED" for rv in latest.values()):
        reasons.append("CHANGES_REQUESTED")
    if not approved_exact:
        any_other_approval = any(
            rv.get("state") == "APPROVED" and u != pr.get("author") for u, rv in latest.items()
        )
        if self_approved_only and not any_other_approval:
            reasons.append("NOT_INDEPENDENTLY_APPROVED")
        else:
            reasons.append("APPROVAL_NOT_ON_EXACT_HEAD" if any_other_approval else "NOT_INDEPENDENTLY_APPROVED")
    rows = evaluate_checks(pr.get("checks"), head, required)
    if not all(r["green"] for r in rows):
        reasons.append("PR_NOT_GREEN_ON_EXACT_HEAD")
    return {
        "number": pr.get("number"),
        "head_sha": head,
        "base_ref": pr.get("base_ref"),
        "approved_on_exact_head_by": approved_exact,
        "checks": rows,
        "admitted": not reasons,
        "reasons": reasons,
    }


def evaluate_merge_group(payload: dict[str, Any], required: dict[str, str] | None = None) -> dict[str, Any]:
    """Evaluate a merge_group snapshot assembled by the workflow hook."""
    reasons: list[str] = []
    if payload.get("snapshot_confirmed") is not True:
        reasons.append("SNAPSHOT_NOT_CONFIRMED")
    if payload.get("errors"):
        reasons.append("SNAPSHOT_ERRORS")
    target = payload.get("target_branch", "main")
    mg = payload.get("merge_group") or {}
    base_ref = mg.get("base_ref")
    base_sha = mg.get("base_sha")
    head_sha = mg.get("head_sha")
    target_tip = payload.get("target_base_sha")
    checked_out = payload.get("checked_out_sha")

    if base_ref not in (f"refs/heads/{target}", target):
        reasons.append("MERGE_GROUP_WRONG_TARGET_BRANCH")
    if not (_sha(base_sha) and _sha(head_sha) and _sha(target_tip)):
        reasons.append("BAD_COMMIT_SHA")
    else:
        if checked_out != head_sha:
            reasons.append("CHECKED_OUT_SHA_IS_NOT_MERGE_GROUP_HEAD")
        if payload.get("head_descends_from_base") is not True:
            reasons.append("MERGE_GROUP_HEAD_NOT_DESCENDED_FROM_BASE")
        if base_sha != target_tip:
            stacked = payload.get("base_is_queue_commit") is True and payload.get("base_descends_from_target_tip") is True
            if not stacked:
                reasons.append("MERGE_GROUP_BASE_IS_NOT_REAL_TARGET_BASE")

    prs = payload.get("batch")
    pr_results = []
    if not isinstance(prs, list) or not prs:
        reasons.append("BATCH_MEMBERSHIP_UNKNOWN")
    else:
        for pr in prs:
            res = evaluate_pr(pr, required)
            pr_results.append(res)
            if not res["admitted"]:
                reasons.append(f"PR_{res['number']}_NOT_ADMITTED")
            if pr.get("base_ref") not in (target, f"refs/heads/{target}"):
                reasons.append(f"PR_{res['number']}_TARGETS_OTHER_BRANCH")

    mg_rows = evaluate_checks(payload.get("merge_group_checks"), head_sha, required, merge_group=True)
    if not all(r["green"] for r in mg_rows):
        reasons.append("MERGE_GROUP_REQUIRED_CHECKS_NOT_GREEN")

    return {
        "schema": "szl.p1.release-train.admission.v1",
        "event": "merge_group",
        "target_branch": target,
        "merge_group_head_sha": head_sha,
        "merge_group_base_sha": base_sha,
        "target_base_sha": target_tip,
        "batch": pr_results,
        "merge_group_checks": mg_rows,
        "admitted": not reasons,
        "reasons": reasons,
    }
