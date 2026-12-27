#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings
"""
check_banned_tokens.py — robust Doctrine v7 §1 banned-token scanner.

Why this exists (the fragility it fixes)
-----------------------------------------
The banned-token gate used to live entirely inside .github/workflows/doctrine-grep.yml
as an inline bash loop. Two properties made it brittle enough to red-gate the whole
org on legitimate content:

  1. Allowlist matching was `grep -v "^${line}"` — an UNANCHORED, UNESCAPED regex
     PREFIX match, evaluated one allowlist line at a time against the file list.
       * A `.` in an allowlist path was a regex wildcard (over-matching).
       * A path was matched as a prefix of the *whole line*, so ORDERING of the
         allowlist and partial-path collisions could silently include or exclude
         the wrong files.
       * There was no notion of "this entry is a directory -> exempt everything
         under it" vs "this entry is an exact file". Directory entries only worked
         by accident of prefix-matching.
  2. There was NO self-test. Nothing proved the gate still (a) catches real
     marketing prose and (b) does NOT red-gate harvested third-party corpus text
     or line-wrapped content.

This module retains the original ban-list and Tailwind suppression. CSS custom
property identifiers are recognized only in declarations and var() references;
comments, strings, other tokens, and prose on the same line remain scanned.

Token policy (unchanged from doctrine-grep.yml)
-----------------------------------------------
  * BANNED tokens (case-insensitive), always flagged:
      revolutionary, unprecedented, world-class, seamless, industry-leading,
      cutting-edge, game-changing, breakthrough, best-in-class, immaculate,
      state-of-the-art, premier, Bo11y, Bolly, Jarvis, Wayne Slaughter
  * bare `leading` is flagged UNLESS the same line carries a Tailwind
      leading-{none,tight,snug,normal,relaxed,loose,N} utility class.
  * in .css files, a custom-property identifier in a declaration or var()
      reference is a code identifier; only that identifier is omitted.

Allowlist (.doctrine-allowlist) — robust semantics
--------------------------------------------------
Each non-comment line is a repo-relative path. It is classified as:
  * DIRECTORY prefix if it ends with "/"  -> exempts that path and everything under it.
  * GLOB           if it contains * ? [ ] -> matched with fnmatch against each path.
  * EXACT FILE     otherwise              -> exempts exactly that one path (and, as a
                                            convenience, anything under it if it turns
                                            out to be a directory on disk).
Matching is done with os.path / fnmatch semantics on normalised POSIX paths — never
as an unescaped regex — so wraps / ordering / special characters cannot mis-classify.

Usage:
  python3 scripts/check_banned_tokens.py [--root .] [--allowlist .doctrine-allowlist]
                                         [--files-from FILE] [--report-out FILE]

Payload mode treats receipts and attestations as untrusted scanner input:
  python3 scripts/check_banned_tokens.py --payload FILE
  python3 scripts/check_banned_tokens.py --payload - < receipt.json
The raw blob, JSON string values, and a strictly decoded DSSE payload are scanned
without CSS custom-property masking. The input is bounded, strict UTF-8; a
JSON-looking input must be unambiguous JSON. A declared payload that cannot be
decoded fails closed. Nested envelope decoding is unsupported and rejected.
Diagnostics contain only bounded locations and fixed reason codes, never payload
content. This is a token-policy precheck, not signature/schema/authorization proof.

Exit codes:
  0 — no banned-token hits (PASS)
  1 — one or more banned-token hits (Doctrine v7 §1 violation)
  2 — configuration / usage error
In payload mode, exit 1 also covers a fail-closed declared-payload decode error;
exit 2 covers an unreadable or missing input FILE and bad arguments.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import fnmatch
import json
import math
import os
import re
import subprocess
import sys

# --- Token policy (identical to the historical doctrine-grep.yml gate) --------
BANNED_NO_LEADING = re.compile(
    r"(revolutionary|unprecedented|world-class|seamless|industry-leading|"
    r"cutting-edge|game-changing|breakthrough|best-in-class|immaculate|"
    r"state-of-the-art|premier|Bo11y|Bolly|Jarvis|Wayne Slaughter)",
    re.IGNORECASE,
)
LEADING_RE = re.compile(r"\bleading\b", re.IGNORECASE)
TAILWIND_LEADING_RE = re.compile(
    r"leading-(none|tight|snug|normal|relaxed|loose|[0-9]+)", re.IGNORECASE
)
CSS_PROPERTY_RE = re.compile(
    r"(?:^|[;{])\s*(--[A-Za-z_][A-Za-z0-9_-]*)(?=\s*:)|"
    r"(?<![A-Za-z0-9_-])var\(\s*(--[A-Za-z_][A-Za-z0-9_-]*)(?=\s*[,\)])",
    re.MULTILINE,
)


def css_without_property_identifiers(source: str) -> str:
    """Mask identifier spans, using a lexical view that excludes comments/strings."""
    lexical = list(source)
    i = 0
    state = None
    while i < len(source):
        if state == "comment":
            if source[i:i + 2] == "*/":
                lexical[i:i + 2] = "  "
                state = None
                i += 2
                continue
            if source[i] != "\n":
                lexical[i] = " "
        elif state:
            if source[i] != "\n":
                lexical[i] = " "
            if source[i] == "\\" and i + 1 < len(source):
                if source[i + 1] != "\n":
                    lexical[i + 1] = " "
                i += 2
                continue
            if source[i] == state:
                state = None
        elif source[i:i + 2] == "/*":
            lexical[i:i + 2] = "  "
            state = "comment"
            i += 2
            continue
        elif source[i] in ("\"", "'"):
            state = source[i]
            lexical[i] = " "
        i += 1

    result = list(source)
    for match in CSS_PROPERTY_RE.finditer("".join(lexical)):
        group = 1 if match.group(1) else 2
        start, end = match.span(group)
        result[start:end] = " " * (end - start)
    return "".join(result)


def norm(p: str) -> str:
    """Normalise to a POSIX repo-relative path (no leading ./, no trailing /)."""
    p = p.replace(os.sep, "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


class Allowlist:
    """Robust path allowlist parsed from .doctrine-allowlist."""

    def __init__(self, dirs, globs, files):
        self.dirs = dirs      # list of dir prefixes (no trailing slash)
        self.globs = globs    # list of fnmatch patterns
        self.files = files    # set of exact file paths

    @classmethod
    def load(cls, path: str) -> "Allowlist":
        dirs, globs, files = [], [], set()
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    # Strip inline comments only when clearly separated, to avoid
                    # eating '#' that is part of a path (paths with '#' are absent
                    # here, but be conservative: only split on ' #').
                    if " #" in line:
                        line = line.split(" #", 1)[0].strip()
                    if not line:
                        continue
                    ends_dir = raw.rstrip("\n").rstrip().endswith("/")
                    n = norm(line)
                    if not n:
                        continue
                    if any(ch in n for ch in "*?[]"):
                        globs.append(n)
                    elif ends_dir:
                        dirs.append(n)
                    else:
                        # Exact file OR (if it resolves to a dir on disk) a dir prefix.
                        files.add(n)
                        dirs.append(n)  # belt-and-suspenders: treat as prefix too
        return cls(dirs, globs, files)

    def is_allowed(self, rel: str) -> bool:
        rel = norm(rel)
        if rel in self.files:
            return True
        for d in self.dirs:
            if rel == d or rel.startswith(d + "/"):
                return True
        for g in self.globs:
            if fnmatch.fnmatch(rel, g):
                return True
        return False


def list_repo_files(root: str, files_from):
    if files_from:
        with open(files_from, "r", encoding="utf-8") as fh:
            return [norm(x) for x in fh.read().splitlines() if x.strip()]
    # Prefer git ls-files (tracked only); fall back to a walk.
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files"],
            check=True, capture_output=True, text=True,
        ).stdout
        return [norm(x) for x in out.splitlines() if x.strip()]
    except Exception:
        acc = []
        for dp, dirs, names in os.walk(root):
            if ".git" in dirs:
                dirs.remove(".git")
            for n in names:
                acc.append(norm(os.path.relpath(os.path.join(dp, n), root)))
        return acc


def scan_file(path: str, *, leading_only: bool = False):
    """Return list of (lineno, text) hits for one file."""
    hits = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            source = fh.read()
            lexical = (css_without_property_identifiers(source)
                       if path.lower().endswith(".css") else source)
            for i, (line, code_line) in enumerate(
                    zip(source.split('\n'), lexical.split('\n')), 1):
                if not leading_only and BANNED_NO_LEADING.search(line):
                    hits.append((i, line))
                    continue
                if LEADING_RE.search(code_line) and not TAILWIND_LEADING_RE.search(line):
                    hits.append((i, line))
    except (IsADirectoryError, PermissionError):
        pass
    return hits


# Bounded profile for standalone untrusted-payload scanning; tree mode is
# intentionally unchanged. Adjust limits only through a reviewed profile.
MAX_PAYLOAD_BYTES = 1024 * 1024
MAX_JSON_DEPTH = 32
MAX_JSON_ITEMS = 32768
MAX_CANDIDATES = 32768
MAX_SCAN_CHARS = 8 * MAX_PAYLOAD_BYTES
MAX_HIT_LOCATIONS = 20


class PayloadDecodeError(ValueError):
    """Input could not be scanned completely; no raw data in diagnostics."""

    def __init__(self, field: str, reason: str):
        self.field = field
        self.reason = reason
        super().__init__(f"{field}: {reason}")


class _Candidates:
    def __init__(self):
        self.parts: list[str] = []
        self.chars = 0

    def add(self, text: str, field: str) -> None:
        self.chars += len(text)
        if len(self.parts) >= MAX_CANDIDATES or self.chars > MAX_SCAN_CHARS:
            raise PayloadDecodeError(field, "CANDIDATE_BUDGET")
        self.parts.append(text)


def _json_depth(text: str, field: str) -> None:
    """Bound nesting before decoding; brackets inside quoted strings don't count."""
    depth = 0
    quoted = False
    escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise PayloadDecodeError(field, "JSON_DEPTH_LIMIT")
        elif char in "]}":
            depth -= 1
    # The JSON decoder, not this lexical budget, checks full syntax.


def _strict_json(text: str, field: str, *, required: bool):
    """Return (is_json, value); explicit JSON-looking input fails closed."""
    stripped = text.lstrip()
    if stripped.startswith("\ufeff"):
        raise PayloadDecodeError(field, "UTF8_BOM")
    shaped = stripped.startswith(("{", "[", '"'))
    # The depth precheck is cheap and does not interpret or execute text.
    if required or shaped:
        _json_depth(text, field)

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PayloadDecodeError(field, "JSON_DUPLICATE_KEY")
            result[key] = value
        return result

    def reject_constant(_token):
        raise PayloadDecodeError(field, "JSON_NONFINITE")

    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise PayloadDecodeError(field, "JSON_NONFINITE")
        return value

    def bounded_int(token):
        if len(token) > 128:
            raise PayloadDecodeError(field, "JSON_INTEGER_LIMIT")
        return int(token)

    try:
        return True, json.loads(text, object_pairs_hook=unique_pairs,
                                parse_constant=reject_constant,
                                parse_float=finite_float, parse_int=bounded_int)
    except PayloadDecodeError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError, OverflowError) as exc:
        if required or shaped:
            raise PayloadDecodeError(field, "JSON_INVALID") from exc
        return False, None


def _check_string(value: str, field: str) -> None:
    # Escaped lone surrogates are accepted by Python's JSON decoder, but cannot
    # be canonical UTF-8 data; never crash or silently replace them in a scan.
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise PayloadDecodeError(field, "JSON_UNICODE_INVALID") from exc


def _append_json_candidates(value, candidates: _Candidates, field: str,
                            *, allow_top_envelope: bool) -> None:
    # Iterative traversal keeps structural expansion bounded independent of
    # interpreter recursion settings. Keys are visible in the reserialization;
    # each string value is also scanned separately.
    stack = [(value, True)]
    strings = []
    seen = 0
    while stack:
        item, root = stack.pop()
        seen += 1
        if seen > MAX_JSON_ITEMS:
            raise PayloadDecodeError(field, "JSON_ITEM_LIMIT")
        if isinstance(item, str):
            _check_string(item, field)
            strings.append(item)
        elif isinstance(item, dict):
            if "payload" in item and ("payloadType" in item or "signatures" in item):
                if not (root and allow_top_envelope):
                    raise PayloadDecodeError(field, "NESTED_ENVELOPE_UNSUPPORTED")
            # Budget before putting a large array/object on the stack.
            if len(item) > MAX_JSON_ITEMS - seen - len(stack):
                raise PayloadDecodeError(field, "JSON_ITEM_LIMIT")
            for key in item:
                _check_string(key, field)
            stack.extend((child, False) for child in reversed(list(item.values())))
        elif isinstance(item, list):
            if len(item) > MAX_JSON_ITEMS - seen - len(stack):
                raise PayloadDecodeError(field, "JSON_ITEM_LIMIT")
            stack.extend((child, False) for child in reversed(item))
    try:
        candidates.add(json.dumps(value, ensure_ascii=False, allow_nan=False), field)
    except (RecursionError, ValueError, OverflowError) as exc:
        if isinstance(exc, PayloadDecodeError):
            raise
        raise PayloadDecodeError(field, "JSON_SERIALIZATION_INVALID") from exc
    for item in strings:
        candidates.add(item, field)


def _payload_type_declares_json(payload_type) -> bool:
    if not isinstance(payload_type, str):
        return False
    media_type = payload_type.split(";", 1)[0].strip().lower()
    return media_type.endswith("/json") or media_type.endswith("+json")


def decode_payload_candidates(text: str) -> list[str]:
    """Bounded raw, JSON-visible and one-level decoded payload texts.

    Signature bytes remain opaque and are never decoded. This precheck does
    not determine whether a document is a valid or signed DSSE envelope.
    """
    if not isinstance(text, str) or len(text) > MAX_PAYLOAD_BYTES:
        raise PayloadDecodeError("input", "WIRE_BYTES_LIMIT")
    try:
        size = len(text.encode("utf-8", errors="strict"))
    except UnicodeError as exc:
        raise PayloadDecodeError("input", "UTF8_INVALID") from exc
    if not text.strip():
        raise PayloadDecodeError("input", "EMPTY_INPUT")
    if size > MAX_PAYLOAD_BYTES:
        raise PayloadDecodeError("input", "WIRE_BYTES_LIMIT")

    candidates = _Candidates()
    candidates.add(text, "input")
    valid, obj = _strict_json(text, "input", required=False)
    if not valid:
        return candidates.parts

    _append_json_candidates(obj, candidates, "input", allow_top_envelope=True)
    if not isinstance(obj, dict) or "payload" not in obj:
        return candidates.parts

    encoded = obj["payload"]
    if not isinstance(encoded, str) or not encoded:
        raise PayloadDecodeError("payload", "DECLARED_PAYLOAD_TYPE")
    if "payloadType" in obj and (not isinstance(obj["payloadType"], str)
                                 or not obj["payloadType"].strip()):
        raise PayloadDecodeError("payload", "MEDIA_TYPE_INVALID")
    try:
        decoded_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PayloadDecodeError("payload", "INVALID_BASE64") from exc
    if not decoded_bytes:
        raise PayloadDecodeError("payload", "EMPTY_PAYLOAD")
    if len(decoded_bytes) > MAX_PAYLOAD_BYTES:
        raise PayloadDecodeError("payload", "DECODED_BYTES_LIMIT")
    try:
        decoded_text = decoded_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise PayloadDecodeError("payload", "DECODED_UTF8_INVALID") from exc
    if not decoded_text.strip():
        raise PayloadDecodeError("payload", "EMPTY_PAYLOAD")
    candidates.add(decoded_text, "payload")

    decoded_valid, decoded_obj = _strict_json(
        decoded_text, "payload",
        required=_payload_type_declares_json(obj.get("payloadType")))
    if decoded_valid:
        _append_json_candidates(decoded_obj, candidates, "payload",
                                allow_top_envelope=False)
    return candidates.parts


def scan_payload_text(text: str):
    """Return (lineno, text) hits using the file policy without CSS masking."""
    hits = []
    for i, line in enumerate(text.split("\n"), 1):
        if BANNED_NO_LEADING.search(line):
            hits.append((i, line))
            continue
        if LEADING_RE.search(line) and not TAILWIND_LEADING_RE.search(line):
            hits.append((i, line))
    return hits


def run_payload_scan(path: str) -> int:
    try:
        if path == "-":
            raw = sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)
        else:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_PAYLOAD_BYTES + 1)
    except OSError:
        # The supplied filename and OS exception may contain untrusted/private
        # strings. Do not include either in workflow diagnostics.
        print("check_banned_tokens.py: cannot read payload input", file=sys.stderr)
        return 2

    try:
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise PayloadDecodeError("input", "WIRE_BYTES_LIMIT")
        try:
            source = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise PayloadDecodeError("input", "UTF8_INVALID") from exc
        candidates = decode_payload_candidates(source)
    except PayloadDecodeError as exc:
        print("::error::Doctrine v7 §1 violation: "
              f"fail-closed payload scan ({exc.field}:{exc.reason})")
        return 1

    total_hits = 0
    locations = []
    for candidate_index, candidate in enumerate(candidates, 1):
        for line_number, _text in scan_payload_text(candidate):
            total_hits += 1
            if len(locations) < MAX_HIT_LOCATIONS:
                locations.append((candidate_index, line_number))

    hit_files = 1 if total_hits else 0
    print(f"Doctrine v7 §1 banned-token scan (robust): "
          f"1 file(s) scanned, {total_hits} hit(s) in {hit_files} file(s).")

    if total_hits:
        print("::error::Doctrine v7 §1 violation: "
              f"{total_hits} banned-token hit(s) found.")
        print("Payload content withheld; resolve via authorized local review.")
        for candidate_index, line_number in locations:
            print(f"  candidate={candidate_index} line={line_number}")
        if total_hits > len(locations):
            print("Further hit locations omitted.")
        return 1

    print("Doctrine v7 §1 — banned-token scan: PASS (0 hits).")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Robust Doctrine v7 §1 banned-token scanner")
    ap.add_argument("--root", default=".")
    ap.add_argument("--allowlist", default=".doctrine-allowlist")
    ap.add_argument("--files-from", default=None,
                    help="scan only paths listed in this file (e.g. a PR diff)")
    ap.add_argument("--report-out", default=None)
    ap.add_argument("--payload", default=None, metavar="FILE",
                    help="scan one untrusted receipt/attestation payload "
                         "('-' reads stdin)")
    args = ap.parse_args(argv)

    if args.payload is not None:
        return run_payload_scan(args.payload)

    root = args.root
    allow = Allowlist.load(os.path.join(root, args.allowlist)
                           if not os.path.isabs(args.allowlist) else args.allowlist)
    files = list_repo_files(root, args.files_from)

    scanned = 0
    all_hits = {}  # rel -> [(lineno, text), ...]
    for rel in files:
        if allow.is_allowed(rel):
            continue
        full = os.path.join(root, rel)
        if not os.path.isfile(full):
            continue
        scanned += 1
        hits = scan_file(full)
        if hits:
            all_hits[rel] = hits

    total_hits = sum(len(v) for v in all_hits.values())
    print(f"Doctrine v7 §1 banned-token scan (robust): "
          f"{scanned} file(s) scanned, {total_hits} hit(s) in {len(all_hits)} file(s).")

    if args.report_out:
        with open(args.report_out, "w", encoding="utf-8") as fh:
            json.dump(
                {"scanned": scanned, "total_hits": total_hits,
                 "hits": {k: v for k, v in all_hits.items()}},
                fh, indent=2,
            )

    if total_hits:
        print("::error::Doctrine v7 §1 violation: "
              f"{total_hits} banned-token hit(s) found.")
        print("Each match below must be removed or — if it is a factual claim —")
        print("carry an adjacent citation. If the file legitimately enumerates or")
        print("verbatim-quotes third-party text (harvested corpus, KEV feed, arXiv")
        print("abstracts, ban-list docs), add its path to .doctrine-allowlist with a")
        print("reason (founder-authorized).")
        print("Hits (file:line:content):")
        for rel in sorted(all_hits):
            for ln, text in all_hits[rel]:
                snippet = text if len(text) <= 200 else text[:197] + "..."
                print(f"  {rel}:{ln}:{snippet}")
        return 1

    print("Doctrine v7 §1 — banned-token scan: PASS (0 hits).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
