# SPDX-License-Identifier: Apache-2.0
"""Lossless, offline JSON transport for an existing coding score.

Use pack_score on the Python replay dict before a JavaScript hop. Pass the
returned string through JSON unchanged, then call unpack_score. Both calls
require the original payload digest from a separately retained Khipu receipt.

This checks representation and digest only. Always run the original reader
replay and caller policy checks after unpacking. No network or receipt writes.
The transport has no authority to admit a proposal.

Inspiration: RFC 8785 section 1 and the DSSE envelope's serialized payload.
This uses the existing Khipu representation, not JCS or a signed envelope.
"""
import base64
import binascii
import json
import re

from szl_khipu import KhipuDAG

_MAX_BYTES = 65536
_MAX_CHARS = 4 * ((_MAX_BYTES + 2) // 3)
_FIELDS = frozenset("""
    kind status stage reason prompt_sha256 answer_sha256 checks_sha256
    proposer reader scores gm tau replay_version check_ids weights
    trust_ceiling proposer_model reader_model
""".split())


def _canonical(record: dict) -> bytes:
    try:
        raw = json.dumps(record, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("ascii")
    except (TypeError, OverflowError, RecursionError, ValueError):
        raise ValueError("invalid score representation") from None
    if len(raw) > _MAX_BYTES:
        raise ValueError("score too large")
    return raw


def _record(raw: bytes) -> dict:
    try:
        record = json.loads(raw.decode("ascii"))
    except (RecursionError, ValueError):
        raise ValueError("invalid score JSON") from None
    # Equality with the exact encoding also rejects duplicate keys at any depth,
    # alternate number spellings, ignored whitespace and invalid JSON constants.
    if type(record) is not dict or _canonical(record) != raw:
        raise ValueError("noncanonical score")
    return record


def _usage(counts):
    if counts is None:
        return
    from packages.inference.src.voters.base_voter import token_usage

    if (type(counts) is not dict or counts.keys() != {"input_tokens", "output_tokens"}
            or token_usage(counts["input_tokens"], counts["output_tokens"]) is None):
        raise ValueError("invalid token counts")


def _checked(raw: bytes, payload_digest: str) -> dict:
    record = _record(raw)
    if record.keys() - {"usage"} != _FIELDS:
        raise ValueError("unexpected score fields")
    for field in ("proposer", "reader", "proposer_model", "reader_model"):
        if type(record[field]) is not str or not record[field].strip():
            raise ValueError("missing model metadata")
    for field in ("prompt_sha256", "answer_sha256", "checks_sha256"):
        value = record[field]
        if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError("invalid score reference")
    if "usage" in record:
        usage = record["usage"]
        if type(usage) is not dict or usage.keys() != {"proposer", "reader"}:
            raise ValueError("invalid role counts")
        for counts in usage.values():
            _usage(counts)
    if (record["kind"] != "szl.second-reader/v1" or record["stage"] != "admit"
            or record["replay_version"] != "second-reader-score/v1"):
        raise ValueError("expected a scored replay")
    if type(payload_digest) is not str or KhipuDAG._digest(record) != payload_digest:
        raise ValueError("score differs from retained receipt")
    return record


def pack_score(record: dict, *, payload_digest: str) -> str:
    """Return a JSON-safe string for a scored Python replay dictionary."""
    if type(record) is not dict:
        raise ValueError("expected a scored replay")
    raw = _canonical(record)
    _checked(raw, payload_digest)
    return base64.b64encode(raw).decode("ascii")


def unpack_score(value: str, *, payload_digest: str) -> dict:
    """Recover a replay dict from a bounded, canonical standard Base64 string."""
    return _checked(_decode(value), payload_digest)


def _decode(value: str) -> bytes:
    if type(value) is not str or not 4 <= len(value) <= _MAX_CHARS or len(value) % 4:
        raise ValueError("invalid transport size")
    padding = 2 if value.endswith("==") else int(value.endswith("="))
    if len(value) // 4 * 3 - padding > _MAX_BYTES:
        raise ValueError("score too large")
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("invalid score encoding") from None
    if base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("noncanonical score encoding")
    return raw


_PANEL_FIELDS = frozenset("""
    kind first first_digest prompt_sha256 answer_sha256 reader reader_model
    scores reader_usage decision
""".split())


def _checked_panel(raw: bytes, payload_digest: str, first_digest: str) -> dict:
    panel = _record(raw)
    if (panel.keys() != _PANEL_FIELDS or panel["kind"] != "szl.coding-panel/v1"
            or type(payload_digest) is not str or type(first_digest) is not str
            or panel["first_digest"] != first_digest or KhipuDAG._digest(panel) != payload_digest):
        raise ValueError("panel does not match retained receipts")
    _checked(_canonical(panel["first"]), first_digest)
    _usage(panel["reader_usage"])
    return panel


def unpack_panel(value: str, *, payload_digest: str, first_digest: str) -> dict:
    """Check encoding and both retained digests. Caller must still replay the panel."""
    return _checked_panel(_decode(value), payload_digest, first_digest)


def pack_panel_score(record: dict, *, payload_digest: str, first_digest: str) -> str:
    """Encode the original scored panel only after policy replay by the operator."""
    if type(record) is not dict:
        raise ValueError("expected a scored panel")
    raw = _canonical(record)
    _checked_panel(raw, payload_digest, first_digest)
    return base64.b64encode(raw).decode("ascii")
