#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify a retained public Steward observation and stage only the public pair.

Run with python3 -I scripts/prepare_steward_refresh.py RUN_ID NEW_DIRECTORY
from a trusted A11oy checkout. Requires authenticated gh with read access to
the Estate OS repository. No Git write, PR, provider mutation or deployment.
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PRODUCER = "szl-holdings/szl-estate-os"
WORKFLOW = ".github/workflows/frontier-steward.yml"
SNAPSHOT = "steward-public.json"
LOCK = "steward-source-lock.json"
MAX_ARCHIVE = 16 * 1024 * 1024


class Rejected(Exception):
    """A fixed public code, free of upstream content."""


def require(condition, code):
    if not condition:
        raise Rejected(code)


def gh(path):
    p = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET",
         "repos/" + PRODUCER + "/" + path],
        check=True, capture_output=True, timeout=60,
    )
    return p.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stamp(value):
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(t.tzinfo is not None, "TIME_UNZONED")
    return t


def get_public_zip_entry(archive, artifact, limit):
    require(len(archive) == artifact["size_in_bytes"] <= MAX_ARCHIVE,
            "ARCHIVE_SIZE_MISMATCH")
    require("sha256:" + sha(archive) == artifact["digest"], "ARCHIVE_PIN_MISMATCH")
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        entries = [e for e in z.infolist() if e.filename == SNAPSHOT]
        require(len(entries) == 1, "SINGLE_PUBLIC_FILE_REQUIRED")
        entry = entries[0]
        require(entry.file_size <= limit and entry.orig_filename == SNAPSHOT
                and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG),
                "INVALID_PUBLIC_ENTRY")
        with z.open(entry) as f:
            data = f.read(limit + 1)
        require(len(data) == entry.file_size, "PUBLIC_LENGTH_MISMATCH")
        return data


def checked_reader(root, remote):
    # Never import a Python payload from a provider or artifact.
    lock = json.loads((root / LOCK).read_bytes())
    module = root / "steward_public.py"
    raw = module.read_bytes()
    require(lock["repository"] == PRODUCER and
            lock["schema_version"] == "szl.frontier-steward.dependency/v1"
            and set(lock) == {"repository", "revision", "schema_version",
                              "module_sha256", "projection_sha256"}
            and sha(raw) == lock["module_sha256"]
            and sha((root / SNAPSHOT).read_bytes()) == lock["projection_sha256"],
            "LOCAL_PACKAGE_DRIFT")
    require(remote == raw, "PRODUCER_READER_CHANGED_REVIEW_REQUIRED")
    spec = importlib.util.spec_from_file_location("steward_public", module)
    reader = importlib.util.module_from_spec(spec)
    exec(compile(raw, str(module), "exec"), reader.__dict__)
    return reader, lock


def prepare(run_id, dest, *, root=ROOT, read=gh, clock=None):
    require(type(run_id) is int and run_id > 0, "INVALID_RUN_ID")
    require(not os.path.lexists(dest), "DESTINATION_EXISTS")
    path = f"actions/runs/{run_id}"
    run = json.loads(read(path))
    rev = run["head_sha"]
    require(run["id"] == run_id and run["status"] == "completed"
            and run["conclusion"] == "success" and run["head_branch"] == "main"
            and run["event"] in ("workflow_dispatch", "schedule")
            and run["path"] == WORKFLOW and re.fullmatch("[0-9a-f]{40}", rev)
            and run["repository"]["full_name"] == PRODUCER
            and run["head_repository"]["full_name"] == PRODUCER,
            "PRODUCER_RUN_UNTRUSTED")
    require(json.loads(read("git/ref/heads/main"))["object"]["sha"] == rev, "PRODUCER_MAIN_MOVED")
    expected = f"steward-public-{run_id}-{run['run_attempt']}"
    listing = json.loads(read(path + "/artifacts?name=" + expected))
    require(listing["total_count"] == 1 and len(listing["artifacts"]) == 1,
            "ARTIFACT_AMBIGUOUS")
    art = listing["artifacts"][0]
    binding = art["workflow_run"]
    require(art["name"] == expected and art["expired"] is False
            and type(art["id"]) is int and art["id"] > 0
            and 0 < art["size_in_bytes"] <= MAX_ARCHIVE
            and binding["id"] == run_id and binding["head_sha"] == rev
            and binding["head_branch"] == "main"
            and binding["repository_id"] == binding["head_repository_id"]
            == run["repository"]["id"], "ARTIFACT_BINDING_INVALID")
    remote = json.loads(read("contents/steward_public.py?ref=" + rev))
    require(remote["type"] == "file" and remote["encoding"] == "base64",
            "INVALID_READER_RESPONSE")
    reader, lock = checked_reader(root, base64.b64decode(remote["content"]))
    blob = read(f"actions/artifacts/{art['id']}/zip")
    data = get_public_zip_entry(blob, art, reader.MAX_BYTES)
    lock.update(revision=rev, projection_sha256=sha(data))
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        folder = Path(work).absolute()
        (folder / SNAPSHOT).write_bytes(data)
        (folder / LOCK).write_bytes((json.dumps(lock, indent=2) + "\n").encode())
        result = reader.load_public_projection(
            folder / SNAPSHOT, allowed_directory=folder,
            expected_source_revision=rev, expected_sha256=sha(data), now=clock,
        )
        require(result["valid"] and result["state"] == "CURRENT",
                "PROJECTION_INVALID_OR_EXPIRED")
        public = result["projection"]
        audit = stamp(public["audit"]["observed_at"])
        expires = public["freshness"]["valid_until"]
        require(stamp(run["run_started_at"]) <= audit <= stamp(art["created_at"])
                and stamp(public["projected_at"]) <= stamp(art["created_at"]),
                "EVIDENCE_OUTSIDE_RUN")
        previous = json.loads((root / SNAPSHOT).read_bytes())
        require(audit > stamp(previous["audit"]["observed_at"]), "NON_ADVANCING_AUDIT")
        require(stamp(expires) > (clock or datetime.now(timezone.utc)),
                "EVIDENCE_EXPIRED")
        require(not os.path.lexists(dest), "DESTINATION_EXISTS")
        folder.rename(dest)
    return {"source": rev, "artifact_id": art["id"], "valid_until": expires,
            "sha256": sha(data), "production_ready": False, "published": False}


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("run_id", type=int)
    args.add_argument("destination", type=Path)
    cfg = args.parse_args()
    try:
        print(json.dumps(prepare(cfg.run_id, cfg.destination)))
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("PUBLIC_REFRESH_UNAVAILABLE", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
