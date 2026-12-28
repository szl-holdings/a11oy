#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Export a Khipu receipt chain as Agent Audit Trail (AAT) records.

Taxonomy home: provenance. Stdlib plus ``szl_khipu`` only; no route, no signing.

Prior art, cited rather than claimed:

* R. Sharif, "Agent Audit Trail: A Standard Logging Format for Autonomous AI
  Systems", draft-sharif-agent-audit-trail-11, 21 November 2026. This is an
  individual Internet-Draft (work in progress), not an RFC. Record fields,
  the ``prev_hash`` chain (Section 6.1), genesis and close records
  (Sections 8.1 and 8.3) and chain verification (Section 6.3) follow it.
* A. Rundgren, B. Jordan, S. Erdtman, "JSON Canonicalization Scheme (JCS)",
  RFC 8785. ``jcs_dumps`` implements it; the draft forbids any other
  canonicalization for ``prev_hash``.

What an export is, and is not:

* It is a format translation of an existing Khipu chain, made after the fact.
  The Khipu chain is re-walked first (prev links and SHA3-256 seal digests,
  the scheme ``szl_khipu`` seals with); a broken chain yields BLOCKED and no
  records, never a partial export.
* Records are UNSIGNED. Khipu receipt signatures are ``DSSE_PLACEHOLDER``, so
  every record carries ``trust_level`` L0 ("no verification"). This module
  never signs: an export is a read, and reads do not sign.
* Translated records are ``post_execution``: they were written after the
  action. They are not EU AI Act Article 12 automatic recording and are not
  pre-execution evidence. ``EXPORT_NOT_CLAIMED`` lists every such limit and is
  carried inside each export.
* Khipu BFT safety is Conjecture 2; an export says nothing about replicas.
"""

import hashlib
import json
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote

import szl_khipu

AAT_REVISION = "draft-sharif-agent-audit-trail-11"
EXPORT_KIND = "szl.khipu-aat-export/v1"
RECORDING_COMPONENT = "urn:szl:a11oy:provenance:szl_khipu_aat"
KHIPU_GENESIS = "0" * 64

ACTION_TYPES = ("tool_call", "tool_response", "decision", "delegation",
                "escalation", "error", "lifecycle")
OUTCOMES = ("success", "failure", "timeout", "denied", "escalated")
TRUST_LEVELS = ("L0", "L1", "L2", "L3", "L4")
RECORD_PHASES = ("pre_execution", "post_execution", "concurrent")
PRINCIPAL_TYPES = ("human", "organization", "service", "agent")
MANDATORY_FIELDS = ("record_id", "timestamp", "agent_id", "principal",
                    "agent_version", "session_id", "action_type",
                    "action_detail", "outcome", "trust_level",
                    "parent_record_id", "prev_hash", "record_phase")

EXPORT_NOT_CLAIMED = (
    "EU AI Act Article 12 automatic recording: these records are translated "
    "from Khipu receipts after the fact.",
    "Pre-execution evidence: every translated action record is post_execution.",
    "Signatures: records are UNSIGNED; Khipu receipt signatures are "
    "DSSE_PLACEHOLDER, so trust_level is L0.",
    "Outcome: 'success' means a Khipu receipt was minted for the action, not "
    "that the action's downstream effect succeeded.",
    "Session boundaries: the session_start record is synthesized at export "
    "time and follows the draft's genesis rule (record_phase concurrent).",
    "Replica agreement: Khipu BFT safety is Conjecture 2.",
    "Standard conformance: the AAT format is an individual Internet-Draft "
    "(work in progress), not an RFC.",
)

_KHIPU_BODY_FIELDS = ("organ", "ns", "seq", "action", "payload_digest", "ts",
                      "prev")
_SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_RFC3339_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")
_MAX_SAFE_INT = 2 ** 53


# --------------------------------------------------------------------------
# RFC 8785 JSON Canonicalization Scheme
# --------------------------------------------------------------------------
_STRING_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f",
                   "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _jcs_string(value: str) -> str:
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch in _STRING_ESCAPES:
            out.append(_STRING_ESCAPES[ch])
        elif code < 0x20:
            out.append("\\u%04x" % code)
        elif 0xD800 <= code <= 0xDFFF:
            raise ValueError("JCS: lone surrogate is not valid UTF-8")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _jcs_number(value: Any) -> str:
    if isinstance(value, int):
        # JCS numbers are IEEE 754 doubles; a larger integer would silently
        # change value on the way through, so refuse it instead.
        if abs(value) > _MAX_SAFE_INT:
            raise ValueError("JCS: integer outside the IEEE 754 exact range")
        return str(value)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("JCS: NaN and Infinity are not JSON numbers")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    # repr() yields the shortest round-trip digits, the same digits the
    # ECMAScript Number-to-String algorithm that RFC 8785 Section 3.2.2.3 uses.
    parts = Decimal(repr(abs(value))).as_tuple()
    digits = "".join(str(d) for d in parts.digits).rstrip("0")
    exponent = parts.exponent + (len(parts.digits) - len(digits))
    k = len(digits)
    n = k + exponent
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        text = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
        text = mantissa + "e" + ("+" if e >= 0 else "-") + str(abs(e))
    return sign + text


def _jcs(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return _jcs_number(value)
    if isinstance(value, str):
        return _jcs_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise TypeError("JCS: object member names must be strings")
        # RFC 8785 Section 3.2.3: sort by UTF-16 code units.
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return "{" + ",".join(_jcs_string(k) + ":" + _jcs(value[k])
                              for k in keys) + "}"
    raise TypeError("JCS: unsupported type %s" % type(value).__name__)


def jcs_dumps(value: Any) -> str:
    """Serialize ``value`` per RFC 8785 (JCS)."""
    return _jcs(value)


def jcs_bytes(value: Any) -> bytes:
    return jcs_dumps(value).encode("utf-8")


def record_hash(record: dict) -> str:
    """hex(SHA-256(JCS(record without its detached "batch" object))), Section 6.1."""
    body = {k: v for k, v in record.items() if k != "batch"}
    return hashlib.sha256(jcs_bytes(body)).hexdigest()


# --------------------------------------------------------------------------
# Khipu chain re-walk (the export refuses anything it cannot re-verify)
# --------------------------------------------------------------------------
def _khipu_chain_problem(receipts: list) -> Optional[dict]:
    prev = KHIPU_GENESIS
    for index, receipt in enumerate(receipts):
        if not isinstance(receipt, dict) or not all(
                k in receipt for k in _KHIPU_BODY_FIELDS + ("digest",)):
            return {"index": index, "reason": "KHIPU_RECEIPT_FIELDS_MISSING"}
        if receipt["seq"] != index:
            return {"index": index, "reason": "KHIPU_SEQ_MISMATCH"}
        if receipt["prev"] != prev:
            return {"index": index, "reason": "KHIPU_PREV_LINK_MISMATCH"}
        body = {k: receipt[k] for k in _KHIPU_BODY_FIELDS}
        if szl_khipu.KhipuDAG._digest(body) != receipt["digest"]:
            return {"index": index, "reason": "KHIPU_DIGEST_MISMATCH"}
        prev = receipt["digest"]
    return None


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------
def _rfc3339_ms(epoch: float) -> str:
    # Floor to whole milliseconds so non-decreasing receipt times stay
    # non-decreasing (Section 3.3).
    ms = int(Decimal(repr(float(epoch))) * 1000 // 1)
    dt = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % (ms % 1000)


def _parse_utc(text: str) -> datetime:
    return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(
        tzinfo=timezone.utc, microsecond=int((text[20:-1] or "0").ljust(6, "0")))


def _check_principal(principal: Any) -> dict:
    if not isinstance(principal, dict):
        raise ValueError("principal must be an object (AAT Section 3.1)")
    extra = set(principal) - {"principal_type", "principal_id", "authority_ref"}
    if extra:
        raise ValueError("principal has unknown members: %s" % sorted(extra))
    if principal.get("principal_type") not in PRINCIPAL_TYPES:
        raise ValueError("principal_type must be one of %s" % (PRINCIPAL_TYPES,))
    if not isinstance(principal.get("principal_id"), str) or not _URI.match(
            principal["principal_id"]):
        raise ValueError("principal_id must be a URI")
    if "authority_ref" not in principal:
        raise ValueError("principal.authority_ref is required (it may be null)")
    ref = principal["authority_ref"]
    if ref is not None and (not isinstance(ref, str) or not ref):
        raise ValueError("principal.authority_ref must be a string or null")
    return dict(principal)


def _agent_id(ns: str, organ: str) -> str:
    return "urn:szl:a11oy:khipu:%s:%s" % (quote(ns, safe="-._~"),
                                         quote(organ, safe="-._~"))


def export_chain(receipts: Iterable[dict], *, organ: str, ns: str,
                 principal: dict, agent_version: str,
                 now: Optional[Callable[[], float]] = None,
                 new_uuid: Optional[Callable[[], str]] = None) -> dict:
    """Translate an oldest-first Khipu receipt list into one AAT session.

    Returns an export envelope. ``status`` is EXPORTED with records, or
    BLOCKED with a reason and no records.
    """
    principal = _check_principal(principal)
    if not isinstance(agent_version, str) or not _SEMVER.match(agent_version):
        raise ValueError("agent_version must be a semantic version")
    now = now or time.time
    new_uuid = new_uuid or (lambda: str(uuid.uuid4()))
    receipts = list(receipts)

    envelope = {
        "kind": EXPORT_KIND,
        "aat_revision": AAT_REVISION,
        "organ": organ,
        "ns": ns,
        "khipu_depth": len(receipts),
        "khipu_head": receipts[-1].get("digest") if receipts and isinstance(
            receipts[-1], dict) else KHIPU_GENESIS,
        "signature_status": "UNSIGNED",
        "trust_level": "L0",
        "not_claimed": list(EXPORT_NOT_CLAIMED),
    }
    problem = _khipu_chain_problem(receipts)
    if problem is not None:
        envelope.update(status="BLOCKED", khipu_chain_verified=False,
                        blocked_at=problem["index"], reason=problem["reason"],
                        records=[])
        return envelope

    agent_id = _agent_id(ns, organ)
    session_id = new_uuid()
    export_time = float(now())
    first_ts = float(receipts[0]["ts"]) if receipts else export_time
    close_ts = max(export_time, float(receipts[-1]["ts"])) if receipts else export_time
    records: list = []

    def append(timestamp: float, action_type: str, action_detail: dict,
               outcome: str, record_phase: str) -> None:
        parent = records[-1] if records else None
        records.append({
            "record_id": new_uuid(),
            "timestamp": _rfc3339_ms(timestamp),
            "agent_id": agent_id,
            "principal": dict(principal),
            "agent_version": agent_version,
            "session_id": session_id,
            "action_type": action_type,
            "action_detail": action_detail,
            "outcome": outcome,
            "trust_level": "L0",
            "parent_record_id": parent["record_id"] if parent else None,
            "prev_hash": record_hash(parent) if parent else None,
            "record_phase": record_phase,
            "sequence_number": len(records),
            "recording_component": RECORDING_COMPONENT,
        })

    append(first_ts, "lifecycle", {
        "event": "session_start",
        "new_state": "active",
        "trigger": "export",
        "recording_mode": "self",
        "szl_export": {"source": "szl_khipu", "khipu_genesis": KHIPU_GENESIS,
                       "synthesized_at_export": True},
    }, "success", "concurrent")
    for receipt in receipts:
        append(float(receipt["ts"]), "decision", {
            "decision_type": str(receipt.get("action") or "unspecified"),
            "szl_khipu": {
                "organ": receipt["organ"], "ns": receipt["ns"],
                "seq": receipt["seq"], "digest": receipt["digest"],
                "prev": receipt["prev"],
                "payload_digest_sha3_256": receipt["payload_digest"],
                "ts": receipt["ts"],
                "signature": receipt.get("signature", "DSSE_PLACEHOLDER"),
            },
        }, "success", "post_execution")
    session_hash = _session_hash(records, extra=record_hash(records[-1]))
    append(close_ts, "lifecycle", {
        "event": "session_end",
        "new_state": "closed",
        "trigger": "export",
        "session_hash": session_hash,
        "record_count": len(records) + 1,
        "duration_ms": int(round((close_ts - first_ts) * 1000)),
        "szl_khipu_head": envelope["khipu_head"],
    }, "success", "post_execution")

    envelope.update(status="EXPORTED", khipu_chain_verified=True,
                    session_id=session_id, records=records)
    return envelope


def _session_hash(records: list, extra: Optional[str] = None) -> str:
    """Section 8.3: SHA-256 over raw prev_hash(1) .. prev_hash(N)."""
    raw = b"".join(bytes.fromhex(r["prev_hash"]) for r in records[1:])
    if extra is not None:
        raw += bytes.fromhex(extra)
    return hashlib.sha256(raw).hexdigest()


def export_dag(dag: Any, *, principal: dict, agent_version: str,
               now: Optional[Callable[[], float]] = None,
               new_uuid: Optional[Callable[[], str]] = None) -> dict:
    """Export a live ``szl_khipu.KhipuDAG``; reads only, never emits or signs."""
    depth = int(dag.depth())
    receipts = list(dag.tail(depth)) if depth > 0 else []
    return export_chain(receipts, organ=dag.organ, ns=dag.ns,
                        principal=principal, agent_version=agent_version,
                        now=now, new_uuid=new_uuid)


# --------------------------------------------------------------------------
# Verification (Section 6.3 steps 1, 2, 4, 5, 6, 7 and 10)
# --------------------------------------------------------------------------
def verify_records(records: list) -> dict:
    """Re-verify an AAT session. Never trusts a stored verdict."""
    def fail(index: int, reason: str) -> dict:
        return {"ok": False, "broken_at": index, "reason": reason,
                "records_checked": index, "complete": False}

    if not isinstance(records, list) or not records:
        return fail(0, "EMPTY_SESSION")
    seen_ids: set = set()
    seen_nonces: set = set()
    use_seq = "sequence_number" in records[0]
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            return fail(index, "RECORD_NOT_OBJECT")
        missing = [f for f in MANDATORY_FIELDS if f not in record]
        if missing:
            return fail(index, "MANDATORY_FIELD_MISSING:" + ",".join(missing))
        if (record["action_type"] not in ACTION_TYPES
                or record["outcome"] not in OUTCOMES
                or record["trust_level"] not in TRUST_LEVELS
                or record["record_phase"] not in RECORD_PHASES):
            return fail(index, "ENUM_VALUE_INVALID")
        if not isinstance(record["timestamp"], str) or not _RFC3339_UTC.match(
                record["timestamp"]):
            return fail(index, "TIMESTAMP_FORMAT")
        if record["record_id"] in seen_ids:
            return fail(index, "DUPLICATE_RECORD_ID")
        seen_ids.add(record["record_id"])
        if record["session_id"] != records[0]["session_id"]:
            return fail(index, "SESSION_ID_MISMATCH")
        if use_seq != ("sequence_number" in record) or (
                use_seq and record["sequence_number"] != index):
            return fail(index, "SEQUENCE_NUMBER_GAP")
        if "signature" in record and "signer_kid" not in record:
            return fail(index, "SIGNER_KID_MISSING")
        nonce = record.get("nonce")
        if nonce is not None:
            if nonce in seen_nonces:
                return fail(index, "DUPLICATE_NONCE")
            seen_nonces.add(nonce)
        detail = record["action_detail"]
        if not isinstance(detail, dict) or not detail:
            return fail(index, "ACTION_DETAIL_EMPTY")
        if (record["record_phase"] != "pre_execution" and (
                (record["action_type"] == "decision"
                 and record["outcome"] in ("denied", "escalated"))
                or (record["action_type"] == "delegation"
                    and record["outcome"] == "denied"))):
            return fail(index, "PRE_EXECUTION_REQUIRED")
        if index == 0:
            if record["parent_record_id"] is not None or record["prev_hash"] is not None:
                return fail(0, "GENESIS_NOT_NULL_LINKED")
            if record["action_type"] != "lifecycle" or detail.get("event") != "session_start":
                return fail(0, "GENESIS_NOT_SESSION_START")
            continue
        previous = records[index - 1]
        if record["parent_record_id"] != previous["record_id"]:
            return fail(index, "PARENT_RECORD_ID_MISMATCH")
        if not isinstance(record["prev_hash"], str) or not _HEX64.match(record["prev_hash"]):
            return fail(index, "PREV_HASH_FORMAT")
        if record_hash(previous) != record["prev_hash"]:
            return fail(index, "PREV_HASH_MISMATCH")
        if _parse_utc(record["timestamp"]) < _parse_utc(previous["timestamp"]):
            return fail(index, "TIMESTAMP_DECREASED")

    last = records[-1]
    complete: Any = "INCONCLUSIVE_TAIL"
    if (last["action_type"] == "lifecycle"
            and last["action_detail"].get("event") == "session_end"):
        if last["action_detail"].get("session_hash") != _session_hash(records):
            return fail(len(records) - 1, "SESSION_HASH_MISMATCH")
        complete = True
    return {"ok": True, "broken_at": None, "reason": None,
            "records_checked": len(records), "complete": complete}


# --------------------------------------------------------------------------
# CLI: offline export of a JSON list of receipts, and offline verification
# --------------------------------------------------------------------------
def _load_strict(path: str) -> Any:
    def no_duplicates(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate JSON member name")
        return dict(pairs)
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle, object_pairs_hook=no_duplicates)


def main(argv: Optional[list] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="export a JSON list of Khipu receipts")
    exp.add_argument("receipts")
    exp.add_argument("--organ", required=True)
    exp.add_argument("--ns", default="a11oy")
    exp.add_argument("--principal-type", required=True, choices=PRINCIPAL_TYPES)
    exp.add_argument("--principal-id", required=True)
    exp.add_argument("--authority-ref", default=None)
    exp.add_argument("--agent-version", required=True)
    ver = sub.add_parser("verify", help="verify an export envelope or record list")
    ver.add_argument("path")
    args = parser.parse_args(argv)

    if args.command == "export":
        result = export_chain(
            _load_strict(args.receipts), organ=args.organ, ns=args.ns,
            principal={"principal_type": args.principal_type,
                       "principal_id": args.principal_id,
                       "authority_ref": args.authority_ref},
            agent_version=args.agent_version)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["status"] == "EXPORTED" else 1
    data = _load_strict(args.path)
    records = data.get("records") if isinstance(data, dict) else data
    result = verify_records(records)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
