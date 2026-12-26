# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Workflow contract: merge_group triggers, per-workflow checks, queue: max rule."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import a11oy_release_admission as ra  # noqa: E402

WF = ROOT / ".github" / "workflows" / "release-admission-contract.yml"


def test_repo_workflow_contract_passes():
    problems = ra.lint_repo(ROOT, ra.load_config(ROOT))
    if problems:
        raise AssertionError("\n".join(problems))


def test_release_workflow_triggers_on_merge_group_checks_requested():
    doc = yaml.safe_load(WF.read_text())
    on = doc.get("on", doc.get(True))
    assert on["merge_group"]["types"] == ["checks_requested"]
    assert on["merge_group"]["branches"] == ["main"]
    assert "pull_request" in on
    # merge_group must not inherit pull_request path filters (GitHub ignores them; we keep it explicit)
    assert "paths" not in on["merge_group"]


def test_per_workflow_checks_are_retained_as_separate_jobs():
    doc = yaml.safe_load(WF.read_text())
    names = [j["name"] for j in doc["jobs"].values()]
    cfg = ra.load_config(ROOT)
    assert names == cfg["required_checks"]
    assert len(set(names)) == len(names) >= 3
    # no job is an omnibus that "needs" every other job and replaces them
    assert all("needs" not in j for j in doc["jobs"].values())


def test_merge_group_runs_are_never_cancelled():
    doc = yaml.safe_load(WF.read_text())
    expr = str(doc["concurrency"]["cancel-in-progress"])
    assert "pull_request" in expr and expr.strip() != "True"


GOOD_REQUIRED = """
on:
  pull_request:
  merge_group:
    types: [checks_requested]
jobs:
  a: {name: A, runs-on: ubuntu-latest, steps: [{run: "true"}]}
"""


def test_lint_flags_missing_merge_group_and_bad_types():
    assert ra.lint_workflow("x.yml", GOOD_REQUIRED, required=True, declared_delayed=False) == []
    missing = "on:\n  pull_request:\njobs: {}\n"
    assert any("lacks merge_group" in p for p in ra.lint_workflow("x.yml", missing, required=True, declared_delayed=False))
    bare = "on:\n  pull_request:\n  merge_group:\njobs: {}\n"
    assert any("checks_requested" in p for p in ra.lint_workflow("x.yml", bare, required=True, declared_delayed=False))
    cancel = GOOD_REQUIRED + "concurrency: {group: g, cancel-in-progress: true}\n"
    assert any("cancel-in-progress" in p for p in ra.lint_workflow("x.yml", cancel, required=True, declared_delayed=False))


DELAYED_QUEUE_MAX = """
on: workflow_dispatch
jobs:
  promote:
    runs-on: ubuntu-latest
    environment: production
    concurrency:
      group: prod-promote
      queue: max
    steps: [{run: "echo deploy"}]
"""

DELAYED_QUEUE_MAX_GUARDED = DELAYED_QUEUE_MAX.replace(
    'steps: [{run: "echo deploy"}]',
    'steps: [{run: "python a11oy_release_admission.py revalidate --authorization auth.json '
    '--target-base-sha $BASE --candidate-head-sha $HEAD  # authorization_expires_at"}]')


def test_queue_max_on_delayed_authorization_requires_expiry_and_revalidation():
    problems = ra.lint_workflow("p.yml", DELAYED_QUEUE_MAX, required=False, declared_delayed=False)
    assert len(problems) == 1 and "queue: max" in problems[0]
    assert ra.lint_workflow("p.yml", DELAYED_QUEUE_MAX_GUARDED, required=False, declared_delayed=False) == []
    # queue: max on an ordinary (non-authorization) job is not this rule's business
    plain = DELAYED_QUEUE_MAX.replace("    environment: production\n", "")
    assert ra.lint_workflow("p.yml", plain, required=False, declared_delayed=False) == []
    # a workflow declared as delayed authorization is checked even without environment:
    assert ra.lint_workflow("p.yml", plain, required=False, declared_delayed=True)


def test_no_workflow_in_repo_uses_unguarded_queue_max_for_authorization():
    hits = [p for p in ra.lint_repo(ROOT, {"required_workflows": []}) if "queue: max" in p]
    assert hits == []


def test_lint_cli_reports_pass(capsys):
    rc = ra.main(["lint-workflows", "--root", str(ROOT)])
    out = capsys.readouterr().out
    assert rc == 0 and '"workflow_contract": "PASS"' in out
