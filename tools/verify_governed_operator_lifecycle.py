#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Independent offline verifier for the governed operator lifecycle.

Public-key only. Does not execute, sign, collect from a live origin, or
re-admit protected main. Synthetic fixtures remain labeled synthetic.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import szl_governed_operator_lifecycle as lifecycle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", required=True)
    parser.add_argument("--context", required=True)
    parser.add_argument("--infrastructure", required=True)
    parser.add_argument("--authority-key", required=True)
    parser.add_argument("--authority-key-id", required=True)
    parser.add_argument("--revocation")
    parser.add_argument("--collection", required=True)
    parser.add_argument("--nonce-ledger", required=True)
    args = parser.parse_args()
    try:
        export = lifecycle.acceptance.strict_json(Path(args.export).read_bytes())
        context = lifecycle.acceptance.strict_json(Path(args.context).read_bytes())
        infrastructure = lifecycle.acceptance.strict_json(Path(args.infrastructure).read_bytes())
        public_pem = Path(args.authority_key).read_bytes()
        revocation = None
        if args.revocation:
            revocation = lifecycle.acceptance.strict_json(Path(args.revocation).read_bytes())
        collection = lifecycle.acceptance.strict_json(Path(args.collection).read_bytes())
        ledger = lifecycle.FileNonceLedger(args.nonce_ledger)
        verdict = lifecycle.readmission_verdict(
            export, context=context, infrastructure=infrastructure,
            authority_public_key=public_pem, authority_key_id=args.authority_key_id,
            revocation=revocation, collection=collection, ledger=ledger)
    except Exception as exc:
        code = str(exc) if getattr(exc, "args", None) else "VERIFICATION_UNAVAILABLE"
        if not isinstance(code, str) or not code.replace("_", "").isalnum():
            code = "VERIFICATION_UNAVAILABLE"
        print(json.dumps({"status": "BLOCKED", "reason": code,
                          "protected_main_readmitted": False,
                          "execution_authorized": False}))
        return 1
    print(json.dumps(verdict, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
