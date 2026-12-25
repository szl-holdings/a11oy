# SPDX-License-Identifier: Apache-2.0
"""Guard the block structure of hash-pinned pip closure files.

Regression guard for the chaining bug found in the hf-hub-* closures
(issue #1714 follow-up): when the LAST ``--hash`` line of a requirement
block also ends with a backslash, pip joins the next requirement into the
same logical line. pip then sees a single requirement per file (or per
chain), silently dropping every following pin while still exiting 0. A
workflow installing such a closure reports success but never installs the
pinned packages, so the pinning contract is not actually exercised.

Correct pip-compile shape::

    pkg==1.2.3 \\
        --hash=sha256:... \\
        --hash=sha256:...
    other==4.5.6 \\
        --hash=sha256:...

The last line of every block must NOT end with a backslash.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_CLOSURE_DIRS = (".github/requirements",)
_CLOSURE_ROOT_FILES = (
    "requirements-runtime-lock.txt",
    "szl-nemo-pin.txt",
    "substrate-pin.txt",
)
_CLOSURE_EXTRA_FILES = (
    "deploy/oro/oro-runtime.txt",
)

_REQ_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==")
_HASH_RE = re.compile(r"^\s+--hash=sha256:")


def _closure_files() -> list[Path]:
    candidates: list[Path] = []
    for dirname in _CLOSURE_DIRS:
        candidates.extend(sorted((REPO_ROOT / dirname).glob("*.txt")))
    candidates.extend(REPO_ROOT / name for name in _CLOSURE_ROOT_FILES)
    candidates.extend(REPO_ROOT / rel for rel in _CLOSURE_EXTRA_FILES)
    return [
        p
        for p in candidates
        if p.is_file() and "--hash=sha256:" in p.read_text(encoding="utf-8")
    ]


def _blocks(lines: list[str]) -> list[list[str]]:
    """Split a closure into requirement blocks (requirement line + hash lines)."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:
        stripped = line.rstrip("\r\n")
        if _REQ_RE.match(stripped):
            if current is not None:
                blocks.append(current)
            current = [stripped]
        elif current is not None and _HASH_RE.match(stripped):
            current.append(stripped)
        elif stripped.strip().startswith("#") or not stripped.strip():
            continue
        elif stripped.lstrip().startswith("-"):
            # file-level pip options (--index-url, --trusted-host, ...)
            continue
        else:
            raise AssertionError(
                f"unrecognized closure line outside any block: {stripped!r}"
            )
    if current is not None:
        blocks.append(current)
    return blocks


def test_closure_files_exist() -> None:
    """The guard is meaningful only if closures are present."""
    assert _closure_files(), "no hash-pinned closure files discovered"


def test_no_block_chains_into_the_next_requirement() -> None:
    """The last line of every requirement block must not end with a backslash."""
    problems: list[str] = []
    for path in _closure_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        for block in _blocks(lines):
            last = block[-1]
            if last.endswith("\\"):
                problems.append(
                    f"{rel}: block starting '{block[0]}' ends its last line "
                    f"with a backslash, chaining into the next requirement"
                )
    assert not problems, "\n".join(problems)


def test_every_requirement_is_hash_pinned() -> None:
    """Closures are only consumed with --require-hashes; every pin needs a hash."""
    problems: list[str] = []
    for path in _closure_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        for block in _blocks(lines):
            if "--hash=sha256:" not in " ".join(block):
                problems.append(f"{rel}: '{block[0]}' has no --hash pin")
    assert not problems, "\n".join(problems)
