#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Schema-only completeness blocks for fixed-plan execution observations.

Two additive evidence blocks extend the execution-observation record surface
that observer_runtime.py and tools/execution_acceptance.py already define:

- ``credential_touches``: redacted metadata about credential accesses that
  occurred during the observed execution. A touch records the credential
  *reference name* (an alias such as ``operator-bearer-token``), the access
  kind and a UTC moment. Secret material itself is never recorded: any field
  that resembles a secret value (JWT, bearer header, known token prefixes,
  long high-entropy runs, PEM private-key blocks) is rejected, not redacted
  in place. This is a metadata contract, not a vault.

- ``child_processes``: a bounded, sanitized tree of processes spawned by
  tool calls during the execution. Each node records pid, parent pid,
  sanitized argv, exit code and UTC moments. Environment variables and
  working-directory secrets are out of scope by construction.

The blocks are deliberately NOT bound into receipts, the DSSE envelope, the
Series-A runtime, admission, publication, or the live observer path in this
change. ``validate`` checks shape and redaction offline; ``evaluate`` compares
a block against producer-declared counts and reports omissions. Neither
function grants execution, publication, or operational authority, and the
evaluation result says so explicitly.

Validation shares its JSON, text, and time rules with
tools/execution_acceptance.py rather than redefining them, so the two layers
cannot drift apart on canonical form.
"""
from __future__ import annotations

import re
from typing import Any

from tools.execution_acceptance import (MAX_BYTES, EvidenceError, canonical,
                                        digest, fields, moment, require, text)

SCHEMA = "szl.execution-observation-completeness/v1"
EVALUATION_SCHEMA = "szl.execution-observation-completeness-evaluation/v1"
MAX_CREDENTIAL_TOUCHES = 32
MAX_CHILD_PROCESSES = 64
MAX_ARGV_ITEMS = 32
MAX_ARGV_BYTES = 1024
MAX_TREE_DEPTH = 8
MAX_PID = 2 ** 22
ACCESS_KINDS = ("read", "verify", "use")

# Patterns that indicate a raw secret VALUE rather than a reference name.
# A credential touch that carries material matching any of these is rejected
# outright (SECRET_VALUE_REJECTED); the block must carry the alias instead.
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_BEARER = re.compile(r"bearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)
_TOKEN_PREFIX = re.compile(
    r"\b(?:sk|pk|ghp|gho|ghs|ghu|ght|github_pat|hf|xoxb|xoxp|xoxa|xoxr)"
    r"[-_][A-Za-z0-9]{16,}"
)
_HIGH_ENTROPY = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")
_PEM_PRIVATE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def looks_secret(value: str) -> bool:
    """Return True when a string resembles secret material, not a name."""
    return bool(_JWT.search(value) or _BEARER.search(value)
                or _TOKEN_PREFIX.search(value) or _HIGH_ENTROPY.search(value)
                or _PEM_PRIVATE.search(value))


def _clean_text(value: Any, code: str, limit: int) -> str:
    require(type(value) is str and 0 < len(value) <= limit
            and value == value.strip(), code)
    return value


def validate_credential_touch(entry: Any) -> dict:
    """Check one credential-touch record; metadata only, values rejected."""
    fields(entry, "credential_reference access at", "INVALID_CREDENTIAL_TOUCH")
    reference = _clean_text(entry["credential_reference"],
                            "CREDENTIAL_REFERENCE_REQUIRED", 256)
    require(not looks_secret(reference), "SECRET_VALUE_REJECTED")
    require(entry["access"] in ACCESS_KINDS, "ACCESS_KIND_INVALID")
    moment(entry["at"])
    return entry


def validate_child_process(node: Any) -> dict:
    """Check one child-process node: bounded pid, sanitized argv, moments."""
    fields(node, "pid parent_pid argv exit_code started_at completed_at",
           "INVALID_CHILD_PROCESS")
    pid = node["pid"]
    require(type(pid) is int and not isinstance(pid, bool)
            and 1 <= pid <= MAX_PID, "PID_INVALID")
    parent = node["parent_pid"]
    require(parent is None or (type(parent) is int and not isinstance(parent, bool)
                               and 1 <= parent <= MAX_PID), "PARENT_PID_INVALID")
    argv = node["argv"]
    require(type(argv) is list and 0 < len(argv) <= MAX_ARGV_ITEMS,
            "ARGV_INVALID")
    for item in argv:
        _clean_text(item, "ARGV_ITEM_INVALID", MAX_ARGV_BYTES)
        require("\x00" not in item, "ARGV_ITEM_INVALID")
        require(not looks_secret(item), "SECRET_VALUE_REJECTED")
    require(type(node["exit_code"]) is int and not isinstance(node["exit_code"], bool)
            and 0 <= node["exit_code"] <= 255, "EXIT_CODE_INVALID")
    begun, done = moment(node["started_at"]), moment(node["completed_at"])
    require(begun <= done, "PROCESS_TIME_INVALID")
    return node


def validate(block: Any) -> dict:
    """Validate a completeness block offline. Grants no authority."""
    require(len(canonical(block)) <= MAX_BYTES, "INPUT_TOO_LARGE")
    fields(block, "schema credential_touches child_processes",
            "INVALID_COMPLETENESS_BLOCK")
    require(block["schema"] == SCHEMA, "COMPLETENESS_SCHEMA_MISMATCH")
    touches = block["credential_touches"]
    require(type(touches) is list and len(touches) <= MAX_CREDENTIAL_TOUCHES,
            "TOO_MANY_CREDENTIAL_TOUCHES")
    seen_touches = set()
    for entry in touches:
        validate_credential_touch(entry)
        fingerprint = canonical(
            {"credential_reference": entry["credential_reference"],
             "access": entry["access"], "at": entry["at"]}
        )
        require(fingerprint not in seen_touches, "DUPLICATE_CREDENTIAL_TOUCH")
        seen_touches.add(fingerprint)
    processes = block["child_processes"]
    require(type(processes) is list and len(processes) <= MAX_CHILD_PROCESSES,
            "TOO_MANY_CHILD_PROCESSES")
    nodes = {}
    for node in processes:
        validate_child_process(node)
        pid = node["pid"]
        require(pid not in nodes, "DUPLICATE_PID")
        nodes[pid] = node
    for node in nodes.values():
        parent = node["parent_pid"]
        require(parent is None or parent in nodes, "UNKNOWN_PARENT_PID")
    for pid in nodes:
        chain = 0
        walk = pid
        while walk is not None:
            chain += 1
            require(chain <= len(nodes), "PROCESS_TREE_CYCLE")
            walk = nodes[walk]["parent_pid"]
        require(chain <= MAX_TREE_DEPTH, "TREE_DEPTH_EXCEEDED")
    return block


def digest_of(block: Any) -> str:
    """Canonical digest of a validated block, for future receipt binding."""
    validate(block)
    return digest(canonical(block))


def evaluate(declared: Any, block: Any) -> dict:
    """Compare a block with producer-declared counts and report completeness.

    ``declared`` is what the producing runtime's own accounting says happened:
    {"credential_touches": n, "child_processes": n}. The comparison is
    fail-closed in both directions - missing evidence is an omission, and
    undeclared surplus evidence is a mismatch. The returned report grants no
    execution, publication, or operational authority.
    """
    fields(declared, "credential_touches child_processes",
           "INVALID_DECLARED_COUNTS")
    for name in ("credential_touches", "child_processes"):
        value = declared[name]
        require(type(value) is int and not isinstance(value, bool) and 0 <= value,
                "DECLARED_COUNT_INVALID")
    validate(block)
    provided_touches = len(block["credential_touches"])
    provided_processes = len(block["child_processes"])
    omissions = []
    if provided_touches < declared["credential_touches"]:
        omissions.append({"evidence": "credential_touches",
                          "declared": declared["credential_touches"],
                          "provided": provided_touches})
    if provided_processes < declared["child_processes"]:
        omissions.append({"evidence": "child_processes",
                          "declared": declared["child_processes"],
                          "provided": provided_processes})
    undeclared = []
    if provided_touches > declared["credential_touches"]:
        undeclared.append({"evidence": "credential_touches",
                           "declared": declared["credential_touches"],
                           "provided": provided_touches})
    if provided_processes > declared["child_processes"]:
        undeclared.append({"evidence": "child_processes",
                           "declared": declared["child_processes"],
                           "provided": provided_processes})
    return {
        "schema": EVALUATION_SCHEMA,
        "status": "REPORTED" if not omissions and not undeclared else "INCOMPLETE",
        "credential_touches": provided_touches,
        "child_processes": provided_processes,
        "omissions": omissions,
        "undeclared_events": undeclared,
        "publication_eligible": False,
        "execution_authorized": False,
        "limitation": "Offline schema completeness only. Block validation and "
                      "count comparison grant no execution, publication, or "
                      "operational authority; the block is not yet bound into "
                      "receipts or the live observer path.",
    }
