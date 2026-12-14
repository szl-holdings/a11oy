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

The published surface that already existed when the rule was written is frozen in
ops/hf_published_baseline.txt rather than re-litigated, because unpublishing a repository
is irreversible once mirrors, cards and CI point at it. The baseline can only shrink: a
baseline entry that is now private is reported as narrowing, and anything public that is
neither allowlisted nor in the baseline is drift.

Usage:
  python tools/audit_org_alignment.py --snapshot snapshot.json
  python tools/audit_org_alignment.py --live --hf --github --json drift.json
  python tools/audit_org_alignment.py --live --hf --write-baseline
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "ops" / "org_alignment_policy.json"
BASELINE = ROOT / "ops" / "hf_published_baseline.txt"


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
    order = [tier for tier in tiers if tier != default and "match" in tiers[tier]] + [default]
    compiled = [(tier, [re.compile(p) for p in tiers[tier]["match"]]) for tier in order]
    return compiled, default


HF_SURFACES = {"hf:model", "hf:dataset", "hf:space"}


def identity(surface, name):
    if surface not in HF_SURFACES | {"github"} or not isinstance(name, str):
        raise ValueError("invalid inventory surface or name")
    bare = name
    if surface in HF_SURFACES:
        owner, sep, bare = name.partition("/")
        if not sep or owner.casefold() != "szlholdings":
            raise ValueError("foreign or unqualified Hub repository")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", bare) or bare in {".", ".."}:
        raise ValueError("invalid repository name")
    return f"{surface}|{name.casefold()}"


def validate_rows(rows, required=None):
    if not isinstance(rows, list) or not rows:
        raise ValueError("inventory must be a nonempty list")
    seen, surfaces = set(), set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get("private")) is not bool:
            raise ValueError("inventory requires an explicit boolean visibility")
        key = identity(row.get("surface"), row.get("name"))
        if key in seen:
            raise ValueError("duplicate inventory identity")
        seen.add(key)
        surfaces.add(row["surface"])
    if required is not None and surfaces != required:
        raise ValueError("inventory lacks a requested surface")
    return rows


def load_baseline(path: Path) -> dict[str, dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"BASELINE_UNREADABLE: {exc}", file=sys.stderr)
        raise SystemExit(2)
    entries: dict[str, dict] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        surface, sep, name = line.partition("|")
        if not sep or surface not in HF_SURFACES:
            raise ValueError(f"invalid baseline entry on line {number}")
        key = identity(surface, name)
        if key in entries:
            raise ValueError(f"duplicate baseline entry on line {number}")
        entries[key] = {"surface": surface, "name": name}
    return entries


def require_subset(previous, current):
    if set(current) - set(previous):
        raise ValueError("baseline expansion is not permitted")


def write_baseline(rows: list[dict], path: Path) -> int:
    """Narrow an existing baseline only from explicit observed private rows.

    Never initialize or expand it, and never treat absence from a listing as
    evidence of retirement. A missing or malformed baseline is an audit error.
    """
    validate_rows(rows, HF_SURFACES)
    existing = load_baseline(path)
    observed_private = {identity(r["surface"], r["name"]) for r in rows if r["private"]}
    kept = {k: v for k, v in existing.items() if k not in observed_private}
    require_subset(existing, kept)
    original = path.read_text(encoding="utf-8")
    lines = []
    for line in original.splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            lines.append(line)
            continue
        surface, _, name = value.partition("|")
        if identity(surface, name) in kept:
            lines.append(line)
    if len(kept) == len(existing):
        return len(kept)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=path.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        handle.write("\n".join(lines) + "\n")
    try:
        if path.read_text(encoding="utf-8") != original:
            raise ValueError("baseline changed during audit")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    return len(kept)


def classify(name: str, compiled: list[tuple[str, list[re.Pattern]]], default: str) -> tuple[str, bool]:
    bare = name.rsplit("/", 1)[-1]
    for tier, patterns in compiled:
        if any(p.search(bare) for p in patterns):
            return tier, True
    return default, False


def hub_token() -> str | None:
    import os

    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    if token:
        return token.strip()
    try:
        return (Path.home() / ".cache" / "huggingface" / "token").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None



def parse_hub_listing(response, kind: str, *, authenticated: bool) -> list[dict]:
    """Reject unknown visibility, non-array results and incomplete inventory pages."""
    if response.status_code != 200:
        raise ValueError(f"{kind} listing returned {response.status_code}")
    if response.headers.get("Link"):
        raise ValueError(f"{kind} listing has unprocessed pagination")
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError(f"{kind} listing must be an array")
    for repo in payload:
        if not isinstance(repo, dict) or not isinstance(repo.get("id"), str):
            raise ValueError(f"{kind} entry lacks a repository identity")
        if authenticated and type(repo.get("private")) is not bool:
            raise ValueError(f"{kind} entry lacks explicit boolean visibility")
    return payload


def snapshot_from_hub(author: str = "SZLHOLDINGS") -> list[dict]:
    """Read visibility from the Hub API, one request per surface.

    The listing helpers cannot answer this question. ModelInfo from list_models does not
    reliably carry the private flag, so an estate whose repositories are all private comes
    back looking public; the first version of this tool believed that and reported 483
    leaks on an estate that was already closed. The raw /api/<kind>?author= endpoints
    always carry the field, and an entry without it is refused rather than guessed.
    """
    from huggingface_hub.utils import get_session

    token = hub_token()
    if not token:
        raise ValueError("authenticated Hub inventory requires a read credential")
    headers = {"Authorization": f"Bearer {token}"}
    session = get_session()
    rows = []
    for kind, repo_type in (("models", "model"), ("datasets", "dataset"), ("spaces", "space")):
        response = session.get(
            f"https://huggingface.co/api/{kind}?author={author}&limit=1000", headers=headers
        )
        for repo in parse_hub_listing(response, kind, authenticated=True):
            rows.append(
                {"surface": f"hf:{repo_type}", "name": repo["id"], "private": repo["private"]}
            )
    return rows


def cross_check_anonymous(rows: list[dict], author: str = "SZLHOLDINGS") -> dict[str, dict]:
    """Compare what the org says with what an unauthenticated visitor actually sees.

    The authenticated listing states intent; the anonymous listing states what the world
    gets. Two things can make them differ, and they are not the same thing:

      a repository that is private to the org but visible anonymously is a leak, and the
      audit stops rather than reporting anything;

      a repository that is public to the org but absent anonymously simply moved between
      the two reads, which happens whenever a sweep is in progress, and is reported as
      movement rather than treated as a contradiction.

    Sets are compared rather than counts, because counts cannot tell those two apart.
    """
    from huggingface_hub.utils import get_session

    session = get_session()
    authenticated: dict[str, set[str]] = {}
    for row in rows:
        if not row["private"]:
            authenticated.setdefault(row["surface"], set()).add(row["name"])
    report: dict[str, dict] = {}
    for kind, repo_type in (("models", "model"), ("datasets", "dataset"), ("spaces", "space")):
        response = session.get(f"https://huggingface.co/api/{kind}?author={author}&limit=1000")
        surface = f"hf:{repo_type}"
        visible = {repo["id"] for repo in parse_hub_listing(response, kind, authenticated=False)}
        claimed = authenticated.get(surface, set())
        leaked = visible - claimed
        if leaked:
            raise ValueError(
                f"{surface}: private to the organisation but visible anonymously: "
                + ", ".join(sorted(leaked)[:5])
            )
        report[surface] = {"visible": len(visible), "moved_private": len(claimed - visible)}
    return report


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
                {"surface": "github", "name": repo["name"], "private": repo.get("private")}
            )
    return rows


def audit(rows: list[dict], policy: dict, baseline: dict[str, dict] | None = None) -> dict:
    validate_rows(rows)
    baseline = baseline or {}
    compiled: dict[str, tuple[list[tuple[str, list[re.Pattern]]], str]] = {}
    tier_counts: dict[str, int] = {}
    exposed: list[dict] = []
    hidden: list[dict] = []
    narrowed: list[dict] = []

    for row in rows:
        surface = surface_key(row["surface"])
        if surface not in policy["surfaces"]:
            print(f"AUDIT_REFUSE: no policy for surface {surface}", file=sys.stderr)
            raise SystemExit(2)
        if surface not in compiled:
            compiled[surface] = compile_surface(policy, surface)
        rules, default = compiled[surface]
        tier, matched = classify(row["name"], rules, default)
        key = identity(row["surface"], row["name"])
        if not matched and key in baseline:
            tier = "public_inherited"
            if row["private"]:
                narrowed.append({"surface": row["surface"], "repo": row["name"]})
                tier_counts[f"{surface}:{tier}"] = tier_counts.get(f"{surface}:{tier}", 0) + 1
                continue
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
        "baseline_size": len(baseline),
        "baseline_narrowed": len(narrowed),
        "detail": {
            "exposed_but_unclaimed": exposed,
            "hidden_but_claimed": hidden,
            "baseline_narrowed": narrowed,
        },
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
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument(
        "--write-baseline",
        nargs="?",
        const=str(BASELINE),
        default=None,
        metavar="PATH",
        help="narrow the existing baseline from explicitly observed private HF repositories",
    )
    args = parser.parse_args(argv)

    if args.snapshot and (args.live or args.hf or args.github):
        print("REFUSE: choose snapshot or live inventory", file=sys.stderr)
        return 2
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
        try:
            if args.hf:
                hub_rows = validate_rows(snapshot_from_hub(), HF_SURFACES)
                for surface, seen in cross_check_anonymous(hub_rows).items():
                    moved = seen["moved_private"]
                    note = f" ({moved} went private during the read)" if moved else ""
                    print(f"anonymous view       {surface:<12} {seen['visible']} visible{note}")
                rows += hub_rows
            if args.github:
                rows += validate_rows(snapshot_from_github(args.org), {"github"})
        except Exception as exc:
            print(f"INVENTORY_UNAVAILABLE: {type(exc).__name__}", file=sys.stderr)
            return 2
    else:
        print("REFUSE: pass --snapshot or --live with --hf/--github", file=sys.stderr)
        return 2

    if not rows:
        print("REFUSE: no repos to audit", file=sys.stderr)
        return 2

    try:
        validate_rows(rows)
        if args.write_baseline:
            if not args.live or not args.hf or args.github or args.snapshot:
                raise ValueError("baseline narrowing requires a live HF-only inventory")
            target = Path(args.write_baseline)
            if target.resolve() != args.baseline.resolve():
                raise ValueError("baseline target must be the existing audited baseline")
            count = write_baseline(rows, target)
            print(f"baseline retained    {count} published repositories")
        report = audit(rows, policy, load_baseline(args.baseline))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"AUDIT_REFUSE: {type(exc).__name__}", file=sys.stderr)
        return 2
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"repos audited        {report['repos_audited']}")
    for key, count in report["tier_counts"].items():
        print(f"  {key:<18} {count}")
    print(f"exposed, unclaimed   {report['exposed_but_unclaimed']}")
    print(f"hidden, claimed      {report['hidden_but_claimed']}")
    print(f"baseline frozen      {report['baseline_size']}")
    print(f"baseline narrowed    {report['baseline_narrowed']}")
    for record in report["detail"]["exposed_but_unclaimed"][: args.max_print]:
        print(f"  EXPOSED  {record['surface']:<12} {record['repo']}")
    for record in report["detail"]["hidden_but_claimed"][: args.max_print]:
        print(f"  HIDDEN   {record['surface']:<12} {record['repo']}")
    for record in report["detail"]["baseline_narrowed"][: args.max_print]:
        print(f"  NARROWED {record['surface']:<12} {record['repo']}")

    return 0 if not (report["exposed_but_unclaimed"] or report["hidden_but_claimed"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
