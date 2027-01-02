#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173 · Doctrine v11
#
# Dockerfile COPY  <->  serve.py imports  <->  hf-sync deploy  LOCKSTEP guard.
#
# PERMANENT CI guard (no bandaid). Stops the recurring failure that broke the SZL
# estate three times on 2026-06-13: a module/asset is added to the GitHub repo and
# referenced (an `import` in serve.py, or a Dockerfile `COPY`), but it is NOT in
# BOTH the Dockerfile COPY set AND the hf-sync deployment contract — so the Space either
# BUILD_ERRORs (COPY of a file the Space never received) or silently serves a stub
# (a try/except-guarded import falls back because the module was never in the image).
#
# Three failure modes, three checks (any failure exits non-zero with a clear,
# file-named message saying WHICH set the file is missing from):
#
#   CHECK 1 — COPY source exists.
#       Every local source path in a Dockerfile COPY/ADD line must exist in the
#       repo. A missing source BUILD_ERRORs the HF Docker build at that line.
#       (Reproduces the a11oy/formula-404 incident: allodial.py etc. referenced
#        but not present in the COPY context.)
#
#   CHECK 2 — serve.py local imports are COPY'd.
#       Every LOCAL .py module that serve.py imports (and, transitively, every
#       local module those import — a bounded local-only scan) must be in the
#       Dockerfile COPY set, or the guarded import in the image falls back to a
#       stub at runtime. (Reproduces joules #349: szl_joules_truth.py imported,
#        never COPY'd -> silent stub -> merged-but-not-live.)
#
#   CHECK 3 — explicitly-COPY'd non-.py served assets are deployed to HF.
#       Every NON-.py asset brought in by an EXPLICIT PER-FILE Dockerfile COPY
#       (e.g. `COPY static/cathedral_app.js ...`, `COPY cathedral_genius.html ...`)
#       must be covered by the active deployment contract. The current contract
#       calls a commit-pinned reusable deployer with `dockerfile-path: Dockerfile`;
#       that controller derives the Space file set from COPY sources. Legacy callers
#       may instead enumerate APP_FILES / on.push.paths / front-door globs. A
#       per-file COPY that neither contract covers recreates GitHub<->HF drift.
#       Assets brought in by a DIRECTORY or GLOB COPY (e.g. `COPY static/ ./static/`,
#       `COPY console/ ./static/`) are the bulk vendored/built SPA tree that already
#       lives baked on the Space and is intentionally NOT re-mirrored by hf-sync (its
#       own comments document that re-syncing those LFS/vendor blobs reintroduces
#       pre-receive failures); those are treated as image-only and not flagged.
#       A committed allowlist (.github/copy-sync-lockstep.json -> "image_only_assets")
#       declares any remaining per-file assets intentionally baked-only (large/LFS
#       vendor blobs). This is an explicit, reviewed escape hatch, NOT a silent skip —
#       every exemption is named in-repo.
#
# stdlib ONLY (ast for imports, no third-party deps) so it runs anywhere with no
# install step, exactly like the sibling .github/dockerfile-copy-check.py.
#
# Exit 0 = all three checks pass. Exit 1 = at least one violation (printed with
# ::error:: GitHub-Actions annotations). Exit 2 = the guard could not run
# (missing Dockerfile/serve.py) — treated as a hard failure too.

import ast
import fnmatch
import glob as globmod
import hashlib
import json
import os
import posixpath
import re
import shlex
import sys

REPO_PY_EXT = ".py"


def normalize_repo_path(path):
    """Return one stable POSIX-form repository-relative path.

    Docker and GitHub Actions paths are slash-delimited even when this guard
    runs on Windows. Normalize at comparison boundaries so host path separators
    cannot create false drift failures.
    """
    value = str(path).replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return posixpath.normpath(value)


# --------------------------------------------------------------------------- #
# Dockerfile parsing (mirrors .github/dockerfile-copy-check.py handling).
# --------------------------------------------------------------------------- #
def logical_lines(text):
    """Yield Dockerfile logical instructions, joining backslash continuations."""
    buf = ""
    for raw in text.splitlines():
        line = raw.rstrip("\n")
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        buf += line
        yield buf
        buf = ""
    if buf:
        yield buf


def parse_copy_sources(instruction):
    """
    Return (sources, skip_reason) for a COPY/ADD instruction.
    skip_reason is set (sources empty) for intentionally-ignored instructions
    (multi-stage --from, remote URL ADD, unparseable).
    """
    m = re.match(r"^\s*(COPY|ADD)\s+(.*)$", instruction, re.IGNORECASE)
    if not m:
        return [], None
    verb = m.group(1).upper()
    rest = m.group(2).strip()

    if rest.startswith("["):
        try:
            tokens = json.loads(rest)
        except Exception:
            return [], "unparseable-json-array"
    else:
        try:
            tokens = shlex.split(rest)
        except Exception:
            tokens = rest.split()

    real = []
    for tok in tokens:
        if tok.startswith("--from="):
            return [], "multi-stage --from"
        if tok.startswith("--"):
            continue  # --chown=, --chmod=, --link, ...
        real.append(tok)

    if len(real) < 2:
        return [], "no-source-or-dest"

    sources = real[:-1]  # last token is the destination
    local_sources = []
    for src in sources:
        if verb == "ADD" and re.match(r"^[a-z][a-z0-9+.-]*://", src, re.IGNORECASE):
            continue
        local_sources.append(src)
    return local_sources, None


def collect_copy_sources(dockerfile_text):
    """Return (sources, skipped) — list of local COPY/ADD source path strings."""
    sources = []
    skipped = []
    for instr in logical_lines(dockerfile_text):
        if not re.match(r"^\s*(COPY|ADD)\b", instr, re.IGNORECASE):
            continue
        srcs, skip = parse_copy_sources(instr)
        if skip:
            skipped.append((instr.strip(), skip))
            continue
        for s in srcs:
            sources.append((s, instr.strip()))
    return sources, skipped


def expand_source_to_files(root, src):
    """
    Expand a single COPY source into the set of repo-relative file paths it
    actually brings into the image. Handles plain files, globs, and directories
    (recursively). Returns (files, exists_bool).
    """
    path = src if os.path.isabs(src) else os.path.join(root, src)
    matched = []
    if any(ch in src for ch in "*?[]"):
        hits = globmod.glob(path, recursive=True)
        for h in hits:
            if os.path.isfile(h):
                matched.append(normalize_repo_path(os.path.relpath(h, root)))
            elif os.path.isdir(h):
                for dp, _dn, fns in os.walk(h):
                    for fn in fns:
                        matched.append(normalize_repo_path(
                            os.path.relpath(os.path.join(dp, fn), root)
                        ))
        return matched, bool(hits)
    if not os.path.exists(path):
        return [], False
    if os.path.isdir(path):
        for dp, _dn, fns in os.walk(path):
            for fn in fns:
                matched.append(normalize_repo_path(
                    os.path.relpath(os.path.join(dp, fn), root)
                ))
        return matched, True
    matched.append(normalize_repo_path(os.path.relpath(path, root)))
    return matched, True


# --------------------------------------------------------------------------- #
# serve.py import analysis (ast — bounded local-module transitive scan).
# --------------------------------------------------------------------------- #
def local_module_files(root):
    """
    Map of importable local top-level module name -> repo-relative file path.
    Includes top-level <name>.py and packages (<name>/__init__.py).
    """
    mods = {}
    for entry in sorted(os.listdir(root)):
        full = os.path.join(root, entry)
        if os.path.isfile(full) and entry.endswith(REPO_PY_EXT):
            mods[entry[:-3]] = entry
        elif os.path.isdir(full) and os.path.isfile(os.path.join(full, "__init__.py")):
            mods[entry] = normalize_repo_path(os.path.join(entry, "__init__.py"))
    return mods


def imported_top_names(py_path):
    """Top-level module names imported by a .py file (ast; absolute imports only)."""
    with open(py_path, "r", encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src, filename=py_path)
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            # Skip relative imports (level>0); they resolve within a package.
            if node.level and node.level > 0:
                continue
            if node.module:
                names.add(node.module.split(".")[0])
    return names


def transitive_local_imports(root, entry_files, local_mods):
    """
    Starting from entry_files, follow imports that resolve to LOCAL modules and
    return the set of local module NAMES reachable (bounded; local-only).
    """
    seen_files = set()
    reached = set()
    stack = list(entry_files)
    while stack:
        f = stack.pop()
        full = os.path.join(root, f)
        if f in seen_files or not os.path.isfile(full):
            continue
        seen_files.add(f)
        try:
            names = imported_top_names(full)
        except SyntaxError as e:
            print(f"::warning::could not ast-parse {f} for import scan: {e}")
            continue
        for n in names:
            if n in local_mods:
                reached.add(n)
                stack.append(local_mods[n])
    return reached


# --------------------------------------------------------------------------- #
# hf-sync deployment-contract parsing.
# --------------------------------------------------------------------------- #
def workflow_job_blocks(workflow_text):
    """Yield ``(job_id, block_lines, job_indent)`` from a workflow's jobs map."""
    lines = workflow_text.splitlines()
    parsed = []
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        entry = yaml_mapping_entry(stripped)
        if entry:
            parsed.append((index, len(raw) - len(raw.lstrip()), entry))
    if not parsed:
        return []
    top_indent = min(indent for _index, indent, _entry in parsed)
    jobs_entries = [
        item
        for item in parsed
        if item[1] == top_indent and item[2][0] == "jobs"
    ]
    if len(jobs_entries) != 1 or jobs_entries[0][2][1]:
        return []
    jobs_index, jobs_indent, _entry = jobs_entries[0]

    blocks = []
    current_id = None
    current_lines = []
    job_indent = None

    for raw in lines[jobs_index + 1:]:
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if stripped and not stripped.startswith("#") and indent <= jobs_indent:
            break
        entry = yaml_mapping_entry(stripped) if stripped else None
        substantive = bool(stripped and not stripped.startswith("#"))
        if substantive and indent > jobs_indent and job_indent is None:
            job_indent = indent
        if substantive and indent == job_indent:
            if not entry:
                return []
            job_id, value = entry
            if job_id == "<<" or value:
                # Inline jobs and merges are deliberately unsupported:
                # accepting a partial parse could prove an inert snippet.
                return []
            if current_id is not None:
                blocks.append((current_id, current_lines, job_indent))
            current_id = job_id
            current_lines = [raw]
            continue
        if current_id is not None:
            current_lines.append(raw)
    if current_id is not None:
        blocks.append((current_id, current_lines, job_indent))
    return blocks


def strip_yaml_comment(value):
    """Strip a YAML comment marker only outside quotes and after whitespace."""
    quote = None
    escaped = False
    index = 0
    while index < len(value):
        char = value[index]
        if quote == '"':
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
        elif quote == "'":
            if char == "'":
                if index + 1 < len(value) and value[index + 1] == "'":
                    index += 1
                else:
                    quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
        index += 1
    return value.strip()


def _yaml_double_quoted_key(value):
    """Decode YAML double-quoted key escapes without a YAML dependency."""
    simple = {
        "0": "\0", "a": "\a", "b": "\b", "t": "\t", "n": "\n",
        "v": "\v", "f": "\f", "r": "\r", "e": "\x1b", " ": " ",
        '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0",
        "L": "\u2028", "P": "\u2029",
    }
    decoded = []
    index = 0
    while index < len(value):
        char = value[index]
        if char != "\\":
            decoded.append(char)
            index += 1
            continue
        index += 1
        if index >= len(value):
            return None
        escape = value[index]
        if escape in simple:
            decoded.append(simple[escape])
            index += 1
            continue
        widths = {"x": 2, "u": 4, "U": 8}
        width = widths.get(escape)
        if width is None:
            return None
        digits = value[index + 1:index + 1 + width]
        if len(digits) != width or not re.fullmatch(r"[0-9A-Fa-f]+", digits):
            return None
        try:
            decoded.append(chr(int(digits, 16)))
        except (ValueError, OverflowError):
            return None
        index += 1 + width
    return "".join(decoded)


def yaml_mapping_entry(stripped):
    """Return a simple YAML mapping key/value pair, decoding quoted keys."""
    match = re.match(
        r'^(?:"(?P<double>(?:\\.|[^"\\])*)"|'
        r"'(?P<single>(?:''|[^'])*)'|"
        r"(?P<bare><<|[A-Za-z_][A-Za-z0-9_-]*))\s*:\s*(?P<value>.*)$",
        stripped,
    )
    if not match:
        return None
    if match.group("double") is not None:
        key = _yaml_double_quoted_key(match.group("double"))
        if key is None:
            return None
    elif match.group("single") is not None:
        key = match.group("single").replace("''", "'")
    else:
        key = match.group("bare")
    value = strip_yaml_comment(match.group("value"))
    return key, value


def yaml_scalar_value(value):
    """Parse the YAML string-scalar spellings supported by this guard."""
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return False, None
        return isinstance(parsed, str), parsed
    if value.startswith("'"):
        if not value.endswith("'") or len(value) < 2:
            return False, None
        return True, value[1:-1].replace("''", "'")
    if "'" in value or '"' in value:
        return False, None
    return True, value


def yaml_scalar_matches(value, expected):
    """Compare a plain or quoted scalar, failing closed on invalid quoting."""
    valid, parsed = yaml_scalar_value(value)
    return valid and parsed == expected


def _exact_yaml_child_mapping(lines, parent_index, parent_indent, expected):
    """Match a flat YAML mapping exactly, rejecting aliases and nested values."""
    children = []
    for raw in lines[parent_index + 1:]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent <= parent_indent:
            break
        children.append((indent, stripped))
    if not children:
        return False
    child_indent = min(indent for indent, _stripped in children)
    if any(indent != child_indent for indent, _stripped in children):
        return False

    observed = {}
    for _indent, stripped in children:
        entry = yaml_mapping_entry(stripped)
        if not entry or entry[0] == "<<" or entry[0] in observed:
            return False
        observed[entry[0]] = entry[1]
    return (
        set(observed) == set(expected)
        and all(yaml_scalar_matches(observed[key], value)
                for key, value in expected.items())
    )


# REPORT_PATH moved inside the harness directory by owner-merged main (#4712/#4715).
REVIEWED_TOP_LEVEL_ENV = {
    "GH_TOKEN": "${{ github.token }}",
    "CANONICAL_SPACE": "SZLHOLDINGS/a11oy",
    "CANONICAL_ORIGIN": "https://szlholdings-a11oy.hf.space",
    "REPORT_PATH": "tools/readiness-harness/reports/canonical-a11oy-relock-v4.json",
}
REVIEWED_TOP_LEVEL_PERMISSIONS = {"contents": "read"}
REVIEWED_TOP_LEVEL_CONCURRENCY = {
    # All admitted events still serialize with recovery and maintenance.
    "group": (
        "${{ (github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success') "
        "&& 'sync-relock-canonical-a11oy' || 'sync-relock-inactive-a11oy' }}"
    ),
    "cancel-in-progress": "false",
}


def workflow_has_reviewed_inherited_context(workflow_text):
    """Bind inherited deploy context and reject workflow-level run defaults."""
    lines = workflow_text.splitlines()
    substantive = [
        (index, raw, raw.strip(), len(raw) - len(raw.lstrip()))
        for index, raw in enumerate(lines)
        if raw.strip() and not raw.strip().startswith("#")
    ]
    if not substantive:
        return False
    top_indent = min(indent for _index, _raw, _stripped, indent in substantive)
    top_entries = []
    for index, _raw, stripped, indent in substantive:
        if indent != top_indent:
            continue
        entry = yaml_mapping_entry(stripped)
        if not entry:
            return False
        top_entries.append((index, entry))

    allowed = {"name", "run-name", "on", "permissions", "concurrency", "env", "jobs"}
    keys = [entry[0] for _index, entry in top_entries]
    if len(keys) != len(set(keys)) or not set(keys).issubset(allowed):
        return False
    required = {"on", "permissions", "concurrency", "env", "jobs"}
    if not required.issubset(keys):
        return False

    by_key = {entry[0]: (index, entry[1]) for index, entry in top_entries}
    for key in ("on", "permissions", "concurrency", "env", "jobs"):
        if by_key[key][1]:
            return False
    return (
        _exact_yaml_child_mapping(
            lines, by_key["permissions"][0], top_indent,
            REVIEWED_TOP_LEVEL_PERMISSIONS,
        )
        and _exact_yaml_child_mapping(
            lines, by_key["concurrency"][0], top_indent,
            REVIEWED_TOP_LEVEL_CONCURRENCY,
        )
        and _exact_yaml_child_mapping(
            lines, by_key["env"][0], top_indent, REVIEWED_TOP_LEVEL_ENV,
        )
    )


def yaml_sequence_items(lines, entry_index, property_indent, value):
    """Return an ordered inline or indented YAML sequence."""
    if value:
        if value.startswith("[") and value.endswith("]"):
            content = value[1:-1]
            items = []
            item_start = 0
            quote = None
            escaped = False
            index = 0
            while index < len(content):
                char = content[index]
                if quote == '"':
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        quote = None
                elif quote == "'":
                    if char == "'":
                        if index + 1 < len(content) and content[index + 1] == "'":
                            index += 1
                        else:
                            quote = None
                elif char in {"'", '"'}:
                    quote = char
                elif char == ",":
                    items.append(content[item_start:index])
                    item_start = index + 1
                index += 1
            if quote is not None or escaped:
                return None
            items.append(content[item_start:])
        else:
            items = [value]
        normalized = []
        for item in items:
            item = item.strip()
            if not item:
                continue
            valid, item = yaml_scalar_value(item)
            if not valid:
                return None
            normalized.append(item)
        return normalized

    items = []
    for raw in lines[entry_index + 1:]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent <= property_indent:
            break
        item = re.match(r"^-\s*(.*?)\s*$", stripped)
        if item:
            value = strip_yaml_comment(item.group(1)).strip()
            valid, value = yaml_scalar_value(value)
            if not valid:
                return None
            items.append(value)
    return items


def github_branch_pattern_matches_main(pattern):
    """Match ``main`` with GitHub Actions filter-pattern semantics."""
    tokens = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            if index + 1 >= len(pattern):
                return None
            tokens.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                tokens.append(".*")
                index += 2
            else:
                tokens.append("[^/]*")
                index += 1
            continue
        if char in {"?", "+"}:
            if not tokens:
                return None
            tokens[-1] = "(?:%s)%s" % (tokens[-1], char)
            index += 1
            continue
        if char == "[":
            close = pattern.find("]", index + 1)
            if close < 0:
                return None
            members = pattern[index + 1:close]
            if not members or not re.fullmatch(r"[A-Za-z0-9-]+", members):
                return None
            try:
                re.compile("[" + members + "]")
            except re.error:
                return None
            tokens.append("[" + members + "]")
            index = close + 1
            continue
        tokens.append(re.escape(char))
        index += 1
    try:
        return re.fullmatch("".join(tokens), "main") is not None
    except re.error:
        return None


def ordered_branch_patterns_include_main(patterns):
    """Evaluate ordered GitHub positive/negative branch patterns for main."""
    included = False
    for pattern in patterns:
        negative = pattern.startswith("!")
        candidate = pattern[1:] if negative else pattern
        matches = github_branch_pattern_matches_main(candidate)
        if matches is None:
            return False
        if matches:
            included = not negative
    return included


def workflow_has_unfiltered_main_push(workflow_text):
    """Require a top-level push trigger that includes main without path filters."""
    lines = workflow_text.splitlines()
    parsed = []
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        entry = yaml_mapping_entry(stripped)
        if entry:
            parsed.append((index, len(raw) - len(raw.lstrip()), entry))
    if not parsed:
        return False
    top_indent = min(indent for _index, indent, _entry in parsed)
    on_entries = [
        (index, indent, entry)
        for index, indent, entry in parsed
        if indent == top_indent and entry[0] == "on"
    ]
    if len(on_entries) != 1 or on_entries[0][2][1]:
        return False

    on_index, on_indent, _entry = on_entries[0]
    on_block = []
    for index, raw in enumerate(lines[on_index + 1:], start=on_index + 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent <= on_indent:
            break
        entry = yaml_mapping_entry(stripped)
        on_block.append((index, indent, entry))
    if not on_block:
        return False
    event_indent = min(indent for _index, indent, _entry in on_block)
    if any(entry is None for _index, indent, entry in on_block
           if indent == event_indent):
        return False
    push_entries = [
        item
        for item in on_block
        if item[1] == event_indent and item[2][0] == "push"
    ]
    if len(push_entries) != 1 or push_entries[0][2][1]:
        return False

    push_index, push_indent, _entry = push_entries[0]
    push_block = []
    for index, raw in enumerate(lines[push_index + 1:], start=push_index + 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent <= push_indent:
            break
        entry = yaml_mapping_entry(stripped)
        push_block.append((index, indent, entry))
    if not push_block:
        return True

    property_indent = min(indent for _index, indent, _entry in push_block)
    if any(entry is None for _index, indent, entry in push_block
           if indent == property_indent):
        return False
    properties = [
        item for item in push_block if item[1] == property_indent
    ]
    property_keys = {entry[0] for _index, _indent, entry in properties}
    if property_keys & {"<<", "paths", "paths-ignore", "branches-ignore"}:
        return False
    branch_entries = [
        item for item in properties if item[2][0] == "branches"
    ]
    if not branch_entries:
        return not (property_keys & {"tags", "tags-ignore"})
    if len(branch_entries) != 1:
        return False
    branch_index, _indent, (_key, value) = branch_entries[0]
    branch_patterns = yaml_sequence_items(
        lines,
        branch_index,
        property_indent,
        value,
    )
    return branch_patterns is not None and ordered_branch_patterns_include_main(
        branch_patterns
    )


REVIEWED_WORKFLOW_RUN_TRIGGER = (
    "workflow_run:",
    'workflows: ["Solo Green Merge"]',
    "types: [completed]",
)
# A solo green lane merge is made with GITHUB_TOKEN, so GitHub suppresses the
# push event and this workflow never runs for it: the release manifest lags main
# and the parity gate then blocks every pull request. The lane completion is the
# only admitted non-push activation, and it must be this exact trigger. The
# source-admission condition admits only a successful lane run.
REVIEWED_WORKFLOW_DISPATCH_SHA256 = (
    "25e89c0ccce352f583a2c2e00a3cde6bd3672e2fd4d6492d4e07c733a3d34000"
)


def workflow_has_reviewed_event_scope(workflow_text):
    """Reject any unreviewed event that could activate provider credentials."""
    lines = workflow_text.splitlines()
    parsed = []
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        entry = yaml_mapping_entry(stripped)
        if entry:
            parsed.append((index, len(raw) - len(raw.lstrip()), entry))
    if not parsed:
        return False
    top_indent = min(indent for _index, indent, _entry in parsed)
    on_entries = [
        item for item in parsed
        if item[1] == top_indent and item[2][0] == "on"
    ]
    if len(on_entries) != 1 or on_entries[0][2][1]:
        return False
    on_index, on_indent, _entry = on_entries[0]
    children = []
    for index, raw in enumerate(lines[on_index + 1:], start=on_index + 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent <= on_indent:
            break
        children.append((index, indent, yaml_mapping_entry(stripped)))
    if not children:
        return False
    event_indent = min(indent for _index, indent, _entry in children)
    events = [item for item in children if item[1] == event_indent]
    if any(entry is None for _index, _indent, entry in events):
        return False
    keys = [entry[0] for _index, _indent, entry in events]
    if len(keys) != len(set(keys)) or set(keys) not in (
        {"push"},
        {"push", "workflow_dispatch"},
        {"push", "workflow_run", "workflow_dispatch"},
    ):
        return False
    run_entries = [item for item in events if item[2][0] == "workflow_run"]
    if run_entries:
        run_index, _run_indent, (_run_key, run_value) = run_entries[0]
        if run_value:
            return False
        block = []
        for raw in lines[run_index:]:
            if block and raw.strip() and not raw.lstrip().startswith("#"):
                indent = len(raw) - len(raw.lstrip())
                if indent <= event_indent:
                    break
            block.append(raw)
        reviewed = tuple(line.strip() for line in block
                         if line.strip() and not line.lstrip().startswith("#"))
        if reviewed != REVIEWED_WORKFLOW_RUN_TRIGGER:
            return False
    dispatch = [item for item in events if item[2][0] == "workflow_dispatch"]
    if not dispatch:
        return True
    dispatch_index, _indent, (_key, dispatch_value) = dispatch[0]
    if dispatch_value:
        return False
    block = []
    for raw in lines[dispatch_index:]:
        if block and raw.strip() and not raw.lstrip().startswith("#"):
            indent = len(raw) - len(raw.lstrip())
            if indent <= event_indent:
                break
        block.append(raw)
    digest = hashlib.sha256("\n".join(block).strip().encode("utf-8")).hexdigest()
    return digest == REVIEWED_WORKFLOW_DISPATCH_SHA256


SOURCE_DERIVED_CONTROLLER_REVISIONS = frozenset({
    # Reviewed reusable-hf-deploy controller that expands Dockerfile COPY
    # sources into the HF payload. A generic 40-hex pin proves immutability,
    # not this capability; additions require an explicit guard review.
    "12fd7665c0b925b636efcbecc68c21483d4fa60a",
})


REVIEWED_SOURCE_ADMISSION_JOB_SHA256 = "27d4596fd9f6917961ecd504caca548840eca53c319f0fcd76b40a05eed2d1e3"
REVIEWED_SOURCE_ADMISSION_HELPER_SHA256 = "9184aea135b776023f73f7615cc77a44c1aee8395e042853ded04deb7d170189"
# The deploy path is source-admission -> preflight -> deploy -> runtime-config.
# Preflight admits current main before any provider effect, reads the runtime
# stage without restarting it, requires an open deploy window while SQLite lives
# on the bucket mount, re-admits current main before each configuration command,
# and each helper re-reads exact main before each provider mutation. Any
# configuration error fails; each changed configuration batch is observed with
# the sole read-only handover helper before another batch or publication.
# Current main is re-admitted before deploy; runtime-config repeats those
# observations and re-admits main before any deferred configuration write
# against the deployed revision. Every gate is an invariant (protected main, newest main
# wins, live source binding), never an exact run, artifact or parent identity.
# These exact job bodies and their complete local helper closure establish
# reviewed source coverage only; they never establish provider success.
REVIEWED_PREFLIGHT_JOB_SHA256 = "b0dcb81c0f7b8e00fcc27af193cb1113c788b95613be8638ea2d3e7a0b9f8b32"
REVIEWED_RUNTIME_CONFIG_JOB_SHA256 = "97e8984ca6c46878b548d7815c52ea5b3048a81d5639964cc9e9729815653d28"
# This exact post-deploy readiness job has no provider credential, verifies the
# candidate at both literal reviewed origins, witnesses both routes in the
# package-bound Chromium revision, and gates relock on success.
# Re-pinned after owner-merged main: #4712 (933041b) moved VERDICT_PATH inside this
# job and #4686 (19c62f0) added the fail-closed --out guard to probe_runner.mjs.
REVIEWED_READINESS_VERDICT_JOB_SHA256 = "eade691f88a879ed6586d54669df40d990d0bc768bbf99b5b5fcec231201cec1"
# The relock job holds the provider read credential and consumes the readiness
# verdict.  Bind its complete job body so an extra step, secret, permission, or
# failure bypass cannot inherit that authority unnoticed.
REVIEWED_RELOCK_JOB_SHA256 = "7ecd3eb7e956dc1d87af222b81841f600c0f058a69c8db1caf2584903d65c94b"
# The separate collection job is authenticated only for the fixed GET export.
REVIEWED_EXECUTION_READINESS_JOB_SHA256 = "b328754066726d8d1124e38db3abb215353f45444ef4ebcf39fc582c22a4006f"
# The GET-only handoff freezes independent expected context and authority pins.
# Its manual verification branch excludes every provider configuration/deploy job.
REVIEWED_EXECUTION_HANDOFF_JOB_SHA256 = "47050a7683666de9caaedf6a8c724047082a28d07646ed3a3a9f03ad3e457ba2"
REVIEWED_DEPLOY_HELPERS_SHA256 = {
    ".github/scripts/stage_execution_evidence.sh": "60368092ef16aa055049f309aa40863a0dbeca89d2b8496b7ed786f7d0cce254",
    # Reviewed GET-only handoff, collection, public authority materialization and crypto closure.
    ".github/scripts/admit_execution_handoff.py": "e5778f3fd0c7805a862e2fce537c2ee1d8eb486695829ab48e3c024dc40d4e82",
    # The first source-admission gate imports this pure plan parser by a fixed path.
    # Its complete bytes are part of the reviewed deployment helper closure.
    "scripts/estate_repair_dispatch.py": "94bbbf48839e9d394264986255d87590e33a2b75aba3fd7d8d9a17b62e68982e",
    ".github/scripts/collect_execution_readiness.py": "95d3e618cdb29e949d77d3f3a5bfb1f592d828eeb8d3acd1978fd7e90aa94e1a",
    ".github/scripts/materialize_execution_authority_pins.py": "70c0aa8857127ce4cec78e512b8f1ccc36affb78ab5ee334f6b8c6f003f448df",
    "szl_execution_readiness.py": "9b4b4102037ee1f941bf4a6e01ad05e163c9159722ab394a6833a58fb51e49cd",
    "observer_adapters.py": "84b80c124c8e6e70c0292934f150873ea93340a8995795e48cab477628e90b66",
    "tools/__init__.py": "977b49ccb946ca7e2517eca225e7601a9d0762a7edfea904b519c1cc29f68ab0",
    "tools/execution_acceptance.py": "85bb391bf9d8423c35cc7043be5862e13a1e8b8c0540813b0e85123f2e6504d3",
    # Read-only runtime-stage classifier; it has no provider write path.
    ".github/scripts/resume_hf_space.py": "169bce8b9258908dd1d21fd286920204ccf769370da999ecb5e8fc6e46e6ed9a",
    # Read-only wait for the deployed revision after a convergence write.
    ".github/scripts/await_hf_runtime_serving.py": "2fb80ffe94124f359e55166f51e2c24105033348adc624421619a4311d42b98e",
    # Read-only observation after each configuration batch, including deferred writes.
    ".github/scripts/await_hf_configuration_handover.py": "3f4b8f1a49174910d435071e7094f947cf262bc2d5076b599c2484222bf5f5e6",
    # Zero-write post-cutover release admission, bound to private HEAD and canonical store health.
    ".github/scripts/admit_hf_fenced_runtime.py": "7830a217e26aa398e9df098817c8a0a420ce3c73d8452eecc68c4efaa624226d",
    "scripts/configure_hf_series_a_runtime.py": "2a9b18a68acf1648ae883e7c4576ad2bdd2a5c4735c48b39fc5bc1df03da0ef2",
    "scripts/configure_hf_gdw_runtime.py": "b0eedfdda3cbb9d2e2b728aa84abc116f0e6f8923c7132a337407245d902a5ad",
    # Installed-authority verifier imported by both configure helpers, with
    # its pinned verification key and static fallback source.
    "scripts/verify_installed_authority.py": "4e845165d3f3193a69d3e2e76a63e555f82b80f5e6eaf4f1b27634ccb59c1fda",
    "ayllu/keys/council-runtime-2026-12-14.pub": "2c594604ba56a06046c507572652b207f83ab35cfaf9ef998661a4544f41e3e0",
    "szl_dsse.py": "fc3c3eed77980353a859db3f7ab0f03ef41c49efd40b205cd3fd0743af25359a",
    # The runtime signer whose served public key the verifier checks.
    "a11oy_signing_key.py": "3315e58f39e0727590ecd6545f4f125d40b2ff0eea9f5fced15539da5d764d5c",
    # Read-only exact-byte verifier used only by the least-privilege readiness job.
    ".github/scripts/verify_platform_candidate_preview.py": "ca834942ff6d55dab48f92a61d578c40de8782b72db068a4c5518660cb6e76a1",
    # Read-only browser witness with fixed public origins and exact GET closure.
    "scripts/witness_platform_candidate_preview.py": "292cbddfc9b603c3a17ca301f07270e9cef309a382548c0ec88fa89f60bb9604",
    ".github/requirements/platform-candidate-browser.txt": "a676dfbac807caaccbcebd65d7dbf43101d2f9a1f3583f956d0743ba3e1b44fa",
    ".github/scripts/publish_readiness_verdict.py": "e823c027fa3be4e440fdbbe99681fa903da70b86aecf785f3f7a795045f439a5",
    "tools/readiness-harness/probe_runner.mjs": "e86a9f04ba3e17b21f12e06a5ccbb5f2725d05863ca760671c4f2aa93de8b8be",
    "tools/readiness-harness/canonical_unavailable.mjs": "ca50ca28195281bccdc3cfae09831eabdacff2028946ebaf0c403776cb905e24",
    "tools/readiness-harness/tabs.json": "612c58b45c69811305c96b1b23fa010a842a1a1b960fc83bcaf82bc589484c0a",
    # Read-only terminal verifier used by the exact relock job.
    ".github/scripts/verify_canonical_a11oy.py": "4059bfbc9cc6018dd1435fab1d6ab22ac7d30df97d338118884d47ec531e38b7",
    # LAP119 execution-pin-refresh lane: fresh-read pin helpers.
    # 2026-12-10 pin-contract fix: the Space publish is derived (never the
    # GitHub SHA), so pin advance proves the source via build_revision and
    # requires space_sha == runtime_sha. Reviewed pin advanced accordingly.
    ".github/scripts/read_execution_pins.py": "cdf98152ae85a61fcc9206175655d52dc9fd2b4805b5df6f30c968a3c66298ea",
    ".github/scripts/advance_execution_pins.py": "63c70c1f2c39aaab4eb2721707d2980c08b6c7b73c048622f863c24288e022ba",
}
REVIEWED_DEPLOY_GATES = {
    "needs": "[source-admission, preflight]",
    "if": "${{ needs.source-admission.outputs.publish == 'true' && needs.preflight.result == 'success' && needs.preflight.outputs.publish == 'true' }}",
}
REVIEWED_DEPLOY_PERMISSIONS = {
    "contents": "read", "id-token": "write", "attestations": "write",
}
REVIEWED_DEPLOY_INPUTS = {
    "runtime-identity": "true",
    "hf-repo": "SZLHOLDINGS/a11oy",
    "ref": "${{ github.sha }}",
    "require-default-branch-tip": "true",
    "dockerfile-path": "Dockerfile",
    "include-readme": "true",
    "prune": "true",
    "wait-running": "1200",
    "restart-space": "${{ needs.preflight.outputs.restart_required == 'true' }}",
    "source-revision-variable": "SZL_GIT_SHA",
    "source-revision-probe-path": "/api/build-info",
    # #3770 publisher-generated release manifest (exact reviewed values).
    "release-manifest-file": ".szl-release-manifest.json",
    "release-served-artifact": "console/index.html",
    "release-api-contract": "docs/api-contract.md",
    "release-model-identity-args": "A11OY_ALLOY_GGUF_REPO@A11OY_ALLOY_GGUF_REV",
    "smoke-paths": '["/","/api/livez","/api/build-info","/api/a11oy/v1/honest","/api/a11oy/healthz","/api/a11oy/v1/brain/capabilities","/api/a11oy/v1/readiness/tab-matrix?view=summary","/api/a11oy/v1/series-a/status","/holographic","/holographic/","/static/3d/holographic.html","/assets/brain-frontier-v7.css","/assets/brain-frontier-v7.js","/assets/brain-frontier-v7.json","/static/landing-honest-bind.js","/assets/landing-honest-bind.js","/atelier/frontier","/api/a11oy/v1/atelier/frontier/registry","/api/a11oy/v1/atelier/frontier/evaluate?evidence=90&repeatability=90&coverage=90&governance=90&safety=1&energy_state=UNAVAILABLE","/api/a11oy/v1/atelier/frontier/evaluate?safety=0","/preview/platform-a11oy/","/preview/platform-a11oy/source.json"]',
}
REVIEWED_DEPLOY_SECRETS = {
    "HF_TOKEN": "${{ secrets.HF_ORG_TOKEN || secrets.HF_TOKEN }}",
}
# Incident-only jobs retired with the durable v1 acquisition. Their exact
# parent, run, artifact and namespace pins livelocked every later main.
RETIRED_DEPLOY_JOBS = frozenset({
    "recovery-reconciliation",
    "manual-prerequisites",
    "durable-acquisition",
    "resume-paused-space",
    "publish-finance-projection",
})


def job_has_source_derived_deploy_contract(block_lines, job_indent, *,
                                         admission_verified=False,
                                         preflight_verified=False,
                                         runtime_verified=False):
    """Recognize only the exact reviewed admission/preflight deploy graph."""
    property_indents = []
    for raw in block_lines[1:]:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            indent = len(raw) - len(raw.lstrip())
            if indent > job_indent:
                property_indents.append(indent)
    if not property_indents:
        return False
    property_indent = min(property_indents)

    direct = {}
    with_index = None
    secrets_index = None
    permissions_index = None
    for index, raw in enumerate(block_lines[1:], start=1):
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if indent != property_indent:
            continue
        entry = yaml_mapping_entry(stripped)
        if not entry or entry[0] == "<<" or entry[0] in direct:
            return False
        direct[entry[0]] = entry[1]
        if entry[0] == "with":
            if entry[1]:
                return False
            with_index = index
        elif entry[0] == "secrets":
            if entry[1]:
                return False
            secrets_index = index
        elif entry[0] == "permissions":
            if entry[1]:
                return False
            permissions_index = index

    expected_direct = {
        "name": "Deploy, source-bind, and attest exact surface",
        "needs": REVIEWED_DEPLOY_GATES["needs"],
        "if": REVIEWED_DEPLOY_GATES["if"],
        "uses": (
            "szl-holdings/.github/.github/workflows/"
            "reusable-hf-deploy.yml@12fd7665c0b925b636efcbecc68c21483d4fa60a"
        ),
        "with": "",
        "secrets": "",
        "permissions": "",
    }
    if (direct != expected_direct or with_index is None or secrets_index is None
            or permissions_index is None):
        return False
    if not (admission_verified and preflight_verified and runtime_verified
            ):
        # Empty gates and a source-only gate cannot bypass the preflight.
        return False

    matched_inputs = {}
    contract_only_seen = False
    with_indent = None
    for raw in block_lines[with_index + 1:]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent <= property_indent:
            break
        if with_indent is None:
            with_indent = indent
        if indent != with_indent:
            continue
        entry = yaml_mapping_entry(stripped)
        if not entry or entry[0] == "<<":
            return False
        key, value = entry
        if key == "contract-only":
            if contract_only_seen or not yaml_scalar_matches(value, "false"):
                return False
            contract_only_seen = True
            continue
        if key in matched_inputs or key not in REVIEWED_DEPLOY_INPUTS:
            return False
        expected = REVIEWED_DEPLOY_INPUTS[key]
        if key == "restart-space":
            matched_inputs[key] = value == expected
        else:
            matched_inputs[key] = yaml_scalar_matches(value, expected)
    if (set(matched_inputs) != set(REVIEWED_DEPLOY_INPUTS)
            or not all(matched_inputs.values())):
        return False
    return (_exact_yaml_child_mapping(
        block_lines, secrets_index, property_indent, REVIEWED_DEPLOY_SECRETS
    ) and _exact_yaml_child_mapping(
        block_lines, permissions_index, property_indent, REVIEWED_DEPLOY_PERMISSIONS
    ))


def _job_body_sha256(lines):
    return hashlib.sha256("\n".join(lines).strip().encode("utf-8")).hexdigest()


def job_requires_successful_needs(block_lines, job_indent, expected_needs,
                                  expected_condition=None):
    """Require exact dependencies and their reviewed success-only condition.

    An explicit condition is accepted only when the caller names the complete
    reviewed expression. The default still refuses any explicit condition.
    """
    property_indents = []
    for raw in block_lines[1:]:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            indent = len(raw) - len(raw.lstrip())
            if indent > job_indent:
                property_indents.append(indent)
    if not property_indents:
        return False
    property_indent = min(property_indents)

    properties = {}
    for raw in block_lines[1:]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent != property_indent:
            continue
        entry = yaml_mapping_entry(stripped)
        if not entry or entry[0] in properties:
            return False
        properties[entry[0]] = entry[1]
    if set(properties) & {"<<", "continue-on-error"}:
        return False
    if properties.get("if") != expected_condition:
        return False
    return yaml_scalar_matches(properties.get("needs", ""), expected_needs)


def has_source_derived_deploy_contract(hf_sync_text, *, ownership_helper=None,
                                     deploy_helpers=None):
    """Return True only for the pinned reusable Dockerfile-derived deploy lane.

    The shared controller expands Dockerfile COPY sources and publishes that
    exact set. Requiring a reviewed capability-bearing controller revision,
    canonical destination, exact source SHA, and Dockerfile input in the same
    reviewed admission and preflight graph prevents a generic pin, stale ref,
    wrong destination, comment, step, unrelated workflow, or arbitrary skipped
    deploy job from satisfying CHECK 3. Ownership admission requires reviewed
    workflow and helper bytes plus the adjacent provider guard. Recognition
    proves the COPY source contract, never a provider result or live
    publication. A retired incident job anywhere in the graph is rejected.
    """
    jobs = workflow_job_blocks(hf_sync_text)
    job_ids = [job_id for job_id, _lines, _indent in jobs]
    if len(set(job_ids)) != len(job_ids) or RETIRED_DEPLOY_JOBS.intersection(job_ids):
        return False
    admissions = [lines for job_id, lines, _indent in jobs if job_id == "source-admission"]
    admission_verified = (
        len(admissions) == 1
        and isinstance(ownership_helper, bytes)
        and hashlib.sha256(ownership_helper.replace(b"\r\n", b"\n")).hexdigest()
        == REVIEWED_SOURCE_ADMISSION_HELPER_SHA256
        and _job_body_sha256(admissions[0]) == REVIEWED_SOURCE_ADMISSION_JOB_SHA256
    )
    helpers_verified = (
        type(deploy_helpers) is dict
        and set(deploy_helpers) == set(REVIEWED_DEPLOY_HELPERS_SHA256)
        and all(isinstance(deploy_helpers[path], bytes)
                and hashlib.sha256(deploy_helpers[path].replace(b"\r\n", b"\n")).hexdigest() == expected
                for path, expected in REVIEWED_DEPLOY_HELPERS_SHA256.items())
    )
    preflights = [lines for job_id, lines, _indent in jobs if job_id == "preflight"]
    preflight_verified = (
        helpers_verified
        and len(preflights) == 1
        and _job_body_sha256(preflights[0]) == REVIEWED_PREFLIGHT_JOB_SHA256
    )
    runtimes = [lines for job_id, lines, _indent in jobs if job_id == "runtime-config"]
    runtime_verified = (
        helpers_verified
        and len(runtimes) == 1
        and _job_body_sha256(runtimes[0]) == REVIEWED_RUNTIME_CONFIG_JOB_SHA256
    )
    handoff_jobs = [lines for job_id, lines, _indent in jobs if job_id == "execution-handoff"]
    handoff_verified = (
        helpers_verified
        and len(handoff_jobs) == 1
        and _job_body_sha256(handoff_jobs[0]) == REVIEWED_EXECUTION_HANDOFF_JOB_SHA256
    )
    readiness_jobs = [
        lines for job_id, lines, _indent in jobs
        if job_id == "readiness-verdict"
    ]
    readiness_verified = (
        helpers_verified
        and len(readiness_jobs) == 1
        and _job_body_sha256(readiness_jobs[0])
        == REVIEWED_READINESS_VERDICT_JOB_SHA256
    )
    execution_jobs = [
        (lines, indent) for job_id, lines, indent in jobs
        if job_id == "execution-readiness"
    ]
    execution_verified = (
        helpers_verified
        and len(execution_jobs) == 1
        and _job_body_sha256(execution_jobs[0][0]) == REVIEWED_EXECUTION_READINESS_JOB_SHA256
        and job_requires_successful_needs(
            *execution_jobs[0], "[readiness-verdict, execution-handoff]",
            "${{ always() && needs.readiness-verdict.result == 'success' && needs.execution-handoff.result == 'success' }}",
        )
    )
    relock_jobs = [
        (lines, indent) for job_id, lines, indent in jobs
        if job_id == "relock"
    ]
    readiness_gates_relock = (
        len(relock_jobs) == 1
        and helpers_verified
        and _job_body_sha256(relock_jobs[0][0]) == REVIEWED_RELOCK_JOB_SHA256
        and job_requires_successful_needs(
            *relock_jobs[0], "[execution-handoff, execution-readiness]",
            "${{ always() && needs.execution-handoff.result == 'success' && needs.execution-readiness.result == 'success' }}",
        )
    )
    deploys = [(lines, indent) for job_id, lines, indent in jobs if job_id == "deploy"]
    return (workflow_has_reviewed_inherited_context(hf_sync_text)
            and workflow_has_unfiltered_main_push(hf_sync_text)
            and workflow_has_reviewed_event_scope(hf_sync_text)
            and handoff_verified
            and readiness_verified
            and execution_verified
            and readiness_gates_relock
            and len(deploys) == 1
            and job_has_source_derived_deploy_contract(
                *deploys[0], admission_verified=admission_verified,
                preflight_verified=preflight_verified,
                runtime_verified=runtime_verified)
    )


def parse_hf_sync_mirror(hf_sync_text):
    """
    Extract the hf-sync mirror set from a hf-sync.yml: the union of
      * env.APP_FILES (space-separated literal list), if present
      * on.push.paths literal entries
    Returns (explicit_paths:set, glob_patterns:list).
    Path entries ending in /** or containing wildcards are returned as globs.
    """
    explicit = set()
    globs = []

    # env.APP_FILES: "a.py b.py ..."
    m = re.search(r"APP_FILES:\s*\"([^\"]*)\"", hf_sync_text)
    if m:
        for tok in m.group(1).split():
            explicit.add(normalize_repo_path(tok))

    # on.push.paths: a YAML list of quoted strings under a `paths:` key. Parse
    # the literal "- "..."" entries (stdlib-only, no yaml dependency).
    in_paths = False
    paths_indent = None
    for raw in hf_sync_text.splitlines():
        if re.match(r"^\s*paths:\s*$", raw):
            in_paths = True
            paths_indent = len(raw) - len(raw.lstrip())
            continue
        if in_paths:
            stripped = raw.strip()
            indent = len(raw) - len(raw.lstrip())
            if stripped.startswith("- "):
                val = stripped[2:].strip().strip('"').strip("'")
                if val:
                    val = normalize_repo_path(val)
                    if any(ch in val for ch in "*?[]") or val.endswith("/**"):
                        globs.append(val)
                    else:
                        explicit.add(val)
            elif stripped and indent <= (paths_indent or 0):
                in_paths = False
    return explicit, globs


# Front-door globs that hf-sync.yml mirrors via the inline create_commit step
# (a11oy: pages/*.{html,js}, console/*.{html,js}). These live in the workflow's
# python heredoc, not on.push.paths, so they are recognised here too. Kept in
# lockstep with hf-sync.yml's `patterns` list.
A11OY_FRONTDOOR_GLOBS = [
    "pages/*.html", "pages/*.js", "console/*.html", "console/*.js",
]


def gha_path_matches(asset, explicit, globs):
    """True if a repo-relative asset path is covered by the mirror set."""
    asset = normalize_repo_path(asset)
    explicit = {normalize_repo_path(path) for path in explicit}
    if asset in explicit:
        return True
    for raw_pattern in globs:
        pat = normalize_repo_path(raw_pattern)
        # Translate a GitHub-Actions path filter to an fnmatch-style test.
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if asset == prefix or asset.startswith(prefix + "/"):
                return True
        else:
            if fnmatch.fnmatch(asset, pat):
                return True
    return False


# --------------------------------------------------------------------------- #
# Main.
# --------------------------------------------------------------------------- #
def load_config(root):
    cfg_path = os.path.join(root, ".github", "copy-sync-lockstep.json")
    if os.path.isfile(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as fh:
            return json.load(fh), cfg_path
    return {}, cfg_path


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    root = os.path.abspath(root)
    dockerfile = os.path.join(root, "Dockerfile")
    serve = os.path.join(root, "serve.py")
    hf_sync = os.path.join(root, ".github", "workflows", "hf-sync.yml")

    if not os.path.isfile(dockerfile):
        print(f"::error::Dockerfile not found at {dockerfile}")
        return 2
    if not os.path.isfile(serve):
        print(f"::error::serve.py not found at {serve}")
        return 2

    cfg, cfg_path = load_config(root)
    require_source_derived = cfg.get("require_source_derived_deploy", False)
    if type(require_source_derived) is not bool:
        print("::error::require_source_derived_deploy must be a JSON boolean")
        return 2
    image_only = {
        normalize_repo_path(path) for path in cfg.get("image_only_assets", [])
    }
    extra_mirror = {
        normalize_repo_path(path) for path in cfg.get("extra_mirror_paths", [])
    }
    # Non-.py asset extensions that hf-sync is responsible for mirroring.
    mirror_exts = tuple(cfg.get("mirror_asset_exts",
                                [".html", ".js", ".css"]))

    with open(dockerfile, "r", encoding="utf-8") as fh:
        df_text = fh.read()

    copy_sources, skipped = collect_copy_sources(df_text)
    local_mods = local_module_files(root)

    failures = []

    # ---------------- CHECK 1: every COPY source exists ------------------- #
    copied_files = set()       # all repo-relative files brought into the image
    copied_py_modules = set()  # top-level python module names COPY'd into image
    # Non-.py assets brought in by an EXPLICIT per-file COPY (single file source,
    # no wildcard, source resolves to a file not a directory) — the per-file signal
    # CHECK 3 cares about. Directory/glob-COPY'd trees are bulk image-only content.
    perfile_assets = set()
    check1_missing = []
    for src, instr in copy_sources:
        files, exists = expand_source_to_files(root, src)
        if not exists:
            check1_missing.append((src, instr))
            continue
        is_wildcard = any(ch in src for ch in "*?[]")
        src_path = src if os.path.isabs(src) else os.path.join(root, src)
        is_dir = os.path.isdir(src_path)
        per_file = (not is_wildcard) and (not is_dir)
        for f in files:
            copied_files.add(f)
            base = posixpath.basename(f)
            if base.endswith(REPO_PY_EXT) and posixpath.dirname(f) == "":
                copied_py_modules.add(base[:-3])
            if per_file and not base.endswith(REPO_PY_EXT):
                perfile_assets.add(f)

    for src, instr in check1_missing:
        failures.append(
            f"[CHECK 1: COPY source missing] '{src}' is COPY'd by the Dockerfile "
            f"but does not exist in the repo — the HF Docker build BUILD_ERRORs at "
            f"this line. Add the file or remove the COPY.  <- {instr}"
        )

    # ---------------- CHECK 2: serve.py local imports are COPY'd ---------- #
    reached = transitive_local_imports(root, ["serve.py"], local_mods)
    # serve.py itself must be in the COPY set as well.
    reached_with_serve = set(reached) | {"serve"}
    check2_missing = []
    for modname in sorted(reached_with_serve):
        if modname not in copied_py_modules:
            # Only top-level single-file modules are tracked here; package
            # imports (dir/__init__.py) are covered by CHECK 1 dir-COPY checks.
            relfile = local_mods.get(modname, modname + ".py")
            if relfile.endswith("__init__.py"):
                continue
            check2_missing.append((modname, relfile))
    for modname, relfile in check2_missing:
        failures.append(
            f"[CHECK 2: imported module not COPY'd] serve.py imports local module "
            f"'{modname}' ({relfile}) but it is NOT in the Dockerfile COPY set — in "
            f"the HF image the guarded import falls back to a STUB (merged-but-not-live). "
            f"Add '{relfile}' to a Dockerfile COPY line."
        )

    # ---------------- CHECK 3: non-.py COPY assets are deployed ----------- #
    mirror_explicit = set()
    mirror_globs = []
    source_derived_deploy = False
    hf_sync_present = os.path.isfile(hf_sync)
    if hf_sync_present:
        with open(hf_sync, "r", encoding="utf-8") as fh:
            hf_text = fh.read()
        ownership_path = os.path.join(root, "scripts", "hf_exact_main_ownership.py")
        ownership_helper = None
        if os.path.isfile(ownership_path):
            with open(ownership_path, "rb") as fh:
                ownership_helper = fh.read()
        deploy_helpers = {}
        for helper_path in REVIEWED_DEPLOY_HELPERS_SHA256:
            absolute_path = os.path.join(root, helper_path)
            if os.path.isfile(absolute_path):
                with open(absolute_path, "rb") as fh:
                    deploy_helpers[helper_path] = fh.read()
        source_derived_deploy = has_source_derived_deploy_contract(
            hf_text, ownership_helper=ownership_helper, deploy_helpers=deploy_helpers)
        mirror_explicit, mirror_globs = parse_hf_sync_mirror(hf_text)
        # a11oy mirrors front-door pages/console globs inside the heredoc step.
        if "pages/*.html" in hf_text or "console/*.html" in hf_text:
            mirror_globs = list(mirror_globs) + A11OY_FRONTDOOR_GLOBS
    mirror_explicit |= extra_mirror
    if require_source_derived and not source_derived_deploy:
        failures.append(
            "[CHECK 3: required source-derived deploy contract invalid] "
            "hf-sync does not match the reviewed workflow and helper closure. "
            "Declared mirror paths and image-only exemptions cannot replace "
            "the required source-derived deployment contract."
        )

    check3_missing = []
    for f in sorted(perfile_assets):
        base = posixpath.basename(f)
        if not base.endswith(mirror_exts):
            continue  # only the served text asset types hf-sync owns
        if source_derived_deploy:
            continue  # the pinned controller publishes the exact Dockerfile COPY set
        if f in image_only:
            continue  # explicitly declared image-only (baked, not mirrored)
        if hf_sync_present and gha_path_matches(f, mirror_explicit, mirror_globs):
            continue
        check3_missing.append(f)
    for f in check3_missing:
        failures.append(
            f"[CHECK 3: asset not deployed to HF] '{f}' is a non-.py asset COPY'd "
            f"into the image but is NOT covered by hf-sync's source-derived deploy "
            f"contract or legacy mirror set (APP_FILES / on.push.paths / front-door "
            f"globs) — GitHub-built image has it, the HF Space never receives it "
            f"=> GitHub<->HF drift. Add '{f}' to the legacy mirror set, use the "
            f"pinned Dockerfile-derived deploy controller, or list it under "
            f"\"image_only_assets\" in "
            f".github/copy-sync-lockstep.json if it is intentionally baked-only."
        )

    # ----------------------------- report -------------------------------- #
    print(f"repo root: {root}")
    print(f"Dockerfile COPY sources parsed: {len(copy_sources)} "
          f"(skipped {len(skipped)} multi-stage/remote/unparseable)")
    print(f"files brought into image by COPY: {len(copied_files)}")
    print(f"top-level .py modules COPY'd: {len(copied_py_modules)}")
    print(f"non-.py assets COPY'd PER-FILE (CHECK 3 scope): {len(perfile_assets)}")
    print(f"local modules reachable from serve.py imports: {len(reached_with_serve)}")
    if hf_sync_present:
        if source_derived_deploy:
            print("hf-sync source coverage: pinned Dockerfile-derived controller; reviewed admission -> preflight -> deploy graph")
        elif require_source_derived:
            print("hf-sync source coverage: required reviewed deployment contract rejected")
        else:
            print(f"hf-sync legacy mirror set: {len(mirror_explicit)} explicit + "
                  f"{len(mirror_globs)} glob(s)")
    else:
        print("hf-sync.yml not present — CHECK 3 mirror set is empty "
              "(only image_only/extra config honoured)")
    if os.path.isfile(cfg_path):
        print(f"config: {os.path.relpath(cfg_path, root)} "
              f"(image_only={len(image_only)}, extra_mirror={len(extra_mirror)})")

    if failures:
        print()
        print(f"::error::copy-sync lockstep guard FAILED with {len(failures)} "
              f"violation(s):")
        for msg in failures:
            print(f"::error::  {msg}")
        return 1

    print("\nOK: COPY <-> serve.py imports <-> hf-sync source coverage are in lockstep. "
          "This guard establishes source coverage only; provider effects and live parity remain unverified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
