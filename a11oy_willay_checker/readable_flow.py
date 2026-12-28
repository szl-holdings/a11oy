#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
# Vendored from szl-holdings/willay@560dc7538e4b11e4f27b1ec071fb36db28cc6628.
# Packaging change: use the sibling checker via a relative import.
"""A small, readable frontend for Willay's declaration-only evidence IR."""
import json
import re
import sys

from .evidence_flow import (
    IDENT, LABELS, MAX_BYTES, MAX_FANIN, MAX_INPUTS, MAX_NODES,
    MAX_OUTPUTS, SCHEMA, check_flow,
)

MAX_LINES = 1024
# 33 identifiers plus separators fit comfortably within this ceiling.
MAX_LINE_BYTES = 2304
_SOURCE = re.compile(r"source ([A-Za-z][A-Za-z0-9_]{0,63}) is ([A-Za-z]+)")
_LINK = re.compile(r"link ([A-Za-z][A-Za-z0-9_]{0,63}) from ([A-Za-z][A-Za-z0-9_]{0,63})")
_JOIN = re.compile(r"join ([A-Za-z][A-Za-z0-9_]{0,63}) from (.+)")
_SHOW = re.compile(r"show ([A-Za-z][A-Za-z0-9_]{0,63})")


class ReadableError(ValueError):
    def __init__(self, reason, line=None):
        # Only constant machine-readable reasons and numeric line locations.
        super().__init__(reason)
        self.reason = reason
        self.line = line


def lower_readable(raw):
    """Lower bounded ASCII source to canonical JSON, without interpreting code.

    Sources must precede links/joins, and shows must follow definitions.
    Semantic validity, including graph references and duplicate definitions,
    remains the responsibility of evidence_flow.check_flow.
    """
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise ReadableError("INVALID_DOCUMENT_SIZE")
    try:
        source = raw.decode("ascii")
    except UnicodeError:
        raise ReadableError("INVALID_ENCODING") from None
    # Accept LF or CRLF only. Reject bare CR and all control characters
    # other than LF. Tabs and unusual spacing have no syntactic meaning.
    source = source.replace("\r\n", "\n")
    if any(ord(ch) < 32 and ch != "\n" or ord(ch) == 127 for ch in source):
        raise ReadableError("INVALID_CONTROL_CHARACTER")
    lines = source.split("\n")
    if lines[-1] == "":
        lines.pop()
    if len(lines) > MAX_LINES:
        raise ReadableError("LINE_LIMIT")
    doc = {"schema": SCHEMA, "inputs": [], "nodes": [], "outputs": []}
    phase = 0
    for number, line in enumerate(lines, 1):
        if len(line) > MAX_LINE_BYTES:
            raise ReadableError("LINE_BYTE_LIMIT", number)
        # Allow empty lines and surrounding plain ASCII spaces.
        line = line.strip(" ")
        if not line:
            continue
        match = _SOURCE.fullmatch(line)
        if match:
            if phase != 0:
                raise ReadableError("SOURCE_AFTER_DEFINITION", number)
            name, label = match.groups()
            if label not in LABELS:
                raise ReadableError("INVALID_LABEL", number)
            if len(doc["inputs"]) == MAX_INPUTS:
                raise ReadableError("INPUT_LIMIT", number)
            doc["inputs"].append({"id": name, "label": label})
            continue
        match = _LINK.fullmatch(line)
        joined = _JOIN.fullmatch(line) if match is None else None
        if match or joined:
            if phase == 2:
                raise ReadableError("DEFINITION_AFTER_SHOW", number)
            phase = 1
            if len(doc["nodes"]) == MAX_NODES:
                raise ReadableError("NODE_LIMIT", number)
            if match:
                name, source_id = match.groups()
                refs, op = [source_id], "alias"
            else:
                name, arguments = joined.groups()
                refs, op = arguments.split(" and "), "combine"
                if not 2 <= len(refs) <= MAX_FANIN:
                    raise ReadableError("JOIN_ARITY", number)
                if any(IDENT.fullmatch(ref) is None for ref in refs):
                    raise ReadableError("INVALID_JOIN_REFERENCE", number)
            doc["nodes"].append({"id": name, "op": op, "refs": refs, "effects": []})
            continue
        match = _SHOW.fullmatch(line)
        if match:
            phase = 2
            if len(doc["outputs"]) == MAX_OUTPUTS:
                raise ReadableError("OUTPUT_LIMIT", number)
            doc["outputs"].append(match.group(1))
            continue
        raise ReadableError("INVALID_STATEMENT", number)
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False).encode("ascii")
    if len(canonical) > MAX_BYTES:
        raise ReadableError("IR_BYTE_LIMIT")
    return canonical


def check_readable(raw):
    """Return the existing checker result, plus a redacted lowering location."""
    try:
        canonical = lower_readable(raw)
    except ReadableError as err:
        return {
            "status": "HOLD", "reason": err.reason, "ir_sha256": None,
            "outputs": [], "measurement_verified": False,
            "proof_verified": False, "production_authority": False,
            "line": err.line,
        }
    # A checker HOLD contains no input contents; its reasons are fixed codes.
    return dict(check_flow(canonical), line=None)


def main():
    # An explicit stdin-only entry point; do not open caller-supplied paths.
    if len(sys.argv) != 1:
        result = check_readable(b"")
        result["reason"] = "STDIN_ONLY"
    else:
        try:
            result = check_readable(sys.stdin.buffer.read(MAX_BYTES + 1))
        except OSError:
            result = check_readable(b"")
            result["reason"] = "INPUT_UNAVAILABLE"
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return 0 if result["status"] == "STATIC_CHECKED_UNQUALIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
