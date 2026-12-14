#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Audit SZLHOLDINGS Hub and szl-holdings GitHub visibility against one policy.

The estate reached 334 models, 206 datasets, 92 Spaces and 262 GitHub repos with no
written visibility rule. On the Hub that shows as ad-hoc state: op1-r19 public while
op1-r20-shrink25 is private, storage-probe-public private, a Space named README. On
GitHub the opposite holds: 231 of 262 repos are public on purpose, because source, docs
and brand are published.

So the policy is per surface, with opposite defaults. Hub: private unless allowlisted.
GitHub: public unless named internal. This tool applies both and reports every repo that
disagrees with its tier.

Exit codes:
  0  every repo matches its tier
  1  drift found (the CI gate)
  2  the audit could not run

Usage:
  python tools/audit_org_alignment.py --snapshot snapshot.json
  python tools/audit_org_alignment.py --live --hf --github --json drift.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

POLICY = Path(__file__).resolve().parents[1] / "ops" / "org_alignment_policy.json"


def load_policy(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"AUDIT_UNREADABLE: {exc}", file=sys.stderr)
        raise SystemExit(2)


def surface_key(surface: str) -> str:
    if surface.startswith("hf"):
        return "hf"
    if surface.startswith("github"):
        return "github"
    return surface


def compile_surface(policy: dict, surface: str) -> tuple[list[tuple[str, list[re.Pattern]]], str]:
    spec = policy["surfaces"][surface]
    default = spec["default_tier"]
    tiers = spec["tiers"]
    order = [tier for tier in tiers if tier != default] + [default]
    compiled = [(tier, [re.compile(p) for p in tiers[tier]["match"]]) for tier in order]
    return compiled, default


def classify(name: str, compiled: list[tuple[str, list[re.Pattern]]], default: str) -> str:
    bare = name.rsplit("/", 1)[-1]
    for tier, patterns in compiled:
        if any(p.search(bare) for p in patterns):
            return tier
    return default


def snapshot_from_hub() -> list[dict]:
    from huggingface_hub import HfApi

    api = HfApi()
    rows = []
    for repo_type, lister in (
        ("model", lambda: api.list_models(author="SZLHOLDINGS", limit=None)),
        ("dataset", lambda: api.list_datasets(author="SZLHOLDINGS", limit=None)),
        ("space", lambda: api.list_spaces(author="SZLHOLDINGS", limit=None)),
    ):
        for repo in lister():
            rows.append(
                {
                    "surface": f"hf:{repo_type}",
                    "name": repo.id,
                    "private": bool(getattr(repo, "private", False)),
                }
            )
    return rows


def snapshot_from_github(org: str) -> list[dict]:
    import subprocess

    out = subprocess.run(
        ["gh", "api", f"orgs/{org}/repos?per_page=100&type=all", "--paginate"],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = []
    decoder = json.JSONDecoder()
    blob = out.stdout.strip()
    index = 0
    while index < len(blob):
        while index < len(blob) and blob[index] in " \n\r\t":
            index += 1
        if index >= len(blob):
            break
        chunk, index = decoder.raw_decode(blob, index)
        for repo in chunk:
            rows.append(
                {"surface": "github", "name": repo["name"], "private": bool(repo["private"])}
            )
    return rows


def audit(rows: list[dict], policy: dict) -> dict:
    compiled: dict[str, tuple[list[tuple[str, list[re.Pattern]]], str]] = {}
    tier_counts: dict[str, int] = {}
    exposed: list[dict] = []
    hidden: list[dict] = []

    for row in rows:
        surface = surface_key(row["surface"])
        if surface not in policy["surfaces"]:
            print(f"AUDIT_REFUSE: no policy for surface {surface}", file=sys.stderr)
            raise SystemExit(2)
        if surface not in compiled:
            compiled[surface] = compile_surface(policy, surface)
        rules, default = compiled[surface]
        tier = classify(row["name"], rules, default)
        tier_counts[f"{surface}:{tier}"] = tier_counts.get(f"{surface}:{tier}", 0) + 1

        should_be_private = tier in ("private", "archive")
        if should_be_private == row["private"]:
            continue
        record = {
            "surface": row["surface"],
            "repo": row["name"],
            "tier": tier,
            "actual_private": row["private"],
        }
        if row["private"] and not should_be_private:
            record["finding"] = "hidden_but_claimed"
            hidden.append(record)
        else:
            record["finding"] = "exposed_but_unclaimed"
            exposed.append(record)

    return {
        "schema": "szl.org-alignment-drift/v1",
        "policy_schema": policy["schema"],
        "repos_audited": len(rows),
        "tier_counts": dict(sorted(tier_counts.items())),
        "exposed_but_unclaimed": len(exposed),
        "hidden_but_claimed": len(hidden),
        "detail": {"exposed_but_unclaimed": exposed, "hidden_but_claimed": hidden},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, default=POLICY)
    parser.add_argument("--snapshot", type=Path, default=None)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--hf", action="store_true")
    parser.add_argument("--github", action="store_true")
    parser.add_argument("--org", default="szl-holdings")
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--max-print", type=int, default=20)
    args = parser.parse_args(argv)

    policy = load_policy(args.policy)

    rows: list[dict] = []
    if args.snapshot:
        try:
            data = json.loads(args.snapshot.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"SNAPSHOT_UNREADABLE: {exc}", file=sys.stderr)
            return 2
        rows = data.get("repos", data) if isinstance(data, dict) else data
    elif args.live:
        if args.hf:
            rows += snapshot_from_hub()
        if args.github:
            rows += snapshot_from_github(args.org)
    else:
        print("REFUSE: pass --snapshot or --live with --hf/--github", file=sys.stderr)
        return 2

    if not rows:
        print("REFUSE: no repos to audit", file=sys.stderr)
        return 2

    report = audit(rows, policy)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"repos audited        {report['repos_audited']}")
    for key, count in report["tier_counts"].items():
        print(f"  {key:<18} {count}")
    print(f"exposed, unclaimed   {report['exposed_but_unclaimed']}")
    print(f"hidden, claimed      {report['hidden_but_claimed']}")
    for record in report["detail"]["exposed_but_unclaimed"][: args.max_print]:
        print(f"  EXPOSED  {record['surface']:<12} {record['repo']}")
    for record in report["detail"]["hidden_but_claimed"][: args.max_print]:
        print(f"  HIDDEN   {record['surface']:<12} {record['repo']}")

    return 0 if not (report["exposed_but_unclaimed"] or report["hidden_but_claimed"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
