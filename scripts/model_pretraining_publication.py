# SPDX-License-Identifier: Apache-2.0
"""Classify an obsolete publisher attempt before the model delivery observer.

Only a *proven* pre-deploy supersession is inapplicable. On missing or
ambiguous evidence the independent live verifier still checks both origins.
"""
import json
import os
from pathlib import Path
import re
import subprocess

REPO = "szl-holdings/a11oy"
ADMISSION = "Admit the queued source before provider mutation"
OWNERSHIP = "Require main and classify current source ownership"
PREFLIGHT = "Classify the canonical runtime and converge configuration before deploy"
DEPLOY = "Deploy, source-bind, and attest exact surface"
NOTICE = "Skip a superseded source with a notice"


def supersession(run, page):
    """Classify only a complete, successful single-attempt job inventory."""
    jobs = page["jobs"]
    if not isinstance(jobs, list) or len(jobs) != page["total_count"]:
        return None
    names = {}
    for job in jobs:
        name = job["name"]
        if (name in names or job["run_id"] != run["id"]
                or job["run_attempt"] != run["run_attempt"]
                or job["head_sha"] != run["head_sha"]
                or job["head_branch"] != "main" or job["status"] != "completed"
                or job["workflow_name"] != run["name"]
                or job["conclusion"] not in ("skipped", "success")):
            return None
        names[name] = job
    if not {ADMISSION, PREFLIGHT, DEPLOY} <= names.keys():
        return None
    if names[ADMISSION]["conclusion"] != "success":
        return None
    ownership = [s for s in names[ADMISSION]["steps"] if s["name"] == OWNERSHIP]
    if len(ownership) != 1 or ownership[0]["conclusion"] != "success":
        return None
    # A reusable deployment that actually ran has nested job names. Never
    # exempt a partial publication or a source superseded *after* deployment.
    for name, job in names.items():
        if name.startswith(DEPLOY + " /"):
            return None
        if name not in (ADMISSION, PREFLIGHT) and job["conclusion"] != "skipped":
            return None
    preflight = names[PREFLIGHT]
    if preflight["conclusion"] == "skipped":
        # In automatic runs preflight is skipped after successful admission
        # only when main has advanced. Manual verification has a separate path.
        return "source-admission"
    notices = [step for step in preflight["steps"] if step["name"] == NOTICE]
    if len(notices) == 1 and notices[0]["conclusion"] == "success":
        return "preflight"
    return None


def classify(run, current):
    source = run["head_sha"]
    if (run["path"] != ".github/workflows/hf-sync.yml"
            or run["name"] != "Sync and Relock Canonical Hugging Face Space"
            or run["event"] not in ("push", "workflow_run")
            or run["head_repository"]["full_name"] != REPO
            or run["head_branch"] != "main" or run["conclusion"] != "success"
            or any(type(n) is not int or n < 1 for n in (run["id"], run["run_attempt"]))
            or not re.fullmatch("[a-f0-9]{40}", source)
            or not re.fullmatch("[a-f0-9]{40}", current) or current == source):
        return None
    # The previous step verified ancestry against this fetched protected ref.
    path = (f"repos/{REPO}/actions/runs/{run['id']}/attempts/"
            f"{run['run_attempt']}/jobs?per_page=100")
    result = subprocess.run(["gh", "api", path], check=True, timeout=15,
                            capture_output=True)
    return supersession(run, json.loads(result.stdout))


def main():
    env = os.environ
    try:
        run = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())["workflow_run"]
        current = subprocess.check_output(
            ["git", "rev-parse", "--verify", "refs/remotes/origin/main"], text=True
        ).strip()
        stage = classify(run, current)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        print("::warning::Cannot confirm supersession. Retaining live verification.")
        return
    if stage is None:
        return
    report = {
        "schema": "szl.model-pretraining-supersession/v1",
        "state": "SUPERSEDED_BEFORE_DEPLOY",
        "source": run["head_sha"], "protectedMain": current,
        "runId": run["id"], "attempt": run["run_attempt"], "stage": stage,
        "surface": env["SURFACE"], "liveChecked": False, "trainingAllowed": False,
    }
    output = Path("artifacts/model-pretraining") / f"live-{env['SURFACE']}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, sort_keys=True) + "\n")
    print(f"::notice::Superseded at {stage} before deployment. No live proof issued.")
    with open(env["GITHUB_OUTPUT"], "a") as stream:
        print("superseded=true", file=stream)


if __name__ == "__main__":
    main()
