#!/usr/bin/env python3
"""Detect a bulk visibility change in an organisation before it becomes the new normal.

The estate changed its published surface three times in one day: 489 public
repositories, then 73, then 38, then back up past 400, then down again. Each sweep was
unattended, none was recorded, and the only thing that noticed was an audit run by hand
afterwards. An audit that reports drift when someone remembers to run it is not an
interlock.

This watches the surface instead. It records what was public, compares the next reading
with that record, and refuses to treat a large change as ordinary:

  * no state yet            -> record the baseline, exit 0
  * change within tolerance -> accept it as churn, exit 0
  * change above tolerance  -> exit 3 and leave the state alone, so every later run
                               reports the same change until someone writes a decision

It never changes a repository's visibility. It cannot, and that is deliberate: the point
is to make a sweep require a recorded decision, not to give a robot the power to answer
one.

A decision is a JSON file newer than the state:

  {"schema": "szl.visibility-decision/v1", "at": "...", "reason": "why this is intended",
   "repos": ["SZLHOLDINGS/example", "..."]}

Naming the repositories is optional. What is not optional is the reason: an acknowledged
sweep with no explanation is how the first one happened.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA_STATE = "szl.visibility-state/v1"
SCHEMA_DECISION = "szl.visibility-decision/v1"
SCHEMA_RECEIPT = "szl.visibility-watch-receipt/v1"
SURFACES = ("models", "datasets", "spaces")
REQUEST_TIMEOUT_SECONDS = 30
MAX_PAGES = 50


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_public(org: str, surface: str) -> list[str]:
    from huggingface_hub.utils import get_session

    token = os.environ.get("HF_TOKEN")
    if not token:
        candidate = Path.home() / ".cache" / "huggingface" / "token"
        if candidate.exists():
            token = candidate.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("no Hub token: set HF_TOKEN or place one in ~/.cache/huggingface/token")

    session = get_session()
    headers = {"Authorization": f"Bearer {token}"}
    url = f"https://huggingface.co/api/{surface}?author={org}&limit=1000"
    public: list[str] = []
    for _ in range(MAX_PAGES):
        response = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError(f"{surface}: the listing is not a JSON array")
        for row in rows:
            name = row.get("id") if isinstance(row, dict) else None
            private = row.get("private") if isinstance(row, dict) else None
            if not isinstance(name, str) or not isinstance(private, bool):
                raise ValueError(f"{surface}: a listing row lacks an explicit id or private flag")
            if not private:
                public.append(name)
        next_link = response.links.get("next") if hasattr(response, "links") else None
        if not next_link or not next_link.get("url"):
            return sorted(public)
        candidate = next_link["url"]
        if not isinstance(candidate, str) or any(ord(c) <= 32 or c == "\\" for c in candidate):
            raise ValueError(f"{surface}: invalid Hub pagination URL")
        parts = urlsplit(candidate)
        if (parts.scheme != "https" or parts.netloc.lower() not in ("huggingface.co", "huggingface.co:443")
                or parts.path != f"/api/{surface}" or parts.fragment):
            raise ValueError(f"{surface}: refusing pagination outside the Hub listing endpoint")
        url = candidate
    raise RuntimeError(f"{surface}: the listing runs past {MAX_PAGES} pages; refusing a partial reading")


def read_state(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def read_snapshot(path: Path) -> dict[str, list[str]]:
    return read_state(path)["public"]


def write_receipt(receipt_dir: Path, receipt: dict) -> Path:
    receipt_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = receipt_dir / f"watch_{stamp}.json"
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return path


def diff_public(old: dict[str, list[str]], new: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
    changes: dict[str, dict[str, list[str]]] = {}
    for surface in SURFACES:
        before = set(old.get(surface, []))
        after = set(new.get(surface, []))
        added = sorted(after - before)
        removed = sorted(before - after)
        if added or removed:
            changes[surface] = {"added": added, "removed": removed}
    return changes


def change_size(changes: dict[str, dict[str, list[str]]]) -> int:
    return sum(len(c["added"]) + len(c["removed"]) for c in changes.values())


def read_decision(path: Path, state_path: Path) -> dict | None:
    if not path.exists():
        return None
    if path.stat().st_mtime < state_path.stat().st_mtime:
        return None
    decision = json.loads(path.read_text(encoding="utf-8"))
    if decision.get("schema") != SCHEMA_DECISION:
        return None
    if not (decision.get("reason") or "").strip():
        return None
    return decision


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--org", default="SZLHOLDINGS")
    parser.add_argument("--state", default="/var/lib/szl-visibility/state.json")
    parser.add_argument("--decision", default="/var/lib/szl-visibility/decision.json")
    parser.add_argument("--receipts", default="/var/lib/szl-visibility/receipts")
    parser.add_argument("--threshold", type=int, default=5,
                        help="a change this large or larger is called a sweep")
    parser.add_argument("--print", dest="print_limit", type=int, default=8,
                        help="how many changed repositories to name per surface")
    parser.add_argument("--json", dest="json_out", default=None)
    args = parser.parse_args(argv)

    state_path = Path(args.state)
    decision_path = Path(args.decision)
    receipt_dir = Path(args.receipts)

    try:
        current = {surface: fetch_public(args.org, surface) for surface in SURFACES}
    except Exception as exc:
        print(f"cannot read the organisation: {exc}", file=sys.stderr)
        return 2

    totals = {surface: len(names) for surface, names in current.items()}
    for surface, count in totals.items():
        print(f"{surface:<9} public {count}")
    print()

    if not state_path.exists():
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(
            {"schema": SCHEMA_STATE, "at": now(), "org": args.org, "public": current}, indent=2) + "\n",
            encoding="utf-8")
        print(f"baseline recorded at {state_path}")
        receipt = {"schema": SCHEMA_RECEIPT, "at": now(), "org": args.org,
                   "result": "BASELINE_RECORDED", "totals": totals}
        print(f"receipt: {write_receipt(receipt_dir, receipt)}")
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        return 0

    recorded = read_state(state_path)
    if recorded.get("org") != args.org:
        print(f"the state at {state_path} was recorded for {recorded.get('org')!r}, not {args.org!r}; "
              "refusing to compare two different organisations", file=sys.stderr)
        return 2
    previous = recorded["public"]
    changes = diff_public(previous, current)
    size = change_size(changes)

    if not changes:
        print("no visibility change since the last reading")
        receipt = {"schema": SCHEMA_RECEIPT, "at": now(), "org": args.org,
                   "result": "UNCHANGED", "totals": totals}
        print(f"receipt: {write_receipt(receipt_dir, receipt)}")
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        return 0

    decision = read_decision(decision_path, state_path)
    for surface, delta in changes.items():
        print(f"{surface:<9} +{len(delta['added'])} -{len(delta['removed'])}")
        for name in delta["added"][:args.print_limit]:
            print(f"    + {name}")
        for name in delta["removed"][:args.print_limit]:
            print(f"    - {name}")
    print()

    result = "ACCEPTED"
    if size >= args.threshold and decision is None:
        result = "SWEEP_DETECTED"
    elif decision is not None:
        result = "ACCEPTED_WITH_DECISION"

    receipt = {
        "schema": SCHEMA_RECEIPT,
        "at": now(),
        "org": args.org,
        "result": result,
        "change_size": size,
        "threshold": args.threshold,
        "totals": totals,
        "changes": changes,
        "decision": decision,
    }
    receipt_path = write_receipt(receipt_dir, receipt)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    if result == "SWEEP_DETECTED":
        print(f"SWEEP_DETECTED {size} repositories changed in one step, threshold {args.threshold}")
        print(f"state left at {state_path} so this keeps reporting until a decision is written")
        print("to accept it, write a decision with a reason:")
        print(f'  {{"schema": "{SCHEMA_DECISION}", "at": "{now()}", "reason": "...", "repos": ["{args.org}/..."]}}')
        print(f"  -> {decision_path}")
        print(f"receipt: {receipt_path}")
        return 3

    state_path.write_text(json.dumps(
        {"schema": SCHEMA_STATE, "at": now(), "org": args.org, "public": current}, indent=2) + "\n",
        encoding="utf-8")
    print(f"{result} {size} repositories changed, state re-recorded")
    if decision is not None:
        print(f"decision: {decision.get('reason')}")
    print(f"receipt: {receipt_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
