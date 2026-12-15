# SPDX-License-Identifier: Apache-2.0
"""Honest chain verification for the public Khipu ledger window.

GET /api/a11oy/v1/ledger returns at most 32 recent nodes. This module decides,
from the retained DSSE envelopes themselves, whether that returned window is
internally consistent AND signed by a key the deployment explicitly trusts.

Rules (strict, no fallback):
  * chain_verified is always a real boolean, never null.
  * It is True only when the window is non-empty, every node's digest recomputes
    from its own envelope payload and parent link, indexes are consecutive,
    each parent link points at the previous returned node, and every node carries
    a signature that verifies under an EXPLICIT key id found in the deployment's
    trusted keyring (szl_dsse.verify_envelope -> keyids_trusted).
  * A signature whose key id is not in that keyring is a failure. There is no
    unknown-key fallback and no trial verification against other keys here
    (rejected in killinchu #685 and a11oy #4353).
  * The result covers the returned window only. It never certifies history that
    this route did not return.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any, Callable

SCOPE = "RETURNED_WINDOW_ONLY"
MAX_FAILURES_REPORTED = 8
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _fail(failures: list[dict[str, Any]], index: Any, check: str, reason: str) -> None:
    if len(failures) < MAX_FAILURES_REPORTED:
        failures.append({"index": index if isinstance(index, int) else None,
                         "check": check, "reason": reason})


def verify_ledger_window(
    nodes: list[dict[str, Any]],
    *,
    verify_envelope: Callable[[dict[str, Any]], dict[str, Any]],
    canonical_json: Callable[[Any], bytes],
    payload_type: str,
) -> dict[str, Any]:
    """Verify a window of retained Khipu nodes. Never raises."""
    failures: list[dict[str, Any]] = []
    structure_ok = True
    signatures_ok = True
    checked = 0
    signed_count = 0
    if not nodes:
        return {
            "structure_verified": False,
            "chain_verified": False,
            "chain_verification": "NO_RECEIPTS_TO_VERIFY",
            "chain_scope": SCOPE,
            "nodes_checked": 0,
            "signatures_verified": 0,
            "failures": [],
        }
    prev_digest: str | None = None
    prev_index: int | None = None
    verified_sigs = 0
    for position, node in enumerate(nodes):
        checked += 1
        idx = node.get("index") if isinstance(node, dict) else None
        try:
            env = node["dsse"]
            body = base64.b64decode(env["payload"], validate=True)
            parents = node.get("parents")
            if not isinstance(parents, list) or any(
                    not isinstance(p, str) or not _HEX64.fullmatch(p) for p in parents):
                raise ValueError("parents")
            if hashlib.sha256(body + b"".join(p.encode() for p in parents)).hexdigest() != node.get("digest"):
                structure_ok = False
                _fail(failures, idx, "digest", "digest does not recompute from payload and parents")
            if env.get("payloadType") != payload_type:
                structure_ok = False
                _fail(failures, idx, "payload_type", "unexpected payloadType")
            try:
                if canonical_json(node.get("receipt")) != body:
                    structure_ok = False
                    _fail(failures, idx, "receipt_matches_payload", "receipt is not the canonical form of the signed payload")
            except (TypeError, ValueError):
                structure_ok = False
                _fail(failures, idx, "receipt_matches_payload", "receipt not canonicalisable")
            if position == 0:
                if len(parents) > 1 or (idx == 0 and parents):
                    structure_ok = False
                    _fail(failures, idx, "parent_link", "window start has an invalid parent list")
            else:
                if idx != (prev_index + 1 if prev_index is not None else None):
                    structure_ok = False
                    _fail(failures, idx, "index", "index is not consecutive")
                if parents != [prev_digest]:
                    structure_ok = False
                    _fail(failures, idx, "parent_link", "parent does not point at the previous returned node")
            sigs = env.get("signatures") or []
            if not sigs or node.get("signed") is not True or env.get("signed") is not True:
                signatures_ok = False
                _fail(failures, idx, "signature", "node is unsigned")
            else:
                signed_count += 1
                verdict = verify_envelope(env)
                trusted = set(verdict.get("keyids_trusted") or [])
                results = verdict.get("signatures") or []
                ok = (verdict.get("verified") is True and bool(results) and all(
                    r.get("verified") is True and r.get("keyid") in trusted for r in results))
                if ok:
                    verified_sigs += 1
                else:
                    signatures_ok = False
                    reason = next((r.get("reason") for r in results if r.get("verified") is not True), None) \
                        or verdict.get("reason") or "signature not verified under a trusted key id"
                    _fail(failures, idx, "signature", str(reason)[:120])
            prev_digest = node.get("digest")
            prev_index = idx if isinstance(idx, int) else None
        except (KeyError, TypeError, ValueError, binascii.Error, AttributeError):
            structure_ok = False
            signatures_ok = False
            _fail(failures, idx, "node_shape", "node is missing its signed envelope or is malformed")
            prev_digest = None
            prev_index = None
    chain_ok = structure_ok and signatures_ok and checked > 0
    return {
        "structure_verified": bool(structure_ok),
        "chain_verified": bool(chain_ok),
        "chain_verification": "WINDOW_VERIFIED" if chain_ok else "WINDOW_NOT_VERIFIED",
        "chain_scope": SCOPE,
        "nodes_checked": checked,
        "signatures_verified": verified_sigs,
        "failures": failures,
    }
