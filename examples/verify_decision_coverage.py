#!/usr/bin/env python3
"""Offline buyer fixture coverage companion; never qualifies production receipts."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from verify_chain_offline import (
    ChainError, GENESIS_ZERO, key_fingerprints, verify_chain,
)

SCHEMA = "szl.buyer-decision-fixture/v1"
PAYLOAD_TYPE = "application/vnd.szl.buyer-decision-fixture+json"
MAX_FILE = 8 * 1024 * 1024
MAX_BODY = 4096
MAX_ROWS = 4096
TERMINAL = {"ALLOW", "DENY", "ABSTAIN", "MANUAL_REVIEW_COMPLETED"}
HEX = re.compile(r"[0-9a-f]{64}\Z")
REV = re.compile(r"[0-9a-f]{40}\Z")
UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z")


class Hold(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def exact(obj, keys):
    require(type(obj) is dict and set(obj) == set(keys.split()), "INVALID_FIELDS")


def identifier(value, pattern=HEX):
    require(type(value) is str and bool(pattern.fullmatch(value))
            and any(c != "0" for c in value), "INVALID_IDENTIFIER")
    return value


def timestamp(value):
    require(type(value) is str and UTC.fullmatch(value), "INVALID_TIMESTAMP")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Hold("INVALID_TIMESTAMP") from None


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def reject_number(_):
    raise Hold("INVALID_NUMBER")


def parse(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                          parse_constant=reject_number, parse_float=reject_number)
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, Hold):
            raise
        raise Hold("INVALID_JSON") from None


def read_bounded(path, limit=MAX_FILE):
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    require(0 < len(raw) <= limit, "BYTE_LIMIT")
    return raw


def match_pin(raw, pin):
    identifier(pin)
    require(hmac.compare_digest(hashlib.sha256(raw).hexdigest(), pin), "PIN_MISMATCH")


def scope(obj):
    exact(obj, "cohort_id workflow_id source_revision policy_sha256")
    return (identifier(obj["cohort_id"]), identifier(obj["workflow_id"]),
            identifier(obj["source_revision"], REV), identifier(obj["policy_sha256"]))


def rows(value):
    require(type(value) is list and len(value) <= MAX_ROWS, "ROW_LIMIT")
    return value


def manifest(obj, as_of):
    exact(obj, "schema scope window_start window_end grace_seconds expected")
    require(obj["schema"] == SCHEMA, "UNSUPPORTED_FIXTURE_SCHEMA")
    expected_scope = scope(obj["scope"])
    start, end = timestamp(obj["window_start"]), timestamp(obj["window_end"])
    grace = obj["grace_seconds"]
    require(start < end and type(grace) is int and 0 <= grace <= 86400,
            "INVALID_WINDOW")
    try:
        cutoff = end + timedelta(seconds=grace)
    except OverflowError:
        raise Hold("INVALID_WINDOW") from None
    expected = {}
    for row in rows(obj["expected"]):
        exact(row, "decision_id disposition decision_at")
        key = identifier(row["decision_id"])
        require(key not in expected, "DUPLICATE_EXPECTED_ID")
        disposition = row["disposition"]
        require(type(disposition) is str and disposition in TERMINAL | {"PENDING"},
                "INVALID_DISPOSITION")
        if disposition == "PENDING":
            require(row["decision_at"] is None, "INVALID_PENDING")
            stamp = None
        else:
            stamp = timestamp(row["decision_at"])
            require(start <= stamp < end, "EXPECTED_OUTSIDE_WINDOW")
        expected[key] = (disposition, stamp)
    return expected_scope, start, end, cutoff, expected, as_of


def chain(bundle, pem):
    exact(bundle, "payloadType beats expected_root genesis")
    require(bundle["payloadType"] == PAYLOAD_TYPE
            and bundle["genesis"] == GENESIS_ZERO, "UNSUPPORTED_FIXTURE_CHAIN")
    identifier(bundle["expected_root"])
    beats = rows(bundle["beats"])
    require(bool(beats), "EMPTY_CHAIN")
    pubkey = serialization.load_pem_public_key(pem)
    require(isinstance(pubkey, ec.EllipticCurvePublicKey)
            and isinstance(pubkey.curve, ec.SECP256R1), "INVALID_KEY")
    decoded = []
    for i, env in enumerate(beats):
        exact(env, "payloadType payload signatures")
        require(env["payloadType"] == PAYLOAD_TYPE
                and type(env["payload"]) is str and len(env["payload"]) <= 6000,
                "INVALID_ENVELOPE")
        raw = base64.b64decode(env["payload"], validate=True)
        require(len(raw) <= MAX_BODY, "PAYLOAD_LIMIT")
        body = parse(raw)
        exact(body, "seq prev_beat_hash receipt ts")
        require(type(body["seq"]) is int and body["seq"] == i, "INVALID_SEQUENCE")
        prev = body["prev_beat_hash"]
        require(type(prev) is str and HEX.fullmatch(prev), "INVALID_LINK")
        stamp = timestamp(body["ts"])
        sigs = env["signatures"]
        require(type(sigs) is list and len(sigs) == 1, "INVALID_SIGNATURE_SET")
        exact(sigs[0], "keyid sig")
        require(type(sigs[0]["keyid"]) is str and sigs[0]["keyid"] in key_fingerprints(pem)
                and type(sigs[0]["sig"]) is str and len(sigs[0]["sig"]) <= 256,
                "INVALID_SIGNER")
        decoded.append((stamp, body["receipt"]))
    # Use exact existing verifier. No relaxed canonical or legacy-key acceptance.
    verify_chain(bundle, pubkey, pem, strict_keyid=True, strict_canonical=True, quiet=True)
    return decoded


def reconcile(decoded, contract):
    sc, start, end, cutoff, expected, as_of = contract
    terminal = {k for k, v in expected.items() if v[0] != "PENDING"}
    pending = set(expected) - terminal
    counts = Counter()
    valid = set()
    orphan = set()
    conflict = set()
    late = set()
    for published, receipt in decoded:
        exact(receipt, "schema scope decision_id disposition decision_at")
        require(receipt["schema"] == SCHEMA, "UNSUPPORTED_FIXTURE_RECEIPT")
        key = identifier(receipt["decision_id"])
        disposition = receipt["disposition"]
        require(type(disposition) is str and disposition in TERMINAL,
                "INVALID_DISPOSITION")
        stamp = timestamp(receipt["decision_at"])
        counts[key] += 1
        if key not in expected:
            orphan.add(key)
        if published > cutoff or published > as_of:
            late.add(key)
        if (scope(receipt["scope"]) != sc or not start <= stamp < end
                or published < stamp or key in pending
                or (key in terminal and expected[key] != (disposition, stamp))):
            conflict.add(key)
        elif key in terminal and key not in late:
            valid.add(key)
    duplicate = {k for k, n in counts.items() if n > 1}
    matched = valid - duplicate - conflict - late
    missing = terminal - matched
    blockers = []
    for predicate, name in [
        (as_of < cutoff, "GRACE_OPEN"), (not terminal, "NO_TERMINAL_DENOMINATOR"),
        (pending, "PENDING_EXPECTED"), (missing, "MISSING_EXPECTED"),
        (orphan, "ORPHAN_RECEIPT"), (duplicate, "DUPLICATE_RECEIPT"),
        (conflict, "CONFLICTING_RECEIPT"), (late, "LATE_RECEIPT"),
    ]:
        if predicate:
            blockers.append(name)
    return dict(coverage="HOLD" if blockers else "PASS", expected_terminal=len(terminal),
                expected_pending=len(pending), matched=len(matched), missing=len(missing),
                orphan_ids=len(orphan), duplicate_ids=len(duplicate),
                conflicting_ids=len(conflict), late_ids=len(late), reasons=blockers)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle", required=True, type=Path)
    p.add_argument("--expected", required=True, type=Path)
    p.add_argument("--pubkey", required=True, type=Path)
    p.add_argument("--expected-sha256", required=True)
    p.add_argument("--pubkey-sha256", required=True)
    p.add_argument("--as-of", required=True, help="Buyer-controlled UTC evaluation time")
    args = p.parse_args(argv)
    report = {"schema": SCHEMA, "scope": "SYNTHETIC_ONLY", "production_qualified": False,
              "integrity": "UNQUALIFIED", "coverage": "HOLD", "reasons": []}
    try:
        pem = read_bounded(args.pubkey, 16384)
        match_pin(pem, args.pubkey_sha256)
        bundle = parse(read_bounded(args.bundle))
        try:
            decoded = chain(bundle, pem)
        except (Hold, ChainError, ValueError, TypeError):
            report["integrity"] = "FAIL"
            raise Hold("CHAIN_REJECTED") from None
        report["integrity"] = "PASS"
        raw = read_bounded(args.expected)
        match_pin(raw, args.expected_sha256)
        report.update(reconcile(decoded, manifest(parse(raw), timestamp(args.as_of))))
    except (Hold, ChainError, ValueError, TypeError, OSError, RecursionError):
        exc = sys.exc_info()[1]
        report["reasons"] = [str(exc) if isinstance(exc, Hold) else "INVALID_INPUT"]
    print(json.dumps(report, sort_keys=True))
    return 0 if report["integrity"] == report["coverage"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
