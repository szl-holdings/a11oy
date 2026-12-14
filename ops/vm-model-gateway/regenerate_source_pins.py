#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Regenerate the two-link source pin chain in ops/vm-model-gateway.

Link 1: the EXPECTED literal inside windows-supervisor.py pins four runtime
        sources by SHA-256 (gateway.py, runtime_config.py, szl_dsse.py,
        szl_content_address.py).
Link 2: SUPERVISOR_SHA256 inside windows-bootstrap.py pins the supervisor
        file itself, so editing the supervisor invalidates the bootstrap.

Editing either link by hand leaves the estate with a stale pin that only CI
inside somebody else's pull request discovers. Run this instead.

    python regenerate_source_pins.py           # check only, exit 1 if stale
    python regenerate_source_pins.py --write   # rewrite both links in place

Nothing here executes the supervisor or the bootstrap.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SUPERVISOR = HERE / "windows-supervisor.py"
BOOTSTRAP = HERE / "windows-bootstrap.py"
PINNED = (
    "ops/vm-model-gateway/gateway.py",
    "ops/vm-model-gateway/runtime_config.py",
    "szl_dsse.py",
    "szl_content_address.py",
)
SHA256 = re.compile(r"\b[0-9a-f]{64}\b")
BOOTSTRAP_PIN = re.compile(r'(SUPERVISOR_SHA256\s*=\s*")([0-9a-f]{64})(")')


def expected_manifest(source: str) -> dict[str, str]:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "EXPECTED"
            for target in node.targets
        ):
            return dict(ast.literal_eval(node.value))
    raise SystemExit("FAIL: EXPECTED literal not found in windows-supervisor.py")


def sha256_of(relative_path: str) -> str:
    return hashlib.sha256((ROOT / relative_path).read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or rewrite the source pin chain.")
    parser.add_argument("--write", action="store_true", help="rewrite stale pins in place")
    args = parser.parse_args(argv)

    supervisor_source = SUPERVISOR.read_text(encoding="utf-8")
    manifest = expected_manifest(supervisor_source)
    if set(manifest) != set(PINNED):
        missing = set(PINNED) - set(manifest)
        extra = set(manifest) - set(PINNED)
        print(f"FAIL: manifest keys drifted (missing={sorted(missing)} extra={sorted(extra)})")
        return 1

    stale = {path: (manifest[path], sha256_of(path)) for path in PINNED if manifest[path] != sha256_of(path)}

    updated_supervisor = supervisor_source
    for path, (old, new) in stale.items():
        if updated_supervisor.count(old) != 1:
            print(f"FAIL: digest for {path} occurs {updated_supervisor.count(old)} times, refusing to guess")
            return 1
        updated_supervisor = updated_supervisor.replace(old, new)

    supervisor_sha = hashlib.sha256(updated_supervisor.encode("utf-8")).hexdigest()
    bootstrap_source = BOOTSTRAP.read_text(encoding="utf-8")
    match = BOOTSTRAP_PIN.search(bootstrap_source)
    if match is None:
        print("FAIL: SUPERVISOR_SHA256 literal not found in windows-bootstrap.py")
        return 1
    bootstrap_stale = match.group(2) != supervisor_sha

    for path, (old, new) in stale.items():
        print(f"STALE {path}: {old[:12]} -> {new[:12]}")
    if bootstrap_stale:
        print(f"STALE windows-supervisor.py pin in bootstrap: {match.group(2)[:12]} -> {supervisor_sha[:12]}")

    if not stale and not bootstrap_stale:
        print(f"OK: pin chain consistent, supervisor {supervisor_sha[:12]}")
        return 0

    if not args.write:
        print("Run with --write to update both links.")
        return 1

    updated_bootstrap = BOOTSTRAP_PIN.sub(
        lambda m: m.group(1) + supervisor_sha + m.group(3), bootstrap_source, count=1
    )
    expected_manifest(updated_supervisor)
    SUPERVISOR.write_text(updated_supervisor, encoding="utf-8", newline="\n")
    BOOTSTRAP.write_text(updated_bootstrap, encoding="utf-8", newline="\n")
    final = expected_manifest(SUPERVISOR.read_text(encoding="utf-8"))
    if any(final[path] != sha256_of(path) for path in PINNED):
        print("FAIL: rewrite did not converge")
        return 1
    print(f"WROTE: pins refreshed, supervisor {supervisor_sha[:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
