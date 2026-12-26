# SPDX-License-Identifier: Apache-2.0
"""CLI and workflow hook for the P1 release train and release barrier.

Examples::

    python -m release_barrier record --ledger DIR --candidate-id C1 --commit-sha SHA \
        --target-base-sha BASE --bundle-digest sha256:...
    python -m release_barrier status --ledger DIR
    python -m release_barrier gate --ledger DIR --candidate-id C2
    python -m release_barrier audit-concurrency
    python -m release_barrier train-admit --snapshot snapshot.json
    python -m release_barrier train-admit-github   # merge_group hook, GET-only
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .barrier import BarrierError, ReleaseBarrier
from .concurrency_audit import audit_workflows
from .train import evaluate_merge_group


def _load(path: str | None) -> Any:
    if not path:
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _emit(obj: Any) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m release_barrier")
    sub = p.add_subparsers(dest="cmd", required=True)

    def ledger(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--ledger", required=True)
        sp.add_argument("--tenant", default=None)

    r = sub.add_parser("record"); ledger(r)
    r.add_argument("--candidate-id", required=True)
    r.add_argument("--commit-sha", required=True)
    r.add_argument("--target-base-sha", required=True)
    r.add_argument("--bundle-digest", required=True)
    r.add_argument("--artifact", action="append", default=[], help="name=sha256:... (repeatable)")

    s = sub.add_parser("status"); ledger(s)
    v = sub.add_parser("verify-record"); ledger(v); v.add_argument("--candidate-id", required=True)
    g = sub.add_parser("gate"); ledger(g); g.add_argument("--candidate-id", required=True)

    b = sub.add_parser("begin-promotion"); ledger(b)
    b.add_argument("--candidate-id", required=True)
    b.add_argument("--publisher-run-id", required=True)
    b.add_argument("--authorization", required=True, help="JSON file")

    f = sub.add_parser("finish-promotion"); ledger(f)
    f.add_argument("--candidate-id", required=True)
    f.add_argument("--fence-token", required=True)
    f.add_argument("--deployed-commit-sha", required=True)
    f.add_argument("--deployed-bundle-digest", required=True)

    fl = sub.add_parser("fail-promotion"); ledger(fl)
    fl.add_argument("--candidate-id", required=True)
    fl.add_argument("--fence-token", required=True)
    fl.add_argument("--reason", default="deploy_failed")

    c = sub.add_parser("cancel-publisher"); ledger(c)
    c.add_argument("--candidate-id", required=True)
    c.add_argument("--publisher-run-id", required=True)

    o = sub.add_parser("observe-runtime"); ledger(o)
    o.add_argument("--candidate-id", required=True)
    o.add_argument("--runtime-commit-sha", default=None)
    o.add_argument("--runtime-bundle-digest", default=None)
    o.add_argument("--source-commit-sha", default=None)

    e = sub.add_parser("attach-execution-proof"); ledger(e)
    e.add_argument("--candidate-id", required=True)
    e.add_argument("--proof", required=True, help="JSON file")

    a = sub.add_parser("audit-concurrency")
    a.add_argument("--workflows", default=".github/workflows")

    t = sub.add_parser("train-admit")
    t.add_argument("--snapshot", required=True)
    tg = sub.add_parser("train-admit-github")
    tg.add_argument("--event", default=None)
    tg.add_argument("--snapshot-out", default=None)

    args = p.parse_args(argv)
    try:
        if args.cmd == "audit-concurrency":
            res = audit_workflows(args.workflows)
            _emit(res)
            return 0 if res["ok"] else 1
        if args.cmd == "train-admit":
            res = evaluate_merge_group(_load(args.snapshot))
            _emit(res)
            return 0 if res["admitted"] else 1
        if args.cmd == "train-admit-github":
            from .github_hook import from_environment
            snap = from_environment(args.event)
            if args.snapshot_out:
                Path(args.snapshot_out).write_text(json.dumps(snap, indent=2, sort_keys=True))
            res = evaluate_merge_group(snap)
            res["hook_errors"] = snap.get("errors", [])
            if snap.get("errors"):
                res["admitted"] = False
            _emit(res)
            return 0 if res["admitted"] else 1

        bar = ReleaseBarrier(args.ledger, expected_tenant=args.tenant)
        if args.cmd == "record":
            digests = {"bundle": args.bundle_digest}
            for item in args.artifact:
                name, _, val = item.partition("=")
                digests[name] = val
            _emit(bar.record_candidate(args.candidate_id, args.commit_sha, digests, target_base_sha=args.target_base_sha))
        elif args.cmd == "status":
            _emit(bar.status())
        elif args.cmd == "verify-record":
            _emit(bar.verify_record(args.candidate_id))
        elif args.cmd == "gate":
            res = bar.promotion_decision(args.candidate_id)
            _emit(res)
            return 0 if res["permitted"] else 3
        elif args.cmd == "begin-promotion":
            _emit(bar.begin_promotion(args.candidate_id, publisher_run_id=args.publisher_run_id,
                                      authorization=_load(args.authorization)))
        elif args.cmd == "finish-promotion":
            _emit(bar.finish_promotion(args.candidate_id, fence_token=args.fence_token,
                                       deployed_commit_sha=args.deployed_commit_sha,
                                       deployed_bundle_digest=args.deployed_bundle_digest))
        elif args.cmd == "fail-promotion":
            _emit(bar.fail_promotion(args.candidate_id, fence_token=args.fence_token, reason=args.reason))
        elif args.cmd == "cancel-publisher":
            _emit(bar.cancel_publisher(args.candidate_id, publisher_run_id=args.publisher_run_id))
        elif args.cmd == "observe-runtime":
            _emit(bar.observe_runtime(args.candidate_id, runtime_commit_sha=args.runtime_commit_sha,
                                      runtime_bundle_digest=args.runtime_bundle_digest,
                                      source_commit_sha=args.source_commit_sha))
        elif args.cmd == "attach-execution-proof":
            _emit(bar.attach_execution_proof(args.candidate_id, _load(args.proof)))
        return 0
    except BarrierError as exc:
        _emit({"ok": False, "code": exc.code, "message": exc.message})
        return 2


if __name__ == "__main__":
    sys.exit(main())
