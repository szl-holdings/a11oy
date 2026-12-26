#!/usr/bin/env python3
"""Batch the public Platform reads, then run the unchanged strict vendor check."""

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = "szl-holdings/platform"
REMOTE = f"https://github.com/{PLATFORM}.git"
SHA = re.compile(r"[0-9a-f]{40}")
TRANSIENT = re.compile(rb"(?:returned error: |HTTP )(?:429|500|502|503|504)\b")


def sources(manifest):
    """Only full commit IDs and literal source paths enter Git commands."""
    if manifest["monorepo"] != PLATFORM or not SHA.fullmatch(manifest["pin"]):
        raise ValueError("expected immutable szl-holdings/platform source")
    paths = defaultdict(set)
    for item in manifest["files"].values():
        rev = item.get("revision", manifest["pin"])
        path = item["source"]
        if (not SHA.fullmatch(rev) or any(c in path for c in ":\0\\\r\n")
                or any(p in {"", ".", ".."} for p in path.split("/"))):
            raise ValueError("invalid vendor source or revision")
        paths[rev].add(path)
    if not paths:
        raise ValueError("empty vendor source set")
    return paths


def git(repo, *args, data=None):
    return subprocess.run(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(repo), *args],
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C"),
        check=True, timeout=90, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout


def fetch(repo, object_ids, *options):
    data = "".join(oid + "\n" for oid in sorted(object_ids)).encode("ascii")
    for attempt in range(3):
        try:
            git(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                *options, "--stdin", REMOTE, data=data)
            return
        except subprocess.CalledProcessError as exc:
            if attempt == 2 or not TRANSIENT.search(exc.stderr or b""):
                raise
            time.sleep(2 ** attempt)


def populate(repo, paths):
    git(repo, "init", "--bare", "--quiet")
    fetch(repo, paths, "--depth=1", "--filter=blob:none")
    blobs = set()
    for revision, needed in paths.items():
        output = git(repo, "ls-tree", "-rz", "--full-tree", revision, "--", *sorted(needed))
        found = set()
        for record in output.split(b"\0"):
            if not record:
                continue
            meta, path = record.split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split()
            if mode not in {"100644", "100755"} or kind != "blob" or not SHA.fullmatch(oid):
                raise ValueError("expected regular Platform source")
            found.add(path.decode("utf-8"))
            blobs.add(oid)
        if found != needed:
            raise ValueError(f"incomplete source tree at {revision}")
    fetch(repo, blobs)
    # Neither a partial fetch nor an unreachable pin can trigger per-entry HTTP.
    print(f"Checking {len(blobs)} distinct blobs from {len(paths)} pinned revisions.", flush=True)


def check(root):
    paths = sources(json.loads((root / "vendor.manifest.json").read_bytes()))
    with tempfile.TemporaryDirectory(prefix="platform-objects-") as repo:
        populate(repo, paths)
        return subprocess.run(
            ["bash", "scripts/sync_from_monorepo.sh", "check", "--strict-headers"],
            env=dict(os.environ, PLATFORM_DIR=repo, GIT_NO_LAZY_FETCH="1"),
            cwd=root, timeout=120,
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(check(ROOT))
    except subprocess.CalledProcessError as exc:
        sys.stderr.buffer.write(exc.stderr or b"Git object fetch failed\n")
        sys.exit(1)
