# SPDX-License-Identifier: Apache-2.0
"""Audit workflow concurrency for unsafe queueing of delayed authorization jobs.

``concurrency.queue: max`` keeps up to 100 pending runs instead of replacing the
single pending run. For a job that waits on a delayed authorization (a protected
``environment`` or a deployment/promotion), a run can sit queued until its
authorization expires and then execute with stale authorization. Until expiry
and revalidation at execution time are implemented for such a job, ``queue: max``
is refused there. The audit also reports ``queue: max`` elsewhere as a warning.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

DELAYED_HINT = re.compile(r"authori[sz]|approval|operator|deploy|promot|release|publish|rollout|canary", re.I)


def _on(doc: dict[str, Any]) -> Any:
    return doc.get("on", doc.get(True))


def _concurrency_entries(doc: dict[str, Any]) -> list[tuple[str, Any, dict[str, Any] | None]]:
    out = []
    if "concurrency" in doc:
        out.append(("<workflow>", doc["concurrency"], None))
    for name, job in (doc.get("jobs") or {}).items():
        if isinstance(job, dict) and "concurrency" in job:
            out.append((str(name), job["concurrency"], job))
    return out


def _delayed(doc: dict[str, Any], job: dict[str, Any] | None, path: Path) -> bool:
    jobs = [job] if job is not None else [j for j in (doc.get("jobs") or {}).values() if isinstance(j, dict)]
    for j in jobs:
        if "environment" in j:
            return True
    text = path.name + " " + str(doc.get("name", ""))
    if job is not None:
        text += " " + str(job.get("name", ""))
    return bool(DELAYED_HINT.search(text))


def audit_workflows(workflows_dir: str | Path) -> dict[str, Any]:
    if yaml is None:
        raise RuntimeError("PyYAML is required for the concurrency audit")
    findings: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    scanned = 0
    merge_group = 0
    pr_without_merge_group: list[str] = []
    for path in sorted(Path(workflows_dir).glob("*.y*ml")):
        scanned += 1
        text = path.read_text(encoding="utf-8")
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            findings.append({"workflow": path.name, "code": "WORKFLOW_UNPARSEABLE", "detail": str(exc)[:200]})
            continue
        if not isinstance(doc, dict):
            continue
        on = _on(doc)
        triggers = set(on.keys()) if isinstance(on, dict) else set(on if isinstance(on, list) else [on])
        if "merge_group" in triggers:
            merge_group += 1
        elif "pull_request" in triggers or "pull_request_target" in triggers:
            pr_without_merge_group.append(path.name)
        for scope, conc, job in _concurrency_entries(doc):
            if isinstance(conc, dict) and str(conc.get("queue", "")).strip().lower() == "max":
                item = {"workflow": path.name, "scope": scope, "queue": "max"}
                if _delayed(doc, job, path):
                    findings.append(dict(item, code="QUEUE_MAX_ON_DELAYED_AUTHORIZATION_JOB"))
                else:
                    warnings.append(dict(item, code="QUEUE_MAX_PRESENT"))
        # Text fallback catches queue: max hidden from the parser (e.g. inside anchors it did not resolve).
        if re.search(r"^\s*queue:\s*['\"]?max['\"]?\s*(#.*)?$", text, re.M) and not any(
            f["workflow"] == path.name for f in findings + warnings
        ):
            findings.append({"workflow": path.name, "scope": "text", "code": "QUEUE_MAX_UNRESOLVED"})
    return {
        "schema": "szl.p1.concurrency-audit.v1",
        "workflows_scanned": scanned,
        "merge_group_workflows": merge_group,
        "pull_request_workflows_without_merge_group": pr_without_merge_group,
        "violations": findings,
        "warnings": warnings,
        "ok": not findings,
    }
